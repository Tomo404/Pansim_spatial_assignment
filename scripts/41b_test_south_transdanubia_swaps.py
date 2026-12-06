
# -*- coding: utf-8 -*-
"""
41b - Del-Dunantul: Baranya, Somogy, Tolna.
Szigoru, demografiailag es TEAOR szerint egyezo
munkahelycseres teszt, tavolsagi vedekkel.

NEM modositja a 157-es agensallomanyt.
Csak cserejavaslatokat es ellenorzeseket ir ki.
"""

from pathlib import Path
from collections import Counter, defaultdict, deque
from statistics import median
import csv
import math
import re
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "data/raw_agents/157_agents_with_optimized_health_status.csv"
WORKPLACES = ROOT / "outputs/national_city_ksh_validation_29f/02_workplace_ksh_mapping_29f.csv"
POIS = ROOT / "outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv"
CAPACITY = ROOT / "outputs/local_workplace_capacity_audit_37/01_settlement_capacity_37.csv"

OUT = ROOT / "outputs/south_transdanubia_commuting_41b"

REGION = {"Baranya", "Somogy", "Tolna"}
TARGET_LOCAL_PCT = 50.0
MAX_NEW_DISTANCE_KM = 75.0
DISTANCE_TOLERANCE_KM = 0.001


def clean(x):
    return str(x or "").strip()


def ksh(x):
    s = clean(x)
    return str(int(s)) if s.isdigit() else ""


def county(x):
    s = clean(x).casefold()
    s = "".join(
        c for c in unicodedata.normalize("NFD", s)
        if unicodedata.category(c) != "Mn"
    )
    s = re.sub(r"\s+(varmegye|megye)$", "", s)
    names = {
        "baranya": "Baranya",
        "somogy": "Somogy",
        "tolna": "Tolna"
    }
    return names.get(s, "OUTSIDE")


def read_csv(path, required):
    if not path.is_file():
        raise FileNotFoundError(f"Hianyzo fajl: {path}")

    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = set(required) - set(reader.fieldnames or [])

        if missing:
            raise ValueError(
                f"{path.name}: hianyzo oszlopok: {sorted(missing)}"
            )

        yield from reader


