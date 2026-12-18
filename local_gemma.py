import json
import math
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Literal, Optional

from civ_protocol import FILTER_WIDTHS_HZ
from propagation import DX_PATH_MIN_KM, LOCAL_PATH_MAX_KM


@dataclass
class ScanDecision:
    action: Literal["continue", "hold", "zoom", "skip"]
    target_khz: Optional[float] = None
    suggested_step_khz: Optional[float] = None
    signal_type: str = "Locale"
    dsp_tip: str = ""
    recommended_filter: Optional[str] = None
    recommended_pbt1: Optional[int] = None
    recommended_pbt2: Optional[int] = None
    reason: str = ""
    cluster_info: list[str] = field(default_factory=list)
    audio_summary: str = ""


@dataclass
class PropagationAdvice:
    best_bands: list[str] = field(default_factory=list)
    local_bands: list[str] = field(default_factory=list)
    local_modes: list[str] = field(default_factory=list)
    dx_bands: list[str] = field(default_factory=list)
    dx_modes: list[str] = field(default_factory=list)
    dx_opportunities: list[str] = field(default_factory=list)
    recommended_modes: list[str] = field(default_factory=list)
    rf_dsp_tip: str = ""
    reason: str = ""
    source: str = "Gemma"
    error: Optional[str] = None


