"""23b - Mohacs: refine provisional PanSim agent types, without assigning POIs.

Run from PyCharm (green Run button). Standard-library-only Python 3.9+.
Inputs: script 22 Mohacs outputs, optional script 23 output, local PanSim JSONs.
Outputs: outputs/mohacs_pansim_agent_types_23b/ (never modifies source files).

Model assumptions are intentionally explicit, especially for preschool,
working students and anomalous ages. DO NOT interpret age as an occupation.
"""

import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

SETTLEMENT = "mohacs"  # This 23b revision is specifically for Mohacs.
KSH_CODE = "23959"

# The input has no separate kindergarten-enrolment field. This uses age 3-5
# as a provisional behavioural model classification, not as verified attendance.
# Change to "KEEP_STAY_HOME" to retain PanSim type 8 for these children.
PRESCHOOL_POLICY = "INFER_AGE_3_TO_5"  # or "KEEP_STAY_HOME"

# Keep university/secondary students with unusual ages visible and reviewable.
# Never infer a teaching occupation from their age or study status.
SENIOR_STUDENT_REVIEW_AGE = 65


def locate_root():
    """Supports running from scripts/ OR data/pansim_reference/."""
    for root in Path(__file__).resolve().parents:
        required = root / "outputs" / f"{SETTLEMENT}_pansim_pilot_22" / f"01_{SETTLEMENT}_agents_with_home_cells.csv"
        if required.is_file() and (root / "data" / "pansim_reference" / "config").is_dir():
            return root
    raise FileNotFoundError(
        "Project root not found. Need outputs/mohacs_pansim_pilot_22/"
        "01_mohacs_agents_with_home_cells.csv and data/pansim_reference/config/"
    )


