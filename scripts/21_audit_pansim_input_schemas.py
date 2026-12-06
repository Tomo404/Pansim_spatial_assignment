"""21 - PanSim bemeneti mezok vs. sajat CSV-adatok (csak audit, nincs atiras).

Futtatas: PyCharm Run. Python standard library only.
Nagy CSV-kbol csak a fejlecet es az elso SAMPLE_ROWS rekordot olvassa.
"""
from collections import Counter
from pathlib import Path
import csv
import re
import unicodedata

ROOT = Path(__file__).resolve().parent.parent

REF = ROOT / "data" / "pansim_reference"
OUT = ROOT / "outputs" / "pansim_schema_audit_21"

SAMPLE_ROWS = 150

AGENT_CANDIDATES = [
    ROOT / "data" / "raw_agents" / "144_agents_with_refined_health_status.csv",
    ROOT.parent / "pansim_population_project" / "outputs" / "agent_attribute_generation" / "health_status_assignment" / "144_agents_with_refined_health_status.csv",
]

POI_CANDIDATES = [
    ROOT / "outputs" / "poi_database_final" / "01_national_poi_database.csv",
    ROOT / "outputs" / "poi_ghsl_assignment" / "01_pois_with_ghsl_cells.csv",
]

# A mezoparok csak HIPOTEZISEK, nem vegleges adatatviteli szabalyok.
# A script a valodi fejlecek alapjan jelzi, melyikhez van forrasjelolt.
AGENT_RULES = {
    "age": ("MÁSOLÁS/ELLENŐRZÉS", ["age", "exact_age", "age_years", "agent_age"],
            "Életkor években; típus és tartomány ellenőrizendő."),
    "sex": ("KÓDOLÁS/ELLENŐRZÉS", ["sex", "gender", "agent_sex"],
            "PanSim M/F értékeket vár; forrásértékeket ellenőrizni kell."),
    "preCond": ("KÓDOLÁS", ["preCond", "pre_condition", "refined_health_status", "health_status", "health_condition", "chronic_condition"],
                "Egészségügyi osztályok megfeleltetése a parameters.json preCondition ID-khez."),
    "state": ("INICIALIZÁLÁS", ["initial_infection_state", "infection_state", "pansim_state"],
              "Járványügyi KEZDŐÁLLAPOT; NEM azonos a krónikus egészségügyi státusszal!"),
    "typeID": ("LEVEZETÉS", ["agent_type_id", "agent_type", "economic_activity_status", "employment_layer_status", "school_attendance_status", "school_attendance", "age", "education_level"],
               "PanSim ágenstípus: életkor, tanulás, foglalkoztatás alapján döntési szabály kell."),
    "locations": ("ÖSSZEKAPCSOLÁS", ["dwelling_id", "household_id", "workplace_id", "school_id", "settlement_ksh_code", "residence_cell_id"],
                  "Helyszín-hozzárendelések listája; lakás/munkahely/iskola/POI közti join."),
    "locations[].typeID": ("LEVEZETÉS", ["agent_type", "economic_activity_status", "employment_layer_status", "school_attendance_status"],
                           "A napi programban KÉRT helyszíntípus, nem feltétlenül a tényleges létesítmény típusa."),
    "locations[].locID": ("ÖSSZEKAPCSOLÁS", ["dwelling_id", "workplace_id", "school_id", "household_id"],
                          "A locations.json-ban ténylegesen létező ID-ra kell mutatnia."),
}

LOCATION_RULES = {
    "ID": ("AZONOSÍTÓKÉPZÉS", ["poi_id", "osm_unique_id", "osm_id", "osm_element_id", "id"],
           "Ütközésmentes azonosító kell: pl. POI:, HOME:, WORK: előtagokkal."),
    "type": ("KÓDOLÁS/ELLENŐRZÉS", ["primary_pansim_category", "pansim_category", "primary_category", "category"],
             "A locationTypes.json numerikus típuskódját kell használni."),
    "essential": ("SZABÁLY/KITÖLTÉS", ["essential", "is_essential"],
                  "A PanSim által várt essential érték; modellezési szabály kell."),
    "coordinates": ("KOORDINÁTAÖSSZEÁLLÍTÁS", ["longitude", "latitude", "lon", "lat", "x", "y"],
                    "Kételemű tömb; a tényleges sorrendet a mintabemenettel ellenőrizzük."),
    "infectious": ("MODELLPARAMÉTER", ["infectious", "infectiousness"],
                   "Nem OSM-tulajdonság: PanSim/helyszínparaméter szükséges."),
    "area": ("BECSLÉS/KITÖLTÉS", ["area", "area_m2", "floor_area", "osm_area"],
             "Területadat vagy dokumentált becslés szükséges."),
    "state": ("INICIALIZÁLÁS", ["location_state", "pansim_state"],
              "Helyszín ON/OFF állapot; nem egyenlő a nyitvatartási idővel."),
    "capacity": ("KAPACITÁSMODELL", ["capacity", "osm_capacity", "max_capacity"],
                 "OSM-kapacitás, ha van; különben becslés/későbbi intézményi adat."),
    "ageInter": ("SZABÁLY/KITÖLTÉS", ["age_inter", "age_interval", "age_min", "age_max"],
                 "Kételemű életkor-intervallum; a választott kategóriák szerint."),
}


