"""25 - Mohács helyszín-subset és ZIP/OSM koordináta-próba (NEM végleges PanSim bemenet).

Futtatás: helyezd ezt a fájlt a pansim_ghsl_residence_assignment/scripts mappába.
Csak a 24-es script intézményi regiszter-exportját, a forrás ZIP-et és az országos
POI-adatbázist olvassa. A meglévő fájlokat nem módosítja.

A ZIP oktatási intézményekhez elsődleges; az OSM iskolái nem kerülnek be még egyszer
önálló helyszínként. Az OSM csak lehetséges koordinátahorgony és ellenőrzési forrás.
A NEAK-ellátási sorok egy címen nem jelentenek ugyanannyi épületet.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import unicodedata
import zipfile
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTLEMENT_NAME = "Mohács"
SETTLEMENT_KSH = "23959"
ZIP_FILE = ROOT / "data" / "reference" / "hungary_sites_v2.zip"
REGISTRY_CSV = ROOT / "outputs" / "education_registry_osm_audit_24" / "01_registry_education_sites.csv"
OSM_CSV = ROOT / "outputs" / "poi_database_final" / "01_national_poi_database.csv"
OUTPUT_DIR = ROOT / "outputs" / "mohacs_site_subset_preview_25"

# Csak azonos/kompatibilis cím vagy megfelelő név esetén vehetünk át OSM-horgonyt.
EDU_MAX_SNAP_METERS = 100.0
EDU_MAX_CANDIDATE_METERS = 600.0
HOSPITAL_MAX_SNAP_METERS = 100.0

# A csak utcaközép/irányítószám szintű koordinátákat megtartjuk,
# de az eredményben kiemelt figyelmeztetést kapnak.

NEAK_SOURCES = {
    "NEAK_GP": "data/geocoded/neak_haziorvosi_szolgalatok_202610_geokodolt.csv",
    "NEAK_DENTIST": "data/geocoded/neak_fogorvosi_rendelok_202610_geokodolt.csv",
    "NEAK_OUTPATIENT": "data/geocoded/neak_jarobeteg_rendelok_202610_geokodolt.csv",
    "NEAK_INPATIENT": "data/geocoded/neak_fekvobeteg_osztalyok_202610_geokodolt.csv",
}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).casefold()
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip()


def norm_address(s: str) -> str:
    s = norm(s)
    s = re.sub(r"\b(u\.|u\b|uca\b)", " utca ", s)
    s = re.sub(r"\b(ter\.|t\.)\b", " ter ", s)
    s = re.sub(r"\b(ut\.|ut\b)", " ut ", s)
    s = re.sub(r"[^\w/]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    # Mohácson a Szepessy tér és Szepessy Ignác tér azonos címváltozat.
    # Csak ezt a dokumentált névvariánst egyesítjük, nem az összes közeli pontot.
    s = re.sub(r"^szepessy ignac ter\b", "szepessy ter", s)
    return s


def number_or_none(x):
    try:
        n = float(str(x).strip())
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def int_or_zero(s):
    try:
        return int(float(str(s).replace(",", ".")))
    except (ValueError, TypeError):
        return 0


def valid_coord(lat, lon):
    return lat is not None and lon is not None and 45 < lat < 49 and 16 < lon < 23


def haversine(lat1, lon1, lat2, lon2):
    if not (valid_coord(lat1, lon1) and valid_coord(lat2, lon2)):
        return None
    rad = math.pi / 180.0
    a = math.sin((lat2 - lat1) * rad / 2) ** 2 + math.cos(lat1 * rad) * math.cos(lat2 * rad) * math.sin((lon2 - lon1) * rad / 2) ** 2
    return 2 * 6371000 * math.asin(min(1.0, math.sqrt(a)))


def fixed_id(prefix, address):
    return f"{prefix}:{hashlib.sha1(address.encode('utf-8')).hexdigest()[:12]}"


def read_csv(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as fp:
        yield from csv.DictReader(fp)


def zip_csv(archive: zipfile.ZipFile, member: str):
    with archive.open(member) as raw:
        with io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as text:
            yield from csv.DictReader(text)


def write_csv(path: Path, rows: list[dict], fields: list[str]):
    with path.open("w", encoding="utf-8-sig", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})


def join_sorted(xs, sep=" | "):
    return sep.join(sorted(set(str(x).strip() for x in xs if str(x or "").strip())))


def zip_site_kinds(members):
    kinds = set()
    for r in members:
        kinds.update(k.strip() for k in str(r.get("kinds", "")).split("|") if k.strip())
    return kinds


def education_pansim_category(kinds):
    # Nincs külön 'bölcsőde' típuskód a jelenlegi PanSim helyszíntípus-listában.
    # Pilot: nevelési/oktatási helyszínre 3-at javasolunk, de jelöljük a modellfeltételezést.
    if kinds & {"school", "kindergarten", "vocational"}:
        return "3", "EDUCATION_MAIN"
    if kinds == {"nursery"} or ("nursery" in kinds and not kinds & {"school", "kindergarten", "vocational"}):
        return "3", "NURSERY_TO_SCHOOL3_PROVISIONAL"
    return "EDU_SPECIAL_REVIEW", "OTHER_EDUCATION_NOT_AUTOMATIC_SCHOOL"


def zip_geo_quality(level):
    n = norm(level)
    if n.startswith("cim_pontos"):
        return "ADDRESS_LEVEL"
    if n.startswith("utca_"):
        return "STREET_LEVEL"
    if n.startswith("irsz_") or n.startswith("telepules_"):
        return "COARSE_LEVEL"
    return "UNKNOWN"


def osm_address(tags):
    street, number = tags.get("addr:street", ""), tags.get("addr:housenumber", "")
    return f"{street} {number}".strip()


def load_mohacs_osm():
    rows=[]
    for r in read_csv(OSM_CSV):
        if str(r.get("settlement_ksh_code", "")).strip() != SETTLEMENT_KSH:
            continue
        lat, lon = number_or_none(r.get("latitude")), number_or_none(r.get("longitude"))
        try:
            tags = json.loads(r.get("osm_tags_json") or "{}")
            if not isinstance(tags, dict): tags={}
        except (ValueError, TypeError):
            tags={}
        rows.append({
            "poi_id":r.get("poi_id", ""), "name":r.get("name", ""),
            "category":str(r.get("primary_pansim_category", "")),
            "amenity":r.get("osm_amenity", ""), "osm_address":osm_address(tags),
            "latitude":lat, "longitude":lon,
            "coordinate_method":r.get("coordinate_method", ""),
            "osm_shop":r.get("osm_shop", ""), "osm_leisure":r.get("osm_leisure", ""),
        })
    return rows


def osm_education_candidates(site, edu_osm):
    result=[]
    if not valid_coord(site["latitude"],site["longitude"]):
        return result
    site_addresses = [norm_address(v) for v in site["addresses"]]
    site_names = [norm(v) for v in site["member_names"]]
    for p in edu_osm:
        distance = haversine(site["latitude"],site["longitude"],p["latitude"],p["longitude"])
        if distance is None or distance > EDU_MAX_CANDIDATE_METERS:
            continue
        cand_address = norm_address(p["osm_address"])
        address_exact = bool(cand_address and cand_address in site_addresses)
        # Nem szabad más házszámra bepattintani egy rekordot pusztán névegyezéssel.
        name_score = max((SequenceMatcher(None, a, norm(p["name"])).ratio() for a in site_names if a and p["name"]), default=0.0)
        zip_has_address = any(bool(a) for a in site_addresses)
        conflicts = bool(cand_address and zip_has_address and not address_exact)
        eligible = (distance <= EDU_MAX_SNAP_METERS and not conflicts and (address_exact or name_score >= 0.78))
        score = (3 if address_exact else 0) + (2 if name_score >= 0.78 else 0) + max(0, (100-distance)/100)
        result.append({
            "registry_site_id":site["site_id"], "registry_address":site["address"],
            "registry_names":site["name"], "candidate_osm_id":p["poi_id"],
            "candidate_osm_name":p["name"], "candidate_osm_address":p["osm_address"],
            "distance_m":round(distance,1), "name_similarity":round(name_score,3),
            "same_address":int(address_exact), "address_conflict":int(conflicts),
            "eligible_for_provisional_anchor":int(eligible), "candidate_latitude":p["latitude"],
            "candidate_longitude":p["longitude"], "rank_score":round(score,3),
            "osm_url":"https://www.openstreetmap.org/"+p["poi_id"],
        })
    return sorted(result, key=lambda x:(-x["eligible_for_provisional_anchor"],-x["rank_score"],x["distance_m"]))[:3]


def build_education_sites(osm):
    groups = defaultdict(list)
    for r in read_csv(REGISTRY_CSV):
        if norm(r.get("settlement", "")) != norm(SETTLEMENT_NAME):
            continue
        if str(r.get("active_for_pilot", "")).casefold() not in ("true", "1", "yes"):
            continue
        address = norm_address(r.get("address", ""))
        if not address:
            # Ne egyesítsünk véletlenül külön cím nélküli telephelyeket.
            address = "missing_" + r.get("registry_key", "")
        groups[address].append(r)
    education=[]
    candidates=[]
    edu_osm=[r for r in osm if r["category"] in ("3", "44")]
    used_anchors={}
    for address, members in sorted(groups.items()):
        kinds=zip_site_kinds(members)
        category, role=education_pansim_category(kinds)
        # Cím szintű pontosság előnyben; egymásnak ellentmondó geokódolásnál felülvizsgálat.
        geo_rank={"ADDRESS_LEVEL":0,"STREET_LEVEL":1,"COARSE_LEVEL":2,"UNKNOWN":3}
        good=[]
        for m in members:
            lat,lon=number_or_none(m.get("lat")),number_or_none(m.get("lon"))
            if valid_coord(lat,lon):
                good.append((geo_rank[zip_geo_quality(m.get("geo_szint",""))],m,lat,lon))
        good.sort(key=lambda v:v[0])
        origin=good[0] if good else None
        lat,lon=(origin[2],origin[3]) if origin else (None,None)
        level=origin[1].get("geo_szint","") if origin else "nincs"
        site={
            "site_id":fixed_id("EDU",address),"address_key":address,
            "name":join_sorted(m.get("name","") for m in members),
            "address":members[0].get("address", ""),
            "member_names":[m.get("name", "") for m in members],
            "addresses":[m.get("address", "") for m in members],
            "source_rows":len(members),"registry_ids":join_sorted(m.get("registry_key","") for m in members),
            "sources":join_sorted(m.get("source","") for m in members),
            "kinds":join_sorted(kinds),"pansim_type":category,"role_note":role,
            "original_latitude":lat,"original_longitude":lon,
            "latitude":lat,"longitude":lon,"geo_szint":level,
            "geo_quality":zip_geo_quality(level),
            "anchor_osm_poi_id":"","anchor_distance_m":"","anchor_decision":"ZIP_GEOCODE_USED",
        }
        cand=osm_education_candidates(site,edu_osm)
        candidates.extend(cand)
        accepted=next((c for c in cand if c["eligible_for_provisional_anchor"]),None)
        if accepted and accepted["candidate_osm_id"] not in used_anchors:
            site["latitude"]=accepted["candidate_latitude"]
            site["longitude"]=accepted["candidate_longitude"]
            site["anchor_osm_poi_id"]=accepted["candidate_osm_id"]
            site["anchor_distance_m"]=accepted["distance_m"]
            site["anchor_decision"]="OSM_SAME_ADDRESS_OR_NAME_ANCHOR_PROVISIONAL"
            used_anchors[accepted["candidate_osm_id"]]=site["site_id"]
        elif accepted:
            site["anchor_decision"]="SAME_OSM_ANCHOR_USED_BY_OTHER_ADDRESS_REVIEW"
        if not good:
            site["anchor_decision"]="NO_VALID_COORDINATES"
        # Szándékosan cím alapján csoportosítunk, NEM koordináta alapján.
        if len(members)>1:
            site["role_note"] += ";SAME_ADDRESS_MULTIPLE_REGISTRY_ROWS_NOT_PROVEN_SAME_BUILDING"
        education.append(site)
    return education,candidates,groups


def healthcare_source_label(row,typ):
    return {
        "NEAK_GP":row.get("szolgaltato", ""),
        "NEAK_DENTIST":row.get("Szolgáltató neve", ""),
        "NEAK_OUTPATIENT":row.get("Rendelő megnevezése", "") or row.get("Járóbeteg-szakellátó intézmény neve", ""),
        "NEAK_INPATIENT":row.get("Osztály megnevezése", "") or row.get("Fekvőbeteg-szakellátó intézmény neve", ""),
    }[typ]


def build_healthcare_sites(archive,osm):
    grouped=defaultdict(list)
    for typ,member in NEAK_SOURCES.items():
        for r in zip_csv(archive,member):
            if norm(r.get("telepules", "")) != norm(SETTLEMENT_NAME): continue
            address=r.get("cim", "")
            key=norm_address(address)
            if not key: key=f"missing_{typ}_{len(grouped)}"
            grouped[key].append({
                "source":typ,"address":address,"label":healthcare_source_label(r,typ),
                "lat":number_or_none(r.get("lat")),"lon":number_or_none(r.get("lon")),
                "geo_szint":r.get("geo_szint", ""),
            })
    sites=[]; service_rows=[]
    hospitals=[p for p in osm if p["category"]=="12"]
    for address, members in sorted(grouped.items()):
        counts=Counter(m["source"] for m in members)
        inpatient=counts["NEAK_INPATIENT"]
        # Minden cím egy jelölt telephely, nem minden szolgáltatási sor egy épület.
        hospital=inpatient>0
        category="12" if hospital else "14"
        label=("Kórházi telephely" if hospital else "Orvosi / fogorvosi alapellátási telephely")
        geo_rank={"ADDRESS_LEVEL":0,"STREET_LEVEL":1,"COARSE_LEVEL":2,"UNKNOWN":3}
        valid=[]
        for m in members:
            if valid_coord(m["lat"],m["lon"]):
                valid.append((geo_rank[zip_geo_quality(m["geo_szint"])],m))
        valid.sort(key=lambda v:v[0])
        m=valid[0][1] if valid else None
        lat,lon=(m["lat"],m["lon"]) if m else (None,None)
        geolevel=m["geo_szint"] if m else "nincs"
        site_id=fixed_id("HEALTH",address)
        site={
            "site_id":site_id,"address_key":address,"name":label,"address":members[0]["address"],
            "pansim_type":category,"role_note":"", "source_rows":len(members),
            "sources":join_sorted(x["source"] for x in members),
            "service_types":join_sorted(k+":"+str(v) for k,v in counts.items()),
            "original_latitude":lat,"original_longitude":lon,
            "latitude":lat,"longitude":lon,"geo_szint":geolevel,
            "geo_quality":zip_geo_quality(geolevel),
            "anchor_osm_poi_id":"","anchor_distance_m":"", "anchor_decision":"ZIP_GEOCODE_USED",
        }
        if hospital and valid_coord(lat,lon):
            near=[(haversine(lat,lon,p["latitude"],p["longitude"]),p) for p in hospitals]
            near=[x for x in near if x[0] is not None]
            near.sort(key=lambda x:x[0])
            if near and near[0][0]<=HOSPITAL_MAX_SNAP_METERS and site["geo_quality"]=="ADDRESS_LEVEL":
                distance,p=near[0]
                site["anchor_osm_poi_id"]=p["poi_id"]
                site["anchor_distance_m"]=round(distance,1)
                # Az OSM-kórház megmarad; itt nem generálunk ugyanott új 'hospital' helyet.
                site["anchor_decision"]="EXISTING_OSM_HOSPITAL_LINK_PROVISIONAL"
                site["latitude"],site["longitude"]=p["latitude"],p["longitude"]
        if site["geo_quality"] in ("STREET_LEVEL","COARSE_LEVEL","UNKNOWN"):
            site["role_note"]="LOCATION_NEEDS_BUILDING_CHECK"
        if hospital and site["anchor_decision"]!="EXISTING_OSM_HOSPITAL_LINK_PROVISIONAL":
            site["role_note"] += ";SEPARATE_INPATIENT_ADDRESS_NOT_YET_VERIFIED"
        if counts["NEAK_GP"] or counts["NEAK_DENTIST"]:
            site["role_note"] += ";PRIMARY_CARE_DOCTOR_TYPE14_CANDIDATE"
        sites.append(site)
        for x in members:
            service_rows.append({
                "health_site_id":site_id,"normalized_address":address,
                "registered_address":x["address"],"source_type":x["source"],
                "label":x["label"],"geo_szint":x["geo_szint"]
            })
    return sites,service_rows


def build_combined_preview(osm, education, healthcare):
    combined=[]
    for p in osm:
        if p["category"] in ("3","44"):
            # Oktatást most a ZIP ír le; OSM oktatási hely csak jelölt/horgony.
            continue
        combined.append({
            "site_id":"POI:"+p["poi_id"],"source":"OSM_OTHER", "name":p["name"],
            "address":p["osm_address"],"pansim_type":p["category"],
            "role_note":"ORIGINAL_OSM_PRESERVED", "latitude":p["latitude"],
            "longitude":p["longitude"],"geo_quality":p["coordinate_method"],
            "anchor_osm_poi_id":p["poi_id"],"source_rows":1,
            "review_level":"NONE", "preview_status":"IN_PREVIEW",
        })
    for x in education:
        needs_review=x["geo_quality"]!="ADDRESS_LEVEL" or x["pansim_type"]!="3" or x["anchor_decision"]=="SAME_OSM_ANCHOR_USED_BY_OTHER_ADDRESS_REVIEW" or "NURSERY" in x["role_note"]
        combined.append({
            "site_id":x["site_id"],"source":"ZIP_EDUCATION", "name":x["name"],
            "address":x["address"],"pansim_type":x["pansim_type"],
            "role_note":x["role_note"],"latitude":x["latitude"],"longitude":x["longitude"],
            "geo_quality":x["geo_quality"],"anchor_osm_poi_id":x["anchor_osm_poi_id"],
            "source_rows":x["source_rows"],
            "review_level":"REVIEW" if needs_review else "INFO",
            "preview_status":"IN_PREVIEW" if valid_coord(x["latitude"],x["longitude"]) else "NO_COORDINATE",
        })
    for x in healthcare:
        if x["anchor_decision"]=="EXISTING_OSM_HOSPITAL_LINK_PROVISIONAL":
            # Fizikai hely már az OSM-ből szerepel; csak a hozzá kapcsolódó
            # szolgáltatásokat tartjuk meg a külön healthcare fájlban.
            continue
        if x["pansim_type"]=="12" and x["geo_quality"]!="ADDRESS_LEVEL":
            # Egyetlen, csak irányítószám-középpontra geokódolt fekvőbeteg rekord
            # nem bizonyít második fizikai kórházat. Csak a review fájlba kerül.
            continue
        low=x["geo_quality"]!="ADDRESS_LEVEL"
        combined.append({
            "site_id":x["site_id"],"source":"ZIP_NEAK", "name":x["name"],
            "address":x["address"],"pansim_type":x["pansim_type"],
            "role_note":x["role_note"],"latitude":x["latitude"],"longitude":x["longitude"],
            "geo_quality":x["geo_quality"],"anchor_osm_poi_id":x["anchor_osm_poi_id"],
            "source_rows":x["source_rows"],
            "review_level":"REVIEW" if low else "INFO",
            "preview_status":"IN_PREVIEW" if valid_coord(x["latitude"],x["longitude"]) else "NO_COORDINATE",
        })
    return combined


def write_outputs(osm, education, candidates, healthcare, health_rows, combined):
    OUTPUT_DIR.mkdir(parents=True,exist_ok=True)
    write_csv(OUTPUT_DIR/"01_mohacs_original_osm_subset.csv",osm,
        ["poi_id","name","category","amenity","osm_address","latitude","longitude","coordinate_method","osm_shop","osm_leisure"])
    edu_fields=["site_id","address_key","name","address","kinds","pansim_type","role_note","source_rows","registry_ids","sources","original_latitude","original_longitude","latitude","longitude","geo_szint","geo_quality","anchor_osm_poi_id","anchor_distance_m","anchor_decision"]
    write_csv(OUTPUT_DIR/"02_zip_education_address_sites.csv",education,edu_fields)
    health_fields=["site_id","address_key","name","address","pansim_type","source_rows","service_types","sources","original_latitude","original_longitude","latitude","longitude","geo_szint","geo_quality","anchor_osm_poi_id","anchor_distance_m","anchor_decision","role_note"]
    write_csv(OUTPUT_DIR/"03_neak_healthcare_address_sites.csv",healthcare,health_fields)
    combine_fields=["site_id","source","name","address","pansim_type","latitude","longitude","geo_quality","anchor_osm_poi_id","source_rows","preview_status","review_level","role_note"]
    write_csv(OUTPUT_DIR/"04_mohacs_combined_physical_site_preview.csv",combined,combine_fields)
    orig=Counter(p["category"] for p in osm)
    preview=Counter(p["pansim_type"] for p in combined if p["preview_status"]=="IN_PREVIEW")
    dist=[]
    for cat in sorted(set(orig)|set(preview),key=lambda x:(not x.isdigit(),int(x) if x.isdigit() else x)):
        a,b=orig[cat],preview[cat]
        dist.append({"pansim_type":cat,"original_osm_pois":a,"proposed_preview_sites":b,"change":b-a})
    write_csv(OUTPUT_DIR/"05_category_distribution_before_after.csv",dist,
        ["pansim_type","original_osm_pois","proposed_preview_sites","change"])
    write_csv(OUTPUT_DIR/"06_education_osm_anchor_candidates.csv",candidates,
        ["registry_site_id","registry_address","registry_names","candidate_osm_id","candidate_osm_name","candidate_osm_address","distance_m","name_similarity","same_address","address_conflict","eligible_for_provisional_anchor","candidate_latitude","candidate_longitude","osm_url"])
    write_csv(OUTPUT_DIR/"07_neak_services_to_address_sites.csv",health_rows,
        ["health_site_id","normalized_address","registered_address","source_type","label","geo_szint"])
    review=[]
    for e in combined:
        if e["review_level"]=="REVIEW" or e["preview_status"]!="IN_PREVIEW":
            review.append(e)
    # A felvetett "csak a legközelebbi koordinátához kötjük" módszer külön
    # összehasonlító forgatókönyv. Nem változtatjuk vele a tényleges előnézetet.
    naive=[]
    all_references=[("ZIP_EDUCATION",e) for e in education]+[("ZIP_NEAK",h) for h in healthcare]
    for src, r in all_references:
        dists=[]
        for p in osm:
            dd=haversine(r["original_latitude"],r["original_longitude"],p["latitude"],p["longitude"])
            if dd is not None: dists.append((dd,p))
        dists.sort(key=lambda t:t[0])
        expected=("3","44") if src=="ZIP_EDUCATION" else (str(r["pansim_type"]),)
        eligible=[(dd,p) for dd,p in dists if p["category"] in expected]
        near=dists[0] if dists else None
        compatible=eligible[0] if eligible else None
        naive.append({"registry_site_id":r["site_id"],"source":src,"registry_address":r["address"],
            "proposed_category":r["pansim_type"],"nearest_osm_id":near[1]["poi_id"] if near else "",
            "nearest_osm_name":near[1]["name"] if near else "",
            "nearest_osm_category":near[1]["category"] if near else "",
            "nearest_distance_m":round(near[0],1) if near else "",
            "same_category_as_requested":int(bool(near and near[1]["category"] in expected)),
            "nearest_compatible_osm_id":compatible[1]["poi_id"] if compatible else "",
            "nearest_compatible_distance_m":round(compatible[0],1) if compatible else "",
            "adopted_for_preview":"NO_AUTOMATIC_NEAREST_MATCH",
        })
    write_csv(OUTPUT_DIR/"11_naive_nearest_osm_test.csv",naive,
        ["registry_site_id","source","registry_address","proposed_category","nearest_osm_id",
         "nearest_osm_name","nearest_osm_category","nearest_distance_m",
         "same_category_as_requested","nearest_compatible_osm_id","nearest_compatible_distance_m",
         "adopted_for_preview"])
    # Kórházi címcsoportok: egy meglévő OSM-kórházhoz kapcsolt,
    # illetve külön bizonytalan (nem hozzáadott) rekord.
    for h in healthcare:
        is_linked=h["anchor_decision"]=="EXISTING_OSM_HOSPITAL_LINK_PROVISIONAL"
        is_unverified=h["pansim_type"]=="12" and h["geo_quality"]!="ADDRESS_LEVEL"
        if is_linked or is_unverified:
            review.append({"site_id":h["site_id"],"source":"ZIP_NEAK_HOSPITAL_ALREADY_LINKED" if is_linked else "ZIP_NEAK_UNVERIFIED_INPATIENT","name":h["name"],
                "address":h["address"],"pansim_type":"12","latitude":h["latitude"],"longitude":h["longitude"],
                "geo_quality":h["geo_quality"],"anchor_osm_poi_id":h["anchor_osm_poi_id"],
                "source_rows":h["source_rows"],"preview_status":"NOT_ADDED_DUPLICATE_HOSPITAL" if is_linked else "NOT_ADDED_UNVERIFIED_HOSPITAL",
                "review_level":"INFO" if is_linked else "REVIEW",
                "role_note":"NEAK_SERVICES_SHARE_OSM_HOSPITAL_CANDIDATE" if is_linked else "COARSE_GEOCODE_NOT_PROOF_OF_NEW_BUILDING"})
    write_csv(OUTPUT_DIR/"08_review_queue.csv",review,combine_fields)
    collisions=[]
    for i,a in enumerate(education):
        for b in education[i+1:]:
            pair_distance=haversine(a["original_latitude"],a["original_longitude"],b["original_latitude"],b["original_longitude"])
            if pair_distance is not None and pair_distance<=15 and a["address_key"]!=b["address_key"]:
                collisions.append({"site_id_a":a["site_id"],"address_a":a["address"],"kinds_a":a["kinds"],
                    "geo_szint_a":a["geo_szint"],"site_id_b":b["site_id"],"address_b":b["address"],
                    "kinds_b":b["kinds"],"geo_szint_b":b["geo_szint"],"distance_m":round(pair_distance,1),
                    "rule":"DIFFERENT_ADDRESS_SAME_POINT_DO_NOT_MERGE_AUTOMATICALLY"})
    write_csv(OUTPUT_DIR/"10_near_same_point_different_addresses.csv",collisions,
        ["site_id_a","address_a","kinds_a","geo_szint_a","site_id_b","address_b","kinds_b","geo_szint_b","distance_m","rule"])
    summary=[
        "25 - MOHÁCS: HELYSZÍN-SUBSET ÉS KOORDINÁTA-PRÓBA (NEM VÉGLEGES)",
        f"Országos OSM-ből szűrt mohácsi POI: {len(osm)}",
        f"Eltávolított elsődlegesen oktatási OSM-POI-k: {sum(p['category'] in ('3','44') for p in osm)}",
        f"ZIP oktatási telephelyek (csak aktív, címenként csoportosítva): {len(education)}",
        f"ZIP oktatási regisztersorok aktív csoportokban: {sum(x['source_rows'] for x in education)}",
        f"ZIP oktatási telephelyek OSM koordinátahorgonnyal (jelölt!): {sum(bool(x['anchor_osm_poi_id']) for x in education)}",
        f"NEAK szolgáltatási sorok Mohácson: {len(health_rows)}",
        f"NEAK címenként csoportosított szolgáltatási helyek: {len(healthcare)}",
        f"NEAK kórházi cím, amely meglévő OSM hospital helyhez kapcsolódik: {sum(x['anchor_decision']=='EXISTING_OSM_HOSPITAL_LINK_PROVISIONAL' for x in healthcare)}",
        f"Alacsony pontosságú, önálló kórházi helyszínként NEM felvett rekord: {sum(x['pansim_type']=='12' and x['geo_quality']!='ADDRESS_LEVEL' for x in healthcare)}",
        f"Különböző című, 15 méteren belül geokódolt oktatási helyszínpárok: {len(collisions)}",
        f"Naiv legközelebbi OSM más kategóriájú lenne: {sum(r['nearest_osm_id'] and not r['same_category_as_requested'] for r in naive)} / {len(naive)} ZIP-helyszín",
        f"Előnézeti fizikai helyszínek (koordinátával): {sum(x['preview_status']=='IN_PREVIEW' for x in combined)}",
        "", "KATEGÓRIA ELOSZLÁS, OSM -> ZIP PRIORITÁSÚ ELŐNÉZET:",
    ]
    for d in dist:
        summary.append(f"  {d['pansim_type']}: {d['original_osm_pois']} -> {d['proposed_preview_sites']}  (eltérés: {d['change']:+d})")
    summary.extend([
        "", "KORLÁTOK:",
        "- Csak Mohács; a PanSim-ban még nincs ágenshez helyszín rendelve.",
        "- A ZIP intézményi/NEAK sor nem egyenlő egy fizikai épülettel. Az azonos című helyek itt egy PILOT-helyszín-csoportot alkotnak.",
        "- A különböző házszámokat akkor sem olvasztjuk össze, ha a geokódolt koordinátájuk azonos.",
        "- Az OSM oktatási objektumok nem jelennek meg duplán; csak helyszínkoordináta-horgonyként működhetnek.",
        "- Az OSM poligon számított középpontja nem feltétlenül bejárat vagy épületszárny.",
        "- A kórházi NEAK rekordok egy közös OSM hospital jelölt alá kerülhetnek, nem 76 külön helyszínként.",
        "- A Véradó u. 1. alapellátás külön helyszín, NEM azonos a Szepessy tér 7. kórházzal.",
        "- A pontatlan Kossuth Lajos uca 64. fekvőbeteg-sor NEM generál második kórházat; felülvizsgálatban marad.",
        "- A Szepessy tér 6. / Szepessy Ignác tér 6. címváltozatot egy telephelyként csoportosítjuk; ez is PILOT-feltételezés.",
        "- A 11-es fájl bemutatja, mennyire félrevezethet a típusfüggetlen legközelebbi OSM-POI; a naiv találatokat NEM alkalmaztuk.",
        "- A cím/név szerinti OSM-egyezés csak valószínű jelölt, nem ellenőrzött épületazonosság.",
        "- A STREET_LEVEL / COARSE_LEVEL rekordok koordinátái nem épületszintűek; ne tekintsd véglegesnek.",
        "- A bölcsődei és csak egyéb oktatási funkciók PanSim-típusa ideiglenes modellezési döntés.",
        "- A NEAK nyilvántartás nem fedi le feltétlenül a magánklinikákat.",
        "- A meglévő forrásadatokat semmilyen formában nem írja felül.",
        "- NEM generál végleges PanSim agents.json vagy locations.json állományt.",
    ])
    (OUTPUT_DIR/"09_report_hu.txt").write_text("\n".join(summary)+"\n",encoding="utf-8")
    return summary


def main():
    for path in (OSM_CSV,REGISTRY_CSV,ZIP_FILE):
        if not path.is_file():
            raise FileNotFoundError(f"Nem található bemenet: {path}")
    print("25 - Mohács fizikai helyszínek előnézete. Forrásadatokat nem módosítjuk.")
    osm=load_mohacs_osm()
    education,candidates,_=build_education_sites(osm)
    with zipfile.ZipFile(ZIP_FILE) as z:
        healthcare,health_rows=build_healthcare_sites(z,osm)
    combined=build_combined_preview(osm,education,healthcare)
    summary=write_outputs(osm,education,candidates,healthcare,health_rows,combined)
    print("\n".join(summary[:15]))
    print("Kimeneti mappa:",OUTPUT_DIR)

if __name__=="__main__":
    main()
