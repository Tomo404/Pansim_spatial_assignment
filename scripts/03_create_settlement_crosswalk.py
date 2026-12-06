from pathlib import Path
import unicodedata

import pandas as pd


# ============================================================
# 1. PATH BEÁLLÍTÁSOK
# ============================================================

PROJECT_ROOT = Path(__file__).resolve().parents[1]

DATA_FOLDER = PROJECT_ROOT / "data"
OUTPUT_FOLDER = PROJECT_ROOT / "outputs" / "settlement_reference"

REFERENCE_CLEAN_CSV = OUTPUT_FOLDER / "01_settlement_reference_clean.csv"
HOUSEHOLD_SETTLEMENTS_CSV = OUTPUT_FOLDER / "03_household_settlements.csv"
AGENT_SETTLEMENTS_CSV = OUTPUT_FOLDER / "04_agent_settlements.csv"

OUTPUT_CROSSWALK_CSV = OUTPUT_FOLDER / "08_settlement_crosswalk_by_ksh_code.csv"
OUTPUT_CROSSWALK_ISSUES_CSV = OUTPUT_FOLDER / "09_settlement_crosswalk_issues.csv"
OUTPUT_BUDAPEST_CROSSWALK_CSV = OUTPUT_FOLDER / "10_budapest_crosswalk_rows.csv"
OUTPUT_SUMMARY_CSV = OUTPUT_FOLDER / "11_settlement_crosswalk_summary.csv"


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
    text = normalize_text(value).lower()
    text = " ".join(text.split())
    return text


def normalize_ascii_debug(value) -> str:
    text = normalize_for_key(value)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(
        character
        for character in text
        if not unicodedata.combining(character)
    )
    return text


def normalize_ksh_code(value) -> str:
    """
    A KSH-kódot stringként kezeljük, mert azonosító,
    nem számolási érték.

    Ha Excelből / CSV-ből 14535.0 jelleggel jönne be,
    azt 14535-re tisztítjuk.
    """
    text = normalize_text(value)

    if text.endswith(".0"):
        text = text[:-2]

    return text


def detect_budapest_related(*values) -> bool:
    joined = " ".join(normalize_text(value) for value in values).lower()

    return (
        "budapest" in joined
        or "kerület" in joined
        or "ker." in joined
    )


