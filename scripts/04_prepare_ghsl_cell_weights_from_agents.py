"""
04_prepare_ghsl_cell_weights_from_agents.py

Goal:
    Prototype GHSL/GHS-POP cell weight calculation for selected settlements.

What this script does:
    1. Reads the current agent list in chunks.
    2. Counts agents, dwellings and households for selected settlements.
    3. Loads the GHSL/GHS-POP raster.
    4. Gets settlement geometry from Nominatim.
    5. Clips the raster to the settlement.
    6. Keeps cells with population >= threshold.
    7. Computes cell_weight = ghsl_population / settlement_ghsl_population.
    8. Writes a cell-level CSV.

Important:
    This script does NOT assign individual dwelling_id values to cells yet.
    It only prepares the cell weight table.
"""

from __future__ import annotations

import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
import rioxarray
from shapely.geometry import shape


# ============================================================
# LOCAL RUN CONFIG
# ============================================================
PROJECT_ROOT = Path(__file__).resolve().parents[1]

AGENTS_CSV = PROJECT_ROOT / "data" / "raw_agents" / "144_agents_with_refined_health_status.csv"
RASTER_PATH = PROJECT_ROOT / "data" / "raw_ghsl" / "Hungary.tif"
OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_budapest"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_bacs_kiskun"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_baranya"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_bekes"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_borsod_abauj_zemplen"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_csongrad_csanad"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_fejer"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_gyor_moson_sopron"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_hajdu_bihar"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_heves"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_jasz_nagykun_szolnok"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_komarom_esztergom"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_nograd"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_pest"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_somogy"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_szabolcs_szatmar_bereg"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_tolna"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_vas"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_veszprem"
#OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_zala"

# Elsőre csak egy települést futtass.
#RUN_MODE = "county"
RUN_MODE = "budapest"
TEST_SETTLEMENTS = ["Mohács"]
#TEST_COUNTIES = ["Bács-Kiskun"]
#TEST_COUNTIES = ["Baranya"]
#TEST_COUNTIES = ["Békés"]
#TEST_COUNTIES = ["Borsod-Abaúj-Zemplén"]
#TEST_COUNTIES = ["Csongrád-Csanád"]
#TEST_COUNTIES = ["Fejér"]
#TEST_COUNTIES = ["Győr-Moson-Sopron"]
#TEST_COUNTIES = ["Hajdú-Bihar"]
#TEST_COUNTIES = ["Heves"]
#TEST_COUNTIES = ["Jász-Nagykun-Szolnok"]
#TEST_COUNTIES = ["Komárom-Esztergom"]
#TEST_COUNTIES = ["Nógrád"]
#TEST_COUNTIES = ["Pest"]
#TEST_COUNTIES = ["Somogy"]
#TEST_COUNTIES = ["Szabolcs-Szatmár-Bereg"]
#TEST_COUNTIES = ["Tolna"]
#TEST_COUNTIES = ["Vas"]
#TEST_COUNTIES = ["Veszprém"]
#TEST_COUNTIES = ["Zala"]
TEST_COUNTIES = ["Budapest"]
# TEST_SETTLEMENTS = ["Szeged"]
# TEST_SETTLEMENTS = ["Pécs"]

CELL_POPULATION_THRESHOLDS = [3.0, 2.0, 1.0]
USE_SETTLEMENT_CENTER_FALLBACK = True

CHUNKSIZE = 500_000

AGENT_COLUMNS = [
    "agent_id",
    "dwelling_id",
    "household_id",
    "settlement_ksh_code",
    "settlement_name",
    "county_name",
    "settlement_type",
]

MANUAL_NOMINATIM_QUERY_OVERRIDES = {
    "Torony": "Torony, Vas, Hungary",
    "Nagykanizsa": "Nagykanizsa, Hungary",
    "Gyál": "Gyál, Hungary",
    "Bocska": "Bocska, Hungary",
    "Semjénháza": "Semjénháza, Hungary",
    "Felsőszenterzsébet": "Felsőszenterzsébet, Hungary",
    "Körmend": "Körmend, Hungary",
}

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
# AGENT SUMMARY
# ============================================================