class LocalGemmaAssistant:
    def __init__(
        self,
        model: str = "gemma",
        base_url: str = "http://127.0.0.1:11434",
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.qrm_notch_khz: list[float] = []
        self.last_error: Optional[str] = None

    def list_models(self, timeout: float = 3.0) -> list[str]:
        request = urllib.request.Request(
            f"{self.base_url}/api/tags",
            headers={"Accept": "application/json"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise RuntimeError(
                f"Impossibile ottenere i modelli da Ollama: {error}"
            ) from error
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("Risposta /api/tags di Ollama non valida.") from error

        if not isinstance(data, dict) or not isinstance(data.get("models"), list):
            raise ValueError("Risposta /api/tags di Ollama non valida.")
        models = []
        for item in data["models"]:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                raise ValueError("Elenco modelli Ollama in formato non valido.")
            name = item["name"].strip()
            if not name:
                raise ValueError("Elenco modelli Ollama contiene un nome vuoto.")
            models.append(name)
        return models

    def is_known_qrm(self, freq_khz: float, tolerance_khz: float = 0.8) -> bool:
        return any(abs(freq_khz - q) <= tolerance_khz for q in self.qrm_notch_khz)

    def mark_qrm(self, freq_khz: float):
        if not self.is_known_qrm(freq_khz):
            self.qrm_notch_khz.append(round(freq_khz, 2))

    def clear_qrm_memory(self):
        self.qrm_notch_khz.clear()

    def _ask_ollama_json(
        self,
        prompt: str,
        timeout: float = 60.0,
        response_schema: Optional[dict] = None,
    ) -> dict:
        if response_schema is None:
            response_schema = {"type": "object"}
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Sei un assistente radioamatoriale per ricetrasmettitore "
                        "Icom IC-7400. Rispondi esclusivamente con un oggetto JSON "
                        "valido, senza markdown o testo extra. Scrivi in italiano "
                        "tutti i valori testuali del JSON."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            "format": response_schema,
            "options": {
                "temperature": 0.15,
                "num_predict": 320,
            },
            "stream": False,
        }
        request = urllib.request.Request(
            f"{self.base_url}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            envelope = json.loads(response.read().decode("utf-8"))
        if not isinstance(envelope, dict):
            raise ValueError("Risposta Ollama non valida.")
        message = envelope.get("message")
        if not isinstance(message, dict):
            raise ValueError("Ollama non ha restituito risultati.")
        content = message.get("content")
        if not isinstance(content, str):
            raise ValueError("Risposta Ollama senza contenuto testuale.")
        content = content.strip()
        if content.startswith("```"):
            content = content[3:]
            if content.endswith("```"):
                content = content[:-3]
            content = content.strip()
            if content.lower().startswith("json"):
                content = content[4:].strip()
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            raise ValueError("La risposta del modello non è un oggetto JSON.")
        return parsed

    def _ask_lmstudio_json(
        self,
        prompt: str,
        timeout: float = 60.0,
        response_schema: Optional[dict] = None,
    ) -> dict:
        """Compatibilità con chiamate esterne al vecchio nome."""
        return self._ask_ollama_json(prompt, timeout, response_schema)

    def _local_rule_fallback(self, samples: list[tuple[int, int]]) -> ScanDecision:
        if not samples:
            return ScanDecision(
                action="continue",
                signal_type="Scan",
                reason="In attesa campioni",
            )

        filtered = [
            (frequency, strength)
            for frequency, strength in samples
            if not self.is_known_qrm(round(frequency / 1000.0, 2))
        ]
        if not filtered:
            return ScanDecision(
                action="continue",
                signal_type="QRM memorizzato",
                reason="Tutti i picchi rilevati sono già memorizzati come QRM",
            )
        strengths = sorted(strength for _, strength in filtered)
        noise_floor = strengths[len(strengths) // 2]
        peak_hz, peak_strength = max(filtered, key=lambda item: item[1])
        peak_khz = round(peak_hz / 1000.0, 2)

        if peak_strength - noise_floor >= 20:
            return ScanDecision(
                action="hold",
                target_khz=peak_khz,
                signal_type="Picco S-Meter",
                reason=(
                    f"Segnale +{peak_strength - noise_floor} sopra il fondo "
                    f"a {peak_khz} kHz"
                ),
            )

        return ScanDecision(
            action="continue",
            signal_type="Banda libera",
            reason=f"Fondo ~{noise_floor}, nessun picco sopra soglia",
        )

    def analyze_propagation(self, summary: dict, radio_context: Optional[dict] = None) -> PropagationAdvice:
        self.last_error = None
        groups = summary.get("groups", [])
        counts = {}
        modes = {}
        local_bands = {}
        local_modes = {}
        dx_bands = {}
        dx_modes = {}
        paths = []
        for group in groups:
            band = group["band"]
            counts[band] = counts.get(band, 0) + group["count"]
            mode = group["mode"]
            modes[mode] = modes.get(mode, 0) + group["count"]
            local_count = group.get("local_tx_count", 0) + group.get("local_rx_count", 0)
            dx_count = group.get("dx_tx_count", 0) + group.get("dx_rx_count", 0)
            if local_count:
                local_bands[band] = local_bands.get(band, 0) + local_count
                local_modes[mode] = local_modes.get(mode, 0) + local_count
            if dx_count:
                dx_bands[band] = dx_bands.get(band, 0) + dx_count
                dx_modes[mode] = dx_modes.get(mode, 0) + dx_count
            for label, key in (("verso", "outgoing_max"), ("da", "incoming_max")):
                path = group.get(key)
                if path is not None and path["km"] >= DX_PATH_MIN_KM:
                    paths.append((path["km"], band, label, path))
        best_bands = [
            f"{band}: {count} report"
            for band, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        ][:5]
        recommended_modes = [
            f"{mode}: {count} report"
            for mode, count in sorted(modes.items(), key=lambda item: (-item[1], item[0]))
        ][:5]
        def format_ranges(range_counts, range_name):
            return [
                f"{name}: {count} percorsi {range_name}"
                for name, count in sorted(
                    range_counts.items(), key=lambda item: (-item[1], item[0])
                )
            ][:5]

        local_bands_list = format_ranges(local_bands, "locali")
        local_modes_list = format_ranges(local_modes, "locali")
        dx_bands_list = format_ranges(dx_bands, "DX")
        dx_modes_list = format_ranges(dx_modes, "DX")
        dx_opportunities = []
        for distance, band, label, path in sorted(paths, key=lambda item: item[0], reverse=True)[:5]:
            direction = path.get("direction") or "direzione non disponibile"
            area = path.get("area") or path.get("locator") or "area non disponibile"
            dx_opportunities.append(f"{band}: {distance} km {label} {area} ({direction})")
        observed_bands = ", ".join(sorted(counts))
        fallback = PropagationAdvice(
            best_bands=best_bands,
            local_bands=local_bands_list,
            local_modes=local_modes_list,
            dx_bands=dx_bands_list,
            dx_modes=dx_modes_list,
            dx_opportunities=dx_opportunities,
            recommended_modes=recommended_modes,
            rf_dsp_tip=(
                f"IC-7400, bande osservate {observed_bands}: con CW prova FIL stretto e "
                "PBT1/PBT2 solo per QRM adiacente; con FT8/WSPR evita di restringere "
                "troppo il passabanda audio. Scegli preamplificatore o attenuatore "
                "ascoltando rumore e segnali forti: SNR e conteggi PSK non misurano "
                "il rumore locale."
                if groups else
                "Nessun dato PSK utile: non modificare filtri, PBT o guadagno RF sulla "
                "base di questa analisi."
            ),
            reason=(
                "Classifica basata sui report disponibili nel quadrato, non una previsione "
                "né una misura della tua stazione."
                if groups else "Nessun report disponibile per i filtri selezionati."
            ),
            source="Analisi locale",
        )
        if not groups:
            return fallback
        prompt = (
            "Analizza in italiano le condizioni radio osservate nei report PSK Reporter. "
            "I dati riguardano stazioni nel quadrato geografico, non necessariamente la "
            "stazione dell'utente; il numero di report riflette anche attività e copertura "
            "dei ricevitori, non garantisce aperture o prestazioni future. Le distanze e "
            "direzioni sono approssimate dai centri dei locator. Non inventare aree, "
            "bande o misure mancanti e non dedurre condizioni SSB dai soli modi digitali. "
            "Le chiavi di ogni gruppo sono banda, modo, count, outgoing_count (TX), "
            "incoming_count (RX), local_tx_count, local_rx_count, dx_tx_count, "
            "dx_rx_count, snr_mean, snr_max, outgoing_max e incoming_max; "
            "i percorsi max possono contenere km, bearing in gradi, direction e area. "
            f"Classifica come locali i percorsi fino a {LOCAL_PATH_MAX_KM} km e DX "
            f"quelli da {DX_PATH_MIN_KM} km; escludi la fascia intermedia senza "
            "classificarla. I contatori local_*/dx_* sono percorsi con locator valido, "
            "non report unici. "
            "Basa ogni elemento delle liste sui gruppi effettivi: cita banda e modo, "
            "conteggi TX e RX e la differenza TX-RX; quando disponibili cita distanza "
            "in km, azimut numerico in gradi e direzione, distinguendo TX da RX. "
            "Per i modi riporta anche SNR medio/massimo se presente. Se un dato manca, "
            "dillo senza stimarlo. Considera le bande come più osservate, non come "
            "garanzia di propagazione. Separa consigli per collegamenti locali e DX: "
            "local_bands/local_modes devono usare solo i conteggi locali; "
            "dx_bands/dx_modes e dx_opportunities solo i conteggi o percorsi DX. "
            "Nei modi consiglia solo quelli osservati in ciascuna fascia e spiega "
            "quando non ci sono dati sufficienti. "
            "In rf_dsp_tip dai un consiglio operativo per Icom IC-7400 legato a banda e "
            "modi osservati: per CW valuta FIL stretto e PBT1/PBT2 in presenza di QRM "
            "adiacente; per FT8/WSPR non restringere inutilmente il passabanda audio; "
            "per SSB non trarre conclusioni dai soli report digitali. Suggerisci "
            "preamplificatore o attenuatore solo in base a rumore ascoltato o "
            "sovraccarico/segnali forti, non dal numero di report o dall'SNR PSK. "
            "Evita formule vaghe come 'verifica il corretto funzionamento'. "
            "Restituisci liste concise di bande complessivamente più osservate, bande e "
            "modi consigliati per locale e DX, opportunità DX, un consiglio RF/DSP "
            "concreto e una sintesi. "
            f"Riepilogo: {json.dumps(summary, ensure_ascii=False)}. "
            f"Contesto radio e DX Cluster: {json.dumps(radio_context or {}, ensure_ascii=False)}. "
            "Restituisci solo JSON: best_bands, local_bands, local_modes, dx_bands, "
            "dx_modes, dx_opportunities e recommended_modes sono liste di stringhe; "
            "rf_dsp_tip e reason sono stringhe."
        )
        schema = {
            "type": "object",
            "properties": {
                "best_bands": {"type": "array", "items": {"type": "string"}},
                "local_bands": {"type": "array", "items": {"type": "string"}},
                "local_modes": {"type": "array", "items": {"type": "string"}},
                "dx_bands": {"type": "array", "items": {"type": "string"}},
                "dx_modes": {"type": "array", "items": {"type": "string"}},
                "dx_opportunities": {"type": "array", "items": {"type": "string"}},
                "recommended_modes": {"type": "array", "items": {"type": "string"}},
                "rf_dsp_tip": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": [
                "best_bands", "local_bands", "local_modes", "dx_bands", "dx_modes",
                "dx_opportunities", "recommended_modes", "rf_dsp_tip", "reason",
            ],
            "additionalProperties": False,
        }
        try:
            result = self._ask_ollama_json(prompt, response_schema=schema)
            if not isinstance(result, dict):
                raise ValueError("Risposta AI non valida: atteso un oggetto JSON.")
            for key in (
                "best_bands", "local_bands", "local_modes", "dx_bands", "dx_modes",
                "dx_opportunities", "recommended_modes",
            ):
                if not isinstance(result.get(key), list) or not all(
                    isinstance(item, str) for item in result[key]
                ):
                    raise ValueError(f"Risposta AI non valida: {key}.")
            for key in ("rf_dsp_tip", "reason"):
                if not isinstance(result.get(key), str):
                    raise ValueError(f"Risposta AI non valida: {key}.")
        except (OSError, TimeoutError, urllib.error.URLError, json.JSONDecodeError,
                KeyError, TypeError, ValueError) as error:
            self.last_error = str(error) or error.__class__.__name__
            fallback.error = self.last_error
            return fallback
        return PropagationAdvice(
            best_bands=result["best_bands"][:8],
            local_bands=result["local_bands"][:8],
            local_modes=result["local_modes"][:8],
            dx_bands=result["dx_bands"][:8],
            dx_modes=result["dx_modes"][:8],
            dx_opportunities=result["dx_opportunities"][:8],
            recommended_modes=result["recommended_modes"][:8],
            rf_dsp_tip=result["rf_dsp_tip"],
            reason=result["reason"],
        )

    def analyze_sweep(
        self,
        center_hz: int,
        span_khz: float,
        step_khz: float,
        mode: str,
        samples: list[tuple[int, int]],
        use_gemma: bool = True,
        dx_spots: Optional[list[dict]] = None,
    ) -> ScanDecision:
        self.last_error = None
        fallback = self._local_rule_fallback(samples)
        cluster_info = self._cluster_info(
            center_hz, span_khz, step_khz, samples, dx_spots or []
        )
        fallback.cluster_info = cluster_info
        if not use_gemma or not samples:
            return fallback

        strengths = sorted(strength for _, strength in samples)
        noise_floor = strengths[len(strengths) // 2]
        peak_hz, peak_strength = max(samples, key=lambda item: item[1])
        peak_khz = round(peak_hz / 1000.0, 2)
        if peak_strength - noise_floor < 16 or self.is_known_qrm(peak_khz):
            return fallback

        compact = [
            {"khz": round(frequency / 1000.0, 2), "s": int(strength)}
            for frequency, strength in samples[-24:]
        ]
        low_khz = (center_hz - span_khz * 1000) / 1000
        high_khz = (center_hz + span_khz * 1000) / 1000
        compact_spots = [
            {
                "dx": str(spot.get("dx", "")),
                "khz": round(float(spot["freq"]), 2),
                "mode": str(spot.get("mode", "--")),
                "band": str(spot.get("band", "--")),
                "comment": str(spot.get("comment", ""))[:60],
            }
            for spot in (dx_spots or [])
            if self._spot_in_span(spot, low_khz, high_khz)
        ][:8]
        prompt = (
            f"Parametri IC-7400: modo={mode}, centro={center_hz / 1000:.2f} kHz, "
            f"span=±{span_khz} kHz, step={step_khz} kHz, "
            f"noise_floor={noise_floor}. Campioni S-Meter (0..255, S9=120): "
            f"{compact}. Restituisci SOLO JSON con chiavi: "
            '"action" ("hold", "zoom", "skip" o "continue"), '
            '"target_khz" (float o null), '
            '"suggested_step_khz" (float o null), '
            '"signal_type" (max 28 caratteri, es. "SSB QSO", "CW", "Digitale"), '
            '"dsp_tip" (max 70 caratteri, consiglio su FIL1/FIL2/PBT o ""), '
            '"reason" (max 80 caratteri). Scrivi tutti i valori testuali in italiano. '
            f"Spot DX del cluster nello span: {compact_spots}. "
            "Usali come confronto di frequenza, non come prova che il segnale "
            "sia quel nominativo."
        )

        try:
            parsed = self._ask_ollama_json(
                prompt,
                response_schema={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["hold", "zoom", "skip", "continue"],
                        },
                        "target_khz": {"type": ["number", "null"]},
                        "suggested_step_khz": {"type": ["number", "null"]},
                        "signal_type": {"type": "string"},
                        "dsp_tip": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": [
                        "action",
                        "target_khz",
                        "suggested_step_khz",
                        "signal_type",
                        "dsp_tip",
                        "reason",
                    ],
                    "additionalProperties": False,
                },
            )
        except (
            OSError,
            TimeoutError,
            urllib.error.URLError,
            json.JSONDecodeError,
            KeyError,
            TypeError,
            ValueError,
        ) as error:
            self.last_error = str(error) or error.__class__.__name__
            return fallback

        action = parsed.get("action", fallback.action)
        if action not in ("continue", "hold", "zoom", "skip"):
            action = fallback.action

        target_khz = self._optional_finite_float(parsed.get("target_khz"))
        low_khz = (center_hz - span_khz * 1000) / 1000
        high_khz = (center_hz + span_khz * 1000) / 1000
        if target_khz is not None and not low_khz <= target_khz <= high_khz:
            target_khz = None
        if target_khz is None:
            target_khz = peak_khz

        suggested_step = self._optional_finite_float(
            parsed.get("suggested_step_khz")
        )
        if suggested_step is not None and suggested_step <= 0:
            suggested_step = None
        if action == "skip":
            self.mark_qrm(target_khz)

        return ScanDecision(
            action=action,
            target_khz=target_khz,
            suggested_step_khz=suggested_step,
            signal_type=str(parsed.get("signal_type") or "Ollama")[:28],
            dsp_tip=str(parsed.get("dsp_tip") or "")[:70],
            reason=str(parsed.get("reason") or fallback.reason)[:85],
            cluster_info=cluster_info,
        )

    def analyze_audio_features(
        self,
        frequency_hz: int,
        mode: str,
        audio_metrics: dict,
        audio_summary: str,
        dx_spots: Optional[list[dict]] = None,
        current_filter: str = "FIL1",
        current_pbt_pair: Optional[tuple[int, int]] = None,
    ) -> ScanDecision:
        self.last_error = None
        frequency_khz = frequency_hz / 1000.0
        cluster_info = self._cluster_near_frequency(
            frequency_khz, dx_spots or []
        )
        fallback = ScanDecision(
            action="continue",
            target_khz=frequency_khz,
            signal_type="Audio DSP",
            reason="Caratteristiche audio misurate localmente",
            cluster_info=cluster_info,
            audio_summary=audio_summary,
        )
        if audio_metrics.get("silent"):
            return ScanDecision(
                action="continue",
                target_khz=frequency_khz,
                signal_type="Audio assente",
                reason="Controlla volume e uscita audio della radio",
                cluster_info=cluster_info,
                audio_summary=audio_summary,
            )

        filter_mode = mode.replace("-R", "").replace("-D", "")
        if filter_mode in ("USB", "LSB"):
            filter_mode = "SSB"
        filter_widths = FILTER_WIDTHS_HZ.get(filter_mode, {})
        filter_options = ", ".join(
            f"{name}: {width} Hz" for name, width in filter_widths.items()
        ) or "larghezze filtro non disponibili per questo modo"
        occupied_bandwidth = audio_metrics.get("occupied_bandwidth_90_hz")
        occupied_bandwidth_text = (
            f"{float(occupied_bandwidth):.0f} Hz"
            if isinstance(occupied_bandwidth, (int, float))
            and math.isfinite(float(occupied_bandwidth))
            else "non disponibile"
        )
        estimated_snr = audio_metrics.get("estimated_snr_db")
        estimated_snr_text = (
            f"{float(estimated_snr):.1f} dB"
            if isinstance(estimated_snr, (int, float))
            and math.isfinite(float(estimated_snr))
            else "non disponibile"
        )
        if current_pbt_pair is None:
            pbt_text = "PBT1/PBT2 attuali: non disponibili"
        else:
            current_pbt1 = max(-125, min(125, current_pbt_pair[0] - 128))
            current_pbt2 = max(-125, min(125, current_pbt_pair[1] - 128))
            pbt_text = (
                f"PBT1/PBT2 attuali: {current_pbt1:+d}/{current_pbt2:+d} "
                "(scala finestra -125..+125, centro 0)"
            )
        prompt = (
            f"Frequenza radio {frequency_khz:.2f} kHz, modo {mode}. "
            f"Filtro IC-7400 attualmente selezionato: {current_filter}. "
            f"{pbt_text}. "
            f"Filtri disponibili in questo modo: {filter_options}. "
            f"Statistiche DSP dell'uscita audio: {audio_metrics}. "
            f"Banda occupata al 90%: {occupied_bandwidth_text}; "
            f"SNR spettrale stimato: {estimated_snr_text}. "
            "La banda è l'intervallo che contiene il 90% della potenza "
            "misurata tra 80 e 8000 Hz; lo SNR è una stima euristica dal "
            "fondo mediano nella banda 300-3400 Hz, non una misura calibrata. "
            f"Riepilogo: {audio_summary}. "
            f"Spot DX vicini (solo contesto, non prova del nominativo): "
            f"{cluster_info}. Hai solo statistiche, non il segnale audio: "
            "non trascrivere, non inventare nominativi e non identificare con "
            "certezza un modo. Fornisci una breve interpretazione prudente "
            "delle caratteristiche acustiche e un consiglio d'ascolto in italiano. "
            "Limita signal_type a 28 caratteri, dsp_tip a 70 e reason a 85. "
            "Suggerisci il miglior filtro tra FIL1, FIL2 e FIL3 e fornisci "
            "i valori consigliati PBT1 e PBT2 nella scala della finestra "
            "-125..+125, dove 0 è il centro e i valori sono posizioni finali, "
            "non incrementi. Le statistiche audio aggregate non indicano da sole "
            "quale lato della banda RF sia disturbato: se i dati non giustificano "
            "un intervento PBT specifico, restituisci null per entrambi i valori "
            "e non inventare offset predefiniti come +8/+8. "
            "Se i dati indicano chiaramente un disturbo su un lato, sposta "
            "leggermente solo il controllo corrispondente; per segnale forte "
            "usa solo piccoli spostamenti vicino allo 0, tipicamente -16..+16. "
            "Non proporre due offset non-zero identici come valore generico: "
            "non sono una riduzione motivata della banda passante. "
            "Non dedurre valori per metriche non disponibili; "
            "non cambiare i controlli della radio e specifica quando i dati "
            "non bastano. "
            "Scrivi in italiano tutti i valori testuali del JSON. "
            'Restituisci SOLO JSON con chiavi: "signal_type", "dsp_tip", '
            '"recommended_filter", "recommended_pbt1", '
            '"recommended_pbt2", "reason".'
        )
        try:
            parsed = self._ask_ollama_json(
                prompt,
                timeout=60.0,
                response_schema={
                    "type": "object",
                    "properties": {
                        "signal_type": {"type": "string", "maxLength": 28},
                        "dsp_tip": {"type": "string", "maxLength": 70},
                        "recommended_filter": {
                            "type": ["string", "null"],
                            "enum": ["FIL1", "FIL2", "FIL3", None],
                        },
                        "recommended_pbt1": {
                            "type": ["integer", "null"],
                            "minimum": -125,
                            "maximum": 125,
                        },
                        "recommended_pbt2": {
                            "type": ["integer", "null"],
                            "minimum": -125,
                            "maximum": 125,
                        },
                        "reason": {"type": "string", "maxLength": 85},
                    },
                    "required": [
                        "signal_type",
                        "dsp_tip",
                        "recommended_filter",
                        "recommended_pbt1",
                        "recommended_pbt2",
                        "reason",
                    ],
                    "additionalProperties": False,
                },
            )
        except (
            OSError,
            TimeoutError,
            urllib.error.URLError,
            json.JSONDecodeError,
            KeyError,
            TypeError,
            ValueError,
        ) as error:
            self.last_error = str(error) or error.__class__.__name__
            return fallback

        recommended_pbt1 = self._validated_pbt(parsed.get("recommended_pbt1"))
        recommended_pbt2 = self._validated_pbt(parsed.get("recommended_pbt2"))
        strong_signal = (
            isinstance(audio_metrics.get("peak_dbfs"), (int, float))
            and float(audio_metrics["peak_dbfs"]) >= -12.0
        ) or (
            isinstance(audio_metrics.get("rms_dbfs"), (int, float))
            and float(audio_metrics["rms_dbfs"]) >= -25.0
        )
        if strong_signal:
            recommended_pbt1, recommended_pbt2 = self._constrain_strong_pbt(
                recommended_pbt1, recommended_pbt2
            )
        # Aggregate audio metrics cannot justify a symmetric RF passband shift.
        if (
            recommended_pbt1 == recommended_pbt2
            and recommended_pbt1 not in (None, 0)
        ):
            recommended_pbt1 = recommended_pbt2 = None

        return ScanDecision(
            action="continue",
            target_khz=frequency_khz,
            signal_type=str(parsed.get("signal_type") or "Audio DSP")[:28],
            dsp_tip=str(parsed.get("dsp_tip") or "")[:70],
            recommended_filter=(
                parsed.get("recommended_filter")
                if parsed.get("recommended_filter") in ("FIL1", "FIL2", "FIL3")
                else None
            ),
            recommended_pbt1=recommended_pbt1,
            recommended_pbt2=recommended_pbt2,
            reason=str(parsed.get("reason") or fallback.reason)[:85],
            cluster_info=cluster_info,
            audio_summary=audio_summary,
        )

    @staticmethod
    def _cluster_near_frequency(
        frequency_khz: float,
        dx_spots: list[dict],
        tolerance_khz: float = 2.0,
    ) -> list[str]:
        candidates = []
        for spot in dx_spots:
            try:
                spot_frequency = float(spot["freq"])
            except (KeyError, TypeError, ValueError):
                continue
            difference = abs(spot_frequency - frequency_khz)
            if difference > tolerance_khz:
                continue
            candidates.append(
                (
                    difference,
                    f"{spot.get('dx', 'DX sconosciuto')} "
                    f"{spot_frequency:.1f} kHz "
                    f"({spot.get('mode', '--')}, {spot.get('band', '--')}), "
                    f"scarto {difference:.1f} kHz; "
                    f"{str(spot.get('comment', ''))[:45]}",
                )
            )
        candidates.sort(key=lambda candidate: candidate[0])
        return [description for _, description in candidates[:5]]

    @classmethod
    def _cluster_info(
        cls,
        center_hz: int,
        span_khz: float,
        step_khz: float,
        samples: list[tuple[int, int]],
        dx_spots: list[dict],
    ) -> list[str]:
        if not samples or not dx_spots:
            return []

        strengths = sorted(strength for _, strength in samples)
        noise_floor = strengths[len(strengths) // 2]
        peak_candidates = []
        peak_separation_hz = max(500.0, step_khz * 500.0)
        for frequency_hz, strength in sorted(
            samples, key=lambda sample: sample[1], reverse=True
        ):
            if strength < noise_floor + 8:
                break
            if any(
                abs(frequency_hz - candidate[0]) < peak_separation_hz
                for candidate in peak_candidates
            ):
                continue
            peak_candidates.append((frequency_hz, strength))
            if len(peak_candidates) == 5:
                break

        low_khz = (center_hz - span_khz * 1000) / 1000
        high_khz = (center_hz + span_khz * 1000) / 1000
        tolerance_khz = max(1.0, step_khz * 1.5)
        spots_in_span = []
        for spot in dx_spots:
            if not cls._spot_in_span(spot, low_khz, high_khz):
                continue
            frequency_khz = float(spot["freq"])
            nearby_peak = min(
                peak_candidates,
                key=lambda peak: abs(peak[0] / 1000.0 - frequency_khz),
                default=None,
            )
            if nearby_peak and abs(
                nearby_peak[0] / 1000.0 - frequency_khz
            ) <= tolerance_khz:
                peak_khz = nearby_peak[0] / 1000.0
                margin = nearby_peak[1] - noise_floor
                observation = (
                    f"picco vicino {peak_khz:.1f} kHz "
                    f"(+{margin} S-meter, scarto "
                    f"{abs(peak_khz - frequency_khz):.1f} kHz)"
                )
            else:
                observation = "nessun picco S-meter vicino"
            call = str(spot.get("dx", "DX sconosciuto"))
            mode = str(spot.get("mode", "--"))
            band = str(spot.get("band", "--"))
            comment = str(spot.get("comment", "")).strip()
            suffix = f"; {comment[:45]}" if comment else ""
            spots_in_span.append(
                (
                    abs(
                        (nearby_peak[0] / 1000.0 - frequency_khz)
                        if nearby_peak
                        else tolerance_khz + 1
                    ),
                    f"{call} {frequency_khz:.1f} kHz ({mode}, {band}): "
                    f"{observation}{suffix}",
                )
            )
        spots_in_span.sort(key=lambda item: item[0])
        return [description for _, description in spots_in_span[:8]]

    @staticmethod
    def _spot_in_span(spot: dict, low_khz: float, high_khz: float) -> bool:
        try:
            frequency_khz = float(spot["freq"])
        except (KeyError, TypeError, ValueError):
            return False
        return low_khz <= frequency_khz <= high_khz

    def suggest_memory_label(self, freq_hz: int, mode: str) -> str:
        khz = freq_hz / 1000.0
        prompt = (
            f'Restituisci SOLO JSON {{"label": "..."}} con un\'etichetta '
            f"radioamatoriale di max 14 caratteri per {khz:.1f} kHz in modo "
            f"{mode} (es. '20m FT8', '40m SSB DX')."
        )
        self.last_error = None
        try:
            parsed = self._ask_ollama_json(
                prompt,
                timeout=60.0,
                response_schema={
                    "type": "object",
                    "properties": {"label": {"type": "string"}},
                    "required": ["label"],
                    "additionalProperties": False,
                },
            )
        except (
            OSError,
            TimeoutError,
            urllib.error.URLError,
            json.JSONDecodeError,
            KeyError,
            TypeError,
            ValueError,
        ) as error:
            self.last_error = str(error) or error.__class__.__name__
            return f"{khz:.1f}k"

        label = str(parsed.get("label") or "").strip()
        return label[:16] if label else f"{khz:.1f}k"

    @staticmethod
    def _optional_finite_float(value) -> Optional[float]:
        if value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    @staticmethod
    def _validated_pbt(value) -> Optional[int]:
        if isinstance(value, bool):
            return None
        try:
            pbt = int(value)
        except (TypeError, ValueError):
            return None
        return pbt if -125 <= pbt <= 125 else None

    @staticmethod
    def _constrain_strong_pbt(
        pbt1: Optional[int],
        pbt2: Optional[int],
    ) -> tuple[Optional[int], Optional[int]]:
        def constrain(value: Optional[int]) -> Optional[int]:
            if value is None:
                return None
            return max(-16, min(16, value))
        return constrain(pbt1), constrain(pbt2)
