"""Read-only probes for the Lab 2 course assets and DeepSeek API."""

import argparse
import os
import sys

import ee
import httpx

from backend.app.core.config import GEE_PROJECT_ID


def check_gee() -> None:
    if not GEE_PROJECT_ID:
        raise RuntimeError("GEE_PROJECT_ID is missing")
    ee.Initialize(project=GEE_PROJECT_ID)
    ee.data.setDeadline(25_000)
    districts = ee.FeatureCollection("projects/ee-hku-geog7310/assets/Hong_Kong_District_Boundary")
    land_use = ee.Image("projects/ee-hku-geog7310/assets/LUM_end2021_mode")
    scenes = (ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED")
              .filterBounds(districts.geometry()).filterDate("2021-01-01", "2022-01-01")
              .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 20)))
    result = ee.Dictionary({
        "district_count": districts.size(), "district_example": districts.first().toDictionary(),
        "land_use_bands": land_use.bandNames(), "land_use_scale": land_use.projection().nominalScale(),
        "scenes": scenes.size(), "cloud_range": scenes.aggregate_stats("CLOUDY_PIXEL_PERCENTAGE"),
    }).getInfo()
    print("Earth Engine:", result)


def check_deepseek() -> None:
    key = os.getenv("DEEPSEEK_API_KEY") or os.getenv("DS_API_KEY")
    if not key:
        raise RuntimeError("DEEPSEEK_API_KEY or DS_API_KEY is missing")
    response = httpx.post(
        "https://api.deepseek.com/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "deepseek-flash", "messages": [{"role": "user", "content": "Reply with OK."}],
              "thinking": {"type": "disabled"}, "max_tokens": 12},
        timeout=20,
    )
    response.raise_for_status()
    result = response.json()
    print("DeepSeek:", result["model"], result.get("usage"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", choices=["gee", "deepseek", "all"], default="all", nargs="?")
    args = parser.parse_args()
    failed = False
    for name, check in [("gee", check_gee), ("deepseek", check_deepseek)]:
        if args.service not in (name, "all"):
            continue
        try:
            check()
        except Exception as exc:
            failed = True
            print(f"{name}: {type(exc).__name__}: {exc}", file=sys.stderr)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
