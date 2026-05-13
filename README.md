# Sunset / Sunrise Finder

Find streets anywhere in the world where you can see the sunset or sunrise — visualised on an interactive map.

> **License:** Free for personal and open-source use. Commercial use is not permitted. See [LICENSE](LICENSE).

---

## How It Works

### 1. Street Data — Overture Maps (global, live S3 query)

Street geometries are queried on-demand from the [Overture Maps Foundation](https://overturemaps.org/) transportation dataset, stored as GeoParquet files on public AWS S3. Only streets within the current viewport are queried — no bulk download or local database needed.

- **Source:** `s3://overturemaps-us-west-2/release/{OVERTURE_RELEASE}/theme=transportation/type=segment/`
- **Spatial index:** the [Overture STAC catalog](https://stac.overturemaps.org/) is fetched at startup (~0.5 s), giving a bbox per parquet file. Each query scans only the 1–5 files that overlap the viewport instead of all 128.
- **Query engine:** [DuckDB](https://duckdb.org/) with the `httpfs` and `spatial` extensions
- **Filter:** road segments only (`subtype = 'road'`), excluding motorways and trunk roads
- **Coverage:** global

To update to a newer Overture release, change `OVERTURE_RELEASE` in [`app/services/overture.py`](app/services/overture.py).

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

For each street segment (`LineString` or `MultiLineString` geometry from Overture):

1. **Weighted street vector** — all segment vectors are summed weighted by their length, giving the correct average direction for curved streets.
2. **Filters** — streets shorter than 50 m or with too much curvature (displacement-to-length ratio < 0.3) are excluded.
3. **Sun vector** — the sun's azimuth is converted to a unit vector `[sin(az), cos(az)]`.
4. **Cosine similarity** — `abs(dot(street_vec, sun_vec))`. The `abs()` makes the comparison bidirectional (a street running east–west catches both sunrise and sunset).
5. **Threshold** — streets where the alignment angle is within the configured threshold (default 15°) are returned, equivalent to `cosine_score ≥ cos(15°) ≈ 0.966`.

```
street_vec      = weighted_sum(segment_vectors) / |weighted_sum|
alignment_score = abs(dot(street_vec, sun_vec))
is_aligned      = alignment_score >= cos(threshold_degrees)
```

Streets are colour-coded **blue-purple → orange** by alignment score (orange = near-perfect alignment).

---

## Project Structure

```
sunsetfinder/
├── main.py                  # FastAPI app — routes, validation, alignment logic
├── app/
│   ├── services/
│   │   ├── solar.py         # Sunrise/sunset time + azimuth via astral
│   │   └── overture.py      # DuckDB + STAC Overture Maps client
│   └── static/
│       ├── index.html       # MapLibre GL JS frontend
│       └── style.css        # UI styles
├── pyproject.toml
└── uv.lock
```

---

## API

| Endpoint | Parameters | Description |
|---|---|---|
| `GET /` | — | MapLibre GL JS frontend |
| `GET /api/sun` | `lat`, `lon`, `mode`, `date` | Sun event time + azimuth |
| `GET /api/streets/aligned` | `bbox`, `threshold`, `mode`, `date` | Aligned streets as GeoJSON |

**Parameters:**

| Name | Type | Default | Description |
|---|---|---|---|
| `bbox` | string | required | `minlon,minlat,maxlon,maxlat` — max 0.5° per axis, any location globally |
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
uv run uvicorn main:app --host 0.0.0.0 --port 8080
```

Open [http://localhost:8080](http://localhost:8080) in your browser.

On first start the server fetches the Overture STAC catalog in the background (~0.5 s). The first query to any region takes 5–30 s while DuckDB reads parquet metadata; subsequent queries to the same region are faster (~5 s).

---

## Using the App

1. **Choose mode** — toggle at the top switches between **Sunrise** and **Sunset**.
2. **Select a date** — defaults to today.
3. **Pan and zoom** to the neighbourhood you want to search. The bbox display updates live and warns you if the area is too large (max 0.5° per side, ~55 km).
4. **Adjust the threshold** — controls how strictly a street must align with the sun direction. 15° is a good default; lower is stricter.
5. **Click the button** — DuckDB queries only the relevant Overture parquet files for the viewport, then filters by alignment server-side.
6. **Read the results:**
   - Coloured lines on the map = aligned streets (blue-purple → orange by score)
   - Click any highlighted street for its name, score, and bearing
   - **Compass rose** shows the exact sun direction and azimuth
   - Info panel shows event time (local timezone) and matched street count

---

## Dependencies

| Package | Purpose |
|---|---|
| `fastapi` | Web framework |
| `uvicorn` | ASGI server |
| `duckdb` | Query Overture Maps GeoParquet on S3 |
| `astral` | Sunrise/sunset time and solar azimuth |
| `numpy` | Vector arithmetic for cosine similarity |
| MapLibre GL JS 4 (CDN) | Interactive map and street rendering |
| OpenStreetMap (tile CDN) | Global basemap |
