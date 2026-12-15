"""HMI del reactor. Python 3.12 y pyserial 3.5 (pip install pyserial)."""
from PIL import Image, ImageTk
import csv
import json
import re
import math
import queue
import serial
from serial.tools import list_ports
import time
import tkinter as tk
from tempfile import TemporaryDirectory
from tendencias import Trend
from datetime import datetime
from pathlib import Path
from threading import Event, Thread
from tkinter import filedialog, messagebox, ttk

SIGNALS = ("TT2_C", "TT1_C", "AT_ppm", "FCV_pct")
NAMES = ("Chaqueta · TT2", "Reactor · TT1", "Concentración · AT", "Apertura · FCV")
UNITS = ("°C", "°C", "ppm", "%")
COLORS = ("#167d82", "#3a66ae", "#96512e", "#745597")
OUTPUTS = ("SV2", "PP1", "PP2")
OUTPUT_NAMES = ("SV2 · Llenado reactivo", "PP1 · Retorno reactivo", "PP2 · Bombeo de recirculación de agua caliente")
OUTPUT_PROTOCOL = "set_output_v1"
SP = ("SP_TT2_C", "SP_TT1_C", "SP_AT_ppm")
LOOP_LIMITS = ((20, 55), (20, 50), (380, 800))
LOOP_DEFAULTS = (35., 35., 424.885)
FIELDS = ("fecha_local", "sesion", "tiempo_s", "fuente", "modo", "fase", *SIGNALS, *SP, *OUTPUTS)
MANUAL = "Manual"
AUTO = "Automático"
USB = "Puerto USB"
BAUD_RATES = (9600, 19200, 38400, 57600, 115200, 230400)
GAINS = ((2, .05, 0), (.5, .01, 0), (.01, .001, 0))


def number(value, lo, hi):
    value = float(str(value).replace(",", "."))
    if not math.isfinite(value) or not lo <= value <= hi:
        raise ValueError(f"Valor fuera del intervalo {lo:g} a {hi:g}.")
    return value


def decode_sample(line):
    obj = json.loads(line)
    limits = ((-273.15, 1000), (-273.15, 1000), (-math.inf, math.inf), (0, 100))
    sample = {k: number(obj[k], *limit) for k, limit in zip(SIGNALS, limits)}
    if obj.get("TDS_V") is not None:
        sample["TDS_V"] = number(obj["TDS_V"], 0, 10)
    for key in OUTPUTS:
        if key in obj and obj[key] in (0, 1):
            sample[key] = int(obj[key])
    for key in SP:
        if obj.get(key) is not None:
            sample[key] = number(obj[key], -273.15, 1e7)
    plc_mode = {"manual": MANUAL, "cascade": AUTO}.get(obj.get("mode"))
    return sample, obj.get("output_protocol") == OUTPUT_PROTOCOL, obj.get("control_protocol") == "cascade_v1", plc_mode, obj.get("loop_protocol"), obj.get("manual_protocol") == "fcv_v1"


# Formato emitido por imprimirTelemetriaLinea() en control.ino.
VAL = r"([-+]?\d+(?:\.\d+)?)"
TEMPERATURA = VAL + r" C(?: \(SP=" + VAL + r"\))?"
LINEA_PLC = re.compile(
    r"\[(MANUAL|CASCADA)\]\s+AT\((?:TT1|I0\.10)\)=" + VAL + r" \(SP=" + VAL +
    r"\) \| TT1\(I0\.12\)=" + TEMPERATURA +
    r" \| TT2\(I0\.11\)=" + TEMPERATURA +
    r" \| FCV\(A0\.5\)=" + VAL + r" % \(" + VAL + r" V\)"
)


def native_sample(line):
    line, separator, outputs = line.partition(" | SV2=")
    states = re.fullmatch(r"([01]) PP1=([01]) PP2=([01])", outputs) if separator else None
    if separator and not states:
        return None
    line, _, voltage = line.partition(" | TDS_V=")
    match = LINEA_PLC.fullmatch(line)
    if not match:
        return None
    mode, at, sp_at, reactor, sp_reactor, jacket, sp_jacket, valve, _ = match.groups()
    data = dict(zip(SIGNALS, map(float, (jacket, reactor, at, valve))))
    if voltage:
        data["TDS_V"] = number(voltage, 0, 10)
    elif "AT(I0.10)" in line:
        # Firmware anterior: reconstruir el voltaje desde su lectura lineal sin limitar.
        data["TDS_V"] = max(0., (data["AT_ppm"] + 93.35) / 576.99)
    auto = mode == "CASCADA"
    if auto:
        if sp_jacket is None or sp_reactor is None:
            return None
        data.update(zip(SP, map(float, (sp_jacket, sp_reactor, sp_at))))
    if states:
        data.update(zip(OUTPUTS, map(int, states.groups())))
    return data, bool(states), True, AUTO if auto else MANUAL, "cascade_pid_v1", True


