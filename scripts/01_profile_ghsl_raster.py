from pathlib import Path
import math

import numpy as np
import pandas as pd
import rasterio
from rasterio.transform import xy


# ============================================================
# 1. PATH BEÁLLÍTÁSOK
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parents[1]

GHSL_TIF = PROJECT_ROOT / "data" / "raw_ghsl" / "Hungary.tif"

OUTPUT_FOLDER = PROJECT_ROOT / "outputs" / "ghsl_cells"

OUTPUT_RASTER_PROFILE_CSV = OUTPUT_FOLDER / "01_ghsl_raster_detailed_profile.csv"
OUTPUT_POSITIVE_CELL_SAMPLE_CSV = OUTPUT_FOLDER / "02_ghsl_positive_cell_sample.csv"
OUTPUT_ROW_BLOCK_PROFILE_CSV = OUTPUT_FOLDER / "03_ghsl_row_block_profile.csv"


# Hány pozitív cellát írjunk ki mintának.
SAMPLE_CELL_LIMIT = 200

# Sorblokk méret: így nem kell egyszerre mindent túl sokszor feldolgozni.
ROW_BLOCK_SIZE = 250


# ============================================================
# 2. SEGÉDFÜGGVÉNYEK
# ============================================================

def create_output_folder() -> None:
    OUTPUT_FOLDER.mkdir(parents=True, exist_ok=True)


def safe_float(value) -> float:
    if value is None:
        return float("nan")

    try:
        return float(value)
    except Exception:
        return float("nan")


def format_bounds(bounds) -> str:
    return (
        f"left={bounds.left}, bottom={bounds.bottom}, "
        f"right={bounds.right}, top={bounds.top}"
    )


def get_pixel_size_from_transform(transform) -> tuple[float, float]:
    """
    EPSG:4326 esetén ezek fokban értendők.
    GHSL 3 arcsec esetén kb. 0.000833333 fok.
    """
    pixel_width = transform.a
    pixel_height = abs(transform.e)

    return pixel_width, pixel_height


def estimate_cell_size_meters(pixel_width_degree: float, pixel_height_degree: float, latitude: float) -> tuple[float, float]:
    """
    Durva becslés EPSG:4326 fok alapú cellákhoz.
    1 szélességi fok kb. 111.32 km.
    1 hosszúsági fok métere latitude függő.
    """
    meters_per_degree_lat = 111_320
    meters_per_degree_lon = 111_320 * math.cos(math.radians(latitude))

    cell_width_m = pixel_width_degree * meters_per_degree_lon
    cell_height_m = pixel_height_degree * meters_per_degree_lat

    return cell_width_m, cell_height_m


# ============================================================
# 3. RASTER PROFILOZÁS
# ============================================================

