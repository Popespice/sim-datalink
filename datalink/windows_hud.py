"""Optional, non-interactive Win32 status overlay for simulator connections.

The HUD only displays the status snapshot written by the application. It does
not inspect or interact with simulator controls, aircraft data, or hardware.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
import math
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_ACTIVE_STATES = {"detecting", "connecting", "connected", "logging-on", "online"}
_TERMINAL_STATES = {"disconnected", "error"}
_ALLOWED_STATES = _ACTIVE_STATES | _TERMINAL_STATES
STALE_AFTER_S = 6.0
TERMINAL_DISPLAY_S = 3.0
STALE_EXIT_S = STALE_AFTER_S + TERMINAL_DISPLAY_S
POLL_INTERVAL_S = 0.25


class HudError(ValueError):
    """Invalid or stale HUD status data."""


@dataclass(frozen=True)
class Snapshot:
    connection_id: str
    state: str
    detail: str
    simulator: str
    profile: str
    updated_at: float
    simulator_pid: int

    @classmethod
    def parse(cls, raw: Any, *, connection_id: str, simulator_pid: int,
              now: float | None = None) -> "Snapshot":
        if not isinstance(raw, dict):
            raise HudError("status snapshot must be a JSON object")
        if raw.get("v") != 1:
            raise HudError("unsupported status snapshot version")
        if raw.get("connection_id") != connection_id:
            raise HudError("status snapshot connection ID does not match")
        state = raw.get("state")
        if not isinstance(state, str) or state not in _ALLOWED_STATES:
            raise HudError("invalid status state")
        for key in ("detail", "simulator", "profile"):
            if not isinstance(raw.get(key), str):
                raise HudError(f"{key} must be a string")
        updated_at = raw.get("updated_at")
        if isinstance(updated_at, bool) or not isinstance(updated_at, (int, float)):
            raise HudError("updated_at must be numeric")
        try:
            if not math.isfinite(updated_at):
                raise HudError("updated_at must be finite")
        except OverflowError as exc:
            raise HudError("updated_at must be finite") from exc
        snap_pid = raw.get("simulator_pid")
        if type(snap_pid) is not int or snap_pid <= 0 or snap_pid != simulator_pid:
            raise HudError("simulator PID does not match")
        current = time.time() if now is None else now
        if updated_at > current + 5:
            raise HudError("status snapshot timestamp is in the future")
        if current - updated_at > STALE_AFTER_S:
            raise HudError("status snapshot is stale")
        return cls(connection_id, state, raw["detail"], raw["simulator"],
                   raw["profile"], float(updated_at), snap_pid)


def read_snapshot(path: str | os.PathLike[str], *, connection_id: str,
                  simulator_pid: int, now: float | None = None) -> Snapshot:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise HudError(f"cannot read status snapshot: {exc}") from exc
    return Snapshot.parse(raw, connection_id=connection_id,
                          simulator_pid=simulator_pid, now=now)


def _window_text(snapshot: Snapshot) -> str:
    lines = [f"SIM DATALINK  {snapshot.state.upper()}",
             f"{snapshot.simulator}  ·  {snapshot.profile}"]
    if snapshot.detail:
        lines.append(snapshot.detail)
    return "\n".join(lines)


class Win32Hud:
    """Small Tk window made click-through and non-activating with Win32 styles."""

    def __init__(self, pid: int):
        if sys.platform != "win32":
            raise HudError("the Windows HUD is available only on Windows")
        import tkinter as tk

        self.tk = tk
        self.pid = pid
        self.root = tk.Tk(className="SimDatalinkHud")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.94)
        self.root.configure(bg="#101820")
        self.label = tk.Label(self.root, text="SIM DATALINK", fg="#e6f2ff", bg="#101820",
                              font=("Segoe UI", 10, "bold"), padx=10, pady=7,
                              anchor="w", justify="left")
        self.label.pack(fill="both", expand=True)
        self.root.withdraw()
        self.root.update_idletasks()
        self.user32 = ctypes.windll.user32
        self._configure_win32_signatures()
        self.hwnd = self._root_hwnd(int(self.root.winfo_id()))
        self._set_window_styles()

    def _configure_win32_signatures(self) -> None:
        from ctypes import wintypes
        self.user32.GetForegroundWindow.restype = wintypes.HWND
        self.user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        self.user32.IsWindowVisible.argtypes = [wintypes.HWND]
        self.user32.IsWindowVisible.restype = wintypes.BOOL
        self.user32.IsIconic.argtypes = [wintypes.HWND]
        self.user32.IsIconic.restype = wintypes.BOOL
        self.user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.user32.GetWindowRect.restype = wintypes.BOOL
        self.user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                             ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
        self.user32.SetWindowPos.restype = wintypes.BOOL
        self.user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user32.GetAncestor.restype = wintypes.HWND
        self.user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.DWORD,
                                                           wintypes.BYTE, wintypes.DWORD]
        self.user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
        long_fn = getattr(self.user32, "GetWindowLongPtrW", self.user32.GetWindowLongW)
        set_long_fn = getattr(self.user32, "SetWindowLongPtrW", self.user32.SetWindowLongW)
        long_fn.argtypes = [wintypes.HWND, ctypes.c_int]
        long_fn.restype = ctypes.c_ssize_t
        set_long_fn.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_long_fn.restype = ctypes.c_ssize_t
        self._get_window_long = long_fn
        self._set_window_long = set_long_fn

    def process_is_running(self) -> bool:
        from ctypes import wintypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, self.pid)
        if not handle:
            return False
        code = wintypes.DWORD()
        try:
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == STILL_ACTIVE)
        finally:
            kernel32.CloseHandle(handle)

    def _set_window_styles(self) -> None:
        GWL_EXSTYLE = -20
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_LAYERED = 0x00080000
        WS_EX_NOACTIVATE = 0x08000000
        style = self._get_window_long(self.hwnd, GWL_EXSTYLE)
        self._set_window_long(self.hwnd, GWL_EXSTYLE,
                              style | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW |
                              WS_EX_LAYERED | WS_EX_NOACTIVATE)
        LWA_ALPHA = 0x00000002
        self.user32.SetLayeredWindowAttributes(self.hwnd, 0, 240, LWA_ALPHA)

    def _root_hwnd(self, hwnd: int) -> int:
        GA_ROOT = 2
        root = self.user32.GetAncestor(hwnd, GA_ROOT)
        return int(root) if root else hwnd

    def _simulator_window(self) -> tuple[int, tuple[int, int, int, int]] | None:
        matches: list[int] = []
        from ctypes import wintypes

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        @WNDENUMPROC
        def callback(hwnd, _):
            if not self.user32.IsWindowVisible(hwnd) or self.user32.IsIconic(hwnd):
                return True
            owner = wintypes.DWORD()
            self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == self.pid:
                matches.append(int(hwnd))
            return True

        self.user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
        self.user32.EnumWindows.restype = wintypes.BOOL
        self.user32.EnumWindows(callback, 0)
        if not matches:
            return None
        # Prefer the foreground window when owned by the simulator, otherwise
        # use the first visible top-level window for its position.
        foreground_value = self.user32.GetForegroundWindow()
        foreground = int(foreground_value) if foreground_value else 0
        hwnd = foreground if foreground in matches else matches[0]
        rect = wintypes.RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        return hwnd, (rect.left, rect.top, rect.right, rect.bottom)

    def is_simulator_foreground(self) -> bool:
        foreground = self.user32.GetForegroundWindow()
        if not foreground:
            return False
        fg = int(foreground)
        if not fg:
            return False
        from ctypes import wintypes
        owner = wintypes.DWORD()
        self.user32.GetWindowThreadProcessId(fg, ctypes.byref(owner))
        return owner.value == self.pid

    def show(self, snapshot: Snapshot) -> None:
        if not self.is_simulator_foreground():
            self.root.withdraw()
            return
        target = self._simulator_window()
        if target is None:
            self.root.withdraw()
            return
        _, (left, top, right, bottom) = target
        # Preserve negative virtual-screen coordinates, which occur on monitors
        # placed left or above the primary display.
        width, height = max(1, right - left), max(1, bottom - top)
        x, y = left + 10, top + 10
        self.label.configure(text=_window_text(snapshot))
        self.root.update_idletasks()
        hud_w, hud_h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        # Keep the compact overlay within small simulator windows.
        x = min(x, left + max(0, width - hud_w - 6))
        y = min(y, top + max(0, height - hud_h - 6))
        HWND_TOPMOST = ctypes.c_void_p(-1)
        SWP_NOACTIVATE = 0x0010
        self.user32.SetWindowPos(self.hwnd, HWND_TOPMOST, x, y, hud_w, hud_h,
                                 SWP_NOACTIVATE)
        if self.root.state() == "withdrawn":
            # Tk maps its widgets through SW_SHOWNOACTIVATE for state normal.
            self.root.state("normal")

    def hide(self) -> None:
        self.root.withdraw()

    def close(self) -> None:
        self.root.destroy()

    def pump(self) -> None:
        self.root.update()


def run(pid: int, path: str, connection_id: str) -> int:
    if pid <= 0 or not connection_id:
        raise HudError("PID and connection ID are required")
    hud = Win32Hud(pid)
    terminal_seen: float | None = None
    stale_since: float | None = None
    try:
        while True:
            try:
                snapshot = read_snapshot(path, connection_id=connection_id,
                                         simulator_pid=pid)
            except HudError:
                hud.hide()
                if stale_since is None:
                    stale_since = time.monotonic()
                if time.monotonic() - stale_since >= STALE_EXIT_S:
                    return 0
                if not hud.process_is_running():
                    if terminal_seen is None:
                        terminal_seen = time.monotonic()
                    elif time.monotonic() - terminal_seen >= TERMINAL_DISPLAY_S:
                        return 0
                else:
                    terminal_seen = None
                hud.pump()
                time.sleep(POLL_INTERVAL_S)
                continue
            stale_since = None
            if not hud.process_is_running():
                hud.hide()
                if terminal_seen is None:
                    terminal_seen = time.monotonic()
                elif time.monotonic() - terminal_seen >= TERMINAL_DISPLAY_S:
                    return 0
                hud.pump()
                time.sleep(POLL_INTERVAL_S)
                continue
            hud.show(snapshot)
            if snapshot.state in _TERMINAL_STATES:
                if terminal_seen is None:
                    terminal_seen = time.monotonic()
                elif time.monotonic() - terminal_seen >= TERMINAL_DISPLAY_S:
                    return 0
            else:
                terminal_seen = None
            hud.pump()
            time.sleep(POLL_INTERVAL_S)
    except KeyboardInterrupt:
        return 0
    finally:
        hud.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show simulator datalink status in a non-interactive Windows HUD")
    parser.add_argument("--pid", type=int, required=True, help="detected simulator process ID")
    parser.add_argument("--file", required=True, help="status snapshot JSON path")
    parser.add_argument("--connection-id", required=True, help="connection ID to display")
    args = parser.parse_args(argv)
    try:
        return run(args.pid, args.file, args.connection_id)
    except HudError as exc:
        logger = logging.getLogger("datalink")
        if logger.handlers:
            logger.error("Windows HUD: %s", exc)
        parser.exit(2, f"windows-hud: {exc}\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
