"""23 - PanSim agent-type audit for a settlement prepared by script 22.

Run in PyCharm (green Run button), from PROJECT/scripts/.
Standard library only. Does NOT assign real work/school/visitor POIs or edit inputs.

Important: This is a rule-based DRAFT for mapping synthetic agents to the
9 PanSim agent types. Review flags and summaries before accepting the rules.
"""

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTLEMENT = "mohacs"    # Later: "baja" after running generalized script 22

INPUT = ROOT / "outputs" / f"{SETTLEMENT}_pansim_pilot_22"
CONFIG = ROOT / "data/pansim_reference/config/agentTypes_3.json"
LOCATION_CONFIG = ROOT / "data/pansim_reference/config/locationTypes.json"
OUT = ROOT / "outputs" / f"{SETTLEMENT}_pansim_agent_types_23"

AGENT_FILE = INPUT / f"01_{SETTLEMENT}_agents_with_home_cells.csv"
POI_FILE = INPUT / f"02_{SETTLEMENT}_pois.csv"
MANDATORY_LOC_TYPES = {1, 2, 12, 14}  # From DataProvider::readAgentTypes()

TYPE_NAMES = {
    1: "Infant", 2: "Kindergarten", 3: "Elementary school",
    4: "High school", 5: "University student", 6: "Standard worker",
    7: "Shift worker", 8: "Stay at home", 9: "Tourist",
}
TYPE_FIELDS = [
    "agent_id", "settlement_ksh_code", "exact_age", "sex",
    "employment_layer_status", "school_attendance_status", "schooling_type",
    "workplace_id", "workplace_settlement", "home_cell_id",
    "candidate_pansim_typeID", "candidate_pansim_type_name", "classification_reason",
    "needs_review", "review_flags", "needed_location_type_codes",
]


def read_rows(path):
    with path.open("r", encoding="utf-8-sig", newline="") as fp:
        yield from csv.DictReader(fp)