def normalize(s):
    value = unicodedata.normalize("NFKD", str(s))
    return "".join(ch for ch in value if ch.isalnum()).casefold()


def find_path(candidates, label):
    for path in candidates:
        if path.is_file():
            return path
    print(f"\nHIÁNYZÓ {label} CSV. Itt kerestem:")
    for path in candidates:
        print("  -", path)
    return None


def struct_body(source, name):
    match = re.search(r"\bstruct\s+" + re.escape(name) + r"\s*:", source)
    if not match:
        raise ValueError(f"A .h fajlban nincs 'struct {name}'")
    opening = source.find("{", match.end())
    if opening < 0:
        raise ValueError(f"Nincs nyito kapcsos zarojel: {name}")
    level = 0
    for pos in range(opening, len(source)):
        if source[pos] == "{":
            level += 1
        elif source[pos] == "}":
            level -= 1
            if level == 0:
                return source[opening + 1:pos]
    raise ValueError(f"Lezaratlan struct: {name}")


def members(source):
    return re.findall(r"DECODABLE_MEMBER\s*\(\s*[^,]+\s*,\s*([A-Za-z_]\w*)\s*\)", source)


def read_pansim_specs():
    folder = REF / "format_specs"
    ah = (folder / "agentsFormat.h").read_text(encoding="utf-8-sig")
    lh = (folder / "locationsFormat.h").read_text(encoding="utf-8-sig")
    person = struct_body(ah, "Person")
    person_location = struct_body(ah, "Location")
    agent_fields = [f for f in members(person.replace(person_location, ""))]
    nested_fields = ["locations[]." + f for f in members(person_location)]
    place_fields = members(struct_body(lh, "Place"))
    if not agent_fields or not nested_fields or not place_fields:
        raise ValueError("Nem sikerult a PanSim mezoit kinyerni a helyi .h fajlokbol.")
    return agent_fields + nested_fields, place_fields


def inspect_csv(path, limit):
    # Sem pandas, sem teljes beolvasas: az elso limit sor utan megallunk.
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as stream:
        header_line = stream.readline()
        if not header_line:
            raise ValueError(f"Ures CSV: {path}")
        delim = ";" if header_line.count(";") > header_line.count(",") else ","
        stream.seek(0)
        reader = csv.DictReader(stream, delimiter=delim)
        columns = [c.strip() for c in (reader.fieldnames or []) if c is not None]
        if len(columns) < 2:
            raise ValueError(f"Nem sikerult a CSV fejlécét felismerni: {path}")
        counter = Counter()
        examples = {col: [] for col in columns}
        n = 0
        for row in reader:
            n += 1
            for col in columns:
                value = str(row.get(col, "") or "").strip()
                if value and value.lower() not in {"nan", "null", "none", "na", "n/a"}:
                    counter[col] += 1
                    if value not in examples[col] and len(examples[col]) < 3:
                        examples[col].append(value[:85])
            if n >= limit:
                break
    return {"path": path, "fields": columns, "rows": n, "nonempty": counter,
            "examples": examples, "size_gb": path.stat().st_size / (1024 ** 3)}


def locate_columns(aliases, columns):
    indexed = {normalize(col): col for col in columns}
    found = []
    for key in aliases:
        hit = indexed.get(normalize(key))
        if hit is not None and hit not in found:
            found.append(hit)
    return found


def compare(spec_fields, source, rules, kind):
    results = []
    matched = set()
    for field in spec_fields:
        rule = rules.get(field)
        if rule is None:
            mode, aliases, note = "KÉZI ELLENŐRZÉS", [field], "Nincs előre megadott megfeleltetési javaslat."
        else:
            mode, aliases, note = rule
        candidates = locate_columns(aliases, source["fields"])
        matched.update(candidates)
        if mode in {"LEVEZETÉS", "ÖSSZEKAPCSOLÁS", "INICIALIZÁLÁS", "AZONOSÍTÓKÉPZÉS", "MODELLPARAMÉTER", "SZABÁLY/KITÖLTÉS", "BECSLÉS/KITÖLTÉS", "KAPACITÁSMODELL", "KOORDINÁTAÖSSZEÁLLÍTÁS"}:
            status = "ELŐÁLLÍTANDÓ" if candidates else "ELŐÁLLÍTANDÓ / NINCS KÖZVETLEN MEZŐ"
        else:
            status = "FORRÁSJELÖLT MEGVAN" if candidates else "NINCS KÖZVETLEN FORRÁSJELÖLT"
        results.append({
            "PanSim_oldal": kind,
            "PanSim_mezo": field,
            "forrasjeloltek": " | ".join(candidates),
            "feladat": mode,
            "allapot": status,
            "megjegyzes": note,
        })
    return results, matched


