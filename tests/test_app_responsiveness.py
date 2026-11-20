"""Serial-open regression: real loopback worker with a responsive Tk event loop."""
import struct
import time
import unittest
from unittest.mock import patch
from app import App
from ubx import frame


class ResponsivenessTests(unittest.TestCase):
    def test_serial_open_burst_receive_and_close(self):
        with patch('app.list_ports.comports',return_value=[]):
            app=App()
        app.withdraw();app.port.set('loop://')
        app.nav_csv.selected['NAV-SAT'].set(True)
        beats=[];result={};started=time.monotonic()
        def heartbeat():
            beats.append(time.monotonic());app.after(20,heartbeat)
        def feed():
            if not app.connected:
                if time.monotonic()-started<8:app.after(50,feed)
                else:app.on_close()
                return
            packet=frame(1,7,bytes(92))*10+frame(1,0x35,struct.pack('<IBBBB',1000,1,0,0,0))
            for _ in range(8):app.worker.send_binary(packet)
            app.after(50,check)
        def check():
            if app.nav_csv.counts['NAV-SAT']<8 and time.monotonic()-started<8:
                app.after(50,check);return
            result.update(app.nav_csv.counts);result['dropped']=app.worker.dropped
            app.on_close()
        heartbeat();app.after(10,app.toggle_connection);app.after(100,feed)
        app.mainloop()
        self.assertEqual(result,{'NAV-PVT':80,'NAV-SAT':8,'dropped':0})
        self.assertLess(max(b-a for a,b in zip(beats,beats[1:])),.5)
