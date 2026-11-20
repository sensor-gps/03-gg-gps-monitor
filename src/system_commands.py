"""Curated BK166X section 2.4 operations with implemented readback."""
import re
import time
from datetime import datetime, timezone
import tkinter as tk
from tkinter import ttk, messagebox
from pathlib import Path

ITEMS = [
    ('2.4.2 重启动', '$POLCFGRESET', [('Type（0 热启动 / 1 冷启动）', '0', ('0','1'))], []),
    ('2.4.3 配置波特率', '$POLCFGPRT', [('baud', '115200', ('9600','38400','57600','115200','230400','460800','921600','1000000','2000000')), ('reserved', '0', ('0',))], [4]),
    ('2.4.4 配置解算频率和观测量输出频率', '$POLCFGNAV', [('navRate / Hz','1',('1','5','10','20')), ('measRate / Hz','1',('1','5','10','20'))], [3,7]),
    ('2.4.5 配置 NMEA 消息输出', '$POLCFGMSG', [('msgClass','2',('0','1','2')), ('msgID','0',('0','1','2','3','5','12','13','16','19','20')), ('msgCtrl','1',('0','1')), ('msgRate / Hz','1',('0','0.1','0.2','0.5','1','2','5','10','20')), ('msgOrder','1',tuple(str(i) for i in range(1,11)))], [14,*range(106,116),*range(90,100)]),
    ('2.4.8 查询当前星座频点', '$POLCFGPTSYS', [], []),
    ('2.4.9 保存配置', '$POLCFGSAVE', [], []),
    ('2.4.28 读取接收机配置', '$POLCFGREAD', [('id','4',None), ('sub_id','0',None)], []),
    ('2.4.29 接收机配置信息', None, [], []),
]

COMMON_ITEMS = [
    ('5.1 命令回复',None,[],[]),
    ('5.2 版本号查询','$POLCFGPTVER',[],[]),
    ('5.3 设置串口波特率',ITEMS[1][1],ITEMS[1][2],[4]),
    ('5.4 TTFF 启动测试',ITEMS[0][1],ITEMS[0][2],[]),
    ('5.5 设置卫星星座频点','$POLCFGSYS',[('星座频点掩码（十进制）','8687',('1','3','4','64','128','229','384','4100','4108','4132','4140','4156','8195','8687'))],[5]),
    ('5.6 设置单北斗模式','$POLCFGSYS',[('1661 单频=4132；1662 标准=4140；RTK=4156','4140',('4132','4140','4156'))],[5]),
    ('5.7 设置输出 NMEA 消息','$POLCFGMSG',[
        ('msgClass（固定为单条开关）','0',('0',)),
        ('msgID（0 GGA / 1 GSA / 2 GSV / 5 RMC 等）','0',tuple(str(i) for i in range(21))),
        ('msgCtrl（0 关闭 / 1 打开）','1',('0','1')),
        ('msgRate（此模式不使用）','1',('1',)),('msgOrder（此模式不使用）','1',('1',))],[14]),
    ('5.8 RTCM 控制观测量输出','$POLCFGRTCM',[
        ('MSM 类型（0 MSM7 / 1 MSM4）','0',('0','1')),
        ('输出频率（不得超过解算频率，0 关闭）','1',('0','1','5','10')),
        ('输出开关','1',('1',))],[]),
    ('5.9 保存配置到 Flash','$POLCFGSAVE',[],[]),
    ('5.10 配置解算 Mincnr 值','$POLCFGMCNR',[('Mincnr / dB（5–40）','30',None)],[]),
    ('5.11 恢复出厂配置','$POLCFGSDEFT',[],[]),
]

