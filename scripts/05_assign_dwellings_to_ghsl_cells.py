"""
05_assign_dwellings_to_ghsl_cells.py

Goal:
    Assign actual dwelling_id values to GHSL/GHS-POP cells for selected settlements,
    then attach the residence cell information back to the agents.

Input:
    1. Current full agent list:
       data/raw_agents/144_agents_with_refined_health_status.csv

    2. GHSL cell weight table from previous script:
       outputs/ghsl_cells/01_settlement_ghsl_cell_weights.csv

Output:
    outputs/residence_assignment/04_dwelling_residence_cells.csv
    outputs/residence_assignment/05_agents_with_residence_cells_selected_settlements.csv
    outputs/residence_assignment/06_residence_assignment_validation_by_cell.csv
    outputs/residence_assignment/07_residence_assignment_summary.csv

Important:
    This script processes one selected county/output area at a time.
    Set AREA_SLUG and AREA_NAME in the local config before running.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd


# ============================================================
# LOCAL RUN CONFIG
# ============================================================
PROJECT_ROOT = Path(__file__).resolve().parents[1]

AGENTS_CSV = PROJECT_ROOT / "data" / "raw_agents" / "144_agents_with_refined_health_status.csv"

AREA_SLUG = "bacs_kiskun"
AREA_NAME = "Bács-Kiskun"

CELL_WEIGHTS_CSV = (
    PROJECT_ROOT
    / "outputs"
    / f"ghsl_cells_{AREA_SLUG}"
    / "01_settlement_ghsl_cell_weights.csv"
)

OUTPUT_DIR = PROJECT_ROOT / "outputs" / f"residence_assignment_{AREA_SLUG}"

RUN_MODE = "county"
TEST_SETTLEMENTS = ["Mohács"]
TEST_COUNTIES = [AREA_NAME]

CHUNKSIZE = 500_000
RANDOM_SEED = 42

AGENT_COLUMNS = [
    "agent_id",
    "dwelling_id",
    "household_id",
    "settlement_ksh_code",
    "settlement_name",
    "county_name",
    "settlement_type",
]


# ============================================================
# READ SELECTED AGENTS
# ============================================================

def read_selected_agents(allowed_settlement_codes: set[str]) -> pd.DataFrame:
    """
    Read only agents from the selected run mode AND only from settlements
    that have successful GHSL cell weights.

    This avoids failing on settlements where the 04 script could not create
    valid GHSL cells.
    """
    selected_chunks = []

    print("Reading selected agents from full agent list...")
    print(f"Run mode: {RUN_MODE}")
    print(f"Allowed settlements with GHSL cells: {len(allowed_settlement_codes)}")

    if RUN_MODE == "settlement":
        wanted_names = {name.casefold() for name in TEST_SETTLEMENTS}
        print(f"Selected settlements: {TEST_SETTLEMENTS}")

    elif RUN_MODE == "county":
        wanted_counties = {county.casefold() for county in TEST_COUNTIES}
        print(f"Selected counties: {TEST_COUNTIES}")

    else:
        raise ValueError(
            f"Unknown RUN_MODE: {RUN_MODE}. Use 'settlement' or 'county'."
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
        chunk["settlement_ksh_code_str"] = chunk["settlement_ksh_code"].astype(str)

        if RUN_MODE == "settlement":
            selected = chunk[
                chunk["settlement_name_str"].str.casefold().isin(wanted_names)
                & chunk["settlement_ksh_code_str"].isin(allowed_settlement_codes)
            ].copy()

        elif RUN_MODE == "county":
            selected = chunk[
                chunk["county_name_str"].str.casefold().isin(wanted_counties)
                & chunk["settlement_ksh_code_str"].isin(allowed_settlement_codes)
            ].copy()

        else:
            raise ValueError(f"Unknown RUN_MODE: {RUN_MODE}")

        if not selected.empty:
            selected = selected.drop(
                columns=[
                    "settlement_name_str",
                    "county_name_str",
                    "settlement_ksh_code_str",
                ]
            )
            selected_chunks.append(selected)

        selected_so_far = sum(len(part) for part in selected_chunks)
        print(f"  processed chunk {i}, selected agents so far: {selected_so_far}")

    if not selected_chunks:
        raise ValueError(
            "No agents found after applying RUN_MODE and successful-cell filters."
        )

    selected_agents = pd.concat(selected_chunks, ignore_index=True)

    print(f"Selected agents total: {len(selected_agents)}")
    print(f"Selected settlements total: {selected_agents['settlement_ksh_code'].nunique()}")
    return selected_agents

# ============================================================
# DWELLING TABLE
# ============================================================

def build_dwelling_table(selected_agents: pd.DataFrame) -> pd.DataFrame:
    """
    Create one row per dwelling_id.

    The residence cell will be assigned to dwelling_id, not directly to agent_id.
    Later all agents inherit the residence cell through dwelling_id.
    """
    print("Building dwelling table...")

    group_cols = [
        "settlement_ksh_code",
        "settlement_name",
        "county_name",
        "settlement_type",
        "dwelling_id",
    ]

    dwellings = (
        selected_agents
        .groupby(group_cols, dropna=False)
        .agg(
            dwelling_agent_count=("agent_id", "count"),
            dwelling_household_count=("household_id", "nunique"),
        )
        .reset_index()
    )

    if dwellings["dwelling_id"].isna().any():
        raise ValueError("Some selected agents have missing dwelling_id.")

    print(f"Unique dwellings: {len(dwellings)}")
    return dwellings


# ============================================================
# ALLOCATION
# ============================================================

def largest_remainder_integer_allocation(
    weights: pd.Series,
    total_items: int,
) -> np.ndarray:
    """
    Convert fractional cell weights into integer dwelling counts.

    Example:
        weights sum to 1.0
        total_items = number of dwellings in settlement

    Returns:
        integer array whose sum equals total_items
    """
    raw = weights.to_numpy(dtype=float) * total_items
    base = np.floor(raw).astype(int)

    remaining = total_items - base.sum()

    if remaining < 0:
        raise ValueError("Base allocation exceeded total_items. This should not happen.")

    remainders = raw - base

    if remaining > 0:
        # Cells with largest fractional remainders receive the extra dwellings.
        extra_indices = np.argsort(-remainders)[:remaining]
        base[extra_indices] += 1

    if base.sum() != total_items:
        raise ValueError(
            f"Allocation sum mismatch: got {base.sum()}, expected {total_items}"
        )

    return base


def assign_dwellings_to_cells(
    dwellings: pd.DataFrame,
    cell_weights: pd.DataFrame,
) -> pd.DataFrame:
    """
    Assign each dwelling_id to exactly one GHSL cell.

    Assignment is settlement-specific:
        within each settlement, cell counts are determined from cell_weight.
    """
    rng = np.random.default_rng(RANDOM_SEED)
    assigned_parts = []

    settlement_cols = ["settlement_ksh_code", "settlement_name"]

    for settlement_key, dwelling_group in dwellings.groupby(settlement_cols, dropna=False):
        settlement_ksh_code, settlement_name = settlement_key

        print(f"Assigning dwellings for settlement: {settlement_name}")

        cells = cell_weights[
            (cell_weights["settlement_ksh_code"].astype(str) == str(settlement_ksh_code))
            & (cell_weights["settlement_name"].astype(str) == str(settlement_name))
        ].copy()

        if cells.empty:
            raise ValueError(
                f"No GHSL cell weights found for settlement: {settlement_name}"
            )

        dwelling_group = dwelling_group.copy()
        dwelling_group = dwelling_group.sample(
            frac=1.0,
            random_state=RANDOM_SEED,
        ).reset_index(drop=True)

        n_dwellings = len(dwelling_group)

        cell_dwelling_counts = largest_remainder_integer_allocation(
            weights=cells["cell_weight"],
            total_items=n_dwellings,
        )

        repeated_cell_indices = np.repeat(cells.index.to_numpy(), cell_dwelling_counts)

        if len(repeated_cell_indices) != n_dwellings:
            raise ValueError(
                f"Repeated cell count mismatch for {settlement_name}: "
                f"{len(repeated_cell_indices)} vs {n_dwellings}"
            )

        # Shuffle assigned cells so dwellings are not assigned in strictly spatial/order order.
        rng.shuffle(repeated_cell_indices)

        assigned_cells = cells.loc[repeated_cell_indices].reset_index(drop=True)

        dwelling_assigned = pd.concat(
            [
                dwelling_group.reset_index(drop=True),
                assigned_cells[
                    [
                        "cell_id",
                        "grid_x_index",
                        "grid_y_index",
                        "longitude",
                        "latitude",
                        "ghsl_population",
                        "settlement_ghsl_population",
                        "cell_weight",
                        "cell_weight_method",
                        "geometry_source",
                    ]
                ].reset_index(drop=True),
            ],
            axis=1,
        )

        dwelling_assigned["residence_assignment_method"] = (
            "DWELLING_TO_GHSL_CELL_BY_LARGEST_REMAINDER_WEIGHT"
        )

        assigned_parts.append(dwelling_assigned)

        print(f"  dwellings assigned: {len(dwelling_assigned)}")
        print(f"  GHSL cells used: {dwelling_assigned['cell_id'].nunique()}")

    assigned_dwellings = pd.concat(assigned_parts, ignore_index=True)
    return assigned_dwellings


# ============================================================
# ATTACH TO AGENTS
# ============================================================

def attach_residence_cells_to_agents(
    selected_agents: pd.DataFrame,
    assigned_dwellings: pd.DataFrame,
) -> pd.DataFrame:
    """
    Join residence cell columns back to selected agents by dwelling_id.
    """
    print("Attaching residence cells to agents...")

    residence_cols = [
        "dwelling_id",
        "cell_id",
        "grid_x_index",
        "grid_y_index",
        "longitude",
        "latitude",
        "ghsl_population",
        "settlement_ghsl_population",
        "cell_weight",
        "cell_weight_method",
        "geometry_source",
        "residence_assignment_method",
    ]

    agents_with_residence = selected_agents.merge(
        assigned_dwellings[residence_cols],
        on="dwelling_id",
        how="left",
        validate="many_to_one",
    )

    missing_cell_count = agents_with_residence["cell_id"].isna().sum()
    if missing_cell_count > 0:
        raise ValueError(f"Some agents did not receive residence cell: {missing_cell_count}")

    return agents_with_residence


# ============================================================
# VALIDATION
# ============================================================

def validate_assignment(
    selected_agents: pd.DataFrame,
    assigned_dwellings: pd.DataFrame,
    agents_with_residence: pd.DataFrame,
    cell_weights: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Create validation tables.
    """
    print("Creating validation outputs...")

    # Cell-level actual assigned dwelling and agent counts.
    assigned_by_cell = (
        agents_with_residence
        .groupby(
            [
                "settlement_ksh_code",
                "settlement_name",
                "cell_id",
                "grid_x_index",
                "grid_y_index",
                "longitude",
                "latitude",
            ],
            dropna=False,
        )
        .agg(
            assigned_agents=("agent_id", "count"),
            assigned_dwellings=("dwelling_id", "nunique"),
            assigned_households=("household_id", "nunique"),
        )
        .reset_index()
    )

    expected_cols = [
        "settlement_ksh_code",
        "settlement_name",
        "cell_id",
        "cell_weight",
        "expected_agents_in_cell",
        "expected_dwellings_in_cell",
        "expected_households_in_cell",
        "ghsl_population",
        "settlement_ghsl_population",
    ]

    validation_by_cell = assigned_by_cell.merge(
        cell_weights[expected_cols],
        on=["settlement_ksh_code", "settlement_name", "cell_id"],
        how="left",
        validate="one_to_one",
    )

    validation_by_cell["dwelling_diff_actual_minus_expected"] = (
        validation_by_cell["assigned_dwellings"]
        - validation_by_cell["expected_dwellings_in_cell"]
    )

    validation_by_cell["agent_diff_actual_minus_expected"] = (
        validation_by_cell["assigned_agents"]
        - validation_by_cell["expected_agents_in_cell"]
    )

    # Check that every dwelling maps to exactly one cell.
    dwelling_cell_counts = (
        assigned_dwellings
        .groupby("dwelling_id", dropna=False)["cell_id"]
        .nunique()
    )

    max_cells_per_dwelling = int(dwelling_cell_counts.max())

    summary_rows = [
        {
            "metric": "selected_agents_total",
            "value": len(selected_agents),
        },
        {
            "metric": "agents_with_residence_total",
            "value": len(agents_with_residence),
        },
        {
            "metric": "selected_unique_dwellings",
            "value": selected_agents["dwelling_id"].nunique(),
        },
        {
            "metric": "assigned_unique_dwellings",
            "value": assigned_dwellings["dwelling_id"].nunique(),
        },
        {
            "metric": "selected_unique_households",
            "value": selected_agents["household_id"].nunique(),
        },
        {
            "metric": "agents_missing_cell_id",
            "value": int(agents_with_residence["cell_id"].isna().sum()),
        },
        {
            "metric": "max_cells_per_dwelling",
            "value": max_cells_per_dwelling,
        },
        {
            "metric": "used_cells",
            "value": agents_with_residence["cell_id"].nunique(),
        },
        {
            "metric": "available_cells",
            "value": cell_weights["cell_id"].nunique(),
        },
        {
            "metric": "assigned_dwellings_sum",
            "value": validation_by_cell["assigned_dwellings"].sum(),
        },
        {
            "metric": "assigned_agents_sum",
            "value": validation_by_cell["assigned_agents"].sum(),
        },
        {
            "metric": "cell_weight_sum_available_cells",
            "value": cell_weights["cell_weight"].sum(),
        },
    ]

    validation_summary = pd.DataFrame(summary_rows)

    return validation_by_cell, validation_summary

