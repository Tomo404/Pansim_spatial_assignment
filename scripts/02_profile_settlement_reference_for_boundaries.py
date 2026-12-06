from pathlib import Path
import unicodedata

import pandas as pd


# ============================================================
# 1. PATH BEÁLLÍTÁSOK
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parents[1]

DATA_FOLDER = PROJECT_ROOT / "data"
OUTPUT_FOLDER = PROJECT_ROOT / "outputs" / "settlement_reference"

SETTLEMENT_REFERENCE_XLSX = DATA_FOLDER / "reference" / "telepules_hierarchia.xlsx"

HOUSEHOLDS_CSV = DATA_FOLDER / "raw_boundaries" / "05_generated_households.csv"
AGENTS_CSV = DATA_FOLDER / "raw_agents" / "144_agents_with_refined_health_status.csv"

OUTPUT_SETTLEMENT_REFERENCE_CLEAN_CSV = OUTPUT_FOLDER / "01_settlement_reference_clean.csv"
OUTPUT_SETTLEMENT_REFERENCE_PROFILE_CSV = OUTPUT_FOLDER / "02_settlement_reference_profile.csv"
OUTPUT_HOUSEHOLD_SETTLEMENTS_CSV = OUTPUT_FOLDER / "03_household_settlements.csv"
OUTPUT_AGENT_SETTLEMENTS_CSV = OUTPUT_FOLDER / "04_agent_settlements.csv"
OUTPUT_SETTLEMENT_KEY_COMPARISON_CSV = OUTPUT_FOLDER / "05_settlement_key_comparison.csv"
OUTPUT_BUDAPEST_ROWS_CSV = OUTPUT_FOLDER / "06_budapest_related_rows.csv"
OUTPUT_SUMMARY_CSV = OUTPUT_FOLDER / "07_settlement_reference_summary.csv"

CHUNKSIZE = 250_000


# ============================================================
# 2. SEGÉDFÜGGVÉNYEK
# ============================================================

def create_output_folder() -> None:
    OUTPUT_FOLDER.mkdir(parents=True, exist_ok=True)


def normalize_text(value) -> str:
    if pd.isna(value):
        return ""

    return str(value).strip()


def normalize_for_key(value) -> str:
    """
    Egyszerű belső matching key.
    Fontos: itt NEM tüntetjük el az ékezeteket alapértelmezetten,
    mert korábban pont az ékezet nélküli normalizálás okozott
    Kömlő / Kömlőd / Kömörő jellegű problémákat.

    Ezért ez csak:
    - strip
    - lower
    - több szóköz összehúzása
    """
    text = normalize_text(value).lower()
    text = " ".join(text.split())
    return text


def normalize_for_ascii_debug(value) -> str:
    """
    Csak debug célra: ékezet nélküli kulcs.
    Matchinghez óvatosan használjuk.
    """
    text = normalize_for_key(value)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(character for character in text if not unicodedata.combining(character))
    return text


def normalize_county_name(value) -> str:
    county_name = normalize_text(value)

    if county_name.endswith(" vármegye"):
        county_name = county_name.replace(" vármegye", "").strip()

    manual = {
        "Főváros": "Budapest",
        "főváros": "Budapest",
        "Fováros": "Budapest",
        "fováros": "Budapest",
        "Gyor-Moson-Sopron": "Győr-Moson-Sopron",
    }

    return manual.get(county_name, county_name)


def normalize_settlement_type(value) -> str:
    settlement_type = normalize_text(value)

    manual = {
        "Főváros": "Főváros",
        "főváros": "Főváros",
        "Fováros": "Főváros",
        "fováros": "Főváros",
        "Megyei jogú város(ok)": "Megyei jogú város(ok)",
        "Egyéb város(ok)": "Egyéb város(ok)",
        "Község(ek)": "Község(ek)",
    }

    return manual.get(settlement_type, settlement_type)


def detect_first_existing_column(columns: list[str], candidates: list[str]) -> str | None:
    for candidate in candidates:
        if candidate in columns:
            return candidate

    return None


# ============================================================
# 3. TELEPÜLÉS REFERENCIA BETÖLTÉS
# ============================================================