def summarize_selected_settlements() -> pd.DataFrame:
    """
    Count agents, unique dwellings and unique households for the selected run mode.

    RUN_MODE options:
        "settlement" -> use TEST_SETTLEMENTS
        "county"     -> use TEST_COUNTIES
    """
    rows = []

    print("Reading agent list in chunks...")
    print(f"Run mode: {RUN_MODE}")

    if RUN_MODE == "settlement":
        wanted_names = {name.casefold() for name in TEST_SETTLEMENTS}
        print(f"Selected settlements: {TEST_SETTLEMENTS}")

    elif RUN_MODE == "county":
        wanted_counties = {county.casefold() for county in TEST_COUNTIES}
        print(f"Selected counties: {TEST_COUNTIES}")

    elif RUN_MODE == "budapest":
        wanted_counties = {"budapest"}
        print("Selected area: Budapest districts")

    else:
        raise ValueError(
            f"Unknown RUN_MODE: {RUN_MODE}. Use 'settlement', 'county' or 'budapest'."
        )

    for i, chunk in enumerate(
        pd.read_csv(
            AGENTS_CSV,
            usecols=lambda col: col in AGENT_COLUMNS,
            chunksize=CHUNKSIZE,
            low_memory=False,
        ),
        start=1,
    ):
        missing_cols = [col for col in AGENT_COLUMNS if col not in chunk.columns]
        if missing_cols:
            raise ValueError(f"Missing required columns from agent CSV: {missing_cols}")

        chunk["settlement_name_str"] = chunk["settlement_name"].astype(str)
        chunk["county_name_str"] = chunk["county_name"].astype(str)

        if RUN_MODE == "settlement":
            selected = chunk[
                chunk["settlement_name_str"].str.casefold().isin(wanted_names)
            ].copy()

        elif RUN_MODE == "county":
            selected = chunk[
                chunk["county_name_str"].str.casefold().isin(wanted_counties)
            ].copy()

        elif RUN_MODE == "budapest":
            selected = chunk[
                chunk["county_name_str"].str.casefold().isin(wanted_counties)
            ].copy()

        else:
            raise ValueError(
                f"Unknown RUN_MODE: {RUN_MODE}. Use 'settlement', 'county' or 'budapest'."
            )

        if not selected.empty:
            rows.append(
                selected[
                    [
                        "agent_id",
                        "dwelling_id",
                        "household_id",
                        "settlement_ksh_code",
                        "settlement_name",
                        "county_name",
                        "settlement_type",
                    ]
                ]
            )

        print(f"  processed chunk {i}, selected rows so far: {sum(len(r) for r in rows)}")

    if not rows:
        if RUN_MODE == "settlement":
            raise ValueError(
                f"No agents found for selected settlements: {TEST_SETTLEMENTS}. "
                "Check spelling/accent in TEST_SETTLEMENTS."
            )

        if RUN_MODE == "county":
            raise ValueError(
                f"No agents found for selected counties: {TEST_COUNTIES}. "
                "Check spelling/accent in TEST_COUNTIES."
            )

    selected_agents = pd.concat(rows, ignore_index=True)

    group_cols = [
        "settlement_ksh_code",
        "settlement_name",
        "county_name",
        "settlement_type",
    ]

    summary = (
        selected_agents
        .groupby(group_cols, dropna=False)
        .agg(
            agent_count=("agent_id", "count"),
            dwelling_count=("dwelling_id", "nunique"),
            household_count=("household_id", "nunique"),
        )
        .reset_index()
    )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    summary_path = OUTPUT_DIR / "00_agent_dwelling_counts_by_settlement.csv"
    summary.to_csv(summary_path, index=False)

    print(f"Wrote settlement summary: {summary_path}")
    print(f"Selected settlement count: {len(summary)}")
    print(f"Selected agent count: {summary['agent_count'].sum()}")
    return summary

# ============================================================
# GEOMETRY
# ============================================================
def build_nominatim_query(settlement_name: str) -> str:
    """
    Build a Nominatim query.

    Normal settlements:
        Mohács -> Mohács, Hungary

    Budapest districts:
        Budapest 01. ker. -> Budapest I. kerület, Hungary
        Budapest 13. ker. -> Budapest XIII. kerület, Hungary
    """
    name = str(settlement_name).strip()
    if name in MANUAL_NOMINATIM_QUERY_OVERRIDES:
        return MANUAL_NOMINATIM_QUERY_OVERRIDES[name]

    # Budapest district special handling.
    # Examples:
    #   "Budapest 01. ker."     -> "I. kerület, Budapest, Hungary"
    #   "Budapest 1. kerület"   -> "I. kerület, Budapest, Hungary"
    #   "Budapest 11. ker."     -> "XI. kerület, Budapest, Hungary"
    if name.startswith("Budapest") and ("kerület" in name or "ker." in name):
        district_number_text = (
            name
            .replace("Budapest", "")
            .replace("kerület", "")
            .replace("ker.", "")
            .replace(".", "")
            .strip()
        )

        district_number = int(district_number_text)
        roman = arabic_to_roman(district_number)

        return f"{roman}. kerület, Budapest, Hungary"

    return f"{name}, Hungary"

