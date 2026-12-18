import json
import os
import serial
import tempfile
import threading

# --- CONFIGURAZIONE INIZIALE ---
DEFAULT_PORT = 'COM3'             # Su Linux/Mac es: '/dev/ttyUSB0'
DEFAULT_BAUD = 19200              # Velocità CI-V (bps)
DEFAULT_RIG_ADDR = 0x66           # Indirizzo CI-V IC-7400 (66h)
PC_ADDR = 0xE0                    # Indirizzo del PC
MEMORIES_FILE = 'ic7400_memories.json'
CONFIG_FILE = 'ic7400_config.json'
SMETER_RETAIN_DEFAULT = 2.5       # Valore iniziale retain S-Meter (secondi)

MODES = {
    0x00: "LSB",
    0x01: "USB",
    0x02: "AM",
    0x03: "CW",
    0x04: "RTTY",
    0x05: "FM",
    0x07: "CW-R",
    0x08: "RTTY-R",
}
MODES_REV = {v: k for k, v in MODES.items()}
DIGITAL_MODE_BASES = {"LSB-D": "LSB", "USB-D": "USB"}

FILTERS = {
    0x01: "FIL1",
    0x02: "FIL2",
    0x03: "FIL3"
}
FILTERS_REV = {v: k for k, v in FILTERS.items()}

FILTER_WIDTHS_HZ = {
    "SSB":  {"FIL1": 3000, "FIL2": 2400, "FIL3": 2000},
    "CW":   {"FIL1": 500,  "FIL2": 250,  "FIL3": 1200},
    "RTTY": {"FIL1": 250,  "FIL2": 500,  "FIL3": 2400},
    "AM":   {"FIL1": 6000, "FIL2": 3000, "FIL3": 9000},
    "FM":   {"FIL1": 15000,"FIL2": 7000, "FIL3": 15000},
}

DEFAULT_MEMORIES = [
    {"name": "20m FT8",   "freq_hz": 14074000, "mode": "USB", "filter": "FIL1"},
    {"name": "40m SSB",   "freq_hz": 7150000,  "mode": "LSB", "filter": "FIL2"},
    {"name": "20m CW DX", "freq_hz": 14025000, "mode": "CW",  "filter": "FIL2"},
    {"name": "80m Local", "freq_hz": 3650000,  "mode": "LSB", "filter": "FIL1"},
]


def parse_civ_address(raw_str):
    s = (raw_str or "").strip().lower()
    if s.startswith("0x"):
        s = s[2:]
    elif s.endswith("h"):
        s = s[:-1]
    if not s:
        raise ValueError("Indirizzo CI-V vuoto")
    val = int(s, 16)
    if not (0x01 <= val <= 0xFF):
        raise ValueError("Indirizzo CI-V fuori intervallo (01h..FFh)")
    return val


def format_civ_address(addr_int):
    return f"{addr_int:02X}h"


def format_hz_lcd(freq_hz):
    if freq_hz is None:
        return "--.---.---"
    return f"{int(freq_hz):,}".replace(",", ".")


def load_config(filepath):
    default_cfg = {
        "port": DEFAULT_PORT,
        "baud": DEFAULT_BAUD,
        "civ_addr": format_civ_address(DEFAULT_RIG_ADDR),
        "connection_mode": "direct",
        "cat4om_host": "127.0.0.1",
        "cat4om_port": 17301,
        "cat4om_radio_id": "",
        "cat4om_password": "",
        "dx_servers": [],
        "dx_host": "dxc.nc7j.com",
        "dx_port": 7373,
        "dx_call": "",
        "dx_password": "",
        "gemma_enabled": False,
        "gemma_model": "gemma",
        "gemma_base_url": "http://127.0.0.1:11434",
        "audio_input_device": "2- USB Audio CODEC",
        "station_callsign": "",
        "station_locator": "",
    }
    if not os.path.exists(filepath):
        return default_cfg
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                merged = dict(default_cfg)
                merged.update(data)
                if merged.get("gemma_model") == "gemma-3-4b-it":
                    merged["gemma_model"] = "gemma"
                if merged.get("gemma_base_url") == "http://127.0.0.1:1235/v1":
                    merged["gemma_base_url"] = "http://127.0.0.1:11434"
                return merged
    except Exception:
        pass
    return default_cfg


def write_json_atomic(filepath, data):
    directory = os.path.dirname(os.path.abspath(filepath))
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=directory, delete=False
        ) as file:
            temporary_path = file.name
            json.dump(data, file, ensure_ascii=False, indent=2)
        os.replace(temporary_path, filepath)
    finally:
        if temporary_path is not None and os.path.exists(temporary_path):
            os.unlink(temporary_path)


def save_config(filepath, cfg):
    existing = {}
    if os.path.exists(filepath):
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("Il file di configurazione non contiene un oggetto valido.")
        existing = data
    existing.update(cfg)
    write_json_atomic(filepath, existing)


