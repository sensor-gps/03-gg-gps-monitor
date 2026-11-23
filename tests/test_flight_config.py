from datetime import datetime,timezone,timedelta
from pathlib import Path
from types import SimpleNamespace
import queue
import struct
import tempfile
import time
import unittest
from flight_config import Action,FlightConfig,assistance,commands_from_document,split_frames,valget,PERFORMANCE
from transport import SerialWorker
from ubx import frame


def time_frame(stamp,leap=18):
    return frame(0x13,0x40,struct.pack('<BBBbHBBBBBBiHHI',0x10,0,0,leap,stamp.year,stamp.month,stamp.day,stamp.hour,stamp.minute,stamp.second,0,0,1,0,0))


class FlightTests(unittest.TestCase):
    def test_configuration_actions_are_flat_and_dispatch_in_layer_order(self):
        toggle=SimpleNamespace(get=lambda:False)
        runner=SimpleNamespace(frames=commands_from_document(),skip_performance=toggle,
                               cold=SimpleNamespace(get=lambda:True),skip_agnss=toggle)
        for index in range(27):
            with self.subTest(index=index):
                actions=FlightConfig.actions(runner,index)
                self.assertTrue(all(isinstance(action,Action) for action in actions))
        for index in (4,6,8,10,11):
            with self.subTest(dispatch=index):
                actions=FlightConfig.actions(runner,index)
                self.assertEqual([a.raw[7] for a in actions],[2,1])
                worker=SimpleNamespace(stop_event=SimpleNamespace(is_set=lambda:False),commands=queue.Queue())
                state=SimpleNamespace(active=True,app=SimpleNamespace(connected=True,worker=worker),
                    worker=worker,queue=actions.copy(),step_results={},serial=0,
                    note=lambda text:None,confirmation=lambda action:'',later=lambda *args:None)
                for expected in actions:
                    FlightConfig.advance(state)
                    self.assertIs(state.current,expected)
                    self.assertEqual(worker.commands.get_nowait()['payload'],expected.raw)

    def test_disable_rtcm_command_and_ascii_ack(self):
        action=FlightConfig.actions(SimpleNamespace(),25)[0]
        self.assertEqual(action.raw,b'$POLCFGRTCM,0,0,0\r\n')
        self.assertEqual(action.response,'ascii_ack')
        results=[]
        runner=SimpleNamespace(active=True,sent=True,current=action,note=lambda text:None,finish=lambda *args:results.append(args))
        FlightConfig.receive_ascii(runner,'$OTHER')
        self.assertFalse(results)
        FlightConfig.receive_ascii(runner,'$OK')
        self.assertEqual(results[-1][0],'ack')
        FlightConfig.receive_ascii(runner,'$FAIL')
        self.assertEqual(results[-1][0],'rejected')

    def test_ubx_item_13_is_pvt_sat_and_serial_mapping(self):
        toggle=SimpleNamespace(get=lambda:False)
        runner=SimpleNamespace(frames=commands_from_document(),skip_performance=toggle,cold=toggle,skip_agnss=toggle)
        actions=FlightConfig.actions(runner,21)
        self.assertEqual(actions[0].raw,bytes.fromhex('42 4B 14 1C 26 02 00 0C 55 55 00 01 00 00 00 0F 00 00 01 01'))
        self.assertEqual(actions[0].response,'bk_ack')
        self.assertEqual(FlightConfig.actions(runner,14)[0].response.startswith('key:'),True)
        self.assertEqual(FlightConfig.actions(runner,15)[0].response,'nav5read')
        self.assertEqual(FlightConfig.actions(runner,16)[0].response,'none')
    def test_rtcm_ascii_and_baud_switch_sequence(self):
        action=FlightConfig.actions(SimpleNamespace(),23)[0]
        self.assertEqual(action.raw,b'$POLCFGRTCM,0,10,1\r\n')
        results=[]
        runner=SimpleNamespace(active=True,sent=True,current=action,note=lambda text:None,finish=lambda *args:results.append(args))
        FlightConfig.receive_ascii(runner,'$OTHER')
        self.assertFalse(results)
        FlightConfig.receive_ascii(runner,'$OK')
        self.assertEqual(results[-1][0],'ack')
        FlightConfig.receive_ascii(runner,'$FAIL')
        self.assertEqual(results[-1][0],'rejected')
        actions=FlightConfig.actions(SimpleNamespace(),24)
        self.assertEqual(actions[0].response,'none')
        self.assertEqual(actions[1].baud,921600)
        self.assertEqual(actions[2].response,'ascii_ack')
        self.assertEqual(actions[0].raw,actions[2].raw)
        self.assertEqual(actions[2].raw,b'$POLCFGPRT,921600,0\r\n')

    def test_save_flash_command_and_specific_ack(self):
        from bk import frame as bk_frame
        action=FlightConfig.actions(SimpleNamespace(),22)[0]
        self.assertEqual(action.raw,bytes.fromhex('42 4B CC 17 26 04 00 00'))
        self.assertEqual(action.raw,bk_frame(0x26,4))
        result=[]
        runner=SimpleNamespace(active=True,sent=True,current=action,note=lambda text:None,finish=lambda *args:result.append(args))
        FlightConfig.receive_bk(runner,bk_frame(0x27,2))
        self.assertFalse(result)
        FlightConfig.receive_bk(runner,bk_frame(0x27,4))
        self.assertEqual(result[-1][0],'ack')
        self.assertIn('27 04',result[-1][1])

    def test_bk_command_ack_requires_type_subtype_and_crc(self):
        from bk import frame as bk_frame
        action=FlightConfig.actions(SimpleNamespace(),21)[0]
        self.assertEqual(action.response,'bk_ack')
        result=[]
        runner=SimpleNamespace(active=True,sent=True,current=action,note=lambda text:None,finish=lambda *args:result.append(args))
        for raw in (bk_frame(0x27,1),bk_frame(0x26,2),bk_frame(0x27,2)[:-1],bk_frame(0x27,2)[:2]+bytes(2)+bk_frame(0x27,2)[4:]):
            FlightConfig.receive_bk(runner,raw)
        self.assertFalse(result)
        FlightConfig.receive_bk(runner,bk_frame(0x27,2))
        self.assertEqual(result[-1][0],'ack')

    def test_document_frames_and_private_split(self):
        commands=commands_from_document()
        self.assertEqual(len(commands['gnss_performance_config']),2)
        self.assertEqual(len(commands['mga_ack'][0]),17)
        self.assertEqual(commands['pvt_on'][0],frame(6,0x8a,b'\0\1\0\0'+struct.pack('<I',0x20910007)+b'\1'))
        self.assertEqual(commands['sat_1hz'][0],frame(6,0x8a,b'\0\1\0\0'+struct.pack('<I',0x20910016)+b'\x0a'))

    def test_bad_or_truncated_frames(self):
        for raw in (b'',frame(10,4)[:-1],b'noise'+frame(10,4)):
            if not raw:self.assertEqual(split_frames(raw),[])
            else:
                with self.assertRaises(ValueError):split_frames(raw)
        broken=bytearray(frame(10,4));broken[-1]^=1
        with self.assertRaises(ValueError):split_frames(broken)

    def test_valget_reordered_and_bad_length(self):
        payload=b'\0\4\0\0'+b''.join(struct.pack('<II',key,value) for key,value in reversed(list(PERFORMANCE.items())))
        self.assertEqual(valget(payload),PERFORMANCE)
        with self.assertRaises(ValueError):valget(payload[:-1])

    def test_matched_ack_and_nak_only(self):
        result=[]
        runner=SimpleNamespace(active=True,sent=True,current=Action('pvt',frame(6,0x8a,b'1234')),note=lambda text:None,finish=lambda *args:result.append(args))
        FlightConfig.receive(runner,frame(5,1,b'\x06\x24'))
        FlightConfig.receive(runner,frame(1,7,bytes(92)))
        self.assertFalse(result)
        FlightConfig.receive(runner,frame(5,0,b'\x06\x8a'))
        self.assertEqual(result[-1][0],'rejected')

    def test_query_does_not_accept_ack(self):
        result=[]
        runner=SimpleNamespace(active=True,sent=True,current=Action('nav',frame(6,0x8b),response='navrate'),note=lambda text:None,finish=lambda *args:result.append(args))
        FlightConfig.receive(runner,frame(5,1,b'\x06\x8b'))
        self.assertFalse(result)
        FlightConfig.receive(runner,frame(6,0x8b,b'\0\0\0\0'+struct.pack('<IH',0x30210002,1)))
        self.assertEqual(result[-1][0],'readback')

    def test_mga_matching(self):
        result=[];raw=frame(0x13,0,bytes([1,2,3,4,5]))
        runner=SimpleNamespace(active=True,sent=True,current=Action('mga',raw,response='mga'),note=lambda text:None,finish=lambda *args:result.append(args))
        FlightConfig.receive(runner,frame(0x13,0x60,bytes([1,0,0,1,1,2,3,4])))
        self.assertFalse(result)
        FlightConfig.receive(runner,frame(0x13,0x60,bytes([1,0,0,0,1,2,3,4])))
        self.assertEqual(result[-1][0],'accepted')

    def test_chapter16_ram_read_requires_value_not_ack(self):
        actions=FlightConfig.actions(SimpleNamespace(),14)
        self.assertEqual(len(actions),6)
        for action in actions:
            split_frames(action.raw)
        result=[];action=actions[-1]
        runner=SimpleNamespace(active=True,sent=True,current=action,note=lambda text:None,finish=lambda *args:result.append(args))
        FlightConfig.receive(runner,frame(5,1,b'\x06\x8b'))
        self.assertFalse(result)
        FlightConfig.receive(runner,frame(6,0x8b,b'\x01\0\0\0'+struct.pack('<IB',0x20910016,0)))
        self.assertEqual(result[-1][0],'mismatch')
        FlightConfig.receive(runner,frame(6,0x8b,b'\x01\0\0\0'+struct.pack('<IB',0x20910016,10)))
        self.assertEqual(result[-1][0],'readback')

    def test_chapter16_extra_commands(self):
        for index in (15,16,18,19):
            action=FlightConfig.actions(SimpleNamespace(),index)[0]
            self.assertEqual(split_frames(action.raw),[action.raw])
        self.assertEqual(FlightConfig.actions(SimpleNamespace(),17)[0].response,'none')
        self.assertEqual(FlightConfig.actions(SimpleNamespace(),20)[0].response,'observe')

    def test_configuration_trace_ignores_navigation_and_unrelated_ack(self):
        logs=[];result=[]
        runner=SimpleNamespace(active=True,sent=True,current=Action('pvt',frame(6,0x8a,b'1234')),note=logs.append,finish=lambda *args:result.append(args))
        for raw in [frame(1,7,bytes(92)),frame(1,0x35,bytes(8)),frame(5,1,b'\x06\x24'),frame(10,4,bytes(40))]:
            FlightConfig.receive(runner,raw)
        self.assertEqual(logs,[])
        self.assertEqual(result,[])
        FlightConfig.receive(runner,frame(5,1,b'\x06\x8a'))
        self.assertEqual(result[-1][0],'ack')
        self.assertIn('B5 62',logs[-1])

    def test_mga_switch_keeps_flight_fixed_wait_on_ack_or_nak(self):
        toggle=SimpleNamespace(get=lambda:False)
        action=FlightConfig.actions(SimpleNamespace(frames=commands_from_document(),skip_performance=toggle,cold=toggle,skip_agnss=toggle),10)[0]
        self.assertEqual(action.response,'fixed_wait')
        result=[]
        runner=SimpleNamespace(active=True,sent=True,current=action,note=lambda text:None,finish=lambda *args:result.append(args))
        FlightConfig.receive(runner,frame(5,1,b'\x06\x8a'))
        FlightConfig.receive(runner,frame(5,0,b'\x06\x8a'))
        self.assertFalse(result)

    def test_assistance_age_selection_and_bound_leap(self):
        now=datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as root:
            online=Path(root)/'online';offline=Path(root)/'offline';online.mkdir();offline.mkdir()
            auxiliary=frame(0x13,0,bytes(8))
            (online/'a.ubx').write_bytes(time_frame(now-timedelta(minutes=10),18)+auxiliary)
            (offline/'b.ubx').write_bytes(time_frame(now-timedelta(hours=2),17)+auxiliary)
            frames,_=assistance(online,offline,now)
            self.assertEqual(len(frames[0]),32)
            self.assertEqual(frames[0][9],18)
            self.assertEqual(frames[1],auxiliary)
            (online/'a.ubx').write_bytes(time_frame(now-timedelta(hours=3),18)+auxiliary)
            frames,_=assistance(online,offline,now)
            self.assertEqual(frames[0][9],17)
            (online/'a.ubx').write_bytes(time_frame(now+timedelta(hours=1))+auxiliary)
            with self.assertRaises(RuntimeError):assistance(online,offline,now)

    def test_transport_job_binary_and_owner(self):
        worker=SerialWorker('loop://',115200);worker.flight_owner=True;worker.start()
        try:
            with self.assertRaises(ValueError):worker.send_binary(frame(10,4))
            worker.commands.put_nowait(dict(token=42,payload=frame(10,4)))
            deadline=time.monotonic()+3;events=[]
            while time.monotonic()<deadline:
                event=worker.events.get(timeout=1);events.append(event)
                if event==('ubx',frame(10,4)):break
            self.assertIn(('flight_tx',42),events)
            self.assertIn(('ubx',frame(10,4)),events)
        finally:worker.stop();worker.join(2)


if __name__=='__main__':unittest.main()
