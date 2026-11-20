"""Offline binary serial-log conversion using the monitor's CSV schema."""
import argparse
from collections import Counter
from datetime import datetime
from pathlib import Path
import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from nav_csv import export_plotjuggler, extract_rtcm
from ubx import decode, frame


def convert_log(source, directory, selected=('NAV-PVT', 'NAV-SAT'), progress=None):
    source = Path(source)
    directory = Path(directory)
    selected = set(selected)
    if not selected:
        raise ValueError('请至少选择一种 CSV 消息。')
    data = source.read_bytes()
    if not data:
        raise ValueError('日志为空。')
    rows = []
    counts = Counter()
    errors = 0
    offset = 0
    anchor = source.stat().st_mtime
    first_tow = previous_tow = None
    elapsed = 0
    # Scan UBX directly: binary RTCM payloads must not be interpreted as NMEA.
    while offset < len(data):
        start = data.find(b'\xb5\x62', offset)
        if start < 0 or start + 6 > len(data):
            break
        length = int.from_bytes(data[start + 4:start + 6], 'little')
        end = start + length + 8
        if end > len(data):
            errors += 1
            offset = start + 1
            continue
        raw = data[start:end]
        if frame(raw[2], raw[3], raw[6:-2]) != raw:
            errors += 1
            offset = start + 1
            continue
        offset = end
        try:
            decoded = decode(raw)
        except ValueError:
            errors += 1
            continue
        name = decoded['message']
        counts[name] += 1
        if name not in selected:
            continue
        tow = decoded['iTOW_ms']
        if first_tow is None:
            first_tow = tow
        elif previous_tow is not None:
            delta = tow - previous_tow
            if delta < -302400000:
                delta += 604800000
            elapsed += max(0, delta) / 1000
        previous_tow = tow
        stamp = anchor + elapsed
        row = {**decoded, 'message_type': name,
               'received_at': datetime.fromtimestamp(stamp).astimezone().isoformat(timespec='microseconds'),
               'frame_index': counts[name], 'raw_hex': raw.hex(' ').upper()}
        rows.extend([{**row, **signal} for signal in decoded['signals']] or [row]
                    if name == 'NAV-SAT' else [row])
        if progress and sum(counts.values()) % 200 == 0:
            progress(f'正在解析：{offset / len(data):.0%}，已找到 {sum(counts.values())} 帧 UBX')
    if not rows:
        raise ValueError('没有找到所选的有效 NAV-PVT / NAV-SAT 消息。请确认输入是二进制原始日志。')
    if progress:
        progress('正在校验 RTCM 并生成三个文件…')
    rtcm, rtcm_count = extract_rtcm(data)
    directory.mkdir(parents=True, exist_ok=True)
    stem = source.stem + '_converted'
    number = 0
    while True:
        base = stem + (f'_{number}' if number else '')
        paths = {ext: directory / (base + '.' + ext) for ext in ('csv', 'ubx', 'rtcm')}
        if not any(path.exists() for path in paths.values()):
            break
        number += 1
    created = []
    try:
        # Reserve outputs exclusively; never replace an earlier conversion.
        for path in paths.values():
            with path.open('xb'):
                pass
            created.append(path)
        csv_count = export_plotjuggler(paths['csv'], rows)
        paths['ubx'].write_bytes(data)
        paths['rtcm'].write_bytes(rtcm)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return dict(paths=paths, counts=dict(counts), csv_frames=csv_count,
                rtcm_frames=rtcm_count, rtcm_bytes=len(rtcm), raw_bytes=len(data), errors=errors)


