"""Tendencias con la misma escala y representación en pantalla y en PNG."""
from bisect import bisect_left, bisect_right
from functools import lru_cache
import math
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from PIL import Image, ImageDraw, ImageFont, ImageTk


@lru_cache(maxsize=8)
def font(size):
    try:
        return ImageFont.truetype("segoeui.ttf", size)
    except OSError:
        return ImageFont.load_default(size=size)


def y_axis(low, high, pixels, scale, valve, floor=None):
    intervals = max(2, min(16, pixels // 32))
    if valve:
        step = next(s for s in (10, 20, 25, 50) if 100 / s <= intervals)
        return 0, 100, list(range(0, 101, step))
    center = (low + high) / 2
    radius = max(.5, (high - low) * .55) * scale
    span = max(1., high - floor) * scale if floor is not None else 2 * radius
    ideal = span / intervals
    decade = 10 ** math.floor(math.log10(ideal))
    step = next(s * decade for s in (1, 2, 2.5, 5, 10) if s * decade >= ideal)
    if floor is not None:
        ticks = [floor + i * step for i in range(math.ceil(span / step) + 1)]
        return floor, ticks[-1], ticks
    first = math.floor((center - radius) / step)
    last = math.ceil((center + radius) / step)
    ticks = [i * step for i in range(first, last + 1)]
    return ticks[0], ticks[-1], ticks


class Trend:
    def __init__(self, parent, name, unit, key, sp, color, history):
        self.name, self.unit, self.key, self.sp = name, unit, key, sp
        self.color, self.history = color, history
        self.zoom = tk.DoubleVar(value=1)
        self.pan = tk.DoubleVar(value=100)
        self.yscale = tk.DoubleVar(value=1)
        self.popup = None
        self.job = None
        self.views = {}
        self.frame = ttk.Frame(parent)
        self.make_view(self.frame, False)

    def make_view(self, parent, expanded):
        canvas = tk.Canvas(parent, height=110, width=250, bg="white", highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        self.views[canvas] = None
        canvas.bind("<Configure>", lambda _: self.refresh())
        if not expanded:
            canvas.configure(cursor="hand2")
            canvas.bind("<Button-1>", lambda _: self.expand())
        bar = ttk.Frame(parent)
        bar.pack(fill="x")
        for label, variable, start, end in (("Zoom X", self.zoom, 1, 80),
                                             ("Posición X", self.pan, 0, 100),
                                             ("Escala Y", self.yscale, .25, 4)):
            if variable is self.yscale and self.key in ("FCV_pct", "AT_ppm"):
                continue
            ttk.Label(bar, text=label, font=("Segoe UI", 8)).pack(side="left")
            ttk.Scale(bar, from_=start, to=end, variable=variable, length=40,
                      command=lambda _: self.refresh()).pack(side="left", fill="x", expand=True)

    def expand(self):
        if self.popup:
            self.popup.lift()
            return
        win = self.popup = tk.Toplevel(self.frame)
        win.title(self.name)
        win.geometry("950x580")
        win.minsize(460, 300)
        footer = ttk.Frame(win, padding=4)
        footer.pack(side="bottom", fill="x")
        ttk.Button(footer, text="Capturar gráfica", command=self.capture).pack(side="right")
        self.make_view(win, True)
        win.protocol("WM_DELETE_WINDOW", self.close_popup)

    def close_popup(self):
        for canvas in list(self.views):
            if canvas.master == self.popup:
                del self.views[canvas]
        self.popup.destroy()
        self.popup = None

    def capture(self):
        canvas = next(c for c in self.views if c.master == self.popup)
        snapshot = self.render(canvas.winfo_width(), canvas.winfo_height())
        path = filedialog.asksaveasfilename(parent=self.popup, defaultextension=".png",
                    initialfile=self.key + ".png", filetypes=[("Imagen PNG", "*.png")])
        if path:
            try:
                snapshot.save(path, "PNG")
            except OSError as exc:
                messagebox.showerror("Captura", str(exc), parent=self.popup)

    def refresh(self):
        if self.job is None:
            self.job = self.frame.after(60, self.paint)

    def paint(self):
        self.job = None
        for canvas in self.views:
            if canvas.winfo_width() < 10:
                continue
            image = ImageTk.PhotoImage(self.render(canvas.winfo_width(), canvas.winfo_height()))
            canvas.delete("all")
            canvas.create_image(0, 0, anchor="nw", image=image)
            self.views[canvas] = image

    def render(self, width, height):
        width, height = max(160, width), max(105, height)
        image = Image.new("RGB", (width, height), "white")
        draw = ImageDraw.Draw(image)
        left, top, right, bottom = 58, 25, width-18, height-36
        draw.text((8, 2), f"{self.name} ({self.unit})", font=font(14), fill=self.color)
        draw.text(((left+right)/2, height-2), "Tiempo (s)", anchor="mb", font=font(11), fill="#375261")
        data = []
        start, span = 0., 1.
        if self.history:
            first, last = self.history[0][0], self.history[-1][0]
            span = max(.001, (last-first)/self.zoom.get())
            start = first + max(0, last-first-span)*self.pan.get()/100
            lo = bisect_left(self.history, start, key=lambda row: row[0])
            hi = bisect_right(self.history, start+span+1e-9, key=lambda row: row[0])
            data = self.history[max(0,lo-1):min(len(self.history),hi+1)]
        values = [v for _, d in data for v in (d[self.key], d.get(self.sp)) if v is not None]
        floor = 15. if self.key in ("TT1_C", "TT2_C") else None
        if values or floor is not None or self.key in ("FCV_pct", "AT_ppm"):
            ymin, ymax, ticks = y_axis(min(values, default=0), max(values, default=20),
                                       bottom-top, self.yscale.get(), self.key == "FCV_pct", floor)
            if self.key == "AT_ppm":
                ymin, ymax = 0., 800.
                step = 50 if bottom-top >= 320 else 100 if bottom-top >= 150 else 200
                ticks = range(0, 801, step)
            for value in ticks:
                y = top + (ymax-value)*(bottom-top)/(ymax-ymin)
                draw.line((left,y,right,y), fill="#d8e2e5")
                draw.text((left-4,y), f"{value:g}", anchor="rm", font=font(11), fill="#48616c")
        if not data:
            draw.text((width/2, height/2), "Esperando muestras USB", anchor="mm", font=font(12), fill="#556977")
            return image
        for k in range(3):
            x = left+(right-left)*k/2
            draw.text((x,bottom+2), f"{start+span*k/2:.2f}", anchor="mt", font=font(10),fill="#48616c")
        plot = image.crop((left,top,right+1,bottom+1))
        pen = ImageDraw.Draw(plot)
        for key,color in ((self.key,self.color),(self.sp,"#637580")):
            if key is None:
                continue
            prev = None
            for t,d in data:
                value = d.get(key)
                if value is None:
                    prev = None
                    continue
                if floor is not None and key == self.key:
                    value = max(floor, value)
                point = ((t-start)*(right-left)/span, (ymax-value)*(bottom-top)/(ymax-ymin))
                if prev:
                    pen.line((prev,point),fill=color,width=2 if key==self.key else 1)
                else:
                    pen.point(point,fill=color)
                prev = point
        image.paste(plot,(left,top))
        if any(d.get(self.sp) is not None for _,d in data):
            draw.text((right,4),"SP", anchor="rt",font=font(12),fill="#637580")
        return image
