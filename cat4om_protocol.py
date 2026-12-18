import base64
import copy
import hashlib
import json
import threading
import uuid
from datetime import datetime, timezone

import websocket


PROTOCOL_VERSION = "1.0.0"
APP_NAME = "IC7400 CAT Station Control"
APP_VERSION = "1.0.0"
REQUEST_TIMEOUT = 10


class CAT4OMError(RuntimeError):
    pass


class CAT4OMController:
    supports_band_stack = False
    supports_filter_control = False

    def __init__(self, host, port, radio_id="", password=""):
        self.host = host.strip()
        self.port = int(port)
        self.password = password
        self._closed = threading.Event()
        self._pending_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._ownership_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._pending = {}
        self._states = {}
        self._signals = {}
        self._active_vfo = None
        self._master_id = None

        if not self.host or not 1 <= self.port <= 65535:
            raise ValueError("Host o porta CAT4OM non validi.")

        self._ws = websocket.create_connection(
            f"ws://{self.host}:{self.port}/", timeout=5, enable_multithread=True
        )
        try:
            self._ws.send(json.dumps(self._hello_message()))
            welcome = self._receive_json()
            if welcome.get("type") == "error":
                code = welcome.get("code", "UNKNOWN")
                message = welcome.get("message", "Handshake CAT4OM rifiutato.")
                if code == "AUTH_REQUIRED" and not self.password:
                    message = "Il gruppo CAT4OM richiede una password."
                raise CAT4OMError(f"{code}: {message}")
            if (
                welcome.get("type") != "welcome"
                or welcome.get("endpoint") != "control"
            ):
                raise CAT4OMError("Il server non ha risposto sulla porta Control del gruppo.")
            if str(welcome.get("protocolVersion", "")).split(".")[0] != "1":
                raise CAT4OMError("Versione del protocollo CAT4OM non supportata.")

            self.client_id = welcome["clientId"]
            radios = welcome.get("radios", [])
            self.radio_id = self._choose_radio(radios, radio_id)
            self._role = welcome.get("role", "slave")
            self._master_id = welcome.get("masterId")
            self._set_radio_states(radios, replace=True)
            self._ws.settimeout(None)
        except Exception:
            self._ws.close()
            raise

        self._receiver = threading.Thread(target=self._receive_loop, daemon=True)
        self._receiver.start()

    def _hello_message(self):
        message = {
            "type": "hello",
            "protocolVersion": PROTOCOL_VERSION,
            "appName": APP_NAME,
            "appVersion": APP_VERSION,
            "clientInstanceId": str(uuid.uuid4()),
            "receiveSignal": True,
        }
        if self.password:
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M")
            digest = hashlib.sha256(
                f"{self.password}\n{timestamp}".encode("utf-8")
            ).digest()
            message["auth"] = {
                "scheme": "cat4om-sha256-minute-v1",
                "timestampUtc": timestamp,
                "proof": base64.b64encode(digest).decode("ascii"),
            }
        return message

    def _receive_json(self):
        message = self._ws.recv()
        if isinstance(message, bytes):
            message = message.decode("utf-8")
        try:
            return json.loads(message)
        except (TypeError, ValueError) as exc:
            raise CAT4OMError("Risposta JSON CAT4OM non valida.") from exc

    @staticmethod
    def _choose_radio(radios, requested_id):
        if not radios:
            raise CAT4OMError("Il gruppo CAT4OM non contiene radio controllabili.")
        if requested_id:
            for radio in radios:
                if radio.get("radioId") == requested_id:
                    return requested_id
            raise CAT4OMError(f"Radio CAT4OM '{requested_id}' non trovata nel gruppo.")
        connected = [
            radio for radio in radios
            if radio.get("connectionStatus") == "connected"
        ]
        selected = connected[0] if connected else radios[0]
        radio_id = selected.get("radioId")
        if not radio_id:
            raise CAT4OMError("Il server CAT4OM non ha fornito un radioId valido.")
        return radio_id

    def _set_radio_states(self, radios, replace=False):
        with self._state_lock:
            if replace:
                self._states = {}
            for radio in radios:
                radio_id = radio.get("radioId")
                if radio_id:
                    if replace or radio_id not in self._states:
                        self._states[radio_id] = radio
                    else:
                        self._merge_state(self._states[radio_id], radio)

    @classmethod
    def _merge_state(cls, current, update):
        for key, value in update.items():
            if isinstance(value, dict) and isinstance(current.get(key), dict):
                cls._merge_state(current[key], value)
            else:
                current[key] = value

    def _receive_loop(self):
        try:
            while not self._closed.is_set():
                message = self._receive_json()
                message_type = message.get("type")
                if message_type == "response":
                    self._resolve_response(message)
                elif message_type == "stateUpdate":
                    self._handle_state_update(message)
                elif message_type == "signalUpdate":
                    self._handle_signal_update(message)
                elif message_type == "event":
                    self._handle_event(message)
        except Exception as exc:
            if not self._closed.is_set():
                self._fail_pending(CAT4OMError(f"Connessione CAT4OM interrotta: {exc}"))
        finally:
            self._closed.set()
            self._fail_pending(CAT4OMError("Connessione CAT4OM chiusa."))

    def _resolve_response(self, response):
        with self._pending_lock:
            pending = self._pending.get(response.get("id"))
            if pending and not pending["event"].is_set():
                pending["response"] = response
                pending["event"].set()

    def _handle_state_update(self, message):
        radios = message.get("radios", [])
        if isinstance(radios, list):
            self._set_radio_states(radios, replace=message.get("full") is True)
        with self._state_lock:
            self._master_id = message.get("masterId", self._master_id)
            self._role = "master" if self._master_id == self.client_id else "slave"
            state = self._states.get(self.radio_id, {})
            if state.get("activeVfo"):
                self._active_vfo = state["activeVfo"]

    def _handle_signal_update(self, message):
        details = message.get("details", {})
        radios = details.get("radios", {}) if isinstance(details, dict) else {}
        if isinstance(radios, dict):
            with self._state_lock:
                self._signals.update(radios)

    def _handle_event(self, message):
        if message.get("event") == "ownershipChanged":
            details = message.get("details", {})
            master_id = details.get("masterId") if isinstance(details, dict) else None
            with self._state_lock:
                self._master_id = master_id
                self._role = "master" if master_id == self.client_id else "slave"

    def _fail_pending(self, error):
        with self._pending_lock:
            pending_requests = list(self._pending.values())
        for pending in pending_requests:
            if not pending["event"].is_set():
                pending["error"] = error
                pending["event"].set()

    def _request(self, action, params=None, include_radio=True):
        if self._closed.is_set():
            raise CAT4OMError("Connessione CAT4OM non attiva.")
        request_id = str(uuid.uuid4())
        request = {
            "type": "request",
            "id": request_id,
            "clientId": self.client_id,
            "action": action,
            "params": params or {},
        }
        if include_radio:
            request["radioId"] = self.radio_id
        pending = {"event": threading.Event()}
        with self._pending_lock:
            self._pending[request_id] = pending
        try:
            with self._send_lock:
                self._ws.send(json.dumps(request))
            if not pending["event"].wait(REQUEST_TIMEOUT):
                raise CAT4OMError(f"Timeout CAT4OM durante l'azione {action}.")
            if "error" in pending:
                raise pending["error"]
            response = pending.get("response", {})
            if response.get("success") is not True:
                error = response.get("error", {})
                code = error.get("code", "UNKNOWN")
                message = error.get("message", "Richiesta CAT4OM rifiutata.")
                raise CAT4OMError(f"{code}: {message}")
            return response.get("result")
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)

    def _ensure_master(self):
        with self._ownership_lock:
            with self._state_lock:
                if self._role == "master" or self._master_id == self.client_id:
                    return
            result = self._request("getOwnership", include_radio=False)
            if isinstance(result, dict) and result.get("role") != "master":
                raise CAT4OMError(
                    "CAT4OM non ha assegnato il controllo a questa applicazione."
                )
            with self._state_lock:
                self._role = "master"
                self._master_id = self.client_id

    def _radio_state(self):
        with self._state_lock:
            return copy.deepcopy(self._states.get(self.radio_id, {}))

    def _vfos(self):
        return self._radio_state().get("vfos", {})

    def _current_vfo(self):
        state = self._radio_state()
        active = self._active_vfo or state.get("activeVfo")
        vfos = state.get("vfos", {})
        if active in vfos:
            return active
        available = state.get("availableVfos", list(vfos))
        return available[0] if available else None

    def _resolve_vfo(self, logical_vfo):
        state = self._radio_state()
        available = state.get("availableVfos") or list(state.get("vfos", {}))
        if logical_vfo in available:
            return logical_vfo
        index = 0 if logical_vfo == "A" else 1
        return available[index] if len(available) > index else None

    def _supports(self, command):
        available = self._radio_state().get("availableCommands", [])
        return any(str(item).casefold() == command.casefold() for item in available)

    def get_active_vfo(self):
        state = self._radio_state()
        active = self._current_vfo()
        available = state.get("availableVfos") or list(state.get("vfos", {}))
        return "B" if len(available) > 1 and active == available[1] else "A"

    def get_frequency(self):
        vfo = self._current_vfo()
        value = self._vfos().get(vfo, {}).get("frequency")
        return int(value) if isinstance(value, (int, float)) else None

    def set_frequency(self, freq_hz):
        self._ensure_master()
        self._request("setFrequency", {"frequency": int(freq_hz)})
        return True

    def get_mode_and_filter(self):
        vfo = self._current_vfo()
        mode = self._vfos().get(vfo, {}).get("mode")
        if not mode:
            return None, None
        mode = str(mode).upper()
        mode = {
            "DATA-LSB": "LSB-D",
            "DATA-USB": "USB-D",
        }.get(mode, mode)
        return mode, None

    def set_mode_and_filter(self, mode_name, filt_name):
        mode = {
            "LSB-D": "DATA-LSB",
            "USB-D": "DATA-USB",
        }.get(str(mode_name).upper(), str(mode_name).upper())
        self._ensure_master()
        self._request("setMode", {"mode": mode})
        return True

    def get_twin_pbt_pair(self):
        return None

    def get_preamp_and_att(self):
        return None, None

    def get_smeter(self):
        state = self._radio_state()
        with self._state_lock:
            signal = dict(self._signals.get(self.radio_id, {}))
        metering = state.get("metering", {})
        if isinstance(metering, dict):
            signal = {**metering, **signal}
        dbm = signal.get("signalDbm")
        if isinstance(dbm, (int, float)):
            return max(0, min(255, round((dbm + 121) * 120 / 48)))
        meter = signal.get("sMeterMeter")
        if isinstance(meter, (int, float)):
            return max(0, min(255, round(meter * 255)))
        value = signal.get("sMeter")
        return max(0, min(255, round(value))) if isinstance(value, (int, float)) else None

    def select_vfo(self, vfo_name):
        vfo = self._resolve_vfo(vfo_name)
        if not vfo or not self._supports("SetVfo"):
            return False
        self._ensure_master()
        self._request("setVfo", {"vfo": vfo})
        self._active_vfo = vfo
        return True

    def recall_band_stack(self, band_code):
        raise CAT4OMError("CAT4OM non espone il richiamo del band stack.")

    def start_tuner(self):
        if not self._supports("Tune"):
            return False
        self._ensure_master()
        self._request("tune")
        return True

    def close(self):
        self._closed.set()
        try:
            self._ws.close()
        finally:
            self._fail_pending(CAT4OMError("Connessione CAT4OM chiusa."))
            receiver = getattr(self, "_receiver", None)
            if receiver is not None and receiver is not threading.current_thread():
                receiver.join(timeout=1.0)
