"""Small, bounded COG windows for dated terminal imagery."""
from __future__ import annotations

import io

import httpx
import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import Resampling
from rasterio.windows import from_bounds
from rasterio.warp import transform_bounds

from app.geospatial.catalogue import EARTH_SEARCH


def _find_asset(item_id: str, asset_key: str) -> str:
    response = httpx.get(
        f"{EARTH_SEARCH}/collections/sentinel-2-l2a/items/{item_id}", timeout=20
    )
    response.raise_for_status()
    asset = response.json().get("assets", {}).get(asset_key)
    href = asset.get("href") if isinstance(asset, dict) else None
    if not isinstance(href, str) or not href.startswith("https://"):
        raise RuntimeError(f"Asset {asset_key!r} is not anonymously readable")
    return href


def render_scene(item_id: str, asset_key: str, bbox: tuple[float, float, float, float], width: int, height: int) -> bytes:
    href = _find_asset(item_id, asset_key)
    try:
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_MERGE_CONSECUTIVE_RANGES="YES"):
            with rasterio.open(href) as source:
                bounds = transform_bounds("EPSG:4326", source.crs, *bbox, densify_pts=21)
                window = from_bounds(*bounds, transform=source.transform)
                window = window.round_offsets().round_lengths()
                if window.width <= 0 or window.height <= 0:
                    raise RuntimeError("Scene does not overlap this place")
                array = source.read(
                    out_shape=(min(source.count, 3), height, width),
                    window=window,
                    resampling=Resampling.nearest if asset_key == "scl" else Resampling.bilinear,
                    boundless=True,
                    fill_value=0,
                )
    except (rasterio.errors.RasterioIOError, ValueError) as exc:
        raise RuntimeError("Scene pixels are unavailable") from exc
    if asset_key == "scl":
        palette = np.array([
            [0, 0, 0],
            [255, 0, 0],
            [70, 70, 70],
            [100, 60, 20],
            [0, 150, 0],
            [180, 150, 80],
            [0, 0, 160],
            [160, 160, 160],
            [210, 210, 210],
            [245, 245, 245],
            [190, 220, 255],
            [255, 255, 255],
        ], dtype=np.uint8)
        classes = np.clip(array[0].astype(np.int16), 0, len(palette) - 1)
        rgb = palette[classes]
    else:
        if array.shape[0] == 1:
            array = np.repeat(array, 3, axis=0)
        elif array.shape[0] == 2:
            array = np.concatenate([array, array[:1]], axis=0)
        rgb = np.moveaxis(array[:3], 0, -1)
        if np.issubdtype(rgb.dtype, np.integer):
            info = np.iinfo(rgb.dtype)
            rgb = np.clip((rgb.astype(np.float32) - info.min) / max(info.max - info.min, 1) * 255, 0, 255).astype(np.uint8)
        else:
            rgb = np.clip(rgb * 255, 0, 255).astype(np.uint8)
    output = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(output, format="JPEG", quality=88, optimize=True)
    return output.getvalue()
