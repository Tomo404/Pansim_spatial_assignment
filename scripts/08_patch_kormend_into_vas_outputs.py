from pathlib import Path

import pandas as pd
import io

PROJECT_ROOT = Path(__file__).resolve().parents[1]

VAS_OUTPUT_DIR = PROJECT_ROOT / "outputs" / "ghsl_cells_vas"

KORMEND_XLSX = (
    PROJECT_ROOT
    / "data"
    / "reference"
    / "Körmend.xlsx"
)

CELL_WEIGHTS_CSV = VAS_OUTPUT_DIR / "01_settlement_ghsl_cell_weights.csv"
SUMMARY_CSV = VAS_OUTPUT_DIR / "02_settlement_ghsl_cell_weight_summary.csv"

SETTLEMENT_KSH_CODE = "13532"
SETTLEMENT_NAME = "Körmend"

def read_csv_flexible(path: Path) -> pd.DataFrame:
    """
    Read normal CSV files, but also repair the WPS-style case where
    each entire CSV row was saved as one quoted field.
    """
    try:
        df = pd.read_csv(path, encoding="utf-8-sig")
    except UnicodeDecodeError:
        df = pd.read_csv(path, encoding="cp1250")

    # If the whole header is one column containing commas, repair it.
    if len(df.columns) == 1 and "," in str(df.columns[0]):
        print(f"  detected one-column WPS-style CSV, repairing while reading: {path}")

        try:
            raw_text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            raw_text = path.read_text(encoding="cp1250")

        repaired_lines = []

        for line in raw_text.splitlines():
            line = line.strip()

            if line.startswith('"') and line.endswith('"'):
                line = line[1:-1]

            line = line.replace('""', '"')
            repaired_lines.append(line)

        repaired_text = "\n".join(repaired_lines)

        df = pd.read_csv(io.StringIO(repaired_text))

    return df

def read_kormend_xlsx_flexible(path: Path, required_cols: list[str]) -> pd.DataFrame:
    """
    Read Körmend.xlsx even if it was saved as:
    - a normal Excel table with headers
    - a normal Excel table without headers
    - one-column WPS-style comma-separated rows
    """

    # First try normal Excel with header.
    df = pd.read_excel(path)

    # Case 1: normal Excel table already has the required columns.
    if all(col in df.columns for col in required_cols):
        return df

    # Case 2: Excel has an extra unnamed index column.
    unnamed_cols = [col for col in df.columns if str(col).startswith("Unnamed")]
    if unnamed_cols:
        df_without_unnamed = df.drop(columns=unnamed_cols)
        if all(col in df_without_unnamed.columns for col in required_cols):
            return df_without_unnamed

    # Case 3: one-column WPS-style Excel, where each row is one comma-separated string.
    if len(df.columns) == 1:
        print(f"  detected one-column Körmend.xlsx, repairing while reading: {path}")

        raw_values = df.iloc[:, 0].dropna().astype(str).tolist()

        # If the header row became the column name, add it back.
        first_col_name = str(df.columns[0])
        if "," in first_col_name:
            raw_values = [first_col_name] + raw_values

        repaired_text = "\n".join(raw_values)
        repaired_df = pd.read_csv(io.StringIO(repaired_text))

        if all(col in repaired_df.columns for col in required_cols):
            return repaired_df

    # Case 4: Excel table without header, but correct number of columns.
    df_no_header = pd.read_excel(path, header=None)

    if df_no_header.shape[1] == len(required_cols):
        print(f"  detected no-header Körmend.xlsx, assigning expected columns: {path}")
        df_no_header.columns = required_cols
        return df_no_header

    raise ValueError(
        "Could not interpret Körmend.xlsx as a valid cell weight table.\n"
        f"Detected columns: {list(df.columns)}\n"
        f"Expected columns: {required_cols}"
    )