def add_debug_name_flags(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()

    df["reference_name_key"] = df["reference_settlement_name"].apply(normalize_for_key)
    df["household_name_key"] = df["household_settlement_name"].apply(normalize_for_key)
    df["agent_name_key"] = df["agent_settlement_name"].apply(normalize_for_key)

    df["reference_name_ascii_debug"] = df["reference_settlement_name"].apply(normalize_ascii_debug)
    df["household_name_ascii_debug"] = df["household_settlement_name"].apply(normalize_ascii_debug)
    df["agent_name_ascii_debug"] = df["agent_settlement_name"].apply(normalize_ascii_debug)

    df["reference_household_name_exact_match"] = (
        df["reference_name_key"] == df["household_name_key"]
    )

    df["reference_agent_name_exact_match"] = (
        df["reference_name_key"] == df["agent_name_key"]
    )

    df["reference_household_ascii_debug_match"] = (
        df["reference_name_ascii_debug"] == df["household_name_ascii_debug"]
    )

    df["reference_agent_ascii_debug_match"] = (
        df["reference_name_ascii_debug"] == df["agent_name_ascii_debug"]
    )

    df["has_name_difference_reference_vs_household"] = (
        df["in_reference"]
        & df["in_households"]
        & ~df["reference_household_name_exact_match"]
    )

    df["has_name_difference_reference_vs_agent"] = (
        df["in_reference"]
        & df["in_agents"]
        & ~df["reference_agent_name_exact_match"]
    )

    df["is_budapest_related"] = df.apply(
        lambda row: detect_budapest_related(
            row.get("reference_settlement_name", ""),
            row.get("household_settlement_name", ""),
            row.get("agent_settlement_name", ""),
            row.get("reference_county_name", ""),
            row.get("household_county_name", ""),
            row.get("agent_county_name", ""),
            row.get("reference_settlement_status", ""),
            row.get("reference_district_name", ""),
        ),
        axis=1,
    )

    return df


# ============================================================
# 3. INPUTOK BETÖLTÉSE
# ============================================================

def load_reference() -> pd.DataFrame:
    df = pd.read_csv(
        REFERENCE_CLEAN_CSV,
        keep_default_na=False,
        low_memory=False,
    )

    df["settlement_ksh_code"] = df["settlement_ksh_code"].apply(normalize_ksh_code)

    reference = df[[
        "settlement_ksh_code",
        "settlement_name",
        "settlement_key",
        "settlement_status",
        "county_name",
        "county_code",
        "settlement_type",
        "district_code",
        "district_name",
        "population_total_reference",
        "dwelling_count_reference",
        "is_budapest_name",
        "is_budapest_county",
        "is_budapest_district_like",
    ]].copy()

    reference = reference.rename(columns={
        "settlement_name": "reference_settlement_name",
        "settlement_key": "reference_settlement_key",
        "settlement_status": "reference_settlement_status",
        "county_name": "reference_county_name",
        "county_code": "reference_county_code",
        "settlement_type": "reference_settlement_type",
        "district_code": "reference_district_code",
        "district_name": "reference_district_name",
    })

    reference["in_reference"] = True

    return reference


def load_household_settlements() -> pd.DataFrame:
    df = pd.read_csv(
        HOUSEHOLD_SETTLEMENTS_CSV,
        keep_default_na=False,
        low_memory=False,
    )

    df["settlement_ksh_code"] = df["settlement_ksh_code"].apply(normalize_ksh_code)

    households = df[[
        "settlement_ksh_code",
        "settlement_name",
        "settlement_key",
        "county_name",
        "settlement_type",
        "household_row_count",
    ]].copy()

    households = households.rename(columns={
        "settlement_name": "household_settlement_name",
        "settlement_key": "household_settlement_key",
        "county_name": "household_county_name",
        "settlement_type": "household_settlement_type",
    })

    households["in_households"] = True

    return households


def load_agent_settlements() -> pd.DataFrame:
    df = pd.read_csv(
        AGENT_SETTLEMENTS_CSV,
        keep_default_na=False,
        low_memory=False,
    )

    df["settlement_ksh_code"] = df["settlement_ksh_code"].apply(normalize_ksh_code)

    agents = df[[
        "settlement_ksh_code",
        "settlement_name",
        "settlement_key",
        "county_name",
        "settlement_type",
        "agent_row_count",
    ]].copy()

    agents = agents.rename(columns={
        "settlement_name": "agent_settlement_name",
        "settlement_key": "agent_settlement_key",
        "county_name": "agent_county_name",
        "settlement_type": "agent_settlement_type",
    })

    agents["in_agents"] = True

    return agents


# ============================================================
# 4. CROSSWALK ÉPÍTÉS
# ============================================================

def create_crosswalk(
    reference: pd.DataFrame,
    households: pd.DataFrame,
    agents: pd.DataFrame,
) -> pd.DataFrame:
    crosswalk = reference.merge(
        households,
        on="settlement_ksh_code",
        how="outer",
    )

    crosswalk = crosswalk.merge(
        agents,
        on="settlement_ksh_code",
        how="outer",
    )

    crosswalk["in_reference"] = crosswalk["in_reference"].fillna(False).astype(bool)
    crosswalk["in_households"] = crosswalk["in_households"].fillna(False).astype(bool)
    crosswalk["in_agents"] = crosswalk["in_agents"].fillna(False).astype(bool)

    crosswalk["household_row_count"] = crosswalk["household_row_count"].fillna(0).astype(int)
    crosswalk["agent_row_count"] = crosswalk["agent_row_count"].fillna(0).astype(int)

    crosswalk["presence_pattern"] = (
        crosswalk["in_reference"].map({True: "REF", False: "noREF"})
        + "_"
        + crosswalk["in_households"].map({True: "HH", False: "noHH"})
        + "_"
        + crosswalk["in_agents"].map({True: "AG", False: "noAG"})
    )

    crosswalk = add_debug_name_flags(crosswalk)

    crosswalk["is_assignment_settlement"] = (
        crosswalk["in_households"]
        & crosswalk["in_agents"]
    )

    crosswalk["is_reference_only"] = (
            (crosswalk["in_reference"] == True)
            & (crosswalk["in_households"] == False)
            & (crosswalk["in_agents"] == False)
    )

    crosswalk["is_household_or_agent_without_reference"] = (
            (crosswalk["in_reference"] == False)
            & (
                    (crosswalk["in_households"] == True)
                    | (crosswalk["in_agents"] == True)
            )
    )

    crosswalk["recommended_for_ghsl_assignment"] = crosswalk["is_assignment_settlement"]

    crosswalk["assignment_note"] = ""

    crosswalk.loc[
        crosswalk["presence_pattern"] == "REF_HH_AG",
        "assignment_note",
    ] = "OK: KSH-kód alapján mindhárom forrásban megvan."

    crosswalk.loc[
        crosswalk["presence_pattern"] == "REF_noHH_noAG",
        "assignment_note",
    ] = "Referencia-only sor; GHSL kiosztásból első körben kihagyandó."

    crosswalk.loc[
        crosswalk["is_household_or_agent_without_reference"],
        "assignment_note",
    ] = "FIGYELEM: household/agent oldalon van, de referencia oldalon nincs."

    crosswalk.loc[
        crosswalk["is_budapest_related"] & crosswalk["is_reference_only"],
        "assignment_note",
    ] = "Budapesthez kapcsolódó referencia-only sor; valószínű aggregált Budapest / speciális referencia sor."

    crosswalk.loc[
        crosswalk["is_budapest_related"] & crosswalk["is_assignment_settlement"],
        "assignment_note",
    ] = "Budapest/kerület assignment sor; később boundary kezelésnél külön figyelmet igényel."

    crosswalk.loc[
        crosswalk["has_name_difference_reference_vs_household"]
        & crosswalk["is_assignment_settlement"]
        & ~crosswalk["is_budapest_related"],
        "assignment_note",
    ] = (
        crosswalk["assignment_note"].astype(str)
        + " Néveltérés van referencia és household között, de KSH-kód alapján egyezik."
    ).str.strip()

    crosswalk = crosswalk.sort_values(
        [
            "recommended_for_ghsl_assignment",
            "is_budapest_related",
            "presence_pattern",
            "reference_county_name",
            "reference_settlement_name",
            "household_county_name",
            "household_settlement_name",
        ],
        ascending=[False, False, True, True, True, True, True],
    ).reset_index(drop=True)

    return crosswalk


# ============================================================
# 5. ISSUE ÉS SUMMARY TÁBLÁK
# ============================================================

def create_issue_table(crosswalk: pd.DataFrame) -> pd.DataFrame:
    issue_mask = (
        crosswalk["is_reference_only"]
        | crosswalk["is_household_or_agent_without_reference"]
        | crosswalk["has_name_difference_reference_vs_household"]
        | crosswalk["has_name_difference_reference_vs_agent"]
        | crosswalk["is_budapest_related"]
    )

    issues = crosswalk[issue_mask].copy()

    issue_columns = [
        "settlement_ksh_code",
        "presence_pattern",
        "reference_settlement_name",
        "household_settlement_name",
        "agent_settlement_name",
        "reference_county_name",
        "household_county_name",
        "agent_county_name",
        "reference_settlement_type",
        "household_settlement_type",
        "agent_settlement_type",
        "household_row_count",
        "agent_row_count",
        "is_budapest_related",
        "has_name_difference_reference_vs_household",
        "has_name_difference_reference_vs_agent",
        "reference_household_ascii_debug_match",
        "reference_agent_ascii_debug_match",
        "recommended_for_ghsl_assignment",
        "assignment_note",
    ]

    existing_columns = [
        column
        for column in issue_columns
        if column in issues.columns
    ]

    return issues[existing_columns].reset_index(drop=True)


def create_summary(crosswalk: pd.DataFrame) -> pd.DataFrame:
    rows = []

    rows.append({
        "metric": "crosswalk_rows_total",
        "value": len(crosswalk),
        "note": "KSH-kód alapú crosswalk összes sora.",
    })

    rows.append({
        "metric": "unique_ksh_codes_total",
        "value": crosswalk["settlement_ksh_code"].nunique(),
        "note": "Egyedi KSH-kódok száma a crosswalkban.",
    })

    rows.append({
        "metric": "recommended_for_ghsl_assignment_rows",
        "value": int(crosswalk["recommended_for_ghsl_assignment"].sum()),
        "note": "Ezeket érdemes első körben GHSL residence assignmentre használni.",
    })

    rows.append({
        "metric": "reference_rows",
        "value": int(crosswalk["in_reference"].sum()),
        "note": "KSH-kódok, amelyek szerepelnek a településhierarchiában.",
    })

    rows.append({
        "metric": "household_settlement_rows",
        "value": int(crosswalk["in_households"].sum()),
        "note": "KSH-kódok, amelyek szerepelnek a household inputban.",
    })

    rows.append({
        "metric": "agent_settlement_rows",
        "value": int(crosswalk["in_agents"].sum()),
        "note": "KSH-kódok, amelyek szerepelnek az agent inputban.",
    })

    rows.append({
        "metric": "household_rows_total",
        "value": int(crosswalk["household_row_count"].sum()),
        "note": "Household sorok összesen.",
    })

    rows.append({
        "metric": "agent_rows_total",
        "value": int(crosswalk["agent_row_count"].sum()),
        "note": "Agent sorok összesen.",
    })

    pattern_counts = (
        crosswalk
        .groupby("presence_pattern", dropna=False)
        .size()
        .reset_index(name="count")
    )

    for _, row in pattern_counts.iterrows():
        rows.append({
            "metric": f"presence_pattern__{row['presence_pattern']}",
            "value": int(row["count"]),
            "note": "Jelenléti minta KSH-kód alapján.",
        })

    rows.append({
        "metric": "reference_only_rows",
        "value": int(crosswalk["is_reference_only"].sum()),
        "note": "Csak referenciában szereplő KSH-kódok.",
    })

    rows.append({
        "metric": "household_or_agent_without_reference_rows",
        "value": int(crosswalk["is_household_or_agent_without_reference"].sum()),
        "note": "Household/agent oldalon szerepel, referenciában nincs.",
    })

    rows.append({
        "metric": "budapest_related_rows",
        "value": int(crosswalk["is_budapest_related"].sum()),
        "note": "Budapesthez / kerülethez kapcsolódó sorok.",
    })

    rows.append({
        "metric": "assignment_rows_with_reference_household_name_difference",
        "value": int((
            crosswalk["recommended_for_ghsl_assignment"]
            & crosswalk["has_name_difference_reference_vs_household"]
        ).sum()),
        "note": "KSH-kód alapján egyező, de név szerint eltérő assignment sorok.",
    })

    rows.append({
        "metric": "assignment_rows_with_reference_agent_name_difference",
        "value": int((
            crosswalk["recommended_for_ghsl_assignment"]
            & crosswalk["has_name_difference_reference_vs_agent"]
        ).sum()),
        "note": "KSH-kód alapján egyező, de név szerint eltérő agent sorok.",
    })

    rows.append({
        "metric": "non_budapest_assignment_name_differences",
        "value": int((
            crosswalk["recommended_for_ghsl_assignment"]
            & ~crosswalk["is_budapest_related"]
            & (
                crosswalk["has_name_difference_reference_vs_household"]
                | crosswalk["has_name_difference_reference_vs_agent"]
            )
        ).sum()),
        "note": "Nem budapesti néveltérések; ezeknél KSH-kód védi a matchinget.",
    })

    rows.append({
        "metric": "assignment_household_count_total",
        "value": int(
            crosswalk.loc[
                crosswalk["recommended_for_ghsl_assignment"],
                "household_row_count",
            ].sum()
        ),
        "note": "GHSL assignmentre ajánlott household sorok összesen.",
    })

    rows.append({
        "metric": "assignment_agent_count_total",
        "value": int(
            crosswalk.loc[
                crosswalk["recommended_for_ghsl_assignment"],
                "agent_row_count",
            ].sum()
        ),
        "note": "GHSL assignmentre ajánlott agent sorok összesen.",
    })

    return pd.DataFrame(rows)


# ============================================================
# 6. FŐ FUTTATÁS
# ============================================================

def run_crosswalk_creation() -> None:
    create_output_folder()

    print("Inputok betöltése...")
    reference = load_reference()
    households = load_household_settlements()
    agents = load_agent_settlements()

    print("KSH-kód alapú crosswalk építése...")
    crosswalk = create_crosswalk(
        reference=reference,
        households=households,
        agents=agents,
    )

    print("Issue tábla készítése...")
    issues = create_issue_table(crosswalk)

    print("Budapest sorok kigyűjtése...")
    budapest_rows = crosswalk[
        crosswalk["is_budapest_related"]
    ].copy()

    print("Summary készítése...")
    summary = create_summary(crosswalk)

    print("Outputok mentése...")

    crosswalk.to_csv(
        OUTPUT_CROSSWALK_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    issues.to_csv(
        OUTPUT_CROSSWALK_ISSUES_CSV,
        index=False,
        encoding="utf-8-sig",
    )

    budapest_rows.to_csv(
        OUTPUT_BUDAPEST_CROSSWALK_CSV,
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
    print(f"- {OUTPUT_CROSSWALK_CSV.name}")
    print(f"- {OUTPUT_CROSSWALK_ISSUES_CSV.name}")
    print(f"- {OUTPUT_BUDAPEST_CROSSWALK_CSV.name}")
    print(f"- {OUTPUT_SUMMARY_CSV.name}")


if __name__ == "__main__":
    run_crosswalk_creation()