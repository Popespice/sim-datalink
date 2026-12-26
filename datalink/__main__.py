"""Run a repeatable datalink scenario with simulated aircraft and ATC peers."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from .applications import Airborne, Ground
from .protocol import PROFILES, Envelope
from .transport import Connection

_AIRCRAFT = "N123SIM"
_GROUND = "SIMCTR"
_POSITION = {"lat": 40.0, "lon": -70.0, "altitude": 35000}
_INTERVAL = 15


async def _receive(link: Connection, app: str, kind: str) -> Envelope:
    message = await link.receive()
    if (message.app, message.kind) != (app, kind):
        raise ValueError(f"expected {app}/{kind}, received {message.app}/{message.kind}")
    body = json.dumps(message.body, ensure_ascii=True, sort_keys=True)
    print(f"{message.src} -> {message.dst}  {message.app}/{message.kind}  {body}", flush=True)
    return message


async def _send_all(link: Connection, messages: list[Envelope]) -> None:
    for message in messages:
        await link.send(message)


async def _ground(link: Connection, instruction: str) -> None:
    ground = Ground(_GROUND, link.profile)
    apps = PROFILES[link.profile]["apps"]
    request = await _receive(link, "afn" if "afn" in apps else "cm", "request")
    await _send_all(link, ground.receive(request))
    await link.send(ground.clearance(request.src, instruction))
    reply = await _receive(link, "cpdlc", "response")
    await _send_all(link, ground.receive(reply))

    pilot_request = await _receive(link, "cpdlc", "request")
    ground.receive(pilot_request)
    await link.send(ground.reply_request(pilot_request.id, "APPROVED"))

    if "ads-c" in apps:
        await link.send(ground.contract(request.src, "position", _INTERVAL, event_threshold=200))
        ground.receive(await _receive(link, "ads-c", "contract-accepted"))
        await link.send(ground.demand(request.src, "position"))
        for _ in range(3):
            ground.receive(await _receive(link, "ads-c", "report"))
        await link.send(ground.cancel_contract(request.src, "position"))
        ground.receive(await _receive(link, "ads-c", "contract-cancelled"))


async def _aircraft(link: Connection, flight: str, response: str) -> None:
    air = Airborne(_AIRCRAFT, _GROUND, link.profile)
    request = air.logon(flight)
    await link.send(request)
    air.receive(await _receive(link, request.app, "accept"))
    clearance = await _receive(link, "cpdlc", "clearance")
    air.receive(clearance)
    await link.send(air.respond(clearance.id, response))
    air.receive(await _receive(link, "cpdlc", "closure"))

    await link.send(air.request("REQUEST DIRECT SIM01"))
    air.receive(await _receive(link, "cpdlc", "request-reply"))

    if "ads-c" in PROFILES[link.profile]["apps"]:
        contract = await _receive(link, "ads-c", "contract")
        await _send_all(link, air.receive(contract))
        await _send_all(link, air.reports(0, _POSITION))
        air.receive(await _receive(link, "ads-c", "demand"))
        await _send_all(link, air.reports(5, _POSITION))
        await _send_all(link, air.reports(_INTERVAL, _POSITION))
        climb = {**_POSITION, "altitude": _POSITION["altitude"] + 300}
        await _send_all(link, air.reports(_INTERVAL + 5, climb))
        await _send_all(link, air.receive(await _receive(link, "ads-c", "cancel")))


@asynccontextmanager
async def _listen(
    host: str, port: int, profile: str, latency_s: float
) -> AsyncIterator[tuple[int, asyncio.Future[Connection]]]:
    incoming = asyncio.get_running_loop().create_future()

    def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if incoming.done():
            writer.close()
        else:
            incoming.set_result(Connection(reader, writer, profile, latency_s=latency_s))

    async with await asyncio.start_server(accept, host, port) as server:
        address = server.sockets[0].getsockname()
        try:
            yield address[1], incoming
        finally:
            if incoming.done() and not incoming.cancelled():
                await incoming.result().close()
            else:
                incoming.cancel()


async def _run(args: argparse.Namespace) -> None:
    async with asyncio.timeout(args.timeout):
        if args.command == "aircraft":
            async with await Connection.connect(
                args.host, args.port, args.profile, latency_s=args.latency
            ) as aircraft:
                await _aircraft(aircraft, args.flight, args.response)
            return

        async with _listen(args.host, args.port, args.profile, args.latency) as (port, incoming):
            if args.command == "ground":
                print(f"Ground listening on {args.host}:{port} ({args.profile})", flush=True)
                await _ground(await incoming, args.instruction)
                return

            async with await Connection.connect(
                args.host, port, args.profile, latency_s=args.latency
            ) as aircraft:
                ground_task = asyncio.create_task(_ground(await incoming, args.instruction))
                air_task = asyncio.create_task(_aircraft(aircraft, args.flight, args.response))
                try:
                    await asyncio.gather(ground_task, air_task)
                finally:
                    ground_task.cancel()
                    air_task.cancel()
                    await asyncio.gather(ground_task, air_task, return_exceptions=True)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sim-datalink", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="run both peers over loopback")
    commands.add_parser("ground", help="listen for one scenario as the ground peer")
    commands.add_parser("aircraft", help="connect to a ground peer and fly the scenario")
    for name, command in commands.choices.items():
        command.add_argument("--profile", choices=PROFILES, default="fans-satcom")
        command.add_argument("--latency", type=float, default=0.0, help="one-way delay in seconds")
        command.add_argument("--timeout", type=float, default=30.0, help="scenario timeout in seconds")
        if name == "demo":
            command.set_defaults(host="127.0.0.1", port=0)
        else:
            command.add_argument("--host", default="127.0.0.1")
            command.add_argument("--port", type=int, default=8045)
        if name != "aircraft":
            command.add_argument("--instruction", default="CLIMB TO FL350")
        if name != "ground":
            command.add_argument("--flight", default="SIM123")
            command.add_argument("--response", choices=("WILCO", "UNABLE"), default="WILCO")
    return parser


def main() -> None:
    parser = _parser()
    args = parser.parse_args()
    if not math.isfinite(args.latency) or args.latency < 0:
        parser.error("--latency must be finite and nonnegative")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be finite and positive")
    if not 0 <= args.port <= 65535 or (args.command == "aircraft" and args.port == 0):
        parser.error("invalid port")
    try:
        asyncio.run(_run(args))
    except TimeoutError:
        parser.exit(1, "Scenario timed out. Check the peer, profile, and latency.\n")
    except (EOFError, ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
