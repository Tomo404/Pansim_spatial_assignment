
# -*- coding: utf-8 -*-
"""
41 - Baranyai ingazasi munkahelycsere-teszt.

Csak olvassa a 157-es agenslistat es a 29f munkahelyeket.
A csereket memoriaban szimulalja, NEM alkalmazza.
Python 3.10+, standard library.
"""

from pathlib import Path
from collections import Counter, defaultdict, deque
import csv
import random

ROOT = Path(__file__).resolve().parents[1]

AGENTS = (
    ROOT / "data/raw_agents"
    / "157_agents_with_optimized_health_status.csv"
)
WORKPLACES = (
    ROOT / "outputs/national_city_ksh_validation_29f"
    / "02_workplace_ksh_mapping_29f.csv"
)
CAPACITY = (
    ROOT / "outputs/local_workplace_capacity_audit_37"
    / "01_settlement_capacity_37.csv"
)
OUT = ROOT / "outputs/commuting_swap_pilot_41"

COUNTY = "Baranya"
SAMPLE_SIZE = 30000
MAX_PAIRS = 1500
SEED = 41


def ksh(value):
    s = str(value or "").strip()
    return str(int(s)) if s.isdigit() else ""


def county(value):
    return str(value or "").strip().removesuffix(
        " vármegye"
    ).strip()


def csv_rows(path, required):
    if not path.is_file():
        raise FileNotFoundError(f"Hiányzó bemenet: {path}")

    with path.open(
        encoding="utf-8-sig", newline=""
    ) as f:
        reader = csv.DictReader(f)

        missing = set(required) - set(
            reader.fieldnames or []
        )

        if missing:
            raise ValueError(
                f"{path.name}: hiányzó oszlopok: "
                f"{sorted(missing)}"
            )

        yield from reader


def write_csv(path, rows, columns):
    with path.open(
        "w", encoding="utf-8-sig", newline=""
    ) as f:
        writer = csv.DictWriter(
            f, fieldnames=columns
        )
        writer.writeheader()
        writer.writerows(rows)


