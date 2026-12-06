
from pathlib import Path
from collections import Counter
import csv

ROOT = Path(__file__).resolve().parents[1]

AGENTS = ROOT / "data/raw_agents/157_agents_with_optimized_health_status.csv"

WORKPLACES = (
    ROOT / "outputs/national_city_ksh_validation_29f"
    / "02_workplace_ksh_mapping_29f.csv"
)

SETTLEMENTS = (
    ROOT / "outputs/national_commuting_audit_31"
    / "02_commuting_by_ksh_31.csv"
)

OUT = ROOT / "outputs/local_workplace_capacity_audit_37"


def clean(value):
    return str(value or "").strip()


def clean_ksh(value):
    value = clean(value)
    return str(int(value)) if value.isdigit() else ""


def sector(value):
    # A TEÁOR-kódot nem csoportosítjuk automatikusan.
    return clean(value).upper()


def read_csv(path, required):
    if not path.is_file():
        raise FileNotFoundError(f"Hiányzó bemenet: {path}")

    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = set(required) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name}: hiányzik {sorted(missing)}")
        yield from reader


def write_csv(path, columns, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def main():
    OUT.mkdir(parents=True, exist_ok=True)

    print("37 - HELYI MUNKAHELYI KAPACITÁS ELLENŐRZÉSE")
    print("Csak olvasás, nincs újrakiosztás.\n")

    # 1. Munkahelyek: cél-KSH + ágazat + férőhely
    supply = Counter()
    supply_by_city = Counter()
    workplace_total = 0
    worker_slots = 0
    invalid_workplaces = 0

    print("29f munkahelyek beolvasása...")

    for row in read_csv(
        WORKPLACES,
        ["workplace_id", "ksh_29f", "teaor", "workers"]
    ):
        ksh = clean_ksh(row["ksh_29f"])
        teaor = sector(row["teaor"])
        workers = int(row["workers"])

        workplace_total += 1
        worker_slots += workers

        if not ksh or not teaor or workers <= 0:
            invalid_workplaces += 1
            continue

        supply[(ksh, teaor)] += workers
        supply_by_city[ksh] += workers

    print("Munkahelyek:", f"{workplace_total:,}")
    print("Férőhelyek:", f"{worker_slots:,}")
    print("Hiányos munkahelyek:", f"{invalid_workplaces:,}")

    # 2. Lakóhelyi dolgozói kereslet, ágazatonként
    demand = Counter()
    demand_by_city = Counter()
    domestic = 0
    missing_sector = 0
    missing_home = 0
    sector_examples = Counter()

    print("\n157-es ágensállomány feldolgozása...")

    for row in read_csv(
        AGENTS,
        [
            "employment_layer_status",
            "settlement_ksh_code",
            "workplace_teaor_code"
        ]
    ):
        if clean(row["employment_layer_status"]).upper() != "EMP_DOM":
            continue

        domestic += 1

        home = clean_ksh(row["settlement_ksh_code"])
        teaor = sector(row["workplace_teaor_code"])

        if not home:
            missing_home += 1
            continue

        if not teaor or teaor in {"NA", "NAPP", "NAN", "NONE"}:
            missing_sector += 1
            continue

        demand[(home, teaor)] += 1
        demand_by_city[home] += 1
        sector_examples[teaor] += 1

        if domestic % 1_000_000 == 0:
            print("  Belföldi dolgozók:", f"{domestic:,}")

    print("\nBelföldi dolgozók:", f"{domestic:,}")
    print("Hiányzó lakó-KSH:", missing_home)
    print("Hiányzó ágazat:", missing_sector)

    # 3. Elméleti helyi kapacitás azonos ágazaton belül
    # Ez felső korlát, nem konkrét munkavállaló-hozzárendelés.
    exact_capacity = Counter()
    demand_total = Counter()
    supply_total = Counter()
    sector_results = []

    for (home, teaor), residents in demand.items():
        jobs = supply[(home, teaor)]
        possible = min(residents, jobs)

        exact_capacity[home] += possible
        demand_total[home] += residents

        sector_results.append({
            "home_ksh": home,
            "teaor": teaor,
            "resident_workers": residents,
            "jobs_in_same_ksh_same_teaor": jobs,
            "max_possible_local_workers": possible,
            "unmatched_residents_at_this_sector": residents - possible
        })

    for (home, teaor), jobs in supply.items():
        supply_total[home] += jobs

    # 4. A 31-es tényleges adataival való összevetés
    results = []
    observed_sum = 0
    upper_no_sector_sum = 0
    upper_sector_sum = 0
    workers_sum = 0

    invalid_bounds = 0
    zero_local_with_capacity = 0
    improvement_total = 0

    for row in read_csv(
        SETTLEMENTS,
        [
            "ksh", "official_or_derived_city",
            "domestic_employed_residents",
            "jobs_at_target", "local_workers"
        ]
    ):
        code = clean_ksh(row["ksh"])
        city = row["official_or_derived_city"]

        residents = int(row["domestic_employed_residents"])
        jobs = int(row["jobs_at_target"])
        observed = int(row["local_workers"])

        upper_no_sector = min(residents, jobs)
        upper_sector = exact_capacity[code]

        opportunity = max(0, upper_sector - observed)

        if observed > upper_sector:
            invalid_bounds += 1

        if observed == 0 and upper_sector > 0:
            zero_local_with_capacity += 1

        improvement_total += opportunity
        observed_sum += observed
        upper_no_sector_sum += upper_no_sector
        upper_sector_sum += upper_sector
        workers_sum += residents

        results.append({
            "ksh": code,
            "city": city,
            "resident_domestic_workers": residents,
            "jobs_at_target": jobs,
            "observed_local_workers": observed,
            "maximum_without_teaor": upper_no_sector,
            "maximum_with_exact_teaor": upper_sector,
            "potential_additional_local": opportunity,
            "local_share_observed_pct": round(
                observed / residents * 100, 4
            ) if residents else 0,
            "local_share_teaor_upper_pct": round(
                upper_sector / residents * 100, 4
            ) if residents else 0,
            "observed_exceeds_teaor_bound": int(
                observed > upper_sector
            )
        })

    results.sort(
        key=lambda r: r["potential_additional_local"],
        reverse=True
    )

    sector_results.sort(
        key=lambda r: (
            r["home_ksh"],
            r["teaor"]
        )
    )

    write_csv(
        OUT / "01_settlement_capacity_37.csv",
        list(results[0]),
        results
    )

    write_csv(
        OUT / "02_sector_capacity_37.csv",
        [
            "home_ksh",
            "teaor",
            "resident_workers",
            "jobs_in_same_ksh_same_teaor",
            "max_possible_local_workers",
            "unmatched_residents_at_this_sector"
        ],
        sector_results
    )

    # 5. Integritási ellenőrzések
    checks = {
        "domestic_workers_expected":
            domestic == 4_594_974,
        "workplace_slots_equal_domestic":
            worker_slots == domestic,
        "all_workplaces_have_valid_keys":
            invalid_workplaces == 0,
        "all_domestic_workers_have_home":
            missing_home == 0,
        "all_domestic_workers_have_sector":
            missing_sector == 0,
        "sector_demand_complete":
            sum(demand.values()) == domestic,
        "residents_match_31":
            workers_sum == domestic,
        "observed_local_matches_31":
            observed_sum == 478_222,
        "sector_upper_not_above_simple_upper":
            upper_sector_sum <= upper_no_sector_sum,
        "observed_not_above_sector_upper":
            invalid_bounds == 0
    }

    report = [
        "37 - HELYI MUNKAHELYI KAPACITÁS AUDIT",
        "",
        f"Belföldi dolgozók: {domestic:,}",
        f"Munkahelyek: {workplace_total:,}",
        f"Munkahelyi férőhelyek: {worker_slots:,}",
        "",
        f"Ténylegesen helyben dolgozók: {observed_sum:,}",
        f"Elméleti helyi maximum TEÁOR nélkül: {upper_no_sector_sum:,}",
        f"Elméleti helyi maximum azonos TEÁOR mellett: {upper_sector_sum:,}",
        "",
        f"Tényleges helyi arány: {100*observed_sum/domestic:.2f}%",
        f"TEÁOR szerinti elméleti felső arány: "
        f"{100*upper_sector_sum/domestic:.2f}%",
        f"Lehetséges további helyi párosítások felső korlátja: "
        f"{improvement_total:,}",
        f"Nulla helyi dolgozó, de van ágazatilag megfelelő "
        f"helyi kapacitás: {zero_local_with_capacity:,} település",
        f"Az ágazati felső korlátot meghaladó helyi értékek: "
        f"{invalid_bounds:,} település",
        "",
        "ELLENŐRZÉSEK:"
    ]

    for name, ok in checks.items():
        report.append(f"  {name}: {'OK' if ok else 'REVIEW'}")

    report += [
        "",
        "MÓDSZERTAN:",
        "A kapacitás min(resident workers, job slots) alapján",
        "számolódik település + TEÁOR csoportonként.",
        "Ez elméleti felső korlát, nem optimalizált tényleges",
        "munkavállaló-munkahely hozzárendelés.",
        "A jelenlegi munkacélokat és POI-kat nem módosítja.",
        "Budapest kerületei itt külön KSH-ként szerepelnek.",
        "",
        "LEGNAGYOBB KI NEM HASZNÁLT HELYI LEHETŐSÉGEK:"
    ]

    for r in results[:15]:
        report.append(
            f"  {r['city']} (KSH {r['ksh']}): "
            f"jelenlegi={r['observed_local_workers']:,}, "
            f"TEÁOR maximum={r['maximum_with_exact_teaor']:,}, "
            f"különbség={r['potential_additional_local']:,}"
        )

    text = "\n".join(report) + "\n"
    (OUT / "03_report_hu_37.txt").write_text(
        text, encoding="utf-8"
    )

    print("\n" + text)
    print("Kimenetek:", OUT)


if __name__ == "__main__":
    main()
