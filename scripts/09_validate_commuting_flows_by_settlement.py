"""
09_validate_commuting_flows_by_settlement.py

Goal:
    Validate commuting/workplace flows from the generated agent list.

This script summarizes employed agents by:
    - home settlement
    - workplace settlement
    - same-settlement work
    - other Hungarian settlement work
    - foreign workplace
    - missing / placeholder workplace

The script works in chunks because the full agent list is large.
"""

from __future__ import annotations

from pathlib import Path
from collections import defaultdict

import pandas as pd
import unicodedata
import re
# ============================================================
# LOCAL RUN CONFIG
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parents[1]

AGENTS_CSV = (
    PROJECT_ROOT
    / "data"
    / "raw_agents"
    / "144_agents_with_refined_health_status.csv"
)

OUTPUT_DIR = PROJECT_ROOT / "outputs" / "validation" / "commuting_validation"

CHUNKSIZE = 500_000

# If automatic detection fails, set these manually after checking the printed columns.
EMPLOYMENT_COLUMN = None
WORKPLACE_CODE_COLUMN = None
WORKPLACE_NAME_COLUMN = None
WORKPLACE_COUNTY_COLUMN = None
WORKPLACE_COUNTRY_OR_STATUS_COLUMN = None

# Values/keywords used to identify employed agents.
# You can extend this after seeing the actual value counts.
EMPLOYED_VALUES = {
    "EMP_DOM",
    "EMP_FOREIGN",
    "employed",
    "foglalkoztatott",
}

# Foreign workplace markers.
FOREIGN_KEYWORDS = [
    "foreign",
    "abroad",
    "külföld",
    "kulfold",
    "outside_hungary",
    "not_hungary",
]

MISSING_TEXT_VALUES = {
    "",
    "nan",
    "none",
    "na",
    "n/a",
    "<na>",
    "missing",
    "unknown",
    "no_work",
    "no work",
    "no_workplace",
    "no workplace",
    "no domestic workplace",
    "no_domestic_workplace",
    "placeholder",
}


HOME_COLUMNS = [
    "agent_id",
    "settlement_ksh_code",
    "settlement_name",
    "county_name",
]


EMPLOYMENT_COLUMN_CANDIDATES = [
    "employment_layer_status",
    "economic_activity_status",
    "economic_activity",
    "activity_status",
    "labour_status",
    "employment_status",
    "employment_category",
]

WORKPLACE_CODE_COLUMN_CANDIDATES = [
    "workplace_settlement_ksh_code",
    "workplace_ksh_code",
    "work_settlement_ksh_code",
    "workplace_settlement_code",
    "workplace_ksh",
]

WORKPLACE_NAME_COLUMN_CANDIDATES = [
    "workplace_settlement_name",
    "work_settlement_name",
    "workplace_name",
    "workplace_settlement",
]

WORKPLACE_COUNTY_COLUMN_CANDIDATES = [
    "workplace_county_name",
    "work_county_name",
    "workplace_county",
]

WORKPLACE_COUNTRY_OR_STATUS_COLUMN_CANDIDATES = [
    "workplace_country",
    "employment_layer_status",
    "workplace_country_name",
    "workplace_status",
    "workplace_location_type",
    "foreign_workplace_status",
    "workplace_assignment_status",
]

def canonicalize_settlement_for_matching(value) -> str:
    """
    Normalize settlement names for matching.

    Especially handles Budapest district variants:
        Budapest 11. ker.
        Budapest 11. kerület
        Budapest 11.. kerület
    all become:
        budapest_11
    """
    text = normalize_for_matching(value)

    # Normalize common punctuation/spacing.
    text = text.replace("..", ".")
    text = " ".join(text.split())

    # Budapest district pattern.
    # Examples:
    #   budapest 11. ker.
    #   budapest 11. kerulet
    #   budapest 03. kerulet
    match = re.search(r"budapest\s+0*(\d{1,2})\.?\s*ker", text)

    if match:
        district_number = int(match.group(1))
        return f"budapest_{district_number}"

    return text

