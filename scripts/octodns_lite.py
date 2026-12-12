"""Lite alternate to octodns_sync.py: same safety core, no log forwarding.

Kept from the full script: config-path allowlist, fail-closed input
handling, plan capture into the return value, per-config outcome
summary on failure, run lock, config-relative path resolution, and an
explicit `force` toggle. Dropped: NetBox log forwarding, quiet/debug
toggles. See README for the comparison and the Event Rule warning
(event-triggered runs commit by default in NetBox).
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
from pathlib import Path

try:
    import fcntl
except ImportError:  # non-POSIX: locking is a no-op
    fcntl = None

from extras.scripts import BooleanVar, Script, TextVar
from octodns.manager import Manager

DEFAULT_CONFIG_FILES = [
    "/opt/netbox/octodns-config/sbci-ns1.yaml",
    "/opt/netbox/octodns-config/sbci-ns2.yaml",
]
DEFAULT_ALLOWED_CONFIG_DIRS = ["/opt/netbox/octodns-config"]
MAX_CONFIG_FILES = 16


class _PlanCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.INFO)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def _allowed_dirs():
    raw = os.environ.get("NETOSYNC_ALLOWED_CONFIG_DIRS")
    dirs = raw.split(os.pathsep) if raw else list(DEFAULT_ALLOWED_CONFIG_DIRS)
    dirs += [str(Path(p).parent) for p in DEFAULT_CONFIG_FILES]
    out = []
    for d in dirs:
        if d.strip():
            p = Path(d.strip()).expanduser().resolve()
            if p not in out:
                out.append(p)
    return out


def _validate(path):
    resolved = Path(path).expanduser().resolve()
    allowed = _allowed_dirs()
    if not any(resolved.is_relative_to(d) for d in allowed):
        raise ValueError(
            f"Config file {path!r} resolves to {resolved}, outside the "
            f"allowed config directories: {', '.join(str(d) for d in allowed)}"
        )
    if not resolved.is_file():
        raise ValueError(f"Config file not found: {path}")
    return str(resolved)


def _resolve_paths(data):
    if not isinstance(data, dict):
        raise ValueError(f"Expected dict form/event data, got {type(data).__name__}")
    if "config_files" not in data:
        return list(DEFAULT_CONFIG_FILES)  # Event Rule payload
    raw = data["config_files"]
    if isinstance(raw, str):
        paths = [line.strip() for line in raw.splitlines() if line.strip()]
    elif isinstance(raw, (list, tuple)):
        paths = []
        for item in raw:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"config_files entries must be non-empty strings, got {item!r}")
            paths.append(item.strip())
    else:
        raise ValueError(f"config_files must be a string or list of strings, got {type(raw).__name__}")
    if not paths:
        raise ValueError(
            "config_files is empty; refusing to fall back to the default configs."
        )
    if len(paths) > MAX_CONFIG_FILES:
        raise ValueError(f"config_files lists {len(paths)} configs; the limit is {MAX_CONFIG_FILES}")
    return paths


@contextlib.contextmanager
def _lock():
    if fcntl is None:
        yield
        return
    path = os.environ.get("NETOSYNC_LOCK_FILE", "/tmp/octodns-sync.lock")
    with open(path, "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


@contextlib.contextmanager
def _chdir(directory):
    previous = os.getcwd()
    os.chdir(directory)
    try:
        yield
    finally:
        os.chdir(previous)


class OctoDNSSync(Script):
    class Meta:
        name = "OctoDNS Sync"
        description = "Run octoDNS sync; uncheck 'Commit changes' for a dry-run."
        commit_default = False
        job_timeout = 1800

    config_files = TextVar(
        label="Config files",
        description=(
            "One octoDNS YAML config path per line. Paths must resolve "
            "inside an allowed config directory "
            "(/opt/netbox/octodns-config by default)."
        ),
        default="\n".join(DEFAULT_CONFIG_FILES),
        required=False,
    )
    force = BooleanVar(
        label="Force unsafe plans",
        description=(
            "Mirror `octodns-sync --force`: apply plans that exceed "
            "octoDNS safety thresholds. Leave unchecked unless a "
            "dry-run was refused."
        ),
        default=False,
        required=False,
    )

    def run(self, data, commit):
        if type(commit) is not bool:
            raise TypeError(f"commit must be a bool, got {commit!r}")
        # Only a form submission (config_files present) may set force;
        # an Event Rule object field named `force` must not steer a run.
        force = data.get("force", False) if isinstance(data, dict) and "config_files" in data else False
        if not isinstance(force, bool):
            raise ValueError(f"force must be a boolean, got {force!r}")
        dry_run = not commit

        # Validate everything before syncing anything.
        paths, errors = [], []
        for path in _resolve_paths(data):
            try:
                resolved = _validate(path)
            except ValueError as exc:
                errors.append(str(exc))
            else:
                if resolved not in paths:
                    paths.append(resolved)
        if errors:
            raise ValueError("; ".join(errors))

        outcomes, plans, failures = [], [], []
        with _lock():
            plan_logger = logging.getLogger("Plan")
            prev_level, prev_propagate = plan_logger.level, plan_logger.propagate
            capture = _PlanCapture()
            try:
                plan_logger.addHandler(capture)
                plan_logger.propagate = False
                plan_logger.setLevel(logging.INFO)
                for path in paths:
                    capture.messages.clear()
                    buf = io.StringIO()
                    try:
                        with _chdir(str(Path(path).parent)):
                            total = Manager(config_file=path).sync(
                                dry_run=dry_run, force=force, plan_output_fh=buf
                            )
                        plan = "\n".join(
                            p for p in ("\n".join(capture.messages).strip(),
                                        buf.getvalue().strip()) if p
                        )
                        if plan:
                            plans.append(f"=== {path} ===\n{plan}")
                        outcomes.append(
                            f"{path}: {'dry-run completed (no changes applied)' if dry_run else f'sync completed ({total} change(s) applied)'}."
                        )
                    except Exception as exc:
                        err = f"{path}: sync failed: {exc}"
                        captured = "\n".join(capture.messages).strip()
                        if captured:
                            plans.append(f"=== {path} (failed) ===\n{captured}")
                        outcomes.append(err)
                        failures.append(err)
            finally:
                plan_logger.removeHandler(capture)
                plan_logger.propagate = prev_propagate
                plan_logger.setLevel(prev_level)

        output = "\n".join(
            [f"Mode: {'DRY-RUN' if dry_run else 'COMMIT (--doit)'}", *outcomes]
            + (["", *plans] if plans else [])
        )
        if failures:
            raise RuntimeError(output)
        return output
