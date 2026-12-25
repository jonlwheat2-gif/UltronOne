from __future__ import annotations

import ctypes
from contextlib import contextmanager
import json
from typing import Any

import pytest

from backend.desktop.pilot import PilotService
from backend.desktop.pilot_input import (
    DWORD,
    INPUT,
    KBDLLHOOKSTRUCT,
    LONG,
    MSLLHOOKSTRUCT,
    POINT,
    SUPPORTED_KEYS,
    WindowsInputDriver,
    _VK,
    _WindowsHookSession,
    _WindowsPort,
)
from backend.desktop.pilot_safety import PilotError, StopController


class Rect:
    def __init__(self, left: float, top: float, right: float, bottom: float) -> None:
        self.left = left
        self.top = top
        self.right = right
        self.bottom = bottom


class Control:
    def __init__(
        self,
        name: str,
        kind: str,
        rect: Rect,
        *,
        handle: int = 0,
        automation_id: str | None = None,
        password: bool = False,
        offscreen: bool = False,
        children=None,
    ) -> None:
        self.Name = name
        self.ControlTypeName = kind
        self.NativeWindowHandle = handle
        self.AutomationId = automation_id if automation_id is not None else name.replace(" ", "")
        self.IsPassword = password
        self.IsOffscreen = offscreen
        self.BoundingRectangle = rect
        self.children = children or []


class Root:
    def __init__(self, windows) -> None:
        self.windows = windows

    def GetChildren(self):
        return self.windows


class UIA:
    def __init__(self) -> None:
        self.one = Control("One", "ButtonControl", Rect(10, 10, 110, 40))
        self.input = Control("Input", "EditControl", Rect(10, 50, 310, 90))
        self.window = Control("Calculator", "WindowControl", Rect(0, 0, 800, 600), handle=1001, children=[self.one, self.input])
        self.root = Root([self.window])

    def GetRootControl(self):
        return self.root

    def WalkControl(self, window, maxDepth=12):
        def walk(control, depth=0):
            yield control
            if depth < maxDepth:
                for child in control.children:
                    yield from walk(child, depth + 1)
        return walk(window)

    @contextmanager
    def UIAutomationInitializerInThread(self):
        yield


class Port:
    def __init__(self) -> None:
        self.foreground = 1001
        self.clicks: list[tuple[int, int]] = []
        self.click_handles: list[int] = []
        self.texts: list[str] = []
        self.text_handles: list[int] = []
        self.presses: list[str] = []
        self.press_handles: list[int] = []
        self.hook_events: list[str] = []
        self.foreground_checks = 0

    def ensure_foreground(self, handle: int) -> None:
        self.foreground_checks += 1
        if handle != self.foreground:
            raise PilotError("not foreground", 409)

    def click(self, x: int, y: int, handle: int) -> None:
        self.clicks.append((x, y))
        self.click_handles.append(handle)

    def type_text(self, text: str, controller: StopController, handle: int) -> None:
        self.texts.append(text)
        self.text_handles.append(handle)

    def press(self, keys: str, handle: int) -> None:
        self.presses.append(keys)
        self.press_handles.append(handle)

    def start_hooks(self, controller):
        self.hook_events.append("start")
        return object()

    def stop_hooks(self, session) -> None:
        self.hook_events.append("stop")

    def call_next(self, code, message, pointer) -> int:
        return 0


def snapshot() -> dict[str, Any]:
    return {
        "window": {"handle": "1001", "title": "Calculator"},
        "execution_elements": [
            {"id": 1, "automation_id": "One", "name": "One", "control_type": "ButtonControl", "sensitive": False},
            {"id": 2, "automation_id": "Input", "name": "Input", "control_type": "EditControl", "sensitive": False},
        ],
    }


def controller() -> StopController:
    result = StopController(clock=lambda: 100.0)
    result.arm()
    return result


def make_driver() -> tuple[WindowsInputDriver, UIA, Port]:
    uia = UIA()
    port = Port()
    driver = WindowsInputDriver(platform_system=lambda: "Windows", uia_loader=lambda: uia, port=port)
    return driver, uia, port


def testFreshClickTypePressAndHookLifecycle() -> None:
    driver, uia, port = make_driver()
    stop = controller()
    with driver.hook_session(stop):
        driver.execute_action({"element_id": 1}, {"command": "click"}, snapshot(), stop)
        driver.execute_action({"element_id": 2, "text": "12+30="}, {"command": "type"}, snapshot(), stop)
        driver.execute_action({"keys": "ctrl+t"}, {"command": "press"}, snapshot(), stop)
    assert port.clicks == [(60, 25), (160, 70)]
    assert port.texts == ["12+30="]
    assert port.presses == ["ctrl+t"]
    assert port.click_handles == [1001, 1001]
    assert port.text_handles == [1001]
    assert port.press_handles == [1001]
    assert port.hook_events == ["start", "stop"]
    assert port.foreground_checks >= 6


