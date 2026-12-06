"""
07_inspect_selected_problematic_settlements.py

Goal:
    Inspect problematic settlements from the GHSL/Nominatim pipeline.

    For selected settlements, the script:
        1. tries multiple Nominatim query variants;
        2. downloads the returned geometry;
        3. clips the local GHSL/GHS-POP raster to that geometry;
        4. counts cells above thresholds >=3, >=2, >=1, >0;
        5. writes CSV summaries;
        6. writes GeoJSON files that can be opened in QGIS.

Why:
    Some settlements had:
        - no Nominatim geometry,
        - NoDataInBounds during raster clipping,
        - suspiciously low GHSL cell count.

    This script helps decide whether the problem is:
        - Nominatim query/name matching,
        - wrong or too small geometry,
        - raster clipping issue,
        - genuinely tiny GHSL coverage.
"""

from __future__ import annotations

import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
import rioxarray
from shapely.geometry import shape, Point


# ============================================================
# LOCAL RUN CONFIG
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parents[1]

RASTER_PATH = PROJECT_ROOT / "data" / "raw_ghsl" / "Hungary.tif"

OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_problem_inspection"

CELL_THRESHOLDS = [3.0, 2.0, 1.0, 0.0]

# These are the currently known non-Budapest problematic cases.
"""PROBLEM_SETTLEMENTS = [
    {"settlement_name": "Budapest 1. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 2. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 3. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 4. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 5. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 6. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 7. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 8. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 9. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 10. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 11. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 12. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 13. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 14. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 15. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 16. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 17. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 18. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 19. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 20. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 21. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 22. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
    {"settlement_name": "Budapest 23. kerület", "county_name": "Budapest", "problem_note": "Budapest district geometry review"},
]"""

PROBLEM_SETTLEMENTS = [
    {
        "settlement_name": "Gyál",
        "county_name": "Pest",
        "problem_note": "Nominatim no geometry in county run",
    },
    {
        "settlement_name": "Felsőszenterzsébet",
        "county_name": "Zala",
        "problem_note": "Nominatim no geometry in county run",
    },
    {
        "settlement_name": "Semjénháza",
        "county_name": "Zala",
        "problem_note": "Nominatim no geometry in county run",
    },
    {
        "settlement_name": "Bocska",
        "county_name": "Zala",
        "problem_note": "Nominatim no geometry in county run",
    },
    {
        "settlement_name": "Torony",
        "county_name": "Vas",
        "problem_note": "NoDataInBounds / center fallback in county run",
    },
    {
        "settlement_name": "Nagykanizsa",
        "county_name": "Zala",
        "problem_note": "Suspiciously low cell count in county run",
    },
    {
        "settlement_name": "Körmend",
        "county_name": "Vas",
        "problem_note": "Suspiciously low cell count in county run",
    },
]

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"

NOMINATIM_HEADERS = {
    "User-Agent": "pansim-ghsl-problem-inspection/0.1"
}

REQUEST_TIMEOUT_SECONDS = 60
REQUEST_SLEEP_SECONDS = 1.2

def arabic_to_roman(number: int) -> str:
    values = [
        (10, "X"),
        (9, "IX"),
        (5, "V"),
        (4, "IV"),
        (1, "I"),
    ]

    result = ""
    remaining = number

    for value, symbol in values:
        while remaining >= value:
            result += symbol
            remaining -= value

    return result
