"""Archived ranking benchmark. The workbench does not inject these fixtures into planning."""

from dataclasses import dataclass
from functools import lru_cache
import re

from backend.app.core.config import _project_root


@dataclass(frozen=True)
class Recipe:
    source: str
    goals: frozenset[str]
    pattern: str


RECIPES = (
    Recipe("10_modis_ndvi_time_series_summary.txt", frozenset({"series", "regions", "vegetation"}),
           "Build a dated raster per requested period, then summarize each region at the dataset scale. Preserve physical value scaling."),
    Recipe("04_srtm_elevation_slope_stats.txt", frozenset({"terrain", "regions"}),
           "For terrain, select the elevation raster, derive slope if requested, then reduce by region at the requested scale."),
    Recipe("02_landsat8_ndwi_water_mask_summary.txt", frozenset({"water", "regions"}),
           "Put green and near-infrared on the same scale, then derive McFeeters NDWI. Report the requested regional reduction."),
    Recipe("few_shot_validation_error_matrix.txt", frozenset({"classification", "validation", "samples"}),
           "Keep existing train and validation labels separate. Sample numeric predictors, fit with training only, and assess held-out predictions."),
    Recipe("few_shot_sentinel2_cloudless_mosaic.txt", frozenset({"composite"}),
           "Apply the collection's documented clear-pixel mask before aggregating reflectance. Specify dates and bands explicitly."),
    Recipe("few_shot_sentinel2_ndvi.txt", frozenset({"vegetation", "composite", "regions"}),
           "Derive NDVI from harmonized red and near-infrared reflectance when an NDVI band is not present. Use the requested region."),
)
GOAL_TERMS = {
    "series": r"多[年期]|逐年|各年|各期|年度|时序|变化|yearly|trend|time series|per year|annual|20\d\d.{0,5}20\d\d",
    "terrain": r"地形|高程|海拔|坡度|elevation|slope|terrain|\bdem\b",
    "regions": r"分区|分区域|各区|区域|矩形|边界|均值|平均|最低|最高|bounding box|region|mean|minim|maxim",
    "water": r"水体|ndwi|mndwi|mcfeeters|water",
    "vegetation": r"植被|绿度|ndvi|evi|vegetation|greenness",
    "classification": r"分类|随机森林|random forest|\brf\b|classif",
    "validation": r"精度|验证|混淆|留出|validat|accuracy|confusion",
    "samples": r"样本|样点|采样|标签点|训练点|samples?|labelled|labeled",
    "composite": r"合成|去云|无云|中值|反射率|mosaic|composite|cloud.mask|median",
}


@lru_cache(maxsize=len(RECIPES))
def _example_terms(source: str) -> set[str]:
    path = _project_root() / "gee_rag_data" / source
    if not path.is_file():
        return set()
    terms = re.findall(r"[a-z][a-z0-9_./-]{2,}", path.read_text(encoding="utf-8").casefold())
    return set(terms)


def retrieve_recipes(message: str, *, limit: int = 2, goal_weight: int = 5) -> list[Recipe]:
    """Rank by task shape with dataset and other English terms as a smaller signal."""
    normalized = message.casefold()
    goals = {goal for goal, pattern in GOAL_TERMS.items() if re.search(pattern, normalized)}
    terms = set(re.findall(r"[a-z][a-z0-9_./-]{2,}", normalized))
    ranked = []
    for recipe in RECIPES:
        goal_hits = len(recipe.goals & goals)
        text_hits = len(_example_terms(recipe.source) & terms)
        ranked.append((goal_weight * goal_hits + min(text_hits, 4), recipe))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [recipe for score, recipe in ranked[:limit] if score]