def testSensitiveTextIsRejectedBeforeFocusingClick() -> None:
    driver, uia, port = make_driver()
    with pytest.raises(PilotError, match="sensitive"):
        driver.execute_action(
            {"element_id": 2, "text": "card=4111111111111111"},
            {"command": "type"}, snapshot(), controller(),
        )
    assert port.clicks == []
    assert port.texts == []


def testInvalidTypedTextIsRejectedBeforeAnyClick() -> None:
    for text in ("line\rbreak", "\ud800"):
        driver, _, port = make_driver()
        with pytest.raises(PilotError, match="failed validation"):
            driver.execute_action(
                {"element_id": 2, "text": text},
                {"command": "type"}, snapshot(), controller(),
            )
        assert port.clicks == []
        assert port.texts == []


def testReviewedMultilineTextReachesTheSameExactTarget() -> None:
    driver, _, port = make_driver()
    driver.execute_action(
        {"element_id": 2, "text": "line\nbreak"},
        {"command": "type"}, snapshot(), controller(),
    )
    assert port.texts == ["line\nbreak"]
    assert port.text_handles == [1001]
    assert len(port.clicks) == 1


@pytest.mark.parametrize(("mutation", "message"), [
    ("replace", "target changed"),
    ("sensitive", "sensitive"),
    ("foreground", "not foreground"),
])
def testTargetChangeAfterFocusingClickPreventsTypingAndMarksUncertainty(mutation: str, message: str) -> None:
    driver, uia, port = make_driver()
    original_click = port.click

    def click_then_change_target(x: int, y: int, handle: int) -> None:
        original_click(x, y, handle)
        if mutation == "replace":
            uia.input.AutomationId = "Replacement"
        elif mutation == "sensitive":
            uia.input.IsPassword = True
        else:
            port.foreground = 9999

    port.click = click_then_change_target  # type: ignore[method-assign]
    with pytest.raises(PilotError, match=message) as error:
        driver.execute_action(
            {"element_id": 2, "text": "do not type"},
            {"command": "type"}, snapshot(), controller(),
        )
    assert error.value.input_attempted is True
    assert len(port.clicks) == 1
    assert port.texts == []


def testWindowForegroundTitleAndFreshTargetChangesFailClosed() -> None:
    driver, uia, port = make_driver()
    changed = snapshot()
    changed["window"]["title"] = "Changed"
    with pytest.raises(PilotError, match="window changed"):
        driver.execute_action({"element_id": 1}, {"command": "click"}, changed, controller())

    port.foreground = 9999
    with pytest.raises(PilotError, match="not foreground"):
        driver.execute_action({"element_id": 1}, {"command": "click"}, snapshot(), controller())
    port.foreground = 1001

    uia.window.children.append(Control("One", "ButtonControl", Rect(200, 10, 300, 40)))
    with pytest.raises(PilotError, match="ambiguous"):
        driver.execute_action({"element_id": 1}, {"command": "click"}, snapshot(), controller())
    assert port.clicks == []


def testFreshPasswordAndOutsideRectangleAreHardBlocks() -> None:
    driver, uia, port = make_driver()
    uia.one.IsPassword = True
    with pytest.raises(PilotError, match="sensitive"):
        driver.execute_action({"element_id": 1}, {"command": "click"}, snapshot(), controller())
    uia.one.IsPassword = False
    uia.one.BoundingRectangle = Rect(900, 900, 1000, 950)
    with pytest.raises(PilotError, match="outside"):
        driver.execute_action({"element_id": 1}, {"command": "click"}, snapshot(), controller())
    assert port.clicks == []


def testPrivateLocatorsNeverAppearInPublicInspection() -> None:
    uia = UIA()
    service = PilotService(platform_system=lambda: "Windows", uia_loader=lambda: uia)
    generation = service.generation
    public = service.inspect_window(handle="1001", title="Calculator", include_text=False, generation=generation)
    serialized = json.dumps(public)
    assert "execution_elements" not in serialized
    assert "AutomationId" not in serialized
    assert "BoundingRectangle" not in serialized
    private = service.execution_snapshot(public["snapshot_id"], generation)
    assert private["execution_elements"][0]["automation_id"] == "One"
    assert "rect" not in json.dumps(private["execution_elements"]).lower()


