import unittest

from datalink.applications import Airborne, Ground, AppError
from datalink.protocol import Envelope


class AircraftRequestTests(unittest.TestCase):
    def setUp(self):
        self.air = Airborne('AIR1', 'GND', 'fans-vdl')
        self.ground = Ground('GND', 'fans-vdl')
        logon = self.air.logon('FLT1')
        acceptance = self.ground.receive(logon)[0]
        self.air.receive(acceptance)

    def test_request_and_final_reply(self):
        request = self.air.request('REQUEST FL350')
        self.ground.receive(request)
        reply = self.ground.reply_request(request.id, 'approved')
        self.assertEqual(reply.body['dialogue'], request.id)
        self.assertEqual(reply.body['in_reply_to'], request.id)
        self.assertEqual(reply.body['response'], 'APPROVED')
        self.air.receive(reply)
        with self.assertRaises(AppError):
            self.air.receive(reply)
        with self.assertRaises(AppError):
            self.ground.reply_request(request.id, 'UNABLE')

    def test_unable_and_bad_correlation(self):
        request = self.air.request('REQUEST HEADING 180')
        self.ground.receive(request)
        reply = self.ground.reply_request(request.id, 'UNABLE')
        malformed = Envelope(reply.src, reply.dst, reply.app, reply.kind,
                             {**reply.body, 'in_reply_to': 'wrong'})
        with self.assertRaises(AppError): self.air.receive(malformed)
        self.air.receive(reply)

    def test_invalid_request_and_response(self):
        with self.assertRaises(AppError): self.air.request('  ')
        request = self.air.request('REQUEST DESCENT')
        self.ground.receive(request)
        with self.assertRaises(AppError): self.ground.receive(request)
        with self.assertRaises(AppError): self.ground.reply_request(request.id, 'STANDBY')
        with self.assertRaises(AppError): self.ground.reply_request([], 'APPROVED')
        reply = self.ground.reply_request(request.id, 'APPROVED')
        bad = Envelope(reply.src, reply.dst, reply.app, reply.kind,
                       {**reply.body, 'dialogue': []})
        with self.assertRaises(AppError): self.air.receive(bad)


class LogonCorrelationTests(unittest.TestCase):
    def test_logon_acceptance_must_correlate_and_not_replay(self):
        air = Airborne('AIR1', 'GND', 'atn-vdl')
        ground = Ground('GND', 'atn-vdl')
        request = air.logon('FLT1')
        accept = ground.receive(request)[0]
        self.assertEqual(accept.body['in_reply_to'], request.id)
        bad = Envelope(accept.src, accept.dst, accept.app, accept.kind,
                       {**accept.body, 'in_reply_to': 'other'})
        with self.assertRaises(AppError): air.receive(bad)
        air.receive(accept)
        with self.assertRaises(AppError): air.receive(accept)

    def test_bad_session_and_duplicate_logon(self):
        air = Airborne('AIR1', 'GND', 'fans-vdl')
        ground = Ground('GND', 'fans-vdl')
        request = air.logon('FLT1')
        with self.assertRaises(AppError): air.logon('FLT1')
        accept = ground.receive(request)[0]
        with self.assertRaises(AppError): ground.receive(request)
        bad = Envelope(accept.src, accept.dst, accept.app, accept.kind,
                       {**accept.body, 'session': []})
        with self.assertRaises(AppError): air.receive(bad)
        air.receive(accept)