def profile_raster_metadata(dataset) -> list[dict]:
    pixel_width_degree, pixel_height_degree = get_pixel_size_from_transform(dataset.transform)

    center_latitude = (dataset.bounds.top + dataset.bounds.bottom) / 2
    estimated_cell_width_m, estimated_cell_height_m = estimate_cell_size_meters(
        pixel_width_degree=pixel_width_degree,
        pixel_height_degree=pixel_height_degree,
        latitude=center_latitude,
    )

    rows = [
        {
            "metric": "file_path",
            "value": str(GHSL_TIF.relative_to(PROJECT_ROOT)),
            "note": "GHSL / GHS-POP GeoTIFF input.",
        },
        {
            "metric": "file_size_mb",
            "value": round(GHSL_TIF.stat().st_size / (1024 * 1024), 3),
            "note": "Fájlméret MB-ban.",
        },
        {
            "metric": "driver",
            "value": dataset.driver,
            "note": "Raster fájlformátum driver.",
        },
        {
            "metric": "crs",
            "value": str(dataset.crs),
            "note": "Koordinátarendszer.",
        },
        {
            "metric": "width_pixels",
            "value": dataset.width,
            "note": "Raster oszlopok száma.",
        },
        {
            "metric": "height_pixels",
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
            "value": format_bounds(dataset.bounds),
            "note": "Teljes raster földrajzi kiterjedése.",
        },
        {
            "metric": "left_lon",
            "value": dataset.bounds.left,
            "note": "Nyugati hosszúság.",
        },
        {
            "metric": "right_lon",
            "value": dataset.bounds.right,
            "note": "Keleti hosszúság.",
        },
        {
            "metric": "bottom_lat",
            "value": dataset.bounds.bottom,
            "note": "Déli szélesség.",
        },
        {
            "metric": "top_lat",
            "value": dataset.bounds.top,
            "note": "Északi szélesség.",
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
        {
            "metric": "pixel_width_degree",
            "value": pixel_width_degree,
            "note": "Pixel szélessége fokban.",
        },
        {
            "metric": "pixel_height_degree",
            "value": pixel_height_degree,
            "note": "Pixel magassága fokban.",
        },
        {
            "metric": "estimated_cell_width_m_at_center_lat",
            "value": round(estimated_cell_width_m, 2),
            "note": "Durva cellaszélesség méterben a raster középső szélességén.",
        },
        {
            "metric": "estimated_cell_height_m",
            "value": round(estimated_cell_height_m, 2),
            "note": "Durva cellamagasság méterben.",
        },
    ]

    return rows


def profile_raster_values_by_blocks(dataset) -> tuple[list[dict], list[dict]]:
    total_valid_cell_count = 0
    total_nan_or_masked_cell_count = 0
    total_positive_cell_count = 0
    total_zero_cell_count = 0
    total_negative_cell_count = 0

    population_sum = 0.0
    positive_population_sum = 0.0

    global_min = None
    global_max = None

    positive_min = None
    positive_max = None

    positive_row_min = None
    positive_row_max = None
    positive_col_min = None
    positive_col_max = None

    row_block_rows = []
    sample_rows = []

    for row_start in range(0, dataset.height, ROW_BLOCK_SIZE):
        row_end = min(row_start + ROW_BLOCK_SIZE, dataset.height)
        block_height = row_end - row_start

        window = rasterio.windows.Window(
            col_off=0,
            row_off=row_start,
            width=dataset.width,
            height=block_height,
        )

        data = dataset.read(1, window=window, masked=True)

        if np.ma.isMaskedArray(data):
            values = data.filled(np.nan)
        else:
            values = data.astype(float)

        valid_mask = ~np.isnan(values)
        positive_mask = valid_mask & (values > 0)
        zero_mask = valid_mask & (values == 0)
        negative_mask = valid_mask & (values < 0)

        valid_count = int(valid_mask.sum())
        nan_count = int(values.size - valid_count)
        positive_count = int(positive_mask.sum())
        zero_count = int(zero_mask.sum())
        negative_count = int(negative_mask.sum())

        total_valid_cell_count += valid_count
        total_nan_or_masked_cell_count += nan_count
        total_positive_cell_count += positive_count
        total_zero_cell_count += zero_count
        total_negative_cell_count += negative_count

        if valid_count > 0:
            block_valid_values = values[valid_mask]
            block_min = float(np.nanmin(block_valid_values))
            block_max = float(np.nanmax(block_valid_values))
            block_sum = float(np.nansum(block_valid_values))

            population_sum += block_sum

            if global_min is None or block_min < global_min:
                global_min = block_min

            if global_max is None or block_max > global_max:
                global_max = block_max
        else:
            block_min = float("nan")
            block_max = float("nan")
            block_sum = 0.0

        if positive_count > 0:
            block_positive_values = values[positive_mask]
            block_positive_min = float(np.nanmin(block_positive_values))
            block_positive_max = float(np.nanmax(block_positive_values))
            block_positive_sum = float(np.nansum(block_positive_values))

            positive_population_sum += block_positive_sum

            if positive_min is None or block_positive_min < positive_min:
                positive_min = block_positive_min

            if positive_max is None or block_positive_max > positive_max:
                positive_max = block_positive_max

            positive_indices = np.argwhere(positive_mask)

            local_row_min = int(positive_indices[:, 0].min())
            local_row_max = int(positive_indices[:, 0].max())
            local_col_min = int(positive_indices[:, 1].min())
            local_col_max = int(positive_indices[:, 1].max())

            actual_row_min = row_start + local_row_min
            actual_row_max = row_start + local_row_max

            if positive_row_min is None or actual_row_min < positive_row_min:
                positive_row_min = actual_row_min

            if positive_row_max is None or actual_row_max > positive_row_max:
                positive_row_max = actual_row_max

            if positive_col_min is None or local_col_min < positive_col_min:
                positive_col_min = local_col_min

            if positive_col_max is None or local_col_max > positive_col_max:
                positive_col_max = local_col_max

            # Mintacellák gyűjtése az első pozitív cellákból.
            if len(sample_rows) < SAMPLE_CELL_LIMIT:
                remaining_sample_slots = SAMPLE_CELL_LIMIT - len(sample_rows)
                selected_indices = positive_indices[:remaining_sample_slots]

                for local_row, local_col in selected_indices:
                    raster_row = row_start + int(local_row)
                    raster_col = int(local_col)

                    lon, lat = xy(
                        dataset.transform,
                        raster_row,
                        raster_col,
                        offset="center",
                    )

                    cell_value = float(values[int(local_row), int(local_col)])

                    sample_rows.append({
                        "sample_order": len(sample_rows) + 1,
                        "raster_row": raster_row,
                        "raster_col": raster_col,
                        "lon_center": lon,
                        "lat_center": lat,
                        "population_value": cell_value,
                    })
        else:
            block_positive_min = float("nan")
            block_positive_max = float("nan")
            block_positive_sum = 0.0

        row_block_rows.append({
            "row_start": row_start,
            "row_end_exclusive": row_end,
            "valid_cell_count": valid_count,
            "nan_or_masked_cell_count": nan_count,
            "positive_cell_count": positive_count,
            "zero_cell_count": zero_count,
            "negative_cell_count": negative_count,
            "block_min": block_min,
            "block_max": block_max,
            "block_sum": block_sum,
            "block_positive_min": block_positive_min,
            "block_positive_max": block_positive_max,
            "block_positive_sum": block_positive_sum,
        })

        print(
            f"Processed raster rows {row_start:,}–{row_end:,} / {dataset.height:,} "
            f"| positive cells in block: {positive_count:,}"
        )

    profile_rows = [
        {
            "metric": "valid_cell_count",
            "value": total_valid_cell_count,
            "note": "Nem NaN / nem masked cellák száma.",
        },
        {
            "metric": "nan_or_masked_cell_count",
            "value": total_nan_or_masked_cell_count,
            "note": "NaN vagy masked cellák száma.",
        },
        {
            "metric": "positive_cell_count",
            "value": total_positive_cell_count,
            "note": "Pozitív népességértékű cellák száma.",
        },
        {
            "metric": "zero_cell_count",
            "value": total_zero_cell_count,
            "note": "0 értékű cellák száma.",
        },
        {
            "metric": "negative_cell_count",
            "value": total_negative_cell_count,
            "note": "Negatív értékű cellák száma.",
        },
        {
            "metric": "population_sum_all_valid_cells",
            "value": population_sum,
            "note": "Minden valid cella összege.",
        },
        {
            "metric": "population_sum_positive_cells",
            "value": positive_population_sum,
            "note": "Pozitív cellák népességértékének összege.",
        },
        {
            "metric": "global_min_valid_value",
            "value": safe_float(global_min),
            "note": "Minimum valid cellaérték.",
        },
        {
            "metric": "global_max_valid_value",
            "value": safe_float(global_max),
            "note": "Maximum valid cellaérték.",
        },
        {
            "metric": "positive_min_value",
            "value": safe_float(positive_min),
            "note": "Minimum pozitív cellaérték.",
        },
        {
            "metric": "positive_max_value",
            "value": safe_float(positive_max),
            "note": "Maximum pozitív cellaérték.",
        },
    ]

    if positive_row_min is not None:
        positive_left_lon, positive_top_lat = xy(
            dataset.transform,
            positive_row_min,
            positive_col_min,
            offset="center",
        )

        positive_right_lon, positive_bottom_lat = xy(
            dataset.transform,
            positive_row_max,
            positive_col_max,
            offset="center",
        )

        profile_rows.extend([
            {
                "metric": "positive_cells_min_row",
                "value": positive_row_min,
                "note": "Pozitív cellák legkisebb raster sora.",
            },
            {
                "metric": "positive_cells_max_row",
                "value": positive_row_max,
                "note": "Pozitív cellák legnagyobb raster sora.",
            },
            {
                "metric": "positive_cells_min_col",
                "value": positive_col_min,
                "note": "Pozitív cellák legkisebb raster oszlopa.",
            },
            {
                "metric": "positive_cells_max_col",
                "value": positive_col_max,
                "note": "Pozitív cellák legnagyobb raster oszlopa.",
            },
            {
                "metric": "positive_cells_approx_left_lon",
                "value": positive_left_lon,
                "note": "Pozitív cellák hozzávetőleges nyugati széle.",
            },
            {
                "metric": "positive_cells_approx_right_lon",
                "value": positive_right_lon,
                "note": "Pozitív cellák hozzávetőleges keleti széle.",
            },
            {
                "metric": "positive_cells_approx_bottom_lat",
                "value": positive_bottom_lat,
                "note": "Pozitív cellák hozzávetőleges déli széle.",
            },
            {
                "metric": "positive_cells_approx_top_lat",
                "value": positive_top_lat,
                "note": "Pozitív cellák hozzávetőleges északi széle.",
            },
        ])

    return profile_rows, row_block_rows, sample_rows


# ============================================================
# 4. FŐ FUTTATÁS
# ============================================================

def run_ghsl_raster_profile() -> None:
    create_output_folder()

    if not GHSL_TIF.exists():
        raise FileNotFoundError(
            f"Nem található a GHSL TIF: {GHSL_TIF}"
        )

    print("GHSL raster megnyitása...")
    with rasterio.open(GHSL_TIF) as dataset:
        print("Metadata profil készítése...")
        profile_rows = profile_raster_metadata(dataset)

        print("Raster értékek blokkos profilozása...")
        value_profile_rows, row_block_rows, sample_rows = profile_raster_values_by_blocks(dataset)

    all_profile_rows = profile_rows + value_profile_rows

    profile = pd.DataFrame(all_profile_rows)
    row_blocks = pd.DataFrame(row_block_rows)
    sample = pd.DataFrame(sample_rows)

    print("Outputok mentése...")

    profile.to_csv(
        OUTPUT_RASTER_PROFILE_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    row_blocks.to_csv(
        OUTPUT_ROW_BLOCK_PROFILE_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    sample.to_csv(
        OUTPUT_POSITIVE_CELL_SAMPLE_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    print()
    print("Kész.")
    print(f"Output mappa: {OUTPUT_FOLDER}")
    print(f"- {OUTPUT_RASTER_PROFILE_CSV.name}")
    print(f"- {OUTPUT_POSITIVE_CELL_SAMPLE_CSV.name}")
    print(f"- {OUTPUT_ROW_BLOCK_PROFILE_CSV.name}")


if __name__ == "__main__":
    run_ghsl_raster_profile()