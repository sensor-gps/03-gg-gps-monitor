"""UBX framing, checksum and typed navigation decoding."""
import struct

UBX_NAMES = {
    (0x01, 0x07): 'NAV-PVT（定位、时间、速度）',
    (0x01, 0x35): 'NAV-SAT（卫星状态）',
    (0x0A, 0x04): 'MON-VER（固件版本）',
    (0x05, 0x00): 'ACK-NAK（否定应答）',
    (0x05, 0x01): 'ACK-ACK（确认应答）',
    (0x06, 0x00): 'CFG-PRT（端口设置）',
    (0x06, 0x01): 'CFG-MSG（消息输出设置）',
    (0x06, 0x08): 'CFG-RATE（导航周期）',
    (0x06, 0x8A): 'CFG-VALSET（配置键写入）',
    (0x06, 0x8B): 'CFG-VALGET（配置键查询）',
    (0x06, 0x24): 'CFG-NAV5（导航引擎）',
    (0x06, 0x41): 'CFG 私有高性能配置',
    (0x13, 0x60): 'MGA-ACK（辅助数据应答）',
}

def message_name(cls, mid):
    return UBX_NAMES.get((cls, mid), f'UBX 类别 0x{cls:02X} / 消息 0x{mid:02X}')

def frame(cls, mid, payload=b''):
    body = bytes([cls, mid]) + struct.pack('<H', len(payload)) + payload
    a = b = 0
    for x in body:
        a = (a+x)&255
        b = (b+a)&255
    return b'\xb5\x62'+body+bytes([a,b])

class Stream:
    def __init__(self):
        self.buffer = bytearray()
    def feed(self, chunk):
        self.buffer.extend(chunk)
        result=[]
        while self.buffer:
            if self.buffer.startswith(b'BK'):
                import binascii
                if len(self.buffer)<8:break
                n=((self.buffer[6]&15)<<8)|self.buffer[7]
                if n>1024:
                    del self.buffer[0];continue
                if len(self.buffer)<n+8:break
                raw=bytes(self.buffer[:n+8])
                if binascii.crc_hqx(raw[4:],0)!=int.from_bytes(raw[2:4],'big'):
                    result.append(('protocol_error','BK CRC16 error'));del self.buffer[0];continue
                del self.buffer[:n+8];result.append(('bk',raw))
            elif self.buffer.startswith(b'\xb5\x62'):
                if len(self.buffer)<6: break
                n=int.from_bytes(self.buffer[4:6], 'little')
                if n>8192:
                    del self.buffer[0]; continue
                if len(self.buffer)<n+8: break
                raw=bytes(self.buffer[:n+8])
                if frame(raw[2],raw[3],raw[6:-2]) != raw:
                    result.append(('protocol_error','UBX checksum error'))
                    del self.buffer[0]; continue
                del self.buffer[:n+8]
                result.append(('ubx',raw))
            elif self.buffer[0]==36:
                end=self.buffer.find(b'\n')
                sync=self.buffer.find(b'\xb5\x62')
                bk_sync=self.buffer.find(b'BK')
                if bk_sync>=0 and (sync<0 or bk_sync<sync):sync=bk_sync
                if sync>=0 and (end<0 or sync<end):
                    del self.buffer[:sync]; continue
                if end<0:
                    if len(self.buffer)>16384: self.buffer.clear()
                    break
                raw=bytes(self.buffer[:end+1]); del self.buffer[:end+1]
                result.append(('rx',raw.decode('ascii',errors='replace').strip()))
            elif self.buffer in (b'\xb5',b'B'): break
            else: del self.buffer[0]
        return result

def decode(raw):
    c,m=raw[2:4]; p=raw[6:-2]
    d={'message':message_name(c,m),'identifier':f'0x{c:02X}-0x{m:02X}','length':len(p)}
    if (c,m)==(1,7) and len(p)!=92:raise ValueError('NAV-PVT length mismatch (expected 92)')
    if (c,m)==(1,0x35) and len(p)<8:raise ValueError('NAV-SAT header truncated')
    if (c,m)==(1,7) and len(p)>=92:
        d.update(message='NAV-PVT',UTC=f'{struct.unpack_from("<H",p,4)[0]:04}-{p[6]:02}-{p[7]:02} {p[8]:02}:{p[9]:02}:{p[10]:02}',
                 time_valid=(p[11]&3)==3,fix_type=p[20],fix_valid=bool(p[21]&1),satellites=p[23])
        for name,offset,scale,code in [('longitude',24,1e-7,'i'),('latitude',28,1e-7,'i'),('height_m',32,.001,'i'),('MSL_m',36,.001,'i'),('hAcc_m',40,.001,'I'),('vAcc_m',44,.001,'I'),('speed_m_s',60,.001,'i'),('heading_deg',64,1e-5,'i'),('pDOP',76,.01,'H')]:
            d[name]=struct.unpack_from('<'+code,p,offset)[0]*scale
        d['iTOW_ms']=struct.unpack_from('<I',p)[0]
        # Python float is IEEE-754 binary64 (C double). NAV-PVT uses I4 / 1e7 degrees.
        d['longitude']=struct.unpack_from('<i',p,24)[0]/10_000_000.0
        d['latitude']=struct.unpack_from('<i',p,28)[0]/10_000_000.0
        d['sAcc_m_s']=struct.unpack_from('<I',p,68)[0]/1000.0
        d['headAcc_deg']=struct.unpack_from('<I',p,72)[0]/100000.0
        for name,offset in [('velN_m_s',48),('velE_m_s',52),('velD_m_s',56)]:d[name]=struct.unpack_from('<i',p,offset)[0]*.001
    elif (c,m)==(1,0x35) and len(p)>=8:
        if len(p)!=8+12*p[5]: raise ValueError('NAV-SAT length mismatch')
        d.update(message='NAV-SAT',iTOW_ms=struct.unpack_from('<I',p)[0],version=p[4],satellites=p[5],signals=[])
        for offset in range(8,len(p),12):
            gnss,sv,cn,el,az,res,flags=struct.unpack_from('<BBBbhhI',p,offset)
            d['signals'].append(dict(gnss=gnss,sv=sv,cn0=cn,elevation=el,azimuth=az,pseudorange_residual_m=res*.1,quality=flags&7,health=(flags>>4)&3,flags=f'0x{flags:08X}',used=bool(flags&8)))
    elif (c,m)==(10,4):
        d.update(message='MON-VER',version=p.replace(b'\x00',b' ').decode('ascii',errors='replace'))
    elif c==5 and m in (0,1) and len(p)==2:
        d.update(message='ACK-ACK' if m else 'ACK-NAK',target=f'{p[0]:02X}-{p[1]:02X}')
    elif (c,m)==(6,8) and len(p)==6:
        period,cycles,ref=struct.unpack('<HHH',p)
        d.update(message='CFG-RATE',measurement_ms=period,nav_cycles=cycles,time_reference=ref)
    elif (c,m)==(6,0) and len(p)==20:
        d.update(message='CFG-PRT',port=p[0],baud=struct.unpack_from('<I',p,8)[0],input_mask=struct.unpack_from('<H',p,12)[0],output_mask=struct.unpack_from('<H',p,14)[0])
    elif (c,m)==(6,1) and len(p) in (3,8):
        d.update(message='CFG-MSG',target=f'{p[0]:02X}-{p[1]:02X}',port_rates=list(p[2:]))
    else: d['payload_hex']=p.hex(' ')
    return d
