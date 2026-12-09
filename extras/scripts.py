"""Minimal local shim of NetBox's `extras.scripts` for testing Custom Scripts without NetBox."""

from __future__ import annotations

from datetime import datetime, timezone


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
    """Minimal compatible base class mirroring NetBox `extras.scripts.Script` logging."""

    class Meta:
        name = ""
        description = ""
        commit_default = True

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def _log(self, level: str, message: str, obj=None) -> None:
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
        suffix = f" [obj={obj!r}]" if obj is not None else ""
        entry = f"[{ts}] [{level.upper():7s}] {message}{suffix}"
        self.messages.append((level, f"{message}{suffix}"))
        print(entry)

    def log_debug(self, message: str, obj=None) -> None:
        self._log("debug", str(message), obj=obj)

    def log_info(self, message: str, obj=None) -> None:
        self._log("info", str(message), obj=obj)

    def log_success(self, message: str, obj=None) -> None:
        self._log("success", str(message), obj=obj)

    def log_warning(self, message: str, obj=None) -> None:
        self._log("warning", str(message), obj=obj)

    def log_failure(self, message: str, obj=None) -> None:
        self._log("failure", str(message), obj=obj)

    def run(self, data: dict, commit: bool):
        raise NotImplementedError("Subclasses must implement run(self, data, commit)")