def get_geometry_from_nominatim(settlement_name: str) -> gpd.GeoDataFrame:
    """
    Get settlement polygon from Nominatim.

    Uses retry logic because Nominatim / network connection can sometimes fail.
    """
    query = build_nominatim_query(settlement_name)
    print(f"Requesting geometry from Nominatim: {settlement_name} -> {query}")

    url = "https://nominatim.openstreetmap.org/search"

    params = {
        "q": query,
        "format": "geojson",
        "polygon_geojson": 1,
        "limit": 10,
    }

    headers = {
        "User-Agent": "pansim-ghsl-residence-assignment-prototype/0.1"
    }

    max_attempts = 3
    wait_seconds_between_attempts = 5

    last_exception = None

    for attempt in range(1, max_attempts + 1):
        try:
            print(f"  Nominatim attempt {attempt}/{max_attempts}")

            response = requests.get(
                url,
                params=params,
                headers=headers,
                timeout=60,
            )
            response.raise_for_status()

            data = response.json()
            features = data.get("features", [])

            # Be polite with Nominatim.
            time.sleep(1.2)

            if not features:
                raise ValueError(
                    f"Nominatim returned no geometry for: {settlement_name}"
                )

            selected_feature = None

            for feature in features:
                candidate_geometry = shape(feature["geometry"])

                if candidate_geometry.geom_type in ["Polygon", "MultiPolygon"]:
                    selected_feature = feature
                    break

            if selected_feature is None:
                selected_feature = features[0]

            geometry = shape(selected_feature["geometry"])

            return gpd.GeoDataFrame(
                {
                    "settlement_name": [settlement_name],
                    "geometry_source": ["NOMINATIM"],
                    "geometry": [geometry],
                },
                crs="EPSG:4326",
            )

        except Exception as exc:
            last_exception = exc
            print(
                f"  Nominatim attempt {attempt}/{max_attempts} failed for "
                f"{settlement_name}: {type(exc).__name__}: {exc}"
            )

            if attempt < max_attempts:
                time.sleep(wait_seconds_between_attempts)

    raise RuntimeError(
        f"Nominatim failed after {max_attempts} attempts for {settlement_name}: "
        f"{type(last_exception).__name__}: {last_exception}"
    )

# ============================================================
# GHSL CELL WEIGHTS
# ============================================================

