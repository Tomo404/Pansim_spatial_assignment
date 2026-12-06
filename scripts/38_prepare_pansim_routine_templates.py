
from pathlib import Path
from collections import Counter
import csv
import json

ROOT = Path(__file__).resolve().parents[1]

CONFIG = ROOT / "data/pansim_reference/config"
AGENT_TYPES = CONFIG / "agentTypes_3.json"
LOCATION_TYPES = CONFIG / "locationTypes.json"

PILOT = ROOT / "outputs/mohacs_poi_assignment_29"
LINKS = PILOT / "01_agent_location_links.csv"
UNRESOLVED = PILOT / "02_unresolved_location_requests.csv"
COVERAGE = PILOT / "05_required_type_coverage.csv"

OUT = ROOT / "outputs/pansim_routine_preparation_38"


def read_json(path):
    if not path.is_file():
        raise FileNotFoundError(f"Hiányzó PanSim-konfiguráció: {path}")
    with path.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def read_csv(path):
    if not path.is_file():
        raise FileNotFoundError(f"Hiányzó pilotkimenet: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def write_csv(path, columns, records):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(records)


def main():
    OUT.mkdir(parents=True, exist_ok=True)

    print("38 - PANSIM NAPI RUTINOK ELŐKÉSZÍTÉSE")
    print("Nincs ágensmódosítás vagy új POI-kiosztás.\n")

    agent_config = read_json(AGENT_TYPES)
    location_config = read_json(LOCATION_TYPES)

    location_names = {
        int(t["ID"]): t.get("name", "")
        for t in location_config["types"]
    }

    agent_types = {
        int(t["ID"]): t
        for t in agent_config["types"]
    }

    # 1. Eredeti PanSim-rutinesemények kigyűjtése
    template_rows = []
    schedule_count = 0

    for type_id, agent_type in sorted(agent_types.items()):
        schedules = agent_type.get("schedulesUnique", [])

        for schedule_index, schedule in enumerate(schedules, 1):
            schedule_count += 1

            for event_index, event in enumerate(
                schedule.get("schedule", []), 1
            ):
                location_type = int(event["type"])

                if location_type not in location_names:
                    raise ValueError(
                        f"Ismeretlen helyszíntípus: {location_type}"
                    )

                template_rows.append({
                    "agent_type_id": type_id,
                    "agent_type_name": agent_type.get("name", ""),
                    "schedule_index": schedule_index,
                    "event_index": event_index,
                    "location_type_id": location_type,
                    "location_type_name": location_names[location_type],
                    "original_event_json": json.dumps(
                        event, ensure_ascii=False
                    ),
                })

    write_csv(
        OUT / "01_pansim_schedule_templates_38.csv",
        [
            "agent_type_id", "agent_type_name",
            "schedule_index", "event_index",
            "location_type_id", "location_type_name",
            "original_event_json"
        ],
        template_rows
    )

    # 2. Mohácsi helyszínlefedettség
    coverage_rows = list(read_csv(COVERAGE))

    for row in coverage_rows:
        type_id = int(row["agent_typeID"])
        location_type = int(row["required_location_type"])

        if type_id not in agent_types:
            raise ValueError(f"Ismeretlen ágenstípus: {type_id}")

        if location_type not in location_names:
            raise ValueError(
                f"Ismeretlen helyszíntípus: {location_type}"
            )

        row["agent_type_name"] = agent_types[type_id].get("name", "")
        row["location_type_name"] = location_names[location_type]

    write_csv(
        OUT / "02_pilot_location_coverage_38.csv",
        [
            "agent_typeID", "agent_type_name",
            "required_location_type", "location_type_name",
            "agents_requiring_type",
            "agents_with_reference_or_candidate",
            "agents_without_reference_or_candidate",
            "coverage_percent"
        ],
        coverage_rows
    )

    # 3. Kapcsolattípusok és hiányzó helyszínek
    link_kinds = Counter()
    unresolved_reasons = Counter()
    link_count = 0
    unresolved_count = 0

    linked_agents = set()
    unresolved_agents = set()

    for row in read_csv(LINKS):
        link_count += 1
        link_kinds[row.get("link_kind", "")] += 1
        linked_agents.add(row.get("agent_id", ""))

    for row in read_csv(UNRESOLVED):
        unresolved_count += 1
        unresolved_reasons[row.get("reason", "")] += 1
        unresolved_agents.add(row.get("agent_id", ""))

    # 4. Ellenőrzések és jelentés
    required_requests = sum(
        int(row["agents_requiring_type"])
        for row in coverage_rows
    )

    covered_requests = sum(
        int(row["agents_with_reference_or_candidate"])
        for row in coverage_rows
    )

    missing_requests = sum(
        int(row["agents_without_reference_or_candidate"])
        for row in coverage_rows
    )

    checks = {
        "coverage_partition":
            required_requests == covered_requests + missing_requests,
        "unresolved_requests_match":
            missing_requests == unresolved_count,
        "schedule_types_exist":
            len(template_rows) > 0,
        "pilot_agents_present":
            len(linked_agents | unresolved_agents) > 0,
    }

    report = [
        "38 - PANSIM RUTINOK ÉS HELYSZÍNKAPCSOLATOK",
        "",
        f"PanSim ágenstípusok: {len(agent_types):,}",
        f"PanSim helyszíntípusok: {len(location_names):,}",
        f"Rutinsablonok: {schedule_count:,}",
        f"Rutinesemények: {len(template_rows):,}",
        "",
        f"Pilotban érintett ágensek: "
        f"{len(linked_agents | unresolved_agents):,}",
        f"Helyszínkapcsolati sorok: {link_count:,}",
        f"Feloldatlan helyszínkérések: {unresolved_count:,}",
        "",
        f"Szükséges helyszínkérések: {required_requests:,}",
        f"Referenciával/jelölttel lefedettek: {covered_requests:,}",
        f"Lefedetlenek: {missing_requests:,}",
        "",
        "KAPCSOLATTÍPUSOK:"
    ]

    for name, count in link_kinds.most_common():
        report.append(f"  {name}: {count:,}")

    report.append("")
    report.append("FEL NEM OLDOTT KÉRÉSEK:")

    for name, count in unresolved_reasons.most_common():
        report.append(f"  {name}: {count:,}")

    report.append("")
    report.append("ELLENŐRZÉSEK:")

    for name, ok in checks.items():
        report.append(f"  {name}: {'OK' if ok else 'REVIEW'}")

    report += [
        "",
        "MEGJEGYZÉS:",
        "A sablonok az eredeti PanSim-konfigurációból származnak.",
        "A POI-jelöltek még nem bizonyított napi látogatások.",
        "A WORKPLACE_PHYSICAL_POI_NOT_LINKED nem feltétlenül",
        "hiányzó munkahelyet, hanem hiányzó fizikai kapcsolatot jelent.",
        "Az eredeti fájlok változatlanok."
    ]

    text = "\n".join(report) + "\n"

    (OUT / "03_report_hu_38.txt").write_text(
        text, encoding="utf-8"
    )

    print(text)
    print("Kimeneti mappa:", OUT)


if __name__ == "__main__":
    main()
