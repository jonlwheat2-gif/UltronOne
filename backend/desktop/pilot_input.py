"""Windows-only fresh-UIA validation, SendInput, and global Stop hooks.

No foreground stealing, active-window fallback, clipboard, screenshots, or
streamed model execution is used. Coordinates remain inside this module.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes as w
from contextlib import contextmanager
import importlib
import importlib.util
import math
import platform
import threading
import time
from typing import Any, Callable, Iterator

from .pilot_safety import (
    MAX_TYPE_CHARS,
    SUPPORTED_KEYS,
    PilotError,
    StopController,
    contains_likely_secret,
    is_sensitive_field,
    safe_text,
)

MAX_WINDOW_SCAN = 200
MAX_VISITED = 500
MAX_DEPTH = 12
AUTONOMOUS_INPUT_COMMANDS = {"click", "type", "press"}
TYPE_DELAY_SECONDS = 0.02
TYPE_PAUSE_SLICE_SECONDS = 0.005

_VK = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
    "enter": 0x0D, "return": 0x0D, "escape": 0x1B, "esc": 0x1B,
    "tab": 0x09, "space": 0x20, "backspace": 0x08, "delete": 0x2E,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "pageup": 0x21, "pagedown": 0x22, "home": 0x24, "end": 0x23,
    **{f"f{number}": 0x70 + number - 1 for number in range(1, 13)},
    **{letter: ord(letter.upper()) for letter in "abcdefghijklmnopqrstuvwxyz"},
    **{digit: ord(digit) for digit in "0123456789"},
}


# Fixed-width ABI types keep the structures identical on Windows and test hosts.
DWORD = ctypes.c_uint32
WORD = ctypes.c_uint16
LONG = ctypes.c_int32


class POINT(ctypes.Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", LONG), ("dy", LONG), ("mouseData", DWORD),
        ("dwFlags", DWORD), ("time", DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", WORD), ("wScan", WORD), ("dwFlags", DWORD),
        ("time", DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", DWORD), ("wParamL", WORD), ("wParamH", WORD)]


class INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", DWORD), ("union", INPUTUNION)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", DWORD), ("scanCode", DWORD), ("flags", DWORD),
        ("time", DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", POINT), ("mouseData", DWORD), ("flags", DWORD),
        ("time", DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


HOOKPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t
)


def _rectangle(raw: Any, *, label: str) -> tuple[float, float, float, float]:
    try:
        rect = raw.BoundingRectangle
        values = (float(rect.left), float(rect.top), float(rect.right), float(rect.bottom))
    except Exception as exc:
        raise PilotError(f"The fresh {label} rectangle is unavailable; no input was performed.", 409) from exc
    left, top, right, bottom = values
    if (
        not all(math.isfinite(value) and abs(value) <= 1_000_000 for value in values)
        or right <= left
        or bottom <= top
    ):
        raise PilotError(f"The fresh {label} rectangle is invalid; no input was performed.", 409)
    return values


def _inside(inner: tuple[float, ...], outer: tuple[float, ...]) -> bool:
    tolerance = 2.0
    return (
        inner[0] >= outer[0] - tolerance
        and inner[1] >= outer[1] - tolerance
        and inner[2] <= outer[2] + tolerance
        and inner[3] <= outer[3] + tolerance
    )


class _WindowsHookSession:
    """Low-level hooks that ignore injected events and record no key stroking."""

    def __init__(self, port: _WindowsPort, controller: StopController) -> None:
        self.port = port
        self.controller = controller
        self.ready = threading.Event()
        self.stopping = threading.Event()
        self.error = ""
        self.keyboard_hook = None
        self.mouse_hook = None
        self.thread = threading.Thread(target=self._run, daemon=True, name="ultron-pilot-stop-hooks")
        self.keyboard_callback = HOOKPROC(self._keyboard)
        self.mouse_callback = HOOKPROC(self._mouse)

    def start(self) -> None:
        self.port.mark_pointer(self.controller)
        self.thread.start()
        if not self.ready.wait(5) or self.error:
            message = self.error or "Windows Stop hooks did not initialize; no input was performed."
            try:
                self.stop()
            except PilotError:
                message = "Windows Stop hooks did not initialize or unload cleanly; no further input will be started."
            self.controller.fail_hooks(message)
            raise PilotError(message, 409)

    def _call_next(self, code: int, message: int, pointer: int) -> int:
        try:
            return self.port.call_next(code, message, pointer)
        except Exception:
            self.controller.fail_hooks("Pilot Stop hook dispatch failed; no further input will be started.")
            return 0

    def _keyboard(self, code: int, message: int, pointer: int) -> int:
        try:
            if code == 0 and message in {0x0100, 0x0104}:
                if not pointer:
                    raise ValueError("missing keyboard hook data")
                info = KBDLLHOOKSTRUCT.from_address(pointer)
                if not info.flags & 0x10 and info.vkCode == 0x1B:  # LLKHF_INJECTED
                    self.controller.escape_pressed()
        except Exception:
            self.controller.fail_hooks("Pilot keyboard Stop hook data was invalid; no further input will be started.")
        return self._call_next(code, message, pointer)

    def _mouse(self, code: int, message: int, pointer: int) -> int:
        try:
            if code == 0 and message == 0x0200:
                if not pointer:
                    raise ValueError("missing mouse hook data")
                info = MSLLHOOKSTRUCT.from_address(pointer)
                if not info.flags & 0x01:  # LLMHF_INJECTED
                    self.controller.pointer_moved(info.pt.x, info.pt.y)
        except Exception:
            self.controller.fail_hooks("Pilot mouse Stop hook data was invalid; no further input will be started.")
        return self._call_next(code, message, pointer)

    def _run(self) -> None:
        user32 = self.port.user32
        module = self.port.module
        try:
            try:
                self.keyboard_hook = user32.SetWindowsHookExW(13, self.keyboard_callback, module, 0)
                self.mouse_hook = user32.SetWindowsHookExW(14, self.mouse_callback, module, 0)
                if not self.keyboard_hook or not self.mouse_hook:
                    self.error = "Windows rejected the global Stop hooks; no input was performed."
            except Exception:
                self.error = "Windows Stop hooks are unavailable; no input was performed."
            if self.error:
                self.ready.set()
                return
            self.ready.set()
            message = w.MSG()
            while True:
                result = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                if result in {-1, 0}:
                    break
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        except Exception:
            self.error = "Pilot Stop hooks exited unexpectedly; no further input will be started."
            self.controller.fail_hooks(self.error)
            self.ready.set()
        finally:
            for hook in (self.keyboard_hook, self.mouse_hook):
                if hook:
                    try:
                        if not user32.UnhookWindowsHookEx(hook):
                            raise OSError("UnhookWindowsHookEx failed")
                    except Exception:
                        self.error = "Pilot Stop hooks could not be removed cleanly; no further input will be started."
                        self.controller.fail_hooks(self.error)
            self.keyboard_hook = None
            self.mouse_hook = None
            if not self.stopping.is_set() and not self.error:
                self.controller.fail_hooks("Pilot Stop hooks exited unexpectedly; no further input will be started.")

    def stop(self) -> None:
        self.stopping.set()
        if self.thread.is_alive():
            self.port.user32.PostThreadMessageW(self.thread.ident, 0x0012, 0, 0)
            self.thread.join(5)
        if self.thread.is_alive():
            raise PilotError("Windows Stop hooks did not unload; do not start another Pilot run.", 409)
        if self.error:
            raise PilotError(self.error, 409)


class _WindowsPort:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        type_delay_seconds: float = TYPE_DELAY_SECONDS,
    ) -> None:
        if not 0 <= type_delay_seconds <= 0.1:
            raise ValueError("Pilot typing delay must be between 0 and 100 ms.")
        self._clock = clock
        self._sleep = sleep
        self._type_delay_seconds = type_delay_seconds
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.user32.GetForegroundWindow.argtypes = []
        self.user32.GetForegroundWindow.restype = w.HWND
        self.user32.CallNextHookEx.argtypes = [w.HHOOK, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t]
        self.user32.CallNextHookEx.restype = ctypes.c_ssize_t
        self.user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        self.user32.GetSystemMetrics.restype = ctypes.c_int
        self.user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, w.HMODULE, DWORD]
        self.user32.SetWindowsHookExW.restype = w.HHOOK
        self.user32.UnhookWindowsHookEx.argtypes = [w.HHOOK]
        self.user32.UnhookWindowsHookEx.restype = LONG
        self.user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        self.user32.GetCursorPos.restype = LONG
        self.user32.SendInput.argtypes = [DWORD, ctypes.POINTER(INPUT), ctypes.c_int]
        self.user32.SendInput.restype = DWORD
        self.user32.PostThreadMessageW.argtypes = [DWORD, DWORD, ctypes.c_size_t, ctypes.c_ssize_t]
        self.user32.PostThreadMessageW.restype = LONG
        self.user32.GetMessageW.argtypes = [ctypes.POINTER(w.MSG), w.HWND, DWORD, DWORD]
        self.user32.GetMessageW.restype = LONG
        self.user32.TranslateMessage.argtypes = [ctypes.POINTER(w.MSG)]
        self.user32.TranslateMessage.restype = LONG
        self.user32.DispatchMessageW.argtypes = [ctypes.POINTER(w.MSG)]
        self.user32.DispatchMessageW.restype = ctypes.c_ssize_t
        self.kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        self.kernel32.GetModuleHandleW.restype = w.HMODULE
        self.module = self.kernel32.GetModuleHandleW(None)

    def ensure_foreground(self, handle: int) -> None:
        if int(self.user32.GetForegroundWindow() or 0) != handle:
            raise PilotError("The approved window is not foreground; no input was performed. Bring it forward and inspect again.", 409)

    def mark_pointer(self, controller: StopController) -> None:
        point = POINT()
        if not self.user32.GetCursorPos(ctypes.byref(point)):
            raise PilotError("The pointer position is unavailable; no input was performed.", 409)
        controller.mark_pointer(point.x, point.y)

    def call_next(self, code: int, message: int, pointer: int) -> int:
        return int(self.user32.CallNextHookEx(None, code, message, pointer) or 0)

    def start_hooks(self, controller: StopController) -> _WindowsHookSession:
        session = _WindowsHookSession(self, controller)
        session.start()
        return session

    def stop_hooks(self, session: _WindowsHookSession) -> None:
        session.stop()

    def _send(self, inputs: list[INPUT], handle: int) -> None:
        if not inputs:
            return
        # SendInput targets the foreground window, not a HWND. Check as close as
        # possible to every batch and fail closed if focus changed during it.
        self.ensure_foreground(handle)
        array = (INPUT * len(inputs))(*inputs)
        sent = self.user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT))
        if sent != len(inputs):
            attempted = sent > 0
            message = (
                "Windows accepted only part of the input sequence; the outcome is uncertain."
                if attempted
                else "Windows rejected the input sequence before any input was performed."
            )
            raise PilotError(message, 422, input_attempted=attempted)
        try:
            self.ensure_foreground(handle)
        except PilotError as exc:
            raise PilotError(
                "The approved window lost foreground during input; the outcome is uncertain.",
                409,
                input_attempted=True,
            ) from exc

    def click(self, x: int, y: int, handle: int) -> None:
        left = self.user32.GetSystemMetrics(76)
        top = self.user32.GetSystemMetrics(77)
        width = self.user32.GetSystemMetrics(78)
        height = self.user32.GetSystemMetrics(79)
        if width <= 1 or height <= 1:
            raise PilotError("Windows screen metrics are unavailable; no click was performed.", 409)
        dx = round((x - left) * 65535 / (width - 1))
        dy = round((y - top) * 65535 / (height - 1))
        if not (0 <= dx <= 65535 and 0 <= dy <= 65535):
            raise PilotError("The target is outside the Windows virtual screen; no click was performed.", 409)

        def mouse(flags: int, x_value: int = 0, y_value: int = 0) -> INPUT:
            return INPUT(type=0, union=INPUTUNION(mi=MOUSEINPUT(x_value, y_value, 0, flags, 0, 0)))

        self._send([
            mouse(0x0001 | 0x4000 | 0x8000, dx, dy),
            mouse(0x0002),
            mouse(0x0004),
        ], handle)

    def press(self, keys: str, handle: int) -> None:
        normalized = "".join(keys.lower().split())
        if normalized not in SUPPORTED_KEYS:
            raise PilotError("The key combination is not allowlisted; no input was performed.", 400)
        try:
            virtual_keys = [_VK[key] for key in normalized.split("+")]
        except KeyError as exc:
            raise PilotError("The key combination is not supported; no input was performed.", 400) from exc

        def key(vk: int, flags: int = 0) -> INPUT:
            return INPUT(type=1, union=INPUTUNION(ki=KEYBDINPUT(vk, 0, flags, 0, 0)))

        self._send([*(key(vk) for vk in virtual_keys), *(key(vk, 0x0002) for vk in reversed(virtual_keys))], handle)

    def _typing_stopped(self, controller: StopController, attempted: bool) -> None:
        if controller.snapshot()["stopped"]:
            raise PilotError(
                "Pilot stopped during typing; the outcome is uncertain.",
                403,
                input_attempted=attempted,
            )

    def _pause_typing(self, controller: StopController, attempted: bool) -> None:
        delay = getattr(self, "_type_delay_seconds", TYPE_DELAY_SECONDS)
        clock = getattr(self, "_clock", time.monotonic)
        sleep = getattr(self, "_sleep", time.sleep)
        deadline = clock() + delay
        while True:
            self._typing_stopped(controller, attempted)
            remaining = deadline - clock()
            if remaining <= 0:
                return
            sleep(min(TYPE_PAUSE_SLICE_SECONDS, remaining))

    def type_text(self, text: str, controller: StopController, handle: int) -> None:
        if (
            not isinstance(text, str)
            or not 1 <= len(text) <= MAX_TYPE_CHARS
            or any(
                (ord(character) < 32 and character != "\n")
                or ord(character) == 127
                or 0xD800 <= ord(character) <= 0xDFFF
                for character in text
            )
        ):
            raise PilotError("Typed text failed validation; no input was performed.", 400)
        attempted = False
        try:
            lines = text.split("\n")
            for line_index, line in enumerate(lines):
                for character_index, character in enumerate(line):
                    self._typing_stopped(controller, attempted)
                    encoded = character.encode("utf-16-le")
                    units = [
                        int.from_bytes(encoded[index:index + 2], "little")
                        for index in range(0, len(encoded), 2)
                    ]
                    inputs = [
                        INPUT(type=1, union=INPUTUNION(ki=KEYBDINPUT(0, unit, flags, 0, 0)))
                        for unit in units
                        for flags in (0x0004, 0x0004 | 0x0002)
                    ]
                    self._send(inputs, handle)
                    attempted = True
                    more_characters = character_index + 1 < len(line)
                    more_lines = line_index + 1 < len(lines)
                    if more_characters or more_lines:
                        self._pause_typing(controller, attempted)
                if line_index + 1 < len(lines):
                    # A reviewed escaped newline is an actual Enter keypress. The
                    # public plan explicitly warns that Enter may submit a form.
                    self._typing_stopped(controller, attempted)
                    self.press("enter", handle)
                    attempted = True
                    if line_index + 2 < len(lines) or lines[-1]:
                        self._pause_typing(controller, attempted)
        except PilotError as exc:
            if attempted:
                exc.input_attempted = True
            raise


class WindowsInputDriver:
    """Resolve fresh UIA targets, then delegate bounded input to the Windows port."""

    def __init__(
        self,
        *,
        platform_system: Callable[[], str] = platform.system,
        uia_loader: Callable[[], Any] | None = None,
        port: Any | None = None,
    ) -> None:
        self._platform_system = platform_system
        self._uia_loader = uia_loader
        if platform_system() != "Windows":
            raise PilotError("Real Pilot input requires Windows; no input was performed.", 409)
        self.port = port or _WindowsPort()

    def _load_uia(self) -> Any:
        try:
            if self._uia_loader:
                return self._uia_loader()
            if importlib.util.find_spec("uiautomation") is None:
                raise PilotError("The Windows UIA dependency is unavailable; no input was performed.", 409)
            return importlib.import_module("uiautomation")
        except PilotError:
            raise
        except Exception as exc:
            raise PilotError("Windows UIA is unavailable; no input was performed.", 409) from exc

    @contextmanager
    def _with_uia(self) -> Iterator[Any]:
        auto = self._load_uia()
        # Do not wrap exceptions raised by the yield body: after SendInput starts,
        # they may represent partial input and must retain that uncertainty.
        initializer = getattr(auto, "UIAutomationInitializerInThread", None)
        if initializer:
            with initializer():
                yield auto
        else:
            yield auto

    @contextmanager
    def hook_session(self, controller: StopController) -> Iterator[None]:
        if controller.snapshot()["stopped"]:
            raise PilotError("Pilot is stopped; no input was performed.", 403)
        session = self.port.start_hooks(controller)
        controller.set_hooks_installed(True)
        try:
            yield
        finally:
            try:
                self.port.stop_hooks(session)
            except Exception as exc:
                controller.fail_hooks("Pilot Stop hooks could not be removed; no further input will be started.")
                if isinstance(exc, PilotError):
                    raise
                raise PilotError("Pilot Stop hooks could not be removed; no further input will be started.", 409) from exc
            else:
                controller.set_hooks_installed(False)

    def _window(self, auto: Any, expected: dict[str, Any]) -> tuple[Any, int]:
        handle = int(expected["handle"])
        title = safe_text(expected.get("title"), 160)
        try:
            children = auto.GetRootControl().GetChildren()
        except Exception as exc:
            raise PilotError("The approved window could not be freshly enumerated; no input was performed.", 409) from exc
        for raw in children[:MAX_WINDOW_SCAN]:
            try:
                if int(getattr(raw, "NativeWindowHandle", 0) or 0) != handle:
                    continue
                if safe_text(getattr(raw, "ControlTypeName", ""), 60) != "WindowControl":
                    break
                if bool(getattr(raw, "IsOffscreen", False)):
                    break
                if safe_text(getattr(raw, "Name", ""), 160) != title:
                    break
                self.port.ensure_foreground(handle)
                return raw, handle
            except PilotError:
                raise
            except Exception:
                break
        raise PilotError("The approved window changed or is no longer available; no input was performed.", 409)

    def _fresh_element(self, auto: Any, window: Any, locator: dict[str, Any]) -> Any:
        if locator.get("sensitive"):
            raise PilotError("Sensitive controls are hard-blocked; no input was performed.", 403)
        wanted = (
            safe_text(locator.get("automation_id"), 120),
            safe_text(locator.get("name"), 120),
            safe_text(locator.get("control_type"), 60),
        )
        matches = []
        visited = 0
        try:
            iterator = iter(auto.WalkControl(window, maxDepth=MAX_DEPTH))
        except Exception as exc:
            raise PilotError("The fresh UIA walk could not be started; no input was performed.", 409) from exc
        while visited < MAX_VISITED:
            try:
                raw = next(iterator)
            except StopIteration:
                break
            except Exception as exc:
                raise PilotError("The fresh UIA walk ended early; no input was performed.", 409) from exc
            visited += 1
            try:
                if bool(getattr(raw, "IsOffscreen", False)):
                    continue
                candidate = (
                    safe_text(getattr(raw, "AutomationId", ""), 120),
                    safe_text(getattr(raw, "Name", ""), 120),
                    safe_text(getattr(raw, "ControlTypeName", ""), 60),
                )
                if candidate != wanted:
                    continue
                if bool(getattr(raw, "IsPassword", False)) or is_sensitive_field(candidate[1]):
                    raise PilotError("The target became sensitive; no input was performed.", 403)
                matches.append(raw)
            except PilotError:
                raise
            except Exception as exc:
                raise PilotError("A fresh target could not be validated; no input was performed.", 409) from exc
        else:
            raise PilotError("The fresh UIA walk reached its safety bound; no input was performed.", 409)
        if len(matches) != 1:
            raise PilotError("The target changed or is ambiguous in the fresh window; inspect again. No input was performed.", 409)
        return matches[0]

    def execute_action(
        self,
        arguments: dict[str, Any],
        public: dict[str, Any],
        snapshot: dict[str, Any],
        controller: StopController,
    ) -> None:
        command = public.get("command")
        if command not in AUTONOMOUS_INPUT_COMMANDS:
            raise PilotError("Unsupported input command; no input was performed.", 400)
        text = arguments.get("text") if command == "type" else None
        if command == "type" and (
            not isinstance(text, str)
            or not 1 <= len(text) <= MAX_TYPE_CHARS
            or any(
                (ord(character) < 32 and character != "\n")
                or ord(character) == 127
                or 0xD800 <= ord(character) <= 0xDFFF
                for character in text
            )
        ):
            raise PilotError("Typed text failed validation; no input was performed.", 400)
        if command == "type" and contains_likely_secret(str(text)):
            raise PilotError("Likely sensitive text is hard-blocked; no input was performed.", 403)
        if controller.snapshot()["stopped"]:
            raise PilotError("Pilot is stopped; no input was performed.", 403)
        with self._with_uia() as auto:
            expected_window = snapshot.get("window") or {}

            def fresh_element() -> tuple[Any, int, tuple[float, ...]]:
                window, handle = self._window(auto, expected_window)
                window_rect = _rectangle(window, label="window")
                element_id = arguments.get("element_id")
                locators = snapshot.get("execution_elements") or []
                if not isinstance(element_id, int) or isinstance(element_id, bool) or not 1 <= element_id <= len(locators):
                    raise PilotError("The reviewed element is unavailable; no input was performed.", 409)
                locator = locators[element_id - 1]
                if locator.get("id") != element_id:
                    raise PilotError("The reviewed element locator is inconsistent; no input was performed.", 409)
                raw = self._fresh_element(auto, window, locator)
                element_rect = _rectangle(raw, label="element")
                if not _inside(element_rect, window_rect):
                    raise PilotError("The fresh element is outside the approved window; no input was performed.", 409)
                return raw, handle, element_rect

            if command == "press":
                window, handle = self._window(auto, expected_window)
                _rectangle(window, label="window")
                self.port.ensure_foreground(handle)
                self.port.press(str(arguments["keys"]), handle)
            else:
                _, handle, element_rect = fresh_element()
                x = round((element_rect[0] + element_rect[2]) / 2)
                y = round((element_rect[1] + element_rect[3]) / 2)
                self.port.ensure_foreground(handle)
                if controller.snapshot()["stopped"]:
                    raise PilotError("Pilot stopped before input; no further action was attempted.", 403)
                click_started = False
                try:
                    click_started = True
                    self.port.click(x, y, handle)
                    if command == "type":
                        assert isinstance(text, str)
                        if controller.snapshot()["stopped"]:
                            raise PilotError("Pilot stopped after the focusing click; the outcome is uncertain.", 403, input_attempted=True)
                        # Clicking can change focus or replace the control. Revalidate
                        # both the exact window and target before typing any text.
                        _, handle, _ = fresh_element()
                        self.port.ensure_foreground(handle)
                        if controller.snapshot()["stopped"]:
                            raise PilotError("Pilot stopped before typing; the focusing click may have occurred.", 403, input_attempted=True)
                        self.port.type_text(text, controller, handle)
                except PilotError as exc:
                    if click_started:
                        exc.input_attempted = True
                    raise
            if controller.snapshot()["stopped"]:
                raise PilotError("Pilot stopped during input; the outcome is uncertain.", 403, input_attempted=True)
