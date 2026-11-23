"""Nonblocking, single-reader H162 configuration workflow."""
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import json
import queue
import re
import struct
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from tkinter.scrolledtext import ScrolledText
from ubx import frame
from ubx_trace import explain, valset

SOURCE=Path(__file__).resolve().parent.parent/'01-drvf-init-流程'/'gps_configuration_python_handoff.md'
COMMAND_SOURCE=Path(__file__).resolve().parent/'config'/'flight_commands.json'
PERFORMANCE={0x40a40001:0x0b71b000,0x40a40003:0x0b71b000,0x40a40005:0x0b71b000,0x40a4000a:0x05b8d800}


def split_frames(data):
    result=[];offset=0
    while offset<len(data):
        if data[offset:offset+2]!=b'\xb5\x62' or len(data)-offset<8:raise ValueError('不是完整 UBX 文件或帧序列')
        n=int.from_bytes(data[offset+4:offset+6],'little');raw=data[offset:offset+n+8]
        if len(raw)!=n+8 or frame(raw[2],raw[3],raw[6:-2])!=raw:raise ValueError('UBX 长度或校验错误')
        result.append(raw);offset+=n+8
    return result


def commands_from_document():
    # Runtime commands are bundled, not scraped from an optional handoff document.
    pairs=json.loads(COMMAND_SOURCE.read_text(encoding='utf-8'))
    result={name:split_frames(bytes.fromhex(value)) for name,value in pairs.items()}
    required=['baudrate_config','nmea_off','poll_performance_status','gnss_performance_config','pvt_on','cold_start','rate_100ms','nav5','mga_ack','sat_1hz']
    if any(key not in result for key in required):raise ValueError('交接文档缺少所需命令帧')
    return result


def valget(payload):
    if len(payload)<4:raise ValueError('VALGET 响应头不足')
    result={};i=4
    sizes={1:1,2:1,3:2,4:4,5:8}
    while i<len(payload):
        if i+4>len(payload):raise ValueError('VALGET key 不完整')
        key=int.from_bytes(payload[i:i+4],'little');i+=4
        size=sizes.get((key>>28)&7)
        if size is None or i+size>len(payload):raise ValueError('VALGET 值不完整')
        result[key]=int.from_bytes(payload[i:i+size],'little');i+=size
    return result


def assistance(online,offline,now=None):
    """Select valid latest candidates, retaining leap seconds from chosen file."""
    now=now or datetime.now(timezone.utc);candidates={};notes=[]
    for name,directory in [('online',online),('offline',offline)]:
        paths=list(Path(directory).glob('*.ubx')) if directory else []
        if not paths:notes.append(name+'：无 .ubx 文件');continue
        path=max(paths,key=lambda p:p.stat().st_mtime)
        try:
            if path.stat().st_size>16*1024*1024:raise ValueError('辅助文件超过 16 MB')
            frames=split_frames(path.read_bytes())
            if not frames or frames[0][2:4]!=b'\x13\x40':raise ValueError('首帧不是 MGA-INI')
            p=frames[0][6:-2]
            if len(p)!=24 or p[0]!=0x10:raise ValueError('首帧不是标准 24 字节 TIME_UTC')
            stamp=datetime(int.from_bytes(p[4:6],'little'),*p[6:11],tzinfo=timezone.utc)
            age=(now-stamp).total_seconds()
            if age<0:raise RuntimeError('辅助文件时间晚于系统 UTC，请校准时钟')
            if any(raw[2]!=0x13 for raw in frames[1:]):raise ValueError('辅助文件包含非 MGA 消息，拒绝注入配置命令')
            candidates[name]=(age,path,frames,struct.unpack('b',p[3:4])[0])
        except (ValueError,OSError) as exc:notes.append(f'{name}：{exc}')
    selected=next((candidates[n] for n,limit in [('online',3600),('offline',86400)] if n in candidates and candidates[n][0]<=limit),None)
    if selected is None:return [],'; '.join(notes+['没有有效且未过期的辅助文件，跳过'])
    age,path,frames,leap=selected
    payload=struct.pack('<BBBbHBBBBBBiHHI',0x10,0,0,leap,now.year,now.month,now.day,now.hour,now.minute,now.second,0,0,1,0,0)
    # Wait for the current-time response too, so it cannot be attributed to file data.
    return [frame(0x13,0x40,payload)]+frames[1:],f'选择 {path.name}，年龄 {age:.0f} 秒，leapSecs={leap}'


