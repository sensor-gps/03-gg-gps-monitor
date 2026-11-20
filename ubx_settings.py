from datetime import datetime
from pathlib import Path
import queue
import time
import tkinter as tk
from tkinter import ttk,messagebox,filedialog
from tkinter.scrolledtext import ScrolledText
from ubx_trace import KEYS,valset,valget,values,explain

class UBXSettings(ttk.Frame):
    def __init__(self,parent,app):
        super().__init__(parent,padding=10);self.pack(fill='both',expand=True);self.app=app
        self.index=0;self.pending=None;self.serial=0;self.cache={};self.capture=[];self.quiet_until=0
        self.inputs=[tk.StringVar(value=v) for v in ('100','1','10')]
        self.result=tk.StringVar(value='尚未读取')
        ttk.Label(self,text='飞控配置方式：CFG-VALSET / CFG-VALGET，UART1，RAM 层。来源：gps_configuration_python_handoff.md 第 3、4、6 节。',wraplength=1150).pack(anchor='w',pady=6)
        panes=ttk.Panedwindow(self,orient='horizontal');panes.pack(fill='both',expand=True)
        left=ttk.Frame(panes);right=ttk.Frame(panes);panes.add(left,weight=1);panes.add(right,weight=3)
        for i,title in enumerate(('RATE_MEAS 测量周期','NAV-PVT UART1 输出倍率','NAV-SAT UART1 输出倍率')):
            ttk.Button(left,text=title,command=lambda n=i:self.select(n)).pack(fill='x',pady=5)
        self.details=ttk.Frame(right,padding=8);self.details.pack(fill='x')
        row=ttk.Frame(right);row.pack(fill='x')
        ttk.Label(row,text='本次电脑发送 TX / GPS 返回 RX 完整帧及协议字段说明').pack(side='left')
        ttk.Button(row,text='导出全部记录',command=self.export).pack(side='right')
        self.trace=ScrolledText(right,wrap='word',font=('Consolas',10),height=15);self.trace.pack(fill='both',expand=True)
        self.select(0)

    def key(self):return (0x30210001,0x20910007,0x20910016)[self.index]

    def select(self,index):
        self.index=index
        for child in self.details.winfo_children():child.destroy()
        key=self.key();ttk.Label(self.details,text=KEYS[key][0]+f' · key 0x{key:08X}',font=('Microsoft YaHei UI',12,'bold')).pack(anchor='w')
        text='测量周期 / ms：25–65535。只修改 RATE_MEAS，不额外改变 RATE_NAV。' if index==0 else 'UART1 输出倍率：0 关闭；1 每个导航历元；10 每 10 个历元；范围 0–255。'
        ttk.Label(self.details,text=text,wraplength=850).pack(anchor='w',pady=5)
        ttk.Entry(self.details,textvariable=self.inputs[index],width=20).pack(anchor='w')
        ttk.Label(self.details,text='Hz = 1000 ÷ RATE_MEAS(ms) ÷ RATE_NAV ÷ 输出倍率。\n例：100 ms、RATE_NAV=1 时，PVT 倍率 1 → 10 Hz；SAT 倍率 10 → 1 Hz。\n与飞控一致：写入后等待匹配 ACK，1000 ms 超时；ACK 即配置成功，不自动回读。\n“读取当前设置”是独立查询，只以实际 key/value 响应为准。',wraplength=850).pack(anchor='w',pady=6)
        row=ttk.Frame(self.details);row.pack(anchor='w')
        ttk.Button(row,text='读取当前设置',command=self.poll).pack(side='left')
        ttk.Button(row,text='下发设置（等待 ACK）',command=self.apply).pack(side='left',padx=10)
        ttk.Label(self.details,textvariable=self.result,wraplength=850,foreground='#075985').pack(anchor='w',pady=5)
        self.result.set(self.cache.get(key,'尚未读取此配置'))

    def begin(self,value=None):
        worker=self.app.worker
        if not self.app.connected or not worker or worker.stop_event.is_set():messagebox.showinfo('串口未连接','请先连接真实串口');return
        if self.pending or worker.flight_owner or not worker.commands.empty() or time.monotonic()<self.quiet_until:messagebox.showinfo('串口忙','请等待当前请求结束；请求结束后等待两秒再试。');return
        systems=self.app.system_commands
        if any(p.pending for p in systems.panels) or systems.bk_panel.pending:messagebox.showinfo('等待应答','请等待系统配置请求结束');return
        self.worker=worker;worker.flight_owner=True;self.capture=[];self.trace.delete('1.0','end')
        self.pending=dict(key=self.key(),value=value,phase='ack' if value is not None else 'read',sent=False,observed={},write_ack=False,read_ack=False)
        self.result.set('等待发送和设备应答…');self.submit(valset(self.key(),value,2) if value is not None else self.read_frame())

    def read_frame(self):return valget(list(dict.fromkeys([self.pending['key'],0x30210001,0x30210002])),1)

    def submit(self,raw):
        self.serial-=1;self.token=self.serial;self.raw=raw;self.deadline=time.monotonic()+3;self.pending['sent']=False
        try:self.worker.commands.put_nowait(dict(token=self.token,payload=raw))
        except queue.Full:self.end('发送队列已满');return
        token=self.token;self.after(50,lambda:self.check(token))

    def record(self,direction,raw):
        text=f'[{datetime.now():%H:%M:%S.%f}]\n'+explain(raw,direction)
        self.capture.append(text);self.trace.insert('end',text);self.trace.see('end')
        if int(self.trace.index('end-1c').split('.')[0])>3500:self.trace.delete('1.0','501.0')

    def event(self,kind,value):
        if not self.pending:return
        if kind=='flight_error' and value[0]==self.token:self.end('发送失败：'+value[1])
        elif kind=='flight_tx' and value==self.token:
            self.record('TX',self.raw);self.pending['sent']=True;self.deadline=time.monotonic()+(1 if self.pending['phase']=='ack' else 2)

    def check(self,token):
        if not self.pending or token!=self.token:return
        if not self.app.connected or self.worker.stop_event.is_set():self.end('串口断开');return
        if time.monotonic()>self.deadline:
            p=self.pending
            if not p['sent']:text='发送完成通知超时，未确认串口写入。'
            elif p['phase']=='ack':text='配置写入 ACK 超时：未收到匹配的 CFG-VALSET ACK，写入结果未确认。'
            else:
                prefix='配置写入已收到 ACK；' if p.get('write_ack') else ''
                query='查询已收到 ACK，但没有返回配置值' if p.get('read_ack') else '未收到目标配置值'
                text=prefix+'配置回读超时：'+query+'。实际设置值尚未验证。'
            self.end(text);return
        self.after(50,lambda:self.check(token))

    def poll(self):self.begin()

    def apply(self):
        try:
            value=int(self.inputs[self.index].get())
            if not (25<=value<=65535 if self.index==0 else 0<=value<=255):raise ValueError()
        except ValueError:messagebox.showerror('参数错误','请输入范围内整数');return
        self.begin(value)

    def receive(self,raw):
        p=self.pending
        if not p:return
        self.record('RX',raw)
        if not p['sent']:return
        cls,mid=raw[2:4];body=raw[6:-2]
        if cls==5 and len(body)==2 and body==bytes([6,0x8a if p['phase']=='ack' else 0x8b]):
            if mid==0:
                self.end(('配置写入已收到 ACK；回读查询被拒绝 NAK，实际设置值未验证。' if p.get('write_ack') else '查询被拒绝 NAK。' if p['phase']=='read' else '配置写入被拒绝 NAK。')+'请检查固件支持情况。');return
            if mid==1 and p['phase']=='ack':
                p['write_ack']=True
                key=p['key'];value=p['value']
                self.end(f'配置成功：收到匹配的 CFG-VALSET ACK（06 8A）；{KEYS[key][0]} 下发值={value}。按飞控逻辑判定成功；未额外查询，不代表实测速率或定位成功。')
            elif mid==1:
                p['read_ack']=True
                self.result.set(('配置写入已收到 ACK；' if p.get('write_ack') else '')+'查询已收到 ACK，等待包含 key/value 的实际配置响应…')
        elif (cls,mid)==(6,0x8b) and p['phase']=='read':
            if len(body)<4 or body[1] not in (0,1):return
            try:p['observed'].update(values(body))
            except ValueError as exc:self.end('配置解析失败：'+str(exc));return
            if p['key'] not in p['observed']:return
            found=p['observed'];v=found[p['key']];text=f'设备 RAM 回读：{KEYS[p["key"]][0]} = {v}'
            if p['value'] is not None:text+='；'+('与设置值一致' if v==p['value'] else f'与设置值 {p["value"]} 不一致')
            if p['key']!=0x30210001:
                period=found.get(0x30210001);nav=found.get(0x30210002)
                text+='；输出关闭' if v==0 else f'；理论频率 {1000/period/nav/v:.3f} Hz' if period and nav else '；未读取到完整周期参数，暂不计算 Hz'
            self.cache[p['key']]=text;self.end(text)

    def end(self,text):
        if self.pending:self.cache[self.pending['key']]=text
        self.result.set(text);self.capture.append('结果：'+text+'\n');self.trace.insert('end','结果：'+text+'\n')
        if self.pending:self.worker.flight_owner=False
        self.pending=None;self.quiet_until=time.monotonic()+2

    def export(self):
        path=filedialog.asksaveasfilename(defaultextension='.txt',filetypes=[('完整协议记录','*.txt')])
        if path:Path(path).write_text(''.join(self.capture),encoding='utf-8')
