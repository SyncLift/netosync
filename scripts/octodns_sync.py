"""NetBox Custom Script wrapper for running octoDNS syncs.

Drop this file into NetBox's configured `SCRIPTS_ROOT` (for example
`/opt/netbox/netbox/scripts/`). When run from the NetBox UI, checking
"Commit changes" passes `commit=True` (equivalent to `--doit`), while
leaving it unchecked runs octoDNS with `dry_run=True`.

Safety properties (see README for the full list):

- Config paths must resolve inside an allowlisted directory (the
  default configs' directory by default; setting
  `NETOSYNC_ALLOWED_CONFIG_DIRS` in the RQ worker environment replaces
  that list entirely, `os.pathsep`-separated). An octoDNS config names arbitrary
    provider
  classes and fetches `env/NAME` secrets, so an unrestricted path field
  would let anyone who can *run* this script execute any config on the
  box with the worker's credentials.
- An explicitly submitted but empty/invalid `config_files` value fails
  closed. Only a payload with no `config_files` key at all (a NetBox
  Event Rule, whose `data` is the serialized object) falls back to
  `DEFAULT_CONFIG_FILES`. Note that Event Rules run with `commit=True`
  regardless of `commit_default`: a triggering object change publishes
  all pending source changes for the default configs.
- Relative paths inside a config (e.g. a YamlProvider `directory`) are
  resolved relative to the config file's directory, not the worker CWD.
- Runs are serialized with an advisory file lock (single-host only;
  override the path with `NETOSYNC_LOCK_FILE`, wait bound with
  `NETOSYNC_LOCK_TIMEOUT` seconds, default 300). The lock file is
  opened `O_NOFOLLOW` mode 0600. Config-relative paths require
  changing the process CWD, so this assumes the usual
  one-job-at-a-time RQ worker process.
- Event Rule runs are debounced: if a commit succeeded within
  `NETOSYNC_EVENT_COOLDOWN` seconds (default 60, 0 disables), the
  event run is skipped instead of publishing again.
- The plan is captured from octoDNS's `Plan` logger (the default
  `PlanLogger` plan output ignores `plan_output_fh`) and included in the
  returned output, including on failure.
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
import re
import time
import traceback
from pathlib import Path

try:
    import fcntl
except ImportError:  # non-POSIX: locking is a no-op
    fcntl = None

from octodns.manager import Manager

from extras.scripts import BooleanVar, Script, TextVar

DEFAULT_CONFIG_FILES = [
    "/opt/netbox/octodns-config/sbci-ns1.yaml",
    "/opt/netbox/octodns-config/sbci-ns2.yaml",
]

MAX_CONFIG_FILES = 16
MAX_OUTPUT_CHARS = 100000
MAX_LOG_MESSAGES = 1000

_REDACTIONS = (
    (re.compile(r"(://[^:/@\s]+:)[^@\s]+@"), r"\1***@"),
    (re.compile(r"((?:api[_-]?key|token|password|secret)=)[^&\s]+", re.I), r"\1***"),
)


def _redact(text: str) -> str:
    """Scrub credential-looking substrings before they reach the log panel."""
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text

# Logger prefixes that are never forwarded into the NetBox log panel:
# framework/worker noise that is not octoDNS output.
_EXCLUDED_LOG_PREFIXES = (
    "asyncio",
    "boto3",
    "botocore",
    "django",
    "netbox",
    "rq",
    "urllib3",
)


class NetBoxLogHandler(logging.Handler):
    """Forward Python standard logging records into a NetBox `Script` log panel.

    ERROR/CRITICAL records are forwarded as warnings, not failures:
    NetBox's `log_failure` marks the whole job failed, and a provider
    that logs an error and recovers should not fail an otherwise
    successful sync. The script itself calls `log_failure` for real
    per-config failures.
    """

    def __init__(self, script: Script) -> None:
        super().__init__()
        self.script = script
        self.count = 0
        self.setFormatter(logging.Formatter("%(name)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if any(
                record.name == prefix or record.name.startswith(prefix + ".")
                for prefix in _EXCLUDED_LOG_PREFIXES
            ):
                return
            self.count += 1
            if self.count > MAX_LOG_MESSAGES:
                if self.count == MAX_LOG_MESSAGES + 1:
                    self.script.log_warning(
                        f"[log forwarding capped at {MAX_LOG_MESSAGES} messages]"
                    )
                return
            msg = _redact(self.format(record))
            if record.exc_info:
                exc_text = _redact(
                    self.formatter.formatException(record.exc_info)
                )
                msg = f"{msg}\n{exc_text}"
            if record.levelno >= logging.ERROR:
                self.script.log_warning(f"[error] {msg}")
            elif record.levelno >= logging.WARNING:
                self.script.log_warning(msg)
            elif record.levelno >= logging.INFO:
                self.script.log_info(msg)
            else:
                self.script.log_debug(msg)
        except Exception:
            self.handleError(record)


class _PlanCaptureHandler(logging.Handler):
    """Collect `Plan` logger records so the plan lands in the script output.

    octoDNS's default plan output (`PlanLogger`) writes the plan to the
    `Plan` logger and ignores `plan_output_fh`, so capturing that logger
    is the only reliable way to surface the plan in NetBox.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _allowed_config_dirs() -> list[Path]:
    raw = os.environ.get("NETOSYNC_ALLOWED_CONFIG_DIRS")
    if raw:
        # Setting the env var replaces the allowlist entirely, so an
        # admin can revoke the default directory.
        dirs = raw.split(os.pathsep)
    else:
        dirs = [str(Path(p).expanduser().parent) for p in DEFAULT_CONFIG_FILES]
    resolved: list[Path] = []
    for d in dirs:
        if d.strip():
            p = Path(d.strip()).expanduser().resolve()
            if p not in resolved:
                resolved.append(p)
    return resolved


