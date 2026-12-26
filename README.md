# Sim Datalink

A Python datalink stack for simulated aircraft and ground stations. It carries CM or AFN logon, CPDLC dialogues, and ADS-C contracts over a versioned simulator protocol. Both peers can run locally or in separate simulator processes.

## Run a scenario

Python 3.11 or later is sufficient. Run these commands from the repository root.

```sh
python -m datalink demo --profile fans-satcom
python -m datalink demo --profile atn-vdl
python -m unittest discover -s tests -v
```

The FANS scenario logs on, runs ground- and aircraft-initiated CPDLC dialogues, and exercises ADS-C demand, periodic, and altitude-event reports before cancelling the contract. The ATN scenario uses CM and CPDLC. The transcript shows each received message with its source, destination, and payload.

To run the two simulator peers in separate terminals, use the same profile on both.

```sh
python -m datalink ground --profile fans-vdl --instruction "DESCEND TO FL240"
python -m datalink aircraft --profile fans-vdl --flight SIM240 --response WILCO
```

Both commands use loopback port 8045 by default and exit after one scenario. Use `--host` and `--port` to select the simulator endpoint. `--latency 0.2` adds 200 ms to each send from that peer. `--timeout` controls the wall-clock timeout in seconds.

## Stack profiles

| Profile | Bearer | ATS applications |
| --- | --- | --- |
| `atn-vdl` | VDL | CM, CPDLC |
| `fans-vdl` | VDL | AFN, CPDLC, ADS-C |
| `fans-satcom` | Generic satcom | AFN, CPDLC, ADS-C |

- The bearer frame identifies either the VDL path, with the ARINC 716/750 VHF avionics reference, or the generic satcom path.
- Both ACARS profiles use A618 air/ground addressing and the A620 ground-system interface. They route FANS messages through the A622 ATS-over-ACARS path and character-oriented ATS text through the A623 path.
- The ATN profile models Doc 9705 network addressing and transport/session context. The wire codec checks the profile, bearer, layer routing fields, and application identity before returning a message.
- Each TCP record contains an unsigned four-byte big-endian length followed by a versioned UTF-8 JSON frame, with a 256 KiB frame limit. TCP carries ordered simulator traffic beneath the modeled layers.

The format is specific to this simulator. Real RF, satellite network protocols, OSI/ASN.1 wire interoperability, and operational message catalogs are outside its scope.

## Connect a simulator

Create a `datalink.applications.Airborne` or `Ground` for the local station and give it the same profile as its `datalink.transport.Connection`. On an aircraft connection, send the envelope from `air.logon(flight)`. On either side, pass received envelopes to `station.receive(message)` and send each returned envelope.

For CPDLC uplinks, call `ground.clearance(aircraft, instruction)`. The aircraft can answer with `air.respond(clearance.id, "WILCO")`, `"UNABLE"`, or `"STANDBY"`. STANDBY keeps the dialogue open. For downlinks, call `air.request(text)` and reply from the ground with `ground.reply_request(request.id, "APPROVED")` or `"UNABLE"`.

For ADS-C, install a contract using `ground.contract(aircraft, contract_id, interval_s, event_threshold=200)`. The threshold is the altitude change in feet that triggers an event report. `ground.demand(aircraft, contract_id)` requests a report on the next sample. `ground.cancel_contract(aircraft, contract_id)` ends the contract. Feed simulated elapsed seconds and aircraft telemetry into `air.reports(now, position)` and send its returned envelopes. A position contains latitude and longitude in degrees and altitude in feet. The first sample starts the periodic clock.

```python
position = {"lat": 40.0, "lon": -70.0, "altitude": 35000}
for message in air.reports(sim_time_seconds, position):
    await link.send(message)
```

Use `Connection.connect(host, port, profile)` on a client and `Connection(reader, writer, profile)` on a stream accepted by `asyncio.start_server`. Each connection has a fixed profile. Keep station state for the lifetime of the association and initialize a new station when starting a new scenario. The CLI shows both peer loops. [Peer implementation](datalink/__main__.py)

For A623-style simulator text, send an envelope with `app="ats-text"` and a body such as `{"service": "D-ATIS", "text": "REQUEST ARRIVAL INFORMATION"}` on either FANS bearer. An adapter handles this text directly at the envelope boundary. The codec also accepts DCL and OCL service identifiers.