def write_csv(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def demographic(row):
    try:
        age = int(float(row["exact_age"]))
    except (TypeError, ValueError):
        return None

    sex = clean(row["sex"]).lower()
    edu = clean(row["education_level_calibrated"])

    if age < 15 or age > 120 or not sex or not edu:
        return None

    # A korabbi 41-es es v33 5 eves,
    # 70+ felso korcsoportjat kovetjuk.
    age_group = min((age // 5) * 5, 70)
    return (sex, age_group, edu)


def distance(lat1, lon1, lat2, lon2):
    a = math.radians(lat1)
    b = math.radians(lat2)
    dlat = b - a
    dlon = math.radians(lon2 - lon1)

    h = (
        math.sin(dlat / 2) ** 2
        + math.cos(a) * math.cos(b)
        * math.sin(dlon / 2) ** 2
    )
    return 12742.0176 * math.asin(
        min(1.0, math.sqrt(max(0.0, h)))
    )


def main():
    OUT.mkdir(parents=True, exist_ok=True)

    print("41b - DEL-DUNANTULI INGAZASI TESZT")
    print("Csak olvasas; a 157-es valtozatlan.\n")

    totals = Counter()
    residents = Counter()
    source_od = Counter()
    home_county = {}
    raw = []
    raw_ids = set()

    required = [
        "agent_id", "employment_layer_status",
        "county_name", "settlement_ksh_code",
        "workplace_county", "workplace_id",
        "workplace_teaor_code", "sex",
        "exact_age", "education_level_calibrated"
    ]

    print("1/6 - 157-es orszagos agensallomany...")

    for row in read_csv(AGENTS, required):
        totals["agents"] += 1
        status = clean(row["employment_layer_status"]).upper()
        totals[status] += 1

        hc = county(row["county_name"])
        home = ksh(row["settlement_ksh_code"])

        if hc not in REGION:
            continue

        totals["region_residents"] += 1

        if home:
            old_county = home_county.setdefault(home, hc)
            if old_county != hc:
                raise ValueError(
                    f"Ellentmondo KSH-megye: {home}"
                )

        if status != "EMP_DOM":
            continue

        residents[hc] += 1
        totals["region_domestic"] += 1

        wc = county(row["workplace_county"])
        source_od[(hc, wc)] += 1

        if wc not in REGION:
            totals["outside_region_or_unknown"] += 1
            continue

        aid = clean(row["agent_id"])
        wid = clean(row["workplace_id"])
        sector = clean(row["workplace_teaor_code"]).upper()

        if (
            not aid or not home
            or not wid.startswith("WP_")
            or not sector
            or sector in {"NA", "NAN", "NONE"}
        ):
            totals["incomplete_records"] += 1
            continue

        if aid in raw_ids:
            raise ValueError(f"Duplikalt agent_id: {aid}")
        raw_ids.add(aid)

        raw.append({
            "aid": aid,
            "home": home,
            "hc": hc,
            "wc_source": wc,
            "wid": wid,
            "sector": sector,
            "demo": demographic(row)
        })

        if totals["agents"] % 1000000 == 0:
            print("  Feldolgozva:", f"{totals['agents']:,}")

    if (
        totals["agents"] != 9597574
        or totals["EMP_DOM"] != 4594974
        or totals["EMP_FOREIGN"] != 122581
        or totals["NOT_EMP"] != 4880019
    ):
        raise ValueError(
            "A 157-es orszagos foosszegek elternek!"
        )

    print("  Regios belfoldi dolgozok:",
          f"{totals['region_domestic']:,}")
    print("  Regios munkahelyu jeloltek:",
          f"{len(raw):,}")

    # -------------------------------------------------
    # Munkahelyek hivatalositott celtelepulese
    # -------------------------------------------------
    print("2/6 - 29f munkahely-kiosztas ellenorzese...")

    wanted = {r["wid"] for r in raw}
    workplace_map = {}

    for row in read_csv(
        WORKPLACES,
        ["workplace_id", "ksh_29f", "teaor"]
    ):
        wid = clean(row["workplace_id"])

        if wid not in wanted:
            continue

        if wid in workplace_map:
            raise ValueError(f"Duplikalt workplace_id: {wid}")

        workplace_map[wid] = (
            ksh(row["ksh_29f"]),
            clean(row["teaor"]).upper()
        )

    records = []
    issues = Counter()

    for r in raw:
        info = workplace_map.get(r["wid"])

        if info is None:
            issues["missing_workplace"] += 1
            continue

        dest, sector = info
        wc = home_county.get(dest)

        if wc not in REGION:
            issues["destination_not_in_region_map"] += 1
            continue

        if wc != r["wc_source"]:
            issues["work_county_mismatch"] += 1
            continue

        if sector != r["sector"]:
            issues["teaor_mismatch"] += 1
            continue

        records.append({
            **r,
            "dest": dest,
            "wc": wc,
            "new_dest": dest,
            "new_wid": r["wid"]
        })

    del raw

    print("  Ervenyes regios kapcsolatok:",
          f"{len(records):,}")
    print("  Ellenorzesi kizarasok:", dict(issues))

    # -------------------------------------------------
    # Telepulesi kozepkoordinatak POI-kbol
    # -------------------------------------------------
    print("3/6 - Telepulesi koordinataproxyk...")

    latitudes = defaultdict(list)
    longitudes = defaultdict(list)

    for row in read_csv(
        POIS,
        [
            "settlement_ksh_code",
            "latitude", "longitude"
        ]
    ):
        code = ksh(row["settlement_ksh_code"])
        if code not in home_county:
            continue

        try:
            lat = float(row["latitude"])
            lon = float(row["longitude"])
        except (ValueError, TypeError):
            continue

        if not (
            math.isfinite(lat) and math.isfinite(lon)
            and 45 <= lat <= 49 and 16 <= lon <= 23
        ):
            continue

        latitudes[code].append(lat)
        longitudes[code].append(lon)

    coordinates = {}

    for code in latitudes:
        coordinates[code] = (
            median(latitudes[code]),
            median(longitudes[code])
        )

    def route_km(home, dest):
        if home == dest:
            return 0.0

        a = coordinates.get(home)
        b = coordinates.get(dest)

        if a is None or b is None:
            return None

        return distance(a[0], a[1], b[0], b[1])

    print("  Becsuelt telepulesi kozeppontok:",
          len(coordinates))

    # -------------------------------------------------
    # Cserelogika
    # -------------------------------------------------
    print("4/6 - Ketto- es egyoldalu javito cserék...")

    used = set()
    swaps = []
    swap_stats = Counter()

    def group(r):
        return (r["sector"], r["demo"])

    def perform(i, j, method):
        if i == j or i in used or j in used:
            raise ValueError("Ismetelt vagy hibas csere.")

        a = records[i]
        b = records[j]

        if group(a) != group(b):
            raise ValueError("Demografiai/TEAOR elteres.")

        if a["home"] == a["dest"]:
            raise ValueError("Helyben dolgozo A nem cserelheto.")

        if b["home"] != a["dest"]:
            raise ValueError("B lakhelye nem egyezik A celjaval.")

        if b["home"] == b["dest"]:
            raise ValueError("B mar eleve helyben dolgozik.")

        # A megkapja B munkahelyet, B megkapja A-et.
        a["new_dest"] = b["dest"]
        a["new_wid"] = b["wid"]

        b["new_dest"] = a["dest"]
        b["new_wid"] = a["wid"]

        gain = (
            int(a["home"] == a["new_dest"])
            + int(b["home"] == b["new_dest"])
        )

        if gain < 1:
            raise ValueError("A csere nem javit.")

        used.add(i)
        used.add(j)

        swap_stats[method] += 1
        swap_stats["additional_local"] += gain

        if a["hc"] != b["hc"]:
            swap_stats["cross_county_pairs"] += 1

        swaps.append({
            "method": method,
            "agent_a": a["aid"],
            "agent_b": b["aid"],
            "home_ksh_a": a["home"],
            "home_ksh_b": b["home"],
            "old_work_ksh_a": a["dest"],
            "old_work_ksh_b": b["dest"],
            "new_work_ksh_a": a["new_dest"],
            "new_work_ksh_b": b["new_dest"],
            "old_wp_a": a["wid"],
            "old_wp_b": b["wid"],
            "new_wp_a": a["new_wid"],
            "new_wp_b": b["new_wid"],
            "teaor": a["sector"],
            "additional_local_workers": gain,
            "cross_county_pair": int(a["hc"] != b["hc"])
        })

    # 4a. Kolcsonos cserek: mindket dolgozo helybe.
    reciprocal = defaultdict(deque)

    for i, r in enumerate(records):
        if r["demo"] is None or r["home"] == r["dest"]:
            continue

        reciprocal[
            (group(r), r["home"], r["dest"])
        ].append(i)

    for i, a in enumerate(records):
        if i in used or a["demo"] is None:
            continue

        if a["home"] == a["dest"]:
            continue

        opposite = (
            group(a), a["dest"], a["home"]
        )

        queue = reciprocal.get(opposite)

        if not queue:
            continue

        while queue and queue[0] in used:
            queue.popleft()

        if queue:
            j = queue.popleft()
            perform(i, j, "RECIPROCAL")

    print("  Kolcsonos cserek:",
          f"{swap_stats['RECIPROCAL']:,}")

    # 4b. Egyoldalu javitas:
    # B helybe kerul, A tavolsaga nem no.
    pools = defaultdict(lambda: defaultdict(deque))

    for i, r in enumerate(records):
        if (
            i in used
            or r["demo"] is None
            or r["home"] == r["dest"]
        ):
            continue

        pools[
            (group(r), r["home"])
        ][r["dest"]].append(i)

    # Elorendezes: egy lakhely/cel/demografia
    # kombinacional nem kell ujra rendezni.
    choice_cache = {}

    for i, a in enumerate(records):
        if (
            i in used
            or a["demo"] is None
            or a["home"] == a["dest"]
        ):
            continue

        old_d = route_km(a["home"], a["dest"])

        if old_d is None:
            swap_stats["missing_distance_for_oneway"] += 1
            continue

        key = (group(a), a["dest"])
        possible = pools.get(key)

        if not possible:
            continue

        cache_key = (
            group(a), a["home"], a["dest"]
        )

        if cache_key not in choice_cache:
            options = []

            for new_dest in possible:
                new_d = route_km(a["home"], new_dest)

                if new_d is None:
                    continue

                # A uj munkaba jaras ne legyen hosszabb.
                if new_d > old_d + DISTANCE_TOLERANCE_KM:
                    continue

                if new_d > MAX_NEW_DISTANCE_KM:
                    continue

                new_wc = home_county[new_dest]

                # Ne hozzunk letre uj megyekozi
                # ingazast ott, ahol korabban nem volt.
                old_cross = a["hc"] != a["wc"]
                new_cross = a["hc"] != new_wc

                if new_cross and not old_cross:
                    continue

                options.append((new_d, new_dest))

            options.sort()

            choice_cache[cache_key] = [
                d for _, d in options
            ]

        for new_dest in choice_cache[cache_key]:
            q = possible.get(new_dest)

            if not q:
                continue

            while q and q[0] in used:
                q.popleft()

            if not q:
                continue

            j = q.popleft()

            if j != i:
                perform(i, j, "ONE_SIDED_SAFE")
                break

    print("  Egyoldalu biztonsagos cserek:",
          f"{swap_stats['ONE_SIDED_SAFE']:,}")

    # -------------------------------------------------
    # Validacio es megyei OD
    # -------------------------------------------------
    print("5/6 - Teljes ellenorzes es megyei aramlasok...")

    before_local = sum(
        r["home"] == r["dest"] for r in records
    )
    after_local = sum(
        r["home"] == r["new_dest"] for r in records
    )

    before_wp = Counter(r["wid"] for r in records)
    after_wp = Counter(r["new_wid"] for r in records)

    od_after = source_od.copy()
    local_by_county_before = Counter()
    local_by_county_after = Counter()
    distance_stats = Counter()

    for r in records:
        if r["home"] == r["dest"]:
            local_by_county_before[r["hc"]] += 1

        if r["home"] == r["new_dest"]:
            local_by_county_after[r["hc"]] += 1

        if r["new_dest"] != r["dest"]:
            new_wc = home_county[r["new_dest"]]

            od_after[(r["hc"], r["wc"])] -= 1
            od_after[(r["hc"], new_wc)] += 1

            old_d = route_km(r["home"], r["dest"])
            new_d = route_km(r["home"], r["new_dest"])

            if old_d is not None and new_d is not None:
                distance_stats["workers"] += 1
                distance_stats["before_km"] += old_d
                distance_stats["after_km"] += new_d

    def cross_county(od):
        return sum(
            n for (home_c, work_c), n in od.items()
            if home_c in REGION
            and work_c in REGION
            and home_c != work_c
        )

    checks = {
        "all_agents_accounted":
            totals["agents"] == 9597574,

        "regional_workers_accounted":
            sum(residents.values())
            == totals["region_domestic"],

        "no_lost_jobs":
            before_wp == after_wp,

        "local_worker_gain_matches":
            after_local - before_local
            == swap_stats["additional_local"],

        "regional_od_totals_preserved":
            sum(source_od.values())
            == sum(od_after.values())
            == totals["region_domestic"],

        "county_commuting_not_increased":
            cross_county(od_after)
            <= cross_county(source_od),

        "estimated_distance_not_increased":
            distance_stats["after_km"]
            <= distance_stats["before_km"] + 0.001,

        "no_negative_od_cells":
            all(v >= 0 for v in od_after.values()),

        "all_new_workplaces_in_region":
            all(
                home_county.get(r["new_dest"]) in REGION
                for r in records
            )
    }

    if not all(checks.values()):
        raise RuntimeError(
            f"Validacios hiba: {checks}"
        )

    # -------------------------------------------------
    # Megyei kapacitas: 37-es korabbi validacio
    # -------------------------------------------------
    upper = Counter()
    observed_37 = Counter()

    for row in read_csv(
        CAPACITY,
        [
            "ksh",
            "resident_domestic_workers",
            "maximum_with_exact_teaor",
            "observed_local_workers"
        ]
    ):
        hc = home_county.get(ksh(row["ksh"]))

        if hc not in REGION:
            continue

        upper[hc] += int(
            row["maximum_with_exact_teaor"]
        )
        observed_37[hc] += int(
            row["observed_local_workers"]
        )

    # -------------------------------------------------
    # Kimenetek
    # -------------------------------------------------
    print("6/6 - Kimenetek...")

    swap_fields = [
        "method", "agent_a", "agent_b",
        "home_ksh_a", "home_ksh_b",
        "old_work_ksh_a", "old_work_ksh_b",
        "new_work_ksh_a", "new_work_ksh_b",
        "old_wp_a", "old_wp_b",
        "new_wp_a", "new_wp_b",
        "teaor", "additional_local_workers",
        "cross_county_pair"
    ]

    write_csv(
        OUT / "01_swap_proposals_41b.csv",
        swap_fields, swaps
    )

    od_rows = []

    for home_c in sorted(REGION):
        for work_c in sorted(REGION) + ["OUTSIDE"]:
            od_rows.append({
                "home_county": home_c,
                "work_county": work_c,
                "before": source_od[(home_c, work_c)],
                "after": od_after[(home_c, work_c)],
                "difference": (
                    od_after[(home_c, work_c)]
                    - source_od[(home_c, work_c)]
                )
            })

    write_csv(
        OUT / "02_county_od_comparison_41b.csv",
        [
            "home_county", "work_county",
            "before", "after", "difference"
        ],
        od_rows
    )

    county_rows = []

    for hc in sorted(REGION):
        n = residents[hc]
        old = local_by_county_before[hc]
        new = local_by_county_after[hc]

        county_rows.append({
            "county": hc,
            "domestic_residents": n,
            "local_before": old,
            "local_after": new,
            "local_before_pct": round(
                100 * old / n, 3
            ) if n else 0,
            "local_after_pct": round(
                100 * new / n, 3
            ) if n else 0,
            "local_gain": new - old,
            "teaor_upper_37": upper[hc],
            "teaor_upper_pct": round(
                100 * upper[hc] / n, 3
            ) if n else 0,
            "previous_observed_37": observed_37[hc]
        })

    write_csv(
        OUT / "03_county_summary_41b.csv",
        list(county_rows[0]),
        county_rows
    )

    region_n = totals["region_domestic"]
    before_pct = 100 * before_local / region_n
    after_pct = 100 * after_local / region_n
    theoretical_upper = sum(upper.values())
    target_count = math.ceil(
        region_n * TARGET_LOCAL_PCT / 100
    )

    report = [
        "41b - DEL-DUNANTULI MUNKAHELYCSERE TESZT",
        "",
        "ORSZAGOS FOOSSZEGEK:",
        f"  Agensek: {totals['agents']:,}",
        f"  Belfoldi dolgozok: {totals['EMP_DOM']:,}",
        f"  Kulfoldi dolgozok: {totals['EMP_FOREIGN']:,}",
        f"  Nem foglalkoztatottak: {totals['NOT_EMP']:,}",
        "",
        "REGIO:",
        "  Baranya + Somogy + Tolna",
        f"  Lakosok: {totals['region_residents']:,}",
        f"  Belfoldi dolgozo lakosok: {region_n:,}",
        f"  Regios munkahelyu, ervenyes kapcsolatok: "
        f"{len(records):,}",
        f"  Regiobol kiingazok / ismeretlen cel: "
        f"{totals['outside_region_or_unknown']:,}",
        "",
        "HELYBEN DOLGOZAS:",
        f"  Eredetileg: {before_local:,} ({before_pct:.2f}%)",
        f"  Csere utan: {after_local:,} ({after_pct:.2f}%)",
        f"  Javulas: +{after_local-before_local:,} fo",
        f"  Javulas: +{after_pct-before_pct:.2f} szazalekpont",
        f"  50%-hoz szukseges helyiek: {target_count:,}",
        f"  50%-hoz hianyzo helyiek: "
        f"{max(0, target_count-after_local):,}",
        "",
        "CSEREK:",
        f"  Kolcsonos: {swap_stats['RECIPROCAL']:,}",
        f"  Egyoldalu biztonsagos: "
        f"{swap_stats['ONE_SIDED_SAFE']:,}",
        f"  Osszes cserepar: {len(swaps):,}",
        f"  Kulonbozo megyeben lako parok: "
        f"{swap_stats['cross_county_pairs']:,}",
        "",
        "MEGYEK KOZOTTI INGAZAS A REGIOBAN:",
        f"  Eredeti: {cross_county(source_od):,}",
        f"  Csere utan: {cross_county(od_after):,}",
        f"  Valtozas: "
        f"{cross_county(od_after)-cross_county(source_od):+,}",
        "",
        "TEAOR-ALAPU ELMÉLETI KAPACITAS (37):",
        f"  Felso korlat: {theoretical_upper:,}",
        f"  Regios felso korlat: "
        f"{100*theoretical_upper/region_n:.2f}%",
        "",
        "TAVOLSAGI ELLENORZES:",
        f"  Ertekelheto megvaltozott dolgozok: "
        f"{int(distance_stats['workers']):,}",
        f"  Korabbi osszes becsult km: "
        f"{distance_stats['before_km']:,.1f}",
        f"  Uj osszes becsult km: "
        f"{distance_stats['after_km']:,.1f}",
        "",
        "ELLENORZESEK:"
    ]

    for name, ok in checks.items():
        report.append(
            f"  {name}: {'OK' if ok else 'HIBA'}"
        )

    report.extend(["", "KIZART REKORDOK:"])

    for name, count in sorted(issues.items()):
        report.append(f"  {name}: {count:,}")

    report.extend([
        "",
        "KORLATOK:",
        "- Az 157-es NEM modositott.",
        "- A csereterv csak a regiohoz tartozo",
        "  lakosok regios munkahelyeit erinti.",
        "- A kulso regios dolgozok valtozatlanok.",
        "- Az azonos TEAOR es demografiai",
        "  csoport megmarad a cserelt munkahelyeken.",
        "- A tavolsag POI-alapu telepulesi proxy.",
        "- NEM kozuti utvonal vagy tenyleges tavolsag.",
        "- Egyoldalu cserehez 75 km uj limit tartozik.",
        "- A modszertan mohacsnal tesztelt",
        "  rutinkiosztast nem valtoztatja.",
        "- Az 50% vizsgalati cel, NEM kotelezo kvota.",
        "- A 37-es felso korlat nem garantaltan",
        "  elerheto a szigoru demografiai feltetelekkel.",
        "- Ez mohacsi/rutinos feladatoktol kulonallo",
        "  munkahelyi kalibracios teszt.",
        "- A korabbi allomanyok nem modosulnak."
    ])

    report_text = "\n".join(report) + "\n"

    (
        OUT / "04_report_hu_41b.txt"
    ).write_text(
        report_text, encoding="utf-8"
    )

    print("\n" + report_text)
    print("Kimeneti mappa:", OUT)


if __name__ == "__main__":
    main()
