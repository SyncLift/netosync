"""Minimal local shim of NetBox's `extras.scripts` for testing Custom Scripts without
NetBox.

Deliberately mirrors the NetBox behaviors the scripts depend on:
`log_failure` sets `self.failed`, and unknown ScriptVar options raise
instead of being silently swallowed. It does not simulate form
cleaning/default injection, DB transactions, or Markdown log rendering,
so a green local run is not proof of NetBox behavior.
"""

from __future__ import annotations

from datetime import datetime, timezone

# ScriptVar options NetBox accepts (superset across variable types).
_KNOWN_VAR_OPTIONS = {
    "label",
    "description",
    "default",
    "required",
    "widget",
    "min_length",
    "max_length",
    "regex",
    "min_value",
    "max_value",
    "max_digits",
    "decimal_places",
    "choices",
    "model",
    "query_params",
    "null_option",
    "selector",
    "quick_add",
}


class AbortScript(Exception):
    """Mirror of NetBox's clean-abort exception."""


class ScriptVar:
    """Base placeholder for NetBox ScriptVar form field descriptors."""

    def __init__(
        self,
        label: str | None = None,
        description: str = "",
        default=None,
        required: bool = True,
        **kwargs,
    ) -> None:
        unknown = set(kwargs) - _KNOWN_VAR_OPTIONS
        if unknown:
            raise TypeError(
                f"Unknown ScriptVar option(s): {', '.join(sorted(unknown))}"
            )
        self.label = label
        self.description = description
        self.default = default
        self.required = required
        self.extra = kwargs


class StringVar(ScriptVar):
    pass


class TextVar(ScriptVar):
    pass


class BooleanVar(ScriptVar):
    def __init__(
        self,
        label: str | None = None,
        description: str = "",
        default: bool = False,
        required: bool = False,
        **kwargs,
    ) -> None:
        super().__init__(
            label=label,
            description=description,
            default=default,
            required=required,
            **kwargs,
        )


class IntegerVar(ScriptVar):
    pass


class Script:
    """Minimal compatible base class mirroring NetBox `extras.scripts.Script`
    logging."""

    class Meta:
        name = ""
        description = ""
        commit_default = True

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []
        # NetBox sets this when log_failure is called; the job is then
        # reported as failed even if run() returns normally.
        self.failed = False

    def _log(self, level: str, message, obj=None) -> None:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        text = "" if message is None else str(message)
        suffix = f" [obj={obj!r}]" if obj is not None else ""
        entry = f"[{ts}] [{level.upper():7s}] {text}{suffix}"
        self.messages.append((level, f"{text}{suffix}"))
        print(entry)

    def log_debug(self, message=None, obj=None) -> None:
        self._log("debug", message, obj=obj)

    def log_info(self, message=None, obj=None) -> None:
        self._log("info", message, obj=obj)

    def log_success(self, message=None, obj=None) -> None:
        self._log("success", message, obj=obj)

    def log_warning(self, message=None, obj=None) -> None:
        self._log("warning", message, obj=obj)

    def log_failure(self, message=None, obj=None) -> None:
        self.failed = True
        self._log("failure", message, obj=obj)

    def run(self, data: dict, commit: bool):
        raise NotImplementedError("Subclasses must implement run(self, data, commit)")
