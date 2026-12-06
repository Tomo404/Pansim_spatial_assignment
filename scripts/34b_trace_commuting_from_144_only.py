
from pathlib import Path
from collections import Counter, defaultdict
import csv
import unicodedata

# ============================================================
# 34b - INGÁZÁS VISSZAKÖVETÉSE A 144-ES ÁGENSTÁBLÁBÓL
# ============================================================
# Nem módosítja a bemeneti fájlt.
# Nem generál új munkahelyeket.
# Csak a Python standard library-t használja.
# ============================================================

ROOT = Path(__file__).resolve().parent.parent

INPUT_CANDIDATES = [
    ROOT / "outputs/agent_attribute_generation/"
           "health_status_assignment/"
           "144_agents_with_refined_health_status.csv",
    ROOT / "data/raw_agents/"
           "144_agents_with_refined_health_status.csv",
]

OUTPUT_FOLDER = ROOT / "outputs/commuting_trace_34b"

EXPECTED_AGENTS = 9_597_574
EXPECTED_DOMESTIC = 4_596_079
EXPECTED_FOREIGN = 122_581

MAX_ROWS = None  # None = teljes országos állomány

MISSING = {
    "", "napp", "na", "nan", "none", "null",
    "unknown", "foreign", "no_work", "pending_dom"
}


# ============================================================
# 1. SEGÉDFÜGGVÉNYEK
# ============================================================

def find_input_file():
    for path in INPUT_CANDIDATES:
        if path.is_file():
            return path

    raise FileNotFoundError(
        "Nem találom a 144-es CSV-t. "
        "Ellenőrizd az INPUT_CANDIDATES útvonalakat!"
    )


def normalize_county(value):
    text = str(value or "").strip().casefold()

    if text in MISSING:
        return ""

    text = text.replace("vármegye", "")
    text = text.replace("megye", "")
    text = text.strip()

    text = "".join(
        ch for ch in unicodedata.normalize("NFD", text)
        if unicodedata.category(ch) != "Mn"
    )

    text = "".join(ch for ch in text if ch.isalnum())

    if text in {"fovaros", "budapest", "budapestfovaros"}:
        return "budapest"

    return text


def percentage(numerator, denominator):
    if denominator == 0:
        return 0.0

    return 100 * numerator / denominator


def save_csv(filename, columns, rows):
    path = OUTPUT_FOLDER / filename

    with path.open(
        "w", encoding="utf-8-sig", newline=""
    ) as file:
        writer = csv.DictWriter(
            file, fieldnames=columns
        )
        writer.writeheader()
        writer.writerows(rows)

    print("Mentve:", path.name)


# ============================================================
# 2. ORSZÁGOS ADATOK FELDOLGOZÁSA
# ============================================================

