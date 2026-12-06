
# -*- coding: utf-8 -*-
"""
43 – A 42-es munkahelycsere-javaslat biztonsagos alkalmazasa.
Az eredeti 157-es CSV-t nem modositja.
Python 3.10+, csak standard library.
"""

from pathlib import Path
from collections import Counter, defaultdict
import csv
import gzip
import math
import os
import shutil
import sqlite3
import unicodedata
import re


ROOT = Path(__file__).resolve().parents[1]

AGENTS = (
    ROOT / "data/raw_agents"
    / "157_agents_with_optimized_health_status.csv"
)
PATCH = (
    ROOT / "outputs/national_commuting_swap_test_42"
    / "01_agent_workplace_patch_42.csv.gz"
)
WORKPLACES = (
    ROOT / "outputs/national_city_ksh_validation_29f"
    / "02_workplace_ksh_mapping_29f.csv"
)
COUNTY_42 = (
    ROOT / "outputs/national_commuting_swap_test_42"
    / "02_county_summary_42.csv"
)

OUT = ROOT / "outputs/national_agents_commuting_43"

OUTPUT_AGENTS = (
    OUT / "01_agents_commuting_calibrated_43.csv.gz"
)
OUTPUT_REPORT = OUT / "02_report_hu_43.txt"
OUTPUT_COUNTIES = OUT / "03_county_validation_43.csv"

DB = OUT / "_temporary_43.sqlite"
PARTIAL = OUT / "_partial_agents_43.csv.gz"

EXPECTED = {
    "agents": 9_597_574,
    "EMP_DOM": 4_594_974,
    "EMP_FOREIGN": 122_581,
    "NOT_EMP": 4_880_019,
    "patch": 875_998,
    "old_ksh_local": 478_222,
    "new_ksh_local": 1_028_526,
    "old_municipal_local": 1_251_244,
    "new_municipal_local": 1_707_481,
}

MIN_FREE_GIB = 1.5
BATCH = 10000

REQUIRED_AGENT = {
    "agent_id",
    "employment_layer_status",
    "county_name",
    "settlement_ksh_code",
    "workplace_id",
    "workplace_county",
    "workplace_settlement",
    "workplace_settlement_type",
    "workplace_size",
    "workplace_teaor_code",
    "workplace_country",
    "final_work_county",
    "sex",
    "exact_age",
    "education_level_calibrated",
}

REQUIRED_PATCH = {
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
    "education",
}


def clean(value):
    return str(value or "").strip()


def ksh(value):
    s = clean(value)
    return int(s) if s.isdigit() else None


def county(value):
    s = clean(value).upper()
    s = "".join(
        c for c in unicodedata.normalize("NFD", s)
        if unicodedata.category(c) != "Mn"
    )
    return re.sub(
        r"\s+(VARMEGYE|MEGYE)$", "", s
    )


