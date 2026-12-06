"""23c - Mohács célzott adat-eredet és intézmény/OSM ellenőrzés.

Csak olvasás; a 22/23/23b bemeneteit NEM módosítja.
Standard library only. Python 3.10+.

Jelentés:
 - A 65+ tanulók rekordjainak összevetése korábbi, azonos agent_id-t tartalmazó CSV-kkel.
 - A korábbi generálás lehetséges kódrészleteinek megtalálása (nem bizonyított eredet).
 - KIR/SZIR/bölcsőde és NEAK rekordok cím-, koordináta- és OSM-jelölt ellenőrzése.
 - A legközelebbi OSM-objektum NEM bizonyítja az intézményazonosságot.
 - A CSV-adatokból épületszárny/épületazonosság NEM dönthető el.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import unicodedata
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

# === FELHASZNÁLÓI BEÁLLÍTÁSOK ===
ROOT = Path(__file__).resolve().parents[1]  # script a projekt scripts/ könyvtárában
SETTLEMENT = "mohacs"
SETTLEMENT_NAME = "Mohács"
SETTLEMENT_KSH = "23959"
MIN_SENIOR_AGE = 65

# A letöltött ZIP-et beteheted például ide: data/reference/hungary_sites_v2.zip
ZIP_CANDIDATES = [
    ROOT / "data" / "reference" / "hungary_sites_v2.zip",
    ROOT / "data" / "pansim_reference" / "hungary_sites_v2.zip",
    ROOT / "data" / "hungary_sites_v2.zip",
    Path.home() / "Downloads" / "hungary_sites_v2.zip",
]

# A korábbi populációgenerálás kimenetei. Eltérő könyvtár esetén itt bővítheted.
TRACE_ROOTS = [
    ROOT.parent / "pansim_population_project" / "outputs",
    ROOT.parent / "pansim_population_project" / "data",
    ROOT / "outputs",
]
EXTRA_TRACE_FILES = []  # pl. [Path(r"C:\\...\\previous_agent_stage.csv")]
TRACE_CSV_MAX_MIB = 400     # ennél nagyobb köztes CSV-t nem olvas be automatikusan
TRACE_LARGE_CSVS = False    # True: nagyon nagy CSV-ket is végigolvashat
MAX_CANDIDATE_FILES = 20    # korlátozás a hosszú, soklépcsős projektekhez
MAX_INSPECTED_FILES = 1800
MAX_SOURCE_CODE_HITS = 150

OUT = ROOT / "outputs" / "mohacs_pansim_manual_audit_23c"
AGENTS = ROOT / "outputs" / "mohacs_pansim_agent_types_23b" / "01_refined_agent_type_candidates.csv"
POIS = ROOT / "outputs" / "mohacs_pansim_pilot_22" / "02_mohacs_pois.csv"

csv.field_size_limit(min(2**31 - 1, 128 * 1024 * 1024))


def canon(v):
    s = unicodedata.normalize("NFKD", str(v or ""))
    return "".join(c for c in s if not unicodedata.combining(c)).casefold().strip()


def as_float(v):
    try:
        return float(str(v).replace(",", "."))
    except (ValueError, TypeError):
        return None


def as_int(v):
    try:
        return int(float(str(v).replace(",", ".")))
    except (ValueError, TypeError):
        return None


def open_csv(path):
    """A magyar mezőértékeket nem fordítjuk vagy írjuk felül."""
    f = path.open("r", encoding="utf-8-sig", errors="replace", newline="")
    return f, csv.DictReader(f, delimiter=";" if header_delim(path) == ";" else ",")


def header_delim(path):
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
        first = f.readline()
    return ";" if first.count(";") > first.count(",") else ","


def write_csv(name, rows, columns):
    p = OUT / name
    with p.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print("  -", p.name, ":", len(rows), "sor")


def dist_m(lat1, lon1, lat2, lon2):
    if any(x is None for x in (lat1, lon1, lat2, lon2)):
        return None
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 6371000 * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0,1-a)))


def lat_lon(r):
    return as_float(r.get("lat") or r.get("latitude")), as_float(r.get("lon") or r.get("longitude"))


def normalize_address(s):
    t = canon(s)
    t = re.sub(r"\b(u\.|u|utca)\b", "utca", t)
    t = re.sub(r"\b(ter|ter\.)\b", "ter", t)
    t = re.sub(r"[^a-z0-9/]+", " ", t)
    return " ".join(t.split())


def check_input_paths():
    missing = [str(x) for x in [AGENTS, POIS] if not x.is_file()]
    if missing:
        raise FileNotFoundError("Hiányzó bemeneti fájlok:\n" + "\n".join(missing)
                            + "\nA 22-es és 23b script kimeneteinek útvonalát ellenőrizd.")


def load_seniors():
    f, reader = open_csv(AGENTS)
    try:
        if not {"agent_id", "exact_age", "school_attendance_status"}.issubset(reader.fieldnames or []):
            raise ValueError("23b ágens CSV: a szükséges oszlopok hiányoznak")
        rows = [dict(r) for r in reader
                if (as_int(r.get("exact_age")) or 0) >= MIN_SENIOR_AGE
                and (canon(r.get("school_attendance_status")) == "school"
                     or canon(r.get("currently_enrolled_in_school_data")) == "yes")]
    finally:
        f.close()
    rows.sort(key=lambda r: (-int(r["exact_age"]), r["agent_id"]))
    return rows


def trace_candidates():
    """Csak a fejlécet nézi először. Nincs 9 GB-os fájl beolvasása vakon."""
    found, seen, headers = [], set(), []
    def add(p):
        try:
            p = Path(p)
            key = str(p.resolve()).casefold()
            if key in seen or not p.is_file() or p.suffix.lower() != ".csv":
                return
            seen.add(key)
            if p.resolve() in (AGENTS.resolve(), POIS.resolve()):
                return
            f, r = open_csv(p)
            try:
                fields = r.fieldnames or []
            finally:
                f.close()
            idcol = next((n for n in fields if canon(n) in {"agent_id", "person_id", "agentid"}), "")
            edu_fields = [n for n in fields if any(x in canon(n) for x in
                          ["school", "education", "iskol", "tanul", "activity_status", "economic_activity"])]
            if idcol and edu_fields:
                size = p.stat().st_size
                automatic = TRACE_LARGE_CSVS or size <= TRACE_CSV_MAX_MIB * 1024**2
                found.append((p,size,idcol,edu_fields,automatic))
                headers.append({"file":str(p),"size_mib":round(size/1024**2,1),
                                "id_column":idcol,"education_columns":" | ".join(edu_fields),
                                "status":"ELIGIBLE" if automatic else "TOO_LARGE_SKIPPED",
                                "note":"Korábbi időpont/sorrend NEM bizonyított a fájlnévből"})
        except (OSError, UnicodeError, csv.Error):
            return
    for p in EXTRA_TRACE_FILES:
        add(Path(p))
    n = 0
    for d in TRACE_ROOTS:
        if not d.is_dir():
            continue
        for p in d.rglob("*.csv"):
            if n >= MAX_INSPECTED_FILES:
                break
            # a 22/23/23b/23c kimenetek önmagukból nem igazolhatják az eredetet
            if any(x in str(p).lower() for x in ["_pilot_22", "_agent_types_23", "_manual_audit_23c"]):
                continue
            n += 1
            add(p)
    found.sort(key=lambda row: (not row[4], row[1], str(row[0])))
    eligible = [r for r in found if r[4]]
    selected = eligible[:MAX_CANDIDATE_FILES]
    selected_keys = {str(x[0]) for x in selected}
    for r in headers:
        if r["status"] == "ELIGIBLE" and r["file"] not in selected_keys:
            r["status"] = "ELIGIBLE_NOT_SELECTED_LIMIT"
    return selected, headers, n


def stage_matches(seniors, selected, headers):
    ids = {r["agent_id"] for r in seniors}
    final = {r["agent_id"]:r for r in seniors}
    out = []
    log = {h["file"]:h for h in headers}
    columns = ["agent_id","source_file","source_age","source_school_attendance",
               "source_schooling_type","source_education_fields","current_age",
               "current_school_attendance","current_schooling_type","comparison","interpretation"]
    for p,_,idcol,fields,_ in selected:
        matches, duplicated = 0, 0
        seen = set()
        try:
            f, reader = open_csv(p)
            try:
                for r in reader:
                    k = r.get(idcol, "")
                    if k not in ids:
                        continue
                    if k in seen:
                        duplicated += 1
                    seen.add(k)
                    matches += 1
                    cur = final[k]
                    school = next((r.get(x, "") for x in r if canon(x) == "school_attendance_status"), "")
                    schooling = next((r.get(x, "") for x in r if canon(x) == "schooling_type"), "")
                    edu = " | ".join(f"{x}={r.get(x, '')}" for x in fields)
                    comparison = "NOT_DIRECTLY_COMPARABLE"
                    if school and schooling:
                        comparison = ("SAME_SCHOOL_STATUS" if school == cur.get("school_attendance_status")
                                     and schooling == cur.get("schooling_type") else "DIFFERENT_SCHOOL_STATUS")
                    elif school:
                        comparison = "SAME_ATTENDANCE" if school == cur.get("school_attendance_status") else "DIFFERENT_ATTENDANCE"
                    out.append({"agent_id":k,"source_file":str(p),
                                "source_age":next((r.get(x,"") for x in r if canon(x) == "exact_age"),""),
                                "source_school_attendance":school,"source_schooling_type":schooling,
                                "source_education_fields":edu[:2500],"current_age":cur.get("exact_age",""),
                                "current_school_attendance":cur.get("school_attendance_status",""),
                                "current_schooling_type":cur.get("schooling_type",""),
                                "comparison":comparison,
                                "interpretation":"Azonos agent_id; a generálási eredet/időbeli sorrend NEM igazolt"})
            finally:
                f.close()
            log[str(p)]["status"] = f"SCANNED_{matches}_MATCHES_{duplicated}_DUPLICATE_IDS"
        except (OSError,UnicodeError,csv.Error) as e:
            log[str(p)]["status"] = "ERROR"
            log[str(p)]["note"] = repr(e)[:300]
    out.sort(key=lambda r: (r["agent_id"],r["source_file"]))
    return out, columns


def code_search():
    """Lehetséges forráskód-nyomok .py és .ipynb fájlokból; csak jelöltek."""
    project = ROOT.parent / "pansim_population_project"
    folders = [project / "scripts", project / "src", project / "notebooks", ROOT / "scripts"]
    paths = []
    for folder in folders:
        if folder.is_dir():
            paths.extend(folder.rglob("*.py"))
            paths.extend(folder.rglob("*.ipynb"))
    if project.is_dir():
        paths.extend(project.glob("*.py"))
        paths.extend(project.glob("*.ipynb"))
    pats = ["schooling_type", "school_attendance_status", "economic_activity_status_calibrated",
            "education_level_calibrated", "activity_education", "tanulo", "óvoda"]
    patterns = [canon(x) for x in pats]
    hits=[]
    for p in dict.fromkeys(paths):
        if len(hits) >= MAX_SOURCE_CODE_HITS:break
        if p.name == Path(__file__).name:continue
        try:
            if p.stat().st_size > 3_000_000:continue
            if p.suffix == ".ipynb":
                notebook=json.loads(p.read_text(encoding="utf-8",errors="replace"))
                source_lines=[]
                for ci,cell in enumerate(notebook.get("cells",[]),1):
                    if cell.get("cell_type") == "code":
                        for li,line in enumerate("".join(cell.get("source",[])).splitlines(),1):
                            source_lines.append((f"cell {ci} line {li}",line))
            else:
                with p.open("r",encoding="utf-8",errors="replace") as f:
                    source_lines=[(str(li),line) for li,line in enumerate(f,1)]
            for location,line in source_lines:
                if any(key in canon(line) for key in patterns):
                    hits.append({"source_file":str(p),"line":location,"snippet":line.strip()[:280],
                                 "note":"Lehetséges kódhely; ez NEM bizonyítottan az adott ágensek eredete"})
                    if len(hits) >= MAX_SOURCE_CODE_HITS:break
        except (OSError,ValueError,TypeError):pass
    return hits


def zip_source():
    return next((p for p in ZIP_CANDIDATES if p.is_file()),None)


def zipped_rows(z, exact_suffix, settlement=SETTLEMENT_NAME):
    members = [s for s in z.namelist() if s.endswith(exact_suffix)]
    if not members:
        return []
    with z.open(members[0]) as stream:
        text = io.TextIOWrapper(stream, encoding="utf-8-sig", newline="")
        reader = csv.DictReader(text)
        return [r for r in reader if canon(r.get("telepules") or r.get("Működési hely település")) == canon(settlement)]


def load_pois():
    f,r = open_csv(POIS)
    try:
        pois=[]
        for x in r:
            p=dict(x)
            p["_lat"],p["_lon"] = lat_lon(x)
            try:p["_tags"] = json.loads(x.get("osm_tags_json", "{}") or "{}")
            except (ValueError,TypeError):p["_tags"]={}
            pois.append(p)
        return pois
    finally:f.close()


def osm_link(pid):
    clean=str(pid or "").removeprefix("POI:")
    return "https://www.openstreetmap.org/"+clean if re.fullmatch(r"(node|way|relation)/\d+",clean) else ""


def osm_candidates(lat,lon,pois,kinds,max_n=3):
    opts=[]
    for p in pois:
        tag = p["_tags"]
        category = str(p.get("primary_pansim_category", ""))
        val = canon(" ".join(str(tag.get(x, "")) for x in kinds))
        if any(x == "education" for x in kinds):
            eligible = category in ("3","33","44") or "school" in val or "kindergarten" in val
        else:
            eligible = (category in ("12","14") or
                        any(w in val for w in ["doctor","clinic","hospital","dentist","healthcare","pharmacy"]))
        if not eligible:continue
        d=dist_m(lat,lon,p["_lat"],p["_lon"])
        if d is not None:opts.append((d,p))
    opts.sort(key=lambda t:t[0])
    return opts[:max_n]


def match_evidence(lat,lon,pois,kinds,name=""):
    found=osm_candidates(lat,lon,pois,kinds,3)
    result=[]
    for rank,(d,p) in enumerate(found,1):
        result.append({"rank":rank,"distance_m":round(d,1),"poi_id":p.get("pansim_location_id") or p.get("poi_id"),
                       "poi_name":p.get("name", ""), "poi_type":p.get("primary_pansim_category", ""),
                       "osm_amenity":p.get("osm_amenity", ""),"osm_link":osm_link(p.get("poi_id","")),
                       "evidence":"DISTANCE_ONLY_NOT_IDENTITY"})
    return result


def school_sites(z,pois):
    out=[]
    patterns = [
      ("KIR2025","kir_felhelyek_master_2025_geokodolt.csv","felhely_id","felhely_nev","cim"),
      ("SZIR2025","szir_szakkepzo_felhelyek_2025_geokodolt.csv","felhely_id","Működési hely megnevezése","Működési hely pontos címe"),
      ("SZAP2026","szap_bolcsodek_2026_geokodolt.csv","szolgaltato_azon","telephely_nev","telephely_cim"),
    ]
    for source,fname,id_col,name_col,adr_col in patterns:
        for rec in zipped_rows(z,fname):
            lat,lon=lat_lon(rec)
            matches=match_evidence(lat,lon,pois,["amenity","building","education"])
            for m in matches or [{}]:
                out.append({"source":source,"source_id":rec.get(id_col,""),
                            "name":rec.get(name_col, ""),"address":rec.get(adr_col, ""),
                            "geo_quality":rec.get("geo_szint",""),"lat":lat,"lon":lon,
                            "has_kindergarten":rec.get("van_ovoda",""),"has_primary_school":rec.get("van_alt_isk",""),
                            "has_high_school":rec.get("van_gimn",""),
                            "registered_children_kindergarten":rec.get("letszam_Óvoda",""),
                            "candidate_rank":m.get("rank",""),"candidate_osm_id":m.get("poi_id",""),
                            "candidate_osm_name":m.get("poi_name",""),"candidate_dist_m":m.get("distance_m",""),
                            "osm_link":m.get("osm_link",""),
                            "status":"MANUAL_CHECK_BUILDING_ADDRESS_AND_FUNCTION"})
    return out


def health_sites(z,pois):
    specs=[
      ("NEAK_GP","neak_haziorvosi_szolgalatok_202610_geokodolt.csv","szolgaltato"),
      ("NEAK_DENTIST","neak_fogorvosi_rendelok_202610_geokodolt.csv","Szolgáltató neve"),
      ("NEAK_OUTPATIENT","neak_jarobeteg_rendelok_202610_geokodolt.csv","Járóbeteg-szakellátó intézmény neve"),
      ("NEAK_INPATIENT","neak_fekvobeteg_osztalyok_202610_geokodolt.csv","Fekvőbeteg-szakellátó intézmény neve"),
    ]
    grouped={}
    for source,fname,orgcol in specs:
        for r in zipped_rows(z,fname):
            addr=r.get("cim","")
            key=normalize_address(addr)
            if not key:key="UNKNOWN_ADDRESS_"+str(len(grouped))
            if key not in grouped:
                grouped[key]={"normalized_address":key,"display_addresses":Counter(),"types":Counter(),
                              "organisations":Counter(),"geocoding":Counter(),"points":[],"n":0}
            g=grouped[key]
            g["n"]+=1;g["types"][source]+=1;g["display_addresses"][addr]+=1
            g["organisations"][r.get(orgcol, "")]+=1
            g["geocoding"][r.get("geo_szint", "")]+=1
            la,lo=lat_lon(r)
            if la is not None and lo is not None:g["points"].append((la,lo))
    rows=[]
    for addr,g in sorted(grouped.items()):
        points=g["points"]
        lat=sum(p[0] for p in points)/len(points) if points else None
        lon=sum(p[1] for p in points)/len(points) if points else None
        matches=match_evidence(lat,lon,pois,["amenity","healthcare","building"])
        for m in matches or [{}]:
            typecounts=" | ".join(f"{k}={v}" for k,v in sorted(g["types"].items()))
            rows.append({"normalized_address":addr,"example_address":g["display_addresses"].most_common(1)[0][0],
                         "official_service_rows":g["n"],"source_types":typecounts,
                         "distinct_organisations":len([k for k in g["organisations"] if k]),
                         "geocoding_levels":" | ".join(f"{k}:{v}" for k,v in g["geocoding"].items()),
                         "lat":lat,"lon":lon,"candidate_rank":m.get("rank", ""),
                         "candidate_osm_id":m.get("poi_id",""),"candidate_osm_name":m.get("poi_name",""),
                         "candidate_osm_amenity":m.get("osm_amenity",""),
                         "candidate_dist_m":m.get("distance_m",""),"osm_link":m.get("osm_link",""),
                         "status":"CANNOT_INFER_DISTINCT_BUILDINGS_OR_WINGS_FROM_SERVICE_ROWS"})
    return rows,grouped


def near_duplicate_pois(pois):
    """Közeli POI-párok: potenciális több címkézés, nem bizonyított duplikáció."""
    out=[]
    for i,a in enumerate(pois):
        if a["_lat"] is None or a["_lon"] is None:continue
        for b in pois[i+1:]:
            if b["_lat"] is None or b["_lon"] is None:continue
            d=dist_m(a["_lat"],a["_lon"],b["_lat"],b["_lon"])
            if d is None or d > 25:continue
            out.append({"poi_a":a.get("pansim_location_id"),"poi_a_name":a.get("name"),
                        "poi_a_type":a.get("primary_pansim_category"),"osm_url_a":osm_link(a.get("poi_id")),
                        "poi_b":b.get("pansim_location_id"),"poi_b_name":b.get("name"),
                        "poi_b_type":b.get("primary_pansim_category"),"osm_url_b":osm_link(b.get("poi_id")),
                        "distance_m":round(d,1),"note":"25m-en belul; NEM automatikus osszevonas"})
    return sorted(out,key=lambda r:r["distance_m"])


def main():
    print("23c - Mohácsi anomáliák, adateredet, KIR/NEAK–OSM ellenőrzés")
    check_input_paths();OUT.mkdir(parents=True,exist_ok=True)
    seniors=load_seniors();pois=load_pois()
    print(f"Idős tanulók: {len(seniors)} | helyi POI-k: {len(pois)}")
    senior_cols=["agent_id","exact_age","sex","school_attendance_status","schooling_type",
                 "employment_layer_status","economic_activity_status_calibrated","workplace_id",
                 "pansim_typeID_23b","review_flags_23b"]
    write_csv("01_senior_students_current.csv",seniors,senior_cols)
    print("Régi generálási fájlok: fejlécellenőrzés...")
    selected,header_rows,inspected=trace_candidates()
    print(f"Megvizsgált CSV-fejlécek: {inspected}; teljesen olvasható jelöltek: {len(selected)}")
    stages,cols=stage_matches(seniors,selected,header_rows)
    write_csv("02_candidate_generation_files.csv",header_rows,
              ["file","size_mib","id_column","education_columns","status","note"])
    write_csv("03_senior_student_stage_evidence.csv",stages,cols)
    codehits=code_search()
    write_csv("04_possible_source_code_locations.csv",codehits,["source_file","line","snippet","note"])
    zfile=zip_source()
    schoolrows=[];healthrows=[];groups={}
    if zfile:
        print("Intézményi referencia:",zfile)
        with zipfile.ZipFile(zfile) as z:
            schoolrows=school_sites(z,pois)
            healthrows,groups=health_sites(z,pois)
    else:
        print("Nem találom a hungary_sites_v2.zip fájlt: intézményi táblák üresek lesznek.")
    write_csv("05_education_sites_osm_review.csv",schoolrows,
              ["source","source_id","name","address","geo_quality","lat","lon","has_kindergarten",
               "has_primary_school","has_high_school","registered_children_kindergarten",
               "candidate_rank","candidate_osm_id","candidate_osm_name","candidate_dist_m","osm_link","status"])
    write_csv("06_healthcare_address_osm_review.csv",healthrows,
              ["normalized_address","example_address","official_service_rows","source_types",
               "distinct_organisations","geocoding_levels","lat","lon","candidate_rank",
               "candidate_osm_id","candidate_osm_name","candidate_osm_amenity",
               "candidate_dist_m","osm_link","status"])
    close=near_duplicate_pois(pois)
    write_csv("07_close_osm_poi_pairs_to_check.csv",close,
              ["poi_a","poi_a_name","poi_a_type","osm_url_a","poi_b","poi_b_name",
               "poi_b_type","osm_url_b","distance_m","note"])
    matched_ids={r["agent_id"] for r in stages}
    changes=[r for r in stages if r["comparison"].startswith("DIFFERENT")]
    report=[
      "23c - MOHÁCS ELLENŐRZÉS (NEM ADATMÓDOSÍTÁS)",
      f"Idős (>= {MIN_SENIOR_AGE}) tanulók: {len(seniors)}",
      f"Korábbi fájlokban azonos agent_id alapján megtalált személyek: {len(matched_ids)} / {len(seniors)}",
      f"Eltérő iskolai státusz egy korábbi fájlban: {len(changes)} sor (nem feltétlen különböző ember)",
      f"Fejléceiben megvizsgált CSV-k: {inspected}; beolvasott jelöltfájlok: {len(selected)}",
      f"Talált potenciális generálási kódhelyek: {len(codehits)}",
      f"Intézményi ZIP: {zfile if zfile else 'NINCS - másold a ZIP-et data/reference alá'}",
      f"KIR/SZIR/bölcsőde–OSM ellenőrző sorok: {len(schoolrows)} (1 intézményhez több jelölt tartozhat)",
      f"NEAK helyszíncím-csoportok: {len(groups)} (egy címen több ellátási rekord lehet)",
      f"NEAK–OSM ellenőrző sorok: {len(healthrows)} (címcsoportonként több jelölt)",
      f"25 méternél közelebbi OSM POI párok: {len(close)} (nem feltétlen duplikátum)",
      "",
      "KORLÁTOK:",
      "- Az agent_id egyezése adatfolytonossági támpont, de NEM bizonyít generálási sorrendet vagy eredetet.",
      "- Ha a régi fájlban nincs agent_id vagy más ID-képzést használtak, nem lehet közvetlenül követni a személyt.",
      "- Ha a régi szakaszban nem volt iskolázási mező, az még nem bizonyítja, mikor keletkezett az anomália.",
      "- A nagyméretű CSV-k alapból kimaradnak. Szükség esetén TRACE_LARGE_CSVS=True vagy EXTRA_TRACE_FILES.",
      "- A jelenlegi script a saját korábbi OSM-export POI-adatait nézi; élő OSM-et NEM kérdez le.",
      "- A címek és geokódolt pontok nem garantálják az épületszárnyak azonosságát.",
      "- A NEAK szolgáltatói rekordok nem azonosak a külön épületek számával.",
      "- Gyógyszertár nem sorolható át automatikusan orvosi rendelővé.",
      "- Szakmai döntés előtt az OSM linkeken a node/way/relation geometriát és címkét kézzel ellenőrizni kell.",
      "- Az ellenőrzés NEM hoz létre PanSim agents.json vagy locations.json fájlokat.",
    ]
    (OUT/"08_report_hu.txt").write_text("\n".join(report)+"\n",encoding="utf-8-sig")
    print("\n".join(report[:12]));print("Kimenet:",OUT)


if __name__=="__main__":
    main()
