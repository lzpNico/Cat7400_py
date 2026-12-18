import math
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter

from dx_cluster import BANDS_KHZ, band_for_frequency


PROPAGATION_BANDS = ("80m", "40m", "30m", "20m", "17m", "15m", "12m", "10m")
LOCAL_PATH_MAX_KM = 500
DX_PATH_MIN_KM = 3000
PSK_URL = "https://retrieve.pskreporter.info/query"
PSK_TIMEOUT = 20
PSK_REPORT_LIMIT = 10000
PSK_MAX_BYTES = 16 * 1024 * 1024


def locator_to_coordinates(locator):
    locator = locator.strip().upper()
    if not re.fullmatch(
        r"[A-R]{2}[0-9]{2}(?:[A-X]{2}(?:[0-9]{2}(?:[A-X]{2})?)?)?",
        locator,
    ):
        raise ValueError(
            "Inserisci un locator Maidenhead valido di 4, 6, 8 o 10 caratteri."
        )

    longitude = -180.0 + (ord(locator[0]) - ord("A")) * 20 + int(locator[2]) * 2
    latitude = -90.0 + (ord(locator[1]) - ord("A")) * 10 + int(locator[3])
    longitude_width, latitude_width = 2.0, 1.0
    if len(locator) >= 6:
        longitude_width /= 24
        latitude_width /= 24
        longitude += (ord(locator[4]) - ord("A")) * longitude_width
        latitude += (ord(locator[5]) - ord("A")) * latitude_width
    if len(locator) >= 8:
        longitude_width /= 10
        latitude_width /= 10
        longitude += int(locator[6]) * longitude_width
        latitude += int(locator[7]) * latitude_width
    if len(locator) == 10:
        longitude_width /= 24
        latitude_width /= 24
        longitude += (ord(locator[8]) - ord("A")) * longitude_width
        latitude += (ord(locator[9]) - ord("A")) * latitude_width
    return latitude + latitude_width / 2, longitude + longitude_width / 2


def distance_and_bearing(origin, destination):
    lat1, lon1 = map(math.radians, origin)
    lat2, lon2 = map(math.radians, destination)
    delta_lon = lon2 - lon1
    delta_lat = lat2 - lat1
    haversine = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
    )
    distance = 6371.0 * 2 * math.asin(math.sqrt(min(1.0, max(0.0, haversine))))
    if distance < 1e-6:
        return distance, None
    y = math.sin(delta_lon) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(delta_lon)
    if abs(x) < 1e-12 and abs(y) < 1e-12:
        return distance, None
    return distance, math.degrees(math.atan2(y, x)) % 360


