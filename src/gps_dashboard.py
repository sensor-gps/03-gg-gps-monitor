"""Offline UBX dashboard inspired by classic GNSS monitoring layouts."""
from collections import deque
import math
import time
import tkinter as tk
from tkinter import ttk

SYSTEMS={0:('G','GPS','#2878cf'),1:('S','SBAS','#ba8626'),2:('E','Galileo','#a45ac9'),3:('C','北斗','#e26353'),4:('I','IMES','#687b8f'),5:('J','QZSS','#26a69a'),6:('R','GLONASS','#63a34b')}


class GPSDashboard(ttk.Frame):
    def __init__(self,parent):
        super().__init__(parent,padding=6);self.pack(fill='both',expand=True)
        self.pvt=None;self.sats=[];self.pvt_time=None;self.sat_time=None;self.track=deque(maxlen=2000);self.origin=None
        toolbar=ttk.Frame(self);toolbar.pack(fill='x',pady=(0,6))
        ttk.Button(toolbar,text='清空轨迹 / 重设原点',command=self.clear_track).pack(side='right')
        self.age=tk.StringVar(value='等待 NAV-PVT / NAV-SAT')
        ttk.Label(toolbar,textvariable=self.age).pack(side='right',padx=14)
        grid=ttk.Frame(self);grid.pack(fill='both',expand=True)
        for col in (0,1):grid.columnconfigure(col,weight=1)
        for row in (0,1):grid.rowconfigure(row,weight=1)
        summary=ttk.LabelFrame(grid,text='定位信息 · NAV-PVT',padding=8);summary.grid(row=0,column=0,sticky='nsew',padx=4,pady=4)
        self.values={}
        fields=[('fix','定位状态'),('utc','UTC 时间'),('lat','纬度 / °'),('lon','经度 / °'),('alt','海拔 / m'),('speed','地速 / km/h'),('heading','航向 / °'),('accuracy','水平 / 垂直精度 m'),('dop','pDOP'),('sat','解算卫星数')]
        for i,(key,label) in enumerate(fields):
            ttk.Label(summary,text=label).grid(row=i,column=0,sticky='w',pady=2)
            self.values[key]=tk.StringVar(value='—')
            ttk.Label(summary,textvariable=self.values[key],foreground='#124a78',font=('Microsoft YaHei UI',10,'bold')).grid(row=i,column=1,sticky='w',padx=18)
        self.sky=self.canvas(grid,'卫星天空图 · NAV-SAT（北向上，东向右）',0,1)
        self.signal=self.canvas(grid,'卫星信号 · C/N₀ dB-Hz（实色：参与解算；灰色：未参与）',1,0)
        self.path=self.canvas(grid,'位置偏移 · 局部东 / 北坐标（m，非在线地图）',1,1)
        ttk.Label(self,text='   '.join(f'{v[0]} {v[1]}' for v in SYSTEMS.values())+'   |   定位超过 5 秒、卫星超过 10 秒未更新时显示过期。').pack(anchor='w',pady=3)

    def canvas(self,parent,title,row,col):
        box=ttk.LabelFrame(parent,text=title,padding=3);box.grid(row=row,column=col,sticky='nsew',padx=4,pady=4)
        c=tk.Canvas(box,background='#f7fafc',height=220,width=360,highlightthickness=0);c.pack(fill='both',expand=True)
        c.bind('<Configure>',lambda event:self.render())
        return c

    def clear_track(self):
        self.track.clear();self.origin=None;self.render()

    def reset(self):
        self.pvt=None;self.sats=[];self.pvt_time=None;self.sat_time=None
        self.clear_track()

    def receive(self,data):
        now=time.monotonic()
        if data.get('message')=='NAV-PVT':
            self.pvt=data;self.pvt_time=now
            if data.get('fix_valid') and data.get('fix_type',0) in (2,3,4):
                lat,lon=data['latitude'],data['longitude']
                if self.origin is None:self.origin=(lat,lon)
                # Short-range tangent-plane view, wrapping longitude across the date line.
                east=math.radians((lon-self.origin[1]+180)%360-180)*6371000*math.cos(math.radians(self.origin[0]))
                north=math.radians(lat-self.origin[0])*6371000
                self.track.append((east,north))
        elif data.get('message')=='NAV-SAT':self.sats=data['signals'];self.sat_time=now

    def render(self):
        now=time.monotonic();fresh=self.pvt_time is not None and now-self.pvt_time<=5
        satfresh=self.sat_time is not None and now-self.sat_time<=10
        self.age.set(('PVT %.1f s'%(now-self.pvt_time) if self.pvt_time else 'PVT 未收到')+' / '+('SAT %.1f s'%(now-self.sat_time) if self.sat_time else 'SAT 未收到'))
        d=self.pvt
        valid=False
        for value in self.values.values():value.set('—')
        if d:
            valid=fresh and d.get('fix_valid') and d.get('fix_type') in (2,3,4)
            self.values['fix'].set('数据过期' if not fresh else {0:'无定位',1:'仅航位推算',2:'2D 定位',3:'3D 定位',4:'GNSS + 航位推算',5:'仅时间'}.get(d['fix_type'],'未知')+(' / 有效' if valid else ' / 无有效位置'))
            self.values['utc'].set(d['UTC'] if fresh and d.get('time_valid') else '时间未确认 / 过期')
            if valid:
                for key,field,digits in [('lat','latitude',7),('lon','longitude',7),('alt','MSL_m',2),('heading','heading_deg',2),('dop','pDOP',2)]:self.values[key].set(f'{d[field]:.{digits}f}')
                self.values['speed'].set(f'{d["speed_m_s"]*3.6:.2f}')
                self.values['accuracy'].set(f'{d["hAcc_m"]:.2f} / {d["vAcc_m"]:.2f}')
            self.values['sat'].set(str(d['satellites']) if fresh else '—')
        sats=self.sats if satfresh else []
        c=self.sky;c.delete('all');w=max(c.winfo_width(),200);h=max(c.winfo_height(),160);x=w/2;y=h/2;r=max(30,min(w,h)/2-25)
        for el in (0,30,60):
            radius=r*(90-el)/90;c.create_oval(x-radius,y-radius,x+radius,y+radius,outline='#b5c8d8');c.create_text(x+4,y-radius+9,text=f'{el}°',fill='#8095a8')
        for title,dx,dy in [('N',0,-1),('E',1,0),('S',0,1),('W',-1,0)]:c.create_text(x+dx*(r+12),y+dy*(r+12),text=title)
        for s in sats:
            if not 0<=s['elevation']<=90:continue
            prefix,_,color=SYSTEMS.get(s['gnss'],('?', '', '#687b8f'));rad=r*(90-s['elevation'])/90;a=math.radians(s['azimuth']);sx=x+rad*math.sin(a);sy=y-rad*math.cos(a)
            c.create_oval(sx-6,sy-6,sx+6,sy+6,fill=color if s['used'] else '#b5bdc5',outline=color)
            c.create_text(sx,sy-13,text=f'{prefix}{s["sv"]:02}',fill=color)
        if not sats:c.create_text(x,y,text='等待卫星数据' if self.sat_time is None else '卫星数据过期')
        c=self.signal;c.delete('all');w=max(c.winfo_width(),200);h=max(c.winfo_height(),160);base=h-35;top=22
        for level in (0,20,40,60):
            yy=base-(base-top)*level/60;c.create_line(30,yy,w-10,yy,fill='#dbe4ec');c.create_text(14,yy,text=str(level))
        ordered=sorted(sats,key=lambda s:(s['gnss'],s['sv']))
        # Scroll all satellites horizontally rather than silently dropping crowded channels.
        cw=max(w,len(ordered)*29+45);c.configure(scrollregion=(0,0,cw,h))
        for i,s in enumerate(ordered):
            prefix,_,color=SYSTEMS.get(s['gnss'],('?', '', '#687b8f'));bx=35+i*29;bh=(base-top)*min(s['cn0'],60)/60
            c.create_rectangle(bx,base-bh,bx+20,base,fill=color if s['used'] else '#b5bdc5',outline='')
            c.create_text(bx+10,base-bh-8,text=str(s['cn0']),font=('Arial',8));c.create_text(bx+10,base+12,text=f'{prefix}{s["sv"]:02}',font=('Arial',8))
        if not hasattr(self,'signal_scroll'):
            self.signal_scroll=ttk.Scrollbar(c.master,orient='horizontal',command=c.xview);self.signal_scroll.pack(fill='x');c.configure(xscrollcommand=self.signal_scroll.set)
        c=self.path;c.delete('all');w=max(c.winfo_width(),200);h=max(c.winfo_height(),160);cx=w/2;cy=h/2
        c.create_line(20,cy,w-20,cy,fill='#bed0df');c.create_line(cx,20,cx,h-20,fill='#bed0df');c.create_text(w-20,cy-12,text='E');c.create_text(cx+12,15,text='N')
        if self.track:
            extent=max(5,max(max(abs(e),abs(n)) for e,n in self.track)*1.15);scale=(min(w,h)/2-35)/extent
            points=[v for e,n in self.track for v in (cx+e*scale,cy-n*scale)]
            if len(points)>2:c.create_line(*points,fill='#3183c8',width=2)
            px,py=points[-2:];c.create_oval(px-4,py-4,px+4,py+4,fill='#15a37a' if valid else '#aaa',outline='')
            c.create_text(12,h-14,anchor='w',text=f'半轴 ±{extent:.1f} m · {len(self.track)} 点 · '+('有效位置' if valid else '历史轨迹'))
        else:c.create_text(cx,cy+20,text='等待有效定位后建立轨迹原点')
