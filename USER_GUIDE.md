# Sim Datalink user guide

Sim Datalink connects a simulator-side aircraft process to a ground-side process over TCP. It detects a supported simulator, writes local connection status for cockpit displays, and can show a Windows status HUD.

The current aircraft CLI runs a scripted flight-sim scenario. Simulator detection and the HUD do not yet read live aircraft state from the simulator.

## Windows installation

1. Install Python 3.11 or later from [python.org](https://www.python.org/downloads/windows/). In the installer, include Tcl/Tk if you want the Windows HUD. The HUD uses Python's built-in Tk support.
2. Build the standalone script from a repository checkout in PowerShell.

   ```powershell
   py -3 scripts/build_package.py
   ```

3. The script is written to `dist\sim-datalink.pyz`. You can move that file to another folder on the same computer. It contains the Sim Datalink Python package and does not need a separate project install.

## Start and stop

Start the ground peer and aircraft from two PowerShell windows. Both commands must use the same profile, host, and port.

```powershell
py -3 .\sim-datalink.pyz ground --profile fans-vdl
py -3 .\sim-datalink.pyz start --profile fans-vdl
```

The default ground endpoint is `127.0.0.1:8045`. The aircraft checks for MSFS 2020, MSFS 2024, or X-Plane and prints the detected name and process ID before connecting.

Stop the aircraft by pressing **Ctrl+C** in its window, or run this from another PowerShell window.

```powershell
py -3 .\sim-datalink.pyz stop
```

When one local aircraft connection is active, `stop` selects it automatically. If several are active, select the relevant simulator. Pass the same custom status file if you set one at startup.

```powershell
py -3 .\sim-datalink.pyz stop --simulator msfs2024
py -3 .\sim-datalink.pyz stop --status-file C:\Users\Pilot\AppData\Local\SimDatalink\my-status.json
```

The aircraft process also disconnects on its own if the scenario finishes or its configured timeout expires.

## Connection settings

The aircraft command accepts the following options.

| Setting | Default | Purpose |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Ground peer name or address |
| `--port` | `8045` | Ground peer TCP port |
| `--profile` | `fans-satcom` | Protocol profile |
| `--simulator` | `auto` | `auto`, `msfs2020`, `msfs2024`, `xplane`, or `none` |
| `--flight` | `SIM123` | Simulated flight identifier |
| `--response` | `WILCO` | Simulated reply to ground clearance |
| `--timeout` | `30` seconds | Maximum scenario duration |
| `--latency` | `0` seconds | Simulated one-way send delay |
| `--hud` | `auto` | Windows overlay setting: `auto`, `on`, or `off` |
| `--status-file` | per-simulator file | Local snapshot path for cockpit displays |
| `--log-file` | per-command log | Override the diagnostic log path |

A manual simulator setting must match one running process of that simulator. If detection finds more than one simulator or multiple instances of a simulator, choose the simulator explicitly. Use `--simulator none` to run without process detection. Without a simulator, no simulator-window HUD appears.

Pick one FANS or ATN profile and use it on both ground and aircraft peers.

| Profile | Bearer model | Applications |
| --- | --- | --- |
| `fans-vdl` | VDL | AFN, CPDLC, ADS-C |
| `fans-satcom` | Generic satcom | AFN, CPDLC, ADS-C |
| `atn-vdl` | VDL | CM, CPDLC |

For a ground system on another computer, set `--host` to its reachable address on both launch commands as appropriate, and configure the ground process with its listening port. For example, start ground with `ground --host 0.0.0.0 --port 8045`, then start the aircraft with `start --host 192.168.1.20 --port 8045`. Permit that TCP port on the host firewall and use an address reachable only by the intended sim network.

## In-game status

On Windows, the HUD starts automatically when a supported simulator was detected. It is a small, click-through overlay at the upper left while that simulator is the foreground application. It shows connection, logon, online, disconnect, and error status. It closes a few seconds after the session ends. Use `--hud off` to disable it. `--hud on` requests it explicitly and reports an error if the HUD is unavailable.

X-Plane can also display a native plugin panel.

1. Install XPPython3 following its installation instructions.
2. Copy `integrations/xplane/PI_SimDatalink.py` from this repository into X-Plane's `Resources/plugins/PythonPlugins/` folder.
3. Reload Python plugins or restart X-Plane.
4. Start the aircraft command with `--simulator xplane --hud off` if you want the native panel without the Windows overlay.

The plugin reads a local status snapshot and does not connect to the datalink itself. Its default location is `~/.sim-datalink/status-<simulator-pid>.json`. The `--status-file` option changes the snapshot path, so configure the X-Plane plugin to use the same file before starting the aircraft command.

## Logs and troubleshooting

Logs rotate automatically and retain two older files. Windows defaults to `%LOCALAPPDATA%\SimDatalink\logs`. The aircraft, ground, and HUD processes use `aircraft.log`, `ground.log`, and `hud.log`. Use `--log-file PATH` to choose a file for a command.

- If startup says no simulator was detected, check that the simulator is already running. Choose `--simulator none` for a standalone connection.
- If detection reports several running simulators, choose the intended one with `--simulator`.
- If connection is refused, check the ground process, `--host`, `--port`, and firewall.
- If ground and aircraft report incompatible frames, set the same `--profile` on each.
- If the Windows HUD does not appear, confirm the simulator is in windowed or borderless mode and Python includes Tcl/Tk. Check `hud.log`.
- If `stop` cannot find a session, leave the aircraft process running and pass its `--status-file` path.

## Developers

Run a local loopback scenario with `python -m datalink demo --profile fans-satcom`. Run the unit suite with `python -m unittest discover -s tests -v`. Build the standalone archive with `python scripts/build_package.py`.

The stack is for flight simulation. Its JSON framing is not interoperable with real aviation equipment or networks.
