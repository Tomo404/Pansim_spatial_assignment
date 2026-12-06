
"""PanSim 12 v3: célzott, ellenőrzött javítás a 12-es v2 CSV-jéhez.

PyCharm: Run. Csomagok: pandas, shapely >= 2.
NEM futtatja újra az országos hozzárendelést, és NEM írja felül a v2 kimenetet.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import xml.etree.ElementTree as ET

import pandas as pd
from shapely.geometry import LineString, Point
from shapely.ops import polygonize, unary_union

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "outputs/poi_settlement_assignment/01_pois_with_osm_settlement.csv"
REFERENCE = ROOT / "outputs/ghsl_quality_review/01_all_settlement_cell_weight_summaries.csv"
OSM = ROOT / "data/raw_ghsl/hungary_filtered.osm"
OUTPUT = ROOT / "outputs/poi_settlement_assignment_v3"
MARGITSZIGET_RELATION_ID = "3232203"
BUDAPEST_XIII_RELATION_ID = "1605916"
# Az OSM-ben Margitsziget admin_level=10, a XIII. kerülethez rendelve.
EXPECTED_AFFECTED_NAMES = {
    "Komló": "ghsl_cells_baranya",
    "Kömlő": "ghsl_cells_heves",
    "Komoró": "ghsl_cells_szabolcs_szatmar_bereg",
    "Kömörő": "ghsl_cells_szabolcs_szatmar_bereg",
}
REVIEW_STATUSES = {"AMBIGUOUS_BOUNDARY", "MISSING_COORDINATES", "BOUNDARY_MATCH_KSH_UNRESOLVED", "AMBIGUOUS_KSH_REFERENCE"}


def load_ksh_lookup():
    if not REFERENCE.is_file():
        raise FileNotFoundError(f"Hiányzik a GHSL master: {REFERENCE}. Állítsd át a REFERENCE útvonalat.")
    df = pd.read_csv(REFERENCE, dtype=str, keep_default_na=False)
    needed = {"settlement_name", "settlement_ksh_code", "output_folder"}
    if not needed.issubset(df.columns):
        raise ValueError(f"Hiányzó referencia-oszlopok: {needed-set(df.columns)}")
    lookup = {}
    for name, folder in EXPECTED_AFFECTED_NAMES.items():
        rows = df.loc[(df.settlement_name == name) & (df.output_folder == folder), "settlement_ksh_code"]
        codes = sorted(set(rows.loc[rows.ne("")]))
        if len(codes) != 1:
            raise ValueError(f"{name}: nem egyértelmű a KSH kód ({folder}): {codes}")
        lookup[name] = codes[0]
    rows = df.loc[(df.settlement_name == "Budapest 13. ker.") & (df.output_folder == "ghsl_cells_budapest"), "settlement_ksh_code"]
    codes = sorted(set(rows.loc[rows.ne("")]))
    if len(codes) != 1:
        raise ValueError(f"Budapest XIII.: nem egyértelmű KSH: {codes}")
    lookup["Budapest XIII."] = codes[0]
    print("Ellenőrzött KSH referencia:", lookup)
    return lookup


def read_margitsziget_geometry():
    """Csak az ismert Margitsziget relation way-jeit és node-jait olvassa ki.

    A bezáratlan/hianyos geometria nem használható automatikus hozzárendelésre.
    """
    rel_members = []
    for _, element in ET.iterparse(OSM, events=("end",)):
        if element.tag == "relation" and element.get("id") == MARGITSZIGET_RELATION_ID:
            tags = {t.get("k"): t.get("v") for t in element.findall("tag")}
            if tags.get("name") != "Margitsziget" or tags.get("admin_level") != "10":
                raise ValueError("A Margitsziget OSM relation címkéi nem egyeznek a várttal.")
            rel_members = [(m.get("ref"), m.get("role", "")) for m in element.findall("member") if m.get("type") == "way"]
        if element.tag in ("node", "way", "relation"):
            element.clear()
    if not rel_members:
        raise ValueError("A Margitsziget relation nem található az OSM-fájlban.")
    wanted_ways = {wid for wid, _ in rel_members}
    ways = {}
    wanted_nodes = set()
    for _, e in ET.iterparse(OSM, events=("end",)):
        if e.tag == "way" and e.get("id") in wanted_ways:
            nds = [n.get("ref") for n in e.findall("nd")]
            ways[e.get("id")] = nds
            wanted_nodes.update(nds)
        if e.tag in ("node", "way", "relation"):
            e.clear()
    coords = {}
    for _, e in ET.iterparse(OSM, events=("end",)):
        if e.tag == "node" and e.get("id") in wanted_nodes:
            coords[e.get("id")] = (float(e.get("lon")), float(e.get("lat")))
        if e.tag in ("node", "way", "relation"):
            e.clear()
    if len(ways) != len(wanted_ways) or len(coords) != len(wanted_nodes):
        raise ValueError("Margitsziget határa hiányos: automatikus javítás letiltva.")
    outer, inner = [], []
    for wid, role in rel_members:
        line = LineString([coords[node_id] for node_id in ways[wid]])
        if role == "inner":
            inner.append(line)
        elif role in ("outer", ""):
            outer.append(line)
    rings = list(polygonize(unary_union(outer)))
    if not rings:
        raise ValueError("A Margitsziget poligon nem zárható.")
    geometry = unary_union(rings)
    if inner:
        geometry = geometry.difference(unary_union(list(polygonize(unary_union(inner)))))
    if geometry.is_empty or not geometry.is_valid:
        raise ValueError("Margitsziget határgeometria érvénytelen.")
    return geometry


def main():
    for path in (INPUT, REFERENCE, OSM):
        if not path.is_file():
            raise FileNotFoundError(f"Hiányzó bemenet: {path}")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    ksh = load_ksh_lookup()
    df = pd.read_csv(INPUT, dtype=str, keep_default_na=False, low_memory=False)
    if df.poi_id.duplicated().any():
        raise ValueError("Duplikált poi_id a v2 kimenetben: a patch leállt.")
    previous = Counter(df.assignment_status)
    print("V2 státuszok:", dict(previous))
    df["v3_patch_reason"] = ""
    df["v3_original_assignment_status"] = df.assignment_status
    df["v3_manual_review_note"] = ""
    changes = []

    # 1) Nevek ÉS a GHSL referencia szerinti megfelelő megyei folder.
    for name in EXPECTED_AFFECTED_NAMES:
        mask = (df.assignment_status == "AMBIGUOUS_KSH_REFERENCE") & (df.osm_settlement_name == name)
        for index in df.index[mask]:
            old = df.at[index, "assignment_status"]
            df.at[index, "settlement_ksh_code"] = ksh[name]
            df.at[index, "assignment_status"] = "MATCHED"
            df.at[index, "country_code"] = "HU"
            df.at[index, "country_evidence"] = "V3_OSM_BOUNDARY_AND_COUNTY_GHSL_REFERENCE"
            df.at[index, "v3_patch_reason"] = "UNAMBIGUOUS_COUNTY_GHSL_REFERENCE"
            changes.append((df.at[index, "poi_id"], name, old, "MATCHED", ksh[name], "county_reference"))

    # 2) Margitsziget: CSAK a Budapest néven egyetlen határba eső POI-kra.
    bmask = (df.assignment_status == "BOUNDARY_MATCH_KSH_UNRESOLVED") & (df.osm_settlement_name == "Budapest")
    if bmask.any():
        island = read_margitsziget_geometry()
        for index in df.index[bmask]:
            lat = pd.to_numeric(df.at[index, "latitude"], errors="coerce")
            lon = pd.to_numeric(df.at[index, "longitude"], errors="coerce")
            if pd.isna(lat) or pd.isna(lon):
                df.at[index, "v3_manual_review_note"] = "Budapest: missing coordinate"
                continue
            if island.covers(Point(float(lon), float(lat))):
                old = df.at[index, "assignment_status"]
                df.at[index, "osm_settlement_name"] = "XIII. kerület"
                df.at[index, "osm_boundary_relation_id"] = BUDAPEST_XIII_RELATION_ID
                df.at[index, "settlement_ksh_code"] = ksh["Budapest XIII."]
                df.at[index, "assignment_status"] = "MATCHED"
                df.at[index, "country_code"] = "HU"
                df.at[index, "country_evidence"] = "V3_MARGITSZIGET_OSM_ADMIN10_POLYGON"
                df.at[index, "v3_patch_reason"] = "MARGITSZIGET_TO_DISTRICT_XIII"
                changes.append((df.at[index, "poi_id"], "Margitsziget", old, "MATCHED", ksh["Budapest XIII."], "osm_admin10_polygon"))
            else:
                df.at[index, "v3_manual_review_note"] = "Budapest polygon matched, but outside the Margitsziget relation; no automatic patch"

    # 3) A három különleges esetet NEM mozgatjuk, és nem találunk ki koordinátát.
    special = {
        "node/3484805354": "Two administrative boundaries: keep AMBIGUOUS_BOUNDARY for geometric review",
        "relation/5994681": "Vadalmási vadászház: relation coordinates missing; geometry needs reconstruction",
        "relation/15414917": "Radnóti Miklós Színház: relation coordinates missing; geometry needs reconstruction",
    }
    for pid, note in special.items():
        mask = df.poi_id == pid
        if mask.any():
            df.loc[mask, "v3_manual_review_note"] = note

    # Nem módosított státuszok változatlanok; FOREIGN marad FOREIGN.
    if (df.loc[df.v3_original_assignment_status == "FOREIGN", "assignment_status"] != "FOREIGN").any():
        raise AssertionError("FOREIGN státusz véletlenül módosult")
    if len(df) != sum(previous.values()):
        raise AssertionError("Eltűnt POI-sor")

    df.to_csv(OUTPUT / "01_pois_with_osm_settlement_v3.csv", index=False, encoding="utf-8-sig")
    changed_df = pd.DataFrame(changes, columns=["poi_id", "target_name", "old_status", "new_status", "ksh_code", "evidence"])
    changed_df.to_csv(OUTPUT / "02_v3_changes.csv", index=False, encoding="utf-8-sig")
    unresolved = df[df.assignment_status.isin(REVIEW_STATUSES)].copy()
    unresolved.to_csv(OUTPUT / "03_remaining_review.csv", index=False, encoding="utf-8-sig")
    summary = pd.DataFrame([{"status": key, "before": previous[key], "after": Counter(df.assignment_status)[key]} for key in sorted(set(previous) | set(df.assignment_status))])
    summary.to_csv(OUTPUT / "04_status_comparison.csv", index=False, encoding="utf-8-sig")
    counts = changed_df.evidence.value_counts().to_dict() if len(changed_df) else {}
    print("Kész!", OUTPUT)
    print("Javítások:", counts)
    print("Maradék ellenőrzendő:", len(unresolved))
    print(summary.to_string(index=False))


if __name__ == "__main__":
    main()
