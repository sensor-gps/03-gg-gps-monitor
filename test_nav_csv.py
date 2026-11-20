import csv
from pathlib import Path
import tempfile
import unittest
from nav_csv import NavCSVWriter,export_type,export_plotjuggler
from nav_csv import NavCSVControls
from transport import ReceivedFrame
from types import SimpleNamespace
from unittest.mock import patch
from nav_csv import export_raw_ubx,extract_rtcm,rtcm_crc24q
from ubx import frame,Stream
from ubx import decode
import struct


class NavCSVTests(unittest.TestCase):
    def test_extract_only_valid_rtcm_frames(self):
        payload=bytes([0x3F])*12;body=bytes([0xD3,0,len(payload)])+payload
        good=body+rtcm_crc24q(body).to_bytes(3,'big');bad=bytearray(good);bad[-1]^=1
        extracted,count=extract_rtcm(b'noise'+bytes(bad)+b'junk'+good+b'UBX')
        self.assertEqual(extracted,good);self.assertEqual(count,1)
    def test_export_raw_uses_all_serial_bytes_including_rtcm(self):
        control=object.__new__(NavCSVControls)
        control.raw_buffer=bytearray(b'\xd3\x00\x01RTCM\xb5\x62UBX')
        control.rows=[];control.selected={};control.enabled=type('V',(),{'get':lambda self:True})()
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'all.ubx';path.write_bytes(bytes(control.raw_buffer))
            self.assertEqual(path.read_bytes(),b'\xd3\x00\x01RTCM\xb5\x62UBX')

    def test_pvt_coordinates_double_roundtrip(self):
        payload=bytearray(92)
        struct.pack_into('<ii',payload,24,1201234567,-302345678)
        struct.pack_into('<II',payload,68,53,18000000)
        data=decode(frame(1,7,payload))
        self.assertIsInstance(data['longitude'],float)
        self.assertEqual(data['longitude'],120.1234567)
        self.assertEqual(data['latitude'],-30.2345678)
        self.assertEqual(data['sAcc_m_s'],.053)
        self.assertEqual(data['headAcc_deg'],180.0)
        row=dict(data,message_type='NAV-PVT',frame_index=1,received_at='2026-10-28T12:00:00+08:00')
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'coordinates.csv';export_plotjuggler(path,[row])
            with path.open(encoding='utf-8-sig',newline='') as handle:result=next(csv.DictReader(handle))
            self.assertEqual(float(result['pvt/longitude']),data['longitude'])
            self.assertEqual(float(result['pvt/latitude']),data['latitude'])
            self.assertEqual(float(result['pvt/sAcc_m_s']),.053)
            self.assertEqual(float(result['pvt/headAcc_deg']),180.0)

    def test_raw_export_exact_bytes_and_no_sat_duplication(self):
        pvt=frame(1,7,bytes(92));sat=frame(1,0x35,bytes(8))
        rows=[dict(message_type='NAV-PVT',frame_index=1,received_at='first',raw_hex=pvt.hex()),
              dict(message_type='NAV-SAT',frame_index=1,received_at='second',raw_hex=sat.hex(),sv=1),
              dict(message_type='NAV-SAT',frame_index=1,received_at='second',raw_hex=sat.hex(),sv=2),
              dict(message_type='NAV-PVT',frame_index=2,received_at='third',raw_hex=pvt.hex())]
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'capture.ubx'
            self.assertEqual(export_raw_ubx(path,rows),3)
            self.assertEqual(path.read_bytes(),pvt+sat+pvt)
            self.assertEqual(Stream().feed(path.read_bytes()),[('ubx',pvt),('ubx',sat),('ubx',pvt)])

    def test_buffer_uses_worker_timestamp_despite_gui_delay(self):
        raw=ReceivedFrame(b'123')
        raw.received_at=1793172427.123456
        raw.received_monotonic=100
        toggle=SimpleNamespace(get=lambda:True)
        control=SimpleNamespace(enabled=toggle,selected={'NAV-PVT':toggle},counts={'NAV-PVT':0,'NAV-SAT':0},rows=[],status=SimpleNamespace(set=lambda value:None))
        with patch('nav_csv.time.monotonic',return_value=105):
            NavCSVControls.receive(control,raw,dict(message='NAV-PVT',iTOW_ms=100))
        self.assertEqual(control.rows[0]['host_rx_timestamp'],raw.received_at)
        self.assertEqual(control.rows[0]['processing_delay_ms'],5000)
        self.assertTrue(control.rows[0]['received_at'].endswith('123456+08:00'))

    def test_plotjuggler_single_csv_topics_and_satellite_channels(self):
        rows=[dict(message_type='NAV-PVT',received_at='2026-10-28T12:00:02+08:00',frame_index=1,latitude=31.2,fix_valid=True),
              dict(message_type='NAV-SAT',received_at='2026-10-28T12:00:01+08:00',frame_index=1,satellites=2,gnss=0,sv=4,cn0=42,used=True),
              dict(message_type='NAV-SAT',received_at='2026-10-28T12:00:01+08:00',frame_index=1,satellites=2,gnss=0,sv=5,cn0=35,used=False)]
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'GNSS.csv'
            self.assertEqual(export_plotjuggler(path,rows),2)
            self.assertEqual(len(list(Path(folder).glob('*.csv'))),1)
            with path.open(encoding='utf-8-sig',newline='') as handle:
                reader=csv.DictReader(handle);data=list(reader);columns=reader.fieldnames
            self.assertEqual({key.split('/')[0] for key in columns if key!='timestamp'},{'pvt','sat'})
            self.assertLess(float(data[0]['timestamp']),float(data[1]['timestamp']))
            self.assertEqual(data[0]['sat/gnss_0/sv_4/cn0'],'42')
            self.assertEqual(data[0]['sat/gnss_0/sv_5/cn0'],'35')
            self.assertEqual(float(data[1]['pvt/latitude']),31.2)
            self.assertEqual(data[1]['pvt/fix_valid'],'1')
            self.assertEqual(data[0]['pvt/latitude'],'nan')
            for row in data:
                for value in row.values():float(value)

    def test_separate_type_columns_and_chronological_order(self):
        rows=[dict(message_type='NAV-PVT',received_at='2026-10-28T12:00:02+08:00',frame_index=2,latitude=32),
              dict(message_type='NAV-SAT',received_at='2026-10-28T12:00:01+08:00',frame_index=1,sv=4,cn0=42),
              dict(message_type='NAV-PVT',received_at='2026-10-28T12:00:01+08:00',frame_index=1,latitude=31)]
        with tempfile.TemporaryDirectory() as folder:
            for name in ('NAV-PVT','NAV-SAT'):
                path=Path(folder)/(name+'.csv');export_type(path,name,rows)
                with path.open(encoding='utf-8-sig',newline='') as handle:
                    reader=csv.DictReader(handle);data=list(reader);fields=reader.fieldnames
                self.assertTrue(all(row['message_type']==name for row in data))
                self.assertEqual([r['received_at'] for r in data],sorted(r['received_at'] for r in data))
                if name=='NAV-PVT':
                    self.assertIn('latitude',fields);self.assertNotIn('cn0',fields)
                    self.assertEqual([r['latitude'] for r in data],['31','32'])
                else:self.assertIn('cn0',fields);self.assertNotIn('latitude',fields)

    def test_schemas_rows_empty_sat_and_flush(self):
        with tempfile.TemporaryDirectory() as folder:
            writer=NavCSVWriter(folder)
            writer.write(b'123',dict(message='NAV-PVT',iTOW_ms=100,latitude=31.2,fix_valid=True))
            writer.write(b'456',dict(message='NAV-SAT',iTOW_ms=100,satellites=2,signals=[dict(sv=1,cn0=42),dict(sv=2,cn0=35)]))
            writer.write(b'789',dict(message='NAV-SAT',iTOW_ms=200,satellites=0,signals=[]))
            with (Path(folder)/'NAV-PVT.csv').open(encoding='utf-8-sig',newline='') as handle:
                rows=list(csv.DictReader(handle))
            self.assertEqual(rows[0]['latitude'],'31.2')
            self.assertEqual(rows[0]['raw_hex'],'31 32 33')
            with (Path(folder)/'NAV-SAT.csv').open(encoding='utf-8-sig',newline='') as handle:
                rows=list(csv.DictReader(handle))
            self.assertEqual(len(rows),3)
            self.assertEqual([r['frame_index'] for r in rows],['1','1','2'])
            self.assertEqual(rows[-1]['satellites'],'0')
            writer.close()
            self.assertFalse(writer.files)
