import unittest
from unittest.mock import Mock
import serial
from transport import SerialWorker


class ReadRecoveryTests(unittest.TestCase):
    def test_failed_handle_is_reopened_without_replaying_configuration(self):
        worker=SerialWorker('test',921600)
        worker.stop_event.wait=Mock(return_value=False)
        worker.commands.put({'token':3,'payload':b'configuration'})
        worker.flight_owner=True
        worker.run_session=Mock(side_effect=[serial.SerialException('ClearCommError failed (PermissionError(13))'),None])
        worker.run()
        self.assertEqual(worker.run_session.call_count,2)
        self.assertEqual(worker.reconnects,1)
        self.assertFalse(worker.flight_owner)
        self.assertTrue(worker.commands.empty())
        events=[]
        while not worker.events.empty():events.append(worker.events.get_nowait())
        self.assertIn('reconnecting',[kind for kind,value in events])
        self.assertIn('flight_error',[kind for kind,value in events])
        self.assertNotIn('error',[kind for kind,value in events])

    def test_one_overlapped_read_failure_recovers_without_reopening(self):
        worker=SerialWorker('test',921600)
        worker.stop_event.wait=Mock(return_value=False)
        device=Mock(in_waiting=3)
        device.read.side_effect=[serial.SerialException('GetOverlappedResult failed (PermissionError(13))'),b'abc']
        self.assertEqual(worker.read_chunk(device),b'abc')
        self.assertEqual(worker.read_retries,1)
        device.open.assert_not_called();device.write.assert_not_called()

    def test_persistent_driver_failure_is_reported_after_bounded_retries(self):
        worker=SerialWorker('test',921600)
        worker.stop_event.wait=Mock(return_value=False)
        device=Mock(in_waiting=1)
        device.read.side_effect=serial.SerialException('GetOverlappedResult failed')
        with self.assertRaises(serial.SerialException):worker.read_chunk(device)
        self.assertEqual(device.read.call_count,4)
        self.assertEqual(worker.read_retries,3)

    def test_other_read_failures_are_not_hidden(self):
        worker=SerialWorker('test',921600);device=Mock(in_waiting=1)
        device.read.side_effect=serial.SerialException('device disconnected')
        with self.assertRaises(serial.SerialException):worker.read_chunk(device)
        self.assertEqual(device.read.call_count,1)

    def test_user_stop_does_not_become_a_driver_error(self):
        worker=SerialWorker('test',921600);worker.stop();device=Mock(in_waiting=1)
        device.read.side_effect=serial.SerialException('GetOverlappedResult failed')
        self.assertEqual(worker.read_chunk(device),b'')
