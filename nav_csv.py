"""Selected NAV message recording with separate, stable CSV schemas."""
import csv
import time
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog

PVT_FIELDS=['UTC','time_valid','fix_type','fix_valid','satellites','longitude','latitude','height_m','MSL_m','hAcc_m','vAcc_m','speed_m_s','sAcc_m_s','heading_deg','headAcc_deg','pDOP','velN_m_s','velE_m_s','velD_m_s']
SAT_FIELDS=['satellites','version','gnss','sv','cn0','elevation','azimuth','pseudorange_residual_m','quality','health','flags','used']
COMMON=['received_at','frame_index','iTOW_ms','raw_hex']


def export_raw_ubx(path,rows):
    """Preserve receive order and collapse SAT's per-satellite CSV rows."""
    seen=set();count=0
    with Path(path).open('wb') as handle:
        for row in rows:
            key=(row['message_type'],row['frame_index'],row['received_at'])
            if key in seen:continue
            handle.write(bytes.fromhex(row['raw_hex']))
            seen.add(key);count+=1
    return count

def rtcm_crc24q(data):
    crc=0
    for value in data:
        crc ^= value << 16
        for _ in range(8):crc=((crc<<1)^0x1864CFB)&0xFFFFFF if crc&0x800000 else (crc<<1)&0xFFFFFF
    return crc

def extract_rtcm(data):
    output=bytearray();frames=0;offset=0
    while offset+3<=len(data):
        start=data.find(b'\xd3',offset)
        if start<0:break
        if start+3>len(data):break
        if data[start+1]&0xFC:
            offset=start+1;continue
        length=((data[start+1]&3)<<8)|data[start+2];end=start+length+6
        if end>len(data):
            offset=start+1;continue
        raw=data[start:end]
        if rtcm_crc24q(raw[:-3])==int.from_bytes(raw[-3:],'big'):
            output.extend(raw);frames+=1;offset=end
        else:offset=start+1
    return bytes(output),frames


def export_plotjuggler(path,rows):
    """Single numeric CSV, hierarchical channel names and one row per frame."""
    frames={}
    for row in rows:
        name=row['message_type'];prefix='pvt' if name=='NAV-PVT' else 'sat'
        stamp=datetime.fromisoformat(row['received_at']).timestamp()
        key=(stamp,name,row['frame_index'])
        output=frames.setdefault(key,{'timestamp':stamp})
        fields=['frame_index','iTOW_ms','host_rx_timestamp','processing_delay_ms']+(PVT_FIELDS if prefix=='pvt' else ['satellites','version'])
        for field in fields:
            value=row.get(field)
            if isinstance(value,(int,float)):output[f'{prefix}/{field}']=int(value) if isinstance(value,bool) else value
        if prefix=='sat' and 'sv' in row:
            satellite=f'sat/gnss_{row["gnss"]}/sv_{row["sv"]}'
            for field in SAT_FIELDS:
                if field in ('satellites','version','gnss','sv'):continue
                value=row.get(field)
                if field=='flags' and isinstance(value,str):value=int(value,16)
                if isinstance(value,(int,float)):output[f'{satellite}/{field}']=int(value) if isinstance(value,bool) else value
    ordered=[value for key,value in sorted(frames.items())]
    # CSV has no types: 17 significant digits preserve a binary64 round trip.
    for row in ordered:
        for field in ('pvt/longitude','pvt/latitude'):
            if field in row:row[field]=format(row[field],'.17g')
    columns=['timestamp']+sorted({field for row in ordered for field in row if field!='timestamp'})
    with Path(path).open('w',newline='',encoding='utf-8-sig') as handle:
        writer=csv.DictWriter(handle,fieldnames=columns,restval='nan')
        writer.writeheader();writer.writerows(ordered)
    return len(ordered)


def export_type(path,name,rows):
    """One message schema per file; stable ordering keeps each SAT frame together."""
    fields=['message_type']+COMMON+(PVT_FIELDS if name=='NAV-PVT' else SAT_FIELDS)
    selected=sorted((row for row in rows if row['message_type']==name),
                    key=lambda row:(datetime.fromisoformat(row['received_at']),row['frame_index']))
    with Path(path).open('w',newline='',encoding='utf-8-sig') as handle:
        writer=csv.DictWriter(handle,fieldnames=fields,extrasaction='ignore')
        writer.writeheader();writer.writerows(selected)
    return len(selected)


class NavCSVWriter:
    def __init__(self,directory):
        self.directory=Path(directory);self.files={};self.writers={};self.counts={'NAV-PVT':0,'NAV-SAT':0}

    def write(self,raw,data):
        name=data['message']
        if name not in self.counts:return
        if name not in self.files:
            self.directory.mkdir(parents=True,exist_ok=True)
            handle=(self.directory/(name+'.csv')).open('x',newline='',encoding='utf-8-sig')
            self.files[name]=handle
            writer=csv.DictWriter(handle,fieldnames=COMMON+(PVT_FIELDS if name=='NAV-PVT' else SAT_FIELDS),extrasaction='ignore')
            self.writers[name]=writer;writer.writeheader()
        self.counts[name]+=1
        row={**data,'received_at':datetime.now().astimezone().isoformat(timespec='milliseconds'),'frame_index':self.counts[name],'raw_hex':raw.hex(' ').upper()}
        rows=[{**row,**signal} for signal in data.get('signals',[])] if name=='NAV-SAT' else [row]
        # Preserve even a valid SAT frame reporting zero satellites.
        self.writers[name].writerows(rows or [row]);self.files[name].flush()

    def close(self):
        for handle in self.files.values():handle.close()
        self.files.clear();self.writers.clear()


