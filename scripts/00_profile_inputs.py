from pathlib import Path
import csv
import os

import pandas as pd


# ============================================================
# 1. PATH BEÁLLÍTÁSOK
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parents[1]

DATA_FOLDER = PROJECT_ROOT / "data"
OUTPUT_FOLDER = PROJECT_ROOT / "outputs" / "input_profiles"

AGENT_CSV = DATA_FOLDER / "raw_agents" / "144_agents_with_refined_health_status.csv"

# Most nálad ezek a raw_boundaries mappában vannak.
# Később ezt érdemes lehet raw_households névre átnevezni.
HOUSEHOLD_CSV = DATA_FOLDER / "raw_boundaries" / "05_generated_households.csv"
HOUSEHOLD_WITH_COMPOSITION_CSV = DATA_FOLDER / "raw_boundaries" / "17_generated_households_with_composition.csv"
EXPERIMENTAL_AGENTS_CSV = DATA_FOLDER / "raw_boundaries" / "18_generated_agents_from_households_experimental.csv"

SETTLEMENT_REFERENCE_XLSX = DATA_FOLDER / "reference" / "telepules_hierarchia.xlsx"
GHSL_TIF = DATA_FOLDER / "raw_ghsl" / "Hungary.tif"

OUTPUT_FILE_INVENTORY_CSV = OUTPUT_FOLDER / "00_input_file_inventory.csv"
OUTPUT_COLUMN_PROFILE_CSV = OUTPUT_FOLDER / "01_input_column_profile.csv"
OUTPUT_KEY_COLUMNS_CSV = OUTPUT_FOLDER / "02_detected_key_columns.csv"
OUTPUT_SETTLEMENT_REFERENCE_PROFILE_CSV = OUTPUT_FOLDER / "03_settlement_reference_profile.csv"
OUTPUT_GHSL_PROFILE_CSV = OUTPUT_FOLDER / "04_ghsl_raster_profile.csv"
OUTPUT_SUMMARY_CSV = OUTPUT_FOLDER / "05_input_profile_summary.csv"


# Nagy fájloknál ez csak sorokat számol chunkolva.
# Ha később kulcs-összevetést is akarunk, azt külön scriptben csináljuk.
CHUNKSIZE = 250_000


# ============================================================
# 2. SEGÉDFÜGGVÉNYEK
# ============================================================

def create_output_folder() -> None:
    OUTPUT_FOLDER.mkdir(parents=True, exist_ok=True)


def file_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0

    return path.stat().st_size / (1024 * 1024)


def detect_csv_columns(path: Path) -> list[str]:
    if not path.exists():
        return []

    with path.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.reader(file)
        try:
            return next(reader)
        except StopIteration:
            return []


def count_csv_rows(path: Path) -> int:
    if not path.exists():
        return 0

    row_count = 0

    for chunk in pd.read_csv(
        path,
        chunksize=CHUNKSIZE,
        keep_default_na=False,
        low_memory=False,
    ):
        row_count += len(chunk)

    return row_count


def get_csv_preview(path: Path, nrows: int = 3) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()

    return pd.read_csv(
        path,
        nrows=nrows,
        keep_default_na=False,
        low_memory=False,
    )


def check_expected_columns(file_label: str, actual_columns: list[str], expected_columns: list[str]) -> list[dict]:
    rows = []

    actual_set = set(actual_columns)

    for column_name in expected_columns:
        rows.append({
            "file_label": file_label,
            "column_name": column_name,
            "is_present": column_name in actual_set,
            "note": "expected key/useful column",
        })

    return rows


def profile_csv_file(file_label: str, path: Path) -> dict:
    columns = detect_csv_columns(path)

    row_count = count_csv_rows(path) if path.exists() else 0

    return {
        "file_label": file_label,
        "path": str(path.relative_to(PROJECT_ROOT)),
        "exists": path.exists(),
        "size_mb": round(file_size_mb(path), 3),
        "row_count": row_count,
        "column_count": len(columns),
    }


def add_column_profile_rows(file_label: str, path: Path, rows: list[dict]) -> None:
    columns = detect_csv_columns(path)

    preview = get_csv_preview(path, nrows=3)

    for index, column_name in enumerate(columns, start=1):
        example_values = []

        if not preview.empty and column_name in preview.columns:
            example_values = [
                str(value)
                for value in preview[column_name].head(3).tolist()
            ]

        rows.append({
            "file_label": file_label,
            "column_order": index,
            "column_name": column_name,
            "example_values_first_3_rows": " | ".join(example_values),
        })


# ============================================================
# 3. SETTLEMENT REFERENCE PROFIL
# ============================================================

