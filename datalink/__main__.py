"""Run a repeatable datalink scenario with simulated aircraft and ATC peers."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from .applications import Airborne, Ground
from .diagnostics import LOGGER, configure_logging
from .protocol import PROFILES, Envelope
from .simulators import SIMULATOR_NAMES, Simulator, select_simulator
from .status import (
    StatusPublisher,
    active_connection,
    default_status_path,
    lock_status_path,
    request_stop,
)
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


async def _aircraft(
    link: Connection, flight: str, response: str, status: StatusPublisher | None = None
) -> None:
    air = Airborne(_AIRCRAFT, _GROUND, link.profile)
    request = air.logon(flight)
    if status:
        status.update("logging-on", f"{request.app.upper()} logon to {_GROUND}")
    await link.send(request)
    air.receive(await _receive(link, request.app, "accept"))
    if status:
        status.update("online", f"{request.app.upper()} accepted by {_GROUND}")
    clearance = await _receive(link, "cpdlc", "clearance")
    air.receive(clearance)
    await link.send(air.respond(clearance.id, response))
    air.receive(await _receive(link, "cpdlc", "closure"))

    await link.send(air.request("REQUEST DIRECT SIM01"))
    air.receive(await _receive(link, "cpdlc", "request-reply"))
    if status:
        status.update("online", "CPDLC exchange complete")

    if "ads-c" in PROFILES[link.profile]["apps"]:
        contract = await _receive(link, "ads-c", "contract")
        await _send_all(link, air.receive(contract))
        if status:
            status.update("online", "ADS-C contract active")
        await _send_all(link, air.reports(0, _POSITION))
        air.receive(await _receive(link, "ads-c", "demand"))
        await _send_all(link, air.reports(5, _POSITION))
        await _send_all(link, air.reports(_INTERVAL, _POSITION))
        climb = {**_POSITION, "altitude": _POSITION["altitude"] + 300}
        await _send_all(link, air.reports(_INTERVAL + 5, climb))
        await _send_all(link, air.receive(await _receive(link, "ads-c", "cancel")))
        if status:
            status.update("online", "ADS-C contract closed")


def _select_simulator(selection: str) -> Simulator | None:
    return None if selection == "none" else select_simulator(selection)


def _launch_hud(
    mode: str, simulator: Simulator | None, status: StatusPublisher
) -> subprocess.Popen | None:
    if mode == "off":
        return None
    if sys.platform != "win32" or simulator is None:
        if mode == "on":
            raise ValueError("The desktop HUD requires Windows and a detected simulator.")
        return None
    archive = getattr(__loader__, "archive", None)
    entry = [sys.executable, archive] if archive else [sys.executable, "-m", "datalink"]
    try:
        return subprocess.Popen(
            [*entry, "_hud", "--pid", str(simulator.pid), "--file", str(status.path),
             "--connection-id", status.connection_id],
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError as error:
        if mode == "on":
            raise
        LOGGER.exception("Could not start Windows HUD")
        print(f"Windows HUD unavailable: {error}", file=sys.stderr)
        return None


async def _connect(args: argparse.Namespace, status: StatusPublisher) -> None:
    async with asyncio.timeout(args.timeout):
        async with await Connection.connect(
            args.host, args.port, args.profile, latency_s=args.latency
        ) as aircraft:
            status.update("connected", f"Ground link established to {args.host}:{args.port}")
            await _aircraft(aircraft, args.flight, args.response, status)


async def _run_aircraft(args: argparse.Namespace) -> None:
    simulator = await asyncio.to_thread(_select_simulator, args.simulator)
    if simulator:
        print(f"Detected {simulator.name} (PID {simulator.pid})", flush=True)
    elif args.simulator == "auto":
        print("No supported simulator detected. Running standalone.", flush=True)
    path = args.status_file or default_status_path(simulator.pid if simulator else None)
    path = path.expanduser().absolute()
    LOGGER.info("Aircraft simulator=%s status=%s", simulator.name if simulator else "standalone", path)
    with lock_status_path(path):
        await _run_aircraft_session(args, simulator, StatusPublisher(path, simulator, args.profile))


async def _run_aircraft_session(
    args: argparse.Namespace, simulator: Simulator | None, status: StatusPublisher
) -> None:
    status.update("connecting", f"Ground link {args.host}:{args.port}")
    children: list[asyncio.Task] = []
    hud = None
    try:
        hud = _launch_hud(args.hud, simulator, status)
        operation = asyncio.create_task(_connect(args, status))
        monitor = asyncio.create_task(status.monitor())
        children = [operation, monitor]
        done, _ = await asyncio.wait(children, return_when=asyncio.FIRST_COMPLETED)
        if operation in done:
            await operation
            status.update("disconnected", "Scenario complete")
        else:
            await monitor
            LOGGER.info("Aircraft stop requested")
            print("Datalink stopped.", flush=True)
            status.update("disconnected", "Stopped by user")
    except asyncio.CancelledError:
        status.update("disconnected", "Stopped by user")
        raise
    except TimeoutError:
        status.update("error", "Connection or scenario timed out")
        raise
    except Exception as error:
        status.update("error", str(error))
        raise
    finally:
        for child in children:
            child.cancel()
        await asyncio.gather(*children, return_exceptions=True)
        status.clear_stop_request()
        if hud is not None:
            hud.poll()


def _stop(args: argparse.Namespace) -> None:
    path = args.status_file
    if path is None and args.simulator == "auto":
        active = [
            candidate for candidate in default_status_path().parent.glob("status-*.json")
            if active_connection(candidate)
        ]
        if not active:
            raise ValueError("No active aircraft datalink session found.")
        if len(active) > 1:
            raise ValueError("Multiple aircraft sessions are active. Choose --simulator or --status-file.")
        path = active[0]
    elif path is None:
        simulator = _select_simulator(args.simulator)
        path = default_status_path(simulator.pid if simulator else None)
    request_stop(path.expanduser().absolute())
    print("Aircraft stop requested.", flush=True)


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
    if args.command == "aircraft":
        await _run_aircraft(args)
        return
    async with asyncio.timeout(args.timeout):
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
    aircraft = commands.add_parser(
        "aircraft", aliases=["start"], help="connect the aircraft to a ground peer"
    )
    aircraft.set_defaults(command="aircraft")
    aircraft.add_argument(
        "--hud", choices=("auto", "on", "off"), default="auto", help="Windows cockpit HUD visibility"
    )
    stop = commands.add_parser("stop", help="disconnect a running aircraft session")
    for command in (aircraft, stop):
        command.add_argument(
            "--simulator", choices=("auto", *SIMULATOR_NAMES, "none"), default="auto",
            help="auto-detect, select a specific simulator, or run standalone",
        )
        command.add_argument("--status-file", type=Path, help="override the local status snapshot")
    for name in ("demo", "ground", "aircraft"):
        command = commands.choices[name]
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
    for command in (commands.choices["demo"], commands.choices["ground"], aircraft, stop):
        command.add_argument("--log-file", type=Path, help="override the rolling diagnostics log")
    return parser


def _setup_logging(command: str, path: Path | None = None) -> Path | None:
    try:
        return configure_logging(command, path)
    except OSError as error:
        print(f"Could not open diagnostics log: {error}", file=sys.stderr)
        return None


def _run_hud(argv: list[str]) -> None:
    from .windows_hud import main as hud_main

    _setup_logging("hud")
    try:
        raise SystemExit(hud_main(argv))
    except SystemExit as error:
        if error.code:
            LOGGER.error("Windows HUD exited with status %s", error.code)
        raise
    except Exception:
        LOGGER.exception("Windows HUD failed")
        raise SystemExit(1) from None


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "_hud":
        _run_hud(sys.argv[2:])
    parser = _parser()
    args = parser.parse_args()
    if args.command != "stop":
        if not math.isfinite(args.latency) or args.latency < 0:
            parser.error("--latency must be finite and nonnegative")
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            parser.error("--timeout must be finite and positive")
        if not 0 <= args.port <= 65535 or (args.command == "aircraft" and args.port == 0):
            parser.error("invalid port")
    log_path = _setup_logging(args.command, args.log_file)
    LOGGER.info("Starting %s profile=%s host=%s port=%s", args.command,
                getattr(args, "profile", None), getattr(args, "host", None), getattr(args, "port", None))
    log_hint = f" Details in {log_path}." if log_path else ""
    try:
        if args.command == "stop":
            _stop(args)
        else:
            asyncio.run(_run(args))
        LOGGER.info("Finished %s", args.command)
    except KeyboardInterrupt:
        LOGGER.info("Stopped %s from terminal", args.command)
        parser.exit(130, "Datalink stopped.\n")
    except TimeoutError:
        LOGGER.exception("Scenario timed out")
        parser.exit(1, f"Scenario timed out. Check the peer, profile, and latency.{log_hint}\n")
    except (EOFError, ValueError, OSError) as error:
        LOGGER.exception("%s failed", args.command)
        parser.exit(1, f"{error}{log_hint}\n")
    except Exception:
        LOGGER.exception("Unexpected %s failure", args.command)
        parser.exit(1, f"Unexpected datalink failure.{log_hint}\n")


if __name__ == "__main__":
    main()