def native_command(payload):
    cmd = payload["cmd"]
    if cmd == "set_output" and payload["output"] in OUTPUTS and payload["value"] in (0, 1):
        return f"out {payload['output']} {payload['value']}"
    if cmd == "set_mode":
        return "c" if payload["mode"] == "cascade" else "m"
    if cmd == "set_fcv":
        return str(payload["FCV_pct"])
    if cmd == "set_target":
        return f"sp {payload['SP_AT_ppm']}"
    if cmd == "set_pid":
        level = SP.index(payload["reference"]) + 1
        line = f"pid {level} {payload['kp']:.8g} {payload['ki']:.8g} {payload['kd']:.8g}"
        if "value" in payload:
            line += f"\nsp {payload['value']}"
        return line
    raise ValueError("Orden incompatible con control.ino")


def receive(port, baud, events, stop, commands):
    """Recibe telemetría USB serie en formato JSONL, con encuadre 8N1."""
    try:
        with serial.Serial(port, baudrate=baud, timeout=.15, write_timeout=.5) as link:
            native = False
            pending = b""
            while not stop.is_set():
                try:
                    payload, deadline = commands.get_nowait()
                except queue.Empty:
                    pass
                else:
                    if time.monotonic() < deadline and not stop.is_set():
                        wire = native_command(payload) if native else json.dumps(payload)
                        link.write((wire + "\n").encode("ascii"))
                block = link.read(min(4096, link.in_waiting or 1))
                if not block:
                    continue
                pending += block
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    if len(line) > 8192:
                        raise ValueError("Trama demasiado larga.")
                    line = line.strip()
                    if line.startswith(b"{"):
                        sample = decode_sample(line)
                        native = False
                    else:
                        sample = native_sample(line.decode("ascii", errors="replace"))
                        if sample is None:
                            if line.startswith(b"Error:"):
                                events.put_nowait(("notice", line.decode("ascii", errors="replace")))
                            continue
                        native = True
                    events.put_nowait(("sample", time.monotonic(), *sample))
                if len(pending) > 8192:
                    raise ValueError("Se esperaba una trama JSON por línea.")
    except (OSError, ValueError, KeyError, TypeError, queue.Full) as exc:
        if not stop.is_set():
            while not stop.is_set():
                try:
                    events.put(("error", str(exc) or "Cola de recepción llena."), timeout=.2)
                    break
                except queue.Full:
                    continue


EXPORT_KEYS = ("fecha_local", "tiempo_s", *SIGNALS[:3], *SP, "error_TT2", "error_TT1",
               "error_AT", "FCV_pct", *OUTPUTS, "sesion", "fuente", "modo", "fase")
HEADINGS = ("Fecha y hora local", "Tiempo (s)", "TT2 chaqueta (°C)", "TT1 reactor (°C)",
            "AT concentración (ppm)", "SP TT2 (°C)", "SP TT1 (°C)", "SP AT (ppm)",
            "Error TT2 (°C)", "Error TT1 (°C)", "Error AT (ppm)", "Apertura FCV (%)",
            *OUTPUTS, "Sesión", "Fuente", "Modo", "Fase")


def export_values(row):
    values = dict(row)
    for pv, sp, error in zip(SIGNALS, SP, ("error_TT2", "error_TT1", "error_AT")):
        if row.get(sp) is not None and row.get(pv) is not None:
            values[error] = round(row[sp] - row[pv], 5)
    return [values.get(key) for key in EXPORT_KEYS]


def csv_separators():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\International") as key:
            delimiter = winreg.QueryValueEx(key, "sList")[0]
            decimal = winreg.QueryValueEx(key, "sDecimal")[0]
        if len(delimiter) == 1 and delimiter != decimal:
            return delimiter, decimal
    except (ImportError, OSError):
        pass
    return ",", "."


