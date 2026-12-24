from random import uniform

from pydantic import BaseModel, Field


class Point(BaseModel, extra="forbid"):
    lat: float = Field(strict=True, ge=-90, le=90, allow_inf_nan=False)
    lng: float = Field(strict=True, ge=-180, le=180, allow_inf_nan=False)

    def nearby(self):
        return {
            "lat": max(-90, min(90, self.lat + uniform(-0.002, 0.002))),
            "lng": max(-180, min(180, self.lng + uniform(-0.002, 0.002))),
        }
