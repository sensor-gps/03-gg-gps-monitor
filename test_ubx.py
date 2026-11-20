import unittest
import struct
import time
from ubx import frame, Stream, decode
from transport import SerialWorker

class UBXTests(unittest.TestCase):
    def test_known_poll_checksum(self):
        self.assertEqual(frame(10,4).hex(),'b5620a0400000e34')

    def test_fragment_mixed_binary_newlines(self):
        raw=frame(10,4,b'a\n$b\xb5\x62')
        stream=Stream(); got=[]
        for b in b'noise$OK\r\n'+raw+b'$FAIL\r\n': got.extend(stream.feed(bytes([b])))
        self.assertEqual(got,[('rx','$OK'),('ubx',raw),('rx','$FAIL')])

    def test_corrupt_recovery(self):
        raw=frame(10,4,b'xx')
        bad=raw[:-1]+bytes([raw[-1]^1])
        got=Stream().feed(bad+raw)
        self.assertEqual(got[-1],('ubx',raw))
        self.assertEqual(got[0][0],'protocol_error')

    def test_pvt_units_and_invalid_fix(self):
        p=bytearray(92);p[20]=3;p[23]=12
        struct.pack_into('<i',p,24,1215000000)
        struct.pack_into('<i',p,28,-312500000)
        struct.pack_into('<I',p,40,1500)
        d=decode(frame(1,7,p))
        self.assertAlmostEqual(d['longitude'],121.5)
        self.assertAlmostEqual(d['latitude'],-31.25)
        self.assertEqual(d['hAcc_m'],1.5)
        self.assertFalse(d['fix_valid'])

    def test_sat_length_and_flags(self):
        p=bytearray(8);p[5]=1
        with self.assertRaises(ValueError): decode(frame(1,0x35,p))
        p+=struct.pack('<BBBbhhI',0,7,42,30,270,0,8)
        self.assertTrue(decode(frame(1,0x35,p))['signals'][0]['used'])

    def test_binary_serial_loop(self):
        w=SerialWorker('loop://',115200);w.start()
        raw=frame(10,4)
        try:
            deadline=time.monotonic()+3
            while time.monotonic()<deadline:
                kind,value=w.events.get(timeout=1)
                if kind=='connected':break
            w.send_binary(raw)
            while time.monotonic()<deadline:
                kind,value=w.events.get(timeout=1)
                if kind=='ubx':
                    self.assertEqual(value,raw);break
            else:self.fail('No UBX received')
        finally:w.stop();w.join(2)
        self.assertFalse(w.is_alive())
