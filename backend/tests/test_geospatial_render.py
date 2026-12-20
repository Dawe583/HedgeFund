import io

import numpy as np
import rasterio
from affine import Affine
from PIL import Image

from app.geospatial import render


def memory_raster(monkeypatch, array, transform):
    count = array.shape[0]
    memfile = rasterio.MemoryFile()
    with memfile.open(
        driver="GTiff",
        width=array.shape[2],
        height=array.shape[1],
        count=count,
        dtype=array.dtype,
        crs="EPSG:4326",
        transform=transform,
    ) as dataset:
        dataset.write(array)
    monkeypatch.setattr(render, "_find_asset", lambda item_id, asset_key: memfile.name)
    return memfile


def test_partial_scene_coverage_is_not_stretched(monkeypatch):
    array = np.full((3, 10, 10), 100, dtype=np.uint8)
    memfile = memory_raster(monkeypatch, array, Affine(0.01, 0, 4.4, 0, -0.01, 51.95))

    payload = render.render_scene("scene", "visual", (4.3, 51.8, 4.6, 52.0), 30, 20)
    image = Image.open(io.BytesIO(payload)).convert("RGB")

    memfile.close()
    assert image.getpixel((0, 0)) == (0, 0, 0)
    assert image.getpixel((15, 10))[0] > 80


def test_scene_classification_uses_nearest_classes_and_palette(monkeypatch):
    array = np.full((1, 10, 10), 4, dtype=np.uint8)
    array[:, :, 5:] = 6
    memfile = memory_raster(monkeypatch, array, Affine(0.01, 0, 4.3, 0, -0.01, 52.0))

    payload = render.render_scene("scene", "scl", (4.3, 51.8, 4.6, 52.0), 30, 20)
    image = Image.open(io.BytesIO(payload)).convert("RGB")

    memfile.close()
    left = image.getpixel((2, 5))
    right = image.getpixel((7, 5))
    assert left[1] > 100 and left[0] < 80
    assert right[2] > 100 and right[0] < 80