def export_csv(path, rows):
    delimiter, decimal = csv_separators()
    with open(path, "w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file, delimiter=delimiter)
        writer.writerow(HEADINGS)
        for row in rows:
            writer.writerow([str(v).replace(".", decimal) if isinstance(v, float) else v
                             for v in export_values(row)])


def export_excel(path, rows):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo

    book = Workbook()
    full = book.active
    full.title = "Registro reactor"
    identification = book.create_sheet("Identificación")
    for sheet, headings in ((full, HEADINGS[:12]), (identification, HEADINGS[:5])):
        sheet.append(headings)
        for cell in sheet[1]:
            cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="204F75")
        sheet.row_dimensions[1].height = 23
        for i, heading in enumerate(headings, 1):
            width = max(len(heading) + 6, 10)
            if EXPORT_KEYS[i-1] == "fecha_local":
                width = 35
            elif EXPORT_KEYS[i-1] in ("fuente", "modo", "fase"):
                width = max(width, 23)
            sheet.column_dimensions[get_column_letter(i)].width = width
    for row in rows:
        values = export_values(row)
        full.append(values[:12])
        identification.append(values[:5])
    for sheet, table_name in ((full, "RegistroReactor"), (identification, "DatosIdentificacion")):
        table = Table(displayName=table_name, ref=sheet.dimensions)
        table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True,
                                             showColumnStripes=False)
        sheet.add_table(table)
        sheet.freeze_panes = "B2"
    book.save(path)


