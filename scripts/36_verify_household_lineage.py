
from pathlib import Path
from collections import Counter
import csv
from itertools import zip_longest

ROOT = Path(r"C:\Users\mshco\PycharmProjects\pansim_ghsl_residence_assignment")
RAW = ROOT / "data" / "raw_boundaries"

FILES = {
    "05": RAW / "05_generated_households.csv",
    "17": RAW / "17_generated_households_with_composition.csv",
    "18": RAW / "18_generated_agents_from_households_experimental.csv",
    "157": ROOT / "data" / "raw_agents" /
           "157_agents_with_optimized_health_status.csv",
}

HOUSEHOLD_FIELDS = [
    "household_id",
    "dwelling_id",
    "settlement_ksh_code",
    "household_size_numeric",
]

AGENT_LINK_FIELDS = [
    "agent_id",
    "household_id",
    "dwelling_id",
    "settlement_ksh_code",
    "household_size_numeric",
]

COMPOSITION_FIELDS = [
    "household_age_composition",
    "household_employment_composition",
]

PERSON_FIELDS = [
    "broad_age_group",
    "economic_activity_status",
]

SAMPLE_MODULO = 997
MAX_EXAMPLES = 5


def normalize(value):
    return str(value or "").strip()


def household_is_sampled(household_id):
    suffix = household_id.rsplit("_", 1)[-1]
    return suffix.isdigit() and int(suffix) % SAMPLE_MODULO == 0


def record_difference(counter, examples, field, key, a, b):
    counter[field] += 1
    if len(examples) < MAX_EXAMPLES:
        examples.append((key, field, a, b))


def compare_05_17():
    print("\n========== 05 vs 17 ==========")

    counts = Counter()
    examples = []
    samples = {}

    with FILES["05"].open("r", encoding="utf-8-sig", newline="") as f05, \
         FILES["17"].open("r", encoding="utf-8-sig", newline="") as f17:

        r05 = csv.DictReader(f05)
        r17 = csv.DictReader(f17)

        required = HOUSEHOLD_FIELDS
        for label, reader in [("05", r05), ("17", r17)]:
            missing = set(required) - set(reader.fieldnames or [])
            if missing:
                raise ValueError(f"{label}: hiányzó oszlopok: {missing}")

        for a, b in zip_longest(r05, r17):
            counts["rows"] += 1

            if a is None or b is None:
                counts["row_count_mismatch"] += 1
                continue

            if a["household_id"] != b["household_id"]:
                counts["different_row_order_or_id"] += 1

            for field in HOUSEHOLD_FIELDS:
                x = normalize(a.get(field))
                y = normalize(b.get(field))
                if x != y:
                    record_difference(
                        counts, examples, field,
                        a["household_id"], x, y
                    )

            hid = normalize(b["household_id"])
            if household_is_sampled(hid):
                samples[hid] = {
                    field: normalize(b.get(field))
                    for field in HOUSEHOLD_FIELDS + COMPOSITION_FIELDS
                }

            if counts["rows"] % 1_000_000 == 0:
                print("Háztartások:", f"{counts['rows']:,}")

    print("Összehasonlított sorpozíciók:", f"{counts['rows']:,}")
    for field in ["row_count_mismatch",
                  "different_row_order_or_id"] + HOUSEHOLD_FIELDS:
        print(f"  {field}: {counts[field]:,}")

    print("Mintavételes háztartások:", len(samples))
    for example in examples:
        print("  ELTÉRÉS:", example)

    print("FONTOS: a teljes összevetés sorpozíció alapján történt.")
    if counts["different_row_order_or_id"]:
        print("FIGYELEM: eltérő sorrend vagy azonosítók.")
        print("A kapcsolatok kulcsalapú teljes ellenőrzése külön szükséges.")

    return samples