def bcd2_to_int(bcd2_bytes):
    if len(bcd2_bytes) < 2:
        return 0
    s = (
        f"{(bcd2_bytes[0] >> 4) & 0x0F}{bcd2_bytes[0] & 0x0F}"
        f"{(bcd2_bytes[1] >> 4) & 0x0F}{bcd2_bytes[1] & 0x0F}"
    )
    return int(s)


def format_s_level(raw_val):
    if raw_val > 120:
        return f"S9+{int((raw_val - 120) / 2.25)}dB"
    return f"S{min(9, int(raw_val / 13.3))}"


def load_memories(filepath):
    if not os.path.exists(filepath):
        save_memories(filepath, DEFAULT_MEMORIES)
        return list(DEFAULT_MEMORIES)
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return data
    except Exception:
        pass
    return list(DEFAULT_MEMORIES)


def save_memories(filepath, memories):
    write_json_atomic(filepath, memories)


class IC7400Controller:
    def __init__(self, port, baud, rig_addr):
        self.rig_addr = rig_addr
        self.lock = threading.Lock()
        self._closed = False
        self.ser = serial.Serial(
            port=None,
            baudrate=baud,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=0.18,
        )
        self.ser.rts = True
        self.ser.dtr = True
        self.ser.port = port
        self.ser.open()

    def send_command(self, cmd, subcmd=None, data=b''):
        with self.lock:
            if self._closed:
                raise RuntimeError("CAT controller is closed")
            packet = bytearray([0xFE, 0xFE, self.rig_addr, PC_ADDR, cmd])
            if subcmd is not None:
                packet.append(subcmd)
            packet.extend(data)
            packet.append(0xFD)
            self.ser.reset_input_buffer()
            self.ser.write(packet)
            response = self.ser.read_until(b'\xFD')
            if response == bytes(packet):
                response = self.ser.read_until(b'\xFD')
            return response

    def bcd_to_freq(self, bcd_bytes):
        freq_str = ""
        for b in reversed(bcd_bytes):
            high = (b >> 4) & 0x0F
            low = b & 0x0F
            freq_str += f"{high}{low}"
        return int(freq_str)

    def freq_to_bcd(self, freq_hz):
        freq_str = f"{int(freq_hz):010d}"
        bcd = bytearray()
        for i in range(8, -1, -2):
            high = int(freq_str[i])
            low = int(freq_str[i + 1])
            bcd.append((high << 4) | low)
        return bcd

    def get_frequency(self):
        resp = self.send_command(0x03)
        if len(resp) >= 11 and resp[4] == 0x03:
            return self.bcd_to_freq(resp[5:10])
        return None

    def set_frequency(self, freq_hz):
        bcd = self.freq_to_bcd(freq_hz)
        resp = self.send_command(0x05, data=bcd)
        return len(resp) >= 6 and resp[4] == 0xFB

    def recall_band_stack(self, band_code):
        if not isinstance(band_code, int) or band_code not in range(1, 13):
            raise ValueError("Codice BSR non valido")

        band_byte = ((band_code // 10) << 4) | (band_code % 10)
        response = self.send_command(
            0x1A, subcmd=0x01, data=bytes((band_byte, 0x01))
        )
        if (
            len(response) < 17
            or response[4:6] != b'\x1a\x01'
            or response[6:8] != bytes((band_byte, 0x01))
            or response[-1] != 0xFD
        ):
            return False

        frequency_data = response[8:13]
        if any((byte >> 4) > 9 or (byte & 0x0F) > 9 for byte in frequency_data):
            return False

        mode_code = response[13]
        filter_code = response[14]
        if mode_code not in MODES or filter_code not in FILTERS:
            return False

        frequency_hz = self.bcd_to_freq(frequency_data)
        if frequency_hz <= 0 or not self.set_frequency(frequency_hz):
            return False

        return self.set_mode_and_filter(MODES[mode_code], FILTERS[filter_code])

    def select_vfo(self, vfo_name):
        sub = 0x00 if vfo_name == "A" else 0x01
        resp = self.send_command(0x07, subcmd=sub)
        return len(resp) >= 6 and resp[4] == 0xFB

    def get_mode_and_filter(self):
        resp = self.send_command(0x04)
        if len(resp) >= 8 and resp[4] == 0x04:
            mode_code = resp[5]
            filt_code = resp[6]
            mode_name = MODES.get(mode_code, f"UNK (0x{mode_code:02X})")
            filt_name = FILTERS.get(filt_code, "FIL1")
            data_mode = self.get_data_mode()
            if data_mode and mode_name in ("LSB", "USB"):
                mode_name += "-D"
            return mode_name, filt_name
        return None, None

    def get_data_mode(self):
        resp = self.send_command(0x1A, subcmd=0x06)
        if len(resp) >= 8 and resp[4:6] == b'\x1a\x06' and resp[6] <= 0x03:
            return resp[6]
        return None

    def set_mode_and_filter(self, mode_name, filt_name):
        is_data_mode = mode_name in DIGITAL_MODE_BASES
        base_mode = DIGITAL_MODE_BASES.get(mode_name, mode_name)
        if base_mode not in MODES_REV:
            return False

        mode_code = MODES_REV[base_mode]
        filt_code = FILTERS_REV.get(filt_name, 0x01)
        payload = bytes([mode_code, filt_code])

        if is_data_mode:
            mode_response = self.send_command(0x06, data=payload)
            if len(mode_response) < 6 or mode_response[4] != 0xFB:
                return False
            data_response = self.send_command(
                0x1A, subcmd=0x06, data=bytes((0x01,))
            )
            return len(data_response) >= 6 and data_response[4] == 0xFB

        data_response = self.send_command(
            0x1A, subcmd=0x06, data=bytes((0x00,))
        )
        if len(data_response) < 6 or data_response[4] != 0xFB:
            return False
        mode_response = self.send_command(0x06, data=payload)
        return len(mode_response) >= 6 and mode_response[4] == 0xFB

    def get_twin_pbt_pair(self):
        """Legge sia PBT1 (14 07) sia PBT2 (14 08) dell'IC-7400 (centro = 128)."""
        pbt1 = None
        pbt2 = None

        r1 = self.send_command(0x14, subcmd=0x07)
        if len(r1) >= 9 and r1[4] == 0x14 and r1[5] == 0x07:
            pbt1 = max(0, min(255, bcd2_to_int(r1[6:8])))

        r2 = self.send_command(0x14, subcmd=0x08)
        if len(r2) >= 9 and r2[4] == 0x14 and r2[5] == 0x08:
            pbt2 = max(0, min(255, bcd2_to_int(r2[6:8])))

        if pbt1 is None and pbt2 is None:
            return None
        if pbt1 is not None and pbt2 is None:
            return (pbt1, pbt1)
        if pbt2 is not None and pbt1 is None:
            return (pbt2, pbt2)
        return (pbt1, pbt2)

    def set_twin_pbt_pair(self, pbt1, pbt2):
        """Imposta PBT1/PBT2 come valori CI-V assoluti (0..255, centro 128)."""
        values = (pbt1, pbt2)
        if any(
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 <= value <= 255
            for value in values
        ):
            raise ValueError("Valori PBT fuori intervallo (0..255).")

        for subcmd, value in ((0x07, pbt1), (0x08, pbt2)):
            digits = f"{value:04d}"
            data = bytes(
                (
                    int(digits[0]) << 4 | int(digits[1]),
                    int(digits[2]) << 4 | int(digits[3]),
                )
            )
            response = self.send_command(0x14, subcmd=subcmd, data=data)
            if len(response) < 6 or response[4] != 0xFB:
                raise RuntimeError(f"La radio non ha confermato PBT{subcmd - 0x06}.")
        return True

    def get_preamp_and_att(self):
        preamp_str = None
        resp_p = self.send_command(0x16, subcmd=0x02)
        if len(resp_p) >= 8 and resp_p[4] == 0x16 and resp_p[5] == 0x02:
            val_p = resp_p[6]
            if val_p == 0x00:
                preamp_str = "P.AMP OFF"
            elif val_p == 0x01:
                preamp_str = "P.AMP 1"
            elif val_p == 0x02:
                preamp_str = "P.AMP 2"
            else:
                preamp_str = f"P.AMP 0x{val_p:02X}"

        att_str = None
        resp_a = self.send_command(0x11)
        if len(resp_a) >= 7 and resp_a[4] == 0x11:
            val_a = resp_a[5]
            if val_a == 0x00:
                att_str = "ATT OFF"
            else:
                db_val = ((val_a >> 4) & 0x0F) * 10 + (val_a & 0x0F)
                att_str = f"ATT {db_val}dB" if db_val > 0 else f"ATT 0x{val_a:02X}"

        return preamp_str, att_str

    def start_tuner(self):
        """Avvia il ciclo di accordo dell'antenna tuner (CI-V 1C 01 subcmd 02 per auto-tune)."""
        resp = self.send_command(0x1C, subcmd=0x01, data=b'\x02')
        if len(resp) >= 6 and resp[4] == 0xFB:
            return True
        resp_alt = self.send_command(0x1C, subcmd=0x01, data=b'\x01')
        return len(resp_alt) >= 6 and resp_alt[4] == 0xFB

    def get_smeter(self):
        resp = self.send_command(0x15, subcmd=0x02)
        if len(resp) >= 9 and resp[4] == 0x15 and resp[5] == 0x02:
            return bcd2_to_int(resp[6:8])
        return None

    def close(self):
        with self.lock:
            if not self._closed:
                try:
                    self.ser.flush()
                finally:
                    try:
                        self.ser.rts = False
                    finally:
                        try:
                            self.ser.dtr = False
                        finally:
                            self.ser.close()
                            self._closed = True