class NavCSVControls(ttk.Frame):
    def __init__(self,parent):
        super().__init__(parent);self.pack(fill='x',pady=5)
        self.enabled=tk.BooleanVar(value=True)
        self.selected={name:tk.BooleanVar(value=name=='NAV-PVT') for name in ('NAV-PVT','NAV-SAT')}
        self.rows=[];self.counts={'NAV-PVT':0,'NAV-SAT':0}
        self.raw_buffer=bytearray()
        ttk.Checkbutton(self,text='接收数据到缓冲',variable=self.enabled,command=self.toggle).pack(side='left')
        ttk.Label(self,text='记录主题：').pack(side='left',padx=(8,0))
        for name,var in self.selected.items():ttk.Checkbutton(self,text=name,variable=var).pack(side='left',padx=5)
        ttk.Button(self,text='保存到文件',command=self.choose).pack(side='left',padx=5)
        ttk.Button(self,text='清空缓冲',command=self.clear).pack(side='left',padx=5)
        self.status=tk.StringVar(value='等待数据；仅缓冲到内存，点击“保存到文件”导出 CSV。')
        ttk.Label(self,textvariable=self.status,wraplength=800).pack(side='left',fill='x',expand=True)

    def choose(self):
        rows=[row for row in self.rows if self.selected[row['message_type']].get()]
        if not rows:
            self.status.set('所选类型暂无缓冲数据。');return
        path=filedialog.asksaveasfilename(title='保存 PlotJuggler CSV（pvt / sat 主题）',initialfile=f'GNSS_{datetime.now():%Y%m%d_%H%M%S}.csv',defaultextension='.csv',filetypes=[('CSV 文件','*.csv')])
        if not path:return
        raw_path=Path(path).with_suffix('.ubx')
        if raw_path==Path(path):
            self.status.set('请使用 .csv 扩展名保存，原始文件将使用 .ubx 扩展名。');return
        # Keep earlier raw captures intact, even when replacing an existing CSV.
        number=1
        while raw_path.exists():
            raw_path=Path(path).with_name(f'{Path(path).stem}_raw_{number}.ubx');number+=1
        try:
            count=export_plotjuggler(path,rows)
            raw_bytes=bytes(self.raw_buffer) if self.raw_buffer else b''.join(bytes.fromhex(r['raw_hex']) for r in rows if r['message_type'] in self.selected and self.selected[r['message_type']].get())
            raw_path.write_bytes(raw_bytes)
            rtcm_path=raw_path.with_suffix('.rtcm')
            rtcm_bytes,rtcm_count=extract_rtcm(raw_bytes)
            rtcm_path.write_bytes(rtcm_bytes)
        except (OSError,csv.Error,ValueError) as exc:
            self.status.set(f'导出未全部完成，请检查 CSV 和 UBX 文件；缓冲仍保留：{exc}');return
        self.status.set(f'已保存 {count} 帧：{path}；完整原始流：{raw_path}；纯 RTCM：{rtcm_path}（{rtcm_count} 帧）；缓冲仍保留。')

    def toggle(self):
        self.status.set('已开始缓冲所选类型数据。' if self.enabled.get() else '已暂停接收缓冲；已有数据可以保存。')

    def clear(self):
        self.rows.clear();self.counts={'NAV-PVT':0,'NAV-SAT':0};self.raw_buffer.clear()
        self.status.set('缓冲已清空。')

    def receive(self,raw,data):
        name=data['message']
        if not self.enabled.get() or name not in self.selected or not self.selected[name].get():return
        self.counts[name]+=1
        received_at=getattr(raw,'received_at',time.time())
        received_monotonic=getattr(raw,'received_monotonic',time.monotonic())
        row={**data,'message_type':name,'received_at':datetime.fromtimestamp(received_at).astimezone().isoformat(timespec='microseconds'),'host_rx_timestamp':received_at,'processing_delay_ms':max(0,(time.monotonic()-received_monotonic)*1000),'frame_index':self.counts[name],'raw_hex':raw.hex(' ').upper()}
        rows=[{**row,**signal} for signal in data.get('signals',[])] if name=='NAV-SAT' else [row]
        self.rows.extend(rows or [row])
        if time.monotonic()-getattr(self,'last_status_update',0)>.5:
            self.last_status_update=time.monotonic()
            self.status.set(f'已缓冲 PVT {self.counts["NAV-PVT"]} 帧 / SAT {self.counts["NAV-SAT"]} 帧；共 {len(self.rows)} 行，尚未自动写入文件。')

    def receive_raw(self,chunk):
        if self.enabled.get():self.raw_buffer.extend(chunk)

    def close(self):
        self.enabled.set(False)