def direction_name(bearing):
    names = ("N", "NE", "E", "SE", "S", "SO", "O", "NO")
    return names[int((bearing + 22.5) % 360 // 45)]


def fetch_psk_reports(locator, minutes, band=None):
    locator_to_coordinates(locator)
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= 1440:
        raise ValueError("La finestra deve essere compresa tra 1 e 1440 minuti.")
    if band is not None and band not in PROPAGATION_BANDS:
        raise ValueError("Banda non supportata.")
    params = {
        "callsign": locator.strip().upper()[:4],
        "modify": "grid",
        "flowStartSeconds": -minutes * 60,
        "rronly": 1,
        "noactive": 1,
        "nolocator": 1,
        "rptlimit": PSK_REPORT_LIMIT,
    }
    if band:
        _, low, high = next(item for item in BANDS_KHZ if item[0] == band)
        params["frange"] = f"{int(low * 1000)}-{int(high * 1000)}"
    request = urllib.request.Request(
        f"{PSK_URL}?{urllib.parse.urlencode(params)}",
        headers={"User-Agent": "IC7400-CAT/1.0"},
    )
    with urllib.request.urlopen(request, timeout=PSK_TIMEOUT) as response:
        content = response.read(PSK_MAX_BYTES + 1)
    if len(content) > PSK_MAX_BYTES:
        raise ValueError("La risposta PSK Reporter supera la dimensione consentita.")
    root = ET.fromstring(content)
    if root.tag != "receptionReports":
        raise ValueError("Risposta PSK Reporter non riconosciuta.")
    reports = root.findall("receptionReport")
    summary = summarize_psk_reports(
        locator, reports, band=band, truncated=len(reports) >= PSK_REPORT_LIMIT
    )
    summary["minutes"] = minutes
    summary["band_filter"] = band
    return summary


def summarize_psk_reports(locator, reports, band=None, truncated=False):
    origin = locator_to_coordinates(locator)
    local_grid = locator.strip().upper()[:4]
    grouped = {}
    skipped = 0
    for report in reports:
        attrs = report.attrib
        try:
            frequency_hz = float(attrs["frequency"])
            if not math.isfinite(frequency_hz) or frequency_hz <= 0:
                raise ValueError("frequenza non valida")
        except (KeyError, ValueError):
            skipped += 1
            continue
        report_band = band_for_frequency(frequency_hz / 1000)
        if report_band not in PROPAGATION_BANDS or (band and report_band != band):
            continue

        sender_grid = attrs.get("senderLocator", "").strip().upper()
        receiver_grid = attrs.get("receiverLocator", "").strip().upper()
        outgoing = (
            sender_grid.startswith(local_grid) if len(sender_grid) >= 4
            else attrs.get("isSender") == "1"
        )
        incoming = (
            receiver_grid.startswith(local_grid) if len(receiver_grid) >= 4
            else attrs.get("isReceiver") == "1"
        )
        if not outgoing and not incoming:
            skipped += 1
            continue
        mode = attrs.get("mode", "").strip().upper() or "Sconosciuto"
        key = (report_band, mode)
        if key not in grouped:
            grouped[key] = {
                "band": report_band, "mode": mode, "count": 0,
                "outgoing_count": 0, "incoming_count": 0,
                "local_tx_count": 0, "local_rx_count": 0,
                "dx_tx_count": 0, "dx_rx_count": 0,
                "snr_values": [], "outgoing_max": None, "incoming_max": None,
                "areas_counter": Counter(), "directions_counter": Counter(),
                "missing_locator": 0, "invalid_snr": 0,
                "sample_frequency_hz": round(frequency_hz),
            }
        group = grouped[key]
        group["count"] += 1
        group["outgoing_count"] += int(outgoing)
        group["incoming_count"] += int(incoming)
        snr_text = attrs.get("sNR", "").strip()
        if snr_text:
            try:
                snr = float(snr_text)
                if not math.isfinite(snr):
                    raise ValueError("SNR non valido")
                group["snr_values"].append(snr)
            except ValueError:
                group["invalid_snr"] += 1

        sides = []
        if outgoing:
            sides.append(("outgoing_max", "receiver"))
        if incoming:
            sides.append(("incoming_max", "sender"))
        for max_key, side in sides:
            remote_grid = attrs.get(side + "Locator", "").strip()
            area = attrs.get(side + "DXCC", "").strip()
            prefix = attrs.get(side + "DXCCCode", "").strip()
            area_label = " / ".join(part for part in (prefix, area) if part)
            if not area_label and remote_grid:
                area_label = remote_grid[:4].upper()
            if area_label:
                group["areas_counter"][area_label] += 1
            try:
                remote = locator_to_coordinates(remote_grid)
            except ValueError:
                group["missing_locator"] += 1
                continue
            distance, bearing = distance_and_bearing(origin, remote)
            distance_km = round(distance)
            direction_key = "tx" if max_key == "outgoing_max" else "rx"
            if distance_km <= LOCAL_PATH_MAX_KM:
                group[f"local_{direction_key}_count"] += 1
            elif distance_km >= DX_PATH_MIN_KM:
                group[f"dx_{direction_key}_count"] += 1
            direction = direction_name(bearing) if bearing is not None else None
            if direction:
                group["directions_counter"][direction] += 1
            current = group[max_key]
            if current is None or distance_km > current["km"]:
                group[max_key] = {
                    "km": distance_km,
                    "bearing": round(bearing) % 360 if bearing is not None else None,
                    "direction": direction,
                    "area": area_label,
                    "locator": remote_grid.upper(),
                }

    result = []
    for group in grouped.values():
        snrs = group.pop("snr_values")
        areas = group.pop("areas_counter")
        directions = group.pop("directions_counter")
        group["snr_mean"] = round(sum(snrs) / len(snrs), 1) if snrs else None
        group["snr_max"] = max(snrs) if snrs else None
        group["areas"] = [name for name, _ in areas.most_common(5)]
        group["directions"] = [name for name, _ in directions.most_common(4)]
        result.append(group)
    result.sort(key=lambda group: (PROPAGATION_BANDS.index(group["band"]), group["mode"]))
    return {"grid": local_grid, "groups": result, "skipped": skipped, "truncated": truncated}
