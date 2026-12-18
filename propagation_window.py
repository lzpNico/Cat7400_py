import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from local_gemma import LocalGemmaAssistant
from propagation import (
    DX_PATH_MIN_KM, LOCAL_PATH_MAX_KM, PROPAGATION_BANDS,
    fetch_psk_reports, locator_to_coordinates,
)
from widgets import THEME


PSK_REQUEST_INTERVAL = 300


def _propagation_worker(messages, locator, minutes, band, model, base_url, context):
    try:
        summary = fetch_psk_reports(locator, minutes, band)
        messages.put(("status", "Report ricevuti; analisi AI locale in corso..."))
        assistant = LocalGemmaAssistant(model=model, base_url=base_url)
        advice = assistant.analyze_propagation(summary, radio_context=context)
        messages.put(("result", (summary, advice)))
    except Exception as error:
        messages.put(("error", f"{type(error).__name__}: {error}"))


class PropagationWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title("Propagazione - PSK Reporter")
        self.configure(bg=THEME["bg"])
        self.geometry("1120x700")
        self.minsize(850, 500)
        self.messages = queue.Queue()
        self.groups = {}
        self.locator = tk.StringVar(value=str(app.cfg.get("station_locator", "")))
        self.minutes = tk.StringVar(value="60")
        self.band = tk.StringVar(value="Tutte")
        self.status = tk.StringVar(value="Inserisci il locator e avvia l'analisi.")

        controls = tk.Frame(self, bg=THEME["panel"], padx=10, pady=10)
        controls.pack(fill="x")
        for label, variable, width in (
            ("Locator:", self.locator, 12), ("Minuti:", self.minutes, 6),
        ):
            tk.Label(controls, text=label, bg=THEME["panel"], fg=THEME["fg"]).pack(side="left")
            tk.Entry(
                controls, textvariable=variable, width=width, bg=THEME["surface"],
                fg=THEME["fg"], insertbackground=THEME["fg"],
            ).pack(side="left", padx=(5, 14))
        tk.Label(controls, text="Banda:", bg=THEME["panel"], fg=THEME["fg"]).pack(side="left")
        ttk.Combobox(
            controls, textvariable=self.band, values=("Tutte",) + PROPAGATION_BANDS,
            state="readonly", width=8, style="Dark.TCombobox",
        ).pack(side="left", padx=(5, 14))
        self.refresh_button = tk.Button(
            controls, text="Aggiorna & Analizza", command=self.refresh,
            bg=THEME["accent"], fg=THEME["fg"],
            disabledforeground=THEME["fg"], relief="flat", padx=10,
        )
        self.refresh_button.pack(side="left")
        tk.Button(
            controls, text="Sintonizza selezione", command=self.tune_selected,
            bg=THEME["card"], fg=THEME["fg"], relief="flat", padx=10,
        ).pack(side="left", padx=10)

        tk.Label(
            self, bg=THEME["bg"], fg=THEME["muted"], anchor="w", justify="left",
            text="Report del quadrato a 4 caratteri, non necessariamente della tua stazione. "
                 "Prevalgono i modi digitali: attività e SNR non garantiscono aperture. "
                 "La sintonia usa la frequenza osservata e non cambia modo.",
            wraplength=1050,
        ).pack(fill="x", padx=10, pady=5)

        table_frame = tk.Frame(self, bg=THEME["bg"])
        table_frame.pack(fill="both", expand=True, padx=10)
        columns = ("band", "mode", "count", "out", "in", "snr", "max_out", "max_in", "frequency")
        self.table = ttk.Treeview(table_frame, columns=columns, show="headings", height=10)
        for column, title, width in (
            ("band", "Banda", 55), ("mode", "Modo", 65), ("count", "Report", 60),
            ("out", "TX", 45), ("in", "RX", 45), ("snr", "SNR medio/max", 110),
            ("max_out", "Max TX km", 90), ("max_in", "Max RX km", 90),
            ("frequency", "Esempio kHz", 100),
        ):
            self.table.heading(column, text=title)
            self.table.column(column, width=width, minwidth=40, anchor="center")
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)

        text_frame = tk.Frame(self, bg=THEME["bg"])
        text_frame.pack(fill="both", expand=True, padx=10, pady=8)
        self.result = tk.Text(
            text_frame, height=10, wrap="word", state="disabled", bg=THEME["surface"],
            fg=THEME["fg"], insertbackground=THEME["fg"], font=("Segoe UI", 10),
        )
        self.result.tag_configure(
            "section_heading", font=("Segoe UI", 11, "bold"),
            foreground=THEME["accent_hover"], spacing1=7, spacing3=3,
        )
        result_scroll = ttk.Scrollbar(text_frame, orient="vertical", command=self.result.yview)
        self.result.configure(yscrollcommand=result_scroll.set)
        result_scroll.pack(side="right", fill="y")
        self.result.pack(side="left", fill="both", expand=True)
        tk.Label(
            self, textvariable=self.status, bg=THEME["panel"], fg=THEME["fg"],
            anchor="w", padx=10, pady=5,
        ).pack(fill="x", side="bottom")
        self.after(150, self._poll_messages)

    def refresh(self):
        locator = self.locator.get().strip().upper()
        try:
            locator_to_coordinates(locator)
            minutes = int(self.minutes.get().strip())
            if not 1 <= minutes <= 1440:
                raise ValueError("I minuti devono essere compresi tra 1 e 1440.")
        except ValueError as error:
            messagebox.showerror("Propagazione", str(error), parent=self)
            return
        remaining = PSK_REQUEST_INTERVAL - (time.monotonic() - self.app._psk_last_request)
        if remaining > 0:
            messagebox.showwarning(
                "Propagazione",
                f"PSK Reporter richiede almeno 5 minuti tra le richieste. Attendi {int(remaining) + 1} secondi.",
                parent=self,
            )
            return
        band = self.band.get()
        if band not in ("Tutte", *PROPAGATION_BANDS):
            messagebox.showerror("Propagazione", "Banda non valida.", parent=self)
            return
        try:
            self.app.save_propagation_locator(locator)
        except (OSError, ValueError) as error:
            messagebox.showerror("Salvataggio locator", str(error), parent=self)
            return
        self.locator.set(locator)
        context = {
            "frequency_hz": self.app.last_freq,
            "mode": self.app.current_mode,
        }
        assistant = self.app.gemma_assistant
        previous_request = self.app._psk_last_request
        self.app._psk_last_request = time.monotonic()
        self.refresh_button.configure(state="disabled")
        self.status.set("Download report PSK Reporter in corso...")
        try:
            threading.Thread(
                target=_propagation_worker,
                args=(self.messages, locator, minutes, None if band == "Tutte" else band,
                      assistant.model, assistant.base_url, context),
                daemon=True,
            ).start()
        except (OSError, RuntimeError) as error:
            self.app._psk_last_request = previous_request
            self.refresh_button.configure(state="normal")
            self.status.set("Impossibile avviare l'analisi.")
            messagebox.showerror("Propagazione", str(error), parent=self)

    def _poll_messages(self):
        try:
            while True:
                kind, value = self.messages.get_nowait()
                if kind == "status":
                    self.status.set(value)
                elif kind == "error":
                    self.refresh_button.configure(state="normal")
                    self.status.set("Errore: eventuali risultati precedenti non sono aggiornati.")
                    messagebox.showerror("Propagazione", value, parent=self)
                elif kind == "result":
                    self.refresh_button.configure(state="normal")
                    self._show_result(*value)
        except queue.Empty:
            pass
        self.after(150, self._poll_messages)

    def _show_result(self, summary, advice):
        self.table.delete(*self.table.get_children())
        self.groups.clear()
        details = []
        for index, group in enumerate(summary["groups"]):
            item = str(index)
            self.groups[item] = group
            snr = "—" if group["snr_mean"] is None else f'{group["snr_mean"]} / {group["snr_max"]} dB'
            max_out = group["outgoing_max"]
            max_in = group["incoming_max"]
            tx_count = group["outgoing_count"]
            rx_count = group["incoming_count"]
            self.table.insert("", "end", iid=item, values=(
                group["band"], group["mode"], group["count"], tx_count,
                rx_count, snr, max_out["km"] if max_out else "—",
                max_in["km"] if max_in else "—", f'{group["sample_frequency_hz"] / 1000:.1f}',
            ))
            details.append(
                f'{group["band"]} {group["mode"]}: {group["count"]} report; '
                f'TX {tx_count}, RX {rx_count} (differenza TX-RX {tx_count - rx_count:+d}); '
                f'SNR medio/max {snr}.'
            )
            for label, path in (("TX", max_out), ("RX", max_in)):
                if path:
                    details.append(
                        f'• {group["band"]} {group["mode"]} {label}: {path["km"]} km, '
                        f'{path["direction"] or "direzione n.d."} '
                        f'({path["bearing"] if path["bearing"] is not None else "n.d."}°), '
                        f'{path["area"] or path["locator"]}'
                    )
            if group["areas"] or group["directions"] or group["missing_locator"] or group["invalid_snr"]:
                details.append(
                    f'• {group["band"]} {group["mode"]}: aree {", ".join(group["areas"]) or "n.d."}; '
                    f'direzioni {", ".join(group["directions"]) or "n.d."}; '
                    f'locator remoti mancanti/non validi: {group["missing_locator"]}; '
                    f'SNR non validi: {group["invalid_snr"]}.'
                )
        lines = [
            f'Quadrato interrogato: {summary["grid"]}. '
            f'Finestra: {summary.get("minutes", "n.d.")} minuti; '
            f'banda: {summary.get("band_filter") or "tutte"}. '
            "Distanze/azimut approssimati dai centri dei locator.",
            f"RISULTATO: {advice.source}",
        ]
        heading_lines = []

        def add_section(title, items, empty_text):
            lines.extend(("", title))
            heading_lines.append(len(lines))
            lines.extend(f"• {item}" for item in items)
            if not items:
                lines.append(f"• {empty_text}")

        if advice.error:
            lines.append(f"AI non disponibile o risposta non valida: {advice.error}")
        add_section(
            "DATI OSSERVATI PER BANDA/MODO", details,
            "Nessun percorso o report interpretabile.",
        )
        add_section(
            f"QSO LOCALI - fino a {LOCAL_PATH_MAX_KM} km: bande",
            advice.local_bands, "Nessun percorso locale osservato.",
        )
        add_section(
            f"QSO LOCALI - fino a {LOCAL_PATH_MAX_KM} km: modi",
            advice.local_modes, "Nessun modo supportato da dati locali.",
        )
        add_section(
            f"QSO DX - da {DX_PATH_MIN_KM} km: bande",
            advice.dx_bands, "Nessuna banda con percorsi DX osservati.",
        )
        add_section(
            f"QSO DX - da {DX_PATH_MIN_KM} km: modi",
            advice.dx_modes, "Nessun modo supportato da dati DX.",
        )
        add_section(
            "PERCORSI DX PIU' LUNGHI", advice.dx_opportunities,
            "Nessun percorso DX nei dati.",
        )
        add_section("BANDE PIU' OSSERVATE", advice.best_bands, "Nessun dato disponibile.")
        add_section(
            "MODI PIU' OSSERVATI", advice.recommended_modes,
            "Nessun dato disponibile.",
        )
        add_section("CONSIGLIO RF/DSP", [advice.rf_dsp_tip], "Nessun consiglio disponibile.")
        add_section("SINTESI", [advice.reason], "Nessuna sintesi disponibile.")
        if summary["truncated"]:
            lines.append("\nATTENZIONE: raggiunto il limite di report; dati potenzialmente incompleti.")
        if summary["skipped"]:
            lines.append(f'\nReport non interpretabili o non riferibili al quadrato: {summary["skipped"]}.')
        self.result.configure(state="normal")
        self.result.delete("1.0", "end")
        self.result.insert("1.0", "\n".join(lines))
        for line_number in heading_lines:
            self.result.tag_add(
                "section_heading", f"{line_number}.0", f"{line_number}.end"
            )
        self.result.configure(state="disabled")
        self.status.set(
            f'{sum(group["count"] for group in summary["groups"])} report utilizzati. '
            "Nuova richiesta disponibile dopo 5 minuti."
        )

    def tune_selected(self):
        selected = self.table.selection()
        if not selected or selected[0] not in self.groups:
            messagebox.showwarning("Propagazione", "Seleziona una riga della tabella.", parent=self)
            return
        self.app.tune_propagation_frequency(self.groups[selected[0]]["sample_frequency_hz"])
