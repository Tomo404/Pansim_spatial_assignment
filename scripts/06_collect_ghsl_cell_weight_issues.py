"""
06_collect_ghsl_cell_weight_issues.py

Goal:
    Scan all GHSL cell weight summary files produced by script 04.

    For each outputs/ghsl_cells_* folder, read:
        02_settlement_ghsl_cell_weight_summary.csv

    Then collect:
        - non-OK statuses
        - quality_flag != OK
        - fallback methods
        - center fallback cases
        - county/folder-level summary

Output:
    outputs/ghsl_quality_review/01_all_settlement_cell_weight_summaries.csv
    outputs/ghsl_quality_review/02_problematic_settlements_for_review.csv
    outputs/ghsl_quality_review/03_summary_by_output_folder.csv
    outputs/ghsl_quality_review/04_summary_by_method.csv
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd


# ============================================================
# LOCAL RUN CONFIG
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parents[1]

OUTPUTS_DIR = PROJECT_ROOT / "outputs"
REVIEW_OUTPUT_DIR = OUTPUTS_DIR / "ghsl_quality_review"

SUMMARY_FILENAME = "02_settlement_ghsl_cell_weight_summary.csv"


# ============================================================
# HELPERS
# ============================================================

def read_one_summary(summary_path: Path) -> pd.DataFrame:
    """
    Read one 02_settlement_ghsl_cell_weight_summary.csv file.

    Adds:
        output_folder
        summary_path
    """
    df = pd.read_csv(summary_path)

    output_folder = summary_path.parent.name

    df["output_folder"] = output_folder
    df["summary_path"] = str(summary_path)

    # Some older files may not have these columns.
    # Add safe defaults so the script can scan all folders.
    if "status" not in df.columns:
        df["status"] = "UNKNOWN"

    if "cell_weight_method" not in df.columns:
        df["cell_weight_method"] = "UNKNOWN"

    if "quality_flag" not in df.columns:
        df["quality_flag"] = "NOT_AVAILABLE"

    if "geometry_source" not in df.columns:
        df["geometry_source"] = "UNKNOWN"

    if "cell_count" not in df.columns:
        df["cell_count"] = pd.NA

    if "agent_count_settlement" not in df.columns:
        df["agent_count_settlement"] = pd.NA

    if "dwelling_count_settlement" not in df.columns:
        df["dwelling_count_settlement"] = pd.NA

    if "household_count_settlement" not in df.columns:
        df["household_count_settlement"] = pd.NA

    return df


def classify_problem(row: pd.Series) -> str:
    """
    Classify why a settlement should be reviewed.
    """
    status = str(row.get("status", ""))
    method = str(row.get("cell_weight_method", ""))
    quality_flag = str(row.get("quality_flag", ""))

    if status != "OK":
        if "Nominatim returned no geometry" in status:
            return "ERROR_NO_GEOMETRY"
        if "Nominatim failed" in status:
            return "ERROR_NOMINATIM_FAILED"
        if "ConnectTimeout" in status or "ReadTimeout" in status:
            return "ERROR_CONNECTION_TIMEOUT"
        if "NameResolutionError" in status:
            return "ERROR_NAME_RESOLUTION"
        if "NoDataInBounds" in status or "No data found in bounds" in status:
            return "ERROR_NODATA_IN_BOUNDS"
        return "ERROR_OTHER"

    if quality_flag not in ["OK", "NOT_AVAILABLE", "", "nan"]:
        return quality_flag

    if "SETTLEMENT_CENTER_FALLBACK" in method:
        return "CENTER_FALLBACK"

    if "FALLBACK" in method:
        return "THRESHOLD_FALLBACK"

    return "OK"


def find_summary_files() -> list[Path]:
    """
    Find all 02_settlement_ghsl_cell_weight_summary.csv files
    under outputs/ghsl_cells_* folders.
    """
    summary_files = []

    for folder in sorted(OUTPUTS_DIR.glob("ghsl_cells_*")):
        if not folder.is_dir():
            continue

        summary_path = folder / SUMMARY_FILENAME

        if summary_path.exists():
            summary_files.append(summary_path)
        else:
            print(f"WARNING: missing summary file in {folder}")

    return summary_files


# ============================================================
# MAIN
# ============================================================

def main() -> None:
    print("GHSL cell weight quality review")
    print("===============================")
    print(f"Project root: {PROJECT_ROOT}")
    print(f"Outputs dir:  {OUTPUTS_DIR}")
    print(f"Review dir:   {REVIEW_OUTPUT_DIR}")
    print("")

    REVIEW_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    summary_files = find_summary_files()

    if not summary_files:
        raise FileNotFoundError(
            f"No {SUMMARY_FILENAME} files found under {OUTPUTS_DIR}/ghsl_cells_*"
        )

    print(f"Found summary files: {len(summary_files)}")
    for path in summary_files:
        print(f"  {path}")
    print("")

    all_parts = []

    for summary_path in summary_files:
        print(f"Reading: {summary_path}")
        df = read_one_summary(summary_path)
        all_parts.append(df)

    all_summaries = pd.concat(all_parts, ignore_index=True)

    all_summaries["problem_type"] = all_summaries.apply(
        classify_problem,
        axis=1,
    )

    problematic = all_summaries[
        all_summaries["problem_type"] != "OK"
    ].copy()

    # ------------------------------------------------------------
    # Folder-level summary
    # ------------------------------------------------------------

    folder_summary = (
        all_summaries
        .groupby("output_folder", dropna=False)
        .agg(
            settlement_count=("settlement_name", "count"),
            ok_count=("status", lambda s: int((s == "OK").sum())),
            non_ok_count=("status", lambda s: int((s != "OK").sum())),
            review_count=("problem_type", lambda s: int((s != "OK").sum())),
            total_agents=("agent_count_settlement", "sum"),
            total_dwellings=("dwelling_count_settlement", "sum"),
            total_households=("household_count_settlement", "sum"),
        )
        .reset_index()
    )

    # Add specific problem counts per folder.
    problem_counts = (
        all_summaries
        .groupby(["output_folder", "problem_type"], dropna=False)
        .size()
        .reset_index(name="count")
    )

    problem_counts_wide = (
        problem_counts
        .pivot_table(
            index="output_folder",
            columns="problem_type",
            values="count",
            fill_value=0,
            aggfunc="sum",
        )
        .reset_index()
    )

    folder_summary = folder_summary.merge(
        problem_counts_wide,
        on="output_folder",
        how="left",
    )

    # ------------------------------------------------------------
    # Method-level summary
    # ------------------------------------------------------------

    method_summary = (
        all_summaries
        .groupby(["output_folder", "cell_weight_method"], dropna=False)
        .agg(
            settlements=("settlement_name", "count"),
            agents=("agent_count_settlement", "sum"),
            dwellings=("dwelling_count_settlement", "sum"),
            households=("household_count_settlement", "sum"),
            min_cell_count=("cell_count", "min"),
            max_cell_count=("cell_count", "max"),
        )
        .reset_index()
    )

    # ------------------------------------------------------------
    # Write outputs
    # ------------------------------------------------------------

    all_output_path = REVIEW_OUTPUT_DIR / "01_all_settlement_cell_weight_summaries.csv"
    problematic_output_path = REVIEW_OUTPUT_DIR / "02_problematic_settlements_for_review.csv"
    folder_summary_output_path = REVIEW_OUTPUT_DIR / "03_summary_by_output_folder.csv"
    method_summary_output_path = REVIEW_OUTPUT_DIR / "04_summary_by_method.csv"

    all_summaries.to_csv(all_output_path, index=False)
    problematic.to_csv(problematic_output_path, index=False)
    folder_summary.to_csv(folder_summary_output_path, index=False)
    method_summary.to_csv(method_summary_output_path, index=False)

    print("")
    print("Done.")
    print(f"Wrote: {all_output_path}")
    print(f"Wrote: {problematic_output_path}")
    print(f"Wrote: {folder_summary_output_path}")
    print(f"Wrote: {method_summary_output_path}")
    print("")

    print("Quick summary")
    print("-------------")
    print(f"All settlement rows: {len(all_summaries)}")
    print(f"Problematic rows:    {len(problematic)}")
    print("")

    if len(problematic) > 0:
        print("Problem counts:")
        print(problematic["problem_type"].value_counts())
        print("")

        print("Problematic settlements:")
        cols_to_show = [
            "output_folder",
            "settlement_name",
            "status",
            "cell_weight_method",
            "quality_flag",
            "cell_count",
            "agent_count_settlement",
            "problem_type",
        ]

        existing_cols_to_show = [
            col for col in cols_to_show if col in problematic.columns
        ]

        print(problematic[existing_cols_to_show].to_string(index=False))


if __name__ == "__main__":
    main()