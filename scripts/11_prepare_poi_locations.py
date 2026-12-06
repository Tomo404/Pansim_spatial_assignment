"""
11_prepare_poi_locations.py

Build a national POI catalogue from Zora's filtered OpenStreetMap XML.
Uses standard-library XML parsing; no PostgreSQL or osm2pgsql required.
Classification follows the ORDER of rules in categorize.sql (first match wins).
Preserves original OSM tags and ALL matching category codes.

Run with PyCharm's Run button. Put the input at data/raw_osm/hungary_filtered.osm,
or edit OSM_PATH below. No command-line arguments required.

IMPORTANT: POI point positions for ways/relations are approximate representative
locations, not precise building entrance addresses. Settlement and GHSL matching
are separate later steps. No name-only guess is auto accepted as category.
"""
from __future__ import annotations

import csv
import json
import math
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OSM_PATH = PROJECT_ROOT / "data" / "raw_ghsl" / "hungary_filtered.osm"
OUTPUT_DIR = PROJECT_ROOT / "outputs" / "poi_preparation"

# When testing, set to an integer such as 10000 (number of OSM root elements).
# Leave None for the complete file.
MAX_ELEMENTS = None

# Keep POIs with recognized category, and interesting uncategorized POI candidates.
REVIEW_UNCLASSIFIED = True

RULE_LABELS = {
    "3": "education_school_kindergarten",
    "4": "industrial_or_office_building",
    "5": "food_drink",
    "6": "culture_evening",
    "7": "retail_services",
    "9": "worship",
    "10": "recreation_outdoors",
    "11": "prison",
    "12": "hospital",
    "14": "general_practice",
    "8": "other_services_healthcare",
    "22": "nursing_home",
    "44": "university_college",
}
RULE_ORDER = list(RULE_LABELS)

RECREATION_EXCLUDED = {
    "beach_resort", "bandstand", "disc_golf_course", "dog_park", "fishing",
    "fitness_station", "garden", "nature_reserve", "park", "pitch",
}
FOOD = {"bar", "biergarten", "cafe", "fast_food", "food_court", "pub", "restaurant"}
CULTURE = {"arts_centre", "cinema", "community_centre", "conference_centre", "events_venue",
           "exhibition_centre", "music_venue", "nightclub", "theatre"}
SERVICES = {"bank", "courthouse", "fuel", "marketplace", "pharmacy", "police", "post_office", "townhall"}
OTHER_SERVICES = {"dentist", "doctors", "clinic", "community_centre", "driving_school",
                  "library", "language_school", "music_school"}
CANDIDATE_KEYS = {
    "amenity", "shop", "craft", "office", "industrial", "leisure", "healthcare",
    "healthcare:speciality", "tourism", "social_facility", "social_facility:for",
    "sport", "historic", "emergency", "club", "building",
}


def matches(t: dict[str, str]) -> list[str]:
    """Replicate the categorize.sql ordered rules; return all potential matches."""
    a = t.get("amenity")
    l = t.get("leisure")
    hc = t.get("healthcare")
    spec = t.get("healthcare:speciality")
    result = []
    if a in {"kindergarten", "school"}:
        result.append("3")
    if "industrial" in t or t.get("building") == "office":
        result.append("4")
    if a in FOOD:
        result.append("5")
    if a in CULTURE:
        result.append("6")
    if ("shop" in t or "craft" in t or t.get("office") == "government"
            or a in SERVICES or hc == "pharmacy"):
        result.append("7")
    if a == "place_of_worship":
        result.append("9")
    if l in RECREATION_EXCLUDED or a == "public_bath":
        result.append("10")
    if a == "prison":
        result.append("11")
    if a == "hospital":
        result.append("12")
    if ((spec is not None and ("general" in spec or "paediatrics" in spec))
            or (spec is None and (a == "doctors" or hc == "doctor"))):
        result.append("14")
    # SQL: leisure NOT IN (...) does NOT match NULL.
    if (a in OTHER_SERVICES or t.get("office") == "lawyer" or t.get("tourism") == "museum"
            or (l is not None and l not in RECREATION_EXCLUDED)
            or spec is not None or hc is not None):
        result.append("8")
    if t.get("social_facility") == "nursing_home" or t.get("social_facility:for") == "senior":
        result.append("22")
    if a in {"university", "college"}:
        result.append("44")
    return result