def age_group(value):
    age = float(value)

    if not math.isfinite(age) or age < 15 or age > 120:
        raise ValueError(
            f"Ervenytelen dolgozoi eletkor: {value}"
        )

    return min((int(age) // 5) * 5, 70)


def reader(path, required, zipped=False):
    if not path.is_file():
        raise FileNotFoundError(path)

    opener = gzip.open if zipped else open

    with opener(
        path, "rt", encoding="utf-8-sig", newline=""
    ) as f:
        r = csv.DictReader(f)

        missing = required - set(r.fieldnames or [])

        if missing:
            raise ValueError(
                f"{path.name}: hianyzo oszlopok: "
                f"{sorted(missing)}"
            )

        for row in r:
            yield row


def verify_patch_balanced(conn):
    sql = """
        SELECT COUNT(*) FROM (
            SELECT wid, SUM(delta) AS balance FROM (
                SELECT oldwid AS wid, -1 AS delta FROM patch
                UNION ALL
                SELECT newwid AS wid, +1 AS delta FROM patch
            )
            GROUP BY wid HAVING SUM(delta) <> 0
        )
    """

    incorrect = conn.execute(sql).fetchone()[0]

    if incorrect:
        raise RuntimeError(
            "A 42-es patch nem orzi a WP foglaltsagot: "
            f"{incorrect} munkahely!"
        )


def prepare_patch(conn):
    print(
        "1/5 - Cserejavaslat es munkahelyadatbazis "
        "ellenorzese..."
    )

    conn.execute("""
        CREATE TABLE patch (
            agent TEXT PRIMARY KEY,
            oldwid TEXT,
            newwid TEXT,
            home INTEGER,
            oldk INTEGER,
            newk INTEGER,
            oldwc TEXT,
            newwc TEXT,
            teaor TEXT,
            sex TEXT,
            agegroup INTEGER,
            edu TEXT,
            found INTEGER DEFAULT 0
        )
    """)

    conn.execute(
        "CREATE TABLE needed (wid TEXT PRIMARY KEY)"
    )

    batch = []
    count = 0

    insert_sql = """
        INSERT INTO patch (
            agent, oldwid, newwid,
            home, oldk, newk,
            oldwc, newwc, teaor,
            sex, agegroup, edu
        )
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
    """

    for r in reader(PATCH, REQUIRED_PATCH, zipped=True):
        aid = clean(r["agent_id"])
        oldwid = clean(r["old_workplace_id"])
        newwid = clean(r["new_workplace_id"])

        if (
            not aid
            or not oldwid.startswith("WP_")
            or not newwid.startswith("WP_")
        ):
            raise ValueError(
                f"Hibas patch azonosito: {aid}"
            )

        if oldwid == newwid:
            raise ValueError(
                f"Valtozatlan munkahely a patch-ben: {aid}"
            )

        values = (
            aid,
            oldwid,
            newwid,
            ksh(r["home_ksh"]),
            ksh(r["old_work_ksh"]),
            ksh(r["new_work_ksh"]),
            county(r["old_work_county"]),
            county(r["new_work_county"]),
            clean(r["teaor"]).upper(),
            clean(r["sex"]).upper(),
            int(r["age_group_start"]),
            clean(r["education"]).upper(),
        )

        if any(v is None or v == "" for v in values):
            raise ValueError(
                f"Hianyos patch-rekord: {aid}"
            )

        batch.append(values)
        count += 1

        if len(batch) >= BATCH:
            conn.executemany(insert_sql, batch)
            batch.clear()

    if batch:
        conn.executemany(insert_sql, batch)

    conn.commit()

    if count != EXPECTED["patch"]:
        raise ValueError(
            f"Patch darabszam: {count} "
            f"!= {EXPECTED['patch']}"
        )

    verify_patch_balanced(conn)

    conn.execute(
        "INSERT OR IGNORE INTO needed "
        "SELECT oldwid FROM patch"
    )
    conn.execute(
        "INSERT OR IGNORE INTO needed "
        "SELECT newwid FROM patch"
    )

    conn.execute("""
        CREATE TABLE wp (
            wid TEXT PRIMARY KEY,
            dest INTEGER,
            sector TEXT,
            city TEXT,
            workers INTEGER
        )
    """)

    needed_count = conn.execute(
        "SELECT COUNT(*) FROM needed"
    ).fetchone()[0]

    batch = []

    for r in reader(
        WORKPLACES,
        {
            "workplace_id",
            "ksh_29f",
            "teaor",
            "work_city_original",
            "workers",
        },
    ):
        wid = clean(r["workplace_id"])

        if conn.execute(
            "SELECT 1 FROM needed WHERE wid=?",
            (wid,),
        ).fetchone() is None:
            continue

        dest = ksh(r["ksh_29f"])
        sector = clean(r["teaor"]).upper()
        city = clean(r["work_city_original"])
        workers = int(r["workers"])

        if (
            dest is None
            or not sector
            or not city
            or workers <= 0
        ):
            raise ValueError(
                f"Hibas 29f munkahely: {wid}"
            )

        batch.append((
            wid, dest, sector, city, workers
        ))

        if len(batch) >= BATCH:
            conn.executemany(
                "INSERT INTO wp VALUES (?,?,?,?,?)",
                batch,
            )
            batch.clear()

    if batch:
        conn.executemany(
            "INSERT INTO wp VALUES (?,?,?,?,?)",
            batch,
        )

    conn.commit()

    wp_count = conn.execute(
        "SELECT COUNT(*) FROM wp"
    ).fetchone()[0]

    if wp_count != needed_count:
        raise RuntimeError(
            f"29f munkahely hiany: "
            f"{needed_count - wp_count} / {needed_count}"
        )

    bad = conn.execute("""
        SELECT COUNT(*)
        FROM patch p
        JOIN wp a ON a.wid = p.oldwid
        JOIN wp b ON b.wid = p.newwid
        WHERE a.dest <> p.oldk
           OR b.dest <> p.newk
           OR a.sector <> p.teaor
           OR b.sector <> p.teaor
    """).fetchone()[0]

    if bad:
        raise RuntimeError(
            f"Patch/29f KSH vagy TEAOR elteres: {bad}"
        )

    # A munkahelyekhez tartozo tenyleges
    # szoveges es meretmezoket a 157-es
    # eredeti dolgozoitol vesszuk majd at.
    conn.execute("""
        CREATE TABLE donor (
            wid TEXT PRIMARY KEY,
            rawcounty TEXT,
            citytype TEXT,
            wpsize TEXT,
            country TEXT
        )
    """)

    print(
        f"  Patch: {count:,} agens, "
        f"{wp_count:,} erintett munkahely"
    )


def scan_source_and_donors(conn):
    print(
        "2/5 - 157-es forras es munkahely-metadata "
        "elso ellenorzese..."
    )

    total = Counter()
    deltas = defaultdict(Counter)
    city_disagreement = 0
    updates = []

    lookup_sql = """
        SELECT
            p.oldwid, p.newwid, p.home,
            p.oldk, p.newk,
            p.oldwc, p.newwc,
            p.teaor, p.sex, p.agegroup, p.edu,
            w.city, w.dest, w.sector
        FROM patch p
        JOIN wp w ON w.wid = p.oldwid
        WHERE p.agent = ?
    """

    for row in reader(AGENTS, REQUIRED_AGENT):
        total["agents"] += 1

        emp = clean(
            row["employment_layer_status"]
        ).upper()

        total[emp] += 1

        aid = clean(row["agent_id"])

        found = conn.execute(
            lookup_sql, (aid,)
        ).fetchone()

        if found is None:
            if total["agents"] % 1_000_000 == 0:
                print(
                    f"  Forras: {total['agents']:,} sor"
                )
            continue

        (
            oldwid,
            newwid,
            home,
            oldk,
            newk,
            oldwc,
            newwc,
            sector,
            sex,
            age,
            edu,
            oldcity,
            oldwp_ksh,
            oldwp_sector,
        ) = found

        if (
            emp != "EMP_DOM"
            or clean(row["workplace_id"]) != oldwid
            or ksh(row["settlement_ksh_code"]) != home
            or county(row["workplace_county"]) != oldwc
            or clean(
                row["workplace_teaor_code"]
            ).upper() != sector
            or clean(row["sex"]).upper() != sex
            or age_group(row["exact_age"]) != age
            or clean(
                row["education_level_calibrated"]
            ).upper() != edu
        ):
            raise RuntimeError(
                f"157 / 42 patch forraselteres: {aid}"
            )

        if clean(
            row["workplace_settlement"]
        ) != oldcity:
            city_disagreement += 1

        rawmeta = (
            clean(row["workplace_county"]),
            clean(row["workplace_settlement_type"]),
            clean(row["workplace_size"]),
            clean(row["workplace_country"]),
        )

        existing = conn.execute(
            """
            SELECT rawcounty, citytype, wpsize, country
            FROM donor
            WHERE wid=?
            """,
            (oldwid,),
        ).fetchone()

        if existing is None:
            conn.execute(
                "INSERT INTO donor VALUES (?,?,?,?,?)",
                (oldwid,) + rawmeta,
            )

        elif existing != rawmeta:
            raise RuntimeError(
                "Ellentmondo munkahely-metadata "
                f"a 157-esben: {oldwid} "
                f"{existing} vs {rawmeta}"
            )

        # A patch altal okozott helyi
        # foglalkoztatasi valtozas.
        hc = county(row["county_name"])

        deltas[hc]["ksh"] += (
            int(home == newk) - int(home == oldk)
        )

        old_local = (
            (hc == "BUDAPEST" and oldwc == "BUDAPEST")
            or home == oldk
        )
        new_local = (
            (hc == "BUDAPEST" and newwc == "BUDAPEST")
            or home == newk
        )

        deltas[hc]["municipal"] += (
            int(new_local) - int(old_local)
        )

        updates.append((aid,))

        if len(updates) >= BATCH:
            conn.executemany(
                "UPDATE patch SET found=found+1 "
                "WHERE agent=?",
                updates,
            )
            conn.commit()
            updates.clear()

        if total["agents"] % 1_000_000 == 0:
            print(
                f"  Forras: {total['agents']:,} sor"
            )

    if updates:
        conn.executemany(
            "UPDATE patch SET found=found+1 "
            "WHERE agent=?",
            updates,
        )
        conn.commit()

    for name in (
        "agents",
        "EMP_DOM",
        "EMP_FOREIGN",
        "NOT_EMP",
    ):
        if total[name] != EXPECTED[name]:
            raise RuntimeError(
                f"157 foosszeg elteres: {name}="
                f"{total[name]} (vart {EXPECTED[name]})"
            )

    missing = conn.execute(
        "SELECT COUNT(*) FROM patch WHERE found<>1"
    ).fetchone()[0]

    if missing:
        raise RuntimeError(
            f"Hianyzo/ismetelt patch-agensek: {missing}"
        )

    donor_count = conn.execute(
        "SELECT COUNT(*) FROM donor"
    ).fetchone()[0]

    wp_count = conn.execute(
        "SELECT COUNT(*) FROM wp"
    ).fetchone()[0]

    if donor_count != wp_count:
        raise RuntimeError(
            "Donor munkahely-meta hiany: "
            f"{wp_count - donor_count}"
        )

    expected_ksh_delta = (
        EXPECTED["new_ksh_local"]
        - EXPECTED["old_ksh_local"]
    )

    expected_municipal_delta = (
        EXPECTED["new_municipal_local"]
        - EXPECTED["old_municipal_local"]
    )

    if (
        sum(v["ksh"] for v in deltas.values())
        != expected_ksh_delta
    ):
        raise RuntimeError(
            "42 KSH javulasi kulonbseg elter"
        )

    if (
        sum(v["municipal"] for v in deltas.values())
        != expected_municipal_delta
    ):
        raise RuntimeError(
            "42 Budapest-osszevont javulas elter"
        )

    print(
        f"  157-es sorok: {total['agents']:,}, "
        f"egyezo donor-WP-k: {donor_count:,}"
    )

    return total, deltas, city_disagreement


def validate_county_summary(deltas):
    output = []
    totalres = 0

    required = {
        "county",
        "domestic_residents",
        "local_ksh_before",
        "local_ksh_after",
        "local_municipal_before",
        "local_municipal_after",
    }

    for r in reader(COUNTY_42, required):
        hc = county(r["county"])

        oldk = int(r["local_ksh_before"])
        newk = int(r["local_ksh_after"])
        oldm = int(r["local_municipal_before"])
        newm = int(r["local_municipal_after"])

        if newk - oldk != deltas[hc]["ksh"]:
            raise RuntimeError(
                f"42 megyei KSH-delta elter: {hc}"
            )

        if (
            newm - oldm
            != deltas[hc]["municipal"]
        ):
            raise RuntimeError(
                f"42 megyei telepulesi-delta elter: {hc}"
            )

        n = int(r["domestic_residents"])
        totalres += n

        output.append({
            "county": hc,
            "domestic_workers": n,
            "ksh_before": oldk,
            "ksh_after": newk,
            "municipal_before": oldm,
            "municipal_after": newm,
            "ksh_after_pct": f"{100 * newk / n:.3f}",
            "municipal_after_pct": f"{100 * newm / n:.3f}",
        })

    if (
        totalres != EXPECTED["EMP_DOM"]
        or len(output) != 20
    ):
        raise RuntimeError(
            "42-es megyei osszesito hibas/nem teljes"
        )

    expected_values = (
        ("ksh_before", EXPECTED["old_ksh_local"]),
        ("ksh_after", EXPECTED["new_ksh_local"]),
        (
            "municipal_before",
            EXPECTED["old_municipal_local"],
        ),
        (
            "municipal_after",
            EXPECTED["new_municipal_local"],
        ),
    )

    for kind, expected in expected_values:
        if sum(r[kind] for r in output) != expected:
            raise RuntimeError(
                f"42 megyei ertek elter: {kind}"
            )

    return output


def write_agents(conn):
    print(
        "3/5 - Uj agensallomany kiirasa "
        "(gzip, forras valtozatlan)..."
    )

    if OUTPUT_AGENTS.exists():
        raise FileExistsError(
            "A 43-as vegleges kimenet mar letezik: "
            f"{OUTPUT_AGENTS}"
        )

    changed = 0
    totals = Counter()

    modified_fields = (
        "workplace_id",
        "workplace_county",
        "workplace_settlement",
        "workplace_settlement_type",
        "workplace_size",
        "workplace_teaor_code",
        "workplace_country",
        "final_work_county",
    )

    lookup_sql = """
        SELECT
            p.oldwid, p.newwid, p.home, p.newk,
            p.newwc, p.teaor,
            w.dest, w.sector, w.city,
            d.rawcounty, d.citytype, d.wpsize, d.country
        FROM patch p
        JOIN wp w ON w.wid = p.newwid
        JOIN donor d ON d.wid = p.newwid
        WHERE p.agent = ?
    """

    with AGENTS.open(
        "r", encoding="utf-8-sig", newline=""
    ) as src, gzip.open(
        PARTIAL,
        "wt",
        encoding="utf-8-sig",
        newline="",
    ) as dest:
        rd = csv.DictReader(src)
        fields = rd.fieldnames

        if (
            not fields
            or not REQUIRED_AGENT.issubset(fields)
        ):
            raise ValueError(
                "A 157-es fejlece megvaltozott!"
            )

        wr = csv.DictWriter(
            dest, fieldnames=fields
        )
        wr.writeheader()

        for row in rd:
            totals["agents"] += 1

            emp = clean(
                row["employment_layer_status"]
            ).upper()

            totals[emp] += 1

            aid = clean(row["agent_id"])

            target = conn.execute(
                lookup_sql, (aid,)
            ).fetchone()

            if target:
                (
                    oldwid,
                    newwid,
                    home,
                    newk,
                    newwc,
                    sector,
                    mapped_ksh,
                    mapped_sector,
                    city,
                    rawcounty,
                    citytype,
                    wpsize,
                    country_value,
                ) = target

                if (
                    emp != "EMP_DOM"
                    or clean(row["workplace_id"]) != oldwid
                    or ksh(
                        row["settlement_ksh_code"]
                    ) != home
                    or mapped_ksh != newk
                    or mapped_sector != sector
                    or county(rawcounty) != newwc
                    or country_value.upper() != "HU"
                ):
                    raise RuntimeError(
                        f"43 uj meta ellentmondas: {aid}"
                    )

                row["workplace_id"] = newwid
                row["workplace_county"] = rawcounty
                row["workplace_settlement"] = city

                row[
                    "workplace_settlement_type"
                ] = citytype

                row["workplace_size"] = wpsize

                row[
                    "workplace_teaor_code"
                ] = sector

                row[
                    "workplace_country"
                ] = country_value

                row[
                    "final_work_county"
                ] = rawcounty

                changed += 1

            wr.writerow(row)

            if totals["agents"] % 1_000_000 == 0:
                print(
                    f"  Uj allomany: "
                    f"{totals['agents']:,} sor"
                )

    if changed != EXPECTED["patch"]:
        raise RuntimeError(
            "Kiirt modositasok szama elter: "
            f"{changed}"
        )

    for name in (
        "agents",
        "EMP_DOM",
        "EMP_FOREIGN",
        "NOT_EMP",
    ):
        if totals[name] != EXPECTED[name]:
            raise RuntimeError(
                f"Vegso orszagos foosszeg elter: {name}"
            )

    return changed, totals, modified_fields


def save_results(
    total,
    deltas,
    city_disagreement,
    county_rows,
    changed,
    fields,
):
    print("4/5 - Orszagos es megyei riport...")

    colnames = list(county_rows[0])

    with OUTPUT_COUNTIES.open(
        "w", encoding="utf-8-sig", newline=""
    ) as f:
        writer = csv.DictWriter(
            f, fieldnames=colnames
        )
        writer.writeheader()
        writer.writerows(county_rows)

    report = [
        "43 - ORSZAGOS MUNKAHELYCSERE ALKALMAZAS",
        "AZ EREDETI 157-ES VALTOZATLAN",
        "",
        f"Agensek: {total['agents']:,}",
        f"Belfoldi dolgozok: {total['EMP_DOM']:,}",
        f"Kulfoldi dolgozok: {total['EMP_FOREIGN']:,}",
        f"Nem foglalkoztatottak: {total['NOT_EMP']:,}",
        f"Modositott agensek: {changed:,}",
        "",
        "HELYBEN DOLGOZAS - AZONOS KSH:",
        f"  Eredeti: {EXPECTED['old_ksh_local']:,}",
        f"  Modositott: {EXPECTED['new_ksh_local']:,}",
        "  Modositott arany: "
        f"{100 * EXPECTED['new_ksh_local'] / total['EMP_DOM']:.2f}%",
        "",
        "HELYBEN DOLGOZAS - BUDAPEST OSSZEVONVA:",
        f"  Eredeti: {EXPECTED['old_municipal_local']:,}",
        f"  Modositott: {EXPECTED['new_municipal_local']:,}",
        "  Modositott arany: "
        f"{100 * EXPECTED['new_municipal_local'] / total['EMP_DOM']:.2f}%",
        "",
        "Regi 157 / 29f telepulesnev-elteres "
        "az erintett sorokban: "
        f"{city_disagreement:,}",
        "",
        "ELLENORZESEK:",
        "  patch agentazonositok egyediek: OK",
        "  patch WP foglaltsag szam szerint valtozatlan: OK",
        "  29f cel-KSH es TEAOR egyezes: OK",
        "  157 regi munkahelyek ellenorizve: OK",
        "  uj WP metaadatok visszakeresve: OK",
        "  minden patch agens egyszer szerepel: OK",
        "  megyei es orszagos helyi aranyok egyeznek: OK",
        "  orszagos foosszegek megegyeznek: OK",
        "",
        "MODOSITOTT OSZLOPOK:",
        "  " + ", ".join(fields),
        "",
        "VALTOZATLANOK:",
        "  lakhely, demografia, health_status, iskolazas,",
        "  foglalkoztatasi statusz, illetve az eredeti",
        "  donor-proveniencia (old_worker_*,",
        "  previous_worker_record_id, target_work_county stb.).",
        "  Ezek torteneti mezok, nem az uj munkahely",
        "  jelenlegi helyet irjak le.",
        "",
        "FONTOS:",
        "  A 43-as megorzi a 157-es minden sorat",
        "  es minden eredeti oszlopat.",
        "  A kimenet gzip-tomoritett CSV.",
        "  A kovetkezo script gzip.open() vagy",
        "  pandas.read_csv(..., compression='gzip')",
        "  modszert hasznaljon.",
        "  A fizikai WP_* koordinatak tovabbra",
        "  sincsenek megoldva.",
    ]

    OUTPUT_REPORT.write_text(
        "\n".join(report) + "\n",
        encoding="utf-8",
    )

    print("\n" + "\n".join(report))


def main():
    for path in (
        AGENTS, PATCH, WORKPLACES, COUNTY_42
    ):
        if not path.is_file():
            raise FileNotFoundError(path)

    OUT.mkdir(parents=True, exist_ok=True)

    for path in (
        OUTPUT_AGENTS, DB, PARTIAL
    ):
        if path.exists():
            raise FileExistsError(
                f"Mar letezik: {path}. "
                "Ne irj felul korabbi futast!"
            )

    gib = (
        shutil.disk_usage(OUT).free
        / (1024 ** 3)
    )

    print(
        "43 - 157-es megorzese, "
        f"szabad lemezhely: {gib:.2f} GiB"
    )

    if gib < MIN_FREE_GIB:
        raise RuntimeError(
            "A gzip CSV es az ideiglenes adatbazis "
            "szamara tul keves hely."
        )

    success = False
    conn = None

    try:
        conn = sqlite3.connect(DB)

        conn.execute(
            "PRAGMA journal_mode=DELETE"
        )
        conn.execute(
            "PRAGMA synchronous=NORMAL"
        )
        conn.execute(
            "PRAGMA temp_store=MEMORY"
        )
        conn.execute(
            "PRAGMA cache_size=-64000"
        )

        prepare_patch(conn)

        (
            totals,
            deltas,
            city_disagreement,
        ) = scan_source_and_donors(conn)

        county_rows = validate_county_summary(deltas)

        (
            changed,
            output_totals,
            modified_fields,
        ) = write_agents(conn)

        if totals != output_totals:
            raise RuntimeError(
                "Elso es masodik forrasolvasas "
                "foosszegei elternek"
            )

        save_results(
            totals,
            deltas,
            city_disagreement,
            county_rows,
            changed,
            modified_fields,
        )

        # Vegleges fajl csak minden ellenorzes utan.
        os.replace(PARTIAL, OUTPUT_AGENTS)

        success = True

    finally:
        if conn is not None:
            conn.close()

        if DB.exists():
            DB.unlink()

        for suffix in (
            "-journal", "-wal", "-shm"
        ):
            extra = Path(str(DB) + suffix)

            if extra.exists():
                extra.unlink()

        if not success and PARTIAL.exists():
            PARTIAL.unlink()

    print("\n5/5 - SIKER. A 157-es valtozatlan.")

    print("Uj agenslista:", OUTPUT_AGENTS)
    print("Jelentes:", OUTPUT_REPORT)
    print(
        "Megyei ellenorzes:", OUTPUT_COUNTIES
    )


if __name__ == "__main__":
    main()
