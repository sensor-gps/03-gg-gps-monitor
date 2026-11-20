import struct
import unittest
from bk import frame,decode
from bk_settings import payload
from ubx import Stream,frame as ubx_frame


class BKTests(unittest.TestCase):
    def test_manual_vectors(self):
        cases=[(2,1,b'','424bda5802010000'),
               (2,0,b'','424bed6802000000'),
               (2,7,b'','424b68f802070000'),
               (0x26,4,b'','424bcc1726040000'),
               (2,5,payload(6,['1','1']),'424b1c6b020500080000000100000001'),
               (0,3,payload(3,['60','1966080','1']),'424b7323000300088000003c001e0000'),
               (0x18,3,payload(8,['2409','206657000','18']),'424bbba41803000c69090000e855510c12000000'),
               (0x44,0,payload(9,['31.2345','121.5678']),'424ba8b94400001079e92631083c3f40ceaacfd556645e40')]
        for main,sub,p,expected in cases:
            with self.subTest(main=main,sub=sub):self.assertEqual(frame(main,sub,p).hex(),expected)

    def test_mixed_frames_fragmentation(self):
        bk=frame(3,7,b'Version\n$123');ubx=ubx_frame(10,4)
        stream=Stream();events=[]
        for byte in b'$OK\r\n'+bk+ubx:
            events.extend(stream.feed(bytes([byte])))
        self.assertEqual(events,[('rx','$OK'),('bk',bk),('ubx',ubx)])

    def test_crc_recovery_sequence(self):
        raw=frame(3,0,b'',15);bad=bytearray(raw);bad[2]^=1
        events=Stream().feed(bad+raw)
        self.assertEqual(events[0][0],'protocol_error')
        self.assertEqual(events[-1],('bk',raw))

    def test_sensor_validity(self):
        data=bytearray(44);data[10]=2;struct.pack_into('<f',data,11,12.5)
        result=decode(frame(0x36,0,data))
        self.assertEqual(result['角速率X'],12.5)
        self.assertEqual(result['加速度X'],'无效')

    def test_ranges(self):
        for index,values in [(6,['0','1']),(8,['2409','604800000','18']),(9,['nan','121']),(3,['65536','0','0'])]:
            with self.assertRaises(ValueError):payload(index,values)


if __name__=='__main__':unittest.main()
