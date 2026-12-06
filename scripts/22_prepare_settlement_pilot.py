"""22 - Configurable settlement pilot: residents + GHSL home cells + local POIs + nearby candidates.

Run with the green Run button in PyCharm; put this file under PROJECT/scripts/.
Standard library only. Does NOT assign final work/school locations, edit source files,
or produce fully runnable PanSim JSON yet.
"""

import csv
import math
import random
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # script must be in PROJECT/scripts/
# To switch settlement, change only the next line:
SETTLEMENT = "mohacs"    # "mohacs" or "baja"

SETTLEMENTS = {
    "mohacs": {"ksh": "23959", "name": "Mohács", "county_slug": "baranya"},
    "baja": {"ksh": "3522", "name": "Baja", "county_slug": "bacs_kiskun"},
}
if SETTLEMENT not in SETTLEMENTS:
    raise ValueError(f"Unsupported settlement key: {SETTLEMENT}")
KSH = SETTLEMENTS[SETTLEMENT]["ksh"]
CITY = SETTLEMENTS[SETTLEMENT]["name"]
COUNTY_SLUG = SETTLEMENTS[SETTLEMENT]["county_slug"]
SAMPLE_AGENTS = 100
NEAREST_PER_TYPE = 3
SEED = 20261029
VISITOR_TYPES = [5, 6, 7, 8, 9, 10, 12, 14]

AGENTS = ROOT / "data/raw_agents/144_agents_with_refined_health_status.csv"
POIS = ROOT / "outputs/poi_database_final/01_national_poi_database.csv"
OUT = ROOT / "outputs" / f"{SETTLEMENT}_pansim_pilot_22"

AGENT_COLUMNS = [
    "agent_id", "household_id", "dwelling_id", "settlement_ksh_code",
    "exact_age", "sex", "economic_activity_status_calibrated",
    "employment_layer_status", "school_attendance_status", "schooling_type",
    "workplace_id", "workplace_settlement", "workplace_teaor_code",
    "health_chronic_disease_status",
]
HOME_COLUMNS = ["home_latitude", "home_longitude", "home_cell_id"]
POI_COLUMNS = [
    "poi_id", "pansim_location_id", "name", "primary_pansim_category",
    "osm_amenity", "osm_shop", "osm_leisure", "latitude", "longitude",
    "ghsl_global_cell_id", "ghsl_assignment_status", "osm_tags_json",
]
PREVIEW_COLUMNS = [
    "agent_id", "requested_activity_type", "candidate_rank", "candidate_poi_id",
    "candidate_pansim_location_id", "poi_physical_type", "poi_name", "distance_km",
    "status",
]


def read_csv_rows(path):
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def save_csv(path, columns, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def select_home_file():
    # We deliberately select the actual dwelling assignment, not a national grid estimate.
    files = list((ROOT / "outputs").rglob("04_dwelling_residence_cells.csv"))
    files.sort(key=lambda p: (COUNTY_SLUG not in str(p).lower(), str(p)))
    if not files:
        raise FileNotFoundError(
            "No 04_dwelling_residence_cells.csv found under outputs/. "
            "Check your residence_assignment folders."
        )
    for path in files:
        found = {}
        for r in read_csv_rows(path):
            if r.get("settlement_ksh_code", "").strip() != KSH:
                continue
            dwelling = r.get("dwelling_id", "").strip()
            if dwelling in found:
                raise ValueError(f"Duplicate selected-settlement dwelling: {dwelling}, in {path}")
            if not dwelling:
                continue
            found[dwelling] = {
                "home_latitude": r.get("latitude", ""),
                "home_longitude": r.get("longitude", ""),
                "home_cell_id": r.get("cell_id", ""),
            }
        if found:
            return path, found
    raise ValueError("No selected-settlement dwellings found in residence outputs.")


def load_local_pois():
    found, counts = [], Counter()
    for r in read_csv_rows(POIS):
        if r.get("settlement_ksh_code", "").strip() != KSH:
            continue
        item = {k: r.get(k, "") for k in POI_COLUMNS if k != "pansim_location_id"}
        item["pansim_location_id"] = "POI:" + item["poi_id"]
        found.append(item)
        counts[item["primary_pansim_category"]] += 1
    if len({r["poi_id"] for r in found}) != len(found):
        raise ValueError("Duplicate POI IDs in selected-settlement export.")
    return found, counts


def read_local_agents(homes):
    # csv.reader avoids creating a dictionary for every national agent (~9.6 million).
    records, non_local_workers = [], Counter()
    missing_homes = 0
    with AGENTS.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        header = next(reader)
        index = {name: i for i, name in enumerate(header)}
        required = set(AGENT_COLUMNS + ["settlement_ksh_code"])
        absent = required - set(index)
        if absent:
            raise ValueError(f"Missing national agent columns: {sorted(absent)}")
        place_col = index["settlement_ksh_code"]
        for line in reader:
            if line[place_col].strip() != KSH:
                continue
            row = {k: line[index[k]] for k in AGENT_COLUMNS}
            home = homes.get(row["dwelling_id"])
            if home is None:
                missing_homes += 1
                row.update({k: "" for k in HOME_COLUMNS})
            else:
                row.update(home)
            if row["employment_layer_status"] == "EMP_DOM":
                target = row["workplace_settlement"].strip()
                non_local_workers["WORK_IN_SELECTED_SETTLEMENT" if target.casefold() == CITY.casefold()
                                  else "COMMUTES_TO_OTHER_SETTLEMENT"] += 1
            elif row["employment_layer_status"] == "EMP_FOREIGN":
                non_local_workers["WORK_ABROAD"] += 1
            else:
                non_local_workers["NOT_EMPLOYED"] += 1
            records.append(row)
    if not records:
        raise ValueError("No selected-settlement residents found in national agent CSV.")
    if len({r["agent_id"] for r in records}) != len(records):
        raise ValueError("Duplicate agent IDs in selected-settlement subset.")
    return records, non_local_workers, missing_homes


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1, math.sqrt(a)))


