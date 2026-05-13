import asyncio
import datetime
import math
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.services.overture import fetch_streets, load_stac_index
from app.services.solar import SunMode, get_sun_info


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Start Overture Maps metadata warmup in the background at server startup."""
    asyncio.create_task(load_stac_index())
    yield


app = FastAPI(title="Sunset Finder", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "app" / "static"), name="static")

STATIC_DIR = Path(__file__).parent / "app" / "static"
MAX_BBOX_DEGREES = 0.5
MIN_STREET_LENGTH_M = 50.0   # ignore streets shorter than this
MIN_STRAIGHTNESS   = 0.3     # resultant / total_length — filters out highly curved streets


# ── helpers ───────────────────────────────────────────────────────────────────

def validate_bbox(minlon: float, minlat: float, maxlon: float, maxlat: float) -> None:
    if minlon >= maxlon or minlat >= maxlat:
        raise ValueError("bbox min values must be less than max values")
    if (maxlon - minlon) > MAX_BBOX_DEGREES or (maxlat - minlat) > MAX_BBOX_DEGREES:
        raise ValueError(f"bbox too large — max {MAX_BBOX_DEGREES}° per axis")
    if not (-180.0 <= minlon and maxlon <= 180.0 and -90.0 <= minlat and maxlat <= 90.0):
        raise ValueError("bbox coordinates out of valid range")


def compute_street_alignment(
    geometry: dict, sunset_azimuth: float, threshold_deg: float
) -> tuple[bool, float, float]:
    """
    Returns (is_aligned, cosine_score, street_bearing).

    Direction is computed as a length-weighted sum of all segment vectors
    (not just first-to-last), so curved streets are handled correctly.
    Streets that are too short or too curved are skipped.
    """
    sun_rad = math.radians(sunset_azimuth)
    sunset_vec = np.array([math.sin(sun_rad), math.cos(sun_rad)])
    min_score = math.cos(math.radians(threshold_deg))

    geom_type = geometry.get("type")
    if geom_type == "MultiLineString":
        rings = geometry["coordinates"]
    elif geom_type == "LineString":
        rings = [geometry["coordinates"]]
    else:
        return False, 0.0, 0.0

    best_score = -1.0
    best_bearing = 0.0

    for ring in rings:
        if len(ring) < 2:
            continue

        # Accumulate weighted direction vector in metric space [east_m, north_m]
        sum_e = 0.0
        sum_n = 0.0
        total_length_m = 0.0

        for i in range(len(ring) - 1):
            lon1, lat1 = ring[i][0],     ring[i][1]
            lon2, lat2 = ring[i + 1][0], ring[i + 1][1]

            cos_lat  = math.cos(math.radians((lat1 + lat2) / 2))
            dlon_m   = (lon2 - lon1) * 111_320.0 * cos_lat
            dlat_m   = (lat2 - lat1) * 111_320.0
            seg_len  = math.sqrt(dlon_m ** 2 + dlat_m ** 2)

            if seg_len < 1e-3:
                continue

            # Add the raw displacement — this is already length-weighted
            sum_e        += dlon_m
            sum_n        += dlat_m
            total_length_m += seg_len

        # Skip: too short
        if total_length_m < MIN_STREET_LENGTH_M:
            continue

        # Skip: too curved (displacement << path length, e.g. U-bends, ring roads)
        resultant_len = math.sqrt(sum_e ** 2 + sum_n ** 2)
        if resultant_len / total_length_m < MIN_STRAIGHTNESS:
            continue

        # Unit direction vector [east, north]
        street_vec = np.array([sum_e / resultant_len, sum_n / resultant_len])

        # abs() makes the comparison bidirectional
        score = float(abs(np.dot(street_vec, sunset_vec)))
        if score > best_score:
            best_score   = score
            best_bearing = math.degrees(math.atan2(sum_e, sum_n)) % 360

    if best_score < 0:
        return False, 0.0, 0.0

    return best_score >= min_score, round(best_score, 4), round(best_bearing, 2)


def _parse_date(date_str: str | None) -> datetime.date | None:
    if date_str is None:
        return None
    try:
        return datetime.date.fromisoformat(date_str)
    except ValueError:
        raise HTTPException(400, "date must be in YYYY-MM-DD format")


# ── routes ────────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def index():
    return (STATIC_DIR / "index.html").read_text()


@app.get("/api/sun")
async def api_sun(
    lat: float = Query(..., description="Latitude"),
    lon: float = Query(..., description="Longitude"),
    mode: SunMode = Query("sunset", description="'sunrise' or 'sunset'"),
    date: str | None = Query(None, description="Date as YYYY-MM-DD, defaults to today"),
):
    parsed_date = _parse_date(date)
    try:
        return get_sun_info(lat, lon, mode=mode, date=parsed_date)
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/api/streets/aligned")
async def api_aligned_streets(
    bbox: str = Query(..., description="minlon,minlat,maxlon,maxlat"),
    threshold: float = Query(15.0, ge=1.0, le=45.0, description="Alignment threshold in degrees"),
    mode: SunMode = Query("sunset", description="'sunrise' or 'sunset'"),
    date: str | None = Query(None, description="Date as YYYY-MM-DD, defaults to today"),
):
    # Parse bbox
    try:
        parts = [float(x) for x in bbox.split(",")]
        if len(parts) != 4:
            raise ValueError
        minlon, minlat, maxlon, maxlat = parts
    except ValueError:
        raise HTTPException(400, "bbox must be 4 comma-separated floats: minlon,minlat,maxlon,maxlat")

    try:
        validate_bbox(minlon, minlat, maxlon, maxlat)
    except ValueError as e:
        raise HTTPException(422, str(e))

    parsed_date = _parse_date(date)

    # Sun event at bbox centre
    centre_lat = (minlat + maxlat) / 2
    centre_lon = (minlon + maxlon) / 2
    try:
        sun_info = get_sun_info(centre_lat, centre_lon, mode=mode, date=parsed_date)
    except ValueError as e:
        raise HTTPException(422, f"Could not compute {mode}: {e}")

    sunset_az = sun_info["azimuth_deg"]

    # Fetch streets from Overture Maps
    try:
        geojson = await fetch_streets(minlon, minlat, maxlon, maxlat)
    except Exception as e:
        raise HTTPException(502, f"Error fetching street data: {e}")

    total_fetched    = len(geojson.get("features", []))
    tile_count       = geojson.get("tile_count", 1)
    truncated_tiles  = geojson.get("truncated_tiles", 0)
    failed_tiles     = geojson.get("failed_tiles", 0)

    # Filter by alignment
    aligned = []
    for feature in geojson.get("features", []):
        geometry = feature.get("geometry")
        if geometry is None:
            continue

        is_aligned, score, bearing = compute_street_alignment(geometry, sunset_az, threshold)
        if is_aligned:
            feature["properties"]["alignment_score"] = score
            feature["properties"]["street_bearing"] = bearing
            feature["properties"]["sunset_azimuth"] = sunset_az
            aligned.append(feature)

    return {
        "type": "FeatureCollection",
        "features": aligned,
        "sun_event": sun_info,
        "stats": {
            "total_fetched": total_fetched,
            "total_aligned": len(aligned),
            "threshold_deg": threshold,
            "tile_count": tile_count,
            "truncated_tiles": truncated_tiles,
            "failed_tiles": failed_tiles,
        },
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8080, reload=True)
