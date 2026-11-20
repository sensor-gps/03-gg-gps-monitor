import struct
import unittest
from types import SimpleNamespace
from ubx import frame
from ubx_trace import valset,valget,values,explain
from flight_config import commands_from_document
from ubx_settings import UBXSettings


class SettingsTests(unittest.TestCase):
    def test_frames_match_flight_document(self):
        original=commands_from_document()
        for key,value,name in [(0x30210001,100,'rate_100ms'),(0x20910007,1,'pvt_on'),(0x20910016,10,'sat_1hz')]:
            self.assertEqual(valset(key,value),original[name][0])

    def test_poll_ram_layer_and_parse_response(self):
        keys=[0x20910016,0x30210001,0x30210002]
        self.assertEqual(valget(keys)[6:10],bytes(4))
        payload=b'\1\0\0\0'+struct.pack('<IB',keys[0],10)+struct.pack('<IH',keys[1],100)+struct.pack('<IH',keys[2],1)
        self.assertEqual(values(payload),dict(zip(keys,[10,100,1])))
        text=explain(frame(6,0x8b,payload),'RX')
        self.assertIn('NAV-SAT',text)
        self.assertIn('value=10',text)
        self.assertIn('校验通过',text)

    def test_ack_not_readback_and_nak(self):
        calls=[]
        pending=dict(key=0x20910016,value=10,phase='ack',sent=True,observed={})
        obj=SimpleNamespace(pending=pending,record=lambda *args:None,result=SimpleNamespace(set=lambda x:None),submit=lambda x:calls.append(('submit',x)),read_frame=lambda:valget([0x20910016]),end=lambda x:calls.append(('end',x)))
        UBXSettings.receive(obj,frame(5,1,b'\6\x24'))
        self.assertFalse(calls)
        UBXSettings.receive(obj,frame(5,1,b'\6\x8a'))
        self.assertEqual(pending['phase'],'ack')
        self.assertEqual(calls[0][0],'end')
        self.assertIn('配置成功',calls[0][1])
        self.assertFalse(any(call[0]=='submit' for call in calls))

    def test_bad_value_length(self):
        with self.assertRaises(ValueError):values(b'\1\0\0\0'+struct.pack('<I',0x30210001)+b'\1')

    def test_write_ack_survives_readback_timeout(self):
        results=[]
        obj=SimpleNamespace(pending=dict(key=0x20910007,value=1,phase='read',sent=True,observed={},write_ack=True,read_ack=True),token=-2,deadline=0,app=SimpleNamespace(connected=True),worker=SimpleNamespace(stop_event=SimpleNamespace(is_set=lambda:False)),end=results.append)
        UBXSettings.check(obj,-2)
        self.assertIn('配置写入已收到 ACK',results[0])
        self.assertIn('查询已收到 ACK',results[0])
        self.assertIn('回读超时',results[0])
        self.assertNotIn('未收到匹配 ACK',results[0])

    def test_missing_write_ack_and_query_only_timeout(self):
        for phase,write_ack in [('ack',False),('read',False)]:
            results=[]
            obj=SimpleNamespace(pending=dict(phase=phase,sent=True,write_ack=write_ack,read_ack=False),token=-1,deadline=0,app=SimpleNamespace(connected=True),worker=SimpleNamespace(stop_event=SimpleNamespace(is_set=lambda:False)),end=results.append)
            UBXSettings.check(obj,-1)
            self.assertIn('写入 ACK 超时' if phase=='ack' else '配置回读超时',results[0])

    def test_write_ack_then_query_nak(self):
        results=[]
        obj=SimpleNamespace(pending=dict(phase='read',sent=True,write_ack=True),record=lambda *args:None,end=results.append)
        UBXSettings.receive(obj,frame(5,0,b'\6\x8b'))
        self.assertIn('配置写入已收到 ACK',results[0])
        self.assertIn('回读查询被拒绝',results[0])


if __name__=='__main__':unittest.main()
