import csv
from pathlib import Path
import struct
import tempfile
import unittest

from log_converter import convert_log
from nav_csv import extract_rtcm, rtcm_crc24q
from ubx import frame


class ConversionTests(unittest.TestCase):
    def test_mixed_stream_and_repeated_exports(self):
        payload = bytearray(92)
        struct.pack_into('<H', payload, 4, 2026)
        payload[6:8] = bytes([11, 2])
        rtcm = b'\xd3\x00\x02\x3e\xd0'
        rtcm += rtcm_crc24q(rtcm).to_bytes(3, 'big')
        raw = frame(1, 7, payload) + rtcm + frame(1, 0x35, bytes(8))
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'sample.log'
            source.write_bytes(raw)
            first = convert_log(source, Path(temp) / 'out')
            second = convert_log(source, Path(temp) / 'out')
            self.assertNotEqual(first['paths'], second['paths'])
            self.assertEqual(first['paths']['ubx'].read_bytes(), raw)
            self.assertEqual(first['paths']['rtcm'].read_bytes(), rtcm)
            self.assertEqual(first['csv_frames'], 2)
            with first['paths']['csv'].open(encoding='utf-8-sig', newline='') as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 2)
            self.assertIn('pvt/longitude', rows[0])
            self.assertIn('sat/satellites', rows[0])
            self.assertNotIn('pvt/host_rx_timestamp', rows[0])

    def test_rtcm_recovers_after_incomplete_candidate(self):
        packet = b'\xd3\x00\x02\x3e\xd0'
        packet += rtcm_crc24q(packet).to_bytes(3, 'big')
        self.assertEqual(extract_rtcm(b'\xd3\x03\xff' + packet + b'\xd3'), (packet, 1))


if __name__ == '__main__':
    unittest.main()
