from __future__ import annotations

import importlib.util
import platform
import shutil
from typing import Any

from ..database import Database, utc_now
from .catalog import FEATURES, FEATURE_MAP
from .git_inspector import GitInspector
from .pilot import PilotService
from .pilot_execution import PilotExecutionService
from .pilot_safety import PilotError

# Only controls backed by real implementation in this pass may be toggled.
CONTROLLABLE_NATIVE = {"system-monitor", "open-app", "weather-report", "reminder", "quick-timer", "network-auditor", "git-sentinel", "pilot"}
FEATURE_APPROVAL_PHRASES = {
    "network-auditor": "ENABLE NETWORK INVENTORY",
    "git-sentinel": "ENABLE GIT INSPECTION",
    "pilot": "ENABLE PILOT INSPECTION",
}


class DesktopService:
    def __init__(
        self,
        db: Database,
        pilot_service: PilotService | None = None,
        execution_service: PilotExecutionService | None = None,
        git_inspector: GitInspector | None = None,
    ) -> None:
        self.db = db
        self.git = git_inspector or GitInspector()
        self.pilot = pilot_service or PilotService()
        self.pilot_executions = execution_service or PilotExecutionService(db, self.pilot)
        self.pilot_executions.idle_handler = self.stop_pilot

    def _stored(self) -> dict[str, bool]:
        rows = self.db.query("SELECT feature_id, enabled FROM desktop_features")
        return {row["feature_id"]: bool(row["enabled"]) for row in rows}

    def _dependency_ready(self, feature: dict[str, Any], native_shell: bool) -> bool:
        if feature["status"] == "planned":
            return False
        runtime = feature["runtime"]
        if runtime == "core":
            return True
        if runtime == "tauri":
            return native_shell
        if feature["id"] == "weather-report":
            return True
        if feature["id"] in {"reminder", "quick-timer"}:
            return True
        if feature["id"] in {"system-monitor", "network-auditor"}:
            return importlib.util.find_spec("psutil") is not None
        if feature["id"] == "git-sentinel":
            return self.git.available()
        if feature["id"] == "open-app":
            return platform.system() == "Windows"
        if feature["id"] == "pilot":
            return (
                native_shell
                and platform.system() == "Windows"
                and importlib.util.find_spec("uiautomation") is not None
            )
        if feature["id"] == "ollama":
            return bool(self.db.query_one("SELECT id FROM providers WHERE kind = 'ollama' AND enabled = 1"))
        dependency = feature.get("dependency") or ""
        if not dependency:
            return runtime == "integration" and False
        first = dependency.split("+")[0].split()[0].strip()
        module_name = first.lower().replace("-", "_")
        return importlib.util.find_spec(module_name) is not None or shutil.which(first) is not None

    def features(self, native_shell: bool = False) -> list[dict[str, Any]]:
        stored = self._stored()
        result = []
        for feature in FEATURES:
            available = self._dependency_ready(feature, native_shell)
            if feature["id"] == "git-sentinel" and not available and stored.get(feature["id"]):
                # Losing Git or the fixed root directory revokes the old opt-in
                # rather than silently re-arming it if availability returns.
                self._store_feature_enabled(feature["id"], False)
                stored[feature["id"]] = False
            controllable = feature["id"] in CONTROLLABLE_NATIVE and available
            enabled = stored.get(feature["id"], bool(feature["default_enabled"]))
            if not available and feature["runtime"] != "core":
                enabled = False
            result.append({
                **{key: value for key, value in feature.items() if key != "default_enabled"},
                "enabled": enabled,
                "available": available,
                "controllable": controllable,
                "native_shell_required": (feature["runtime"] == "tauri" or feature["id"] == "pilot") and not native_shell,
            })
        return result

    def _store_feature_enabled(self, feature_id: str, enabled: bool) -> None:
        self.db.execute(
            "INSERT INTO desktop_features(feature_id, enabled, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(feature_id) DO UPDATE SET enabled = excluded.enabled, updated_at = excluded.updated_at",
            (feature_id, 1 if enabled else 0, utc_now()),
        )

    def set_enabled(
        self, feature_id: str, enabled: bool, native_shell: bool = False, confirmation: str | None = None,
    ) -> dict[str, Any]:
        feature = FEATURE_MAP.get(feature_id)
        if not feature:
            raise ValueError("Unknown desktop feature.")
        current = next(item for item in self.features(native_shell) if item["id"] == feature_id)
        if feature["runtime"] == "core":
            raise PermissionError("Core capabilities are managed in Settings, not the native feature registry.")
        if not current["controllable"]:
            raise PermissionError("This feature has no safe native control in the current build. Its status is shown honestly as partial or planned.")
        if enabled and feature["risk"] in {"high", "privacy"} and feature["id"] not in CONTROLLABLE_NATIVE:
            raise PermissionError("Explicit high-risk approval is required.")
        approval_phrase = FEATURE_APPROVAL_PHRASES.get(feature_id)
        if enabled and approval_phrase and confirmation != approval_phrase:
            raise PermissionError(f"Type '{approval_phrase}' to enable {feature['name']}.")
        if feature_id == "pilot":
            # Revoke input before changing the generation or persisted gate.
            # Enabling clears an old latched Stop only after no run remains.
            if enabled:
                with self.pilot.guard():
                    if self.pilot_executions.has_active:
                        raise PilotError("Previous Pilot input is still active or retiring; wait for it to finish before re-enabling.", 409)
                    if self.pilot.stop_controller.snapshot()["global_input_hooks_failed"]:
                        raise PilotError("Pilot Stop hooks failed. Restart the Windows runtime before enabling Pilot again.", 409)
                    self.pilot_executions.revoke()
                    self.pilot.revoke()
                    self._store_feature_enabled(feature_id, True)
            else:
                self.stop_pilot()
        else:
            self._store_feature_enabled(feature_id, enabled)
        return next(item for item in self.features(native_shell) if item["id"] == feature_id)

    def is_enabled(self, feature_id: str, native_shell: bool = False) -> bool:
        return next(item for item in self.features(native_shell) if item["id"] == feature_id)["enabled"]

    def git_inspection_opted_in(self) -> bool:
        """Check saved consent without hiding the inspector's specific 503 error."""
        return self._stored().get("git-sentinel", False)

    def revoke_git_inspection(self) -> None:
        self._store_feature_enabled("git-sentinel", False)

    def pilot_generation(self, native_shell: bool = False) -> int:
        """Authorize inspection only when no execution could be affected."""
        with self.pilot.guard():
            if not self.is_enabled("pilot", native_shell):
                raise PermissionError("Enable 'pilot' in Desktop before using it.")
            if self.pilot_executions.has_active:
                raise PilotError("Pilot execution is active; Stop or finish it before inspecting again.", 409)
            return self.pilot.authorize()

    def pilot_execution_generation(self, native_shell: bool = False) -> int:
        """Check the feature gate without re-arming an active Stop controller."""
        with self.pilot.guard():
            if not self.is_enabled("pilot", native_shell):
                raise PermissionError("Enable 'pilot' in Desktop before using it.")
            return self.pilot.generation

    def stop_pilot(self) -> dict[str, Any]:
        """Stop input, cancel the run, and persist opt-out as one transition."""
        with self.pilot.guard():
            execution = self.pilot_executions.status()
            try:
                self.pilot_executions.revoke()
            finally:
                result = self.pilot.stop()
                self._store_feature_enabled("pilot", False)
            result["input_executed"] = bool(execution and execution["input_executed"])
            result["input_attempted"] = bool(execution and execution["input_attempted"])
            result["note"] = "Pending inspection, snapshots, and remaining actions were cancelled. No further action will be started; verify any in-flight input outcome."
            return result

    def revoke_pilot(self) -> None:
        """Persist opt-out and interrupt work before any data-clear operation."""
        self.stop_pilot()

    def shutdown_pilot(self) -> None:
        """Interrupt input during process shutdown without changing saved opt-in."""
        with self.pilot.guard():
            try:
                self.pilot_executions.revoke()
            finally:
                self.pilot.stop()
        # Never wait while holding the guard needed by the retiring worker.
        self.pilot_executions.wait_for_retirement(5.0)

    def status(self, native_shell: bool = False) -> dict[str, Any]:
        features = self.features(native_shell)
        counts = {
            "ready": sum(item["status"] == "ready" for item in features),
            "partial": sum(item["status"] == "partial" for item in features),
            "planned": sum(item["status"] == "planned" for item in features),
            "enabled": sum(item["enabled"] for item in features),
            "total": len(features),
        }
        pilot_feature = next(item for item in features if item["id"] == "pilot")
        execution = self.pilot_executions.status()
        retiring = self.pilot_executions.retiring
        active = self.pilot_executions.has_active and not retiring
        pilot_status = self.pilot.status(
            native_shell=native_shell,
            available=pilot_feature["available"],
            enabled=pilot_feature["enabled"],
        )
        pilot_status.update({
            "active": active,
            "inspection_enabled": bool(pilot_status["inspection_enabled"] and not active),
            "input_execution": "guarded_windows_only" if pilot_feature["available"] else "unavailable",
            "execution": execution,
            "execution_retiring": retiring,
        })
        return {
            "platform": platform.platform(),
            "native_shell": native_shell,
            "python_version": platform.python_version(),
            "features": features,
            "counts": counts,
            "voice": {
                "state": "partial",
                "native_available": False,
                "browser_dictation": "Optional browser recognition with an editable transcript; vendor processing may apply",
                "browser_replies": "Optional browser speech synthesis with voice, rate, pitch, and stop controls",
                "note": "Offline wake word, STT, neural TTS, and Voice ID are not yet enabled. Browser voice has not been validated with real hardware.",
            },
            "pilot": pilot_status,
        }
