import math
import tkinter as tk
from civ_protocol import FILTER_WIDTHS_HZ

# --- PALETTE STILE TRANSCEIVER ICOM LCD ---
THEME = {
    "bg": "#141b22",
    "panel": "#1b242e",
    "card": "#212c38",
    "surface": "#10161c",
    "lcd_bg": "#113627",
    "lcd_border": "#34d399",
    "lcd_ghost": "#1b4d38",
    "border": "#2d3b4b",
    "border_hi": "#41566e",
    "fg": "#e6edf3",
    "muted": "#8b9bb0",
    "accent": "#2563eb",
    "accent_hover": "#3b82f6",
    "btn_active": "#1e3a5f",
    "btn_active_border": "#38bdf8",
    "danger": "#b91c1c",
    "danger_hover": "#dc2626",
    "freq_fg": "#4dff94",
    "s_green": "#22c55e",
    "s_amber": "#eab308",
    "s_red": "#ef4444",
    "s_s9": "#f59e0b",
    "s_peak": "#38bdf8",
    "filt_fill": "#1d4ed8",
    "filt_line": "#60a5fa",
    "pbt_fill": "#b45309",
    "pbt_warn": "#f59e0b",
    "pbt1_col": "#38bdf8",
    "pbt2_col": "#fb923c",
    "scope_bar": "#4ade80",
    "scope_peak": "#38bdf8",
    "scope_center": "#f59e0b",
    "scope_spot": "#f472b6",
}

FILTER_OVERLAY_OUTLINE = "#241206"
FILTER_P1_COLOR = "#ffd166"
FILTER_P2_COLOR = "#ffb38a"
FILTER_IF0_COLOR = "#ffd166"


def get_filter_bandwidth_hz(mode_name, filt_name):
    """Restituisce la larghezza nominale del filtro in Hz per modo e filtro."""
    base_mode = (mode_name or "SSB").replace("-R", "")
    if base_mode not in FILTER_WIDTHS_HZ:
        base_mode = "SSB"
    return FILTER_WIDTHS_HZ[base_mode].get(filt_name, 2400)


def format_filter_badge(mode_name, filt_name):
    """Formatta il badge compatto filtro per il display LCD (es. FIL1 [3.0 kHz])."""
    bw_hz = get_filter_bandwidth_hz(mode_name, filt_name)
    bw_text = f"{bw_hz / 1000:.1f} kHz" if bw_hz >= 1000 else f"{bw_hz} Hz"
    return f"{filt_name} [{bw_text}]"


