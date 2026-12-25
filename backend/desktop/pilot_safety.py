"""Pure safety logic for Pilot inspection, review, and visible-stop state.

The command-language and visible-stop interactions are informed by OpenUltron
(Apache-2.0; see THIRD_PARTY_NOTICES.md). Streamed model lines are never executed;
input requires a separately reviewed digest and explicit Strict/Autonomous approval.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import Any, Callable

from ..redaction import redact_text

MAX_PLAN_CHARS = 4_000
MAX_PLAN_ACTIONS = 12
MAX_TYPE_CHARS = 500
MAX_WAIT_MS = 3_000
MAX_TOTAL_WAIT_MS = 10_000


class PilotError(RuntimeError):
    """A sanitized, user-facing Pilot error with an HTTP mapping."""

    def __init__(self, message: str, status_code: int = 400, *, input_attempted: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        # True only when the Windows adapter may already have sent input.
        self.input_attempted = input_attempted


def safe_text(value: Any, maximum: int = 160) -> str:
    """Return bounded single-line display text without controls or surrogates."""
    if not isinstance(value, str):
        return ""
    cleaned = "".join(
        character
        for character in value
        if ord(character) >= 32 and ord(character) != 127 and not 0xD800 <= ord(character) <= 0xDFFF
    )
    return " ".join(cleaned.split())[:maximum].strip()


_SENSITIVE_FIELD = re.compile(
    r"\b(?:pass(?:word|code)?|pin|otp|one[- ]time(?: pass(?:word|code)?)?|cvv|cvc|"
    r"card(?: number)?|credit card|debit card|payment|billing|ssn|social security|"
    r"routing number|account number|api[-_ ]?key|secret|access token)\b",
    re.IGNORECASE,
)
_ASSIGNED_SECRET = re.compile(
    r"\b(?:pass(?:word|code)?|pin|otp|cvv|cvc|card(?: number)?|credit card|debit card|"
    r"payment|billing|ssn|social security|routing number|account number|"
    r"api[-_ ]?key|secret|access token|token)\b\s*[:=]",
    re.IGNORECASE,
)
_RISKY_NAME = re.compile(
    r"\b(?:delete|remove|erase|format|uninstall|install|send|post|publish|submit|"
    r"buy|pay|purchase|order|transfer|empty recycle|reset|sign out|log ?out|"
    r"shut ?down|restart|turn off|allow|grant|accept|agree)\b|^close(?: tab| window)?$",
    re.IGNORECASE,
)
_RISKY_KEYS = {
    "alt+f4", "ctrl+w", "ctrl+shift+w", "shift+delete", "delete",
    "ctrl+shift+delete", "win+l",
}
_SAFE_KEYS = {
    "enter", "return", "escape", "esc", "tab", "space", "backspace",
    "up", "down", "left", "right", "pageup", "pagedown", "home", "end",
    "ctrl+t", "ctrl+l",
    *(f"f{number}" for number in range(1, 13)),
}
SUPPORTED_KEYS = _SAFE_KEYS | _RISKY_KEYS


def is_sensitive_field(value: str) -> bool:
    return bool(_SENSITIVE_FIELD.search(value or ""))


def contains_likely_secret(value: str) -> bool:
    """Fail closed on assigned secrets, common credentials, and card input."""
    if _ASSIGNED_SECRET.search(value or "") or redact_text(value or "") != (value or ""):
        return True
    stripped = (value or "").strip()
    if re.fullmatch(r"[0-9][0-9 -]{11,25}", stripped):
        digits = re.sub(r"\D", "", stripped)
        return 13 <= len(digits) <= 19
    return False


def _quoted(value: str, maximum: int, *, allow_newlines: bool = False) -> str:
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("quoted text is invalid") from exc
    if not isinstance(parsed, str) or not parsed or len(parsed) > maximum:
        raise ValueError(f"quoted text must contain 1-{maximum} characters")
    if any(
        (ord(character) < 32 and not (allow_newlines and character == "\n"))
        or ord(character) == 127
        or 0xD800 <= ord(character) <= 0xDFFF
        for character in parsed
    ):
        raise ValueError("quoted text contains unsupported control characters")
    return parsed


def _parse_action(line: str) -> tuple[str, dict[str, Any]]:
    match = re.fullmatch(r"([A-Za-z]+)(?:\s+(.*))?", line.strip())
    if not match:
        raise ValueError("expected one complete command per line")
    command = match.group(1).lower()
    rest = (match.group(2) or "").strip()
    if command == "click":
        identifier = re.fullmatch(r"#([1-9]\d{0,3})", rest)
        if identifier:
            return command, {"element_id": int(identifier.group(1))}
        if rest.startswith('"'):
            return command, {"name": _quoted(rest, 120)}
        raise ValueError('use click #ID or click "Exact control name"')
    if command == "type":
        typed = re.fullmatch(r"#([1-9]\d{0,3})\s+(\"(?:[^\"\\]|\\.)*\")", rest)
        if not typed:
            raise ValueError('use type #ID "text" with an explicit inspected field')
        return command, {
            "element_id": int(typed.group(1)),
            "text": _quoted(typed.group(2), MAX_TYPE_CHARS, allow_newlines=True),
        }
    if command == "press":
        if not rest or len(rest) > 40 or not re.fullmatch(r"[A-Za-z0-9+ ]+", rest):
            raise ValueError("key combination is invalid")
        keys = "".join(rest.lower().split())
        if keys not in SUPPORTED_KEYS:
            raise ValueError("key combination is not supported by the guarded Windows input allowlist")
        return command, {"keys": keys}
    if command == "wait":
        if not re.fullmatch(r"\d+", rest):
            raise ValueError("wait requires a whole-number millisecond value")
        milliseconds = int(rest)
        if not 1 <= milliseconds <= MAX_WAIT_MS:
            raise ValueError(f"wait must be between 1 and {MAX_WAIT_MS} ms")
        return command, {"milliseconds": milliseconds}
    if command == "done" and rest.startswith('"'):
        return command, {"summary": _quoted(rest, 200)}
    raise ValueError("supported commands are click, type, press, wait, and done")


def _element_for(action: dict[str, Any], elements: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str | None]:
    identifier = action.get("element_id")
    if identifier is not None:
        if not isinstance(identifier, int) or not 1 <= identifier <= len(elements):
            return None, f"element #{identifier} is not in this snapshot"
        return elements[identifier - 1], None
    wanted = action.get("name", "").casefold()
    matches = [element for element in elements if element["name"].casefold() == wanted]
    if not matches:
        return None, "the exact control name is not in this snapshot"
    if len(matches) != 1:
        return None, "the control name is ambiguous; use its snapshot #ID"
    return matches[0], None


def _result(snapshot_id: str, actions: list[dict[str, Any]], errors: list[str]) -> dict[str, Any]:
    if errors:
        actions = []
    blocked = sum(action["blocked"] for action in actions)
    confirmation = any(action["confirmation_required"] for action in actions)
    if errors:
        state = "invalid"
    elif blocked:
        state = "blocked"
    elif confirmation:
        state = "confirmation_required"
    else:
        state = "reviewed_dry_run"
    valid = not errors and not blocked
    return {
        "snapshot_id": snapshot_id,
        "valid": valid,
        "review_state": state,
        "execution": "approval_required" if valid else "not_available",
        "actions": actions,
        "errors": errors[:MAX_PLAN_ACTIONS],
        "blocked_count": blocked,
        "confirmation_required": confirmation and not errors and not blocked,
        "note": "Complete-plan review only; this request performed no mouse, keyboard, window, shell, screenshot, model, or agent-tool action. Execution requires a separate digest-bound Strict or Autonomous approval. Element names are untrusted screen text.",
    }


def _review_plan(plan_text: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    """Validate a complete plan against one immutable inspected snapshot."""
    snapshot_id = str(snapshot.get("snapshot_id", ""))
    if not isinstance(plan_text, str) or not plan_text.strip():
        return _result(snapshot_id, [], ["Plan is empty."])
    if len(plan_text) > MAX_PLAN_CHARS:
        return _result(snapshot_id, [], [f"Plan exceeds {MAX_PLAN_CHARS} characters."])
    parsed: list[tuple[int, str, dict[str, Any]]] = []
    errors: list[str] = []
    for line_number, line in enumerate(plan_text.splitlines(), 1):
        if not line.strip():
            continue
        if len(parsed) >= MAX_PLAN_ACTIONS:
            errors.append(f"Plan exceeds {MAX_PLAN_ACTIONS} actions.")
            break
        try:
            command, action = _parse_action(line)
        except ValueError as exc:
            errors.append(f"Line {line_number}: {exc}.")
            continue
        parsed.append((line_number, command, action))
    if not parsed and not errors:
        errors.append("Plan is empty.")
    if parsed and parsed[-1][1] != "done":
        errors.append("Plan must end with one done command.")
    if any(command == "done" for _, command, _ in parsed[:-1]):
        errors.append("done is only allowed as the final action.")
    total_wait = sum(action.get("milliseconds", 0) for _, command, action in parsed if command == "wait")
    if total_wait > MAX_TOTAL_WAIT_MS:
        errors.append(f"Combined waits exceed {MAX_TOTAL_WAIT_MS} ms.")
    if errors:
        return _result(snapshot_id, [], errors)

    elements = snapshot.get("elements") if isinstance(snapshot.get("elements"), list) else []
    actions: list[dict[str, Any]] = []
    for index, (line_number, command, raw) in enumerate(parsed, 1):
        blocked = False
        confirmation = False
        if command in {"click", "type"}:
            element, error = _element_for(raw, elements)
            if error:
                errors.append(f"Line {line_number}: {error}.")
                continue
            assert element is not None
            identifier = next(index for index, candidate in enumerate(elements, 1) if candidate is element)
            sensitive = bool(element.get("sensitive"))
            name = str(element.get("name") or "[hidden]")
            if command == "click":
                target = f"#{identifier} {name}"
                blocked = sensitive
                confirmation = not sensitive and bool(_RISKY_NAME.search(name))
                detail = "Sensitive controls are blocked." if sensitive else "Review the exact control before any future execution."
            else:
                target = f"#{identifier} {name}"
                text = str(raw.get("text") or "")
                likely_secret = contains_likely_secret(text)
                blocked = sensitive or likely_secret
                detail = f"Type {len(text)} characters; text is redacted from this result."
                if sensitive:
                    detail = "Sensitive fields are blocked; typed text was not returned."
                elif likely_secret:
                    detail = "Likely credential or card data is blocked; typed text was not returned."
                elif "\n" in text:
                    confirmation = True
                    detail = (
                        f"Type {len(text)} characters across {text.count(chr(10)) + 1} lines; "
                        "each line break sends Enter and may submit the form; text is redacted."
                    )
        elif command == "press":
            target = str(raw["keys"])
            confirmation = target in _RISKY_KEYS
            detail = "Risky shortcut requires separate confirmation before any future execution." if confirmation else "Review the shortcut and foreground window before any future execution."
        elif command == "wait":
            target = f"{raw['milliseconds']} ms"
            detail = "Reviewed timing only; no sleep was performed during plan review."
        else:
            summary = safe_text(raw.get("summary"), 200)
            blocked = is_sensitive_field(summary) or contains_likely_secret(summary)
            target = "[sensitive summary hidden]" if blocked else summary
            detail = "Likely sensitive completion text was hidden." if blocked else "Completion is a claim to verify against a fresh inspection, not proof of success."
        actions.append({
            "index": index,
            "command": command,
            "target": target,
            "risk": "blocked" if blocked else "confirmation" if confirmation else "standard",
            "blocked": blocked,
            "confirmation_required": confirmation and not blocked,
            "detail": detail,
        })
    return _result(snapshot_id, actions, errors)


def compute_plan_digest(snapshot_id: str, plan_text: str) -> str:
    """Bind execution to the exact reviewed snapshot and command text."""
    return hashlib.sha256(f"{snapshot_id}\0{plan_text}".encode("utf-8")).hexdigest()


def review_plan(plan_text: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    result = _review_plan(plan_text, snapshot)
    result["plan_digest"] = compute_plan_digest(str(snapshot.get("snapshot_id", "")), plan_text)
    return result


def executable_actions(plan_text: str, reviewed: dict[str, Any]) -> list[dict[str, Any]]:
    """Build private executable actions only after complete public validation.

    Typed text remains in this server-side structure and is never returned or
    logged. Element IDs come from the reviewed result, not from fresh parsing of
    untrusted target names.
    """
    if not reviewed.get("valid") or reviewed.get("execution") != "approval_required":
        raise ValueError("Only a valid complete reviewed plan can be prepared for execution.")
    public_actions = reviewed.get("actions")
    if not isinstance(public_actions, list):
        raise ValueError("The reviewed plan has no executable actions.")
    parsed: list[tuple[str, dict[str, Any]]] = []
    for line in plan_text.splitlines():
        if line.strip():
            command, arguments = _parse_action(line)
            parsed.append((command, arguments))
    if len(parsed) != len(public_actions):
        raise ValueError("The reviewed plan changed; review it again.")
    executable: list[dict[str, Any]] = []
    for (command, arguments), public in zip(parsed, public_actions, strict=True):
        if public.get("blocked"):
            raise ValueError("Blocked actions cannot be prepared for execution.")
        if command in {"click", "type"}:
            match = re.match(r"^#([1-9]\d{0,3})\s", str(public.get("target", "")))
            if not match:
                raise ValueError("The reviewed element target is unavailable; inspect again.")
            arguments["element_id"] = int(match.group(1))
        executable.append({"command": command, "arguments": arguments, "public": public})
    return executable


class StopController:
    """Thread-safe stop state shared by execution, Windows hooks, and status."""

    def __init__(
        self,
        *,
        idle_seconds: float = 300.0,
        escape_window_seconds: float = 1.0,
        movement_pixels: int = 40,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.idle_seconds = idle_seconds
        self.escape_window_seconds = escape_window_seconds
        self.movement_pixels = movement_pixels
        self._clock = clock
        self._lock = threading.RLock()
        self._enabled = False
        self._hook_fault = False
        self.reset()

    def reset(self) -> None:
        """Disarm timing; a Windows hook fault requires a process restart."""
        with self._lock:
            self._enabled = False
            self._escapes: list[float] = []
            self._pointer: tuple[int, int] | None = None
            self._last_activity = self._clock()
            if not self._hook_fault:
                self._hooks_installed = False
                self._reason = ""

    def arm(self) -> None:
        """Start or continue timing for an explicit authorized request."""
        with self._lock:
            now = self._clock()
            self._idle_check(now)
            if self._reason:
                return
            self._enabled = True
            self._escapes = []
            self._pointer = None
            self._last_activity = now

    def _idle_check(self, now: float) -> None:
        if self._enabled and not self._reason and now - self._last_activity > self.idle_seconds:
            self._reason = "Pilot stopped after the idle timeout."

    def escape_pressed(self, at: float | None = None) -> None:
        with self._lock:
            if not self._enabled:
                return
            now = self._clock() if at is None else at
            self._idle_check(now)
            if self._reason:
                return
            self._escapes = [stamp for stamp in self._escapes if now - stamp <= self.escape_window_seconds]
            self._escapes.append(now)
            self._last_activity = now
            if len(self._escapes) >= 2:
                self._reason = "Pilot stopped after double-Esc."

    def mark_pointer(self, x: int, y: int, at: float | None = None) -> None:
        with self._lock:
            if not self._enabled:
                return
            now = self._clock() if at is None else at
            self._idle_check(now)
            self._pointer = (int(x), int(y))
            self._last_activity = now

    def pointer_moved(self, x: int, y: int, at: float | None = None) -> bool:
        with self._lock:
            if not self._enabled:
                return bool(self._reason)
            now = self._clock() if at is None else at
            self._idle_check(now)
            if not self._reason and self._pointer is not None:
                distance = abs(int(x) - self._pointer[0]) + abs(int(y) - self._pointer[1])
                if distance > self.movement_pixels:
                    self._reason = "Pilot stopped after physical mouse movement."
            self._last_activity = now
            return bool(self._reason)

    def note_activity(self, at: float | None = None) -> None:
        """Synchronize authorized execution activity without moving the pointer baseline."""
        with self._lock:
            now = self._clock() if at is None else at
            self._idle_check(now)
            if self._enabled and not self._reason:
                self._last_activity = now

    def check_idle(self, at: float | None = None) -> bool:
        with self._lock:
            self._idle_check(self._clock() if at is None else at)
            return bool(self._reason)

    def fail_hooks(self, reason: str) -> None:
        """Latch a restart-required fault; typed reapproval must not clear it."""
        with self._lock:
            self._hook_fault = True
            self._enabled = False
            self._reason = safe_text(reason, 160) or "Pilot Stop hooks failed; restart the Windows runtime."
            self._pointer = None

    def stop(self, reason: str = "Pilot stopped by the user.") -> None:
        with self._lock:
            self._enabled = False
            self._reason = safe_text(reason, 160) or "Pilot stopped by the user."
            self._pointer = None

    def set_hooks_installed(self, installed: bool) -> None:
        """Reflect actual hook-session state; never infer it from opt-in."""
        with self._lock:
            self._hooks_installed = bool(installed)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._idle_check(self._clock())
            return {
                "stopped": bool(self._reason),
                "reason": self._reason,
                "double_escape_window_seconds": self.escape_window_seconds,
                "movement_threshold_pixels": self.movement_pixels,
                "idle_timeout_seconds": self.idle_seconds,
                "global_input_hooks_installed": self._hooks_installed,
                "global_input_hooks_failed": self._hook_fault,
            }