def load_settlement_reference() -> pd.DataFrame:
    raw = pd.read_excel(
        SETTLEMENT_REFERENCE_XLSX,
        keep_default_na=False,
    )

    columns = list(raw.columns)

    settlement_name_column = detect_first_existing_column(
        columns,
        [
            "Helység megnevezése",
            "Település neve",
            "settlement_name",
            "település",
        ],
    )

    settlement_ksh_code_column = detect_first_existing_column(
        columns,
        [
            "Helység KSH kódja",
            "KSH kód",
            "settlement_ksh_code",
        ],
    )

    settlement_status_column = detect_first_existing_column(
        columns,
        [
            "Helység jogállása",
            "Jogállás",
            "settlement_status",
        ],
    )

    county_name_column = detect_first_existing_column(
        columns,
        [
            "Vármegye megnevezése",
            "Vármegye",
            "county_name",
        ],
    )

    county_code_column = detect_first_existing_column(
        columns,
        [
            "Vármegye",
            "Vármegye kódja",
            "county_code",
        ],
    )

    settlement_type_column = detect_first_existing_column(
        columns,
        [
            "Településtípus",
            "settlement_type",
        ],
    )

    district_code_column = detect_first_existing_column(
        columns,
        [
            "Járás kódja",
            "district_code",
        ],
    )

    district_name_column = detect_first_existing_column(
        columns,
        [
            "Járás neve",
            "district_name",
        ],
    )

    population_column = detect_first_existing_column(
        columns,
        [
            "Lakó-népesség",
            "Lakónépesség",
            "population_total",
        ],
    )

    dwelling_count_column = detect_first_existing_column(
        columns,
        [
            "Lakások száma",
            "dwelling_count",
        ],
    )

    required_detected = {
        "settlement_name_column": settlement_name_column,
        "settlement_ksh_code_column": settlement_ksh_code_column,
        "county_name_column": county_name_column,
        "settlement_type_column": settlement_type_column,
    }

    missing = [
        name
        for name, value in required_detected.items()
        if value is None
    ]

    if missing:
        raise ValueError(
            "Nem sikerült detektálni néhány fontos település referencia oszlopot: "
            + ", ".join(missing)
            + f"\nElérhető oszlopok: {columns}"
        )

    clean = pd.DataFrame()

    clean["reference_row_number"] = range(1, len(raw) + 1)

    clean["settlement_name"] = raw[settlement_name_column].apply(normalize_text)
    clean["settlement_key"] = clean["settlement_name"].apply(normalize_for_key)
    clean["settlement_key_ascii_debug"] = clean["settlement_name"].apply(normalize_for_ascii_debug)

    clean["settlement_ksh_code"] = raw[settlement_ksh_code_column].apply(normalize_text)

    clean["settlement_status"] = (
        raw[settlement_status_column].apply(normalize_text)
        if settlement_status_column is not None
        else ""
    )

    clean["county_name"] = raw[county_name_column].apply(normalize_county_name)

    clean["county_code"] = (
        raw[county_code_column].apply(normalize_text)
        if county_code_column is not None
        else ""
    )

    clean["settlement_type"] = raw[settlement_type_column].apply(normalize_settlement_type)

    clean["district_code"] = (
        raw[district_code_column].apply(normalize_text)
        if district_code_column is not None
        else ""
    )

    clean["district_name"] = (
        raw[district_name_column].apply(normalize_text)
        if district_name_column is not None
        else ""
    )

    clean["population_total_reference"] = (
        pd.to_numeric(raw[population_column], errors="coerce").fillna(0).astype(int)
        if population_column is not None
        else 0
    )

    clean["dwelling_count_reference"] = (
        pd.to_numeric(raw[dwelling_count_column], errors="coerce").fillna(0).astype(int)
        if dwelling_count_column is not None
        else 0
    )

    clean["is_budapest_name"] = clean["settlement_key"].eq("budapest")
    clean["is_budapest_county"] = clean["county_name"].eq("Budapest")
    clean["is_budapest_district_like"] = (
        clean["settlement_name"].str.contains("kerület", case=False, na=False)
        | clean["district_name"].str.contains("Budapest", case=False, na=False)
        | clean["settlement_status"].str.contains("kerület", case=False, na=False)
    )

    return clean


# ============================================================
# 4. HOUSEHOLD / AGENT SETTLEMENT LISTÁK
# ============================================================

