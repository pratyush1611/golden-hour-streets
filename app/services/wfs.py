import asyncio

import httpx

WFS_URL = "https://service.pdok.nl/rws/nwbwegen/wfs/v1_0"
MAX_FEATURES = 1000   # per tile; increased from 500
TILE_SIZE_DEG = 0.05  # ~3-4 km per side — keeps each tile safely under the cap
MAX_CONCURRENT = 8    # parallel requests to PDOK


def _make_tiles(
    minlon: float, minlat: float, maxlon: float, maxlat: float
) -> list[tuple[float, float, float, float]]:
    """Split bbox into TILE_SIZE_DEG × TILE_SIZE_DEG tiles."""
    tiles = []
    lon = minlon
    while lon < maxlon:
        lat = minlat
        while lat < maxlat:
            tiles.append((
                lon,
                lat,
                min(lon + TILE_SIZE_DEG, maxlon),
                min(lat + TILE_SIZE_DEG, maxlat),
            ))
            lat += TILE_SIZE_DEG
        lon += TILE_SIZE_DEG
    return tiles


async def _fetch_tile(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    minlon: float, minlat: float, maxlon: float, maxlat: float,
) -> dict:
    """Fetch a single tile. Returns the raw GeoJSON dict."""
    # WFS 2.0 + EPSG:4326 uses lat/lon axis order: miny,minx,maxy,maxx
    bbox_str = f"{minlat},{minlon},{maxlat},{maxlon},EPSG:4326"
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeName": "nwbwegen:wegvakken",
        "outputFormat": "application/json",
        "srsName": "EPSG:4326",
        "bbox": bbox_str,
        "count": MAX_FEATURES,
    }
    async with sem:
        response = await client.get(WFS_URL, params=params)
        response.raise_for_status()
        return response.json()


async def fetch_streets(
    minlon: float, minlat: float, maxlon: float, maxlat: float
) -> dict:
    """
    Fetches wegvakken for the bbox by splitting into tiles and firing requests
    concurrently. Deduplicates features by wvkId across tiles.

    Returns a dict with:
        features         — deduplicated GeoJSON features
        tile_count       — number of tiles queried
        truncated_tiles  — tiles that hit MAX_FEATURES (may be missing streets)
        failed_tiles     — tiles that errored (network / HTTP)
    """
    tiles = _make_tiles(minlon, minlat, maxlon, maxlat)
    sem = asyncio.Semaphore(MAX_CONCURRENT)

    async with httpx.AsyncClient(timeout=30.0) as client:
        results = await asyncio.gather(
            *[_fetch_tile(client, sem, *tile) for tile in tiles],
            return_exceptions=True,
        )

    features: dict[float, dict] = {}  # wvkId → feature (deduplication)
    truncated_tiles = 0
    failed_tiles = 0

    for result in results:
        if isinstance(result, Exception):
            failed_tiles += 1
            continue
        tile_features = result.get("features", [])
        if len(tile_features) >= MAX_FEATURES:
            truncated_tiles += 1
        for feature in tile_features:
            wvk_id = feature.get("properties", {}).get("wvkId")
            if wvk_id is not None and wvk_id not in features:
                features[wvk_id] = feature

    return {
        "type": "FeatureCollection",
        "features": list(features.values()),
        "tile_count": len(tiles),
        "truncated_tiles": truncated_tiles,
        "failed_tiles": failed_tiles,
    }
