# -*- coding: utf-8 -*-
"""31 – PanSim orszagos INGÁZÁSI AUDIT és alap-összesítések (NEM POI-kiosztás).

Cél: az eredeti 144-es ágenstáblában szereplő, már kiosztott munkahelyek
ellenőrzése, az országos főösszegek szigorú megőrzésével.

Alapértelmezett bemenetek a projekt gyökeréhez képest:
  data/raw_agents/144_agents_with_refined_health_status.csv
  outputs/national_city_ksh_validation_29f/02_workplace_ksh_mapping_29f.csv
  outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv
  outputs/national_city_ksh_validation_29f/04_ksh_canonical_settlements_29f.csv

Opcionális, kifejezetten megadott bemenetek:
  --dwellings <egy vagy több KANONIKUS lakás-CSV>  (NEM auto-globol!)
  --historical-od <korábbi 02_commuting_flows_settlement_to_settlement.csv>

A lakásokat kétféleképp számolja:
  - 144-ben hivatkozott EGYEDI dwelling_id: használatban levő lakások száma;
  - teljes kanonikus lakásrekord-szám: CSAK --dwellings megadásakor.
Ezek a mennyiségek nem feltétlenül azonosak.

Kimenet: outputs/national_commuting_audit_31/
NEM változtatja az alapforrásokat, a munkacélokat, az ágenstípust, a POI-kat.
Python 3.10+, standard library. Az ágensállományt folyamatosan olvassa,
SQLite-ban egyedi lakásazonosítókat tart nyilván; nagy lemezigénnyel számolj!
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "data/raw_agents/157_agents_with_optimized_health_status.csv"
WORKPLACES = ROOT / "outputs/national_city_ksh_validation_29f/02_workplace_ksh_mapping_29f.csv"
POIS = ROOT / "outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv"
OFFICIAL = ROOT / "outputs/national_city_ksh_validation_29f/04_ksh_canonical_settlements_29f.csv"
OUT = ROOT / "outputs/national_commuting_audit_31"
PROGRESS_EVERY = 1000000
BATCH_SIZE = 20000


def clean_ksh(value):
    x = str(value or "").strip()
    return str(int(x)) if x.isdigit() else ""


def csv_rows(path, required):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = set(required) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path}: hianyzo oszlop(ok): {sorted(missing)}")
        yield from reader


def headers(path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return set(csv.DictReader(f).fieldnames or [])


def save(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def read_wp(path):
    cols = {"workplace_id", "workers", "ksh_29f", "teaor", "work_city_original"}
    result = {}
    city_by_ksh = defaultdict(Counter)
    for row in csv_rows(path, cols):
        wid = row["workplace_id"].strip()
        target = clean_ksh(row["ksh_29f"])
        if not wid.startswith("WP_") or not target:
            raise ValueError(f"Hibas WP vagy KSH: {wid!r}, {target!r}")
        if wid in result:
            raise ValueError(f"Duplikalt WP: {wid}")
        count = int(row["workers"])
        if count < 0:
            raise ValueError(f"Negativ WP letszam: {wid}")
        teaor = row["teaor"].strip().upper()
        city = row["work_city_original"].strip()
        result[wid] = (target, count, teaor, city)
        if row.get("official_city", "").strip():
            city_by_ksh[target][row["official_city"].strip()] += count
    names = {k: v.most_common(1)[0][0] for k, v in city_by_ksh.items()}
    return result, names


def load_poi_counts(path):
    kinds = Counter()
    per_ksh = Counter()
    seen = set()
    for row in csv_rows(path, {"site_id", "settlement_ksh_code", "source"}):
        sid = row["site_id"].strip()
        if not sid or sid in seen:
            raise ValueError(f"POI site_id ures vagy duplikalt: {sid!r}")
        seen.add(sid)
        c = clean_ksh(row["settlement_ksh_code"])
        kinds[row["source"].strip() or "UNKNOWN"] += 1
        if c:
            per_ksh[c] += 1
    return len(seen), kinds, per_ksh


def read_official(path):
    if not path.is_file():
        return {}, "NOT_AVAILABLE"
    pairs = {}
    for r in csv_rows(path, {"official_city_name", "ksh_code"}):
        code = clean_ksh(r["ksh_code"])
        if code:
            pairs[code] = r["official_city_name"].strip()
    return pairs, "PROVIDED_29F_CANONICAL_LIST"


def db_init(path):
    if path.exists():
        path.unlink()  # csak saját, a kimenethez tartozó ideiglenes adatbázis
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=MEMORY")
    c.execute("PRAGMA synchronous=OFF")
    c.execute("PRAGMA temp_store=MEMORY")
    c.execute("PRAGMA cache_size=-49152")
    c.execute("CREATE TABLE occupied_dwelling (id TEXT PRIMARY KEY, home_ksh TEXT, agent_count INTEGER NOT NULL DEFAULT 0, conflicting_home_ksh INTEGER NOT NULL DEFAULT 0)")
    c.execute("CREATE TABLE canonical_dwelling (id TEXT PRIMARY KEY, home_ksh TEXT, conflicting_ksh INTEGER NOT NULL DEFAULT 0)")
    return c


def flush_occupied(conn, buffer):
    if not buffer:
        return
    conn.executemany("""INSERT INTO occupied_dwelling(id,home_ksh,agent_count) VALUES (?,?,1)
      ON CONFLICT(id) DO UPDATE SET
      agent_count=occupied_dwelling.agent_count+1,
      conflicting_home_ksh=CASE WHEN occupied_dwelling.home_ksh != excluded.home_ksh
             THEN 1 ELSE occupied_dwelling.conflicting_home_ksh END""", buffer)
    conn.commit()
    buffer.clear()


def scan_agents(path, wp, conn):
    req = {"agent_id", "dwelling_id", "settlement_ksh_code", "employment_layer_status",
           "workplace_id", "workplace_settlement", "workplace_teaor_code"}
    cols = headers(path)
    if not req.issubset(cols):
        raise ValueError(f"144 hianyzo oszlopok: {sorted(req-cols)}")
    household_possible = "household_id" in cols
    s = Counter()
    per_home = defaultdict(Counter)
    per_dest = Counter()
    per_wp = Counter()
    flow = Counter()
    source_status = Counter()
    issues = Counter()
    issue_examples = defaultdict(list)
    batch = []
    for n, r in enumerate(csv_rows(path, req), 1):
        s["agent_rows"] += 1
        aid = r["agent_id"].strip()
        home = clean_ksh(r["settlement_ksh_code"])
        dwelling = r["dwelling_id"].strip()
        emp = r["employment_layer_status"].strip().upper()
        wid = r["workplace_id"].strip()
        if not aid: s["empty_agent_id"] += 1
        if not home: s["missing_home_ksh"] += 1
        if dwelling:
            batch.append((dwelling, home))
            s["agents_with_dwelling_reference"] += 1
            if len(batch) >= BATCH_SIZE:
                flush_occupied(conn, batch)
        else:
            s["agents_missing_dwelling_id"] += 1
        if household_possible:
            # A household-id kulcs létezése még nem számolja a háztartásokat.
            # Ezért ennek csak a kitöltöttségét jegyezzük fel külön.
            if r.get("household_id", "").strip():
                s["agents_with_household_id"] += 1
            else:
                s["agents_without_household_id"] += 1
        per_home[home]["residents"] += 1
        source_status[emp or "EMPTY"] += 1
        if emp == "EMP_DOM":
            s["domestic_workers_144"] += 1
            per_home[home]["domestic_workers"] += 1
            if wid in wp:
                target, _, teaor, city = wp[wid]
                per_wp[wid] += 1
                per_dest[target] += 1
                if home and target:
                    flow[(home, target)] += 1
                    if home == target:
                        s["same_ksh"] += 1
                        per_home[home]["same_ksh"] += 1
                    else:
                        s["different_ksh"] += 1
                        per_home[home]["outgoing"] += 1
                        per_home[target]["incoming"] += 1
                else:
                    issues["MISSING_HOME_OR_TARGET_KSH"] += 1
                if r["workplace_teaor_code"].strip().upper() != teaor:
                    issues["AGENT_WP_TEAOR_MISMATCH"] += 1
                if r["workplace_settlement"].strip() != city:
                    issues["AGENT_WP_CITY_MISMATCH"] += 1
            else:
                s["domestic_missing_wp"] += 1
                if len(issue_examples["DOMESTIC_WP_NOT_IN_29F"]) < 30:
                    issue_examples["DOMESTIC_WP_NOT_IN_29F"].append((aid, home, wid))
        elif emp == "EMP_FOREIGN":
            s["foreign_workers_144"] += 1
            per_home[home]["foreign_workers"] += 1
        else:
            s["other_agents_144"] += 1
            per_home[home]["other_agents"] += 1
        if n % PROGRESS_EVERY == 0:
            print(f"  144: {n:,} agens")
    flush_occupied(conn, batch)
    wp_total = sum(x[1] for x in wp.values())
    mismatch_wp = [(wid, count, per_wp[wid]) for wid, (_, count, _, _) in wp.items()
                   if per_wp[wid] != count]
    return s, per_home, per_dest, per_wp, flow, source_status, issues, issue_examples, mismatch_wp, wp_total, household_possible


def canonical_dwelling_scan(conn, files):
    if not files:
        return None
    total = 0
    batch = []
    sql = """INSERT INTO canonical_dwelling(id,home_ksh) VALUES (?,?)
       ON CONFLICT(id) DO UPDATE SET conflicting_ksh =
         CASE WHEN canonical_dwelling.home_ksh != excluded.home_ksh THEN 1 ELSE canonical_dwelling.conflicting_ksh END"""
    for file in files:
        for row in csv_rows(file, {"dwelling_id", "settlement_ksh_code"}):
            total += 1
            did = row["dwelling_id"].strip()
            if did:
                batch.append((did, clean_ksh(row["settlement_ksh_code"])))
                if len(batch) >= BATCH_SIZE:
                    conn.executemany(sql, batch)
                    conn.commit()
                    batch.clear()
        if batch:
            conn.executemany(sql, batch)
            conn.commit()
            batch.clear()
    distinct = conn.execute("SELECT COUNT(*) FROM canonical_dwelling").fetchone()[0]
    conflict = conn.execute("SELECT COUNT(*) FROM canonical_dwelling WHERE conflicting_ksh=1").fetchone()[0]
    matched = conn.execute("SELECT COUNT(*) FROM occupied_dwelling o JOIN canonical_dwelling c ON o.id=c.id").fetchone()[0]
    absent = conn.execute("SELECT COUNT(*) FROM occupied_dwelling o WHERE NOT EXISTS (SELECT 1 FROM canonical_dwelling c WHERE c.id=o.id)").fetchone()[0]
    wrong_ksh = conn.execute("""SELECT COUNT(*) FROM occupied_dwelling o JOIN canonical_dwelling c ON o.id=c.id
       WHERE o.home_ksh != c.home_ksh""").fetchone()[0]
    return dict(source_rows=total, unique_dwelling_ids=distinct, conflicting_ksh_ids=conflict,
                used_dwelling_ids_found_in_source=matched, used_dwelling_ids_not_in_source=absent,
                used_dwelling_ids_with_wrong_ksh=wrong_ksh)


def historical_od_stats(path):
    if not path:
        return None
    req = {"home_settlement_name", "workplace_settlement_name", "workplace_type", "worker_count"}
    tally = Counter()
    for r in csv_rows(path, req):
        n = int(r["worker_count"])
        ty = r["workplace_type"].strip()
        tally[(ty, "workers")] += n
        tally[(ty, "rows")] += 1
        if ty == "domestic_workplace_unknown_code":
            if r["home_settlement_name"].strip().casefold() == r["workplace_settlement_name"].strip().casefold():
                tally[(ty,"same_name")] += n
            if r.get("home_county_name", "").strip() and r.get("home_county_name", "").strip().casefold() == r.get("workplace_county_name", "").strip().casefold():
                tally[(ty,"same_county_name")] += n
    return tally


def show_int(x):
    return f"{x:,}".replace(",", " ")


def run(args):
    for p in (args.agents, args.workplaces, args.pois):
        if not p.is_file():
            raise FileNotFoundError(f"Hianyzo kotelezo input: {p}")
    for p in args.dwellings:
        if not p.is_file(): raise FileNotFoundError(f"Hianyzo megadott lakasforras: {p}")
    if args.historical_od and not args.historical_od.is_file():
        raise FileNotFoundError(f"Hianyzo korabbi OD forras: {args.historical_od}")
    args.out.mkdir(parents=True, exist_ok=True)
    print("31: 29f munkahelyek betoltese...")
    wp, named_workplaces = read_wp(args.workplaces)
    print("31: POI es hivatalos nev-nevjegyzek (csak osszesites)...")
    poi_total, poi_sources, poi_by_ksh = load_poi_counts(args.pois)
    official, official_status = read_official(args.official)
    dbfile = args.out / "_31_dwelling_counts.sqlite"
    conn = db_init(dbfile)
    try:
        print("31: 144 - orszagos agensek streaming feldolgozasa...")
        (s, per_home, per_dest, per_wp, flows, statuses, issues,
         examples, mismatch_wp, wp_total, household_possible) = scan_agents(args.agents, wp, conn)
        print("31: lakasazonositok es opcionális kanonikus lakaslista...")
        used_dwelling = conn.execute("SELECT COUNT(*) FROM occupied_dwelling").fetchone()[0]
        conflict_dwelling = conn.execute("SELECT COUNT(*) FROM occupied_dwelling WHERE conflicting_home_ksh=1").fetchone()[0]
        canon = canonical_dwelling_scan(conn, args.dwellings)
        print("31: korabbi ingazasi fazis (ha megadtad)...")
        hist = historical_od_stats(args.historical_od)

        names = dict(official)
        names.update({c: name for c, name in named_workplaces.items() if c not in names})
        src = "144-es agens + 29f WP cél-KSH"
        total_agents = s["agent_rows"]
        domestic = s["domestic_workers_144"]
        with_wp = s["same_ksh"] + s["different_ksh"]
        pct = (100*s["same_ksh"] / with_wp) if with_wp else 0.0
        metrics = []
        def add(metric, value, definition, source):
            metrics.append(dict(metric=metric, value=value, definition=definition, source=source))
        add("agent_rows_total",total_agents,"A 144-es CSV minden sora, nem egyedi ID-ellenőrzés","144")
        add("domestic_employed_agents",domestic,"Belföldi dolgozó ágensek","144")
        add("foreign_employed_agents",s["foreign_workers_144"],"Külföldön dolgozó ágensek","144")
        add("other_agents",s["other_agents_144"],"További ágensstátuszok", "144")
        add("home_ksh_units_with_agents",len([x for x in per_home if x and per_home[x]["residents"]]),"Lakott KSH-területek a 144-ben; Budapest kerületek külön lehetnek","144")
        add("work_target_ksh_units",len(per_dest),"Legalább egy belföldi dolgozó cél-KSH-ja",src)
        add("official_2026_settlements",len(official),"HNT települések; Budapest itt nem 23 külön település",official_status)
        add("occupied_dwelling_ids_in_144",used_dwelling,"A 144-ben előforduló egyedi dwelling_id-k, nem feltétlenül teljes lakásállomány","144")
        add("dwelling_id_home_ksh_conflicts_in_144",conflict_dwelling,"Egy dwelling_id eltérő lakó-KSH-val", "144")
        add("agents_missing_dwelling_id",s["agents_missing_dwelling_id"],"A 144-ben nincs dwelling_id","144")
        if household_possible:
            add("agents_with_household_id",s["agents_with_household_id"],"Kitöltött household_id-jú ágenssorok; NEM egyedi háztartások","144")
        add("unique_workplaces_29f",len(wp),"Munkahelyazonosítók száma","29f")
        add("workers_total_in_29f",wp_total,"29f WP dolgozószámok összege","29f")
        add("matched_domestic_employed_144",with_wp,"Belföldi dolgozó, megvan a WP és cél-KSH",src)
        add("unmatched_domestic_wp_144",s["domestic_missing_wp"],"EMP_DOM, de nem szerepel a 29f WP-ben",src)
        add("same_home_work_ksh",s["same_ksh"],"Ugyanaz a lakó- és cél-KSH",src)
        add("different_home_work_ksh",s["different_ksh"],"Eltérő lakó- és cél-KSH",src)
        add("local_share_percent",f"{pct:.4f}","Helyben dolgozók a megoldott belföldi kapcsolatok %-ában",src)
        add("worker_count_mismatched_wp_ids",len(mismatch_wp),"WP-k, ahol a 144 és 29f dolgozószám eltér",src)
        add("poi_v1_total",poi_total,"Országos V1-es POI-k","28")
        add("poi_ksh_units",len(poi_by_ksh),"POI-val rendelkező KSH-területek","28")
        for kind,count in sorted(poi_sources.items()):
            add("poi_source_"+kind,count,"POI forrás szerinti bontás","28")
        if canon:
            for key,val in canon.items():
                add("canonical_"+key,val,"KIZÁRÓLAG a megadott lakás-CSV(-k) alapján", "--dwellings")
        else:
            add("canonical_dwelling_total","NOT_PROVIDED","A teljes országos lakásadatok csak explicit kanonikus CSV-vel számolhatók","--dwellings")
        save(args.out/"01_national_core_totals_31.csv",["metric","value","definition","source"],metrics)

        cityrows=[]
        for c in sorted(set(per_home)|set(per_dest)|set(poi_by_ksh)):
            home=per_home[c]
            local=home["same_ksh"]
            outgoing=home["outgoing"]
            incoming=home["incoming"]
            cityrows.append(dict(ksh=c, official_or_derived_city=names.get(c,""),
              residents=home["residents"],domestic_employed_residents=home["domestic_workers"],
              foreign_employed_residents=home["foreign_workers"],
              local_workers=local,outgoing_workers=outgoing,incoming_workers=incoming,
              jobs_at_target=local+incoming,poi_v1_count=poi_by_ksh[c],
              local_share_pct=f"{(100*local/home['domestic_workers']):.4f}" if home["domestic_workers"] else "",
              note="KSH-azonossag, nem fizikai távolság"))
        save(args.out/"02_commuting_by_ksh_31.csv",list(cityrows[0]) if cityrows else ["ksh"],cityrows)

        flowsrows = [dict(home_ksh=home, work_ksh=dest, workers=n, home_city=names.get(home,""),
             work_city=names.get(dest,""), local_or_outgoing="LOCAL" if home==dest else "OUTGOING")
              for (home,dest),n in flows.items()]
        flowsrows.sort(key=lambda r: (-r["workers"],r["home_ksh"],r["work_ksh"]))
        save(args.out/"03_home_work_flows_31.csv",
             ["home_ksh","work_ksh","workers","home_city","work_city","local_or_outgoing"],flowsrows)

        suspect = []
        for r in cityrows:
            d = int(r["domestic_employed_residents"])
            if d >= args.min_workers_review:
                local=int(r["local_workers"])
                suspect.append(dict(ksh=r["ksh"],city=r["official_or_derived_city"],
                  resident_employed=d, local=local, outgoing=r["outgoing_workers"],
                  local_share_pct=f"{(100*local/d):.3f}", incoming=r["incoming_workers"],
                  note="FLAG_ONLY: az eloszlas forrasszintu ellenorzest igenyel"))
        suspect.sort(key=lambda r:(float(r["local_share_pct"]),-int(r["resident_employed"])))
        save(args.out/"04_low_local_share_review_31.csv",
             ["ksh","city","resident_employed","local","outgoing","local_share_pct","incoming","note"],suspect)

        comparison = []
        comparison.append(dict(stage="144 + 29f",metric="domestic_employed",value=domestic,
           comparability="CURRENT: ugyanaz a 144-es forras"))
        comparison.append(dict(stage="144 + 29f",metric="local_pct_KSH",value=f"{pct:.4f}",
           comparability="CURRENT: pontos lakó-KSH=cél-KSH"))
        if hist:
            for (typ,what),value in sorted(hist.items()):
                comparison.append(dict(stage="HISTORICAL_OD",metric=typ+"__"+what,value=value,
                  comparability="KORÁBBI generálási fázis; nincs egyéni WP kapcsolat"))
            d=hist[("domestic_workplace_unknown_code","workers")]
            loc=hist[("domestic_workplace_unknown_code","same_name")]
            comparison.append(dict(stage="HISTORICAL_OD",metric="domestic_same_name_pct",
                value=f"{(100*loc/d):.4f}" if d else "",
                comparability="KORÁBBI fázis, egyszerű szöveges név-egyezés, NEM 144-KSH arány"))
        save(args.out/"05_stage_comparison_31.csv",["stage","metric","value","comparability"],comparison)

        check = [
          ("agent_status_partition",total_agents == domestic+s["foreign_workers_144"]+s["other_agents_144"],
           f"{total_agents} = {domestic} + {s['foreign_workers_144']} + {s['other_agents_144']}"),
          ("144_domestic_matches_wp_map",domestic==wp_total, f"144={domestic}, 29f={wp_total}"),
          ("commuting_partition",domestic==s["same_ksh"]+s["different_ksh"]+s["domestic_missing_wp"],
           f"domestic={domestic}, local+outgoing+unmatched={s['same_ksh']+s['different_ksh']+s['domestic_missing_wp']}"),
          ("wp_count_integrity",not mismatch_wp,f"eltero WP-k={len(mismatch_wp)}"),
          ("dwelling_conflict_free_in_144",conflict_dwelling==0,f"eltero home-KSH-val hasznalt dwelling_id-k={conflict_dwelling}"),
        ]
        if canon:
            check.append(("occupied_dwellings_in_explicit_source",canon["used_dwelling_ids_not_in_source"]==0,
                f"missing={canon['used_dwelling_ids_not_in_source']}"))
        save(args.out/"06_integrity_checks_31.csv",["check","pass","details"],
             [dict(check=x,**{"pass":"OK" if ok else "REVIEW"},details=d) for x,ok,d in check])

        summaries = ["31 - ORSZÁGOS INGÁZÁSI ELLENŐRZÉS, MINDEN ÁGENS ÉS FŐÖSSZEG",
           "NINCS POI-KIOSZTÁS, NINCS INGÁZÁS-ÚJRAGENERÁLÁS, SEMMILYEN FORRÁST NEM ÍR ÁT.","",
           f"AGENS: {show_int(total_agents)} sor, ebből domestic {show_int(domestic)}, foreign {show_int(s['foreign_workers_144'])}, többi {show_int(s['other_agents_144'])}",
           f"LAKÓ KSH egységek: {len([x for x in per_home if x and per_home[x]['residents']])}; HNT település-kódok: {len(official)} (Budapest kerületek külön KSH-terület lehetnek)",
           f"LAKÁS: a 144-ben hivatkozott egyedi dwelling_id: {show_int(used_dwelling)}; üres dwelling_id: {show_int(s['agents_missing_dwelling_id'])}",
           f"LAKÁS: azonos dwelling_id eltérő lakó-KSH-val a 144-en belül: {show_int(conflict_dwelling)}",
           f"KANONIKUS lakásfájl: {'megadva' if canon else 'NINCS MEGADVA - országos összes lakás NEM állapítható meg ebből'}",
           f"MUNKAHELYEK: {show_int(len(wp))}, összevont dolgozói szám {show_int(wp_total)}",
           f"INGÁZÁS: helyben {show_int(s['same_ksh'])}, más KSH {show_int(s['different_ksh'])}, nem párosítható WP {show_int(s['domestic_missing_wp'])}",
           f"HELYBEN DOLGOZÓK ARÁNYA: {pct:.4f}% (KSH szerint, Budapest kerületek külön)",
           f"POI V1 (csak ellenőrzési összeg): {show_int(poi_total)} rekord; {len(poi_by_ksh)} KSH-területen van POI",
           "", "ELLENŐRZÉSEK:"]
        summaries.extend(f"  {key}: {'OK' if ok else 'REVIEW'}; {detail}" for key,ok,detail in check)
        summaries.extend(["", "CSAK ÉRTELMEZÉSI SEGÉDLET:",
           "- A 144-es lakó-KSH/cél-KSH szerinti különbség nem bizonyít fizikai ingázási távolságot.",
           "- A korábbi OD forrás más generálási szakasz: az eredményeket ne egyenlő nevezőként használd.",
           "- A kanonikus lakásforrást csak explicit megadva vizsgáljuk: nincs automatikus teljes outputs-keresés.",
           "- Ha a helyben dolgozók aránya nem életszerű, az EREDETI munkacél-kiosztás módszerét kell felülvizsgálni, nem POI-t módosítani.",
           "- A 29f csak cím- és KSH-névegyeztetés. Nem módosítja az eredeti 144-es munkacélokat."])
        if hist:
            d=hist[("domestic_workplace_unknown_code","workers")]
            l=hist[("domestic_workplace_unknown_code","same_name")]
            summaries.append(f"KORÁBBI OD: belföldi dolgozók {show_int(d)}, azonos nevű település {show_int(l)} ({100*l/d:.3f}%, ha d>0)" if d else "KORÁBBI OD: nincs belföldi dolgozó")
        for issue, count in issues.most_common():
            summaries.append(f"ELLENŐRZENDŐ: {issue}: {count}")
        (args.out/"07_report_hu_31.txt").write_text("\n".join(summaries)+"\n",encoding="utf-8")
        print("\n".join(summaries[:15]))
        print("Kimenetek:",args.out)
    finally:
        conn.close()
        if not args.keep_sqlite and dbfile.exists():
            dbfile.unlink()


def main():
    p=argparse.ArgumentParser(description="PanSim 31: teljes orszagos commuting és integritási összesítés")
    p.add_argument("--agents",type=Path,default=AGENTS)
    p.add_argument("--workplaces",type=Path,default=WORKPLACES)
    p.add_argument("--pois",type=Path,default=POIS)
    p.add_argument("--official",type=Path,default=OFFICIAL)
    p.add_argument("--dwellings",type=Path,nargs="*",default=[],help="Csak azonos verziójú, KANONIKUS lakásfájlok útvonalai; ne add meg a különböző pilotokat együtt")
    p.add_argument("--historical-od",type=Path,default=None,help="Opcionális korai OD kimenet, más feldolgozási fázisból")
    p.add_argument("--out",type=Path,default=OUT)
    p.add_argument("--min-workers-review",type=int,default=1000)
    p.add_argument("--keep-sqlite",action="store_true")
    run(p.parse_args())

if __name__=="__main__":
    main()