def collect_settlement_counts_from_csv(
    csv_path: Path,
    file_label: str,
    count_column_name: str,
) -> pd.DataFrame:
    required_columns = [
        "settlement_key",
        "settlement_name",
        "settlement_ksh_code",
        "county_name",
        "settlement_type",
    ]

    counts = {}

    for chunk in pd.read_csv(
        csv_path,
        usecols=required_columns,
        chunksize=CHUNKSIZE,
        keep_default_na=False,
        low_memory=False,
    ):
        chunk["settlement_key_norm"] = chunk["settlement_key"].apply(normalize_for_key)
        chunk["settlement_name_norm"] = chunk["settlement_name"].apply(normalize_text)
        chunk["settlement_ksh_code_norm"] = chunk["settlement_ksh_code"].apply(normalize_text)
        chunk["county_name_norm"] = chunk["county_name"].apply(normalize_county_name)
        chunk["settlement_type_norm"] = chunk["settlement_type"].apply(normalize_settlement_type)

        grouped = (
            chunk
            .groupby(
                [
                    "settlement_key_norm",
                    "settlement_name_norm",
                    "settlement_ksh_code_norm",
                    "county_name_norm",
                    "settlement_type_norm",
                ],
                dropna=False,
            )
            .size()
            .reset_index(name="row_count")
        )

        for _, row in grouped.iterrows():
            key = (
                row["settlement_key_norm"],
                row["settlement_name_norm"],
                row["settlement_ksh_code_norm"],
                row["county_name_norm"],
                row["settlement_type_norm"],
            )

            counts[key] = counts.get(key, 0) + int(row["row_count"])

    rows = []

    for key, row_count in counts.items():
        rows.append({
            "source_file_label": file_label,
            "settlement_key": key[0],
            "settlement_name": key[1],
            "settlement_ksh_code": key[2],
            "county_name": key[3],
            "settlement_type": key[4],
            count_column_name: row_count,
        })

    return (
        pd.DataFrame(rows)
        .sort_values(["county_name", "settlement_name"])
        .reset_index(drop=True)
    )


# ============================================================
# 5. ÖSSZEHASONLÍTÁS
# ============================================================

def create_settlement_key_comparison(
    reference: pd.DataFrame,
    household_settlements: pd.DataFrame,
    agent_settlements: pd.DataFrame,
) -> pd.DataFrame:
    ref_small = reference[[
        "settlement_key",
        "settlement_name",
        "settlement_ksh_code",
        "county_name",
        "settlement_type",
        "population_total_reference",
        "dwelling_count_reference",
        "is_budapest_name",
        "is_budapest_county",
        "is_budapest_district_like",
    ]].copy()

    ref_small = ref_small.rename(columns={
        "settlement_name": "reference_settlement_name",
        "settlement_ksh_code": "reference_settlement_ksh_code",
        "county_name": "reference_county_name",
        "settlement_type": "reference_settlement_type",
    })

    household_small = household_settlements[[
        "settlement_key",
        "settlement_name",
        "settlement_ksh_code",
        "county_name",
        "settlement_type",
        "household_row_count",
    ]].copy()

    household_small = household_small.rename(columns={
        "settlement_name": "household_settlement_name",
        "settlement_ksh_code": "household_settlement_ksh_code",
        "county_name": "household_county_name",
        "settlement_type": "household_settlement_type",
    })

    agent_small = agent_settlements[[
        "settlement_key",
        "settlement_name",
        "settlement_ksh_code",
        "county_name",
        "settlement_type",
        "agent_row_count",
    ]].copy()

    agent_small = agent_small.rename(columns={
        "settlement_name": "agent_settlement_name",
        "settlement_ksh_code": "agent_settlement_ksh_code",
        "county_name": "agent_county_name",
        "settlement_type": "agent_settlement_type",
    })

    comparison = ref_small.merge(
        household_small,
        on="settlement_key",
        how="outer",
    )

    comparison = comparison.merge(
        agent_small,
        on="settlement_key",
        how="outer",
    )

    comparison["in_reference"] = comparison["reference_settlement_name"].notna()
    comparison["in_households"] = comparison["household_settlement_name"].notna()
    comparison["in_agents"] = comparison["agent_settlement_name"].notna()

    comparison["household_row_count"] = comparison["household_row_count"].fillna(0).astype(int)
    comparison["agent_row_count"] = comparison["agent_row_count"].fillna(0).astype(int)

    comparison["presence_pattern"] = (
        comparison["in_reference"].map({True: "REF", False: "noREF"})
        + "_"
        + comparison["in_households"].map({True: "HH", False: "noHH"})
        + "_"
        + comparison["in_agents"].map({True: "AG", False: "noAG"})
    )

    comparison["ksh_code_match_reference_household"] = (
        comparison["reference_settlement_ksh_code"].fillna("")
        == comparison["household_settlement_ksh_code"].fillna("")
    )

    comparison["ksh_code_match_reference_agent"] = (
        comparison["reference_settlement_ksh_code"].fillna("")
        == comparison["agent_settlement_ksh_code"].fillna("")
    )

    comparison["is_any_budapest_related"] = (
        comparison["settlement_key"].fillna("").str.contains("budapest", case=False, na=False)
        | comparison["reference_settlement_name"].fillna("").str.contains("Budapest", case=False, na=False)
        | comparison["household_settlement_name"].fillna("").str.contains("Budapest", case=False, na=False)
        | comparison["agent_settlement_name"].fillna("").str.contains("Budapest", case=False, na=False)
        | comparison["is_budapest_name"].fillna(False)
        | comparison["is_budapest_county"].fillna(False)
        | comparison["is_budapest_district_like"].fillna(False)
    )

    return (
        comparison
        .sort_values(
            [
                "presence_pattern",
                "is_any_budapest_related",
                "reference_county_name",
                "reference_settlement_name",
                "household_county_name",
                "household_settlement_name",
            ],
            ascending=[True, False, True, True, True, True],
        )
        .reset_index(drop=True)
    )


