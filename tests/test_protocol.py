import json
import unittest

from datalink.protocol import Envelope, PROFILES, ProtocolError, decode, encode


class ProtocolTests(unittest.TestCase):
    def test_roundtrip_compatible_applications(self):
        for profile, spec in PROFILES.items():
            for app in spec['apps']:
                with self.subTest(profile=profile, app=app):
                    body = {'nested': [1, {'ok': True}]}
                    if app == 'ats-text':
                        body = {'service': 'D-ATIS', 'text': 'REQUEST ARRIVAL INFORMATION'}
                    msg = Envelope('aircraft', 'ground', app, 'request', body)
                    self.assertEqual(msg, decode(encode(msg, profile), profile))

    def test_defensive_copy_and_unique_ids(self):
        body = {'nested': [1]}
        one = Envelope('a', 'b', 'afn', 'request', body)
        two = Envelope('a', 'b', 'afn', 'request', body)
        body['nested'].append(2)
        self.assertEqual(one.body, {'nested': [1]})
        self.assertNotEqual(one.id, two.id)

    def test_rejects_incompatible_and_unknown_profile(self):
        msg = Envelope('a', 'b', 'ads-c', 'report', {})
        with self.assertRaises(ProtocolError): encode(msg, 'atn-vdl')
        with self.assertRaises(ProtocolError): encode(msg, 'unknown')
        with self.assertRaises(ProtocolError): decode(b'{}', 'unknown')

    def test_rejects_malformed_and_tampered_documents(self):
        data = encode(Envelope('a', 'b', 'afn', 'request', {}), 'fans-vdl')
        for invalid in (b'not json', b'\xff', b'{"version":1,"version":1}', data):
            with self.subTest(invalid=invalid), self.assertRaises(ProtocolError):
                decode(invalid, 'fans-satcom')
        for path, value in [(('version',), True), (('bearer', 'mapping'), 'wrong'),
                            (('stack', 'layers', 'air_ground'), 'wrong'),
                            (('message', 'body'), []), (('addressing', 'src'), '')]:
            doc = json.loads(data)
            target = doc
            for key in path[:-1]: target = target[key]
            target[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ProtocolError):
                decode(json.dumps(doc).encode(), 'fans-vdl')

    def test_lone_surrogates_roundtrip(self):
        msg = Envelope('air\ud800', 'ground', 'afn', 'request', {'text': '\udfff'}, id='id\ud800')
        wire = encode(msg, 'fans-vdl')
        wire.decode('ascii')
        self.assertEqual(msg, decode(wire, 'fans-vdl'))

    def test_layer_context_must_match_envelope(self):
        for profile, app, layer, field in [
            ('atn-vdl', 'cm', 'network', 'source'),
            ('atn-vdl', 'cm', 'transport_session', 'message_id'),
            ('fans-vdl', 'afn', 'air_ground', 'source'),
            ('fans-vdl', 'afn', 'ground_interface', 'destination'),
            ('fans-satcom', 'ads-c', 'ats_acars', 'application'),
            ('fans-satcom', 'ats-text', 'character_ats_service', 'message_id'),
        ]:
            with self.subTest(profile=profile, layer=layer):
                body = {'service': 'DCL', 'text': 'REQUEST DEPARTURE'} if app == 'ats-text' else {}
                doc = json.loads(encode(Envelope('air', 'ground', app, 'request', body), profile))
                doc['stack']['layers'][layer][field] = 'tampered'
                with self.assertRaises(ProtocolError):
                    decode(json.dumps(doc).encode(), profile)

    def test_character_ats_uses_a_distinct_acars_path(self):
        msg = Envelope('air', 'ground', 'ats-text', 'request',
                       {'service': 'OCL', 'text': 'REQUEST ENTRY CLEARANCE'})
        wire = json.loads(encode(msg, 'fans-vdl'))
        layers = wire['stack']['layers']
        self.assertEqual(layers['character_ats_service']['service'], 'OCL')
        self.assertNotIn('ats_acars', layers)
        for invalid in ({}, {'service': 'OCL', 'text': ''}, {'service': 'OTHER', 'text': 'REQUEST'}):
            msg = Envelope('air', 'ground', 'ats-text', 'request', invalid)
            with self.assertRaises(ProtocolError):
                encode(msg, 'fans-vdl')

    def test_rejects_invalid_body(self):
        for body in ({'value': float('nan')}, {1: 'bad'}, {'value': object()}):
            with self.subTest(body=body), self.assertRaises(ProtocolError):
                Envelope('a', 'b', 'afn', 'request', body)


if __name__ == '__main__':
    unittest.main()