def patch_cell_weights() -> None:
    print("Patching 01_settlement_ghsl_cell_weights.csv...")

    if not KORMEND_XLSX.exists():
        raise FileNotFoundError(f"Körmend patch file not found: {KORMEND_XLSX}")

    if not CELL_WEIGHTS_CSV.exists():
        raise FileNotFoundError(f"Cell weights file not found: {CELL_WEIGHTS_CSV}")

    current = read_csv_flexible(CELL_WEIGHTS_CSV)
    required_cols = list(current.columns)
    kormend_good = read_kormend_xlsx_flexible(KORMEND_XLSX, required_cols)

    missing_cols = [col for col in required_cols if col not in kormend_good.columns]
    if missing_cols:
        raise ValueError(
            "Körmend.xlsx is missing columns required by the current cell weight file: "
            f"{missing_cols}"
        )

    # Keep only the same columns, same order.
    kormend_good = kormend_good[required_cols].copy()

    current["settlement_ksh_code_str"] = current["settlement_ksh_code"].astype(str)
    kormend_good["settlement_ksh_code_str"] = kormend_good["settlement_ksh_code"].astype(str)

    current_kormend = current[
        (current["settlement_ksh_code_str"] == SETTLEMENT_KSH_CODE)
        & (current["settlement_name"].astype(str) == SETTLEMENT_NAME)
    ].copy()

    kormend_good_rows = kormend_good[
        (kormend_good["settlement_ksh_code_str"] == SETTLEMENT_KSH_CODE)
        & (kormend_good["settlement_name"].astype(str) == SETTLEMENT_NAME)
    ].copy()

    print(f"  current Körmend rows: {len(current_kormend)}")
    print(f"  good Körmend rows:    {len(kormend_good_rows)}")

    if kormend_good_rows.empty:
        raise ValueError("No Körmend rows found in Körmend.xlsx.")

    current_without_kormend = current[
        ~(
            (current["settlement_ksh_code_str"] == SETTLEMENT_KSH_CODE)
            & (current["settlement_name"].astype(str) == SETTLEMENT_NAME)
        )
    ].copy()

    current_without_kormend = current_without_kormend.drop(columns=["settlement_ksh_code_str"])
    kormend_good_rows = kormend_good_rows.drop(columns=["settlement_ksh_code_str"])

    patched = pd.concat(
        [current_without_kormend, kormend_good_rows],
        ignore_index=True,
    )

    if "cell_id" in patched.columns:
        patched = patched.sort_values(
            ["settlement_ksh_code", "cell_id"],
            kind="stable",
        ).reset_index(drop=True)
    else:
        patched = patched.sort_values(
            ["settlement_ksh_code"],
            kind="stable",
        ).reset_index(drop=True)

    backup_path = CELL_WEIGHTS_CSV.with_name(
        "01_settlement_ghsl_cell_weights_before_kormend_patch.csv"
    )

    current.drop(columns=["settlement_ksh_code_str"]).to_csv(backup_path, index=False, encoding="utf-8-sig")
    patched.to_csv(CELL_WEIGHTS_CSV, index=False, encoding="utf-8-sig")

    kormend_after = patched[
        (patched["settlement_ksh_code"].astype(str) == SETTLEMENT_KSH_CODE)
        & (patched["settlement_name"].astype(str) == SETTLEMENT_NAME)
    ].copy()

    cell_weight_sum = kormend_after["cell_weight"].sum()

    print(f"  patched Körmend rows: {len(kormend_after)}")
    print(f"  patched Körmend cell_weight_sum: {cell_weight_sum}")
    print(f"  backup written: {backup_path}")
    print(f"  patched written: {CELL_WEIGHTS_CSV}")

    if abs(cell_weight_sum - 1.0) > 1e-6:
        raise ValueError(
            f"Körmend cell_weight_sum is not 1.0 after patch: {cell_weight_sum}"
        )