def create_reference_profile(reference: pd.DataFrame) -> pd.DataFrame:
    rows = []

    rows.append({
        "metric": "reference_rows_total",
        "value": len(reference),
        "note": "Településhierarchia tisztított sorainak száma.",
    })

    rows.append({
        "metric": "reference_unique_settlement_key_count",
        "value": reference["settlement_key"].nunique(),
        "note": "Egyedi settlement_key darabszám.",
    })

    rows.append({
        "metric": "reference_unique_ksh_code_count",
        "value": reference["settlement_ksh_code"].nunique(),
        "note": "Egyedi KSH-kód darabszám.",
    })

    rows.append({
        "metric": "reference_budapest_name_rows",
        "value": int(reference["is_budapest_name"].sum()),
        "note": "Olyan referencia sorok, ahol settlement_name = Budapest.",
    })

    rows.append({
        "metric": "reference_budapest_county_rows",
        "value": int(reference["is_budapest_county"].sum()),
        "note": "Olyan referencia sorok, amelyek Budapest megyéhez/fővároshoz tartoznak.",
    })

    rows.append({
        "metric": "reference_budapest_district_like_rows",
        "value": int(reference["is_budapest_district_like"].sum()),
        "note": "Kerület-jellegűnek detektált referencia sorok.",
    })

    duplicate_keys = (
        reference
        .groupby("settlement_key", dropna=False)
        .size()
        .reset_index(name="row_count")
    )

    duplicate_keys = duplicate_keys[duplicate_keys["row_count"] > 1]

    rows.append({
        "metric": "reference_duplicate_settlement_key_count",
        "value": len(duplicate_keys),
        "note": "Többször szereplő settlement_key-ek száma.",
    })

    duplicate_ksh = (
        reference
        .groupby("settlement_ksh_code", dropna=False)
        .size()
        .reset_index(name="row_count")
    )

    duplicate_ksh = duplicate_ksh[
        (duplicate_ksh["settlement_ksh_code"] != "")
        & (duplicate_ksh["row_count"] > 1)
    ]

    rows.append({
        "metric": "reference_duplicate_ksh_code_count",
        "value": len(duplicate_ksh),
        "note": "Többször szereplő nem üres KSH-kódok száma.",
    })

    return pd.DataFrame(rows)


