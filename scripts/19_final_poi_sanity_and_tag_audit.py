"""PanSim 19: final POI sanity check + purposeful OSM tag discovery.

PyCharm > Run; no CLI arguments. Requires only standard Python libraries,
plus 'osmium' for nationwide PBF scan (pip install osmium).
DOES NOT edit the baseline POI catalogue or assign POIs to settlements.

The nationwide PBF inventory CANNOT establish settlement-specific missing POIs:
no geometry/KSH mapping is made here. OSM snapshots may differ by date.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import hashlib
from datetime import datetime, timezone
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "outputs/poi_database_final"
COVERAGE = ROOT / "outputs/poi_low_coverage_audit"
AUDIT18 = ROOT / "outputs/poi_low_coverage_osm_audit_18"
OUTPUT = ROOT / "outputs/poi_final_sanity_19"

NATIONAL_FILE = DATA / "01_national_poi_database.csv"
SETTLEMENT_FILE = DATA / "02_poi_counts_by_settlement.csv"
LOW_FILE = COVERAGE / "02_low_poi_settlements_0_to_3.csv"
AUDIT18_FILE = AUDIT18 / "01_new_osm_poi_candidates.csv"
CATEGORIZER = ROOT / "scripts/11_prepare_poi_locations.py"
PBF_OPTIONS = [
    ROOT / "data/raw_ghsl/hungary-latest.osm.pbf",
    ROOT / "data/raw_ghsl/hungary-260916.osm.pbf",
    ROOT / "data/raw_osm/hungary-latest.osm.pbf",
    ROOT / "data/raw_osm/hungary-260916.osm.pbf",
]
RUN_PBF_TAG_DISCOVERY = True  # False: only the CSV sanity checks
EXAMPLE_LIMIT_PER_TAG = 4

# Curated functions with everyday practical purposes, NOT exhaustive OSM coverage.
# A tag can be relevant for PanSim even if it is not a separate category.
# Priority labels are REVIEW suggestions, not decisions by the model supervisor.
TAG_RULES = {
    "amenity": {
        "atm": ("FINANCE", "HIGH"),
        "parcel_locker": ("PARCEL_SERVICE", "HIGH"),
        "post_box": ("POSTAL_SERVICE", "MEDIUM"),
        "veterinary": ("HEALTH_SERVICE", "HIGH"),
        "childcare": ("CHILDCARE", "HIGH"),
        "social_facility": ("SOCIAL_SERVICE", "HIGH"),
        "food_bank": ("SOCIAL_SERVICE", "HIGH"),
        "soup_kitchen": ("SOCIAL_SERVICE", "MEDIUM"),
        "car_wash": ("VEHICLE_SERVICE", "MEDIUM"),
        "vehicle_inspection": ("VEHICLE_SERVICE", "MEDIUM"),
        "charging_station": ("VEHICLE_SERVICE", "MEDIUM"),
        "bureau_de_change": ("FINANCE", "MEDIUM"),
        "recycling": ("WASTE_DROP_OFF", "LOW"),
        "waste_disposal": ("WASTE_DROP_OFF", "LOW"),
        "taxi": ("TRANSPORT_SEPARATE", "SEPARATE"),
        "bus_station": ("TRANSPORT_SEPARATE", "SEPARATE"),
        "ferry_terminal": ("TRANSPORT_SEPARATE", "SEPARATE"),
        "fire_station": ("EMERGENCY_WORKPLACE", "MEDIUM"),
        # Controls: should normally be recognized already by the old rules.
        "bank": ("FINANCE", "CONTROL"),
        "post_office": ("POSTAL_SERVICE", "CONTROL"),
        "school": ("EDUCATION", "CONTROL"),
        "doctors": ("HEALTH_SERVICE", "CONTROL"),
        "pharmacy": ("HEALTH_SERVICE", "CONTROL"),
    },
    "office": {
        "company": ("WORKPLACE", "HIGH"),
        "administrative": ("ADMIN_SERVICE", "HIGH"),
        "insurance": ("FINANCE", "HIGH"),
        "employment_agency": ("ADMIN_SERVICE", "HIGH"),
        "accountant": ("PROFESSIONAL_SERVICE", "MEDIUM"),
        "estate_agent": ("PROFESSIONAL_SERVICE", "MEDIUM"),
        "research": ("WORKPLACE", "MEDIUM"),
        "educational_institution": ("EDUCATION", "MEDIUM"),
        "it": ("WORKPLACE", "MEDIUM"),
        "telecommunication": ("WORKPLACE", "MEDIUM"),
        "government": ("ADMIN_SERVICE", "CONTROL"),
    },
    "emergency": {
        "ambulance_station": ("EMERGENCY_WORKPLACE", "MEDIUM"),
        "fire_station": ("EMERGENCY_WORKPLACE", "MEDIUM"),
    },
    "railway": {
        "station": ("TRANSPORT_SEPARATE", "SEPARATE"),
        "halt": ("TRANSPORT_SEPARATE", "SEPARATE"),
    },
    "public_transport": {
        "station": ("TRANSPORT_SEPARATE", "SEPARATE"),
    },
    # Wildcard, but only for this clearly service-oriented tag family.
    "social_facility": {"*": ("SOCIAL_SERVICE", "HIGH")},
}

# Types already examined by the *extended* search in script 18.
# 'IN_18_SCOPE' does NOT imply it was found or originally categorized.
IN_18_SCOPE = {
    ("amenity", "childcare"), ("amenity", "social_facility"),
    ("amenity", "bus_station"), ("amenity", "fire_station"),
    ("office", "company"), ("office", "administrative"),
    ("office", "insurance"), ("office", "employment_agency"),
    ("office", "accountant"), ("office", "estate_agent"),
    ("office", "research"), ("office", "educational_institution"),
    ("office", "it"), ("office", "telecommunication"),
    ("emergency", "ambulance_station"), ("emergency", "fire_station"),
}


# ---------- File helpers ----------
def read_rows(path: Path):
    if not path.is_file():
        raise FileNotFoundError(f"Missing input: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def write_rows(name: str, rows: list[dict], columns: list[str]):
    path = OUTPUT / name
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(f"  {name}: {len(rows)} rows")


def check(results, label, passed, info):
    results.append({"check": label, "status": "PASS" if passed else "FAIL", "detail": info})


def json_tags(row):
    try:
        t = json.loads(row.get("osm_tags_json", "") or "{}")
        return t if isinstance(t, dict) else {}
    except json.JSONDecodeError:
        return {}


def lifecycle_flags(tags):
    flags = []
    if tags.get("shop") in {"vacant", "closed", "empty"}:
        flags.append("VACANT_OR_CLOSED_SHOP")
    if tags.get("opening_hours", "").lower() in {"closed", "off", "no"}:
        flags.append("CLOSED_OPENING_HOURS")
    if any(k.startswith(("disused:", "abandoned:", "demolished:",
                         "razed:", "proposed:", "construction:")) for k in tags):
        flags.append("INACTIVE_LIFECYCLE_PREFIX")
    if any(k in tags for k in ("disused", "abandoned", "demolished", "razed")):
        flags.append("INACTIVE_LIFECYCLE_TAG")
    if tags.get("access") in {"private", "no"}:
        flags.append("RESTRICTED_ACCESS")
    return ";".join(flags)


def load_categorizer():
    if not CATEGORIZER.is_file():
        raise FileNotFoundError(f"Missing original PanSim categorizer: {CATEGORIZER}")
    spec = importlib.util.spec_from_file_location("pansim11_for_audit19", CATEGORIZER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.matches


def matching_tags(tags):
    hits = []
    for key, options in TAG_RULES.items():
        val = tags.get(key)
        if val is None:
            continue
        feature = options.get(val) or options.get("*")
        if feature and val not in {"", "no", "none"}:
            hits.append((key, val, feature[0], feature[1]))
    return hits


def purpose18(tags, row):
    a, s, o = tags.get("amenity", ""), tags.get("shop", ""), tags.get("office", "")
    if a in {"school", "kindergarten", "doctors", "clinic", "dentist",
             "hospital", "pharmacy", "townhall", "post_office", "bank", "childcare"}:
        return "CORE_DAILY_PURPOSE"
    if s and s not in {"vacant", "closed", "empty", "lottery"}:
        return "CORE_DAILY_PURPOSE"
    if tags.get("social_facility") or a == "social_facility":
        return "CORE_DAILY_PURPOSE"
    if o in {"government", "administrative", "insurance", "employment_agency"}:
        return "CORE_DAILY_PURPOSE"
    if a in {"community_centre"} or s == "lottery":
        return "SECONDARY_OR_OCCASIONAL"
    if tags.get("leisure") or tags.get("historic") or tags.get("tourism"):
        return "RECREATIONAL_OR_HISTORIC"
    if tags.get("building") == "office" or tags.get("industrial"):
        return "WORKPLACE_REVIEW"
    return "OTHER_REVIEW"


def baseline_and_sanity():
    settlements = list(read_rows(SETTLEMENT_FILE))
    low = list(read_rows(LOW_FILE))
    checks = []
    key_codes = [r.get("settlement_ksh_code", "") for r in settlements]
    check(checks, "unique_3177_settlements", len(settlements) == 3177 and
          len(set(key_codes)) == len(key_codes) and all(key_codes), str(len(settlements)))
    settlement_map = {r["settlement_ksh_code"]: r for r in settlements}
    expected = {k: int(r["total_pois"]) for k, r in settlement_map.items()}
    actual = Counter()
    category_counts = Counter()
    baseline_ids = set()
    inactive_examples = []
    inactive_total = 0
    malformed_tags = 0
    missing_coord = 0
    duplicate_ids = 0
    print("[1/3] Reading national baseline POI database...")
    for row in read_rows(NATIONAL_FILE):
        oid = row.get("poi_id", "")
        if not oid or oid in baseline_ids:
            duplicate_ids += 1
        baseline_ids.add(oid)
        code = row.get("settlement_ksh_code", "")
        actual[code] += 1
        category_counts[row.get("primary_pansim_category", "")] += 1
        if not row.get("latitude") or not row.get("longitude"):
            missing_coord += 1
        tags = json_tags(row)
        if not tags:
            malformed_tags += 1
        flags = lifecycle_flags(tags)
        if flags:
            inactive_total += 1
            if len(inactive_examples) < 300:
                inactive_examples.append({
                    "poi_id": oid, "settlement_name": row.get("settlement_name", ""),
                    "name": row.get("name", ""), "flags": flags,
                    "shop": tags.get("shop", ""), "amenity": tags.get("amenity", ""),
                    "osm_url": "https://www.openstreetmap.org/" + oid,
                })
    check(checks, "export_total_144541", sum(actual.values()) == 144541,
          f"observed={sum(actual.values())}")
    check(checks, "unique_export_ids", duplicate_ids == 0, f"duplicates={duplicate_ids}")
    check(checks, "valid_settlement_codes", set(actual).issubset(set(expected)),
          f"unknown={len(set(actual)-set(expected))}")
    mismatches = [code for code in expected if expected[code] != actual[code]]
    check(checks, "settlement_counts_recomputed", not mismatches,
          f"mismatching_settlements={len(mismatches)}")
    check(checks, "coordinates_present", missing_coord == 0, f"missing={missing_coord}")
    low_codes = [r["settlement_ksh_code"] for r in low]
    check(checks, "low_coverage_456_unique", len(low) == 456 and len(set(low_codes)) == len(low),
          f"observed={len(low)}")
    low_bad = [r for r in low if (r["settlement_ksh_code"] not in expected or
               int(r["total_pois"]) != expected[r["settlement_ksh_code"]] or
               int(r["total_pois"]) > 3)]
    check(checks, "low_coverage_counts_match", not low_bad, f"mismatches={len(low_bad)}")
    check(checks, "low_coverage_9_zero", sum(int(r["total_pois"]) == 0 for r in low) == 9,
          f"zero={sum(int(r['total_pois']) == 0 for r in low)}")
    check(checks, "low_coverage_90_one", sum(int(r["total_pois"]) == 1 for r in low) == 90,
          f"one={sum(int(r['total_pois']) == 1 for r in low)}")

    write_rows("01_validation_checks.csv", checks,
               ["check", "status", "detail"])
    write_rows("02_low_coverage_review.csv", low, list(low[0]))
    priorities = sorted([r for r in low if r["review_priority"].startswith("P1_")],
                        key=lambda r: (-int(r["agent_count"]), int(r["total_pois"])))
    write_rows("03_priority_settlements.csv", priorities, list(priorities[0]))
    write_rows("04_lifecycle_review_examples.csv", inactive_examples,
               ["poi_id", "settlement_name", "name", "flags", "shop", "amenity", "osm_url"])
    return baseline_ids, checks, sum(actual.values()), inactive_total, malformed_tags, len(low)


def inspect_18():
    print("[2/3] Reviewing the 18th script's candidates...")
    rows = []
    for r in read_rows(AUDIT18_FILE):
        tags = json_tags(r)
        flags = lifecycle_flags(tags)
        purpose = purpose18(tags, r)
        if flags and any(t in flags for t in ("VACANT", "CLOSED", "INACTIVE")):
            action = "CHECK_INACTIVE_FIRST"
        elif purpose == "CORE_DAILY_PURPOSE":
            action = "HIGH_PRIORITY_MANUAL_REVIEW"
        elif purpose == "WORKPLACE_REVIEW":
            action = "WORKPLACE_REVIEW"
        elif purpose == "RECREATIONAL_OR_HISTORIC":
            action = "EXCLUDE_UNLESS_APPROVED"
        else:
            action = "LOWER_PRIORITY_REVIEW"
        rows.append({
            "settlement_name": r.get("settlement_name", ""),
            "settlement_ksh_code": r.get("settlement_ksh_code", ""),
            "poi_id": r.get("poi_id", ""), "name": r.get("name", ""),
            "old_classification": r.get("original_pansim_codes", ""),
            "review_status_18": r.get("review_status", ""),
            "purpose_group_19": purpose, "suggested_action": action,
            "lifecycle_flags": flags, "osm_url": r.get("osm_url", ""),
            "osm_tags_json": r.get("osm_tags_json", ""),
        })
    rows.sort(key=lambda r: (r["suggested_action"] != "HIGH_PRIORITY_MANUAL_REVIEW",
                             r["settlement_name"], r["poi_id"]))
    write_rows("05_review_script18_candidates.csv", rows, [
        "settlement_name", "settlement_ksh_code", "poi_id", "name",
        "old_classification", "review_status_18", "purpose_group_19",
        "suggested_action", "lifecycle_flags", "osm_url", "osm_tags_json",
    ])
    return rows


# ---------- Nationwide candidate tag inventory from PBF ----------
class Inventory:
    def __init__(self, baseline_ids, categorize):
        self.baseline_ids = baseline_ids
        self.categorize = categorize
        self.stats = defaultdict(Counter)
        self.examples = defaultdict(list)
        self.objects_examined = 0
        self.objects_with_hits = 0

    def visit(self, kind, osm_id, tags):
        if not tags:
            return
        hits = matching_tags(tags)
        if not hits:
            return
        self.objects_with_hits += 1
        oid = f"{kind}/{osm_id}"
        present = oid in self.baseline_ids
        old_categories = self.categorize(tags)
        inactive = bool(lifecycle_flags(tags))
        for key, value, group, priority in hits:
            label = (key, value)
            c = self.stats[label]
            c["total_osm_objects"] += 1
            c["already_in_baseline_by_id"] += int(present)
            c["not_in_baseline_by_id"] += int(not present)
            c["matches_old_category_rule"] += int(bool(old_categories))
            c["no_old_category_match"] += int(not old_categories)
            c["lifecycle_or_access_flagged"] += int(inactive)
            examples = self.examples[label]
            if len(examples) < EXAMPLE_LIMIT_PER_TAG and not present:
                examples.append({
                    "tag_key": key, "tag_value": value, "purpose_group": group,
                    "priority": priority, "poi_id": oid, "name": tags.get("name", ""),
                    "old_category_codes": ";".join(old_categories),
                    "lifecycle_flags": lifecycle_flags(tags),
                    "osm_url": "https://www.openstreetmap.org/" + oid,
                })


def scan_pbf(inventory, path):
    try:
        import osmium
    except ImportError as exc:
        raise RuntimeError("Install osmium in your PyCharm interpreter: python -m pip install osmium") from exc

    class Handler(osmium.SimpleHandler):
        def _handle(self, kind, o):
            inventory.objects_examined += 1
            if not o.tags:
                return
            # Ignore all uninteresting keys before building a dictionary.
            relevant = {t.k: t.v for t in o.tags if t.k in TAG_RULES}
            if not relevant or not matching_tags(relevant):
                return
            # Full tags are necessary to ask whether the old categorizer matches.
            inventory.visit(kind, o.id, {t.k: t.v for t in o.tags})
        def node(self, o):
            self._handle("node", o)
        def way(self, o):
            self._handle("way", o)
        def relation(self, o):
            self._handle("relation", o)

    Handler().apply_file(str(path), locations=False)


def hash_file(path: Path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def discover_tags(baseline_ids):
    if not RUN_PBF_TAG_DISCOVERY:
        print("[3/3] PBF tag inventory skipped (RUN_PBF_TAG_DISCOVERY=False).")
        return None
    chosen = next((p for p in PBF_OPTIONS if p.is_file() and p.stat().st_size > 50_000_000), None)
    if chosen is None:
        raise FileNotFoundError(
            "Full PBF missing. Reuse the one downloaded for script 18. Checked:\n" +
            "\n".join(str(p) for p in PBF_OPTIONS))
    print("[3/3] Scanning complete OSM PBF once for practical-purpose tags:", chosen)
    inventory = Inventory(baseline_ids, load_categorizer())
    scan_pbf(inventory, chosen)
    overview = []
    examples = []
    for (key, value), c in inventory.stats.items():
        group, priority = TAG_RULES[key].get(value, TAG_RULES[key].get("*"))
        overview.append({
            "tag_key": key, "tag_value": value, "purpose_group": group,
            "priority": priority,
            "search_scope": "IN_18_SCOPE" if (key, value) in IN_18_SCOPE else "EXAMINED_IN_19",
            "total_osm_objects": c["total_osm_objects"],
            "already_in_baseline_by_id": c["already_in_baseline_by_id"],
            "not_in_baseline_by_id": c["not_in_baseline_by_id"],
            "matches_old_category_rule": c["matches_old_category_rule"],
            "no_old_category_match": c["no_old_category_match"],
            "lifecycle_or_access_flagged": c["lifecycle_or_access_flagged"],
        })
        examples.extend(inventory.examples[(key, value)])
    priority_order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "SEPARATE": 3, "CONTROL": 4}
    overview.sort(key=lambda r: (priority_order.get(r["priority"], 9),
                                 -r["no_old_category_match"], -r["not_in_baseline_by_id"]))
    write_rows("06_countrywide_practical_tag_inventory.csv", overview, [
        "tag_key", "tag_value", "purpose_group", "priority", "search_scope",
        "total_osm_objects", "already_in_baseline_by_id", "not_in_baseline_by_id",
        "matches_old_category_rule", "no_old_category_match", "lifecycle_or_access_flagged",
    ])
    write_rows("07_tag_examples_not_in_baseline.csv", examples, [
        "tag_key", "tag_value", "purpose_group", "priority", "poi_id",
        "name", "old_category_codes", "lifecycle_flags", "osm_url",
    ])
    return chosen, inventory, overview


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    ids, checks, poi_total, inactive, badtags, nlow = baseline_and_sanity()
    reviewed18 = inspect_18()
    discovery = discover_tags(ids)
    notes = [
        "PanSim 19 FINAL sanity check and functional tag discovery",
        "====================================================",
        f"Baseline exported POIs: {poi_total}",
        f"Low-coverage settlements: {nlow}",
        f"Baseline lifecycle/access-flagged records: {inactive} (NOT proven closed)",
        f"Rows with empty/unreadable OSM tag JSON: {badtags}",
        f"18th script: {len(reviewed18)} new candidates, manually review functional ones",
        f"CSV consistency checks: {sum(r['status']=='PASS' for r in checks)}/{len(checks)} PASS",
        "No national POI data was changed.",
        "Tag list is a curated hypothesis list; not an exhaustive analysis of every OSM tag.",
        "An OSM ID absent from baseline can reflect snapshot timing, original source filtering,",
        "or classification rules. It does NOT prove a currently operating missing POI.",
        "National PBF inventory does not assign a new object to any settlement or KSH code.",
        "Some OSM ways/nodes may describe one facility; deduplicate locations before adoption.",
        "Transport facilities are separately marked; do not blend them into activity POIs.",
        "Tourist sights, roadside crosses, scenic locations are NOT proposed for inclusion.",
        "A low POI count / small settlement is not itself a database error.",
        "Only accept a new POI after OSM geometry, category, real-world status and snapshot review.",
    ]
    if discovery:
        source, inventory, rows = discovery
        notes.extend([
            "PBF used: " + str(source),
            "PBF SHA256: " + hash_file(source),
            "Local file modification UTC: " + datetime.fromtimestamp(
                source.stat().st_mtime, timezone.utc).isoformat(),
            "IMPORTANT: local file timestamp is NOT the date of the OSM snapshot.",
            f"OSM objects scanned: {inventory.objects_examined}",
            f"OSM objects matching curated practical tag set: {inventory.objects_with_hits}",
            f"Distinct investigated tags: {len(rows)}",
        ])
    (OUTPUT / "08_method_notes.txt").write_text("\n".join(notes) + "\n", encoding="utf-8")
    print("\n".join(notes[:8]))
    if any(x["status"] == "FAIL" for x in checks):
        raise AssertionError("Some CSV sanity checks FAILED; inspect 01_validation_checks.csv")
    print("\nDone. Review 05, 06 and 07 before changing categorization:", OUTPUT)


if __name__ == "__main__":
    main()
