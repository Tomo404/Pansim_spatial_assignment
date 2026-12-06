# -*- coding: utf-8 -*-
"""29c - Orszagos telepulesnev / munkahely-cel KSH EGYEZTETES a 29b exportjaibol.

CEL: kijavitani a 29b nem egyertelmu munkahelyi cel-KSH feloldasat (Budapest
keruletek, ekezetes telepulesek), es ujraszamolni az ingazasi osszesiteseket.

NEM oszt ki POI-t vagy munkahely-epuletet, nem modosítja az eredeti CSV-ket,
nem ir PanSim JSON-t. Csak a 29b mar osszesitett adatait olvassa; nem dolgozza
fel ujra a 9.6 millio agens alapfajljat. Nem javitja ki a lakocella-azonositok
es az agens tipusbesorolasok forrasoldali problemait.

Bemenetek: <projekt>/outputs/national_poi_readiness_29b/01..08*.csv
           <projekt>/outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv
Kimenet:   <projekt>/outputs/national_poi_readiness_29c/

Futtatas: python scripts/29c_reconcile_national_workplace_destinations.py
Python >= 3.10; csak standard library. KSH-kodokat SZOVEGKENT kezeli.
"""
from __future__ import annotations

import csv
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "outputs" / "national_poi_readiness_29b"
POI = ROOT / "outputs" / "national_registry_first_sites_28" / "01_national_poi_registry_primary.csv"
OUT = ROOT / "outputs" / "national_poi_readiness_29c"

INPUTS = {
    "home": "01_settlement_residents_commuting.csv",
    "work": "02_national_workplace_inventory.csv",
    "flow": "03_home_to_work_commuting_flows.csv",
    "coverage": "04_national_required_type_coverage.csv",
    "flags": "05_agent_data_review_flags.csv",
    "poi_counts": "06_poi_type_by_settlement.csv",
}


def csv_rows(path):
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        yield from csv.DictReader(handle)


def save_csv(path, columns, records):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)


def clean_ksh(value):
    text = str(value or "").strip()
    return str(int(text)) if text.isdigit() else text


def strict_key(value):
    """Ekezeteket MEGTARTO osszehasonlito kulcs."""
    s = unicodedata.normalize("NFC", str(value or "")).casefold().strip()
    # Normalizalt szokoz / irasjelek, de az ekezetes betuk megmaradnak.
    return " ".join(re.findall(r"[^\W_]+", s, flags=re.UNICODE))


def ascii_key(value):
    """Csak utolagos fallback. Soha nem eleg eros, ha tobb KSH-ra mutat."""
    s = unicodedata.normalize("NFKD", strict_key(value))
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def roman_to_int(s):
    values = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    out, before = 0, 0
    for char in reversed(s.casefold()):
        n = values.get(char, 0)
        if not n:
            return None
        out += -n if n < before else n
        before = max(before, n)
    # Csak a szabalyos 1..23 romai alakot engedjuk.
    def encode(n):
        parts = ((10,"x"),(9,"ix"),(5,"v"),(4,"iv"),(1,"i"))
        result = ""
        for value, label in parts:
            while n >= value:
                result += label
                n -= value
        return result
    return out if 1 <= out <= 23 and encode(out) == s.casefold() else None


def budapest_district(value):
    text = re.sub(r"\.{2,}", ".", str(value or ""))
    key = strict_key(text)

    match = re.fullmatch(
        r"budapest\s+([0-9]{1,2}|[ivxlcdm]{1,7})(?:\s+ker(?:ület|ulet)?)?",
        key,
    )

    if not match:
        return None

    token = match.group(1)
    number = int(token) if token.isdigit() else roman_to_int(token)

    return number if number is not None and 1 <= number <= 23 else None

def build_index():
    if not POI.is_file():
        raise FileNotFoundError(f"Hianyzo V1 POI: {POI}")
    strict = defaultdict(set)
    loose = defaultdict(set)
    districts = defaultdict(set)
    ksh_districts = defaultdict(set)
    ksh_names = defaultdict(Counter)
    poi_count = Counter()
    for row in csv_rows(POI):
        ksh = clean_ksh(row.get("settlement_ksh_code"))
        city = row.get("settlement", "").strip()
        if not ksh or not city:
            continue
        ksh_names[ksh][city] += 1
        poi_count[ksh] += 1
        strict[strict_key(city)].add(ksh)
        loose[ascii_key(city)].add(ksh)
        district = budapest_district(city)
        if district is not None:
            districts[district].add(ksh)
            ksh_districts[ksh].add(district)
    # Csak konzisztens, egyetlen KSH-hoz tartozo budapesti keruletek automatikusak.
    safe_districts = {}
    for d, ks in districts.items():
        if len(ks) != 1:
            continue
        ksh = next(iter(ks))
        if ksh_districts[ksh] == {d}:
            safe_districts[d] = ksh
    names = {ksh: cs.most_common(1)[0][0] for ksh, cs in ksh_names.items()}
    return strict, loose, districts, ksh_districts, safe_districts, names, poi_count