class LogConverter(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('GNSS 日志离线转换 — CSV / RTCM / UBX')
        self.geometry('850x590')
        self.minsize(720, 500)
        self.events = queue.Queue()
        self.busy = False
        self.source = tk.StringVar()
        self.directory = tk.StringVar()
        self.pvt = tk.BooleanVar(value=True)
        self.sat = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value='请选择串口记录仪保存的二进制 .log 文件。')
        body = ttk.Frame(self, padding=20)
        body.pack(fill='both', expand=True)
        body.columnconfigure(1, weight=1)
        ttk.Label(body, text='GNSS 原始日志转换', font=('Microsoft YaHei UI', 17, 'bold')).grid(row=0, column=0, columnspan=3, sticky='w', pady=(0, 20))
        for row, title, var, command in ((1, '输入日志', self.source, self.choose_source),
                                         (2, '输出目录', self.directory, self.choose_directory)):
            ttk.Label(body, text=title).grid(row=row, column=0, padx=(0, 10), pady=8)
            ttk.Entry(body, textvariable=var).grid(row=row, column=1, sticky='ew')
            ttk.Button(body, text='浏览…', command=command).grid(row=row, column=2, padx=(10, 0))
        options = ttk.Frame(body)
        options.grid(row=3, column=0, columnspan=3, sticky='w', pady=12)
        ttk.Label(options, text='CSV 消息：').pack(side='left')
        ttk.Checkbutton(options, text='NAV-PVT（定位 / 速度）', variable=self.pvt).pack(side='left', padx=8)
        ttk.Checkbutton(options, text='NAV-SAT（卫星）', variable=self.sat).pack(side='left', padx=8)
        ttk.Label(body, text='CSV 使用与 app.py 相同的 PlotJuggler pvt/、sat/ 字段。\n'
                  '日志没有主机接收时间：timestamp 以文件修改时间为参考，按 iTOW 相对间隔生成；\n'
                  '不生成 host_rx_timestamp / processing_delay_ms。UBX 文件完整保留原始流。',
                  wraplength=760, foreground='#555555').grid(row=4, column=0, columnspan=3, sticky='w', pady=8)
        actions = ttk.Frame(body)
        actions.grid(row=5, column=0, columnspan=3, sticky='w', pady=12)
        self.start_button = ttk.Button(actions, text='开始解析并导出', command=self.start)
        self.start_button.pack(side='left')
        ttk.Button(actions, text='打开输出文件夹', command=self.open_directory).pack(side='left', padx=12)
        self.bar = ttk.Progressbar(body, mode='indeterminate')
        self.bar.grid(row=6, column=0, columnspan=3, sticky='ew')
        ttk.Label(body, textvariable=self.status, wraplength=760).grid(row=7, column=0, columnspan=3, sticky='w', pady=8)
        self.result = tk.Text(body, height=10, wrap='word', state='disabled')
        self.result.grid(row=8, column=0, columnspan=3, sticky='nsew')
        body.rowconfigure(8, weight=1)
        self.after(100, self.poll)
        self.protocol('WM_DELETE_WINDOW', self.close)

    def choose_source(self):
        path = filedialog.askopenfilename(title='选择原始串口日志', filetypes=[('GNSS 原始数据', '*.log *.ubx *.bin'), ('所有文件', '*.*')])
        if path:
            self.source.set(path)
            self.directory.set(str(Path(path).parent / 'converted'))

    def choose_directory(self):
        path = filedialog.askdirectory(title='选择输出目录')
        if path:
            self.directory.set(path)

    def open_directory(self):
        path = Path(self.directory.get())
        if self.directory.get() and path.is_dir():
            os.startfile(str(path))

    def start(self):
        if self.busy:
            return
        if not Path(self.source.get()).is_file() or not self.directory.get():
            messagebox.showerror('无法开始', '请选择有效的输入日志和输出目录。')
            return
        selected = [name for name, var in (('NAV-PVT', self.pvt), ('NAV-SAT', self.sat)) if var.get()]
        if not selected:
            messagebox.showerror('无法开始', '请至少选择一种 CSV 消息。')
            return
        source, directory = self.source.get(), self.directory.get()
        self.busy = True
        self.start_button.state(['disabled'])
        self.bar.start()
        self.status.set('正在读取日志…')
        def work():
            try:
                result = convert_log(source, directory, selected, lambda value: self.events.put(('progress', value)))
                self.events.put(('done', result))
            except Exception as exc:
                self.events.put(('error', str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == 'progress':
                self.status.set(value)
                continue
            self.busy = False
            self.bar.stop()
            self.start_button.state(['!disabled'])
            if kind == 'error':
                self.status.set('转换失败。')
                messagebox.showerror('转换失败', value)
            else:
                self.status.set('转换完成，三个文件已保存。')
                text = (f"原始数据：{value['raw_bytes']:,} 字节\nCSV：{value['csv_frames']} 帧\n"
                        f"UBX 消息统计：{value['counts']}\n"
                        f"RTCM：{value['rtcm_frames']} 帧 / {value['rtcm_bytes']:,} 字节\n"
                        f"无效或不完整 UBX 候选：{value['errors']}\n\n" +
                        '\n'.join(str(path) for path in value['paths'].values()))
                self.result.configure(state='normal')
                self.result.delete('1.0', 'end')
                self.result.insert('1.0', text)
                self.result.configure(state='disabled')
        self.after(100, self.poll)

    def close(self):
        if self.busy:
            messagebox.showinfo('正在转换', '请等待转换完成后关闭窗口。')
        else:
            self.destroy()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', nargs='?', help='不指定时打开 GUI')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.source:
        print(convert_log(args.source, args.output or Path(args.source).parent / 'converted'))
    else:
        LogConverter().mainloop()