def _validate_config_path(path: str) -> tuple[str, tuple[int, int]]:
    """Resolve a config path, enforce allowlist + existence.

    Returns the resolved path and its (device, inode) so the caller can
    detect the file being swapped between validation and use.
    """
    resolved = Path(path).expanduser().resolve()
    allowed = _allowed_config_dirs()
    if not any(resolved.is_relative_to(d) for d in allowed):
        raise ValueError(
            f"Config file {path!r} resolves to {resolved}, which is outside "
            f"the allowed config directories: "
            f"{', '.join(str(d) for d in allowed)}"
        )
    if not resolved.is_file():
        raise ValueError(f"Config file not found: {path}")
    stat = resolved.stat()
    return str(resolved), (stat.st_dev, stat.st_ino)


def _resolve_config_files(data: object) -> list[str]:
    """Extract config paths from form data, or defaults for Event Rules.

    Fail closed: an explicitly submitted empty/invalid value is an
    error, not a silent fallback to the production defaults. Only a
    dict with no `config_files` key (an Event Rule payload) uses the
    defaults.
    """
    if not isinstance(data, dict):
        raise ValueError(
            f"Expected dict form/event data, got {type(data).__name__}"
        )
    if "config_files" not in data:
        return list(DEFAULT_CONFIG_FILES)

    raw = data["config_files"]
    if isinstance(raw, str):
        paths = [line.strip() for line in raw.splitlines() if line.strip()]
    elif isinstance(raw, (list, tuple)):
        paths = []
        for item in raw:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(
                    f"config_files entries must be non-empty strings, "
                    f"got {item!r}"
                )
            paths.append(item.strip())
    else:
        raise ValueError(
            f"config_files must be a string or list of strings, "
            f"got {type(raw).__name__}"
        )
    if not paths:
        raise ValueError(
            "config_files is empty; refusing to fall back to the default "
            "configs. Enter at least one config path."
        )
    if len(paths) > 256:
        raise ValueError("config_files lists implausibly many configs")
    return paths


def _resolve_list(data: dict, key: str) -> list[str]:
    """Extract a comma/newline list form field (eligible zones etc.)."""
    if not isinstance(data, dict) or "config_files" not in data:
        return []
    value = data.get(key)
    if value is None:
        return []
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string, got {value!r}")
    return [item.strip() for item in re.split(r"[,\n]", value) if item.strip()]


def _resolve_checksums(data: dict) -> list[str]:
    """Plan checksums, one per config file, in config order.

    A single checksum field shared across several configs can only
    ever match one plan, leaving the rest to fail after earlier
    configs applied. Accept a comma/newline list instead and let the
    caller refuse a count that does not match the config count
    before anything syncs.
    """
    if not isinstance(data, dict) or "config_files" not in data:
        return []
    value = data.get("checksum")
    if value is None:
        return []
    if not isinstance(value, str):
        raise ValueError(f"checksum must be a string, got {value!r}")
    return [item.strip() for item in re.split(r"[,\n]", value) if item.strip()]


