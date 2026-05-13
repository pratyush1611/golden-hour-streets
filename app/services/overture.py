import asyncio
import functools
import json
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

import duckdb

OVERTURE_RELEASE = "2026-04-15.0"
_STAC_COLLECTION_URL = (
    f"https://stac.overturemaps.org/{OVERTURE_RELEASE}"
    "/transportation/segment/collection.json"
)
# Fallback glob used before STAC index is ready
_S3_GLOB = (
    f"s3://overturemaps-us-west-2/release/{OVERTURE_RELEASE}"
    "/theme=transportation/type=segment/*.parquet"
)
# Safety cap — in practice the bbox filter bounds results well below this.
# No hard LIMIT is applied in the SQL so spatially-sorted parquet data doesn't
# return roads from only one corner of the viewport (which a low LIMIT would cause).
MAX_FEATURES = 100_000

# Spatial index: list of (xmin, ymin, xmax, ymax, s3_path)
_stac_index: list[tuple[float, float, float, float, str]] = []
_stac_ready = False

_conn: duckdb.DuckDBPyConnection | None = None
_conn_lock = threading.Lock()


def _get_conn() -> duckdb.DuckDBPyConnection:
    """Return the shared DuckDB connection, initialising it on first call."""
    global _conn
    if _conn is None:
        conn = duckdb.connect()
        conn.execute("INSTALL httpfs; LOAD httpfs;")
        conn.execute("INSTALL spatial; LOAD spatial;")
        conn.execute("SET s3_region = 'us-west-2';")
        _conn = conn
    return _conn


def _fetch_json(url: str) -> dict | None:
    """Fetch and parse a JSON URL, returning None on any error."""
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            return json.loads(r.read())
    except Exception:
        return None


async def load_stac_index() -> None:
    """Fetch all 128 STAC items concurrently and build an in-memory spatial index.

    After this completes, _stac_ready is True and every query is routed to only
    the 1-5 parquet files that actually cover the requested bbox, reducing
    cold-start time from ~2 minutes to ~10-30 seconds.
    """
    global _stac_index, _stac_ready

    loop = asyncio.get_running_loop()
    collection = await loop.run_in_executor(None, _fetch_json, _STAC_COLLECTION_URL)
    if not collection:
        return

    item_hrefs = [
        urljoin(_STAC_COLLECTION_URL, link["href"])
        for link in collection.get("links", [])
        if link.get("rel") == "item"
    ]

    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = [loop.run_in_executor(executor, _fetch_json, url) for url in item_hrefs]
        items = await asyncio.gather(*futures)

    index = []
    for item in items:
        if not item:
            continue
        bbox = item.get("bbox")
        s3_path = (
            item.get("assets", {})
                .get("aws", {})
                .get("alternate", {})
                .get("s3", {})
                .get("href")
        )
        if bbox and s3_path and len(bbox) == 4:
            index.append((bbox[0], bbox[1], bbox[2], bbox[3], s3_path))

    if index:
        _stac_index = index
        _stac_ready = True


def _files_for_bbox(minlon: float, minlat: float, maxlon: float, maxlat: float) -> list[str]:
    """Return S3 paths whose STAC bbox intersects the query bbox."""
    return [
        s3_path
        for (xmin, ymin, xmax, ymax, s3_path) in _stac_index
        if xmin <= maxlon and xmax >= minlon and ymin <= maxlat and ymax >= minlat
    ]


def _query_streets(minlon: float, minlat: float, maxlon: float, maxlat: float) -> dict:
    """Query Overture Maps transportation segments for a bounding box.

    Uses the STAC spatial index when ready to scan only the relevant parquet
    files. Falls back to a full glob scan if the index has not loaded yet.

    Args:
        minlon: Western longitude bound.
        minlat: Southern latitude bound.
        maxlon: Eastern longitude bound.
        maxlat: Northern latitude bound.

    Returns:
        GeoJSON FeatureCollection dict with street features and query metadata.
    """
    if _stac_ready:
        files = _files_for_bbox(minlon, minlat, maxlon, maxlat)
        if not files:
            return {
                "type": "FeatureCollection",
                "features": [],
                "tile_count": 0,
                "truncated_tiles": 0,
                "failed_tiles": 0,
            }
        # DuckDB list literal requires single-quoted strings
        source = "[" + ", ".join(f"'{f}'" for f in files) + "]"
        file_count = len(files)
    else:
        source = f"'{_S3_GLOB}'"
        file_count = 1

    with _conn_lock:
        conn = _get_conn()
        rows = conn.execute(
            f"""
            SELECT
                id,
                names."primary"          AS street_name,
                ST_AsGeoJSON(geometry)   AS geom_json
            FROM read_parquet({source})
            WHERE bbox.xmin <= ?  AND bbox.xmax >= ?
              AND bbox.ymin <= ?  AND bbox.ymax >= ?
              AND subtype = 'road'
              AND class NOT IN ('motorway', 'motorway_link', 'trunk', 'trunk_link')
            """,
            [maxlon, minlon, maxlat, minlat],
        ).fetchall()

    features = [
        {
            "type": "Feature",
            "id": row[0],
            "geometry": json.loads(row[2]),
            "properties": {"streetName": row[1] or ""},
        }
        for row in rows
        if row[2]
    ]
    return {
        "type": "FeatureCollection",
        "features": features,
        "tile_count": file_count,
        "truncated_tiles": 1 if len(features) >= MAX_FEATURES else 0,
        "failed_tiles": 0,
    }


async def fetch_streets(
    minlon: float, minlat: float, maxlon: float, maxlat: float
) -> dict:
    """Async wrapper: fetch road segments from Overture Maps for the given bounding box.

    Args:
        minlon: Western longitude bound.
        minlat: Southern latitude bound.
        maxlon: Eastern longitude bound.
        maxlat: Northern latitude bound.

    Returns:
        GeoJSON FeatureCollection dict with street features and query metadata.
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        functools.partial(_query_streets, minlon, minlat, maxlon, maxlat),
    )