def demographic_key(row):
    sex = row["sex"].strip().lower()
    education = row[
        "education_level_calibrated"
    ].strip()

    try:
        age = int(float(row["exact_age"]))
    except (ValueError, TypeError):
        return None

    if (
        not sex or not education
        or age < 15 or age > 120
    ):
        return None

    age_group = min((age // 5) * 5, 70)
    return (sex, age_group, education)


def take_sample():
    rng = random.Random(SEED)

    sample = []
    home_codes = set()
    totals = Counter()
    eligible = 0

    required = [
        "agent_id",
        "employment_layer_status",
        "county_name",
        "settlement_ksh_code",
        "workplace_county",
        "workplace_id",
        "workplace_teaor_code",
        "sex",
        "exact_age",
        "education_level_calibrated"
    ]

    print("157-es ágensállomány beolvasása...")

    for row in csv_rows(AGENTS, required):
        totals["all_agents"] += 1

        if totals["all_agents"] % 1000000 == 0:
            print(
                "  Feldolgozva:",
                f"{totals['all_agents']:,}"
            )

        status = row[
            "employment_layer_status"
        ].strip().upper()

        totals[status] += 1

        if county(row["county_name"]) != COUNTY:
            continue

        totals["county_residents"] += 1

        home = ksh(row["settlement_ksh_code"])

        if home:
            home_codes.add(home)

        if status != "EMP_DOM":
            continue

        totals["county_domestic"] += 1

        if county(row["workplace_county"]) != COUNTY:
            continue

        totals["same_county_workers"] += 1

        wid = row["workplace_id"].strip()
        teaor = row[
            "workplace_teaor_code"
        ].strip().upper()

        if (
            not home
            or not wid.startswith("WP_")
            or not teaor
            or not row["agent_id"].strip()
        ):
            totals["incomplete_workers"] += 1
            continue

        item = {
            "id": row["agent_id"].strip(),
            "home": home,
            "wid": wid,
            "sector": teaor,
            "demo": demographic_key(row)
        }

        eligible += 1

        # Egyenletes, reprodukalhato mintavetel.
        if len(sample) < SAMPLE_SIZE:
            sample.append(item)
        else:
            j = rng.randrange(eligible)

            if j < SAMPLE_SIZE:
                sample[j] = item

    totals["eligible_workers"] = eligible

    if (
        totals["all_agents"] != 9597574
        or totals["EMP_DOM"] != 4594974
    ):
        raise ValueError(
            "A 157-es országos főösszegek eltérnek "
            "a korábban validált értékektől."
        )

    return sample, home_codes, totals


def resolve_workplaces(sample, home_codes):
    wanted = {r["wid"] for r in sample}
    wp = {}

    print("Mintabeli munkahelyek ellenőrzése...")

    for row in csv_rows(
        WORKPLACES,
        ["workplace_id", "ksh_29f", "teaor"]
    ):
        wid = row["workplace_id"].strip()

        if wid not in wanted:
            continue

        if wid in wp:
            raise ValueError(
                f"Duplikált munkahely: {wid}"
            )

        wp[wid] = (
            ksh(row["ksh_29f"]),
            row["teaor"].strip().upper()
        )

    records = []
    issues = Counter()

    for item in sample:
        info = wp.get(item["wid"])

        if info is None:
            issues["missing_workplace"] += 1
            continue

        destination, sector = info

        # A megyei hovatartozást a teljes
        # Baranya-lakóhelyhalmazzal ellenőrizzük.
        if destination not in home_codes:
            issues["invalid_county_destination"] += 1
            continue

        if sector != item["sector"]:
            issues["teaor_mismatch"] += 1
            continue

        records.append({
            **item,
            "dest": destination
        })

    return records, issues


def simulate(records, home_codes, strict):
    pools = defaultdict(deque)

    def group_key(r, home=None):
        h = r["home"] if home is None else home

        if strict:
            return (
                r["sector"], r["demo"], h
            )

        return (r["sector"], h)

    # Csak a mar eleve ingazo dolgozok
    # vesznek reszt a cseretesztben.
    for i, r in enumerate(records):
        if r["home"] == r["dest"]:
            continue

        if strict and r["demo"] is None:
            continue

        pools[group_key(r)].append(i)

    used = set()
    pairs = []

    new_destinations = [
        r["dest"] for r in records
    ]
    new_workplace_ids = [
        r["wid"] for r in records
    ]

    for i, a in enumerate(records):

        if len(pairs) >= MAX_PAIRS:
            break

        if i in used or a["home"] == a["dest"]:
            continue

        if strict and a["demo"] is None:
            continue

        # A masik agens (B) olyan telepulesen
        # lakik, ahol A jelenleg dolgozik.
        queue = pools.get(
            group_key(a, home=a["dest"])
        )

        if not queue:
            continue

        while queue and queue[0] in used:
            queue.popleft()

        if not queue:
            continue

        j = queue.popleft()
        b = records[j]

        if not (
            i != j
            and a["sector"] == b["sector"]
            and b["home"] == a["dest"]
            and a["home"] != a["dest"]
            and b["home"] != b["dest"]
        ):
            raise ValueError(
                "Érvénytelen cserepár."
            )

        if strict and a["demo"] != b["demo"]:
            raise ValueError(
                "Demográfiai eltérés."
            )

        used.add(i)
        used.add(j)

        # A teljes munkahely-hozzarendelest
        # itt csak logikailag csereljuk.
        new_destinations[i] = b["dest"]
        new_destinations[j] = a["dest"]

        new_workplace_ids[i] = b["wid"]
        new_workplace_ids[j] = a["wid"]

        gain = 1 + int(
            b["dest"] == a["home"]
        )

        pairs.append({
            "agent_a": a["id"],
            "home_a": a["home"],
            "old_work_a": a["dest"],
            "new_work_a": b["dest"],
            "agent_b": b["id"],
            "home_b": b["home"],
            "old_work_b": b["dest"],
            "new_work_b": a["dest"],
            "teaor": a["sector"],
            "additional_local_workers": gain
        })

    before = sum(
        r["home"] == r["dest"]
        for r in records
    )

    after = sum(
        r["home"] == dest
        for r, dest in zip(
            records, new_destinations
        )
    )

    # A csere nem hozhat létre vagy tüntethet
    # el munkahelyi férőhelyet.
    checks = {
        "no_local_worker_lost":
            after >= before,

        "improvement_consistent":
            after - before == sum(
                p["additional_local_workers"]
                for p in pairs
            ),

        "workplace_occupancy_unchanged":
            Counter(
                r["wid"] for r in records
            ) == Counter(new_workplace_ids),

        "all_work_destinations_same_county":
            all(
                d in home_codes
                for d in new_destinations
            ),

        "number_of_workers_unchanged":
            len(records) == len(new_destinations)
    }

    if not all(checks.values()):
        raise RuntimeError(
            f"Csereellenőrzés sikertelen: {checks}"
        )

    return before, after, pairs, checks


def capacity_upper(home_codes):
    if not CAPACITY.is_file():
        return None

    result = Counter()

    for row in csv_rows(
        CAPACITY,
        [
            "ksh",
            "resident_domestic_workers",
            "observed_local_workers",
            "maximum_with_exact_teaor"
        ]
    ):
        if ksh(row["ksh"]) not in home_codes:
            continue

        result["residents"] += int(
            row["resident_domestic_workers"]
        )
        result["observed_local"] += int(
            row["observed_local_workers"]
        )
        result["teaor_upper"] += int(
            row["maximum_with_exact_teaor"]
        )
        result["settlements"] += 1

    return result


def main():
    OUT.mkdir(parents=True, exist_ok=True)

    print("41 - BARANYAI INGÁZÁSI CSERETESZT")
    print("Az eredeti adatok változatlanok.\n")

    sample, home_codes, totals = take_sample()
    records, issues = resolve_workplaces(
        sample, home_codes
    )

    if not records:
        raise RuntimeError(
            "Nem sikerült érvényes mintát előállítani."
        )

    results = {
        "SECTOR_ONLY": simulate(
            records, home_codes, strict=False
        ),
        "STRICT_DEMOGRAPHY": simulate(
            records, home_codes, strict=True
        )
    }

    fields = [
        "agent_a", "home_a",
        "old_work_a", "new_work_a",
        "agent_b", "home_b",
        "old_work_b", "new_work_b",
        "teaor", "additional_local_workers"
    ]

    for name, result in results.items():
        write_csv(
            OUT / f"01_swaps_{name}_41.csv",
            result[2],
            fields
        )

    report = [
        "41 - BARANYAI INGÁZÁSI CSERETESZT",
        "",
        f"Országos ágensek: {totals['all_agents']:,}",
        f"Belföldi dolgozók: {totals['EMP_DOM']:,}",
        f"Külföldi dolgozók: {totals['EMP_FOREIGN']:,}",
        f"Nem foglalkoztatottak: {totals['NOT_EMP']:,}",
        "",
        f"Baranyai lakosok: {totals['county_residents']:,}",
        f"Baranyai belföldi dolgozók: "
        f"{totals['county_domestic']:,}",
        f"Baranya -> Baranya dolgozók: "
        f"{totals['same_county_workers']:,}",
        f"Mintavételre jogosultak: "
        f"{totals['eligible_workers']:,}",
        f"Mintába került dolgozók: {len(sample):,}",
        f"29f után érvényes minta: {len(records):,}",
        "",
        "CSERETESZTEK:"
    ]

    for name, result in results.items():
        before, after, pairs, checks = result

        report.extend([
            f"  {name}",
            f"    eredeti helyben dolgozók: {before:,}",
            f"    csere után helyben: {after:,}",
            f"    cserepárok: {len(pairs):,}",
            f"    többlet helyi dolgozó: {after-before:,}",
            f"    eredeti helyi arány: "
            f"{100*before/len(records):.2f}%",
            f"    új helyi arány: "
            f"{100*after/len(records):.2f}%"
        ])

        for check, ok in checks.items():
            report.append(
                f"    {check}: {'OK' if ok else 'HIBA'}"
            )

    report.extend(["", "KIZÁRT MINTAREKORDOK:"])

    for reason, count in sorted(issues.items()):
        report.append(f"  {reason}: {count:,}")

    bounds = capacity_upper(home_codes)

    if bounds is not None:
        report.extend([
            "",
            "37-ES TELJES BARANYAI KAPACITÁS:",
            f"  lakóhelyi foglalkoztatottak: "
            f"{bounds['residents']:,}",
            f"  jelenlegi helyi dolgozók: "
            f"{bounds['observed_local']:,}",
            f"  elméleti TEÁOR felső korlát: "
            f"{bounds['teaor_upper']:,}"
        ])

    report.extend([
        "",
        "FONTOS:",
        "- Csak szimuláció; a 157-es változatlan.",
        "- A megyei OD-mátrix változatlan.",
        "- Munkahelyi férőhelyek változatlanok.",
        "- A csere azonos TEÁOR-on belül történik.",
        "- Nem minden lehetséges csere kerül megtalálásra.",
        "- Az eredmény a mintára vonatkozik.",
        "- Valódi módosítás esetén minden munkahelyi",
        "  metaadatot együtt kell frissíteni."
    ])

    text = "\n".join(report) + "\n"

    (OUT / "02_report_hu_41.txt").write_text(
        text, encoding="utf-8"
    )

    print("\n" + text)
    print("Kimenet:", OUT)


if __name__ == "__main__":
    main()
