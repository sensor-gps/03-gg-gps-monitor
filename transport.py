"""Serial I/O belongs to a worker; all Tk widgets stay on the main thread."""
import queue
import threading
import time
import serial
from ubx import Stream


class ReceivedFrame(bytes):
    """Bytes-compatible frame stamped before entering the GUI event queue."""
    def __new__(cls,raw):
        value=super().__new__(cls,raw)
        value.received_at=time.time()
        value.received_monotonic=time.monotonic()
        return value


class SerialWorker(threading.Thread):
    def __init__(self, port, baudrate):
        super().__init__(daemon=True)
        self.port, self.baudrate = port, baudrate
        self.events = queue.Queue(maxsize=10000)
        self.commands = queue.Queue(maxsize=100)
        self.stop_event = threading.Event()
        self.dropped = 0
        self.flight_owner = False
        self.read_retries = 0
        self.reconnects = 0

    def read_chunk(self,device):
        # CH340 can abort a pending overlapped read once without losing its handle.
        # Retry reads only; never replay writes or silently reopen/reset the receiver.
        for attempt in range(4):
            try:return device.read(8192)
            except (serial.SerialException,OSError) as exc:
                if self.stop_event.is_set():return b''
                transient='GetOverlappedResult' in str(exc) or getattr(exc,'winerror',None) in (5,995)
                if not transient or attempt==3:raise
                self.read_retries+=1
                self.emit('warning',f'串口读取暂时异常，重试 {attempt+1}/3：{exc}')
                if self.stop_event.wait(.1):return b''

    def emit(self, kind, value):
        try:
            self.events.put_nowait((kind, value))
        except queue.Full:
            self.dropped += 1
            if kind != 'rx':
                # Preserve connection/error/close events even under sustained RX overload.
                try:
                    self.events.get_nowait()
                except queue.Empty:
                    pass
                self.events.put_nowait((kind, value))

    def send(self, command):
        if self.flight_owner:raise ValueError('飞控配置正在执行，请先停止或等待完成')
        command = command.strip()
        if not command.startswith('$') or '\r' in command or '\n' in command:
            raise ValueError('请输入以 $ 开头的单行 ASCII 命令')
        command.encode('ascii')
        self.commands.put_nowait(command)

    def send_binary(self, payload):
        if self.flight_owner:raise ValueError('飞控配置正在执行，请先停止或等待完成')
        self.commands.put_nowait(bytes(payload))

    def run(self):
        try:
            while not self.stop_event.is_set():
                try:
                    self.run_session()
                    break
                except (serial.SerialException,OSError) as exc:
                    if self.stop_event.is_set():break
                    recoverable=any(word in str(exc) for word in ('GetOverlappedResult','ClearCommError','PermissionError(13'))
                    if not recoverable:raise
                    self.flight_owner=False
                    while True:
                        try:job=self.commands.get_nowait()
                        except queue.Empty:break
                        if isinstance(job,dict):self.emit('flight_error',(job['token'],'串口驱动异常，取消未发送配置；不会自动重发'))
                    self.emit('reconnecting',str(exc))
                    last_error=exc
                    for attempt in range(5):
                        if self.stop_event.wait(.5*(attempt+1)):return
                        try:
                            # run_session owns and closes each new handle; no write is replayed.
                            self.reconnects+=1
                            self.run_session()
                            return
                        except (serial.SerialException,OSError) as retry_error:
                            last_error=retry_error
                            if not any(word in str(retry_error) for word in ('GetOverlappedResult','ClearCommError','PermissionError(13','could not open port')):raise
                            self.emit('warning',f'重新连接尝试 {attempt+1}/5 失败：{retry_error}')
                    raise last_error
        except Exception as exc:
            if not self.stop_event.is_set():self.emit('error',str(exc))
        finally:self.emit('closed','')

    def run_session(self):
        device=serial.serial_for_url(self.port, baudrate=self.baudrate, timeout=0,
                                   write_timeout=1, bytesize=8, parity='N', stopbits=1,
                                   xonxoff=False, rtscts=False, dsrdtr=False,do_not_open=True)
        # Set control lines before opening: avoid pyserial's default DTR/RTS pulse.
        device.dtr=False;device.rts=False
        with device:
            self.emit('connected', f'{self.port} / {self.baudrate} / 8N1')
            framer = Stream()
            last_write = 0
            while not self.stop_event.is_set():
                if time.monotonic() - last_write >= 0.2:
                    try:
                        command = self.commands.get_nowait()
                    except queue.Empty:
                        command = None
                    if command is not None:
                        if isinstance(command, dict):
                            token=command['token']
                            if not self.flight_owner:
                                self.emit('flight_error',(token,'流程已取消，未发送'))
                                continue
                            try:
                                if 'baud' in command:
                                    device.baudrate=command['baud']
                                    self.baudrate=command['baud']
                                if command.get('reopen'):
                                    device.close();device.open()
                                    framer=Stream()
                                if command.get('payload'):
                                    payload=command['payload']
                                    if device.write(payload)!=len(payload):raise OSError('串口写入不完整')
                                    device.flush()
                                    self.emit('tx',payload.hex(' '))
                                self.emit('flight_tx',token)
                            except Exception as exc:
                                self.emit('flight_error',(token,str(exc)))
                            last_write=time.monotonic()
                            continue
                        payload = command if isinstance(command, bytes) else (command + '\r\n').encode('ascii')
                        if device.write(payload) != len(payload):
                            raise OSError('串口写入不完整')
                        self.emit('tx', command.hex(' ') if isinstance(command, bytes) else command)
                        last_write = time.monotonic()
                chunk = self.read_chunk(device)
                if chunk:
                    # Preserve exactly what the receiver delivered, before protocol parsing.
                    self.emit('raw_chunk', bytes(chunk))
                for kind, value in framer.feed(chunk):
                    if kind=='ubx':value=ReceivedFrame(value)
                    self.emit(kind, value)
                # Poll buffered input rather than repeatedly starting timed Windows reads.
                # In nonblocking mode ReadFile requests only already queued bytes.
                self.stop_event.wait(.01)

    def stop(self):
        self.stop_event.set()