def calculate_cell_weights_for_settlement(
    raster,
    settlement_geometry: gpd.GeoDataFrame,
    settlement_row: pd.Series,
) -> pd.DataFrame:
    """
    Clip raster to settlement and calculate normalized GHSL cell weights.

    Fallback logic:
        1. use cells with population >= 3
        2. if no cells, retry with population >= 2
        3. if no cells, retry with population >= 1
        4. if still no cells, create one artificial settlement-center fallback cell
    """
    settlement_name = settlement_row["settlement_name"]

    print(f"Clipping raster for settlement: {settlement_name}")

    raster_crs = raster.rio.crs
    if raster_crs is None:
        raise ValueError("Raster has no CRS.")

    geometry_in_raster_crs = settlement_geometry.to_crs(raster_crs)

    try:
        clipped = raster.rio.clip(
            geometry_in_raster_crs.geometry.values,
            geometry_in_raster_crs.crs,
            drop=True,
        )

    except Exception as exc:
        if "No data found in bounds" in str(exc) or type(exc).__name__ == "NoDataInBounds":
            print(
                f"  NoDataInBounds for {settlement_name}. "
                "Using settlement-center fallback."
            )

            centroid = geometry_in_raster_crs.geometry.unary_union.centroid

            result = pd.DataFrame(
                {
                    "settlement_ksh_code": [settlement_row.get("settlement_ksh_code", pd.NA)],
                    "settlement_name": [settlement_row["settlement_name"]],
                    "county_name": [settlement_row.get("county_name", pd.NA)],
                    "settlement_type": [settlement_row.get("settlement_type", pd.NA)],

                    "grid_x_index": [-1],
                    "grid_y_index": [-1],

                    "longitude": [centroid.x],
                    "latitude": [centroid.y],

                    "ghsl_population": [0.0],
                    "settlement_ghsl_population": [0.0],
                    "cell_weight": [1.0],

                    "agent_count_settlement": [int(settlement_row["agent_count"])],
                    "dwelling_count_settlement": [int(settlement_row["dwelling_count"])],
                    "household_count_settlement": [int(settlement_row["household_count"])],
                }
            )

            result["expected_agents_in_cell"] = result["agent_count_settlement"]
            result["expected_dwellings_in_cell"] = result["dwelling_count_settlement"]
            result["expected_households_in_cell"] = result["household_count_settlement"]

            result["cell_id"] = (
                    result["settlement_ksh_code"].astype(str)
                    + "_CENTER_FALLBACK_NODATA"
            )

            result["cell_weight_method"] = "SETTLEMENT_CENTER_FALLBACK_NODATA_IN_BOUNDS"
            result["geometry_source"] = "NOMINATIM_CENTER_FALLBACK"

            return result

        raise

    # GHSL raster should have one band. If it has a band dimension, use first band.
    if "band" in clipped.dims:
        clipped_2d = clipped.isel(band=0)
    else:
        clipped_2d = clipped

    values = clipped_2d.values
    x_coords = clipped_2d.coords["x"].values
    y_coords = clipped_2d.coords["y"].values

    valid_mask = None
    used_threshold = None
    cell_weight_method = None

    for threshold in CELL_POPULATION_THRESHOLDS:
        candidate_mask = np.isfinite(values) & (values >= threshold)

        if candidate_mask.any():
            valid_mask = candidate_mask
            used_threshold = threshold

            if threshold == 3.0:
                cell_weight_method = "GHSL_POP_GE_3_NORMALIZED_WITHIN_SETTLEMENT"
            else:
                cell_weight_method = (
                    f"GHSL_POP_GE_{threshold:g}_FALLBACK_NORMALIZED_WITHIN_SETTLEMENT"
                )

            break

    # Final fallback: artificial settlement-center cell.
    if valid_mask is None:
        if not USE_SETTLEMENT_CENTER_FALLBACK:
            raise ValueError(
                f"No valid GHSL cells after trying thresholds "
                f"{CELL_POPULATION_THRESHOLDS} for settlement: {settlement_name}"
            )

        centroid = geometry_in_raster_crs.geometry.unary_union.centroid

        result = pd.DataFrame(
            {
                "settlement_ksh_code": [settlement_row.get("settlement_ksh_code", pd.NA)],
                "settlement_name": [settlement_row["settlement_name"]],
                "county_name": [settlement_row.get("county_name", pd.NA)],
                "settlement_type": [settlement_row.get("settlement_type", pd.NA)],

                # -1 marks that this is not a real GHSL raster cell index.
                "grid_x_index": [-1],
                "grid_y_index": [-1],

                "longitude": [centroid.x],
                "latitude": [centroid.y],

                # No valid GHSL population cell was available.
                "ghsl_population": [0.0],
                "settlement_ghsl_population": [0.0],

                # One artificial cell receives the full settlement weight.
                "cell_weight": [1.0],

                "agent_count_settlement": [int(settlement_row["agent_count"])],
                "dwelling_count_settlement": [int(settlement_row["dwelling_count"])],
                "household_count_settlement": [int(settlement_row["household_count"])],
            }
        )

        result["expected_agents_in_cell"] = result["agent_count_settlement"]
        result["expected_dwellings_in_cell"] = result["dwelling_count_settlement"]
        result["expected_households_in_cell"] = result["household_count_settlement"]

        result["cell_id"] = (
            result["settlement_ksh_code"].astype(str)
            + "_CENTER_FALLBACK"
        )

        result["cell_weight_method"] = "SETTLEMENT_CENTER_FALLBACK_NO_VALID_GHSL_CELL"
        result["geometry_source"] = "NOMINATIM_CENTER_FALLBACK"

        print(
            f"  fallback used for {settlement_name}: "
            f"SETTLEMENT_CENTER_FALLBACK_NO_VALID_GHSL_CELL"
        )

        return result

    settlement_ghsl_population = float(values[valid_mask].sum())

    if settlement_ghsl_population <= 0:
        raise ValueError(
            f"GHSL population sum is zero after filtering for: {settlement_name}"
        )

    y_indices, x_indices = np.where(valid_mask)

    cell_population = values[y_indices, x_indices].astype(float)
    cell_weight = cell_population / settlement_ghsl_population

    result = pd.DataFrame(
        {
            "settlement_ksh_code": settlement_row.get("settlement_ksh_code", pd.NA),
            "settlement_name": settlement_row["settlement_name"],
            "county_name": settlement_row.get("county_name", pd.NA),
            "settlement_type": settlement_row.get("settlement_type", pd.NA),

            "grid_x_index": x_indices,
            "grid_y_index": y_indices,
            "longitude": x_coords[x_indices],
            "latitude": y_coords[y_indices],

            "ghsl_population": cell_population,
            "settlement_ghsl_population": settlement_ghsl_population,
            "cell_weight": cell_weight,

            "agent_count_settlement": int(settlement_row["agent_count"]),
            "dwelling_count_settlement": int(settlement_row["dwelling_count"]),
            "household_count_settlement": int(settlement_row["household_count"]),
        }
    )

    result["expected_agents_in_cell"] = (
        result["cell_weight"] * result["agent_count_settlement"]
    )
    result["expected_dwellings_in_cell"] = (
        result["cell_weight"] * result["dwelling_count_settlement"]
    )
    result["expected_households_in_cell"] = (
        result["cell_weight"] * result["household_count_settlement"]
    )

    result["cell_id"] = (
        result["settlement_ksh_code"].astype(str)
        + "_"
        + result["grid_x_index"].astype(str)
        + "_"
        + result["grid_y_index"].astype(str)
    )

    result["cell_weight_method"] = cell_weight_method
    result["geometry_source"] = "NOMINATIM"

    # Budapest district sanity check.
    # A whole Budapest district should not normally be represented by only 1-2 GHSL cells.
    # If this happens, Nominatim probably returned the wrong / too small geometry.
    if str(settlement_name).casefold().startswith("budapest"):
        min_expected_cells_for_budapest_district = 20

        if len(result) < min_expected_cells_for_budapest_district:
            raise ValueError(
                f"Suspicious Budapest district geometry for {settlement_name}: "
                f"only {len(result)} GHSL cells after clipping. "
                "Nominatim probably returned a wrong or too small geometry."
            )

    if used_threshold != 3.0:
        print(
            f"  fallback threshold used for {settlement_name}: "
            f"population >= {used_threshold:g}"
        )

    return result

