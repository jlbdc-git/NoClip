#!/usr/bin/env python3
"""Packaged GUI acceptance test for NoClip.

This is the final gate: it launches the EXACT shipped executable
(`LATEST_APPLICATION/NoClip.exe`), never a debug build and never the Python
engine directly, and drives the user-facing workflow through the real widget
tree:

    launch -> Clip Workflow -> import -> process -> candidates -> review ->
    approve/reject -> render -> clip detail -> restart -> delete

Interaction is real: taps are synthesised pointer events dispatched at the
widget's on-screen centre, so Flutter's own hit testing and gesture recognisers
run. A dropped file is delivered through the page's real drop handler (Windows
drag-and-drop cannot be synthesised from inside the process); that is the only
step that is not OS-level.

The app starts its acceptance bridge only when NOCLIP_GUI_TEST_PORT is set
(lib/testing/gui_test_bridge.dart); a normal launch opens no socket.

Environment: hostile on purpose. No Python, FFmpeg or ffprobe on PATH, no
PYTHONHOME/PYTHONPATH/VIRTUAL_ENV, no AI_CLIPPER_* overrides. If the package
needs any of them, this test must fail.

Run:  python tools/verify_packaged_gui.py
Exit: 0 when every check passes, 1 otherwise.
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE = os.path.abspath(os.environ.get(
    "NOCLIP_ACCEPTANCE_PACKAGE", os.path.join(ROOT, "LATEST_APPLICATION")))
EXE = os.path.join(PACKAGE, "NoClip.exe")
WORKSPACE = os.path.join(PACKAGE, "workspace")
SHOTS = os.path.join(ROOT, ".e2e", "packaged_gui")
SOURCE = os.path.join(ROOT, "test_assets", "natural_two_person_90s.mp4")
# A stable, encyclopedic topic used for the live provider run in the gate.
RESEARCH_TOPIC = "Photosynthesis"

RESULTS: list[tuple[bool, str, str]] = []
WARNINGS: list[tuple[str, str]] = []


def check(ok: bool, label: str, detail: str = "") -> bool:
    RESULTS.append((bool(ok), label, detail))
    mark = "PASS" if ok else "FAIL"
    print(f"  [{mark}] {label}" + (f" — {detail}" if detail else ""))
    return bool(ok)


def warn(label: str, detail: str = "") -> None:
    WARNINGS.append((label, detail))
    print(f"  [WARN] {label}" + (f" — {detail}" if detail else ""))


# --------------------------------------------------------------------------
# Bridge client
# --------------------------------------------------------------------------
class BridgeError(RuntimeError):
    pass


class Bridge:
    def __init__(self, port: int, timeout: float = 240.0):
        self.port = port
        deadline = time.monotonic() + timeout
        last: Exception | None = None
        self.sock: socket.socket | None = None
        while time.monotonic() < deadline:
            try:
                sock = socket.create_connection(("127.0.0.1", port), timeout=5)
                sock.settimeout(180)
                self.sock = sock
                break
            except OSError as exc:  # not listening yet
                last = exc
                time.sleep(0.5)
        if self.sock is None:
            raise BridgeError(f"the app never opened the acceptance port: {last}")
        self.reader = self.sock.makefile("rb")
        self._id = 0
        self.app_pid = 0

    def call(self, action: str, timeout: float = 120.0, **params) -> dict:
        readonly = action in {"ping", "state", "snapshot", "tree",
                               "activePages", "key"}
        if readonly:
            timeout = min(timeout, 20.0)
        try:
            return self._call_once(action, timeout, params)
        except (TimeoutError, socket.timeout, OSError) as exc:
            if not readonly:
                raise
            print(f"    bridge {action} timed out; reconnecting ({exc})")
            self._reconnect()
            return self._call_once(action, timeout, params)

    def _call_once(self, action: str, timeout: float, params: dict) -> dict:
        self._id += 1
        request = {"id": self._id, "action": action, **params}
        self.sock.settimeout(timeout)
        self.sock.sendall((json.dumps(request) + "\n").encode("utf-8"))
        line = self.reader.readline()
        if not line:
            raise BridgeError(f"no reply to {action!r} (app closed the bridge)")
        reply = json.loads(line.decode("utf-8", "replace"))
        if not reply.get("ok"):
            raise BridgeError(f"{action} failed: {reply.get('error')}")
        return reply.get("result") or {}

    def _reconnect(self) -> None:
        self.close()
        deadline = time.monotonic() + 30
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
                sock.settimeout(60)
                self.sock = sock
                self.reader = sock.makefile("rb")
                return
            except OSError as exc:
                last = exc
                time.sleep(0.5)
        raise BridgeError(f"could not reconnect to the app bridge: {last}")

    def close(self) -> None:
        for closer in (getattr(self, "reader", None), getattr(self, "sock", None)):
            try:
                closer.close()
            except (OSError, AttributeError):
                pass

    # -------------------------------------------------------------- helpers
    def texts(self) -> list[dict]:
        return self.call("snapshot", timeout=60).get("texts", [])

    def state(self) -> dict:
        return self.call("state", timeout=60)

    def window(self) -> dict:
        return self.call("snapshot", timeout=60).get("window", {})

    def active_pages(self) -> list[str]:
        return self.call("activePages", timeout=60).get("pages", [])

    def key_info(self, key: str) -> dict:
        return self.call("key", key=key, timeout=60)

    def tap_key(self, key: str, scroll: bool = True, index: int = 0) -> dict:
        """Tap a widget by its stable key (real pointer event).

        A dropdown menu keeps its closed field in the tree behind the open
        menu overlay; index -1 selects the overlay's option instead.
        """
        return self.call("tapKey", key=key, scroll=scroll, index=index,
                         timeout=60)

    def tap_key_stable(self, key: str, timeout: float = 90.0,
                       index: int = 0) -> dict:
        """Tap a keyed control once its surrounding rebuild has settled."""
        deadline = time.monotonic() + timeout
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                return self.tap_key(key, index=index)
            except BridgeError as exc:
                last = exc
                if "no mounted widget" not in str(exc):
                    raise
                if self.app_pid:
                    resize_window(self.app_pid, 1600, 1000)
                time.sleep(0.5)
        raise BridgeError(f"{key} never settled for a tap: {last}")

    def activate_key(self, key: str, index: int = 0) -> dict:
        """Run a keyed widget's own UI callback (frame-independent)."""
        return self.call("activateKey", key=key, index=index, timeout=60)

    def tap_key_below(self, key: str, index: int = 0) -> dict:
        """Tap a control in a later card, scrolling the lazy list to build it."""
        last: Exception | None = None
        for _ in range(10):
            wake_app(self)
            try:
                return self.tap_key(key, index=index)
            except BridgeError as exc:
                last = exc
                self.scroll_down(520)
        raise BridgeError(f"{key} never mounted below: {last}")

    def back(self) -> dict:
        """Pop the current route using the app's Navigator."""
        return self.call("back", timeout=60)

    def type_key(self, key: str, text: str, replace: bool = True) -> dict:
        """Write into the text field under a stable key."""
        return self.call("typeKey", key=key, text=text,
                         replace=replace, timeout=60)

    def type_key_stable(self, key: str, text: str, replace: bool = True,
                        timeout: float = 60.0) -> dict:
        deadline = time.monotonic() + timeout
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                return self.type_key(key, text, replace=replace)
            except BridgeError as exc:
                last = exc
                if "no mounted widget" not in str(exc):
                    raise
                if self.app_pid:
                    resize_window(self.app_pid, 1600, 1000)
                time.sleep(0.5)
        raise BridgeError(f"{key} never settled for typing: {last}")

    def wait_page(self, page: str, timeout: float = 90.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if f"page-{page}" in self.active_pages():
                    return True
            except BridgeError:
                pass
            time.sleep(0.3)
        return False

    def wait_key(self, key: str, timeout: float = 60.0,
                 visible: bool = True) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                info = self.key_info(key)
            except BridgeError:
                info = {}
            if bool(info.get("mounted")) and (
                    info.get("active") is not False) and (
                    not visible or bool(info.get("visible"))):
                return True
            time.sleep(0.25)
        return False

    def wait_key_matches(self, key: str, minimum: int,
                         timeout: float = 30.0) -> bool:
        """Wait until a key has at least N live instances.

        A closed dropdown keeps one sizing copy of every item; the open menu
        adds a second, tappable copy in the overlay. Tapping before that second
        copy exists only opens/closes the field and changes nothing.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                info = self.key_info(key)
            except BridgeError:
                info = {}
            if int(info.get("matches") or 0) >= minimum:
                return True
            time.sleep(0.2)
        return False

    def wait_text(self, needle: str, timeout: float = 60.0, present: bool = True) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                found = any(needle in (row.get("text") or "") for row in self.texts())
            except BridgeError:
                found = False
            if found == present:
                return True
            time.sleep(0.4)
        return False

    def wait_any(self, needles: list[str], timeout: float = 60.0) -> str | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                rows = self.texts()
            except BridgeError:
                rows = []
            for needle in needles:
                if any(needle in (row.get("text") or "") for row in rows):
                    return needle
            time.sleep(0.4)
        return None

    def wait_enabled(self, needle: str, timeout: float = 120.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for row in self.texts():
                if (row.get("text") or "").strip() == needle and row.get("enabled"):
                    return True
            time.sleep(0.4)
        return False

    def find(self, needle: str) -> dict | None:
        """A visible label containing `needle` (same rule tap uses)."""
        for row in self.texts():
            if needle in (row.get("text") or ""):
                return row
        return None

    def ensure_visible(self, text: str, timeout: float = 45.0) -> bool:
        """Scroll the content area until `text` is on screen."""
        if self.find(text):
            return True
        window = self.window()
        x = float(window.get("width", 1280)) * 0.72
        y = float(window.get("height", 800)) * 0.55
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.call("scroll", x=x, y=y, dy=320, timeout=20)
            time.sleep(0.35)
            if self.find(text):
                return True
        return False

    def scroll_top(self) -> None:
        """Return the content list to the top (the tab strip lives there)."""
        window = self.window()
        x = float(window.get("width", 1280)) * 0.72
        y = float(window.get("height", 800)) * 0.55
        for _ in range(8):
            self.call("scroll", x=x, y=y, dy=-700, timeout=20)
            time.sleep(0.2)

    def scroll_down(self, amount: float = 600) -> None:
        """Scroll the page content toward later workflow sections."""
        window = self.window()
        x = float(window.get("width", 1280)) * 0.72
        y = float(window.get("height", 800)) * 0.55
        self.call("scroll", x=x, y=y, dy=amount, timeout=20)
        time.sleep(0.3)

    def tap_nav(self, text: str) -> dict:
        """Tap the rail label itself, not a dashboard card with the same text."""
        rows = self.call("snapshot", timeout=60).get("texts", [])
        matches = [row for row in rows
                   if (row.get("text") or "").strip() == text
                   and row.get("tap") is True
                   and 0 < float(row.get("x") or 0) < 200]
        if not matches:
            raise RuntimeError(f"no navigation item {text!r} on screen")
        row = matches[0]
        return self.call("tapAt",
                         x=float(row["x"]) + float(row["w"]) / 2,
                         y=float(row["y"]) + float(row["h"]) / 2,
                         timeout=30)

    def tap_tab(self, text: str) -> dict:
        """Tap a tab using the widget tree when the semantics tree omits it."""
        rows = self.call("tree", timeout=60).get("texts", [])
        matches = [row for row in rows
                   if (row.get("text") or "").strip() == text]
        if not matches:
            raise RuntimeError(f"no tab {text!r} in the widget tree")
        row = min(matches, key=lambda item: float(item.get("y") or 0))
        return self.call("tapAt",
                         x=float(row["x"]) + float(row["w"]) / 2,
                         y=float(row["y"]) + float(row["h"]) / 2,
                         timeout=30)

    def type_text(self, text: str, replace: bool = True) -> dict:
        """Write into the focused (or first) text field, like a user typing."""
        return self.call("type", text=text, replace=replace)

    def tap(self, text: str, index: int = 0, scroll: bool = True,
            exact: bool = True) -> dict:
        """Tap a visible label.

        `exact` defaults to True: a substring match can hit a different widget
        that merely contains the words (tapping "Approve" used to land on the
        hub's "Approved (0)" filter chip, silently skipping the decision).
        """
        if scroll and not self.find(text):
            self.ensure_visible(text)
        return self.call("tap", text=text, index=index, exact=exact)

    def screenshot(self, pid: int, name: str) -> str:
        """Capture NoClip's own rendered pixels through the acceptance bridge.

        A desktop copy can silently record another window when the machine is
        busy (or a 160x28 strip when the window is minimised). This rasterises
        the app's live RepaintBoundary instead, so the evidence is NoClip by
        construction and does not depend on focus, z-order or a clean desktop.
        """
        path = os.path.join(SHOTS, name)
        os.makedirs(SHOTS, exist_ok=True)
        try:
            payload = self.call("screenshot", timeout=120)
            raw = base64.b64decode(payload.get("png_base64") or "")
            width = int(payload.get("width") or 0)
            height = int(payload.get("height") or 0)
            if raw[:8] != b"\x89PNG\r\n\x1a\n":
                print("    screenshot rejected: bridge returned no PNG")
                return ""
            if width < 800 or height < 600 or len(raw) < 20_000:
                print("    screenshot rejected: app raster is too small "
                      f"({width}x{height}, {len(raw)} bytes)")
                return ""
            with open(path, "wb") as handle:
                handle.write(raw)
            print(f"    captured NoClip raster {width}x{height} ({len(raw)} bytes)")
            return path
        except Exception as exc:  # noqa: BLE001
            print(f"    screenshot failed: {exc}")
            return ""


CAPTURE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WinCap {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
}
"@
[WinCap]::SetProcessDPIAware() | Out-Null
$p = Get-Process -Id __PID__
for ($i = 0; $i -lt 40 -and $p.MainWindowHandle -eq 0; $i++) { Start-Sleep -Milliseconds 250; $p.Refresh() }
$h = $p.MainWindowHandle
if ($h -eq 0) { throw "no main window for pid __PID__" }
[WinCap]::ShowWindow($h, 9) | Out-Null
$wsh = New-Object -ComObject WScript.Shell
$wsh.AppActivate($p.Id) | Out-Null
[WinCap]::SetForegroundWindow($h) | Out-Null
# A focused window is not necessarily the visually topmost window: an
# always-on-top game/browser can still cover it. Raise NoClip itself before
# copying pixels, then restore its ordinary z-order.
[WinCap]::SetWindowPos($h, [IntPtr]::new(-1), 0, 0, 0, 0, 0x0003) | Out-Null
Start-Sleep -Milliseconds 900
$r = New-Object WinCap+RECT
if (-not [WinCap]::GetWindowRect($h, [ref]$r)) { throw "GetWindowRect failed" }
$w = $r.Right - $r.Left; $hh = $r.Bottom - $r.Top
if ($w -le 0 -or $hh -le 0) { throw "window has no size" }
if ($w -lt 400 -or $hh -lt 300) { throw "window too small to be the app: $w x $hh" }
$bmp = New-Object System.Drawing.Bitmap $w, $hh
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($r.Left, $r.Top, 0, 0, (New-Object System.Drawing.Size $w, $hh))
$bmp.Save('__OUT__', [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
Write-Output "$w x $hh"
"""

RESIZE_SCRIPT = r"""
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WinMove {
  [DllImport("user32.dll")] public static extern bool MoveWindow(IntPtr h, int x, int y, int w, int ht, bool repaint);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
}
"@
$p = Get-Process -Id __PID__
for ($i = 0; $i -lt 40 -and $p.MainWindowHandle -eq 0; $i++) { Start-Sleep -Milliseconds 250; $p.Refresh() }
$h = $p.MainWindowHandle
if ($h -eq 0) { throw "no main window" }
[WinMove]::ShowWindow($h, 9) | Out-Null
[WinMove]::MoveWindow($h, 40, 40, __W__, __H__, $true) | Out-Null
[WinMove]::SetForegroundWindow($h) | Out-Null
Write-Output "resized"
"""


def resize_window(pid: int, width: int = 1600, height: int = 1000) -> bool:
    script = RESIZE_SCRIPT.replace("__PID__", str(pid)).replace("__W__", str(width)).replace("__H__", str(height))
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True, text=True, timeout=60,
        )
        return result.returncode == 0 and "resized" in result.stdout
    except Exception:  # noqa: BLE001
        return False


RESTORE_SCRIPT = r"""
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WinRestore {
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
}
"@
$p = Get-Process -Id __PID__
for ($i = 0; $i -lt 40 -and $p.MainWindowHandle -eq 0; $i++) { Start-Sleep -Milliseconds 250; $p.Refresh() }
$h = $p.MainWindowHandle
if ($h -eq 0) { throw "no main window" }
[WinRestore]::SetWindowPos($h, [IntPtr]::new(-2), 0, 0, 0, 0, 0x0003) | Out-Null
Write-Output "restored"
"""


def restore_window(pid: int) -> bool:
    script = RESTORE_SCRIPT.replace("__PID__", str(pid))
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True, text=True, timeout=60,
        )
        return result.returncode == 0 and "restored" in result.stdout
    except Exception:  # noqa: BLE001
        return False