def process_agents(input_file):

    counters = Counter()
    method_counts = defaultdict(Counter)
    fallback_counts = defaultdict(Counter)
    county_transitions = Counter()
    workplace_ids = set()
    home_ksh_codes = set()

    required_columns = {
        "employment_layer_status",
        "county_name",
        "workplace_county",
        "old_worker_residence_county",
        "domestic_worker_assignment_method"
    }

    with input_file.open(
        "r", encoding="utf-8-sig", newline=""
    ) as file:

        reader = csv.DictReader(file)
        headers = set(reader.fieldnames or [])

        missing_columns = required_columns - headers

        if missing_columns:
            raise ValueError(
                "Hiányzó oszlopok: "
                + ", ".join(sorted(missing_columns))
            )

        for row in reader:

            if MAX_ROWS is not None:
                if counters["agents_total"] >= MAX_ROWS:
                    break

            counters["agents_total"] += 1

            status = (
                row.get("employment_layer_status", "")
                .strip().upper()
            )

            home_ksh = (
                row.get("settlement_ksh_code", "")
                .strip()
            )

            if home_ksh:
                home_ksh_codes.add(home_ksh)

            if status == "EMP_FOREIGN":
                counters["foreign_workers"] += 1
                continue

            if status != "EMP_DOM":
                counters["other_agents"] += 1
                continue

            counters["domestic_workers"] += 1

            workplace_id = row.get("workplace_id", "").strip()

            if workplace_id.startswith("WP_"):
                workplace_ids.add(workplace_id)
            else:
                counters["invalid_workplace_id"] += 1

            method = (
                row.get("domestic_worker_assignment_method", "")
                .strip().upper()
                or "MISSING"
            )

            fallback = (
                row.get("old_worker_fallback_level", "")
                .strip().upper()
                or "MISSING"
            )

            method_counts[method]["workers"] += 1
            fallback_counts[(method, fallback)]["workers"] += 1

            current_home = normalize_county(
                row.get("county_name", "")
            )

            old_home = normalize_county(
                row.get("old_worker_residence_county", "")
            )

            work_county = normalize_county(
                row.get("workplace_county", "")
            )

            # --------------------------------------------
            # Jelenlegi ingázási kapcsolat
            # --------------------------------------------

            if current_home and work_county:

                counters["current_known"] += 1
                method_counts[method]["current_known"] += 1

                fallback_counts[
                    (method, fallback)
                ]["current_known"] += 1

                if current_home == work_county:

                    counters["current_local"] += 1
                    method_counts[method]["current_local"] += 1

                    fallback_counts[
                        (method, fallback)
                    ]["current_local"] += 1

            else:
                counters["current_county_missing"] += 1

            # --------------------------------------------
            # Régi worker ingázási kapcsolata
            # --------------------------------------------

            if old_home and work_county:

                counters["old_known"] += 1
                method_counts[method]["old_known"] += 1

                fallback_counts[
                    (method, fallback)
                ]["old_known"] += 1

                if old_home == work_county:

                    counters["old_local"] += 1
                    method_counts[method]["old_local"] += 1

                    fallback_counts[
                        (method, fallback)
                    ]["old_local"] += 1

            else:
                counters["old_county_missing"] += 1

            # --------------------------------------------
            # Közvetlenül összehasonlítható esetek
            # --------------------------------------------

            if current_home and old_home and work_county:

                counters["both_known"] += 1

                was_local = old_home == work_county
                is_local = current_home == work_county

                if was_local:
                    counters["old_local_both"] += 1

                if is_local:
                    counters["current_local_both"] += 1

                if old_home != current_home:

                    counters["county_changed"] += 1

                    method_counts[
                        method
                    ]["county_changed"] += 1

                    fallback_counts[
                        (method, fallback)
                    ]["county_changed"] += 1

                    county_transitions[
                        (method, old_home, current_home)
                    ] += 1

                if was_local and not is_local:
                    counters["local_to_commuter"] += 1

                if not was_local and is_local:
                    counters["commuter_to_local"] += 1

                if method == "EXACT":
                    if old_home != current_home:
                        counters["exact_county_mismatch"] += 1

            if counters["agents_total"] % 1_000_000 == 0:
                print(
                    "Feldolgozott ágensek:",
                    f"{counters['agents_total']:,}"
                )

    counters["unique_workplaces"] = len(workplace_ids)
    counters["unique_home_ksh"] = len(home_ksh_codes)

    return (
        counters,
        method_counts,
        fallback_counts,
        county_transitions
    )


# ============================================================
# 3. FŐ ÖSSZESÍTÉS
# ============================================================

