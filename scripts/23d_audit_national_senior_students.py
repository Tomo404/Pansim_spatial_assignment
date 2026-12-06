"""
23d - Országos időskori iskolába járási anomáliaaudit.

CSAK OLVAS / ELLENŐRIZ. Nem módosít ágenseket, nem generál új
PanSim-bemeneteket, és nem nyúl az oktatási/OSM-helyszínadatokhoz.

Helye a projekt scripts/ könyvtára; PyCharmban változtatás nélkül futtatható.
Nem használ pandas-t, a teljes országos CSV-t csak EGYSZER olvassa végig.
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from pathlib import Path

# ----------------------------------------------------------------------
# BEÁLLÍTÁSOK (normál PyCharm-futtatáshoz nem szükséges módosítani)
# ----------------------------------------------------------------------
NATIONAL_CSV_OVERRIDE: Path | None = None
OUT_OVERRIDE: Path | None = None
MOHACS_KSH = "23959"
SENIOR_AGE = 65
RANK_MIN_POPULATION = 5000  # csak az összehasonlításnál, nem szűri a listát
REPORT_EVERY_ROWS = 1_000_000

REQUIRED = (
    "agent_id", "exact_age", "school_attendance_status",
    "schooling_type", "settlement_ksh_code",
)
OPTIONAL = (
    "settlement_name", "county_name", "sex",
    "school_attendance_assignment_method", "school_attendance_source",
    "employment_layer_status", "economic_activity_status_calibrated",
    "activity_education_age_group",
)

DETAIL_FIELDS = [
    "agent_id", "exact_age", "sex", "county_name", "settlement_name",
    "settlement_ksh_code", "school_attendance_status", "schooling_type",
    "school_attendance_assignment_method", "school_attendance_source",
    "employment_layer_status", "economic_activity_status_calibrated",
    "activity_education_age_group",
]

AGE_BANDS = [
    "00-05", "06-14", "15-19", "20-29", "30-39", "40-49",
    "50-59", "60-64", "65-69", "70-79", "80+",
]


def project_root() -> Path:
    file_path = Path(__file__).resolve()
    for candidate in file_path.parents:
        if (candidate / "data" / "raw_agents").is_dir() and (candidate / "outputs").is_dir():
            return candidate
    # Ha a script a scripts/ mappában van, ezen az úton is működik.
    return file_path.parents[1]


def choose_input(root: Path) -> Path:
    if NATIONAL_CSV_OVERRIDE is not None:
        p = Path(NATIONAL_CSV_OVERRIDE)
        if not p.is_file():
            raise FileNotFoundError(f"Nem található az override ágens-CSV: {p}")
        return p

    candidates = [
        root / "data" / "raw_agents" / "144_agents_with_refined_health_status.csv",
        root.parent / "pansim_population_project" / "outputs" / "agent_attribute_generation"
        / "health_status_assignment" / "144_agents_with_refined_health_status.csv",
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise FileNotFoundError(
        "Nem található az országos ágens-CSV. Próbált útvonalak:\n" +
        "\n".join(f" - {p}" for p in candidates) +
        "\nÁllítsd be a NATIONAL_CSV_OVERRIDE értékét a valódi fájlra."
    )


def age_band(age: int) -> str:
    if age <= 5:
        return "00-05"
    if age <= 14:
        return "06-14"
    if age <= 19:
        return "15-19"
    if age <= 29:
        return "20-29"
    if age <= 39:
        return "30-39"
    if age <= 49:
        return "40-49"
    if age <= 59:
        return "50-59"
    if age <= 64:
        return "60-64"
    if age <= 69:
        return "65-69"
    if age <= 79:
        return "70-79"
    return "80+"


def num_rate(numerator: int, denominator: int, multiplier: float = 1000.0) -> float:
    return round(multiplier * numerator / denominator, 3) if denominator else 0.0


def write_csv(path: Path, cols: list[str], data: list[dict]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(data)


def main() -> None:
    root = project_root()
    input_csv = choose_input(root)
    out = Path(OUT_OVERRIDE) if OUT_OVERRIDE is not None else (
        root / "outputs" / "national_senior_students_audit_23d"
    )
    out.mkdir(parents=True, exist_ok=True)

    print("23d - ORSZÁGOS IDŐS TANULÓI AUDIT (nincs adatátírás)")
    print("Bemenet:", input_csv)
    print("Kimenet:", out)

    age_pop = Counter()
    age_students = Counter()
    county_pop = Counter()
    county_seniors = Counter()
    county_senior_students = Counter()
    settlement_pop = Counter()
    settlement_seniors = Counter()
    settlement_senior_students = Counter()
    settlement_info = {}
    schooling_type_65 = Counter()
    method_by_age = Counter()
    employment_65 = Counter()
    school_status_raw = Counter()
    ages_65 = Counter()
    missing_ages = 0
    missing_mandatory = []
    total = 0
    all_students = 0
    students_40plus = 0
    seniors_65plus = 0
    senior_students_65plus = 0
    students_70plus = 0
    students_80plus = 0
    mohacs_65_detail = 0

    details_path = out / "06_all_65plus_student_records.csv"
    mohacs_path = out / "07_mohacs_65plus_detail.csv"
    with input_csv.open("r", encoding="utf-8-sig", newline="", buffering=1024 * 1024) as inp, \
            details_path.open("w", encoding="utf-8-sig", newline="") as detail_handle, \
            mohacs_path.open("w", encoding="utf-8-sig", newline="") as mohacs_handle:
        reader = csv.reader(inp)
        header = next(reader, None)
        if not header:
            raise ValueError("A forrás CSV üres.")
        header = [x.strip().lstrip("\ufeff") for x in header]
        idx = {column: pos for pos, column in enumerate(header)}
        missing_mandatory = sorted(set(REQUIRED) - set(idx))
        if missing_mandatory:
            raise ValueError(
                "Hiányzó kötelező oszlopok: " + ", ".join(missing_mandatory) +
                "\nMeglévő oszlopok: " + ", ".join(header)
            )
        absent_optional = sorted(set(OPTIONAL) - set(idx))
        if absent_optional:
            print("FIGYELEM: nem elérhető opcionális mezők:", ", ".join(absent_optional))

        def get(row: list[str], column: str) -> str:
            colnum = idx.get(column)
            return row[colnum].strip() if colnum is not None and colnum < len(row) else ""

        detail_writer = csv.DictWriter(detail_handle, fieldnames=DETAIL_FIELDS)
        mohacs_writer = csv.DictWriter(mohacs_handle, fieldnames=DETAIL_FIELDS)
        detail_writer.writeheader()
        mohacs_writer.writeheader()

        for row in reader:
            total += 1
            if total % REPORT_EVERY_ROWS == 0:
                print(f"Feldolgozva: {total:,} ágens; 65+ tanuló: {senior_students_65plus:,}")
            raw_age = get(row, "exact_age")
            try:
                age = int(float(raw_age))
                if age < 0 or age > 120:
                    raise ValueError("age outside 0-120")
            except (ValueError, OverflowError):
                missing_ages += 1
                continue

            ksh = get(row, "settlement_ksh_code")
            county = get(row, "county_name") or "NINCS_MEGADVA"
            city = get(row, "settlement_name") or f"KSH_{ksh or 'UNKNOWN'}"
            key = (ksh, county, city)
            # KSH-kódnak kell azonosítania a települést; ide a rendezéshez
            # még a neve/megye is bekerül, de összesítéskor a KSH az elsődleges.
            age = int(age)
            band = age_band(age)
            age_pop[band] += 1
            county_pop[county] += 1
            settlement_pop[ksh] += 1
            if ksh not in settlement_info:
                settlement_info[ksh] = (city, county)
            elif settlement_info[ksh] != (city, county):
                # Eltérő településnév esetén a statisztikát NEM bontjuk szét.
                pass

            senior = age >= SENIOR_AGE
            if senior:
                seniors_65plus += 1
                county_seniors[county] += 1
                settlement_seniors[ksh] += 1

            status = get(row, "school_attendance_status").upper()
            school_status_raw[status] += 1
            school = status == "SCHOOL"
            if not school:
                continue

            all_students += 1
            age_students[band] += 1
            if age >= 40:
                students_40plus += 1
                method = get(row, "school_attendance_assignment_method").upper() or "HIANYZIK"
                method_by_age[(band, method)] += 1

            if not senior:
                continue

            senior_students_65plus += 1
            county_senior_students[county] += 1
            settlement_senior_students[ksh] += 1
            schooling_type_65[get(row, "schooling_type") or "HIANYZIK"] += 1
            employment_65[get(row, "employment_layer_status") or "HIANYZIK"] += 1
            ages_65[age] += 1
            if age >= 70:
                students_70plus += 1
            if age >= 80:
                students_80plus += 1

            detail = {name: get(row, name) for name in DETAIL_FIELDS}
            detail_writer.writerow(detail)
            if ksh == MOHACS_KSH:
                mohacs_writer.writerow(detail)
                mohacs_65_detail += 1

    # 01: országos életkori eloszlás (nemcsak tanulók: denominátorok is)
    age_rows = [
        {
            "age_band": band,
            "population": age_pop[band],
            "students": age_students[band],
            "student_percent_within_band": num_rate(age_students[band], age_pop[band], 100),
        }
        for band in AGE_BANDS
    ]
    write_csv(out / "01_national_age_band_summary.csv", list(age_rows[0]), age_rows)

    # 02: vármegyei eredmények
    county_rows = [
        {
            "county_name": county,
            "population": county_pop[county],
            "population_65plus": county_seniors[county],
            "students_65plus": county_senior_students[county],
            "students_65plus_per_1000_seniors": num_rate(
                county_senior_students[county], county_seniors[county]
            ),
            "students_65plus_per_10000_population": num_rate(
                county_senior_students[county], county_pop[county], 10000
            ),
        }
        for county in county_pop
    ]
    county_rows.sort(key=lambda x: (-x["students_65plus"], x["county_name"]))
    write_csv(out / "02_county_65plus_summary.csv", list(county_rows[0]), county_rows)

    # 03: valamennyi település, akkor is, ha 0 idős tanulója van
    settlement_rows = []
    for ksh, residents in settlement_pop.items():
        city, county = settlement_info[ksh]
        older = settlement_seniors[ksh]
        school_older = settlement_senior_students[ksh]
        settlement_rows.append({
            "settlement_ksh_code": ksh,
            "settlement_name": city,
            "county_name": county,
            "population": residents,
            "population_65plus": older,
            "students_65plus": school_older,
            "students_65plus_per_1000_seniors": num_rate(school_older, older),
            "students_65plus_per_10000_population": num_rate(school_older, residents, 10000),
        })
    settlement_rows.sort(key=lambda x: (-x["students_65plus"], x["settlement_name"]))
    write_csv(out / "03_settlement_65plus_summary.csv", list(settlement_rows[0]), settlement_rows)

    # 04: képzéstípus
    schooling_rows = [
        {"schooling_type": label, "students_65plus": count}
        for label, count in schooling_type_65.most_common()
    ]
    write_csv(out / "04_senior_65plus_schooling_types.csv",
              ["schooling_type", "students_65plus"], schooling_rows)

    # 05: módszer, életkor szerinti bontás. EXACT vs FALLBACK külön!
    method_rows = [
        {"age_band": band, "assignment_method": method, "student_count": count}
        for (band, method), count in method_by_age.items()
    ]
    method_rows.sort(key=lambda x: (AGE_BANDS.index(x["age_band"]), x["assignment_method"]))
    write_csv(out / "05_school_assignment_methods_age40plus.csv",
              ["age_band", "assignment_method", "student_count"], method_rows)

    # 08: értelmező jelentés, Mohács összehasonlítás
    mohacs_row = next((r for r in settlement_rows if r["settlement_ksh_code"] == MOHACS_KSH), None)
    comparable = [r for r in settlement_rows if r["population"] >= RANK_MIN_POPULATION and r["population_65plus"] > 0]
    comparable_sorted = sorted(comparable,
                               key=lambda r: (-r["students_65plus_per_1000_seniors"], -r["students_65plus"], r["settlement_name"]))
    mohacs_rank = next((i for i, r in enumerate(comparable_sorted, 1)
                        if r["settlement_ksh_code"] == MOHACS_KSH), None)

    lines = [
        "23d – ORSZÁGOS IDŐS TANULÓI AUDIT (CSAK OLVASÁS)",
        "=" * 64,
        f"Bemenet: {input_csv}",
        f"Összes beolvasott ágens: {total}",
        f"Érvénytelen vagy hiányzó életkor: {missing_ages}",
        f"Összes SCHOOL státuszú ágens: {all_students}",
        f"40 év feletti SCHOOL: {students_40plus}",
        f"65 éves vagy idősebb lakos: {seniors_65plus}",
        f"65 éves vagy idősebb SCHOOL: {senior_students_65plus}",
        f"70 éves vagy idősebb SCHOOL: {students_70plus}",
        f"80 éves vagy idősebb SCHOOL: {students_80plus}",
        f"65+ SCHOOL / 1000 fő 65+ lakos: {num_rate(senior_students_65plus, seniors_65plus)}",
        f"65+ SCHOOL / 10000 teljes lakos: {num_rate(senior_students_65plus, total, 10000)}",
        "",
        "MOHÁCS (KSH 23959)",
        "-" * 64,
    ]
    if mohacs_row:
        lines += [
            f"Lakosok: {mohacs_row['population']}",
            f"65+ lakosok: {mohacs_row['population_65plus']}",
            f"65+ SCHOOL: {mohacs_row['students_65plus']}",
            f"65+ SCHOOL / 1000 helyi 65+ lakos: {mohacs_row['students_65plus_per_1000_seniors']}",
            f"65+ SCHOOL / 10000 helyi lakos: {mohacs_row['students_65plus_per_10000_population']}",
            f"Rangsor a legalább {RANK_MIN_POPULATION} lakosú települések között (65+ korosztályra vetítve): "
            f"{mohacs_rank or 'nem rangsorolható'} / {len(comparable_sorted)}",
            f"Részletezett mohácsi 65+ SCHOOL rekordok: {mohacs_65_detail}",
        ]
        if mohacs_row["students_65plus"] != 25:
            lines.append("FIGYELEM: Mohács korábbi 23b/23c eredménye 25 volt, az új állomány ettől eltér!")
    else:
        lines.append("Mohács nem szerepel a bemeneti állományban.")

    lines += [
        "", "KORCSOPORTOS MÓDSZEREK (40+ éves SCHOOL)", "-" * 64,
    ]
    for row in method_rows:
        lines.append(f"{row['age_band']}: {row['assignment_method']}: {row['student_count']}")
    lines += ["", "65+ TANULÓK FOGLALKOZTATÁSI STÁTUSZA", "-" * 64]
    for label, count in employment_65.most_common():
        lines.append(f"{label}: {count}")
    lines += ["", "LEGIDŐSEBB TANULÓK ÉLETKORAI", "-" * 64]
    for age, count in sorted(ages_65.items(), reverse=True)[:20]:
        lines.append(f"{age} év: {count}")
    lines += [
        "", "ÉRTELMEZÉS ÉS KORLÁTOK", "-" * 64,
        "- A SCHOOL statisztikai besorolás: önmagában nem bizonyít egyéni, valós iskolai részvételt.",
        "- A régi generáló script 40 év felett összevont korcsoportot használt.",
        "- Az EXACT a demográfiai célcsoporton belüli kijelölést jelenti, nem életkori hitelességi garanciát.",
        "- A FALLBACK lazább célcsoport szerinti hozzárendelést jelent; a részletes fallback-szint nem feltétlenül tárolódik.",
        "- Az iskolai VÉGZETTSÉG (education_level_calibrated) nem azonos a jelenlegi SCHOOL státusszal.",
        "- A 65+ esetek NEM automatikusan hibák: az összesített arányt és egyes képzéseket is vizsgálni kell.",
        "- Nem módosítottunk ágensadatot. Ez a script nem hoz létre PanSim-bemenetet.",
        "- A hungary_sites_v2.zip intézményi helyszínadatai külön következő feladat, nem az itt mért SCHOOL státusz forrásai.",
        "", "KIMENETEK", "-" * 64,
        *[p.name for p in sorted(out.iterdir()) if p.is_file()],
    ]
    (out / "08_audit_report_hu.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n".join(lines[:15]))
    print("\nKész. A forrás CSV-t nem módosítottam.")
    print("Kimenetek:")
    for p in sorted(out.iterdir()):
        if p.is_file():
            print(" -", p)


if __name__ == "__main__":
    main()
