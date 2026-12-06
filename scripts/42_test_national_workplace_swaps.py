
# -*- coding: utf-8 -*-
"""
42 - Orszagos munkahelycsere-teszt.

Szigoru egyezes: TEAOR, nem, korcsoport, vegzettseg.
Tobblepcsos, tavolsagvedett ketagens-cserek.

A 157-es agensallomanyt NEM modositja.
Python 3.10+, csak standard library.
"""

from pathlib import Path
from collections import Counter, defaultdict, deque
from statistics import median
import csv
import gzip
import math
import shutil
import sqlite3
import unicodedata
import re


ROOT = Path(__file__).resolve().parents[1]

AGENTS = (
    ROOT / "data/raw_agents"
    / "157_agents_with_optimized_health_status.csv"
)

WORKPLACES = (
    ROOT / "outputs/national_city_ksh_validation_29f"
    / "02_workplace_ksh_mapping_29f.csv"
)

POIS = (
    ROOT / "outputs/national_registry_first_sites_28"
    / "01_national_poi_registry_primary.csv"
)

CAPACITY = (
    ROOT / "outputs/local_workplace_capacity_audit_37"
    / "01_settlement_capacity_37.csv"
)

OUT = ROOT / "outputs/national_commuting_swap_test_42"

MAX_ROUNDS = 4
MAX_ONEWAY_DISTANCE_KM = 75.0
TOL_KM = 0.001

MIN_FREE_GB = 1.8
DELETE_TEMP_DATABASE_ON_SUCCESS = True

EXPECTED = {
    "agents": 9_597_574,
    "EMP_DOM": 4_594_974,
    "EMP_FOREIGN": 122_581,
    "NOT_EMP": 4_880_019
}

HISTORY = """
PANSIM - 2026-12-04 - MUNKAHELYEK ES POI-K

37:
Orszagos helyi KSH-arany: 478222 / 4594974 = 10.41%.
TEAOR-alapu KSH-felso korlat: 47.29%.

40:
Mohacs: 17239 agens, 92261 alkalmi POI-keres,
0 lefedetlen keres.

40b:
8 / 20 / osszes POI-modszer tesztelve.
A 20-as gyakorlati kompromisszum.

41:
Baranya 30000 fos minta, szigoru csere:
8747 -> 10312 helyi dolgozo.
1500 csere, +1565 dolgozo.

41b:
Del-Dunantul, 379010 belfoldi dolgozo.
Helyi KSH: 64356 -> 99961.
16.98% -> 26.37%.
30290 cserepar, +35605 dolgozo.
Regios megyekozi ingazas: 11100 -> 7840.
TEAOR-felso korlat: 48.05%.

42:
Orszagos szigoru csereproba.
A 157-es valtozatlan.

FONTOS:
Budapest keruletei kulon KSH-kodok.
A nepszamlalasi telepulesi mutatohoz
Budapestet egyben is szamoljuk.
"""


def clean(v):
    return str(v or "").strip()


def ksh(v):
    s = clean(v)
    return int(s) if s.isdigit() else None


def norm_county(v):
    s = clean(v)

    s = "".join(
        c for c in unicodedata.normalize("NFD", s)
        if unicodedata.category(c) != "Mn"
    ).upper()

    s = re.sub(
        r"\s+(VARMEGYE|MEGYE)$",
        "",
        s
    )

    return s


def num(v):
    try:
        x = float(str(v).replace(",", "."))
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def csv_rows(path, columns):
    if not path.is_file():
        raise FileNotFoundError(
            f"Hianyzo bemenet: {path}"
        )

    with path.open(
        encoding="utf-8-sig",
        newline=""
    ) as f:

        reader = csv.DictReader(f)

        missing = (
            set(columns)
            - set(reader.fieldnames or [])
        )

        if missing:
            raise ValueError(
                f"{path.name}: hianyzo oszlopok: "
                f"{sorted(missing)}"
            )

        yield from reader


