import queue
import time
import unittest

from nmea import LineBuffer, Navigation, coordinate, parse, sentence
from transport import SerialWorker


class ParserTests(unittest.TestCase):
    def test_gga_from_manual(self):
        d = parse('$GNGGA,093314.00,3110.4880379,N,12135.9872231,E,1,37,0.5,17.362,M,0.000,M,,*74')
        self.assertAlmostEqual(d['latitude'], 31 + 10.4880379 / 60)
        self.assertAlmostEqual(d['longitude'], 121 + 35.9872231 / 60)
        self.assertEqual(d['satellites'], 37)
        self.assertEqual(d['altitude'], 17.362)
        self.assertTrue(d['valid'])

    def test_rmc_speed_date_and_southern_coordinates(self):
        d = parse(sentence('GNRMC,235959.50,A,3110.488,S,12135.987,W,10,30.61,311225,,,A,V'))
        self.assertEqual(d['date'], '2025-12-31')
        self.assertEqual(d['kmh'], 18.52)
        self.assertLess(d['latitude'], 0)
        self.assertLess(d['longitude'], 0)

    def test_invalid_fix_empty_fields_are_not_zero_coordinates(self):
        d = parse(sentence('GNGGA,093314.00,,,,,0,00,99.9,,,,,,'))
        self.assertFalse(d['valid'])
        self.assertIsNone(d['latitude'])
        d = parse(sentence('GNRMC,093314.00,V,,,,,,,090222,,,N'))
        self.assertFalse(d['valid'])
        self.assertIsNone(d['kmh'])

    def test_checksum_missing_corrupt_and_truncated(self):
        body = 'GNGGA,093314.00,,,,,0,00,99.9,,,,,,'
        with self.assertRaises(ValueError):
            parse('$' + body)
        self.assertIsNotNone(parse('$' + body, allow_missing_checksum=True))
        with self.assertRaises(ValueError):
            parse(sentence(body).replace('093314', '093315'))
        with self.assertRaises(ValueError):
            parse(sentence('GNGGA,093314'))
        for value, direction, lat in [('9060', 'N', True), ('18000.1', 'E', False), ('3100', 'X', True)]:
            with self.assertRaises(ValueError):
                coordinate(value, direction, lat)

    def test_gsa_system_id_and_legacy(self):
        body = 'GPGSA,A,3,01,07,08,14,17,21,27,30,194,195,199,,0.9,0.5,0.7'
        d = parse(sentence(body + ',1'))
        self.assertEqual(len(d['prns']), 11)
        self.assertEqual(d['system'], '1')
        self.assertEqual(d['vdop'], 0.7)
        self.assertEqual(parse(sentence(body))['system'], '')

    def test_gsv_multisignal_complete_cycles_and_expiry(self):
        nav = Navigation()
        a = parse(sentence('GPGSV,2,1,5,01,73,173,42,07,57,238,45,08,39,046,42,14,25,313,36,1'))
        b = parse(sentence('GPGSV,2,2,5,17,17,264,25,1'))
        nav.update(a, 0)
        self.assertEqual(nav.satellite_rows(0), [])
        nav.update(b, 1)
        self.assertEqual(len(nav.satellite_rows(1)), 5)
        nav.update(parse(sentence('GPGSV,1,1,1,01,73,173,30,6')), 2)
        self.assertEqual(len(nav.satellite_rows(2)), 6)
        # New incomplete cycle must not mix its satellites with the preceding epoch.
        nav.update(a, 3)
        self.assertEqual(len(nav.satellite_rows(3)), 6)
        self.assertEqual(nav.satellite_rows(13), [])
        nav.update(b, 14)  # expired assembly
        self.assertEqual(nav.satellite_rows(14), [])

    def test_gsv_legacy_blanks_and_zero(self):
        d = parse(sentence('GLGSV,1,1,2,65,30,100,,66,20,080,00'))
        self.assertEqual(d['signal'], '')
        self.assertIsNone(d['satellites'][0]['cn0'])
        self.assertEqual(d['satellites'][1]['cn0'], 0)

    def test_serial_fragments_noise_and_bounds(self):
        buffer = LineBuffer()
        self.assertEqual(buffer.feed(b'noise\x00$GNG'), [])
        self.assertEqual(buffer.feed(b'GA,1\r\n$OK\r\n'), ['$GNGGA,1', '$OK'])
        buffer.feed(b'x' * 20000)
        self.assertEqual(len(buffer.buffer), 0)
        self.assertEqual(buffer.feed(b'$FAIL\r\n'), ['$FAIL'])


class SerialTests(unittest.TestCase):
    def test_loopback_write_read_and_close(self):
        worker = SerialWorker('loop://', 115200)
        worker.start()
        events = []
        try:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                item = worker.events.get(timeout=1)
                events.append(item)
                if item[0] == 'connected':
                    break
            worker.send('$POLCFGMSG,0,0,1')
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                item = worker.events.get(timeout=1)
                events.append(item)
                if item == ('rx', '$POLCFGMSG,0,0,1'):
                    break
            self.assertIn(('tx', '$POLCFGMSG,0,0,1'), events)
            self.assertIn(('rx', '$POLCFGMSG,0,0,1'), events)
        finally:
            worker.stop()
            worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertNotIn('error', [kind for kind, _ in events])


if __name__ == '__main__':
    unittest.main()