def get_quality_flag_for_cell_weights(
    settlement_row: pd.Series,
    cell_weights: pd.DataFrame,
) -> str:
    """
    Add a simple quality flag for suspiciously low cell counts.

    This does not fail the run. It only marks settlements that should be reviewed.
    """
    settlement_name = str(settlement_row["settlement_name"])
    agent_count = int(settlement_row["agent_count"])
    cell_count = len(cell_weights)

    if settlement_name.casefold().startswith("budapest"):
        if cell_count < 20:
            return "REVIEW_BUDAPEST_LOW_CELL_COUNT"

    if agent_count >= 5000 and cell_count <= 10:
        return "REVIEW_LARGE_SETTLEMENT_LOW_CELL_COUNT"

    if agent_count >= 1000 and cell_count <= 2:
        return "REVIEW_MEDIUM_SETTLEMENT_LOW_CELL_COUNT"

    return "OK"

# ============================================================
# MAIN
# ============================================================

def main() -> None:
    print("GHSL cell weight prototype")
    print("==========================")
    print(f"Project root: {PROJECT_ROOT}")
    print(f"Agents CSV:   {AGENTS_CSV}")
    print(f"Raster path:  {RASTER_PATH}")
    print(f"Output dir:   {OUTPUT_DIR}")
    print(f"Run mode:     {RUN_MODE}")
    print(f"Settlements:  {TEST_SETTLEMENTS}")
    print(f"Counties:     {TEST_COUNTIES}")
    print("")

    if not AGENTS_CSV.exists():
        raise FileNotFoundError(f"Agent CSV not found: {AGENTS_CSV}")

    if not RASTER_PATH.exists():
        raise FileNotFoundError(f"Raster file not found: {RASTER_PATH}")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    settlement_summary = summarize_selected_settlements()

    print("")
    print("Loading GHSL raster...")
    raster = rioxarray.open_rasterio(RASTER_PATH, masked=True)
    print("Raster loaded.")
    print(f"Raster CRS: {raster.rio.crs}")
    print(f"Raster shape: {raster.shape}")
    print("")

    all_results = []
    report_rows = []

    for _, settlement_row in settlement_summary.iterrows():
        settlement_name = str(settlement_row["settlement_name"])

        try:
            geometry = get_geometry_from_nominatim(settlement_name)

            cell_weights = calculate_cell_weights_for_settlement(
                raster=raster,
                settlement_geometry=geometry,
                settlement_row=settlement_row,
            )

            all_results.append(cell_weights)

            report_rows.append(
                {
                    "settlement_ksh_code": settlement_row.get("settlement_ksh_code", pd.NA),
                    "settlement_name": settlement_name,
                    "status": "OK",
                    "geometry_source": ";".join(sorted(cell_weights["geometry_source"].astype(str).unique())),
                    "cell_weight_method": ";".join(sorted(cell_weights["cell_weight_method"].astype(str).unique())),
                    "cell_count": len(cell_weights),
                    "settlement_ghsl_population": cell_weights[
                        "settlement_ghsl_population"
                    ].iloc[0],
                    "cell_weight_sum": cell_weights["cell_weight"].sum(),
                    "agent_count_settlement": settlement_row["agent_count"],
                    "dwelling_count_settlement": settlement_row["dwelling_count"],
                    "household_count_settlement": settlement_row["household_count"],
                    "quality_flag": get_quality_flag_for_cell_weights(
                        settlement_row=settlement_row,
                        cell_weights=cell_weights,
                    ),
                }
            )

            print(f"Finished: {settlement_name}")
            print(f"  cells: {len(cell_weights)}")
            print(f"  cell weight sum: {cell_weights['cell_weight'].sum()}")
            print("")

        except Exception as exc:
            print(f"ERROR while processing {settlement_name}: {type(exc).__name__}: {exc}")
            report_rows.append(
                {
                    "settlement_ksh_code": settlement_row.get("settlement_ksh_code", pd.NA),
                    "settlement_name": settlement_name,
                    "status": f"ERROR: {type(exc).__name__}: {exc}",
                    "geometry_source": "NOMINATIM",
                    "cell_weight_method": "FAILED",
                    "cell_count": 0,
                    "settlement_ghsl_population": 0,
                    "cell_weight_sum": 0,
                    "agent_count_settlement": settlement_row["agent_count"],
                    "dwelling_count_settlement": settlement_row["dwelling_count"],
                    "household_count_settlement": settlement_row["household_count"],
                    "quality_flag": "FAILED",
                }
            )

    if all_results:
        final_cell_weights = pd.concat(all_results, ignore_index=True)
    else:
        final_cell_weights = pd.DataFrame()

    cell_weights_path = OUTPUT_DIR / "01_settlement_ghsl_cell_weights.csv"
    report_path = OUTPUT_DIR / "02_settlement_ghsl_cell_weight_summary.csv"
    notes_path = OUTPUT_DIR / "03_ghsl_cell_weight_method_notes.txt"

    final_cell_weights.to_csv(cell_weights_path, index=False)
    pd.DataFrame(report_rows).to_csv(report_path, index=False)

    notes_path.write_text(
        "GHSL cell weight prototype notes\n"
        "================================\n"
        "\n"
        "This script adapts Zora's GHSL/GHS-POP logic to the current agent list.\n"
        "For each selected settlement, the script:\n"
        "1. counts agents, dwellings and households from the current agent list;\n"
        "2. fetches settlement geometry from Nominatim;\n"
        "3. clips the GHSL/GHS-POP raster to the settlement;\n"
        "4. first keeps cells with population >= 3;\n"
        "5. if no cell remains, retries with population >= 2;\n"
        "6. if no cell remains, retries with population >= 1;\n"
        "7. if still no cell remains, creates one artificial settlement-center fallback cell;\n"
        "8. computes cell_weight = ghsl_population / settlement_ghsl_population when real GHSL cells exist;\n"
        "9. for settlement-center fallback, assigns cell_weight = 1.0 to the fallback cell.\n"
        "\n"
        "This script does not yet assign individual dwelling_id values to cells.\n"
        "That is handled by the next residence assignment module.\n",
        encoding="utf-8",
    )

    print("")
    print("Done.")
    print(f"Wrote: {cell_weights_path}")
    print(f"Wrote: {report_path}")
    print(f"Wrote: {notes_path}")


if __name__ == "__main__":
    main()