def strip_accents(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(
        char for char in normalized
        if not unicodedata.combining(char)
    )


def normalize_for_matching(value) -> str:
    text = normalize_lower(value)
    text = strip_accents(text)
    return text

# ============================================================
# COLUMN DETECTION
# ============================================================

def find_first_existing_column(
    available_columns: list[str],
    manual_column: str | None,
    candidates: list[str],
    required: bool,
    label: str,
) -> str | None:
    """
    Find a usable column by manual setting or candidate list.
    """
    available_set = set(available_columns)

    if manual_column is not None:
        if manual_column not in available_set:
            raise ValueError(
                f"Manual {label} column does not exist: {manual_column}\n"
                f"Available columns:\n{available_columns}"
            )
        return manual_column

    for candidate in candidates:
        if candidate in available_set:
            return candidate

    if required:
        raise ValueError(
            f"Could not automatically detect {label} column.\n"
            f"Please set it manually in the config.\n"
            f"Candidates tried: {candidates}\n"
            f"Available columns:\n{available_columns}"
        )

    return None


def detect_columns() -> dict[str, str | None]:
    """
    Read only the header and detect relevant columns.
    """
    header = pd.read_csv(AGENTS_CSV, nrows=0)
    columns = list(header.columns)

    missing_home_cols = [col for col in HOME_COLUMNS if col not in columns]
    if missing_home_cols:
        raise ValueError(
            f"Missing required home columns: {missing_home_cols}\n"
            f"Available columns:\n{columns}"
        )

    detected = {
        "employment_column": find_first_existing_column(
            available_columns=columns,
            manual_column=EMPLOYMENT_COLUMN,
            candidates=EMPLOYMENT_COLUMN_CANDIDATES,
            required=True,
            label="employment",
        ),
        "workplace_code_column": find_first_existing_column(
            available_columns=columns,
            manual_column=WORKPLACE_CODE_COLUMN,
            candidates=WORKPLACE_CODE_COLUMN_CANDIDATES,
            required=False,
            label="workplace code",
        ),
        "workplace_name_column": find_first_existing_column(
            available_columns=columns,
            manual_column=WORKPLACE_NAME_COLUMN,
            candidates=WORKPLACE_NAME_COLUMN_CANDIDATES,
            required=True,
            label="workplace name",
        ),
        "workplace_county_column": find_first_existing_column(
            available_columns=columns,
            manual_column=WORKPLACE_COUNTY_COLUMN,
            candidates=WORKPLACE_COUNTY_COLUMN_CANDIDATES,
            required=False,
            label="workplace county",
        ),
        "workplace_country_or_status_column": find_first_existing_column(
            available_columns=columns,
            manual_column=WORKPLACE_COUNTRY_OR_STATUS_COLUMN,
            candidates=WORKPLACE_COUNTRY_OR_STATUS_COLUMN_CANDIDATES,
            required=False,
            label="workplace country/status",
        ),
    }

    return detected


# ============================================================
# CLASSIFICATION HELPERS
# ============================================================

def normalize_text(value) -> str:
    if pd.isna(value):
        return ""

    return str(value).strip()


def normalize_lower(value) -> str:
    return normalize_text(value).casefold()


def is_missing_like(value) -> bool:
    text = normalize_lower(value)
    return text in MISSING_TEXT_VALUES


def contains_any_keyword(value, keywords: list[str]) -> bool:
    text = normalize_lower(value)

    for keyword in keywords:
        if keyword.casefold() in text:
            return True

    return False


def build_employed_mask(chunk: pd.DataFrame, employment_column: str) -> pd.Series:
    """
    Select employed agents by exact value.

    Important:
        Do not use substring matching here, because "unemployed"
        contains the word "employed".
    """
    values = chunk[employment_column].astype(str).str.strip().str.casefold()

    allowed_values = {value.casefold() for value in EMPLOYED_VALUES}

    return values.isin(allowed_values)


def classify_workplace_type(
    home_code,
    home_name,
    home_county,
    workplace_code,
    workplace_name,
    workplace_county,
    workplace_country_or_status,
) -> str:
    """
    Classify an employed agent's workplace.
    """
    foreign_signal = (
        contains_any_keyword(workplace_code, FOREIGN_KEYWORDS)
        or contains_any_keyword(workplace_name, FOREIGN_KEYWORDS)
        or contains_any_keyword(workplace_county, FOREIGN_KEYWORDS)
        or contains_any_keyword(workplace_country_or_status, FOREIGN_KEYWORDS)
    )

    if foreign_signal:
        return "foreign_workplace"

    workplace_code_missing = is_missing_like(workplace_code)
    workplace_name_missing = is_missing_like(workplace_name)

    if workplace_code_missing and workplace_name_missing:
        return "missing_or_placeholder_workplace"

    # Best case: compare by settlement code.
    if not workplace_code_missing:
        if normalize_text(home_code) == normalize_text(workplace_code):
            return "same_settlement_domestic_workplace"

        return "other_hungarian_settlement_workplace"

    # Fallback: compare by settlement name + county.
    if not workplace_name_missing:
        same_name = (
                canonicalize_settlement_for_matching(home_name)
                == canonicalize_settlement_for_matching(workplace_name)
        )

        same_county = normalize_for_matching(home_county) == normalize_for_matching(workplace_county)

        if same_name and same_county:
            return "same_settlement_domestic_workplace"

        return "other_hungarian_settlement_workplace"

    return "domestic_workplace_unknown_code"


# ============================================================
# MAIN PROCESSING
# ============================================================

def main() -> None:
    print("Commuting validation by settlement")
    print("===================================")
    print(f"Project root: {PROJECT_ROOT}")
    print(f"Agents CSV:   {AGENTS_CSV}")
    print(f"Output dir:   {OUTPUT_DIR}")
    print("")

    if not AGENTS_CSV.exists():
        raise FileNotFoundError(f"Agent file not found: {AGENTS_CSV}")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    detected = detect_columns()

    print("Detected columns:")
    for key, value in detected.items():
        print(f"  {key}: {value}")
    print("")

    detected_columns_path = OUTPUT_DIR / "00_detected_column_mapping.csv"
    pd.DataFrame(
        [{"field": key, "column": value} for key, value in detected.items()]
    ).to_csv(detected_columns_path, index=False)

    employment_column = detected["employment_column"]
    workplace_code_column = detected["workplace_code_column"]
    workplace_name_column = detected["workplace_name_column"]
    workplace_county_column = detected["workplace_county_column"]
    workplace_country_or_status_column = detected["workplace_country_or_status_column"]

    columns_to_read = set(HOME_COLUMNS)
    columns_to_read.add(employment_column)
    columns_to_read.add(workplace_name_column)

    if workplace_code_column is not None:
        columns_to_read.add(workplace_code_column)

    if workplace_county_column is not None:
        columns_to_read.add(workplace_county_column)

    if workplace_country_or_status_column is not None:
        columns_to_read.add(workplace_country_or_status_column)

    columns_to_read = sorted(columns_to_read)

    status_counter = defaultdict(int)
    home_summary_parts = []
    workplace_summary_parts = []
    flow_parts = []
    employment_value_count_parts = []
    missing_samples = []

    total_rows_read = 0
    total_employed = 0

    for chunk_index, chunk in enumerate(
        pd.read_csv(
            AGENTS_CSV,
            usecols=lambda col: col in columns_to_read,
            chunksize=CHUNKSIZE,
            low_memory=False,
        ),
        start=1,
    ):
        total_rows_read += len(chunk)

        employment_counts = (
            chunk[employment_column]
            .astype(str)
            .value_counts(dropna=False)
            .reset_index()
        )
        employment_counts.columns = ["employment_value", "agent_count"]
        employment_counts["chunk_index"] = chunk_index
        employment_value_count_parts.append(employment_counts)

        employed_mask = build_employed_mask(chunk, employment_column)
        employed = chunk[employed_mask].copy()

        total_employed += len(employed)

        if employed.empty:
            print(f"  processed chunk {chunk_index}, employed rows so far: {total_employed}")
            continue

        if workplace_code_column is None:
            employed["_workplace_code"] = ""
        else:
            employed["_workplace_code"] = employed[workplace_code_column]

        employed["_workplace_name"] = employed[workplace_name_column]

        if workplace_county_column is None:
            employed["_workplace_county"] = ""
        else:
            employed["_workplace_county"] = employed[workplace_county_column]

        if workplace_country_or_status_column is None:
            employed["_workplace_country_or_status"] = ""
        else:
            employed["_workplace_country_or_status"] = employed[workplace_country_or_status_column]

        employed["_workplace_type"] = [
            classify_workplace_type(
                home_code=home_code,
                home_name=home_name,
                home_county=home_county,
                workplace_code=workplace_code,
                workplace_name=workplace_name,
                workplace_county=workplace_county,
                workplace_country_or_status=workplace_country_or_status,
            )
            for (
                home_code,
                home_name,
                home_county,
                workplace_code,
                workplace_name,
                workplace_county,
                workplace_country_or_status,
            )
            in zip(
                employed["settlement_ksh_code"],
                employed["settlement_name"],
                employed["county_name"],
                employed["_workplace_code"],
                employed["_workplace_name"],
                employed["_workplace_county"],
                employed["_workplace_country_or_status"],
            )
        ]

        for workplace_type, count in employed["_workplace_type"].value_counts().items():
            status_counter[workplace_type] += int(count)

        home_summary = (
            employed
            .groupby(
                [
                    "settlement_ksh_code",
                    "settlement_name",
                    "county_name",
                    "_workplace_type",
                ],
                dropna=False,
            )
            .agg(agent_count=("agent_id", "count"))
            .reset_index()
        )
        home_summary_parts.append(home_summary)

        flow = (
            employed
            .groupby(
                [
                    "settlement_ksh_code",
                    "settlement_name",
                    "county_name",
                    "_workplace_code",
                    "_workplace_name",
                    "_workplace_county",
                    "_workplace_type",
                ],
                dropna=False,
            )
            .agg(worker_count=("agent_id", "count"))
            .reset_index()
        )
        flow_parts.append(flow)

        workplace_summary = (
            employed
            .groupby(
                [
                    "_workplace_code",
                    "_workplace_name",
                    "_workplace_county",
                    "_workplace_type",
                ],
                dropna=False,
            )
            .agg(worker_count=("agent_id", "count"))
            .reset_index()
        )
        workplace_summary_parts.append(workplace_summary)

        missing_or_placeholder = employed[
            employed["_workplace_type"] == "missing_or_placeholder_workplace"
        ].copy()

        if len(missing_samples) < 5 and not missing_or_placeholder.empty:
            sample = missing_or_placeholder.head(20).copy()
            missing_samples.append(sample)

        print(f"  processed chunk {chunk_index}, employed rows so far: {total_employed}")

    print("")
    print(f"Total rows read: {total_rows_read}")
    print(f"Total employed rows selected: {total_employed}")

    # ============================================================
    # OUTPUT 01: workplace status summary
    # ============================================================

    workplace_status_summary = pd.DataFrame(
        [
            {"workplace_type": workplace_type, "agent_count": count}
            for workplace_type, count in status_counter.items()
        ]
    ).sort_values("workplace_type")

    total_row = pd.DataFrame(
        [{"workplace_type": "TOTAL_EMPLOYED", "agent_count": total_employed}]
    )

    workplace_status_summary = pd.concat(
        [workplace_status_summary, total_row],
        ignore_index=True,
    )

    workplace_status_summary.to_csv(
        OUTPUT_DIR / "01_employed_agents_workplace_status_summary.csv",
        index=False,
    )

    # ============================================================
    # OUTPUT 02: settlement-to-settlement flows
    # ============================================================

    if flow_parts:
        flows = pd.concat(flow_parts, ignore_index=True)

        flows = (
            flows
            .groupby(
                [
                    "settlement_ksh_code",
                    "settlement_name",
                    "county_name",
                    "_workplace_code",
                    "_workplace_name",
                    "_workplace_county",
                    "_workplace_type",
                ],
                dropna=False,
            )
            .agg(worker_count=("worker_count", "sum"))
            .reset_index()
            .rename(
                columns={
                    "settlement_ksh_code": "home_settlement_ksh_code",
                    "settlement_name": "home_settlement_name",
                    "county_name": "home_county_name",
                    "_workplace_code": "workplace_settlement_ksh_code",
                    "_workplace_name": "workplace_settlement_name",
                    "_workplace_county": "workplace_county_name",
                    "_workplace_type": "workplace_type",
                }
            )
            .sort_values(
                [
                    "home_county_name",
                    "home_settlement_name",
                    "workplace_type",
                    "workplace_settlement_name",
                ],
                kind="stable",
            )
        )
    else:
        flows = pd.DataFrame()

    flows.to_csv(
        OUTPUT_DIR / "02_commuting_flows_settlement_to_settlement.csv",
        index=False,
    )

    # ============================================================
    # OUTPUT 03: home settlement summary
    # ============================================================

    if home_summary_parts:
        home_summary_long = pd.concat(home_summary_parts, ignore_index=True)

        home_summary_long = (
            home_summary_long
            .groupby(
                [
                    "settlement_ksh_code",
                    "settlement_name",
                    "county_name",
                    "_workplace_type",
                ],
                dropna=False,
            )
            .agg(agent_count=("agent_count", "sum"))
            .reset_index()
        )

        home_summary_wide = (
            home_summary_long
            .pivot_table(
                index=["settlement_ksh_code", "settlement_name", "county_name"],
                columns="_workplace_type",
                values="agent_count",
                aggfunc="sum",
                fill_value=0,
            )
            .reset_index()
        )

        workplace_type_cols = [
            col for col in home_summary_wide.columns
            if col not in ["settlement_ksh_code", "settlement_name", "county_name"]
        ]

        home_summary_wide["employed_agents_total"] = home_summary_wide[
            workplace_type_cols
        ].sum(axis=1)

        home_summary_wide = home_summary_wide.rename(
            columns={
                "settlement_ksh_code": "home_settlement_ksh_code",
                "settlement_name": "home_settlement_name",
                "county_name": "home_county_name",
            }
        )

        home_summary_wide = home_summary_wide.sort_values(
            ["home_county_name", "home_settlement_name"],
            kind="stable",
        )
    else:
        home_summary_wide = pd.DataFrame()

    home_summary_wide.to_csv(
        OUTPUT_DIR / "03_commuting_summary_by_home_settlement.csv",
        index=False,
    )

    # ============================================================
    # OUTPUT 04: workplace settlement summary
    # ============================================================

    if workplace_summary_parts:
        workplace_summary = pd.concat(workplace_summary_parts, ignore_index=True)

        workplace_summary = (
            workplace_summary
            .groupby(
                [
                    "_workplace_code",
                    "_workplace_name",
                    "_workplace_county",
                    "_workplace_type",
                ],
                dropna=False,
            )
            .agg(worker_count=("worker_count", "sum"))
            .reset_index()
            .rename(
                columns={
                    "_workplace_code": "workplace_settlement_ksh_code",
                    "_workplace_name": "workplace_settlement_name",
                    "_workplace_county": "workplace_county_name",
                    "_workplace_type": "workplace_type",
                }
            )
            .sort_values(
                ["workplace_type", "workplace_county_name", "workplace_settlement_name"],
                kind="stable",
            )
        )
    else:
        workplace_summary = pd.DataFrame()

    workplace_summary.to_csv(
        OUTPUT_DIR / "04_commuting_summary_by_workplace_settlement.csv",
        index=False,
    )

    # ============================================================
    # OUTPUT 05: foreign workers by home settlement
    # ============================================================

    if not home_summary_wide.empty and "foreign_workplace" in home_summary_wide.columns:
        foreign_by_home = home_summary_wide[
            [
                "home_settlement_ksh_code",
                "home_settlement_name",
                "home_county_name",
                "foreign_workplace",
                "employed_agents_total",
            ]
        ].copy()

        foreign_by_home = foreign_by_home[
            foreign_by_home["foreign_workplace"] > 0
        ].copy()

        foreign_by_home["foreign_worker_share"] = (
            foreign_by_home["foreign_workplace"]
            / foreign_by_home["employed_agents_total"]
        )

        foreign_by_home = foreign_by_home.sort_values(
            ["foreign_workplace", "foreign_worker_share"],
            ascending=[False, False],
            kind="stable",
        )
    else:
        foreign_by_home = pd.DataFrame()

    foreign_by_home.to_csv(
        OUTPUT_DIR / "05_foreign_workers_by_home_settlement.csv",
        index=False,
    )

    # ============================================================
    # OUTPUT 06: missing workplace sample
    # ============================================================

    if missing_samples:
        missing_sample = pd.concat(missing_samples, ignore_index=True)
    else:
        missing_sample = pd.DataFrame()

    missing_sample.to_csv(
        OUTPUT_DIR / "06_missing_or_placeholder_workplace_cases_sample.csv",
        index=False,
    )

    # ============================================================
    # OUTPUT 07: employment value counts
    # ============================================================

    employment_value_counts = pd.concat(
        employment_value_count_parts,
        ignore_index=True,
    )

    employment_value_counts = (
        employment_value_counts
        .groupby("employment_value", dropna=False)
        .agg(agent_count=("agent_count", "sum"))
        .reset_index()
        .sort_values("agent_count", ascending=False)
    )

    employment_value_counts.to_csv(
        OUTPUT_DIR / "07_employment_value_counts.csv",
        index=False,
    )

    print("")
    print("Done.")
    print(f"Wrote: {OUTPUT_DIR / '00_detected_column_mapping.csv'}")
    print(f"Wrote: {OUTPUT_DIR / '01_employed_agents_workplace_status_summary.csv'}")
    print(f"Wrote: {OUTPUT_DIR / '02_commuting_flows_settlement_to_settlement.csv'}")
    print(f"Wrote: {OUTPUT_DIR / '03_commuting_summary_by_home_settlement.csv'}")
    print(f"Wrote: {OUTPUT_DIR / '04_commuting_summary_by_workplace_settlement.csv'}")
    print(f"Wrote: {OUTPUT_DIR / '05_foreign_workers_by_home_settlement.csv'}")
    print(f"Wrote: {OUTPUT_DIR / '06_missing_or_placeholder_workplace_cases_sample.csv'}")
    print(f"Wrote: {OUTPUT_DIR / '07_employment_value_counts.csv'}")


if __name__ == "__main__":
    main()