def create_summary(c):

    rows = []

    def add(metric, value, description):
        rows.append({
            "metric": metric,
            "value": value,
            "description": description
        })

    add("agents_total", c["agents_total"],
        "Összes ágens a 144-esben")

    add("domestic_workers", c["domestic_workers"],
        "Belföldön dolgozó ágensek")

    add("foreign_workers", c["foreign_workers"],
        "Külföldön dolgozó ágensek")

    add("other_agents", c["other_agents"],
        "Egyéb foglalkoztatási státuszok")

    add("unique_workplaces", c["unique_workplaces"],
        "Egyedi WP_* munkahelyazonosítók")

    add("unique_home_ksh", c["unique_home_ksh"],
        "Lakott KSH-területek")

    add("old_known", c["old_known"],
        "Régi worker megyei kapcsolatai")

    add("current_known", c["current_known"],
        "Jelenlegi megyei kapcsolatok")

    add("both_known", c["both_known"],
        "Mindkét oldalon összehasonlítható dolgozók")

    add("old_same_county", c["old_local"],
        "Régi worker saját megyében dolgozott")

    add("current_same_county", c["current_local"],
        "Jelenlegi ágens saját megyében dolgozik")

    add(
        "old_same_county_pct",
        percentage(c["old_local"], c["old_known"]),
        "Régi megyén belüli munkavégzés aránya (%)"
    )

    add(
        "current_same_county_pct",
        percentage(c["current_local"], c["current_known"]),
        "Jelenlegi megyén belüli munkavégzés aránya (%)"
    )

    add(
        "old_comparable_pct",
        percentage(c["old_local_both"], c["both_known"]),
        "Régi helyi arány azonos dolgozóhalmazon (%)"
    )

    add(
        "current_comparable_pct",
        percentage(c["current_local_both"], c["both_known"]),
        "Jelenlegi helyi arány azonos dolgozóhalmazon (%)"
    )

    add("residence_county_changed", c["county_changed"],
        "Régi és új lakómegye különbözik")

    add("local_to_commuter", c["local_to_commuter"],
        "Régen megyén belül, most megyén kívül dolgozik")

    add("commuter_to_local", c["commuter_to_local"],
        "Régen megyén kívül, most megyén belül dolgozik")

    add("exact_county_mismatch", c["exact_county_mismatch"],
        "EXACT párosításnál eltérő lakómegye")

    save_csv(
        "01_main_summary_34b.csv",
        ["metric", "value", "description"],
        rows
    )


# ============================================================
# 4. EXACT / FALLBACK ELLENŐRZÉS
# ============================================================

def create_method_table(method_counts):

    rows = []

    for method, c in method_counts.items():

        rows.append({
            "assignment_method": method,
            "workers": c["workers"],
            "old_known": c["old_known"],
            "old_same_county": c["old_local"],
            "old_same_county_pct": percentage(
                c["old_local"], c["old_known"]
            ),
            "current_known": c["current_known"],
            "current_same_county": c["current_local"],
            "current_same_county_pct": percentage(
                c["current_local"], c["current_known"]
            ),
            "residence_county_changed": c["county_changed"]
        })

    rows.sort(key=lambda x: x["workers"], reverse=True)

    save_csv(
        "02_by_assignment_method_34b.csv",
        [
            "assignment_method", "workers",
            "old_known", "old_same_county",
            "old_same_county_pct",
            "current_known", "current_same_county",
            "current_same_county_pct",
            "residence_county_changed"
        ],
        rows
    )


# ============================================================
# 5. RÉGI FALLBACK SZINTEK
# ============================================================

def create_fallback_table(fallback_counts):

    rows = []

    for (method, fallback), c in fallback_counts.items():

        rows.append({
            "assignment_method": method,
            "old_worker_fallback_level": fallback,
            "workers": c["workers"],
            "old_known": c["old_known"],
            "old_same_county_pct": percentage(
                c["old_local"], c["old_known"]
            ),
            "current_known": c["current_known"],
            "current_same_county_pct": percentage(
                c["current_local"], c["current_known"]
            ),
            "residence_county_changed": c["county_changed"]
        })

    rows.sort(key=lambda x: x["workers"], reverse=True)

    save_csv(
        "03_old_fallback_breakdown_34b.csv",
        [
            "assignment_method",
            "old_worker_fallback_level",
            "workers", "old_known",
            "old_same_county_pct",
            "current_known",
            "current_same_county_pct",
            "residence_county_changed"
        ],
        rows
    )


# ============================================================
# 6. LAKÓMEGYE-VÁLTOZÁSOK
# ============================================================

def create_transition_table(transitions):

    rows = []

    for key, count in transitions.most_common():

        method, old_county, new_county = key

        rows.append({
            "assignment_method": method,
            "old_residence_county": old_county,
            "current_residence_county": new_county,
            "workers": count
        })

    save_csv(
        "04_changed_county_pairs_34b.csv",
        [
            "assignment_method",
            "old_residence_county",
            "current_residence_county",
            "workers"
        ],
        rows
    )


