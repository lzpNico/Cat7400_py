import math
from dataclasses import dataclass

import numpy as np
import sounddevice


class RadioAudioError(RuntimeError):
    pass


@dataclass(frozen=True)
class AudioDSPFeatures:
    sample_rate: int
    duration_seconds: float
    rms_dbfs: float
    peak_dbfs: float
    activity_percent: float
    voice_band_energy_percent: float
    dominant_frequency_hz: float
    spectral_flatness: float
    occupied_bandwidth_90_hz: float
    estimated_snr_db: float | None
    clipped_percent: float

    @property
    def is_silent(self) -> bool:
        return self.rms_dbfs <= -65.0

    def as_dict(self) -> dict[str, float | int | bool | None]:
        return {
            "sample_rate_hz": self.sample_rate,
            "duration_seconds": round(self.duration_seconds, 2),
            "rms_dbfs": round(self.rms_dbfs, 1),
            "peak_dbfs": round(self.peak_dbfs, 1),
            "activity_percent": round(self.activity_percent, 1),
            "energy_300_3400_hz_percent": round(
                self.voice_band_energy_percent, 1
            ),
            "dominant_frequency_hz": round(self.dominant_frequency_hz, 1),
            "spectral_flatness": round(self.spectral_flatness, 3),
            "occupied_bandwidth_90_hz": round(
                self.occupied_bandwidth_90_hz, 1
            ),
            "estimated_snr_db": (
                round(self.estimated_snr_db, 1)
                if self.estimated_snr_db is not None
                else None
            ),
            "clipped_percent": round(self.clipped_percent, 3),
            "silent": self.is_silent,
        }

    def summary(self) -> str:
        if self.is_silent:
            return (
                f"Nessun audio rilevabile ({self.duration_seconds:.1f} s, "
                f"RMS {self.rms_dbfs:.1f} dBFS)"
            )
        snr_summary = (
            f"{self.estimated_snr_db:.1f} dB"
            if self.estimated_snr_db is not None
            else "non stimabile"
        )
        return (
            f"{self.duration_seconds:.1f} s; RMS {self.rms_dbfs:.1f} dBFS; "
            f"picco {self.peak_dbfs:.1f} dBFS; attività "
            f"{self.activity_percent:.0f}%; energia 300-3400 Hz "
            f"{self.voice_band_energy_percent:.0f}%; tono dominante "
            f"{self.dominant_frequency_hz:.0f} Hz; banda occupata 90% "
            f"{self.occupied_bandwidth_90_hz:.0f} Hz; SNR spettrale stimato "
            f"{snr_summary}; clipping "
            f"{self.clipped_percent:.2f}%"
        )