def compare_18_157(samples):
    print("\n========== 18 vs 157 ==========")

    counts = Counter()
    examples = []
    sample_counts = Counter()

    fields = AGENT_LINK_FIELDS + COMPOSITION_FIELDS + PERSON_FIELDS

    with FILES["18"].open("r", encoding="utf-8-sig", newline="") as f18, \
         FILES["157"].open("r", encoding="utf-8-sig", newline="") as f157:

        r18 = csv.DictReader(f18)
        r157 = csv.DictReader(f157)

        for label, reader in [("18", r18), ("157", r157)]:
            missing = set(fields) - set(reader.fieldnames or [])
            if missing:
                raise ValueError(f"{label}: hiányzó oszlopok: {missing}")

        for a, b in zip_longest(r18, r157):
            counts["rows"] += 1

            if a is None or b is None:
                counts["row_count_mismatch"] += 1
                continue

            aid = normalize(a["agent_id"])

            if normalize(aid) != normalize(b["agent_id"]):
                counts["different_row_order_or_agent_id"] += 1

            for field in fields:
                x = normalize(a.get(field))
                y = normalize(b.get(field))
                if x != y:
                    record_difference(
                        counts, examples, field, aid, x, y
                    )

            hid = normalize(a.get("household_id"))
            if hid in samples:
                counts["sampled_agents"] += 1
                sample_counts[hid] += 1

                target = samples[hid]
                for field in [
                    "dwelling_id",
                    "settlement_ksh_code",
                    "household_size_numeric",
                    "household_age_composition",
                    "household_employment_composition",
                ]:
                    if normalize(a.get(field)) != target[field]:
                        counts["sample_17_vs_18_" + field] += 1

            if counts["rows"] % 1_000_000 == 0:
                print("Ágensek:", f"{counts['rows']:,}")

    print("\nÖsszehasonlított sorpozíciók:", f"{counts['rows']:,}")
    print("Eltérő sorhossz:", counts["row_count_mismatch"])
    print("Eltérő ágensazonosító/sorrend:",
          counts["different_row_order_or_agent_id"])

    print("\nAZONOSÍTÓK ÉS HÁZTARTÁSI KAPCSOLATOK")
    for field in AGENT_LINK_FIELDS:
        print(f"  {field}: {counts[field]:,} eltérés")

    print("\nHÁZTARTÁSI KOMPOZÍCIÓK")
    for field in COMPOSITION_FIELDS:
        print(f"  {field}: {counts[field]:,} eltérés")

    print("\nSZEMÉLYES JELLEMZŐK (KÉSŐBB VÁLTOZHATTAK)")
    for field in PERSON_FIELDS:
        print(f"  {field}: {counts[field]:,} eltérés")

    print("\n17 vs 18 MINTAVÉTELES ELLENŐRZÉS")
    print("Érintett ágensek:", f"{counts['sampled_agents']:,}")

    for field in [
        "dwelling_id",
        "settlement_ksh_code",
        "household_size_numeric",
        "household_age_composition",
        "household_employment_composition",
    ]:
        key = "sample_17_vs_18_" + field
        print(f"  {field}: {counts[key]:,} eltérés")

    size_mismatches = 0
    for hid, record in samples.items():
        expected = int(record["household_size_numeric"])
        if sample_counts[hid] != expected:
            size_mismatches += 1

    print("Mintabeli háztartáslétszám-eltérések:", size_mismatches)

    print("\nELSŐ NÉHÁNY ELTÉRÉS")
    for example in examples:
        print(" ", example)

    print("\nÉRTELMEZÉS")
    if counts["row_count_mismatch"] or \
       counts["different_row_order_or_agent_id"]:
        print("A 18 és 157 eltérő sorrendű vagy azonosítójú.")
        print("Az oszlopeltérések ezért még nem bizonyítanak")
        print("tényleges hozzárendelési hibát.")
        print("Kulcsalapú teljes összehasonlítás szükséges.")
    elif all(counts[field] == 0 for field in
             AGENT_LINK_FIELDS + COMPOSITION_FIELDS):
        print("OK: a 18 és 157 teljes ágensszintű")
        print("háztartási kapcsolatai és címkéi megegyeznek.")
    else:
        print("Az ágensek sorrendje egyezik, de")
        print("háztartási/kompozíciós eltérések találhatók.")
        print("A részletes számlálókat kell értékelni.")


def main():
    for label, path in FILES.items():
        if not path.is_file():
            raise FileNotFoundError(f"{label}: {path}")

    samples = compare_05_17()
    compare_18_157(samples)

    print("\n========== ELLENŐRZÉS KÉSZ ==========")
    print("Eredeti fájlokat nem módosítottunk.")


if __name__ == "__main__":
    main()
