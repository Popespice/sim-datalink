import unittest

from datalink.applications import Airborne, AppError, Ground


class ApplicationTests(unittest.TestCase):
    def establish(self, profile="fans-satcom"):
        air = Airborne("N123SIM", "SIMCTR", profile)
        ground = Ground("SIMCTR", profile)
        request = air.logon("SIM123")
        self.assertEqual(request.app, "afn" if profile.startswith("fans-") else "cm")
        accept, = ground.receive(request)
        self.assertEqual(air.receive(accept), [])
        return air, ground

    def test_logon_cpdlc_correlation_and_closure(self):
        air, ground = self.establish()
        clearance = ground.clearance(air.address, "CLIMB TO FL350")
        self.assertEqual(air.receive(clearance), [])
        response = air.respond(clearance.id, "wilco")
        self.assertEqual(response.body["in_reply_to"], clearance.id)
        closure, = ground.receive(response)
        self.assertEqual(closure.kind, "closure")
        self.assertEqual(closure.body["response"], "WILCO")
        self.assertEqual(ground.dialogue_results[clearance.id], "WILCO")
        self.assertEqual(air.receive(closure), [])
        with self.assertRaises(AppError):
            air.respond(clearance.id, "WILCO")

    def test_ads_c_periodic_and_event_reports(self):
        air, ground = self.establish()
        contract = ground.contract(air.address, "position-1", 15)
        accepted, = air.receive(contract)
        ground.receive(accepted)
        pos = {"lat": 40.0, "lon": -70.0, "altitude": 35000}
        self.assertEqual(air.reports(100, pos), [])
        self.assertEqual(air.reports(114.99, pos), [])
        periodic, = air.reports(115, pos)
        self.assertEqual(periodic.body["reason"], "periodic")
        self.assertEqual(ground.receive(periodic), [])
        self.assertEqual(ground.last_reports[air.address]["position"], pos)
        changed = {"lat": 41.0, "lon": -70.0, "altitude": 35000}
        event, = air.reports(116, changed)
        self.assertEqual(event.body["reason"], "event")

    def test_profile_and_state_validation(self):
        air = Airborne("N123SIM", "SIMCTR", "atn-vdl")
        ground = Ground("SIMCTR", "atn-vdl")
        with self.assertRaises(AppError):
            ground.clearance(air.address, "CLIMB")
        accept, = ground.receive(air.logon("SIM123"))
        air.receive(accept)
        with self.assertRaises(AppError):
            ground.contract(air.address, "x", 10)
        with self.assertRaises(AppError):
            air.reports(0, {"lat": 91, "lon": 0, "altitude": 100})
        with self.assertRaises(AppError):
            air.respond("unknown", "WILCO")


    def test_ads_c_demand_cancel_threshold_and_independent_schedule(self):
        air, ground = self.establish()
        contract = ground.contract(air.address, "c1", 15, event_threshold=200)
        accepted, = air.receive(contract)
        ground.receive(accepted)
        pos = {"lat": 40, "lon": -70, "altitude": 35000}
        self.assertEqual(air.reports(100, pos), [])
        demand = ground.demand(air.address, "c1")
        self.assertEqual(air.receive(demand), [])
        requested, = air.reports(110, pos)
        self.assertEqual(requested.body["reason"], "demand")
        ground.receive(requested)
        below = {**pos, "altitude": 35199}
        self.assertEqual(air.reports(112, below), [])
        above = {**pos, "altitude": 35200}
        event, = air.reports(113, above)
        self.assertEqual(event.body["reason"], "event")
        ground.receive(event)
        self.assertEqual(air.receive(ground.demand(air.address, "c1")), [])
        coincident = air.reports(115, above)
        self.assertEqual([r.body["reason"] for r in coincident], ["periodic", "demand"])
        for report in coincident:
            ground.receive(report)
        in_flight, = air.reports(116, {**above, "altitude": 35400})
        cancel = ground.cancel_contract(air.address, "c1")
        with self.assertRaises(AppError):
            ground.contract(air.address, "c1", 20)
        cancelled, = air.receive(cancel)
        self.assertEqual(cancelled.kind, "contract-cancelled")
        ground.receive(in_flight)
        ground.receive(cancelled)
        self.assertEqual(air.reports(130, above), [])
        # Reuse is allowed once cancellation has been acknowledged.
        replacement = ground.contract(air.address, "c1", 20)
        self.assertEqual(replacement.body["contract_id"], "c1")
        self.assertEqual(len(ground.report_history), 5)


    def test_demand_before_first_sample_and_invalid_contract_ids(self):
        air, ground = self.establish()
        contract = ground.contract(air.address, "early", 15)
        accepted, = air.receive(contract)
        ground.receive(accepted)
        self.assertEqual(air.receive(ground.demand(air.address, "early")), [])
        report, = air.reports(100, {"lat": 40, "lon": -70, "altitude": 35000})
        self.assertEqual(report.body["reason"], "demand")
        ground.receive(report)
        for bad_id in ([], {}, None):
            with self.assertRaises(AppError):
                air.receive(type(contract)(src=ground.address, dst=air.address, app="ads-c", kind="demand", body={"contract_id": bad_id}))
            with self.assertRaises(AppError):
                ground.demand(air.address, bad_id)

    def test_ads_c_rejects_malformed_demands_and_reports(self):
        air, ground = self.establish()
        with self.assertRaises(AppError):
            ground.contract(air.address, "bad", float("inf"))
        with self.assertRaises(AppError):
            ground.contract(air.address, "bad", 15, event_threshold=float("nan"))
        contract = ground.contract(air.address, "c2", 15)
        accepted, = air.receive(contract)
        ground.receive(accepted)
        malformed = type(accepted)(src=air.address, dst=ground.address, app="ads-c", kind="report",
                                   body={"contract_id": "c2", "position": {"lat": 0, "lon": 0, "altitude": 1},
                                         "reason": "periodic", "timestamp": 1})
        malformed.body["timestamp"] = float("nan")
        with self.assertRaises(AppError):
            ground.receive(malformed)
        with self.assertRaises(AppError):
            ground.demand(air.address, "missing")

    def test_standby_and_unable_are_valid_responses(self):
        air, ground = self.establish()
        for response in ("STANDBY", "UNABLE"):
            clearance = ground.clearance(air.address, "DIRECT ABC")
            air.receive(clearance)
            replies = ground.receive(air.respond(clearance.id, response))
            if response == "STANDBY":
                self.assertEqual(replies, [])
                self.assertIn(clearance.id, ground.pending_dialogues)
                final = ground.receive(air.respond(clearance.id, "WILCO"))
                self.assertEqual(final[0].body["response"], "WILCO")
                air.receive(final[0])
            else:
                closure, = replies
                self.assertEqual(closure.body["response"], response)
                air.receive(closure)


if __name__ == "__main__":
    unittest.main()
