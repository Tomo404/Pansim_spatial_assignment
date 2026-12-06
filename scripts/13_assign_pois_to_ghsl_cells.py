
"""
PanSim 13 - POI-k országos GHSL-cellákhoz rendelése.

Bemenetek:
    outputs/poi_settlement_assignment_v3/
        01_pois_with_osm_settlement_v3.csv

    data/raw_ghsl/Hungary.tif

    outputs/ghsl_cells_<megye>/
        01_settlement_ghsl_cell_weights.csv

Kimenetek:
    outputs/poi_ghsl_assignment/

A script:
- Nem módosítja a POI-k tényleges koordinátáit.
- Nem helyez át POI-t a legközelebbi lakott cellába.
- A teljes raster országosan egységes sor/oszlop indexeit használja.
- Megőrzi a korábbi települési cell_id értékeket.
- Megtartja a FOREIGN és problémás POI-kat.
- Nem írja felül a korábbi kimeneteket.

Csomagok: pandas, numpy, rasterio, pyproj.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio
from pyproj import Transformer


# ============================================================
# CONFIGURATION
# ============================================================

ROOT = Path(__file__).resolve().parents[1]

POI_INPUT = (
    ROOT
    / "outputs"
    / "poi_settlement_assignment_v3"
    / "01_pois_with_osm_settlement_v3.csv"
)

RASTER_PATH = (
    ROOT
    / "data"
    / "raw_ghsl"
    / "Hungary.tif"
)

GHSL_OUTPUT_ROOT = ROOT / "outputs"

OUTPUT_DIR = (
    ROOT
    / "outputs"
    / "poi_ghsl_assignment"
)

RESIDENTIAL_WEIGHT_FILENAME = (
    "01_settlement_ghsl_cell_weights.csv"
)

# A teljes rasterhez tartozó globális azonosító.
GRID_ID_PREFIX = "GHSL"

# Az eredeti OSM-node és közelítő way/relation koordináták
# megkülönböztetésére.
APPROXIMATE_METHOD_KEYWORDS = (
    "mean",
    "average",
    "approx",
)

REVIEW_STATUSES = {
    "AMBIGUOUS_BOUNDARY",
    "MISSING_COORDINATES",
    "BOUNDARY_MATCH_KSH_UNRESOLVED",
    "AMBIGUOUS_KSH_REFERENCE",
}


# ============================================================
# HELPER FUNCTIONS
# ============================================================

def check_inputs():
    """A kötelező fájlok ellenőrzése."""

    if not POI_INPUT.is_file():
        raise FileNotFoundError(
            f"Hiányzik a v3 POI-lista:\n{POI_INPUT}"
        )

    if not RASTER_PATH.is_file():
        raise FileNotFoundError(
            f"Hiányzik a GHSL raster:\n{RASTER_PATH}"
        )

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )


def find_residential_weight_files():
    """Megkeresi a megyei GHSL-súlytáblákat."""

    files = sorted(
        GHSL_OUTPUT_ROOT.glob(
            "ghsl_cells_*/"
            + RESIDENTIAL_WEIGHT_FILENAME
        )
    )

    if not files:
        raise FileNotFoundError(
            "Nem található egyetlen megyei "
            "GHSL-cellasúly CSV sem."
        )

    print(
        f"Talált GHSL-súlytáblák: {len(files)}"
    )

    return files


def get_column(df, possible_names):
    """Megkeresi az első létező oszlopot."""

    for name in possible_names:
        if name in df.columns:
            return name

    return None


def normalize_ksh(series):
    """
    A KSH-kódokat szövegként kezeli.

    Nem módosítja a vezető nullákat.
    """

    return (
        series.fillna("")
        .astype(str)
        .str.strip()
    )


def create_grid_id(row, col):
    """Országosan egységes rastercella-azonosító."""

    return (
        f"{GRID_ID_PREFIX}_R{int(row)}"
        f"_C{int(col)}"
    )


# ============================================================
# LOAD RESIDENTIAL CELL LOOKUP
# ============================================================

def build_residential_cell_lookup(
    files,
    raster_crs,
    raster_transform,
    raster_width,
    raster_height,
):
    """
    A megyei GHSL-cellák összekapcsolása az
    eredeti országos raster soraival és oszlopaival.

    FONTOS:
    A megyei grid_x_index / grid_y_index értékeket
    itt NEM használjuk, mert helyi rasterindexek.

    Helyette a cellaközéppont koordinátáit
    alakítjuk vissza globális rasterindexekké.
    """

    lookup = {}

    diagnostics = []

    duplicate_count = 0
    conflict_count = 0

    inverse_transform = ~raster_transform

    for file_number, file_path in enumerate(
        files,
        start=1,
    ):

        print(
            f"GHSL referencia: "
            f"{file_number}/{len(files)} "
            f"{file_path.parent.name}"
        )

        header = pd.read_csv(
            file_path,
            nrows=0,
        ).columns.tolist()

        required = {
            "settlement_ksh_code",
            "longitude",
            "latitude",
            "cell_id",
        }

        missing = required - set(header)

        if missing:
            raise ValueError(
                f"Hiányzó oszlopok "
                f"({file_path.name}): {missing}"
            )

        usecols = [
            "settlement_ksh_code",
            "longitude",
            "latitude",
            "cell_id",
        ]

        if "cell_weight" in header:
            usecols.append("cell_weight")

        source_rows = 0
        valid_rows = 0
        invalid_rows = 0

        for chunk in pd.read_csv(
            file_path,
            usecols=usecols,
            dtype={
                "settlement_ksh_code": str,
                "cell_id": str,
            },
            chunksize=100_000,
            low_memory=False,
        ):

            source_rows += len(chunk)

            x = pd.to_numeric(
                chunk["longitude"],
                errors="coerce",
            ).to_numpy()

            y = pd.to_numeric(
                chunk["latitude"],
                errors="coerce",
            ).to_numpy()

            valid_xy = (
                np.isfinite(x)
                & np.isfinite(y)
            )

            # Ezek az eredeti GHSL raster CRS-ében
            # tárolt cellaközéppont-koordináták.
            global_col = np.full(
                len(chunk), -1, dtype=np.int64
            )
            global_row = np.full(
                len(chunk), -1, dtype=np.int64
            )

            if valid_xy.any():
                cols_float, rows_float = (
                    inverse_transform
                    * (x[valid_xy], y[valid_xy])
                )

                global_col[valid_xy] = np.floor(
                    cols_float
                ).astype(np.int64)

                global_row[valid_xy] = np.floor(
                    rows_float
                ).astype(np.int64)

            inside = (
                valid_xy
                & (global_col >= 0)
                & (global_col < raster_width)
                & (global_row >= 0)
                & (global_row < raster_height)
            )

            ksh_values = normalize_ksh(
                chunk["settlement_ksh_code"]
            ).to_numpy()

            cell_ids = (
                chunk["cell_id"]
                .fillna("")
                .astype(str)
                .to_numpy()
            )

            for idx in np.flatnonzero(inside):

                ksh = ksh_values[idx]
                cell_id = cell_ids[idx]

                if not ksh or not cell_id:
                    invalid_rows += 1
                    continue

                key = (
                    ksh,
                    int(global_row[idx]),
                    int(global_col[idx]),
                )

                existing = lookup.get(key)

                if existing is None:
                    lookup[key] = (
                        cell_id,
                        file_path.parent.name,
                    )

                    valid_rows += 1

                elif existing[0] == cell_id:
                    duplicate_count += 1

                else:
                    conflict_count += 1
                    raise ValueError(
                        "Ellentmondó cellaazonosítók: "
                        f"{key}: {existing[0]} "
                        f"vs {cell_id}"
                    )

            invalid_rows += int(
                (~inside).sum()
            )

        diagnostics.append({
            "source_folder": file_path.parent.name,
            "source_rows": source_rows,
            "accepted_unique_rows": valid_rows,
            "invalid_rows": invalid_rows,
        })

    print(
        "Lakóhelyi referencia-cella kulcsok:",
        len(lookup),
    )

    print(
        "Ismételt, azonos cellák:",
        duplicate_count,
    )

    print(
        "Ellentmondó cellák:",
        conflict_count,
    )

    return lookup, pd.DataFrame(diagnostics)


# ============================================================
# POI COORDINATE TRANSFORMATION
# ============================================================

def calculate_global_grid_positions(
    df,
    raster,
):
    """
    WGS84 POI-koordináták átalakítása a
    Hungary.tif koordinátarendszerébe.

    A globális raster sor/oszlop az eredeti
    raszter alapján készül, nem a települési
    kivágatok alapján.
    """

    longitude = pd.to_numeric(
        df["longitude"],
        errors="coerce",
    ).to_numpy()

    latitude = pd.to_numeric(
        df["latitude"],
        errors="coerce",
    ).to_numpy()

    valid_wgs84 = (
        np.isfinite(longitude)
        & np.isfinite(latitude)
        & (longitude >= -180)
        & (longitude <= 180)
        & (latitude >= -90)
        & (latitude <= 90)
    )

    n = len(df)

    raster_x = np.full(n, np.nan)
    raster_y = np.full(n, np.nan)

    grid_rows = np.full(
        n, -1, dtype=np.int64
    )

    grid_cols = np.full(
        n, -1, dtype=np.int64
    )

    transformer = Transformer.from_crs(
        "EPSG:4326",
        raster.crs,
        always_xy=True,
    )

    if valid_wgs84.any():

        x, y = transformer.transform(
            longitude[valid_wgs84],
            latitude[valid_wgs84],
        )

        raster_x[valid_wgs84] = x
        raster_y[valid_wgs84] = y

    finite_projected = (
        np.isfinite(raster_x)
        & np.isfinite(raster_y)
    )

    inverse_transform = ~raster.transform

    if finite_projected.any():

        col_values, row_values = (
            inverse_transform
            * (
                raster_x[finite_projected],
                raster_y[finite_projected],
            )
        )

        grid_cols[finite_projected] = (
            np.floor(col_values).astype(np.int64)
        )

        grid_rows[finite_projected] = (
            np.floor(row_values).astype(np.int64)
        )

    inside_raster = (
        finite_projected
        & (grid_rows >= 0)
        & (grid_rows < raster.height)
        & (grid_cols >= 0)
        & (grid_cols < raster.width)
    )

    df["ghsl_raster_x"] = raster_x
    df["ghsl_raster_y"] = raster_y

    df["ghsl_global_row"] = pd.Series(
        grid_rows
    ).where(inside_raster).astype("Int64")

    df["ghsl_global_col"] = pd.Series(
        grid_cols
    ).where(inside_raster).astype("Int64")

    df["ghsl_global_cell_id"] = ""

    indices = np.flatnonzero(inside_raster)

    df.loc[
        indices,
        "ghsl_global_cell_id"
    ] = [
        create_grid_id(
            grid_rows[i],
            grid_cols[i],
        )
        for i in indices
    ]

    return (
        df,
        valid_wgs84,
        inside_raster,
    )


# ============================================================
# ASSIGN POIS TO CELLS
# ============================================================

def assign_pois(df, lookup, raster):

    df, valid_coords, inside_raster = (
        calculate_global_grid_positions(
            df, raster
        )
    )

    n = len(df)

    assignment_status = []
    residence_cell_ids = []
    residence_folders = []

    original_status = (
        df["assignment_status"]
        .fillna("")
        .astype(str)
        .to_numpy()
    )

    ksh_values = normalize_ksh(
        df["settlement_ksh_code"]
    ).to_numpy()

    row_values = (
        df["ghsl_global_row"]
        .fillna(-1)
        .astype(np.int64)
        .to_numpy()
    )

    col_values = (
        df["ghsl_global_col"]
        .fillna(-1)
        .astype(np.int64)
        .to_numpy()
    )

    for idx in range(n):

        old_status = original_status[idx]

        residential_id = ""
        residential_folder = ""

        if old_status == "FOREIGN":
            new_status = "FOREIGN"

        elif old_status in REVIEW_STATUSES:
            new_status = "GRID_ASSIGNMENT_REVIEW"

        elif old_status != "MATCHED":
            new_status = "GRID_ASSIGNMENT_REVIEW"

        elif not valid_coords[idx]:
            new_status = "GRID_ASSIGNMENT_REVIEW"

        elif not inside_raster[idx]:
            new_status = "GRID_ASSIGNMENT_REVIEW"

        elif not ksh_values[idx]:
            new_status = "GRID_ASSIGNMENT_REVIEW"

        else:

            key = (
                ksh_values[idx],
                int(row_values[idx]),
                int(col_values[idx]),
            )

            matching_cell = lookup.get(key)

            if matching_cell is not None:

                residential_id = matching_cell[0]
                residential_folder = matching_cell[1]

                new_status = "EXACT_GHSL_CELL"

            else:

                # A POI a raster érvényes kiterjedésében
                # található, de nem szerepel a saját
                # települése lakóhelyi cellatáblájában.
                #
                # Nem helyezzük át más cellába.
                new_status = (
                    "VALID_GRID_CELL_NO_RESIDENTIAL_WEIGHT"
                )

        assignment_status.append(new_status)
        residence_cell_ids.append(residential_id)
        residence_folders.append(
            residential_folder
        )

        if (idx + 1) % 30_000 == 0:
            print(
                f"POI feldolgozva: {idx + 1:,}"
            )

    df["ghsl_assignment_status"] = (
        assignment_status
    )

    df["residential_cell_id"] = (
        residence_cell_ids
    )

    df["residential_ghsl_source_folder"] = (
        residence_folders
    )

    # A korábbi POI-koordináták változatlanok.
    # Az eredeti assignment_status szintén megmarad.

    return df


# ============================================================
# VALIDATION
# ============================================================

def validate_and_export(df, reference_diagnostics, raster):

    if df["poi_id"].duplicated().any():
        raise ValueError(
            "Duplikált POI-azonosító a kimenetben."
        )

    status_counts = Counter(
        df["ghsl_assignment_status"]
    )

    if sum(status_counts.values()) != len(df):
        raise AssertionError(
            "A GHSL-státuszok összege hibás."
        )

    exact = df[
        df["ghsl_assignment_status"]
        == "EXACT_GHSL_CELL"
    ]

    if exact["residential_cell_id"].eq("").any():
        raise AssertionError(
            "Egy EXACT_GHSL_CELL rekordnál "
            "hiányzik a lakóhelyi cellaazonosító."
        )

    if df.loc[
        df["assignment_status"] == "FOREIGN",
        "ghsl_assignment_status"
    ].ne("FOREIGN").any():
        raise AssertionError(
            "FOREIGN rekord hibásan át lett sorolva."
        )

    # 01 - teljes országos katalógus

    df.to_csv(
        OUTPUT_DIR / "01_pois_with_ghsl_cells.csv",
        index=False,
        encoding="utf-8-sig",
    )

    # 02 - státuszok

    status_summary = pd.DataFrame([
        {
            "ghsl_assignment_status": status,
            "poi_count": count,
        }
        for status, count
        in sorted(status_counts.items())
    ])

    status_summary.to_csv(
        OUTPUT_DIR / "02_ghsl_assignment_summary.csv",
        index=False,
        encoding="utf-8-sig",
    )

    # 03 - települési összesítő

    matched = df[
        df["assignment_status"] == "MATCHED"
    ].copy()

    settlement_summary = (
        matched.groupby(
            ["settlement_ksh_code",
             "ghsl_assignment_status"],
            dropna=False,
        )
        .size()
        .reset_index(name="poi_count")
    )

    settlement_summary.to_csv(
        OUTPUT_DIR / "03_poi_ghsl_summary_by_settlement.csv",
        index=False,
        encoding="utf-8-sig",
    )

    # 04 - ellenőrzendő rekordok

    review = df[
        df["ghsl_assignment_status"]
        == "GRID_ASSIGNMENT_REVIEW"
    ].copy()

    review.to_csv(
        OUTPUT_DIR / "04_poi_ghsl_review.csv",
        index=False,
        encoding="utf-8-sig",
    )

    # 05 - megyei súlytáblák ellenőrzése

    reference_diagnostics.to_csv(
        OUTPUT_DIR / "05_residential_reference_diagnostics.csv",
        index=False,
        encoding="utf-8-sig",
    )

    # 06 - raster információ

    raster_info = pd.DataFrame([{
        "raster_path": str(RASTER_PATH),
        "raster_crs": str(raster.crs),
        "raster_width": raster.width,
        "raster_height": raster.height,
        "raster_transform": str(raster.transform),
        "total_pois": len(df),
        "exact_residential_cell_pois": status_counts.get(
            "EXACT_GHSL_CELL", 0
        ),
        "non_residential_grid_pois": status_counts.get(
            "VALID_GRID_CELL_NO_RESIDENTIAL_WEIGHT", 0
        ),
        "review_pois": len(review),
        "foreign_pois": status_counts.get(
            "FOREIGN", 0
        ),
    }])

    raster_info.to_csv(
        OUTPUT_DIR / "06_raster_and_processing_diagnostics.csv",
        index=False,
        encoding="utf-8-sig",
    )

    print("\nVALIDATION SUMMARY")

    for status, count in sorted(
        status_counts.items()
    ):
        print(f"  {status}: {count:,}")

    print(
        "\nÖsszes POI:",
        f"{len(df):,}",
    )

    print(
        "\nKimenetek:",
        OUTPUT_DIR,
    )


# ============================================================
# MAIN
# ============================================================

def main():

    print("\nPANSIM - POI GHSL ASSIGNMENT\n")

    check_inputs()

    weight_files = (
        find_residential_weight_files()
    )

    pois = pd.read_csv(
        POI_INPUT,
        dtype={
            "poi_id": str,
            "settlement_ksh_code": str,
        },
        low_memory=False,
    )

    required_poi_columns = {
        "poi_id",
        "longitude",
        "latitude",
        "assignment_status",
        "settlement_ksh_code",
    }

    missing = (
        required_poi_columns
        - set(pois.columns)
    )

    if missing:
        raise ValueError(
            f"Hiányzó POI-oszlopok: {missing}"
        )

    print(
        "Betöltött POI-k:",
        f"{len(pois):,}",
    )

    with rasterio.open(RASTER_PATH) as raster:

        if raster.crs is None:
            raise ValueError(
                "A GHSL raster CRS-e hiányzik."
            )

        if raster.transform.is_identity:
            raise ValueError(
                "A raster georeferálása hiányos."
            )

        print(
            "GHSL CRS:",
            raster.crs,
        )

        print(
            "Raster méret:",
            raster.width,
            "x",
            raster.height,
        )

        lookup, reference_diagnostics = (
            build_residential_cell_lookup(
                weight_files,
                raster.crs,
                raster.transform,
                raster.width,
                raster.height,
            )
        )

        result = assign_pois(
            pois,
            lookup,
            raster,
        )

        validate_and_export(
            result,
            reference_diagnostics,
            raster,
        )

    print("\nKész!")


if __name__ == "__main__":
    main()
