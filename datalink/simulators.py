"""Discover running desktop flight simulators using local process metadata.

Detection does not connect to a simulator or establish an aviation datalink.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
import io
import os
from pathlib import Path
import subprocess
import sys


class SimulatorDetectionError(ValueError):
    """A simulator selection is invalid, unavailable, or ambiguous."""


@dataclass(frozen=True)
class Simulator:
    key: str
    name: str
    pid: int


SIMULATOR_NAMES = {
    "msfs2020": "Microsoft Flight Simulator 2020",
    "msfs2024": "Microsoft Flight Simulator 2024",
    "xplane": "X-Plane",
}


def _identify(executable: str) -> str | None:
    # Both path separators are understood regardless of the host OS.
    name = executable.replace('\\', '/').rstrip('/').rsplit('/', 1)[-1].casefold()
    return {
        'flightsimulator.exe': 'msfs2020',
        'flightsimulator2024.exe': 'msfs2024',
        'x-plane.exe': 'xplane',
        'x-plane': 'xplane',
        'x-plane-x86_64': 'xplane',
    }.get(name)


def _linux_processes():
    try:
        entries = list(Path('/proc').iterdir())
    except OSError:
        return
    for entry in entries:
        if not entry.name.isdigit():
            continue
        # comm is limited to 15 bytes. exe and argv[0] preserve long names.
        candidates = []
        try:
            candidates.append(os.readlink(entry / 'exe'))
        except OSError:
            pass
        try:
            candidates.append((entry / 'cmdline').read_bytes().split(b'\0', 1)[0].decode('utf-8', 'surrogateescape'))
        except OSError:
            pass
        try:
            candidates.append((entry / 'comm').read_text(errors='surrogateescape').strip())
        except OSError:
            pass
        for candidate in candidates:
            key = _identify(candidate)
            if key:
                yield key, int(entry.name)
                break


def _windows_processes():
    tasklist = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tasklist.exe"
    try:
        result = subprocess.run(
            [tasklist, "/FO", "CSV", "/NH"], capture_output=True,
            text=True, errors="replace", check=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SimulatorDetectionError('could not enumerate Windows processes') from exc
    for row in csv.reader(io.StringIO(result.stdout)):
        if len(row) < 2:
            continue
        key = _identify(row[0])
        try:
            pid = int(row[1].replace(',', ''))
        except ValueError:
            continue
        if key and pid > 0:
            yield key, pid


def _macos_processes():
    try:
        result = subprocess.run(
            ["/bin/ps", "-axo", "pid=,comm="], capture_output=True,
            text=True, errors="replace", check=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SimulatorDetectionError('could not enumerate macOS processes') from exc
    for line in result.stdout.splitlines():
        fields = line.strip().split(None, 1)
        if len(fields) != 2:
            continue
        try:
            pid = int(fields[0])
        except ValueError:
            continue
        key = _identify(fields[1])
        if key and pid > 0:
            yield key, pid


def select_simulator(selection: str = 'auto') -> Simulator | None:
    """Select one running process, or return None if auto finds none.

    Multiple matching processes are ambiguous, including multiple instances of
    the same simulator. An explicit selection must match exactly one process.
    """
    if not isinstance(selection, str) or selection not in (*SIMULATOR_NAMES, 'auto'):
        raise SimulatorDetectionError(f'unknown simulator selection: {selection!r}')
    if sys.platform.startswith('linux'):
        processes = _linux_processes()
    elif sys.platform == 'win32':
        processes = _windows_processes()
    elif sys.platform == 'darwin':
        processes = _macos_processes()
    else:
        processes = ()
    matches = {(key, pid) for key, pid in processes if selection == 'auto' or selection == key}
    if len(matches) > 1:
        keys = sorted({key for key, _ in matches})
        if len(keys) > 1:
            names = ", ".join(keys)
            raise SimulatorDetectionError(f"Multiple simulators detected ({names}). Choose --simulator.")
        raise SimulatorDetectionError(f"Multiple {SIMULATOR_NAMES[keys[0]]} processes are running.")
    if not matches:
        if selection == 'auto':
            return None
        raise SimulatorDetectionError(f'{SIMULATOR_NAMES[selection]} is not running')
    key, pid = matches.pop()
    return Simulator(key, SIMULATOR_NAMES[key], pid)