# ============================================================
# QUERY GENERATION
# ============================================================
"""
def build_query_variants(settlement_name: str, county_name: str) -> list[str]:
    settlement_name = str(settlement_name).strip()
    county_name = str(county_name).strip()

    # Budapest district special handling.
    if county_name == "Budapest" and "kerület" in settlement_name:
        # Example: "Budapest 11. kerület" -> 11
        district_number_text = (
            settlement_name
            .replace("Budapest", "")
            .replace("kerület", "")
            .replace(".", "")
            .strip()
        )

        district_number = int(district_number_text)
        roman = arabic_to_roman(district_number)

        return [
            f"Budapest {district_number}. kerület, Hungary",
            f"Budapest {roman}. kerület, Hungary",
            f"Budapest {roman}. ker., Hungary",
            f"{roman}. kerület, Budapest, Hungary",
            f"{district_number}. kerület, Budapest, Hungary",
            f"Budapest District {district_number}, Hungary",
            f"District {district_number}, Budapest, Hungary",
            f"Budapest {district_number}. kerület, Magyarország",
            f"Budapest {roman}. kerület, Magyarország",
            f"{roman}. kerület, Budapest, Magyarország",
        ]

    # Existing non-Budapest logic.
    return [
        f"{settlement_name}, Hungary",
        f"{settlement_name}, {county_name}, Hungary",
        f"{settlement_name}, {county_name} vármegye, Hungary",
        f"{settlement_name} település, Hungary",
        f"{settlement_name} város, Hungary",
        f"{settlement_name} község, Hungary",
        f"{settlement_name}, Magyarország",
        f"{settlement_name}, {county_name}, Magyarország",
    ]"""

"""----------------------------------------------------------------------------------------
Build multiple Nominatim query variants.
The goal is to see whether another query returns a better geometry.
----------------------------------------------------------------------------------------"""

def build_query_variants(settlement_name: str, county_name: str) -> list[str]:
    settlement_name = str(settlement_name).strip()
    county_name = str(county_name).strip()

    variants = [
        f"{settlement_name}, Hungary",
        f"{settlement_name}, {county_name}, Hungary",
        f"{settlement_name}, {county_name} vármegye, Hungary",
        f"{settlement_name} település, Hungary",
        f"{settlement_name} város, Hungary",
        f"{settlement_name} község, Hungary",
        f"{settlement_name}, Magyarország",
        f"{settlement_name}, {county_name}, Magyarország",
        f"{settlement_name}, {county_name} megye, Hungary",
        f"{settlement_name}, {county_name} county, Hungary",
        f"{settlement_name}, {county_name} vármegye, Magyarország",
        f"{settlement_name} város, {county_name} megye, Hungary",
        f"{settlement_name} város, {county_name}, Hungary",
        f"{settlement_name}, {settlement_name}i járás, Hungary",
        f"{settlement_name}, {settlement_name}i járás, {county_name}, Hungary",
        f"{settlement_name} település, {county_name} megye, Hungary",
        f"{settlement_name}, {county_name} megye, Magyarország",
    ]

    # Remove duplicates while preserving order.
    seen = set()
    unique_variants = []

    for query in variants:
        key = query.casefold()
        if key not in seen:
            unique_variants.append(query)
            seen.add(key)

    return unique_variants


# ============================================================
# NOMINATIM
# ============================================================

