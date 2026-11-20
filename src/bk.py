"""BK frame codec. Header CRC and length follow manual chapter 3.2."""
import binascii
import struct


def frame(main, sub, payload=b'', sequence=0):
    if len(payload)>1024:raise ValueError('BK payload exceeds 1024 bytes')
    body=bytes([main,sub,((sequence&15)<<4)|(len(payload)>>8),len(payload)&255])+payload
    return b'BK'+binascii.crc_hqx(body,0).to_bytes(2,'big')+body


def decode(raw):
    p=raw[8:];main,sub=raw[4:6]
    d={'类型':f'{main:02X}-{sub:02X}','载荷长度':len(p),'原始载荷':p.hex(' ')}
    if (main,sub)==(0x41,0) and len(p)==60:
        d.update(消息='BK_PNT_NAV',毫秒=struct.unpack_from('<H',p)[0],UTC=f'{2000+p[7]}-{p[6]:02}-{p[5]:02} {p[4]:02}:{p[3]:02}:{p[2]:02}',定位类型=p[8]&7,时间有效级别=p[8]>>6,卫星数=p[9],PDOP=p[10]*.1,版本=p[11],信号掩码=struct.unpack_from('<H',p,12)[0])
        for offset,key in [(30,'水平精度_m'),(32,'垂直精度_m'),(34,'速度精度_m_s'),(36,'航向精度_deg'),(38,'北向速度'),(40,'东向速度'),(42,'下向速度'),(44,'地速'),(46,'航向')]:d[key]=struct.unpack_from('<e',p,offset)[0]
        d['经度原始值'],d['纬度原始值'],d['椭球高_mm']=struct.unpack_from('<iii',p,48)
        d['坐标说明']='手册未注明经纬度整数比例，保留原始值，不猜测换算。'
        d['各信号CN0原始值']=list(p[14:22]);d['各信号可见卫星数']=list(p[22:30])
    elif (main,sub)==(0x36,0) and len(p)==44:
        d.update(消息='BK_Sensor_Output',GPS周=struct.unpack_from('<H',p)[0],GPS周内秒=struct.unpack_from('<d',p,2)[0],有效掩码=p[10])
        for offset,key,mask in [(11,'角速率X',2),(15,'角速率Y',2),(19,'角速率Z',2),(23,'加速度X',4),(27,'加速度Y',4),(31,'加速度Z',4),(35,'温度',8),(39,'车速',16)]:
            d[key]=struct.unpack_from('<f',p,offset)[0] if p[10]&mask else '无效'
        d['倒车档位']=p[43] if p[10]&16 else '无效'
    elif (main,sub)==(0x1c,0) and len(p)==12:
        mask,lat,lon=struct.unpack('<Iii',p);d.update(消息='BK_AGNSS_Request',请求系统掩码=mask,纬度=lat*.001,经度=lon*.001)
    elif main in (1,3,0x19,0x45,0x27):
        d['消息']='BK ACK（收到命令；不等于配置回读）'
        if (main,sub)==(3,7):d['版本文本']=p.rstrip(b'\0').decode('ascii',errors='replace')
    return d