def create_method_summary(
    assigned_dwellings: pd.DataFrame,
    agents_with_residence: pd.DataFrame,
    cell_weights: pd.DataFrame,
) -> pd.DataFrame:
    """
    Summarize how many settlements/cells/dwellings/agents used each cell weight method.
    This is especially useful after adding fallback methods.
    """
    cell_method_summary = (
        cell_weights
        .groupby("cell_weight_method", dropna=False)
        .agg(
            settlements=("settlement_ksh_code", "nunique"),
            cells=("cell_id", "nunique"),
            cell_weight_sum=("cell_weight", "sum"),
        )
        .reset_index()
    )

    dwelling_method_summary = (
        assigned_dwellings
        .groupby("cell_weight_method", dropna=False)
        .agg(
            assigned_dwellings=("dwelling_id", "nunique"),
            assigned_dwelling_agents=("dwelling_agent_count", "sum"),
        )
        .reset_index()
    )

    agent_method_summary = (
        agents_with_residence
        .groupby("cell_weight_method", dropna=False)
        .agg(
            assigned_agents=("agent_id", "count"),
            assigned_households=("household_id", "nunique"),
        )
        .reset_index()
    )

    method_summary = (
        cell_method_summary
        .merge(dwelling_method_summary, on="cell_weight_method", how="outer")
        .merge(agent_method_summary, on="cell_weight_method", how="outer")
        .fillna(0)
    )

    return method_summary

