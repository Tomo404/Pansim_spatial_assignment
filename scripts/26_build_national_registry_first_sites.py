# -*- coding: utf-8 -*-
"""
26 - Orszagos, REGISZTER-ELSODLEGES PanSim helyszin-ELONEZET.
KIR/SZIR/SZAP: oktatas; NEAK: allami finanszirozasu egeszsegugyi szolgaltatasok.
OSM: minden mas POI; csak egyertelmuen azonositott orvosi/kórhazi OSM-duplikatum es
az eredeti OSM 3-as iskolak kerulnek ki a PILOT aktiv listabol.
Felsooktatas: FIR nem epulettabla -> az OSM 44-es egyetemeket MEGTARTJUK.
NINCS agent-hozzarendeles, NINCS forrasfajl feluliras, NINCS PanSim JSON export.

Csak standard Python 3.10+. Helye: <projekt>/scripts/26_build_national_registry_first_sites.py
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
ZIP_PATHS = [
    ROOT / "data" / "reference" / "hungary_sites_v2.zip",
    ROOT / "data" / "pansim_reference" / "hungary_sites_v2.zip",
]
OSM_PATHS = [ROOT / "outputs" / "poi_database_final" / "01_national_poi_database.csv"]
OUT = ROOT / "outputs" / "national_registry_first_sites_26"
MOHACS_KSH = "23959"
# Csak teszt. A type=3 regi OSM-iskolakat lecsereljuk az aktiv KIR/SZIR/SZAP adatokra.
REPLACE_OSM_PRIMARY_SCHOOL_3 = True
# A 44-es egyetemeket NEM toroljuk: a ZIP FIR adata NEM epuletenkenti site-lista.
KEEP_OSM_UNIVERSITY_44 = True
# A nem egyeztetheto OSM 12/14 megmarad (lehet maganszolgaltato vagy NEAK-on kivuli).
KEEP_UNMATCHED_OSM_HEALTH = True
# A geokodolt ZIP pontot tartjuk. OSM csak azonositasra, nem koordinata-felulirasra.
SNAP_REGISTRY_TO_OSM = False
TOP_CANDIDATES = 3

ZIP_SOURCES = {
    "KIR": "data/geocoded/kir_felhelyek_master_2025_geokodolt.csv",
    "SZIR": "data/geocoded/szir_szakkepzo_felhelyek_2025_geokodolt.csv",
    "SZAP": "data/geocoded/szap_bolcsodek_2026_geokodolt.csv",
    "NEAK_GP": "data/geocoded/neak_haziorvosi_szolgalatok_202610_geokodolt.csv",
    "NEAK_DENTIST": "data/geocoded/neak_fogorvosi_rendelok_202610_geokodolt.csv",
    "NEAK_OUTPATIENT": "data/geocoded/neak_jarobeteg_rendelok_202610_geokodolt.csv",
    "NEAK_INPATIENT": "data/geocoded/neak_fekvobeteg_osztalyok_202610_geokodolt.csv",
}
EDU_AMENITY = {"school", "kindergarten", "childcare", "college", "university", "language_school", "music_school"}
HEALTH_AMENITY = {"hospital", "clinic", "doctors", "dentist", "doctor"}
LEGAL_HOSPITAL = {"hospital"}

def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "").casefold())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())

def norm_city(s):
    return norm(s).replace(" gyor moson sopron ", " gyor moson sopron ").strip()

def norm_addr(s):
    s = norm(s)
    # Kizárólag meglehetősen biztonságos írásmódbeli normalizálások.
    s = re.sub(r"\b(u|ut)\b", "utca", s)
    s = re.sub(r"\b(krt)\b", "korut", s)
    s = re.sub(r"\b(ter)\b", "ter", s)
    # Már a mohácsi auditban észlelt helyi névváltozat - dokumentált pilot alias.
    # Nem általános, bizonytalan utca/település-átnevezési logika.
    s = s.replace("szepessy ignac ter", "szepessy ter")
    return s

def number(x):
    try:
        v = float(str(x).strip().replace(",", "."))
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None

def coords_ok(lat, lon):
    return lat is not None and lon is not None and 45.0 <= lat <= 49.0 and 16.0 <= lon <= 23.0

def dist_m(a, b, c, d):
    if not (coords_ok(a,b) and coords_ok(c,d)):
        return None
    ra, rc = math.radians(a), math.radians(c)
    dl = math.radians(d-b)
    h = math.sin((rc-ra)/2)**2 + math.cos(ra)*math.cos(rc)*math.sin(dl/2)**2
    return 12742017.6*math.asin(min(1, math.sqrt(h)))

def geo_quality(text):
    g = norm(text).replace(" ","_")
    if g.startswith("cim_pontos"): return "ADDRESS"
    if g.startswith("utca_"): return "STREET"
    if g.startswith("irsz_"): return "POSTCODE"
    if g.startswith("telepules_"): return "SETTLEMENT"
    return "UNKNOWN"

def ranked_coord(rows):
    ranking = {"ADDRESS":0,"STREET":1,"POSTCODE":2,"SETTLEMENT":3,"UNKNOWN":4}
    valid = [r for r in rows if coords_ok(r["lat"],r["lon"])]
    if not valid: return None
    return min(valid, key=lambda x:(ranking[x["geo_quality"]], x["source"], x["record_id"]))

def stable_id(prefix, key):
    return prefix + "_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:14]

def truth(v):
    return str(v).strip().lower() in ("true", "1", "igen", "i")

def normalize_ksh(v):
    x = str(v or "").strip()
    return str(int(x)) if x.isdigit() else x

def safe_zip_rows(z, path):
    with z.open(path) as bio:
        return list(csv.DictReader(io.TextIOWrapper(bio, encoding="utf-8-sig", newline="")))

def get_registry_row(src,r,i):
    if src == "KIR":
        city = r.get("telepules","")
        county = r.get("megye","")
        addr = r.get("cim","")
        postcode = r.get("irsz","")
        name = r.get("felhely_nev") or r.get("intezmeny_nev") or ""
        rid = str(r.get("felhely_id") or f"KIR_ROW_{i}")
        active = norm(r.get("statusz")) == "mukodo"
        kinds = [label for key,label in (
            ("van_bolcsode","NURSERY"),("van_ovoda","KINDERGARTEN"),
            ("van_alt_isk","PRIMARY"),("van_gimn","SECONDARY"),
            ("van_szakkepzes","VOCATIONAL")) if truth(r.get(key))]
        if not kinds: kinds=["OTHER_EDU"]
        size = r.get("letszam_osszes","")
        size_kind="KIR_STUDENTS"
        legal_status=r.get("statusz","")
        institution=r.get("intezmeny_nev","")
    elif src=="SZIR":
        city = r.get("Működési hely település","")
        county = r.get("Működési hely vármegyéje","")
        addr = r.get("cim") or r.get("Működési hely pontos címe") or ""
        postcode = r.get("Működési hely irányítószám","")
        name = r.get("Működési hely megnevezése") or r.get("Intézmény megnevezése") or ""
        rid = str(r.get("felhely_id") or f"SZIR_ROW_{i}")
        active=True
        kinds=["VOCATIONAL"]
        size=r.get("letszam_szakkepzes","")
        size_kind="SZIR_STUDENTS"
        legal_status="NO_ACTIVE_STATUS_COLUMN"
        institution=r.get("Intézmény megnevezése","")
    elif src=="SZAP":
        city=r.get("telepules","")
        county=r.get("megye","")
        addr=r.get("utca_hsz") or r.get("telephely_cim") or ""
        postcode=r.get("irsz","")
        name=r.get("telephely_nev") or r.get("szolgaltato_nev") or ""
        rid=f"{r.get('szolgaltato_azon','N/A')}:{i}"
        active=not str(r.get("szolgaltatas_vege","")).strip() not in ("","-","nan","NaN")
        kinds=["NURSERY"]
        size=r.get("ferohely","")
        size_kind="SZAP_CAPACITY"
        legal_status="NO_ACTIVE_STATUS_COLUMN"
        institution=r.get("szolgaltato_nev","")
    elif src=="NEAK_GP":
        city=r.get("telepules","")
        county=r.get("varmegye","")
        addr=r.get("cim","")
        postcode=r.get("irsz","")
        name=r.get("szolgaltato","")
        rid=f"{r.get('neak_kod','')}:{r.get('hsz_kod','')}:{i}"
        active=True
        kinds=["GENERAL_PRACTICE"]
        size=""; size_kind=""
        legal_status="SOURCE_LIST"
        institution=name
    elif src=="NEAK_DENTIST":
        city=r.get("telepules","")
        county=r.get("Megye","")
        addr=r.get("cim","")
        postcode=r.get("irsz","")
        name=r.get("Szolgáltató neve","")
        rid=f"{r.get('NEAK kód','')}:{r.get('Szervezeti egység kódja \\n(FIN kód)','')}:{i}"
        active=True
        kinds=["DENTAL"]
        size="";size_kind=""
        legal_status="SOURCE_LIST"
        institution=name
    elif src=="NEAK_OUTPATIENT":
        city=r.get("telepules","")
        county=r.get("Megye megnevezése","")
        addr=r.get("cim","")
        postcode=r.get("irsz","")
        name=r.get("Járóbeteg-szakellátó intézmény neve") or r.get("Rendelő megnevezése") or ""
        rid=f"{r.get('NEAK kód','')}:{r.get('Rendelő azonosító','')}:{i}"
        active=True
        kinds=["OUTPATIENT"]
        size="";size_kind=""
        legal_status="SOURCE_LIST"
        institution=r.get("Járóbeteg-szakellátó intézmény neve","")
    else:
        city=r.get("telepules","")
        county=r.get("Megye megnevezése","")
        addr=r.get("cim","")
        postcode=r.get("irsz","")
        name=r.get("Fekvőbeteg-szakellátó intézmény neve") or r.get("Osztály megnevezése") or ""
        rid=f"{r.get('NEAK kód','')}:{r.get('Osztálykód','')}:{i}"
        active=True
        kinds=["INPATIENT"]
        size="";size_kind=""
        legal_status="SOURCE_LIST"
        institution=r.get("Fekvőbeteg-szakellátó intézmény neve","")
    lat,lon=number(r.get("lat")),number(r.get("lon"))
    kind="EDU" if src in ("KIR","SZIR","SZAP") else "HEALTH"
    return {
        "source":src,"record_id":src+":"+rid,"kind":kind,
        "settlement":str(city).strip(),"county":str(county).strip(),
        "postcode":str(postcode or "").strip(),
        "address":str(addr).strip(),
        "name":str(name).strip(),"institution":str(institution).strip(),
        "roles":set(kinds),
        "active":active,"legal_status":legal_status,
        "size":str(size or "").strip(),"size_kind":size_kind,
        "lat":lat if coords_ok(lat,lon) else None,
        "lon":lon if coords_ok(lat,lon) else None,
        "geo_szint":str(r.get("geo_szint","")),
        "geo_quality":geo_quality(r.get("geo_szint","")),
    }

def load_osm(path):
    records=[]
    names_by_county_city=defaultdict(set)
    name_to_ksh=defaultdict(set)
    budapest_district_codes={}
    by_ksh=defaultdict(list)
    with path.open(encoding="utf-8-sig",newline="") as f:
        reader=csv.DictReader(f)
        for r in reader:
            try: tags=json.loads(r.get("osm_tags_json") or "{}")
            except (ValueError,TypeError): tags={}
            if not isinstance(tags,dict):tags={}
            ksh=normalize_ksh(r.get("settlement_ksh_code"))
            county=norm(r.get("county_name"))
            city=norm_city(r.get("settlement_name"))
            name=str(r.get("name") or tags.get("name") or "").strip()
            street=str(tags.get("addr:street") or "").strip()
            hnum=str(tags.get("addr:housenumber") or "").strip()
            address=(street+" "+hnum).strip()
            am=norm(r.get("osm_amenity") or tags.get("amenity"))
            building=norm(r.get("osm_building") or tags.get("building"))
            category=str(r.get("primary_pansim_category") or "")
            lat,lon=number(r.get("latitude")),number(r.get("longitude"))
            kind=set()
            if am in EDU_AMENITY or building in {"school","university","kindergarten","college"} or category in ("3","44"):
                kind.add("EDU")
            if am in HEALTH_AMENITY or category in ("12","14"):
                kind.add("HEALTH")
            obj=dict(
                poi_id=str(r.get("poi_id") or ""),ksh=ksh,city=city,county=county,
                name=name,addr=address,postcode=str(tags.get("addr:postcode") or ""),
                am=am,building=building,category=category,
                lat=lat,lon=lon,coord_method=r.get("coordinate_method",""),
                kind=kind,orig=r,
                nname=norm(name),naddr=norm_addr(address),
            )
            records.append(obj)
            if ksh:
                by_ksh[ksh].append(obj)
                names_by_county_city[(county,city)].add(ksh)
                name_to_ksh[city].add(ksh)
                m=re.fullmatch(r"budapest\s+(\d{1,2})\s+ker",city)
                if m:budapest_district_codes[int(m.group(1))]=ksh
    return records,by_ksh,names_by_county_city,name_to_ksh,budapest_district_codes

def roman_value(s):
    values={"i":1,"v":5,"x":10,"l":50,"c":100,"d":500,"m":1000}
    if not s or any(c not in values for c in s):return None
    tot=0;last=0
    for c in reversed(s):
        value=values[c]
        tot+= -value if value<last else value
        last=max(last,value)
    return tot if 1<=tot<=23 else None

def extract_bp_district(city):
    m=re.match(r"^budapest\s+(\d{1,2}|[ivxlcdm]+)(?:\s+ker(?:ulet)?)?$",city)
    if not m:return None
    token=m.group(1)
    n=int(token) if token.isdigit() else roman_value(token)
    return n if n and 1<=n<=23 else None

def resolve_geo(rec,county_city,name_to_ksh,bp_codes):
    county=norm(rec["county"]).replace(" megye","").replace(" varmegye","")
    city=norm_city(rec["settlement"])
    if city.startswith("budapest"):
        n=extract_bp_district(city)
        if n is not None and n in bp_codes:
            return bp_codes[n],"BUDAPEST_EXPLICIT_DISTRICT_FROM_SOURCE"
        cp=rec["postcode"]
        if len(cp)==4 and cp.isdigit() and cp.startswith("1"):
            district=int(cp[1:3])
            if 1<=district<=23 and district in bp_codes:
                return bp_codes[district], "BUDAPEST_POSTCODE_DISTRICT_INFERRED"
        return "", "BUDAPEST_DISTRICT_UNRESOLVED"
    exact=county_city.get((county,city),set())
    if len(exact)==1: return next(iter(exact)), "COUNTY_CITY_EXACT"
    if len(exact)>1: return "", "CITY_DUPLICATE_WITHIN_COUNTY"
    candidates=name_to_ksh.get(city,set())
    if len(candidates)==1: return next(iter(candidates)),"CITY_UNIQUE_NATIONWIDE_COUNTY_NOT_VERIFIED"
    return "", "NO_UNIQUE_KSH_FROM_EXISTING_OSM"

def build_registry_sites(raw,county_city,name_to_ksh,bp_codes):
    grouped=defaultdict(list)
    skipped=[]
    for rec in raw:
        if not rec["active"]:
            skipped.append((rec,"NONACTIVE_OR_UNKNOWN_KIR_OR_CLOSED_NURSERY"))
            continue
        ksh,rule=resolve_geo(rec,county_city,name_to_ksh,bp_codes)
        rec["ksh"]=ksh
        rec["ksh_rule"]=rule
        addr=norm_addr(rec["address"])
        if addr:
            key=(rec["kind"],ksh or norm(rec["county"]),norm(rec["settlement"]),rec["postcode"],addr)
        else:
            # Ne egyesitsunk cim nelkuli rekordokat egyetlen telephellye!
            key=(rec["kind"],ksh or norm(rec["county"]),norm(rec["settlement"]),rec["postcode"],"NOADDR",rec["record_id"])
        grouped[key].append(rec)
    sites=[]
    mapping=[]
    for key,group in grouped.items():
        kind=group[0]["kind"]
        loc=ranked_coord(group)
        roles=set().union(*(r["roles"] for r in group))
        phys_type="3" if kind=="EDU" else ("12" if "INPATIENT" in roles else "14")
        # a szerep nem egyenlo az epulet elsoleges PanSim tipusaval
        activity_roles="3" if kind=="EDU" else ("12|14" if "INPATIENT" in roles and len(roles)>1 else phys_type)
        names=sorted(set(r["name"] for r in group if r["name"]))
        institutions=sorted(set(r["institution"] for r in group if r["institution"]))
        srcs=sorted(set(r["source"] for r in group))
        site={
            "site_id":stable_id(kind, "|".join(map(str,key))),
            "kind":kind,"settlement":group[0]["settlement"],
            "county":group[0]["county"],"postcode":group[0]["postcode"],
            "ksh":group[0]["ksh"],"ksh_method":group[0]["ksh_rule"],
            "name":names[0] if names else "",
            "address":group[0]["address"],
            "sources":"|".join(srcs),
            "roles":"|".join(sorted(roles)),
            "institution_names":"|".join(institutions[:10]),
            "source_rows":len(group),
            "type":phys_type,"activity_type_roles":activity_roles,
            "latitude":loc["lat"] if loc else None,
            "longitude":loc["lon"] if loc else None,
            "geo_quality":loc["geo_quality"] if loc else "MISSING",
            "geo_source":loc["geo_szint"] if loc else "MISSING",
            "anchor_osm_id":"","match_label":"NO_MATCH",
            "match_distance_m":"",
            "matching_evidence":"",
            "review_flags":[],
        }
        if len(set(r["postcode"] for r in group))>1:
            site["review_flags"].append("MULTIPLE_POSTCODES_SAME_ADDRESS")
        if len(srcs)>1:site["review_flags"].append("MULTI_REGISTRY_SAME_ADDRESS")
        if not site["ksh"]:site["review_flags"].append("KSH_UNRESOLVED")
        if site["geo_quality"] in ("POSTCODE","SETTLEMENT","UNKNOWN","MISSING"):
            site["review_flags"].append("LOW_PRECISION_OR_MISSING_COORD")
        if "OTHER_EDU" in roles or "NURSERY" in roles:
            site["review_flags"].append("PROVISIONAL_PANSIM_TYPE_3")
        if "INPATIENT" in roles and site["geo_quality"] not in ("ADDRESS","STREET"):
            site["review_flags"].append("INPATIENT_POOR_GEO_REVIEW")
        if not coords_ok(site["latitude"],site["longitude"]):
            site["review_flags"].append("NO_VALID_COORD")
        sites.append(site)
        for rec in group:
            mapping.append({
                "record_id":rec["record_id"],"source":rec["source"],
                "site_id":site["site_id"],"name":rec["name"],
                "settlement":rec["settlement"],"postcode":rec["postcode"],
                "address":rec["address"],"registered_roles":"|".join(sorted(rec["roles"])),
                "size":rec["size"],"size_kind":rec["size_kind"],
                "legal_status":rec["legal_status"]
            })
    return sites,mapping,skipped

def category_compatible(site,p):
    if site["kind"]=="EDU":
        return "EDU" in p["kind"] and p["am"] not in {"university","college"} and p["category"]!="44"
    if "INPATIENT" in site["roles"]:
        return p["am"]=="hospital" or p["category"]=="12"
    return p["am"] in {"doctors","clinic","dentist","doctor"} or p["category"]=="14"

def score_match(site,p):
    if not category_compatible(site,p): return None
    if site["ksh"]!=p["ksh"] or not site["ksh"]:return None
    addr1,addr2=norm_addr(site["address"]),p["naddr"]
    addr_equal=bool(addr1 and addr2 and addr1==addr2)
    addr_conflict=bool(addr1 and addr2 and not addr_equal)
    name1, name2=norm(site["name"]),p["nname"]
    nameratio=SequenceMatcher(None,name1,name2).ratio() if name1 and name2 else 0.0
    distance=dist_m(site["latitude"],site["longitude"],p["lat"],p["lon"])
    if addr_equal:
        status="STRONG_ADDRESS"
        quality=4
    elif nameratio>=0.88 and not addr_conflict:
        status="STRONG_NAME"
        quality=3
    elif nameratio>=0.66 and not addr_conflict:
        status="POSSIBLE_NAME"
        quality=2
    else:
        return None
    # Same city is enforced by KSH; distance just breaks ties, no maximum search radius.
    rank=(quality,nameratio,-(distance or 1e8))
    return rank,status,distance,nameratio,addr_equal

def make_candidates(sites,by_ksh):
    # Group-site matching, so no single OSM ID can anchor multiple ZIP groups.
    offers=[]
    out=[]
    for site in sites:
        if not site["ksh"]:continue
        cands=[]
        for p in by_ksh.get(site["ksh"],()):
            if "EDU" not in p["kind"] and "HEALTH" not in p["kind"]:continue
            val=score_match(site,p)
            if val is None:continue
            rank,status,d,nr,ae=val
            cands.append((rank,status,d,nr,ae,p))
        cands.sort(key=lambda c:c[0],reverse=True)
        for rank,status,d,nr,ae,p in cands[:TOP_CANDIDATES]:
            out.append({
                "site_id":site["site_id"],"site_name":site["name"],"site_address":site["address"],
                "site_ksh":site["ksh"],"osm_id":p["poi_id"],"osm_name":p["name"],
                "osm_address":p["addr"],"osm_category":p["category"],
                "match_status":status,"distance_m":round(d,1) if d is not None else "",
                "name_similarity":round(nr,3),
                "same_address":int(ae),
                "osm_url":"https://www.openstreetmap.org/"+p["poi_id"],
            })
            offers.append((rank,site,p,status,d))
    offers.sort(key=lambda x:x[0],reverse=True)
    selected=set()
    used_osm=set()
    for _,site,p,status,d in offers:
        # A POSSIBLE még nem bizonyított duplikátum; csak javaslatként kerül a CSV-be.
        if not status.startswith("STRONG_"): continue
        if site["site_id"] in selected or p["poi_id"] in used_osm: continue
        site["anchor_osm_id"]=p["poi_id"]
        site["match_label"]=status
        site["match_distance_m"]=round(d,1) if d is not None else ""
        site["matching_evidence"]="SAME_KSH_AND_"+status
        selected.add(site["site_id"]);used_osm.add(p["poi_id"])
        # Strong OSM geometry can be an optional coordinate substitute; not default.
        if SNAP_REGISTRY_TO_OSM and status.startswith("STRONG_") and coords_ok(p["lat"],p["lon"]):
            if site["geo_quality"] in ("STREET","POSTCODE","SETTLEMENT","UNKNOWN","MISSING"):
                site["latitude"],site["longitude"]=p["lat"],p["lon"]
                site["geo_quality"]="OSM_ANCHOR_PROVISIONAL"
                site["review_flags"].append("COORD_REPLACED_FROM_OSM")
        if status=="POSSIBLE_NAME":site["review_flags"].append("POSSIBLE_OSM_IDENTITY_NOT_CONFIRMED")
        if d is not None and d>2000:site["review_flags"].append("MATCH_CANDIDATE_COORDINATE_DISAGREEMENT_GT2KM")
    # Külön kórházi eset: OSM-poligon gyakran csak amenity=hospital címke,
    # név/cím nélkül. Egyedi kórházi telephely esetén ideiglenes (nem igazolt)
    # csatolás lehetséges, ha a ZIP geokód valóban címszintű.
    hosp_by_ksh=defaultdict(list)
    for site in sites:
        if "INPATIENT" in site["roles"] and site["ksh"]:
            hosp_by_ksh[site["ksh"]].append(site)
    for ksh, hsites in hosp_by_ksh.items():
        high=[s for s in hsites if s["geo_quality"]=="ADDRESS"]
        hospitals=[p for p in by_ksh.get(ksh,[]) if p["category"]=="12" or p["am"]=="hospital"]
        if len(high)!=1 or len(hospitals)!=1:continue
        site,p=high[0],hospitals[0]
        if site["anchor_osm_id"] or p["poi_id"] in used_osm:continue
        d=dist_m(site["latitude"],site["longitude"],p["lat"],p["lon"])
        if d is None or d>300:continue  # konzervatív elfogadási szűrő, nem keresési sugár
        site["anchor_osm_id"]=p["poi_id"]
        site["match_label"]="PROVISIONAL_SINGLE_HOSPITAL"
        site["match_distance_m"]=round(d,1)
        site["matching_evidence"]="SAME_KSH_SINGLE_OSM_HOSPITAL_ADDRESS_GEO_WITHIN300M"
        site["review_flags"].append("PROVISIONAL_HOSPITAL_BUILDING_IDENTITY")
        used_osm.add(p["poi_id"])
        out.append({
            "site_id":site["site_id"],"site_name":site["name"],"site_address":site["address"],
            "site_ksh":site["ksh"],"osm_id":p["poi_id"],"osm_name":p["name"],
            "osm_address":p["addr"],"osm_category":p["category"],
            "match_status":"PROVISIONAL_SINGLE_HOSPITAL",
            "distance_m":round(d,1),"name_similarity":"","same_address":"",
            "osm_url":"https://www.openstreetmap.org/"+p["poi_id"],
        })
    return out,used_osm

def keep_osm_rule(p,used_osm,coverage_ksh):
    if p["poi_id"] in used_osm and ("EDU" in p["kind"] or "HEALTH" in p["kind"]):
        return False,"SUPPRESS_OSM_LINKED_TO_REGISTRY"
    if REPLACE_OSM_PRIMARY_SCHOOL_3 and p["category"]=="3":
        if p["ksh"] in coverage_ksh:
            return False,"SUPPRESS_PRIMARY_OSM_EDU_3_ZIP_PRIORITY"
        return True,"KEEP_OSM_EDU_3_REGISTRY_KSH_UNCOVERED"
    if p["category"]=="44" and KEEP_OSM_UNIVERSITY_44:
        return True,"KEEP_OSM_UNIVERSITY_NO_FIR_BUILDING_LAYER"
    if ("HEALTH" in p["kind"]) and not KEEP_UNMATCHED_OSM_HEALTH:
        return False,"SUPPRESS_UNMATCHED_HEALTH_EXPLICIT_POLICY"
    if ("HEALTH" in p["kind"]) and p["category"] in ("12","14"):
        return True,"KEEP_UNMATCHED_OSM_HEALTH_MAY_BE_PRIVATE"
    return True,"KEEP_OSM_OTHER"

SITE_FIELDS=[
    "site_id","source","settlement","county","settlement_ksh_code",
    "postcode","name","address","pansim_type","activity_type_roles",
    "roles","latitude","longitude","geo_quality","source_rows",
    "source_details","osm_poi_id","registry_id","institution_names",
    "match_label","match_distance_m","review_flags"
]

def writecsv(path,rows,columns):
    with path.open("w",newline="",encoding="utf-8-sig") as f:
        writer=csv.DictWriter(f,fieldnames=columns,extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

def main():
    osmpath=next((p for p in OSM_PATHS if p.is_file()),None)
    zippath=next((p for p in ZIP_PATHS if p.is_file()),None)
    if not osmpath: raise FileNotFoundError("Nincs meg az orszagos OSM CSV: "+str(OSM_PATHS))
    if not zippath: raise FileNotFoundError("Nincs meg a ZIP: "+str(ZIP_PATHS))
    OUT.mkdir(parents=True,exist_ok=True)
    print("26: OSM beolvasasa:",osmpath)
    osm,by_ksh,county_city,name_to_ksh,bp_codes=load_osm(osmpath)
    raw=[];source_counts=Counter()
    print("ZIP nyilvantartasok beolvasasa:",zippath)
    with ZipFile(zippath) as z:
        for src,path in ZIP_SOURCES.items():
            for i,row in enumerate(safe_zip_rows(z,path),1):
                obj=get_registry_row(src,row,i)
                raw.append(obj);source_counts[src]+=1
    print("Rekordok:",dict(source_counts))
    sites,mapping,skipped=build_registry_sites(raw,county_city,name_to_ksh,bp_codes)
    print("Cimcsoportositott intezmenyi helyszinek:",len(sites))
    candidates,linked_osm=make_candidates(sites,by_ksh)
    print("OSM egyezesi jeloltek:",len(candidates),"egyedi hasznalt OSM:",len(linked_osm))
    # Ha egy címszintű bizonyítékú, azonos intézményű fekvőbeteg-hely már
    # rendelkezésre áll ugyanabban a településben, a csak irányítószám-
    # középpontos második sort NE tegyük új kórházzá.
    shadowed_hospital=set()
    by_hosp=defaultdict(list)
    for s in sites:
        if "INPATIENT" in s["roles"] and s["ksh"]:
            for org in s["institution_names"].split("|"):
                if norm(org):by_hosp[(s["ksh"],norm(org))].append(s)
    for key,related in by_hosp.items():
        if any(s["geo_quality"]=="ADDRESS" for s in related):
            for s in related:
                if s["geo_quality"] in ("POSTCODE","SETTLEMENT","UNKNOWN","MISSING"):
                    shadowed_hospital.add(s["site_id"])
                    s["review_flags"].append("SHADOWED_BY_PRECISE_SAME_PROVIDER_INPATIENT")
    coverage_ksh={s["ksh"] for s in sites if s["kind"]=="EDU" and s["ksh"]
                  and coords_ok(s["latitude"],s["longitude"])}
    for x in sites:x["review_flags"]="|".join(sorted(set(x["review_flags"])))
    newrows=[]
    unresolved=[]
    for s in sites:
        ready=bool(s["ksh"] and coords_ok(s["latitude"],s["longitude"]))
        row={
            "site_id":s["site_id"],"source":"REGISTRY_"+s["kind"],
            "settlement":s["settlement"],"county":s["county"],"settlement_ksh_code":s["ksh"],
            "postcode":s["postcode"],"name":s["name"],"address":s["address"],
            "pansim_type":s["type"],"activity_type_roles":s["activity_type_roles"],
            "roles":s["roles"],"latitude":s["latitude"],"longitude":s["longitude"],
            "geo_quality":s["geo_quality"],"source_rows":s["source_rows"],
            "source_details":s["sources"],"osm_poi_id":s["anchor_osm_id"],
            "registry_id":s["site_id"],"institution_names":s["institution_names"],
            "match_label":s["match_label"],"match_distance_m":s["match_distance_m"],
            "review_flags":s["review_flags"],
        }
        if s["site_id"] in shadowed_hospital:
            unresolved.append(dict(row, reason="COARSE_INPATIENT_DUPLICATE_CANDIDATE_NOT_ACTIVE"))
        elif ready: newrows.append(row)
        else: unresolved.append(dict(row, reason="NO_KSH" if not s["ksh"] else "NO_USABLE_COORDINATE"))
    allrows=[];osmaudit=[]
    for p in osm:
        keep,reason=keep_osm_rule(p,linked_osm,coverage_ksh)
        osmaudit.append({
            "poi_id":p["poi_id"],"ksh":p["ksh"],"settlement":p["orig"].get("settlement_name",""),
            "category":p["category"],"osm_amenity":p["am"],
            "decision":reason,"active_pilot":int(keep),
        })
        if keep and coords_ok(p["lat"],p["lon"]):
            allrows.append({
                "site_id":"POI:"+p["poi_id"],"source":"OSM",
                "settlement":p["orig"].get("settlement_name",""),"county":p["orig"].get("county_name",""),
                "settlement_ksh_code":p["ksh"],"postcode":p["postcode"],
                "name":p["name"],"address":p["addr"],
                "pansim_type":p["category"],"activity_type_roles":p["category"],
                "roles":p["am"] or p["category"],"latitude":p["lat"],"longitude":p["lon"],
                "geo_quality":p["coord_method"],"source_rows":1,
                "source_details":"OSM","osm_poi_id":p["poi_id"],"registry_id":"",
                "institution_names":"","match_label":"","match_distance_m":"","review_flags":"",
            })
    allrows.extend(newrows)
    print("Aktivorszagos teszt-helyszinek:",len(allrows))
    writecsv(OUT/"01_national_registry_first_sites_preview.csv",allrows,SITE_FIELDS)
    writecsv(OUT/"02_osm_keep_replace_decisions.csv",osmaudit,
             ["poi_id","ksh","settlement","category","osm_amenity","decision","active_pilot"])
    writecsv(OUT/"03_registry_records_to_address_sites.csv",mapping,
             ["record_id","source","site_id","name","settlement","postcode","address",
              "registered_roles","size","size_kind","legal_status"])
    writecsv(OUT/"04_registry_osm_match_candidates.csv",candidates,
             ["site_id","site_name","site_address","site_ksh","osm_id","osm_name",
              "osm_address","osm_category","match_status","distance_m",
              "name_similarity","same_address","osm_url"])
    writecsv(OUT/"05_unresolved_registry_sites.csv",unresolved,SITE_FIELDS+["reason"])
    flags=[]
    for x in sites:
        if x["review_flags"] or x["match_label"]=="POSSIBLE_NAME":
            flags.append({
                "site_id":x["site_id"],"settlement":x["settlement"],"ksh":x["ksh"],
                "address":x["address"],"name":x["name"],"roles":x["roles"],
                "review_flags":x["review_flags"],"match_label":x["match_label"],
                "geo_quality":x["geo_quality"],
            })
    writecsv(OUT/"06_registry_review_flags.csv",flags,
             ["site_id","settlement","ksh","address","name","roles","review_flags","match_label","geo_quality"])
    before=Counter((p["ksh"],p["category"]) for p in osm)
    after=Counter((r["settlement_ksh_code"],r["pansim_type"]) for r in allrows)
    dist=[]
    for (ksh,t) in sorted(set(before)|set(after)):
        dist.append({"ksh":ksh,"type":t,"before_osm":before[(ksh,t)],
                     "after_preview":after[(ksh,t)],
                     "change":after[(ksh,t)]-before[(ksh,t)]})
    writecsv(OUT/"07_settlement_type_distribution_before_after.csv",dist,
             ["ksh","type","before_osm","after_preview","change"])
    mohacs=[r for r in allrows if r["settlement_ksh_code"]==MOHACS_KSH]
    writecsv(OUT/"08_mohacs_subset.csv",mohacs,SITE_FIELDS)
    skipped_rows=[{"record_id":r["record_id"],"source":r["source"],
                   "settlement":r["settlement"],"status":r["legal_status"],"reason":why}
                  for r,why in skipped]
    writecsv(OUT/"09_inactive_source_records.csv",skipped_rows,
             ["record_id","source","settlement","status","reason"])
    counts=Counter(r["source"] for r in allrows)
    method_counts=Counter(s["match_label"] for s in sites)
    ksh_counts=Counter(s["ksh_method"] for s in sites)
    notes=[
        "26 - ORSZAGOS REGISZTER-ELSODLEGES HELYSZIN PILOT / NEM PanSim JSON",
        f"Forras OSM: {len(osm)} | regisztersorok: {len(raw)}",
        f"Regiszter telephely-csoportok (aktiv): {len(sites)}",
        f"Hasznalhato regiszter helyszinek (KSH+koord): {len(newrows)}",
        f"Feloldatlan regiszter helyszinek: {len(unresolved)}",
        f"Orszagos aktiv pilot-helyszinek: {len(allrows)}",
        f"Mohacs aktiv pilot-helyszinek: {len(mohacs)}",
        "Osszetetel: "+str(dict(counts)),
        "OSM-csatolas bizonyitek: "+str(dict(method_counts)),
        "KSH-feloldas: "+str(dict(ksh_counts)),
        "OSM dontesek: "+str(dict(Counter(x["decision"] for x in osmaudit))),
        "",
        "FONTOS MODELL-KORLATOK:",
        "- ZIP az oktatas es NEAK allami finanszirozasu ellatas elsoleges nyilvantartasi forrasa.",
        "- Az OSM category 3 iskolai helyeit a pilotban helyettesitjuk; a 44-es egyetemeket megtartjuk,",
        "  mert a FIR a jelen ZIP-ben nem geokodolt epuletenkenti telephelylista.",
        "- Az OSM 12/14, NEAK-ra nem egyeztetett helyek megmaradnak: lehetnek maganszolgaltatok.",
        "- Az azonos telepules+irsz+normalizalt cim alatt allo szolgaltatasokat csoportositjuk.",
        "- Egy csoport nem bizonyit egyetlen epuletet; kulon szolgaltatasokat egy site role stringben tarolunk.",
        "- ZIP koordinatak maradnak alapbol; OSM koordinatak csatolasa csak jelolt es megjelolt proba.",
        "- Budapesthez iranyitoszam alapjan keruletet feltetelezunk; nem GIS-poligon ellenorzes.",
        "- Nincs egyenkenti polygon point-in-polygon; az OSM KSH besorolas orokolt.",
        "- Nem minden ZIP geokod epulettel egyezo: postcode/utca szintu rekordok kulon ellenorizendok.",
        "- KIR szunetelo rekordokat nem tesszuk be az aktiv pilotba; nyilvantartjuk oket.",
        "- A bolcsode 3-as PanSim tipusa csak pilot feltetelezes; az egyetemi kategoriak nem teljesek.",
        "- Nem modositjuk sem az OSM forrasfajlt, sem a ZIP-et, sem az agens adatbazist.",
    ]
    (OUT/"10_report_hu.txt").write_text("\n".join(notes)+"\n",encoding="utf-8")
    print("\n".join(notes[:10]))
    print("Kimeneti mappa:",OUT)

if __name__=="__main__":
    main()