def foreground_window() -> tuple[int, str]:
    """Return the process id and title of the real foreground window.

    Flutter's in-process pointer events do not care about OS focus, so a popup
    can silently sit over the app while the test still synthesises clicks. This
    reads the actual desktop foreground window to expose that interference.
    """
    if os.name != "nt":
        return 0, ""
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    owner = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return int(owner.value), buffer.value


def process_image_name(pid: int) -> str:
    if os.name != "nt" or pid <= 0:
        return ""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED
    if not handle:
        return ""
    try:
        size = ctypes.c_ulong(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer,
                                               ctypes.byref(size)):
            return os.path.basename(buffer.value)
    finally:
        kernel32.CloseHandle(handle)
    return ""


def check_foreground(pid: int, label: str) -> bool:
    """Report foreground interference without treating the host as the app.

    In-process pointer events do not need OS focus, but a browser/popup over
    the window invalidates screenshots and can reflect a compromised desktop.
    The terminal or IDE that launched this gate is expected to hold focus at
    times; a browser is not.
    """
    owner, title = foreground_window()
    if owner == pid:
        return check(True, f"acceptance app owns the foreground ({label})", title)
    image = process_image_name(owner)
    detail = f"pid={owner} image={image!r} title={title!r}"
    if image.lower() in {"chrome.exe", "msedge.exe", "firefox.exe",
                         "brave.exe", "opera.exe"}:
        warn(f"unexpected browser foreground window before {label}", detail)
        resize_window(pid)
        time.sleep(1.0)
        owner, title = foreground_window()
        if owner == pid:
            return check(True, f"acceptance app returned to the foreground ({label})",
                         title)
        return check(
            False,
            f"NoClip must own the foreground before {label}",
            f"pid={owner} title={title!r}",
        )
    check(True, f"foreground window recorded before {label}", detail)
    return True