@dataclass
class Action:
    label:str
    raw:bytes=b''
    response:str='ack'
    delay:float=0
    baud:int=0
    reopen:bool=False
    optional:bool=False

def bbr_frame(raw):
    """Convert a CFG-VALSET frame to the BBR layer while preserving checksum."""
    if len(raw) >= 10 and raw[2:4] == b'\x06\x8a':
        payload = bytearray(raw[6:-2]); payload[1] = 0x02
        return frame(6, 0x8a, bytes(payload))
    return raw

def layered_actions(label, raw, **kwargs):
    """For every UBX setting, write BBR first and RAM second."""
    if len(raw) >= 10 and raw[2:4] == b'\x06\x8a':
        response=kwargs.pop('response','ack')
        return [Action(label + '（BBR）', bbr_frame(raw), response=response, **kwargs),
                Action(label + '（RAM）', raw, response='ack', **kwargs)]
    return [Action(label, raw, **kwargs)]


class FlightConfig(ttk.Frame):
    def __init__(self,parent,app,other_parent=None):
        super().__init__(parent,padding=12);self.pack(fill='both',expand=True);self.app=app
        self.frames=commands_from_document();self.active=False;self.current=None;self.report=[];self.serial=0;self.quiet_until=0;self.generation=0
        # A few actions (for example local AGNSS preparation) are handled
        # without sending a serial job.  Incoming lines can still arrive
        # while those actions are current, so keep the transmission state
        # defined for the whole lifetime of the workflow.
        self.sent=False
        self.cold=tk.BooleanVar(value=False);self.skip_performance=tk.BooleanVar(value=False);self.skip_agnss=tk.BooleanVar(value=True)
        self.online=tk.StringVar();self.offline=tk.StringVar();self.status=tk.StringVar(value='未执行；使用当前串口。完整流程会从 38400 切换到 115200。')
        extra=other_parent if other_parent is not None else self
        ttk.Label(extra,textvariable=self.status,wraplength=1100).pack(anchor='w',pady=4)
        for label,var in [('online 文件夹',self.online),('offline 文件夹',self.offline)]:
            row=ttk.Frame(extra);row.pack(fill='x',pady=3);ttk.Label(row,text=label,width=17).pack(side='left')
            ttk.Entry(row,textvariable=var).pack(side='left',fill='x',expand=True)
            ttk.Button(row,text='选择',command=lambda v=var:self.choose(v)).pack(side='left',padx=6)
        controls=ttk.Frame(self);controls.pack(fill='x',pady=8)
        ttk.Button(controls,text='一键按顺序执行',command=lambda:self.start()).pack(side='left')
        ttk.Button(controls,text='停止后续步骤',command=self.stop).pack(side='left',padx=8)
        ttk.Button(controls,text='导出执行报告 JSON',command=self.export).pack(side='left')
        ttk.Button(controls,text='一键清空窗口',command=self.clear_window).pack(side='left',padx=8)
        from nav_csv import NavCSVControls
        self.app.nav_csv=NavCSVControls(self)
        ttk.Label(self,text='下方勾选要执行的步骤；按列表顺序下发。单独点击“执行”不受勾选影响。',wraplength=1100).pack(anchor='w')
        ttk.Label(self,textvariable=self.status,wraplength=1150).pack(anchor='w',pady=4)
        panes=ttk.Panedwindow(self,orient='horizontal');panes.pack(fill='both',expand=True)
        step_container=ttk.Frame(panes);panes.add(step_container,weight=1)
        canvas=tk.Canvas(step_container,highlightthickness=0,width=330)
        scroll=ttk.Scrollbar(step_container,orient='vertical',command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set);scroll.pack(side='right',fill='y');canvas.pack(fill='both',expand=True)
        steps=ttk.Frame(canvas);window=canvas.create_window((0,0),window=steps,anchor='nw')
        steps.bind('<Configure>',lambda e:canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>',lambda e:canvas.itemconfigure(window,width=e.width))
        self.log=ScrolledText(panes,wrap='word',font=('Consolas',10));panes.add(self.log,weight=3)
        self.labels=['准备主机串口 38400','GPS UART1 → 115200','重新打开主机串口','主机串口 → 115200','关闭 UART1 NMEA','查询 / 配置高性能','PVT 输出倍率 1','可选冷启动','测量周期 100 ms','NAV5 飞行模型','开启 MGA ACK','SAT 输出倍率 10','本地 AGNSS 注入','读取导航周期与版本','全部配置双写 BBK + RAM（推荐）']
        # The final step makes the storage contract explicit: every selected
        # setting is written to receiver RAM, then the BBK save command commits
        # the same configuration to non-volatile storage.
        # Keep the original twelve-step default selection shown in the UBX
        # settings page. Each CFG-VALSET step is converted to BBR at dispatch.
        self.default_order=list(range(12))
        self.selected={i:tk.BooleanVar(value=i!=7) for i in self.default_order}
        self.step_results={}
        for number,i in enumerate(self.default_order,1):
            row=ttk.Frame(steps);row.pack(fill='x',pady=3)
            label={21:'PVT / SAT 输出配置',22:'3.4.9 保存接收机配置到 Flash（26 04）',23:'2.4.7 RTCM：MSM7 / 10 Hz / 星历开',24:'模块与电脑 → 921600，并重设确认'}.get(i,self.labels[i] if i<len(self.labels) else '')
            ttk.Checkbutton(row,text=f'{number}. {label}',variable=self.selected[i]).pack(side='left',fill='x',expand=True)
            ttk.Button(row,text='执行',width=5,command=lambda n=i:self.start(n)).pack(side='right')
            result=tk.StringVar(value='未执行');self.step_results[i]=result
            ttk.Label(steps,textvariable=result,wraplength=320).pack(anchor='w')
        other_panes=ttk.Panedwindow(extra,orient='horizontal');other_panes.pack(fill='both',expand=True)
        other_buttons=ttk.Frame(other_panes);other_panes.add(other_buttons,weight=1)
        self.other_log=ScrolledText(other_panes,wrap='word',font=('Consolas',10));other_panes.add(self.other_log,weight=3)
        ttk.Button(other_buttons,text='一键清空查询窗口',command=lambda:self.other_log.delete('1.0','end')).pack(fill='x',pady=4)
        for i,label in [(17,'16.5 唤醒字节'),(18,'16.5 UNIQID 查询'),(19,'16.5 MON-VER 查询'),(12,'16.6 本地 AGNSS 注入'),(20,'16.7 观察 10 秒 PVT / SAT')]:
            ttk.Button(other_buttons,text=label,command=lambda n=i:self.start(n)).pack(fill='x',pady=3)
        ttk.Label(steps,text='单步使用当前连接状态；单独切换波特率后，需继续执行主机串口切换。\n超时后停止核心流程，不盲目重试同类 ACK。',wraplength=320).pack(anchor='w',pady=8)

    def choose(self,var):
        directory=filedialog.askdirectory()
        if directory:var.set(directory)

    def clear_window(self):
        self.log.delete('1.0','end')
        if not self.active:
            self.report=[];self.status.set('窗口和执行报告已清空；未修改 GPS 配置。')
            for result in self.step_results.values():result.set('未执行')
        else:self.status.set('显示已清空；当前步骤继续执行，报告仍保留。')

    def note(self,text):
        log=self.other_log if getattr(self,'other_mode',False) else self.log
        line=f'{datetime.now():%H:%M:%S} {text}\n';log.insert('end',line);log.see('end')
        target=getattr(self.app,'serial_flight_log',None)
        if target is not None and (self.current is not None or self.active):
            target.insert('end',line);target.see('end')
        if int(log.index('end-1c').split('.')[0])>2500:log.delete('1.0','501.0')

    def actions(self,index):
        # Interface manual 2.4.7 / 5.8: rate 0 disables RTCM for every MSM type.
        if index==25:return [Action('关闭 RTCM 输出（0,0,0）',b'$POLCFGRTCM,0,0,0\r\n',response='ascii_ack')]
        if index==23:return [Action('RTCM 配置 0,10,1',b'$POLCFGRTCM,0,10,1\r\n',response='ascii_ack')]
        if index==24:
            raw=b'$POLCFGPRT,921600,0\r\n'
            return [Action('请求模块端口 → 921600',raw,response='none',delay=.1),Action('电脑串口 → 921600',response='none',baud=921600,delay=.1),Action('921600 下重设端口并确认',raw,response='ascii_ack')]
        if index==22:return [Action('3.4.9 保存接收机配置到 Flash',bytes.fromhex('42 4B CC 17 26 04 00 00'),response='bk_ack')]
        if index==26:
            bbr=[(0x30210001,100),(0x20910007,1),(0x20910016,10)]
            actions=[Action(f'BBR write 0x{k:08X} = {v}',valset(k,v,2),response='ack') for k,v in bbr]
            actions += [Action('BBK 写入 PVT + SAT 输出配置',bytes.fromhex('42 4B 14 1C 26 02 00 0C 55 55 00 01 00 00 00 0F 00 00 01 01'),response='bk_ack'),
                        Action('BBK 保存全部配置到 Flash',bytes.fromhex('42 4B CC 17 26 04 00 00'),response='bk_ack')]
            actions += [Action(f'BBR readback 0x{k:08X} = {v}',frame(6,0x8b,b'\0\1\0\0'+struct.pack('<I',k)),response=f'bbrkey:{k}:{v}',optional=False) for k,v in bbr]
            return actions
        if index==21:
            return [Action('BK Output POLARIS Message：PVT + SAT（bitmask 0x101）',bytes.fromhex('42 4B 14 1C 26 02 00 0C 55 55 00 01 00 00 00 0F 00 00 01 01'),response='bk_ack')]
        def cmd(key,**kwargs):return layered_actions(key,self.frames[key][0],**kwargs)
        if index==14:
            return [Action(f'RAM 回读 0x{k:08X}，目标={v}',frame(6,0x8b,b'\0\0\0\0'+struct.pack('<I',k)),response=f'key:{k}:{v}',optional=True) for k,v in [(0x40520001,115200),(0x10740002,0),(0x20910007,1),(0x30210001,100),(0x10110025,1),(0x20910016,10)]]
        extras={15:Action('NAV5 参数查询',frame(6,0x24),response='nav5read',optional=True),16:Action('进入 backup',bytes.fromhex('B5 62 02 41 10 00 00 00 00 00 00 00 00 00 03 00 00 00 04 00 00 00 5A 43'),response='none'),17:Action('唤醒字节',bytes.fromhex('A5 5A 11 10 11 00 01 02 03 04 05 06 07 08 09 10 0A 0B'),response='none',delay=.1),18:Action('UNIQID 查询',frame(0x27,3),response='uniqid',optional=True),19:Action('MON-VER 查询',frame(10,4),response='version',optional=True),20:Action('观察 PVT/SAT 10 秒',response='observe',optional=True)}
        if index in extras:return [extras[index]]
        return {0:[Action('主机串口 38400',response='none',baud=38400,delay=.5)],
                # Changing the UART baud takes effect immediately after the
                # BBR ACK. Do not send a RAM copy at the old host speed: the
                # device has already moved to 115200 and that frame would
                # time out. The following steps reopen and switch the host.
                1:[Action('配置模块 UART1 → 115200（BBR）',bbr_frame(valset(0x40520001,115200)),response='ack',delay=.3)],
                2:[Action('重开串口',response='none',reopen=True,delay=.05)],
                3:[Action('主机串口 115200',response='none',baud=115200,delay=.05)],
                4:cmd('nmea_off'),5:[] if self.skip_performance.get() else cmd('poll_performance_status',response='performance',optional=True),
                6:cmd('pvt_on'),7:cmd('cold_start',response='none',delay=.1) if self.cold.get() else [],
                8:cmd('rate_100ms'),9:cmd('nav5'),10:cmd('mga_ack',response='fixed_wait'),11:cmd('sat_1hz'),
                12:[Action('选择本地辅助数据',response='prepare',optional=True)] if not self.skip_agnss.get() else [],
                13:[Action('读取 RATE_NAV（仅查询，不额外配置）',frame(6,0x8b,b'\x00\x00\x00\x00'+struct.pack('<I',0x30210002)),response='navrate',optional=True),Action('查询 MON-VER',frame(10,4),response='version',optional=True)]}[index]

    def start(self,index=None):
        worker=self.app.worker
        def blocked(message, title='无法开始配置'):
            self.status.set(message)
            self.note('未开始：' + message)
            messagebox.showinfo(title, message)
        if self.active:
            blocked('已有配置流程正在执行。')
            return
        if time.monotonic()<self.quiet_until:
            blocked('上次请求刚结束，请等待两秒后再执行。','等待设备应答清理')
            return
        if not self.app.connected or not worker or worker.stop_event.is_set():
            blocked('串口未连接：请先在“1 串口设置”页打开 COM14（或实际设备串口）。','串口未连接')
            return
        if worker.flight_owner or not worker.commands.empty():
            blocked('串口忙：请等待当前发送或配置流程完成。','串口忙')
            return
        systems=self.app.system_commands
        if any(p.pending for p in systems.panels) or systems.bk_panel.pending:
            blocked('其他配置命令仍在等待应答，请先等待完成。','等待应答')
            return
        self.generation+=1
        self.other_mode=index is not None and index>=12 and index not in (21,22,23,24,25)
        self.active=True;worker.flight_owner=True;self.worker=worker;self.report=[];self.performance={};self.started=time.monotonic();self.queue=[];self.single_step=index is not None
        for i in ([n for n in self.default_order if self.selected[n].get()] if index is None else [index]):
            actions=self.actions(i)
            # Clicking a single optional step is an explicit request to execute it.
            if i==7:actions=[Action('cold_start',bbr_frame(self.frames['cold_start'][0]),response='none',delay=.1)]
            if index==12:actions=[Action('选择本地辅助数据',response='prepare',optional=True)]
            if index==5:actions=[Action('poll_performance_status',self.frames['poll_performance_status'][0],response='performance',optional=True)]
            if not actions:self.record(self.labels[i],'skipped','按选项跳过')
            for action in actions:action.step_index=i
            self.queue.extend(actions)
        for extra_index in getattr(self,'queue_extra_indices',[]):
            self.queue.extend(self.actions(extra_index))
        self.queue_extra_indices=[]
        self.note('开始完整流程' if index is None else '开始单步：'+(self.labels[index] if index<len(self.labels) else self.queue[0].label));self.advance()

    def record(self,label,state,detail):
        self.report.append(dict(step=label,state=state,detail=detail,time=datetime.now(timezone.utc).isoformat()))
        display={'ack':'成功（匹配 ACK）','readback':'成功（实际响应）','accepted':'成功（MGA 确认）','sent':'已写出（不验证 GPS 状态）','timeout':'失败（超时）','error':'失败（错误）','rejected':'失败（否定应答）','mismatch':'失败（回读不一致）','observed':'输出统计完成','skipped':'跳过','prepared':'辅助数据就绪','unknown':'未确认','stopped':'已停止','not_run':'未执行'}.get(state,state)
        self.status.set(f'{label}：{display} · {detail}');self.note(f'{label}: {display} — {detail}')

    def later(self,milliseconds,callback):
        generation=self.generation
        self.after(milliseconds,lambda:callback() if generation==self.generation else None)

    def advance(self):
        if not self.active:return
        if not self.app.connected or self.app.worker is not self.worker or self.worker.stop_event.is_set():self.stop('串口已断开');return
        if not self.queue:
            self.active=False;self.worker.flight_owner=False
            failures=sum(r['state'] in ('timeout','error','rejected','mismatch','unknown') for r in self.report)
            self.status.set(f'执行结束：{failures} 项失败或未确认。'+(f"最后结果：{self.report[-1]['detail']}" if self.report else '无执行项')+'；详见逐步记录。');return
        self.current=self.queue.pop(0);a=self.current
        if getattr(a,'step_index',None) in self.step_results:self.step_results[a.step_index].set('执行中：'+a.label)
        self.note('确认规则：'+self.confirmation(a))
        if a.delay:self.note(f'本步骤完成后等待 {a.delay*1000:g} ms 再执行下一步。')
        if a.response=='observe':
            self.serial+=1;self.token=self.serial
            self.samples={7:[],0x35:[]};self.later(10000,self.finish_observation);return
        if a.response=='prepare':
            try:frames,detail=assistance(self.online.get(),self.offline.get())
            except (OSError,ValueError,RuntimeError) as exc:frames=[];detail=str(exc)
            self.record(a.label,'prepared' if frames else 'skipped',detail)
            self.queue[:0]=[Action(f'AGNSS 帧 {i+1}/{len(frames)}',raw,response='mga',optional=True) for i,raw in enumerate(frames)]
            self.later(1,self.advance);return
        self.serial+=1;self.token=self.serial;self.sent=False;self.query_ack=False;self.deadline=time.monotonic()+3
        job={'token':self.token,'payload':a.raw,'reopen':a.reopen}
        if a.baud:job['baud']=a.baud
        try:self.worker.commands.put_nowait(job)
        except queue.Full:self.stop('发送队列已满');return
        self.note('TX 请求 '+a.label+(' '+a.raw.hex(' ') if a.raw else ''))
        if a.raw.startswith(b'\xb5\x62'):self.note(explain(a.raw,'TX'))
        token=self.token
        self.later(25,lambda:self.check(token))

    def event(self,kind,value):
        if not self.active:return
        if kind=='flight_error':
            token,error=value
            if token==self.token:self.finish('error',error)
        elif kind=='flight_tx' and value==self.token:
            self.sent=True;a=self.current
            self.deadline=time.monotonic()+(.2 if a.response=='mga' else .3 if a.response in ('uniqid','version') else 1)
            if a.baud:
                self.app.baud.set(str(a.baud));self.app.connection.set(f'{self.worker.port} / {a.baud} / 8N1')
            if a.response=='none':self.finish('sent','已完成写入/串口操作；此步骤不等待 ACK')
            elif a.response=='fixed_wait':
                self.deadline=time.monotonic()+1.5
                token=self.token
                self.later(1000,lambda:self.finish('sent','已按飞控固定等待 1000 ms；飞控不以 ACK 判定本步骤成功') if self.active and self.current is a and self.token==token else None)

    def confirmation(self,a):
        if a.response=='ascii_ack':return '明文协议：1000 ms 内等待 $OK；$FAIL 或超时失败。通用应答不带命令编号，不使用 BK/UBX ACK。'+('RTCM 输出频率为 0：关闭 RTCM 输出，忽略 MSM 类型和星历开关；持久保存需另行执行保存到 Flash。' if a.raw==b'$POLCFGRTCM,0,0,0\r\n' else 'RTCM 10 Hz 要求当前解算频率不低于 10 Hz。' if a.raw.startswith(b'$POLCFGRTCM') else '电脑和模块需在同一波特率；不将本地切速当作模块确认。')
        if a.response=='bk_ack':return f'手册 3.3：1000 ms 内等待有效 BK ACK，MTYPE=0x{(a.raw[4]+1)&255:02X}（请求 MTYPE + 1）、STYPE=0x{a.raw[5]:02X}；载荷允许为空。确认正确接收，不等同于参数回读。'
        if a.response=='fixed_wait':return '与飞控一致：完整写出后固定等待 1000 ms；展示对应 ACK/NAK，但不以 ACK 判定或提前结束等待。'
        if a.response=='none':return '飞控不等待 GPS ACK；仅确认主机操作/完整写出，不宣称设备状态验证成功。'
        if a.response=='ack':return '1000 ms 内收到 ACK-ACK 且载荷匹配 '+a.raw[2:4].hex(' ')+'；NAK 或超时失败。'+({'pvt_on':' 飞控失败码 -5','nmea_off':' 飞控失败码 -4','rate_100ms':' 飞控失败码 -6','nav5':' 飞控失败码 -7','sat_1hz':' 原飞控内部等待 ACK，但上层忽略失败；本页明确报告。','mga_ack':' 原飞控仅固定等待、不检查 ACK；本页额外确认 ACK。'}.get(a.label,''))
        if a.response=='observe':return '业务输出验收，不是配置 ACK；统计 10 秒实收帧。'
        return '等待实际数据响应，普通 ACK 不代表查询成功；与原飞控存在差异时按第16章的协议确认方式报告。'

    def finish_observation(self):
        if not self.active or self.current is None:return
        detail='；'.join(f'{name}: {len(self.samples[mid])} 帧 / 10 秒，约 {len(self.samples[mid])/10:.2f} Hz' for mid,name in [(7,'PVT'),(0x35,'SAT')])
        self.finish('observed',detail+'；期望约 10 Hz / 1 Hz，不代表定位成功')

    def check(self,token):
        if not self.active or token!=self.token or self.current is None:return
        if not self.app.connected or self.worker.stop_event.is_set():self.stop('串口已断开');return
        if time.monotonic()>self.deadline:
            detail='发送超时' if not self.sent else '查询已收到 ACK，但实际数据响应超时' if self.query_ack else '等待匹配应答超时'
            self.finish('timeout',detail);return
        self.later(25,lambda:self.check(token))

    def finish(self,state,detail):
        a=self.current
        if a is None:return
        self.current=None;self.record(a.label,state,detail)
        if getattr(self,'single_step',False) and state not in ('skipped','observed'):
            if state in ('ack','readback','accepted','sent','prepared'):
                messagebox.showinfo('配置结果',f'{a.label}\n配置成功\n{detail}')
            elif state in ('rejected','timeout','error','mismatch','unknown'):
                messagebox.showerror('配置结果',f'{a.label}\n配置失败\n{detail}')
        if getattr(a,'step_index',None) in self.step_results:self.step_results[a.step_index].set(self.status.get())
        if state in ('timeout','error','rejected') and not a.optional:
            self.stop('核心步骤失败；停止后续配置，避免迟到 ACK 被下条命令误用');return
        # Same-target ACKs lack key identity; silence interval reduces stale response reuse.
        delay=max(a.delay,2 if state=='timeout' else .05)
        self.later(int(delay*1000),self.advance)

    def receive_ascii(self,line):
        if not self.active or self.current is None or not getattr(self,'sent',False) or self.current.response!='ascii_ack':return
        response=line.strip().split('*',1)[0]
        if response not in ('$OK','$FAIL'):return
        if '*' in line:
            from nmea import checksum
            if checksum(line.strip()[1:line.rfind('*')])!=line.rsplit('*',1)[1].strip().upper():return
        self.note('RX 明文确认：'+line+'\n完整字节：'+line.encode('ascii',errors='replace').hex(' ').upper()+'；$OK=接收成功，$FAIL=拒绝。')
        self.finish('ack' if response=='$OK' else 'rejected',self.current.label+'，明文应答：'+response+'；未进行配置回读')

    def receive_bk(self,raw):
        if not self.active or self.current is None or not getattr(self,'sent',False):return
        a=self.current
        if a.response!='bk_ack' or len(raw)<8 or raw[:2]!=b'BK':return
        import binascii
        length=((raw[6]&15)<<8)|raw[7]
        if len(raw)!=length+8 or binascii.crc_hqx(raw[4:],0)!=int.from_bytes(raw[2:4],'big'):return
        if raw[4]!=(a.raw[4]+1)&255 or raw[5]!=a.raw[5]:return
        self.note(f'RX BK 完整帧（{len(raw)} 字节）：{raw.hex(" ").upper()}\n'
                  f'偏移 0–1 | 42 4B | BK 包头\n偏移 2–3 | {raw[2:4].hex(" ")} | CRC16 校验通过\n'
                  f'偏移 4 | {raw[4]:02X} | ACK MTYPE = 请求 MTYPE + 1\n'
                  f'偏移 5 | {raw[5]:02X} | STYPE 与请求一致\n'
                  f'偏移 6–7 | {raw[6:8].hex(" ")} | 序号高4位={raw[6]>>4}，载荷长度={length}\n'
                  f'载荷 | {raw[8:].hex(" ") or "空"}')
        self.finish('ack',f'配置命令已获 BK ACK 确认：{raw[4]:02X} {raw[5]:02X}，CRC16 有效；表示模块正确接收，不代表参数已回读验证。')

    def receive(self,raw):
        if self.active and self.current is not None and self.current.response=='observe':
            if raw[2]==1 and raw[3] in self.samples:self.samples[raw[3]].append(time.monotonic())
            return
        if not self.active or self.current is None or not getattr(self,'sent',False):return
        a=self.current;c,m=raw[2:4];p=raw[6:-2]
        matched_ack=(c,m) in ((5,0),(5,1)) and len(p)==2 and a.raw and p==a.raw[2:4]
        expected={'performance':(6,0x8b),'navrate':(6,0x8b),'nav5read':(6,0x24),'uniqid':(0x27,3),'version':(10,4),'mga':(0x13,0x60)}.get(a.response)
        if (a.response.startswith('key:') or a.response.startswith('bbrkey:')):expected=(6,0x8b)
        if not matched_ack and (c,m)!=expected:return
        self.note(explain(raw,'RX'))
        if a.response=='fixed_wait':
            self.note('收到对应 '+('ACK-ACK' if m==1 else 'ACK-NAK')+'；保持飞控固定等待，不改变流程判定。');return
        if (c,m) in ((5,0),(5,1)) and len(p)==2 and a.raw and p==a.raw[2:4]:
            if m==0:self.finish('rejected','NAK '+raw.hex(' '))
            elif a.response=='ack':self.finish('ack','符合 ACK 确认条件：成功。匹配 ACK '+raw.hex(' '))
            else:
                self.query_ack=True
                self.note('查询收到匹配 ACK；继续等待实际数据响应 '+raw.hex(' '))
        elif (c,m)==(6,0x8b) and (a.response.startswith('key:') or a.response.startswith('bbrkey:')):
            try:found=valget(p)
            except ValueError as exc:self.finish('error',str(exc));return
            prefix,key,target=a.response.split(':');key=int(key);target=int(target)
            if key in found:self.finish('readback' if found[key]==target else 'mismatch',f'实际值={found[key]}，目标={target}；'+('一致' if found[key]==target else '不一致'))
        elif (c,m)==(6,0x24) and a.response=='nav5read' and len(p)==36:
            target=self.frames['nav5'][0][6:-2]
            fields={name:(p[offset:offset+size].hex(' '),target[offset:offset+size].hex(' ')) for name,offset,size in [('dynModel',2,1),('fixMode',3,1),('minElev',12,1),('pDop',14,2),('tDop',16,2),('pAcc',18,2),('tAcc',20,2),('dgnssTimeout',23,1),('cnoThreshNumSVs',24,1),('cnoThresh',25,1)]}
            self.finish('readback' if all(x==y for x,y in fields.values()) else 'mismatch',json.dumps(fields,ensure_ascii=False))
        elif (c,m)==(0x27,3) and a.response=='uniqid':self.finish('readback','UNIQID 原始载荷 '+p.hex(' '))
        elif (c,m)==(6,0x8b) and a.response in ('performance','navrate'):
            try:values=valget(p)
            except ValueError as exc:self.finish('error',str(exc));return
            if a.response=='navrate':
                if 0x30210002 in values:self.finish('readback',f'RATE_NAV={values[0x30210002]}；PVT/SAT 实际 Hz 仍需观察验证')
            else:
                self.performance.update(values)
                if not all(k in self.performance for k in PERFORMANCE):return
                if not all(self.performance[k]==v for k,v in PERFORMANCE.items()):
                    self.queue[:0]=[Action(f'高性能私有配置 {i+1}',bbr_frame(f),optional=True) for i,f in enumerate(self.frames['gnss_performance_config'])]
                    for action in self.queue[:len(self.frames['gnss_performance_config'])]:action.step_index=getattr(a,'step_index',5)
                    detail='非期望高性能值，随后逐帧配置（仅适用交接文档对应固件）'
                else:detail='四个 key 均匹配高性能配置'
                self.finish('readback',detail)
        elif (c,m)==(10,4) and a.response=='version':self.finish('readback',p.replace(b'\0',b' ').decode('ascii',errors='replace'))
        elif (c,m)==(0x13,0x60) and a.response=='mga' and len(p)==8:
            if p[3]!=a.raw[3] or p[4:8]!=a.raw[6:10]:return
            if p[0]==1 and p[2]==0:self.finish('accepted',raw.hex(' '))
            elif p[0]==0:self.finish('rejected',raw.hex(' '))
            else:self.finish('unknown','未确认的 MGA type/infoCode，保留原始应答 '+raw.hex(' '))

    def stop(self,reason='用户停止；不撤销已经生效的配置'):
        if not self.active:return
        if self.current:self.record(self.current.label,'stopped',reason)
        for action in self.queue:self.record(action.label,'not_run',reason)
        self.generation+=1
        self.active=False;self.current=None;self.queue=[];self.worker.flight_owner=False;self.quiet_until=time.monotonic()+2
        self.status.set(reason)

    def export(self):
        path=filedialog.asksaveasfilename(defaultextension='.json',filetypes=[('JSON','*.json')])
        if path:
            counts={state:sum(item['state']==state for item in self.report) for state in {item['state'] for item in self.report}}
            Path(path).write_text(json.dumps(dict(source=str(COMMAND_SOURCE),reference=str(SOURCE),counts=counts,steps=self.report),ensure_ascii=False,indent=2),encoding='utf-8')
