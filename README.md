# Sunset / Sunrise Finder

Find streets in the Netherlands where you can see the sunset or sunrise — visualised on an interactive 3D globe.

> **License:** Free for personal and open-source use. Commercial use is not permitted. See [LICENSE](LICENSE).

---

## How It Works

### 1. Street Data — PDOK NWB WFS (live, no download)

Street geometries are fetched on-demand from the [PDOK Nationaal Wegenbestand (NWB)](https://www.pdok.nl/introductie/-/article/nationaal-wegen-bestand-nwb-wegen) via its OGC WFS 2.0 service. Only streets within the current viewport are requested — no bulk download or local database needed.

- **Endpoint:** `https://service.pdok.nl/rws/nwbwegen/wfs/v1_0`
- **Layer:** `nwbwegen:wegvakken` (road segments with street names)
- **Format:** GeoJSON, EPSG:4326
- **Tiling:** viewport is split into 0.05° × 0.05° tiles (~3–4 km per side), each fetched concurrently (max 8 in parallel), deduplicated by `wvkId`
- **Cap:** 1000 features per tile — dense tiles are flagged in the UI

### 2. Solar Calculation — `astral`

Sunrise or sunset time and sun azimuth are computed using the [astral](https://astral.readthedocs.io/) library for the centre of the viewport, for the selected date.

- `sunrise(observer, date)` / `sunset(observer, date)` → UTC datetime of the event
- `azimuth(observer, datetime)` → degrees clockwise from North

The azimuth varies significantly with season:

| Date | Sunset azimuth (Amsterdam) |
|---|---|
| Winter solstice (Dec 21) | ~231° (south-west) |
| Spring/Autumn equinox | ~270° (due west) |
| Summer solstice (Jun 21) | ~312° (north-west) |

### 3. Alignment Algorithm — Cosine Similarity

For each street segment (`MultiLineString` geometry from NWB):

1. **Weighted street vector** — rather than using just the first and last point, all segment vectors are summed weighted by their length. This gives the correct average direction for curved streets.
2. **Filters** — streets shorter than 50 m or with too much curvature (displacement-to-length ratio < 0.3) are excluded.
3. **Sun vector** — the sun's azimuth is converted to a unit vector `[sin(az), cos(az)]`.
4. **Cosine similarity** — `abs(dot(street_vec, sun_vec))`. The `abs()` makes the comparison bidirectional (a street running east–west catches both sunrise and sunset).
5. **Threshold** — streets where the alignment angle is within the configured threshold (default 15°) are returned, equivalent to `cosine_score ≥ cos(15°) ≈ 0.966`.

```
street_vec      = weighted_sum(segment_vectors) / |weighted_sum|
alignment_score = abs(dot(street_vec, sun_vec))
is_aligned      = alignment_score >= cos(threshold_degrees)
```

Streets are colour-coded **green → yellow** by alignment score (yellow = near-perfect alignment).

---

## Project Structure

```
sunsetfinder/
├── main.py                  # FastAPI app — routes, validation, alignment logic
├── app/
│   ├── services/
│   │   ├── solar.py         # Sunrise/sunset time + azimuth via astral
│   │   └── wfs.py           # Async PDOK NWB WFS client
│   └── static/
│       ├── index.html       # CesiumJS 3D frontend
│       └── style.css        # UI styles (separated from HTML)
├── pyproject.toml
└── uv.lock
```

---

## API

| Endpoint | Parameters | Description |
|---|---|---|
| `GET /` | — | CesiumJS 3D frontend |
| `GET /api/sun` | `lat`, `lon`, `mode`, `date` | Sun event time + azimuth |
| `GET /api/streets/aligned` | `bbox`, `threshold`, `mode`, `date` | Aligned streets as GeoJSON |

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `bbox` | string | required | `minlon,minlat,maxlon,maxlat` — max 0.5° per axis, Netherlands only |
| `threshold` | float | `15.0` | Alignment angle in degrees (1–45) |
| `mode` | string | `sunset` | `sunrise` or `sunset` |
| `date` | string | today | `YYYY-MM-DD` |

**Examples:**
```bash
curl "http://localhost:8080/api/sun?lat=52.37&lon=4.89&mode=sunset&date=2026-06-21"
curl "http://localhost:8080/api/streets/aligned?bbox=4.87,52.35,4.93,52.40&threshold=15&mode=sunrise&date=2026-04-02"
```

---

## Running Locally

**Prerequisites:** Python 3.13+, [uv](https://docs.astral.sh/uv/)

```bash
git clone <repo-url>
cd sunsetfinder
uv sync
uv run uvicorn main:app --reload --host 0.0.0.0 --port 8080
```

Open [http://localhost:8080](http://localhost:8080) in your browser.

---

## Using the App

1. **Choose mode** — toggle at the top switches between **Sunrise** and **Sunset**. The button label, panel title, and compass colour update accordingly.
2. **Select a date** — defaults to today; click to open a native calendar picker.
3. **Pan and zoom** to the neighbourhood you want to search. The bbox display updates live and warns you if the area is too large (max 0.5° per side, ~50 km).
4. **Adjust the threshold** — controls how strictly a street must align with the sun direction. 15° is a good default; lower is stricter.
5. **Click the button** — the viewport is split into tiles, all fetched concurrently, deduplicated, and filtered by alignment.
6. **Read the results:**
   - Coloured lines = aligned streets (green → yellow by alignment score)
   - **Compass rose** in the panel shows the exact sun direction with the azimuth in degrees (orange for sunset, gold for sunrise)
   - Info panel shows event time (your local timezone), matched street count, and a warning if any tiles were dense or failed to load

---

## Dependencies

| Package | Purpose |
|---|---|
| `fastapi` | Web framework |
| `uvicorn` | ASGI server |
| `httpx` | Async HTTP client for WFS requests |
| `astral` | Sunrise/sunset time and solar azimuth |
| `numpy` | Vector arithmetic for cosine similarity |
| CesiumJS 1.118 (CDN) | 3D globe visualisation |
| PDOK achtergrondkaart (WMS) | Netherlands basemap (grey style) |
| OpenStreetMap (tile CDN) | Global basemap fallback |
