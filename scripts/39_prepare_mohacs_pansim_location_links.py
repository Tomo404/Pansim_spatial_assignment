
from pathlib import Path
from collections import Counter, defaultdict
import csv
import json
import math
import re

ROOT = Path(__file__).resolve().parents[1]

AGENTS = ROOT / "outputs/mohacs_pansim_pilot_22/01_mohacs_agents_with_home_cells.csv"
TYPES = ROOT / "outputs/mohacs_pansim_agent_types_23b/01_refined_agent_type_candidates.csv"
LINKS = ROOT / "outputs/mohacs_poi_assignment_29/01_agent_location_links.csv"
POIS = ROOT / "outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv"

PAN_TYPES = ROOT / "data/pansim_reference/config/agentTypes_3.json"
LOCATION_TYPES = ROOT / "data/pansim_reference/config/locationTypes.json"

OUT = ROOT / "outputs/mohacs_pansim_integration_39"

KSH = "23959"
VISITOR_LIMIT = 3


def read_csv(path):
    if not path.is_file():
        raise FileNotFoundError(f"Hiányzó bemenet: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def read_json(path):
    if not path.is_file():
        raise FileNotFoundError(f"Hiányzó konfiguráció: {path}")
    with path.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def write_json(path, data):
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def write_csv(path, columns, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def clean(value):
    return str(value or "").strip()


def number(value):
    try:
        x = float(clean(value).replace(",", "."))
        return x if math.isfinite(x) else None
    except ValueError:
        return None


def valid_coordinates(lat, lon):
    return (
        lat is not None and lon is not None
        and 45 <= lat <= 49
        and 16 <= lon <= 23
    )


def required_types(value):
    return sorted(set(
        int(x) for x in re.findall(r"\d+", clean(value))
    ))


def make_place(place_id, place_type, lat, lon):
    """
    PanSim-formátumú, de még NEM kalibrált helyszín-előnézet.

    A numerikus tulajdonságok csak technikai alapértékek.
    Nem tekinthetők valós területnek vagy befogadóképességnek.
    """
    return {
        "ID": place_id,
        "type": int(place_type),
        "essential": 0,
        "coordinates": [float(lon), float(lat)],
        "infectious": 1.0,
        "area": 100,
        "state": "ON",
        "capacity": 100,
        "ageInter": [0, 120],
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)

    print("39 - MOHÁCSI PANSIM HELYSZÍNINTEGRÁCIÓ")
    print("Csak olvasás: az eredeti adatokat nem módosítjuk.\n")

    agent_config = read_json(PAN_TYPES)
    location_config = read_json(LOCATION_TYPES)

    agent_type_ids = {
        int(t["ID"]) for t in agent_config["types"]
    }
    location_type_ids = {
        int(t["ID"]) for t in location_config["types"]
    }

    # 1. Ágenstípusok
    classifications = {}

    for row in read_csv(TYPES):
        aid = clean(row.get("agent_id"))
        if not aid or aid in classifications:
            raise ValueError(f"Hibás 23b agent_id: {aid}")
        classifications[aid] = row

    # 2. Mohácsi ágensek
    agents = {}

    for row in read_csv(AGENTS):
        aid = clean(row.get("agent_id"))

        if not aid or aid in agents:
            raise ValueError(f"Hibás 22-es agent_id: {aid}")

        if clean(row.get("settlement_ksh_code")) != KSH:
            raise ValueError(f"Nem mohácsi ágens: {aid}")

        if aid not in classifications:
            raise ValueError(f"Hiányzik a 23b besorolás: {aid}")

        agents[aid] = {
            **row,
            **classifications[aid]
        }

    if set(agents) != set(classifications):
        raise ValueError("A 22 és 23b ágenshalmaza eltér.")

    print("Mohácsi ágensek:", len(agents))

    # 3. A 29-es kapcsolatok begyűjtése
    links_by_agent = defaultdict(list)

    for row in read_csv(LINKS):
        aid = clean(row.get("agent_id"))
        if aid not in agents:
            raise ValueError(f"Ismeretlen ágens a 29-ben: {aid}")

        links_by_agent[aid].append(row)

    # 4. Csak a ténylegesen hivatkozott POI-kat töltjük be
    wanted_pois = set()

    for records in links_by_agent.values():
        for row in records:
            if clean(row.get("location_source")) == "DWELLING":
                continue

            sid = clean(row.get("location_id"))
            if sid:
                wanted_pois.add(sid)

    pois = {}

    for row in read_csv(POIS):
        sid = clean(row.get("site_id"))
        if sid not in wanted_pois:
            continue

        if sid in pois:
            raise ValueError(f"Duplikált POI: {sid}")

        pois[sid] = row

    print("Hivatkozott POI-k:", len(wanted_pois))
    print("Megtalált POI-k:", len(pois))

    # 5. Helyszín-nyilvántartás
    places = {}
    metadata = {}
    results = []
    missing = []
    counters = Counter()

    def register(place_id, typ, lat, lon, source, quality):
        if typ not in location_type_ids:
            raise ValueError(f"Ismeretlen PanSim-helyszíntípus: {typ}")

        if not valid_coordinates(lat, lon):
            return False

        if place_id not in places:
            places[place_id] = make_place(
                place_id, typ, lat, lon
            )
            metadata[place_id] = {
                "location_id": place_id,
                "location_type": typ,
                "source": source,
                "coordinate_quality": quality,
                "latitude": lat,
                "longitude": lon,
                "model_parameters_calibrated": "NO"
            }
        else:
            old = places[place_id]
            if old["type"] != typ:
                raise ValueError(
                    f"Ütköző helyszíntípus: {place_id}"
                )
            if old["coordinates"] != [float(lon), float(lat)]:
                raise ValueError(
                    f"Ütköző koordináták: {place_id}"
                )
        return True

    for aid, agent in agents.items():
        tid = int(agent["pansim_typeID_23b"])

        if tid not in agent_type_ids:
            raise ValueError(f"Ismeretlen ágenstípus: {tid}")

        needs = required_types(
            agent.get("required_location_types")
        )

        if not needs:
            raise ValueError(f"Üres helyszínigény: {aid}")

        for typ in needs:
            if typ not in location_type_ids:
                raise ValueError(
                    f"Ismeretlen szükséges helyszíntípus: {typ}"
                )

        references = []
        unresolved = []

        # Otthoni koordináta: GHSL-cellaközép, nem pontos lakcím.
        dwelling = clean(agent.get("dwelling_id"))
        lat = number(agent.get("home_latitude"))
        lon = number(agent.get("home_longitude"))

        if 2 in needs:
            home_id = "HOME:" + dwelling if dwelling else ""

            if home_id and register(
                home_id, 2, lat, lon,
                "GHSL_DWELLING",
                "GHSL_CELL_CENTRE_NOT_ADDRESS"
            ):
                references.append({
                    "typeID": 2,
                    "locID": home_id
                })
                counters["home_linked"] += 1
            else:
                unresolved.append((2, "MISSING_VALID_HOME"))
                counters["missing_home"] += 1

        # A 29-es eredményeiből helyszíntípusonként
        # kiválasztjuk a rangsorolt jelölteket.
        by_type = defaultdict(list)

        for link in links_by_agent.get(aid, []):
            typ = int(link["requested_location_type"])

            if typ == 2:
                continue

            if typ in needs:
                by_type[typ].append(link)

        for typ in needs:
            if typ == 2:
                continue

            # Ezekhez nincs még igazolt helyszínmodell.
            if typ == 4:
                unresolved.append((
                    typ,
                    "WORKPLACE_PHYSICAL_LOCATION_NOT_ESTABLISHED"
                ))
                counters["missing_workplace"] += 1
                continue

            if typ == 1:
                unresolved.append((
                    typ,
                    "PUBLIC_SPACE_MODEL_REQUIRED"
                ))
                counters["missing_public_space"] += 1
                continue

            if typ == 33:
                unresolved.append((
                    typ,
                    "CLASSROOM_MODEL_REQUIRED"
                ))
                counters["missing_classroom"] += 1
                continue

            candidates = sorted(
                by_type.get(typ, []),
                key=lambda r: (
                    int(r["candidate_rank"])
                    if clean(r.get("candidate_rank")).isdigit()
                    else 999999,
                    clean(r.get("location_id"))
                )
            )

            limit = (
                1 if typ in (3, 44)
                else VISITOR_LIMIT
            )

            accepted = 0
            seen_ids = set()

            for candidate in candidates:
                if accepted >= limit:
                    break

                sid = clean(candidate.get("location_id"))

                if not sid or sid in seen_ids:
                    continue

                seen_ids.add(sid)

                poi = pois.get(sid)

                if poi is None:
                    counters["missing_poi_record"] += 1
                    continue

                poi_type = clean(poi.get("pansim_type"))

                if poi_type != str(typ):
                    counters["poi_type_mismatch"] += 1
                    continue

                p_lat = number(poi.get("latitude"))
                p_lon = number(poi.get("longitude"))

                location_id = "POI:" + sid

                if not register(
                    location_id, typ, p_lat, p_lon,
                    clean(poi.get("source")),
                    clean(poi.get("geo_quality"))
                ):
                    counters["invalid_poi_coordinates"] += 1
                    continue

                references.append({
                    "typeID": typ,
                    "locID": location_id
                })

                accepted += 1

            if accepted == 0:
                unresolved.append((
                    typ,
                    "NO_VALID_LOCATION_CANDIDATE"
                ))
                counters["missing_poi_type"] += 1

        # Nevesített helyszínkapcsolati előnézet.
        # Nem állítjuk, hogy teljes PanSim agents.json.
        results.append({
            "agent_id": aid,
            "typeID": tid,
            "locations": references,
            "missing_required_types": [
                {"typeID": t, "reason": reason}
                for t, reason in unresolved
            ],
            "complete_location_coverage": len(unresolved) == 0
        })

        for typ, reason in unresolved:
            missing.append({
                "agent_id": aid,
                "agent_typeID": tid,
                "required_location_type": typ,
                "reason": reason,
                "workplace_id": clean(
                    agent.get("workplace_id")
                ) if typ == 4 else ""
            })

        counters["agents"] += 1
        counters["required_requests"] += len(needs)
        counters["covered_requests"] += len(needs) - len(unresolved)

        if not unresolved:
            counters["fully_covered_agents"] += 1

    # 6. Referenciák ellenőrzése
    dangling = 0
    mismatched_types = 0

    for agent in results:
        for ref in agent["locations"]:
            place = places.get(ref["locID"])

            if place is None:
                dangling += 1
            elif place["type"] != ref["typeID"]:
                mismatched_types += 1

    if dangling or mismatched_types:
        raise ValueError(
            f"Érvénytelen helyszínreferenciák: "
            f"hiányzó={dangling}, típuseltérés={mismatched_types}"
        )

    # 7. Kimenetek
    write_json(
        OUT / "01_locations_draft_39.json",
        {"places": list(places.values())}
    )

    write_json(
        OUT / "02_agent_location_preview_39.json",
        {"agents": results}
    )

    write_csv(
        OUT / "03_missing_required_locations_39.csv",
        [
            "agent_id",
            "agent_typeID",
            "required_location_type",
            "reason",
            "workplace_id"
        ],
        missing
    )

    write_csv(
        OUT / "04_location_provenance_39.csv",
        [
            "location_id",
            "location_type",
            "source",
            "coordinate_quality",
            "latitude",
            "longitude",
            "model_parameters_calibrated"
        ],
        list(metadata.values())
    )

    checks = {
        "all_agents_processed":
            counters["agents"] == len(agents),
        "location_references_resolve":
            dangling == 0,
        "location_types_match":
            mismatched_types == 0,
        "requests_accounted":
            counters["required_requests"] ==
            counters["covered_requests"] + len(missing),
        "location_ids_unique":
            len(places) == len(metadata)
    }

    report = [
        "39 - MOHÁCSI PANSIM HELYSZÍNINTEGRÁCIÓ",
        "",
        f"Ágensek: {len(agents):,}",
        f"PanSim-ágenstípusok: {len(agent_type_ids):,}",
        f"PanSim-helyszíntípusok: {len(location_type_ids):,}",
        f"Létrehozott egyedi helyszínek: {len(places):,}",
        f"Szükséges helyszínkérések: "
        f"{counters['required_requests']:,}",
        f"Lefedett helyszínkérések: "
        f"{counters['covered_requests']:,}",
        f"Hiányzó helyszínkérések: {len(missing):,}",
        f"Teljesen lefedett ágensek: "
        f"{counters['fully_covered_agents']:,}",
        "",
        "HIÁNYOK:"
    ]

    for name in [
        "missing_home",
        "missing_workplace",
        "missing_public_space",
        "missing_classroom",
        "missing_poi_type",
        "missing_poi_record",
        "poi_type_mismatch",
        "invalid_poi_coordinates"
    ]:
        report.append(f"  {name}: {counters[name]:,}")

    report.extend(["", "ELLENŐRZÉSEK:"])

    for name, ok in checks.items():
        report.append(
            f"  {name}: {'OK' if ok else 'REVIEW'}"
        )

    report.extend([
        "",
        "KORLÁTOK:",
        "- Az otthoni koordináták GHSL-cellaközéppontok.",
        "- Az iskolai és látogatási POI-k jelöltek.",
        "- A munkahelyhez nem rendeltünk kitalált POI-t.",
        "- A közterület és tanterem külön modellezendő.",
        "- A locations draft terület- és kapacitásértékei",
        "  NEM kalibrált technikai alapértékek.",
        "- Az ágens-előnézet még nem PanSim agents.json.",
        "- Nem készült tényleges napi eseménysor.",
        "- Az eredeti fájlok változatlanok."
    ])

    text = "\n".join(report) + "\n"

    (OUT / "05_report_hu_39.txt").write_text(
        text, encoding="utf-8"
    )

    print("\n" + text)
    print("Kimenet:", OUT)


if __name__ == "__main__":
    main()
