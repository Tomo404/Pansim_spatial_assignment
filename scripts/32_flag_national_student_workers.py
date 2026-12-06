# -*- coding: utf-8 -*-
"""32 - Orszagos tanulo-dolgozo flag (PanSim), az eredeti 144-es allomany alapjan.

Nem modositja a 144-es forrasfajlt, az agent_typeID-t, a rutint vagy a POI-kat.
Egy agens ket fuggetlen tulajdonsaga:
  - tanul: school_attendance_status == SCHOOL
  - dolgozik: employment_layer_status in {EMP_DOM, EMP_FOREIGN}
A ketto egyuttesen: is_student_worker == 1. Ezt NEM tekintjuk automatikusan
'levelezos' agensnek: a kepzesi munkarend nincs a forrasban bizonyitva.

Az 01-es fajl kis mezoju, *minden* agensre vonatkozo kulso flagtabla.
A 02-es csak a tanulo+dolg. agenseket listazza reszletesen.
Nagy allomanyhoz streaming CSV, pandas nelkul; a teljes agensallomany nem kerul RAM-ba.

Futtatas a projekt gyokerebol:
  python scripts/32_flag_national_student_workers.py
  python scripts/32_flag_national_student_workers.py --agents <144 CSV> --out <mappa>
  python scripts/32_flag_national_student_workers.py --dual-only  # nem ir 9.6M soros 01-est

Python 3.10+, csak standard library.
"""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_AGENTS = ROOT / "data/raw_agents/157_agents_with_optimized_health_status.csv"
DEFAULT_BASELINE = ROOT / "outputs/national_commuting_audit_31/01_national_core_totals_31.csv"
DEFAULT_OUT = ROOT / "outputs/national_student_worker_flags_32"

REQUIRED = {"agent_id", "school_attendance_status", "schooling_type", "employment_layer_status", "workplace_id"}
WORK_STATUSES = {"EMP_DOM", "EMP_FOREIGN"}
EXPECTED_EMP = WORK_STATUSES | {"NOT_EMP"}
EXPECTED_SCHOOL = {"SCHOOL", "NO_SCHOOL"}


def norm(s: str | None) -> str:
    return str(s or "").strip()


def classify_school_level(s: str) -> str:
    """Csak a schooling_type szoveges tartalmabol. Nem azonos az iskola tenyleges helyevel."""
    x = s.casefold().strip()
    if any(t in x for t in ("felsőfokú", "felsőoktatási", "mesterképzés", "alapképzés", "doktori", "szakirányú", "osztatlan")):
        return "TERTIARY"
    if any(t in x for t in ("érettségit", "érettségire", "középfokú", "szakképzés", "szakmai képzés")):
        return "SECONDARY_VOCATIONAL"
    if any(t in x for t in ("alapfokú", "általános iskol")):
        return "PRIMARY"
    if any(t in x for t in ("óvod", "bölcsőd")):
        return "PRESCHOOL"
    return "UNKNOWN_OR_UNSPECIFIED"


def write_header(fh, cols):
    writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    return writer


def read_baseline(path: Path) -> dict:
    if not path.is_file():
        return {}
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        rd = csv.DictReader(fh)
        if not {"metric", "value"}.issubset(set(rd.fieldnames or [])):
            raise ValueError(f"Hibas 31-es baseline fejlec: {path}")
        return {r["metric"].strip(): r["value"].strip() for r in rd}


