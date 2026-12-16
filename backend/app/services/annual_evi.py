"""Versioned Hong Kong annual EVI image recipes and scene selection."""

import ee

from backend.app.core.errors import WorkflowError
from backend.app.models.lab2 import AnnualEviProduct, AnnualEviSpec

DATASET = "COPERNICUS/S2_SR_HARMONIZED"
DISTRICT_ASSET = "projects/ee-hku-geog7310/assets/Hong_Kong_District_Boundary"
LAND_USE_ASSET = "projects/ee-hku-geog7310/assets/LUM_end2021_mode"
RECIPE = "lab2-course-2021-v2"
SCL_RECIPE = "lab2-evi-v1"

def _districts() -> ee.FeatureCollection:
    return ee.FeatureCollection(DISTRICT_ASSET)


def _scenes(spec: AnnualEviSpec) -> ee.ImageCollection:
    return (ee.ImageCollection(DATASET)
            .filterBounds(_districts().geometry())
            .filterDate(f"{spec.year}-01-01", f"{spec.year + 1}-01-01")
            .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", spec.max_scene_cloud)))


def _scl_scene_evi(image: ee.Image) -> ee.Image:
    scl = image.select("SCL")
    valid = scl.remap([0, 1, 3, 8, 9, 10, 11], [0] * 7, 1)
    nir = image.select("B8").multiply(0.0001)
    red = image.select("B4").multiply(0.0001)
    blue = image.select("B2").multiply(0.0001)
    denominator = nir.add(red.multiply(6)).subtract(blue.multiply(7.5)).add(1)
    return (nir.subtract(red).multiply(2.5).divide(denominator)
            .updateMask(valid.And(denominator.abs().gt(1e-6))).rename("EVI"))


def _course_scene_evi(image: ee.Image) -> ee.Image:
    qa = image.select("QA60")
    clear = qa.bitwiseAnd(1 << 10).eq(0).And(qa.bitwiseAnd(1 << 11).eq(0))
    reflectance = image.updateMask(clear).divide(10_000)
    return reflectance.expression("2.5 * ((NIR - RED) / (NIR + 6 * RED - 7.5 * BLUE + 1))", {
        "NIR": reflectance.select("B8"), "RED": reflectance.select("B4"), "BLUE": reflectance.select("B2"),
    }).rename("EVI")


def _annual_image(product: AnnualEviProduct) -> ee.Image:
    if product.recipe not in (RECIPE, SCL_RECIPE):
        raise WorkflowError("unknown_recipe", "This product uses an unsupported EVI recipe version.", 409)
    scenes = ee.ImageCollection(DATASET).filter(ee.Filter.inList("system:index", product.scene_ids))
    if product.recipe == RECIPE:
        return scenes.map(_course_scene_evi).median().clip(_districts())
    return scenes.map(_scl_scene_evi).median().clipToCollection(_districts())