def analyze_audio_samples(samples, sample_rate: int) -> AudioDSPFeatures:
    audio = np.asarray(samples, dtype=np.float64)
    if audio.ndim == 1:
        audio = audio[:, np.newaxis]
    if audio.ndim != 2 or audio.shape[0] == 0 or audio.shape[1] == 0:
        raise RadioAudioError("Il dispositivo non ha restituito campioni audio.")
    if sample_rate < 8000:
        raise RadioAudioError("Frequenza di campionamento audio non valida.")

    clipped_percent = float(np.mean(np.abs(audio) >= 0.999) * 100.0)
    centered_channels = audio - np.mean(audio, axis=0, keepdims=True)
    channel_rms = np.sqrt(np.mean(np.square(centered_channels), axis=0))
    mono = centered_channels[:, int(np.argmax(channel_rms))]
    rms = float(np.sqrt(np.mean(np.square(mono))))
    peak = float(np.max(np.abs(mono)))
    rms_dbfs = 20.0 * math.log10(max(rms, 1e-12))
    peak_dbfs = 20.0 * math.log10(max(peak, 1e-12))

    frame_length = max(1, sample_rate // 50)
    frame_count = len(mono) // frame_length
    if frame_count:
        frames = mono[:frame_count * frame_length].reshape(
            frame_count, frame_length
        )
        frame_rms = np.sqrt(np.mean(np.square(frames), axis=1))
        activity_threshold = max(0.003, rms * 0.25)
        activity_percent = float(
            np.mean(frame_rms > activity_threshold) * 100.0
        )
    else:
        activity_percent = 0.0

    windowed = mono * np.hanning(len(mono))
    power = np.square(np.abs(np.fft.rfft(windowed)))
    frequencies = np.fft.rfftfreq(len(mono), 1.0 / sample_rate)
    measurable = (frequencies >= 80.0) & (
        frequencies <= min(8000.0, sample_rate / 2.0)
    )
    voice_band = (frequencies >= 300.0) & (frequencies <= 3400.0)
    measurable_power = float(np.sum(power[measurable]))
    voice_band_power = float(np.sum(power[voice_band]))
    voice_band_percent = (
        100.0 * voice_band_power / measurable_power
        if measurable_power > 0
        else 0.0
    )

    dominant_band = (frequencies >= 200.0) & (frequencies <= 3500.0)
    dominant_indices = np.flatnonzero(dominant_band)
    dominant_frequency = (
        float(frequencies[dominant_indices[np.argmax(power[dominant_band])]])
        if len(dominant_indices) and np.any(power[dominant_band] > 0)
        else 0.0
    )

    flatness_power = power[voice_band]
    if len(flatness_power) and np.any(flatness_power > 0):
        nonzero_power = np.maximum(flatness_power, 1e-20)
        spectral_flatness = float(
            np.exp(np.mean(np.log(nonzero_power)))
            / max(float(np.mean(nonzero_power)), 1e-20)
        )
    else:
        spectral_flatness = 0.0

    measurable_frequencies = frequencies[measurable]
    measurable_spectrum = power[measurable]
    measurable_total = float(np.sum(measurable_spectrum))
    if measurable_total > 0:
        cumulative_power = np.cumsum(measurable_spectrum)
        lower_index = int(
            np.searchsorted(cumulative_power, measurable_total * 0.05)
        )
        upper_index = int(
            np.searchsorted(cumulative_power, measurable_total * 0.95)
        )
        occupied_bandwidth_90_hz = float(
            measurable_frequencies[upper_index]
            - measurable_frequencies[lower_index]
        )
    else:
        occupied_bandwidth_90_hz = 0.0

    estimated_snr_db = None
    if len(flatness_power) and np.any(flatness_power > 0):
        noise_power_per_bin = float(np.median(flatness_power)) / math.log(2.0)
        noise_power = noise_power_per_bin * len(flatness_power)
        signal_power = float(np.sum(flatness_power)) - noise_power
        mean_voice_power = float(np.mean(flatness_power))
        if (
            noise_power_per_bin
            > np.finfo(np.float64).eps * mean_voice_power
            and signal_power > 0
        ):
            estimated_snr_db = 10.0 * math.log10(signal_power / noise_power)

    return AudioDSPFeatures(
        sample_rate=sample_rate,
        duration_seconds=len(mono) / sample_rate,
        rms_dbfs=rms_dbfs,
        peak_dbfs=peak_dbfs,
        activity_percent=activity_percent,
        voice_band_energy_percent=voice_band_percent,
        dominant_frequency_hz=dominant_frequency,
        spectral_flatness=spectral_flatness,
        occupied_bandwidth_90_hz=occupied_bandwidth_90_hz,
        estimated_snr_db=estimated_snr_db,
        clipped_percent=clipped_percent,
    )


def list_input_devices() -> list[str]:
    try:
        devices = sounddevice.query_devices()
    except sounddevice.PortAudioError as error:
        raise RadioAudioError(
            f"Impossibile elencare i dispositivi audio: {error}"
        ) from error

    names = []
    seen = set()
    for device in devices:
        if int(device["max_input_channels"]) <= 0:
            continue
        name = str(device["name"]).strip()
        key = name.casefold()
        if name and key not in seen:
            names.append(name)
            seen.add(key)
    return names


def capture_input_audio(
    device_name: str,
    duration_seconds: float = 2.0,
) -> AudioDSPFeatures:
    if not 0.2 <= duration_seconds <= 10.0:
        raise ValueError("La durata di acquisizione deve essere tra 0,2 e 10 secondi.")
    device_hint = device_name.strip().casefold()
    try:
        devices = sounddevice.query_devices()
        host_apis = sounddevice.query_hostapis()
    except sounddevice.PortAudioError as error:
        raise RadioAudioError(
            f"Impossibile elencare i dispositivi audio: {error}"
        ) from error

    exact_candidates = [
        (index, device)
        for index, device in enumerate(devices)
        if int(device["max_input_channels"]) > 0
        and device_hint
        and device_hint == str(device["name"]).strip().casefold()
    ]
    candidates = [
        (index, device)
        for index, device in enumerate(devices)
        if int(device["max_input_channels"]) > 0
        and device_hint
        and device_hint in str(device["name"]).casefold()
    ]
    if exact_candidates:
        candidates = exact_candidates
    if not candidates:
        available = ", ".join(
            str(device["name"])
            for device in devices
            if int(device["max_input_channels"]) > 0
        )
        raise RadioAudioError(
            f"Ingresso audio '{device_name}' non trovato. "
            f"Ingressi disponibili: {available or 'nessuno'}."
        )

    candidates.sort(
        key=lambda item: (
            str(host_apis[int(item[1]["hostapi"])]["name"]).casefold()
            == "windows wasapi",
            float(item[1]["default_samplerate"]),
        ),
        reverse=True,
    )
    capture_errors = []
    for device_index, device in candidates:
        sample_rate = int(round(float(device["default_samplerate"])))
        channels = min(2, int(device["max_input_channels"]))
        host_api = str(host_apis[int(device["hostapi"])]["name"])
        try:
            samples = sounddevice.rec(
                frames=int(round(duration_seconds * sample_rate)),
                samplerate=sample_rate,
                channels=channels,
                dtype="float32",
                device=device_index,
                blocking=True,
            )
        except (sounddevice.PortAudioError, OSError, ValueError) as error:
            capture_errors.append(f"{host_api}: {error}")
            continue
        return analyze_audio_samples(samples, sample_rate)

    details = "; ".join(capture_errors)
    raise RadioAudioError(
        f"Impossibile acquisire '{device_name}' con i backend disponibili: "
        f"{details}"
    )
