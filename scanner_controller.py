import time
from dataclasses import dataclass
from typing import Callable, Sequence


ScopePoint = tuple[int, int]


@dataclass(frozen=True)
class ScopeScanResult:
    points: tuple[ScopePoint, ...]
    completed: bool


class ScannerController:
    def __init__(self, sample_interval_seconds=0.11, sleep=None):
        self.sample_interval_seconds = sample_interval_seconds
        self._sleep = sleep or time.sleep

    def scan(
        self,
        rig,
        center_hz: int,
        frequencies: Sequence[int],
        should_continue: Callable[[], bool],
        on_points: Callable[[tuple[ScopePoint, ...]], None] | None = None,
    ) -> ScopeScanResult:
        points = []
        completed = False
        scan_error = None
        try:
            for frequency_hz in frequencies:
                if not should_continue():
                    break
                rig.set_frequency(frequency_hz)
                self._sleep(self.sample_interval_seconds)
                s_meter = rig.get_smeter()
                if s_meter is not None:
                    points.append((frequency_hz, s_meter))
                    if on_points is not None:
                        on_points(tuple(points))
            completed = should_continue() and len(points) == len(frequencies)
        except Exception as error:
            scan_error = error
        finally:
            if should_continue():
                try:
                    rig.set_frequency(center_hz)
                except Exception as restore_error:
                    if scan_error is not None:
                        raise restore_error from scan_error
                    raise
        if scan_error is not None:
            raise scan_error
        return ScopeScanResult(tuple(points), completed)