def write_rows(path, cols, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as fp:
        wr = csv.DictWriter(fp, fieldnames=cols)
        wr.writeheader()
        wr.writerows(rows)


def school_level(raw):
    """Interpret the SPECIFIC schooling labels seen in the synthetic CSV."""
    s = raw.casefold()
    if "alapfokú képzés" in s:
        return "primary"
    if any(x in s for x in ("érettségit", "középfokú", "szakképzés")) and "felsőoktatási" not in s:
        return "secondary"
    if any(x in s for x in ("felsőfokú", "felsőoktatási", "mesterképzés", "alapképzés", "doktori", "szakirányú továbbképzés", "osztatlan")):
        return "tertiary"
    return "unknown"


def classify_agent(row):
    """Return candidate type, reason, review flags. Never invent shifts/tourism."""
    flags = []
    try:
        age = int(row["exact_age"])
        if not (0 <= age <= 120):
            raise ValueError
    except (ValueError, TypeError):
        return 8, "INVALID_AGE_REVIEW_DEFAULT", ["INVALID_AGE"]

    sex = row.get("sex", "").strip().casefold()
    if sex not in {"female", "male", "f", "m"}:
        flags.append("SEX_MAPPING_REVIEW")

    employed = row["employment_layer_status"].strip() in {"EMP_DOM", "EMP_FOREIGN"}
    schooling = row["school_attendance_status"].strip().upper() == "SCHOOL"
    if row["school_attendance_status"].strip().upper() not in {"SCHOOL", "NO_SCHOOL"}:
        flags.append("UNKNOWN_ATTENDANCE_VALUE")
    if row["employment_layer_status"].strip() not in {"EMP_DOM", "EMP_FOREIGN", "NOT_EMP"}:
        flags.append("UNKNOWN_EMPLOYMENT_VALUE")

    if age <= 2:
        if schooling or employed:
            flags.append("INFANT_WITH_SCHOOL_OR_WORK")
        return 1, "AGE_0_TO_2", flags

    if schooling:
        if employed:
            flags.append("STUDENT_AND_EMPLOYED_NEEDS_POLICY")
        level = school_level(row.get("schooling_type", ""))
        if level == "primary":
            if age < 6:
                return 2, "PRIMARY_LABEL_AND_PRESCHOOL_AGE", flags
            if age > 17:
                flags.append("UNUSUAL_PRIMARY_STUDENT_AGE")
            return 3, "PRIMARY_SCHOOL_LABEL", flags
        if level == "secondary":
            if age < 12 or age > 25:
                flags.append("UNUSUAL_SECONDARY_STUDENT_AGE")
            return 4, "SECONDARY_SCHOOL_LABEL", flags
        if level == "tertiary":
            if age < 16:
                flags.append("UNUSUAL_TERTIARY_STUDENT_AGE")
            return 5, "TERTIARY_SCHOOL_LABEL", flags
        flags.append("UNKNOWN_SCHOOLING_TYPE")
        if age < 6:
            return 2, "AGE_FALLBACK_UNKNOWN_SCHOOL", flags
        if age < 15:
            return 3, "AGE_FALLBACK_UNKNOWN_SCHOOL", flags
        if age < 19:
            return 4, "AGE_FALLBACK_UNKNOWN_SCHOOL", flags
        return 5, "AGE_FALLBACK_UNKNOWN_SCHOOL", flags

    if employed:
        # There is no shift type in the source CSV: do NOT assume afternoon shift.
        flags.append("SHIFT_TYPE_UNKNOWN_STANDARD_ASSUMED")
        return 6, "EMPLOYED_WITHOUT_SCHOOL", flags

    # Non-employed, not in school: no basis for inventing a school/work routine.
    if 6 <= age <= 17:
        flags.append("SCHOOL_AGE_NOT_ATTENDING")
    if 3 <= age <= 5:
        flags.append("PRESCHOOL_AGE_NOT_ATTENDING")
    return 8, "NOT_EMPLOYED_NOT_ATTENDING", flags


def main():
    if not AGENT_FILE.is_file() or not POI_FILE.is_file():
        raise FileNotFoundError(
            f"Missing script-22 input in {INPUT}. Run 22 for SETTLEMENT={SETTLEMENT!r} first."
        )
    with CONFIG.open(encoding="utf-8-sig") as fp:
        config = json.load(fp)
    with LOCATION_CONFIG.open(encoding="utf-8-sig") as fp:
        loc_cfg = json.load(fp)

    type_configs = {}
    requested = {}
    for t in config["types"]:
        tid = int(t["ID"])
        type_configs[tid] = t["name"]
        needs = set(MANDATORY_LOC_TYPES)
        for s in t["schedulesUnique"]:
            needs.update(int(e["type"]) for e in s["schedule"])
        requested[tid] = sorted(needs)
    if not set(TYPE_NAMES).issubset(type_configs):
        raise ValueError(f"Unexpected agentType IDs: {sorted(type_configs)}")
    physical_types = {int(t["ID"]) for t in loc_cfg["types"]}
    for tid, values in requested.items():
        missing = set(values) - physical_types
        if missing:
            raise ValueError(f"Unknown location codes for type {tid}: {missing}")

    local_poi_counts = Counter()
    poi_ids = set()
    for p in read_rows(POI_FILE):
        loc_id = p.get("pansim_location_id", "")
        if not loc_id or loc_id in poi_ids:
            raise ValueError("Missing/duplicate location ID in script-22 POIs")
        poi_ids.add(loc_id)
        try:
            local_poi_counts[int(p["primary_pansim_category"])] += 1
        except (ValueError, KeyError):
            raise ValueError("Invalid PanSim POI category")

    records = []
    type_counts = Counter()
    flags_count = Counter()
    fields = None
    for r in read_rows(AGENT_FILE):
        if fields is None:
            fields = set(r)
            required_cols = {"agent_id", "exact_age", "sex", "employment_layer_status",
                             "school_attendance_status", "schooling_type"}
            if required_cols - fields:
                raise ValueError(f"Missing columns: {required_cols - fields}")
        tid, reason, flags = classify_agent(r)
        if tid not in requested:
            raise ValueError(f"Unknown candidate PanSim agent type: {tid}")
        type_counts[tid] += 1
        flags_count.update(flags)
        row = {k: r.get(k, "") for k in TYPE_FIELDS}
        row.update({
            "candidate_pansim_typeID": tid,
            "candidate_pansim_type_name": type_configs[tid],
            "classification_reason": reason,
            "needs_review": "YES" if flags else "NO",
            "review_flags": " | ".join(flags),
            "needed_location_type_codes": " | ".join(map(str, requested[tid])),
        })
        records.append(row)

    if not records:
        raise ValueError(f"No agents in {AGENT_FILE}")
    ids = [x["agent_id"] for x in records]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate agent_id in prepared settlement CSV")

    OUT.mkdir(parents=True, exist_ok=True)
    write_rows(OUT / "01_agent_type_candidates.csv", TYPE_FIELDS, records)
    write_rows(
        OUT / "02_type_summary.csv",
        ["typeID", "name", "agent_count", "percent_of_agents"],
        [{"typeID": tid, "name": name, "agent_count": type_counts[tid],
          "percent_of_agents": round(100 * type_counts[tid] / len(records), 2)}
         for tid, name in sorted(type_configs.items())]
    )
    matrix = []
    for tid, types in sorted(requested.items()):
        for loc_type in types:
            if loc_type == 2:
                treatment = "DWELLINGS_FROM_SCRIPT_22_NOT_POI"
            elif loc_type == 1:
                treatment = "PUBLIC_SPACE_POLICY_REQUIRED"
            elif loc_type == 33:
                treatment = "CLASSROOMS_NOT_IN_POI_EXPORT"
            elif loc_type == 4:
                treatment = "WORKPLACE_ID_MATCHING_REQUIRED"
            elif loc_type == 3:
                treatment = "SCHOOL_ASSIGNMENT_REQUIRED"
            elif not local_poi_counts[loc_type]:
                treatment = "NO_POI_WITH_PRIMARY_TYPE_LOCALLY"
            else:
                treatment = "LOCAL_POIS_AVAILABLE_NOT_YET_LINKED"
            matrix.append({"typeID": tid, "agent_type_name": type_configs[tid],
                           "agents_of_type": type_counts[tid],
                           "needed_location_type": loc_type,
                           "local_pois_with_primary_type": local_poi_counts[loc_type],
                           "next_step": treatment})
    write_rows(OUT / "03_required_location_type_matrix.csv",
               ["typeID", "agent_type_name", "agents_of_type",
                "needed_location_type", "local_pois_with_primary_type", "next_step"], matrix)
    write_rows(OUT / "04_review_flags.csv", ["flag", "agent_count"],
               [{"flag": k, "agent_count": v} for k, v in flags_count.most_common()])

    txt = [
        "23 - Candidate agent-type classification and location requirements (NOT final assignment)",
        f"Settlement config: {SETTLEMENT}; agents: {len(records)}; POIs: {len(poi_ids)}",
        f"Agent types config: {CONFIG}",
        "", "Agent type counts:",
    ]
    txt += [f"  {tid} ({type_configs[tid]}): {type_counts[tid]}" for tid in sorted(type_configs)]
    txt += ["", "Review flags:"]
    txt += [f"  {k}: {v}" for k, v in flags_count.most_common()]
    txt += [
        "", "LIMITATIONS (important):",
        "- Mapping is a provisional heuristic based on age, schooling_type, and employment_layer_status.",
        "- School enrolment takes priority if an agent is both student and employed; this is flagged for review.",
        "- All workers default to type 6; no evidence of shift timing to justify type 7.",
        "- The nine PanSim type definitions are not all naturally determined from the synthetic fields (tourists, etc.).",
        "- Required location types are the union across day types and WB states plus 1,2,12,14.",
        "- Missing type-14 POIs locally does not imply that real doctors are absent; other towns may be needed.",
        "- POI counts are from the PRIMARY category only; a multipurpose POI may cover other activities.",
        "- No actual POI / job / school / home locations are assigned by this script.",
        "- Job location IDs WP_* must never be replaced merely by a nearby shop POI.",
        "- A single physical POI can serve both work and visitor roles with one physical location ID.",
        "- Pilot CSV homes are GHSL cell centres, not exact home coordinates.",
        "- No PanSim agents.json or locations.json has been generated.",
    ]
    (OUT / "05_method_notes.txt").write_text("\n".join(txt) + "\n", encoding="utf-8")
    print("\n".join(txt[:len(type_configs) + 5]))
    print("\nOutputs:", OUT)
    for p in sorted(OUT.iterdir()):
        print(" -", p.name)


if __name__ == "__main__":
    main()
