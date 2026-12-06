# -*- coding: utf-8 -*-
"""
44 - Orszagos PanSim-helyszin KAPCSOLATI adatbazis.
A 43-as agenseket, GHSL-otthonokat, 28-as POI-kat es 30-as
munkahely-proxykat kapcsolja ossze. 40b-s, max. 20 jeloltes
tavolsagfuggo alkalmi valasztas.

FONTOS:
- NEM modositja a 43-as vagy regi bemeneteket.
- Az eredmeny relacios INTEGRACIOS KOZTES FORMATUM, nem futtathato
  PanSim agents.json / locations.json (preCond, state, kapacitas,
  simulatorbeli sulyvalasztas tovabbra is kulon feladat).
- WP_* koordinata NEM igazolt munkahelycim, hanem 30-as POI-proxy.
- Otthon a tenyleges GHSL lakocellakozeppont; a tavolsag legvonalbeli.
Python 3.10+, csak standard library.
"""
from pathlib import Path
from collections import Counter, defaultdict, OrderedDict
import csv
import gzip
import json
import math
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / "outputs/national_agents_commuting_43/01_agents_commuting_calibrated_43.csv.gz"
POIS = ROOT / "outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv"
WORK_BRIDGE = ROOT / "outputs/national_commuting_worksite_bridge_30/01_workplace_poi_bridge_candidates.csv"
TYPES = ROOT / "data/pansim_reference/config/agentTypes_3.json"
OUT = ROOT / "outputs/national_pansim_location_links_44"
TEMP_DB = OUT / "_temporary_ghsl_44.sqlite"

EXPECTED_AGENTS = 9_597_574
EXPECTED_DWELLINGS = 4_008_882
EXPECTED_EMP = 4_594_974
EXPECTED_FOREIGN = 122_581
EXPECTED_SCHOOL = 1_532_584

RADIUS = {5: 5.0, 6: 8.0, 7: 4.0, 8: 5.0, 9: 8.0, 10: 8.0}
DECAY = {5: 1.2, 6: 2.5, 7: 1.0, 8: 1.5, 9: 3.0, 10: 2.5}
HEALTH_RADIUS = {12: 50.0, 14: 30.0}
MAX_OPTIONS = 20
GRID = 0.05
PUBLIC_GRID = 0.01
CLASS_SIZE = 25
CACHE_LIMIT = 70000
SQL_BATCH = 20000

CORE_FIELDS = [
    "agent_id", "pansim_typeID", "dwelling_id", "home_location",
    "home_cell_id", "public_location", "work_location",
    "school_location", "classroom_location", "home_ksh",
    "employment_status", "school_status", "school_role",
    "missing_required_fixed", "location_model_note"
]
PLACE_FIELDS = [
    "ID", "type", "longitude", "latitude", "capacity_proxy",
    "source", "evidence", "settlement_ksh", "parent_id"
]
OPTION_FIELDS = [
    "home_cell_id", "location_type", "rank", "site_id",
    "distance_km", "selection_probability", "selection_model"
]


def rows(path, required=(), zipped=False):
    if not path.is_file():
        raise FileNotFoundError(f"Hianyzo input: {path}")
    opener = gzip.open if zipped else open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = set(required) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name}: hianyzo oszlopok: {sorted(missing)}")
        yield from reader


def num(raw):
    try:
        val = float(str(raw).replace(",", "."))
        return val if math.isfinite(val) else None
    except (ValueError, TypeError):
        return None


def valid(lat, lon):
    return lat is not None and lon is not None and 45 <= lat <= 49 and 16 <= lon <= 23


def ksh(raw):
    s = str(raw or "").strip()
    return str(int(s)) if s.isdigit() else ""


def grid(lat, lon):
    return math.floor(lat / GRID), math.floor(lon / GRID)


def haversine(lat1, lon1, lat2, lon2):
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    h = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1))
         * math.cos(math.radians(lat2))
         * math.sin(dlon / 2) ** 2)
    return 12742.0176 * math.asin(min(1.0, math.sqrt(max(0.0, h))))


