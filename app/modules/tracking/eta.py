"""Travel estimates from sampled observations only. Coordinates are (lat, lng)."""
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from math import asin, ceil, cos, isfinite, radians, sin, sqrt

from app.modules.riders.models import OFFLINE

Point = tuple[float, float]
MIN_INTERVAL = 2
MAX_SPEED = 35
MIN_SPEED = 0.5


def valid_point(point):
    lat, lng = point
    return (lat is not None and lng is not None
            and -90 <= lat <= 90 and -180 <= lng <= 180)


def metres(a: Point, b: Point) -> float:
    if not valid_point(a) or not valid_point(b):
        raise ValueError("Invalid coordinates")
    if a[0] == b[0] and (abs(a[0]) == 90 or abs(b[1] - a[1]) == 360):
        return 0.0
    lat1, lat2 = radians(a[0]), radians(b[0])
    h = (sin((lat2 - lat1) / 2) ** 2
         + cos(lat1) * cos(lat2) * sin(radians(b[1] - a[1]) / 2) ** 2)
    return 12_742_017.6 * asin(sqrt(min(1.0, max(0.0, h))))


@dataclass(frozen=True)
class Sample:
    point: Point
    observed: datetime
    received: datetime
    version: int

    def valid(self, now):
        return (now - OFFLINE < self.received <= now
                and now - OFFLINE < self.observed <= now
                and self.received - OFFLINE < self.observed <= self.received + timedelta(seconds=5))


@dataclass
class Motion:
    samples: deque[Sample] = field(default_factory=lambda: deque(maxlen=16))

    def measure(self, sample: Sample, now: datetime):
        if not valid_point(sample.point):
            return None, "invalid_location"
        if not sample.valid(now):
            return None, "invalid_time"
        while self.samples and not self.samples[0].valid(now):
            self.samples.popleft()
        latest = self.samples[-1] if self.samples else None
        if sample != latest:
            if latest:
                dt = (sample.observed - latest.observed).total_seconds()
                if (dt <= 0 or sample.version <= latest.version
                        or sample.received <= latest.received):
                    return None, "out_of_order"
                if metres(latest.point, sample.point) / dt > MAX_SPEED:
                    return None, "implausible_speed"
            self.samples.append(sample)
        for previous in reversed(self.samples):
            elapsed = (sample.observed - previous.observed).total_seconds()
            if elapsed >= MIN_INTERVAL:
                speed = metres(previous.point, sample.point) / elapsed
                if speed < MIN_SPEED:
                    return None, "stationary"
                return speed, None
        return None, "insufficient_history"


def estimate(speed, point, pickup, destination, picked_up):
    if not isfinite(speed) or not MIN_SPEED <= speed <= MAX_SPEED:
        raise ValueError("Invalid measured speed")
    remaining = (metres(point, destination) if picked_up else
                 metres(point, pickup) + metres(pickup, destination))
    return {"seconds": ceil(remaining / speed), "speed_mps": round(speed, 3),
            "basis": "measured", "reason": None}