def profile_settlement_reference() -> pd.DataFrame:
    if not SETTLEMENT_REFERENCE_XLSX.exists():
        return pd.DataFrame([{
            "metric": "file_exists",
            "value": "False",
            "note": str(SETTLEMENT_REFERENCE_XLSX.relative_to(PROJECT_ROOT)),
        }])

    xls = pd.ExcelFile(SETTLEMENT_REFERENCE_XLSX)

    rows = [
        {
            "metric": "file_exists",
            "value": "True",
            "note": str(SETTLEMENT_REFERENCE_XLSX.relative_to(PROJECT_ROOT)),
        },
        {
            "metric": "sheet_names",
            "value": " | ".join(xls.sheet_names),
            "note": "Excel sheet lista.",
        },
    ]

    first_sheet = xls.sheet_names[0]

    df = pd.read_excel(
        SETTLEMENT_REFERENCE_XLSX,
        sheet_name=first_sheet,
        nrows=10,
    )

    rows.append({
        "metric": "first_sheet",
        "value": first_sheet,
        "note": "Első munkalap neve.",
    })

    rows.append({
        "metric": "first_sheet_column_count_preview",
        "value": len(df.columns),
        "note": "Első 10 sor alapján látott oszlopszám.",
    })

    rows.append({
        "metric": "first_sheet_columns_preview",
        "value": " | ".join([str(column) for column in df.columns]),
        "note": "Első sheet oszlopai.",
    })

    return pd.DataFrame(rows)


# ============================================================
# 4. GHSL TIF PROFIL
# ============================================================

def profile_ghsl_raster() -> pd.DataFrame:
    rows = [
        {
            "metric": "file_exists",
            "value": str(GHSL_TIF.exists()),
            "note": str(GHSL_TIF.relative_to(PROJECT_ROOT)),
        },
        {
            "metric": "size_mb",
            "value": round(file_size_mb(GHSL_TIF), 3),
            "note": "GHSL raster fájlméret MB-ban.",
        },
    ]

    if not GHSL_TIF.exists():
        return pd.DataFrame(rows)

    try:
        import rasterio
    except ImportError:
        rows.append({
            "metric": "rasterio_import",
            "value": "FAILED",
            "note": "A rasterio nincs telepítve. Később kellhet: pip install rasterio",
        })
        return pd.DataFrame(rows)

    try:
        with rasterio.open(GHSL_TIF) as dataset:
            rows.extend([
                {
                    "metric": "rasterio_open",
                    "value": "OK",
                    "note": "A GHSL TIF olvasható rasterióval.",
                },
                {
                    "metric": "crs",
                    "value": str(dataset.crs),
                    "note": "Koordinátarendszer.",
                },
                {
                    "metric": "width",
                    "value": dataset.width,
                    "note": "Raster oszlopok száma.",
                },
                {
                    "metric": "height",
                    "value": dataset.height,
                    "note": "Raster sorok száma.",
                },
                {
                    "metric": "band_count",
                    "value": dataset.count,
                    "note": "Raster bandek száma.",
                },
                {
                    "metric": "bounds",
                    "value": str(dataset.bounds),
                    "note": "Raster térbeli kiterjedése.",
                },
                {
                    "metric": "transform",
                    "value": str(dataset.transform),
                    "note": "Pixel-koordináta transzformáció.",
                },
                {
                    "metric": "nodata",
                    "value": str(dataset.nodata),
                    "note": "NoData érték.",
                },
            ])

            # Csak kis statisztika az első bandből. Nem olvasunk teljes rastert memóriába.
            band1 = dataset.read(1, masked=True)

            rows.extend([
                {
                    "metric": "band1_min",
                    "value": float(band1.min()),
                    "note": "Első band minimum.",
                },
                {
                    "metric": "band1_max",
                    "value": float(band1.max()),
                    "note": "Első band maximum.",
                },
                {
                    "metric": "band1_mean",
                    "value": float(band1.mean()),
                    "note": "Első band átlag.",
                },
                {
                    "metric": "positive_cell_count",
                    "value": int((band1 > 0).sum()),
                    "note": "Pozitív népességértékű rastercellák száma.",
                },
            ])

    except Exception as error:
        rows.append({
            "metric": "rasterio_open",
            "value": "FAILED",
            "note": repr(error),
        })

    return pd.DataFrame(rows)


# ============================================================
# 5. FŐ FUTTATÁS
# ============================================================