def schooling_level(raw):
    s = str(raw or "").strip().casefold()
    if "alapfokú képzésre jár" in s:
        return "PRIMARY"
    if any(w in s for w in (
        "felsőfokú", "felsőoktatási", "mesterképzés",
        "alapképzés", "doktori", "osztatlan"
    )):
        return "UNIVERSITY"
    if any(w in s for w in (
        "érettségit", "érettségire", "középfokú",
        "szakképzés", "szakmai képzés"
    )):
        return "SECONDARY"
    return "UNKNOWN"


def agent_type(row):
    """23b mohacsi szabalyainak orszagos lekepzese.
    Ez viselkedesi MODELL, nem foglalkozasi/statisztikai bizonyitek."""
    age = int(row["exact_age"])
    emp = row["employment_layer_status"].strip()
    school = row["school_attendance_status"].strip()
    level = schooling_level(row["schooling_type"])

    if age <= 2:
        return 1, ""
    if 3 <= age <= 5 and school != "SCHOOL" and emp == "NOT_EMP":
        return 2, "KINDERGARTEN_ASSUMED_BY_AGE"
    if school == "SCHOOL":
        if level == "PRIMARY":
            return 3, ""
        if level == "SECONDARY":
            return 4, ""
        if level == "UNIVERSITY":
            return 5, ""
        return (3 if age <= 14 else 4 if age <= 18 else 5), "SCHOOL_LEVEL_AGE_FALLBACK"
    if emp in {"EMP_DOM", "EMP_FOREIGN"}:
        return 6, "SHIFT_UNKNOWN_STANDARD_ASSUMED"
    return 8, ""


def school_role(tid, school_raw):
    if tid == 2:
        return "KINDERGARTEN"
    if tid == 3:
        return "PRIMARY"
    if tid == 4:
        return "SECONDARY"
    if tid == 5:
        return "UNIVERSITY"
    return ""


def read_config():
    with TYPES.open(encoding="utf-8-sig") as f:
        types = json.load(f)["types"]
    required = {}
    for typ in types:
        required[int(typ["ID"])] = {
            int(event["type"])
            for sc in typ["schedulesUnique"]
            for event in sc.get("schedule", [])
        }
    for tid in (1, 2, 3, 4, 5, 6, 8):
        if tid not in required:
            raise ValueError(f"Hianyzo PanSim agent tipus: {tid}")
    return required


def load_pois(place_writer):
    index = defaultdict(list)
    schools = defaultdict(list)
    poi_ids = set()
    counts = Counter()
    poi_coords = {}

    for p in rows(POIS, ("site_id", "pansim_type", "latitude", "longitude", "roles", "source")):
        sid = p["site_id"].strip()
        if not sid or sid in poi_ids:
            raise ValueError(f"Hibas vagy duplikalt POI-azonosito: {sid}")
        poi_ids.add(sid)
        typ = int(p["pansim_type"])
        lat, lon = num(p["latitude"]), num(p["longitude"])
        if not valid(lat, lon):
            counts["poi_invalid_coords"] += 1
            continue
        role = {x.strip().upper() for x in p["roles"].split("|") if x.strip()}
        source = p["source"].strip()
        info = (sid, lat, lon, p.get("settlement_ksh_code", "").strip(), source)
        poi_coords[sid] = (lat, lon, p.get("settlement_ksh_code", "").strip())
        iy, ix = grid(lat, lon)
        index[(typ, iy, ix)].append(info)

        if typ == 3 and source == "REGISTRY_EDU":
            for r in ("KINDERGARTEN", "PRIMARY", "SECONDARY", "VOCATIONAL"):
                if r in role:
                    key = "SECONDARY" if r == "VOCATIONAL" else r
                    schools[(key, iy, ix)].append(info)
        elif typ == 44:
            schools[("UNIVERSITY", iy, ix)].append(info)

        place_writer.writerow({
            "ID": sid, "type": typ, "longitude": lon, "latitude": lat,
            "capacity_proxy": "", "source": source,
            "evidence": p.get("geo_quality", ""),
            "settlement_ksh": p.get("settlement_ksh_code", ""),
            "parent_id": ""
        })
        counts["pois"] += 1
        counts[f"poi_type_{typ}"] += 1

    return index, schools, poi_coords, counts


