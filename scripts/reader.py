from pathlib import Path
import csv

ROOT = Path(r"C:\Users\mshco\PycharmProjects\pansim_ghsl_residence_assignment")

AGENTS = ROOT / "data/raw_agents/157_agents_with_optimized_health_status.csv"

RAW = ROOT / "data/raw_boundaries"

TARGETS = {
    "05": "05_generated_households",
    "17": "17_generated_households_with_composition",
    "18": "18_generated_agents_from_households_experimental",
}

FIELDS = [
    "agent_id",
    "household_id",
    "dwelling_id",
    "settlement_ksh_code",
    "household_size_numeric",
    "household_age_composition",
    "household_employment_composition",
    "broad_age_group",
    "economic_activity_status",
    "exact_age",
    "employment_layer_status",
]

def read_header(path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return set(csv.reader(f).__next__())

print("=== 157-ES ÁGENSÁLLOMÁNY ===")

agent_cols = read_header(AGENTS)

for field in FIELDS:
    print(f"{field}: {'MEGVAN' if field in agent_cols else 'HIÁNYZIK'}")

print("\n=== JÚLIUSI ÁLLOMÁNYOK ===")

for number, stem in TARGETS.items():
    matches = [
        p for p in RAW.iterdir()
        if p.is_file() and p.stem == stem
    ]

    if not matches:
        print(f"{number}: NEM TALÁLHATÓ")
        continue

    path = matches[0]
    print(f"\n{number}: {path.name}")

    if path.suffix.lower() not in {".csv", ".txt"}:
        print("Nem CSV kiterjesztés; külön ellenőrzendő.")
        continue

    cols = read_header(path)

    for field in FIELDS:
        if field in cols:
            print("  ", field)

    print("  157-essel közös oszlopok:", len(cols & agent_cols))

print("\n=== GHSL PYTHON-SCRIPTEK HIVATKOZÁSAI ===")

search_terms = [
    "05_generated_households",
    "17_generated_households",
    "18_generated_agents",
    "raw_boundaries",
    "household_age_composition",
    "household_employment_composition",
]

hits = 0

for script in sorted(ROOT.rglob("*.py")):
    if ".venv" in script.parts or "venv" in script.parts:
        continue

    try:
        content = script.read_text(
            encoding="utf-8-sig", errors="replace"
        ).lower()
    except OSError:
        continue

    found = [term for term in search_terms if term.lower() in content]

    if found:
        hits += 1
        print(f"\n{script.relative_to(ROOT)}")
        print("  Találatok:", ", ".join(found))

print(f"\nÖSSZESEN {hits} script tartalmaz releváns hivatkozást.")