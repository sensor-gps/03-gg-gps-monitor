import json
import math
from pathlib import Path
import queue
import re
import struct
import time
import tkinter as tk
from tkinter import ttk,messagebox
from tkinter.scrolledtext import ScrolledText
from bk import frame,decode

ITEMS=[
 ('3.1 BK 协议主要特点',None,[]),('3.2 BK 协议帧结构',None,[]),('3.3 ACK 确认信息',None,[]),
 ('3.4.1 休眠命令',(0,3),[('工作时长 / s（0 事件唤醒）','0'),('计时器周期数（32768 = 1 秒）','0'),('保存到 Flash（0/1）','0')]),
 ('3.4.2 接收机停止',(2,1),[]),('3.4.3 接收机启动',(2,0),[]),
 ('3.4.4 接收机重启',(2,5),[('WaitTime / 秒（1–30）','1'),('ClearFlag（0 热启动 / 1 冷启动）','0')]),
 ('3.4.5 获取接收机版本',(2,7),[]),
 ('3.4.6 设置接收机时间',(0x18,3),[('GPS Week',''),('Msow / 周内毫秒',''),('Leap / 闰秒绝对值','18')]),
 ('3.4.7 设置接收机位置',(0x44,0),[('Latitude / 纬度 °',''),('Longitude / 经度 °','')]),
 ('3.4.8 接收机请求辅助数据',None,[]),
 ('3.4.9 保存接收机配置',(0x26,4),[]),
 ('3.5.1 NAV 消息',None,[]),('3.5.2 传感器原始数据输出',None,[]),
 ('3.6 GenCmdHex 工具介绍',None,[])]


def payload(index,values):
    if index==3:
        work,timer,save=map(int,values)
        if not 0<=work<=65535 or not 0<=timer<=0xffffffff or save not in (0,1):raise ValueError('工作时长 0–65535，计时器 uint32，保存标志 0/1')
        if work==0 and timer:raise ValueError('计时器唤醒需要非零工作时长')
        return struct.pack('>II',work|(save<<31),timer)
    if index==6:
        wait,clear=map(int,values)
        if not 1<=wait<=30 or clear not in (0,1):raise ValueError('等待时间 1–30，ClearFlag 0/1')
        return struct.pack('>II',wait,clear)
    if index==8:
        week,ms,leap=map(int,values)
        if not 0<=week<=0xffffffff or not 0<=ms<604800000 or not 0<=leap<=255:raise ValueError('GPS 周 uint32，周内毫秒 0–604799999，闰秒 0–255')
        return struct.pack('<III',week,ms,leap)
    if index==9:
        lat,lon=map(float,values)
        if not math.isfinite(lat) or not math.isfinite(lon) or not -90<=lat<=90 or not -180<=lon<=180:raise ValueError('纬度 -90–90，经度 -180–180')
        return struct.pack('<dd',lat,lon)
    return b''


