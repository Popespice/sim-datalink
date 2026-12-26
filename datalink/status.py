"""Publish local aircraft-session status for cockpit displays."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .diagnostics import LOGGER
from .simulators import Simulator


def default_status_path(simulator_pid: int | None = None) -> Path:
    suffix = simulator_pid if simulator_pid is not None else "standalone"
    return Path.home() / ".sim-datalink" / f"status-{suffix}.json"


def active_connection(path: Path) -> str | None:
    try:
        with path.open(encoding="utf-8") as stream:
            payload = json.loads(stream.read(4096))
        connection_id = payload["connection_id"]
        age = time.time() - payload["updated_at"]
        if (
            payload["v"] == 1
            and payload["state"] in ("connecting", "connected", "logging-on", "online")
            and 0 <= age <= 10
            and re.fullmatch(r"[0-9a-f]{32}", connection_id)
        ):
            return connection_id
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _stop_path(path: Path, connection_id: str) -> Path:
    return path.with_name(f"{path.name}.stop-{connection_id}")


def request_stop(path: Path) -> None:
    connection_id = active_connection(path)
    if connection_id is None:
        raise ValueError(f"No active datalink session at {path}.")
    _stop_path(path, connection_id).touch()


@contextmanager
def lock_status_path(path: Path) -> Iterator[None]:
    """A status slot has one writer. The OS releases its lock on exit."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(f"{path.name}.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError(f"Cannot reserve the datalink status slot at {path}: {error}") from error
        yield


class StatusPublisher:
    """Write complete, replaceable snapshots for a single aircraft connection."""

    def __init__(
        self, path: Path, simulator: Simulator | None, profile: str
    ) -> None:
        self.path = path.expanduser().absolute()
        self.connection_id = uuid.uuid4().hex
        self._simulator = simulator
        self._profile = profile
        self._state = "disconnected"
        self._detail = ""
        self._warned = False
        self._stop_path = _stop_path(self.path, self.connection_id)

    def update(self, state: str, detail: str) -> None:
        self._state = state
        self._detail = detail[:300]
        LOGGER.info("Aircraft status=%s", state)
        self.refresh()

    def refresh(self) -> None:
        snapshot = {
            "v": 1,
            "connection_id": self.connection_id,
            "simulator": self._simulator.name if self._simulator else "",
            "simulator_pid": self._simulator.pid if self._simulator else None,
            "profile": self._profile,
            "state": self._state,
            "detail": self._detail,
            "updated_at": time.time(),
        }
        try:
            self._replace(snapshot)
        except OSError as error:
            if not self._warned:
                message = f"Status display unavailable at {self.path}: {error}"
                if LOGGER.handlers:
                    LOGGER.warning("%s", message)
                print(message, file=sys.stderr)
                self._warned = True
        else:
            self._warned = False

    def _replace(self, snapshot: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        staged = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as stream:
                staged = Path(stream.name)
                json.dump(snapshot, stream, ensure_ascii=True)
            staged.replace(self.path)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)

    async def monitor(self) -> None:
        """Keep status fresh and return when this connection is asked to stop."""
        while True:
            for _ in range(8):
                if self._stop_path.exists():
                    return
                await asyncio.sleep(0.25)
            self.refresh()

    def clear_stop_request(self) -> None:
        try:
            self._stop_path.unlink(missing_ok=True)
        except OSError:
            # The marker cannot match a future connection ID.
            pass