def nearby_preview(agents, pois):
    pools = {str(t): [] for t in VISITOR_TYPES}
    for p in pois:
        code = p["primary_pansim_category"]
        if code not in pools:
            continue
        try:
            lat, lon = float(p["latitude"]), float(p["longitude"])
            if not (math.isfinite(lat) and math.isfinite(lon)):
                continue
        except (ValueError, TypeError):
            continue
        pools[code].append((p, lat, lon))

    sample = random.Random(SEED).sample(agents, min(SAMPLE_AGENTS, len(agents)))
    output = []
    for a in sample:
        try:
            home_lat = float(a["home_latitude"])
            home_lon = float(a["home_longitude"])
        except (ValueError, TypeError):
            continue
        for code in VISITOR_TYPES:
            available = pools[str(code)]
            if not available:
                output.append({"agent_id": a["agent_id"],
                               "requested_activity_type": code,
                               "status": "NO_LOCAL_POI_FOR_TYPE"})
                continue
            nearest = sorted(available, key=lambda x:
                             haversine_km(home_lat, home_lon, x[1], x[2]))[:NEAREST_PER_TYPE]
            for rank, (p, lat, lon) in enumerate(nearest, 1):
                output.append({
                    "agent_id": a["agent_id"], "requested_activity_type": code,
                    "candidate_rank": rank, "candidate_poi_id": p["poi_id"],
                    "candidate_pansim_location_id": p["pansim_location_id"],
                    "poi_physical_type": p["primary_pansim_category"],
                    "poi_name": p["name"],
                    "distance_km": f"{haversine_km(home_lat, home_lon, lat, lon):.3f}",
                    "status": "VISITOR_CANDIDATE_ONLY",
                })
    return output, len(sample)


def main():
    if not (ROOT / "data/pansim_reference/config").is_dir():
        raise RuntimeError(
            f"Wrong project root: {ROOT}. Place this Python file under PROJECT/scripts/."
        )
    for p in (AGENTS, POIS):
        if not p.is_file():
            raise FileNotFoundError(str(p))
    OUT.mkdir(parents=True, exist_ok=True)
    print(f"22 - {CITY} pilot extraction; source files remain unchanged")
    print("Finding residence cells...")
    home_path, homes = select_home_file()
    print(f"Residence source: {home_path}; dwellings: {len(homes)}")
    print(f"Collecting {CITY} POIs...")
    pois, category_counts = load_local_pois()
    print(f"POIs: {len(pois)}")
    print("Scanning national agents once; this can take time for the ~9 GB CSV...")
    agents, worker_counts, no_home = read_local_agents(homes)
    print(f"{CITY} residents: {len(agents)}; missing residences: {no_home}")

    save_csv(OUT / f"01_{SETTLEMENT}_agents_with_home_cells.csv", AGENT_COLUMNS + HOME_COLUMNS, agents)
    save_csv(OUT / f"02_{SETTLEMENT}_pois.csv", POI_COLUMNS, pois)
    save_csv(OUT / f"03_{SETTLEMENT}_poi_type_counts.csv", ["physical_pansim_type", "poi_count"],
             [{"physical_pansim_type": k, "poi_count": v}
              for k, v in sorted(category_counts.items(), key=lambda x: int(x[0]))])
    preview, sampled = nearby_preview(agents, pois)
    save_csv(OUT / f"04_{SETTLEMENT}_nearest_visitor_poi_preview.csv", PREVIEW_COLUMNS, preview)

    report = [
        f"{CITY.upper()} PILOT - DATA PREPARATION ONLY (not final PanSim agent/location JSON)",
        f"KSH: {KSH}; residents: {len(agents)}; dwellings: {len(homes)}; POIs: {len(pois)}",
        f"Residential cell source: {home_path}",
        f"Agents without a home-cell match: {no_home}",
        f"Agents used in nearest-visitor preview: {sampled}",
        "", f"EMPLOYMENT AND COMMUTING (among {CITY} residents):",
    ]
    report += [f"  {k}: {v}" for k, v in worker_counts.items()]
    report += ["", "PHYSICAL POI TYPE COUNTS:"]
    report += [f"  {k}: {v}" for k, v in sorted(category_counts.items(), key=lambda x: int(x[0]))]
    report += [
        "", "IMPORTANT MODELING RULES:",
        "- One POI gets one physical location ID, regardless of visitor vs worker role.",
        "- Visit requests (e.g. type 7 shop) can use POI:node/... or POI:way/...",
        "- Work requests (type 4) can refer to the SAME physical location after a",
        "  workplace_id (WP_...) to POI ID matching is genuinely established.",
        "- Workplace_id must NOT be replaced with a random nearby shop.",
        "- No final job location, school location, capacity, or schedule has been assigned.",
        "- The nearest-POI table is a candidate preview, NOT an agent-location link.",
        "- Foreign or out-of-town jobs need an extended geographic scope later.",
        "- GHSL home coordinates are raster-cell centres, not exact dwelling addresses.",
        "- A missing category locally requires explicit fallback / neighboring settlements.",
    ]
    (OUT / f"05_{SETTLEMENT}_pilot_notes.txt").write_text("\n".join(report) + "\n", encoding="utf-8")
    for line in report[:13]:
        print(line)
    print("\nOutputs:", OUT)
    for p in sorted(OUT.iterdir()):
        print(" -", p.name)


if __name__ == "__main__":
    main()
