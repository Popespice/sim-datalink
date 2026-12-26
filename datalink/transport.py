"""Length-prefixed transport for simulator peers over an asyncio TCP stream."""

from __future__ import annotations

import asyncio
import math
import struct
from types import TracebackType
from typing import Self

from .protocol import PROFILES, Envelope, ProtocolError, decode, encode

_MAX_FRAME_BYTES = 256 * 1024
_LENGTH = struct.Struct("!I")


def _validate_options(profile: str, latency_s: float) -> None:
    if profile not in PROFILES:
        raise ProtocolError(f"unknown profile {profile!r}")
    if not math.isfinite(latency_s) or latency_s < 0:
        raise ValueError("latency_s must be finite and nonnegative")


class Connection:
    """One ordered simulator connection with a fixed stack profile.

    Send calls can run concurrently. Receive calls are serialized. A receive
    cancelled after consuming part of a frame closes the stream.
    """

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        profile: str,
        *,
        latency_s: float = 0.0,
    ) -> None:
        _validate_options(profile, latency_s)
        self._reader = reader
        self._writer = writer
        self._profile = profile
        self._latency_s = latency_s
        self._send_lock = asyncio.Lock()
        self._receive_lock = asyncio.Lock()

    @classmethod
    async def connect(
        cls, host: str, port: int, profile: str, *, latency_s: float = 0.0
    ) -> Self:
        _validate_options(profile, latency_s)
        reader, writer = await asyncio.open_connection(host, port)
        return cls(reader, writer, profile, latency_s=latency_s)

    @property
    def profile(self) -> str:
        return self._profile

    async def send(self, envelope: Envelope) -> None:
        payload = encode(envelope, self._profile)
        if not 0 < len(payload) <= _MAX_FRAME_BYTES:
            raise ProtocolError("encoded frame length is out of bounds")
        async with self._send_lock:
            if self._latency_s:
                await asyncio.sleep(self._latency_s)
            self._writer.write(_LENGTH.pack(len(payload)) + payload)
            await self._writer.drain()

    async def receive(self) -> Envelope:
        async with self._receive_lock:
            try:
                header = await self._reader.readexactly(_LENGTH.size)
            except asyncio.IncompleteReadError as error:
                if not error.partial:
                    raise EOFError("peer closed the connection") from None
                self._writer.close()
                raise ProtocolError("truncated frame header") from error

            size = _LENGTH.unpack(header)[0]
            if not 0 < size <= _MAX_FRAME_BYTES:
                self._writer.close()
                raise ProtocolError("incoming frame length is out of bounds")
            try:
                payload = await self._reader.readexactly(size)
            except asyncio.IncompleteReadError as error:
                self._writer.close()
                raise ProtocolError("truncated frame payload") from error
            except asyncio.CancelledError:
                self._writer.close()
                raise
            return decode(payload, self._profile)

    async def close(self) -> None:
        self._writer.close()
        await self._writer.wait_closed()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            await self.close()
        except OSError:
            if exc_type is None:
                raise