def write_csv(path, columns, rows):
    with path.open(
        "w",
        encoding="utf-8-sig",
        newline=""
    ) as f:

        writer = csv.DictWriter(
            f,
            fieldnames=columns
        )

        writer.writeheader()
        writer.writerows(rows)


def demographic(row):
    age = num(row["exact_age"])
    sex = clean(row["sex"]).upper()
    edu = clean(
        row["education_level_calibrated"]
    ).upper()

    if (
        age is None
        or not 15 <= age <= 120
        or not sex
        or not edu
    ):
        return None

    # A 41b-vel azonos korcsoportositas.
    age_group = min(
        (int(age) // 5) * 5,
        70
    )

    return (sex, age_group, edu)


def distance(lat1, lon1, lat2, lon2):
    a = math.radians(lat1)
    b = math.radians(lat2)

    h = (
        math.sin((b - a) / 2) ** 2
        + math.cos(a) * math.cos(b)
        * math.sin(
            math.radians(lon2 - lon1) / 2
        ) ** 2
    )

    return 12742.0176 * math.asin(
        min(1.0, math.sqrt(max(0.0, h)))
    )


def main():

    OUT.mkdir(parents=True, exist_ok=True)

    # Korabbi eredmenyek mentese.
    (
        OUT / "00_history_and_method_42.txt"
    ).write_text(
        HISTORY,
        encoding="utf-8"
    )

    for p in (AGENTS, WORKPLACES, POIS, CAPACITY):
        if not p.is_file():
            raise FileNotFoundError(
                f"Hianyzo bemenet: {p}"
            )

    free_gb = (
        shutil.disk_usage(ROOT).free
        / (1024 ** 3)
    )

    print("42 - ORSZAGOS CSERETESZT")
    print(f"Szabad hely: {free_gb:.2f} GiB")

    if free_gb < MIN_FREE_GB:
        raise RuntimeError(
            "Keves szabad hely az ideiglenes "
            "SQLite-adatbazishoz."
        )

    db_path = (
        OUT / "_temporary_workers_42.sqlite"
    )

    if db_path.exists():
        raise FileExistsError(
            "Mar letezik ideiglenes adatbazis: "
            f"{db_path}. Ellenorizd az elozo futast."
        )

    # ---------------------------------------------
    # 1. Munkahelyek beolvasasa
    # ---------------------------------------------

    print("\n1/6 - 29f munkahelyek...")

    wp = {}
    wp_stats = Counter()

    for r in csv_rows(
        WORKPLACES,
        ["workplace_id", "ksh_29f", "teaor"]
    ):

        wid = clean(r["workplace_id"])
        dest = ksh(r["ksh_29f"])
        sector = clean(r["teaor"]).upper()

        if not wid or wid in wp:
            raise ValueError(
                f"Ures vagy duplikalt munkahely: {wid}"
            )

        wp[wid] = (dest, sector)
        wp_stats["all_workplaces"] += 1

    print(
        "Munkahelyek:",
        f"{wp_stats['all_workplaces']:,}"
    )

    # ---------------------------------------------
    # 2. 157-es dolgozok ideiglenes adatbazisa
    # ---------------------------------------------

    print("\n2/6 - 157-es agensallomany...")

    conn = sqlite3.connect(db_path)

    # Kizarolag ideiglenes adatbazison.
    conn.execute("PRAGMA journal_mode=OFF")
    conn.execute("PRAGMA synchronous=OFF")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-64000")

    conn.execute(
        "CREATE TABLE workers ("
        "agent TEXT PRIMARY KEY, "
        "home INTEGER NOT NULL, "
        "dest INTEGER NOT NULL, "
        "hc TEXT NOT NULL, "
        "wc TEXT NOT NULL, "
        "wid TEXT NOT NULL, "
        "gid INTEGER NOT NULL)"
    )

    total = Counter()
    resident_domestic = Counter()
    staged_by_county = Counter()

    source_od = Counter()
    home_county = {}
    exclusions = Counter()

    groups = {}
    buffer = []

    columns = [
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

    for r in csv_rows(AGENTS, columns):

        total["agents"] += 1

        status = clean(
            r["employment_layer_status"]
        ).upper()

        total[status] += 1

        if total["agents"] % 1_000_000 == 0:
            print(
                "  Feldolgozva:",
                f"{total['agents']:,} agens"
            )

        home = ksh(
            r["settlement_ksh_code"]
        )
        hc = norm_county(r["county_name"])

        if home is not None and hc:

            old_hc = home_county.setdefault(
                home, hc
            )

            if old_hc != hc:
                raise ValueError(
                    "Azonos lakhely KSH tobb megyeben: "
                    f"{home}: {old_hc}, {hc}"
                )

        if status != "EMP_DOM":
            continue

        wc = norm_county(
            r["workplace_county"]
        )

        resident_domestic[hc] += 1
        source_od[(hc, wc)] += 1

        wid = clean(r["workplace_id"])

        sector = clean(
            r["workplace_teaor_code"]
        ).upper()

        demo = demographic(r)

        if (
            home is None
            or not hc
            or not wc
        ):
            exclusions[
                "missing_home_or_county"
            ] += 1
            continue

        if (
            not wid.startswith("WP_")
            or wid not in wp
        ):
            exclusions[
                "missing_or_nonWP_workplace"
            ] += 1
            continue

        dest, wp_sector = wp[wid]

        if (
            dest is None
            or not sector
            or sector != wp_sector
        ):
            exclusions[
                "missing_dest_or_sector_mismatch"
            ] += 1
            continue

        if demo is None:
            exclusions[
                "missing_demographic_key"
            ] += 1
            continue

        key = (sector,) + demo

        if key not in groups:
            groups[key] = len(groups) + 1

        gid = groups[key]

        buffer.append((
            clean(r["agent_id"]),
            home,
            dest,
            hc,
            wc,
            wid,
            gid
        ))

        staged_by_county[hc] += 1

        if len(buffer) >= 30000:

            conn.executemany(
                "INSERT INTO workers "
                "VALUES (?,?,?,?,?,?,?)",
                buffer
            )

            conn.commit()
            buffer.clear()

    if buffer:
        conn.executemany(
            "INSERT INTO workers "
            "VALUES (?,?,?,?,?,?,?)",
            buffer
        )
        conn.commit()

    # Orszagos alapertekek.
    for name, expected in EXPECTED.items():

        if total[name] != expected:
            raise ValueError(
                f"Orszagos foosszeg elter: "
                f"{name}: {total[name]} != {expected}"
            )

    # 29f KSH es 157 megye egyezes.
    # Az eltero rekordokat nem mozgatjuk.
    bad_rows = []

    for (
        agent, home, dest,
        hc, wc, wid, gid
    ) in conn.execute(
        "SELECT * FROM workers"
    ):

        if home_county.get(dest) != wc:

            exclusions[
                "workplace_county_disagreement"
            ] += 1

            staged_by_county[hc] -= 1
            bad_rows.append((agent,))

    for offset in range(
        0,
        len(bad_rows),
        30000
    ):

        conn.executemany(
            "DELETE FROM workers WHERE agent=?",
            bad_rows[offset:offset + 30000]
        )
        conn.commit()

    print(
        "Kizart KSH/megye elteres:",
        exclusions[
            "workplace_county_disagreement"
        ]
    )

    del bad_rows
    del wp

    conn.execute(
        "CREATE INDEX workers_gid "
        "ON workers(gid)"
    )
    conn.commit()

    # ---------------------------------------------
    # 3. Telepulesi POI-kozeppontok
    # ---------------------------------------------

    print("\n3/6 - Telepulesi koordinataproxyk...")

    lats = defaultdict(list)
    lons = defaultdict(list)

    for r in csv_rows(
        POIS,
        [
            "settlement_ksh_code",
            "latitude",
            "longitude"
        ]
    ):

        code = ksh(
            r["settlement_ksh_code"]
        )

        if code not in home_county:
            continue

        lat = num(r["latitude"])
        lon = num(r["longitude"])

        if (
            lat is None
            or lon is None
            or not (
                45 <= lat <= 49
                and 16 <= lon <= 23
            )
        ):
            continue

        lats[code].append(lat)
        lons[code].append(lon)

    coords = {
        c: (
            median(lats[c]),
            median(lons[c])
        )
        for c in lats
    }

    del lats, lons

    print(
        "Koordinataproxyval rendelkezo KSH-k:",
        len(coords)
    )

    dist_cache = {}

    def dist(a, b):

        if a == b:
            return 0.0

        key = (
            min(a, b),
            max(a, b)
        )

        if key not in dist_cache:

            if len(dist_cache) >= 250_000:
                dist_cache.clear()

            pa = coords.get(a)
            pb = coords.get(b)

            if pa and pb:
                result = distance(
                    pa[0], pa[1],
                    pb[0], pb[1]
                )
            else:
                result = None

            dist_cache[key] = result

        return dist_cache[key]

    def municipal_bucket(c):

        if home_county.get(c) == "BUDAPEST":
            return "BUDAPEST"

        return str(c)

    # ---------------------------------------------
    # 4. Orszagos optimalizacio
    # ---------------------------------------------

    print(
        "\n4/6 - Orszagos cseretervek, max.",
        MAX_ROUNDS,
        "kor..."
    )

    patch_path = (
        OUT / "01_agent_workplace_patch_42.csv.gz"
    )

    patch_cols = [
        "agent_id",
        "old_workplace_id",
        "new_workplace_id",
        "home_ksh",
        "old_work_ksh",
        "new_work_ksh",
        "old_work_county",
        "new_work_county",
        "teaor",
        "sex",
        "age_group_start",
        "education"
    ]

    baseline_ksh = Counter()
    after_ksh = Counter()

    baseline_municipal = Counter()
    after_municipal = Counter()

    strict_upper_ksh = Counter()
    strict_upper_municipal = Counter()

    after_od = source_od.copy()

    method_count = Counter()
    rounds = Counter()
    distance_stats = Counter()

    processed = 0
    eligible = 0
    patch_count = 0

    with gzip.open(
        patch_path,
        "wt",
        encoding="utf-8-sig",
        newline=""
    ) as f:

        writer = csv.DictWriter(
            f,
            fieldnames=patch_cols
        )
        writer.writeheader()

        # Az agensek szigoru demografiai
        # es TEAOR-csoportonkent dolgozodnak fel.
        for key, gid in sorted(groups.items()):

            sector, sex, age_group, edu = key

            records = [
                {
                    "agent": aid,
                    "home": home,
                    "hc": hc,
                    "orig_dest": dest,
                    "dest": dest,
                    "orig_wid": wid,
                    "wid": wid
                }
                for (
                    aid, home, dest,
                    hc, wc, wid, group_id
                )
                in conn.execute(
                    "SELECT * FROM workers "
                    "WHERE gid=?",
                    (gid,)
                )
            ]

            if not records:
                continue

            eligible += len(records)

            # ---------------------------------
            # Szigoru elmeleti felso korlat
            # ---------------------------------

            homes = Counter(
                r["home"] for r in records
            )

            jobs = Counter(
                r["dest"] for r in records
            )

            for c, n in homes.items():
                strict_upper_ksh[
                    home_county[c]
                ] += min(n, jobs[c])

            municipal_homes = Counter(
                municipal_bucket(r["home"])
                for r in records
            )

            municipal_jobs = Counter(
                municipal_bucket(r["dest"])
                for r in records
            )

            for c, n in municipal_homes.items():

                if c == "BUDAPEST":
                    hc = "BUDAPEST"
                else:
                    hc = home_county[int(c)]

                strict_upper_municipal[hc] += min(
                    n,
                    municipal_jobs[c]
                )

            # Eredeti helyben dolgozas.
            for r in records:

                if r["home"] == r["dest"]:
                    baseline_ksh[r["hc"]] += 1

                if (
                    municipal_bucket(r["home"])
                    == municipal_bucket(r["dest"])
                ):
                    baseline_municipal[
                        r["hc"]
                    ] += 1

            # Egy csere helyben, memoriaban.
            def swap(i, j):

                a = records[i]
                b = records[j]

                a["dest"], b["dest"] = (
                    b["dest"], a["dest"]
                )

                a["wid"], b["wid"] = (
                    b["wid"], a["wid"]
                )

            # ---------------------------------
            # Max. negy javito kor
            # ---------------------------------

            for round_number in range(
                1,
                MAX_ROUNDS + 1
            ):

                improved = 0
                taken = set()

                # 4a. Kolcsonos cserek.
                # A es B is helybe kerul.

                reverse = defaultdict(deque)

                for i, r in enumerate(records):

                    if r["home"] != r["dest"]:
                        reverse[(
                            r["home"],
                            r["dest"]
                        )].append(i)

                for i, a in enumerate(records):

                    if (
                        i in taken
                        or a["home"] == a["dest"]
                    ):
                        continue

                    q = reverse.get((
                        a["dest"],
                        a["home"]
                    ))

                    if not q:
                        continue

                    while q and (
                        q[0] in taken
                        or q[0] == i
                    ):
                        q.popleft()

                    if not q:
                        continue

                    j = q.popleft()

                    swap(i, j)
                    taken.update((i, j))

                    method_count[
                        "reciprocal_pairs"
                    ] += 1

                    improved += 2

                # ---------------------------------
                # 4b. Egyoldalu javitas.
                # B helybe kerul, A tavolsaga
                # nem lehet nagyobb a korabbinal.
                # ---------------------------------

                pools = defaultdict(
                    lambda: defaultdict(deque)
                )

                for i, r in enumerate(records):

                    if (
                        i not in taken
                        and r["home"] != r["dest"]
                    ):
                        pools[
                            r["home"]
                        ][r["dest"]].append(i)

                options_cache = {}

                for i, a in enumerate(records):

                    if (
                        i in taken
                        or a["home"] == a["dest"]
                    ):
                        continue

                    old_d = dist(
                        a["home"],
                        a["dest"]
                    )

                    if old_d is None:
                        continue

                    candidates = pools.get(
                        a["dest"]
                    )

                    if not candidates:
                        continue

                    ck = (
                        a["home"],
                        a["dest"]
                    )

                    if ck not in options_cache:

                        opts = []

                        for new_dest in candidates:

                            new_d = dist(
                                a["home"],
                                new_dest
                            )

                            if new_d is None:
                                continue

                            if (
                                new_d
                                > old_d + TOL_KM
                            ):
                                continue

                            if (
                                new_d
                                > MAX_ONEWAY_DISTANCE_KM
                            ):
                                continue

                            old_cross = (
                                a["hc"]
                                != home_county[
                                    a["dest"]
                                ]
                            )

                            new_cross = (
                                a["hc"]
                                != home_county[
                                    new_dest
                                ]
                            )

                            # Ne hozzunk letre uj
                            # megyekozi ingazast
                            # megyen beluli helyett.
                            if (
                                new_cross
                                and not old_cross
                            ):
                                continue

                            opts.append((
                                new_d,
                                new_dest
                            ))

                        opts.sort()

                        options_cache[ck] = [
                            d for _, d in opts
                        ]

                    # A leheto legkozelebbi
                    # megengedett B-munkahely.
                    for new_dest in options_cache[ck]:

                        q = candidates[new_dest]

                        while q and (
                            q[0] in taken
                            or q[0] == i
                        ):
                            q.popleft()

                        if not q:
                            continue

                        j = q.popleft()
                        b = records[j]

                        if b["home"] != a["dest"]:
                            raise RuntimeError(
                                "Hibas cserepartner."
                            )

                        swap(i, j)
                        taken.update((i, j))

                        method_count[
                            "one_sided_pairs"
                        ] += 1

                        improved += 1
                        break

                rounds[round_number] += improved

                if improved == 0:
                    break

            # ---------------------------------
            # Munkahelyek megorzese csoporton belul
            # ---------------------------------

            original_wp = Counter(
                r["orig_wid"]
                for r in records
            )

            new_wp = Counter(
                r["wid"]
                for r in records
            )

            if original_wp != new_wp:
                raise RuntimeError(
                    "Munkahely-foglaltsag elteres: "
                    f"{key}"
                )

            # ---------------------------------
            # Vegso eredmenyek es patch
            # ---------------------------------

            for r in records:

                new_wc = home_county[
                    r["dest"]
                ]

                if r["home"] == r["dest"]:
                    after_ksh[r["hc"]] += 1

                if (
                    municipal_bucket(r["home"])
                    == municipal_bucket(r["dest"])
                ):
                    after_municipal[
                        r["hc"]
                    ] += 1

                if (
                    r["orig_wid"]
                    == r["wid"]
                ):
                    continue

                old_wc = home_county[
                    r["orig_dest"]
                ]

                after_od[
                    (r["hc"], old_wc)
                ] -= 1

                after_od[
                    (r["hc"], new_wc)
                ] += 1

                before_d = dist(
                    r["home"],
                    r["orig_dest"]
                )

                after_d = dist(
                    r["home"],
                    r["dest"]
                )

                if (
                    before_d is not None
                    and after_d is not None
                ):

                    distance_stats["n"] += 1

                    distance_stats[
                        "before_km"
                    ] += before_d

                    distance_stats[
                        "after_km"
                    ] += after_d

                    if (
                        after_d
                        > before_d + TOL_KM
                    ):
                        raise RuntimeError(
                            "Tavolsag novelodott: "
                            f"{r['agent']}"
                        )

                else:
                    distance_stats[
                        "without_proxy"
                    ] += 1

                writer.writerow({
                    "agent_id": r["agent"],
                    "old_workplace_id":
                        r["orig_wid"],
                    "new_workplace_id":
                        r["wid"],
                    "home_ksh": r["home"],
                    "old_work_ksh":
                        r["orig_dest"],
                    "new_work_ksh":
                        r["dest"],
                    "old_work_county":
                        old_wc,
                    "new_work_county":
                        new_wc,
                    "teaor": sector,
                    "sex": sex,
                    "age_group_start":
                        age_group,
                    "education": edu
                })

                patch_count += 1

            processed += 1

            if processed % 500 == 0:
                print(
                    f"  {processed:,}"
                    f"/{len(groups):,} csoport; "
                    f"dolgozok: {eligible:,}; "
                    f"patch sorok: {patch_count:,}"
                )

    conn.close()

    # ---------------------------------------------
    # 5. Orszagos konzisztencia
    # ---------------------------------------------

    print(
        "\n5/6 - Orszagos es megyei ellenorzesek..."
    )

    def sumc(c):
        return sum(c.values())

    def cross_county(od):
        return sum(
            n
            for (h, w), n in od.items()
            if h and w and h != w
        )

    checks = {

        "all_eligible_accounted":
            eligible + sum(exclusions.values())
            == total["EMP_DOM"],

        "ksh_local_not_decreased":
            sumc(after_ksh)
            >= sumc(baseline_ksh),

        "municipal_local_not_decreased":
            sumc(after_municipal)
            >= sumc(baseline_municipal),

        "strict_ksh_bound":
            sumc(after_ksh)
            <= sumc(strict_upper_ksh),

        "strict_municipal_bound":
            sumc(after_municipal)
            <= sumc(strict_upper_municipal),

        "od_total_preserved":
            sumc(source_od)
            == sumc(after_od),

        "od_all_nonnegative":
            all(
                v >= 0
                for v in after_od.values()
            ),

        "county_commuting_not_increased":
            cross_county(after_od)
            <= cross_county(source_od),

        "distance_not_increased":
            distance_stats["after_km"]
            <= (
                distance_stats["before_km"]
                + TOL_KM
            )
    }

    if not all(checks.values()):
        raise RuntimeError(
            "Orszagos ellenorzes sikertelen: "
            f"{checks}"
        )

    # A 37-es korabbi, csak TEAOR-alapu
    # elmeleti kapacitasplafon.
    cap37 = Counter()

    for r in csv_rows(
        CAPACITY,
        [
            "ksh",
            "maximum_with_exact_teaor"
        ]
    ):

        city = ksh(r["ksh"])
        hc = home_county.get(city)

        if hc:
            cap37[hc] += int(
                r["maximum_with_exact_teaor"]
            )

    # ---------------------------------------------
    # Megyei osszesites
    # ---------------------------------------------

    county_columns = [
        "county",
        "domestic_residents",
        "eligible_workers",
        "local_ksh_before",
        "local_ksh_after",
        "local_ksh_before_pct",
        "local_ksh_after_pct",
        "local_municipal_before",
        "local_municipal_after",
        "local_municipal_before_pct",
        "local_municipal_after_pct",
        "strict_ksh_upper",
        "strict_municipal_upper",
        "teaor_upper_37"
    ]

    county_rows = []

    for hc in sorted(resident_domestic):

        denom = resident_domestic[hc]

        row = {
            "county": hc,
            "domestic_residents": denom,
            "eligible_workers":
                staged_by_county[hc],
            "local_ksh_before":
                baseline_ksh[hc],
            "local_ksh_after":
                after_ksh[hc],
            "local_municipal_before":
                baseline_municipal[hc],
            "local_municipal_after":
                after_municipal[hc],
            "strict_ksh_upper":
                strict_upper_ksh[hc],
            "strict_municipal_upper":
                strict_upper_municipal[hc],
            "teaor_upper_37":
                cap37[hc]
        }

        for kind in ("ksh", "municipal"):
            for moment in ("before", "after"):

                x = row[
                    f"local_{kind}_{moment}"
                ]

                row[
                    f"local_{kind}_{moment}_pct"
                ] = (
                    round(100 * x / denom, 3)
                    if denom else 0
                )

        county_rows.append(row)

    write_csv(
        OUT / "02_county_summary_42.csv",
        county_columns,
        county_rows
    )

    # ---------------------------------------------
    # Megye-megye OD-matrix
    # ---------------------------------------------

    od_rows = []

    for h, w in sorted(
        set(source_od) | set(after_od)
    ):

        od_rows.append({
            "home_county": h,
            "work_county": w,
            "before": source_od[(h, w)],
            "after": after_od[(h, w)],
            "difference":
                after_od[(h, w)]
                - source_od[(h, w)]
        })

    write_csv(
        OUT / "03_county_od_42.csv",
        [
            "home_county",
            "work_county",
            "before",
            "after",
            "difference"
        ],
        od_rows
    )

    # ---------------------------------------------
    # 6. Reszletes orszagos jelentes
    # ---------------------------------------------

    print("\n6/6 - Riportok...")

    dom = total["EMP_DOM"]

    lines = [
        "42 - ORSZAGOS MUNKAHELYCSERE-PROBA",
        "A 157-ES ALLLLOMANY VALTOZATLAN",
        "",
        "ORSZAGOS FOOSSZEGEK:",
        f"  Agensek: {total['agents']:,}",
        f"  Belfoldi dolgozok: {dom:,}",
        f"  Kulfoldi dolgozok: "
        f"{total['EMP_FOREIGN']:,}",
        f"  Nem foglalkoztatottak: "
        f"{total['NOT_EMP']:,}",
        f"  Lakhelyi KSH-k: {len(home_county):,}",
        f"  Szigoruan validalt dolgozok: "
        f"{eligible:,}",
        f"  Kizart dolgozok: "
        f"{sum(exclusions.values()):,}",
        "",
        "HELYBEN DOLGOZAS - AZONOS KSH:",
        f"  Elotte: {sumc(baseline_ksh):,} "
        f"({100*sumc(baseline_ksh)/dom:.2f}%)",
        f"  Utana: {sumc(after_ksh):,} "
        f"({100*sumc(after_ksh)/dom:.2f}%)",
        f"  Szigoru demografiai + TEAOR plafond: "
        f"{sumc(strict_upper_ksh):,} "
        f"({100*sumc(strict_upper_ksh)/dom:.2f}%)",
        f"  37-es csak TEAOR plafond: "
        f"{sumc(cap37):,} "
        f"({100*sumc(cap37)/dom:.2f}%)",
        "",
        "HELYBEN DOLGOZAS - BUDAPEST OSSZEVONVA:",
        f"  Elotte: {sumc(baseline_municipal):,} "
        f"({100*sumc(baseline_municipal)/dom:.2f}%)",
        f"  Utana: {sumc(after_municipal):,} "
        f"({100*sumc(after_municipal)/dom:.2f}%)",
        f"  Szigoru felso korlat: "
        f"{sumc(strict_upper_municipal):,} "
        f"({100*sumc(strict_upper_municipal)/dom:.2f}%)",
        "",
        "CSEREK:",
        f"  Kolcsonos parok: "
        f"{method_count['reciprocal_pairs']:,}",
        f"  Egyoldalu parok: "
        f"{method_count['one_sided_pairs']:,}",
        f"  Vegso patch sorok: {patch_count:,}",
        "  Javulas koronként: "
        + ", ".join(
            f"{r}: {rounds[r]:,}"
            for r in sorted(rounds)
        ),
        "",
        "MEGYEK KOZOTTI INGAZAS:",
        f"  Elotte: {cross_county(source_od):,}",
        f"  Utana: {cross_county(after_od):,}",
        "",
        "TAVOLSAGOK (POI-PROXY):",
        f"  Ertekelheto dolgozok: "
        f"{distance_stats['n']:,}",
        f"  Koordinataproxy hianyaval: "
        f"{distance_stats['without_proxy']:,}",
        f"  Osszes km elotte: "
        f"{distance_stats['before_km']:,.1f}",
        f"  Osszes km utana: "
        f"{distance_stats['after_km']:,.1f}",
        "",
        "KIZART REKORDOK:"
    ]

    for name, count in sorted(
        exclusions.items()
    ):
        lines.append(
            f"  {name}: {count:,}"
        )

    lines += [
        "",
        "ELLENORZESEK:"
    ]

    for name, ok in checks.items():
        lines.append(
            f"  {name}: "
            f"{'OK' if ok else 'HIBA'}"
        )

    lines += [
        "",
        "KORLATOK:",
        "- Az eredeti 157-es nem modosult.",
        "- Ez csak munkahelycsere-javaslat.",
        "- A foglaltsag es a szigoru csoportok",
        "  osszetetele megmarad.",
        "- Maximalisan negy javito kor.",
        "- Ketagens-cserek: nem globalis optimum.",
        "- A tavolsag telepulesi POI-kozeppontok",
        "  kozotti legvonalbeli becsles.",
        "- Egyoldalu csere: legfeljebb 75 km",
        "  es nem hosszabb az eredetinel.",
        "- Budapest keruletei kulon KSH-kodok.",
        "- A nepszamlalasi telepulesi arannyal",
        "  Budapestet egyben szamolva kell",
        "  osszehasonlitani.",
        "- A szigoru plafon is elmeleti.",
        "- A patch alkalmazasakor minden tovabbi",
        "  munkahelyi mezot konzisztensen",
        "  frissiteni kell.",
        "- A rutinok es POI-k orszagos",
        "  kiterjesztese kulon feladat."
    ]

    report = "\n".join(lines) + "\n"

    (
        OUT / "04_report_hu_42.txt"
    ).write_text(
        report,
        encoding="utf-8"
    )

    print("\n" + report)
    print("Kimeneti mappa:", OUT)

    # Helyfelszabaditas.
    if DELETE_TEMP_DATABASE_ON_SUCCESS:
        db_path.unlink()

        print(
            "Ideiglenes SQLite-adatbazis torolve."
        )


if __name__ == "__main__":
    main()