def csv_rows(path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def save_csv(path, fieldnames, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def as_int(value, label):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"Invalid {label}: {value!r}") from None


def school_level(raw):
    """Uses actual schooling_type values observed in the Mohacs CSV.

    'NAPP' appears for NO_SCHOOL and is treated as unavailable, NOT kindergarten.
    """
    s = str(raw or "").strip().casefold()
    if not s or s in {"napp", "nan", "none", "no_school"}:
        return "none"
    if "alapfokú képzésre jár" in s:
        return "primary"
    if any(token in s for token in (
        "felsőfokú", "felsőoktatási", "mesterképzés", "alapképzés",
        "doktori", "szakirányú továbbképzés", "osztatlan",
    )):
        return "tertiary"
    if any(token in s for token in (
        "érettségit", "érettségire", "középfokú", "szakképzés", "szakmai képzés",
    )):
        return "secondary"
    return "unknown"


def classify(row):
    """Return classification, reason, severity, and transparent review flags."""
    age = as_int(row.get("exact_age"), "exact_age")
    if age < 0 or age > 120:
        raise ValueError(f"Age out of supported audit range: {age}")

    attend = str(row.get("school_attendance_status", "")).strip().upper()
    emp = str(row.get("employment_layer_status", "")).strip().upper()
    level = school_level(row.get("schooling_type"))
    working = emp in {"EMP_DOM", "EMP_FOREIGN"}
    studying = attend == "SCHOOL"
    flags = []
    alt = ""
    reasons = []
    basis = ""

    if emp not in {"NOT_EMP", "EMP_DOM", "EMP_FOREIGN"}:
        flags.append("UNKNOWN_EMPLOYMENT_STATUS")
    if attend not in {"SCHOOL", "NO_SCHOOL"}:
        flags.append("UNKNOWN_SCHOOL_ATTENDANCE")
    if attend == "NO_SCHOOL" and level not in {"none", "unknown"}:
        flags.append("SCHOOL_LEVEL_PRESENT_WITH_NO_ATTENDANCE")
    if studying and level == "none":
        flags.append("ENROLLED_BUT_NO_SCHOOL_LEVEL")

    if age <= 2:
        tid, reason, basis = 1, "AGE_0_TO_2", "AGE_OBSERVED"
        if studying or working:
            flags.append("UNDER_3_STUDENT_OR_EMPLOYEE")

    elif 3 <= age <= 5 and not studying and not working:
        if PRESCHOOL_POLICY == "INFER_AGE_3_TO_5":
            tid, reason, basis = 2, "PRESCHOOL_AGE_INFERENCE_NOT_CONFIRMED_ENROLMENT", "AGE_BASED_ASSUMPTION"
            flags.append("PRESCHOOL_ASSUMED_FROM_AGE")
            alt = "8"
        else:
            tid, reason, basis = 8, "PRESCHOOL_NOT_VERIFIED_RETAIN_HOME", "NO_DIRECT_PRESCHOOL_DATA"
            flags.append("PRESCHOOL_ENROLMENT_UNKNOWN")
            alt = "2"

    elif studying:
        if level == "primary":
            tid, reason, basis = 3, "EXPLICIT_PRIMARY_ENROLMENT", "OBSERVED_SCHOOL_LEVEL"
            if age < 6 or age > 17:
                flags.append("PRIMARY_ENROLMENT_AT_UNUSUAL_AGE")
                if age < 6: alt = "2"
        elif level == "secondary":
            tid, reason, basis = 4, "EXPLICIT_SECONDARY_ENROLMENT", "OBSERVED_SCHOOL_LEVEL"
            if age < 12:
                flags.append("SECONDARY_ENROLMENT_BELOW_12")
            elif age > 25:
                flags.append("ADULT_SECONDARY_ENROLMENT_CHECK")
        elif level == "tertiary":
            tid, reason, basis = 5, "EXPLICIT_TERTIARY_ENROLMENT", "OBSERVED_SCHOOL_LEVEL"
            if age < 16:
                flags.append("TERTIARY_ENROLMENT_BELOW_16")
        else:
            tid = 3 if age <= 14 else (4 if age <= 18 else 5)
            reason, basis = "ENROLLED_LEVEL_UNKNOWN_AGE_FALLBACK", "AGE_BASED_ASSUMPTION"
            flags.append("SCHOOL_LEVEL_UNKNOWN_AGE_FALLBACK")

        if working:
            # One PanSim agent has one primary behaviour type. Keep schooling
            # as primary provisionally; highlight that the job also exists.
            flags.append("STUDENT_AND_EMPLOYED_DUAL_ROLE")
            alt = "6"
        if age >= SENIOR_STUDENT_REVIEW_AGE:
            flags.append("SENIOR_STUDENT_AGE_65_PLUS_MANUAL_REVIEW")
            # Suggested alternative only, never automatically replace reported
            # enrolment; being old does NOT make someone a teacher.
            if not working: alt = "8"
        elif tid == 4 and age >= 26:
            flags.append("ADULT_SECONDARY_EDUCATION_NOT_AUTOMATIC_ERROR")

        if tid == 5:
            flags.append("TERTIARY_STUDIES_MAY_BE_OUTSIDE_MOHACS")

    elif working:
        tid, reason, basis = 6, "EMPLOYED_NO_REPORTED_SCHOOL", "EMPLOYMENT_OBSERVED_SHIFT_UNKNOWN"
        flags.append("SHIFT_UNKNOWN_STANDARD_SCHEDULE_ASSUMED")
        if 3 <= age <= 5:
            flags.append("PRESCHOOL_AGE_EMPLOYED_UNEXPECTED")
        if 6 <= age <= 14:
            flags.append("CHILD_EMPLOYED_REVIEW")
        if age >= 65:
            flags.append("SENIOR_WORKER_VALIDITY_REVIEW")

    else:
        tid, reason, basis = 8, "NO_REPORTED_EMPLOYMENT_OR_ENROLMENT", "OBSERVED_NON_ATTENDANCE"
        if age == 6:
            flags.append("AGE_6_SCHOOL_OR_PRESCHOOL_STATUS_AMBIGUOUS")
            alt = "2"
        elif 7 <= age <= 14:
            flags.append("AGE_7_TO_14_NOT_ENROLLED_HIGH_PRIORITY")
            alt = "3"
        elif 15 <= age <= 17:
            flags.append("AGE_15_TO_17_NOT_ENROLLED_REVIEW")

    if studying and working and age <= 14:
        flags.append("EMPLOYED_CHILD_ENROLLED_REVIEW")

    # TEAOR is an economic activity category, not occupation / job title.
    if working and str(row.get("workplace_teaor_code", "")).strip().upper() == "P":
        flags.append("WORKS_IN_EDUCATION_SECTOR_NOT_PROOF_OF_TEACHING")

    high_prefixes = {
        "UNKNOWN_EMPLOYMENT_STATUS", "UNKNOWN_SCHOOL_ATTENDANCE",
        "SCHOOL_LEVEL_PRESENT_WITH_NO_ATTENDANCE", "UNDER_3_STUDENT_OR_EMPLOYEE",
        "PRIMARY_ENROLMENT_AT_UNUSUAL_AGE", "SECONDARY_ENROLMENT_BELOW_12",
        "TERTIARY_ENROLMENT_BELOW_16", "SENIOR_STUDENT_AGE_65_PLUS_MANUAL_REVIEW",
        "PRESCHOOL_AGE_EMPLOYED_UNEXPECTED", "CHILD_EMPLOYED_REVIEW",
        "AGE_7_TO_14_NOT_ENROLLED_HIGH_PRIORITY", "EMPLOYED_CHILD_ENROLLED_REVIEW",
    }
    medium = {
        "STUDENT_AND_EMPLOYED_DUAL_ROLE", "ENROLLED_BUT_NO_SCHOOL_LEVEL",
        "SCHOOL_LEVEL_UNKNOWN_AGE_FALLBACK", "AGE_6_SCHOOL_OR_PRESCHOOL_STATUS_AMBIGUOUS",
        "AGE_15_TO_17_NOT_ENROLLED_REVIEW", "ADULT_SECONDARY_ENROLMENT_CHECK",
    }
    if any(f in high_prefixes for f in flags):
        severity = "HIGH"
    elif any(f in medium for f in flags):
        severity = "MEDIUM"
    elif flags:
        severity = "INFO"
    else:
        severity = "NONE"

    return {
        "pansim_typeID_23b": tid,
        "type_reason_23b": reason,
        "evidence_basis": basis,
        "school_level_interpreted": level,
        "currently_employed": "YES" if working else "NO",
        "currently_enrolled_in_school_data": "YES" if studying else "NO",
        "dual_student_employee": "YES" if studying and working else "NO",
        "alternative_type_for_manual_review": alt,
        "review_severity": severity,
        "review_flags_23b": " | ".join(flags),
    }


def is_healthcare_related(p):
    try:
        tags = json.loads(p.get("osm_tags_json") or "{}")
        if not isinstance(tags, dict):
            tags = {}
    except (TypeError, ValueError):
        tags = {}
    amenity = str(tags.get("amenity") or p.get("osm_amenity") or "").casefold()
    healthcare = str(tags.get("healthcare") or "").casefold()
    name = str(p.get("name") or tags.get("name") or "")
    tokens = ("rendelő", "orvos", "klinika", "kórház", "gyógyszertár",
              "patika", "fogászat", "egészség", "medical", "clinic")
    health_amenities = {"hospital", "doctors", "clinic", "pharmacy", "dentist", "veterinary"}
    return amenity in health_amenities or bool(healthcare) or any(x in name.casefold() for x in tokens), amenity, healthcare


def main():
    if PRESCHOOL_POLICY not in {"INFER_AGE_3_TO_5", "KEEP_STAY_HOME"}:
        raise ValueError("PRESCHOOL_POLICY must be INFER_AGE_3_TO_5 or KEEP_STAY_HOME")

    root = locate_root()
    inp = root / "outputs" / f"{SETTLEMENT}_pansim_pilot_22"
    old_dir = root / "outputs" / f"{SETTLEMENT}_pansim_agent_types_23"
    out = root / "outputs" / f"{SETTLEMENT}_pansim_agent_types_23b"
    cfg = root / "data" / "pansim_reference" / "config"
    agent_file = inp / f"01_{SETTLEMENT}_agents_with_home_cells.csv"
    poi_file = inp / f"02_{SETTLEMENT}_pois.csv"

    with (cfg / "agentTypes_3.json").open("r", encoding="utf-8-sig") as f:
        agent_config = json.load(f)
    with (cfg / "locationTypes.json").open("r", encoding="utf-8-sig") as f:
        location_config = json.load(f)

    names = {int(t["ID"]): t["name"] for t in agent_config["types"]}
    allowed_location_types = {int(x["ID"]) for x in location_config["types"]}
    required = {}
    for t in agent_config["types"]:
        tid = int(t["ID"])
        needs = {int(location_config[k]) for k in ("publicSpace", "home", "hospital", "doctor")}
        for sched in t["schedulesUnique"]:
            for event in sched["schedule"]:
                needs.add(int(event["type"]))
        if needs - allowed_location_types:
            raise ValueError(f"Unknown location types in PanSim type {tid}: {needs - allowed_location_types}")
        required[tid] = sorted(needs)

    prev_file = old_dir / "01_agent_type_candidates.csv"
    previous = {}
    if prev_file.is_file():
        for row in csv_rows(prev_file):
            aid = row.get("agent_id", "")
            if not aid or aid in previous:
                raise ValueError("Duplicate/empty agent ID in script 23")
            previous[aid] = row.get("candidate_pansim_typeID", "")
    else:
        print("NOTE: Script-23 output not found. Before/after changes will not be computed.")

    source = []
    changed = []
    high_medium = []
    by_type = Counter()
    previous_types = Counter()
    flags_count = Counter()
    severities = Counter()
    school_cohorts = Counter()
    all_ids = set()

    for raw in csv_rows(agent_file):
        aid = raw.get("agent_id", "")
        if not aid or aid in all_ids:
            raise ValueError(f"Missing/duplicate agent ID: {aid!r}")
        all_ids.add(aid)
        if str(raw.get("settlement_ksh_code", "")).strip() != KSH_CODE:
            raise ValueError(f"Non-Mohacs agent encountered: {aid}")
        c = classify(raw)
        tid = int(c["pansim_typeID_23b"])
        if tid not in names:
            raise ValueError(f"PanSim agent type {tid} is not in agentTypes_3.json")
        old = previous.get(aid, "")
        if previous and not old:
            raise ValueError(f"Agent from script 22 absent from script 23: {aid}")
        if old:
            previous_types[int(old)] += 1
        for flag in filter(None, c["review_flags_23b"].split(" | ")):
            flags_count[flag] += 1
        severities[c["review_severity"]] += 1
        by_type[tid] += 1
        age = int(raw["exact_age"])
        age_band = "0-2" if age <= 2 else "3-5" if age <= 5 else "6" if age == 6 else "7-14" if age <= 14 else "15-17" if age <= 17 else "18-25" if age <= 25 else "26-64" if age <= 64 else "65+"
        school_cohorts[(age_band, c["school_level_interpreted"], raw.get("school_attendance_status", ""),
                        c["currently_employed"], tid)] += 1
        row = {
            "agent_id": aid,
            "exact_age": age,
            "sex": raw.get("sex", ""),
            "employment_layer_status": raw.get("employment_layer_status", ""),
            "economic_activity_status_calibrated": raw.get("economic_activity_status_calibrated", ""),
            "school_attendance_status": raw.get("school_attendance_status", ""),
            "schooling_type": raw.get("schooling_type", ""),
            "workplace_teaor_code": raw.get("workplace_teaor_code", ""),
            "workplace_id": raw.get("workplace_id", ""),
            "workplace_settlement": raw.get("workplace_settlement", ""),
            "home_cell_id": raw.get("home_cell_id", ""),
            "pansim_typeID_23": old,
            **c,
            "pansim_type_name_23b": names[tid],
            "required_location_types": " | ".join(map(str, required[tid])),
        }
        source.append(row)
        if old and int(old) != tid:
            changed.append(row)
        if c["review_severity"] in {"HIGH", "MEDIUM"}:
            high_medium.append(row)

    if not source:
        raise ValueError("No input agents")
    if previous and len(previous) != len(source):
        raise ValueError("Script 22 and script 23 agent counts do not agree")

    poi_counts = Counter()
    healthcare_rows = []
    all_poi_ids = set()
    for p in csv_rows(poi_file):
        locid = p.get("pansim_location_id", "")
        if not locid or locid in all_poi_ids:
            raise ValueError(f"Duplicate/empty POI location ID: {locid!r}")
        all_poi_ids.add(locid)
        cat = as_int(p.get("primary_pansim_category", ""), "primary_pansim_category")
        poi_counts[cat] += 1
        candidate, amenity, healthcare = is_healthcare_related(p)
        if candidate:
            healthcare_rows.append({
                "pansim_location_id": locid,
                "name": p.get("name", ""),
                "primary_pansim_category": cat,
                "osm_amenity": amenity,
                "osm_healthcare": healthcare,
                "latitude": p.get("latitude", ""),
                "longitude": p.get("longitude", ""),
                "note": "CANDIDATE_TAG_ONLY_NOT_AUTOMATIC_DOCTOR_RECLASSIFICATION",
            })

    out.mkdir(parents=True, exist_ok=True)
    cols = list(source[0])
    save_csv(out / "01_refined_agent_type_candidates.csv", cols, source)
    save_csv(out / "02_type_summary_before_after.csv",
             ["typeID", "type_name", "old_script23_count", "new_script23b_count", "difference", "share_of_agents_percent"],
             [{"typeID": tid, "type_name": name,
               "old_script23_count": previous_types[tid] if previous else "",
               "new_script23b_count": by_type[tid],
               "difference": by_type[tid] - previous_types[tid] if previous else "",
               "share_of_agents_percent": round(100 * by_type[tid] / len(source), 2)}
              for tid, name in sorted(names.items())])
    save_csv(out / "03_changed_agent_types.csv", cols, changed)
    save_csv(out / "04_high_medium_priority_review.csv", cols, high_medium)
    save_csv(out / "05_review_flag_summary.csv", ["flag", "number_of_agents"],
             [{"flag": f, "number_of_agents": n} for f, n in flags_count.most_common()])
    save_csv(out / "06_education_age_cohorts.csv",
             ["age_band", "school_level", "school_attendance_status", "employed", "pansim_typeID_23b", "count"],
             [{"age_band": a, "school_level": l, "school_attendance_status": att,
               "employed": emp, "pansim_typeID_23b": tid, "count": cnt}
              for (a, l, att, emp, tid), cnt in sorted(school_cohorts.items())])

    matrix = []
    for tid, location_types in sorted(required.items()):
        for code in location_types:
            if code == 2:
                note = "HOME_FROM_DWELLING_ID_NOT_POI"
            elif code == 1:
                note = "PUBLIC_SPACE_NEEDS_SEPARATE_POLICY"
            elif code == 33:
                note = "CLASSROOM_NEEDS_GENERATION_OR_CONFIG_DECISION"
            elif code == 4:
                note = "WORKPLACE_MAY_PHYSICALLY_BE_SHOP_SCHOOL_ETC_KEEP_WP_ID"
            elif code == 3:
                note = "SCHOOL_SITE_AND_ENROLMENT_ASSIGNMENT_REQUIRED"
            elif code == 44:
                note = "NO_LOCAL_UNIVERSITY_IN_PILOT_CROSS_SETTLEMENT_NEEDED"
            elif code == 14:
                note = "NO_PRIMARY_DOCTORS_POI_TAGS_MAY_BE_INCOMPLETE"
            elif poi_counts[code] == 0:
                note = "NO_LOCAL_PRIMARY_POI_FOR_THIS_TYPE"
            else:
                note = "POSSIBLE_VISITOR_SITE_NOT_ASSIGNED"
            matrix.append({"agent_typeID": tid, "agent_type_name": names[tid],
                           "agents": by_type[tid], "required_location_type": code,
                           "number_of_local_pois_with_primary_type": poi_counts[code], "handling_note": note})
    save_csv(out / "07_required_location_types_review.csv",
             ["agent_typeID", "agent_type_name", "agents", "required_location_type",
              "number_of_local_pois_with_primary_type", "handling_note"], matrix)
    save_csv(out / "08_healthcare_osm_tag_candidates.csv",
             ["pansim_location_id", "name", "primary_pansim_category", "osm_amenity", "osm_healthcare",
              "latitude", "longitude", "note"], healthcare_rows)

    notes = [
        "23b - MOHACS REFINED AGENT TYPES (PROVISIONAL / NO POI ASSIGNMENT)",
        f"Residents: {len(source)}; distinct homes/POIs are not changed; local POIs: {len(all_poi_ids)}",
        f"Preschool policy: {PRESCHOOL_POLICY}",
        "", "Before / after counts:",
    ]
    notes += [f"  {tid} {name}: {previous_types[tid] if previous else '?'} -> {by_type[tid]}"
              for tid, name in sorted(names.items())]
    notes += ["", f"Changed typeID rows: {len(changed)}",
              f"HIGH/MEDIUM review cases: {len(high_medium)}", "Review severities:"]
    notes += [f"  {k}: {v}" for k, v in sorted(severities.items())]
    notes += ["", "Review flags:"]
    notes += [f"  {k}: {v}" for k, v in flags_count.most_common()]
    notes += [
        "", "METHODOLOGICAL RESTRICTIONS:",
        "- Ages 3-5 are PROVISIONAL kindergarten-type candidates under the chosen age-inference policy.",
        "  NO_SCHOOL does not prove absence of kindergarten; we lack actual kindergarten enrolment.",
        "- Age 6 not attending formal school remains ambiguous (delayed school start, nursery, etc).",
        "- Adult/senior enrolment may reflect lifelong learning OR synthetic data inconsistency.",
        "  Never infer 'teacher' solely because an old person has a schooling label.",
        "- TEAOR economic sector is not a job-title record; occupation remains unknown.",
        "- Student+employed dual-role is NOT represented by two PanSim agent typeIDs. Review it before final runs.",
        "- Without work-shift information employed agents get provisional standard-worker type 6.",
        "- Mohacs lacks a university POI; Mohacs residents can study outside the settlement.",
        "- Missing primary type-14 doctor POIs cannot be fixed by silently turning pharmacies into doctors.",
        "- Do not turn a WP_* ID into a random nearby POI. The same physical POI may have worker and visitor roles.",
        "- The PanSim RealMovement code requires specific locations even for hospital/public-space/doctor/home.",
        "- This output changes no source CSVs and creates no PanSim agents.json or locations.json.",
        "", f"Local healthcare-related POI tag candidates: {len(healthcare_rows)}",
        f"Source: {agent_file}",
    ]
    (out / "09_method_notes.txt").write_text("\n".join(notes) + "\n", encoding="utf-8")

    print("=== 23b Mohacs: agent type refinement (no POI assignment) ===")
    print(f"Agents: {len(source)} | POIs: {len(all_poi_ids)} | preschool policy: {PRESCHOOL_POLICY}")
    print("PanSim types (script 23 -> script 23b):")
    for tid, name in sorted(names.items()):
        print(f"  {tid}: {previous_types[tid] if previous else '?':>5} -> {by_type[tid]:>5}  {name}")
    print(f"Changed rows: {len(changed)}; HIGH/MEDIUM priority review: {len(high_medium)}")
    print("Common review flags:")
    for name, count in flags_count.most_common(10):
        print(f"  {name}: {count}")
    print("Healthcare-related local OSM POI tag candidates:", len(healthcare_rows))
    print("Outputs:", out)
    for path in sorted(out.iterdir()):
        print("  -", path.name)


if __name__ == "__main__":
    main()
