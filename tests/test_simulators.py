import subprocess
import unittest
from unittest.mock import patch

from datalink.simulators import (Simulator, SimulatorDetectionError, select_simulator,
                                 _identify, _windows_processes, _macos_processes, _linux_processes)


class DetectionTests(unittest.TestCase):
    def test_exact_executable_names(self):
        for name, key in [('FlightSimulator.exe', 'msfs2020'), ('FlightSimulator2024.exe', 'msfs2024'),
                          ('C:\\Games\\X-Plane.exe', 'xplane'), ('/Games/X-Plane 12/X-Plane.app/Contents/MacOS/X-Plane', 'xplane'),
                          ('/home/test/X-Plane-x86_64', 'xplane')]:
            with self.subTest(name=name): self.assertEqual(_identify(name), key)
        for name in ('FlightSimulatorInstaller.exe', 'X-Plane-updater.exe', 'X-Plane-x86_64.old', 'NotX-Plane.exe'):
            self.assertIsNone(_identify(name))

    @patch('datalink.simulators.sys.platform', 'win32')
    @patch('datalink.simulators.subprocess.run')
    def test_windows_csv(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, '"FlightSimulator2024.exe","1,234","Console","1","123 K"\n"X-Plane-updater.exe","45"\n')
        self.assertEqual(select_simulator(), Simulator('msfs2024', 'Microsoft Flight Simulator 2024', 1234))

    @patch('datalink.simulators.sys.platform', 'darwin')
    @patch('datalink.simulators.subprocess.run')
    def test_macos_spaces(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, '  42 /Applications/X-Plane 12/X-Plane.app/Contents/MacOS/X-Plane\n  43 /tmp/X-Plane Installer\n')
        self.assertEqual(select_simulator(), Simulator('xplane', 'X-Plane', 42))

    @patch('datalink.simulators.sys.platform', 'linux')
    @patch('datalink.simulators._linux_processes')
    def test_selection(self, processes):
        processes.return_value = []
        self.assertIsNone(select_simulator())
        with self.assertRaises(SimulatorDetectionError): select_simulator('xplane')
        with self.assertRaises(SimulatorDetectionError): select_simulator('bad')
        processes.return_value = [('xplane', 1), ('msfs2020', 2)]
        with self.assertRaises(SimulatorDetectionError): select_simulator()
        self.assertEqual(select_simulator('xplane').pid, 1)
        processes.return_value = [('xplane', 1), ('xplane', 2)]
        with self.assertRaises(SimulatorDetectionError): select_simulator('xplane')

    @patch('datalink.simulators.os.readlink')
    @patch('datalink.simulators.Path.iterdir')
    @patch('datalink.simulators.Path.read_bytes')
    @patch('datalink.simulators.Path.read_text')
    def test_linux_untruncated_exe(self, read_text, read_bytes, iterdir, readlink):
        from pathlib import Path
        iterdir.return_value = [Path('/proc/123')]
        readlink.return_value = '/games/X-Plane 12/X-Plane-x86_64'
        read_bytes.return_value = b'/games/X-Plane 12/X-Plane-x86_64\0'
        read_text.return_value = 'X-Plane-x86_6\n'
        self.assertEqual(list(_linux_processes()), [('xplane', 123)])


if __name__ == '__main__': unittest.main()