def save_csv(path, rows, fields):
    with path.open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def main():
    print("=== 21. PanSim bemeneti séma és saját adatok: összevetés ===")
    agent_path = find_path(AGENT_CANDIDATES, "ÁGENS")
    poi_path = find_path(POI_CANDIDATES, "POI")
    if agent_path is None or poi_path is None:
        print("A fenti fájlútvonalat javítsd a script elején; egyik adatbázist sem módosítottam.")
        return
    agent_spec, loc_spec = read_pansim_specs()
    agents = inspect_csv(agent_path, SAMPLE_ROWS)
    pois = inspect_csv(poi_path, SAMPLE_ROWS)
    agent_comparison, agent_used = compare(agent_spec, agents, AGENT_RULES, "agents.json")
    loc_comparison, poi_used = compare(loc_spec, pois, LOCATION_RULES, "locations.json")

    OUT.mkdir(parents=True, exist_ok=True)
    comparison_fields = ["PanSim_oldal", "PanSim_mezo", "forrasjeloltek", "feladat", "allapot", "megjegyzes"]
    save_csv(OUT / "01_agent_schema_comparison.csv", agent_comparison, comparison_fields)
    save_csv(OUT / "02_location_schema_comparison.csv", loc_comparison, comparison_fields)

    inventory = []
    for source_name, data, used in [("AGENS", agents, agent_used), ("POI", pois, poi_used)]:
        for col in data["fields"]:
            inventory.append({
                "forras": source_name,
                "oszlop": col,
                "auditban_megjelolt_forras": "IGEN" if col in used else "NEM (ettől még később hasznos lehet)",
                "nemures_szazalek_a_mintaban": round(100 * data["nonempty"][col] / max(data["rows"], 1), 1),
                "mintaertekek": " | ".join(data["examples"][col]),
            })
    save_csv(OUT / "03_own_source_field_inventory.csv", inventory,
             ["forras", "oszlop", "auditban_megjelolt_forras", "nemures_szazalek_a_mintaban", "mintaertekek"])

    text = [
        "21. PANSiM SCHEMA AUDIT - CSAK MEZŐÖSSZEVETÉS",
        "================================================",
        "Az audit nem generál ágenseket, helyszíneket vagy hozzárendeléseket.",
        "NEM ellenőrzi a teljes CSV-k minden sorát, csak a mezőket és az első mintasorokat.",
        "",
        f"Ágensforrás: {agent_path}",
        f"Méret: {agents['size_gb']:.2f} GiB, oszlopok: {len(agents['fields'])}, mintasorok: {agents['rows']}",
        f"POI-forrás: {poi_path}",
        f"Méret: {pois['size_gb']:.2f} GiB, oszlopok: {len(pois['fields'])}, mintasorok: {pois['rows']}",
        "",
        f"PanSim agents.json mezők: {', '.join(agent_spec)}",
        f"PanSim locations.json mezők: {', '.join(loc_spec)}",
        "",
        "FIGYELMEZTETÉSEK:",
        "- A CSV-k több oszlopa nem feltétlenül felesleges: a hozzárendeléshez/kódoláshoz még szükség lehet rájuk.",
        "- A PanSim agent state fertőzési/állapot mező; a preCond alapbetegség, tehát NEM azonosak.",
        "- A PanSim agent typeID ágenstípus; locations[].typeID kért aktivitás/helyszíntípus.",
        "- A helyszín tényleges kategóriája (locations.json type) eltérhet a kért aktivitás típusától.",
        "- A lakóhelyek, a workplace/facility adatok és az osztálytermek külön helyszínforrásból származhatnak.",
        "- A POI-k numerikus kategóriáit, a koordinátatömb sorrendjét és a kapacitásokat később ellenőrizni kell.",
        "- Hiányzó forrásjelölt még NEM bizonyítja, hogy a szükséges adat nincs meg más fájlban.",
        "- Nincs változás a forrás CSV-kben. Nincs teljes adathalmaz beolvasás.",
        "",
        "ÁGENS MEZŐK:",
    ]
    for row in agent_comparison:
        text.append(f"  {row['PanSim_mezo']:<22} {row['allapot']:<40} forrás: {row['forrasjeloltek'] or '-'}")
    text.extend(["", "HELYSZÍN MEZŐK:"])
    for row in loc_comparison:
        text.append(f"  {row['PanSim_mezo']:<22} {row['allapot']:<40} forrás: {row['forrasjeloltek'] or '-'}")
    (OUT / "04_audit_report.txt").write_text("\n".join(text) + "\n", encoding="utf-8")

    print(f"\nÁgens: {len(agents['fields'])} saját mező, {len(agent_spec)} PanSim mező")
    print(f"POI:   {len(pois['fields'])} saját mező, {len(loc_spec)} PanSim helyszínmező")
    print("A két nagy adatfájlból csak", SAMPLE_ROWS, "mintasort olvastam (legfeljebb).")
    print("\nKimenetek:")
    for name in ["01_agent_schema_comparison.csv", "02_location_schema_comparison.csv",
                 "03_own_source_field_inventory.csv", "04_audit_report.txt"]:
        print(" -", OUT / name)
    print("\nKérlek, küldd el a 04_audit_report.txt tartalmát és szükség esetén a két összehasonlító CSV-t.")


if __name__ == "__main__":
    main()
