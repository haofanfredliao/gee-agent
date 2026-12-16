"""Reductions over a continuous raster and a categorical raster."""

import ee


def grouped_mean_counts(values, classes, geometry, *, scale, crs=None, paired=False):
    """Return Earth Engine groups with explicit grid and mask semantics.

    Paired mode preserves the historic weighting of versioned course results.
    General reductions keep the mean and centroid-based count independent.
    """
    image = values.rename("value").addBands(classes.rename("code").toInt())
    grid = {"scale": scale}
    if crs is not None:
        grid["crs"] = crs

    def reduce(reducer):
        return image.reduceRegion(
            reducer=reducer.group(groupField=1, groupName="code"), geometry=geometry,
            maxPixels=30_000_000, tileScale=4, **grid,
        ).get("groups", [])

    if paired:
        return {"paired": reduce(ee.Reducer.mean().combine(ee.Reducer.count(), sharedInputs=True))}
    return {"means": reduce(ee.Reducer.mean()), "counts": reduce(ee.Reducer.count())}


def rows_from_groups(groups):
    if "paired" in groups:
        return sorted(groups["paired"], key=lambda row: int(row["code"]))
    counts = {row["code"]: row["count"] for row in groups["counts"]}
    means = {row["code"]: row["mean"] for row in groups["means"]}
    return [{"code": code, "mean": means.get(code), "count": counts.get(code, 0)}
            for code in sorted(counts.keys() | means.keys())]
