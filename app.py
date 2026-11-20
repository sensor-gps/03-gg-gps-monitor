"""BK166X NMEA serial monitor. Run: python app.py"""
import sys
from pathlib import Path
SRC = Path(__file__).resolve().parent / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
import json
import struct
from ubx import frame, decode
from datetime import datetime, timezone, timedelta
import math
import re
from collections import deque
import queue
import time
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from tkinter.scrolledtext import ScrolledText

from serial.tools import list_ports
from nmea import Navigation, QUALITY, SYSTEMS, parse, sentence
from transport import SerialWorker

HERE = Path(__file__).resolve().parent
MESSAGE_IDS = {'GGA':0,'GSA':1,'GSV':2,'VTG':3,'RMC':5,'GST':12,'GLL':13,'GMP':16,'GFA':19,'ZDA':20}
READ_IDS = {4:'Baud',3:'Navigation Hz',5:'GNSS signals',14:'NMEA output'}
for index,name in enumerate(['GGA','GSA','GSV','VTG','RMC','GST','GLL','GMP','GFA','ZDA']):
    READ_IDS[106+index]=name+' rate (0.1 Hz)'
    READ_IDS[90+index]=name+' order'


def fmt(value, digits=3):
    return '—' if value is None or value == '' else f'{value:.{digits}f}' if isinstance(value, float) else str(value)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('BK166X GNSS 串口上位机')
        self.geometry('1320x900')
        self.minsize(1060, 740)
        self.worker = None
        self.connected = False
        self.demo = False
        self.replay = None
        self.replay_index = 0
        self.next_sample = 0
        self.nav = Navigation()
        self.errors = 0
        self.rx_count = 0
        self.last_rx = None
        self.allow_unchecked = tk.BooleanVar(value=False)
        self.port = tk.StringVar()
        self.baud = tk.StringVar(value='921600')
        self.connection = tk.StringVar(value='未连接')
        self.source = tk.StringVar(value='数据源：无')
        self.status = tk.StringVar(value='选择串口后连接；也可打开演示或回放 NMEA 日志。')
        self.response = tk.StringVar(value='尚无设备应答')
        self.values = {}
        self.ubx_seen = False
        self.ubx_count = 0
        self.port_config = None
        self.pending_queries = {}
        self.nmea_stats = {}
        self.nmea_started = time.monotonic()
        self.ubx_stats = {}
        self.build_ui()
        self.refresh_ports()
        self.protocol('WM_DELETE_WINDOW', self.on_close)
        self.after(100, self.tick)

    def build_ui(self):
        style = ttk.Style(self)
        style.theme_use('clam')
        style.configure('TLabel', font=('Microsoft YaHei UI', 10))
        style.configure('TButton', font=('Microsoft YaHei UI', 10), padding=5)
        style.configure('Value.TLabel', font=('Microsoft YaHei UI', 13, 'bold'), foreground='#123b58')
        style.configure('Title.TLabel', font=('Microsoft YaHei UI', 17, 'bold'))
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill='both', expand=True)
        header = ttk.Frame(outer)
        header.pack(fill='x')
        ttk.Label(header, textvariable=self.source, foreground='#b45309').pack(side='right')
        self.pages = ttk.Notebook(outer)
        self.pages.pack(fill='both', expand=True)
        serial_page = ttk.Frame(self.pages, padding=10)
        command_page = ttk.Frame(self.pages, padding=10)
        nmea_page = ttk.Frame(self.pages, padding=10)
        ubx_page = ttk.Frame(self.pages, padding=10)
        self.pages.add(serial_page, text='1 串口设置')
        self.pages.add(command_page, text='2 系统设置 / 手册命令')
        self.pages.add(nmea_page, text='3 NMEA 接收监视')
        self.pages.add(ubx_page, text='4 UBX 接收监视')
        self.pages.select(serial_page)
        connect = ttk.LabelFrame(serial_page, text='串口参数（8N1 / 无流控）', padding=12)
        connect.pack(fill='x', pady=8)
        ttk.Label(connect, text='串口').pack(side='left')
        self.port_box = ttk.Combobox(connect, textvariable=self.port, width=13)
        self.port_box.pack(side='left', padx=6)
        ttk.Button(connect, text='刷新端口', command=self.refresh_ports).pack(side='left')
        ttk.Label(connect, text='波特率').pack(side='left', padx=(14, 4))
        ttk.Combobox(connect, textvariable=self.baud, values=[9600,38400,57600,115200,230400,460800,921600], width=10).pack(side='left')
        self.connect_button = ttk.Button(connect, text='打开串口', command=self.toggle_connection)
        self.connect_button.pack(side='left', padx=8)
        ttk.Label(connect, textvariable=self.connection).pack(side='left', padx=8)
        ttk.Button(connect, text='演示数据', command=self.start_demo).pack(side='right')
        ttk.Button(connect, text='回放日志', command=self.open_replay).pack(side='right', padx=6)
        ttk.Button(connect, text='停止演示/回放', command=self.stop_simulation).pack(side='right')
        from system_commands import SystemPages
        self.system_commands = SystemPages(command_page, self)
        # Legacy readback widgets retained privately for existing connection handlers.
        legacy = ttk.Frame(self)
        self.build_nmea_settings(legacy)
        self.message = tk.StringVar(value='GGA')
        self.command = tk.StringVar()

        self.nmea_table = self.table(nmea_page, [('kind','消息种类',120),('rate','帧率 Hz',120),('count','累计帧数',100),('status','解析状态',260)], height=5)
        notebook = ttk.Notebook(nmea_page)
        notebook.pack(fill='both', expand=True, pady=8)
        location = ttk.Frame(notebook, padding=10)
        satellite = ttk.Frame(notebook, padding=8)
        logs = ttk.Frame(notebook, padding=8)
        nmea_settings=ttk.Frame(notebook,padding=8)
        notebook.add(nmea_settings, text='  NMEA 设置  ')
        notebook.add(location, text='  NMEA 数据  ')
        notebook.add(satellite, text='  GPS 可视化  ')
        notebook.add(logs, text='  NMEA 日志  ')

        for column in range(2):
            location.columnconfigure(column, weight=1)
        self.add_fields(location, 'GGA · 位置、高度和定位质量', [
            ('gga_age', '消息状态'), ('gga_quality', '定位质量'), ('gga_utc', 'UTC 时间'),
            ('gga_lat', '纬度 / 十进制度'), ('gga_lon', '经度 / 十进制度'),
            ('gga_alt', '海拔（正高）/ m'), ('gga_geoid', '大地水准面差距 / m'),
            ('gga_satellites', '参与解算卫星数'), ('gga_hdop', '水平精度因子 HDOP'),
            ('gga_diff', '差分龄期 / s · 基站 ID')], 0)
        self.add_fields(location, 'RMC · 日期、位置和地面速度', [
            ('rmc_age', '消息状态'), ('rmc_status', '数据有效性'), ('rmc_date', 'UTC 日期'),
            ('rmc_utc', 'UTC 时间'), ('rmc_local', '北京时间 / UTC+8'),
            ('rmc_lat', '纬度 / 十进制度'), ('rmc_lon', '经度 / 十进制度'),
            ('rmc_speed', '地面速度 / km/h'), ('rmc_knots', '地面速度 / kn'),
            ('rmc_course', '地面航向 / °')], 1)
        ttk.Label(location, text='GGA 与 RMC 分别展示各自最新数据。未定位、无效或超过 5 秒未更新时，不将坐标作为有效位置展示。\nDOP 为几何精度因子，不等同于米级误差；GSV 的 C/N0 单位为 dB-Hz。', wraplength=1000).grid(row=1, column=0, columnspan=2, sticky='w', pady=12)

        upper = ttk.Panedwindow(satellite, orient='horizontal')
        upper.pack(fill='both', expand=True)
        left = ttk.Frame(upper)
        right = ttk.Frame(upper)
        upper.add(left, weight=3)
        upper.add(right, weight=2)
        self.sat_summary = tk.StringVar(value='尚无完整 GSV 周期')
        ttk.Label(left, textvariable=self.sat_summary).pack(anchor='w')
        self.sat_table = self.table(left, [('system', '系统', 130), ('signal', '信号 ID', 70), ('prn', '卫星 ID', 70),
                                          ('elevation', '仰角 °', 70), ('azimuth', '方位角 °', 80), ('cn0', 'C/N0 dB-Hz', 90)])
        self.sky = tk.Canvas(right, background='#f0f7fc', highlightthickness=0, height=260)
        self.sky.pack(fill='both', expand=True)
        ttk.Label(right, text='北向上、东向右；每星选取最新有效数据中的最大 C/N0 信号', wraplength=360).pack()
        ttk.Label(satellite, text='GSA · 按发话者 / 系统 ID 独立展示（超过 10 秒过期）').pack(anchor='w', pady=(8, 2))
        self.gsa_table = self.table(satellite, [('system', '发话者 / 系统 ID', 180), ('fix', '定位维度', 85),
                                               ('pdop', 'PDOP', 70), ('hdop', 'HDOP', 70), ('vdop', 'VDOP', 70),
                                               ('prns', '参与解算的卫星 ID', 420)], height=4)

        toolbar = ttk.Frame(logs)
        toolbar.pack(fill='x', pady=(0, 6))
        ttk.Checkbutton(toolbar, text='允许无校验和的 NMEA（默认关闭）', variable=self.allow_unchecked).pack(side='left')
        ttk.Button(toolbar, text='清空显示日志', command=lambda: self.log.delete('1.0', 'end')).pack(side='right')
        self.log = ScrolledText(logs, font=('Consolas', 10), wrap='none', height=15)
        self.log.pack(fill='both', expand=True)
        self.log.tag_configure('RX', foreground='#334155')
        self.log.tag_configure('TX', foreground='#0369a1')
        self.log.tag_configure('ERR', foreground='#b91c1c')
        self.log.tag_configure('ACK', foreground='#047857')
        bottom = ttk.Frame(outer)
        bottom.pack(fill='x')
        ttk.Label(outer, textvariable=self.status, wraplength=1260).pack(anchor='w', pady=(6, 0))
        self.build_ubx(ubx_page)
        serial_flight=ttk.LabelFrame(serial_page,text='飞控串口配置快捷操作',padding=8)
        serial_flight.pack(fill='x',pady=(8,0))
        ttk.Label(serial_flight,text='按手册流程单独执行；结果显示在 UBX 设置页收发框。').pack(anchor='w')
        self.serial_flight_log=ScrolledText(serial_flight,height=9,wrap='word',font=('Consolas',9))
        self.serial_flight_log.pack(side='right',fill='both',expand=True,padx=(12,0))
        serial_flight_controls=ttk.Frame(serial_flight);serial_flight_controls.pack(side='left',fill='y')
        serial_choices=[(1,24,'模块与电脑 → 921600，并重设确认'),(2,21,'PVT / SAT 输出配置'),(3,23,'RTCM：MSM7 / 10 Hz / 星历开'),(4,22,'保存接收机配置到 Flash'),(5,25,'关闭 RTCM 输出')]
        self.serial_flight_selected={}
        for number,index,label in serial_choices:
            row=ttk.Frame(serial_flight_controls);row.pack(fill='x',pady=2)
            selected=tk.BooleanVar(value=False);self.serial_flight_selected[index]=selected
            ttk.Checkbutton(row,text=f'{number}. {label}',variable=selected).pack(side='left',fill='x',expand=True)
            ttk.Button(row,text='执行',command=lambda n=index:self.flight_config.start(n)).pack(side='right')
        ttk.Button(serial_flight_controls,text='按 1→2→3→4→5 执行已勾选项',command=self.run_serial_flight_selected).pack(anchor='w',pady=4)
        ttk.Button(serial_flight_controls,text='清空收发解析窗口',command=lambda:self.serial_flight_log.delete('1.0','end')).pack(anchor='w',pady=2)

    def run_serial_flight_selected(self):
        chosen=[index for index in (24,21,23,22,25) if self.serial_flight_selected[index].get()]
        if not chosen:
            messagebox.showinfo('串口配置','请先勾选要执行的项目。');return
        # The flight workflow is asynchronous; start the selected ordered subset.
        self.flight_config.queue_extra_indices=chosen[1:]
        self.flight_config.start(chosen[0])

    def update_nmea_stats(self):
        if not hasattr(self, 'nmea_table'): return
        now=time.monotonic(); self.nmea_table.delete(*self.nmea_table.get_children())
        for kind,stat in sorted(self.nmea_stats.items()):
            times=stat.get('times', []); span=times[-1]-times[0] if len(times)>1 else 0
            rate=(len(times)-1)/span if span>0 else 0.0
            self.nmea_table.insert('', 'end', values=(kind, f'{rate:.2f}', stat['count'], stat['status']))

    def build_nmea_settings(self, parent):
        box=ttk.LabelFrame(parent,text='NMEA 参数设置 / 设备实际回读',padding=5)
        box.pack(fill='x')
        bar=ttk.Frame(box); bar.pack(fill='x')
        ttk.Button(bar,text='一键读取全部列出参数',command=self.read_all).pack(side='left')
        self.nmea_rate=tk.StringVar(value='1')
        self.nmea_order=tk.StringVar(value='1')
        ttk.Label(bar,text='Hz').pack(side='left')
        ttk.Combobox(bar,textvariable=self.nmea_rate,values=['0.1','0.2','0.5','1','2','5','10','20'],width=5).pack(side='left')
        ttk.Label(bar,text='Order').pack(side='left')
        ttk.Spinbox(bar,from_=1,to=10,textvariable=self.nmea_order,width=4).pack(side='left')
        ttk.Button(bar,text='设置下方所选语句频率/顺序',command=self.set_nmea_rate).pack(side='left')
        ttk.Button(bar,text='关闭全部 NMEA（重启并保存）',command=self.disable_nmea).pack(side='left')
        self.config_tree=self.table(box,[('name','参数',200),('value','设备回读值',300),('state','查询状态',200)],height=4)
        for key,name in READ_IDS.items():
            self.config_tree.insert('', 'end',iid=str(key),values=(name,'Not read','Unknown'))

    def build_manual_reference(self, parent):
        """Show the command index extracted from the supplied BK166X manual."""
        box = ttk.LabelFrame(parent, text='接口说明书命令索引（可选中后发送）', padding=6)
        box.pack(fill='both', expand=True, pady=(8, 0))
        columns = ('section', 'command', 'meaning')
        self.manual_tree = ttk.Treeview(box, columns=columns, show='headings', height=16)
        for key, title, width in (("section", "章节", 180), ("command", "命令 / 示例", 380), ("meaning", "手册上下文", 520)):
            self.manual_tree.heading(key, text=title)
            self.manual_tree.column(key, width=width, anchor='w')
        scroll = ttk.Scrollbar(box, orient='vertical', command=self.manual_tree.yview)
        self.manual_tree.configure(yscrollcommand=scroll.set)
        self.manual_tree.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')
        self.manual_tree.bind('<Double-1>', self.send_manual_command)
        source = HERE.parent / 'PDF文档与Markdown' / 'BK166X 系列接口说明书_V1.9.50.md'
        try:
            lines = source.read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            lines = []
        section = '接口说明书'
        seen = set()
        for line in lines:
            clean = line.replace('<br>', ' ').strip().strip('|')
            if clean.startswith('#'):
                section = clean.lstrip('#').replace('**', '').strip()[:80] or section
            for match in re.findall(r'\$[A-Z][A-Z0-9_]*(?:,[^ |\\`\r\n]*)*', clean):
                command = match.rstrip('.,；;')
                if command in seen or len(command) < 5:
                    continue
                seen.add(command)
                meaning = clean.replace(command, '').strip(' |:-')[:180]
                self.manual_tree.insert('', 'end', values=(section, command, meaning or '参见手册本章节'))
        if not seen:
            for section, command, meaning in (
                ('2.4.1 命令格式', '$POLCFGMSG,0,msgID,msgCtrl', '单独打开或关闭一条 NMEA 消息'),
                ('2.4.1 命令格式', '$POLCFGMSG,1,msgRate', '设置全部 NMEA 输出频率'),
                ('2.4.1 命令格式', '$POLCFGMSG,2,msgID,msgRate,msgOrder', '设置单条消息频率和输出顺序'),
                ('2.4.2 配置查询', '$POLCFGREAD,14,0', '查询 NMEA 消息输出内容'),
                ('2.4.2 配置查询', '$POLCFGSAVE', '保存当前配置到 Flash'),
            ):
                self.manual_tree.insert('', 'end', values=(section, command, meaning))

    def send_manual_command(self, event=None):
        selected = self.manual_tree.selection()
        if not selected:
            return
        command = self.manual_tree.set(selected[0], 'command')
        self.command.set(command)
        self.send_commands([command])

    def read_all(self):
        if not self.connected:
            self.send_commands([]); return
        now=time.monotonic()
        for i,key in enumerate(READ_IDS):
            self.config_tree.set(str(key),'state','Waiting')
            self.pending_queries[key]=now+4+i*.25
        self.send_commands([f'$POLCFGREAD,{key},0' for key in READ_IDS])

    def read_config_response(self,line):
        body=line.split('*')[0].split(',')
        if body[0]!='$POLCFGREAD' or len(body)<3: return
        try: key=int(body[1])
        except ValueError: return
        if key not in READ_IDS: return
        self.config_tree.set(str(key),'value',','.join(body[2:]))
        self.config_tree.set(str(key),'state',datetime.now().strftime('%H:%M:%S')+' received')
        self.pending_queries.pop(key,None)

    def set_nmea_rate(self):
        try:
            rate=float(self.nmea_rate.get()); order=int(self.nmea_order.get())
            if rate not in (.1,.2,.5,1,2,5,10,20) or not 1<=order<=10: raise ValueError()
        except ValueError:
            messagebox.showerror('Invalid settings','Hz: 0.1/0.2/0.5/1/2/5/10/20; order: 1..10'); return
        self.send_commands([f'$POLCFGMSG,2,{MESSAGE_IDS[self.message.get()]},{rate:g},{order}'])

    def disable_nmea(self):
        if messagebox.askyesno('NMEA OFF','POLCFGMSG,1,0 restarts the device and saves to Flash. Continue?'):
            self.send_commands(['$POLCFGMSG,1,0'])

    def build_ubx(self,parent):
        tabs=ttk.Notebook(parent); tabs.pack(fill='both',expand=True)
        settings=ttk.Frame(tabs,padding=8); data=ttk.Frame(tabs,padding=8); visual=ttk.Frame(tabs,padding=8)
        tabs.add(settings,text='UBX 设置'); tabs.add(data,text='UBX 数据'); tabs.add(visual,text='GPS 可视化')
        checks=ttk.Frame(tabs,padding=8);tabs.add(checks,text='其他查询与验收')
        from flight_config import FlightConfig
        self.flight_config=FlightConfig(settings,self,other_parent=checks)
        data_tabs=ttk.Notebook(data);data_tabs.pack(fill='both',expand=True)
        overview=ttk.Frame(data_tabs);data_tabs.add(overview,text='全部消息')
        from nav_monitor import NavMonitor
        self.nav_monitors={7:NavMonitor(data_tabs,'NAV-PVT',10),0x35:NavMonitor(data_tabs,'NAV-SAT',1)}
        for monitor in self.nav_monitors.values():data_tabs.add(monitor,text=monitor.name+' 帧与帧率')
        data=overview
        self.ubx_period=tk.StringVar(value='1000')
        self.ubx_port=tk.StringVar(value='1')
        self.ubx_table=self.table(data,[('kind','消息种类',280),('rate','帧率 Hz',120),('count','累计帧数',100),('status','解析状态',320)],height=5)
        self.ubx_status=tk.StringVar(value='尚未收到 UBX。现有 BK166X 资料未声明支持 UBX，请先读取确认设备能力。')
        ttk.Label(data,textvariable=self.ubx_status).pack(anchor='w',pady=6)
        self.ubx_fields=self.table(data,[('message','消息类型',280),('field','解析字段',220),('value','设备实际回读 / 解析结果',500)],height=12)
        self.ubx_log=ScrolledText(data,height=8,font=('Consolas',10));self.ubx_log.pack(fill='both',expand=True)
        from gps_dashboard import GPSDashboard
        self.gps_dashboard = GPSDashboard(visual)

    def send_ubx(self,payload):
        if not self.connected or not self.worker:
            messagebox.showinfo('Serial','Connect serial first');return False
        try: self.worker.send_binary(payload)
        except (queue.Full, ValueError) as exc:
            if isinstance(exc,ValueError):
                messagebox.showinfo('串口忙',str(exc));return False
            messagebox.showerror('Serial','TX queue full');return False
        return True

    def poll_ubx(self):
        for c,m,p in [(10,4,b''),(6,0,bytes([int(self.ubx_port.get())])),(6,8,b''),(6,1,b'\x01\x07'),(6,1,b'\x01\x35')]:
            if not self.send_ubx(frame(c,m,p)): break
        self.ubx_status.set('Poll sent; only received replies are shown. Legacy CFG support depends on firmware.')
        count=self.ubx_count
        self.after(5000,lambda:self.ubx_status.set('查询超时：未收到新的 UBX 应答。请核对模块型号、端口与固件是否支持传统 UBX CFG。') if self.ubx_count==count else None)

    def set_ubx_message(self,mid,enabled):
        self.send_ubx(frame(6,1,bytes([1,mid,enabled])))
        self.send_ubx(frame(6,1,bytes([1,mid])))

    def set_ubx_rate(self):
        try:
            period=int(self.ubx_period.get())
            if not 25<=period<=65535: raise ValueError()
        except ValueError:
            messagebox.showerror('CFG-RATE','Measurement interval must be 25..65535 ms');return
        self.send_ubx(frame(6,8,struct.pack('<HHH',period,1,1)))
        self.send_ubx(frame(6,8))

    def use_ubx(self):
        if not self.ubx_seen or self.port_config is None:
            messagebox.showinfo('UBX','First receive a valid UBX CFG-PRT reply for the selected port. BK protocol is not UBX.');return
        p=bytearray(self.port_config)
        if p[0]!=int(self.ubx_port.get()):
            messagebox.showinfo('UBX','Read the selected port first');return
        # Preserve baud, physical port settings, other input protocols; enable UBX input/output.
        struct.pack_into('<H',p,12,struct.unpack_from('<H',p,12)[0]|1)
        struct.pack_into('<H',p,14,1)
        self.send_ubx(frame(6,0,p))
        for mid in (7,0x35): self.send_ubx(frame(6,1,bytes([1,mid,1])))
        self.send_ubx(frame(6,0,bytes([p[0]])))
        self.ubx_status.set('UBX-only requested in RAM; awaiting port readback and NAV data. Not saved to Flash.')

    def receive_ubx(self,raw):
        self.flight_config.receive(raw)
        self.rx_count+=1;self.ubx_count+=1;self.last_rx=time.monotonic();self.ubx_seen=True
        try: d=decode(raw)
        except (ValueError,struct.error) as exc:
            self.errors+=1;self.add_log('ERR',str(exc));return
        key=d.get('message', f'UBX 0x{raw[2]:02X}-0x{raw[3]:02X}')
        self.nav_csv.receive(raw,d)
        if raw[2]==1 and raw[3] in self.nav_monitors:self.nav_monitors[raw[3]].receive(raw,d)
        st=self.ubx_stats.setdefault(key,{'count':0,'last':time.monotonic(),'times':deque(maxlen=120),'status':'收到，等待解析'}); st['count']+=1;st['last']=time.monotonic();st['times'].append(st['last'])
        if raw[2:4]==bytes([6,0]) and len(raw[6:-2])==20: self.port_config=raw[6:-2]
        self.gps_dashboard.receive(d)
        if not hasattr(self,'ubx_latest'):self.ubx_latest={}
        self.ubx_latest[key]=d
        if not hasattr(self,'ubx_pending_log'):self.ubx_pending_log=deque(maxlen=2000)
        self.ubx_pending_log.append(f'{datetime.now():%H:%M:%S} RX {raw.hex(" ")}\n{json.dumps(d,ensure_ascii=False)}\n')
        self.add_log('RX','UBX '+raw.hex(' '))

    def render_ubx(self):
        for name,d in getattr(self,'ubx_latest',{}).items():
            for i,(key,value) in enumerate(d.items()):
                iid=f'{name}:{i}'
                values=(name,key,str(value))
                if self.ubx_fields.exists(iid):self.ubx_fields.item(iid,values=values)
                else:self.ubx_fields.insert('', 'end',iid=iid,values=values)
        pending=getattr(self,'ubx_pending_log',None)
        if pending:
            self.ubx_log.insert('end',''.join(pending));pending.clear()
            if int(self.ubx_log.index('end-1c').split('.')[0])>1000:self.ubx_log.delete('1.0','end-1000l')
            self.ubx_log.see('end')
        now=time.monotonic()
        for k,v in sorted(self.ubx_stats.items()):
            times=v.get('times',[]);span=now-times[0] if times else 0
            rate=(len(times)-1)/span if len(times)>1 and span>0 and now-v['last']<3 else 0.0
            values=(k,f'{rate:.2f}',v['count'],'checksum OK')
            if self.ubx_table.exists(k):self.ubx_table.item(k,values=values)
            else:self.ubx_table.insert('', 'end',iid=k,values=values)

    def add_fields(self, parent, title, fields, column):
        box = ttk.LabelFrame(parent, text=title, padding=12)
        box.grid(row=0, column=column, sticky='nsew', padx=5)
        box.columnconfigure(1, weight=1)
        for row, (key, label) in enumerate(fields):
            self.values[key] = tk.StringVar(value='—')
            ttk.Label(box, text=label).grid(row=row, column=0, sticky='w', pady=5)
            ttk.Label(box, textvariable=self.values[key], style='Value.TLabel').grid(row=row, column=1, sticky='w', padx=12, pady=5)

    def table(self, parent, columns, height=9):
        frame = ttk.Frame(parent)
        frame.pack(fill='both', expand=True)
        tree = ttk.Treeview(frame, columns=[x[0] for x in columns], show='headings', height=height)
        for key, title, width in columns:
            tree.heading(key, text=title)
            tree.column(key, width=width, minwidth=45, anchor='center')
        scrollbar = ttk.Scrollbar(frame, orient='vertical', command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        tree.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')
        return tree

    def refresh_ports(self):
        if getattr(self,'port_scan_active',False):return
        self.port_scan_active=True
        result=queue.Queue(maxsize=1)
        def scan():
            try:result.put((list(list_ports.comports()),None))
            except Exception as exc:result.put(([],str(exc)))
        threading.Thread(target=scan,daemon=True).start()
        def collect():
            try:ports,error=result.get_nowait()
            except queue.Empty:
                self.after(100,collect);return
            self.port_scan_active=False
            if error:
                self.connection.set('串口扫描失败：'+error);return
            self.port_box['values']=[p.device for p in ports]
            if not self.port.get() and ports:
                preferred=next((p for p in ports if 'CH340' in (p.description or '').upper()),ports[0])
                self.port.set(preferred.device)
        self.after(50,collect)

    def reset_data(self):
        for monitor in self.nav_monitors.values():monitor.reset()
        self.gps_dashboard.reset()
        self.nav = Navigation()
        self.ubx_seen = False
        self.ubx_count = 0
        self.ubx_latest={}
        self.ubx_stats.clear()
        self.ubx_table.delete(*self.ubx_table.get_children())
        if hasattr(self,'ubx_pending_log'):self.ubx_pending_log.clear()
        self.port_config = None
        self.pending_queries.clear()
        self.ubx_fields.delete(*self.ubx_fields.get_children())
        self.ubx_status.set('数据源已切换；等待新的 UBX 数据。')
        self.errors = self.rx_count = 0
        self.last_rx = None
        self.response.set('尚无设备应答')
        for value in self.values.values():
            value.set('—')
        self.update_views()

    def toggle_connection(self):
        if self.worker and self.worker.is_alive():
            self.worker.stop()
            self.connection.set('正在关闭串口…')
            return
        try:
            baud = int(self.baud.get())
            if baud <= 0 or not self.port.get().strip():
                raise ValueError('请选择串口并填写有效波特率')
        except ValueError as exc:
            messagebox.showerror('连接参数', str(exc))
            return
        self.stop_simulation()
        self.reset_data()
        self.worker = SerialWorker(self.port.get().strip(), baud)
        self.connection.set('正在打开…')
        self.source.set('数据源：串口（等待连接）')
        self.worker.start()

    def send_commands(self, commands):
        if not self.connected or not self.worker or self.worker.stop_event.is_set():
            messagebox.showinfo('串口未连接', '请先连接真实串口。演示与回放模式不发送命令。')
            return
        try:
            for command in commands:
                self.worker.send(command)
        except (ValueError, UnicodeError, queue.Full) as exc:
            messagebox.showerror('无法发送', str(exc) or '发送队列已满')

    def enable_all(self):
        self.send_commands([f'$POLCFGMSG,0,{i},1' for i in MESSAGE_IDS.values()])

    def toggle_message(self, enabled):
        self.send_commands([f'$POLCFGMSG,0,{MESSAGE_IDS[self.message.get()]},{enabled}'])

    def query_rates(self):
        self.send_commands([f'$POLCFGREAD,{i},0' for i in (106, 110, 107, 108)])

    def save_configuration(self):
        if not self.connected:
            self.send_commands([])
            return
        if messagebox.askyesno('保存配置', '将当前模块配置写入 Flash，断电后仍然保留。是否发送 $POLCFGSAVE？'):
            self.send_commands(['$POLCFGSAVE'])

    def prepare_simulation(self):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo('串口正在使用', '请先关闭串口，再启动演示或回放。')
            return False
        self.stop_simulation()
        self.reset_data()
        return True

    def start_demo(self):
        if self.prepare_simulation():
            self.demo = True
            self.next_sample = 0
            self.source.set('数据源：演示（模拟数据）')
            self.connection.set('演示模式 · 未连接串口')

    def open_replay(self):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo('串口正在使用', '请先关闭串口。')
            return
        path = filedialog.askopenfilename(title='选择每行一条 NMEA 的日志', filetypes=[('NMEA / 文本', '*.nmea *.txt *.log'), ('所有文件', '*.*')])
        if not path:
            return
        try:
            if Path(path).stat().st_size > 50 * 1024 * 1024:
                raise ValueError('回放文件应小于 50 MB，请分割后重试')
            lines = []
            for raw in Path(path).read_text(encoding='utf-8', errors='replace').splitlines():
                # Accept plain NMEA or timestamped RX logs, never replay transmitted commands.
                start = raw.find('$')
                if start >= 0 and 'TX' not in raw[:start]:
                    lines.append(raw[start:].strip())
            if not lines:
                raise ValueError('没有找到 NMEA 语句')
        except (OSError, ValueError) as exc:
            messagebox.showerror('回放失败', str(exc))
            return
        if self.prepare_simulation():
            self.replay, self.replay_index = lines, 0
            self.next_sample = 0
            self.source.set('数据源：日志回放（非实时）')
            self.connection.set('回放模式 · 约 20 行/秒')
            self.add_log('INFO', f'回放：{path}')

    def stop_simulation(self):
        if self.demo or self.replay is not None:
            self.demo = False
            self.replay = None
            self.connection.set('演示/回放已停止')
            self.source.set('数据源：已停止（保留最后数据显示）')

    def demo_lines(self):
        now = datetime.now(timezone.utc)
        utc = now.strftime('%H%M%S') + '.00'
        bodies = [f'GNGGA,{utc},3110.4880379,N,12135.9872231,E,1,08,0.8,17.362,M,5.000,M,,',
                  f'GNRMC,{utc},A,3110.4880379,N,12135.9872231,E,3.09,30.61,{now:%d%m%y},,,A,V',
                  'GPGSA,A,3,01,07,08,14,17,21,27,30,,,,,1.2,0.8,0.9,1',
                  'GPGSV,2,1,8,01,73,173,42,07,57,238,45,08,39,046,42,14,25,313,36,1',
                  'GPGSV,2,2,8,17,17,264,25,21,66,056,42,27,10,063,28,30,48,284,40,1']
        return [sentence(body) for body in bodies]

    def add_log(self, tag, text):
        timestamp = datetime.now().strftime('%H:%M:%S.%f')[:-3]
        if not hasattr(self,'pending_log'):self.pending_log=deque(maxlen=2000)
        self.pending_log.append((f'[{timestamp}] {tag}  {text}\n',tag))

    def flush_log(self):
        pending=getattr(self,'pending_log',None)
        if not pending:return
        args=[]
        for text,tag in pending:args.extend((text,tag))
        pending.clear();self.log.insert('end',*args)
        if int(self.log.index('end-1c').split('.')[0])>2200:self.log.delete('1.0','end-2200l')
        self.log.see('end')

    def receive(self, line):
        self.flight_config.receive_ascii(line)
        self.system_commands.receive(line)
        self.rx_count += 1
        self.last_rx = time.monotonic()
        head = line.split(',',1)[0].split('*',1)[0].lstrip('$')
        if len(head) >= 3:
            kind = head[-3:]
            if kind in MESSAGE_IDS:
                stat = self.nmea_stats.setdefault(kind, {'count':0,'last':time.monotonic(),'times':deque(maxlen=120),'status':'收到，等待解析'})
                stat['count'] += 1; stat['last'] = time.monotonic(); stat['times'].append(stat['last'])
        if line in ('$OK', '$FAIL') or line.startswith(('$OK,', '$FAIL,', '$POLCFGREAD')):
            self.read_config_response(line)
            self.response.set(f'{datetime.now():%H:%M:%S}  设备返回：{line}')
            self.add_log('ACK' if not line.startswith('$FAIL') else 'ERR', line)
            return
        self.read_config_response(line)
        self.add_log('RX', line)
        # Proprietary responses and unrelated messages remain visible without polluting error counts.
        head = line.split(',', 1)[0].split('*', 1)[0]
        if len(head) != 6 or head[-3:] not in MESSAGE_IDS:
            return
        try:
            data = parse(line, self.allow_unchecked.get())
            if data:
                self.nav.update(data)
                if data.get('kind') in self.nmea_stats: self.nmea_stats[data['kind']]['status']='解析成功 / checksum OK'
        except (ValueError, IndexError, OverflowError) as exc:
            self.errors += 1
            if kind in self.nmea_stats: self.nmea_stats[kind]['status']='解析失败 / '+str(exc)
            self.add_log('ERR', str(exc))

    def update_views(self):
        now = time.monotonic()
        for kind in ('GGA', 'RMC'):
            prefix = kind.lower()
            item = self.nav.latest.get(kind)
            if not item:
                continue
            d = item.data
            age = now - item.received
            fresh = age <= 5
            valid = fresh and d['valid']
            self.values[prefix + '_age'].set(f'{"已过期" if not fresh else "实时更新"} · {age:.1f} 秒前 / {d["talker"]}')
            for key in ('latitude', 'longitude'):
                self.values[prefix + ('_lat' if key == 'latitude' else '_lon')].set(fmt(d[key], 8) if valid else '—（当前无有效位置）')
            self.values[prefix + '_utc'].set(fmt(d['utc']))
            if kind == 'GGA':
                self.values['gga_quality'].set(f'{d["quality"]} · {QUALITY.get(d["quality"], "未知质量")}')
                self.values['gga_alt'].set(fmt(d['altitude']) if valid and d['altitude_unit'] == 'M' else '—')
                self.values['gga_geoid'].set(fmt(d['geoid']) if valid else '—')
                self.values['gga_satellites'].set(fmt(d['satellites']))
                self.values['gga_hdop'].set(fmt(d['hdop']))
                self.values['gga_diff'].set(f'{fmt(d["age"])} · {fmt(d["station"])}')
            else:
                self.values['rmc_status'].set(f'{d["status"]} · {"有效" if d["valid"] else "无效"} / 模式 {d["mode"] or "—"}')
                self.values['rmc_date'].set(fmt(d['date']))
                for field, key in [('speed', 'kmh'), ('knots', 'knots'), ('course', 'course')]:
                    self.values['rmc_' + field].set(fmt(d[key]) if valid else '—')
                local = '—'
                if d['date'] and d['utc']:
                    try:
                        stamp = datetime.fromisoformat(d['date'] + 'T' + d['utc'].removesuffix(' UTC'))
                        local = (stamp + timedelta(hours=8)).strftime('%Y-%m-%d %H:%M:%S')
                    except ValueError:
                        local = '闰秒：请参考 UTC 时间'
                self.values['rmc_local'].set(local)
        for tree in (self.gsa_table, self.sat_table):
            tree.delete(*tree.get_children())
        for (talker, system), item in sorted(self.nav.gsa.items()):
            if now - item.received <= 10:
                d = item.data
                self.gsa_table.insert('', 'end', values=[f'{talker} / {system or "—"}',
                    {1: '未定位', 2: '2D', 3: '3D'}[d['fix']], fmt(d['pdop']), fmt(d['hdop']), fmt(d['vdop']), ', '.join(d['prns'])])
        rows = self.nav.satellite_rows(now)
        for d in sorted(rows, key=lambda s: (s['talker'], s['signal'], s['prn'])):
            self.sat_table.insert('', 'end', values=[f'{d["talker"]} {SYSTEMS.get(d["talker"], "")}',
                d['signal'] or '—', d['prn'], fmt(d['elevation'], 0), fmt(d['azimuth'], 0), fmt(d['cn0'], 0)])
        unique = {(d['talker'], d['prn']) for d in rows}
        self.sat_summary.set(f'完整 GSV 周期：{len(unique)} 个卫星标识 / {len(rows)} 条信号记录（10 秒内）')
        self.draw_sky(rows)

    def draw_sky(self, rows):
        c = self.sky
        c.delete('all')
        width, height = c.winfo_width(), c.winfo_height()
        x, y = width / 2, height / 2
        radius = max(20, min(width, height) / 2 - 28)
        for factor in (1, 2 / 3, 1 / 3):
            r = radius * factor
            c.create_oval(x-r, y-r, x+r, y+r, outline='#a9bfd0')
        c.create_line(x-radius, y, x+radius, y, fill='#a9bfd0')
        c.create_line(x, y-radius, x, y+radius, fill='#a9bfd0')
        for text, dx, dy in [('N', 0, -1), ('E', 1, 0), ('S', 0, 1), ('W', -1, 0)]:
            c.create_text(x+dx*(radius+15), y+dy*(radius+15), text=text)
        best = {}
        for d in rows:
            key = (d['talker'], d['prn'])
            if key not in best or (d['cn0'] if d['cn0'] is not None else -1) > (best[key]['cn0'] if best[key]['cn0'] is not None else -1):
                best[key] = d
        colors = {'GP': '#2563eb', 'GB': '#dc2626', 'BD': '#dc2626', 'GA': '#16a34a', 'GL': '#9333ea'}
        for d in best.values():
            if d['elevation'] is None or d['azimuth'] is None:
                continue
            r = radius * (90 - d['elevation']) / 90
            a = math.radians(d['azimuth'])
            sx, sy = x+r*math.sin(a), y-r*math.cos(a)
            color = colors.get(d['talker'], '#a16207')
            c.create_oval(sx-5, sy-5, sx+5, sy+5, fill=color, outline='white')
            c.create_text(sx, sy-12, text=d['talker']+d['prn'], fill=color, font=('Arial', 9))

    def tick(self):
        if self.worker:
            batch_started=time.monotonic()
            for _ in range(600):
                if time.monotonic()-batch_started>=.015:break
                try:
                    kind, value = self.worker.events.get_nowait()
                except queue.Empty:
                    break
                if kind == 'connected':
                    self.connected = True
                    self.connection.set(value)
                    self.source.set('数据源：真实串口')
                    self.connect_button.configure(text='关闭串口')
                    self.pending_queries.clear()
                    self.ubx_seen = False
                    self.port_config = None
                    self.ubx_count = 0
                    for key in READ_IDS:
                        self.config_tree.set(str(key),'value','Not read')
                        self.config_tree.set(str(key),'state','Unknown')
                    self.ubx_fields.delete(*self.ubx_fields.get_children())
                    self.ubx_log.delete('1.0', 'end')
                    self.ubx_status.set('Detecting UBX: MON-VER poll sent')
                    self.send_ubx(frame(0x0a,4))
                elif kind in ('flight_tx','flight_error'):
                    self.flight_config.event(kind,value)
                elif kind == 'bk':
                    self.flight_config.receive_bk(value)
                    self.rx_count += 1
                    self.last_rx = time.monotonic()
                    try:
                        self.system_commands.bk_panel.receive(value)
                    except (ValueError, struct.error) as exc:
                        self.errors += 1
                        self.add_log('ERR', 'BK ' + str(exc))
                elif kind == 'ubx':
                    self.receive_ubx(value)
                elif kind == 'raw_chunk':
                    self.nav_csv.receive_raw(value)
                elif kind == 'protocol_error':
                    self.errors += 1
                    self.add_log('ERR', value)
                elif kind == 'rx':
                    self.receive(value)
                elif kind == 'tx':
                    self.add_log('TX', value)
                    if not hasattr(self,'ubx_pending_log'):self.ubx_pending_log=deque(maxlen=2000)
                    self.ubx_pending_log.append(f'{datetime.now():%H:%M:%S} TX {value}\n')
                    self.response.set('命令已写入串口；请观察 $OK / $FAIL 或查询结果（通用应答无命令 ID）。')
                elif kind == 'error':
                    self.add_log('ERR', value)
                    self.connection.set('串口错误：' + value)
                elif kind == 'warning':
                    self.add_log('ERR',value)
                elif kind == 'reconnecting':
                    self.flight_config.stop('串口驱动异常，配置已中止；恢复后请手动重新执行')
                    self.connected=False
                    self.connection.set('串口驱动异常，正在重新连接：'+value)
                    self.add_log('ERR','串口正在重新连接：'+value)
                elif kind == 'closed':
                    self.flight_config.stop('串口已关闭，飞控配置停止')
                    self.connected = False
                    self.connect_button.configure(text='打开串口')
                    if not self.connection.get().startswith('串口错误'):
                        self.connection.set('串口已关闭')
                    self.source.set('数据源：串口已断开（保留最后数据显示）')
        now = time.monotonic()
        for key,deadline in list(self.pending_queries.items()):
            if now > deadline:
                self.config_tree.set(str(key), 'state', 'Timeout / unsupported')
                del self.pending_queries[key]
        if self.demo and now >= self.next_sample:
            for line in self.demo_lines():
                self.receive(line)
            self.next_sample = now + 1
        if self.replay is not None and now >= self.next_sample:
            if self.replay_index < len(self.replay):
                self.receive(self.replay[self.replay_index])
                self.replay_index += 1
                self.next_sample = now + 0.05
            else:
                self.stop_simulation()
                self.connection.set('回放完成')
        if not hasattr(self, 'last_render') or now - self.last_render > 0.5:
            self.flush_log()
            self.render_ubx()
            self.update_nmea_stats()
            self.update_views()
            self.gps_dashboard.render()
            self.last_render = now
        age = '无数据' if self.last_rx is None else f'{now-self.last_rx:.1f} 秒前收到数据'
        dropped = self.worker.dropped if self.worker else 0
        counters = ' / '.join(f'{k}:{v}' for k, v in self.nav.counts.items())
        self.status.set(f'RX {self.rx_count} 行 · {counters} · 解析/校验错误 {self.errors} · 队列丢弃 {dropped} · {age}')
        self.after(10 if self.worker and not self.worker.events.empty() else 50, self.tick)

    def on_close(self):
        self.nav_csv.close()
        self.flight_config.stop('窗口关闭')
        if self.worker and self.worker.is_alive():
            self.worker.stop()
            self.after(100, self.finish_close)
        else:
            self.destroy()

    def finish_close(self):
        if self.worker.is_alive():
            self.after(100, self.finish_close)
        else:
            self.destroy()


if __name__ == '__main__':
    App().mainloop()
