"""PanSim 12: OSM településhatárok és országos POI-k térbeli összekapcsolása.

Telepítés PyCharm interpreterbe: pip install pandas shapely
Futtatás: Run (nincs parancssori paraméter).
FONTOS: OSM geometria szerinti település != automatikusan KSH településazonosító.
A bizonytalan hozzárendeléseket NEM találgatjuk ki.
"""
from __future__ import annotations

import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

ROOT = Path(__file__).resolve().parents[1]
OSM_FILE = ROOT / 'data' / 'raw_ghsl' / 'hungary_filtered.osm'
POI_FILE = ROOT / 'outputs' / 'poi_preparation' / '01_national_poi_catalog.csv'
OUTPUT = ROOT / 'outputs' / 'poi_settlement_assignment'
# Opcionális: 20 megye + Budapest már elkészült GHSL összesítő fájljai.
# Ha nem találja őket, az OSM településhez rendelés ettől még működik, KSH mezők üresek maradnak.
GHSL_SUMMARY_GLOB = 'outputs/**/02_settlement_ghsl_cell_weight_summary.csv'


def norm(s):
    if pd.isna(s):
        return ''
    s = unicodedata.normalize('NFKD', str(s).lower())
    s = ''.join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9]+', ' ', s)).strip()


def budapest_alias(s):
    """OSM XIII. kerület -> budapest 13; más elnevezések továbbra is felülvizsgálandók."""
    s = str(s or '').strip()
    m = re.match(r'^([IVXLCDM]+)\.\s*ker[uü]let$', s, re.I)
    if not m:
        return norm(s)
    roman = m.group(1).upper()
    vals = {'I': 1, 'V': 5, 'X': 10, 'L': 50, 'C': 100, 'D': 500, 'M': 1000}
    n = 0
    for i, c in enumerate(roman):
        v = vals[c]
        n += -v if i + 1 < len(roman) and v < vals[roman[i + 1]] else v
    return f'budapest {n}'


def load_reference():
    matches = sorted(ROOT.glob(GHSL_SUMMARY_GLOB))
    frames = []
    for f in matches:
        try:
            d = pd.read_csv(f, dtype={'settlement_ksh_code': 'string'}, usecols=['settlement_ksh_code', 'settlement_name'])
            frames.append(d)
        except (ValueError, pd.errors.EmptyDataError):
            pass
    if not frames:
        print('FIGYELEM: Nem találtam megyei GHSL település-összesítőket; KSH-azonosítás üres marad.')
        return {}
    d = pd.concat(frames, ignore_index=True).dropna().drop_duplicates()
    result = defaultdict(set)
    for r in d.itertuples(index=False):
        result[norm(r.settlement_name)].add(str(r.settlement_ksh_code))
    return result


def load_boundary_geometries(path):
    """Két menetben összegyűjti az admin_level=8, illetve Bp. kerület (9) relationök geometriáját.
    Ez az OSM-tagelt közigazgatási területek közelítése. Hibás/hiányzó gyűrűk review-ba kerülnek.
    """
    relations = []
    relevant_ways = set()
    for _, elem in ET.iterparse(path, events=('end',)):
        if elem.tag == 'relation':
            tags = {t.get('k'): t.get('v') for t in elem.findall('tag')}
            name = tags.get('name', '')
            level = tags.get('admin_level')
            if tags.get('boundary') == 'administrative' and (level == '8' or (level == '9' and 'kerület' in name.lower())):
                members = [(m.get('ref'), m.get('role') or '') for m in elem.findall('member') if m.get('type') == 'way']
                relevant_ways.update(ref for ref, _ in members)
                relations.append((elem.get('id'), name, level, members))
        if elem.tag in ('node', 'way', 'relation'):
            elem.clear()
    print(f'OSM határ-relationök: {len(relations):,}; szükséges way-ek: {len(relevant_ways):,}')
    way_nodes = {}
    required_nodes = set()
    for _, elem in ET.iterparse(path, events=('end',)):
        if elem.tag == 'way' and elem.get('id') in relevant_ways:
            ids = [n.get('ref') for n in elem.findall('nd')]
            way_nodes[elem.get('id')] = ids
            required_nodes.update(ids)
        if elem.tag in ('node', 'way', 'relation'):
            elem.clear()
    nodes = {}
    for _, elem in ET.iterparse(path, events=('end',)):
        if elem.tag == 'node' and elem.get('id') in required_nodes:
            if elem.get('lat') is not None and elem.get('lon') is not None:
                nodes[elem.get('id')] = (float(elem.get('lon')), float(elem.get('lat')))
        if elem.tag in ('node', 'way', 'relation'):
            elem.clear()
    print(f'Határ-geometriához használt pontok: {len(nodes):,}')
    records, broken = [], []
    for rid, name, level, members in relations:
        outer, inner = [], []
        missing_segments = 0
        for wid, role in members:
            ids = way_nodes.get(wid)
            if not ids or any(n not in nodes for n in ids):
                missing_segments += 1
                continue
            coords = [nodes[n] for n in ids]
            if len(coords) < 2:
                continue
            line = LineString(coords)
            if role == 'inner':
                inner.append(line)
            elif role in ('outer', ''):
                outer.append(line)
        try:
            polys = list(polygonize(unary_union(outer))) if outer else []
            geom = unary_union(polys) if polys else None
            if geom is not None and not geom.is_empty and inner:
                holes = list(polygonize(unary_union(inner)))
                if holes:
                    geom = geom.difference(unary_union(holes))
            if geom is not None and not geom.is_valid:
                geom = geom.buffer(0)
            if geom is None or geom.is_empty:
                broken.append({'osm_relation_id': rid, 'name': name, 'reason': 'no_closed_polygon', 'missing_segments': missing_segments})
                continue
            records.append({'osm_relation_id': rid, 'name': name, 'admin_level': level,
                            'geometry': geom, 'missing_segments': missing_segments})
            if missing_segments:
                broken.append({'osm_relation_id': rid, 'name': name, 'reason': 'partial_geometry', 'missing_segments': missing_segments})
        except Exception as ex:
            broken.append({'osm_relation_id': rid, 'name': name, 'reason': str(ex)[:160], 'missing_segments': missing_segments})
    return records, broken