def resolver(index):
    strict, loose, districts, _, safe_districts, _, _ = index

    def resolve(city):
        city = str(city or "").strip()
        if not city or city.upper() in {"NO_WORK", "NONE", "NAN", "NULL"}:
            return "", "EMPTY_DESTINATION", ""
        district = budapest_district(city)
        if district is not None:
            if district in safe_districts:
                return safe_districts[district], "BUDAPEST_DISTRICT_EXACT", ""
            options = "|".join(sorted(districts.get(district, ())))
            return "", "BUDAPEST_DISTRICT_AMBIGUOUS_OR_NOT_INDEXED", options
        exact = strict.get(strict_key(city), set())
        if len(exact) == 1:
            return next(iter(exact)), "EXACT_ACCENT_PRESERVING_NAME", ""
        if len(exact) > 1:
            return "", "AMBIGUOUS_EXACT_NAME", "|".join(sorted(exact))
        options = loose.get(ascii_key(city), set())
        if len(options) == 1:
            return next(iter(options)), "UNIQUE_ACCENTLESS_FALLBACK", ""
        if len(options) > 1:
            return "", "AMBIGUOUS_ACCENT_COLLISION", "|".join(sorted(options))
        return "", "NAME_NOT_FOUND_IN_V1_POIS", ""

    return resolve


def as_int(val, label):
    try:
        return int(str(val).strip())
    except ValueError as exc:
        raise ValueError(f"Nem egesz szam: {label}={val!r}") from exc


