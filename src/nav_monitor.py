"""Independent latest-frame views and rolling receive-rate analysis."""
import json
import struct
import time
from collections import deque
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText


class NavMonitor(ttk.Frame):
    def __init__(self,parent,name,expected):
        super().__init__(parent,padding=8)
        self.name=name;self.expected=expected
        self.summary=ttk.Label(self,wraplength=1100);self.summary.pack(anchor='w',pady=6)
        ttk.Button(self,text='清空帧与统计',command=self.reset).pack(anchor='w')
        self.text=ScrolledText(self,wrap='word',font=('Consolas',10));self.text.pack(fill='both',expand=True)
        self.reset();self.refresh()

    def reset(self):
        self.count=0;self.times=deque();self.intervals=deque(maxlen=100)
        self.last=None;self.tow=None;self.tow_delta=None;self.duplicates=0
        self.pending=None
        self.text.delete('1.0','end')

    def receive(self,raw,decoded):
        now=time.monotonic();self.count+=1;self.times.append(now)
        if self.last is not None:self.intervals.append((now-self.last)*1000)
        self.last=now
        tow=struct.unpack_from('<I',raw,6)[0]
        if self.tow is not None:
            delta=(tow-self.tow)%604800000
            if delta==0:self.duplicates+=1
            self.tow_delta=delta if delta<=302400000 else None
        self.tow=tow
        self.pending=(raw,decoded,tow)

    def render_pending(self):
        if self.pending is None:return
        raw,decoded,tow=self.pending;self.pending=None
        payload=raw[6:-2]
        lines=[f'{self.name} 最新完整帧（{len(raw)} 字节）',raw.hex(' ').upper(),
               f'包头 B5 62 | CLASS={raw[2]:02X} ID={raw[3]:02X} | LEN={len(payload)}（小端）',
               f'CK_A/CK_B={raw[-2:].hex(" ").upper()}，接收流校验通过',
               f'iTOW={tow} ms（GPS 周内时间）',
               '载荷原始字节：'+payload.hex(' ').upper(),
               '解析结果（位置/高度/精度/速度等单位见字段名；SAT signals 为逐星记录）：',
               json.dumps(decoded,ensure_ascii=False,indent=2)]
        self.text.delete('1.0','end');self.text.insert('end','\n'.join(lines))

    def refresh(self):
        self.render_pending()
        now=time.monotonic()
        while self.times and now-self.times[0]>10:self.times.popleft()
        age=now-self.last if self.last is not None else None
        stale=age is None or age>max(2,3/self.expected)
        span=now-self.times[0] if self.times else 0
        rate=(len(self.times)-1)/span if len(self.times)>1 and span>0 and not stale else 0
        period=sum(self.intervals)/len(self.intervals) if self.intervals else None
        self.summary.configure(text=f'累计 {self.count} 帧 | 最近10秒接收频率 {rate:.2f} Hz | '+
            ('尚无数据' if age is None else f'距上帧 {age:.2f} s · '+('已停流/超时' if stale else '实时接收'))+
            (' | 平均主机间隔 %.1f ms'%period if period is not None else '')+
            (f' | 最新 iTOW 间隔 {self.tow_delta} ms' if self.tow_delta is not None else '')+
            f' | 重复历元 {self.duplicates}；目标仅作参考，不代表设备已配置')
        self.after(500,self.refresh)
