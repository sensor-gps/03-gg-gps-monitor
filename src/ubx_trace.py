import struct
import json
from ubx import frame,decode

KEYS={0x30210001:('RATE_MEAS 测量周期 / ms',2),0x30210002:('RATE_NAV 导航周期',2),0x20910007:('NAV-PVT UART1 输出倍率',1),0x20910016:('NAV-SAT UART1 输出倍率',1),0x40520001:('UART1 波特率',4)}

def values(payload):
    if len(payload)<4:raise ValueError('配置载荷头不足')
    result={};i=4;sizes={1:1,2:1,3:2,4:4,5:8}
    while i<len(payload):
        if i+4>len(payload):raise ValueError('配置键不完整')
        k=int.from_bytes(payload[i:i+4],'little');i+=4;n=sizes.get((k>>28)&7)
        if n is None or i+n>len(payload):raise ValueError('配置值长度错误')
        result[k]=int.from_bytes(payload[i:i+n],'little');i+=n
    return result

def valset(key,value,layer_mask=1):
    """CFG-VALSET layer mask: RAM=1, BBR=2, Flash=4."""
    if layer_mask not in (1,2,3,4,5,6,7): raise ValueError('invalid CFG-VALSET layer mask')
    return frame(6,0x8a,bytes((0,layer_mask,0,0))+struct.pack('<I',key)+value.to_bytes(KEYS[key][1],'little'))
def valget(keys,layer=0):
    """CFG-VALGET layer: RAM=0, BBR=1, Flash=2, default=7."""
    if layer not in (0,1,2,7): raise ValueError('invalid CFG-VALGET layer')
    return frame(6,0x8b,bytes((0,layer,0,0))+b''.join(struct.pack('<I',k) for k in keys))

def explain(raw,direction):
    c,m=raw[2:4];p=raw[6:-2]
    lines=[f'{direction} 完整帧（{len(raw)} 字节）：{raw.hex(" ").upper()}',
           '偏移 0–1 | B5 62 | UBX 同步包头',
           f'偏移 2–3 | {c:02X} {m:02X} | '+{(6,0x8a):'CFG-VALSET 配置写入',(6,0x8b):'CFG-VALGET 配置查询/返回',(5,1):'ACK-ACK 肯定应答',(5,0):'ACK-NAK 否定应答'}.get((c,m),'UBX 消息类别 / 编号'),
           f'偏移 4–5 | {raw[4:6].hex(" ")} | 载荷长度 {len(p)} 字节，U2 小端',
           f'偏移 6 起 | {p.hex(" ")} | 完整载荷']
    if c==6 and m in (0x8a,0x8b) and len(p)>=4:
        layer_text = ('写入层位掩码：1=RAM，2=BBR，4=Flash' if m==0x8a else '读取层编号：0=RAM，1=BBR，2=Flash，不是位掩码')
        lines += [f'载荷 +0 | version={p[0]}',f'载荷 +1 | layer={p[1]}；'+layer_text,f'载荷 +2..3 | {p[2:4].hex(" ")} | '+('保留字段' if m==0x8a else 'position='+str(int.from_bytes(p[2:4],'little')))]
        if m==0x8b and direction=='TX':
            for i in range(4,len(p),4):
                k=int.from_bytes(p[i:i+4],'little');lines.append(f'载荷 +{i}..{i+3} | {p[i:i+4].hex(" ")} | key=0x{k:08X} '+KEYS.get(k,('其他配置键',0))[0])
        else:
            try:
                offset=4
                for k,v in values(p).items():
                    n={1:1,2:1,3:2,4:4,5:8}[(k>>28)&7]
                    lines.append(f'载荷 +{offset}..{offset+3} | {p[offset:offset+4].hex(" ")} | key=0x{k:08X} '+KEYS.get(k,('其他配置键',n))[0])
                    lines.append(f'载荷 +{offset+4}..{offset+3+n} | {p[offset+4:offset+4+n].hex(" ")} | value={v}，{n} 字节小端');offset+=4+n
            except ValueError as exc:lines.append('解析失败：'+str(exc))
    elif c==5 and len(p)==2:lines.append(f'载荷 +0..1 | 应答目标 class=0x{p[0]:02X}, id=0x{p[1]:02X}；不回显具体配置键')
    else:
        try:lines.append('交错接收消息解析：'+json.dumps(decode(raw),ensure_ascii=False))
        except (ValueError,struct.error) as exc:lines.append('载荷解析失败：'+str(exc))
    lines.append(f'偏移 {len(raw)-2}..{len(raw)-1} | {raw[-2:].hex(" ")} | CK_A / CK_B；校验范围：CLASS 到载荷末尾；'+('校验通过' if frame(c,m,p)==raw else '校验失败'))
    lines.append('校验算法：A=B=0；逐字节 A=(A+byte)&0xFF，B=(B+A)&0xFF；帧尾依次放 A、B。')
    return '\n'.join(lines)+'\n\n'
