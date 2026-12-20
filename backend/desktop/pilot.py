"""Explicit, read-only Windows UI Automation inspection for Pilot.

No input execution exists in this module. Snapshots are short-lived, bounded,
in-memory records used only to validate a complete dry-run plan.
"""
from __future__ import annotations

import copy
from collections.abc import Iterator
from contextlib import contextmanager
import importlib
import importlib.util
import platform
import re
import secrets
import threading
import time
from typing import Any, Callable

from .pilot_safety import PilotError, StopController, is_sensitive_field, review_plan, safe_text

MAX_WINDOWS = 50
MAX_WINDOW_SCAN = 200
MAX_ELEMENTS = 100
MAX_VISITED = 500
MAX_TEXT_ITEMS = 10
MAX_SNAPSHOTS = 4
SNAPSHOT_TTL_SECONDS = 60.0

_CONTROL_TYPES = {
    "ButtonControl", "HyperlinkControl", "EditControl", "DocumentControl",
    "ComboBoxControl", "TextControl", "MenuItemControl", "TabItemControl",
    "ListItemControl", "CheckBoxControl", "RadioButtonControl", "SliderControl",
    "SpinnerControl",
}


class PilotService:
    """Coordinate opt-in generations, ephemeral snapshots, and stop state."""

    def __init__(
        self,
        *,
        platform_system: Callable[[], str] = platform.system,
        uia_loader: Callable[[], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._platform_system = platform_system
        self._uia_loader = uia_loader
        self._clock = clock
        self._lock = threading.RLock()
        self._generation = 0
        self._snapshots: dict[str, dict[str, Any]] = {}
        self._stop = StopController(clock=clock)

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @contextmanager
    def guard(self) -> Iterator[None]:
        """Serialize feature-gate checks with opt-out and generation changes."""
        with self._lock:
            yield

    def _ensure_generation(self, generation: int) -> None:
        with self._lock:
            if generation != self._generation:
                raise PilotError(
                    "Pilot authorization changed or Stop was pressed; no results were returned. Start again explicitly.",
                    403,
                )
            stopped = self._stop.snapshot()
            if stopped["stopped"]:
                self._snapshots.clear()
                raise PilotError(
                    str(stopped["reason"]) or "Pilot is stopped; no results were returned. Enable it again explicitly.",
                    403,
                )

    def revoke(self) -> None:
        """Invalidate all pending reads/plans on opt-out or feature changes."""
        with self._lock:
            self._generation += 1
            self._snapshots.clear()
            # Reapproval starts a fresh, disarmed session; Stop itself is
            # persisted as opt-out by DesktopService.stop_pilot().
            self._stop.reset()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._generation += 1
            self._snapshots.clear()
            self._stop.stop("Pilot stopped from Desktop; pending snapshots and requests were invalidated.")
            return {
                "stopped": True,
                "active": False,
                "input_executed": False,
                "generation": self._generation,
                "note": "Pending inspection results and dry-run snapshots were cleared. No mouse or keyboard action was performed.",
            }

    def authorize(self) -> int:
        """Arm timing only for an authorized request and reject latched stops."""
        with self._lock:
            self._stop.arm()
            stopped = self._stop.snapshot()
            if stopped["stopped"]:
                raise PilotError(str(stopped["reason"]) or "Pilot is stopped; enable it again explicitly.", 403)
            return self._generation

    def status(self, *, native_shell: bool, available: bool, enabled: bool) -> dict[str, Any]:
        with self._lock:
            self._purge_expired_locked()
            stop = self._stop.snapshot()
            stop.update({
                "explicit_stop": "available",
                "double_escape": "logic tested; global Windows hook not installed",
                "physical_mouse": "logic tested; global Windows hook not installed",
            })
            return {
                "state": "partial",
                "native_shell": native_shell,
                "native_available": available,
                "inspection_enabled": bool(enabled and available and not stop["stopped"]),
                "active": False,
                "input_execution": "disabled",
                "snapshot_count": len(self._snapshots),
                "generation": self._generation,
                "emergency_stop": stop,
                "note": "Exact-window read-only UIA inspection and complete-plan dry-run only. No screenshots, durable snapshot storage, model calls, mouse/keyboard execution, or agent tools. Global input hooks and real Windows validation remain pending.",
            }

    def _load_uia(self) -> Any:
        if self._platform_system() != "Windows":
            raise PilotError("Pilot window inspection requires Windows UI Automation; no input action was performed.", 409)
        try:
            if self._uia_loader is not None:
                return self._uia_loader()
            if importlib.util.find_spec("uiautomation") is None:
                raise PilotError(
                    "The Windows desktop uiautomation dependency is not installed. Reinstall the Windows desktop requirements and restart the native runtime.",
                    409,
                )
            return importlib.import_module("uiautomation")
        except PilotError:
            raise
        except Exception as exc:
            raise PilotError("Windows UI Automation is unavailable; no input action was performed.", 409) from exc

    def _with_uia(self, read: Callable[[Any], Any]) -> Any:
        auto = self._load_uia()
        try:
            initializer = getattr(auto, "UIAutomationInitializerInThread", None)
            if initializer is None:
                return read(auto)
            with initializer():
                return read(auto)
        except PilotError:
            raise
        except Exception as exc:
            raise PilotError(
                "Windows UI Automation could not complete the read-only request. The window may have closed or permission may be insufficient; no input was performed.",
                422,
            ) from exc

    def _window_records(self, auto: Any) -> tuple[list[dict[str, str]], bool, int]:
        root = auto.GetRootControl()
        children = root.GetChildren()
        records: list[dict[str, str]] = []
        read_errors = 0
        truncated = len(children) > MAX_WINDOW_SCAN
        for raw in children[:MAX_WINDOW_SCAN]:
            try:
                if safe_text(getattr(raw, "ControlTypeName", ""), 60) != "WindowControl":
                    continue
                if bool(getattr(raw, "IsOffscreen", False)):
                    continue
                handle = int(getattr(raw, "NativeWindowHandle", 0) or 0)
                title = safe_text(getattr(raw, "Name", ""), 160)
                if handle <= 0 or not title:
                    continue
                records.append({"handle": str(handle), "title": title})
            except Exception:
                read_errors += 1
        return records, truncated, read_errors

    def _selected_window(self, auto: Any, handle: str, title: str) -> tuple[Any, dict[str, str]]:
        """Resolve handle and title in one read, avoiding a second-window race."""
        children = auto.GetRootControl().GetChildren()
        for raw in children[:MAX_WINDOW_SCAN]:
            try:
                if str(getattr(raw, "NativeWindowHandle", 0) or 0) != handle:
                    continue
                if safe_text(getattr(raw, "ControlTypeName", ""), 60) != "WindowControl":
                    break
                if bool(getattr(raw, "IsOffscreen", False)):
                    break
                selected_title = safe_text(getattr(raw, "Name", ""), 160)
                if selected_title != title:
                    break
                return raw, {"handle": handle, "title": selected_title}
            except Exception:
                break
        raise PilotError(
            "The selected window changed or is no longer available with that exact title. List windows and select it again; no active-window fallback was used.",
            409,
        )

    def list_windows(self, generation: int) -> dict[str, Any]:
        self._ensure_generation(generation)

        def read(auto: Any) -> dict[str, Any]:
            records, scan_truncated, read_errors = self._window_records(auto)
            windows = records[:MAX_WINDOWS]
            warnings = []
            if scan_truncated or len(records) > MAX_WINDOWS:
                warnings.append(f"Window listing reached its safety bound; only the first {MAX_WINDOWS} matching windows are shown.")
            if read_errors:
                warnings.append("Some windows could not be read; results are partial. No active fallback was attempted.")
            return {
                "mode": "read-only-exact-window",
                "windows": windows,
                "window_count": len(windows),
                "truncated": scan_truncated or len(records) > MAX_WINDOWS,
                "read_error_count": read_errors,
                "warnings": warnings,
                "note": "Visible top-level window titles only. Selection requires both handle and exact title; there is no active-window fallback, screenshot, or input action.",
            }

        result = self._with_uia(read)
        self._ensure_generation(generation)
        return result

    def _inspect_elements(self, auto: Any, window: Any, include_text: bool) -> dict[str, Any]:
        elements: list[dict[str, Any]] = []
        texts: list[str] = []
        visited = 0
        redactions = 0
        read_errors = 0
        truncated = False
        text_truncated = False
        walk_warning = ""
        iterator = iter(auto.WalkControl(window, maxDepth=12))
        while True:
            if visited >= MAX_VISITED:
                truncated = True
                break
            try:
                raw = next(iterator)
            except StopIteration:
                break
            except Exception:
                walk_warning = "The UI Automation walk ended early; results are partial."
                break
            visited += 1
            try:
                if bool(getattr(raw, "IsOffscreen", False)):
                    continue
                kind = safe_text(getattr(raw, "ControlTypeName", ""), 60)
                if kind == "WindowControl" or kind not in _CONTROL_TYPES:
                    continue
                name = safe_text(getattr(raw, "Name", ""), 120)
                sensitive = bool(getattr(raw, "IsPassword", False)) or is_sensitive_field(name)
                if not name and not sensitive:
                    continue
                if sensitive:
                    redactions += 1
                    display = "[sensitive field hidden]"
                else:
                    display = name
                if len(elements) >= MAX_ELEMENTS:
                    truncated = True
                    break
                elements.append({
                    "id": len(elements) + 1,
                    "name": display,
                    "type": kind.removesuffix("Control") or "Unknown",
                    "sensitive": sensitive,
                })
                if include_text and kind == "TextControl":
                    if sensitive:
                        continue
                    if len(texts) >= MAX_TEXT_ITEMS:
                        text_truncated = True
                    elif display not in texts:
                        texts.append(display)
            except Exception:
                read_errors += 1
        warnings = []
        if truncated:
            warnings.append(f"Inspection reached the {MAX_ELEMENTS}-element/{MAX_VISITED}-visited safety bound; results are partial.")
        if text_truncated:
            warnings.append(f"Optional text reached the {MAX_TEXT_ITEMS}-item bound; results are partial.")
        if read_errors or walk_warning:
            warnings.append("Some controls could not be read; results are partial. No active fallback was attempted.")
        return {
            "elements": elements,
            "text": texts,
            "visited_count": visited,
            "redaction_count": redactions,
            "read_error_count": read_errors,
            "truncated": truncated or text_truncated,
            "text_truncated": text_truncated,
            "warnings": warnings,
        }

    def _purge_expired_locked(self) -> None:
        now = self._clock()
        expired = [
            identifier
            for identifier, record in self._snapshots.items()
            if now - record["created"] >= SNAPSHOT_TTL_SECONDS
        ]
        for identifier in expired:
            del self._snapshots[identifier]

    def inspect_window(
        self,
        *,
        handle: str,
        title: str,
        include_text: bool,
        generation: int,
    ) -> dict[str, Any]:
        self._ensure_generation(generation)
        if not re.fullmatch(r"[1-9]\d{0,19}", handle or ""):
            raise PilotError("Select a valid window handle.", 400)
        normalized_title = safe_text(title, 160)
        if not normalized_title:
            raise PilotError("Select a window with a non-empty exact title.", 400)

        def read(auto: Any) -> dict[str, Any]:
            raw_window, selected = self._selected_window(auto, handle, normalized_title)
            inspected = self._inspect_elements(auto, raw_window, include_text)
            identifier = secrets.token_hex(8)
            return {
                "snapshot_id": identifier,
                "mode": "read-only-uia-metadata",
                "window": selected,
                "elements": inspected["elements"],
                "element_count": len(inspected["elements"]),
                "text_included": include_text,
                "text": inspected["text"],
                "visited_count": inspected["visited_count"],
                "redaction_count": inspected["redaction_count"],
                "read_error_count": inspected["read_error_count"],
                "truncated": inspected["truncated"],
                "text_truncated": inspected["text_truncated"],
                "warnings": inspected["warnings"],
                "expires_in_seconds": int(SNAPSHOT_TTL_SECONDS),
                "note": "Untrusted UI Automation metadata only; no coordinates, screenshots, password values, durable storage, model calls, or input actions. This snapshot expires and is bound to the selected handle and title.",
            }

        result = self._with_uia(read)
        with self._lock:
            self._ensure_generation(generation)
            self._purge_expired_locked()
            self._snapshots[result["snapshot_id"]] = {
                "created": self._clock(),
                "generation": generation,
                "snapshot": copy.deepcopy(result),
            }
            while len(self._snapshots) > MAX_SNAPSHOTS:
                oldest = min(self._snapshots, key=lambda key: self._snapshots[key]["created"])
                del self._snapshots[oldest]
        self._ensure_generation(generation)
        return result

    def plan(self, *, snapshot_id: str, plan_text: str, generation: int) -> dict[str, Any]:
        with self._lock:
            self._ensure_generation(generation)
            self._purge_expired_locked()
            record = self._snapshots.get(snapshot_id)
            if record is None or record["generation"] != generation:
                raise PilotError("The inspection snapshot is unknown or expired. Inspect the selected window again.", 409)
            snapshot = copy.deepcopy(record["snapshot"])
        result = review_plan(plan_text, snapshot)
        self._ensure_generation(generation)
        return result