def nearby(index, keyfunc, lat, lon, radius, limit):
    y0, x0 = grid(
        lat - radius / 110.0,
        lon - radius / (111.0 * max(0.1, math.cos(math.radians(lat))))
    )
    y1, x1 = grid(
        lat + radius / 110.0,
        lon + radius / (111.0 * max(0.1, math.cos(math.radians(lat))))
    )
    found = []
    for y in range(y0, y1 + 1):
        for x in range(x0, x1 + 1):
            for p in index.get(keyfunc(y, x), ()):
                d = haversine(lat, lon, p[1], p[2])
                if d <= radius + 1e-9:
                    found.append((d, p))
    found.sort(key=lambda x: (x[0], x[1][0]))
    return found[:limit] if limit is not None else found


def nearest_progressive(index, keyfunc, lat, lon, maximum):
    """Szuk korzetbol kezdve keresi a legkozelebbi alkalmas helyet."""
    for radius in (2, 5, 10, 20, 40, 80):
        r = min(radius, maximum)
        hits = nearby(index, keyfunc, lat, lon, r, 1)
        if hits:
            return hits[0][1][0]
        if radius >= maximum:
            break
    return ""


def cached_school(cache, index, cell, role, lat, lon):
    key = (cell, role)
    if key in cache:
        cache.move_to_end(key)
        return cache[key]
    maximum = 80 if role == "UNIVERSITY" else (15 if role == "KINDERGARTEN" else 30)
    answer = nearest_progressive(
        index, lambda y, x: (role, y, x), lat, lon, maximum
    )
    cache[key] = answer
    if len(cache) > CACHE_LIMIT:
        cache.popitem(last=False)
    return answer


def load_homes(conn, place_writer):
    paths = sorted(ROOT.glob("outputs/residence_assignment_*/04_dwelling_residence_cells.csv"))
    if not paths:
        raise FileNotFoundError(
            "Nincs megyenkenti 04_dwelling_residence_cells.csv. "
            "Varhato hely: outputs/residence_assignment_<megye>/"
        )
    if len(paths) != 20:
        raise ValueError(f"20 megyenkenti GHSL-fajl vart; talalt: {len(paths)}. {paths}")

    conn.execute(
        "CREATE TABLE home (dwelling TEXT PRIMARY KEY, ksh TEXT, "
        "cell TEXT, lat REAL, lon REAL)"
    )
    batch = []
    stats = Counter()
    cells = {}  # home_cell_id -> (lat, lon, ksh)
    settlement_codes = set()

    required = ("dwelling_id", "settlement_ksh_code", "cell_id",
                "latitude", "longitude", "dwelling_agent_count")
    for path in paths:
        area_count = 0
        for r in rows(path, required):
            dwelling = r["dwelling_id"].strip()
            code = ksh(r["settlement_ksh_code"])
            cell = r["cell_id"].strip()
            lat, lon = num(r["latitude"]), num(r["longitude"])
            persons = int(r["dwelling_agent_count"])
            if not dwelling or not code or not cell or not valid(lat, lon) or persons < 1:
                raise ValueError(f"GHSL-hiba: {path.name}, {dwelling}")
            previous = cells.setdefault(cell, (lat, lon, code))
            if previous[2] != code or abs(previous[0] - lat) > 1e-6 or abs(previous[1] - lon) > 1e-6:
                raise ValueError(f"Ellentmondo GHSL cell_id: {cell}")

            settlement_codes.add(code)
            batch.append((dwelling, code, cell, lat, lon))
            place_writer.writerow({
                "ID": f"HOME:{dwelling}", "type": 2,
                "longitude": lon, "latitude": lat,
                "capacity_proxy": persons, "source": "GHSL_DWELLING",
                "evidence": "CELL_CENTRE_NOT_ADDRESS",
                "settlement_ksh": code, "parent_id": cell
            })
            stats["dwellings"] += 1
            stats["assigned_residents"] += persons
            area_count += 1
            if len(batch) >= SQL_BATCH:
                conn.executemany("INSERT INTO home VALUES (?,?,?,?,?)", batch)
                conn.commit()
                batch.clear()
        print(f"  GHSL {path.parent.name}: {area_count:,} lakas")
    if batch:
        conn.executemany("INSERT INTO home VALUES (?,?,?,?,?)", batch)
        conn.commit()

    stats["settlements"] = len(settlement_codes)
    if stats["settlements"] != 3177:
        raise ValueError(f"GHSL KSH-darabszam elter: {stats['settlements']}")
    if stats["dwellings"] != EXPECTED_DWELLINGS or stats["assigned_residents"] != EXPECTED_AGENTS:
        raise ValueError(f"GHSL osszegek elternek: {stats}")
    return cells, stats


