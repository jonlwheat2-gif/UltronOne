from __future__ import annotations

import importlib.util
import platform
import shutil
from typing import Any

from ..database import Database, utc_now
from .catalog import FEATURES, FEATURE_MAP
from .pilot import PilotService

# Only controls backed by real implementation in this pass may be toggled.
CONTROLLABLE_NATIVE = {"system-monitor", "open-app", "weather-report", "reminder", "quick-timer", "network-auditor", "pilot"}
FEATURE_APPROVAL_PHRASES = {
    "network-auditor": "ENABLE NETWORK INVENTORY",
    "pilot": "ENABLE PILOT INSPECTION",
}


class DesktopService:
    def __init__(self, db: Database, pilot_service: PilotService | None = None) -> None:
        self.db = db
        self.pilot = pilot_service or PilotService()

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
            # The persisted gate and generation change share one lock with route
            # authorization, closing check/disable races around in-flight reads.
            with self.pilot.guard():
                self._store_feature_enabled(feature_id, enabled)
                self.pilot.revoke()
        else:
            self._store_feature_enabled(feature_id, enabled)
        return next(item for item in self.features(native_shell) if item["id"] == feature_id)

    def is_enabled(self, feature_id: str, native_shell: bool = False) -> bool:
        return next(item for item in self.features(native_shell) if item["id"] == feature_id)["enabled"]

    def pilot_generation(self, native_shell: bool = False) -> int:
        with self.pilot.guard():
            if not self.is_enabled("pilot", native_shell):
                raise PermissionError("Enable 'pilot' in Desktop before using it.")
            return self.pilot.authorize()

    def stop_pilot(self) -> dict[str, Any]:
        """Stop and opt out atomically; re-enabling requires approval again."""
        with self.pilot.guard():
            self._store_feature_enabled("pilot", False)
            return self.pilot.stop()

    def revoke_pilot(self) -> None:
        """Persist opt-out and invalidate work as one authorization transition."""
        with self.pilot.guard():
            self._store_feature_enabled("pilot", False)
            self.pilot.revoke()

    def status(self, native_shell: bool = False) -> dict[str, Any]:
        features = self.features(native_shell)
        counts = {
            "ready": sum(item["status"] == "ready" for item in features),
            "partial": sum(item["status"] == "partial" for item in features),
            "planned": sum(item["status"] == "planned" for item in features),
            "enabled": sum(item["enabled"] for item in features),
            "total": len(features),
        }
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
            "pilot": self.pilot.status(
                native_shell=native_shell,
                available=next(item for item in features if item["id"] == "pilot")["available"],
                enabled=next(item for item in features if item["id"] == "pilot")["enabled"],
            ),
        }
