import json
import tempfile
import unittest
from pathlib import Path

from datalink.windows_hud import HudError, Snapshot, read_snapshot


class SnapshotTests(unittest.TestCase):
    def sample(self, **updates):
        data = {
            "v": 1,
            "connection_id": "conn-42",
            "state": "online",
            "detail": "CPDLC ready",
            "simulator": "Microsoft Flight Simulator",
            "profile": "fans-satcom",
            "updated_at": 1000.0,
            "simulator_pid": 4242,
        }
        data.update(updates)
        return data

    def test_parse_active_and_terminal_states(self):
        snap = Snapshot.parse(self.sample(), connection_id="conn-42", simulator_pid=4242, now=1001)
        self.assertEqual(snap.state, "online")
        self.assertEqual(snap.simulator, "Microsoft Flight Simulator")
        terminal = Snapshot.parse(self.sample(state="disconnected"), connection_id="conn-42",
                                  simulator_pid=4242, now=1001)
        self.assertEqual(terminal.state, "disconnected")

    def test_rejects_bad_version_identity_state_and_pid(self):
        bad_values = (
            {"v": 2},
            {"connection_id": "other"},
            {"state": "unknown"},
            {"simulator_pid": 11},
        )
        for update in bad_values:
            with self.subTest(update=update), self.assertRaises(HudError):
                Snapshot.parse(self.sample(**update), connection_id="conn-42", simulator_pid=4242, now=1001)

    def test_rejects_stale_nonfinite_and_non_numeric_timestamps(self):
        for updated_at in (900.0, float("nan"), "1000"):
            with self.subTest(updated_at=updated_at), self.assertRaises(HudError):
                Snapshot.parse(self.sample(updated_at=updated_at), connection_id="conn-42",
                               simulator_pid=4242, now=1000)

    def test_read_snapshot_from_status_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "status.json"
            path.write_text(json.dumps(self.sample()), encoding="utf-8")
            result = read_snapshot(path, connection_id="conn-42", simulator_pid=4242, now=1001)
            self.assertEqual(result.profile, "fans-satcom")
            path.write_text("{bad json", encoding="utf-8")
            with self.assertRaises(HudError):
                read_snapshot(path, connection_id="conn-42", simulator_pid=4242, now=1001)


if __name__ == "__main__":
    unittest.main()