AGNSS_ITEMS = [
    ('6.1 流程介绍',None,[],[]),
    ('6.2 AGNSS 服务',None,[],[]),
    ('6.3 MQTT Client 消息订阅',None,[],[]),
    ('6.4 上位机 AGNSS 功能实现',None,[],[]),
    ('6.5 下发 AGNSS 时间','$POLCFGTIME',[],[]),
    ('6.6 下发 AGNSS 星历',None,[],[]),
    ('6.7 芯片响应星历收集情况','$POLCFGMSG',[
        ('msgClass','0',('0',)),('msgID（AID）','14',('14',)),
        ('msgCtrl（开启）','1',('1',)),('msgRate（不使用）','1',('1',)),('msgOrder（不使用）','1',('1',))],[]),
    ('6.8 扩展星历使用示例',None,[],[]),
    ('6.9 HTTP 订阅星历',None,[],[]),
    ('6.10 TCP 订阅星历',None,[],[]),
]


class SystemPages(ttk.Notebook):
    def __init__(self,parent,app):
        super().__init__(parent)
        self.pack(fill='both',expand=True)
        self.panels=[]
        for title,items in [('2.4 明文命令',ITEMS),('5 常用配置命令',COMMON_ITEMS),('6 AGNSS',AGNSS_ITEMS)]:
            page=ttk.Frame(self)
            self.add(page,text=title)
            self.panels.append(SystemCommands(page,app,items,title))
        from bk_settings import BKSettings
        bk_page=ttk.Frame(self)
        self.insert(1,bk_page,text='3 BK 协议')
        self.bk_panel=BKSettings(bk_page,app)

    def receive(self,line):
        for panel in self.panels:panel.receive(line)


