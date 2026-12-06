
from pathlib import Path
from collections import Counter
import csv

# ============================================================
# 35a - VALIDATE NEW AGENTS AGAINST EXISTING GHSL
# ============================================================

ROOT = Path(__file__).resolve().parent.parent

# You copied the new 157 file to the old autumn path.
AGENTS = ROOT / (
    "data/raw_agents/"
    "157_agents_with_optimized_health_status.csv"
)

OUTPUTS = ROOT / "outputs"

REPORT_DIR = OUTPUTS / "ghsl_157_validation"
REPORT_DIR.mkdir(parents=True, exist_ok=True)

SUMMARY_CSV = REPORT_DIR / "01_ghsl_157_summary.csv"
COUNTY_CSV = REPORT_DIR / "02_ghsl_157_by_area.csv"

EXPECTED_AGENTS = 9_597_574
EXPECTED_DWELLINGS = 4_008_882

AREA_SLUGS = [
    "bacs_kiskun",
    "baranya",
    "bekes",
    "borsod_abauj_zemplen",
    "budapest",
    "csongrad_csanad",
    "fejer",
    "gyor_moson_sopron",
    "hajdu_bihar",
    "heves",
    "jasz_nagykun_szolnok",
    "komarom_esztergom",
    "nograd",
    "pest",
    "somogy",
    "szabolcs_szatmar_bereg",
    "tolna",
    "vas",
    "veszprem",
    "zala",
]


def clean(value):
    return str(value).strip()


def write_report(path, rows):
    if not rows:
        return

    with path.open(
        "w", encoding="utf-8-sig", newline=""
    ) as f:
        writer = csv.DictWriter(
            f, fieldnames=list(rows[0])
        )
        writer.writeheader()
        writer.writerows(rows)