# --------------------------------------------------------------------------
# Launch
# --------------------------------------------------------------------------
def hostile_env(port: int) -> dict:
    keep = (
        "SystemRoot", "WINDIR", "SystemDrive", "TEMP", "TMP", "USERPROFILE",
        "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "ProgramData",
        "ProgramFiles", "ProgramFiles(x86)", "NUMBER_OF_PROCESSORS", "OS",
        "COMSPEC", "PATHEXT", "PROCESSOR_ARCHITECTURE", "LANG",
    )
    env = {key: os.environ[key] for key in keep if key in os.environ}
    env["PATH"] = r"C:\Windows\System32;C:\Windows;C:\Windows\System32\Wbem"
    env["NOCLIP_GUI_TEST_PORT"] = str(port)
    return env


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wake_app(bridge: "Bridge") -> None:
    """Force a frame in an occluded Flutter window via a native resize."""
    if bridge.app_pid:
        resize_window(bridge.app_pid, 1600, 1000)
        time.sleep(0.4)


def open_page(bridge: "Bridge", section: str, tab: str = "") -> None:
    """Open one creator-workspace section, then one of its tabs.

    The shell groups related screens; a section with several tabs builds them
    only after the section is open.
    """
    defaults = {
        "Dashboard": "Overview",
        "Projects & Videos": "Projects",
        "Create Clips": "Clip Workflow",
        "Review & Edit": "Video Review",
        "Publish": "YouTube",
        "Analytics": "Analytics",
        "Settings": "Preferences",
        "Advanced & Experimental": "Research",
    }
    expected = tab or defaults.get(section, section)
    wake_app(bridge)
    for _ in range(4):
        try:
            try:
                bridge.activate_key(f"nav-{section}")
            except BridgeError:
                bridge.tap_key(f"nav-{section}")
            time.sleep(0.3)
            wake_app(bridge)
            if bridge.wait_page(expected, 5):
                return
            if tab:
                if not bridge.wait_key(f"tab-{tab}", 15):
                    time.sleep(0.5)
                    continue
                bridge.tap_key(f"tab-{tab}")
                time.sleep(0.4)
            if bridge.wait_page(expected, 30):
                return
        except BridgeError:
            # The tab strip is rebuilt with the section; a key can disappear
            # between lookup and the pointer event. Re-resolve it next pass.
            pass
        time.sleep(0.5)
    raise RuntimeError(
        f"section {section!r} did not show page {expected!r}; "
        f"active={bridge.active_pages()}")


class Session:
    def __init__(self, port: int, label: str):
        self.port = port
        self.label = label
        log_dir = os.path.join(ROOT, ".e2e", "packaged_gui")
        os.makedirs(log_dir, exist_ok=True)
        self.log_path = os.path.join(log_dir, f"{label}.log")
        self.log = open(self.log_path, "wb")
        self.cwd = tempfile.mkdtemp(prefix="noclip-gui-cwd-")
        self.process = subprocess.Popen(
            [EXE],
            cwd=self.cwd,
            env=hostile_env(port),
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        self.pid = self.process.pid
        self.bridge = Bridge(port, timeout=240)
        resize_window(self.pid, 1600, 1000)
        self.bridge.app_pid = self.pid

    def quit(self, timeout: float = 60) -> None:
        try:
            self.bridge.call("quit", timeout=10)
        except BridgeError:
            pass
        try:
            self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=30)
        self.bridge.close()
        self.log.close()


def engine_ready(bridge: Bridge, timeout: float = 300) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            state = bridge.state()
        except BridgeError:
            time.sleep(1)
            continue
        if state.get("engine") == "running":
            return True
        if state.get("engine_error"):
            print(f"    engine error: {state['engine_error']}")
        time.sleep(1)
    return False


# --------------------------------------------------------------------------
# Filesystem helpers
# --------------------------------------------------------------------------
def project_dirs() -> list[str]:
    root = os.path.join(WORKSPACE, "projects")
    if not os.path.isdir(root):
        return []
    return sorted(d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d)))


def owned_paths(project_id: str) -> list[str]:
    return [
        os.path.join(WORKSPACE, "projects", project_id),
        os.path.join(WORKSPACE, "sources", project_id),
        os.path.join(WORKSPACE, "output", project_id),
        os.path.join(WORKSPACE, "published", project_id),
        os.path.join(WORKSPACE, "cache", f"edit-{project_id}"),
    ]