def main(args) -> None:
    source = Path(args.agents)
    baseline_path = Path(args.baseline)
    target = Path(args.out)
    if not source.is_file():
        raise FileNotFoundError(f"Nem talalhato a 144-es agensfajl: {source}\nAdj meg: --agents <utvonal>")
    target.mkdir(parents=True, exist_ok=True)

    all_cols = ["agent_id", "is_student_worker", "has_school_activity", "has_work_activity", "is_foreign_worker"]
    dual_cols = ["agent_id", "age", "home_ksh", "dwelling_id", "household_id",
                 "agent_typeID_existing", "school_attendance_status", "schooling_type", "school_level_group",
                 "employment_layer_status", "workplace_id", "workplace_settlement", "workplace_teaor_code",
                 "is_student_worker", "has_school_activity", "has_work_activity", "is_foreign_worker",
                 "proposed_future_agent_type", "schedule_policy", "review_flags"]
    c = Counter()
    by_group = Counter()
    reviews = Counter()
    unknown_status_samples = []
    baseline = read_baseline(baseline_path)

    with source.open("r", encoding="utf-8-sig", newline="") as inp, \
            (target / "02_student_worker_candidates_32.csv").open("w", encoding="utf-8-sig", newline="") as dual_fh:
        reader = csv.DictReader(inp)
        cols = set(reader.fieldnames or [])
        absent = sorted(REQUIRED - cols)
        if absent:
            raise ValueError(f"A 144-es forrasbol hianyoznak a kotelezo oszlopok: {absent}")
        # A 144-es allomanyban az agent_typeID jellemzoen meg nincs jelen;
        # ilyenkor szandekosan uresen hagyjuk, nem kovetkeztetjuk ki.
        dual_writer = write_header(dual_fh, dual_cols)
        all_fh = None
        try:
            if not args.dual_only:
                all_fh = (target / "01_all_agent_activity_flags_32.csv").open("w", encoding="utf-8-sig", newline="")
                all_writer = csv.writer(all_fh)
                all_writer.writerow(all_cols)

            for i, row in enumerate(reader, start=1):
                agent_id = norm(row["agent_id"])
                attend = norm(row["school_attendance_status"]).upper()
                emp = norm(row["employment_layer_status"]).upper()
                wp = norm(row["workplace_id"])
                school = attend == "SCHOOL"
                employed = emp in WORK_STATUSES
                foreign = emp == "EMP_FOREIGN"
                dual = school and employed
                c["total_agents"] += 1
                c[f"employment_status_{emp or 'EMPTY'}"] += 1
                c[f"attendance_status_{attend or 'EMPTY'}"] += 1
                if school:
                    c["students"] += 1
                if employed:
                    c["employed"] += 1
                if foreign:
                    c["foreign_employed"] += 1
                if emp == "EMP_DOM":
                    c["domestic_employed"] += 1
                c["STUDY_WORK" if dual else ("STUDY_ONLY" if school else ("WORK_ONLY" if employed else "NEITHER"))] += 1
                if dual:
                    c["student_workers"] += 1
                    if foreign:
                        c["dual_foreign"] += 1
                    else:
                        c["dual_domestic"] += 1
                if not agent_id:
                    reviews["EMPTY_AGENT_ID"] += 1
                if attend not in EXPECTED_SCHOOL:
                    reviews["UNKNOWN_ATTENDANCE_STATUS"] += 1
                if emp not in EXPECTED_EMP:
                    reviews["UNKNOWN_EMPLOYMENT_STATUS"] += 1
                if emp == "EMP_DOM" and not wp.startswith("WP_"):
                    reviews["DOMESTIC_EMPLOYED_WITHOUT_WP_ID"] += 1
                if not (attend in EXPECTED_SCHOOL and emp in EXPECTED_EMP) and len(unknown_status_samples) < 30:
                    unknown_status_samples.append((agent_id, attend, emp))

                if all_fh:
                    all_writer.writerow([agent_id, int(dual), int(school), int(employed), int(foreign)])

                if dual:
                    group = classify_school_level(norm(row["schooling_type"]))
                    text = norm(row["schooling_type"])
                    by_group[(emp, group, text or "EMPTY_SCHOOLING_TYPE")] += 1
                    flags = []
                    if group == "UNKNOWN_OR_UNSPECIFIED":
                        flags.append("SCHOOL_LEVEL_NEEDS_REVIEW")
                        reviews["DUAL_UNKNOWN_SCHOOLING_LEVEL"] += 1
                    if emp == "EMP_DOM" and not wp.startswith("WP_"):
                        flags.append("DOMESTIC_WORKPLACE_ID_REVIEW")
                    age = norm(row.get("exact_age", ""))
                    if age.isdecimal() and int(age) < 16:
                        flags.append("YOUNG_WORKING_STUDENT_REVIEW")
                        reviews["DUAL_UNDER_16"] += 1
                    if group != "TERTIARY":
                        flags.append("NON_TERTIARY_DUAL_ROLE_POLICY_OPEN")
                    dual_writer.writerow({
                        "agent_id": agent_id,
                        "age": age,
                        "home_ksh": norm(row.get("settlement_ksh_code", "")),
                        "dwelling_id": norm(row.get("dwelling_id", "")),
                        "household_id": norm(row.get("household_id", "")),
                        "agent_typeID_existing": norm(row.get("agent_typeID", "")),
                        "school_attendance_status": attend,
                        "schooling_type": text,
                        "school_level_group": group,
                        "employment_layer_status": emp,
                        "workplace_id": wp,
                        "workplace_settlement": norm(row.get("workplace_settlement", "")),
                        "workplace_teaor_code": norm(row.get("workplace_teaor_code", "")),
                        "is_student_worker": "1",
                        "has_school_activity": "1",
                        "has_work_activity": "1",
                        "is_foreign_worker": str(int(foreign)),
                        "proposed_future_agent_type": "",  # nem tudjuk, nappali vagy levelezo
                        "schedule_policy": "PENDING_SUPERVISOR_DECISION",
                        "review_flags": "|".join(flags),
                    })
                if i % 1_000_000 == 0:
                    print(f"  Feldolgozott agensek: {i:,}; dual szerepuek: {c['student_workers']:,}")
        finally:
            if all_fh:
                all_fh.close()

    with (target / "03_student_worker_by_school_level_32.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = write_header(f, ["employment_layer_status", "school_level_group", "schooling_type", "agents"])
        for (emp, group, text), num in sorted(by_group.items(), key=lambda x: (-x[1], x[0])):
            w.writerow({"employment_layer_status": emp, "school_level_group": group, "schooling_type": text, "agents": num})

    with (target / "04_quality_review_totals_32.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = write_header(f, ["review_flag", "agents", "interpretation"])
        interpretations = {
            "EMPTY_AGENT_ID": "Hianyzik az azonosito; rekordot nem irjuk at",
            "UNKNOWN_ATTENDANCE_STATUS": "Nem SCHOOL vagy NO_SCHOOL; a ketto kozul nem talalgatunk",
            "UNKNOWN_EMPLOYMENT_STATUS": "Nem NOT_EMP, EMP_DOM vagy EMP_FOREIGN",
            "DOMESTIC_EMPLOYED_WITHOUT_WP_ID": "Belfoldon dolgozonak nincs WP_ hivatkozasa",
            "DUAL_UNKNOWN_SCHOOLING_LEVEL": "Kettos szerep, de az iskolai szint nem azonosithato",
            "DUAL_UNDER_16": "Fiatal dolgozo-tanulo; modell-ellenorzesre jelolve",
        }
        for flag, count in sorted(reviews.items()):
            w.writerow({"review_flag": flag, "agents": count, "interpretation": interpretations.get(flag, "Ellenorizendo")})

    checks = [
        ("four_disjoint_activity_groups", c["STUDY_WORK"] + c["STUDY_ONLY"] + c["WORK_ONLY"] + c["NEITHER"] == c["total_agents"], str(c["total_agents"])),
        ("students_partition", c["STUDY_WORK"] + c["STUDY_ONLY"] == c["students"], str(c["students"])),
        ("employed_partition", c["STUDY_WORK"] + c["WORK_ONLY"] == c["employed"], str(c["employed"])),
        ("dual_domestic_plus_foreign", c["dual_domestic"] + c["dual_foreign"] == c["student_workers"], str(c["student_workers"])),
        ("employment_partition", c["domestic_employed"] + c["foreign_employed"] + c["employment_status_NOT_EMP"] == c["total_agents"], str(c["total_agents"])),
    ]
    mapping = {
        "agent_rows_total": c["total_agents"],
        "domestic_employed_agents": c["domestic_employed"],
        "foreign_employed_agents": c["foreign_employed"],
        "other_agents": c["employment_status_NOT_EMP"],
    }
    for key, value in mapping.items():
        if key in baseline:
            try:
                expected = int(baseline[key])
            except ValueError:
                continue
            checks.append(("baseline31_" + key, expected == value, f"31={expected}; 32={value}"))

    with (target / "05_integrity_checks_32.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = write_header(f, ["check", "status", "details"])
        for name, ok, detail in checks:
            w.writerow({"check": name, "status": "OK" if ok else "REVIEW", "details": detail})

    report = [
        "32 - ORSZAGOS TANULO-DOLGOZO FLAG, 144-ES FORRASBOL",
        f"Forras: {source}",
        f"Feldolgozott osszes agens: {c['total_agents']:,}",
        f"Tanul (SCHOOL): {c['students']:,}",
        f"Dolgozik (EMP_DOM vagy EMP_FOREIGN): {c['employed']:,}",
        f"  Belfoldi dolgozo: {c['domestic_employed']:,}",
        f"  Kulfoldi dolgozo: {c['foreign_employed']:,}",
        f"Tanul + dolgozik (dual): {c['student_workers']:,}",
        f"Csak tanul: {c['STUDY_ONLY']:,}",
        f"Csak dolgozik: {c['WORK_ONLY']:,}",
        f"Egyik sem: {c['NEITHER']:,}",
        f"  Belfoldi dolgozo tanulo: {c['dual_domestic']:,}",
        f"  Kulfoldi dolgozo tanulo: {c['dual_foreign']:,}",
        "", "KETTOS SZEREP KEPZESI SZINT SZERINT:",
    ]
    group_agg = Counter()
    for (emp, group, _), n in by_group.items():
        group_agg[(emp, group)] += n
    for (emp, group), n in sorted(group_agg.items(), key=lambda kv: (-kv[1], kv[0])):
        report.append(f"  {emp} / {group}: {n:,}")
    report += ["", "ELLENORZESEK:"]
    for name, ok, detail in checks:
        report.append(f"  {name}: {'OK' if ok else 'REVIEW'} ({detail})")
    if unknown_status_samples:
        report += ["", "ISMERETLEN STATUSZ MINTAK:"]
        for sample in unknown_status_samples:
            report.append("  " + " | ".join(sample))
    if baseline:
        report += ["", "31-ES KANONIKUS FOOSSZEGEK (ITT NEM UJRASZAMOLVA):"]
        for key in ("home_ksh_units_with_agents", "occupied_dwelling_ids_in_144", "unique_workplaces_29f", "poi_v1_total"):
            if key in baseline:
                report.append(f"  {key}: {baseline[key]}")
    else:
        report.append("\n31-es baseline nem all rendelkezesre: a foosszegek kulon nem ellenorizhetok.")
    report += [
        "", "MEGJEGYZES:",
        "- A kettos szerep nem bizonyit levelezos kepzest; az uj agens tipus kulon dontes.",
        "- A PanSim eddigi tipusait es napi rutinjait NEM modositjuk.",
        "- A belfoldi es kulfoldi dolgozokat kulon taroljuk; FOREIGN nem magyarorszagi munkahely-POI.",
        "- A 31-es lakas/telepules/POI foosszegek korabbi validalt eredmenyek, nem ez a szkript szamolja ujra.",
        "- A 32-es all-agent flag CSV azonosito-alapu hozzarendelesre keszult; az eredeti 144 CSV marad valtozatlan.",
    ]
    (target / "06_report_hu_32.txt").write_text("\n".join(report) + "\n", encoding="utf-8")
    print("\n".join(report[:22]))
    print(f"\nKimenetek: {target}")


def parse_args():
    p = argparse.ArgumentParser(description="32 - orszagos tanulo+dolg. flag")
    p.add_argument("--agents", default=DEFAULT_AGENTS, type=Path)
    p.add_argument("--baseline", default=DEFAULT_BASELINE, type=Path)
    p.add_argument("--out", default=DEFAULT_OUT, type=Path)
    p.add_argument(
        "--dual-only",
        action="store_true",
        default=True,
        help="Csak a kettos szerepueket listazza"
    )
    return p.parse_args()


if __name__ == "__main__":
    main(parse_args())