def testHookCallbacksIgnoreInjectedInputAndDetectPhysicalStop() -> None:
    port = Port()
    stop = controller()
    hooks = _WindowsHookSession(port, stop)  # type: ignore[arg-type]
    keyboard = KBDLLHOOKSTRUCT(vkCode=0x1B, scanCode=0, flags=0x10, time=0, dwExtraInfo=0)
    pointer = ctypes.addressof(keyboard)
    hooks._keyboard(0, 0x0100, pointer)
    assert stop.snapshot()["stopped"] is False
    keyboard.flags = 0
    hooks._keyboard(0, 0x0100, pointer)
    hooks._keyboard(0, 0x0100, pointer)
    assert "double-Esc" in stop.snapshot()["reason"]

    mouse_stop = controller()
    mouse_stop.mark_pointer(0, 0)  # start() records this before installing hooks.
    mouse_hooks = _WindowsHookSession(port, mouse_stop)  # type: ignore[arg-type]
    mouse = MSLLHOOKSTRUCT()
    mouse.pt.x = 0
    mouse.pt.y = 0
    mouse.flags = 1
    mouse_pointer = ctypes.addressof(mouse)
    mouse_hooks._mouse(0, 0x0200, mouse_pointer)
    assert mouse_stop.snapshot()["stopped"] is False
    mouse.flags = 0
    mouse_hooks._mouse(0, 0x0200, mouse_pointer)
    assert mouse_stop.snapshot()["stopped"] is False
    mouse.pt.x = 41
    mouse_hooks._mouse(0, 0x0200, mouse_pointer)
    assert "mouse movement" in mouse_stop.snapshot()["reason"]


def testPartialHookInitializationUnhooksAlreadyInstalledHandle() -> None:
    class PartialUser32:
        def __init__(self) -> None:
            self.unhooked = []

        def SetWindowsHookExW(self, kind, callback, module, thread):
            return 11 if kind == 13 else 0

        def UnhookWindowsHookEx(self, handle) -> int:
            self.unhooked.append(handle)
            return 1

    port = Port()
    port.user32 = PartialUser32()
    port.module = 123
    stop = controller()
    hooks = _WindowsHookSession(port, stop)  # type: ignore[arg-type]
    hooks._run()
    assert hooks.ready.is_set()
    assert "rejected" in hooks.error
    assert port.user32.unhooked == [11]
    assert hooks.keyboard_hook is None
    assert hooks.mouse_hook is None


def testMalformedHookDataLatchesRestartRequiredFault() -> None:
    stop = controller()
    hooks = _WindowsHookSession(Port(), stop)  # type: ignore[arg-type]
    hooks._mouse(0, 0x0200, 0)
    assert stop.snapshot()["stopped"] is True
    assert stop.snapshot()["global_input_hooks_failed"] is True
    stop.reset()
    stop.arm()
    assert stop.snapshot()["stopped"] is True
    assert stop.snapshot()["global_input_hooks_failed"] is True
    assert "invalid" in stop.snapshot()["reason"]


def testAllowlistedKeysHaveMappings() -> None:
    for combination in SUPPORTED_KEYS:
        assert all(key in _VK for key in combination.split("+")), combination


class Metrics:
    def GetSystemMetrics(self, index: int) -> int:
        return {76: 0, 77: 0, 78: 800, 79: 600}[index]

    def GetForegroundWindow(self) -> int:
        return 1001


class SendPort(_WindowsPort):
    def __init__(self) -> None:
        self.user32 = Metrics()
        self.sent = []
        self.handles = []
        self.now = 0.0
        self._clock = lambda: self.now
        self._sleep = self._advance
        self._type_delay_seconds = 0.02

    def _advance(self, seconds: float) -> None:
        self.now += seconds

    def _send(self, inputs, handle: int) -> None:
        self.sent.append(inputs)
        self.handles.append(handle)


def testSendInputMouseKeyboardAndUnicodeStructures() -> None:
    port = SendPort()
    _WindowsPort.click(port, 60, 25, 1001)  # type: ignore[arg-type]
    assert len(port.sent[0]) == 3
    move = port.sent[0][0]
    assert move.union.mi.dwFlags == 0x0001 | 0x4000 | 0x8000
    assert 0 <= move.union.mi.dx <= 65535
    assert 0 <= move.union.mi.dy <= 65535

    _WindowsPort.press(port, "ctrl+t", 1001)  # type: ignore[arg-type]
    keys = [item.union.ki.wVk for item in port.sent[1]]
    assert keys == [0x11, 0x54, 0x54, 0x11]

    _WindowsPort.type_text(port, "A", controller(), 1001)  # type: ignore[arg-type]
    unicode_inputs = port.sent[2]
    assert [item.union.ki.wScan for item in unicode_inputs] == [65, 65]
    assert [item.union.ki.dwFlags for item in unicode_inputs] == [0x0004, 0x0006]
    assert port.handles == [1001, 1001, 1001]