# ============================================================
# 7. INTEGRITÁS-ELLENŐRZÉS
# ============================================================

def create_integrity_checks(c):

    checks = [
        (
            "agent_count",
            c["agents_total"] == EXPECTED_AGENTS
        ),
        (
            "domestic_workers",
            c["domestic_workers"] == EXPECTED_DOMESTIC
        ),
        (
            "foreign_workers",
            c["foreign_workers"] == EXPECTED_FOREIGN
        ),
        (
            "employment_status_partition",
            c["agents_total"] == (
                c["domestic_workers"]
                + c["foreign_workers"]
                + c["other_agents"]
            )
        ),
        (
            "old_county_available",
            c["old_known"] == c["domestic_workers"]
        ),
        (
            "exact_county_consistency",
            c["exact_county_mismatch"] == 0
        )
    ]

    rows = []

    for name, passed in checks:
        rows.append({
            "check": name,
            "status": "OK" if passed else "REVIEW"
        })

    save_csv(
        "05_integrity_checks_34b.csv",
        ["check", "status"],
        rows
    )


# ============================================================
# 8. MAGYAR JELENTÉS
# ============================================================

def create_report(c):

    old_share = percentage(
        c["old_local_both"], c["both_known"]
    )

    new_share = percentage(
        c["current_local_both"], c["both_known"]
    )

    report = f"""
34b - INGÁZÁS VISSZAKÖVETÉSE A 144-ES TÁBLÁBÓL

Összes ágens: {c['agents_total']:,}
Belföldi dolgozók: {c['domestic_workers']:,}
Külföldi dolgozók: {c['foreign_workers']:,}
Szintetikus munkahelyek: {c['unique_workplaces']:,}
Lakott KSH-területek: {c['unique_home_ksh']:,}

RÉGI WORKER MEGYEI INGÁZÁS:
Saját megyében: {c['old_local']:,}
Arány: {percentage(c['old_local'], c['old_known']):.2f}%

JELENLEGI ÁGENS MEGYEI INGÁZÁS:
Saját megyében: {c['current_local']:,}
Arány: {percentage(c['current_local'], c['current_known']):.2f}%

AZONOS ÖSSZEHASONLÍTHATÓ DOLGOZÓHALMAZON:
Régi arány: {old_share:.2f}%
Új arány: {new_share:.2f}%
Eltérés: {new_share - old_share:+.2f} százalékpont

Régi és új lakómegye eltér:
{c['county_changed']:,} dolgozó

Régen saját megyében, most más megyében:
{c['local_to_commuter']:,} dolgozó

Régen más megyében, most saját megyében:
{c['commuter_to_local']:,} dolgozó

EXACT párosításnál eltérő lakómegye:
{c['exact_county_mismatch']:,}

FONTOS:
Ez nem rekonstruálja a régi ágens eredeti
lakótelepülését. Kizárólag megyei szintű
összehasonlítás a 144-esben megőrzött mezőkből.

A korábbi commuting_matrix.csv külön
adatgenerálási fázisból is származhat.

Nincs adatátírás vagy újragenerálás.
"""

    report_path = OUTPUT_FOLDER / "06_report_hu_34b.txt"

    report_path.write_text(
        report, encoding="utf-8"
    )

    print(report)


# ============================================================
# 9. FŐPROGRAM
# ============================================================

def main():

    OUTPUT_FOLDER.mkdir(
        parents=True, exist_ok=True
    )

    input_file = find_input_file()

    print("34b - Ingázási ellenőrzés")
    print("Forrás:", input_file)

    (
        counters,
        method_counts,
        fallback_counts,
        county_transitions
    ) = process_agents(input_file)

    create_summary(counters)
    create_method_table(method_counts)
    create_fallback_table(fallback_counts)
    create_transition_table(county_transitions)
    create_integrity_checks(counters)
    create_report(counters)

    print("Kész.")
    print("Kimenet:", OUTPUT_FOLDER)


if __name__ == "__main__":
    main()
