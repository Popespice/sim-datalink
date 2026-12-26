"""Native connection status panel for X-Plane with XPPython3."""

import json
import math
import os
from pathlib import Path
import time

from XPPython3 import xp


_STALE_SECONDS = 10
_TERMINAL_SECONDS = 4
_POLL_SECONDS = 0.5
_STATES = {
    "detecting": "Detecting simulator",
    "connecting": "Connecting",
    "connected": "Connected",
    "logging-on": "Logging on",
    "online": "Online",
    "disconnected": "Disconnected",
    "error": "Connection error",
}
_TERMINAL = {"disconnected", "error"}


def _read_status(path, pid, now):
    try:
        with path.open(encoding="utf-8") as stream:
            payload = stream.read(16385)
        if len(payload) > 16384:
            return None
        snapshot = json.loads(payload)
    except (OSError, ValueError, RecursionError):
        return None
    if (
        not isinstance(snapshot, dict)
        or type(snapshot.get("v")) is not int
        or snapshot["v"] != 1
        or type(snapshot.get("simulator_pid")) is not int
        or snapshot["simulator_pid"] != pid
        or snapshot.get("simulator") != "X-Plane"
    ):
        return None
    state = snapshot.get("state")
    timestamp = snapshot.get("updated_at")
    if type(state) is not str or state not in _STATES:
        return None
    if type(timestamp) not in (int, float):
        return None
    try:
        age = now - timestamp
    except OverflowError:
        return None
    if not math.isfinite(age) or not -2 <= age <= _STALE_SECONDS:
        return None
    if state in _TERMINAL and age > _TERMINAL_SECONDS:
        return None
    connection_id = snapshot.get("connection_id")
    profile = snapshot.get("profile")
    detail = snapshot.get("detail")
    if not all(isinstance(item, str) for item in (connection_id, profile, detail)):
        return None
    if not connection_id:
        return None
    return state, profile, detail


def _window_bounds():
    left, top, right, bottom = xp.getScreenBoundsGlobal()
    return left + 20, top - 65, min(left + 370, right - 20), max(top - 122, bottom)


class PythonInterface:
    def XPluginStart(self):
        self.pid = os.getpid()
        self.path = Path.home() / ".sim-datalink" / f"status-{self.pid}.json"
        self.status = None
        self.window = None
        self.loop = self._poll
        return (
            "Sim Datalink",
            "sim-datalink.connection-status",
            "Displays connection status for the local simulated datalink.",
        )

    def XPluginEnable(self):
        left, top, right, bottom = _window_bounds()
        self.window = xp.createWindowEx(
            left=left,
            top=top,
            right=right,
            bottom=bottom,
            visible=0,
            draw=self._draw,
            decoration=xp.WindowDecorationNone,
            layer=xp.WindowLayerFloatingWindows,
        )
        if not self.window:
            return 0
        xp.registerFlightLoopCallback(self.loop, _POLL_SECONDS)
        return 1

    def XPluginDisable(self):
        if self.window:
            xp.unregisterFlightLoopCallback(self.loop)
            xp.destroyWindow(self.window)
            self.window = None
        self.status = None

    def XPluginStop(self):
        self.XPluginDisable()

    def XPluginReceiveMessage(self, inFromWho, inMessage, inParam):
        pass

    def _poll(self, elapsed_call, elapsed_loop, counter, refcon):
        self.status = _read_status(self.path, self.pid, time.time())
        if self.status:
            xp.setWindowGeometry(self.window, *_window_bounds())
        xp.setWindowIsVisible(self.window, int(self.status is not None))
        return _POLL_SECONDS

    def _draw(self, window, refcon):
        if self.status is None:
            return
        state, profile, detail = self.status
        left, top, right, bottom = xp.getWindowGeometry(window)
        xp.drawTranslucentDarkBox(left, top, right, bottom)
        color = (0.5, 0.92, 0.65) if state == "online" else (1.0, 0.86, 0.56)
        heading = f"Datalink  |  {_STATES[state]}"
        if profile:
            heading += f"  |  {profile[:30]}"
        xp.drawString(color, left + 10, top - 20, heading)
        text = " ".join(detail.split())[:48]
        xp.drawString((0.91, 0.94, 0.98), left + 10, top - 41, text)