def request_nominatim_geojson(query: str) -> dict | None:
    """
    Request one query from Nominatim.

    Returns:
        First GeoJSON feature dict, or None if no feature was found.
    """
    params = {
        "q": query,
        "format": "geojson",
        "polygon_geojson": 1,
        "limit": 10,
    }

    response = requests.get(
        NOMINATIM_URL,
        params=params,
        headers=NOMINATIM_HEADERS,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()

    data = response.json()
    features = data.get("features", [])

    time.sleep(REQUEST_SLEEP_SECONDS)

    if not features:
        return None

    polygon_features = []

    for feature in features:
        geom = shape(feature["geometry"])
        if geom.geom_type in ["Polygon", "MultiPolygon"]:
            polygon_features.append(feature)

    if polygon_features:
        return polygon_features[0]

    return features[0]


def feature_to_geodataframe(
    feature: dict,
    settlement_name: str,
    county_name: str,
    query: str,
    query_index: int,
) -> gpd.GeoDataFrame:
    """
    Convert one Nominatim feature to GeoDataFrame.
    """
    props = feature.get("properties", {})
    geometry = shape(feature["geometry"])

    return gpd.GeoDataFrame(
        {
            "settlement_name": [settlement_name],
            "county_name": [county_name],
            "query_index": [query_index],
            "query": [query],
            "nominatim_display_name": [props.get("display_name", "")],
            "nominatim_osm_type": [props.get("osm_type", "")],
            "nominatim_osm_id": [props.get("osm_id", "")],
            "nominatim_class": [props.get("class", "")],
            "nominatim_type": [props.get("type", "")],
            "geometry_type": [geometry.geom_type],
            "geometry": [geometry],
        },
        crs="EPSG:4326",
    )


# ============================================================
# RASTER INSPECTION
# ============================================================

def inspect_raster_clip(
    raster,
    geometry_gdf: gpd.GeoDataFrame,
) -> tuple[dict, gpd.GeoDataFrame]:
    """
    Clip GHSL raster to a Nominatim geometry and summarize cells.

    Returns:
        summary_dict
        cell_points_gdf
    """
    raster_crs = raster.rio.crs
    if raster_crs is None:
        raise ValueError("Raster has no CRS.")

    geometry_in_raster_crs = geometry_gdf.to_crs(raster_crs)

    clipped = raster.rio.clip(
        geometry_in_raster_crs.geometry.values,
        geometry_in_raster_crs.crs,
        drop=True,
    )

    if "band" in clipped.dims:
        clipped_2d = clipped.isel(band=0)
    else:
        clipped_2d = clipped

    values = clipped_2d.values
    x_coords = clipped_2d.coords["x"].values
    y_coords = clipped_2d.coords["y"].values

    finite_mask = np.isfinite(values)

    summary = {}

    for threshold in CELL_THRESHOLDS:
        if threshold == 0.0:
            mask = finite_mask & (values > 0)
            suffix = "gt_0"
        else:
            mask = finite_mask & (values >= threshold)
            suffix = f"ge_{int(threshold)}"

        cell_count = int(mask.sum())
        ghsl_sum = float(values[mask].sum()) if cell_count > 0 else 0.0

        summary[f"cell_count_{suffix}"] = cell_count
        summary[f"ghsl_sum_{suffix}"] = ghsl_sum

    # For visual output, save all positive cells as points.
    positive_mask = finite_mask & (values > 0)
    y_indices, x_indices = np.where(positive_mask)

    if len(y_indices) == 0:
        cell_points = gpd.GeoDataFrame(
            columns=[
                "settlement_name",
                "county_name",
                "query_index",
                "query",
                "grid_x_index",
                "grid_y_index",
                "longitude",
                "latitude",
                "ghsl_population",
                "geometry",
            ],
            geometry="geometry",
            crs="EPSG:4326",
        )
    else:
        xs = x_coords[x_indices]
        ys = y_coords[y_indices]
        pops = values[y_indices, x_indices].astype(float)

        # Raster is normally EPSG:4326 in our current Hungary.tif,
        # but this still keeps things safe.
        points_raster_crs = gpd.GeoDataFrame(
            {
                "grid_x_index": x_indices,
                "grid_y_index": y_indices,
                "longitude_raw": xs,
                "latitude_raw": ys,
                "ghsl_population": pops,
            },
            geometry=[Point(x, y) for x, y in zip(xs, ys)],
            crs=raster_crs,
        )

        points_wgs84 = points_raster_crs.to_crs("EPSG:4326")

        cell_points = points_wgs84.copy()
        cell_points["longitude"] = cell_points.geometry.x
        cell_points["latitude"] = cell_points.geometry.y

    return summary, cell_points


def make_suggested_action(row: dict) -> str:
    """
    Suggest a rough next step based on inspection results.
    """
    status = row.get("clip_status", "")
    cell_count_ge_3 = int(row.get("cell_count_ge_3", 0))
    cell_count_ge_1 = int(row.get("cell_count_ge_1", 0))
    agent_count_note = str(row.get("problem_note", ""))

    if status != "OK":
        return "CHECK_QUERY_OR_USE_CENTER_FALLBACK"

    if cell_count_ge_3 >= 20:
        return "LIKELY_USABLE_GEOMETRY"

    if cell_count_ge_1 >= 20:
        return "USABLE_WITH_LOWER_THRESHOLD"

    if "Suspiciously low cell count" in agent_count_note:
        return "GEOMETRY_PROBABLY_TOO_SMALL_REVIEW"

    if cell_count_ge_1 > 0:
        return "LOW_CELL_COUNT_REVIEW"

    return "NO_POSITIVE_CELLS_REVIEW"


# ============================================================
# MAIN
# ============================================================

def main() -> None:
    print("Inspect selected problematic GHSL/Nominatim cases")
    print("=================================================")
    print(f"Project root: {PROJECT_ROOT}")
    print(f"Raster path:  {RASTER_PATH}")
    print(f"Output dir:   {OUTPUT_DIR}")
    print("")

    if not RASTER_PATH.exists():
        raise FileNotFoundError(f"Raster not found: {RASTER_PATH}")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Loading GHSL raster...")
    raster = rioxarray.open_rasterio(RASTER_PATH, masked=True)
    print("Raster loaded.")
    print(f"Raster CRS:   {raster.rio.crs}")
    print(f"Raster shape: {raster.shape}")
    print("")

    summary_rows = []
    geometry_parts = []
    cell_point_parts = []

    for settlement in PROBLEM_SETTLEMENTS:
        settlement_name = settlement["settlement_name"]
        county_name = settlement["county_name"]
        problem_note = settlement["problem_note"]

        print("")
        print("=" * 80)
        print(f"Settlement: {settlement_name} ({county_name})")
        print(f"Problem:    {problem_note}")

        queries = build_query_variants(
            settlement_name=settlement_name,
            county_name=county_name,
        )

        for query_index, query in enumerate(queries, start=1):
            print("")
            print(f"Query {query_index}/{len(queries)}: {query}")

            base_row = {
                "settlement_name": settlement_name,
                "county_name": county_name,
                "problem_note": problem_note,
                "query_index": query_index,
                "query": query,
            }

            try:
                feature = request_nominatim_geojson(query)

                if feature is None:
                    row = {
                        **base_row,
                        "nominatim_status": "NO_FEATURE",
                        "clip_status": "NOT_ATTEMPTED",
                        "geometry_type": "",
                        "nominatim_display_name": "",
                        "cell_count_ge_3": 0,
                        "cell_count_ge_2": 0,
                        "cell_count_ge_1": 0,
                        "cell_count_gt_0": 0,
                        "ghsl_sum_ge_3": 0.0,
                        "ghsl_sum_ge_2": 0.0,
                        "ghsl_sum_ge_1": 0.0,
                        "ghsl_sum_gt_0": 0.0,
                        "suggested_action": "TRY_ALTERNATIVE_QUERY_OR_CENTER_FALLBACK",
                    }
                    summary_rows.append(row)
                    print("  Nominatim: no feature")
                    continue

                geometry_gdf = feature_to_geodataframe(
                    feature=feature,
                    settlement_name=settlement_name,
                    county_name=county_name,
                    query=query,
                    query_index=query_index,
                )

                geometry_parts.append(geometry_gdf)

                display_name = geometry_gdf["nominatim_display_name"].iloc[0]
                geometry_type = geometry_gdf["geometry_type"].iloc[0]

                print(f"  Nominatim display_name: {display_name}")
                print(f"  Geometry type: {geometry_type}")

                try:
                    raster_summary, cell_points = inspect_raster_clip(
                        raster=raster,
                        geometry_gdf=geometry_gdf,
                    )

                    row = {
                        **base_row,
                        "nominatim_status": "OK",
                        "clip_status": "OK",
                        "geometry_type": geometry_type,
                        "nominatim_display_name": display_name,
                        **raster_summary,
                    }

                    row["suggested_action"] = make_suggested_action(row)
                    summary_rows.append(row)

                    if not cell_points.empty:
                        cell_points["settlement_name"] = settlement_name
                        cell_points["county_name"] = county_name
                        cell_points["query_index"] = query_index
                        cell_points["query"] = query
                        cell_points["nominatim_display_name"] = display_name
                        cell_point_parts.append(cell_points)

                    print(
                        "  Clip OK | "
                        f"cells >=3: {raster_summary['cell_count_ge_3']}, "
                        f">=2: {raster_summary['cell_count_ge_2']}, "
                        f">=1: {raster_summary['cell_count_ge_1']}, "
                        f">0: {raster_summary['cell_count_gt_0']}"
                    )

                except Exception as clip_exc:
                    row = {
                        **base_row,
                        "nominatim_status": "OK",
                        "clip_status": f"ERROR: {type(clip_exc).__name__}: {clip_exc}",
                        "geometry_type": geometry_type,
                        "nominatim_display_name": display_name,
                        "cell_count_ge_3": 0,
                        "cell_count_ge_2": 0,
                        "cell_count_ge_1": 0,
                        "cell_count_gt_0": 0,
                        "ghsl_sum_ge_3": 0.0,
                        "ghsl_sum_ge_2": 0.0,
                        "ghsl_sum_ge_1": 0.0,
                        "ghsl_sum_gt_0": 0.0,
                        "suggested_action": "CLIP_FAILED_REVIEW_GEOMETRY",
                    }
                    summary_rows.append(row)

                    print(
                        f"  Clip ERROR: {type(clip_exc).__name__}: {clip_exc}"
                    )

            except Exception as request_exc:
                row = {
                    **base_row,
                    "nominatim_status": f"ERROR: {type(request_exc).__name__}: {request_exc}",
                    "clip_status": "NOT_ATTEMPTED",
                    "geometry_type": "",
                    "nominatim_display_name": "",
                    "cell_count_ge_3": 0,
                    "cell_count_ge_2": 0,
                    "cell_count_ge_1": 0,
                    "cell_count_gt_0": 0,
                    "ghsl_sum_ge_3": 0.0,
                    "ghsl_sum_ge_2": 0.0,
                    "ghsl_sum_ge_1": 0.0,
                    "ghsl_sum_gt_0": 0.0,
                    "suggested_action": "REQUEST_FAILED_RETRY_LATER",
                }
                summary_rows.append(row)

                print(
                    f"  Request ERROR: {type(request_exc).__name__}: {request_exc}"
                )

    summary = pd.DataFrame(summary_rows)

    summary_path = OUTPUT_DIR / "01_problematic_query_summary.csv"
    summary.to_csv(summary_path, index=False)

    if geometry_parts:
        geometries = pd.concat(geometry_parts, ignore_index=True)
        geometries_path = OUTPUT_DIR / "02_problematic_nominatim_geometries.geojson"
        geometries.to_file(geometries_path, driver="GeoJSON")
    else:
        geometries_path = None

    if cell_point_parts:
        cell_points_all = pd.concat(cell_point_parts, ignore_index=True)
        cell_points_path = OUTPUT_DIR / "03_problematic_ghsl_cell_points.geojson"
        cell_points_all.to_file(cell_points_path, driver="GeoJSON")
    else:
        cell_points_path = None

    # A compact "best query" view:
    # sort by useful cells first, then by GHSL sum.
    ok_summary = summary[summary["clip_status"] == "OK"].copy()

    if not ok_summary.empty:
        best_queries = (
            ok_summary
            .sort_values(
                by=[
                    "settlement_name",
                    "cell_count_ge_3",
                    "cell_count_ge_1",
                    "ghsl_sum_gt_0",
                ],
                ascending=[True, False, False, False],
            )
            .groupby("settlement_name", dropna=False)
            .head(1)
            .reset_index(drop=True)
        )
    else:
        best_queries = pd.DataFrame()

    best_queries_path = OUTPUT_DIR / "04_best_query_candidates.csv"
    best_queries.to_csv(best_queries_path, index=False)

    print("")
    print("Done.")
    print(f"Wrote: {summary_path}")

    if geometries_path is not None:
        print(f"Wrote: {geometries_path}")
    else:
        print("No geometries written.")

    if cell_points_path is not None:
        print(f"Wrote: {cell_points_path}")
    else:
        print("No cell points written.")

    print(f"Wrote: {best_queries_path}")

    print("")
    print("Best query candidates:")
    if not best_queries.empty:
        cols = [
            "settlement_name",
            "county_name",
            "query",
            "cell_count_ge_3",
            "cell_count_ge_2",
            "cell_count_ge_1",
            "cell_count_gt_0",
            "suggested_action",
            "nominatim_display_name",
        ]
        print(best_queries[cols].to_string(index=False))
    else:
        print("No successful clipped queries found.")


if __name__ == "__main__":
    main()