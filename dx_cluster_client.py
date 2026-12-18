import errno
import re
import select
import socket
import threading
import time
from typing import Callable
from xml.sax.saxutils import escape

from dx_cluster import band_for_frequency, country_for_callsign, infer_mode


LOG4OM_REMOTE_CONTROL_HOST = "127.0.0.1"
LOG4OM_REMOTE_CONTROL_PORT = 2241
LOG4OM_MESSAGE_ID = "C0FC027F-D09E-49F5-9CA6-33A11E05A053"
DX_CONNECT_TIMEOUT = 10.0


def parse_dx_spot_line(line: str) -> tuple[str, dict[str, object] | None]:
    clean = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line).strip()
    clean = re.sub(r"[\x00-\x08\x0b-\x1f\x7f\ufffd]", "", clean)
    match = re.search(
        r"\bDX\s+de\s+([^\s:]+)(?:\s*:)?\s+"
        r"([0-9]{4,6}(?:[.,][0-9]+)?)(?:\s+|,\s*)"
        r"([A-Za-z0-9][A-Za-z0-9/.-]*)",
        clean,
        re.I,
    )
    if not match:
        return clean, None

    freq_text = match.group(2).strip()
    try:
        freq_value = float(freq_text.replace(",", "."))
    except ValueError:
        return clean, None

    if "." in freq_text:
        freq_khz = freq_value * 1000.0 if freq_value < 1000 else freq_value
    elif freq_value >= 100000:
        freq_khz = freq_value / 1000.0
    elif freq_value < 1000:
        freq_khz = freq_value * 1000.0
    else:
        freq_khz = freq_value

    tail = clean[match.end():].strip()
    tail = re.sub(r"^[- ]+", "", tail)
    time_match = re.search(r"(?:^|\s)([0-9]{4}Z)\s*$", tail, re.I)
    if time_match:
        time_text = time_match.group(1).upper()
        tail = tail[:time_match.start()].rstrip(" -")
    else:
        time_match = re.search(r"\b([0-9]{4}Z)\b", clean, re.I)
        time_text = time_match.group(1).upper() if time_match else time.strftime("%H%M")

    spotter = match.group(1).strip()
    callsign = match.group(3).strip()
    flag, country = country_for_callsign(callsign)
    return clean, {
        "time": time_text,
        "spotter": spotter,
        "freq": freq_khz,
        "band": band_for_frequency(freq_khz),
        "mode": infer_mode(freq_khz, tail),
        "dx": callsign,
        "comment": tail,
        "flag": flag,
        "country": country,
    }


def send_callsign_to_log4om(
    callsign: str, port: int | str = LOG4OM_REMOTE_CONTROL_PORT
) -> str | None:
    callsign = str(callsign).strip()
    if not callsign:
        return None
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise ValueError("porta remota non valida") from None
    if not 1 <= port <= 65535:
        raise ValueError("porta remota non valida")

    def request(message, field_name=None, field_value=None):
        xml = (
            "<RemoteControlRequest>"
            f"<MessageId>{LOG4OM_MESSAGE_ID}</MessageId>"
            f"<RemoteControlMessage>{message}</RemoteControlMessage>"
        )
        if field_name:
            xml += f"<{field_name}>{escape(field_value)}</{field_name}>"
        return (xml + "</RemoteControlRequest>").encode("utf-8")

    destination = (LOG4OM_REMOTE_CONTROL_HOST, port)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(0.5)
        sock.sendto(request("Alive"), destination)
        try:
            response, sender = sock.recvfrom(4096)
        except socket.timeout as error:
            raise TimeoutError(
                "Log4OM non risponde su 127.0.0.1:{}; "
                "controlla Remote Control.".format(port)
            ) from error
        if (
            not response
            or sender[0] != LOG4OM_REMOTE_CONTROL_HOST
            or sender[1] != port
        ):
            raise RuntimeError("Risposta Remote Control Log4OM non valida.")
        sock.sendto(request("SetCallsign", "Callsign", callsign), destination)
    return f"Nominativo {callsign} inviato a Log4OM."