def assign():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if not OSM_FILE.is_file() or not POI_FILE.is_file():
        raise FileNotFoundError('Ellenőrizd az OSM_FILE és POI_FILE útvonalakat a script elején!')
    ref = load_reference()
    boundaries, issues = load_boundary_geometries(OSM_FILE)
    if not boundaries:
        raise RuntimeError('Nincs érvényes településgeometria: ellenőrizd az OSM-file teljességét.')
    pd.DataFrame(issues, columns=['osm_relation_id','name','reason','missing_segments']).to_csv(OUTPUT / '04_boundary_geometry_issues.csv', index=False, encoding='utf-8-sig')
    geo = [b['geometry'] for b in boundaries]
    tree = STRtree(geo)
    print(f'Felépített geometriai határok: {len(geo):,}')
    poi = pd.read_csv(POI_FILE, dtype={'osm_id': 'string'}, low_memory=False)
    rows, review = [], []
    status_counts = Counter()
    for i, r in enumerate(poi.itertuples(index=False)):
        rec = r._asdict()
        lat, lon = rec.get('latitude'), rec.get('longitude')
        tags = json.loads(rec.get('osm_tags_json') or '{}')
        tag_city = tags.get('addr:city', '')
        match = []
        if pd.notna(lat) and pd.notna(lon):
            pt = Point(float(lon), float(lat))
            for ix in tree.query(pt):
                b = boundaries[int(ix)]
                if b['geometry'].covers(pt):
                    match.append(b)
        # admin 9 Budapest-kerületet előnyben részesítjük az admin 8 Budapest határral szemben.
        districts = [b for b in match if b['admin_level'] == '9']
        if districts:
            match = districts
        match = sorted(match, key=lambda b: b['geometry'].area)
        selected = match[0] if len(match) == 1 else None
        osm_name = selected['name'] if selected else ''
        osm_relation_id = selected['osm_relation_id'] if selected else ''
        possible_codes = ref.get(norm(osm_name), set()) if selected else set()
        ksh = next(iter(possible_codes)) if len(possible_codes) == 1 else ''
        if pd.isna(lat) or pd.isna(lon):
            status = 'MISSING_COORDINATES'
        elif not match:
            status = 'NO_BOUNDARY_MATCH'
        elif len(match) > 1:
            status = 'AMBIGUOUS_BOUNDARY'
        elif not ksh:
            status = 'BOUNDARY_MATCH_KSH_UNRESOLVED'
        else:
            status = 'MATCHED'
        # Az addr:city kizárólag ellenőrző jelzés: nem írhatja felül a geometriát.
        city_conflict = bool(selected and tag_city and norm(tag_city) not in {norm(osm_name), 'budapest' if selected['admin_level']=='9' else norm(osm_name)})
        status_counts[status] += 1
        row = {'poi_id': rec['poi_id'], 'osm_type': rec['osm_type'], 'osm_id': rec['osm_id'],
               'name': rec.get('name'), 'latitude': lat, 'longitude': lon,
               'primary_pansim_category': rec.get('primary_pansim_category'),
               'osm_boundary_relation_id': osm_relation_id, 'osm_settlement_name': osm_name,
               'settlement_ksh_code': ksh, 'osm_addr_city': tag_city,
               'assignment_status': status, 'addr_city_conflict': city_conflict,
               'boundary_matches': len(match), 'matching_relation_ids': ';'.join(b['osm_relation_id'] for b in match)}
        rows.append(row)
        if status != 'MATCHED' or city_conflict:
            review.append(row)
        if (i + 1) % 30000 == 0:
            print(f'Feldolgozva: {i+1:,} POI')
    pd.DataFrame(rows).to_csv(OUTPUT / '01_pois_with_osm_settlement.csv', index=False, encoding='utf-8-sig')
    pd.DataFrame(review, columns=pd.DataFrame(rows).columns).to_csv(OUTPUT / '02_poi_settlement_review.csv', index=False, encoding='utf-8-sig')
    pd.DataFrame([{'assignment_status': k, 'poi_count': v} for k,v in sorted(status_counts.items())]).to_csv(OUTPUT / '03_assignment_summary.csv', index=False, encoding='utf-8-sig')
    print('Kész. Eredmények:', OUTPUT)
    for k,v in sorted(status_counts.items()): print(f'  {k}: {v:,}')
    print('FIGYELEM: A határ nélküli, bizonytalan és KSH nélküli esetek NINCSENEK automatikusan más településhez átrakva.')


if __name__ == '__main__':
    assign()
