import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch


class XPlaneHudTests(unittest.TestCase):
    def setUp(self):
        plugin = (
            Path(__file__).resolve().parents[1]
            / "integrations" / "xplane" / "PI_SimDatalink.py"
        )
        spec = importlib.util.spec_from_file_location("sim_datalink_xplane", plugin)
        self.panel = importlib.util.module_from_spec(spec)
        self.xp = Mock()
        self.xp.getScreenBoundsGlobal.return_value = (-1920, 1080, 1920, 0)
        self.xp.getWindowGeometry.return_value = (-1900, 1015, -1550, 958)
        self.xp.createWindowEx.return_value = "window"
        with patch.dict("sys.modules", {"XPPython3": Mock(xp=self.xp)}):
            spec.loader.exec_module(self.panel)

        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.status_path = Path(temp) / "status.json"
        self.snapshot = {
            "v": 1,
            "connection_id": "test",
            "simulator": "X-Plane",
            "simulator_pid": 1234,
            "updated_at": 100.0,
            "profile": "fans-vdl",
            "state": "online",
            "detail": "AFN logon accepted",
        }

    def write_status(self, **overrides):
        self.status_path.write_text(
            json.dumps({**self.snapshot, **overrides}), encoding="utf-8"
        )

    def test_reads_only_fresh_status_for_current_xplane_pid(self):
        self.write_status()
        self.assertEqual(
            self.panel._read_status(self.status_path, 1234, 105),
            ("online", "fans-vdl", "AFN logon accepted"),
        )
        self.assertIsNone(self.panel._read_status(self.status_path, 1235, 105))
        self.assertIsNone(self.panel._read_status(self.status_path, 1234, 110.1))
        self.write_status(simulator="Microsoft Flight Simulator 2020")
        self.assertIsNone(self.panel._read_status(self.status_path, 1234, 105))

    def test_terminal_status_disappears_earlier_than_live_status(self):
        self.write_status(state="error", detail="Peer disconnected")
        self.assertEqual(
            self.panel._read_status(self.status_path, 1234, 103),
            ("error", "fans-vdl", "Peer disconnected"),
        )
        self.assertIsNone(self.panel._read_status(self.status_path, 1234, 105))

    def test_polls_draws_and_unregisters_native_panel(self):
        self.write_status()
        plugin = self.panel.PythonInterface()
        plugin.XPluginStart()
        plugin.path = self.status_path
        plugin.pid = 1234
        self.assertEqual(plugin.XPluginEnable(), 1)
        self.xp.registerFlightLoopCallback.assert_called_once_with(plugin.loop, 0.5)
        with patch.object(self.panel.time, "time", return_value=106):
            self.assertEqual(plugin._poll(0.5, 0.5, 1, None), 0.5)
        self.xp.setWindowGeometry.assert_called_once_with(
            "window", -1900, 1015, -1550, 958
        )
        self.xp.setWindowIsVisible.assert_called_once_with("window", 1)
        plugin._draw("window", None)
        self.assertIn("Online", self.xp.drawString.call_args_list[0].args[3])
        plugin.XPluginDisable()
        plugin.XPluginStop()
        self.xp.unregisterFlightLoopCallback.assert_called_once_with(plugin.loop)
        self.xp.destroyWindow.assert_called_once_with("window")