def main():
    for key, filename in INPUTS.items():
        if not (SRC / filename).is_file():
            raise FileNotFoundError(f"Hianyzo 29b {key} bemenet: {SRC / filename}")
    OUT.mkdir(parents=True, exist_ok=True)
    index = build_index()
    resolve = resolver(index)
    _, _, districts, ksh_districts, safe_districts, name_by_ksh, poi_by_ksh = index

    # 29b otthoni osszesiteseit (erdemileg) nem modosítjuk.
    homes = {}
    for row in csv_rows(SRC / INPUTS["home"]):
        ksh = clean_ksh(row["home_ksh"])
        if ksh in homes:
            raise ValueError(f"Duplikalt home KSH a 29b kimenetben: {ksh}")
        homes[ksh] = row

    # Orszagos WP_ leltar: a munkahelyek SZAMA es workers erteke NEM VALTOZIK.
    work_n, work_people = 0, 0
    workplace_resolution = Counter()
    work_cols = [
        "workplace_id", "workers", "workplace_city", "workplace_city_ksh_resolved_29c",
        "city_resolution_29c", "resolution_candidates_29c", "teaor",
        "conflicting_city_labels", "conflicting_teaor_labels", "physical_poi_relation",
        "original_city_resolution_29b", "original_ksh_29b",
    ]
    def workplace_export():
        nonlocal work_n, work_people
        for r in csv_rows(SRC / INPUTS["work"]):
            ksh, status, choices = resolve(r["workplace_city"])
            workers = as_int(r["workers"], "workers")
            work_n += 1
            work_people += workers
            workplace_resolution[status] += workers
            yield {
                "workplace_id": r["workplace_id"], "workers": workers,
                "workplace_city": r["workplace_city"],
                "workplace_city_ksh_resolved_29c": ksh,
                "city_resolution_29c": status, "resolution_candidates_29c": choices,
                "teaor": r["teaor"],
                "conflicting_city_labels": r["conflicting_city_labels"],
                "conflicting_teaor_labels": r["conflicting_teaor_labels"],
                "physical_poi_relation": r["physical_poi_relation"],
                "original_city_resolution_29b": r["city_resolution"],
                "original_ksh_29b": r["workplace_city_ksh_if_unique"],
            }
    save_csv(OUT / "02_national_workplace_inventory_29c.csv", work_cols, workplace_export())

    # 03-as lakhely -> munkacel folyamok UJRASZAMOLT KSH besorolassal.
    outgoing = Counter()
    incoming = Counter()
    incoming_external = Counter()
    local = Counter()
    unresolved_home = Counter()
    unresolved_city = Counter()
    city_summary = defaultdict(lambda: [0, "", "", "", ""])
    flows_total, resolved_total = 0, 0
    statuses = Counter()
    rows_changed = 0
    flow_cols = [
        "home_ksh", "home_city_from_pois", "work_city_original", "work_city_normalized_29b",
        "workplace_target_ksh_29c", "target_ksh_resolution_29c", "candidate_ksh_if_ambiguous",
        "worker_count", "commute_class_29c", "original_target_ksh_29b", "original_resolution_29b",
    ]
    def flow_export():
        nonlocal flows_total, resolved_total, rows_changed
        for r in csv_rows(SRC / INPUTS["flow"]):
            h = clean_ksh(r["home_ksh"])
            if h not in homes:
                raise ValueError(f"A 03-as flow forras hivatkozik egy ismeretlen home KSH-ra: {h}")
            city = r["work_city_original"]
            n = as_int(r["worker_count"], "worker_count")
            if n < 0:
                raise ValueError("Negativ worker_count")
            target, status, candidates = resolve(city)
            statuses[status] += n
            flows_total += n
            if target:
                resolved_total += n
                incoming[target] += n
                if target == h:
                    local[h] += n
                    cls = "LOCAL_EXACT_KSH"
                else:
                    outgoing[h] += n
                    incoming_external[target] += n
                    cls = "OUTGOING_EXACT_KSH"
            else:
                unresolved_home[h] += n
                unresolved_city[(strict_key(city), status, candidates)] += n
                cls = "DESTINATION_UNRESOLVED"
            if target != clean_ksh(r.get("workplace_target_ksh_if_unique", "")):
                rows_changed += 1
            key = (strict_key(city), city)
            item = city_summary[key]
            item[0] += n
            item[1], item[2], item[3], item[4] = target, status, candidates, r["work_city_normalized"]
            yield {
                "home_ksh": h, "home_city_from_pois": name_by_ksh.get(h, r["home_city_from_pois"]),
                "work_city_original": city, "work_city_normalized_29b": r["work_city_normalized"],
                "workplace_target_ksh_29c": target, "target_ksh_resolution_29c": status,
                "candidate_ksh_if_ambiguous": candidates, "worker_count": n,
                "commute_class_29c": cls,
                "original_target_ksh_29b": r.get("workplace_target_ksh_if_unique", ""),
                "original_resolution_29b": r["target_ksh_resolution"],
            }
    save_csv(OUT / "03_home_to_work_commuting_flows_29c.csv", flow_cols, flow_export())

    # Konzinztencia: a ket munkahelyosszegzes es az EMP_DOM lakos ugyanaz legyen.
    original_domestic = sum(as_int(x["domestic_employed_residents"], "domestic") for x in homes.values())
    if not (flows_total == work_people == original_domestic):
        raise ValueError(f"NEM egyezo orszagos dolgozoszam! 03={flows_total}, 02={work_people}, 01={original_domestic}")
    for h, r in homes.items():
        dom = as_int(r["domestic_employed_residents"], "domestic")
        if local[h] + outgoing[h] + unresolved_home[h] != dom:
            raise ValueError(f"Nem zart az ingazasi merleg: {h}, {dom} vs "
                             f"{local[h]}+{outgoing[h]}+{unresolved_home[h]}")
    if sum(incoming.values()) != resolved_total:
        raise ValueError("A bejovo dolgozok osszege nem egyezik a feloldott orszagos letszammal")

    hcols = [
        "home_ksh", "city_from_pois", "residents", "domestic_employed_residents",
        "foreign_employed_residents", "local_workers_exact_ksh_29c", "outgoing_workers_exact_ksh_29c",
        "workers_with_unresolved_destination_29c", "incoming_workers_exact_ksh_29c",
        "incoming_workers_from_other_ksh_29c", "net_commuting_resolved_only_29c",
        "poi_count", "old_local_workers_by_name_29b", "old_outgoing_workers_by_name_29b",
        "note",
    ]
    hrows = []
    for h, r in sorted(homes.items()):
        hrows.append({
            "home_ksh": h, "city_from_pois": name_by_ksh.get(h, r["city_from_pois"]),
            "residents": r["residents"], "domestic_employed_residents": r["domestic_employed_residents"],
            "foreign_employed_residents": r["foreign_employed_residents"],
            "local_workers_exact_ksh_29c": local[h],
            "outgoing_workers_exact_ksh_29c": outgoing[h],
            "workers_with_unresolved_destination_29c": unresolved_home[h],
            "incoming_workers_exact_ksh_29c": incoming[h],
            "incoming_workers_from_other_ksh_29c": incoming_external[h],
            "net_commuting_resolved_only_29c": incoming_external[h] - outgoing[h],
            "poi_count": poi_by_ksh[h],
            "old_local_workers_by_name_29b": r["local_workers_by_name"],
            "old_outgoing_workers_by_name_29b": r["outgoing_workers_by_name"],
            "note": "RESOLVED_ONLY_29C; unresolved destinations are neither local nor outgoing",
        })
    save_csv(OUT / "01_settlement_residents_commuting_29c.csv", hcols, hrows)

    save_csv(OUT / "06_city_resolution_audit_29c.csv",
             ["work_city_original", "work_city_normalized_29b", "worker_count",
              "resolved_ksh_29c", "resolution_29c", "possible_ksh_29c"],
             ({"work_city_original": city, "work_city_normalized_29b": item[4],
               "worker_count": item[0], "resolved_ksh_29c": item[1],
               "resolution_29c": item[2], "possible_ksh_29c": item[3]}
              for (_, city), item in sorted(city_summary.items(), key=lambda it: -it[1][0])))
    save_csv(OUT / "07_unresolved_work_targets_29c.csv",
             ["work_city_key", "resolution_29c", "possible_ksh_29c", "workers"],
             ({"work_city_key": key, "resolution_29c": status,
               "possible_ksh_29c": options, "workers": count}
              for (key, status, options), count in unresolved_city.most_common()))

    save_csv(OUT / "08_budapest_district_ksh_index_29c.csv",
             ["district_number", "ksh_if_unambiguous", "all_candidate_ksh", "mapping_status"],
             ({"district_number": d, "ksh_if_unambiguous": safe_districts.get(d, ""),
               "all_candidate_ksh": "|".join(sorted(districts.get(d, ()))),
               "mapping_status": "UNIQUE_FROM_V1_POI_LABELS" if d in safe_districts
                                 else "NOT_PROVEN_UNIQUE"}
              for d in range(1, 24)))
    save_csv(OUT / "09_home_ksh_without_pois_29c.csv",
             ["home_ksh", "residents", "domestic_employed_residents", "poi_count"],
             ({"home_ksh": h, "residents": r["residents"],
               "domestic_employed_residents": r["domestic_employed_residents"],
               "poi_count": poi_by_ksh[h]}
              for h, r in sorted(homes.items()) if not poi_by_ksh[h]))

    old_flags = {r["flag"]: as_int(r["agents_affected"], r["flag"])
                 for r in csv_rows(SRC / INPUTS["flags"])}
    notes = {
        "WORK_CITY_KSH_NOT_UNIQUE_OR_MISSING":
            "29b tul tag bizonytalan celokat; 29c 01/02/03/07 ujraszamolva. 05-os AGENS-flag csak teljes ujrafuttatassal frissitheto.",
        "STUDENT_AND_EMPLOYED_DUAL_ROLE":
            "Nem feltetlenul hiba; egy agens lehet egyszerre tanulo es dolgozo. A napirendhez kettos szerep vizsgalata kell.",
        "CONFLICTING_DWELLING_DUPLICATES":
            "A 29b az outputs teljes faja alatt minden 04_dwelling_residence_cells.csv-t felhasznalt. "
            "Ellenorizni kell, hogy ugyanannak az allomanynak regi/proba verziot is betoltott-e; eredeti adatok alapjan kell donteni.",
        "HOME_KSH_NOT_IN_POI_CITY_INDEX":
            "Nem feltetlenul hibas KSH: lehet olyan lakotelepuIes, amelyhez a POI V1-ben nincs egyetlen rekord sem.",
    }
    save_csv(OUT / "05_review_flags_interpretation_29c.csv",
             ["flag", "29b_agents_affected_UNCHANGED", "what_it_means", "corrected_by_29c"],
             ({"flag": name, "29b_agents_affected_UNCHANGED": amount,
               "what_it_means": notes.get(name, "Reszletes forrasoldali ellenorzes kell"),
               "corrected_by_29c": "AGGREGATE_KSH_ONLY" if name == "WORK_CITY_KSH_NOT_UNIQUE_OR_MISSING" else "NO"}
              for name, amount in sorted(old_flags.items(), key=lambda it: -it[1])))

    # A 04-es nem munkahelyleltar, hanem rutinigeny. Hasznos alapdiagnosztika.
    by_loc_status = Counter()
    work_requirement = 0
    for row in csv_rows(SRC / INPUTS["coverage"]):
        loc, status = row["required_location_type"], row["availability_status"]
        n = as_int(row["agents_with_this_requirement"], "agents_with_this_requirement")
        by_loc_status[(loc, status)] += n
        if loc == "4":
            work_requirement += n
    save_csv(OUT / "04_routine_requirement_diagnostic_29c.csv",
             ["required_location_type", "availability_status", "agents_with_requirement",
              "interpretation"],
             ({"required_location_type": loc, "availability_status": status,
               "agents_with_requirement": n,
               "interpretation": "ROUTINE_REQUIREMENT_NOT_JOB_POSITION_COUNT"}
              for (loc, status), n in sorted(by_loc_status.items())))
    report = [
        "29c - ORSZAGOS MUNKAHELYCEL-ES INGÁZÁSI NEVEGYEZTETÉS (NEM POI-KIOSZTÁS)",
        f"29b belfoldi dolgozok: {original_domestic}",
        f"29b egyedi WP azonosito: {work_n}; a dolgozoszam osszeguk: {work_people}",
        f"29b home->work flow dolgozoszam osszege: {flows_total}",
        "Mindharom dolgozoszam egyenlo: IGEN",
        f"29c KSH-ra feloldott belfoldi munkacel: {resolved_total}",
        f"29c feloldatlan belfoldi munkacel: {flows_total-resolved_total}",
        f"29c sajat KSH-ban dolgozok: {sum(local.values())}",
        f"29c masik KSH-ba ingazok (feloldottak): {sum(outgoing.values())}",
        f"29c feloldott KSH-n bejovo nem ott lako dolgozok: {sum(incoming_external.values())}",
        f"29c az eredeti 29b-hez kepest uj KSH-t kapott flow-sorok: {rows_changed}",
        f"Budapesti keruletek, melyekhez az OSM V1 cimkekbol egy KSH bizonyitott: {len(safe_districts)}/23",
        "", "29c MUNKACEL KSH FELOLDAS AZ ALAPJAN:",
        *[f"  {kind}: {n}" for kind, n in statuses.most_common()],
        "", "29b ES 29c FENNALLÓ KERDESEK:",
        f"  29b 04-es location=4 rutinigenyek: {work_requirement}",
        f"  Eltérés a domestic employment totalhoz kepest: {original_domestic-work_requirement}",
        "  Ez NEM hianyzo pozicio: a napi rutint az agens tipusok alapjan olvastuk ki.",
        "  A WP_REFERENCE_MISSING 29b statusz kulfoldi dolgozokhoz is kotodhet; ez nem feltetlenul hibas hazai munkahely.",
        f"  29b diak+dolgozo kettos szerep flag: {old_flags.get('STUDENT_AND_EMPLOYED_DUAL_ROLE',0)}",
        f"  29b ellentmondasos dwelling_id flag: {old_flags.get('CONFLICTING_DWELLING_DUPLICATES',0)}",
        f"  29b lako KSH, amely nincs a POI nevek indexeben: {old_flags.get('HOME_KSH_NOT_IN_POI_CITY_INDEX',0)} agens",
        "  A 29c ezeket a forrasoldali problemakat NEM irja felul.",
        "  A 04-es NO_POI_TYPE_IN_HOME_KSH azt jelenti, hogy a LAKOHELY KSH teruleten nincs adott tipus, nem azt, hogy orszagosan hianyzik.",
        "", "BIZTONSAGI SZABALYOK:",
        "- Budapest 01.. kerulet / III. kerulet / 03. ker. alakok csak egyertelmu POI-beli kerulet-KSH megfelelesnel oldodnak fel.",
        "- Magyar ekezeteket elsodlegesen MEGTARTJUK; Komlo/Kömlo es hasonlo nevek nem olvadnak ossze automatikusan.",
        "- Ha az ekezettelenitett nev tobb KSH-t jelol, feloldatlan marad es a 07-es listaba kerul.",
        "- Az ujraszamolt local / outgoing / incoming besorolas KSH-alapu, nem csak szoveges nev-osszehasonlitas.",
        "- Nem valtoztatja a 29b fajlokat, az eredeti agentes es POI forrasokat, nincs vegleges helyszinkiosztas.",
        "- A kovetkezo lepeshez a kanonikus dwelling-fajlok es a tanulo+dolgozo ket szerepnek meg kell lennie.",
    ]
    (OUT / "10_report_hu_29c.txt").write_text("\n".join(report) + "\n", encoding="utf-8")
    print("\n".join(report[:13]))
    print("\nKimeneti mappa:", OUT)


if __name__ == "__main__":
    main()