class SystemCommands(ttk.Frame):
    def __init__(self, parent, app, items=None, heading='2.4 明文命令'):
        super().__init__(parent, padding=8)
        self.app=app
        self.items=items if items is not None else ITEMS
        self.pack(fill='both',expand=True)
        self.cache={}
        self.pending=None
        self.fields=[]
        self.descriptions={}
        path=Path(__file__).resolve().parent.parent/'PDF文档与Markdown'/'BK166X 系列接口说明书_V1.9.50.md'
        # The external PDF handoff is optional; the monitor must still start
        # from a standalone checkout copied to another machine.
        text=path.read_text(encoding='utf-8') if path.is_file() else ''
        parts=re.split(r'^##### \*\*(2\.4\.\d+)\*\*[^\n]*\n',text,flags=re.M)
        for i in range(1,len(parts),2):
            body=parts[i+1].split('#### **3.')[0]
            desc=[]
            for line in body.splitlines():
                if line.startswith('|') and any(x in line for x in ('描述','消息格式','示例','注意','结构说明')):
                    desc.append(line.replace('<br>',' ').strip('|').replace('|','  '))
            self.descriptions[parts[i]]='\n\n'.join(desc)
        # Keep the complete explanatory text for chapters 5 and 6, including
        # nested subsections, while excluding PDF running headers and images.
        for match in re.finditer(r'^#### \*\*([56]\.\d+)[^\n]*\n',text,re.M):
            end=re.search(r'^#### \*\*[56]\.\d+|^## 修订历史',text[match.end():],re.M)
            block=text[match.end():match.end()+end.start()] if end else text[match.end():]
            block=re.sub(r'^!\[.*?\n|^## PDF.*?\n|^©.*?\n|^UG01.*?\n','',block,flags=re.M)
            self.descriptions[match[1]]=block.replace('<br>','\n').replace('**','').strip()
        panes=ttk.Panedwindow(self,orient='horizontal');panes.pack(fill='both',expand=True)
        left=ttk.Frame(panes,padding=4);self.right=ttk.Frame(panes,padding=12)
        panes.add(left,weight=1);panes.add(self.right,weight=3)
        for index,item in enumerate(self.items):
            ttk.Button(left,text=item[0],command=lambda n=index:self.select(n)).pack(fill='x',pady=4)
        self.select(0)

    def select(self,index):
        for child in self.right.winfo_children():child.destroy()
        self.index=index; title,cmd,fields,reads=self.items[index]
        ttk.Label(self.right,text=title,font=('Microsoft YaHei UI',14,'bold')).pack(anchor='w')
        from tkinter.scrolledtext import ScrolledText
        description=ScrolledText(self.right,height=14,wrap='word',font=('Microsoft YaHei UI',10))
        description.pack(fill='x',pady=8)
        description.insert('end',self.descriptions.get(title.split()[0],'参见手册对应章节。'))
        description.configure(state='disabled')
        self.fields=[]
        for label,default,choices in fields:
            row=ttk.Frame(self.right);row.pack(fill='x',pady=4)
            ttk.Label(row,text=label,width=30).pack(side='left')
            var=tk.StringVar(value=default)
            if choices and len(choices)==1:
                ttk.Label(row,text=default+'（固定）').pack(side='left')
            elif choices:
                ttk.Combobox(row,textvariable=var,values=choices,state='readonly',width=24).pack(side='left')
            else:ttk.Entry(row,textvariable=var,width=26).pack(side='left')
            self.fields.append(var)
        if title.startswith('6.5'):
            ttk.Label(self.right,text='点击执行时自动取电脑当前 UTC 时间，发送 POLCFGTIME。请确保系统时钟准确，误差需在 ±10 秒内。',wraplength=820).pack(anchor='w',pady=8)
        if title.startswith('6.') and cmd is None:
            ttk.Label(self.right,text='本节为手册流程说明。当前未实现服务登录、网络订阅或星历文件注入；不会自动联网或向模块写入星历。',wraplength=820,foreground='#9a5800').pack(anchor='w',pady=8)
        row=ttk.Frame(self.right);row.pack(fill='x',pady=12)
        if cmd:ttk.Button(row,text='查询' if cmd in ('$POLCFGREAD','$POLCFGPTSYS') else '执行设置',command=self.execute).pack(side='left')
        if reads:ttk.Button(row,text='读取设备当前配置',command=self.query).pack(side='left',padx=8)
        self.result=tk.StringVar(value=self.cache.get(index,'尚未读取 / 尚无应答'))
        ttk.Label(self.right,textvariable=self.result,wraplength=820,foreground='#075985').pack(anchor='w',pady=8)

    def send(self,commands,expected):
        if not self.app.connected:
            self.app.send_commands([]);return
        panels=getattr(getattr(self.app,'system_commands',None),'panels',[self])
        if any(panel.pending for panel in panels):
            messagebox.showinfo('等待设备应答','请等待当前操作返回或超时，再发送下一条命令。');return
        self.expected_sub=int(commands[0].split(',')[2]) if commands[0].startswith('$POLCFGREAD,') else 0
        self.pending=(self.index,expected,time.monotonic()+max(6,len(commands)*.3+4))
        self.cache[self.index]='已发送，等待设备应答；发送不代表设置生效。'
        self.result.set(self.cache[self.index]);self.app.send_commands(commands)
        self.after(500,self.check_timeout)

    def check_timeout(self):
        if not self.pending:return
        index,expected,deadline=self.pending
        if time.monotonic()>deadline:
            previous=self.cache.get(index,'')
            self.cache[index]+=('\n已收到通用应答；等待具体查询数据超时，当前配置值未验证。' if '设备通用应答' in previous else '\n应答超时（设备未返回全部预期结果）。')
            if self.index==index:self.result.set(self.cache[index])
            self.pending=None
        else:self.after(500,self.check_timeout)

    def query(self):
        ids=self.items[self.index][3]
        self.send([f'$POLCFGREAD,{n},0' for n in ids],set(ids))

    def execute(self):
        title,cmd,_,_=self.items[self.index]
        values=[v.get().strip() for v in self.fields]
        if cmd=='$POLCFGTIME':
            now=datetime.now(timezone.utc)
            values=[str(v) for v in (now.year,now.month,now.day,now.hour,now.minute,now.second)]
        if cmd=='$POLCFGMCNR' and (not values[0].isdigit() or not 5<=int(values[0])<=40):
            messagebox.showerror('参数错误','Mincnr 范围为 5–40 dB。');return
        if cmd=='$POLCFGRTCM' and values[1]=='0':values=['0','0','0']
        if cmd=='$POLCFGREAD':
            if any(not v.isdigit() or int(v)>0xffffffff for v in values):
                messagebox.showerror('参数错误','id 和 sub_id 必须是 uint32 整数。');return
        if cmd=='$POLCFGMSG':
            mode,mid,ctrl,rate,order=values
            values=[mode,mid,ctrl] if mode=='0' else [mode,rate] if mode=='1' else [mode,mid,rate,order]
            if mode=='1' and rate not in ('0','1','5','10','20') or mode=='2' and rate=='0':
                messagebox.showerror('参数错误','全局速率可选 0/1/5/10/20；单条速率不支持 0。');return
        if cmd in ('$POLCFGRESET','$POLCFGPRT','$POLCFGNAV','$POLCFGSAVE','$POLCFGSYS','$POLCFGSDEFT') or cmd=='$POLCFGMSG' and values[0]=='1':
            if not messagebox.askyesno(title,'该操作可能重启、改变通信参数或写入 Flash。波特率变更后需手动重新连接。是否执行？'):return
        command=','.join([cmd]+values)
        expected={int(values[0])} if cmd=='$POLCFGREAD' else {'SYS'} if cmd=='$POLCFGPTSYS' else {'VER'} if cmd=='$POLCFGPTVER' else {'AID'} if cmd=='$POLCFGMSG' and values==['0','14','1'] else {'ACK'}
        self.send([command],expected)

    def receive(self,line):
        if not self.pending:return
        index,expected,deadline=self.pending
        raw=line.split('*')[0].strip();fields=raw.split(',')
        text=None; token=None
        if fields[0]=='$READ_CFG' and len(fields)==4:
            try:
                key,sub=int(fields[1]),int(fields[2]);value=fields[3].strip()
                from nmea import checksum
                if '*' in line and checksum(line[1:line.rfind('*')])!=line.rsplit('*',1)[1].strip().upper():return
            except ValueError:return
            if key not in expected or sub!=self.expected_sub:return
            token=key;text=f'配置 id={key}，sub_id={sub}，当前值={value}'
        elif raw.startswith('$POSYS_BM:') and 'SYS' in expected:
            try:value=int(raw.split(':',1)[1],16)
            except ValueError:return
            token='SYS';text=f'当前星座频点掩码：0x{value:08X}'
        elif fields[0] in ('$POLRS','$FWVER','$HWVER','$POLARIS') and 'VER' in expected:
            token='VER';text='设备版本：'+', '.join(fields[1:])
        elif fields[0]=='$POAID' and 'AID' in expected and len(fields)>=7:
            try:
                masks=[int(v) for v in fields[1:7]]
                if any(not 0<=v<=0xffffffff for v in masks):return
                from nmea import checksum
                if '*' in line and checksum(line[1:line.rfind('*')])!=line.rsplit('*',1)[1].strip().upper():return
            except ValueError:return
            token='AID'
            text='星历收集：GPS %d 颗，BDS %d 颗，GLONASS %d 颗，Galileo %d 颗；系统掩码 0x%X' % (masks[0].bit_count(),masks[1].bit_count()+masks[2].bit_count(),masks[3].bit_count(),masks[4].bit_count(),masks[5])
        elif raw in ('$OK','$FAIL'):
            text='设备通用应答：'+raw+'（应答无命令 ID；不代表已回读当前设置）'
            if 'ACK' in expected:token='ACK'
        if text:
            previous=self.cache.get(index,'')
            if previous.startswith('已发送'):previous=''
            self.cache[index]=(previous+'\n'+text).strip()
            if self.index==index:self.result.set(self.cache[index])
            expected.discard(token)
            if not expected:self.pending=None
