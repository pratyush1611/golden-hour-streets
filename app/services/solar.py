import datetime
from typing import Literal

from astral import Observer
from astral.sun import azimuth, sunrise, sunset

SunMode = Literal["sunrise", "sunset"]


def get_sun_info(
    lat: float,
    lon: float,
    mode: SunMode = "sunset",
    date: datetime.date | None = None,
) -> dict:
    """
    Returns the sun event time (UTC ISO string) and azimuth (degrees clockwise
    from North) for the given coordinates, mode, and date (defaults to today).

    Raises ValueError if the sun never rises/sets at the location/date.
    """
    if date is None:
        date = datetime.date.today()

    observer = Observer(latitude=lat, longitude=lon)
    event_fn = sunset if mode == "sunset" else sunrise
    event_dt = event_fn(observer, date=date)
    azimuth_deg = azimuth(observer, dateandtime=event_dt)

    return {
        "mode": mode,
        "date": date.isoformat(),
        "event_utc": event_dt.isoformat(),
        "azimuth_deg": round(azimuth_deg, 2),
        "latitude": lat,
        "longitude": lon,
    }
