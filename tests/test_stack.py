import asyncio
import unittest
from contextlib import asynccontextmanager

from datalink.applications import Airborne, Ground
from datalink.transport import Connection


@asynccontextmanager
async def link(profile):
    """Run both sides of an independent TCP link on an ephemeral port."""
    accepted = asyncio.get_running_loop().create_future()

    def accept(reader, writer):
        accepted.set_result(Connection(reader, writer, profile))

    async with await asyncio.start_server(accept, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        async with await Connection.connect("127.0.0.1", port, profile) as client:
            async with await asyncio.wait_for(accepted, 2) as ground:
                yield client, ground


async def transfer(message, sender, receiver):
    await asyncio.wait_for(sender.send(message), 2)
    return await asyncio.wait_for(receiver.receive(), 2)


class StackTests(unittest.IsolatedAsyncioTestCase):
    async def run_logon_and_clearance(self, profile, logon_app, *, ads_c=False):
        air = Airborne("N123SIM", "SIMCTR", profile)
        ground = Ground("SIMCTR", profile)

        async with link(profile) as (air_side, ground_side):
            request = await transfer(air.logon("SIM123"), air_side, ground_side)
            self.assertEqual((request.src, request.dst), ("N123SIM", "SIMCTR"))
            self.assertEqual(request.app, logon_app)
            accepted, = ground.receive(request)
            reply = await transfer(accepted, ground_side, air_side)
            self.assertEqual(air.receive(reply), [])

            clearance = ground.clearance("N123SIM", "CLIMB TO FL350")
            received = await transfer(clearance, ground_side, air_side)
            self.assertEqual(received.id, clearance.id)
            self.assertEqual(received.body["instruction"], "CLIMB TO FL350")
            self.assertEqual(air.receive(received), [])

            standby = air.respond(received.id, "STANDBY")
            self.assertEqual(ground.receive(await transfer(standby, air_side, ground_side)), [])
            response = air.respond(received.id, "WILCO")
            received = await transfer(response, air_side, ground_side)
            closed, = ground.receive(received)
            self.assertEqual(closed.body["response"], "WILCO")
            self.assertEqual(air.receive(await transfer(closed, ground_side, air_side)), [])
            self.assertEqual(ground.dialogue_results[clearance.id], "WILCO")

            request = air.request("REQUEST FL370")
            received = await transfer(request, air_side, ground_side)
            self.assertEqual(received.id, request.id)
            self.assertEqual(ground.receive(received), [])
            reply = ground.reply_request(request.id, "APPROVED")
            received = await transfer(reply, ground_side, air_side)
            self.assertEqual(received.body["in_reply_to"], request.id)
            self.assertEqual(received.body["response"], "APPROVED")
            self.assertEqual(air.receive(received), [])
            self.assertEqual(air.request_results[request.id], "APPROVED")

            if ads_c:
                await self.run_ads_c_contract(air, ground, air_side, ground_side)

    async def run_ads_c_contract(self, air, ground, air_side, ground_side):
        contract = ground.contract("N123SIM", "periodic", 15, event_threshold=200)
        received = await transfer(contract, ground_side, air_side)
        acknowledged, = air.receive(received)
        self.assertEqual(acknowledged.kind, "contract-accepted")
        self.assertEqual(
            ground.receive(await transfer(acknowledged, air_side, ground_side)), []
        )

        position = {"lat": 40.0, "lon": -70.0, "altitude": 35000}
        self.assertEqual(air.reports(100, position), [])
        demand = ground.demand("N123SIM", "periodic")
        self.assertEqual(air.receive(await transfer(demand, ground_side, air_side)), [])
        requested, = air.reports(110, position)
        self.assertEqual(requested.body["reason"], "demand")
        self.assertEqual(ground.receive(await transfer(requested, air_side, ground_side)), [])

        self.assertEqual(air.reports(114.99, position), [])
        periodic, = air.reports(115, position)
        received = await transfer(periodic, air_side, ground_side)
        self.assertEqual(received.body["contract_id"], "periodic")
        self.assertEqual(received.body["position"], position)
        self.assertEqual(received.body["reason"], "periodic")
        self.assertEqual(ground.receive(received), [])
        self.assertEqual(ground.last_reports["N123SIM"], received.body)

        climb = {**position, "altitude": 35300}
        event, = air.reports(120, climb)
        self.assertEqual(event.body["reason"], "event")
        self.assertEqual(ground.receive(await transfer(event, air_side, ground_side)), [])

        demand = ground.demand("N123SIM", "periodic")
        self.assertEqual(air.receive(await transfer(demand, ground_side, air_side)), [])
        reports = air.reports(130, climb)
        self.assertEqual([report.body["reason"] for report in reports], ["periodic", "demand"])
        for report in reports:
            self.assertEqual(ground.receive(await transfer(report, air_side, ground_side)), [])

        cancel = ground.cancel_contract("N123SIM", "periodic")
        cancelled, = air.receive(await transfer(cancel, ground_side, air_side))
        self.assertEqual(cancelled.kind, "contract-cancelled")
        self.assertEqual(ground.receive(await transfer(cancelled, air_side, ground_side)), [])
        self.assertEqual(air.reports(145, climb), [])

    async def test_atn_vdl(self):
        await self.run_logon_and_clearance("atn-vdl", "cm")

    async def test_fans_vdl(self):
        await self.run_logon_and_clearance("fans-vdl", "afn", ads_c=True)

    async def test_fans_satcom(self):
        await self.run_logon_and_clearance("fans-satcom", "afn", ads_c=True)

    async def test_clean_disconnect_ends_receive(self):
        async with link("atn-vdl") as (air, ground):
            await air.close()
            with self.assertRaises(EOFError):
                await asyncio.wait_for(ground.receive(), 2)


if __name__ == "__main__":
    unittest.main()
