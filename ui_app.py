import time
import threading
import json
import os
import csv
import math
import queue
import tkinter as tk
from datetime import datetime, timezone
from typing import Optional
from tkinter import ttk, messagebox, simpledialog, filedialog

from civ_protocol import (
    DEFAULT_PORT,
    DEFAULT_BAUD,
    MEMORIES_FILE,
    CONFIG_FILE,
    SMETER_RETAIN_DEFAULT,
    parse_civ_address,
    format_civ_address,
    format_hz_lcd,
    load_config,
    save_config,
    format_s_level,
    load_memories,
    save_memories,
    write_json_atomic as _write_json_atomic,
    IC7400Controller,
)
from cat4om_protocol import CAT4OMController
from local_gemma import LocalGemmaAssistant, ScanDecision
from radio_audio import RadioAudioError, capture_input_audio, list_input_devices
from dx_cluster_client import (
    DXClusterClient,
    parse_dx_spot_line,
    send_callsign_to_log4om,
)
from scanner_controller import ScannerController
from propagation import locator_to_coordinates
from propagation_window import PropagationWindow
from widgets import (
    THEME,
    Rounded3DButton,
    format_filter_badge,
    render_smeter_canvas,
    render_filter_canvas,
    render_scope_canvas,
)
from dx_cluster import (
    band_for_frequency,
    normalize_callsign,
)

DX_FLAG_ATLAS_FILE = os.path.join(os.path.dirname(__file__), "assets", "dx_flags.png")
DX_FLAG_INDEX_FILE = os.path.join(os.path.dirname(__file__), "assets", "dx_flags.json")
AUDIO_ANALYSIS_ENABLED = True
SCOPE_SPANS_KHZ = ("10", "15", "25", "50", "100")
SHIFT_MASK = 0x0001
BAND_STACKS = (
    ("160m", 1), ("80m", 2), ("40m", 3),
    ("30m", 4), ("20m", 5), ("17m", 6),
    ("15m", 7), ("12m", 8), ("10m", 9),
    ("6m", 10), ("2m", 11), ("GEN", 12),
)


RADIO_THREAD_JOIN_TIMEOUT = 1.0
EIBI_SCHEDULE_FILE = "ic7400_eibi.json"
EIBI_TEXT_FIELDS = (
    "time", "days", "itu", "station", "language", "target", "remarks",
    "power", "start", "stop",
)


def save_eibi_schedule(filepath, schedule, status):
    _write_json_atomic(filepath, {"status": status, "schedule": schedule})


def _update_config_atomic(filepath, updates):
    try:
        with open(filepath, encoding="utf-8") as file:
            config = json.load(file)
    except FileNotFoundError:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("Il file di configurazione non contiene un oggetto valido.")
    config.update(updates)
    _write_json_atomic(filepath, config)


def save_station_settings(filepath, callsign, locator):
    _update_config_atomic(filepath, {"station_callsign": callsign, "station_locator": locator})


def load_saved_eibi_schedule(filepath):
    with open(filepath, encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, dict):
        raise ValueError("Il file EIBI salvato non contiene un oggetto valido.")
    schedule = data.get("schedule")
    status = data.get("status")
    if not isinstance(schedule, list) or not schedule or not isinstance(status, str):
        raise ValueError("Il file EIBI salvato non contiene un elenco valido.")
    for record in schedule:
        if not isinstance(record, dict):
            raise ValueError("Il file EIBI salvato contiene una riga non valida.")
        frequency = record.get("frequency_khz")
        if (
            isinstance(frequency, bool)
            or not isinstance(frequency, (int, float))
            or not math.isfinite(frequency)
            or frequency <= 0
            or any(not isinstance(record.get(field), str) for field in EIBI_TEXT_FIELDS)
        ):
            raise ValueError("Il file EIBI salvato contiene una riga non valida.")
    return schedule, status


def load_eibi_schedule(filepath):
    def read_schedule(encoding):
        with open(filepath, encoding=encoding, newline="") as csv_file:
            reader = csv.DictReader(csv_file, delimiter=";")
            columns = {}
            for heading in reader.fieldnames or ():
                name = heading.split(":", 1)[0].strip().casefold()
                if name:
                    columns[name] = heading

            frequency_column = next(
                (columns[name] for name in ("khz", "frequency", "freq") if name in columns),
                None,
            )
            if frequency_column is None:
                raise ValueError("Il CSV non contiene una colonna di frequenza kHz.")

            def value(row, *names):
                column = next(
                    (columns[name] for name in names if name in columns),
                    None,
                )
                return (row.get(column) or "").strip() if column else ""

            records = []
            skipped = 0
            for row in reader:
                try:
                    frequency_khz = float(
                        (row.get(frequency_column) or "").strip().replace(",", ".")
                    )
                except ValueError:
                    skipped += 1
                    continue
                if not math.isfinite(frequency_khz) or frequency_khz <= 0:
                    skipped += 1
                    continue
                records.append({
                    "frequency_khz": frequency_khz,
                    "time": value(row, "time(utc)", "time", "utc"),
                    "days": value(row, "days"),
                    "itu": value(row, "itu"),
                    "station": value(row, "station"),
                    "language": value(row, "lng", "language"),
                    "target": value(row, "target"),
                    "remarks": value(row, "remarks", "remark"),
                    "power": value(row, "p", "power"),
                    "start": value(row, "start"),
                    "stop": value(row, "stop"),
                })
            if not records:
                raise ValueError("Il CSV non contiene frequenze valide.")
            return records, skipped

    try:
        return read_schedule("utf-8-sig")
    except UnicodeDecodeError:
        return read_schedule("cp1252")


def _tk_event_handler(callback):
    def handle_event(event):
        del event
        return callback()

    return handle_event