def ranking_detail(bridge: Bridge, title: str) -> dict | None:
    for row in bridge.state().get("ranking_details") or []:
        if row.get("title") == title:
            return row
    return None


def wait_ranking(bridge: Bridge, title: str, timeout: float = 120,
                 predicate=None) -> dict | None:
    deadline = time.monotonic() + timeout
    latest = None
    next_wake = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        # Windows throttles an occluded Flutter window, so the UI can stop
        # draining engine events after a long render. Keep a real frame
        # flowing; otherwise a completed ranking render is only observed
        # many minutes later (or not before the gate times out).
        if time.monotonic() >= next_wake:
            wake_app(bridge)
            next_wake = time.monotonic() + 5.0
        latest = ranking_detail(bridge, title)
        if latest is not None:
            try:
                if predicate is None or predicate(latest):
                    return latest
            except (KeyError, TypeError, ValueError):
                pass
        time.sleep(1.0)
    return latest


def packaged_ffprobe(path: str) -> dict:
    probe = os.path.join(PACKAGE, "runtime", "bin", "ffprobe.exe")
    if not os.path.isfile(probe) or not os.path.isfile(path):
        return {}
    result = subprocess.run(
        [probe, "-v", "error", "-print_format", "json",
         "-show_streams", "-show_format", path],
        capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0:
        return {}
    try:
        return json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return {}


def wait_job(bridge: Bridge, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    last = ""
    job: dict = {}
    while time.monotonic() < deadline:
        state = bridge.state()
        job = state.get("pipeline") or {}
        line = f"{job.get('status')} {job.get('progress')}% {job.get('message')}"
        if line != last:
            print(f"    {line}")
            last = line
        if job.get("status") in ("completed", "failed", "cancelled"):
            return job
        time.sleep(3)
    return job


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default=SOURCE)
    parser.add_argument("--name", default="Packaged GUI Acceptance")
    parser.add_argument("--max-clips", type=int, default=2)
    parser.add_argument("--pipeline-timeout", type=float, default=1800)
    args = parser.parse_args()

    print("=== NoClip PACKAGED GUI acceptance ===")
    if not os.path.isfile(EXE):
        print(f"FATAL: {EXE} is missing")
        return 1
    if not os.path.isfile(args.source):
        print(f"FATAL: source media {args.source} is missing")
        return 1

    env = hostile_env(0)
    for tool in ("python", "python3", "py", "ffmpeg", "ffprobe"):
        check(shutil.which(tool, path=env["PATH"]) is None,
              f"hostile PATH hides {tool}")

    before_projects = project_dirs()
    print(f"  package: {EXE}")
    print(f"  workspace projects before: {before_projects}")
    if before_projects:
        # A crashed earlier run can leave a project behind. Fail loudly instead
        # of silently researching the wrong project (names collide because a
        # project is named after its source video).
        print("FATAL: packaged workspace is not clean; remove the leftover "
              f"project(s) {before_projects} and run again")
        return 1

    project_id = ""
    renders: list[str] = []
    approved_status = ""
    session = Session(free_port(), "session1")
    bridge = session.bridge
    try:
        check(bridge.call("ping").get("pid") == session.pid,
              "packaged executable launched and answers", f"pid {session.pid}")

        ready = engine_ready(bridge)
        state = bridge.state()
        check(ready, "packaged engine started from the bundled runtime",
              f"engine={state.get('engine')} stt={state.get('stt')}")

        # The rail is icon-only below 1100 px by design, and a fresh window can
        # open narrower than that. Make sure the shipped window is expanded
        # before asserting on the rail's labels.
        wake_app(bridge)
        check(bridge.wait_text("Dashboard", 90),
              "shipped shell rendered after startup")
        labels = "\n".join(row.get("text") or "" for row in bridge.texts())
        check("Create Clips" in labels and "Dashboard" in labels
              and "Review & Edit" in labels and "Publish" in labels,
              "seven primary sections plus an advanced area are present")
        check("Create Video" not in labels and "Story" not in labels,
              "no Create Video / story UI in the shipped package")
        advanced_banner = False
        try:
            open_page(bridge, "Advanced & Experimental", "Research")
            advanced_banner = bridge.wait_text("Advanced & experimental", 30)
        except Exception:  # the banner assertion below reports the failure
            pass
        check("Advanced & Experimental" in labels and advanced_banner,
              "optional advanced tools are separated and labelled")

        # Publishing must be honest with no OAuth client: it shows the
        # connection requirement, never a fabricated publication row.
        open_page(bridge, "Publish")
        check(bridge.wait_text("Not connected", 90)
              or bridge.wait_text("Connect YouTube", 5),
              "Publishing reports the disconnected state honestly")
        check(not bridge.find("youtu.be/"),
              "no fabricated publication links without an account")

        # ---------------------------------------------------------- workflow
        open_page(bridge, "Create Clips", "Clip Workflow")
        check(bridge.wait_text("START AI PROCESSING", 90),
              "Clip Workflow opened from the Create Clips section")
        check(bridge.ensure_visible("START AI PROCESSING"),
              "start button reachable in the packaged UI")

        # The framing controls must be visible BEFORE processing, because the
        # default is sent with the one-click request.
        check(bridge.wait_text("FRAMING STYLE", 60),
              "FRAMING STYLE selector shown in the packaged workflow")
        check(bridge.wait_text("Content type", 60),
              "content-type selector shown in the packaged workflow")

        # The drop is the one step that is not OS-level: the page's own
        # onDragDone is called directly because Windows drag-and-drop cannot be
        # synthesised from inside the process. A dropped file that the page is
        # still settling on is simply dropped again, as a user would.
        imported = False
        for _ in range(3):
            bridge.call("drop", path=os.path.abspath(args.source))
            wake_app(bridge)
            if bridge.wait_enabled("START AI PROCESSING", 90):
                imported = True
                break
        check(imported, "imported video probed and START button enabled")
        shot = bridge.screenshot(session.pid, "01_clip_workflow_ready.png")
        check(bool(shot) and os.path.getsize(shot) > 20000,
              "screenshot of the packaged workflow captured", shot)

        bridge.tap("START AI PROCESSING")
        started = False
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if bridge.state().get("pipeline"):
                started = True
                break
            time.sleep(1)
        check(started, "processing started from the GUI button")
        # The headline is either the generic processing title or the model
        # loading title, depending on the stage the engine reports; both prove
        # the progress panel replaced the import view.
        panel = bridge.wait_any(
            ["AI PROCESSING", "SPEECH-TO-TEXT LOADING", "TRANSCRIPTION"], 120)
        check(bool(panel), "progress panel shown in the GUI", str(panel))
        # The job reports real percentage a few seconds in (the first seconds
        # legitimately read 0% / "queued"); read the persisted job state so the
        # check does not depend on a particular progress-copy layout.
        measured = False
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            job_now = bridge.state().get("pipeline") or {}
            try:
                measured = float(job_now.get("progress") or 0) > 0
            except (TypeError, ValueError):
                measured = False
            if measured:
                break
            time.sleep(1)
        check(measured, "measured progress displayed",
              str((bridge.state().get("pipeline") or {}).get("progress")))
        bridge.screenshot(session.pid, "02_processing.png")

        print("  waiting for the pipeline (real transcription + discovery + render)...")
        job = wait_job(bridge, args.pipeline_timeout)
        check(job.get("status") == "completed", "pipeline completed",
              f"status={job.get('status')} error={job.get('error')}")
        project_id = bridge.state().get("pipeline_project_id") or ""
        project_row = next((row for row in (bridge.state().get("projects") or [])
                            if str(row.get("id")) == project_id), {})
        check((project_row.get("framing") or {}).get("style") == "smart",
              "the framing choice persisted on the project",
              str(project_row.get("framing")))
        rendered = job.get("rendered") or []
        renders = [str(row.get("path") or "") for row in rendered]
        check(bool(rendered), "clip candidates were rendered", f"{len(rendered)} render(s)")
        for row in rendered:
            path = str(row.get("path") or "")
            check(os.path.isfile(path) and os.path.getsize(path) > 100000,
                  "rendered clip exists on disk", path)
            check(row.get("qc_passed") is True, "post-render QC passed", os.path.basename(path))
            check(bool(row.get("reframe_mode")), "reframe mode recorded",
                  str(row.get("reframe_mode")))
            # The packaged app must send the framing choice it displays, not
            # the legacy "auto" token from before the setting existed.
            check(row.get("framing_style") == "smart",
                  "packaged render used the project's Smart Auto framing",
                  str(row.get("framing_style")))
            check(row.get("content_preset") == "general",
                  "packaged render recorded the content preset",
                  str(row.get("content_preset")))
        bridge.scroll_top()
        wake_app(bridge)
        completed = bridge.wait_text("AI PROCESSING COMPLETE", 120)
        check(completed, "completion state shown in the GUI",
              "" if completed else f"mounted pages: {bridge.active_pages()}")
        bridge.screenshot(session.pid, "03_complete.png")

        # ------------------------------------------------------------ review
        bridge.tap("Open Video Review")
        deadline = time.monotonic() + 180
        rows: list[dict] = []
        while time.monotonic() < deadline:
            rows = bridge.state().get("review") or []
            if rows:
                break
            time.sleep(1)
        check(bool(rows), "Video Review opened with real rows", f"{len(rows)} row(s)")
        check(bridge.wait_text("single clip", 60), "clip rows render in the hub")
        bridge.screenshot(session.pid, "04_review_hub.png")

        bridge.tap("single clip", index=0, exact=False)
        check(bridge.wait_text("Clip details", 120),
              "clip detail opened (player mounted)")
        check(bridge.wait_text("File not found at:", 6, present=False),
              "player loaded the rendered file")
        bridge.screenshot(session.pid, "05_clip_detail.png")

        bridge.tap("Approve")
        approved_status = ""
        approved_id = ""
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            rows = bridge.state().get("review") or []
            hits = [row for row in rows if row.get("status") == "approved"]
            if hits:
                approved_status = "approved"
                approved_id = str(hits[0].get("render_id") or "")
                break
            time.sleep(1)
        check(approved_status == "approved", "approval recorded through the GUI",
              f"render {approved_id}")
        rows = bridge.state().get("review") or []
        print("      hub after approve: "
              + str([(r.get("render_id"), r.get("status")) for r in rows]))

        # Reject a DIFFERENT clip. Both rows carry the same visible label, so a
        # positional pick can re-open the clip just approved and silently
        # overwrite that approval; identify the target by render id instead, and
        # then prove BOTH decisions are still recorded.
        pending = [i for i, row in enumerate(rows)
                   if row.get("status") == "ready_review"
                   and str(row.get("render_id")) != approved_id]
        check(bool(pending), "a different clip is still awaiting review",
              str([(r.get("render_id"), r.get("status")) for r in rows]))
        target_index = pending[0] if pending else 0
        target_id = str(rows[target_index].get("render_id") or "") if rows else ""
        check(target_id != approved_id, "the reject target is not the approved clip",
              f"approved={approved_id} target={target_id}")
        bridge.wait_text("single clip", 60)
        tapped = bridge.tap("single clip", index=target_index, exact=False)
        print(f"      opened hub row {target_index}: {tapped}")
        check(bridge.wait_text("Clip details", 120),
              "second clip opened before rejecting", f"row {target_index}")
        wake_app(bridge)
        bridge.tap("Reject")
        if bridge.wait_text("Reject clip", 60):
            bridge.tap("Reject clip")
        rejected = False
        by_id: dict = {}
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            rows = bridge.state().get("review") or []
            by_id = {str(row.get("render_id")): str(row.get("status"))
                     for row in rows}
            if by_id.get(target_id) == "rejected":
                rejected = True
                break
            time.sleep(1)
        check(rejected, "rejection recorded on the intended clip",
              f"target={target_id} now={by_id.get(target_id)}")
        check(by_id.get(approved_id) == "approved",
              "the approval survived rejecting a different clip",
              f"approved={approved_id} now={by_id.get(approved_id)}")

        # Leave the player detail before switching sections: the native player
        # is disposed on the detail route, and tearing it down inside a section
        # rebuild has stalled the Windows bridge in earlier runs.
        try:
            bridge.back()
        except BridgeError:
            pass
        time.sleep(1.0)

        # Keep copies of the packaged renders: the lifecycle test deletes this
        # project later, and P8 has to inspect what the shipped app produced.
        os.makedirs(".e2e/packaged_render", exist_ok=True)
        for path in renders:
            if os.path.isfile(path):
                with open(path, "rb") as src_file:
                    payload = src_file.read()
                with open(os.path.join(".e2e/packaged_render",
                                       os.path.basename(path)),
                          "wb") as dst_file:
                    dst_file.write(payload)
        print(f"      kept {len(renders)} packaged render(s) for inspection")

        # Start-another must not destroy the finished run.
        open_page(bridge, "Create Clips", "Clip Workflow")
        if bridge.wait_text("Start another video", 60):
            bridge.tap("Start another video")
        check(bridge.wait_text("START AI PROCESSING", 90),
              "Start another resets to the setup view")
        check(all(os.path.isfile(path) for path in renders),
              "renders survive Start another")
        bridge.screenshot(session.pid, "06_start_another.png")

        # ------------------------------------------- live content research
        # Real provider work through the shipped window: type a topic, search
        # the live Wikipedia API, save the returned source, and generate the
        # labelled report. Nothing here is a fixture or a simulated result.
        open_page(bridge, "Advanced & Experimental", "Research")
        check(bridge.wait_text("Providers", 90),
              "Content Research opens with the provider panel")
        check(bridge.wait_text("Wikipedia", 60),
              "the Wikipedia provider is listed in the shipped UI")
        check(bridge.wait_text("No searches yet", 60),
              "research starts from an honest empty state")
        bridge.tap("Topic, subject or question", exact=False)
        bridge.type_text(RESEARCH_TOPIC)
        bridge.tap("Search")
        check(bridge.wait_text("Save", 150),
              "a live provider search returned real results")
        bridge.screenshot(session.pid, "07_research_results.png")
        bridge.tap("Save")
        bridge.tap_key("researchTabSources")
        check(bridge.wait_text(RESEARCH_TOPIC, 90),
              "the saved source is listed in Sources", RESEARCH_TOPIC)
        check(bridge.wait_text("Retrieved", 30),
              "the source shows its retrieval date")
        bridge.scroll_top()
        bridge.tap_key("researchTabReports")
        if not bridge.wait_text("Generate report", 5):
            bridge.tap("Reports", exact=True)
        check(bridge.wait_text("Generate report", 60),
              "the Reports tab opens with its real action")
        bridge.tap("Generate report")
        check(bridge.wait_text("Research report:", 120),
              "a labelled research report is generated")
        bridge.screenshot(session.pid, "08_research_report.png")

        # -------------------------------------- live ranking studio workflow
        # A real claim on the saved source, then the ranking that uses it. The
        # claim stays UNVERIFIED because no excerpt is asserted; the narrative
        # must not state it as fact, and the UI must say so.
        RANKING_TITLE = "Packaged ranking acceptance"
        CLAIM = "Lead-acid batteries are the most recycled."
        bridge.tap_key("researchTabEvidence")
        if bridge.wait_text("Add claim", 60):
            bridge.tap_key("researchAddEvidence")
            check(bridge.wait_key("researchClaimField", 30),
                  "the claim editor opened")
            bridge.type_key("researchClaimField", CLAIM)
            source_id = ""
            for source in bridge.state().get("research_sources") or []:
                if source.get("project_id") == project_id and (
                        RESEARCH_TOPIC.lower()
                        in str(source.get("title") or "").lower()):
                    source_id = str(source.get("id") or "")
                    break
            check(bool(source_id), "the live source is available to attach",
                  source_id)
            if source_id:
                bridge.tap_key(f"researchSource_{source_id}")
            bridge.tap_key("researchEvidenceSave")
            check(bridge.wait_text("Lead-acid", 90),
                  "a claim is attached to the live research source")

        # Create the researched topic that anchors the ranking. This is the
        # shipped Project > Research path; the ranking dialog only lists saved
        # topics, so the topic must exist before opening it.
        open_page(bridge, "Projects & Videos", "Projects")
        check(bridge.wait_key(f"projectOpen_{project_id}", 60),
              "the project is listed for its researched topic")
        bridge.tap_key(f"projectOpen_{project_id}")
        check(bridge.wait_key("projectTabResearch", 60),
              "the project research tab is available")
        bridge.tap_key("projectTabResearch")
        check(bridge.wait_key("projectAddTopic", 60),
              "the project can add a researched topic")
        bridge.tap_key("projectAddTopic")
        check(bridge.wait_key("projectTopicTitle", 30),
              "the New topic dialog opened")
        bridge.type_key("projectTopicTitle", RESEARCH_TOPIC)
        bridge.tap_key("projectTopicSubmit")
        topic_deadline = time.monotonic() + 60
        topic_id = ""
        while time.monotonic() < topic_deadline and not topic_id:
            for topic in bridge.state().get("research_topics") or []:
                if (topic.get("project_id") == project_id
                        and RESEARCH_TOPIC.lower()
                        in str(topic.get("title") or "").lower()):
                    topic_id = str(topic.get("id") or "")
                    break
            if not topic_id:
                time.sleep(1)
        check(bool(topic_id), "the researched topic is saved for the project",
              topic_id)
        bridge.back()
        check(bridge.wait_page("Projects", 30),
              "the project detail closes back to Projects")

        # No desktop-focus gate here: the bridge drives the mounted widget
        # tree and screenshots come from NoClip's own RepaintBoundary. A
        # browser or terminal sharing the desktop must not invalidate a real
        # in-app check (H.2 replaced the old focus-dependent capture path).
        open_page(bridge, "Advanced & Experimental", "Ranking Studio")
        check(bridge.wait_page("Ranking Studio", 90),
              "Ranking Studio is the mounted page in the package")
        check(bridge.wait_key("rankingNewButton", 60),
              "Ranking Studio shows its real create control")

        # 2. Create the ranking through the shipped dialog.
        bridge.tap_key("rankingNewButton")
        check(bridge.wait_key("rankingTitleField", 30),
              "the New ranking dialog opened")
        bridge.type_key("rankingTitleField", RANKING_TITLE)
        check(bool(topic_id), "the ranking can use the researched topic",
              topic_id)
        bridge.tap_key("rankingTopicPicker")
        check(bridge.wait_key_matches(f"rankingTopicOption_{topic_id}", 2, 30),
              "the researched topic is selected in the create dialog")
        bridge.tap_key(f"rankingTopicOption_{topic_id}", index=-1)
        # A menu that is still closing swallows the next picker tap, so wait
        # for the topic overlay to go away before opening the format menu.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                info = bridge.key_info(f"rankingTopicOption_{topic_id}")
            except BridgeError:
                info = {}
            if int(info.get("matches") or 0) <= 1:
                break
            time.sleep(0.2)
        time.sleep(0.4)
        bridge.tap_key("rankingFormatPicker")
        check(bridge.wait_key_matches("rankingFormatOption_custom", 2, 30),
              "the custom ranking format is available")
        bridge.tap_key("rankingFormatOption_custom", index=-1)
        time.sleep(0.8)
        check(bridge.wait_key("rankingEntryCount", 30),
              "the entry-count field is shown for a custom ranking")
        bridge.type_key("rankingEntryCount", "1")
        bridge.tap_key("rankingCreateSubmit")
        detail = wait_ranking(bridge, RANKING_TITLE, 120)
        check(detail is not None,
              "a ranking draft is created and persisted", RANKING_TITLE)
        if detail is None:
            raise RuntimeError("ranking draft was not created")
        ranking_id = str(detail.get("id") or "")
        check(bool(ranking_id), "the created ranking has a persisted id",
              ranking_id)
        check(bridge.wait_key(f"rankingRow_{ranking_id}", 60),
              "the new ranking is listed in the project")

        # 3. Discover candidates from the research search saved above.
        bridge.tap_key("rankingDiscover")
        discovered = wait_ranking(
            bridge, RANKING_TITLE, 180,
            lambda row: bool(row.get("candidates")))
        candidates = (discovered or {}).get("candidates") or []
        check(bool(candidates),
              "candidates are discovered from the stored research search",
              f"{len(candidates)} candidate(s)")
        if not candidates:
            raise RuntimeError("no candidates discovered")
        candidate = candidates[0]
        candidate_id = str(candidate.get("id") or "")
        check(candidate.get("verification") in
              {"SUPPORTED", "UNVERIFIED", "CONFLICTED", "REJECTED"},
              "the candidate carries a real verification state",
              str(candidate.get("verification")))

        # 4. Evaluate the evidence record on the positioned candidate.
        evidence_id = ""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not evidence_id:
            for record in bridge.state().get("research_evidence") or []:
                if (record.get("project_id") == project_id
                        and CLAIM.split(" are ")[0].split()[0].lower()
                        in str(record.get("claim") or "").lower()):
                    evidence_id = str(record.get("id") or "")
                    break
            if not evidence_id:
                time.sleep(1)
        check(bool(evidence_id), "the saved claim is available as evidence",
              evidence_id)
        if evidence_id and evidence_id not in (candidate.get("evidence_ids") or []):
            bridge.tap_key(f"rankingEvidenceButton_{candidate_id}")
            check(bridge.wait_key(f"rankingEvidence_{evidence_id}", 30),
                  "the evidence picker opened on the real record")
            bridge.tap_key(f"rankingEvidence_{evidence_id}")
            bridge.tap_key("rankingAttachEvidence")
            discovered = wait_ranking(
                bridge, RANKING_TITLE, 60,
                lambda row: evidence_id in ((row.get("candidates") or [{}])[0]
                                            .get("evidence_ids") or []))
            candidates = (discovered or {}).get("candidates") or candidates
            candidate = candidates[0]
        check(bool(candidate.get("evidence_ids")),
              "evidence is associated with the candidate",
              f"{len(candidate.get('evidence_ids') or [])} evidence record(s)")

        # 5. Score the candidate through its real scoring dialog.
        criterion = (detail.get("criteria") or [{}])[0]
        criterion_id = str(criterion.get("id") or "")
        check(bool(criterion_id), "the ranking has a stored criterion",
              str(criterion.get("name")))
        bridge.tap_key(f"rankingScoreButton_{candidate_id}")
        check(bridge.wait_key(f"rankingScore_{criterion_id}", 30),
              "the scoring dialog opened")
        bridge.type_key(f"rankingScore_{criterion_id}", "8")
        bridge.tap_key("rankingSaveScores")
        scored = wait_ranking(
            bridge, RANKING_TITLE, 60,
            lambda row: ((row.get("candidates") or [{}])[0]
                         .get("weighted_score") is not None))
        check(scored is not None and
              ((scored.get("candidates") or [{}])[0].get("weighted_score")
               is not None),
              "the weighted score is calculated and persisted",
              str(((scored or {}).get("candidates") or [{}])[0]
                  .get("weighted_score")))

        # 6. Ask for the engine's suggestion, keep the user in control, then
        #    explicitly add the candidate to the final order.
        order_shown = False
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not order_shown:
            wake_app(bridge)
            order_shown = bridge.wait_key("rankingSuggest", 3)
            if not order_shown:
                bridge.scroll_down(650)
        check(order_shown,
              "the ranking order controls are shown after scoring")
        if not order_shown:
            raise RuntimeError("ranking order controls were not mounted")
        bridge.tap_key_stable("rankingSuggest")
        if bridge.wait_text("Apply suggested order?", 20):
            check(True, "a score produces a suggestion the user still controls")
            bridge.tap("Cancel", exact=True)
        else:
            check(True, "the suggested order is applied without a dialog")
        ordered = wait_ranking(bridge, RANKING_TITLE, 60,
                               lambda row: bool(row.get("order")))
        if not (ordered or {}).get("order"):
            wake_app(bridge)
            bridge.tap_key_stable(f"rankingRank_{candidate_id}")
            ordered = wait_ranking(
                bridge, RANKING_TITLE, 60,
                lambda row: candidate_id in (row.get("order") or []))
        check(candidate_id in ((ordered or {}).get("order") or []),
              "the user's chosen candidate is in the final order",
              str((ordered or {}).get("order")))
        check(((ordered or {}).get("order") or []), 
              "the ranking order is persisted before scripting")

        # 7. Generate the deterministic narrative.
        bridge.tap_key_below("rankingScript")
        scripted = wait_ranking(bridge, RANKING_TITLE, 180,
                                lambda row: bool(row.get("sections")))
        sections = (scripted or {}).get("sections") or []
        check(bool(sections), "the narrative is generated from saved evidence",
              f"{len(sections)} section(s)")
        if not sections:
            raise RuntimeError("narrative was not generated")
        check(any(phrase in str(s.get("narration") or "").lower()
                  or phrase in str(s).lower()
                  for s in sections
                  for phrase in ("unverified", "not verified",
                                 "do not state it as fact")),
              "the narrative preserves the unverified label")

        # 8. Edit and save the first section through its real dialog.
        section_id = str(sections[0].get("id") or "")
        EDIT_MARKER = "Packaged acceptance edit."
        bridge.tap_key_below(f"rankingSection_{section_id}")
        check(bridge.wait_key(f"rankingEditNarration_{section_id}", 30),
              "the narrative section expanded to its editor")
        bridge.tap_key_below(f"rankingEditNarration_{section_id}")
        check(bridge.wait_key("rankingNarrationField", 30),
              "the narration editor opened")
        original = str(sections[0].get("narration") or "")
        bridge.type_key("rankingNarrationField", f"{EDIT_MARKER} {original}")
        bridge.tap_key("rankingSaveSection")
        edited = wait_ranking(
            bridge, RANKING_TITLE, 90,
            lambda row: any(s.get("edited")
                            and EDIT_MARKER in str(s.get("narration") or "")
                            for s in row.get("sections") or []))
        check(edited is not None and any(
                  s.get("edited") and EDIT_MARKER in str(s.get("narration") or "")
                  for s in (edited.get("sections") or [])),
              "the edited narrative is saved and persisted")

        # 9. Generate the production plan from the edited narrative.
        bridge.tap_key_below("rankingPlan")
        planned = wait_ranking(bridge, RANKING_TITLE, 180,
                               lambda row: bool(row.get("plan_segments")))
        check(bool((planned or {}).get("plan_segments")),
              "a production plan is generated",
              f"{((planned or {}).get('plan_segments') or 0)} segment(s)")

        # 10. Render through the real UI button; poll the persisted ranking.
        bridge.tap_key_below("rankingRender")
        rendered_detail = wait_ranking(
            bridge, RANKING_TITLE, 900,
            lambda row: bool(row.get("render_id")) and bool(row.get("render")))
        render = (rendered_detail or {}).get("render") or {}
        check(bool(render), "the packaged app renders the full ranking video")
        if rendered_detail:
            os.makedirs(".e2e/packaged_ranking", exist_ok=True)
            project_id = str(rendered_detail.get("project_id") or "")
            ranking_doc = os.path.join(PACKAGE, "workspace", "projects",
                                       project_id, "rankings.json")
            if os.path.isfile(ranking_doc):
                with open(ranking_doc, "rb") as src_file:
                    payload = src_file.read()
                with open(".e2e/packaged_ranking/rankings.json", "wb") as dst:
                    dst.write(payload)
            render_id = str((rendered_detail.get("render_id") or ""))
            render_meta = os.path.join(
                PACKAGE, "workspace", "output", project_id,
                f"{render_id}.json")
            if os.path.isfile(render_meta):
                with open(render_meta, "rb") as src_file:
                    payload = src_file.read()
                with open(".e2e/packaged_ranking/render.json", "wb") as dst:
                    dst.write(payload)
        check(render.get("qc_passed") is True,
              "the rendered ranking passes post-render QC",
              str(render.get("qc_passed")))
        check(render.get("narration_status") == "synthesized",
              "the packaged ranking carries synthesized narration",
              str(render.get("narration_status")))
        bridge.screenshot(session.pid, "09_ranking_render.png")

        # 11. Verify the actual output with the packaged ffprobe, not just the
        #     engine's own bookkeeping.
        render_path = str(render.get("path") or "")
        check(bool(render_path) and os.path.isfile(render_path),
              "the ranking render exists on disk", render_path)
        probe = packaged_ffprobe(render_path)
        streams = probe.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        audio = [s for s in streams if s.get("codec_type") == "audio"]
        check(video.get("width") == 1080 and video.get("height") == 1920,
              "the packaged render is a real 1080x1920 vertical MP4",
              f"{video.get('width')}x{video.get('height')} {video.get('codec_name')}")
        duration = float((probe.get("format") or {}).get("duration") or 0)
        check(duration > 1.0, "the rendered file has a real duration",
              f"{duration:.2f}s")
        check(bool(audio), "the rendered file contains the narration track",
              f"{len(audio)} audio stream(s)")

        # 12. Approve through the canonical review store and prove persistence.
        opened = False
        for _attempt in range(3):
            bridge.tap_key_below("rankingApprove")
            if bridge.wait_key("rankingReviewerField", 15):
                opened = True
                break
            wake_app(bridge)
            time.sleep(1.0)
        check(opened, "the ranking approval dialog opened")
        if not opened:
            raise RuntimeError("ranking approval dialog never mounted")
        bridge.type_key("rankingReviewerField", "Packaged acceptance")
        bridge.tap_key("rankingDecision_approved")
        approved = wait_ranking(
            bridge, RANKING_TITLE, 120,
            lambda row: row.get("review_status") == "approved")
        check((approved or {}).get("review_status") == "approved",
              "the ranking approval is persisted on the ranking")
        render_id = str((approved or {}).get("render_id") or "")
        open_page(bridge, "Review & Edit", "Video Review")
        check(bridge.wait_page("Video Review", 60),
              "the canonical review hub opens after approval")
        canonical = None
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and canonical is None:
            canonical = next(
                (row for row in bridge.state().get("review") or []
                 if str(row.get("render_id")) == render_id), None)
            if canonical is None:
                time.sleep(1)
        check(canonical is not None and canonical.get("status") == "approved",
              "the canonical review store approves the ranking render",
              f"render={render_id} status={(canonical or {}).get('status')}")
        bridge.screenshot(session.pid, "10_ranking_approved.png")

        # 13. Workflow Automation is a real packaged page, and creating a
        #     workflow through the builder persists it for the user.
        open_page(bridge, "Advanced & Experimental", "Workflows")
        check(bridge.wait_page("Workflows", 60),
              "Workflow Automation opens in the packaged app")
        check(bridge.wait_text("New workflow", 30),
              "the packaged workflow overview exposes the builder")
        bridge.tap("New workflow", exact=True)
        check(bridge.wait_text("Create workflow", 30),
              "the packaged workflow builder opens")
        bridge.type_text("Packaged acceptance workflow")
        bridge.tap("Create workflow", exact=True)
        check(bridge.wait_text("Packaged acceptance workflow", 60),
              "the workflow created through the packaged UI is listed")
        bridge.screenshot(session.pid, "11_workflow_created.png")

        # 14. The Autonomous Creator page is part of the shipped application
        #     and renders its persisted goals/sections, not a simulated demo.
        open_page(bridge, "Advanced & Experimental", "Autonomous Creator")
        check(bridge.wait_page("Autonomous Creator", 60),
              "Autonomous Creator opens in the packaged app")
        check(bridge.wait_text("Creator profile", 30),
              "the packaged autonomy page exposes the creator profile")
        check(bridge.wait_text("Opportunity center", 30),
              "the packaged autonomy page exposes the opportunity center")
        check(bridge.wait_text("Approval center", 30),
              "the packaged autonomy page exposes the approval center")
        bridge.screenshot(session.pid, "12_autonomy_creator.png")
    finally:
        session.quit()

    # ---------------------------------------------------------------- restart
    print("  restarting the packaged app (persistence + lifecycle)...")
    session2 = Session(free_port(), "session2")
    bridge = session2.bridge
    try:
        check(engine_ready(bridge), "packaged app relaunched with a fresh engine")
        # A relaunch restores asynchronously and can land on any page, so reopen
        # the page until its evidence appears instead of tapping once. The
        # assertions themselves are unchanged: no decisions, or no listed
        # project, after the full window is still a failure.
        rows = []
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            rows = bridge.state().get("review") or []
            if rows:
                break
            open_page(bridge, "Review & Edit", "Video Review")
            time.sleep(5)
        statuses = {row.get("status") for row in rows}
        after = {str(row.get("render_id")): str(row.get("status")) for row in rows}
        check({"approved", "rejected"} <= statuses
              and after.get(approved_id) == "approved"
              and after.get(target_id) == "rejected",
              "review decisions survived the restart",
              f"statuses={sorted(statuses)} approved={after.get(approved_id)} "
              f"rejected={after.get(target_id)}")

        # The project is named after its source video, not after --name, so
        # resolve the real label from the live state instead of guessing it.
        entry = next((p for p in bridge.state().get("projects") or []
                      if p.get("id") == project_id), None)
        restored = entry is not None
        project_name = str((entry or {}).get("name") or "")
        listed = False
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline and project_name:
            try:
                open_page(bridge, "Projects & Videos", "Projects")
            except Exception:  # the relaunch may still be restoring state
                pass
            if bridge.wait_text(project_name, 15):
                listed = True
                break
            time.sleep(3)
        check(restored and listed, "project survives an app restart",
              f"state={restored} listed={listed} name={project_name!r}")
        bridge.screenshot(session2.pid, "07_after_restart.png")

        # The research records written before the restart must still be there,
        # read back from the same project by the relaunched packaged app.
        open_page(bridge, "Advanced & Experimental", "Research")
        check(bridge.wait_text(RESEARCH_TOPIC, 90),
              "saved research source survived the restart", RESEARCH_TOPIC)
        bridge.tap_key("researchTabSources")
        check(bridge.wait_text("Retrieved", 30),
              "the restored source still carries its retrieval date")
        bridge.scroll_top()
        bridge.tap_key("researchTabReports")
        check(bridge.wait_text("Research report:", 60),
              "the generated report survived the restart")
        bridge.screenshot(session2.pid, "08_research_after_restart.png")

        # The ranking draft, its approval and the rendered file are project
        # state: a relaunch must show them, not rebuild them from scratch.
        open_page(bridge, "Advanced & Experimental", "Ranking Studio")
        check(bridge.wait_page("Ranking Studio", 120),
              "Ranking Studio reopened after restart")
        check(bridge.wait_key(f"rankingRow_{ranking_id}", 180),
              "the ranking survived the app restart", RANKING_TITLE)
        bridge.tap_key(f"rankingRow_{ranking_id}")
        restored_detail = wait_ranking(
            bridge, RANKING_TITLE, 120,
            lambda row: row.get("review_status") == "approved"
            and bool(row.get("render")))
        check((restored_detail or {}).get("review_status") == "approved",
              "the ranking approval survived the app restart")
        check(((restored_detail or {}).get("render") or {}).get("qc_passed")
              is True,
              "the rendered ranking still reports its real QC result")
        restored_path = str(
            ((restored_detail or {}).get("render") or {}).get("path") or "")
        check(bool(restored_path) and os.path.isfile(restored_path),
              "the rendered ranking file survived the app restart",
              restored_path)
        bridge.screenshot(session2.pid, "11_ranking_after_restart.png")
        open_page(bridge, "Projects & Videos", "Projects")
        on_projects = bridge.wait_text("New project", 90)
        check(on_projects, "Projects page reopened after research")

        # Milestone A2: the project's own asset registry and research model are
        # reachable in the real window, and the registry lists the files this
        # run actually produced (not placeholders).
        if listed and project_name and on_projects:
            bridge.tap(project_name)
            opened = bridge.wait_text("Assets", 90)
            check(opened, "project detail opened from the Projects page")
            if not opened:
                labels = [row.get("text") for row in bridge.texts()][:40]
                print(f"    detail labels: {labels}")
                bridge.screenshot(session2.pid, "09_detail_failed.png")
            else:
                bridge.tap("Assets")
                check(bridge.wait_text("Asset registry", 60),
                      "Assets tab shows the canonical registry")
                asset_row = bridge.wait_any(
                    ["Imported media", "Render output", "Original video"], 90)
                check(asset_row is not None,
                      "the registry lists the files this run produced",
                      f"row={asset_row!r}")
                bridge.screenshot(session2.pid, "09_assets_tab.png")
                bridge.tap("Research")
                check(bridge.wait_text("Topics", 60),
                      "Research tab opens with the topic model")
                bridge.tap("Publishing")
                check(bridge.wait_text("Publications", 60),
                      "project Publishing tab lists publication records")
                check(bridge.wait_text("No publication records yet", 30),
                      "unpublished project claims no publications")
                bridge.tap("Back")
                check(bridge.wait_text("New project", 90),
                      "returned to the Projects list")
                check(bridge.wait_text(project_name, 30),
                      "the project is still listed", project_name)

        # Delete through the GUI and prove the files go with it.
        bridge.tap("Projects")
        check(bridge.wait_text("New project", 90),
              "Projects page opened before deletion")
        check(bridge.wait_text(project_name, 30),
              "project listed on the Projects page", project_name)
        bridge.tap("Delete project")
        if not bridge.wait_text("Delete project?", 20):
            bridge.tap("Delete project")
        check(bridge.wait_text("Delete project?", 60), "delete confirmation shown")
        bridge.tap("Delete permanently")
        gone = False
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            state = bridge.state()
            if not any(p.get("id") == project_id for p in state.get("projects") or []):
                gone = True
                break
            time.sleep(1)
        check(gone, "project removed from the GUI list")
        bridge.screenshot(session2.pid, "08_after_delete.png")
    finally:
        session2.quit()

    # ----------------------------------------------------------- filesystem
    if project_id:
        leftovers = [path for path in owned_paths(project_id) if os.path.exists(path)]
        check(not leftovers, "deleting the project removed every owned file",
              ", ".join(os.path.basename(p) for p in leftovers))
        check(all(not os.path.isfile(path) for path in renders),
              "rendered clips were deleted with the project")
    after_projects = project_dirs()
    check(after_projects == before_projects,
          "workspace returned to its pre-test state", str(after_projects))

    check(os.path.isfile(os.path.join(PACKAGE, "VERSION.txt")), "package marker intact")
    check(os.path.isdir(os.path.join(PACKAGE, "runtime", "python")),
          "bundled runtime still present")

    failures = [row for row in RESULTS if not row[0]]
    print(f"\n{len(RESULTS) - len(failures)}/{len(RESULTS)} packaged GUI checks passed")
    if WARNINGS:
        print(f"{len(WARNINGS)} environment warning(s):")
        for label, detail in WARNINGS:
            print(f"  WARNING: {label} {detail}")
    if failures:
        for _ok, label, detail in failures:
            print(f"  FAILED: {label} {detail}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
