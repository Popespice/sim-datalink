import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from datalink.__main__ import _parser, _run, _stop
from datalink.simulators import Simulator
from datalink.status import active_connection, lock_status_path


class AircraftControlsTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_detects_simulator_and_stop_closes_ground_stream(self):
        accepted = asyncio.get_running_loop().create_future()

        def accept(reader, writer):
            accepted.set_result((reader, writer))

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cockpit.json"
            async with await asyncio.start_server(accept, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                parser = _parser()
                start = parser.parse_args([
                    "start", "--profile", "atn-vdl", "--port", str(port),
                    "--status-file", str(path), "--hud", "off",
                ])
                self.assertEqual(start.command, "aircraft")
                simulator = Simulator(key="xplane", name="X-Plane", pid=321)
                with patch("datalink.__main__.select_simulator", return_value=simulator) as detect:
                    aircraft = asyncio.create_task(_run(start))
                    try:
                        reader, writer = await asyncio.wait_for(accepted, 2)
                        try:
                            size = int.from_bytes(await asyncio.wait_for(reader.readexactly(4), 2))
                            await asyncio.wait_for(reader.readexactly(size), 2)
                            snapshot = json.loads(path.read_text())
                            self.assertEqual(snapshot["state"], "logging-on")
                            self.assertEqual(snapshot["simulator_pid"], 321)
                            stop = parser.parse_args(["stop", "--status-file", str(path)])
                            _stop(stop)
                            await asyncio.wait_for(aircraft, 2)
                            self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
                        finally:
                            writer.close()
                            await writer.wait_closed()
                    finally:
                        aircraft.cancel()
                        await asyncio.gather(aircraft, return_exceptions=True)
                detect.assert_called_once_with("auto")
                final = json.loads(path.read_text())
                self.assertEqual(final["state"], "disconnected")
                self.assertEqual(final["detail"], "Stopped by user")
                self.assertIsNone(active_connection(path))
                self.assertEqual(list(path.parent.glob("*.stop-*")), [])

    def test_status_file_slot_prevents_a_second_writer(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cockpit.json"
            with lock_status_path(path):
                with self.assertRaises(ValueError), lock_status_path(path):
                    self.fail("the same status slot was reserved twice")
            with lock_status_path(path):
                self.assertTrue(path.with_suffix(".json.lock").exists())