def load_workplaces(place_writer):
    wp = {}
    counts = Counter()
    for r in rows(WORK_BRIDGE, ("workplace_id", "target_ksh_29f",
                               "proxy_latitude", "proxy_longitude",
                               "evidence_status", "teaor", "workers_29f")):
        wid = r["workplace_id"].strip()
        if not wid.startswith("WP_") or wid in wp:
            raise ValueError(f"Duplikalt / hibas WP: {wid}")
        code = ksh(r["target_ksh_29f"])
        lat = num(r["proxy_latitude"])
        lon = num(r["proxy_longitude"])
        evidence = r["evidence_status"].strip()
        sector = r["teaor"].strip().upper()
        workers = int(r["workers_29f"])
        if not code or not sector or workers < 0:
            raise ValueError(f"Ervenytelen WP meta: {wid}")
        if not valid(lat, lon):
            counts["workplaces_without_coordinates"] += 1
            lat = lon = None
        wp[wid] = (code, lat, lon, sector, evidence)
        place_writer.writerow({
            "ID": "SYNWORK:" + wid, "type": 4,
            "longitude": lon if lon is not None else "",
            "latitude": lat if lat is not None else "",
            "capacity_proxy": workers, "source": "WORKPLACE_29F_WITH_POI_PROXY_30",
            "evidence": evidence, "settlement_ksh": code,
            "parent_id": wid
        })
        counts["workplaces"] += 1
        counts["wp_worker_capacity"] += workers
    return wp, counts