class BKSettings(ttk.Frame):
    def __init__(self,parent,app):
        super().__init__(parent,padding=8);self.pack(fill='both',expand=True);self.app=app;self.sequence=0;self.pending=None;self.cache={}
        doc=Path(__file__).resolve().parent.parent/'PDF文档与Markdown'/'BK166X 系列接口说明书_V1.9.50.md'
        text=doc.read_text(encoding='utf-8') if doc.is_file() else ''
        self.sections={}
        matches=list(re.finditer(r'^#{4,5} \*\*(3\.\d+(?:\.\d+)?)[^\n]*\n',text,re.M))
        for i,m in enumerate(matches):
            block=text[m.end():matches[i+1].start() if i+1<len(matches) else text.index('## **4.',m.end())]
            block=re.sub(r'^!\[.*\n|^## PDF.*\n|^©.*\n|^UG01.*\n','',block,flags=re.M)
            self.sections[m[1]]=block.replace('<br>','\n').replace('**','').strip()
        panes=ttk.Panedwindow(self,orient='horizontal');panes.pack(fill='both',expand=True)
        left=ttk.Frame(panes);self.right=ttk.Frame(panes,padding=10);panes.add(left,weight=1);panes.add(self.right,weight=3)
        # Native list keeps all chapter entries reachable at small window heights.
        chapters=tk.Listbox(left,font=('Microsoft YaHei UI',10),width=33,exportselection=False)
        scroll=ttk.Scrollbar(left,command=chapters.yview);chapters.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y');chapters.pack(fill='both',expand=True)
        for title,_,_ in ITEMS:chapters.insert('end',title)
        chapters.bind('<<ListboxSelect>>',lambda e:self.select(chapters.curselection()[0]) if chapters.curselection() else None)
        self.select(0)

    def select(self,index):
        self.index=index
        for child in self.right.winfo_children():child.destroy()
        title,command,fields=ITEMS[index]
        ttk.Label(self.right,text=title,font=('Microsoft YaHei UI',14,'bold')).pack(anchor='w')
        description=ScrolledText(self.right,height=12,wrap='word',font=('Microsoft YaHei UI',10));description.pack(fill='both',expand=True,pady=8)
        description.insert('end',self.sections.get(title.split()[0],''));description.configure(state='disabled')
        if index in (3,6):ttk.Label(self.right,text='字节序说明：此命令的 uint32 按手册十六进制示例使用大端；时间和位置注入按其条目使用小端。',wraplength=800).pack(anchor='w')
        if index==8:ttk.Label(self.right,text='填写 GPS 系统时间，不是 UTC；注入时间误差必须在 ±10 秒内。',wraplength=800).pack(anchor='w')
        self.fields=[]
        for label,default in fields:
            row=ttk.Frame(self.right);row.pack(fill='x',pady=3);ttk.Label(row,text=label,width=37).pack(side='left')
            var=tk.StringVar(value=default);ttk.Entry(row,textvariable=var).pack(side='left');self.fields.append(var)
        self.result=tk.StringVar(value=self.cache.get(index,'尚无该条目的设备返回'))
        if command:ttk.Button(self.right,text='发送 BK 命令',command=self.send).pack(anchor='w',pady=8)
        elif index in (10,12,13):ttk.Label(self.right,text='此条目为接收机输出消息。手册未提供本条目的输出开关或频率配置命令；收到消息后在此解析展示。',wraplength=800).pack(anchor='w',pady=8)
        ttk.Label(self.right,textvariable=self.result,wraplength=850,foreground='#075985').pack(anchor='w',pady=8)

    def send(self):
        if not self.app.connected or not self.app.worker:messagebox.showinfo('串口未连接','请先连接真实串口。');return
        if self.pending:messagebox.showinfo('等待应答','请等待上一条 BK 命令返回或超时。');return
        try:data=payload(self.index,[v.get().strip() for v in self.fields])
        except (ValueError,OverflowError,struct.error) as exc:messagebox.showerror('参数错误',str(exc));return
        if self.index in (3,4,6,11) and not messagebox.askyesno(ITEMS[self.index][0],'此操作会改变接收机工作状态，或保存 Flash。停止后只有启动命令可恢复。是否继续？'):return
        main,sub=ITEMS[self.index][1];raw=frame(main,sub,data,self.sequence)
        try:self.app.worker.send_binary(raw)
        except (queue.Full,ValueError) as exc:messagebox.showerror('发送失败',str(exc) or '发送队列已满');return
        self.sequence=(self.sequence+1)&15
        self.pending=(self.index,main+1,sub)
        self.result.set('已发送，等待 BK ACK；ACK 不代表已回读当前设置。\nTX '+raw.hex(' '))
        token=self.pending;self.after(6000,lambda:self.timeout(token))

    def timeout(self,token):
        if self.pending!=token:return
        index,_,_=token;self.cache[index]='BK ACK 超时，未确认执行结果。';self.pending=None
        if self.index==index:self.result.set(self.cache[index])

    def receive(self,raw):
        d=decode(raw);main,sub=raw[4:6];index=None
        if self.pending and (main,sub)==self.pending[1:]:index=self.pending[0];self.pending=None
        elif (main,sub) in ((0x41,0),(0x36,0),(0x1c,0)):index={(0x41,0):12,(0x36,0):13,(0x1c,0):10}[(main,sub)]
        if index is not None:
            self.cache[index]=json.dumps(d,ensure_ascii=False,indent=2)
            if self.index==index:self.result.set(self.cache[index])
        self.app.add_log('RX','BK '+json.dumps(d,ensure_ascii=False))