class CATApp:
    def __init__(self, root):
        self.root = root
        self._ui_thread_id = threading.get_ident()
        self._ui_callbacks = queue.Queue()
        self._ui_dispatch_after_id = None
        self._closing = False
        self.cfg = load_config(CONFIG_FILE)
        self.root.title("IC-7400 CAT Station Control")
        self.root.geometry("1440x900")
        self.root.state("zoomed")
        self.root.minsize(1280, 800)
        self.root.configure(bg=THEME["bg"])

        self._setup_styles()

        self.rig = None
        self.running = False
        self._psk_last_request = float("-inf")
        self.scanning = False
        self._radio_threads = set()
        self._radio_thread_lock = threading.Lock()
        self._radio_stop_event = threading.Event()
        self.probing_vfo = False
        self.tuning = False
        self.last_freq = None
        self.active_vfo = "A"
        self._vfo_sync_enabled = True
        self.vfo_a_hz = None
        self.vfo_b_hz = None
        self._vfo_copy_hint = ""
        self.vfo_step_hz = 100
        self.frequency_stepping = False
        self.vfo_step_buttons = {}

        self.current_mode = "USB"
        self.current_filter = "FIL1"
        self.pbt_pair = None
        self._cw_pbt_baseline = None
        self.preamp_label = "P.AMP --"
        self.att_label = "ATT --"
        self.memories = load_memories(MEMORIES_FILE)
        self.eibi_schedule = []
        self.eibi_status = "Nessun file caricato"
        self._restore_eibi_schedule()

        self.scope_points = []
        self.scope_center_hz = None
        self.scope_view_center_hz = None
        self.scope_cursor_x = None
        self.scope_cursor_frequency_hz = None
        self.scope_peaks_marked = False
        self.scope_peak_frequencies = []
        self.scanner_controller = ScannerController()
        self.gemma_assistant = LocalGemmaAssistant(
            model=str(self.cfg.get("gemma_model", "gemma")),
            base_url=str(
                self.cfg.get(
                    "gemma_base_url", "http://127.0.0.1:11434"
                )
            ),
        )
        self.gemma_enabled_var = tk.BooleanVar(
            value=bool(self.cfg.get("gemma_enabled", False))
        )
        self.gemma_status_var = tk.StringVar(
            value=(
                "In attesa della prossima scansione."
                if self.gemma_enabled_var.get()
                else "Analisi Gemma disattivata."
            )
        )
        self.audio_analyzing = False
        self.gemma_busy = False
        self.gemma_results = []
        self.gemma_progress = ""
        self.gemma_filter_advice = None
        self.gemma_advice_applying = False

        self.dx_socket = None
        self.dx_thread = None
        self.dx_connected = False
        self.dx_login_sent = False
        self.dx_client = DXClusterClient(
            dispatch=self._dispatch_to_ui,
            on_line=self._process_dx_line,
            on_connected=self._set_dx_connected,
            on_error=self._set_dx_error,
            on_disconnected=self._set_dx_disconnected,
            on_socket_changed=self._set_dx_socket,
        )
        self.dx_spots = []
        configured_favorites = self.cfg.get("dx_favorites", [])
        if not isinstance(configured_favorites, (list, tuple, set)):
            configured_favorites = []
        self.dx_favorites = {
            normalize_callsign(callsign)
            for callsign in configured_favorites
            if isinstance(callsign, str) and normalize_callsign(callsign)
        }
        self.dx_servers = self._normalize_dx_servers(self.cfg.get("dx_servers", []))

        self._last_s_raw = 0
        self._peak_s_raw = 0
        self._peak_s_time = 0.0
        self.retain_var = tk.DoubleVar(value=SMETER_RETAIN_DEFAULT)

        self.mode_buttons = {}
        self.filter_buttons = {}
        self.band_buttons = {}
        self.band_switching = False

        self._build_header()
        self._build_dx_header()
        self._build_main_grid()
        self._update_mode_filter_buttons()
        self._start_smeter_retain_tick()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._ui_dispatch_after_id = self.root.after(
            40, self._drain_ui_callbacks
        )

    def _dispatch_to_ui(self, callback, *args):
        if getattr(self, "_closing", False):
            return
        if not hasattr(self, "_ui_thread_id"):
            self.root.after(0, callback, *args)
        elif threading.get_ident() == self._ui_thread_id:
            self.root.after(0, callback, *args)
        else:
            self._ui_callbacks.put((callback, args))

    def _drain_ui_callbacks(self):
        if self._closing:
            return
        try:
            while not self._closing:
                try:
                    callback, args = self._ui_callbacks.get_nowait()
                except queue.Empty:
                    break
                callback(*args)
        finally:
            if not self._closing:
                self._ui_dispatch_after_id = self.root.after(
                    40, self._drain_ui_callbacks
                )

    def _on_vfo_sync_changed(self, *_args):
        self._vfo_sync_enabled = bool(self.vfo_sync_var.get())

    def _get_retain_seconds(self):
        try:
            val = float(self.retain_var.get())
            return max(1.0, min(10.0, val))
        except (ValueError, tk.TclError):
            return SMETER_RETAIN_DEFAULT

    def _setup_styles(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Dark.TCombobox",
            fieldbackground=THEME["surface"],
            background=THEME["card"],
            foreground=THEME["fg"],
            arrowcolor=THEME["fg"],
            bordercolor=THEME["border"],
            lightcolor=THEME["border"],
            darkcolor=THEME["border"],
            padding=3,
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", THEME["surface"]), ("!readonly", THEME["surface"])],
            foreground=[("readonly", THEME["fg"]), ("!readonly", THEME["fg"])],
            selectbackground=[("readonly", THEME["surface"]), ("!readonly", THEME["surface"])],
            selectforeground=[("readonly", THEME["fg"]), ("!readonly", THEME["fg"])],
        )

        style.configure(
            "DX.Treeview",
            background=THEME["surface"],
            foreground="#f8fafc",
            fieldbackground=THEME["surface"],
            bordercolor=THEME["border"],
            borderwidth=0,
            rowheight=32,
            font=("Segoe UI", 10),
        )
        style.map(
            "DX.Treeview",
            background=[("selected", THEME["btn_active"])],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "DX.Treeview.Heading",
            background=THEME["card"],
            foreground="#e2e8f0",
            bordercolor=THEME["border"],
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padding=(6, 5),
        )
        style.map(
            "DX.Treeview.Heading",
            background=[("active", THEME["border_hi"])],
            foreground=[("active", "#ffffff")],
        )

    def _make_card(self, parent, title=None):
        outer = tk.Frame(
            parent, bg=THEME["panel"],
            highlightbackground=THEME["border"], highlightthickness=1
        )
        if title:
            top_bar = tk.Frame(outer, bg=THEME["panel"], padx=10, pady=4)
            top_bar.pack(fill="x")
            tk.Label(
                top_bar, text=title.upper(),
                font=("Segoe UI", 9, "bold"), fg=THEME["fg"], bg=THEME["panel"]
            ).pack(side="left")

        body = tk.Frame(outer, bg=THEME["panel"], padx=10, pady=8)
        body.pack(fill="both", expand=True)
        return outer, body

    def _make_entry(self, parent, width=12, initial=""):
        ent = tk.Entry(
            parent, width=width, font=("Consolas", 10),
            bg=THEME["surface"], fg=THEME["fg"],
            insertbackground=THEME["fg"],
            highlightbackground=THEME["border"], highlightcolor=THEME["accent"],
            highlightthickness=1, relief="flat"
        )
        if initial:
            ent.insert(0, initial)
        return ent

    def _make_button(self, parent, text, command, variant="default", padx=10, pady=4, font_size=9):
        padx_val = int(padx)
        pady_val = int(pady)
        if variant == "primary":
            bg, hover, fg, bd = THEME["accent"], THEME["accent_hover"], "#ffffff", THEME["accent_hover"]
        elif variant == "success":
            bg, hover, fg, bd = "#166534", "#15803d", "#bbf7d0", "#22c55e"
        elif variant == "danger":
            bg, hover, fg, bd = THEME["danger"], THEME["danger_hover"], "#ffffff", THEME["danger_hover"]
        else:
            bg, hover, fg, bd = THEME["card"], THEME["border_hi"], THEME["fg"], THEME["border_hi"]

        return tk.Button(
            parent, text=text, command=command,
            font=("Segoe UI", int(font_size), "bold"),
            bg=bg, fg=fg, activebackground=hover, activeforeground="#ffffff",
            highlightbackground=bd, highlightthickness=1,
            relief="flat", padx=padx_val, pady=pady_val, cursor="hand2"
        )

    def _build_header(self):
        header = tk.Frame(
            self.root, bg=THEME["panel"], padx=14, pady=8,
            highlightbackground=THEME["border"], highlightthickness=1
        )
        header.pack(fill="x", padx=12, pady=(10, 8))

        self.status_badge = tk.Label(
            header, text="● OFFLINE",
            font=("Segoe UI", 9, "bold"), fg=THEME["muted"], bg=THEME["surface"],
            padx=10, pady=3, highlightbackground=THEME["border"], highlightthickness=1
        )
        self.status_badge.pack(side="left", padx=(0, 14))

        tk.Label(
            header, text="Modalità:", font=("Segoe UI", 9),
            fg=THEME["muted"], bg=THEME["panel"]
        ).pack(side="left")
        self.connection_mode_combo = ttk.Combobox(
            header, values=("Diretta", "CAT4OM"), width=9,
            state="readonly", style="Dark.TCombobox"
        )
        self.connection_mode_combo.set(
            "CAT4OM" if self.cfg.get("connection_mode") == "cat4om" else "Diretta"
        )
        self.connection_mode_combo.pack(side="left", padx=(5, 12))
        self.connection_mode_combo.bind(
            "<<ComboboxSelected>>", self._on_connection_mode_change
        )

        self._make_button(
            header, "Impostazioni", self.open_settings,
            variant="default", padx=10, pady=3
        ).pack(side="left")

        self._make_button(
            header, "Memorie", self.open_memory_window,
            variant="default", padx=10, pady=3
        ).pack(side="left", padx=(6, 0))

        self._make_button(
            header, "Propagazione", self.open_propagation_window,
            variant="default", padx=10, pady=3
        ).pack(side="left", padx=(6, 0))

        self.vfo_sync_var = tk.BooleanVar(value=True)
        self.vfo_sync_var.trace_add("write", self._on_vfo_sync_changed)
        tk.Checkbutton(
            header, text="Sync VFO", variable=self.vfo_sync_var,
            font=("Segoe UI", 9, "bold"),
            bg=THEME["panel"], fg=THEME["fg"], selectcolor=THEME["surface"],
            activebackground=THEME["panel"], activeforeground=THEME["fg"],
            highlightthickness=0
        ).pack(side="left", padx=(14, 10))

        self.btn_connect = self._make_button(
            header, "Connetti Radio", self._toggle_radio_from_header,
            variant="default", padx=10, pady=3
        )
        self.btn_connect.pack(side="left", padx=(0, 8))

        self.dx_connect_btn = self._make_button(
            header, "Connetti DX-CLUSTER", self._toggle_dx_from_header,
            variant="default", padx=8, pady=3
        )
        self.dx_connect_btn.pack(side="left", padx=(0, 10))

        self.dx_status_var = tk.StringVar(value="● Disconnesso")
        tk.Label(
            header, textvariable=self.dx_status_var,
            font=("Segoe UI", 9, "bold"), fg=THEME["muted"], bg=THEME["panel"]
        ).pack(side="left", padx=(10, 10))

        self.clock_mode_var = tk.StringVar(
            value="UTC" if str(self.cfg.get("clock_mode", "UTC")).upper() == "UTC" else "Locale"
        )
        clock_combo = ttk.Combobox(
            header, textvariable=self.clock_mode_var,
            values=("UTC", "Locale"), width=7,
            state="readonly", style="Dark.TCombobox"
        )
        clock_combo.pack(side="right", padx=(5, 6))
        clock_combo.bind(
            "<<ComboboxSelected>>",
            lambda _event: save_config(CONFIG_FILE, {"clock_mode": self.clock_mode_var.get()}),
        )
        self.clock_label = tk.Label(
            header, text="", width=10,
            font=("Consolas", 10, "bold"), fg=THEME["fg"], bg=THEME["surface"],
            padx=6, pady=3
        )
        self.clock_label.pack(side="right")
        self._update_clock()

    def _build_dx_header(self):
        # DX Cluster fields and connection controls live in the Settings dialog.
        self.dx_host_entry = None
        self.dx_port_entry = None
        self.dx_call_entry = None
        self.dx_pass_entry = None
        self.dx_server_combo = None

    def _update_clock(self):
        try:
            mode = getattr(self, "clock_mode_var", None)
            if mode is not None and mode.get() == "UTC":
                text = datetime.now(timezone.utc).strftime("%H:%M:%S UTC")
            else:
                text = datetime.now().strftime("%H:%M:%S")
            if hasattr(self, "clock_label"):
                self.clock_label.config(text=text)
            self.root.after(1000, self._update_clock)
        except tk.TclError:
            pass

    def _settings_tab_exists(self, index):
        notebook = getattr(self, "_settings_notebook", None)
        if notebook is None:
            return False
        try:
            return notebook.winfo_exists() and len(notebook.tabs()) > index
        except tk.TclError:
            return False

    @staticmethod
    def _widget_text(widget, fallback=""):
        if widget is None or not hasattr(widget, "get"):
            return str(fallback)
        try:
            if hasattr(widget, "winfo_exists") and not widget.winfo_exists():
                return str(fallback)
            return str(widget.get())
        except tk.TclError:
            return str(fallback)

    def _reload_saved_config(self):
        loaded = load_config(CONFIG_FILE)
        if isinstance(loaded, dict):
            self.cfg.update(loaded)
        return self.cfg

    def _toggle_radio_from_header(self):
        if getattr(self, "running", False):
            self.toggle_connect()
            return
        self._reload_saved_config()
        mode = self.connection_mode_combo.get()
        if mode == "CAT4OM":
            host_entry = getattr(self, "cat4om_host_entry", None)
            port_entry = getattr(self, "cat4om_port_entry", None)
            host = self._widget_text(
                host_entry, self.cfg.get("cat4om_host", "")
            ).strip()
            port = self._widget_text(
                port_entry, self.cfg.get("cat4om_port", 17301)
            ).strip()
            configured = bool(host) and bool(port)
        else:
            port_entry = getattr(self, "port_entry", None)
            civ_entry = getattr(self, "civ_entry", None)
            port = self._widget_text(
                port_entry, self.cfg.get("port", "")
            ).strip()
            civ = self._widget_text(
                civ_entry, self.cfg.get("civ_addr", "")
            ).strip()
            configured = bool(port) and bool(civ)
        if not configured:
            self.open_settings()
            if self._settings_tab_exists(0):
                self._settings_notebook.select(0)
            return
        self.toggle_connect()

    def _toggle_dx_from_header(self):
        self.toggle_dx_cluster()

    def open_settings(self):
        try:
            settings_window = getattr(self, "_settings_window", None)
            if settings_window is not None and settings_window.winfo_exists():
                settings_window.lift()
                settings_window.focus_set()
                return
        except tk.TclError:
            pass

        dialog = tk.Toplevel(self.root)
        dialog.title("Impostazioni")
        dialog.configure(bg=THEME["bg"])
        dialog.geometry("900x560")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        self._settings_window = dialog

        notebook = ttk.Notebook(dialog)
        self._settings_notebook = notebook
        notebook.pack(fill="both", expand=True, padx=12, pady=12)
        connection = tk.Frame(notebook, bg=THEME["panel"], padx=16, pady=16)
        dx_cluster = tk.Frame(notebook, bg=THEME["panel"], padx=16, pady=16)
        station = tk.Frame(notebook, bg=THEME["panel"], padx=16, pady=16)
        audio = tk.Frame(notebook, bg=THEME["panel"], padx=16, pady=16)
        ollama = tk.Frame(notebook, bg=THEME["panel"], padx=16, pady=16)
        notebook.add(connection, text="Radio")
        notebook.add(dx_cluster, text="DX Cluster")
        notebook.add(station, text="Stazione")
        notebook.add(audio, text="Audio")
        notebook.add(ollama, text="Ollama")

        tk.Label(
            connection, text="Connessione radio",
            font=("Segoe UI", 11, "bold"), fg=THEME["fg"], bg=THEME["panel"]
        ).pack(anchor="w", pady=(0, 12))

        self.direct_connection_frame = tk.Frame(connection, bg=THEME["panel"])
        tk.Label(
            self.direct_connection_frame, text="Port:",
            font=("Segoe UI", 9), fg=THEME["muted"], bg=THEME["panel"]
        ).pack(side="left")
        self.port_entry = self._make_entry(
            self.direct_connection_frame, width=10,
            initial=str(self.cfg.get("port", DEFAULT_PORT))
        )
        self.port_entry.pack(side="left", padx=(5, 16))
        tk.Label(
            self.direct_connection_frame, text="Baud:",
            font=("Segoe UI", 9), fg=THEME["muted"], bg=THEME["panel"]
        ).pack(side="left")
        self.baud_combo = ttk.Combobox(
            self.direct_connection_frame, values=["1200", "4800", "9600", "19200"],
            width=8, style="Dark.TCombobox"
        )
        self.baud_combo.set(str(self.cfg.get("baud", DEFAULT_BAUD)))
        self.baud_combo.pack(side="left", padx=(5, 16))
        tk.Label(
            self.direct_connection_frame, text="CI-V Address:",
            font=("Segoe UI", 9), fg=THEME["muted"], bg=THEME["panel"]
        ).pack(side="left")
        self.civ_entry = self._make_entry(
            self.direct_connection_frame, width=8,
            initial=str(self.cfg.get("civ_addr", "66h"))
        )
        self.civ_entry.pack(side="left", padx=(5, 0))

        self.cat4om_connection_frame = tk.Frame(connection, bg=THEME["panel"])
        fields = [
            ("Host:", "cat4om_host", "127.0.0.1", 16),
            ("Porta gruppo:", "cat4om_port", 17301, 8),
            ("Radio ID:", "cat4om_radio_id", "", 12),
        ]
        for label, key, default, width in fields:
            tk.Label(
                self.cat4om_connection_frame, text=label,
                font=("Segoe UI", 9), fg=THEME["muted"], bg=THEME["panel"]
            ).pack(side="left")
            entry = self._make_entry(
                self.cat4om_connection_frame, width=width,
                initial=str(self.cfg.get(key, default))
            )
            entry.pack(side="left", padx=(5, 10))
            setattr(
                self,
                {"cat4om_host": "cat4om_host_entry", "cat4om_port": "cat4om_port_entry",
                 "cat4om_radio_id": "cat4om_radio_entry"}[key],
                entry,
            )
        tk.Label(
            self.cat4om_connection_frame, text="Password:",
            font=("Segoe UI", 9), fg=THEME["muted"], bg=THEME["panel"]
        ).pack(side="left")
        self.cat4om_password_entry = self._make_entry(
            self.cat4om_connection_frame, width=10,
            initial=str(self.cfg.get("cat4om_password", ""))
        )
        self.cat4om_password_entry.configure(show="*")
        self.cat4om_password_entry.pack(side="left", padx=(5, 0))

        self.dialog_btn_connect = self._make_button(
            connection,
            "Disconnetti Radio" if getattr(self, "running", False) else "Connetti Radio",
            self.toggle_connect, variant="primary", padx=14, pady=4
        )
        self.dialog_btn_connect.pack(anchor="w", pady=(18, 0))
        self._on_connection_mode_change()

        self._build_audio_settings(audio, dialog)
        self._build_ollama_settings(ollama, dialog)

        tk.Label(
            dx_cluster, text="DX Cluster",
            font=("Segoe UI", 11, "bold"), fg=THEME["fg"], bg=THEME["panel"]
        ).pack(anchor="w", pady=(0, 12))
        dx_fields = tk.Frame(dx_cluster, bg=THEME["panel"])
        dx_fields.pack(fill="x")
        for label, key, default, width, secret in (
            ("Server:", "dx_host", "dxc.nc7j.com", 18, False),
            ("Porta:", "dx_port", 7373, 7, False),
            ("Nominativo:", "dx_call", "", 12, False),
            ("Password:", "dx_password", "", 12, True),
        ):
            tk.Label(
                dx_fields, text=label, font=("Segoe UI", 9),
                fg=THEME["muted"], bg=THEME["panel"]
            ).pack(side="left")
            entry = self._make_entry(dx_fields, width=width, initial=str(self.cfg.get(key, default)))
            if secret:
                entry.configure(show="*")
            entry.pack(side="left", padx=(5, 10))
            setattr(
                self,
                {"dx_host": "dx_host_entry", "dx_port": "dx_port_entry",
                 "dx_call": "dx_call_entry", "dx_password": "dx_pass_entry"}[key],
                entry,
            )

        saved_row = tk.Frame(dx_cluster, bg=THEME["panel"])
        saved_row.pack(fill="x", pady=(14, 8))
        tk.Label(
            saved_row, text="Server salvati:", font=("Segoe UI", 9),
            fg=THEME["muted"], bg=THEME["panel"]
        ).pack(side="left")
        self.dx_server_combo = ttk.Combobox(
            saved_row, width=24, state="readonly", style="Dark.TCombobox",
            values=self._dx_server_labels()
        )
        self.dx_server_combo.pack(side="left", padx=(5, 5))
        self.dx_server_combo.bind(
            "<<ComboboxSelected>>", _tk_event_handler(self.recall_dx_server)
        )
        self._make_button(saved_row, "Salva", self.save_dx_server, pady=3, padx=7).pack(side="left", padx=2)
        self._make_button(saved_row, "Richiama", self.recall_dx_server, pady=3, padx=7).pack(side="left", padx=2)
        self._make_button(saved_row, "Elimina", self.delete_dx_server, variant="danger", pady=3, padx=7).pack(side="left", padx=2)

        dx_actions = tk.Frame(dx_cluster, bg=THEME["panel"])
        dx_actions.pack(fill="x", pady=(10, 0))
        self.dialog_dx_connect_btn = self._make_button(
            dx_actions,
            "Disconnetti DX-CLUSTER" if getattr(self, "dx_connected", False) else "Connetti DX-CLUSTER",
            self.toggle_dx_cluster, variant="primary", pady=4, padx=12
        )
        self.dialog_dx_connect_btn.pack(side="left")

        tk.Label(
            station, text="Informazioni stazione",
            font=("Segoe UI", 11, "bold"), fg=THEME["fg"], bg=THEME["panel"]
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 16))
        tk.Label(
            station, text="Nominativo:", font=("Segoe UI", 9),
            fg=THEME["muted"], bg=THEME["panel"]
        ).grid(row=1, column=0, sticky="w", pady=6)
        self.station_callsign_var = tk.StringVar(
            master=dialog, value=str(self.cfg.get("station_callsign", ""))
        )
        self.station_callsign_entry = self._make_entry(station, width=20)
        self.station_callsign_entry.config(textvariable=self.station_callsign_var)
        self.station_callsign_entry.grid(row=1, column=1, sticky="w", padx=(12, 0), pady=6)
        tk.Label(
            station, text="QTH locator:", font=("Segoe UI", 9),
            fg=THEME["muted"], bg=THEME["panel"]
        ).grid(row=2, column=0, sticky="w", pady=6)
        self.station_locator_var = tk.StringVar(
            master=dialog, value=str(self.cfg.get("station_locator", ""))
        )
        self.station_locator_entry = self._make_entry(station, width=20)
        self.station_locator_entry.config(textvariable=self.station_locator_var)
        self.station_locator_entry.grid(row=2, column=1, sticky="w", padx=(12, 0), pady=6)
        tk.Label(
            station, text="Coordinate (centro locator):", font=("Segoe UI", 9),
            fg=THEME["muted"], bg=THEME["panel"]
        ).grid(row=3, column=0, sticky="w", pady=6)
        self.station_coordinates_var = tk.StringVar(master=dialog)
        tk.Entry(
            station, textvariable=self.station_coordinates_var,
            state="readonly", readonlybackground=THEME["surface"],
            fg=THEME["fg"], font=("Consolas", 10), width=38,
            relief="flat", highlightthickness=1,
            highlightbackground=THEME["border"],
        ).grid(row=3, column=1, sticky="w", padx=(12, 0), pady=6)
        self.station_locator_var.trace_add("write", self._update_station_coordinates)
        self._update_station_coordinates()
        self._make_button(
            station, "Salva", self.save_station_info, variant="primary", pady=4
        ).grid(row=4, column=0, sticky="w", pady=(18, 0))
        self.station_save_status_var = tk.StringVar(master=dialog)
        tk.Label(
            station, textvariable=self.station_save_status_var,
            font=("Segoe UI", 9), fg=THEME["freq_fg"], bg=THEME["panel"]
        ).grid(row=4, column=1, sticky="w", padx=(12, 0), pady=(18, 0))
        self.station_callsign_var.trace_add("write", self._clear_station_save_status)
        self.station_locator_var.trace_add("write", self._clear_station_save_status)
        self._set_connection_inputs_state(not getattr(self, "running", False))

    def _build_audio_settings(self, parent, dialog):
        tk.Label(
            parent,
            text="Ingresso audio per l'analisi DSP",
            font=("Segoe UI", 11, "bold"),
            fg=THEME["fg"],
            bg=THEME["panel"],
        ).pack(anchor="w", pady=(0, 12))
        tk.Label(
            parent,
            text=(
                "Seleziona il dispositivo da cui acquisire l'audio della radio. "
                "L'elenco mostra solo gli ingressi disponibili."
            ),
            font=("Segoe UI", 9),
            fg=THEME["muted"],
            bg=THEME["panel"],
            wraplength=800,
            justify="left",
        ).pack(anchor="w", pady=(0, 14))
        self.audio_input_device_var = tk.StringVar(
            master=dialog,
            value=str(self.cfg.get("audio_input_device", "2- USB Audio CODEC")),
        )
        self.audio_input_combo = ttk.Combobox(
            parent,
            textvariable=self.audio_input_device_var,
            state="readonly",
            width=72,
            style="Dark.TCombobox",
        )
        self.audio_input_combo.pack(anchor="w", fill="x", pady=(0, 10))
        actions = tk.Frame(parent, bg=THEME["panel"])
        actions.pack(anchor="w")
        self._make_button(
            actions,
            "Aggiorna elenco",
            self._refresh_audio_input_devices,
            pady=4,
        ).pack(side="left", padx=(0, 8))
        self._make_button(
            actions,
            "Salva",
            self.save_audio_input_device,
            variant="primary",
            pady=4,
        ).pack(side="left")
        self.audio_input_status_var = tk.StringVar(master=dialog, value="")
        tk.Label(
            parent,
            textvariable=self.audio_input_status_var,
            font=("Segoe UI", 9),
            fg=THEME["muted"],
            bg=THEME["panel"],
            wraplength=800,
            justify="left",
        ).pack(anchor="w", pady=(12, 0))
        self._audio_input_devices = []
        self._refresh_audio_input_devices()

    def _refresh_audio_input_devices(self):
        try:
            devices = list_input_devices()
        except RadioAudioError as error:
            self._audio_input_devices = []
            self.audio_input_combo.configure(values=())
            self.audio_input_status_var.set(str(error))
            return

        self._audio_input_devices = devices
        current = self.audio_input_device_var.get().strip()
        selected = next(
            (name for name in devices if name.casefold() == current.casefold()),
            None,
        )
        if selected is None and current:
            selected = next(
                (name for name in devices if current.casefold() in name.casefold()),
                None,
            )
        values = list(devices)
        if current and selected is None:
            values.insert(0, current)
        self.audio_input_combo.configure(values=values)
        if selected is not None:
            self.audio_input_device_var.set(selected)
            self.audio_input_status_var.set(
                f"{len(devices)} ingressi disponibili."
            )
        elif devices:
            self.audio_input_device_var.set(devices[0])
            self.audio_input_status_var.set(
                f"{len(devices)} ingressi disponibili."
            )
        else:
            self.audio_input_status_var.set("Nessun ingresso audio disponibile.")

    def save_audio_input_device(self):
        selected = self.audio_input_device_var.get().strip()
        if not selected or selected.casefold() not in {
            name.casefold() for name in self._audio_input_devices
        }:
            messagebox.showwarning(
                "Ingresso audio",
                "Seleziona un ingresso audio attualmente disponibile.",
                parent=self._settings_window,
            )
            return
        try:
            save_config(CONFIG_FILE, {"audio_input_device": selected})
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
            messagebox.showerror(
                "Ingresso audio",
                f"Impossibile salvare il dispositivo audio:\n{error}",
                parent=self._settings_window,
            )
            return
        self.cfg["audio_input_device"] = selected
        self.audio_input_status_var.set(
            f"Ingresso salvato: {selected}"
        )

    def _build_ollama_settings(self, parent, dialog):
        tk.Label(
            parent,
            text="Modello Ollama",
            font=("Segoe UI", 11, "bold"),
            fg=THEME["fg"],
            bg=THEME["panel"],
        ).pack(anchor="w", pady=(0, 12))
        tk.Label(
            parent,
            text=(
                "Aggiorna l'elenco per caricare i modelli installati in Ollama, "
                "poi seleziona quello da usare per l'analisi AI locale."
            ),
            font=("Segoe UI", 9),
            fg=THEME["muted"],
            bg=THEME["panel"],
            wraplength=800,
            justify="left",
        ).pack(anchor="w", pady=(0, 14))
        current_model = str(self.cfg.get("gemma_model", "gemma"))
        self.gemma_model_var = tk.StringVar(master=dialog, value=current_model)
        self.gemma_model_combo = ttk.Combobox(
            parent,
            textvariable=self.gemma_model_var,
            state="readonly",
            width=72,
            values=(current_model,) if current_model else (),
            style="Dark.TCombobox",
        )
        self.gemma_model_combo.pack(anchor="w", fill="x", pady=(0, 10))
        actions = tk.Frame(parent, bg=THEME["panel"])
        actions.pack(anchor="w")
        self._make_button(
            actions,
            "Aggiorna modelli",
            self._refresh_ollama_models,
            pady=4,
        ).pack(side="left", padx=(0, 8))
        self._make_button(
            actions,
            "Salva",
            self.save_ollama_model,
            variant="primary",
            pady=4,
        ).pack(side="left")
        self.ollama_model_status_var = tk.StringVar(master=dialog, value="")
        tk.Label(
            parent,
            textvariable=self.ollama_model_status_var,
            font=("Segoe UI", 9),
            fg=THEME["muted"],
            bg=THEME["panel"],
            wraplength=800,
            justify="left",
        ).pack(anchor="w", pady=(12, 0))
        self._ollama_models = []
        self.ollama_model_status_var.set(
            "Premi «Aggiorna modelli» per interrogare Ollama."
        )

    def _refresh_ollama_models(self):
        current = self.gemma_model_var.get().strip()
        try:
            models = self.gemma_assistant.list_models(timeout=3.0)
        except (RuntimeError, ValueError) as error:
            self._ollama_models = []
            self.gemma_model_combo.configure(
                values=(current,) if current else ()
            )
            self.ollama_model_status_var.set(str(error))
            return

        self._ollama_models = models
        values = list(models)
        if current and current not in models:
            values.insert(0, current)
        self.gemma_model_combo.configure(values=values)
        if not models:
            status = "Ollama non ha modelli installati."
        elif current and current not in models:
            status = (
                f"{len(models)} modelli disponibili. "
                f"Il modello configurato '{current}' non risulta installato."
            )
        else:
            status = f"{len(models)} modelli disponibili."
        self.ollama_model_status_var.set(status)

    def save_ollama_model(self):
        selected = self.gemma_model_var.get().strip()
        if not selected or selected not in self._ollama_models:
            messagebox.showwarning(
                "Modello Ollama",
                "Aggiorna l'elenco e seleziona un modello installato.",
                parent=self._settings_window,
            )
            return
        try:
            save_config(CONFIG_FILE, {"gemma_model": selected})
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
            messagebox.showerror(
                "Modello Ollama",
                f"Impossibile salvare il modello:\n{error}",
                parent=self._settings_window,
            )
            return
        self.cfg["gemma_model"] = selected
        self.gemma_assistant.model = selected
        self.ollama_model_status_var.set(f"Modello salvato: {selected}")

    def _clear_station_save_status(self, *_args):
        self.station_save_status_var.set("")

    def _update_station_coordinates(self, *_args):
        locator = self.station_locator_var.get().strip()
        if not locator:
            self.station_coordinates_var.set("")
            return
        try:
            latitude, longitude = locator_to_coordinates(locator)
        except ValueError:
            self.station_coordinates_var.set("Locator incompleto o non valido")
            return
        self.station_coordinates_var.set(
            f"{abs(latitude):.6f}° {'N' if latitude >= 0 else 'S'}, "
            f"{abs(longitude):.6f}° {'E' if longitude >= 0 else 'W'}"
        )

    def save_station_info(self):
        callsign = self.station_callsign_var.get().strip().upper()
        locator = self.station_locator_var.get().strip().upper()
        if locator:
            try:
                locator_to_coordinates(locator)
            except ValueError as error:
                messagebox.showwarning(
                    "Locator non valido", str(error), parent=self._settings_window
                )
                return
        try:
            save_station_settings(CONFIG_FILE, callsign, locator)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
            messagebox.showerror(
                "Impostazioni stazione",
                f"Impossibile salvare le informazioni della stazione:\n{error}",
                parent=self._settings_window,
            )
            return
        self.cfg.update({"station_callsign": callsign, "station_locator": locator})
        self.station_callsign_var.set(callsign)
        self.station_locator_var.set(locator)
        self.station_save_status_var.set("Informazioni salvate")

    def _build_main_grid(self):
        main = tk.Frame(self.root, bg=THEME["bg"])
        main.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        main.columnconfigure(0, weight=1)
        main.rowconfigure(0, weight=0)
        main.rowconfigure(1, weight=1)

        top_row = tk.Frame(main, bg=THEME["bg"])
        top_row.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
        top_row.columnconfigure(0, weight=58, uniform="top_cols")
        top_row.columnconfigure(1, weight=42, uniform="top_cols")
        top_row.rowconfigure(0, weight=1)

        left_col = tk.Frame(top_row, bg=THEME["bg"])
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        right_col = tk.Frame(top_row, bg=THEME["bg"])
        right_col.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        lower_row = tk.Frame(main, bg=THEME["bg"])
        lower_row.grid(row=1, column=0, sticky="nsew")
        for column, weight in enumerate((3, 5, 2)):
            lower_row.columnconfigure(column, weight=weight, uniform="lower_cols")
        lower_row.rowconfigure(0, weight=1)

        # 1. DISPLAY LCD VERDE (VFO A & VFO B)
        display_row = tk.Frame(left_col, bg=THEME["bg"])
        display_row.pack(fill="x", pady=(0, 8))
        display_row.columnconfigure(0, weight=1)
        display_row.columnconfigure(1, weight=0, minsize=190)
        display_row.rowconfigure(0, weight=1)
        display_row.rowconfigure(1, weight=1)

        lcd_box = tk.Frame(
            display_row, bg=THEME["lcd_bg"], padx=12, pady=8,
            highlightbackground=THEME["lcd_border"], highlightthickness=2
        )
        lcd_box.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        row_a = tk.Frame(lcd_box, bg=THEME["lcd_bg"])
        row_a.pack(fill="x")

        self.vfo_a_badge = tk.Label(
            row_a, text="VFO A", font=("Consolas", 10, "bold"),
            fg=THEME["freq_fg"], bg="#1b543c",
            highlightbackground=THEME["freq_fg"], highlightthickness=1,
            width=6, anchor="center", padx=6, pady=2, cursor="hand2"
        )
        self.vfo_a_badge.pack(side="left", anchor="center")
        self.vfo_a_badge.bind(
            "<Button-1>", _tk_event_handler(lambda: self._on_vfo_row_click("A"))
        )

        self.vfo_a_big_var = tk.StringVar(value="--.---.---")
        self.vfo_a_big_lbl = tk.Label(
            row_a, textvariable=self.vfo_a_big_var,
            font=("Consolas", 24, "bold"), fg=THEME["freq_fg"], bg=THEME["lcd_bg"],
            width=11, anchor="e", cursor="hand2"
        )
        self.vfo_a_big_lbl.pack(side="left", anchor="s", padx=(12, 4))
        self.vfo_a_big_lbl.bind(
            "<Button-1>", _tk_event_handler(lambda: self._on_vfo_row_click("A"))
        )

        self.vfo_a_hz_lbl = tk.Label(
            row_a, text="Hz", font=("Consolas", 16, "bold"),
            fg=THEME["freq_fg"], bg=THEME["lcd_bg"]
        )
        self.vfo_a_hz_lbl.pack(side="left", anchor="s", pady=(0, 4))

        lcd_badges = tk.Frame(row_a, bg=THEME["lcd_bg"])
        lcd_badges.pack(side="right", anchor="center")

        self.lcd_mode_var = tk.StringVar(value=self.current_mode)
        self.lcd_mode_badge = tk.Label(
            lcd_badges, textvariable=self.lcd_mode_var,
            font=("Consolas", 9, "bold"), fg=THEME["freq_fg"], bg="#184734",
            highlightbackground=THEME["lcd_border"], highlightthickness=1,
            padx=7, pady=2
        )
        self.lcd_mode_badge.pack(side="left", padx=(0, 4))

        self.lcd_filter_var = tk.StringVar(
            value=format_filter_badge(self.current_mode, self.current_filter)
        )
        self.lcd_filter_badge = tk.Label(
            lcd_badges, textvariable=self.lcd_filter_var,
            font=("Consolas", 9, "bold"), fg="#d1fae5", bg="#184734",
            highlightbackground=THEME["lcd_border"], highlightthickness=1,
            padx=7, pady=2
        )
        self.lcd_filter_badge.pack(side="left")

        row_b = tk.Frame(lcd_box, bg=THEME["lcd_bg"])
        row_b.pack(fill="x", pady=(4, 0))

        self.vfo_b_badge = tk.Label(
            row_b, text="VFO B", font=("Consolas", 10, "bold"),
            fg="#9be0bc", bg="#153f2e",
            highlightbackground="#3c8064", highlightthickness=1,
            width=6, anchor="center", padx=6, pady=2, cursor="hand2"
        )
        self.vfo_b_badge.pack(side="left", anchor="center")
        self.vfo_b_badge.bind(
            "<Button-1>", _tk_event_handler(lambda: self._on_vfo_row_click("B"))
        )

        self.vfo_b_sub_var = tk.StringVar(value="--.---.---")
        self.vfo_b_sub_lbl = tk.Label(
            row_b, textvariable=self.vfo_b_sub_var,
            font=("Consolas", 13, "bold"), fg="#b8ebd0", bg=THEME["lcd_bg"],
            width=11, anchor="e", cursor="hand2"
        )
        self.vfo_b_sub_lbl.pack(side="left", anchor="s", padx=(12, 4))
        self.vfo_b_sub_lbl.bind(
            "<Button-1>", _tk_event_handler(lambda: self._on_vfo_row_click("B"))
        )

        self.vfo_b_hz_lbl = tk.Label(
            row_b, text="Hz", font=("Consolas", 10, "bold"),
            fg="#9be0bc", bg=THEME["lcd_bg"]
        )
        self.vfo_b_hz_lbl.pack(side="left", anchor="s", pady=(0, 1))

        vfo_btns = tk.Frame(row_b, bg=THEME["lcd_bg"])
        vfo_btns.pack(side="right", anchor="center")

        for txt, cmd in (
            ("Copia VFO", self.copy_vfo_to_input),
            ("Copia Altro VFO", self.copy_other_vfo_to_input),
            ("Leggi Altro VFO", self.probe_inactive_vfo),
        ):
            tk.Button(
                vfo_btns, text=txt, command=cmd,
                font=("Consolas", 7, "bold"),
                bg="#184734", fg="#d1fae5", activebackground="#215e46",
                activeforeground="#ffffff", highlightbackground="#3c8064",
                highlightthickness=1, relief="flat", padx=5, pady=2, cursor="hand2"
            ).pack(side="left", padx=(4, 0))

        self.vfo_delta_var = tk.StringVar(value="Click su VFO A o VFO B per copiare la frequenza in kHz")
        tk.Label(
            lcd_box, textvariable=self.vfo_delta_var,
            font=("Consolas", 8), fg="#9be0bc", bg=THEME["lcd_bg"]
        ).pack(anchor="w", pady=(3, 0))

        quick_controls = tk.Frame(lcd_box, bg=THEME["lcd_bg"])
        quick_controls.pack(fill="x", pady=(6, 0))
        tk.Label(
            quick_controls, text="STEP",
            font=("Segoe UI", 8, "bold"), fg="#9ae6b4", bg=THEME["lcd_bg"]
        ).pack(side="left", padx=(0, 3))
        for label, step_hz in (
            ("10 Hz", 10), ("100 Hz", 100), ("1 kHz", 1000),
            ("5 kHz", 5000), ("10 kHz", 10000), ("1 MHz", 1_000_000),
        ):
            button = self._make_button(
                quick_controls, label,
                lambda value=step_hz: self._select_vfo_step(value),
                padx=4, pady=2, font_size=7
            )
            button.pack(side="left", padx=1)
            self.vfo_step_buttons[step_hz] = button
        self.btn_step_down = self._make_button(
            quick_controls, "-", lambda: self._step_active_frequency(-1),
            padx=5, pady=2, font_size=8
        )
        self.btn_step_down.pack(side="left", padx=(5, 1))
        self.btn_step_up = self._make_button(
            quick_controls, "+", lambda: self._step_active_frequency(1),
            padx=5, pady=2, font_size=8
        )
        self.btn_step_up.pack(side="left", padx=1)
        self.btn_split = self._make_button(
            quick_controls, "SPLIT", self._toggle_split,
            padx=5, pady=2, font_size=7
        )
        self.btn_split.pack(side="left", padx=(5, 1))
        self.btn_vfo_ab = self._make_button(
            quick_controls, "A/B", self._toggle_vfo_ab,
            padx=5, pady=2, font_size=7
        )
        self.btn_vfo_ab.pack(side="left", padx=1)
        self.quick_control_hint_var = tk.StringVar(value="")
        tk.Label(
            lcd_box, textvariable=self.quick_control_hint_var,
            font=("Segoe UI", 7), fg=THEME["muted"], bg=THEME["lcd_bg"]
        ).pack(anchor="w", pady=(2, 0))
        self._select_vfo_step(self.vfo_step_hz)
        self._update_quick_controls_state()
        self._bind_vfo_mousewheel(lcd_box)

        keypad_card, keypad_body = self._make_card(display_row, "TASTIERA FREQUENZA")
        keypad_card.grid(row=0, column=1, rowspan=2, sticky="nsew", padx=(6, 0))
        keypad_grid = tk.Frame(keypad_body, bg=THEME["panel"])
        keypad_grid.pack(fill="both", expand=True)
        for column in range(3):
            keypad_grid.columnconfigure(column, weight=1, uniform="frequency_keys")
        for row in range(5):
            keypad_grid.rowconfigure(row, weight=1, uniform="frequency_key_rows")

        for row, keys in enumerate((("7", "8", "9"), ("4", "5", "6"), ("1", "2", "3"), (".", "0", "DEL"))):
            for column, key in enumerate(keys):
                self._make_button(
                    keypad_grid, key, lambda value=key: self._frequency_key(value),
                    padx=3, pady=2, font_size=9
                ).grid(row=row, column=column, padx=2, pady=2, sticky="nsew")
        self._make_button(
            keypad_grid, "CLR", lambda: self._frequency_key("CLR"),
            variant="danger", padx=3, pady=2, font_size=8
        ).grid(row=4, column=0, padx=2, pady=2, sticky="nsew")
        self._make_button(
            keypad_grid, "SET", lambda: self._frequency_key("SET"),
            variant="primary", padx=3, pady=2, font_size=8
        ).grid(row=4, column=1, columnspan=2, padx=2, pady=2, sticky="nsew")

        qsy_box = tk.Frame(keypad_body, bg=THEME["panel"])
        qsy_box.pack(fill="x", pady=(6, 0))
        tk.Label(
            qsy_box, text="kHz:", font=("Consolas", 8, "bold"),
            fg=THEME["muted"], bg=THEME["panel"]
        ).pack(side="left", padx=(0, 4))
        self.freq_input = tk.Entry(
            qsy_box, width=10, font=("Consolas", 10, "bold"),
            bg=THEME["surface"], fg=THEME["freq_fg"], insertbackground=THEME["freq_fg"],
            highlightbackground=THEME["border_hi"], highlightcolor=THEME["freq_fg"],
            highlightthickness=1, relief="flat"
        )
        self.freq_input.insert(0, "14074.0")
        self.freq_input.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.freq_input.bind("<Return>", _tk_event_handler(self.apply_freq))
        self._make_button(
            qsy_box, "SET", self.apply_freq,
            variant="primary", padx=8, pady=2, font_size=8
        ).pack(side="right")

        # 2. DISPLAY COMPATTO S-METER
        mid_row = tk.Frame(display_row, bg=THEME["bg"])
        mid_row.grid(row=1, column=0, sticky="nsew", padx=(0, 6), pady=(6, 0))

        smeter_card, smeter_body = self._make_card(mid_row)
        smeter_card.pack(fill="x")

        self.smeter_canvas = tk.Canvas(
            smeter_body, height=34, bg=THEME["panel"],
            highlightthickness=0
        )
        self.smeter_canvas.pack(fill="x")
        self.smeter_canvas.bind(
            "<Configure>", _tk_event_handler(self._render_smeter)
        )

        s_foot = tk.Frame(smeter_body, bg=THEME["panel"])
        s_foot.pack(fill="x", pady=(5, 0))

        self.s_text_var = tk.StringVar(value="Livello: --  |  Picco: --")
        tk.Label(
            s_foot, textvariable=self.s_text_var,
            font=("Segoe UI", 9, "bold"), fg=THEME["fg"], bg=THEME["panel"]
        ).pack(side="left")

        tk.Spinbox(
            s_foot, from_=1.0, to=10.0, increment=0.5, width=4,
            textvariable=self.retain_var, font=("Consolas", 9, "bold"),
            bg=THEME["surface"], fg=THEME["fg"], buttonbackground=THEME["card"],
            highlightbackground=THEME["border"], highlightthickness=1, relief="flat"
        ).pack(side="right")

        tk.Label(
            s_foot, text="Retain (s):",
            font=("Segoe UI", 9), fg=THEME["muted"], bg=THEME["panel"]
        ).pack(side="right", padx=(0, 5))

        self._render_smeter()

        controls_card, controls_body = self._make_card(left_col, "CONTROLLI RADIO")
        controls_card.pack(fill="x")

        control_top = tk.Frame(controls_body, bg=THEME["panel"])
        control_top.pack(fill="x")

        afe_card, afe_body = self._make_card(control_top)
        afe_card.pack(side="right", fill="y")
        mf_body = tk.Frame(control_top, bg=THEME["panel"])
        mf_body.pack(side="left", fill="both", expand=True, padx=(0, 8))

        pbt_pair_row = tk.Frame(afe_body, bg=THEME["panel"])
        pbt_pair_row.pack(fill="x", pady=(0, 3))
        pbt_pair_row.columnconfigure(0, weight=1)
        pbt_pair_row.columnconfigure(1, weight=1)

        self.pbt1_pill_var = tk.StringVar(value="P1: --")
        self.pbt1_pill = tk.Label(
            pbt_pair_row, textvariable=self.pbt1_pill_var, width=7,
            font=("Consolas", 8, "bold"), fg=THEME["pbt1_col"], bg=THEME["card"],
            highlightbackground=THEME["border"], highlightthickness=1, pady=3
        )
        self.pbt1_pill.grid(row=0, column=0, padx=(0, 2), sticky="ew")

        self.pbt2_pill_var = tk.StringVar(value="P2: --")
        self.pbt2_pill = tk.Label(
            pbt_pair_row, textvariable=self.pbt2_pill_var, width=7,
            font=("Consolas", 8, "bold"), fg=THEME["pbt2_col"], bg=THEME["card"],
            highlightbackground=THEME["border"], highlightthickness=1, pady=3
        )
        self.pbt2_pill.grid(row=0, column=1, padx=(2, 0), sticky="ew")

        self.preamp_pill_var = tk.StringVar(value="P.AMP --")
        self.preamp_pill = tk.Label(
            afe_body, textvariable=self.preamp_pill_var, width=15,
            font=("Segoe UI", 8, "bold"), fg=THEME["muted"], bg=THEME["card"],
            highlightbackground=THEME["border"], highlightthickness=1, pady=3
        )
        self.preamp_pill.pack(fill="x", pady=(0, 3))

        att_tune_row = tk.Frame(afe_body, bg=THEME["panel"])
        att_tune_row.pack(fill="x")
        att_tune_row.columnconfigure(0, weight=1)
        att_tune_row.columnconfigure(1, weight=1)

        self.att_pill_var = tk.StringVar(value="ATT --")
        self.att_pill = tk.Label(
            att_tune_row, textvariable=self.att_pill_var, width=8,
            font=("Segoe UI", 8, "bold"), fg=THEME["muted"], bg=THEME["card"],
            highlightbackground=THEME["border"], highlightthickness=1, pady=3
        )
        self.att_pill.grid(row=0, column=0, padx=(0, 2), sticky="ew")

        self.btn_tune = tk.Button(
            att_tune_row, text="TUNE", command=self.trigger_tune,
            font=("Segoe UI", 8, "bold"),
            fg="#e2e8f0", bg="#1e3a5f",
            activebackground="#2563eb", activeforeground="#ffffff",
            highlightbackground="#38bdf8", highlightthickness=1,
            relief="flat", padx=6, pady=2, cursor="hand2"
        )
        self.btn_tune.grid(row=0, column=1, padx=(2, 0), sticky="ew")

        tk.Label(
            mf_body, text="MODO & FILTRO",
            font=("Segoe UI", 8, "bold"), fg=THEME["muted"], bg=THEME["panel"]
        ).pack(anchor="w", pady=(0, 4))
        modes_row = tk.Frame(mf_body, bg=THEME["panel"])
        modes_row.pack(fill="x", pady=(0, 5))
        mode_names = ("LSB", "USB", "DIGI", "AM", "CW", "CW-R", "RTTY", "RTTY-R", "FM")
        for idx, m_name in enumerate(mode_names):
            modes_row.columnconfigure(idx, weight=1)
            pad_x = (0, 2) if idx < len(mode_names) - 1 else (0, 0)
            command = (
                self.toggle_digital_mode
                if m_name == "DIGI"
                else lambda m=m_name: self.select_mode(m)
            )
            btn = Rounded3DButton(
                modes_row, text=m_name, command=command,
                width=70, height=30, font_size=8
            )
            btn.grid(row=0, column=idx, padx=pad_x, sticky="ew")
            self.mode_buttons[m_name] = btn

        filt_row = tk.Frame(mf_body, bg=THEME["panel"])
        filt_row.pack(fill="x")
        for idx, f_name in enumerate(("FIL1", "FIL2", "FIL3")):
            filt_row.columnconfigure(idx, weight=1)
            btn = Rounded3DButton(
                filt_row, text=f_name,
                command=lambda f=f_name: self.select_filter(f),
                width=70, height=30, font_size=8
            )
            pad_x = (0, 3) if idx < 2 else (0, 0)
            btn.grid(row=0, column=idx, padx=pad_x, sticky="ew")
            self.filter_buttons[f_name] = btn

        tk.Label(
            controls_body, text="BANDE",
            font=("Segoe UI", 8, "bold"), fg=THEME["muted"], bg=THEME["panel"]
        ).pack(anchor="w", pady=(6, 3))

        band_buttons_frame = tk.Frame(controls_body, bg=THEME["panel"])
        band_buttons_frame.pack(fill="x")
        for column in range(len(BAND_STACKS)):
            band_buttons_frame.columnconfigure(column, weight=1)
        for index, (label, band_code) in enumerate(BAND_STACKS):
            btn = Rounded3DButton(
                band_buttons_frame, label,
                command=lambda code=band_code: self.recall_band_stack(code),
                width=46, height=32, font_size=8
            )
            btn.grid(row=0, column=index, padx=2, sticky="ew")
            self.band_buttons[band_code] = btn
        self._update_band_buttons_state()

        # 4. FINESTRA GRAFICO FILTRO A CAMPANA
        graph_card, graph_body = self._make_card(
            lower_row, "BANDA PASSANTE & TWIN PBT (IF 0 / PBT1 / PBT2)"
        )
        graph_card.grid(row=0, column=0, sticky="nsew", padx=(0, 4))

        self.filter_canvas = tk.Canvas(
            graph_body, height=116, bg=THEME["surface"],
            highlightbackground=THEME["border"], highlightthickness=1
        )
        self.filter_canvas.pack(fill="both", expand=True)
        self.filter_canvas.bind(
            "<Configure>",
            _tk_event_handler(
                lambda: self.draw_filter_graph(
                    self.current_mode, self.current_filter, self.pbt_pair
                )
            ),
        )
        gemma_action_row = tk.Frame(graph_body, bg=THEME["panel"])
        gemma_action_row.pack(fill="x", pady=(5, 0))
        self.btn_apply_gemma_advice = self._make_button(
            gemma_action_row,
            "Applica consigli Gemma",
            self.apply_gemma_filter_advice,
            variant="success",
            pady=3,
        )
        self.btn_apply_gemma_advice.pack(side="right")
        self.btn_apply_gemma_advice.config(state=tk.DISABLED)
        self.gemma_advice_summary_var = tk.StringVar(value="")
        self.gemma_advice_summary_lbl = tk.Label(
            gemma_action_row, textvariable=self.gemma_advice_summary_var,
            font=("Consolas", 8, "bold"), fg="#86efac", bg=THEME["panel"],
            anchor="w", justify="left"
        )
        self.gemma_advice_summary_lbl.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.gemma_advice_summary_lbl.bind(
            "<Configure>",
            lambda event: event.widget.config(wraplength=max(80, event.width - 4)),
        )

        self.draw_filter_graph(self.current_mode, self.current_filter, self.pbt_pair)

        # BAND SCOPE esteso quanto la colonna dei controlli radio.
        card_scope, body_scope = self._make_card(right_col)
        card_scope.pack(fill="both", expand=True)

        sc_top = tk.Frame(body_scope, bg=THEME["panel"])
        sc_top.pack(fill="x", pady=(0, 6))

        self.scope_cursor_info_var = tk.StringVar(
            value="Band Scope  •  -- kHz  •  S-meter --"
        )
        tk.Label(
            sc_top, textvariable=self.scope_cursor_info_var,
            font=("Consolas", 9, "bold"), fg=THEME["freq_fg"],
            bg=THEME["panel"]
        ).pack(side="left")

        sc_params = tk.Frame(sc_top, bg=THEME["panel"])
        sc_params.pack(side="right")

        tk.Label(sc_params, text="SPAN:", font=("Segoe UI", 8, "bold"), fg=THEME["muted"], bg=THEME["panel"]).pack(side="left")
        self.span_combo = ttk.Combobox(
            sc_params, values=SCOPE_SPANS_KHZ, width=4, state="readonly", style="Dark.TCombobox"
        )
        self.span_combo.set("25")
        self.span_combo.pack(side="left", padx=(3, 8))
        self.span_combo.bind(
            "<<ComboboxSelected>>", _tk_event_handler(self.draw_scope_graph)
        )

        tk.Label(sc_params, text="STEP:", font=("Segoe UI", 8, "bold"), fg=THEME["muted"], bg=THEME["panel"]).pack(side="left")
        self.step_combo = ttk.Combobox(
            sc_params, values=["0.5", "1.0", "2.5", "5.0"], width=4, state="readonly", style="Dark.TCombobox"
        )
        self.step_combo.set("2.5")
        self.step_combo.pack(side="left", padx=(3, 0))

        self.scope_canvas = tk.Canvas(
            body_scope, bg=THEME["surface"],
            highlightbackground=THEME["border"], highlightthickness=1, cursor="crosshair"
        )
        self.scope_canvas.pack(fill="both", expand=True)
        self.scope_canvas.bind("<Button-1>", self.on_scope_click)
        self.scope_canvas.bind("<Motion>", self._on_scope_motion)
        self.scope_canvas.bind("<Leave>", self._on_scope_leave)
        self.scope_canvas.bind("<MouseWheel>", self._on_scope_mousewheel)
        self.scope_canvas.bind("<Button-4>", self._on_scope_mousewheel)
        self.scope_canvas.bind("<Button-5>", self._on_scope_mousewheel)
        self.scope_canvas.tag_bind("dx_spot_label", "<Button-1>", self._on_scope_spot_click)
        self.scope_canvas.tag_bind("dx_spot_card", "<Button-1>", self._on_scope_spot_click)
        self.scope_canvas.bind(
            "<Configure>", _tk_event_handler(self.draw_scope_graph)
        )
        self.draw_scope_graph()

        sc_bot = tk.Frame(body_scope, bg=THEME["panel"])
        sc_bot.pack(fill="x", pady=(7, 0))

        self.btn_scan = self._make_button(sc_bot, "▶ Avvia Scan", self.start_scope_scan, variant="success", padx=12, pady=3)
        self.btn_scan.pack(side="left", padx=(0, 6))

        self.btn_stop_scan = self._make_button(sc_bot, "■ Stop", self.stop_scope_scan, variant="default", padx=12, pady=3)
        self.btn_stop_scan.pack(side="left")

        self.btn_scope_peaks = self._make_button(
            sc_bot,
            "Marca picchi",
            self.mark_scope_peaks,
            variant="default",
            padx=7,
            pady=3,
        )
        self.btn_scope_peaks.pack(side="left", padx=(6, 0))
        self.btn_save_scope_frequency = self._make_button(
            sc_bot,
            "Salva freq.",
            self.save_scope_frequency_memory,
            variant="default",
            padx=7,
            pady=3,
        )
        self.btn_save_scope_frequency.pack(side="left", padx=(4, 0))

        tk.Checkbutton(
            sc_bot,
            text="Analisi AI locale",
            variable=self.gemma_enabled_var,
            command=self._on_gemma_toggle,
            font=("Segoe UI", 8),
            fg=THEME["fg"],
            bg=THEME["panel"],
            activeforeground=THEME["fg"],
            activebackground=THEME["panel"],
            selectcolor=THEME["surface"],
        ).pack(side="left", padx=(12, 4))
        tk.Label(
            sc_bot, text="Rotella zoom | Shift+rotella scorri | Click QSY",
            font=("Consolas", 8), fg=THEME["muted"], bg=THEME["panel"]
        ).pack(side="right")

        right_lower_col = tk.Frame(lower_row, bg=THEME["bg"])
        right_lower_col.grid(row=0, column=2, sticky="nsew", padx=(4, 0))
        right_lower_col.columnconfigure(0, weight=1)
        right_lower_col.rowconfigure(0, weight=1)
        right_lower_col.rowconfigure(1, weight=1)

        card_gemma, body_gemma = self._make_card(right_lower_col, "RISULTATO AI LOCALE")
        card_gemma.grid(row=0, column=0, rowspan=2, sticky="nsew")

        gemma_header = tk.Frame(body_gemma, bg=THEME["panel"])
        gemma_header.pack(fill="x", pady=(0, 5))
        self.btn_audio_analyze = self._make_button(
            gemma_header,
            (
                "Analizza audio"
                if AUDIO_ANALYSIS_ENABLED
                else "Analisi audio in pausa"
            ),
            self.analyze_current_audio,
            variant="primary",
            padx=8,
            pady=2,
            font_size=8,
        )
        if not AUDIO_ANALYSIS_ENABLED:
            self.btn_audio_analyze.config(state=tk.DISABLED)
        self.btn_audio_analyze.pack(side="left")
        self.btn_gemma_clear = self._make_button(
            gemma_header,
            "Pulisci",
            self.clear_gemma_result,
            variant="default",
            padx=6,
            pady=2,
            font_size=8,
        )
        self.btn_gemma_clear.pack(side="right")
        gemma_result_box = tk.Frame(
            body_gemma,
            bg=THEME["surface"],
            highlightbackground=THEME["border"],
            highlightthickness=1,
        )
        gemma_result_box.pack(fill="both", expand=True)
        self.gemma_result_text = tk.Text(
            gemma_result_box,
            wrap="word",
            font=("Segoe UI", 9),
            fg=THEME["fg"],
            bg=THEME["surface"],
            insertbackground=THEME["fg"],
            relief="flat",
            borderwidth=0,
            state=tk.DISABLED,
            padx=8,
            pady=6,
            spacing1=1,
            spacing3=2,
        )
        self.gemma_result_scrollbar = tk.Scrollbar(
            gemma_result_box,
            orient="vertical",
            command=self.gemma_result_text.yview,
        )
        self.gemma_result_text.configure(
            yscrollcommand=self.gemma_result_scrollbar.set
        )
        self.gemma_result_text.tag_configure(
            "gemma_origin", foreground="#60a5fa",
            font=("Segoe UI", 9, "bold")
        )
        self.gemma_result_text.tag_configure(
            "gemma_detection", foreground=THEME["fg"],
            font=("Segoe UI", 10, "bold")
        )
        self.gemma_result_text.tag_configure(
            "gemma_dsp", foreground="#c4b5fd"
        )
        self.gemma_result_text.tag_configure(
            "gemma_spot", foreground=THEME["scope_spot"]
        )
        self.gemma_result_text.tag_configure(
            "gemma_fallback", foreground=THEME["s_amber"],
            font=("Segoe UI", 9, "bold")
        )
        self.gemma_result_text.tag_configure(
            "gemma_separator", foreground=THEME["border_hi"]
        )
        self.gemma_result_scrollbar.pack(side="right", fill="y")
        self.gemma_result_text.pack(side="left", fill="both", expand=True)
        self.gemma_status_var.trace_add("write", self._sync_gemma_result)
        self._sync_gemma_result()

        self._build_dx_cluster_panel(lower_row)

    def _build_dx_cluster_panel(self, parent):
        card, body = self._make_card(parent, "DX CLUSTER")
        card.grid(row=0, column=1, sticky="nsew", padx=4)

        status_row = tk.Frame(body, bg=THEME["panel"])
        status_row.pack(fill="x", pady=(0, 4))
        if not hasattr(self, "dx_status_var"):
            self.dx_status_var = tk.StringVar(value="● Disconnesso")
        tk.Label(
            status_row, textvariable=self.dx_status_var,
            font=("Segoe UI", 9, "bold"), fg=THEME["muted"], bg=THEME["panel"]
        ).pack(side="left")

        tk.Label(status_row, text="Filtro DX:", font=("Segoe UI", 8), fg=THEME["muted"], bg=THEME["panel"]).pack(side="left", padx=(10, 3))
        self.dx_filter_entry = self._make_entry(status_row, width=14)
        self.dx_filter_entry.pack(side="left")
        self.dx_filter_entry.bind(
            "<KeyRelease>", _tk_event_handler(self._refresh_dx_spots)
        )

        filters = tk.Frame(status_row, bg=THEME["panel"])
        filters.pack(side="right")

        tk.Label(filters, text="Banda:", font=("Segoe UI", 8, "bold"), fg=THEME["muted"], bg=THEME["panel"]).pack(side="left")
        self.dx_band_filter = ttk.Combobox(
            filters,
            values=("Tutte", "160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m", "6m", "4m", "2m", "70cm", "23cm", "Altro"),
            width=7, state="readonly", style="Dark.TCombobox"
        )
        self.dx_band_filter.set("Tutte")
        self.dx_band_filter.pack(side="left", padx=(3, 8))
        self.dx_band_filter.bind(
            "<<ComboboxSelected>>", _tk_event_handler(self._refresh_dx_spots)
        )

        tk.Label(filters, text="Modo:", font=("Segoe UI", 8, "bold"), fg=THEME["muted"], bg=THEME["panel"]).pack(side="left")
        self.dx_mode_filter = ttk.Combobox(
            filters,
            values=("Tutti", "CW", "SSB", "USB", "LSB", "FM", "AM", "DIGI", "FT8", "FT4", "RTTY", "--"),
            width=7, state="readonly", style="Dark.TCombobox"
        )
        self.dx_mode_filter.set("Tutti")
        self.dx_mode_filter.pack(side="left", padx=(3, 8))
        self.dx_mode_filter.bind(
            "<<ComboboxSelected>>", _tk_event_handler(self._refresh_dx_spots)
        )

        self._make_button(status_row, "Pulisci", lambda: self.dx_spots.clear() or self._refresh_dx_spots(), pady=2).pack(side="right")

        qualifier_row = tk.Frame(body, bg=THEME["panel"])
        qualifier_row.pack(fill="x", pady=(0, 4))
        tk.Label(
            qualifier_row,
            text="Visualizza:",
            font=("Segoe UI", 8, "bold"),
            fg=THEME["muted"],
            bg=THEME["panel"],
        ).pack(side="left")
        self.dx_qualification_filter = ttk.Combobox(
            qualifier_row,
            values=("Tutti", "Nuovi (unici)", "Preferiti"),
            width=13,
            state="readonly",
            style="Dark.TCombobox",
        )
        self.dx_qualification_filter.set("Tutti")
        self.dx_qualification_filter.pack(side="left", padx=(4, 10))
        self.dx_qualification_filter.bind(
            "<<ComboboxSelected>>", _tk_event_handler(self._refresh_dx_spots)
        )
        tk.Label(
            qualifier_row,
            text="Prefisso:",
            font=("Segoe UI", 8, "bold"),
            fg=THEME["muted"],
            bg=THEME["panel"],
        ).pack(side="left")
        self.dx_prefix_filter = self._make_entry(qualifier_row, width=8)
        self.dx_prefix_filter.pack(side="left", padx=(4, 8))
        self.dx_prefix_filter.bind(
            "<KeyRelease>", _tk_event_handler(self._refresh_dx_spots)
        )
        self.btn_dx_favorite = self._make_button(
            qualifier_row,
            "☆ Preferito",
            self.toggle_dx_favorite,
            variant="default",
            padx=7,
            pady=2,
        )
        self.btn_dx_favorite.config(state=tk.DISABLED)
        self.btn_dx_favorite.pack(side="right")

        spot_frame = tk.Frame(body, bg=THEME["surface"], highlightbackground=THEME["border"], highlightthickness=1)
        spot_frame.pack(fill="both", expand=True, pady=(0, 5))

        self.dx_time_tree = ttk.Treeview(
            spot_frame, columns=("time",), show="headings",
            height=5, style="DX.Treeview"
        )
        self.dx_time_tree.heading("time", text="Ora", anchor="center")
        self.dx_time_tree.column("time", width=45, minwidth=45, anchor="center", stretch=False)

        columns = ("nation", "dx", "spotter", "band", "mode", "freq", "comment")
        self.dx_tree = ttk.Treeview(
            spot_frame, columns=columns, show=("tree", "headings"),
            height=5, style="DX.Treeview"
        )
        self.dx_tree.heading("#0", text="")
        self.dx_tree.column("#0", width=64, minwidth=64, anchor="center", stretch=False)
        for tree in (self.dx_time_tree, self.dx_tree):
            tree.tag_configure("dx_row", background=THEME["surface"], foreground="#f8fafc")
            tree.tag_configure("dx_alt", background="#18222c", foreground="#e8eef5")

        headings = (
            ("nation", "Paese", 90, "w"),
            ("dx", "DX", 75, "w"),
            ("spotter", "DX de", 70, "w"),
            ("band", "Banda", 42, "center"),
            ("mode", "Modo", 50, "center"),
            ("freq", "kHz", 70, "center"),
            ("comment", "Commento", 96, "w"),
        )
        for name, label, width, anchor in headings:
            self.dx_tree.heading(name, text=label, anchor=anchor)
            self.dx_tree.column(
                name, width=width, anchor=anchor, stretch=name == "comment"
            )

        tree_scroll = ttk.Scrollbar(spot_frame, orient="vertical", command=self._scroll_dx_views)
        for tree in (self.dx_time_tree, self.dx_tree):
            tree.configure(yscrollcommand=tree_scroll.set)
            tree.bind("<MouseWheel>", self._on_dx_mousewheel)
        self.dx_tree.bind("<<TreeviewSelect>>", self._on_dx_spot_selected)
        self.dx_time_tree.pack(side="left", fill="y")
        self.dx_tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")

        log_card = tk.Frame(body, bg=THEME["panel"])
        log_card.pack(fill="x")

        self.dx_log = tk.Text(
            log_card, height=3, font=("Consolas", 8), wrap="word",
            bg=THEME["surface"], fg=THEME["fg"], insertbackground=THEME["fg"],
            relief="flat", highlightbackground=THEME["border"], highlightthickness=1,
            state="disabled",
        )
        self.dx_log.pack(fill="x", padx=5, pady=5)

        with open(DX_FLAG_INDEX_FILE, "r", encoding="utf-8") as flag_index_file:
            self.dx_flag_index = json.load(flag_index_file)
        self.dx_flag_atlas = tk.PhotoImage(master=self.dx_tree, file=DX_FLAG_ATLAS_FILE)
        self.dx_flag_images = {}

    def _normalize_dx_servers(self, servers):
        normalized = []
        seen = set()
        if not isinstance(servers, list):
            return normalized
        for server in servers:
            if not isinstance(server, dict):
                continue
            host = str(server.get("host", "")).strip()
            try:
                port = int(server.get("port", 0))
            except (TypeError, ValueError):
                continue
            if not host or port <= 0:
                continue
            key = (host.lower(), port)
            if key not in seen:
                seen.add(key)
                normalized.append({
                    "host": host,
                    "port": port,
                    "callsign": str(server.get("callsign", server.get("dx_call", ""))).strip(),
                    "password": str(server.get("password", server.get("dx_password", ""))),
                })
        return normalized

    def _dx_server_labels(self):
        return [f"{server['host']}:{server['port']}" for server in self.dx_servers]

    def _refresh_dx_server_combo(self, selected=None):
        combo = getattr(self, "dx_server_combo", None)
        if combo is None:
            return
        try:
            if not combo.winfo_exists():
                return
        except tk.TclError:
            return
        labels = self._dx_server_labels()
        combo.configure(values=labels)
        if selected in labels:
            combo.set(selected)
        elif labels:
            combo.set(labels[0])
        else:
            combo.set("")

    def save_dx_server(self):
        host = self.dx_host_entry.get().strip()
        callsign = self.dx_call_entry.get().strip()
        password = self.dx_pass_entry.get()
        try:
            port = int(self.dx_port_entry.get().strip())
            if port <= 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Porta non valida", "Inserisci una porta valida (es. 7373).")
            return
        if not host:
            messagebox.showwarning("Server mancante", "Inserisci l'indirizzo del DX Cluster.")
            return

        label = f"{host}:{port}"
        self.dx_servers = [
            server for server in self.dx_servers
            if not (server["host"].lower() == host.lower() and server["port"] == port)
        ]
        self.dx_servers.insert(0, {
            "host": host,
            "port": port,
            "callsign": callsign,
            "password": password,
        })
        self.cfg["dx_servers"] = self.dx_servers
        self.cfg["dx_host"] = host
        self.cfg["dx_port"] = port
        self.cfg["dx_call"] = callsign
        self.cfg["dx_password"] = password
        save_config(CONFIG_FILE, {
            "dx_servers": self.dx_servers,
            "dx_host": host,
            "dx_port": port,
            "dx_call": callsign,
            "dx_password": password,
        })
        self._refresh_dx_server_combo(label)

    def recall_dx_server(self):
        label = self.dx_server_combo.get().strip()
        if not label:
            return
        for server in self.dx_servers:
            if f"{server['host']}:{server['port']}" == label:
                self.dx_host_entry.delete(0, tk.END)
                self.dx_host_entry.insert(0, server["host"])
                self.dx_port_entry.delete(0, tk.END)
                self.dx_port_entry.insert(0, str(server["port"]))
                self.dx_call_entry.delete(0, tk.END)
                self.dx_call_entry.insert(0, server["callsign"])
                self.dx_pass_entry.delete(0, tk.END)
                self.dx_pass_entry.insert(0, server["password"])
                self.cfg["dx_host"] = server["host"]
                self.cfg["dx_port"] = server["port"]
                self.cfg["dx_call"] = server["callsign"]
                self.cfg["dx_password"] = server["password"]
                save_config(CONFIG_FILE, {
                    "dx_host": server["host"],
                    "dx_port": server["port"],
                    "dx_call": server["callsign"],
                    "dx_password": server["password"],
                })
                return

    def delete_dx_server(self):
        label = self.dx_server_combo.get().strip()
        if not label:
            messagebox.showinfo("Nessun server", "Seleziona un server salvato da eliminare.")
            return
        self.dx_servers = [
            server for server in self.dx_servers
            if f"{server['host']}:{server['port']}" != label
        ]
        self.cfg["dx_servers"] = self.dx_servers
        save_config(CONFIG_FILE, {"dx_servers": self.dx_servers})
        self._refresh_dx_server_combo()

    def _start_radio_thread(self, target, args=()):
        if args:
            thread = threading.Thread(target=target, args=args, daemon=True)
        else:
            thread = threading.Thread(target=target, daemon=True)
        lock = getattr(self, "_radio_thread_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._radio_thread_lock = lock
        with lock:
            threads = getattr(self, "_radio_threads", None)
            if threads is None:
                threads = set()
                self._radio_threads = threads
            dead_threads = [
                existing for existing in threads if not existing.is_alive()
            ]
            threads.difference_update(dead_threads)
            threads.add(thread)
        try:
            thread.start()
        except Exception:
            with lock:
                self._radio_threads.discard(thread)
            raise
        return thread

    def _stop_radio_threads(self):
        stop_event = getattr(self, "_radio_stop_event", None)
        if stop_event is not None:
            stop_event.set()
        lock = getattr(self, "_radio_thread_lock", None)
        if lock is None:
            threads = tuple(getattr(self, "_radio_threads", ()))
        else:
            with lock:
                threads = tuple(getattr(self, "_radio_threads", ()))
        deadline = time.monotonic() + RADIO_THREAD_JOIN_TIMEOUT
        current_thread = threading.current_thread()
        for thread in threads:
            if thread is current_thread:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(remaining)

    def toggle_dx_cluster(self):
        client_connected = bool(
            getattr(getattr(self, "dx_client", None), "connected", False)
        )
        if client_connected:
            self._disconnect_dx_cluster()
        else:
            self._start_dx_cluster_connection()

    def _disconnect_dx_cluster(self):
        self.dx_connected = False
        dx_client = getattr(self, "dx_client", None)
        if dx_client is not None:
            dx_client.disconnect()
        self.dx_thread = None
        self.dx_socket = None
        status_var = getattr(self, "dx_status_var", None)
        if status_var is not None:
            status_var.set("● Disconnesso")
        self._set_dx_connect_label(False)

    def _start_dx_cluster_connection(self):
        self._reload_saved_config()
        host_entry = getattr(self, "dx_host_entry", None)
        port_entry = getattr(self, "dx_port_entry", None)
        call_entry = getattr(self, "dx_call_entry", None)
        pass_entry = getattr(self, "dx_pass_entry", None)
        host = self._widget_text(host_entry, self.cfg.get("dx_host", "")).strip()
        try:
            raw_port = self._widget_text(port_entry, self.cfg.get("dx_port", 7373))
            port = int(str(raw_port).strip())
            if port <= 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Porta non valida", "Inserisci una porta valida (es. 7373).")
            return
        if not host:
            messagebox.showwarning("Server mancante", "Inserisci l'indirizzo del DX Cluster.")
            return
        callsign = self._widget_text(call_entry, self.cfg.get("dx_call", "")).strip()
        password = self._widget_text(pass_entry, self.cfg.get("dx_password", ""))

        server = {"host": host, "port": port, "callsign": callsign, "password": password}
        self.dx_servers = [
            existing for existing in self.dx_servers
            if not (existing["host"].lower() == host.lower() and existing["port"] == port)
        ]
        self.dx_servers.insert(0, server)
        self.cfg["dx_servers"] = self.dx_servers
        self.cfg["dx_host"] = host
        self.cfg["dx_port"] = port
        self.cfg["dx_call"] = callsign
        self.cfg["dx_password"] = password
        save_config(CONFIG_FILE, {
            "dx_servers": self.dx_servers,
            "dx_host": host,
            "dx_port": port,
            "dx_call": callsign,
            "dx_password": password,
        })
        if hasattr(self, "_refresh_dx_server_combo"):
            self._refresh_dx_server_combo(f"{host}:{port}")
        self.dx_connected = True
        self.dx_login_sent = False
        self.dx_status_var.set("● Connessione...")
        self._set_dx_connect_label(True)
        try:
            self.dx_client.start(
                host,
                port,
                callsign,
                password,
            )
            self.dx_thread = self.dx_client.thread
        except Exception as exc:
            self.dx_connected = False
            self.dx_status_var.set("● Errore connessione")
            self._set_dx_connect_label(False)
            messagebox.showerror("Errore DX-CLUSTER", str(exc))

    def _set_dx_socket(self, sock):
        self.dx_socket = sock

    def _set_dx_connect_label(self, connected):
        text = "Disconnetti DX-CLUSTER" if connected else "Connetti DX-CLUSTER"
        for widget_name in ("dx_connect_btn", "dialog_dx_connect_btn"):
            widget = getattr(self, widget_name, None)
            if widget is not None:
                try:
                    if widget.winfo_exists():
                        widget.config(text=text)
                except tk.TclError:
                    pass

    def _set_dx_connected(self):
        self.dx_connected = True
        self.dx_status_var.set("● Connesso")
        self._set_dx_connect_label(True)

    def _set_dx_error(self, message):
        self.dx_connected = False
        self.dx_status_var.set("● Errore connessione")
        self._set_dx_connect_label(False)
        self._append_dx_log("ERRORE: " + message)
        messagebox.showerror("Errore DX-CLUSTER", message)

    def _set_dx_disconnected(self):
        self.dx_connected = False
        self.dx_status_var.set("● Disconnesso")
        self._set_dx_connect_label(False)

    def _append_dx_log(self, line):
        if not hasattr(self, "dx_log"):
            return
        self.dx_log.configure(state="normal")
        try:
            self.dx_log.insert(tk.END, line + "\n")
            self.dx_log.see(tk.END)
            text = self.dx_log.get("1.0", tk.END)
            if text.count("\n") > 1000:
                self.dx_log.delete("1.0", "200.0 lines")
        finally:
            self.dx_log.configure(state="disabled")

    def _process_dx_line(self, line):
        clean, spot = parse_dx_spot_line(line)
        if clean:
            self._append_dx_log(clean)
        if spot is None:
            return
        self.dx_spots.insert(0, spot)
        if len(self.dx_spots) > 500:
            self.dx_spots.pop()
        self._refresh_dx_spots()

    def _refresh_dx_spots(self):
        if not hasattr(self, "dx_tree"):
            if hasattr(self, "scope_canvas"):
                self.draw_scope_graph()
            return
        for tree in (self.dx_time_tree, self.dx_tree):
            for item in tree.get_children():
                tree.delete(item)
        filter_text = self.dx_filter_entry.get().strip().upper() if hasattr(self, "dx_filter_entry") else ""
        band_filter = self.dx_band_filter.get() if hasattr(self, "dx_band_filter") else "Tutte"
        mode_filter = self.dx_mode_filter.get() if hasattr(self, "dx_mode_filter") else "Tutti"
        qualification_filter = (
            self.dx_qualification_filter.get()
            if hasattr(self, "dx_qualification_filter")
            else "Tutti"
        )
        prefix_filter = (
            self.dx_prefix_filter.get().strip().upper()
            if hasattr(self, "dx_prefix_filter")
            else ""
        )
        favorites = getattr(self, "dx_favorites", set())
        seen_callsigns = set()
        for index, spot in enumerate(getattr(self, "dx_spots", [])):
            callsign = normalize_callsign(spot.get("dx", ""))
            is_new = callsign not in seen_callsigns
            seen_callsigns.add(callsign)
            haystack = (
                f"{spot.get('spotter', '')} {callsign} "
                f"{spot.get('country', '')} {spot.get('comment', '')}"
            ).upper()
            if filter_text and filter_text not in haystack:
                continue
            if band_filter != "Tutte" and spot.get("band") != band_filter:
                continue
            spot_mode = spot.get("mode", "--")
            if mode_filter != "Tutti" and spot_mode != mode_filter:
                continue
            if qualification_filter == "Nuovi (unici)" and not is_new:
                continue
            if qualification_filter == "Preferiti" and callsign not in favorites:
                continue
            if prefix_filter and not callsign.startswith(prefix_filter):
                continue
            row_tag = "dx_alt" if index % 2 else "dx_row"
            item_id = f"spot-{index}"
            self.dx_time_tree.insert(
                "", "end", iid=item_id, values=(spot.get("time", ""),),
                tags=(row_tag,),
            )
            self.dx_tree.insert("", "end", iid=item_id, values=(
                spot.get("country", "Sconosciuta"), spot.get("dx", ""),
                spot.get("spotter", ""), spot.get("band", "--"), spot_mode,
                f"{spot['freq']:.3f}", spot.get("comment", "")
            ), image=self._dx_flag_image(spot.get("flag", "")), tags=(row_tag,))
        if hasattr(self, "scope_canvas"):
            self.draw_scope_graph()
        self._update_dx_favorite_button()

    def _selected_dx_spot(self):
        if not hasattr(self, "dx_tree"):
            return None
        selection = self.dx_tree.selection()
        if not selection:
            return None
        try:
            index = int(selection[0].split("-", 1)[1])
        except (IndexError, ValueError):
            return None
        spots = getattr(self, "dx_spots", [])
        if not 0 <= index < len(spots):
            return None
        return spots[index]

    def _update_dx_favorite_button(self):
        button = getattr(self, "btn_dx_favorite", None)
        if button is None:
            return
        spot = self._selected_dx_spot()
        if spot is None:
            button.config(text="☆ Preferito", state=tk.DISABLED)
            return
        callsign = normalize_callsign(spot.get("dx", ""))
        is_favorite = callsign in getattr(self, "dx_favorites", set())
        button.config(
            text="★ Preferito" if is_favorite else "☆ Preferito",
            state=tk.NORMAL,
        )

    def _on_dx_spot_selected(self, event):
        self._update_dx_favorite_button()
        self._qsy_from_dx_spot(event)

    def toggle_dx_favorite(self):
        spot = self._selected_dx_spot()
        if spot is None:
            return
        callsign = normalize_callsign(spot.get("dx", ""))
        if not callsign:
            return
        if not hasattr(self, "dx_favorites"):
            self.dx_favorites = set()
        if callsign in self.dx_favorites:
            self.dx_favorites.remove(callsign)
        else:
            self.dx_favorites.add(callsign)
        favorites = sorted(self.dx_favorites)
        self.cfg["dx_favorites"] = favorites
        save_config(CONFIG_FILE, {"dx_favorites": favorites})
        self._refresh_dx_spots()

    def _dx_flag_image(self, flag):
        code = "".join(
            chr(ord(character) - 0x1F1E6 + ord("A"))
            for character in flag
            if 0x1F1E6 <= ord(character) <= 0x1F1FF
        )
        if len(code) != 2 or code not in self.dx_flag_index:
            code = "UNKNOWN"
        if code not in self.dx_flag_images:
            x, y = self.dx_flag_index[code]
            image = tk.PhotoImage(master=self.dx_tree, width=40, height=30)
            image.tk.call(
                str(image), "copy", str(self.dx_flag_atlas),
                "-from", x, y, x + 40, y + 30, "-to", 0, 0,
            )
            self.dx_flag_images[code] = image
        return self.dx_flag_images[code]

    def _scroll_dx_views(self, *args):
        self.dx_time_tree.yview(*args)
        self.dx_tree.yview(*args)

    def _on_dx_mousewheel(self, event):
        units = -int(event.delta / 120)
        if units:
            self._scroll_dx_views("scroll", units, "units")
        return "break"

    def _qsy_from_dx_spot(self, event):
        selection = event.widget.selection()
        if not selection:
            return
        values = self.dx_tree.item(selection[0], "values")
        if not values or len(values) < 6:
            return
        callsign = str(values[1]).strip()
        if callsign:
            self._start_radio_thread(self._send_call_to_log4om, (callsign,))
        try:
            freq_khz = float(str(values[5]).replace(",", "."))
            spot_mode = str(values[4]).strip().upper()
            freq_hz = int(round(freq_khz * 1000.0))
        except ValueError:
            return
        if band_for_frequency(freq_khz) in ("4m", "70cm", "23cm"):
            messagebox.showwarning(
                "Banda non supportata",
                "La banda selezionata non è coperta dall'IC-7400.",
            )
            return

        mode_map = {
            "CW": "CW", "SSB": "USB", "USB": "USB", "LSB": "LSB",
            "FM": "FM", "AM": "AM", "DIGI": "USB-D", "FT8": "USB-D",
            "FT4": "USB-D", "RTTY": "RTTY",
        }
        mode_name = mode_map.get(spot_mode)

        self.freq_input.delete(0, tk.END)
        self.freq_input.insert(0, f"{freq_khz:.3f}".rstrip("0").rstrip("."))
        if not self.running or not self.rig:
            messagebox.showwarning("Non connesso", "Connettiti prima all'IC-7400 per eseguire il QSY.")
            return
        rig = self.rig
        filt_name = self.current_filter

        def _qsy():
            error = None
            try:
                if not rig.set_frequency(freq_hz):
                    raise RuntimeError("La radio non ha confermato la frequenza.")
                if mode_name and not rig.set_mode_and_filter(mode_name, filt_name):
                    raise RuntimeError("La radio non ha confermato il modo.")
            except Exception as exc:
                error = str(exc) or exc.__class__.__name__
            self._dispatch_to_ui(
                self._finish_dx_qsy, freq_hz, mode_name, error
            )

        self._start_radio_thread(_qsy)

    def _finish_dx_qsy(self, freq_hz, mode_name, error):
        if error:
            messagebox.showerror("QSY da DX Cluster", error)
            return
        self.last_freq = freq_hz
        self._record_vfo_frequency(freq_hz)
        if mode_name:
            self.current_mode = mode_name
            self._update_mode_filter_buttons()
            self.draw_filter_graph(
                mode_name, self.current_filter, self.pbt_pair
            )

    def _send_call_to_log4om(self, callsign):
        callsign = str(callsign).strip()
        if not callsign:
            return

        port = getattr(self, "cfg", {}).get(
            "log4om_remote_port", 2241
        )
        try:
            result = send_callsign_to_log4om(callsign, port)
        except ValueError:
            result = "ERRORE Log4OM: porta remota non valida."
        except (TimeoutError, RuntimeError) as error:
            result = str(error)
        except OSError as exc:
            result = f"ERRORE Log4OM: {exc}"
        if result is not None:
            self._dispatch_to_ui(self._append_dx_log, result)

    def _update_mode_filter_buttons(self):
        for m_name, btn in self.mode_buttons.items():
            is_active = m_name == self.current_mode or (
                m_name == "DIGI" and self.current_mode in ("LSB-D", "USB-D")
            )
            if is_active:
                btn.set_colors(THEME["btn_active"], "#ffffff", THEME["btn_active_border"])
            else:
                btn.set_colors(THEME["card"], THEME["fg"], THEME["border"])

        for f_name, btn in self.filter_buttons.items():
            if f_name == self.current_filter:
                btn.set_colors(THEME["btn_active"], "#ffffff", THEME["btn_active_border"])
            else:
                btn.set_colors(THEME["card"], THEME["fg"], THEME["border"])

        if hasattr(self, "lcd_mode_var"):
            self.lcd_mode_var.set(self.current_mode)
        if hasattr(self, "lcd_filter_var"):
            self.lcd_filter_var.set(
                format_filter_badge(self.current_mode, self.current_filter)
            )

    def toggle_digital_mode(self):
        if self.current_mode in ("LSB-D", "USB-D"):
            mode_name = self.current_mode[:-2]
        elif self.current_mode in ("LSB", "USB"):
            mode_name = f"{self.current_mode}-D"
        else:
            mode_name = "USB-D"
        self.select_mode(mode_name)

    def select_mode(self, mode_name):
        self.current_mode = mode_name
        self.pbt_pair = None
        self._cw_pbt_baseline = None
        self._update_mode_filter_buttons()
        self.draw_filter_graph(self.current_mode, self.current_filter, self.pbt_pair)
        if self.running and self.rig:
            self.rig.set_mode_and_filter(self.current_mode, self.current_filter)

    def select_filter(self, filt_name):
        if self.running and self.rig and not getattr(
            self.rig, "supports_filter_control", True
        ):
            messagebox.showinfo(
                "Filtro non disponibile",
                "Il protocollo CAT4OM non permette di modificare la larghezza del filtro.",
            )
            return
        self.current_filter = filt_name
        self.pbt_pair = None
        self._cw_pbt_baseline = None
        self._update_mode_filter_buttons()
        self.draw_filter_graph(self.current_mode, self.current_filter, self.pbt_pair)
        if self.running and self.rig:
            self.rig.set_mode_and_filter(self.current_mode, self.current_filter)

    def _update_band_buttons_state(self):
        supports_band_stack = getattr(self.rig, "supports_band_stack", True)
        state = (
            "normal"
            if self.running
            and not self.scanning
            and not self.band_switching
            and supports_band_stack
            else "disabled"
        )
        for btn in self.band_buttons.values():
            btn.set_state(state)
        self._update_gemma_advice_button_state()
        self._update_quick_controls_state()

    def _supports_vfo_selection(self, rig):
        if rig is None or not callable(getattr(rig, "select_vfo", None)):
            return False
        if isinstance(rig, CAT4OMController):
            supports = getattr(rig, "_supports", None)
            return callable(supports) and bool(supports("SetVfo"))
        return True

    def _update_quick_controls_state(self):
        rig = getattr(self, "rig", None)
        busy = bool(
            not getattr(self, "running", False)
            or getattr(self, "scanning", False)
            or getattr(self, "band_switching", False)
            or getattr(self, "probing_vfo", False)
            or getattr(self, "frequency_stepping", False)
        )
        can_step = (
            not busy
            and rig is not None
            and callable(getattr(rig, "get_frequency", None))
            and callable(getattr(rig, "set_frequency", None))
        )
        can_select_vfo = not busy and self._supports_vfo_selection(rig)
        can_split = (
            not busy
            and rig is not None
            and (
                callable(getattr(rig, "toggle_split", None))
                or (
                    callable(getattr(rig, "get_split", None))
                    and callable(getattr(rig, "set_split", None))
                )
            )
        )
        for button_name in ("btn_step_down", "btn_step_up", "btn_vfo_ab", "btn_split"):
            button = getattr(self, button_name, None)
            if button is None:
                continue
            state = (
                "normal"
                if (
                    can_step and button_name in ("btn_step_down", "btn_step_up")
                    or can_select_vfo and button_name == "btn_vfo_ab"
                    or can_split and button_name == "btn_split"
                )
                else "disabled"
            )
            button.config(state=state)

        hint_var = getattr(self, "quick_control_hint_var", None)
        if hint_var is not None:
            if getattr(self, "running", False) and rig is not None and not can_split:
                hint_var.set("SPLIT non supportato dal backend attivo")
            elif getattr(self, "running", False) and rig is not None and not can_select_vfo:
                hint_var.set("Selezione A/B non supportata dal backend attivo")
            else:
                hint_var.set("")

    def _select_vfo_step(self, step_hz):
        self.vfo_step_hz = int(step_hz)
        for value, button in getattr(self, "vfo_step_buttons", {}).items():
            active = value == self.vfo_step_hz
            button.config(
                bg=THEME["accent"] if active else THEME["card"],
                fg="#ffffff" if active else THEME["fg"],
                highlightbackground=THEME["accent_hover"] if active else THEME["border_hi"],
            )

    def _bind_vfo_mousewheel(self, widget):
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            widget.bind(sequence, self._on_vfo_mousewheel, add="+")
        for child in widget.winfo_children():
            self._bind_vfo_mousewheel(child)

    def _on_vfo_mousewheel(self, event):
        delta = getattr(event, "delta", 0)
        button = getattr(event, "num", None)
        if delta > 0 or button == 4:
            direction = 1
        elif delta < 0 or button == 5:
            direction = -1
        else:
            return "break"
        self._step_active_frequency(direction)
        return "break"

    def _step_active_frequency(self, direction):
        if direction not in (-1, 1):
            raise ValueError("La direzione dello step deve essere -1 o 1.")
        if self.frequency_stepping or self.scanning or not self.running or not self.rig:
            return
        rig = self.rig
        step_hz = self.vfo_step_hz * direction
        self.frequency_stepping = True
        self._update_quick_controls_state()

        def _worker():
            target_hz = None
            error = None
            try:
                current_hz = rig.get_frequency()
                if current_hz is None:
                    raise RuntimeError("La radio non ha fornito la frequenza corrente.")
                target_hz = int(current_hz) + step_hz
                if target_hz <= 0:
                    raise ValueError("La frequenza risultante non è valida.")
                if not rig.set_frequency(target_hz):
                    raise RuntimeError("La radio non ha confermato la nuova frequenza.")
            except Exception as exc:
                error = str(exc) or exc.__class__.__name__
            self._dispatch_to_ui(self._finish_frequency_step, target_hz, error)

        self._start_radio_thread(_worker)

    def _finish_frequency_step(self, target_hz, error):
        self.frequency_stepping = False
        if error:
            messagebox.showerror("Step frequenza", error)
        elif target_hz is not None:
            self.last_freq = target_hz
            self._record_vfo_frequency(target_hz)
            self.freq_input.delete(0, tk.END)
            self.freq_input.insert(0, f"{target_hz / 1000.0:.1f}")
        self._update_quick_controls_state()

    def _toggle_vfo_ab(self):
        if not self.running or not self.rig:
            return
        if not self._supports_vfo_selection(self.rig):
            messagebox.showinfo(
                "VFO A/B non disponibile",
                "Il backend attivo non supporta la selezione del VFO.",
            )
            self._update_quick_controls_state()
            return
        self._on_vfo_row_click("B" if self.active_vfo == "A" else "A")

    def _toggle_split(self):
        if not self.running or not self.rig:
            return
        rig = self.rig
        toggle = getattr(rig, "toggle_split", None)
        get_split = getattr(rig, "get_split", None)
        set_split = getattr(rig, "set_split", None)
        if callable(toggle):
            operation = lambda: toggle()
        elif callable(get_split) and callable(set_split):
            operation = lambda: set_split(not bool(get_split()))
        else:
            messagebox.showinfo(
                "SPLIT non disponibile",
                "Il backend attivo non supporta il controllo SPLIT.",
            )
            self._update_quick_controls_state()
            return

        def _worker():
            error = None
            try:
                if operation() is False:
                    raise RuntimeError("La radio non ha confermato il cambio SPLIT.")
            except Exception as exc:
                error = str(exc) or exc.__class__.__name__
            if error:
                self._dispatch_to_ui(
                    messagebox.showerror, "Controllo SPLIT", error
                )

        self._start_radio_thread(_worker)

    def _update_gemma_advice_button_state(self):
        summary_var = getattr(self, "gemma_advice_summary_var", None)
        if summary_var is not None:
            summary_var.set(
                self._format_gemma_advice_summary(
                    getattr(self, "gemma_filter_advice", None)
                )
            )
        button = getattr(self, "btn_apply_gemma_advice", None)
        if button is None:
            return
        rig = getattr(self, "rig", None)
        can_apply = bool(
            getattr(self, "gemma_filter_advice", None)
            and getattr(self, "running", False)
            and not getattr(self, "scanning", False)
            and not getattr(self, "band_switching", False)
            and not getattr(self, "gemma_advice_applying", False)
            and rig is not None
            and getattr(rig, "supports_filter_control", True)
            and callable(getattr(rig, "set_twin_pbt_pair", None))
        )
        button.config(state=tk.NORMAL if can_apply else tk.DISABLED)

    @staticmethod
    def _format_gemma_advice_summary(advice):
        if advice is None:
            return ""
        parts = []
        if advice.recommended_filter:
            parts.append(advice.recommended_filter)
        if advice.recommended_pbt1 is not None:
            parts.append(f"P1:{advice.recommended_pbt1:+d}")
        if advice.recommended_pbt2 is not None:
            parts.append(f"P2:{advice.recommended_pbt2:+d}")
        return " • ".join(parts)

    def apply_gemma_filter_advice(self):
        advice = getattr(self, "gemma_filter_advice", None)
        rig = getattr(self, "rig", None)
        if (
            not advice
            or not self.running
            or not rig
            or self.scanning
            or self.band_switching
            or self.gemma_advice_applying
        ):
            return

        filter_name = advice.recommended_filter
        pbt1 = advice.recommended_pbt1
        pbt2 = advice.recommended_pbt2
        if not filter_name and (pbt1 is None or pbt2 is None):
            messagebox.showwarning(
                "Consigli Gemma",
                "Gemma non ha fornito un consiglio completo da applicare.",
            )
            return
        if filter_name and not getattr(rig, "supports_filter_control", True):
            messagebox.showinfo(
                "Filtro non disponibile",
                "La connessione corrente non permette di modificare il filtro.",
            )
            return
        if not callable(getattr(rig, "set_twin_pbt_pair", None)):
            messagebox.showinfo(
                "PBT non disponibile",
                "La connessione corrente non permette di impostare PBT1/PBT2.",
            )
            return

        self.gemma_advice_applying = True
        self._update_gemma_advice_button_state()

        def _worker():
            filter_applied = False
            pbt_applied = False
            error = None
            try:
                if filter_name:
                    if not rig.set_mode_and_filter(self.current_mode, filter_name):
                        raise RuntimeError("La radio non ha confermato il filtro.")
                    filter_applied = True
                if pbt1 is not None and pbt2 is not None:
                    rig.set_twin_pbt_pair(128 + pbt1, 128 + pbt2)
                    pbt_applied = True
            except Exception as exc:
                error = str(exc) or exc.__class__.__name__
            self._dispatch_to_ui(
                self._finish_apply_gemma_advice,
                filter_name if filter_applied else None,
                (128 + pbt1, 128 + pbt2) if pbt_applied else None,
                error,
            )

        self._start_radio_thread(_worker)

    def _finish_apply_gemma_advice(self, filter_name, pbt_pair, error):
        self.gemma_advice_applying = False
        if filter_name:
            self.current_filter = filter_name
            self._update_mode_filter_buttons()
        if pbt_pair:
            self.pbt_pair = pbt_pair
        self.draw_filter_graph(self.current_mode, self.current_filter, self.pbt_pair)
        self._update_gemma_advice_button_state()
        if error:
            messagebox.showerror(
                "Consigli Gemma",
                f"Applicazione parziale o non riuscita: {error}",
            )

    def recall_band_stack(self, band_code):
        if not self.running or not self.rig or self.scanning or self.band_switching:
            return

        rig = self.rig
        self.band_switching = True
        self._update_band_buttons_state()

        def _worker():
            error = None
            frequency_hz = None
            try:
                if not rig.recall_band_stack(band_code):
                    error = "La radio non ha restituito una memoria valida o non ha confermato la sintonia."
                else:
                    frequency_hz = rig.get_frequency()
                    if frequency_hz is None:
                        error = (
                            "Banda richiamata, ma impossibile leggere la frequenza "
                            "per centrare il Band Scope."
                        )
            except Exception as exc:
                error = f"Errore durante il richiamo della banda: {exc}"
            self._dispatch_to_ui(
                self._finish_band_stack_recall, error, frequency_hz
            )

        self._start_radio_thread(_worker)

    def _finish_band_stack_recall(self, error, frequency_hz):
        self.band_switching = False
        self._update_band_buttons_state()
        if error:
            messagebox.showerror("Cambio banda", error)
            return
        if frequency_hz is None:
            messagebox.showerror(
                "Cambio banda",
                "Impossibile leggere la frequenza per centrare il Band Scope.",
            )
            return

        self.last_freq = frequency_hz
        if self.active_vfo == "A":
            self.vfo_a_hz = frequency_hz
        else:
            self.vfo_b_hz = frequency_hz
        self._update_vfo_ab_labels()
        self.freq_input.delete(0, tk.END)
        self.freq_input.insert(0, f"{frequency_hz / 1000.0:.1f}")
        self.scope_center_hz = frequency_hz
        self.scope_view_center_hz = frequency_hz
        self.scope_points = []
        self.scope_peak_frequencies = []
        self.scope_peaks_marked = False
        self.scope_cursor_x = None
        self.scope_cursor_frequency_hz = None
        self.draw_scope_graph()

    def _set_tune_active_ui(self, active):
        if active:
            self.btn_tune.config(
                text="TUNING",
                fg="#fef08a",
                bg="#854d0e",
                highlightbackground="#facc15",
            )
        else:
            self.btn_tune.config(
                text="TUNE",
                fg="#e2e8f0",
                bg="#1e3a5f",
                highlightbackground="#38bdf8",
            )

    def trigger_tune(self):
        if not self.running or not self.rig or self.tuning:
            return
        self.tuning = True
        self._set_tune_active_ui(True)
        rig = self.rig

        def _worker():
            error = None
            try:
                if rig.start_tuner() is False:
                    raise RuntimeError("La radio non ha confermato l'avvio del tuner.")
                stop_event = getattr(self, "_radio_stop_event", None)
                if stop_event is None:
                    time.sleep(1.5)
                else:
                    stop_event.wait(1.5)
            except Exception as exc:
                error = str(exc) or exc.__class__.__name__
            self._dispatch_to_ui(self._finish_tune, error)

        self._start_radio_thread(_worker)

    def _finish_tune(self, error):
        self.tuning = False
        self._set_tune_active_ui(False)
        if error:
            messagebox.showerror("Tuner", error)

    def _update_afe_pills(self):
        self.preamp_pill_var.set(self.preamp_label)
        if "1" in self.preamp_label or "2" in self.preamp_label:
            self.preamp_pill.config(fg="#fbbf24", bg="#332711", highlightbackground="#f59e0b")
        else:
            self.preamp_pill.config(fg=THEME["muted"], bg=THEME["card"], highlightbackground=THEME["border"])

        self.att_pill_var.set(self.att_label)
        if "dB" in self.att_label:
            self.att_pill.config(fg="#fbbf24", bg="#332711", highlightbackground="#f59e0b")
        else:
            self.att_pill.config(fg=THEME["muted"], bg=THEME["card"], highlightbackground=THEME["border"])

    def _update_pbt_pills(self, d1, d2, active):
        if d1 is None or d2 is None:
            self.pbt1_pill_var.set("P1: --")
            self.pbt2_pill_var.set("P2: --")
            for pill, col in ((self.pbt1_pill, THEME["pbt1_col"]), (self.pbt2_pill, THEME["pbt2_col"])):
                pill.config(fg=col, bg=THEME["card"], highlightbackground=THEME["border"])
            return

        self.pbt1_pill_var.set("P1: 0" if d1 == 0 else f"P1:{d1:+d}")
        self.pbt2_pill_var.set("P2: 0" if d2 == 0 else f"P2:{d2:+d}")

        if active:
            self.pbt1_pill.config(
                fg="#7dd3fc" if d1 != 0 else THEME["muted"],
                bg="#16324a" if d1 != 0 else THEME["card"],
                highlightbackground=THEME["pbt1_col"] if d1 != 0 else THEME["border"],
            )
            self.pbt2_pill.config(
                fg="#fdba74" if d2 != 0 else THEME["muted"],
                bg="#3a2310" if d2 != 0 else THEME["card"],
                highlightbackground=THEME["pbt2_col"] if d2 != 0 else THEME["border"],
            )
        else:
            self.pbt1_pill.config(fg=THEME["pbt1_col"], bg=THEME["card"], highlightbackground=THEME["border"])
            self.pbt2_pill.config(fg=THEME["pbt2_col"], bg=THEME["card"], highlightbackground=THEME["border"])

    def draw_filter_graph(self, mode_name, filt_name, pbt_pair=None):
        d1, d2, is_shifted = render_filter_canvas(
            self.filter_canvas, mode_name, filt_name, pbt_pair, self._cw_pbt_baseline
        )
        self._update_pbt_pills(d1, d2, is_shifted)

    def draw_scope_graph(self):
        try:
            span_khz = float(self.span_combo.get().replace(",", "."))
        except ValueError:
            span_khz = 25.0
        view_center_hz = getattr(self, "scope_view_center_hz", None)
        if view_center_hz is None:
            view_center_hz = self.scope_center_hz
        render_scope_canvas(
            self.scope_canvas, self.scope_points, view_center_hz, span_khz,
            getattr(self, "dx_spots", ()),
        )
        self._draw_scope_vfo_marker()
        self._draw_scope_cursor()
        self.scope_canvas.tag_raise("scope_cursor")
        self.scope_canvas.tag_raise("dx_spot_card")
        self.scope_canvas.tag_raise("dx_spot_label")
        self._draw_scope_peaks(view_center_hz, span_khz)

    def _draw_scope_vfo_marker(self):
        canvas = self.scope_canvas
        canvas.delete("scope_vfo_marker")
        if not getattr(self, "running", False):
            return
        active_vfo = self.active_vfo
        frequency_hz = self.vfo_a_hz if active_vfo == "A" else self.vfo_b_hz
        center_hz = getattr(self, "scope_view_center_hz", None)
        if center_hz is None:
            center_hz = self.scope_center_hz
        if frequency_hz is None or center_hz is None:
            return
        try:
            half_span_hz = float(self.span_combo.get().replace(",", ".")) * 1000.0
        except ValueError:
            return
        if half_span_hz <= 0 or abs(frequency_hz - center_hz) > half_span_hz:
            return

        width = max(200, canvas.winfo_width())
        height = max(110, canvas.winfo_height())
        pad = 16
        plot_width = max(40, width - 2 * pad)
        x = pad + int(
            (frequency_hz - (center_hz - half_span_hz))
            / (2 * half_span_hz) * plot_width
        )
        bottom = height - 22
        label_x = max(pad + 24, min(width - pad - 24, x))
        canvas.create_line(
            x, 16, x, bottom,
            fill="#38bdf8", dash=(5, 3), width=2,
            tags=("scope_vfo_marker",),
        )
        canvas.create_rectangle(
            label_x - 24, bottom - 18, label_x + 24, bottom - 2,
            fill="#102b3e", outline="#38bdf8",
            tags=("scope_vfo_marker",),
        )
        canvas.create_text(
            label_x, bottom - 10, text=f"VFO {active_vfo}",
            fill="#d8f4ff", font=("Consolas", 8, "bold"),
            tags=("scope_vfo_marker",),
        )
        canvas.tag_raise("dx_spot_card")
        canvas.tag_raise("dx_spot_label")
        canvas.tag_raise("scope_cursor")

    def _scope_frequency_at_x(self, x):
        center_hz = getattr(self, "scope_view_center_hz", None)
        if center_hz is None:
            center_hz = getattr(self, "scope_center_hz", None)
        if center_hz is None:
            return None
        try:
            half_span_hz = float(self.span_combo.get().replace(",", ".")) * 1000.0
        except ValueError:
            return None
        width = max(200, self.scope_canvas.winfo_width())
        pad_l, pad_r = 16, 16
        plot_w = max(40, width - pad_l - pad_r)
        rel_x = max(0, min(plot_w, x - pad_l))
        return int(round(center_hz - half_span_hz + rel_x / plot_w * 2 * half_span_hz))

    def _draw_scope_peaks(self, view_center_hz, span_khz):
        canvas = self.scope_canvas
        canvas.delete("scope_peak")
        if not getattr(self, "scope_peaks_marked", False):
            return
        if view_center_hz is None:
            return
        width = max(200, canvas.winfo_width())
        height = max(110, canvas.winfo_height())
        pad_l, pad_r = 16, 16
        plot_w = max(40, width - pad_l - pad_r)
        top_y, base_y = 16, height - 22
        half_span_hz = max(0.0, span_khz * 1000.0)
        min_hz = view_center_hz - half_span_hz
        max_hz = view_center_hz + half_span_hz
        points_by_frequency = dict(self.scope_points)
        for frequency_hz in self.scope_peak_frequencies:
            if not min_hz <= frequency_hz <= max_hz:
                continue
            s_raw = points_by_frequency.get(frequency_hz)
            if s_raw is None:
                continue
            x = pad_l + int(
                ((frequency_hz - min_hz) / (max_hz - min_hz)) * plot_w
            )
            y = base_y - int(
                max(0.0, min(1.0, s_raw / 255.0)) * (base_y - top_y)
            )
            canvas.create_oval(
                x - 4,
                y - 4,
                x + 4,
                y + 4,
                fill="#fb7185",
                outline="#ffffff",
                width=1,
                tags=("scope_peak",),
            )
            peak_text = f"{frequency_hz / 1000.0:.1f}"
            peak_y = max(top_y + 9, y - 14)
            canvas.create_rectangle(
                x - 22,
                peak_y - 7,
                x + 22,
                peak_y + 7,
                fill="#18121e",
                outline="#fb7185",
                tags=("scope_peak",),
            )
            canvas.create_text(
                x,
                peak_y,
                text=peak_text,
                fill="#fecdd3",
                font=("Consolas", 7, "bold"),
                tags=("scope_peak",),
            )

    def _draw_scope_cursor(self):
        canvas = self.scope_canvas
        canvas.delete("scope_cursor")
        cursor_x = getattr(self, "scope_cursor_x", None)
        if cursor_x is None:
            info_var = getattr(self, "scope_cursor_info_var", None)
            if info_var is not None:
                info_var.set("Band Scope  •  -- kHz  •  S-meter --")
            return
        frequency_hz = self._scope_frequency_at_x(cursor_x)
        if frequency_hz is None:
            info_var = getattr(self, "scope_cursor_info_var", None)
            if info_var is not None:
                info_var.set("Band Scope  •  -- kHz  •  S-meter --")
            return
        self.scope_cursor_frequency_hz = frequency_hz
        width = max(200, canvas.winfo_width())
        height = max(110, canvas.winfo_height())
        pad_l, pad_r = 16, 16
        x = max(pad_l, min(width - pad_r, cursor_x))
        nearest_level = None
        points = getattr(self, "scope_points", ())
        if points:
            try:
                _, nearest_level = min(
                    points, key=lambda point: abs(point[0] - frequency_hz)
                )
                nearest_level = format_s_level(int(nearest_level))
            except (TypeError, ValueError):
                nearest_level = None
        level_text = nearest_level if nearest_level is not None else "--"
        info_var = getattr(self, "scope_cursor_info_var", None)
        if info_var is not None:
            info_var.set(
                f"Band Scope  •  {frequency_hz / 1000.0:.3f} kHz"
                f"  •  S-meter {level_text}"
            )
        canvas.create_line(
            x,
            16,
            x,
            height - 22,
            fill="#fbbf24",
            dash=(3, 2),
            width=1,
            tags=("scope_cursor",),
        )
        canvas.tag_raise("dx_spot_card")
        canvas.tag_raise("dx_spot_label")

    def _on_scope_motion(self, event):
        self.scope_cursor_x = event.x
        self.scope_cursor_frequency_hz = self._scope_frequency_at_x(event.x)
        self._draw_scope_cursor()

    def _on_scope_leave(self, event=None):
        self.scope_cursor_x = None
        canvas = event.widget if event is not None else self.scope_canvas
        canvas.delete("scope_cursor")
        info_var = getattr(self, "scope_cursor_info_var", None)
        if info_var is not None:
            info_var.set("Band Scope  •  -- kHz  •  S-meter --")

    def _flash_copy_hint(self, text):
        self._vfo_copy_hint = text
        self.vfo_delta_var.set(text)
        self.root.after(1600, self._clear_copy_hint)

    def _clear_copy_hint(self):
        self._vfo_copy_hint = ""
        if self.running:
            self.vfo_delta_var.set("Sync attivo • Click su VFO A o VFO B per copiare in kHz")
        else:
            self.vfo_delta_var.set("Click su VFO A o VFO B per copiare la frequenza in kHz")

    def _copy_hz_to_input(self, freq_hz, tag):
        if freq_hz is None:
            return
        khz = freq_hz / 1000.0
        self.freq_input.delete(0, tk.END)
        self.freq_input.insert(0, f"{khz:.1f}")
        self._flash_copy_hint(f"{tag}: {khz:.1f} kHz copiati nel campo SET")

    def _on_vfo_row_click(self, vfo_name):
        target_hz = self.vfo_a_hz if vfo_name == "A" else self.vfo_b_hz
        self._copy_hz_to_input(target_hz, f"VFO {vfo_name}")
        if not self.running or not self.rig:
            return
        try:
            if not self.rig.select_vfo(vfo_name):
                raise RuntimeError(f"La radio non ha confermato il VFO {vfo_name}.")
            self.active_vfo = vfo_name
            if target_hz is not None:
                self.last_freq = target_hz
            self._update_vfo_ab_labels()
            self._flash_copy_hint(f"VFO {vfo_name} selezionato")
        except Exception as exc:
            messagebox.showerror(
                "Selezione VFO", str(exc) or exc.__class__.__name__
            )

    def _update_vfo_ab_labels(self):
        self.vfo_a_big_var.set(format_hz_lcd(self.vfo_a_hz))
        self.vfo_b_sub_var.set(format_hz_lcd(self.vfo_b_hz))
        active_is_a = getattr(self, "active_vfo", "A") == "A"
        active_font = ("Consolas", 24, "bold")
        inactive_font = ("Consolas", 13, "bold")
        active_color = THEME["freq_fg"]
        inactive_color = "#b8ebd0"
        self.vfo_a_big_lbl.config(
            font=active_font if active_is_a else inactive_font,
            fg=active_color if active_is_a else inactive_color,
        )
        self.vfo_b_sub_lbl.config(
            font=inactive_font if active_is_a else active_font,
            fg=inactive_color if active_is_a else active_color,
        )
        self.vfo_a_hz_lbl.config(
            font=("Consolas", 16 if active_is_a else 10, "bold"),
            fg=active_color if active_is_a else inactive_color,
        )
        self.vfo_b_hz_lbl.config(
            font=("Consolas", 10 if active_is_a else 16, "bold"),
            fg=inactive_color if active_is_a else active_color,
        )
        if hasattr(self, "vfo_a_badge"):
            self.vfo_a_badge.config(
                fg=THEME["freq_fg"] if active_is_a else "#9be0bc",
                bg="#1b543c" if active_is_a else "#153f2e",
                highlightbackground=THEME["freq_fg"] if active_is_a else "#3c8064",
            )
        if hasattr(self, "vfo_b_badge"):
            self.vfo_b_badge.config(
                fg="#9be0bc" if active_is_a else THEME["freq_fg"],
                bg="#153f2e" if active_is_a else "#1b543c",
                highlightbackground="#3c8064" if active_is_a else THEME["freq_fg"],
            )
        if hasattr(self, "scope_canvas"):
            marker_state = (
                getattr(self, "running", False),
                self.active_vfo,
                self.vfo_a_hz if active_is_a else self.vfo_b_hz,
            )
            if marker_state != getattr(self, "_scope_vfo_marker_state", None):
                self._scope_vfo_marker_state = marker_state
                self.root.after(0, self._draw_scope_vfo_marker)

    def _record_vfo_frequency(self, freq_hz):
        if freq_hz is None:
            return
        if self.last_freq is not None and abs(freq_hz - self.last_freq) > 500:
            other_vfo = "B" if self.active_vfo == "A" else "A"
            if other_vfo == "A" and self.vfo_a_hz is None:
                self.vfo_a_hz = self.last_freq
            elif other_vfo == "B" and self.vfo_b_hz is None:
                self.vfo_b_hz = self.last_freq

        if self.active_vfo == "A":
            self.vfo_a_hz = freq_hz
        else:
            self.vfo_b_hz = freq_hz
        self._update_vfo_ab_labels()

    def probe_inactive_vfo(self):
        if not self.running or not self.rig or self.scanning or self.probing_vfo:
            return

        rig = self.rig
        orig_vfo = self.active_vfo
        other_vfo = "B" if orig_vfo == "A" else "A"
        self.probing_vfo = True

        def _worker():
            other_freq = None
            switched = False
            switch_attempted = False
            restored = True
            error = None
            try:
                switch_attempted = True
                switched = bool(rig.select_vfo(other_vfo))
                if switched:
                    time.sleep(0.08)
                    other_freq = rig.get_frequency()
                else:
                    error = f"La radio non ha confermato il VFO {other_vfo}."
            except Exception as exc:
                error = str(exc) or exc.__class__.__name__
            finally:
                if switch_attempted:
                    try:
                        restored = bool(rig.select_vfo(orig_vfo))
                        if not restored and error is None:
                            error = f"Impossibile ripristinare il VFO {orig_vfo}."
                        time.sleep(0.06)
                    except Exception as exc:
                        restored = False
                        error = str(exc) or exc.__class__.__name__
                self._dispatch_to_ui(
                    self._finish_vfo_probe,
                    other_vfo,
                    other_freq,
                    restored,
                    error,
                )

        self._start_radio_thread(_worker)

    def _finish_vfo_probe(self, other_vfo, other_freq, restored, error):
        self.probing_vfo = False
        if other_freq is not None:
            if other_vfo == "A":
                self.vfo_a_hz = other_freq
            else:
                self.vfo_b_hz = other_freq
        if not restored:
            self.active_vfo = other_vfo
        if error:
            messagebox.showerror(
                "Sincronizzazione VFO",
                error,
            )
        self._update_vfo_ab_labels()
    def _set_connection_inputs_state(self, enabled):
        state = "normal" if enabled else "disabled"
        try:
            if self.connection_mode_combo.winfo_exists():
                self.connection_mode_combo.config(state="readonly" if enabled else "disabled")
        except tk.TclError:
            pass
        for widget in (
            getattr(self, "port_entry", None),
            getattr(self, "civ_entry", None),
            getattr(self, "baud_combo", None),
            getattr(self, "cat4om_host_entry", None),
            getattr(self, "cat4om_port_entry", None),
            getattr(self, "cat4om_radio_entry", None),
            getattr(self, "cat4om_password_entry", None),
        ):
            if widget is not None:
                try:
                    if widget.winfo_exists():
                        widget.config(state=state)
                except (AttributeError, tk.TclError):
                    pass

    def _on_connection_mode_change(self, event=None):
        before = getattr(self, "dialog_btn_connect", None)
        mode_combo = event.widget if event is not None else self.connection_mode_combo
        direct_frame = getattr(self, "direct_connection_frame", None)
        cat4om_frame = getattr(self, "cat4om_connection_frame", None)
        self.cfg["connection_mode"] = (
            "cat4om" if mode_combo.get() == "CAT4OM" else "direct"
        )
        save_config(CONFIG_FILE, {"connection_mode": self.cfg["connection_mode"]})
        if direct_frame is None or cat4om_frame is None:
            return
        try:
            if not direct_frame.winfo_exists() or not cat4om_frame.winfo_exists():
                return
            if before is not None and not before.winfo_exists():
                before = None
        except tk.TclError:
            return
        if mode_combo.get() == "CAT4OM":
            direct_frame.pack_forget()
            if before:
                cat4om_frame.pack(fill="x", before=before)
            else:
                cat4om_frame.pack(fill="x")
        else:
            cat4om_frame.pack_forget()
            if before:
                direct_frame.pack(fill="x", before=before)
            else:
                direct_frame.pack(fill="x")
        self._set_connection_inputs_state(not self.running)

    def _on_close(self):
        self._closing = True
        dispatch_after_id = getattr(self, "_ui_dispatch_after_id", None)
        if dispatch_after_id is not None:
            try:
                self.root.after_cancel(dispatch_after_id)
            except tk.TclError:
                pass
        self.running = False
        self.scanning = False
        self.tuning = False
        stop_event = getattr(self, "_radio_stop_event", None)
        if stop_event is not None:
            stop_event.set()
        dx_client = getattr(self, "dx_client", None)
        if getattr(self, "dx_connected", False) or getattr(
            dx_client, "connected", False
        ):
            self._disconnect_dx_cluster()
        rig = self.rig
        try:
            if rig:
                rig.close()
        except Exception as exc:
            messagebox.showerror(
                "Errore chiusura CAT",
                f"Impossibile chiudere la connessione radio: {exc}",
            )
        finally:
            self.rig = None
            self._stop_radio_threads()
            self.root.destroy()

    def update_smeter_reading(self, raw_val):
        now = time.monotonic()
        clamped = max(0, min(255, int(raw_val)))
        self._last_s_raw = clamped
        retain_sec = self._get_retain_seconds()

        if clamped >= self._peak_s_raw:
            self._peak_s_raw = clamped
            self._peak_s_time = now
        elif (now - self._peak_s_time) >= retain_sec:
            self._peak_s_raw = max(clamped, self._peak_s_raw - 8)

        self._render_smeter()
        cur_lbl = format_s_level(self._last_s_raw)
        pk_lbl = format_s_level(self._peak_s_raw)
        self.s_text_var.set(f"Livello: {cur_lbl}  |  Picco: {pk_lbl}")

    def _start_smeter_retain_tick(self):
        def _tick():
            if self.running and not self.scanning:
                now = time.monotonic()
                retain_sec = self._get_retain_seconds()
                if self._peak_s_raw > self._last_s_raw and (now - self._peak_s_time) >= retain_sec:
                    self._peak_s_raw = max(self._last_s_raw, self._peak_s_raw - 8)
                    self._render_smeter()
                    cur_lbl = format_s_level(self._last_s_raw)
                    pk_lbl = format_s_level(self._peak_s_raw)
                    self.s_text_var.set(f"Livello: {cur_lbl}  |  Picco: {pk_lbl}")
            self.root.after(100, _tick)

        self.root.after(100, _tick)

    def _on_scope_mousewheel(self, event):
        if getattr(event, "state", 0) & SHIFT_MASK:
            return self._on_scope_horizontal_mousewheel(event)

        delta = getattr(event, "delta", 0)
        if delta > 0 or getattr(event, "num", None) == 4:
            step = -1
        elif delta < 0 or getattr(event, "num", None) == 5:
            step = 1
        else:
            return

        current_index = self.span_combo.current()
        if current_index < 0:
            return "break"

        next_index = max(
            0, min(len(SCOPE_SPANS_KHZ) - 1, current_index + step)
        )
        if next_index != current_index:
            self.span_combo.current(next_index)
            self.draw_scope_graph()
        return "break"

    def _on_scope_horizontal_mousewheel(self, event):
        delta = getattr(event, "delta", 0)
        button = getattr(event, "num", None)
        if delta > 0 or button == 4:
            direction = -1
        elif delta < 0 or button == 5:
            direction = 1
        else:
            return

        if not self.scope_points or self.scope_center_hz is None:
            return "break"

        try:
            half_span_hz = float(self.span_combo.get().replace(",", ".")) * 1000.0
        except ValueError:
            return "break"
        min_center_hz = min(freq for freq, _ in self.scope_points) + half_span_hz
        max_center_hz = max(freq for freq, _ in self.scope_points) - half_span_hz
        if min_center_hz > max_center_hz:
            return "break"

        current_center_hz = getattr(self, "scope_view_center_hz", None)
        if current_center_hz is None:
            current_center_hz = self.scope_center_hz
        pan_step_hz = max(1, int(round(half_span_hz / 2.0)))
        next_center_hz = max(
            min_center_hz,
            min(max_center_hz, current_center_hz + direction * pan_step_hz),
        )
        if next_center_hz != current_center_hz:
            self.scope_view_center_hz = next_center_hz
            self.draw_scope_graph()
        return "break"

    def _render_smeter(self):
        render_smeter_canvas(self.smeter_canvas, self._last_s_raw, self._peak_s_raw)

    def on_scope_click(self, event):
        if not self.scope_points or not self.running or not self.rig:
            return
        target_hz = self._scope_frequency_at_x(event.x)
        if target_hz is not None:
            self._qsy_scope_frequency(target_hz, precise_input=True)

    def _on_scope_spot_click(self, event):
        for tag in event.widget.gettags("current"):
            if not tag.startswith("dxspot_"):
                continue
            try:
                target_hz = int(tag[len("dxspot_"):])
            except ValueError:
                return "break"
            self._qsy_scope_frequency(target_hz)
            return "break"
        return "break"

    def _qsy_scope_frequency(self, target_hz, precise_input=False):
        if not self.running or not self.rig:
            return
        self.scanning = False
        self.freq_input.delete(0, tk.END)
        precision = 3 if precise_input else 1
        self.freq_input.insert(0, f"{target_hz / 1000.0:.{precision}f}")

        def _qsy():
            try:
                self.rig.set_frequency(target_hz)
            except Exception:
                pass

        self._start_radio_thread(_qsy)

    def start_scope_scan(self):
        if self.audio_analyzing:
            return
        if self.gemma_busy:
            self._set_gemma_progress("Attendi la fine dell'analisi Gemma.")
            return
        if not self.running or not self.rig:
            messagebox.showwarning("Non connesso", "Connettiti prima all'IC-7400.")
            return
        if self.scanning or self.band_switching:
            return

        try:
            span_khz = float(self.span_combo.get().replace(",", "."))
            step_khz = float(self.step_combo.get().replace(",", "."))
        except ValueError:
            return

        center_hz = self.last_freq
        if center_hz is None:
            try:
                center_hz = int(round(float(self.freq_input.get().replace(",", ".")) * 1000))
            except ValueError:
                return

        span_hz = int(round(span_khz * 1000))
        step_hz = max(100, int(round(step_khz * 1000)))
        freqs = list(range(center_hz - span_hz, center_hz + span_hz + 1, step_hz))
        mode = self.current_mode
        use_gemma = self.gemma_enabled_var.get()
        cluster_spots = [
            dict(spot) for spot in getattr(self, "dx_spots", [])
        ]

        self.scope_center_hz = center_hz
        self.scope_view_center_hz = center_hz
        self.scope_points = []
        self.scope_peak_frequencies = []
        self.scope_peaks_marked = False
        self.scope_cursor_x = None
        self.scope_cursor_frequency_hz = None
        self.btn_scope_peaks.config(text="Marca picchi")
        self.scanning = True
        self._update_band_buttons_state()
        self.btn_scan.config(text="Scansione...")
        if use_gemma:
            self._set_gemma_progress(
                "Scansione in corso; analisi al termine..."
            )

        self._start_radio_thread(
            self._run_scope_scan,
            args=(
                center_hz,
                freqs,
                span_khz,
                step_khz,
                mode,
                use_gemma,
                cluster_spots,
            ),
        )

    def stop_scope_scan(self):
        self.scanning = False
        self.btn_scan.config(text="▶ Avvia Scan")

    def mark_scope_peaks(self):
        if self.scope_peaks_marked:
            self.scope_peaks_marked = False
            self.scope_peak_frequencies = []
            self.btn_scope_peaks.config(text="Marca picchi")
            self.draw_scope_graph()
            return
        if not self.scope_points:
            messagebox.showinfo(
                "Picchi Band Scope",
                "Esegui una scansione prima di marcare i picchi.",
            )
            return

        points = sorted(self.scope_points)
        peaks = []
        index = 0
        while index < len(points):
            plateau_end = index
            while (
                plateau_end + 1 < len(points)
                and points[plateau_end + 1][1] == points[index][1]
            ):
                plateau_end += 1
            s_raw = points[index][1]
            previous = points[index - 1][1] if index > 0 else None
            following = (
                points[plateau_end + 1][1]
                if plateau_end + 1 < len(points)
                else None
            )
            if (
                (previous is None or s_raw > previous)
                and (following is None or s_raw > following)
            ):
                peaks.append(points[index][0])
            index = plateau_end + 1
        if not peaks:
            messagebox.showinfo(
                "Picchi Band Scope",
                "Nessun picco locale rilevato nei punti acquisiti.",
            )
            return
        self.scope_peak_frequencies = peaks
        self.scope_peaks_marked = True
        self.btn_scope_peaks.config(text="Nascondi picchi")
        self.draw_scope_graph()

    def save_scope_frequency_memory(self):
        if not self.scope_points:
            messagebox.showwarning(
                "Frequenza non disponibile",
                "Esegui una scansione prima di salvare una frequenza.",
            )
            return
        cursor_x = getattr(self, "scope_cursor_x", None)
        cursor_frequency_hz = (
            self._scope_frequency_at_x(cursor_x)
            if cursor_x is not None
            else getattr(self, "scope_cursor_frequency_hz", None)
        )
        if cursor_frequency_hz is None:
            messagebox.showwarning(
                "Frequenza non selezionata",
                "Sposta il cursore sul Band Scope per scegliere un punto acquisito.",
            )
            return
        frequency_hz, _ = min(
            self.scope_points,
            key=lambda point: abs(point[0] - cursor_frequency_hz),
        )
        frequency_khz = frequency_hz / 1000.0
        label = simpledialog.askstring(
            "Salva frequenza scansionata",
            f"Frequenza acquisita: {frequency_khz:.3f} kHz\nNome memoria:",
            parent=self.root,
            initialvalue=f"{frequency_khz:.3f}k",
        )
        if label is None:
            return
        label = label.strip()
        if not label:
            messagebox.showwarning(
                "Nome memoria mancante",
                "Inserisci un nome per la memoria.",
            )
            return
        self._add_memory(frequency_hz, label)

    def _on_gemma_toggle(self):
        enabled = self.gemma_enabled_var.get()
        self.cfg["gemma_enabled"] = enabled
        save_config(CONFIG_FILE, {"gemma_enabled": enabled})
        if (
            enabled
            and not self.gemma_results
            and self.gemma_status_var.get() == "Analisi Gemma disattivata."
        ):
            self._set_gemma_progress("In attesa della prossima scansione.")

    def clear_gemma_result(self):
        self.gemma_results.clear()
        self.gemma_progress = ""
        self.gemma_status_var.set("")

    def _set_gemma_progress(self, message):
        self.gemma_progress = message
        self._render_gemma_status()

    def _append_gemma_result(self, message):
        self.gemma_results.append(message)
        self.gemma_progress = ""
        self._render_gemma_status()

    def _render_gemma_status(self):
        messages = list(self.gemma_results)
        if self.gemma_progress:
            messages.append(self.gemma_progress)
        self.gemma_status_var.set(
            "\n\n--------------\n\n".join(messages)
        )

    def _sync_gemma_result(self, *trace_info):
        del trace_info
        text = self.gemma_status_var.get()
        self.gemma_result_text.configure(state=tk.NORMAL)
        self.gemma_result_text.delete("1.0", tk.END)
        self.gemma_result_text.insert("1.0", text)
        in_spot_section = False
        for line_number, line in enumerate(text.splitlines(), start=1):
            tag = None
            if line.startswith("Origine: risposta Gemma"):
                tag = "gemma_origin"
                in_spot_section = False
            elif line.lower().startswith("origine: fallback locale"):
                tag = "gemma_fallback"
                in_spot_section = False
            elif line.startswith("Rilevamento:"):
                tag = "gemma_detection"
                in_spot_section = False
            elif line.startswith(("Audio DSP:", "Consiglio DSP:", "Consiglio filtro/PBT:")):
                tag = "gemma_dsp"
                in_spot_section = False
            elif line.startswith("Spot DX:"):
                tag = "gemma_spot"
                in_spot_section = True
            elif in_spot_section and line.startswith("- "):
                tag = "gemma_spot"
            else:
                in_spot_section = False
                if line.startswith("--------------"):
                    tag = "gemma_separator"
            if tag:
                self.gemma_result_text.tag_add(
                    tag, f"{line_number}.0", f"{line_number}.end"
                )
        self.gemma_result_text.configure(state=tk.DISABLED)
        self.gemma_result_text.yview_moveto(1)

    def _show_gemma_decision(self, decision: ScanDecision, error: Optional[str]):
        self.gemma_filter_advice = decision if (
            decision.recommended_filter
            or decision.recommended_pbt1 is not None
            or decision.recommended_pbt2 is not None
        ) else None
        self._update_gemma_advice_button_state()
        if decision.target_khz is None:
            target = ""
        else:
            target = f" • {decision.target_khz:.2f} kHz"
        if decision.action == "zoom" and decision.suggested_step_khz:
            target += f" • step suggerito {decision.suggested_step_khz:g} kHz"
        details = [
            (
                f"Origine: fallback locale (Ollama: {error})"
                if error
                else "Origine: risposta Gemma"
            ),
            f"Rilevamento: {decision.signal_type}{target}",
            f"Dettagli: {decision.reason}",
        ]
        if decision.audio_summary:
            details.append(f"Audio DSP: {decision.audio_summary}")
        if decision.dsp_tip:
            details.append(f"Consiglio DSP: {decision.dsp_tip}")
        filter_advice = []
        if decision.recommended_filter:
            filter_advice.append(decision.recommended_filter)
        if decision.recommended_pbt1 is not None:
            filter_advice.append(f"PBT1 {decision.recommended_pbt1:+d}")
        if decision.recommended_pbt2 is not None:
            filter_advice.append(f"PBT2 {decision.recommended_pbt2:+d}")
        if filter_advice:
            details.append("Consiglio filtro/PBT: " + " • ".join(filter_advice))
        if decision.cluster_info:
            details.append("Spot DX:")
            details.extend(f"- {spot}" for spot in decision.cluster_info)
        else:
            details.append("Spot DX: nessuno spot DX nel range scansionato")
        self._append_gemma_result("\n".join(details))

    def analyze_current_audio(self):
        if not AUDIO_ANALYSIS_ENABLED:
            return
        if self.audio_analyzing:
            return
        if self.scanning or self.band_switching or self.gemma_busy:
            messagebox.showwarning(
                "Analisi audio",
                "Attendi la fine della scansione, del cambio banda "
                "o dell'analisi Gemma.",
            )
            return
        if not self.running or not self.rig:
            messagebox.showwarning(
                "Radio disconnessa",
                "Connettiti prima all'IC-7400.",
            )
            return
        if not self.gemma_enabled_var.get():
            messagebox.showwarning(
                "Gemma disattivata",
                "Attiva 'Analisi AI locale' prima di analizzare l'audio.",
            )
            return
        frequency_hz = self.last_freq
        if frequency_hz is None:
            messagebox.showwarning(
                "Frequenza non disponibile",
                "Attendi la lettura della frequenza corrente dalla radio.",
            )
            return

        mode = self.current_mode
        current_filter = self.current_filter
        current_pbt_pair = (
            tuple(self.pbt_pair)
            if isinstance(self.pbt_pair, (tuple, list))
            and len(self.pbt_pair) == 2
            else None
        )
        dx_spots = [dict(spot) for spot in getattr(self, "dx_spots", [])]
        device_name = str(
            self.cfg.get("audio_input_device", "2- USB Audio CODEC")
        )
        self.audio_analyzing = True
        self.btn_audio_analyze.config(state=tk.DISABLED)
        self._set_gemma_progress(
            f"Acquisizione audio USB per 2 s a {frequency_hz / 1000:.1f} kHz..."
        )
        self._start_radio_thread(
            self._run_audio_analysis,
            (
                frequency_hz,
                mode,
                dx_spots,
                device_name,
                current_filter,
                current_pbt_pair,
            ),
        )

    def _run_audio_analysis(
        self,
        frequency_hz,
        mode,
        dx_spots,
        device_name,
        current_filter="FIL1",
        current_pbt_pair=None,
    ):
        decision = None
        error = None
        try:
            features = capture_input_audio(device_name, duration_seconds=2.0)
            self.gemma_busy = True
            try:
                decision = self.gemma_assistant.analyze_audio_features(
                    frequency_hz,
                    mode,
                    features.as_dict(),
                    features.summary(),
                    dx_spots=dx_spots,
                    current_filter=current_filter,
                    current_pbt_pair=current_pbt_pair,
                )
                error = self.gemma_assistant.last_error
            finally:
                self.gemma_busy = False
        except Exception as exc:
            error = str(exc) or exc.__class__.__name__
        self._dispatch_to_ui(self._finish_audio_analysis, decision, error)

    def _finish_audio_analysis(
        self, decision: Optional[ScanDecision], error: Optional[str]
    ):
        self.audio_analyzing = False
        state = tk.NORMAL if AUDIO_ANALYSIS_ENABLED else tk.DISABLED
        self.btn_audio_analyze.config(state=state)
        if decision is not None:
            self._show_gemma_decision(decision, error)
        else:
            self._append_gemma_result(
                f"Analisi audio non riuscita: {error}"
            )

    def _run_scope_scan(
        self,
        center_hz,
        freqs,
        span_khz,
        step_khz,
        mode,
        use_gemma,
        cluster_spots=(),
    ):
        results = []
        completed = False
        scan_error = None
        try:
            rig = self.rig

            def update_points(points):
                self._dispatch_to_ui(self._update_scope_points, points)

            scanner = getattr(self, "scanner_controller", None)
            if scanner is None:
                scanner = ScannerController()
            scan_result = scanner.scan(
                rig,
                center_hz,
                freqs,
                lambda: self.scanning and self.running,
                on_points=update_points,
            )
            results = list(scan_result.points)
            completed = scan_result.completed
        except Exception as exc:
            scan_error = str(exc) or exc.__class__.__name__
        finally:
            self._dispatch_to_ui(self._finish_scope_scan, scan_error)
        if scan_error:
            return
        if use_gemma:
            if completed:
                self.gemma_busy = True
                decision = None
                error = None
                try:
                    decision = self.gemma_assistant.analyze_sweep(
                        center_hz,
                        span_khz,
                        step_khz,
                        mode,
                        results,
                        dx_spots=cluster_spots,
                    )
                    error = self.gemma_assistant.last_error
                except Exception as exc:
                    error = str(exc) or exc.__class__.__name__
                finally:
                    self.gemma_busy = False
                if decision is not None:
                    self._dispatch_to_ui(
                        self._show_gemma_decision, decision, error
                    )
                elif error:
                    self._dispatch_to_ui(
                        self._append_gemma_result,
                        f"Analisi Gemma non riuscita: {error}",
                    )
            else:
                self._dispatch_to_ui(
                    self._set_gemma_progress,
                    "Scansione interrotta: analisi Gemma non eseguita",
                )

    def _update_scope_points(self, points):
        self.scope_points = list(points)
        self.draw_scope_graph()

    def _finish_scope_scan(self, error):
        self.scanning = False
        self.btn_scan.config(text="▶ Avvia Scan")
        self._update_band_buttons_state()
        if error:
            messagebox.showerror("Scansione", error)

    def open_propagation_window(self):
        window = getattr(self, "_propagation_window", None)
        if window is not None and window.winfo_exists():
            window.lift()
            window.focus_force()
            return
        self._reload_saved_config()
        self._propagation_window = PropagationWindow(self)

    def save_propagation_locator(self, locator):
        locator_to_coordinates(locator)
        _update_config_atomic(CONFIG_FILE, {"station_locator": locator})
        self.cfg["station_locator"] = locator

    def tune_propagation_frequency(self, frequency_hz):
        parent = self._propagation_window
        if not self.running or not self.rig:
            messagebox.showwarning(
                "Radio disconnessa", "Connettiti prima alla radio.", parent=parent
            )
            return
        if self.scanning or self.band_switching or self.probing_vfo or self.frequency_stepping:
            messagebox.showwarning(
                "Radio occupata", "Attendi la fine dell'operazione radio in corso.", parent=parent
            )
            return
        rig = self.rig
        self.frequency_stepping = True
        self._update_quick_controls_state()

        def tune():
            error = None
            try:
                if not rig.set_frequency(frequency_hz):
                    raise RuntimeError("La radio non ha confermato la frequenza.")
            except Exception as exc:
                error = str(exc) or exc.__class__.__name__
            self._dispatch_to_ui(
                self._finish_observed_frequency,
                rig,
                frequency_hz,
                error,
                "Propagazione",
            )

        try:
            self._start_radio_thread(tune)
        except (OSError, RuntimeError) as error:
            self.frequency_stepping = False
            self._update_quick_controls_state()
            messagebox.showerror("Propagazione", str(error), parent=parent)

    def open_memory_window(self):
        try:
            memory_window = getattr(self, "_memory_window", None)
            if memory_window is not None and memory_window.winfo_exists():
                memory_window.lift()
                memory_window.focus_set()
                return memory_window
        except tk.TclError:
            pass

        dialog = tk.Toplevel(self.root)
        dialog.title("Memorie")
        dialog.configure(bg=THEME["bg"])
        dialog.geometry("1000x620")
        dialog.minsize(720, 440)
        dialog.transient(self.root)
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        self._memory_window = dialog

        notebook = ttk.Notebook(dialog)
        notebook.pack(fill="both", expand=True, padx=12, pady=12)
        memory_tab = tk.Frame(notebook, bg=THEME["bg"])
        eibi_tab = tk.Frame(notebook, bg=THEME["bg"])
        notebook.add(memory_tab, text="Memorie")
        notebook.add(eibi_tab, text="EIBI CSV")

        card_mem, body_mem = self._make_card(memory_tab, "MEMORIE")
        card_mem.pack(fill="both", expand=True, padx=12, pady=12)

        mem_name_row = tk.Frame(body_mem, bg=THEME["panel"])
        mem_name_row.pack(fill="x", pady=(0, 8))
        tk.Label(
            mem_name_row, text="Etichetta:",
            font=("Segoe UI", 9), fg=THEME["muted"], bg=THEME["panel"]
        ).pack(side="left")
        self.mem_name_entry = self._make_entry(mem_name_row, width=28)
        self.mem_name_entry.pack(side="left", fill="x", expand=True, padx=(6, 0))

        list_wrap = tk.Frame(
            body_mem,
            bg=THEME["surface"],
            highlightbackground=THEME["border"],
            highlightthickness=1,
        )
        list_wrap.pack(fill="both", expand=True)

        self.mem_listbox = tk.Listbox(
            list_wrap, height=12, font=("Consolas", 10),
            bg=THEME["surface"], fg=THEME["fg"],
            selectbackground=THEME["btn_active"], selectforeground="#ffffff",
            relief="flat", highlightthickness=0, activestyle="none"
        )
        self.mem_listbox.pack(side="left", fill="both", expand=True, padx=5, pady=4)
        self.mem_listbox.bind(
            "<Double-Button-1>", _tk_event_handler(self.recall_selected_memory)
        )

        scrollbar = tk.Scrollbar(
            list_wrap, command=self.mem_listbox.yview,
            bg=THEME["card"], troughcolor=THEME["surface"]
        )
        scrollbar.pack(side="right", fill="y")
        self.mem_listbox.config(yscrollcommand=scrollbar.set)

        mem_btns = tk.Frame(body_mem, bg=THEME["panel"])
        mem_btns.pack(fill="x", pady=(8, 0))
        for col_i in range(3):
            mem_btns.columnconfigure(col_i, weight=1)

        self._make_button(
            mem_btns, "Salva", self.save_quick_memory,
            variant="primary", pady=4, font_size=9
        ).grid(row=0, column=0, padx=(0, 4), sticky="ew")
        self._make_button(
            mem_btns, "Richiama", self.recall_selected_memory,
            variant="default", pady=4, font_size=9
        ).grid(row=0, column=1, padx=2, sticky="ew")
        self._make_button(
            mem_btns, "Elimina", self.delete_selected_memory,
            variant="danger", pady=4, font_size=9
        ).grid(row=0, column=2, padx=(4, 0), sticky="ew")

        schedule_card, schedule_body = self._make_card(
            eibi_tab, "ORARI EIBI IMPORTATI"
        )
        schedule_card.pack(fill="both", expand=True, padx=6, pady=6)

        schedule_toolbar = tk.Frame(schedule_body, bg=THEME["panel"])
        schedule_toolbar.pack(fill="x", pady=(0, 8))
        self._make_button(
            schedule_toolbar,
            "Carica CSV",
            self.load_eibi_csv,
            variant="primary",
            pady=4,
            font_size=9,
        ).pack(side="left")
        self.eibi_status_var = tk.StringVar(value=self.eibi_status)
        tk.Label(
            schedule_toolbar,
            textvariable=self.eibi_status_var,
            font=("Segoe UI", 9),
            fg=THEME["muted"],
            bg=THEME["panel"],
            anchor="w",
        ).pack(side="left", fill="x", expand=True, padx=(10, 0))

        columns = (
            "frequency_khz", "time", "days", "itu", "station", "language",
            "target", "remarks", "power", "start", "stop",
        )
        headings = {
            "frequency_khz": "kHz",
            "time": "Orario UTC",
            "days": "Giorni",
            "itu": "ITU",
            "station": "Stazione",
            "language": "Lingua",
            "target": "Target",
            "remarks": "Note",
            "power": "kW",
            "start": "Dal",
            "stop": "Al",
        }
        widths = {
            "frequency_khz": 85,
            "time": 100,
            "days": 65,
            "itu": 55,
            "station": 220,
            "language": 90,
            "target": 85,
            "remarks": 170,
            "power": 55,
            "start": 80,
            "stop": 80,
        }
        schedule_wrap = tk.Frame(schedule_body, bg=THEME["surface"])
        schedule_wrap.pack(fill="both", expand=True)
        schedule_wrap.columnconfigure(0, weight=1)
        schedule_wrap.rowconfigure(0, weight=1)
        self.eibi_tree = ttk.Treeview(
            schedule_wrap,
            columns=columns,
            show="headings",
            height=16,
            selectmode="browse",
            style="DX.Treeview",
        )
        self.eibi_tree.bind("<ButtonRelease-1>", self._on_eibi_frequency_click)
        for column in columns:
            self.eibi_tree.heading(column, text=headings[column])
            self.eibi_tree.column(
                column,
                width=widths[column],
                minwidth=50,
                stretch=column in ("station", "remarks"),
            )
        self.eibi_vertical_scrollbar = ttk.Scrollbar(
            schedule_wrap, orient="vertical", command=self.eibi_tree.yview
        )
        self.eibi_horizontal_scrollbar = ttk.Scrollbar(
            schedule_wrap, orient="horizontal", command=self.eibi_tree.xview
        )
        self.eibi_tree.configure(
            yscrollcommand=self.eibi_vertical_scrollbar.set,
            xscrollcommand=self.eibi_horizontal_scrollbar.set,
        )
        self.eibi_tree.grid(row=0, column=0, sticky="nsew")
        self.eibi_vertical_scrollbar.grid(row=0, column=1, sticky="ns")
        self.eibi_horizontal_scrollbar.grid(row=1, column=0, sticky="ew")
        self.refresh_memory_list()
        self.refresh_eibi_schedule()
        return dialog

    def _on_eibi_frequency_click(self, event):
        tree = self.eibi_tree
        if (
            tree.identify_region(event.x, event.y) != "cell"
            or tree.identify_column(event.x) != "#1"
        ):
            return
        item = tree.identify_row(event.y)
        if not item:
            return
        values = tree.item(item, "values")
        try:
            frequency_khz = float(values[0])
            if not math.isfinite(frequency_khz) or frequency_khz <= 0:
                raise ValueError("Frequenza non valida")
            frequency_hz = round(frequency_khz * 1000)
            if frequency_hz <= 0:
                raise ValueError("Frequenza inferiore a 1 Hz")
        except (IndexError, TypeError, ValueError, OverflowError) as error:
            messagebox.showerror("Frequenza EIBI", str(error), parent=self._memory_window)
            return
        if not self.running or not self.rig:
            messagebox.showwarning(
                "Radio disconnessa",
                "Connettiti prima alla radio per sintonizzare la frequenza.",
                parent=self._memory_window,
            )
            return
        if self.scanning or self.band_switching or self.probing_vfo or self.frequency_stepping:
            messagebox.showwarning(
                "Radio occupata",
                "Attendi la fine dell'operazione radio in corso.",
                parent=self._memory_window,
            )
            return
        rig = self.rig
        self.frequency_stepping = True
        self._update_quick_controls_state()

        def tune():
            error = None
            try:
                if not rig.set_frequency(frequency_hz):
                    raise RuntimeError("La radio non ha confermato la frequenza.")
            except (OSError, RuntimeError, ValueError) as exc:
                error = str(exc) or exc.__class__.__name__
            self._dispatch_to_ui(
                self._finish_eibi_frequency, rig, frequency_hz, error
            )

        self._start_radio_thread(tune)

    def _finish_eibi_frequency(self, rig, frequency_hz, error):
        self._finish_observed_frequency(rig, frequency_hz, error, "Frequenza EIBI")

    def _finish_observed_frequency(self, rig, frequency_hz, error, title):
        self.frequency_stepping = False
        self._update_quick_controls_state()
        if error:
            messagebox.showerror(title, error)
        elif self.running and self.rig is rig:
            self.last_freq = frequency_hz
            self._record_vfo_frequency(frequency_hz)
            self.freq_input.delete(0, tk.END)
            self.freq_input.insert(0, f"{frequency_hz / 1000.0:.3f}")

    def _restore_eibi_schedule(self):
        try:
            schedule, status = load_saved_eibi_schedule(EIBI_SCHEDULE_FILE)
        except FileNotFoundError:
            return
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
            self.eibi_status = "Errore nel ripristino EIBI"
            messagebox.showerror(
                "Ripristino CSV EIBI",
                f"Impossibile ripristinare l'elenco EIBI salvato:\n{error}",
                parent=self.root,
            )
            return
        self.eibi_schedule = schedule
        self.eibi_status = status

    def load_eibi_csv(self):
        filepath = filedialog.askopenfilename(
            parent=self._memory_window,
            title="Carica orario EIBI",
            filetypes=(("File CSV", "*.csv"), ("Tutti i file", "*.*")),
        )
        if not filepath:
            return
        try:
            schedule, skipped = load_eibi_schedule(filepath)
        except (OSError, UnicodeError, csv.Error, ValueError) as error:
            messagebox.showerror(
                "Caricamento CSV EIBI",
                f"Impossibile caricare il file:\n{error}",
                parent=self._memory_window,
            )
            return

        status = f"{os.path.basename(filepath)} • {len(schedule)} frequenze"
        if skipped:
            status += f" • {skipped} righe ignorate"
        try:
            save_eibi_schedule(EIBI_SCHEDULE_FILE, schedule, status)
        except OSError as error:
            messagebox.showerror(
                "Salvataggio CSV EIBI",
                f"Impossibile salvare l'elenco EIBI:\n{error}",
                parent=self._memory_window,
            )
            return
        self.eibi_schedule = schedule
        self.eibi_status = status
        self.eibi_status_var.set(status)
        self.refresh_eibi_schedule()

    def refresh_eibi_schedule(self):
        tree = getattr(self, "eibi_tree", None)
        if tree is None:
            return
        try:
            if not tree.winfo_exists():
                return
        except tk.TclError:
            return
        for item in tree.get_children():
            tree.delete(item)
        for record in self.eibi_schedule:
            tree.insert(
                "",
                "end",
                values=(
                    f"{record['frequency_khz']:.3f}",
                    record["time"],
                    record["days"],
                    record["itu"],
                    record["station"],
                    record["language"],
                    record["target"],
                    record["remarks"],
                    record["power"],
                    record["start"],
                    record["stop"],
                ),
            )

    def refresh_memory_list(self):
        mem_listbox = getattr(self, "mem_listbox", None)
        if mem_listbox is None:
            return
        try:
            if not mem_listbox.winfo_exists():
                return
        except tk.TclError:
            return
        mem_listbox.delete(0, tk.END)
        for m in self.memories:
            mhz = m["freq_hz"] / 1_000_000.0
            line = f" {m['name']:<12}  {mhz:>10.3f} MHz  {m['mode']:<5} ({m['filter']})"
            mem_listbox.insert(tk.END, line)

    def save_quick_memory(self):
        if self.last_freq is not None:
            freq_hz = self.last_freq
        else:
            try:
                khz = float(self.freq_input.get().replace(",", "."))
                freq_hz = int(round(khz * 1000))
            except ValueError:
                messagebox.showwarning("Frequenza non valida", "Inserisci una frequenza valida in kHz.")
                return

        name_entry = getattr(self, "mem_name_entry", None)
        label = ""
        if name_entry is not None:
            try:
                if name_entry.winfo_exists():
                    label = name_entry.get().strip()
            except tk.TclError:
                pass
        if not label:
            label = f"{freq_hz / 1000.0:.1f}k"

        self._add_memory(freq_hz, label)

    def _add_memory(self, freq_hz, label):
        entry = {
            "name": label,
            "freq_hz": int(freq_hz),
            "mode": self.current_mode,
            "filter": self.current_filter,
        }
        self.memories.append(entry)
        save_memories(MEMORIES_FILE, self.memories)
        name_entry = getattr(self, "mem_name_entry", None)
        if name_entry is not None:
            try:
                if name_entry.winfo_exists():
                    name_entry.delete(0, tk.END)
            except tk.TclError:
                pass
        self.refresh_memory_list()

    def recall_selected_memory(self):
        sel = self.mem_listbox.curselection()
        if not sel:
            return
        m = self.memories[sel[0]]
        freq_hz = int(m["freq_hz"])
        mode = m.get("mode", "USB")
        filt = m.get("filter", "FIL1")

        self.current_mode = mode
        self.current_filter = filt
        self.pbt_pair = None
        self._cw_pbt_baseline = None
        self._update_mode_filter_buttons()
        self.freq_input.delete(0, tk.END)
        self.freq_input.insert(0, f"{freq_hz / 1000.0:.1f}")
        self.draw_filter_graph(mode, filt, self.pbt_pair)

        if self.running and self.rig:
            def _send():
                try:
                    self.rig.set_frequency(freq_hz)
                    self.rig.set_mode_and_filter(mode, filt)
                except Exception:
                    pass
            self._start_radio_thread(_send)

    def delete_selected_memory(self):
        sel = self.mem_listbox.curselection()
        if not sel:
            return
        del self.memories[sel[0]]
        save_memories(MEMORIES_FILE, self.memories)
        self.refresh_memory_list()

    def _set_radio_connect_label(self, connected):
        text = "Disconnetti Radio" if connected else "Connetti Radio"
        for widget_name in ("btn_connect", "dialog_btn_connect"):
            widget = getattr(self, widget_name, None)
            if widget is not None:
                try:
                    if widget.winfo_exists():
                        widget.config(text=text)
                except tk.TclError:
                    pass

    def toggle_connect(self):
        self._reload_saved_config()
        if not self.running:
            try:
                self._radio_stop_event = threading.Event()
                if self.connection_mode_combo.get() == "CAT4OM":
                    host_entry = getattr(self, "cat4om_host_entry", None)
                    host = self._widget_text(host_entry, self.cfg.get("cat4om_host", "")).strip()
                    if not host:
                        messagebox.showwarning(
                            "Host mancante", "Inserisci l'indirizzo del server CAT4OM."
                        )
                        return
                    try:
                        port_entry = getattr(self, "cat4om_port_entry", None)
                        raw_port = self._widget_text(port_entry, self.cfg.get("cat4om_port", 17301))
                        cat4om_port = int(str(raw_port).strip())
                        if not 1 <= cat4om_port <= 65535:
                            raise ValueError
                    except ValueError:
                        messagebox.showwarning(
                            "Porta non valida",
                            "Inserisci la porta Control del gruppo CAT4OM (es. 17301).",
                        )
                        return

                    radio_entry = getattr(self, "cat4om_radio_entry", None)
                    password_entry = getattr(self, "cat4om_password_entry", None)
                    radio_id = self._widget_text(
                        radio_entry, self.cfg.get("cat4om_radio_id", "")
                    ).strip()
                    password = self._widget_text(
                        password_entry, self.cfg.get("cat4om_password", "")
                    )
                    self.rig = CAT4OMController(
                        host, cat4om_port, radio_id, password
                    )
                    if radio_entry is not None and hasattr(radio_entry, "delete"):
                        radio_entry.delete(0, tk.END)
                        radio_entry.insert(0, self.rig.radio_id)
                    self.cfg.update({
                        "connection_mode": "cat4om",
                        "cat4om_host": host,
                        "cat4om_port": cat4om_port,
                        "cat4om_radio_id": self.rig.radio_id,
                        "cat4om_password": password,
                    })
                    save_config(CONFIG_FILE, {
                        "connection_mode": "cat4om",
                        "cat4om_host": host,
                        "cat4om_port": cat4om_port,
                        "cat4om_radio_id": self.rig.radio_id,
                        "cat4om_password": password,
                    })
                else:
                    port_entry = getattr(self, "port_entry", None)
                    port = self._widget_text(port_entry, self.cfg.get("port", "")).strip()
                    if not port:
                        messagebox.showwarning(
                            "Porta mancante",
                            "Inserisci una porta seriale (es. COM3).",
                        )
                        return
                    try:
                        baud_combo = getattr(self, "baud_combo", None)
                        baud_text = self._widget_text(
                            baud_combo, self.cfg.get("baud", DEFAULT_BAUD)
                        )
                        baud = int(str(baud_text).strip())
                        if baud <= 0:
                            raise ValueError
                    except ValueError:
                        messagebox.showwarning(
                            "Velocità non valida",
                            "Inserisci una velocità valida in bps (es. 19200).",
                        )
                        return
                    try:
                        civ_entry = getattr(self, "civ_entry", None)
                        civ_text = self._widget_text(
                            civ_entry, self.cfg.get("civ_addr", "66h")
                        )
                        rig_addr = parse_civ_address(civ_text)
                    except ValueError:
                        messagebox.showwarning(
                            "CI-V non valido",
                            "Inserisci un indirizzo CI-V valido (es. 66h o 0x66).",
                        )
                        return

                    self.rig = IC7400Controller(port, baud, rig_addr)
                    self.cfg.update({
                        "connection_mode": "direct",
                        "port": port,
                        "baud": baud,
                        "civ_addr": format_civ_address(rig_addr),
                    })
                    save_config(CONFIG_FILE, {
                        "connection_mode": "direct",
                        "port": port,
                        "baud": baud,
                        "civ_addr": format_civ_address(rig_addr),
                    })
                self.running = True
                self.last_freq = None
                self.active_vfo = (
                    self.rig.get_active_vfo()
                    if isinstance(self.rig, CAT4OMController)
                    else "A"
                )
                self.vfo_a_hz = None
                self.vfo_b_hz = None
                self.pbt_pair = None
                self._cw_pbt_baseline = None
                self.preamp_label = "P.AMP --"
                self.att_label = "ATT --"
                self._update_afe_pills()
                self._set_tune_active_ui(False)
                self._last_s_raw = 0
                self._peak_s_raw = 0
                self._peak_s_time = 0.0
                self._set_connection_inputs_state(False)
                self._update_band_buttons_state()
                self._set_radio_connect_label(True)
                self.status_badge.config(text="● ONLINE", fg=THEME["freq_fg"], bg="#132a22", highlightbackground=THEME["lcd_border"])
                self.vfo_delta_var.set("Sync attivo • Click su VFO A o VFO B per copiare in kHz")
                self._update_vfo_ab_labels()
                stop_event = self._radio_stop_event
                self._start_radio_thread(self.poll_vfo_fast, (stop_event,))
                self._start_radio_thread(self.poll_slow_telemetry, (stop_event,))
            except Exception as e:
                messagebox.showerror("Errore Connessione", str(e))
        else:
            self.running = False
            self.scanning = False
            self.tuning = False
            stop_event = getattr(self, "_radio_stop_event", None)
            if stop_event is not None:
                stop_event.set()
            self._update_band_buttons_state()
            self._set_tune_active_ui(False)
            self.btn_scan.config(text="▶ Avvia Scan")
            try:
                if self.rig:
                    rig = self.rig
                    rig.close()
            finally:
                self.rig = None
                self._stop_radio_threads()
            self._set_connection_inputs_state(True)
            self._set_radio_connect_label(False)
            self.status_badge.config(text="● OFFLINE", fg=THEME["muted"], bg=THEME["surface"], highlightbackground=THEME["border"])
            self.vfo_a_hz = None
            self.vfo_b_hz = None
            self._update_vfo_ab_labels()
            self.preamp_label = "P.AMP --"
            self.att_label = "ATT --"
            self._update_afe_pills()
            self.vfo_delta_var.set("Disconnesso • Click su VFO A o VFO B per copiare la frequenza in kHz")

    def poll_vfo_fast(self, stop_event=None):
        rig = self.rig
        if rig is None:
            return
        while self.running and not (stop_event and stop_event.is_set()):
            try:
                if not self.scanning and not self.probing_vfo and self._vfo_sync_enabled:
                    active_vfo = None
                    get_active_vfo = getattr(rig, "get_active_vfo", None)
                    if callable(get_active_vfo):
                        active_vfo = get_active_vfo()
                    freq = rig.get_frequency()
                    if freq is not None:
                        self._dispatch_to_ui(
                            self._apply_fast_vfo_poll, active_vfo, freq
                        )
            except Exception:
                pass
            if stop_event is not None:
                stop_event.wait(0.12)
            else:
                time.sleep(0.12)

    def _apply_fast_vfo_poll(self, active_vfo, freq):
        if self._closing or not self.running:
            return
        if active_vfo in ("A", "B"):
            self.active_vfo = active_vfo
        delta = 0 if self.last_freq is None else freq - self.last_freq
        self._record_vfo_frequency(freq)
        self.last_freq = freq
        if not self._vfo_copy_hint:
            delta_str = (
                "Sync attivo • Click su VFO A o VFO B per copiare in kHz"
                if delta == 0
                else f"VFO step: {'+' if delta > 0 else ''}{delta} Hz"
            )
            self.vfo_delta_var.set(delta_str)

    def poll_slow_telemetry(self, stop_event=None):
        rig = self.rig
        if rig is None:
            return
        while self.running and not (stop_event and stop_event.is_set()):
            try:
                if not self.scanning and not self.probing_vfo:
                    telemetry = (
                        rig.get_mode_and_filter(),
                        rig.get_twin_pbt_pair(),
                        rig.get_preamp_and_att(),
                        rig.get_smeter(),
                    )
                    self._dispatch_to_ui(
                        self._apply_slow_telemetry, *telemetry
                    )
            except Exception:
                pass
            if stop_event is not None:
                stop_event.wait(0.40)
            else:
                time.sleep(0.40)

    def _apply_slow_telemetry(self, mode_and_filter, pbt_pair, afe, s_val):
        if self._closing or not self.running:
            return
        mode, filt = mode_and_filter
        pre_lbl, att_lbl = afe
        eff_mode = mode if mode is not None else self.current_mode
        eff_filt = filt if filt is not None else self.current_filter
        mode_or_filt_changed = (
            eff_mode != self.current_mode or eff_filt != self.current_filter
        )

        if pbt_pair is not None:
            self.pbt_pair = pbt_pair
            if eff_mode.replace("-R", "") == "CW":
                if mode_or_filt_changed or self._cw_pbt_baseline is None:
                    if pbt_pair[0] == pbt_pair[1]:
                        self._cw_pbt_baseline = pbt_pair
            else:
                self._cw_pbt_baseline = None

        if pre_lbl is not None:
            self.preamp_label = pre_lbl
        if att_lbl is not None:
            self.att_label = att_lbl
        if pre_lbl is not None or att_lbl is not None:
            self._update_afe_pills()

        if mode is not None or filt is not None:
            self.current_mode = eff_mode
            self.current_filter = eff_filt
            self._update_mode_filter_buttons()
        if mode is not None or filt is not None or pbt_pair is not None:
            self.draw_filter_graph(
                self.current_mode, self.current_filter, self.pbt_pair
            )
        if s_val is not None:
            self.update_smeter_reading(s_val)

    def copy_vfo_to_input(self):
        active_hz = self.vfo_a_hz if self.active_vfo == "A" else self.vfo_b_hz
        target = active_hz if active_hz is not None else self.last_freq
        self._copy_hz_to_input(target, f"VFO {self.active_vfo}")

    def copy_other_vfo_to_input(self):
        other_vfo = "B" if self.active_vfo == "A" else "A"
        other_freq = self.vfo_b_hz if self.active_vfo == "A" else self.vfo_a_hz
        self._copy_hz_to_input(other_freq, f"VFO {other_vfo}")

    def _frequency_key(self, key):
        entry = self.freq_input
        if key == "SET":
            self.apply_freq()
            return
        if key == "CLR":
            entry.delete(0, tk.END)
        elif key == "DEL":
            if entry.selection_present():
                entry.delete(tk.SEL_FIRST, tk.SEL_LAST)
            else:
                text = entry.get()
                if text:
                    entry.delete(len(text) - 1, tk.END)
        else:
            text = entry.get()
            if key == "." and ("." in text or "," in text):
                return
            if entry.selection_present():
                entry.delete(tk.SEL_FIRST, tk.SEL_LAST)
            entry.insert(tk.END, key)
        entry.icursor(tk.END)
        entry.focus_set()

    def apply_freq(self):
        if not self.running:
            return
        try:
            khz = float(self.freq_input.get().replace(",", "."))
            hz = int(round(khz * 1000))
            self.rig.set_frequency(hz)
        except ValueError:
            messagebox.showwarning("Valore non valido", "Inserisci una frequenza in kHz (es. 7074.0)")