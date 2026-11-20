"""NMEA 0183 parser and multi-signal GSV cycle assembly (no UI dependencies)."""
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import re
import time


QUALITY = {0: '未定位', 1: 'GNSS 单点定位', 2: '差分定位', 3: 'PPP',
           4: 'RTK 固定解', 5: 'RTK 浮点解', 6: '惯性推算', 7: '基站模式'}
SYSTEMS = {'GP': 'GPS/QZSS/SBAS', 'GN': 'GNSS', 'GB': '北斗', 'BD': '北斗',
           'GL': 'GLONASS', 'GA': 'Galileo', 'GQ': 'QZSS', 'GI': 'NavIC', 'IR': 'NavIC'}


def checksum(body):
    result = 0
    for value in body.encode('ascii'):
        result ^= value
    return f'{result:02X}'


def sentence(body):
    return f'${body}*{checksum(body)}'


def number(value):
    if not value:
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ValueError('非有限数值')
    return result


def coordinate(value, direction, latitude):
    if not value:
        return None
    allowed = ('N', 'S') if latitude else ('E', 'W')
    if direction not in allowed:
        raise ValueError('经纬度方向无效')
    raw = number(value)
    degrees = int(raw // 100)
    minutes = raw - degrees * 100
    limit = 90 if latitude else 180
    if raw < 0 or not 0 <= minutes < 60 or degrees > limit or (degrees == limit and minutes):
        raise ValueError('经纬度超出范围')
    result = degrees + minutes / 60
    return -result if direction in ('S', 'W') else result


def utc_time(value):
    if not value:
        return None
    if not re.fullmatch(r'\d{6}(?:\.\d+)?', value):
        raise ValueError('UTC 时间格式无效')
    h, m, s = int(value[:2]), int(value[2:4]), float(value[4:])
    if h > 23 or m > 59 or s >= 61:
        raise ValueError('UTC 时间超出范围')
    return f'{value[:2]}:{value[2:4]}:{value[4:]} UTC'


def parse(line, allow_missing_checksum=False):
    line = line.strip()
    if not line.startswith('$'):
        raise ValueError('不是 NMEA 文本帧')
    content = line[1:]
    if '*' in content:
        body, check = content.rsplit('*', 1)
        if not re.fullmatch(r'[0-9A-Fa-f]{2}', check) or checksum(body) != check.upper():
            raise ValueError('校验和错误')
    else:
        if not allow_missing_checksum:
            raise ValueError('缺少校验和')
        body = content
    f = body.split(',')
    if not re.fullmatch(r'[A-Z]{2}(GGA|RMC|GSA|GSV)', f[0]):
        return None
    talker, kind = f[0][:2], f[0][2:]
    data = {'kind': kind, 'talker': talker}
    minimum = {'GGA': 15, 'RMC': 10, 'GSA': 18, 'GSV': 4}[kind]
    if len(f) < minimum:
        raise ValueError(f'{kind} 字段不足')
    if kind == 'GGA':
        quality = int(f[6] or 0)
        data.update(utc=utc_time(f[1]), latitude=coordinate(f[2], f[3], True),
                    longitude=coordinate(f[4], f[5], False), quality=quality,
                    satellites=int(f[7]) if f[7] else None, hdop=number(f[8]),
                    altitude=number(f[9]), altitude_unit=f[10], geoid=number(f[11]),
                    age=number(f[13]), station=f[14], valid=quality > 0)
    elif kind == 'RMC':
        if f[2] not in ('A', 'V'):
            raise ValueError('RMC 定位状态无效')
        knots = number(f[7])
        date = None
        if f[9]:
            # GNSS applications: 80..99 => 1980..1999, 00..79 => 2000..2079.
            if not re.fullmatch(r'\d{6}', f[9]):
                raise ValueError('RMC 日期格式无效')
            y = int(f[9][4:])
            date = datetime(1900 + y if y >= 80 else 2000 + y,
                            int(f[9][2:4]), int(f[9][:2]), tzinfo=timezone.utc).date().isoformat()
        data.update(utc=utc_time(f[1]), date=date, valid=f[2] == 'A', status=f[2],
                    latitude=coordinate(f[3], f[4], True), longitude=coordinate(f[5], f[6], False),
                    knots=knots, kmh=None if knots is None else knots * 1.852,
                    course=number(f[8]), mode=f[12] if len(f) > 12 else '')
    elif kind == 'GSA':
        fix = int(f[2])
        if fix not in (1, 2, 3):
            raise ValueError('GSA 定位维度无效')
        data.update(mode=f[1], fix=fix, prns=[x for x in f[3:15] if x],
                    pdop=number(f[15]), hdop=number(f[16]), vdop=number(f[17]),
                    system=f[18] if len(f) > 18 else '')
    elif kind == 'GSV':
        total, index, count = map(int, f[1:4])
        if not 1 <= index <= total <= 64 or count < 0:
            raise ValueError('GSV 分包编号无效')
        payload = f[4:]
        signal = ''
        if len(payload) % 4 == 1:
            signal = payload[-1]
            payload = payload[:-1]
        if len(payload) % 4 or len(payload) > 16:
            raise ValueError('GSV 卫星字段不完整')
        satellites = []
        for i in range(0, len(payload), 4):
            prn, elevation, azimuth, cn0 = payload[i:i + 4]
            if not prn:
                continue
            el, az, cn = number(elevation), number(azimuth), number(cn0)
            if (el is not None and not 0 <= el <= 90) or (az is not None and not 0 <= az <= 360):
                raise ValueError('GSV 角度超出范围')
            if cn is not None and not 0 <= cn <= 99:
                raise ValueError('GSV C/N0 超出范围')
            satellites.append({'prn': prn, 'elevation': el, 'azimuth': az, 'cn0': cn})
        data.update(total=total, index=index, count=count, signal=signal, satellites=satellites)
    return data


@dataclass
class Timed:
    data: dict
    received: float


class Navigation:
    def __init__(self):
        self.latest = {}
        self.gsa = {}
        self.gsv = {}
        self.pending = {}
        self.counts = {k: 0 for k in ('GGA', 'RMC', 'GSA', 'GSV')}

    def update(self, data, now=None):
        now = time.monotonic() if now is None else now
        kind = data['kind']
        self.counts[kind] += 1
        self.latest[kind] = Timed(data, now)
        if kind == 'GSA':
            self.gsa[(data['talker'], data['system'])] = Timed(data, now)
        if kind != 'GSV':
            return
        key = (data['talker'], data['signal'])
        if data['index'] == 1:
            self.pending[key] = {'total': data['total'], 'count': data['count'], 'parts': {}, 'time': now}
        cycle = self.pending.get(key)
        if (not cycle or now - cycle['time'] > 5 or cycle['total'] != data['total']
                or cycle['count'] != data['count']):
            return
        cycle['parts'][data['index']] = data['satellites']
        if len(cycle['parts']) == cycle['total']:
            satellites = [s for i in range(1, cycle['total'] + 1) for s in cycle['parts'][i]]
            self.gsv[key] = Timed({'satellites': satellites, 'count': data['count']}, now)
            del self.pending[key]

    def satellite_rows(self, now=None, max_age=10):
        now = time.monotonic() if now is None else now
        rows = []
        for (talker, signal), item in self.gsv.items():
            if now - item.received <= max_age:
                for satellite in item.data['satellites']:
                    rows.append(dict(satellite, talker=talker, signal=signal))
        return rows


class LineBuffer:
    """Keep fragments between reads; recover at '$' after binary/noisy input."""
    def __init__(self):
        self.buffer = bytearray()

    def feed(self, chunk):
        self.buffer.extend(chunk)
        lines = []
        while b'\n' in self.buffer:
            raw, _, self.buffer = self.buffer.partition(b'\n')
            start = raw.rfind(b'$')
            if start >= 0:
                raw = raw[start:]
            if raw.strip():
                lines.append(raw.decode('ascii', errors='replace').strip())
        if len(self.buffer) > 16384:
            self.buffer.clear()
        return lines