def _resolve_bool(data: dict, key: str, default: bool) -> bool:
    """Extract a boolean form field; only form submissions may set it.

    Event Rule payloads (no `config_files` key) always get the default,
    so a serialized object field named e.g. `force` cannot steer a run.
    """
    if not isinstance(data, dict) or "config_files" not in data or key not in data:
        return default
    value = data[key]
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean, got {value!r}")
    return value


def _lock_path() -> str:
    return os.environ.get("NETOSYNC_LOCK_FILE", "/tmp/octodns-sync.lock")


def _state_path() -> str:
    return os.environ.get(
        "NETOSYNC_STATE_FILE", _lock_path() + ".last-success"
    )


def _event_cooldown_remaining() -> float:
    """Seconds left in the Event Rule debounce window (0 = run)."""
    try:
        cooldown = float(os.environ.get("NETOSYNC_EVENT_COOLDOWN", "60"))
    except ValueError:
        cooldown = 60.0
    if cooldown <= 0:
        return 0.0
    try:
        last = float(Path(_state_path()).read_text().strip())
    except (OSError, ValueError):
        return 0.0
    return max(0.0, cooldown - (time.time() - last))


def _record_success() -> None:
    try:
        fd = os.open(
            _state_path(),
            os.O_CREAT | os.O_WRONLY | os.O_TRUNC
            | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        with os.fdopen(fd, "w") as fh:
            fh.write(str(time.time()))
    except OSError:
        pass  # debounce is best-effort; never fail a completed sync


@contextlib.contextmanager
def _sync_lock():
    """Serialize sync runs with an advisory file lock (single-host).

    Bounded wait (NETOSYNC_LOCK_TIMEOUT, default 300s) so queued runs
    fail loudly instead of stacking up and dying on the job timeout.
    """
    if fcntl is None:
        yield
        return
    try:
        timeout = float(os.environ.get("NETOSYNC_LOCK_TIMEOUT", "300"))
    except ValueError:
        timeout = 300.0
    fd = os.open(
        _lock_path(),
        os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    with os.fdopen(fd, "a+") as fh:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "another octoDNS sync is running "
                        f"(lock wait exceeded {timeout:g}s)"
                    ) from None
                time.sleep(0.5)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


@contextlib.contextmanager
def _chdir(directory: str):
    """Run with `directory` as CWD so config-relative paths resolve there."""
    previous = os.getcwd()
    os.chdir(directory)
    try:
        yield
    finally:
        os.chdir(previous)


class OctoDNSSync(Script):
    """Synchronize DNS zones via octoDNS using configured YAML manifests."""

    class Meta:
        name = "OctoDNS Sync"
        description = (
            "Run octoDNS sync across configured nameserver configs. "
            "Uncheck 'Commit changes' for a dry-run."
        )
        commit_default = False
        # Two configs against real providers can outlast the default RQ
        # timeout; being killed mid-apply leaves a partial sync.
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
    eligible_zones = TextVar(
        label="Eligible zones",
        description="Comma/newline list; empty = all zones in the config.",
        required=False,
    )
    eligible_sources = TextVar(
        label="Eligible sources",
        description="Comma/newline list; empty = all sources.",
        required=False,
    )
    eligible_targets = TextVar(
        label="Eligible targets",
        description="Comma/newline list; empty = all targets.",
        required=False,
    )
    checksum = TextVar(
        label="Plan checksum",
        description=(
            "Checksum(s) from a reviewed dry-run plan, one per "
            "config file in order (comma/newline separated); "
            "empty = unchecked."
        ),
        required=False,
    )
    quiet = BooleanVar(
        label="Quiet",
        description="Mirror `octodns-sync --quiet` (warnings, errors, and plans only).",
        default=True,
        required=False,
    )
    debug = BooleanVar(
        label="Debug",
        description="Mirror `octodns-sync --debug` (overrides Quiet).",
        default=False,
        required=False,
    )
    force = BooleanVar(
        label="Force unsafe plans",
        description=(
            "Mirror `octodns-sync --force`: apply plans that exceed "
            "octoDNS safety thresholds (>30% updates/deletes or root NS "
            "changes). Leave unchecked unless a dry-run was refused."
        ),
        default=False,
        required=False,
    )

    def run(self, data: dict, commit: bool) -> str:
        """Execute octoDNS sync for each configured YAML file."""
        if type(commit) is not bool:
            raise TypeError(f"commit must be a bool, got {commit!r}")
        try:
            quiet = _resolve_bool(data, "quiet", True)
            debug = _resolve_bool(data, "debug", False)
            force = _resolve_bool(data, "force", False)
            eligible = {
                key: _resolve_list(data, key)
                for key in (
                    "eligible_zones",
                    "eligible_sources",
                    "eligible_targets",
                )
            }
            checksums = _resolve_checksums(data)
            if checksums and not commit:
                # octoDNS treats a matching checksum as authorization
                # to apply even when dry_run=True; never pass one on
                # a dry-run.
                raise ValueError(
                    "checksum requires Commit changes; refusing to "
                    "pass it on a dry-run"
                )
            requested = _resolve_config_files(data)
        except ValueError as exc:
            self.log_failure(str(exc))
            raise
        dry_run = not commit
        mode_label = "DRY-RUN" if dry_run else "COMMIT (--doit)"
        is_event = isinstance(data, dict) and "config_files" not in data
        if is_event and commit:
            remaining = _event_cooldown_remaining()
            if remaining > 0:
                msg = (
                    f"Event Rule run skipped: a sync committed "
                    f"recently (debounce, {remaining:.0f}s left; "
                    f"NETOSYNC_EVENT_COOLDOWN=0 disables)."
                )
                self.log_info(msg)
                return f"Mode: {mode_label}\n{msg}"

        outcomes: list[str] = []
        plan_outputs: list[str] = []
        failures: list[str] = []
        config_paths: list[str] = []

        try:
            lock_ctx = _sync_lock()
            lock_ctx.__enter__()
        except (OSError, TimeoutError) as exc:
            self.log_failure(f"Cannot acquire sync lock: {exc}")
            raise RuntimeError(
                f"Cannot acquire sync lock: {exc}"
            ) from exc
        try:
            # Validate every path (under the lock, before syncing
            # anything) so a bad entry cannot leave earlier configs
            # applied and later ones unrun.
            errors: list[str] = []
            inodes: dict[str, tuple[int, int]] = {}
            for path in requested:
                try:
                    resolved, inode = _validate_config_path(path)
                except ValueError as exc:
                    errors.append(str(exc))
                else:
                    if resolved not in config_paths:
                        config_paths.append(resolved)
                        inodes[resolved] = inode
            if len(config_paths) > MAX_CONFIG_FILES:
                errors.append(
                    f"config_files lists {len(config_paths)} distinct "
                    f"configs; the limit is {MAX_CONFIG_FILES}"
                )
            if errors:
                for err in errors:
                    self.log_failure(err)
                raise ValueError("; ".join(errors))
            if checksums and len(checksums) != len(config_paths):
                # Refuse before syncing anything: a checksum list
                # that does not line up 1:1 with the configs would
                # otherwise apply some configs and fail the rest.
                err = (
                    f"got {len(checksums)} checksum(s) for "
                    f"{len(config_paths)} config(s); supply one "
                    "checksum per config file, in order, or none"
                )
                self.log_failure(err)
                raise ValueError(err)

            self.log_info(
                f"Starting octoDNS sync [{mode_label}, quiet={quiet}, "
                f"debug={debug}, force={force}] for "
                f"{len(config_paths)} config(s)."
            )

            root_logger = logging.getLogger()
            plan_logger = logging.getLogger("Plan")
            prev_root_level = root_logger.level
            prev_plan_level = plan_logger.level
            prev_plan_propagate = plan_logger.propagate
            handler = NetBoxLogHandler(self)
            plan_capture = _PlanCaptureHandler()
            checksum_logger = logging.getLogger("Checksum")
            prev_checksum_propagate = checksum_logger.propagate
            try:
                root_logger.addHandler(handler)
                plan_logger.addHandler(plan_capture)
                # octoDNS logs the plan checksum to its own logger;
                # capture it so a dry-run reviewer can copy it.
                checksum_logger.addHandler(plan_capture)
                checksum_logger.propagate = False
                # The plan is returned in the script output; don't also
                # forward it through the root handler as a log message
                # (NetBox renders log messages as Markdown and mangles
                # it). DEBUG so a config's PlanLogger(level=debug)
                # plan is captured too.
                plan_logger.propagate = False
                plan_logger.setLevel(logging.DEBUG)
                if debug:
                    root_logger.setLevel(logging.DEBUG)
                elif quiet:
                    root_logger.setLevel(logging.WARNING)
                else:
                    root_logger.setLevel(logging.INFO)

                for index, config_path in enumerate(config_paths):
                    self.log_info(
                        f"Running octoDNS with config: {config_path}"
                    )
                    plan_capture.messages.clear()
                    plan_buf = io.StringIO()
                    try:
                        stat = Path(config_path).stat()
                        if (stat.st_dev, stat.st_ino) != inodes[config_path]:
                            raise ValueError(
                                "config file changed between "
                                "validation and use; refusing to run"
                            )
                        with _chdir(str(Path(config_path).parent)):
                            # Force checksum computation on for
                            # dry-runs (emit one to review) and
                            # checksum commits (verify it), even
                            # when the config omits
                            # manager.enable_checksum -- otherwise
                            # a submitted checksum is a placebo.
                            # An unchecked commit stays unchecked:
                            # with enable_checksum on, octoDNS
                            # refuses a commit carrying no checksum.
                            manager = Manager(
                                config_file=config_path,
                                enable_checksum=dry_run
                                or bool(checksums),
                            )
                            total_changes = manager.sync(
                                dry_run=dry_run,
                                force=force,
                                plan_output_fh=plan_buf,
                                checksum=(
                                    checksums[index]
                                    if checksums
                                    else None
                                ),
                                **eligible,
                            )
                        # Prefer explicit plan outputs (e.g.
                        # PlanMarkdown via plan_output_fh); fall back
                        # to the captured Plan logger. Including both
                        # would duplicate the plan when both are
                        # configured.
                        plan_text = plan_buf.getvalue().strip() or "\n".join(
                            plan_capture.messages
                        ).strip()
                        checksum_lines = [
                            m
                            for m in plan_capture.messages
                            if m.startswith("checksum=")
                            and m not in plan_text
                        ]
                        if checksum_lines:
                            plan_text = "\n".join(
                                [plan_text, *checksum_lines]
                            ).strip()
                        if plan_text:
                            plan_outputs.append(
                                f"=== {config_path} ===\n{plan_text}"
                            )
                        if dry_run:
                            msg = (
                                f"{config_path}: dry-run completed "
                                f"(no changes applied)."
                            )
                        else:
                            msg = (
                                f"{config_path}: sync completed "
                                f"({total_changes} change(s) applied)."
                            )
                        self.log_success(msg)
                        outcomes.append(msg)
                    except Exception as exc:
                        err = (
                            f"{config_path}: sync failed: "
                            f"{_redact(str(exc))}"
                        )
                        self.log_failure(err)
                        self.log_debug(_redact(traceback.format_exc()))
                        captured = plan_buf.getvalue().strip() or "\n".join(
                            plan_capture.messages
                        ).strip()
                        if captured:
                            plan_outputs.append(
                                f"=== {config_path} (failed) ===\n{captured}"
                            )
                        outcomes.append(err)
                        failures.append(err)
            finally:
                root_logger.removeHandler(handler)
                plan_logger.removeHandler(plan_capture)
                checksum_logger.removeHandler(plan_capture)
                checksum_logger.propagate = prev_checksum_propagate
                plan_logger.propagate = prev_plan_propagate
                root_logger.setLevel(prev_root_level)
                plan_logger.setLevel(prev_plan_level)
        finally:
            lock_ctx.__exit__(None, None, None)

        output_parts = [f"Mode: {mode_label}", *outcomes]
        if plan_outputs:
            output_parts.append("")
            output_parts.extend(plan_outputs)
        output = "\n".join(output_parts)
        if len(output) > MAX_OUTPUT_CHARS:
            output = output[:MAX_OUTPUT_CHARS] + "\n[output truncated]"

        if commit and not failures:
            _record_success()
        if failures:
            # Raise with the full outcome summary (including configs
            # that did apply) so a partial sync is never silent.
            self.log_failure(
                f"{len(failures)} of {len(config_paths)} config(s) "
                f"failed; see output for per-config outcomes."
            )
            raise RuntimeError(output)
        return output