def create_summary(
    reference: pd.DataFrame,
    household_settlements: pd.DataFrame,
    agent_settlements: pd.DataFrame,
    comparison: pd.DataFrame,
) -> pd.DataFrame:
    rows = []

    rows.append({
        "metric": "reference_rows_total",
        "value": len(reference),
        "note": "Településhierarchia sorok.",
    })

    rows.append({
        "metric": "reference_unique_settlement_keys",
        "value": reference["settlement_key"].nunique(),
        "note": "Településhierarchia egyedi settlement_key.",
    })

    rows.append({
        "metric": "household_settlement_count",
        "value": len(household_settlements),
        "note": "05_generated_households alapján egyedi settlementek.",
    })

    rows.append({
        "metric": "agent_settlement_count",
        "value": len(agent_settlements),
        "note": "144_agents alapján egyedi settlementek.",
    })

    rows.append({
        "metric": "household_rows_total",
        "value": int(household_settlements["household_row_count"].sum()),
        "note": "Household sorok összesen.",
    })

    rows.append({
        "metric": "agent_rows_total",
        "value": int(agent_settlements["agent_row_count"].sum()),
        "note": "Agent sorok összesen.",
    })

    pattern_counts = (
        comparison
        .groupby("presence_pattern", dropna=False)
        .size()
        .reset_index(name="count")
    )

    for _, row in pattern_counts.iterrows():
        rows.append({
            "metric": f"presence_pattern__{row['presence_pattern']}",
            "value": int(row["count"]),
            "note": "REF/HH/AG jelenléti minta darabszáma.",
        })

    rows.append({
        "metric": "comparison_budapest_related_rows",
        "value": int(comparison["is_any_budapest_related"].sum()),
        "note": "Budapesthez vagy kerülethez köthető összehasonlító sorok.",
    })

    rows.append({
        "metric": "missing_from_households_but_in_reference",
        "value": int(((comparison["in_reference"] == True) & (comparison["in_households"] == False)).sum()),
        "note": "Referencia sor van, household nincs.",
    })

    rows.append({
        "metric": "missing_from_agents_but_in_reference",
        "value": int(((comparison["in_reference"] == True) & (comparison["in_agents"] == False)).sum()),
        "note": "Referencia sor van, agent nincs.",
    })

    rows.append({
        "metric": "household_settlements_missing_from_reference",
        "value": int(((comparison["in_reference"] == False) & (comparison["in_households"] == True)).sum()),
        "note": "Household settlement van, referencia nincs.",
    })

    rows.append({
        "metric": "agent_settlements_missing_from_reference",
        "value": int(((comparison["in_reference"] == False) & (comparison["in_agents"] == True)).sum()),
        "note": "Agent settlement van, referencia nincs.",
    })

    return pd.DataFrame(rows)


# ============================================================
# 6. FŐ FUTTATÁS
# ============================================================

def run_settlement_reference_profile() -> None:
    create_output_folder()

    print("Településhierarchia betöltése...")
    reference = load_settlement_reference()

    print("Household settlementek gyűjtése...")
    household_settlements = collect_settlement_counts_from_csv(
        csv_path=HOUSEHOLDS_CSV,
        file_label="05_generated_households",
        count_column_name="household_row_count",
    )

    print("Agent settlementek gyűjtése...")
    agent_settlements = collect_settlement_counts_from_csv(
        csv_path=AGENTS_CSV,
        file_label="144_agents_with_refined_health_status",
        count_column_name="agent_row_count",
    )

    print("Összehasonlító tábla készítése...")
    comparison = create_settlement_key_comparison(
        reference=reference,
        household_settlements=household_settlements,
        agent_settlements=agent_settlements,
    )

    print("Budapest sorok kigyűjtése...")
    budapest_rows = comparison[
        comparison["is_any_budapest_related"] == True
    ].copy()

    print("Profil és summary készítése...")
    reference_profile = create_reference_profile(reference)
    summary = create_summary(
        reference=reference,
        household_settlements=household_settlements,
        agent_settlements=agent_settlements,
        comparison=comparison,
    )

    print("Outputok mentése...")

    reference.to_csv(
        OUTPUT_SETTLEMENT_REFERENCE_CLEAN_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    reference_profile.to_csv(
        OUTPUT_SETTLEMENT_REFERENCE_PROFILE_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    household_settlements.to_csv(
        OUTPUT_HOUSEHOLD_SETTLEMENTS_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    agent_settlements.to_csv(
        OUTPUT_AGENT_SETTLEMENTS_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    comparison.to_csv(
        OUTPUT_SETTLEMENT_KEY_COMPARISON_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    budapest_rows.to_csv(
        OUTPUT_BUDAPEST_ROWS_CSV,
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
    print(f"- {OUTPUT_SETTLEMENT_KEY_COMPARISON_CSV.name}")
    print(f"- {OUTPUT_BUDAPEST_ROWS_CSV.name}")


if __name__ == "__main__":
    run_settlement_reference_profile()