def patch_summary() -> None:
    print("Patching 02_settlement_ghsl_cell_weight_summary.csv...")

    if not SUMMARY_CSV.exists():
        raise FileNotFoundError(f"Summary file not found: {SUMMARY_CSV}")

    summary = read_csv_flexible(SUMMARY_CSV)

    summary["settlement_ksh_code_str"] = summary["settlement_ksh_code"].astype(str)

    summary_without_kormend = summary[
        ~(
            (summary["settlement_ksh_code_str"] == SETTLEMENT_KSH_CODE)
            & (summary["settlement_name"].astype(str) == SETTLEMENT_NAME)
        )
    ].copy()

    summary_without_kormend = summary_without_kormend.drop(
        columns=["settlement_ksh_code_str"]
    )

    # This is the known-good Körmend summary row.
    kormend_summary_values = {
        "settlement_ksh_code": 13532,
        "settlement_name": "Körmend",
        "status": "OK",
        "geometry_source": "NOMINATIM",
        "cell_weight_method": "GHSL_POP_GE_3_NORMALIZED_WITHIN_SETTLEMENT",
        "cell_count": 936,
        "settlement_ghsl_population": 10784.180879611988,
        "cell_weight_sum": 1.0,
        "agent_count_settlement": 10438,
        "dwelling_count_settlement": 4520,
        "household_count_settlement": 4520,
        "quality_flag": "OK",
    }

    # Make sure the row has exactly the same columns as the current summary.
    kormend_summary_row = {
        col: kormend_summary_values.get(col, pd.NA)
        for col in summary_without_kormend.columns
    }

    patched_summary = pd.concat(
        [
            summary_without_kormend,
            pd.DataFrame([kormend_summary_row]),
        ],
        ignore_index=True,
    )

    patched_summary = patched_summary.sort_values(
        ["settlement_ksh_code"],
        kind="stable",
    ).reset_index(drop=True)

    backup_path = SUMMARY_CSV.with_name(
        "02_settlement_ghsl_cell_weight_summary_before_kormend_patch.csv"
    )

    summary.drop(columns=["settlement_ksh_code_str"]).to_csv(backup_path, index=False, encoding="utf-8-sig")
    patched_summary.to_csv(SUMMARY_CSV, index=False, encoding="utf-8-sig")

    print(f"  backup written: {backup_path}")
    print(f"  patched written: {SUMMARY_CSV}")


def validate_patch() -> None:
    print("Validating patch...")

    cell_weights = read_csv_flexible(CELL_WEIGHTS_CSV)
    summary = read_csv_flexible(SUMMARY_CSV)

    kormend_cells = cell_weights[
        (cell_weights["settlement_ksh_code"].astype(str) == SETTLEMENT_KSH_CODE)
        & (cell_weights["settlement_name"].astype(str) == SETTLEMENT_NAME)
    ].copy()

    kormend_summary = summary[
        (summary["settlement_ksh_code"].astype(str) == SETTLEMENT_KSH_CODE)
        & (summary["settlement_name"].astype(str) == SETTLEMENT_NAME)
    ].copy()

    if len(kormend_summary) != 1:
        raise ValueError(
            f"Expected exactly one Körmend summary row, got {len(kormend_summary)}"
        )

    cell_count_from_cells = len(kormend_cells)
    cell_count_from_summary = int(kormend_summary["cell_count"].iloc[0])
    cell_weight_sum = kormend_cells["cell_weight"].sum()

    print(f"  Körmend cell rows:       {cell_count_from_cells}")
    print(f"  Körmend summary count:   {cell_count_from_summary}")
    print(f"  Körmend cell weight sum: {cell_weight_sum}")

    if cell_count_from_cells != cell_count_from_summary:
        raise ValueError(
            f"Cell count mismatch: cells={cell_count_from_cells}, "
            f"summary={cell_count_from_summary}"
        )

    if abs(cell_weight_sum - 1.0) > 1e-6:
        raise ValueError(
            f"Cell weight sum mismatch: {cell_weight_sum}"
        )

    print("Validation OK.")


def main() -> None:
    patch_cell_weights()
    print("")
    patch_summary()
    print("")
    validate_patch()
    print("")
    print("Done. Körmend patch completed.")


if __name__ == "__main__":
    main()