class SendUser32(Metrics):
    def __init__(self, result: int, *, foreground_after: int | None = None) -> None:
        self.result = result
        self.foreground = 1001
        self.foreground_after = foreground_after
        self.calls = []

    def GetForegroundWindow(self) -> int:
        return self.foreground

    def SendInput(self, count: int, inputs, size: int) -> int:
        self.calls.append((count, size))
        if self.foreground_after is not None:
            self.foreground = self.foreground_after
        return self.result


def native_port(user32: SendUser32) -> _WindowsPort:
    port = object.__new__(_WindowsPort)
    port.user32 = user32
    return port


def testSendInputFailsClosedBeforeDuringAndAfterSending() -> None:
    inputs = [INPUT(), INPUT()]
    user32 = SendUser32(2)
    user32.foreground = 9999
    with pytest.raises(PilotError, match="not foreground") as before:
        _WindowsPort._send(native_port(user32), inputs, 1001)
    assert before.value.input_attempted is False
    assert user32.calls == []

    user32 = SendUser32(0)
    with pytest.raises(PilotError, match="before any input") as zero:
        _WindowsPort._send(native_port(user32), inputs, 1001)
    assert zero.value.input_attempted is False

    user32 = SendUser32(1)
    with pytest.raises(PilotError, match="only part") as partial:
        _WindowsPort._send(native_port(user32), inputs, 1001)
    assert partial.value.input_attempted is True

    user32 = SendUser32(2, foreground_after=9999)
    with pytest.raises(PilotError, match="lost foreground") as during:
        _WindowsPort._send(native_port(user32), inputs, 1001)
    assert during.value.input_attempted is True
    assert user32.calls == [(2, ctypes.sizeof(INPUT))]


def testNormalizedMouseBoundsAndUnicodeSurrogatePairs() -> None:
    port = SendPort()
    with pytest.raises(PilotError, match="outside the Windows virtual screen"):
        _WindowsPort.click(port, 900, 25, 1001)  # type: ignore[arg-type]
    assert port.sent == []

    _WindowsPort.type_text(port, "A😀", controller(), 1001)  # type: ignore[arg-type]
    units = [item for batch in port.sent for item in batch]
    assert [item.union.ki.wScan for item in units] == [65, 65, 0xD83D, 0xD83D, 0xDE00, 0xDE00]
    assert [item.union.ki.dwFlags for item in units] == [0x0004, 0x0006] * 3


def testMultilineTypingSendsReviewedEnterWithPacing() -> None:
    port = SendPort()
    _WindowsPort.type_text(port, "A\nB", controller(), 1001)  # type: ignore[arg-type]
    assert len(port.sent) == 3
    assert [item.union.ki.wScan for item in port.sent[0]] == [65, 65]
    assert [item.union.ki.wVk for item in port.sent[1]] == [0x0D, 0x0D]
    assert [item.union.ki.wScan for item in port.sent[2]] == [66, 66]
    assert port.now == pytest.approx(0.04)
    assert port.handles == [1001, 1001, 1001]


def testTypingStopDuringPacePreventsFurtherInputAndMarksUncertainty() -> None:
    port = SendPort()
    stop = controller()
    advance = port._sleep

    def stop_during_pause(seconds: float) -> None:
        advance(seconds)
        stop.stop("Test Stop")

    port._sleep = stop_during_pause
    with pytest.raises(PilotError, match="stopped during typing") as error:
        _WindowsPort.type_text(port, "AB", stop, 1001)  # type: ignore[arg-type]
    assert error.value.input_attempted is True
    assert len(port.sent) == 1
    assert [item.union.ki.wScan for item in port.sent[0]] == [65, 65]

    untouched = SendPort()
    stopped = controller()
    stopped.stop("Test Stop")
    with pytest.raises(PilotError) as before:
        _WindowsPort.type_text(untouched, "A", stopped, 1001)  # type: ignore[arg-type]
    assert before.value.input_attempted is False
    assert untouched.sent == []


def testWindowsAbiStructuresUseFixedWidthLayout() -> None:
    assert ctypes.sizeof(DWORD) == 4
    assert ctypes.sizeof(LONG) == 4
    assert ctypes.sizeof(POINT) == 8
    pointer_size = ctypes.sizeof(ctypes.c_size_t)
    assert ctypes.sizeof(INPUT) == (40 if pointer_size == 8 else 28)
    assert ctypes.sizeof(KBDLLHOOKSTRUCT) == (24 if pointer_size == 8 else 20)
    assert ctypes.sizeof(MSLLHOOKSTRUCT) == (32 if pointer_size == 8 else 24)


def testNonWindowsDriverCannotBeConstructed() -> None:
    with pytest.raises(PilotError, match="requires Windows"):
        WindowsInputDriver(platform_system=lambda: "Linux", port=Port())