class DXClusterClient:
    def __init__(
        self,
        dispatch: Callable[..., None],
        on_line: Callable[[str], None],
        on_connected: Callable[[], None],
        on_error: Callable[[str], None],
        on_disconnected: Callable[[], None],
        on_socket_changed: Callable[[socket.socket | None], None] | None = None,
        connect_timeout: float = DX_CONNECT_TIMEOUT,
    ):
        self.dispatch = dispatch
        self.on_line = on_line
        self.on_connected = on_connected
        self.on_error = on_error
        self.on_disconnected = on_disconnected
        self.on_socket_changed = on_socket_changed
        self.connect_timeout = connect_timeout
        self.connected = False
        self.socket: socket.socket | None = None
        self.thread: threading.Thread | None = None
        self._generation = 0
        self._lock = threading.Lock()

    def start(self, host, port, callsign, password):
        with self._lock:
            self._generation += 1
            generation = self._generation
            self.connected = True
            self.thread = threading.Thread(
                target=self._run,
                args=(host, port, callsign, password, generation),
                daemon=True,
            )
            thread = self.thread
        try:
            thread.start()
        except Exception:
            with self._lock:
                if self._generation == generation:
                    self.connected = False
            raise

    def disconnect(self):
        with self._lock:
            self._generation += 1
            self.connected = False
            sock = self.socket
            self.socket = None
            thread = self.thread
        if self.on_socket_changed is not None:
            self.on_socket_changed(None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def _is_current(self, generation):
        with self._lock:
            return self.connected and self._generation == generation

    def _assign_socket(self, generation, sock):
        with self._lock:
            if not self.connected or self._generation != generation:
                return False
            self.socket = sock
            if self.on_socket_changed is not None:
                self.on_socket_changed(sock)
            return True

    def _connect_socket(self, host, port, generation):
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        deadline = time.monotonic() + self.connect_timeout
        pending_errors = {
            errno.EINPROGRESS,
            errno.EWOULDBLOCK,
            errno.EALREADY,
            errno.EINTR,
        }
        last_error = None

        for family, socktype, protocol, _, address in addresses:
            if not self._is_current(generation):
                return None
            sock = socket.socket(family, socktype, protocol)
            connected = False
            try:
                sock.setblocking(False)
                if not self._assign_socket(generation, sock):
                    return None
                result = sock.connect_ex(address)
                if result in (0, errno.EISCONN):
                    connected = True
                elif result not in pending_errors:
                    last_error = OSError(
                        result, "Connessione DX-CLUSTER non riuscita"
                    )
                else:
                    while self._is_current(generation):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            last_error = TimeoutError(
                                "Timeout connessione DX-CLUSTER"
                            )
                            break
                        _, writable, exceptional = select.select(
                            [], [sock], [sock], min(0.1, remaining)
                        )
                        if writable or exceptional:
                            result = sock.getsockopt(
                                socket.SOL_SOCKET, socket.SO_ERROR
                            )
                            if result:
                                last_error = OSError(
                                    result,
                                    "Connessione DX-CLUSTER non riuscita",
                                )
                            else:
                                connected = True
                            break
                    if not self._is_current(generation):
                        return None
            except OSError as error:
                if not self._is_current(generation):
                    return None
                last_error = error
            finally:
                if not connected:
                    try:
                        sock.close()
                    except OSError:
                        pass
                    with self._lock:
                        if self.socket is sock:
                            self.socket = None
                            if self.on_socket_changed is not None:
                                self.on_socket_changed(None)
            if connected:
                return sock

        if last_error is not None:
            raise last_error
        raise OSError("Nessun indirizzo disponibile per il DX-CLUSTER")

    def _run(self, host, port, callsign, password, generation):
        sock = None
        buffer = ""
        login_sent = False
        error_message = None
        try:
            sock = self._connect_socket(host, port, generation)
            if sock is None:
                return
            sock.settimeout(0.5)
            self.dispatch(self.on_connected)
            login_deadline = time.monotonic() + 1.0
            while self._is_current(generation):
                try:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    buffer += chunk.decode("utf-8", errors="replace")
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        line = line.replace("\r", "")
                        if line:
                            self.dispatch(self.on_line, line)
                        low = line.lower()
                        if (
                            "login" in low
                            or "call sign" in low
                            or "nominativo" in low
                            or "enter your call" in low
                        ) and callsign and not login_sent:
                            sock.sendall(
                                (callsign + "\r\n").encode(
                                    "ascii", errors="replace"
                                )
                            )
                            login_sent = True
                        if "password" in low and password:
                            sock.sendall(
                                (password + "\r\n").encode(
                                    "ascii", errors="replace"
                                )
                            )
                except socket.timeout:
                    pass
                except OSError:
                    break

                if (
                    callsign
                    and not login_sent
                    and time.monotonic() >= login_deadline
                ):
                    sock.sendall(
                        (callsign + "\r\n").encode("ascii", errors="replace")
                    )
                    login_sent = True
        except Exception as error:
            if self._is_current(generation):
                error_message = str(error) or error.__class__.__name__
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
                with self._lock:
                    if self.socket is sock:
                        self.socket = None
                        if self.on_socket_changed is not None:
                            self.on_socket_changed(None)

            with self._lock:
                notify = self.connected and self._generation == generation
                if notify:
                    self.connected = False
            if notify:
                if error_message:
                    self.dispatch(self.on_error, error_message)
                else:
                    self.dispatch(self.on_disconnected)