class HMI:
    def __init__(self, root):
        self.root = root
        root.title("Planta reactor | Laboratorio de Control")
        root.geometry("1050x720")
        root.minsize(840, 610)
        self.manual_support = False
        self.running = self.recording = False
        self.session = self.saved = 0
        self.rows = []
        self.history = []
        self.mode = tk.StringVar(value=MANUAL)
        self.status = tk.StringVar(value="En espera")
        self.stop_event = Event()
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background="#f3f5f6")
        style.configure("TLabel", background="#f3f5f6", foreground="#213c47", font=("Segoe UI", 10))
        style.configure("TButton", padding=(9, 5))
        style.configure("TNotebook.Tab", padding=(16, 7))
        header = tk.Frame(root, bg="#173947")
        header.pack(fill="x")
        tk.Label(header, text="Planta reactor", bg="#173947", fg="white", font=("Segoe UI", 20, "bold")).pack(side="left", padx=16, pady=8)
        tk.Label(header, textvariable=self.status, bg="#173947", fg="#bde6dd", font=("Segoe UI", 11)).pack(side="right", padx=16)
        bar = ttk.Frame(root, padding=8)
        bar.pack(fill="x")
        ttk.Label(bar, text="Puerto USB").pack(side="left", padx=(6, 2))
        self.port = ttk.Combobox(bar, width=9, state="readonly")
        self.port.pack(side="left")
        self.refresh = ttk.Button(bar, text="Actualizar", command=self.refresh_ports)
        self.refresh.pack(side="left", padx=3)
        ttk.Label(bar, text="Baudios").pack(side="left", padx=(4, 2))
        self.baud = ttk.Combobox(bar, values=BAUD_RATES, state="readonly", width=7)
        self.baud.set("115200")
        self.baud.pack(side="left")
        self.usb_paused = False
        self.usb_button = ttk.Button(bar, text="Desconectar USB", command=self.toggle_usb)
        self.usb_button.pack(side="left", padx=3)
        self.reader = None
        self.next_scan = 0.
        self.retry_after = 0.
        self.preferred_port = ""
        self.loop_support = False
        self.can_control = False
        self.plc_mode = None
        self.plc_label = tk.StringVar()
        ttk.Label(bar, text="Modo").pack(side="left", padx=(10, 3))
        self.mode_box = ttk.Combobox(bar, textvariable=self.mode, values=(MANUAL, AUTO), state="readonly", width=19)
        self.mode_box.pack(side="left", padx=5)
        self.mode_box.bind("<<ComboboxSelected>>", self.change_mode)
        for box in (self.port, self.baud):
            box.bind("<<ComboboxSelected>>", self.change_connection)
        ttk.Label(bar, textvariable=self.plc_label).pack(side="left", padx=5)
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, padx=10)
        op = self.tab("Operación")
        tune = self.tab("Asignación de ganancias PID")
        help_tab = self.tab("Ayuda")
        self.values = []
        cards = ttk.Frame(op)
        cards.pack(fill="x")
        for i, (name, unit) in enumerate(zip(NAMES, UNITS)):
            card = tk.Frame(cards, bg="white", padx=5, pady=1, highlightbackground="#d3dfe1", highlightthickness=1)
            card.pack(side="left", fill="x", expand=True, padx=3)
            tk.Label(card, text=name, bg="white", fg="#345360").pack(side="left")
            var = tk.StringVar(value="— " + unit)
            tk.Label(card, textvariable=var, bg="white", fg=COLORS[i], font=("Segoe UI", 12, "bold")).pack(side="right", padx=2)
            self.values.append(var)
        panel = ttk.Frame(op, padding=(0, 2))
        panel.pack(fill="x")
        self.command_label = ttk.Label(panel)
        self.command_label.pack(side="left")
        self.command = self.entry(panel, "0", 8)
        self.apply = ttk.Button(panel, text="Aplicar", command=self.apply_value)
        self.apply.pack(side="left")
        self.empty_voltage = 0.
        ttk.Label(panel, text="  Umbral de vacío (V)").pack(side="left")
        self.empty_entry = self.entry(panel, "0.0000", 7)
        ttk.Button(panel, text="Aplicar umbral", command=self.apply_empty_threshold).pack(side="left")
        self.voltage_label = ttk.Label(panel, text="TDS —")
        self.voltage_label.pack(side="left", padx=6)
        direct = ttk.LabelFrame(op, text="Actuadores discretos", padding=(3, 0))
        direct.pack(before=panel, fill="x")
        self.switches = {}
        self.usb_states = {}
        self.pending_outputs = {}
        self.writable = False
        style.configure("Compact.TButton", padding=(3, 1), font=("Segoe UI", 9))
        for column, (key, label) in enumerate(zip(OUTPUTS, OUTPUT_NAMES)):
            direct.columnconfigure(column, weight=1)
            group = ttk.Frame(direct)
            group.grid(row=0, column=column, sticky="n", padx=2)
            ttk.Label(group, text=label, font=("Segoe UI", 9)).grid(row=0, column=0, columnspan=3)
            buttons = []
            for state, text in enumerate(("OFF", "ON")):
                button = ttk.Button(group, text=text, width=4, style="Compact.TButton",
                                    command=lambda k=key,v=state: self.set_output(k,v))
                button.grid(row=1, column=state, padx=1)
                buttons.append(button)
            indicator = ttk.Label(group, font=("Segoe UI", 8))
            indicator.grid(row=1, column=2, padx=2)
            self.switches[key] = (buttons, indicator)
        grid = ttk.Frame(op)
        grid.pack(fill="both", expand=True, pady=(5,0))
        self.trends = []
        for i,key in enumerate(SIGNALS):
            trend = Trend(grid, NAMES[i], UNITS[i], key, SP[i] if i < 3 else None, COLORS[i], self.history)
            trend.frame.grid(row=i//2, column=i%2, sticky="nsew", padx=2, pady=2)
            grid.columnconfigure(i%2, weight=1, uniform="chart")
            grid.rowconfigure(i//2, weight=1, uniform="chart")
            self.trends.append(trend)
        self.gain_entries = []
        self.sp_buttons, self.loop_readouts = [], []
        forms = ttk.Frame(tune)
        forms.pack(side="left", anchor="n", padx=(0,8))
        self.diagram = tk.Canvas(tune, width=200, bg="white", highlightthickness=0)
        self.diagram.pack(side="right", fill="both", expand=True)
        self.diagram_source = Image.open(Path(__file__).with_name("cascada.png")).convert("RGB")
        self.active_loop = None
        self.diagram.bind("<Configure>", self.draw_diagram)
        self.diagram.bind("<Button-1>", lambda _: self.diagram.focus_set())
        self.tabs.bind("<<NotebookTabChanged>>", lambda _: self.highlight(None))
        for r, (name, gains) in enumerate(zip(("PI 1 · Chaqueta", "PI 2 · Reactor", "PID 3 · Concentración"), GAINS)):
            box = ttk.LabelFrame(forms, text=name, padding=6)
            box.pack(fill="x", pady=3)
            setting = ttk.Frame(box)
            setting.pack(fill="x")
            if r == 2:
                ttk.Label(setting, text="Referencia (ppm)").pack(side="left")
                self.external_sp = self.entry(setting, str(LOOP_DEFAULTS[r]), 7)
                self.bind_highlight(self.external_sp, "referencia")
            else:
                origin = ("PI 2", "PID 3")[r]
                ttk.Label(setting, text=f"Referencia desde {origin} (°C)").pack(side="left")
            btn = ttk.Button(setting, text="Aplicar SP y ganancias", command=lambda i=r: self.apply_loop(i))
            btn.pack(side="left", padx=5)
            self.sp_buttons.append(btn)
            readout = ttk.Label(box, text="Esperando lectura")
            readout.pack(anchor="w", pady=2)
            self.loop_readouts.append(readout)
            gains_bar = ttk.Frame(box)
            gains_bar.pack(fill="x", pady=(5, 0))
            entries = []
            out, inp = ("%", "°C", "°C")[r], UNITS[r]
            labels = (f"Kp ({out}/{inp})", f"Ki ({out}/({inp}·s))", f"Kd ({out}·s/{inp})")
            for label, val in zip(labels, gains if r == 2 else gains[:2]):
                ttk.Label(gains_bar, text=label).pack(side="left")
                entry = self.entry(gains_bar, str(val), 5)
                self.bind_highlight(entry, r)
                entries.append(entry)
            self.gain_entries.append(entries)
        ttk.Label(help_tab, justify="left", wraplength=760, text=HELP).pack(anchor="nw", padx=12, pady=10)
        foot = ttk.Frame(root, padding=9)
        foot.pack(fill="x")
        self.lamp = tk.Label(foot, text="●", font=("Segoe UI", 16))
        self.lamp.pack(side="left")
        self.rec = ttk.Button(foot, text="Iniciar registro", command=self.record)
        self.rec.pack(side="left")
        ttk.Button(foot, text="Exportar CSV + Excel…", command=self.export).pack(side="left", padx=6)
        ttk.Button(foot, text="Limpiar muestras", command=self.clear_samples).pack(side="left")
        self.count = ttk.Label(foot, text="0 muestras")
        self.count.pack(side="left", padx=6)
        self.controls()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self.poll)

    def bind_highlight(self, entry, index):
        entry.bind("<FocusIn>", lambda _: self.highlight(index))
        entry.bind("<FocusOut>", lambda _: self.highlight(None))
        entry.bind("<Return>", lambda _: self.diagram.focus_set())

    def highlight(self, index):
        self.active_loop = index
        self.diagram.delete("highlight")
        if index is not None and hasattr(self, "diagram_bounds"):
            x, y, w, h = self.diagram_bounds
            if index == "referencia":
                left, right = 14, 78
                color = "#96512e"
            else:
                left, right = ((579,637),(373,432),(198,258))[index]
                color = COLORS[index]
            self.diagram.create_rectangle(x+w*left/1753, y+h*94/347, x+w*right/1753,
                                          y+h*166/347, outline=color, width=3, tags="highlight")

    def draw_diagram(self, event):
        sw, sh = self.diagram_source.size
        title_height = 52
        scale = min(event.width/sw, max(1, event.height-title_height)/sh)
        w, h = max(1,round(sw*scale)), max(1,round(sh*scale))
        x, y = (event.width-w)//2, (event.height-h+title_height)//2
        self.diagram_bounds = x,y,w,h
        self.diagram_photo = ImageTk.PhotoImage(self.diagram_source.resize((w,h), Image.Resampling.LANCZOS))
        self.diagram.delete("all")
        self.diagram.create_text(event.width/2, 3, anchor="n", text="Diagrama de lazo de control",
                                 font=("Segoe UI", 19, "bold"), fill="#213c47")
        self.diagram.create_image(x,y,anchor="nw",image=self.diagram_photo)
        self.highlight(self.active_loop)

    @staticmethod
    def entry(parent, value, width):
        widget = ttk.Entry(parent, width=width)
        widget.insert(0, value)
        widget.pack(side="left", padx=4)
        return widget

    def tab(self, name):
        tab = ttk.Frame(self.tabs, padding=9)
        self.tabs.add(tab, text=name)
        return tab

    def toggle_usb(self):
        self.usb_paused = not self.usb_paused
        if self.usb_paused:
            self.end("USB desconectado por el operador")
        else:
            self.retry_after = 0.
            self.refresh_ports()
        self.controls()

    def refresh_ports(self):
        self.next_scan = time.monotonic() + 2
        if self.usb_paused:
            return
        try:
            ports = sorted(list_ports.comports())
        except OSError as exc:
            self.status.set(f"Error al buscar puertos · {exc}")
            return
        names = [entry.device for entry in ports]
        self.port.configure(values=names)
        if self.preferred_port:
            chosen = self.preferred_port if self.preferred_port in names else ""
        else:
            candidates = [entry.device for entry in ports if entry.vid is not None]
            chosen = candidates[0] if len(candidates) == 1 else ""
        self.port.set(chosen)
        if not chosen:
            if self.running:
                self.end("USB desconectado")
            self.status.set("Esperando " + self.preferred_port if self.preferred_port else
                            ("Seleccione el COM del reactor" if names else "Esperando conexión USB"))
        elif not self.running and time.monotonic() >= self.retry_after:
            self.preferred_port = chosen
            self.start_reading()

    def change_connection(self, event):
        if event.widget is self.port:
            self.preferred_port = self.port.get()
        if self.running:
            self.end("Cambiando conexión")
        self.retry_after = 0.
        self.controls()
        self.refresh_ports()

    def controls(self):
        manual = self.mode.get() == MANUAL
        def enable(widget, enabled):
            widget.configure(state="normal" if enabled else "disabled")
        self.plc_label.set("PLC · " + (self.plc_mode or "modo sin confirmar"))
        self.command_label.configure(text="Esfuerzo manual FCV (%)" if manual else "Consigna de concentración (ppm)")
        allowed = self.manual_support if manual else self.can_control
        for widget in (self.apply, self.command):
            enable(widget, self.running and self.plc_mode == self.mode.get() and allowed)
        self.update_outputs()
        for i, button in enumerate(self.sp_buttons):
            gains_supported = self.loop_support == "cascade_pid_v1" or i == 2 and self.loop_support == "loop_sp_v1"
            allowed = self.running and not manual and self.plc_mode == AUTO and self.can_control
            enable(button, allowed and (gains_supported or i == 2))
            button.configure(text=("Aplicar ganancias" if i < 2 else "Aplicar SP y ganancias") if gains_supported else "Aplicar SP" if i == 2 else "Aplicar ganancias")
        self.lamp.configure(fg="#148046" if self.recording else "#bd3030")
        self.usb_button.configure(text="Reconectar USB" if self.usb_paused else "Desconectar USB")
        enable(self.rec, self.running)
        self.rec.configure(text="Detener registro" if self.recording else "Iniciar registro")

    def update_outputs(self):
        now = time.monotonic()
        for key, (buttons, indicator) in self.switches.items():
            state = self.usb_states.get(key)
            ready = self.output_allowed(key)
            text = "Desconectado"
            if self.running:
                source = "PLC"
                text = "Sin lectura" if state is None else f"{source} · {('OFF', 'ON')[state]}"
            if key in self.pending_outputs:
                target, sent = self.pending_outputs[key]
                if now - sent < 3:
                    text += " · esperando " + ("ON" if target else "OFF")
                    ready = False
                else:
                    text += " · orden sin confirmar"
            indicator.configure(text=text)
            for button in buttons:
                button.configure(state="normal" if ready else "disabled")

    def output_allowed(self, key):
        return (self.running and self.writable and key in self.usb_states
                and self.plc_mode == self.mode.get() and time.monotonic() - self.last < 5
                and (key != "PP2" or self.plc_mode == MANUAL))

    def set_output(self, key, state):
        if not self.output_allowed(key):
            return
        self.commands.put_nowait(({"cmd": "set_output", "output": key, "value": state}, self.last + 5))
        self.pending_outputs[key] = (state, time.monotonic())
        self.update_outputs()

    def start_reading(self):
        if self.running:
            return
        if self.reader and self.reader.is_alive():
            return
        self.events = queue.Queue(512)
        self.stop_event = Event()
        self.commands = queue.Queue()
        args = (self.port.get(), int(self.baud.get()), self.events, self.stop_event, self.commands)
        self.reader = Thread(target=receive, args=args, daemon=True)
        self.reader.start()
        self.session += 1
        self.running = self.recording = True
        self.history.clear()
        self.started = self.last = time.monotonic()
        self.reset_values()
        self.status.set("Esperando telemetría USB")
        self.controls()
        self.draw()

    def reset_values(self):
        self.voltage_label.configure(text="TDS —")
        for readout in self.loop_readouts:
            readout.configure(text="Esperando lectura")
        for var, unit in zip(self.values, UNITS):
            var.set("— " + unit)

    def end(self, reason):
        self.stop_event.set()
        self.running = self.recording = False
        self.manual_support = False
        self.usb_states.clear()
        self.pending_outputs.clear()
        self.writable = False
        self.loop_support = False
        self.can_control = False
        self.plc_mode = None
        self.change_mode()
        self.status.set(reason)
        self.reset_values()
        self.controls()

    def change_mode(self, _=None):
        if self.running and self.can_control and time.monotonic() - self.last < 5:
            if self.mode.get() == AUTO and self.plc_mode != AUTO:
                if not messagebox.askokcancel("Entrada en automático",
                        "La válvula HV-02 debe estar abierta. Al continuar se encenderá PP2."):
                    self.mode.set(self.plc_mode or MANUAL)
                    self.controls()
                    return
            requested = "cascade" if self.mode.get() == AUTO else "manual"
            self.commands.put_nowait(({"cmd": "set_mode", "mode": requested}, self.last + 5))
        self.command.configure(state="normal")
        self.command.delete(0, "end")
        field = SP[2] if self.mode.get() == AUTO else SIGNALS[3]
        current = self.history[-1][1].get(field) if self.history else None
        if current is not None:
            self.command.insert(0, str(current))
        self.controls()

    def apply_value(self):
        try:
            if not self.running or self.plc_mode != self.mode.get() or time.monotonic()-self.last >= 5:
                return
            if self.mode.get() == MANUAL and self.manual_support:
                value = number(self.command.get(), 0, 100)
                self.commands.put_nowait(({"cmd":"set_fcv", "FCV_pct":value}, self.last+5))
            elif self.mode.get() == AUTO and self.can_control:
                value = number(self.command.get(), *LOOP_LIMITS[2])
                self.commands.put_nowait(({"cmd":"set_target", SP[2]:value}, self.last+5))
        except ValueError as exc:
            messagebox.showerror("Consigna", str(exc))

    def apply_loop(self, index):
        self.diagram.focus_set()
        self.highlight(None)
        if not self.running or self.plc_mode != AUTO or self.mode.get() != AUTO or not self.can_control or time.monotonic()-self.last >= 5:
            return
        try:
            if index < 2 and self.loop_support != "cascade_pid_v1":
                return
            if self.loop_support in ("loop_sp_v1", "cascade_pid_v1"):
                values = [number(e.get(), 0, 10000) for e in self.gain_entries[index]]
                kp, ki = values[:2]
                kd = values[2] if index == 2 else 0.
                cmd = "set_pid" if self.loop_support == "cascade_pid_v1" else "set_loop"
                payload = dict(cmd=cmd, reference=SP[index], kp=kp, ki=ki, kd=kd)
                if index == 2:
                    payload["value"] = number(self.external_sp.get(), *LOOP_LIMITS[2])
            else:
                payload = {"cmd":"set_target", SP[2]:number(self.external_sp.get(), *LOOP_LIMITS[2])}
            self.commands.put_nowait((payload, self.last+5))
            self.status.set("Orden enviada · " + NAMES[index])
        except ValueError as exc:
            messagebox.showerror("Ganancias PID", str(exc))

    def poll(self):
        now = time.monotonic()
        if now >= self.next_scan:
            self.refresh_ports()
        if self.running:
            for _ in range(64):
                try:
                    event = self.events.get_nowait()
                except queue.Empty:
                    break
                if event[0] == "notice":
                    self.status.set(event[1])
                    continue
                if event[0] == "error":
                    self.retry_after = now + 4
                    self.end("Enlace cerrado · " + event[1])
                    break
                _, self.last, data, self.writable, self.can_control, self.plc_mode, self.loop_support, self.manual_support = event
                self.usb_states = {key: data[key] for key in OUTPUTS if key in data}
                for key, (target, sent) in list(self.pending_outputs.items()):
                    if self.last > sent and self.usb_states.get(key) == target:
                        del self.pending_outputs[key]
                self.sample(self.last, data)
                self.status.set("USB conectado · " + self.port.get())
            if self.running and now - self.last > 5:
                self.status.set("Sin datos recientes · revisar emisor y formato")
                self.reset_values()
                self.usb_states.clear()
                self.writable = self.can_control = self.manual_support = False
                self.plc_mode = None
            self.controls()
        self.root.after(100, self.poll)

    def apply_empty_threshold(self):
        try:
            self.empty_voltage = number(self.empty_entry.get(), 0, 10)
        except ValueError as exc:
            messagebox.showerror("Umbral de tanque vacío", str(exc))

    def sample(self, now, data):
        if now < self.started:
            return
        elapsed = round(max(0, now - self.started), 3)
        data = dict(data)
        raw = data["AT_ppm"]
        voltage = data.get("TDS_V")
        empty = voltage <= self.empty_voltage if voltage is not None else raw <= 0
        data["AT_ppm"] = 0. if empty else min(800., max(380., raw))
        self.voltage_label.configure(text="TDS —" if voltage is None else f"TDS {voltage:.4f} V")
        self.history.append((elapsed, data))
        for i, readout in enumerate(self.loop_readouts):
            pv, ref = data[SIGNALS[i]], data.get(SP[i])
            unit = UNITS[i]
            text = f"PV {pv:.2f} {unit}   ·   "
            if ref is None:
                text += "Sin SP activo"
            else:
                text += f"SP activo {ref:.2f} {unit}   ·   Error {ref-pv:+.2f} {unit}"
            readout.configure(text=text)
        for k, var, unit in zip(SIGNALS, self.values, UNITS):
            var.set(f"{data[k]:.2f} {unit}")
        if self.recording:
            self.rows.append(dict(fecha_local=datetime.now().astimezone().isoformat(timespec="milliseconds"),
                                  sesion=self.session, tiempo_s=elapsed, fuente=USB,
                                  modo=self.plc_mode or "Supervisión", fase="",
                                  **{k:round(v, 5) if isinstance(v, float) else v for k,v in data.items()}))
            self.count.configure(text=f"{len(self.rows)} muestras")
        self.draw()

    def draw(self):
        for trend in self.trends:
            trend.refresh()

    def clear_samples(self):
        if (self.rows or self.history) and not messagebox.askyesno(
                "Limpiar muestras", "¿Borrar las muestras de esta ventana y vaciar las cuatro gráficas?"):
            return
        self.rows.clear()
        self.history.clear()
        self.saved = 0
        self.started = time.monotonic()
        self.count.configure(text="0 muestras")
        self.draw()

    def record(self):
        self.recording = not self.recording
        self.controls()

    def export(self):
        if not self.rows:
            messagebox.showinfo("Registro", "Espere una muestra USB válida.")
            return False
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("Registro CSV","*.csv")],
                                            initialfile=datetime.now().strftime("reactor_%Y%m%d_%H%M%S.csv"))
        if not path:
            return False
        csv_path = Path(path).with_suffix(".csv")
        excel_path = csv_path.with_suffix(".xlsx")
        if excel_path.exists() and not messagebox.askyesno("Exportación", f"¿Reemplazar también {excel_path.name}?"):
            return False
        try:
            with TemporaryDirectory(dir=csv_path.parent) as tmp:
                files = (csv_path, excel_path)
                staged = [Path(tmp)/p.name for p in files]
                export_csv(staged[0], self.rows)
                export_excel(staged[1], self.rows)
                backups, installed = {}, []
                try:
                    for dest, src in zip(files, staged):
                        if dest.exists():
                            backup = src.with_suffix(".bak" + dest.suffix)
                            dest.replace(backup)
                            backups[dest] = backup
                        src.replace(dest)
                        installed.append(dest)
                except OSError:
                    for dest in installed:
                        dest.unlink(missing_ok=True)
                    for dest, backup in backups.items():
                        backup.replace(dest)
                    raise
        except (OSError, ValueError) as exc:
            messagebox.showerror("Exportación", str(exc))
            return False
        self.saved = len(self.rows)
        self.status.set(f"CSV y Excel guardados · {csv_path.stem}")
        return True

    def close(self):
        if len(self.rows) > self.saved:
            answer = messagebox.askyesnocancel("Cerrar HMI","¿Guardar las muestras pendientes antes de salir?")
            if answer is None or answer and not self.export():
                return
        self.stop_event.set()
        self.root.destroy()