def run_input_profile() -> None:
    create_output_folder()

    csv_files = [
        ("agents_current", AGENT_CSV),
        ("households_basic_05", HOUSEHOLD_CSV),
        ("households_with_composition_17", HOUSEHOLD_WITH_COMPOSITION_CSV),
        ("experimental_agents_18", EXPERIMENTAL_AGENTS_CSV),
    ]

    print("CSV fájlok profilozása...")

    inventory_rows = []
    column_profile_rows = []

    for file_label, path in csv_files:
        print(f"Profilozás: {file_label} -> {path.name}")

        inventory_rows.append(
            profile_csv_file(
                file_label=file_label,
                path=path,
            )
        )

        add_column_profile_rows(
            file_label=file_label,
            path=path,
            rows=column_profile_rows,
        )

    inventory = pd.DataFrame(inventory_rows)
    column_profile = pd.DataFrame(column_profile_rows)

    print("Fontos oszlopok ellenőrzése...")

    key_column_rows = []

    key_column_rows.extend(check_expected_columns(
        file_label="agents_current",
        actual_columns=detect_csv_columns(AGENT_CSV),
        expected_columns=[
            "agent_id",
            "household_id",
            "dwelling_id",
            "settlement_key",
            "settlement_name",
            "settlement_ksh_code",
            "county_name",
            "settlement_type",
            "household_size_numeric",
            "sex",
            "exact_age",
        ],
    ))

    key_column_rows.extend(check_expected_columns(
        file_label="households_basic_05",
        actual_columns=detect_csv_columns(HOUSEHOLD_CSV),
        expected_columns=[
            "household_id",
            "dwelling_id",
            "settlement_key",
            "settlement_name",
            "settlement_ksh_code",
            "county_name",
            "settlement_type",
            "household_size_numeric",
        ],
    ))

    key_column_rows.extend(check_expected_columns(
        file_label="households_with_composition_17",
        actual_columns=detect_csv_columns(HOUSEHOLD_WITH_COMPOSITION_CSV),
        expected_columns=[
            "household_id",
            "dwelling_id",
            "settlement_key",
            "settlement_name",
            "settlement_ksh_code",
            "county_name",
            "settlement_type",
            "household_size_numeric",
            "household_age_composition",
            "household_employment_composition",
        ],
    ))

    key_columns = pd.DataFrame(key_column_rows)

    print("Település referencia profilozása...")
    settlement_reference_profile = profile_settlement_reference()

    print("GHSL raster profilozása...")
    ghsl_profile = profile_ghsl_raster()

    print("Summary készítése...")

    summary_rows = []

    for _, row in inventory.iterrows():
        summary_rows.append({
            "metric": f"{row['file_label']}__exists",
            "value": row["exists"],
            "note": row["path"],
        })

        summary_rows.append({
            "metric": f"{row['file_label']}__row_count",
            "value": row["row_count"],
            "note": "CSV sorok száma header nélkül.",
        })

        summary_rows.append({
            "metric": f"{row['file_label']}__column_count",
            "value": row["column_count"],
            "note": "CSV oszlopok száma.",
        })

    missing_key_columns = key_columns[key_columns["is_present"] == False]

    summary_rows.append({
        "metric": "missing_expected_key_columns",
        "value": len(missing_key_columns),
        "note": "Hiányzó fontos oszlopok száma a fő inputokban.",
    })

    summary_rows.append({
        "metric": "ghsl_tif_exists",
        "value": GHSL_TIF.exists(),
        "note": str(GHSL_TIF.relative_to(PROJECT_ROOT)),
    })

    summary_rows.append({
        "metric": "settlement_reference_exists",
        "value": SETTLEMENT_REFERENCE_XLSX.exists(),
        "note": str(SETTLEMENT_REFERENCE_XLSX.relative_to(PROJECT_ROOT)),
    })

    summary = pd.DataFrame(summary_rows)

    print("Outputok mentése...")

    inventory.to_csv(
        OUTPUT_FILE_INVENTORY_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    column_profile.to_csv(
        OUTPUT_COLUMN_PROFILE_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    key_columns.to_csv(
        OUTPUT_KEY_COLUMNS_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    settlement_reference_profile.to_csv(
        OUTPUT_SETTLEMENT_REFERENCE_PROFILE_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    ghsl_profile.to_csv(
        OUTPUT_GHSL_PROFILE_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    summary.to_csv(
        OUTPUT_SUMMARY_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    print()
    print("Kész.")
    print(f"Output mappa: {OUTPUT_FOLDER}")
    print()
    print("Legfontosabb fájlok:")
    print(f"- {OUTPUT_SUMMARY_CSV.name}")
    print(f"- {OUTPUT_FILE_INVENTORY_CSV.name}")
    print(f"- {OUTPUT_KEY_COLUMNS_CSV.name}")
    print(f"- {OUTPUT_GHSL_PROFILE_CSV.name}")


if __name__ == "__main__":
    run_input_profile()