def likely_poi(t: dict[str, str]) -> bool:
    if not t:
        return False
    return any(k in t for k in CANDIDATE_KEYS) and not (
        set(t) & CANDIDATE_KEYS == {"building"} and t.get("building") in {"yes", "residential", "house", "apartments"}
    )


def source_objects(path: Path):
    """Stream OSM root elements without holding its full XML tree in memory."""
    it = ET.iterparse(path, events=("start", "end"))
    _, root = next(it)
    count = 0
    for event, obj in it:
        if event != "end" or obj.tag not in {"node", "way", "relation"}:
            continue
        count += 1
        if MAX_ELEMENTS is not None and count > MAX_ELEMENTS:
            break
        yield obj
        root.clear()


def tags_of(element) -> dict[str, str]:
    return {x.get("k"): x.get("v") for x in element.findall("tag") if x.get("k")}


def average_coordinate(refs, node_coordinates):
    found = [node_coordinates[r] for r in refs if r in node_coordinates]
    if not found:
        return (None, None, 0, len(refs))
    return (sum(p[0] for p in found) / len(found),
            sum(p[1] for p in found) / len(found), len(found), len(refs))


def main():
    if not OSM_PATH.exists():
        raise FileNotFoundError(f"OSM file not found: {OSM_PATH}")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    catalog_path = OUTPUT_DIR / "01_national_poi_catalog.csv"
    summary_path = OUTPUT_DIR / "02_poi_category_summary.csv"
    multiple_path = OUTPUT_DIR / "03_multicategory_pois.csv"
    review_path = OUTPUT_DIR / "04_unclassified_poi_review.csv"
    diagnostics_path = OUTPUT_DIR / "05_processing_diagnostics.csv"

    # OSM ordering: nodes first, then ways, then relations.
    # Store node coords for way geometry; compute approximate way centers for relations.
    node_coordinates = {}
    way_centers = {}
    counters = Counter()
    category_counters = Counter()
    unclassified_tags = Counter()

    base_columns = [
        "osm_type", "osm_id", "poi_id", "name", "latitude", "longitude", "coordinate_method",
        "geometry_nodes_found", "geometry_nodes_total", "primary_pansim_category",
        "primary_category_label", "all_matching_categories", "category_count",
        "classification_status", "amenity", "shop", "office", "building", "leisure", "tourism",
        "healthcare", "social_facility", "sport", "osm_tags_json",
    ]

    with (catalog_path.open("w", encoding="utf-8-sig", newline="") as fc,
          multiple_path.open("w", encoding="utf-8-sig", newline="") as fm,
          review_path.open("w", encoding="utf-8-sig", newline="") as fr):
        writer = csv.DictWriter(fc, fieldnames=base_columns)
        multi_writer = csv.DictWriter(fm, fieldnames=base_columns)
        review_writer = csv.DictWriter(fr, fieldnames=base_columns)
        for w in (writer, multi_writer, review_writer):
            w.writeheader()

        for obj in source_objects(OSM_PATH):
            typ = obj.tag
            osm_id = obj.get("id")
            tags = tags_of(obj)
            counters[f"all_{typ}"] += 1
            lat, lon = None, None
            coord_method = "missing"
            found = total = 0

            if typ == "node":
                try:
                    lat, lon = float(obj.get("lat")), float(obj.get("lon"))
                    node_coordinates[osm_id] = (lat, lon)
                    coord_method = "osm_node"
                    found = total = 1
                except (ValueError, TypeError):
                    pass
            elif typ == "way":
                refs = [r.get("ref") for r in obj.findall("nd")]
                lat, lon, found, total = average_coordinate(refs, node_coordinates)
                if lat is not None:
                    way_centers[osm_id] = (lat, lon)
                    coord_method = "mean_of_way_nodes"
            else:
                # Relation representative location: average available member-way centers.
                members = [m.get("ref") for m in obj.findall("member") if m.get("type") == "way"]
                centers = [way_centers[r] for r in members if r in way_centers]
                found, total = len(centers), len(members)
                if centers:
                    lat = sum(p[0] for p in centers) / found
                    lon = sum(p[1] for p in centers) / found
                    coord_method = "mean_of_member_way_centers"

            all_codes = matches(tags)
            if not all_codes and (not REVIEW_UNCLASSIFIED or not likely_poi(tags)):
                continue
            counters["selected_poi_candidates"] += 1
            if all_codes:
                counters["classified_objects"] += 1
                for code in all_codes:
                    category_counters[(code, "all_matches")] += 1
                category_counters[(all_codes[0], "primary")] += 1
            else:
                counters["unclassified_candidates"] += 1
                for key in ("amenity", "shop", "leisure", "tourism", "sport", "building"):
                    if key in tags:
                        unclassified_tags[(key, tags[key])] += 1
            if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                counters["candidates_without_coordinate"] += 1
            else:
                counters["candidates_with_coordinate"] += 1
            if len(all_codes) > 1:
                counters["multicategory_objects"] += 1

            record = {
                "osm_type": typ, "osm_id": osm_id, "poi_id": f"{typ}/{osm_id}",
                "name": tags.get("name", ""), "latitude": lat, "longitude": lon,
                "coordinate_method": coord_method, "geometry_nodes_found": found,
                "geometry_nodes_total": total, "primary_pansim_category": all_codes[0] if all_codes else "",
                "primary_category_label": RULE_LABELS.get(all_codes[0], "") if all_codes else "",
                "all_matching_categories": ";".join(all_codes), "category_count": len(all_codes),
                "classification_status": "CLASSIFIED" if all_codes else "REVIEW_UNCLASSIFIED",
                "amenity": tags.get("amenity", ""), "shop": tags.get("shop", ""),
                "office": tags.get("office", ""), "building": tags.get("building", ""),
                "leisure": tags.get("leisure", ""), "tourism": tags.get("tourism", ""),
                "healthcare": tags.get("healthcare", ""), "social_facility": tags.get("social_facility", ""),
                "sport": tags.get("sport", ""), "osm_tags_json": json.dumps(tags, ensure_ascii=False),
            }
            writer.writerow(record)
            if len(all_codes) > 1:
                multi_writer.writerow(record)
            if not all_codes:
                review_writer.writerow(record)

    with summary_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["category_code", "category_label", "primary_object_count", "all_matches_object_count"])
        for code in RULE_ORDER:
            w.writerow([code, RULE_LABELS[code], category_counters[(code, "primary")],
                        category_counters[(code, "all_matches")]])

    with diagnostics_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["metric", "value"])
        for key, value in sorted(counters.items()):
            w.writerow([key, value])
        w.writerow(["source_file", str(OSM_PATH)])
        w.writerow(["max_elements", str(MAX_ELEMENTS)])
        w.writerow(["position_method_notice", "Ways/relations use approximate mean coordinates, not geometric centroids or entrances"])
        w.writerow(["source_category_notice", "Rules mimic SQL priority; no category assigned by name inference"])
        for (key, val), n in unclassified_tags.most_common(30):
            w.writerow([f"unclassified_tag_{key}={val}", n])

    print("POI catalogue generation finished")
    print(f"Classified POIs: {counters['classified_objects']:,}")
    print(f"Multi-category POIs: {counters['multicategory_objects']:,}")
    print(f"Unclassified candidates for review: {counters['unclassified_candidates']:,}")
    print(f"Candidates without location: {counters['candidates_without_coordinate']:,}")
    for file in (catalog_path, summary_path, multiple_path, review_path, diagnostics_path):
        print(f"Wrote: {file}")


if __name__ == "__main__":
    main()