HELP = """Conexión USB
La lectura y el registro comienzan con la telemetría del PLC. Si hay varios puertos, seleccione el COM del reactor y los baudios de su firmware.

Manual y Automático
En Manual, escriba el esfuerzo de la FCV entre 0 y 100 %. En Automático, el PLC regula la concentración mediante los tres lazos. El modo indicado junto a PLC es el confirmado por el equipo. En Asignación de ganancias PID, las referencias internas provienen del controlador superior.

Gráficas y registro
Zoom X acerca el intervalo, Posición X recorre la sesión y Escala Y ajusta el rango vertical. Pulse una gráfica para ampliarla y use Capturar gráfica para guardar esa vista en PNG. Exportar CSV + Excel guarda ambos formatos con el mismo nombre. El Excel contiene las señales continuas y una segunda hoja con las primeras cinco columnas.

Firmware control.ino · USB a 115200 baudios
La telemetría periódica debe estar activa. Cierre el monitor serie antes de usar el HMI. El firmware mide concentración con el sensor TDS en I0.10. El HMI muestra 0 ppm cuando el voltaje está en el umbral de vacío o por debajo. Por encima limita la lectura a 380–800 ppm. Ajuste el umbral con el voltaje máximo observado en vacío. Se aplica a las próximas muestras y se reinicia al cerrar el HMI. La chaqueta TT2 se mide en I0.11. La apertura indicada es la orden de la FCV en A0.5. En automático, PP2 arranca con HV-02 abierta. SV2 y PP1 admiten mando manual en ambos modos. SV2 corresponde a Q0.1, PP1 a Q0.2 y PP2 a Q0.3. El estado indica la orden aplicada por el PLC. Las ganancias se envían mediante pid 1, pid 2 y pid 3. El comando sp cambia la referencia de concentración."""


if __name__ == "__main__":
    root = tk.Tk()
    HMI(root)
    root.mainloop()