class Rounded3DButton(tk.Canvas):
    def __init__(self, parent, text, command, width=70, height=30, font_size=8):
        super().__init__(
            parent, width=width, height=height, bg=parent.cget("bg"),
            highlightthickness=0, borderwidth=0, cursor="hand2", takefocus=True
        )
        self._text = text
        self._command = command
        self._font_size = font_size
        self._state = "normal"
        self._bg_color = THEME["card"]
        self._fg_color = THEME["fg"]
        self._border_color = THEME["border"]
        self._hover = False
        self._pressed = False
        self.bind("<Configure>", lambda _event: self._draw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<space>", self._on_key_press)
        self.bind("<KeyRelease-space>", self._on_key_release)
        self.bind("<Return>", self._on_key_activate)
        self.bind("<FocusIn>", lambda _event: self._draw())
        self.bind("<FocusOut>", lambda _event: self._draw())
        self._draw()

    @staticmethod
    def _rounded_rectangle(x1, y1, x2, y2, radius):
        radius = max(2, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
        corners = (
            (x2 - radius, y1 + radius, -90),
            (x2 - radius, y2 - radius, 0),
            (x1 + radius, y2 - radius, 90),
            (x1 + radius, y1 + radius, 180),
        )
        points = []
        for cx, cy, start_angle in corners:
            for step in range(5):
                angle = math.radians(start_angle + step * 22.5)
                points.extend((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
        return points

    def _draw(self):
        self.delete("all")
        width = max(24, self.winfo_width())
        height = max(20, self.winfo_height())
        pressed_offset = 2 if self._pressed and self._state == "normal" else 0
        shadow_color = "#080d12" if self._state == "normal" else "#10161c"
        face_color = self._bg_color if self._state == "normal" else "#26313c"
        text_color = self._fg_color if self._state == "normal" else THEME["muted"]
        highlight_color = "#91a8bf" if self._hover else "#596d82"
        if self._border_color == THEME["btn_active_border"]:
            highlight_color = "#93c5fd"

        self.create_polygon(
            self._rounded_rectangle(1, 3, width - 1, height - 1, 6),
            fill=shadow_color, outline=""
        )
        top = 1 + pressed_offset
        bottom = height - 3 + pressed_offset
        self.create_polygon(
            self._rounded_rectangle(1, top, width - 1, bottom, 6),
            fill=face_color, outline=self._border_color, width=1.2
        )
        self.create_line(8, top + 1, width - 8, top + 1, fill=highlight_color, width=1)
        self.create_line(8, bottom - 1, width - 8, bottom - 1, fill=shadow_color, width=1)
        if self.focus_get() is self and self._state == "normal":
            self.create_polygon(
                self._rounded_rectangle(4, top + 3, width - 4, bottom - 3, 5),
                fill="", outline=highlight_color, dash=(2, 2)
            )
        self.create_text(
            width / 2, (top + bottom) / 2, text=self._text,
            fill=text_color, font=("Segoe UI", self._font_size, "bold")
        )

    def set_colors(self, bg, fg, border):
        self._bg_color = bg
        self._fg_color = fg
        self._border_color = border
        self._draw()

    def set_state(self, state):
        self._state = state
        if state != "normal":
            self._pressed = False
        self._draw()

    def _on_enter(self, _event):
        self._hover = True
        self._draw()

    def _on_leave(self, _event):
        self._hover = False
        self._draw()

    def _on_press(self, _event):
        if self._state != "normal":
            return "break"
        self._pressed = True
        self.focus_set()
        self._draw()
        return "break"

    def _on_release(self, event):
        if self._state != "normal" or not self._pressed:
            return "break"
        self._pressed = False
        self._draw()
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self._command()
        return "break"

    def _on_key_press(self, _event):
        if self._state == "normal":
            self._pressed = True
            self._draw()
        return "break"

    def _on_key_release(self, _event):
        if self._state == "normal" and self._pressed:
            self._pressed = False
            self._draw()
            self._command()
        return "break"

    def _on_key_activate(self, _event):
        if self._state == "normal":
            self._command()
        return "break"


def render_smeter_canvas(canvas, last_s_raw, peak_s_raw):
    canvas.delete("all")
    w = max(200, canvas.winfo_width())
    height = max(34, canvas.winfo_height())
    y_scale = height / 42.0
    pad_x = 8
    usable_w = w - 2 * pad_x
    label_y = int(round(8 * y_scale))
    tick_y1 = int(round(15 * y_scale))
    tick_y2 = int(round(19 * y_scale))
    bar_y1 = int(round(22 * y_scale))
    bar_y2 = int(round(36 * y_scale))

    marks = [
        (0.00, "S1"), (0.12, "S3"), (0.24, "S5"), (0.36, "S7"),
        (0.47, "S9"), (0.60, "+10"), (0.73, "+20"), (0.86, "+40"), (0.98, "+60 dB")
    ]
    for ratio, txt in marks:
        mx = pad_x + int(ratio * usable_w)
        col = THEME["s_s9"] if txt == "S9" else THEME["muted"]
        anchor = "e" if "+60" in txt else ("w" if txt == "S1" else "center")
        canvas.create_text(mx, label_y, text=txt, fill=col, font=("Segoe UI", 8, "bold"), anchor=anchor)
        canvas.create_line(mx, tick_y1, mx, tick_y2, fill=THEME["border_hi"])

    canvas.create_rectangle(pad_x, bar_y1, w - pad_x, bar_y2, fill=THEME["surface"], outline=THEME["border"])

    num_segs = 34
    gap = 2
    seg_w = max(3, (usable_w - (num_segs + 1) * gap) / num_segs)
    active_segs = int(round((last_s_raw / 255.0) * num_segs))
    s9_seg = int(round((120.0 / 255.0) * num_segs))

    for i in range(num_segs):
        x1 = pad_x + gap + i * (seg_w + gap)
        x2 = x1 + seg_w
        if i < active_segs:
            if i < s9_seg - 2:
                fill_c = THEME["s_green"]
            elif i <= s9_seg + 1:
                fill_c = THEME["s_amber"]
            else:
                fill_c = THEME["s_red"]
        else:
            fill_c = "#18222c"
        canvas.create_rectangle(x1, bar_y1 + 2, x2, bar_y2 - 2, fill=fill_c, outline="")

    if peak_s_raw > 0:
        px = pad_x + int((peak_s_raw / 255.0) * usable_w)
        px = max(pad_x + 2, min(w - pad_x - 2, px))
        peak_top = max(0, bar_y1 - int(round(2 * y_scale)))
        peak_bottom = min(height, bar_y2 + int(round(2 * y_scale)))
        canvas.create_line(px, peak_top, px, peak_bottom, fill=THEME["freq_fg"], width=3)


def _bw_to_sigma_px(bw_hz, max_sigma):
    if bw_hz <= 3200:
        ratio = 0.22 + ((max(200, bw_hz) - 200) / 2800.0) * 0.44
    else:
        ratio = 0.66 + ((min(15000, bw_hz) - 3200) / 11800.0) * 0.18
    return max(18.0, max_sigma * ratio * 0.88)


def _lerp_hex_color(top_hex, bottom_hex, ratio):
    """Interpola linearmente due colori esadecimali #RRGGBB per ratio in [0, 1]."""
    t = max(0.0, min(1.0, float(ratio)))
    tr, tg, tb = int(top_hex[1:3], 16), int(top_hex[3:5], 16), int(top_hex[5:7], 16)
    br, bg, bb = int(bottom_hex[1:3], 16), int(bottom_hex[3:5], 16), int(bottom_hex[5:7], 16)
    r = round(tr + (br - tr) * t)
    g = round(tg + (bg - tg) * t)
    b = round(tb + (bb - tb) * t)
    return f"#{r:02x}{g:02x}{b:02x}"


def _get_vertical_gradient_image(canvas, cache_key, width, height, top_hex, bottom_hex):
    """Genera e memorizza in cache una sfumatura verticale continua 1px per riga tramite tk.PhotoImage."""
    if not hasattr(canvas, "create_image") or getattr(canvas, "tk", None) is None:
        return None
    width = max(1, int(round(width)))
    height = max(1, int(round(height)))
    cache = getattr(canvas, "_gradient_images", None)
    if cache is None:
        cache = {}
        canvas._gradient_images = cache
    spec = (width, height, top_hex, bottom_hex)
    cached = cache.get(cache_key)
    if cached is not None and cached[0] == spec:
        return cached[1]

    strip = tk.PhotoImage(master=canvas, width=1, height=height)
    denom = max(1, height - 1)
    row_colors = " ".join(
        "{" + _lerp_hex_color(top_hex, bottom_hex, row / denom) + "}"
        for row in range(height)
    )
    strip.put(row_colors)
    image = strip.zoom(width, 1) if width > 1 else strip.copy()
    del strip
    cache[cache_key] = (spec, image)
    return image


def _draw_vertical_gradient_under_curve(
    canvas,
    curve_pts,
    base_y,
    top_hex,
    bottom_hex,
    cache_key,
    tags=(),
    mask_color=THEME["surface"],
    mask_tags=(),
):
    """Disegna una sfumatura verticale continua 1px ritagliata sotto una curva."""
    if len(curve_pts) < 2:
        return
    min_y = min(min(base_y, y) for _, y in curve_pts)
    span_y = base_y - min_y
    if span_y <= 0:
        return
    x_start = curve_pts[0][0]
    x_end = curve_pts[-1][0]
    grad_w = max(1, int(round(x_end - x_start)))
    grad_h = max(1, int(round(span_y)))
    image = _get_vertical_gradient_image(
        canvas, cache_key, grad_w, grad_h, top_hex, bottom_hex
    )
    line_coords = []
    for px, py in curve_pts:
        line_coords.extend([px, min(base_y, py)])

    if image is not None:
        canvas.create_image(x_start, min_y, image=image, anchor="nw", tags=tags)
        mask_poly = [
            x_start - 1,
            min_y - 1,
            *line_coords,
            x_end + 1,
            min_y - 1,
        ]
        canvas.create_polygon(mask_poly, fill=mask_color, outline="", tags=mask_tags)
        return

    fallback_poly = [x_start, base_y, *line_coords, x_end, base_y]
    canvas.create_polygon(fallback_poly, fill=top_hex, outline="", tags=tags)


def _build_bell_curve_points(cx, sigma_px, top_y, bot_y, min_x, max_x, samples=80, amp_scale=1.0):
    """Restituisce i punti (x, y) di una campana super-gaussiana morbida."""
    span = max(sigma_px * 1.75, 28.0)
    x_start = max(min_x, cx - span)
    x_end = min(max_x, cx + span)
    if x_end <= x_start:
        x_start, x_end = min_x, max_x

    curve_pts = []
    for i in range(samples + 1):
        t = i / samples
        x = x_start + t * (x_end - x_start)
        z = abs(x - cx) / max(1.0, sigma_px)
        amp = amp_scale * math.exp(-0.55 * (z ** 4.2))
        y = bot_y - (bot_y - top_y) * amp
        curve_pts.append((x, y))
    return curve_pts


def _build_bell_curve_coords(cx, sigma_px, top_y, bot_y, min_x, max_x, samples=80, amp_scale=1.0):
    """Costruisce una campana con vertice largo (super-gaussiana morbida) e fianchi arrotondati."""
    curve_pts = _build_bell_curve_points(
        cx, sigma_px, top_y, bot_y, min_x, max_x, samples=samples, amp_scale=amp_scale
    )
    poly_coords = [curve_pts[0][0], bot_y]
    for px, py in curve_pts:
        poly_coords.extend([px, py])
    poly_coords.extend([curve_pts[-1][0], bot_y])

    line_coords = [coord for pt in curve_pts for coord in pt]
    return poly_coords, line_coords


def _draw_if0_marker(canvas, center_x, top_y, bot_y):
    """Evidenzia nettamente il centro IF 0."""
    width = max(220, canvas.winfo_width())
    height = max(104, canvas.winfo_height())
    label_half_width = 18
    label_x = max(
        label_half_width + 2,
        min(width - label_half_width - 2, center_x),
    )
    label_top = min(bot_y + 4, height - 16)
    _draw_outlined_filter_line(
        canvas,
        (center_x, top_y - 10, center_x, bot_y + 5),
        FILTER_IF0_COLOR,
        tags=("filter_if0",),
        dash=(5, 2),
    )
    canvas.create_rectangle(
        label_x - label_half_width, label_top,
        label_x + label_half_width, label_top + 12,
        fill="#2b210e", outline=FILTER_IF0_COLOR, width=1,
        tags=("filter_if0_label", "filter_overlay"),
    )
    canvas.create_text(
        label_x, label_top + 6, text="IF 0", fill=FILTER_IF0_COLOR,
        font=("Consolas", 7, "bold"),
        tags=("filter_if0_label", "filter_overlay"),
    )


def _draw_outlined_filter_line(canvas, coordinates, color, tags=(), width=2, dash=None):
    overlay_tags = ("filter_overlay", *tags)
    canvas.create_line(
        coordinates,
        fill=FILTER_OVERLAY_OUTLINE,
        width=width + 2,
        dash=dash,
        tags=("filter_overlay_outline", *tags),
    )
    canvas.create_line(
        coordinates,
        fill=color,
        width=width,
        dash=dash,
        tags=overlay_tags,
    )


def _separate_pbt_label_centers(p1_x, p2_x, min_x, max_x):
    min_gap = 30
    positions = [p1_x, p2_x]
    left_index = 0 if p1_x <= p2_x else 1
    right_index = 1 - left_index
    left_x = max(min_x, min(max_x, positions[left_index]))
    right_x = max(min_x, min(max_x, positions[right_index]))

    if right_x - left_x < min_gap:
        midpoint = (left_x + right_x) / 2.0
        left_x = midpoint - min_gap / 2.0
        right_x = midpoint + min_gap / 2.0
        if left_x < min_x:
            right_x += min_x - left_x
            left_x = min_x
        if right_x > max_x:
            left_x -= right_x - max_x
            right_x = max_x
        left_x = max(min_x, left_x)
        right_x = min(max_x, right_x)

    positions[left_index] = left_x
    positions[right_index] = right_x
    return positions[0], positions[1]


def render_filter_canvas(canvas, mode_name, filt_name, pbt_pair=None, cw_pbt_baseline=None):
    """Disegna la banda passante rispetto a IF 0 e restituisce (d1, d2, is_shifted)."""
    canvas.delete("all")
    w = max(220, canvas.winfo_width())
    h = max(104, canvas.winfo_height())

    bot_y = h - 20
    top_y = 36
    center_x = w // 2
    pad_x = 14

    base_mode = mode_name.replace("-R", "")
    bw_hz = get_filter_bandwidth_hz(mode_name, filt_name)

    max_sigma = max(42.0, (w * 0.44) - pad_x)
    sigma_px = _bw_to_sigma_px(bw_hz, max_sigma)

    # 1. Calcolo scostamenti reali di PBT1 e PBT2 rispetto al centro 128
    shift_norm = 0.0
    squeeze_norm = 0.0
    is_shifted = False
    d1 = None
    d2 = None
    pbt_summary = "IF 0 Centrato"

    if pbt_pair is not None:
        p1, p2 = pbt_pair
        if base_mode == "CW":
            if abs(p1 - 128) <= 5 and abs(p2 - 128) <= 5:
                d1, d2 = 0, 0
            elif (
                cw_pbt_baseline is not None
                and abs(p1 - cw_pbt_baseline[0]) <= 3
                and abs(p2 - cw_pbt_baseline[1]) <= 3
            ):
                d1, d2 = 0, 0
            else:
                d1 = 0 if abs(p1 - 128) <= 4 else (p1 - 128)
                d2 = 0 if abs(p2 - 128) <= 4 else (p2 - 128)
        else:
            d1 = 0 if abs(p1 - 128) <= 4 else (p1 - 128)
            d2 = 0 if abs(p2 - 128) <= 4 else (p2 - 128)

        avg_delta = (d1 + d2) / 2.0
        diff_delta = abs(d1 - d2) / 2.0
        shift_norm = max(-1.0, min(1.0, avg_delta / 127.0))
        squeeze_norm = max(0.0, min(0.65, diff_delta / 127.0))

        if abs(avg_delta) > 4 or diff_delta > 4:
            is_shifted = True
            pbt_summary = f"P1:{d1:+d}  P2:{d2:+d}"
        else:
            is_shifted = False
            pbt_summary = "IF 0 Centrato"
    else:
        pbt_summary = "IF 0 --"

    max_shift = max(14.0, (w * 0.28))
    shift_px = shift_norm * max_shift
    eff_sigma = max(14.0, sigma_px * (1.0 - 0.35 * squeeze_norm - 0.10 * abs(shift_norm)))
    eff_center = max(pad_x + 24.0, min(w - pad_x - 24.0, center_x + shift_px))

    # 2. Campana risultante con sfumatura verticale continua 1px
    bell_pts = _build_bell_curve_points(
        eff_center, eff_sigma, top_y, bot_y, pad_x, w - pad_x
    )
    line_coords = [coord for pt in bell_pts for coord in pt]

    if is_shifted:
        grad_top, grad_bot = "#9b6538", "#17100b"
        line_col = THEME["pbt_warn"]
    else:
        grad_top, grad_bot = "#3b82f6", "#10203a"
        line_col = THEME["filt_line"]

    _draw_vertical_gradient_under_curve(
        canvas,
        bell_pts,
        bot_y,
        grad_top,
        grad_bot,
        cache_key="filter",
        tags=("filter_bell_fill",),
        mask_color=THEME["surface"],
        mask_tags=("filter_bell_mask",),
    )

    # Griglia e campana nominale sopra la maschera per restare nitide
    for gy in (top_y, (top_y + bot_y) // 2, bot_y):
        canvas.create_line(pad_x, gy, w - pad_x, gy, fill="#1a2430")

    _, nom_line = _build_bell_curve_coords(
        center_x, sigma_px, top_y, bot_y, pad_x, w - pad_x
    )
    canvas.create_line(nom_line, fill="#60a5fa", dash=(4, 3), width=1.5)
    canvas.create_line(line_coords, fill=line_col, width=2.2)

    # 4. Campane, linee e marcatori di PBT1 e PBT2 SOPRA la campana risultante
    if d1 is not None and d2 is not None and is_shifted:
        p1_norm = max(-1.0, min(1.0, d1 / 127.0))
        p2_norm = max(-1.0, min(1.0, d2 / 127.0))
        p1_cx = max(pad_x + 20.0, min(w - pad_x - 20.0, center_x + p1_norm * max_shift))
        p2_cx = max(pad_x + 20.0, min(w - pad_x - 20.0, center_x + p2_norm * max_shift))
        if d1 != 0 and d2 != 0:
            p1_label_x, p2_label_x = _separate_pbt_label_centers(
                p1_cx, p2_cx, pad_x + 14, w - pad_x - 14
            )
        else:
            min_label_x, max_label_x = pad_x + 14, w - pad_x - 14
            p1_label_x = max(min_label_x, min(max_label_x, p1_cx))
            p2_label_x = max(min_label_x, min(max_label_x, p2_cx))
        label_y = top_y - 9

        if d1 != 0:
            _, c1_line = _build_bell_curve_coords(
                p1_cx, eff_sigma, top_y, bot_y, pad_x, w - pad_x, amp_scale=0.88
            )
            _draw_outlined_filter_line(
                canvas, c1_line, FILTER_P1_COLOR, tags=("pbt1_curve",), dash=(3, 2)
            )
            _draw_outlined_filter_line(
                canvas,
                (p1_cx, top_y - 4, p1_cx, bot_y + 2),
                FILTER_P1_COLOR,
                tags=("pbt1_marker",),
                dash=(2, 2),
            )
            canvas.create_rectangle(
                p1_label_x - 12, label_y - 7, p1_label_x + 12, label_y + 7,
                fill=THEME["surface"], outline=FILTER_P1_COLOR,
                tags=("filter_pbt_label", "pbt1_label", "filter_overlay"),
            )
            canvas.create_text(
                p1_label_x, label_y, text="P1", fill=FILTER_P1_COLOR,
                font=("Consolas", 7, "bold"),
                tags=("filter_pbt_label", "pbt1_label", "filter_overlay"),
            )

        if d2 != 0:
            _, c2_line = _build_bell_curve_coords(
                p2_cx, eff_sigma, top_y, bot_y, pad_x, w - pad_x, amp_scale=0.88
            )
            _draw_outlined_filter_line(
                canvas, c2_line, FILTER_P2_COLOR, tags=("pbt2_curve",), dash=(3, 2)
            )
            _draw_outlined_filter_line(
                canvas,
                (p2_cx, top_y - 4, p2_cx, bot_y + 2),
                FILTER_P2_COLOR,
                tags=("pbt2_marker",),
                dash=(2, 2),
            )
            canvas.create_rectangle(
                p2_label_x - 12, label_y - 7, p2_label_x + 12, label_y + 7,
                fill=THEME["surface"], outline=FILTER_P2_COLOR,
                tags=("filter_pbt_label", "pbt2_label", "filter_overlay"),
            )
            canvas.create_text(
                p2_label_x, label_y, text="P2", fill=FILTER_P2_COLOR,
                font=("Consolas", 7, "bold"),
                tags=("filter_pbt_label", "pbt2_label", "filter_overlay"),
            )

    # 5. Rievidenzia IF 0 e lo scostamento orizzontale rispetto ad IF 0
    _draw_if0_marker(canvas, center_x, top_y, bot_y)

    if is_shifted and abs(eff_center - center_x) >= 4:
        mid_y = (top_y + bot_y) // 2
        _draw_outlined_filter_line(
            canvas,
            (center_x, mid_y, eff_center, mid_y),
            FILTER_P2_COLOR,
            tags=("pbt_shift",),
        )
        canvas.create_oval(
            eff_center - 3, mid_y - 3, eff_center + 3, mid_y + 3,
            fill=FILTER_P2_COLOR, outline=FILTER_OVERLAY_OUTLINE,
            tags=("pbt_shift", "filter_overlay"),
        )

    canvas.tag_raise("filter_overlay")

    bw_str = f"{bw_hz / 1000.0:.1f} kHz" if bw_hz >= 1000 else f"{bw_hz} Hz"
    left_header = f"{mode_name} • {filt_name} ({bw_str})"
    hdr_font_size = 7 if w < 300 else 8
    char_px = 5.5 if hdr_font_size == 7 else 6.5
    header_pad = 8
    needs_two_lines = (len(left_header) + len(pbt_summary)) * char_px + 12 > (w - 2 * header_pad)
    canvas.create_text(
        header_pad, 10, text=left_header, fill=THEME["fg"],
        font=("Consolas", hdr_font_size, "bold"), anchor="w",
        tags=("filter_header_left",),
    )
    canvas.create_text(
        w - header_pad, 21 if needs_two_lines else 10,
        text=pbt_summary,
        fill=THEME["pbt_warn"] if is_shifted else THEME["filt_line"],
        font=("Consolas", hdr_font_size, "bold"), anchor="e",
        tags=("filter_header_right",),
    )

    return d1, d2, is_shifted


def render_scope_canvas(canvas, scope_points, scope_center_hz, span_khz, dx_spots=()):
    canvas.delete("all")
    w = max(200, canvas.winfo_width())
    h = max(110, canvas.winfo_height())
    pad_l, pad_r = 16, 16
    plot_w = max(40, w - pad_l - pad_r)
    base_y = h - 22
    top_y = 16
    center_x = w // 2
    half_span_hz = max(0.0, span_khz * 1000.0)
    min_hz = scope_center_hz - half_span_hz if scope_center_hz is not None else None
    max_hz = scope_center_hz + half_span_hz if scope_center_hz is not None else None

    def frequency_to_x(freq_hz):
        if min_hz is None or max_hz is None or max_hz == min_hz:
            return None
        return pad_l + int(((freq_hz - min_hz) / (max_hz - min_hz)) * plot_w)

    if not scope_points:
        for i in range(1, 5):
            gy = top_y + int((i / 5.0) * (base_y - top_y))
            canvas.create_line(pad_l, gy, w - pad_r, gy, fill="#1d2a38", dash=(2, 3))
        for i in range(1, 6):
            gx = pad_l + int((i / 6.0) * plot_w)
            canvas.create_line(gx, top_y, gx, base_y, fill="#1d2a38", dash=(2, 3))
        canvas.create_line(pad_l, base_y, w - pad_r, base_y, fill=THEME["border_hi"])
        canvas.create_line(center_x, top_y, center_x, base_y, fill=THEME["scope_center"], width=2)
        canvas.create_polygon(
            center_x - 4, top_y - 5, center_x + 4, top_y - 5, center_x, top_y + 1,
            fill=THEME["scope_center"], outline=""
        )
        msg = "Premi 'Avvia Scan' per scansionare attorno al VFO"
        canvas.create_text(center_x, (top_y + base_y) // 2, text=msg, fill=THEME["muted"], font=("Segoe UI", 9))
        canvas.create_text(pad_l, h - 9, text=f"-{span_khz:g} kHz", fill=THEME["muted"], font=("Consolas", 8), anchor="w")
        canvas.create_text(w - pad_r, h - 9, text=f"+{span_khz:g} kHz", fill=THEME["muted"], font=("Consolas", 8), anchor="e")
        return

    n = len(scope_points)
    curve_pts = []
    line_coords = []

    for idx, (f_hz, s_raw) in enumerate(scope_points):
        x = frequency_to_x(f_hz)
        if x is None:
            x = pad_l + int((idx / max(1, n - 1)) * plot_w)
        elif x < pad_l or x > w - pad_r:
            continue
        norm = max(0.0, min(1.0, s_raw / 255.0))
        bar_h = int(norm * (base_y - top_y))
        y = base_y - bar_h
        curve_pts.append((x, y))
        line_coords.extend([x, y])

    if len(curve_pts) >= 2:
        _draw_vertical_gradient_under_curve(
            canvas,
            curve_pts,
            base_y,
            "#2de0a5",
            "#0c221c",
            cache_key="scope",
            tags=("scope_area",),
            mask_color=THEME["surface"],
            mask_tags=("scope_mask",),
        )

    for i in range(1, 5):
        gy = top_y + int((i / 5.0) * (base_y - top_y))
        canvas.create_line(pad_l, gy, w - pad_r, gy, fill="#1d2a38", dash=(2, 3))
    for i in range(1, 6):
        gx = pad_l + int((i / 6.0) * plot_w)
        canvas.create_line(gx, top_y, gx, base_y, fill="#1d2a38", dash=(2, 3))

    canvas.create_line(pad_l, base_y, w - pad_r, base_y, fill=THEME["border_hi"])
    canvas.create_line(center_x, top_y, center_x, base_y, fill=THEME["scope_center"], width=2)
    canvas.create_polygon(
        center_x - 4, top_y - 5, center_x + 4, top_y - 5, center_x, top_y + 1,
        fill=THEME["scope_center"], outline=""
    )

    if len(line_coords) >= 4:
        canvas.create_line(line_coords, fill=THEME["scope_peak"], width=2, tags=("scope_trace",))

    if min_hz is not None:
        visible_spots = {}
        for spot in dx_spots:
            try:
                freq_hz = float(spot["freq"]) * 1000.0
                callsign = str(spot["dx"]).strip()
            except (KeyError, TypeError, ValueError):
                continue
            if not callsign or not min_hz <= freq_hz <= max_hz:
                continue
            key = (callsign.upper(), round(freq_hz))
            visible_spots.setdefault(key, (freq_hz, callsign))

        min_label_y = top_y + 2
        label_height = 20
        footer_height = 12
        lane_gap = 35
        max_label_y = min(
            base_y - (label_height + footer_height) - 2, min_label_y + 4 * lane_gap
        )
        lane_count = max(1, (max_label_y - min_label_y) // lane_gap + 1)
        lane_right_edges = [pad_l - 1] * lane_count

        for freq_hz, callsign in sorted(visible_spots.values()):
            x = frequency_to_x(freq_hz)
            spot_tag = f"dxspot_{round(freq_hz)}"
            spot_tags = ("dx_spot_label", spot_tag)
            card_tags = ("dx_spot_card", spot_tag)
            freq_text = f"{freq_hz / 1000.0:.1f} kHz"
            canvas.create_line(
                x, top_y, x, base_y, fill=THEME["scope_spot"], dash=(2, 3),
                width=1, tags=("dx_spot_marker", spot_tag)
            )
            label_width = max(56, len(callsign) * 9 + 12, len(freq_text) * 6 + 10)
            label_left = max(pad_l, min(w - pad_r - label_width, x - label_width // 2))
            lane = next(
                (
                    idx for idx, right_edge in enumerate(lane_right_edges)
                    if label_left >= right_edge + 3
                ),
                min(range(lane_count), key=lambda idx: lane_right_edges[idx]),
            )
            label_right = label_left + label_width
            lane_right_edges[lane] = label_right
            label_y = min_label_y + lane * lane_gap
            canvas.create_rectangle(
                label_left, label_y, label_right, label_y + label_height,
                fill="#0f1722", outline=THEME["scope_spot"], tags=spot_tags
            )
            canvas.create_text(
                (label_left + label_right) // 2, label_y + label_height // 2,
                text=callsign, fill="#ffffff",
                font=("Consolas", 10, "bold"), tags=spot_tags
            )
            footer_top = label_y + label_height
            canvas.create_rectangle(
                label_left, footer_top, label_right, footer_top + footer_height,
                fill="#0a1017", outline="#3c4b5e", tags=card_tags
            )
            canvas.create_text(
                (label_left + label_right) // 2, footer_top + footer_height // 2,
                text=freq_text, fill="#cbd5e1",
                font=("Consolas", 7, "bold"), tags=card_tags
            )

    canvas.create_text(pad_l, h - 9, text=f"-{span_khz:g} kHz", fill=THEME["muted"], font=("Consolas", 8), anchor="w")
    if scope_center_hz is not None:
        canvas.create_text(
            center_x, h - 9,
            text=f"{scope_center_hz / 1_000_000.0:.3f} MHz",
            fill=THEME["scope_center"], font=("Consolas", 8, "bold")
        )
    canvas.create_text(w - pad_r, h - 9, text=f"+{span_khz:g} kHz", fill=THEME["muted"], font=("Consolas", 8), anchor="e")