# ============================================================
# MAIN
# ============================================================

def main() -> None:
    print("Residence assignment prototype")
    print("==============================")
    print(f"Project root:      {PROJECT_ROOT}")
    print(f"Agents CSV:        {AGENTS_CSV}")
    print(f"Cell weights CSV:  {CELL_WEIGHTS_CSV}")
    print(f"Output dir:        {OUTPUT_DIR}")
    print(f"Run mode:          {RUN_MODE}")
    print(f"Settlements:       {TEST_SETTLEMENTS}")
    print(f"Counties:          {TEST_COUNTIES}")
    print("")

    if not AGENTS_CSV.exists():
        raise FileNotFoundError(f"Agent CSV not found: {AGENTS_CSV}")

    if not CELL_WEIGHTS_CSV.exists():
        raise FileNotFoundError(f"Cell weights CSV not found: {CELL_WEIGHTS_CSV}")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Reading GHSL cell weights...")
    cell_weights = pd.read_csv(CELL_WEIGHTS_CSV)

    # Keep only selected run mode from the cell weight table.
    if RUN_MODE == "settlement":
        wanted_names = {name.casefold() for name in TEST_SETTLEMENTS}
        cell_weights = cell_weights[
            cell_weights["settlement_name"].astype(str).str.casefold().isin(wanted_names)
        ].copy()

    elif RUN_MODE == "county":
        wanted_counties = {county.casefold() for county in TEST_COUNTIES}
        cell_weights = cell_weights[
            cell_weights["county_name"].astype(str).str.casefold().isin(wanted_counties)
        ].copy()

    else:
        raise ValueError(
            f"Unknown RUN_MODE: {RUN_MODE}. Use 'settlement' or 'county'."
        )

    if cell_weights.empty:
        raise ValueError(
            "No cell weights found for selected RUN_MODE / settlements / counties."
        )

    allowed_settlement_codes = set(
        cell_weights["settlement_ksh_code"].astype(str).unique()
    )

    print(f"Cell weight rows: {len(cell_weights)}")
    print(f"Settlements with cell weights: {len(allowed_settlement_codes)}")
    print("")

    selected_agents = read_selected_agents(
        allowed_settlement_codes=allowed_settlement_codes
    )

    dwellings = build_dwelling_table(selected_agents)

    assigned_dwellings = assign_dwellings_to_cells(
        dwellings=dwellings,
        cell_weights=cell_weights,
    )

    agents_with_residence = attach_residence_cells_to_agents(
        selected_agents=selected_agents,
        assigned_dwellings=assigned_dwellings,
    )

    validation_by_cell, validation_summary = validate_assignment(
        selected_agents=selected_agents,
        assigned_dwellings=assigned_dwellings,
        agents_with_residence=agents_with_residence,
        cell_weights=cell_weights,
    )
    method_summary = create_method_summary(
        assigned_dwellings=assigned_dwellings,
        agents_with_residence=agents_with_residence,
        cell_weights=cell_weights,
    )

    dwelling_output_path = OUTPUT_DIR / "04_dwelling_residence_cells.csv"
    agent_output_path = OUTPUT_DIR / "05_agents_with_residence_cells_selected_settlements.csv"
    validation_cell_path = OUTPUT_DIR / "06_residence_assignment_validation_by_cell.csv"
    validation_summary_path = OUTPUT_DIR / "07_residence_assignment_summary.csv"
    method_summary_path = OUTPUT_DIR / "08_residence_assignment_summary_by_method.csv"

    assigned_dwellings.to_csv(dwelling_output_path, index=False)
    agents_with_residence.to_csv(agent_output_path, index=False)
    validation_by_cell.to_csv(validation_cell_path, index=False)
    validation_summary.to_csv(validation_summary_path, index=False)
    method_summary.to_csv(method_summary_path, index=False)

    print("")
    print("Done.")
    print(f"Wrote: {dwelling_output_path}")
    print(f"Wrote: {agent_output_path}")
    print(f"Wrote: {validation_cell_path}")
    print(f"Wrote: {validation_summary_path}")
    print(f"Wrote: {method_summary_path}")

if __name__ == "__main__":
    main()