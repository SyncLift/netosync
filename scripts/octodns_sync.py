"""NetBox Custom Script wrapper for running octoDNS syncs.

Drop this file into NetBox's configured `SCRIPTS_ROOT` (for example `/opt/netbox/netbox/scripts/`).
When run from the NetBox UI, checking "Commit changes" passes `commit=True` (equivalent to `--doit`),
while leaving it unchecked runs octoDNS with `dry_run=True`. When triggered by a NetBox Event Rule
(automation hook), `data` contains the serialized event object rather than UI form inputs, so this
script safely falls back to `DEFAULT_CONFIG_FILES` and `quiet=True`.
"""

from __future__ import annotations

import io
import logging
import traceback
from pathlib import Path

from extras.scripts import BooleanVar, Script, TextVar
from octodns.manager import Manager

DEFAULT_CONFIG_FILES = [
    "/opt/netbox/octodns-config/sbci-ns1.yaml",
    "/opt/netbox/octodns-config/sbci-ns2.yaml",
]


class NetBoxLogHandler(logging.Handler):
    """Forward Python standard logging records into a NetBox `Script` log panel."""

    def __init__(self, script: Script) -> None:
        super().__init__()
        self.script = script
        self.setFormatter(logging.Formatter("%(name)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            if record.levelno >= logging.ERROR:
                self.script.log_failure(msg)
            elif record.levelno >= logging.WARNING:
                self.script.log_warning(msg)
            elif record.levelno >= logging.INFO:
                self.script.log_info(msg)
            else:
                self.script.log_debug(msg)
        except Exception:
            self.handleError(record)


def _resolve_config_files(data: object) -> list[str]:
    """Extract config file paths from UI form data, or fall back to defaults for Event Rules."""
    if not isinstance(data, dict):
        return list(DEFAULT_CONFIG_FILES)

    raw = data.get("config_files")
    if isinstance(raw, str):
        paths = [line.strip() for line in raw.splitlines() if line.strip()]
        return paths or list(DEFAULT_CONFIG_FILES)
    if isinstance(raw, (list, tuple)):
        paths = [str(item).strip() for item in raw if str(item).strip()]
        return paths or list(DEFAULT_CONFIG_FILES)
    return list(DEFAULT_CONFIG_FILES)


def _resolve_quiet(data: object) -> bool:
    """Extract quiet flag from UI form data, defaulting to True for Event Rule payloads."""
    if isinstance(data, dict) and isinstance(data.get("quiet"), bool):
        return data["quiet"]
    return True


class OctoDNSSync(Script):
    """Synchronize DNS zones via octoDNS using configured YAML manifests."""

    class Meta:
        name = "OctoDNS Sync"
        description = (
            "Run octoDNS sync across configured nameserver configs. "
            "Uncheck 'Commit changes' for a dry-run."
        )
        commit_default = False

    config_files = TextVar(
        label="Config files",
        description="One octoDNS YAML config path per line.",
        default="\n".join(DEFAULT_CONFIG_FILES),
        required=False,
    )
    quiet = BooleanVar(
        label="Quiet",
        description="Mirror `octodns-sync --quiet` (warnings, errors, and plans only).",
        default=True,
        required=False,
    )

    def run(self, data: dict, commit: bool) -> str:
        """Execute octoDNS sync for each configured YAML file."""
        config_paths = _resolve_config_files(data)
        quiet = _resolve_quiet(data)
        dry_run = not bool(commit)
        mode_label = "DRY-RUN" if dry_run else "COMMIT (--doit)"

        self.log_info(
            f"Starting octoDNS sync [{mode_label}, quiet={quiet}] for {len(config_paths)} config(s)."
        )

        root_logger = logging.getLogger()
        plan_logger = logging.getLogger("Plan")
        prev_root_level = root_logger.level
        prev_plan_level = plan_logger.level

        handler = NetBoxLogHandler(self)
        root_logger.addHandler(handler)

        if quiet:
            root_logger.setLevel(logging.WARNING)
            plan_logger.setLevel(logging.INFO)
        else:
            root_logger.setLevel(logging.INFO)
            plan_logger.setLevel(logging.INFO)

        summaries: list[str] = []
        plan_outputs: list[str] = []
        failures: list[str] = []

        try:
            for config_path in config_paths:
                cfg = Path(config_path)
                if not cfg.is_file():
                    err = f"Config file not found: {config_path}"
                    self.log_failure(err)
                    failures.append(err)
                    continue

                self.log_info(f"Running octoDNS with config: {config_path}")
                plan_buf = io.StringIO()
                try:
                    manager = Manager(config_file=config_path)
                    total_changes = manager.sync(
                        dry_run=dry_run,
                        plan_output_fh=plan_buf,
                    )
                    captured_plan = plan_buf.getvalue().strip()
                    if captured_plan:
                        plan_outputs.append(f"=== {cfg.name} ===\n{captured_plan}")

                    if dry_run:
                        msg = f"{cfg.name}: dry-run completed (no changes applied)."
                    else:
                        msg = f"{cfg.name}: sync completed ({total_changes} change(s) applied)."
                    self.log_success(msg)
                    summaries.append(msg)
                except Exception as exc:
                    err = f"{cfg.name}: sync failed: {exc}"
                    self.log_failure(err)
                    self.log_debug(traceback.format_exc())
                    failures.append(err)
        finally:
            root_logger.removeHandler(handler)
            root_logger.setLevel(prev_root_level)
            plan_logger.setLevel(prev_plan_level)

        if failures:
            raise RuntimeError("; ".join(failures))

        output_parts = [f"Mode: {mode_label}", *summaries]
        if plan_outputs:
            output_parts.append("")
            output_parts.extend(plan_outputs)
        return "\n".join(output_parts)