def main():
    if not AGENTS.is_file():
        raise FileNotFoundError(AGENTS)

    print("1/4 Checking existing GHSL assignment files...")

    area_files = []

    for slug in AREA_SLUGS:
        path = OUTPUTS / (
            f"residence_assignment_{slug}/"
            "04_dwelling_residence_cells.csv"
        )

        if not path.is_file():
            raise FileNotFoundError(
                f"Missing canonical GHSL file: {path}"
            )

        area_files.append((slug, path))

    print(f"Found {len(area_files)} canonical area files.")

    # --------------------------------------------------------
    # Read new agent list and collect unique dwelling IDs.
    # No individual agent rows are stored.
    # --------------------------------------------------------

    print("2/4 Reading current agents...")

    dwellings = {}
    agents_by_county = Counter()
    employment = Counter()
    school = Counter()

    total_agents = 0
    blank_dwelling_rows = 0
    inconsistent_dwelling_settlement = 0

    with AGENTS.open(
        "r", encoding="utf-8-sig", newline=""
    ) as f:
        reader = csv.DictReader(f)

        required = {
            "agent_id",
            "dwelling_id",
            "settlement_ksh_code",
            "county_name",
            "employment_layer_status",
            "school_attendance_status",
        }

        missing = required - set(reader.fieldnames or [])

        if missing:
            raise ValueError(
                f"Missing agent columns: {missing}"
            )

        for row in reader:
            total_agents += 1

            dwelling = clean(row["dwelling_id"])
            ksh = clean(row["settlement_ksh_code"])
            county = clean(row["county_name"])

            agents_by_county[county] += 1

            employment[
                clean(row["employment_layer_status"])
            ] += 1

            school[
                clean(row["school_attendance_status"])
            ] += 1

            if not dwelling:
                blank_dwelling_rows += 1
                continue

            previous = dwellings.get(dwelling)

            if previous is None:
                # Value: [settlement KSH, number of agents,
                #         whether old GHSL mapping was found]
                dwellings[dwelling] = [ksh, 1, False]

            else:
                previous[1] += 1

                if previous[0] != ksh:
                    inconsistent_dwelling_settlement += 1

            if total_agents % 1_000_000 == 0:
                print(
                    f"  Agents: {total_agents:,}; "
                    f"unique dwellings: {len(dwellings):,}",
                    flush=True,
                )

    print("3/4 Validating old dwelling-cell assignments...")

    area_rows = []

    old_rows = 0
    matched_dwelling_rows = 0
    matched_agents = 0
    missing_from_new = 0
    mismatched_ksh = 0
    missing_cell = 0
    duplicate_old_dwelling = 0

    for slug, path in area_files:
        area_count = Counter()

        with path.open(
            "r", encoding="utf-8-sig", newline=""
        ) as f:
            reader = csv.DictReader(f)

            required = {
                "dwelling_id",
                "settlement_ksh_code",
                "cell_id",
            }

            missing = required - set(
                reader.fieldnames or []
            )

            if missing:
                raise ValueError(
                    f"{path}: missing columns {missing}"
                )

            for row in reader:
                old_rows += 1
                area_count["old_dwelling_rows"] += 1

                dwelling = clean(row["dwelling_id"])
                old_ksh = clean(
                    row["settlement_ksh_code"]
                )
                cell = clean(row["cell_id"])

                if not cell:
                    missing_cell += 1
                    area_count["missing_cell"] += 1

                new_record = dwellings.get(dwelling)

                if new_record is None:
                    missing_from_new += 1
                    area_count["missing_from_new"] += 1
                    continue

                if new_record[2]:
                    duplicate_old_dwelling += 1
                    area_count["duplicate_old"] += 1
                    continue

                new_record[2] = True
                matched_dwelling_rows += 1
                matched_agents += new_record[1]

                area_count["matched_dwellings"] += 1
                area_count["matched_agents"] += new_record[1]

                if new_record[0] != old_ksh:
                    mismatched_ksh += 1
                    area_count["ksh_mismatch"] += 1

        area_rows.append({
            "area_slug": slug,
            "old_dwelling_rows": area_count[
                "old_dwelling_rows"
            ],
            "matched_dwellings": area_count[
                "matched_dwellings"
            ],
            "matched_agents": area_count[
                "matched_agents"
            ],
            "missing_from_new": area_count[
                "missing_from_new"
            ],
            "ksh_mismatch": area_count[
                "ksh_mismatch"
            ],
            "missing_cell": area_count[
                "missing_cell"
            ],
            "duplicate_old": area_count[
                "duplicate_old"
            ],
        })

        print(
            f"  {slug}: "
            f"{area_count['matched_dwellings']:,} "
            f"dwellings matched",
            flush=True,
        )

    unmatched_new = sum(
        1 for record in dwellings.values()
        if not record[2]
    )

    print("4/4 Writing summary...")

    summary = [
        ("total_agents", total_agents),
        ("unique_new_dwellings", len(dwellings)),
        ("old_ghsl_dwelling_rows", old_rows),
        ("matched_dwellings", matched_dwelling_rows),
        ("agents_with_old_ghsl_mapping", matched_agents),
        ("unmatched_new_dwellings", unmatched_new),
        ("old_dwellings_missing_in_new", missing_from_new),
        ("settlement_ksh_mismatches", mismatched_ksh),
        ("missing_ghsl_cells", missing_cell),
        ("duplicate_old_dwelling_ids", duplicate_old_dwelling),
        ("blank_dwelling_agent_rows", blank_dwelling_rows),
        (
            "inconsistent_new_dwelling_settlement",
            inconsistent_dwelling_settlement,
        ),
        ("area_files_checked", len(area_files)),
    ]

    for status, count in sorted(employment.items()):
        summary.append(
            (f"employment__{status}", count)
        )

    for status, count in sorted(school.items()):
        summary.append(
            (f"school__{status}", count)
        )

    summary_rows = [
        {"metric": name, "value": value}
        for name, value in summary
    ]

    write_report(SUMMARY_CSV, summary_rows)
    write_report(COUNTY_CSV, area_rows)

    print("\n" + "=" * 65)
    print("PANSIM - 157 vs EXISTING GHSL")
    print("=" * 65)

    for name, value in summary:
        print(f"{name}: {value:,}")

    accepted = (
        total_agents == EXPECTED_AGENTS
        and len(dwellings) == EXPECTED_DWELLINGS
        and old_rows == EXPECTED_DWELLINGS
        and matched_dwelling_rows == EXPECTED_DWELLINGS
        and matched_agents == EXPECTED_AGENTS
        and unmatched_new == 0
        and missing_from_new == 0
        and mismatched_ksh == 0
        and missing_cell == 0
        and duplicate_old_dwelling == 0
        and blank_dwelling_rows == 0
        and inconsistent_dwelling_settlement == 0
    )

    print("\nGHSL compatibility:",
          "PASS" if accepted else "REVIEW REQUIRED")

    print("\nReports:")
    print(SUMMARY_CSV)
    print(COUNTY_CSV)


if __name__ == "__main__":
    main()
