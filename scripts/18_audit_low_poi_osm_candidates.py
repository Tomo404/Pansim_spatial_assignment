"""PanSim 18 - extended OSM audit for low-POI Hungarian settlements.

Read-only diagnostic: DOES NOT modify the national POI database.
Run with PyCharm > Run (no command-line arguments).

Requires: shapely, and 'osmium' (pyosmium) for the original .osm.pbf source.
  In PyCharm's interpreter terminal: python -m pip install osmium

The source is an OSM snapshot, not a live inventory of open businesses.
New OSM candidates must be reviewed BEFORE being admitted into PanSim.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import math
import re
import unicodedata
import time
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

from shapely.geometry import LineString, Point
from shapely.ops import polygonize, unary_union

ROOT = Path(__file__).resolve().parents[1]
LOW_COVERAGE_FILE = ROOT / "outputs/poi_low_coverage_audit/02_low_poi_settlements_0_to_3.csv"
BASELINE_FILE = ROOT / "outputs/poi_database_final/01_national_poi_database.csv"
# Existing project layout (as shown in PyCharm).
BOUNDARY_XML = ROOT / "data/raw_ghsl/hungary_filtered.osm"
# Prefer the known dated snapshot if the user downloads it from this chat.
FULL_PBF = ROOT / "data/raw_ghsl/hungary-260916.osm.pbf"
# Otherwise download an independent newer snapshot and keep its true filename.
AUTO_PBF = ROOT / "data/raw_ghsl/hungary-latest.osm.pbf"
PBF_DOWNLOAD_URL = "https://download.geofabrik.de/europe/hungary-latest.osm.pbf"
OUTPUT = ROOT / "outputs/poi_low_coverage_osm_audit_18"
CATEGORIZER_SCRIPT = ROOT / "scripts/11_prepare_poi_locations.py"

# Start with the nine 0-POI and five low-for-size P1 settlements.
RUN_SCOPE = "P1"        # P1 | ALL_LOW | KSH_LIST
KSH_LIST = ["30191"]  # Used only when RUN_SCOPE = "KSH_LIST" (Csér)
BATCH_OFFSET = 0       # For ALL_LOW, continue in successive batches
BATCH_SIZE = 25        # Important: do not load all 456 areas into RAM at once

# Full PBF is required for a true extended search.
# FILTERED_XML_DIAGNOSTIC is ONLY a smoke test and cannot recover filtered-out POIs.
OSM_SOURCE_MODE = "PBF_FULL"  # PBF_FULL | FILTERED_XML_DIAGNOSTIC
BUFFER_DEGREES = 0.002       # Only for loading nearby node geometry; NOT for POI assignment

# Extended candidates beyond original categorize.sql. These are REVIEW categories,
# NOT new approved PanSim codes.
EXTENDED_VALUES = {
    "tourism": {
        "attraction", "viewpoint", "gallery", "zoo", "aquarium", "theme_park",
        "hotel", "guest_house", "hostel", "motel", "apartment", "camp_site",
        "caravan_site", "picnic_site", "information", "artwork", "yes",
    },
    "historic": {
        "monument", "memorial", "castle", "ruins", "archaeological_site",
        "wayside_cross", "wayside_shrine", "fort", "battlefield", "tomb",
        "building", "church", "yes",
    },
    "amenity": {
        "fire_station", "social_centre", "social_facility", "bus_station",
        "community_centre", "public_bookcase", "childcare", "animal_shelter",
        "arts_centre", "shelter",
    },
    "office": {
        "company", "administrative", "insurance", "research", "educational_institution",
        "employment_agency", "travel_agent", "accountant", "architect", "estate_agent",
        "association", "ngo", "diplomatic", "it", "telecommunication",
    },
    "emergency": {"ambulance_station", "fire_station"},
    "club": {"sport", "social", "music", "scout", "youth"},
}
NONRESIDENTIAL_NAMED_BUILDINGS = {
    "commercial", "retail", "public", "civic", "school", "hospital",
    "industrial", "hotel", "office", "church", "warehouse",
}


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "").casefold())
    return " ".join(re.sub(r"[^a-z0-9]+", " ",
                           "".join(c for c in s if not unicodedata.combining(c))).split())


def rows_of(path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def write_csv(path, rows, columns):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def iter_osm_elements(path):
    """Stream OSM XML without retaining millions of empty ElementTree nodes."""
    context = ET.iterparse(path, events=("start", "end"))
    _, root = next(context)
    for event, e in context:
        if event == "end" and e.tag in ("node", "way", "relation"):
            yield e
            root.clear()


def load_targets():
    all_low = list(rows_of(LOW_COVERAGE_FILE))
    required = {"settlement_ksh_code", "settlement_name", "county_name",
                "agent_count", "total_pois", "review_priority"}
    if not all_low or not required.issubset(all_low[0]):
        raise ValueError("A 17-es CSV oszlopai hianyoznak: " + str(required))
    if RUN_SCOPE == "P1":
        selected = [r for r in all_low if r["review_priority"].startswith("P1_")]
    elif RUN_SCOPE == "KSH_LIST":
        wanted = {str(code).strip() for code in KSH_LIST}
        selected = [r for r in all_low if r["settlement_ksh_code"] in wanted]
        if {r["settlement_ksh_code"] for r in selected} != wanted:
            raise ValueError("Nem minden megadott KSH kod szerepel a 0-3 POI-s listaban.")
    elif RUN_SCOPE == "ALL_LOW":
        selected = all_low[BATCH_OFFSET: BATCH_OFFSET + BATCH_SIZE]
    else:
        raise ValueError("RUN_SCOPE: P1, ALL_LOW vagy KSH_LIST lehet.")
    if not selected:
        raise ValueError("Ures telepuleslista.")
    if len({r["settlement_ksh_code"] for r in selected}) != len(selected):
        raise ValueError("Duplikalt telepulesi KSH kod.")
    return selected


def load_old_categories():
    """Call the exact existing first-match logic instead of reimplementing it."""
    if not CATEGORIZER_SCRIPT.is_file():
        raise FileNotFoundError(f"Hianyzik a 11-es script: {CATEGORIZER_SCRIPT}")
    spec = importlib.util.spec_from_file_location("pansim_categorizer_11", CATEGORIZER_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.matches


def get_target_boundaries(targets):
    """Rebuild only the selected admin_level=8 polygons from filtered XML.

    A single name must identify exactly one OSM boundary. Ambiguous/missing
    boundaries are reported and excluded from automatic geometric matching.
    """
    by_name = defaultdict(list)
    for r in targets:
        by_name[norm(r["settlement_name"])].append(r)
    rels, required_way_ids, issues = [], set(), []
    print("[1/4] Reading OSM boundary relations...")
    for e in iter_osm_elements(BOUNDARY_XML):
        if e.tag == "relation":
            tags = {t.get("k"): t.get("v") for t in e.findall("tag")}
            if (tags.get("boundary") == "administrative" and
                    tags.get("admin_level") == "8" and norm(tags.get("name")) in by_name):
                members = [(m.get("ref"), m.get("role", "")) for m in e.findall("member")
                           if m.get("type") == "way"]
                rels.append({"name_key": norm(tags["name"]), "rel_id": e.get("id"),
                             "members": members})
                required_way_ids.update(wid for wid, _ in members)

    by_rel_name = defaultdict(list)
    for rel in rels:
        by_rel_name[rel["name_key"]].append(rel)
    chosen = []
    for key, match_targets in by_name.items():
        matches = by_rel_name.get(key, [])
        if len(match_targets) != 1 or len(matches) != 1:
            for r in match_targets:
                issues.append({"settlement_ksh_code": r["settlement_ksh_code"],
                               "settlement_name": r["settlement_name"],
                               "issue": "MISSING_OR_AMBIGUOUS_OSM_BOUNDARY",
                               "matching_osm_relations": ";".join(m["rel_id"] for m in matches)})
        else:
            chosen.append((match_targets[0], matches[0]))

    print("[2/4] Reading boundary ways...")
    ways, required_nodes = {}, set()
    for e in iter_osm_elements(BOUNDARY_XML):
        if e.tag == "way" and e.get("id") in required_way_ids:
            nd = [x.get("ref") for x in e.findall("nd")]
            ways[e.get("id")] = nd
            required_nodes.update(nd)

    print("[3/4] Reading boundary nodes...")
    node_coords = {}
    for e in iter_osm_elements(BOUNDARY_XML):
        if e.tag == "node" and e.get("id") in required_nodes:
            try:
                node_coords[e.get("id")] = (float(e.get("lon")), float(e.get("lat")))
            except (TypeError, ValueError):
                pass

    polygons = []
    for target, rel in chosen:
        outer, inner = [], []
        missing = 0
        for way_id, role in rel["members"]:
            ids = ways.get(way_id)
            if not ids or any(n not in node_coords for n in ids):
                missing += 1
                continue
            coord = [node_coords[n] for n in ids]
            if len(coord) < 2:
                continue
            if role == "inner":
                inner.append(LineString(coord))
            elif role in ("outer", ""):
                outer.append(LineString(coord))
        try:
            g = unary_union(list(polygonize(unary_union(outer)))) if outer else None
            if g is not None and not g.is_empty and inner:
                holes = list(polygonize(unary_union(inner)))
                if holes:
                    g = g.difference(unary_union(holes))
            if g is not None and not g.is_valid:
                g = g.buffer(0)
            if g is None or g.is_empty:
                raise ValueError("Nincs zarhato poligon")
            if missing:
                issues.append({"settlement_ksh_code": target["settlement_ksh_code"],
                               "settlement_name": target["settlement_name"],
                               "issue": f"PARTIAL_BOUNDARY_{missing}_MISSING_WAYS",
                               "matching_osm_relations": rel["rel_id"]})
                # Avoid accepting POIs with partial settlement boundaries.
                continue
            polygons.append({"meta": target, "geom": g, "rel_id": rel["rel_id"],
                             "bbox": g.bounds})
        except Exception as ex:
            issues.append({"settlement_ksh_code": target["settlement_ksh_code"],
                           "settlement_name": target["settlement_name"],
                           "issue": "GEOMETRY_ERROR: " + str(ex)[:100],
                           "matching_osm_relations": rel["rel_id"]})
    if not polygons:
        raise ValueError("Egyetlen teljes telepulespoligon sem epult fel.")
    return polygons, issues


def extended_matches(tags):
    evidence = []
    for key, allowed in EXTENDED_VALUES.items():
        val = tags.get(key, "")
        if val in allowed:
            evidence.append(f"{key}={val}")
    if (tags.get("building") in NONRESIDENTIAL_NAMED_BUILDINGS
            and tags.get("name")):
        evidence.append("named_building=" + tags["building"])
    return evidence


def status_flags(tags):
    flags = []
    if (tags.get("shop") in {"vacant", "empty", "closed"} or
            tags.get("opening_hours", "").strip().lower() in {"closed", "off", "no"}):
        flags.append("POSSIBLY_CLOSED_OR_VACANT")
    if any(k in tags for k in ("disused", "abandoned", "demolished", "razed", "proposed", "construction")):
        flags.append("INACTIVE_LIFECYCLE_TAG")
    if any(k.startswith(("disused:", "abandoned:", "demolished:",
                         "razed:", "proposed:", "construction:")) for k in tags):
        flags.append("INACTIVE_LIFECYCLE_PREFIX")
    if tags.get("access") in {"private", "no"}:
        flags.append("RESTRICTED_ACCESS")
    if "fixme" in tags:
        flags.append("FIXME_PRESENT")
    return flags


class Collector:
    """One OSM scan: node coordinates, way centers, relation approximate centers.

    Does not retain countrywide node locations: only those in selected boxes.
    Source must be sorted node -> way -> relation (usual OSM .pbf).
    """
    def __init__(self, polygons, baseline_ids, old_matcher):
        self.polygons = polygons
        self.existing_ids = baseline_ids
        self.old_matcher = old_matcher
        self.nodes = {}
        self.way_centers = {}
        self.candidates = []
        self.counts = Counter()
        self.seen_candidate_ids = set()
        minxs = [p["bbox"][0] for p in polygons]
        minys = [p["bbox"][1] for p in polygons]
        maxxs = [p["bbox"][2] for p in polygons]
        maxys = [p["bbox"][3] for p in polygons]
        self.bigbox = (min(minxs)-BUFFER_DEGREES, min(minys)-BUFFER_DEGREES,
                       max(maxxs)+BUFFER_DEGREES, max(maxys)+BUFFER_DEGREES)

    def near_any_box(self, lon, lat):
        a, b, c, d = self.bigbox
        if not (a <= lon <= c and b <= lat <= d):
            return False
        for p in self.polygons:
            xmin, ymin, xmax, ymax = p["bbox"]
            if (xmin-BUFFER_DEGREES <= lon <= xmax+BUFFER_DEGREES and
                    ymin-BUFFER_DEGREES <= lat <= ymax+BUFFER_DEGREES):
                return True
        return False

    def containing(self, lon, lat):
        pt = Point(lon, lat)
        result = []
        for p in self.polygons:
            a, b, c, d = p["bbox"]
            if a <= lon <= c and b <= lat <= d and p["geom"].covers(pt):
                result.append(p)
        return result

    def add_candidate(self, typ, osm_id, lat, lon, tags, method, geom_found, geom_total):
        if lat is None or lon is None or not tags:
            return
        if not self.near_any_box(lon, lat):
            return
        old = self.old_matcher(tags)
        ext = extended_matches(tags)
        if not old and not ext:
            return
        hits = self.containing(lon, lat)
        if not hits:
            return
        oid = f"{typ}/{osm_id}"
        if oid in self.seen_candidate_ids:
            return
        self.seen_candidate_ids.add(oid)
        flags = status_flags(tags)
        review = ("ALREADY_IN_BASELINE" if oid in self.existing_ids else
                  "ORIGINAL_RULE_MISSED_IN_BASELINE" if old else
                  "EXTENDED_CANDIDATE")
        quality = ("CAUTION_LIFECYCLE" if any("INACTIVE" in s or "CLOSED" in s for s in flags)
                   else "HIGH_ORIGINAL_RULE" if old
                   else "MEDIUM_EXTENDED_NAMED" if tags.get("name")
                   else "LOW_EXTENDED_UNNAMED")
        for p in hits:
            m = p["meta"]
            self.candidates.append({
                "settlement_ksh_code": m["settlement_ksh_code"],
                "settlement_name": m["settlement_name"],
                "county_name": m["county_name"],
                "baseline_pois": m["total_pois"],
                "agent_count": m["agent_count"],
                "poi_id": oid, "osm_type": typ, "osm_id": osm_id,
                "name": tags.get("name", ""), "latitude": round(lat, 8),
                "longitude": round(lon, 8), "coordinate_method": method,
                "geometry_nodes_found": geom_found, "geometry_nodes_total": geom_total,
                "original_pansim_codes": ";".join(old),
                "extended_evidence": ";".join(ext),
                "review_status": review, "review_quality": quality,
                "lifecycle_access_flags": ";".join(flags),
                "multiple_target_polygons": len(hits) > 1,
                "osm_url": f"https://www.openstreetmap.org/{typ}/{osm_id}",
                "osm_tags_json": json.dumps(tags, ensure_ascii=False, sort_keys=True),
            })
        self.counts["candidates_in_target_areas"] += 1

    def node(self, osm_id, lon, lat, tags):
        self.counts["nodes_seen"] += 1
        if not self.near_any_box(lon, lat):
            return
        self.nodes[int(osm_id)] = (lon, lat)
        if tags:
            self.add_candidate("node", osm_id, lat, lon, tags, "osm_node", 1, 1)

    def way(self, osm_id, refs, tags):
        self.counts["ways_seen"] += 1
        xy = [self.nodes[int(r)] for r in refs if int(r) in self.nodes]
        if not xy:
            return
        # Original 11 used means of available nodes; keep method transparent.
        lon = sum(x for x, _ in xy) / len(xy)
        lat = sum(y for _, y in xy) / len(xy)
        if not self.near_any_box(lon, lat):
            return
        self.way_centers[int(osm_id)] = (lon, lat)
        if tags:
            self.add_candidate("way", osm_id, lat, lon, tags,
                               "mean_of_available_way_nodes", len(xy), len(refs))

    def relation(self, osm_id, members, tags):
        self.counts["relations_seen"] += 1
        if not tags:
            return
        centers = [self.way_centers[int(ref)] for typ, ref in members
                   if typ == "w" and int(ref) in self.way_centers]
        if not centers:
            return
        lon = sum(x for x, _ in centers) / len(centers)
        lat = sum(y for _, y in centers) / len(centers)
        self.add_candidate("relation", osm_id, lat, lon, tags,
                           "mean_of_available_member_way_centers",
                           len(centers), sum(1 for typ, _ in members if typ == "w"))


def ensure_pbf_file():
    """Use the dated local PBF, or get the latest Geofabrik extract automatically.

    Interrupted downloads are saved as .part and can be resumed.  This fetches
    one nationwide snapshot only once, not once per target settlement.
    """
    if FULL_PBF.is_file() and FULL_PBF.stat().st_size > 50_000_000:
        print("Using original local OSM PBF:", FULL_PBF)
        return FULL_PBF
    if AUTO_PBF.is_file() and AUTO_PBF.stat().st_size > 50_000_000:
        print("Using downloaded OSM PBF:", AUTO_PBF)
        return AUTO_PBF

    AUTO_PBF.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(str(AUTO_PBF) + ".part")
    print("\nOSM PBF is missing. Downloading the Hungary extract from Geofabrik.")
    print("Source:", PBF_DOWNLOAD_URL)
    print("Destination:", AUTO_PBF)
    print("This is about 300+ MB, so it may take several minutes.")
    last_exception = None

    for attempt in range(1, 5):
        offset = temporary.stat().st_size if temporary.exists() else 0
        headers = {"User-Agent": "PanSim-POI-audit/1.0 (academic research)"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        request = Request(PBF_DOWNLOAD_URL, headers=headers)
        try:
            with urlopen(request, timeout=120) as response:
                status = response.status
                if offset and status != 206:
                    # Server ignored Range: discard the partial instead of duplicating bytes.
                    offset = 0
                mode = "ab" if offset and status == 206 else "wb"
                remaining = int(response.headers.get("Content-Length") or 0)
                expected_size = offset + remaining if remaining else None
                received = offset
                last_reported = received
                with temporary.open(mode) as out:
                    while True:
                        block = response.read(2 * 1024 * 1024)
                        if not block:
                            break
                        out.write(block)
                        received += len(block)
                        if received - last_reported >= 20 * 1024 * 1024:
                            if expected_size:
                                print(f"  Downloaded {received / 1048576:.0f} / "
                                      f"{expected_size / 1048576:.0f} MiB")
                            else:
                                print(f"  Downloaded {received / 1048576:.0f} MiB")
                            last_reported = received

            final_size = temporary.stat().st_size
            if expected_size and final_size != expected_size:
                raise IOError(f"Incomplete download: {final_size} of {expected_size} bytes")
            if final_size < 50_000_000:
                raise IOError(f"Downloaded file unexpectedly small ({final_size} bytes)")
            temporary.replace(AUTO_PBF)
            print(f"Download completed: {final_size / 1048576:.1f} MiB")
            return AUTO_PBF
        except (HTTPError, URLError, OSError, TimeoutError) as exc:
            last_exception = exc
            print(f"Download attempt {attempt}/4 failed: {exc}")
            if attempt < 4:
                time.sleep(3 * attempt)

    raise RuntimeError(
        "Could not download the OSM file automatically. "
        "Please check your internet or use the conversation attachment "
        "hungary-260916.osm.pbf instead. "
        f"Original error: {last_exception}"
    )


def scan_osm(collector):
    if OSM_SOURCE_MODE == "PBF_FULL":
        try:
            import osmium
        except ImportError as ex:
            raise RuntimeError("A szuretetlen PBF olvasasahoz telepitsd: pip install osmium\n"
                               "Ezt a PyCharm project interpretereben futtasd.") from ex
        pbf_path = ensure_pbf_file()

        class ReadPBF(osmium.SimpleHandler):
            def node(self, o):
                if o.location.valid():
                    t = {x.k: x.v for x in o.tags} if len(o.tags) else {}
                    collector.node(o.id, o.location.lon, o.location.lat, t)
            def way(self, o):
                refs = [n.ref for n in o.nodes]
                t = {x.k: x.v for x in o.tags} if len(o.tags) else {}
                collector.way(o.id, refs, t)
            def relation(self, o):
                members = [(m.type, m.ref) for m in o.members]
                t = {x.k: x.v for x in o.tags} if len(o.tags) else {}
                collector.relation(o.id, members, t)
        ReadPBF().apply_file(str(pbf_path), locations=False)
        return str(pbf_path)

    if OSM_SOURCE_MODE == "FILTERED_XML_DIAGNOSTIC":
        for e in iter_osm_elements(BOUNDARY_XML):
            if e.tag in ("node", "way", "relation"):
                if e.tag == "node":
                    try:
                        lon, lat = float(e.get("lon")), float(e.get("lat"))
                        if collector.near_any_box(lon, lat):
                            t = {x.get("k"): x.get("v") for x in e.findall("tag")}
                            collector.node(e.get("id"), lon, lat, t)
                    except (ValueError, TypeError):
                        pass
                elif e.tag == "way":
                    refs = [n.get("ref") for n in e.findall("nd")]
                    if any(int(r) in collector.nodes for r in refs):
                        t = {x.get("k"): x.get("v") for x in e.findall("tag")}
                        collector.way(e.get("id"), refs, t)
                else:
                    t = {x.get("k"): x.get("v") for x in e.findall("tag")}
                    if t:
                        collector.relation(e.get("id"),
                                           [(m.get("type", "")[:1], m.get("ref"))
                                            for m in e.findall("member")], t)
        return str(BOUNDARY_XML)

    raise ValueError("OSM_SOURCE_MODE: PBF_FULL vagy FILTERED_XML_DIAGNOSTIC")


CANDIDATE_COLUMNS = [
    "settlement_ksh_code", "settlement_name", "county_name", "baseline_pois",
    "agent_count", "poi_id", "osm_type", "osm_id", "name", "latitude",
    "longitude", "coordinate_method", "geometry_nodes_found", "geometry_nodes_total",
    "original_pansim_codes", "extended_evidence", "review_status", "review_quality",
    "lifecycle_access_flags", "multiple_target_polygons", "osm_url", "osm_tags_json",
]


def main():
    for f in (LOW_COVERAGE_FILE, BASELINE_FILE, BOUNDARY_XML):
        if not f.is_file():
            raise FileNotFoundError(f"Hianyzik: {f}")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    targets = load_targets()
    print(f"Selected: {len(targets)} settlements; mode={RUN_SCOPE}, OSM={OSM_SOURCE_MODE}")
    existing_ids, existing_by_code = set(), defaultdict(set)
    for r in rows_of(BASELINE_FILE):
        oid = r.get("poi_id", "").strip()
        if not oid or oid in existing_ids:
            raise ValueError("Hianyzo/duplikalt POI azonosito a vegleges bazisban")
        existing_ids.add(oid)
        existing_by_code[r.get("settlement_ksh_code", "")].add(oid)
    for target in targets:
        code = target["settlement_ksh_code"]
        if len(existing_by_code[code]) != int(target["total_pois"]):
            raise ValueError(f"A 17-es lista es a vegleges POI-adatbazis nem egyezik: {code}")

    polys, issues = get_target_boundaries(targets)
    good_codes = {p["meta"]["settlement_ksh_code"] for p in polys}
    print(f"Complete settlement polygons: {len(polys)}/{len(targets)}")
    collector = Collector(polys, existing_ids, load_old_categories())
    print("[4/4] Scanning OSM objects (PBF may take several minutes)...")
    source_path = scan_osm(collector)

    rows = sorted(collector.candidates, key=lambda r: (r["settlement_name"],
                  r["review_status"], r["poi_id"]))
    new = [r for r in rows if r["review_status"] != "ALREADY_IN_BASELINE"]
    existing_found = [r for r in rows if r["review_status"] == "ALREADY_IN_BASELINE"]
    new_by_code = defaultdict(list)
    seen_by_code = defaultdict(set)
    for r in new:
        new_by_code[r["settlement_ksh_code"]].append(r)
    for r in existing_found:
        seen_by_code[r["settlement_ksh_code"]].add(r["poi_id"])

    summary = []
    for r in targets:
        code = r["settlement_ksh_code"]
        added = new_by_code[code]
        old = existing_by_code[code]
        observed_old = seen_by_code[code] & old
        clean = [c for c in added if c["review_quality"] in
                 {"HIGH_ORIGINAL_RULE", "MEDIUM_EXTENDED_NAMED"} and
                 not c["multiple_target_polygons"]]
        summary.append({
            "settlement_ksh_code": code, "settlement_name": r["settlement_name"],
            "county_name": r["county_name"], "review_priority": r["review_priority"],
            "agent_count": int(r["agent_count"]),
            "original_pois": len(old),
            "baseline_objects_seen_in_snapshot": len(observed_old),
            "baseline_not_seen_in_target_polygon": len(old - observed_old) if code in good_codes else "",
            "new_original_rule_candidates": sum(c["review_status"] == "ORIGINAL_RULE_MISSED_IN_BASELINE" for c in added),
            "new_extended_candidates": sum(c["review_status"] == "EXTENDED_CANDIDATE" for c in added),
            "new_inactive_flagged": sum("CAUTION_LIFECYCLE" == c["review_quality"] for c in added),
            "new_candidates_all": len(added),
            "new_candidates_for_priority_review": len(clean),
            "possible_count_if_all_clean_accepted_NOT_FINAL": len(old) + len(clean),
            "boundary_status": "OK" if code in good_codes else "REVIEW_BOUNDARY",
        })
    summary.sort(key=lambda x: (int(x["original_pois"]), -int(x["agent_count"])))

    write_csv(OUTPUT / "01_new_osm_poi_candidates.csv", new, CANDIDATE_COLUMNS)
    write_csv(OUTPUT / "02_original_pois_found_in_osm.csv", existing_found, CANDIDATE_COLUMNS)
    write_csv(OUTPUT / "03_settlement_before_after_candidates.csv", summary, list(summary[0]))
    write_csv(OUTPUT / "04_boundary_review.csv", issues,
              ["settlement_ksh_code", "settlement_name", "issue", "matching_osm_relations"])
    tag_summary = Counter()
    for r in new:
        for label in r["extended_evidence"].split(";"):
            if label:
                tag_summary[label] += 1
        if r["original_pansim_codes"]:
            tag_summary["ORIGINAL_RULE:" + r["original_pansim_codes"].split(";")[0]] += 1
    tag_rows = [{"evidence": k, "new_poi_count": v} for k, v in tag_summary.most_common()]
    write_csv(OUTPUT / "05_new_candidate_evidence_summary.csv", tag_rows,
              ["evidence", "new_poi_count"])

    notes = [
        "PanSim 18 - extended OSM candidate audit (NOT a corrected POI database)",
        f"OSM source: {source_path}", f"Search mode: {OSM_SOURCE_MODE}",
        f"Target settlement count: {len(targets)}",
        f"Complete boundary count: {len(polys)}",
        f"New candidates: {len(new)}",
        "No existing POI files were modified.",
        "New candidates require manual approval and PanSim category decisions.",
        "The 'possible_count' is an upper-bound review scenario, NOT verified POIs.",
        "OSM snapshots are not a guaranteed up-to-date inventory of businesses.",
        "Closed shops, seasonal tourism, incomplete edits and lifecycle tags need review.",
        "Object identity is OSM type/id; one site may have multiple OSM objects.",
        "Node and way positions are approximate for building/complex geometries.",
        "Ways and relations require component geometry in the target bounding boxes.",
        "Missing baseline objects in this PBF is NOT evidence that a place closed.",
        "Incomplete/missing or ambiguous municipality boundaries are not auto assigned.",
        "Control group and 0-3 POI proportions need reevaluation after approval (script 19).",
    ]
    if OSM_SOURCE_MODE != "PBF_FULL":
        notes.append("WARNING: filtered XML cannot detect candidates removed by the original OSM filter!")
    (OUTPUT / "06_method_notes.txt").write_text("\n".join(notes) + "\n", encoding="utf-8")

    print("\nSummary by target settlement:")
    for s in summary:
        print(f"{s['settlement_name']:<24} old={s['original_pois']:>3} "
              f"new_original={s['new_original_rule_candidates']:>3} "
              f"new_extended={s['new_extended_candidates']:>3} "
              f"review={s['new_candidates_for_priority_review']:>3} "
              f"boundary={s['boundary_status']}")
    print(f"\nNew candidate rows: {len(new)}")
    print(f"Results written to: {OUTPUT}")


if __name__ == "__main__":
    main()