def main():
    for path in (AGENTS, POIS, WORK_BRIDGE, TYPES):
        if not path.is_file():
            raise FileNotFoundError(f"Hianyzo forras: {path}")
    OUT.mkdir(parents=True, exist_ok=True)
    locfile = OUT / "02_location_catalog_44.csv.gz"
    corefile = OUT / "01_agent_core_links_44.csv.gz"
    optsfile = OUT / "03_anchor_poi_options_44.csv.gz"
    reportfile = OUT / "04_report_hu_44.txt"

    for f in (locfile, corefile, optsfile, reportfile, TEMP_DB):
        if f.exists():
            raise FileExistsError(f"Mar letezik a 44-es kimenet: {f}")

    required_types = read_config()
    stats = Counter()
    missing = Counter()
    type_count = Counter()
    core_counts = Counter()

    conn = sqlite3.connect(TEMP_DB)
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA cache_size=-64000")
    finished = False

    try:
        with gzip.open(locfile, "wt", encoding="utf-8-sig", newline="") as fplace:
            writer = csv.DictWriter(fplace, fieldnames=PLACE_FIELDS)
            writer.writeheader()

            print("1/4 - GHSL lakasok (20 megye)...")
            cells, ghsl_stats = load_homes(conn, writer)
            print("  Egyedi GHSL cellak:", f"{len(cells):,}")

            print("2/4 - POI-k es munkahely-proxyk...")
            poi_index, school_index, poi_coords, poi_stats = load_pois(writer)
            wp, wp_stats = load_workplaces(writer)
            print(f"  POI: {poi_stats['pois']:,}; WP: {wp_stats['workplaces']:,}")

            print("3/4 - A 43-as agensek helyszinkapcsolatai...")
            school_cache = OrderedDict()
            classroom_n = Counter()
            public_seen = set()
            anchors = {}  # cell -> required optional types bitmask

            required = (
                "agent_id", "dwelling_id", "settlement_ksh_code", "exact_age",
                "employment_layer_status", "school_attendance_status",
                "schooling_type", "workplace_id"
            )

            with gzip.open(corefile, "wt", encoding="utf-8-sig", newline="") as fout:
                core_writer = csv.DictWriter(fout, fieldnames=CORE_FIELDS)
                core_writer.writeheader()

                for row in rows(AGENTS, required, zipped=True):
                    stats["agents"] += 1
                    status = row["employment_layer_status"].strip()
                    stats[f"emp_{status}"] += 1
                    if row["school_attendance_status"].strip() == "SCHOOL":
                        stats["school_enrolled"] += 1

                    aid = row["agent_id"].strip()
                    dw = row["dwelling_id"].strip()
                    home = conn.execute(
                        "SELECT ksh,cell,lat,lon FROM home WHERE dwelling=?", (dw,)
                    ).fetchone()
                    if home is None:
                        raise ValueError(f"Hianyzo GHSL-otthon: {aid} / {dw}")
                    code, cell, lat, lon = home
                    if code != ksh(row["settlement_ksh_code"]):
                        raise ValueError(f"GHSL lakhely KSH elteres: {aid}")

                    tid, note = agent_type(row)
                    if tid not in required_types:
                        raise ValueError(f"Ismeretlen PanSim tipus: {tid}")
                    type_count[tid] += 1
                    need = required_types[tid]
                    absent = []

                    public_id = ""
                    if 1 in need:
                        yy = math.floor(lat / PUBLIC_GRID)
                        xx = math.floor(lon / PUBLIC_GRID)
                        public_id = f"PUBLIC:{code}:{yy}:{xx}"
                        if public_id not in public_seen:
                            public_seen.add(public_id)
                            writer.writerow({
                                "ID": public_id, "type": 1,
                                "longitude": round((xx + 0.5) * PUBLIC_GRID, 6),
                                "latitude": round((yy + 0.5) * PUBLIC_GRID, 6),
                                "capacity_proxy": "",
                                "source": "SYNTHETIC_1KM_PUBLIC_GRID",
                                "evidence": "MODEL_NOT_REAL_OSM_PUBLIC_SPACE",
                                "settlement_ksh": code, "parent_id": ""
                            })

                    workplace = ""
                    wid = row["workplace_id"].strip()
                    if status == "EMP_DOM":
                        info = wp.get(wid)
                        if info is None:
                            raise ValueError(f"43-as dolgozo WP hianyzik a 30-asbol: {aid}, {wid}")
                        workplace = "SYNWORK:" + wid
                        if info[1] is None:
                            missing["worker_proxy_missing_coordinates"] += 1
                    elif status == "EMP_FOREIGN" and 4 in need:
                        absent.append("4:FOREIGN_WORKPLACE_NOT_SPATIALLY_MODELED")

                    role = school_role(tid, row["schooling_type"])
                    school_id = classroom_id = ""
                    if 3 in need or 44 in need:
                        if not role:
                            absent.append("SCHOOL_ROLE_UNDETERMINED")
                        else:
                            school_id = cached_school(school_cache, school_index, cell, role, lat, lon)
                            if not school_id:
                                absent.append(f"{44 if tid == 5 else 3}:NO_SCHOOL_POI_WITHIN_RADIUS")
                            elif 33 in need:
                                # Nincs valodi osztalybeosztas: 25 fos becsult csoport.
                                age = int(row["exact_age"])
                                grade = min(20, max(0, age - (6 if tid == 3 else 14)))
                                groupkey = (school_id, grade)
                                index = classroom_n[groupkey] // CLASS_SIZE + 1
                                classroom_n[groupkey] += 1
                                classroom_id = f"CLASS:{school_id}:{grade}:{index}"
                                if classroom_n[groupkey] % CLASS_SIZE == 1:
                                    # A tanterem az iskola fizikai pontjan van.
                                    slat, slon, sksh = poi_coords[school_id]
                                    writer.writerow({
                                        "ID": classroom_id, "type": 33,
                                        "longitude": slon, "latitude": slat,
                                        "capacity_proxy": CLASS_SIZE,
                                        "source": "SYNTHETIC_CLASSROOM",
                                        "evidence": "GROUPING_NOT_REAL_CLASS_ASSIGNMENT",
                                        "settlement_ksh": sksh, "parent_id": school_id
                                    })

                    if 4 in need and status != "EMP_DOM":
                        if not any(x.startswith("4:") for x in absent):
                            absent.append("4:NO_DOMESTIC_WORKPLACE")
                    if 4 in need and status == "EMP_DOM" and not workplace:
                        absent.append("4:MISSING_WORKPLACE")

                    if absent:
                        core_counts["agents_with_missing_fixed"] += 1
                        for reason in absent:
                            missing[reason] += 1

                    # A lakocella szintu POI-valasztas csak azokhoz
                    # a tipuskategoriakhoz keszul, melyek a rutinban szerepelnek.
                    optional = need & (set(RADIUS) | set(HEALTH_RADIUS))
                    mask = anchors.get(cell, 0)
                    for typ in optional:
                        mask |= 1 << typ
                        core_counts[f"need_type_{typ}"] += 1
                    anchors[cell] = mask

                    core_writer.writerow({
                        "agent_id": aid, "pansim_typeID": tid,
                        "dwelling_id": dw, "home_location": "HOME:" + dw,
                        "home_cell_id": cell, "public_location": public_id,
                        "work_location": workplace, "school_location": school_id,
                        "classroom_location": classroom_id, "home_ksh": code,
                        "employment_status": status,
                        "school_status": row["school_attendance_status"],
                        "school_role": role,
                        "missing_required_fixed": "|".join(absent),
                        "location_model_note": note
                    })
                    if stats["agents"] % 1_000_000 == 0:
                        print(f"  Agensek: {stats['agents']:,} / {EXPECTED_AGENTS:,}")

            del wp
            del school_cache

        if (
            stats["agents"] != EXPECTED_AGENTS
            or stats["emp_EMP_DOM"] != EXPECTED_EMP
            or stats["emp_EMP_FOREIGN"] != EXPECTED_FOREIGN
            or stats["school_enrolled"] != EXPECTED_SCHOOL
        ):
            raise ValueError(f"43-as orszagos foosszegek elternek: {stats}")

        print("4/4 - GHSL-cellankenti sulyozott POI-opciok...")
        opt_count = Counter()
        with gzip.open(optsfile, "wt", encoding="utf-8-sig", newline="") as fout:
            w = csv.DictWriter(fout, fieldnames=OPTION_FIELDS)
            w.writeheader()

            for n, (cell, mask) in enumerate(anchors.items(), 1):
                lat, lon, _ = cells[cell]
                for typ in sorted(set(RADIUS) | set(HEALTH_RADIUS)):
                    if not (mask & (1 << typ)):
                        continue
                    radius = RADIUS.get(typ, HEALTH_RADIUS.get(typ))
                    limit = MAX_OPTIONS if typ in RADIUS else 1
                    hits = nearby(
                        poi_index, lambda y, x, t=typ: (t, y, x),
                        lat, lon, radius, limit
                    )
                    opt_count[f"requests_type_{typ}"] += 1
                    if not hits:
                        opt_count[f"missing_anchor_type_{typ}"] += 1
                        continue

                    if typ in RADIUS:
                        d0 = DECAY[typ]
                        vals = [math.exp(-(dist - hits[0][0]) / d0) for dist, _ in hits]
                        total_w = math.fsum(vals)
                        probabilities = [v / total_w for v in vals]
                        method = "EXP_DECAY_NEAREST_20"
                    else:
                        probabilities = [1.0]
                        method = "NEAREST_HEALTH_POI"

                    if abs(math.fsum(probabilities) - 1.0) > 1e-10:
                        raise RuntimeError(f"Probability sum != 1: {cell} {typ}")
                    if any(hits[i][0] > radius + 1e-9 for i in range(len(hits))):
                        raise RuntimeError("Outside radius")
                    for rank, ((dist, info), p) in enumerate(zip(hits, probabilities), 1):
                        w.writerow({
                            "home_cell_id": cell, "location_type": typ,
                            "rank": rank, "site_id": info[0],
                            "distance_km": f"{dist:.5f}",
                            "selection_probability": f"{p:.12f}",
                            "selection_model": method
                        })
                        opt_count["rows"] += 1
                    opt_count["covered_cell_type_groups"] += 1

                if n % 20000 == 0:
                    print(f"  GHSL cellak: {n:,} / {len(anchors):,}; opciok: {opt_count['rows']:,}")

        report = [
            "44 - ORSZAGOS PANSIM HELYSZINKAPCSOLATI ELOKESZITES",
            "",
            f"Agensek: {stats['agents']:,}",
            f"Belfoldi dolgozok: {stats['emp_EMP_DOM']:,}",
            f"Kulfoldi dolgozok: {stats['emp_EMP_FOREIGN']:,}",
            f"Nem foglalkoztatottak: {stats['emp_NOT_EMP']:,}",
            f"Iskolaba jarok: {stats['school_enrolled']:,}",
            f"Lakasok / GHSL otthonok: {ghsl_stats['dwellings']:,}",
            f"Lakott KSH-teruletek: {ghsl_stats['settlements']:,}",
            f"Egyedi GHSL cellak: {len(cells):,}",
            f"POI-k: {poi_stats['pois']:,}",
            f"WP munkahelyek: {wp_stats['workplaces']:,}",
            f"Koordinata nelkuli WP-proxyk: {wp_stats['workplaces_without_coordinates']:,}",
            f"Szintetikus kozteruleti cellak: {len(public_seen):,}",
            f"Szintetikus osztalycsoportok: {sum((n + CLASS_SIZE - 1) // CLASS_SIZE for n in classroom_n.values()):,}",
            f"POI opciosorok: {opt_count['rows']:,}",
            f"Lefedett GHSL-cella/tipus igenyek: {opt_count['covered_cell_type_groups']:,}",
            f"Agensek hianyzo fix PanSim-helyszinnel: {core_counts['agents_with_missing_fixed']:,}",
            "",
            "PANSIM AGENT TIPUSOK:"
        ]
        for tid, count in sorted(type_count.items()):
            report.append(f"  {tid}: {count:,}")
        report += ["", "HANYOK / ELLENORZENDO:"]
        for reason, count in sorted(missing.items()):
            report.append(f"  {reason}: {count:,}")
        for key, count in sorted(opt_count.items()):
            if key.startswith("missing_anchor_type_"):
                report.append(f"  {key}: {count:,}")
        report += [
            "",
            "KORLATOK / MODELLFELTEVESEK:",
            "- A 43-as es az eredeti forrasok valtozatlanok.",
            "- POI-valasztas GHSL-cellankent; egy cella lakoinal azonos a suly.",
            "- A 20 legkozelebbi, sugaron beluli POI kerul megorzesre.",
            "- Az egeszsegugyi 12/14 tipus a legkozelebbi intezmenyt kapja.",
            "- Iskola a legkozelebbi megfelelo REGISTRY_EDU helyszin;",
            "  az egyetemi 44-es OSM-adatokbol jon.",
            "- Az iskolai osztalybeosztas 25 fos SZINTETIKUS csoport.",
            "- Kozteruletek 0.01 fokos modellezett teruletcellak.",
            "- WP_* koordinata a 30-as azonos KSH-s proxyja, NEM cegcim.",
            "- A sulyok nem reszei az eredeti PanSim agents.json semanak.",
            "- A preCond/status mapping es kapacitas/riziko kalibracio",
            "  valamint PanSim runtime sulyvalasztas meg hianyzik.",
            "- Ez validalhato nemzeti HELYSZINKAPCSOLATI KOZTES ADAT,",
            "  nem befejezett, futtathato jarvanyszimulacio."
        ]
        reportfile.write_text("\n".join(report) + "\n", encoding="utf-8")
        print("\n" + "\n".join(report))
        finished = True

    finally:
        conn.close()
        if TEMP_DB.exists():
            TEMP_DB.unlink()
        for suffix in ("-journal", "-wal", "-shm"):
            path = Path(str(TEMP_DB) + suffix)
            if path.exists():
                path.unlink()
        if not finished:
            for path in (locfile, corefile, optsfile, reportfile):
                path.unlink(missing_ok=True)
            print("44-es hiba: a reszleges kimenetek torolve, bemenetek megmaradtak.")

    print("\nKESZ:", OUT)


if __name__ == "__main__":
    main()
