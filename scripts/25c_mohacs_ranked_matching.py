"""25c: Mohácsi intézmények és OSM-helyszínek rangsorolt egyeztetése.
Nincs fix keresési sugár. Nincs automatikus összevonás vagy forrásmódosítás.
A scriptet a projekt scripts mappájába tedd, a 25-ös után futtasd.
"""
from pathlib import Path
from collections import Counter
from difflib import SequenceMatcher
import csv
import json
import math
import re
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'outputs' / 'mohacs_site_subset_preview_25'
OUT = ROOT / 'outputs' / 'mohacs_flexible_matches_25c'
# Opcionális: ha létezik ilyen GeoJSON poligon, a ZIP-pontokat is ellenőrzi.
POLYGON = ROOT / 'data' / 'raw_boundaries' / 'mohacs_boundary.geojson'


def read(name):
    with (SRC / name).open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def write(name, rows, fields):
    with (OUT / name).open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)


def norm(s):
    s = unicodedata.normalize('NFKD', str(s or '').lower())
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return ' '.join(re.findall(r'[a-z0-9]+', s))


def address_match(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 'UNKNOWN'
    if a == b:
        return 'EXACT'
    # Megkülönböztetjük a részleges cím-/utcaegyezést a házszámütközéstől.
    aa, bb = a.split(), b.split()
    numa = [x for x in aa if x.isdigit()]
    numb = [x for x in bb if x.isdigit()]
    street_a = ' '.join(x for x in aa if not x.isdigit())
    street_b = ' '.join(x for x in bb if not x.isdigit())
    if street_a == street_b and numa and numb:
        if numa == numb:
            return 'EXACT'
        if set(numa) & set(numb):
            return 'ADDRESS_RANGE_OVERLAP'  # pl. 16-17 és 17
        return 'HOUSE_NUMBER_CONFLICT'
    return 'SAME_STREET' if street_a == street_b else 'STREET_CONFLICT'


def similarity(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    sa, sb = set(a.split()), set(b.split())
    stop = {'mohacsi','mohacs','es','a','az','tersegi','iskola','ovoda','altalanos'}
    sa -= stop
    sb -= stop
    return max(SequenceMatcher(None, a, b).ratio(),
               len(sa & sb) / max(1, min(len(sa), len(sb))))


def distance(a, b):
    try:
        y1, x1, y2, x2 = (float(a['latitude']), float(a['longitude']),
                           float(b['latitude']), float(b['longitude']))
    except (ValueError, KeyError, TypeError):
        return None
    dlat, dlon = math.radians(y2-y1), math.radians(x2-x1)
    v = (math.sin(dlat/2)**2 + math.cos(math.radians(y1)) *
         math.cos(math.radians(y2)) * math.sin(dlon/2)**2)
    return round(12742000 * math.asin(min(1, math.sqrt(v))), 1)


def inside_ring(x, y, ring):
    inside = False
    for i in range(len(ring)):
        x1, y1 = ring[i-1]
        x2, y2 = ring[i]
        if (y1 > y) != (y2 > y) and x < (x2-x1)*(y-y1)/(y2-y1)+x1:
            inside = not inside
    return inside


def polygon_check(site, geometries):
    if geometries is None:
        return 'NOT_CHECKED'
    try:
        x, y = float(site['longitude']), float(site['latitude'])
    except (ValueError, TypeError):
        return 'UNKNOWN'
    for g in geometries:
        parts = [g['coordinates']] if g['type'] == 'Polygon' else g['coordinates'] if g['type'] == 'MultiPolygon' else []
        for rings in parts:
            if rings and inside_ring(x, y, rings[0]) and not any(inside_ring(x, y, h) for h in rings[1:]):
                return 'INSIDE'
    return 'OUTSIDE'


def polygon_data():
    if not POLYGON.is_file():
        return None
    d = json.loads(POLYGON.read_text(encoding='utf-8-sig'))
    if d['type'] == 'FeatureCollection':
        return [f['geometry'] for f in d['features'] if f.get('geometry')]
    return [d['geometry']] if d['type'] == 'Feature' else [d]


def classify(site, osm):
    match = address_match(site.get('address'), osm.get('osm_address'))
    same_type = site['pansim_type'] == osm['category']
    sim = similarity(site.get('name'), osm.get('name'))
    previous = (osm['poi_id'] == site.get('anchor_osm_poi_id') and
                site.get('anchor_decision') not in ('', 'ZIP_GEOCODE_USED'))
    if match in ('STREET_CONFLICT', 'HOUSE_NUMBER_CONFLICT'):
        return 0, 'ADDRESS_CONFLICT', sim, match
    if previous and same_type:
        return 5, 'PRESERVED_PREVIOUS_ANCHOR', sim, match
    if match == 'EXACT' and same_type:
        return 5, 'EXACT_ADDRESS_SAME_TYPE', sim, match
    if match == 'ADDRESS_RANGE_OVERLAP' and same_type:
        return 3, 'ADDRESS_RANGE_TYPE_REVIEW', sim, match
    if match == 'EXACT':
        return 0, 'EXACT_ADDRESS_CATEGORY_CONFLICT', sim, match
    if same_type and sim >= 0.68:
        return 4, 'NAME_AND_TYPE', sim, match
    if same_type and match == 'SAME_STREET' and sim >= 0.40:
        return 3, 'STREET_NAME_TYPE', sim, match
    if same_type and not osm['name'] and not osm['osm_address']:
        return 2, 'UNLABELLED_SAME_TYPE_PROXY', sim, match
    if not any((osm['name'], osm['osm_address'], osm['amenity'],
                osm['osm_shop'], osm['osm_leisure'])):
        return 1, 'UNCLASSIFIED_PROXY_ONLY', sim, match
    return 0, 'PROXIMITY_ONLY_OR_CATEGORY_CONFLICT', sim, match


def main():
    osm = read('01_mohacs_original_osm_subset.csv')
    sites = read('02_zip_education_address_sites.csv') + read('03_neak_healthcare_address_sites.csv')
    combined = read('04_mohacs_combined_physical_site_preview.csv')
    geometries = polygon_data()
    OUT.mkdir(parents=True, exist_ok=True)
    candidates, rank_rows = [], []
    by_site = {}
    for s in sites:
        status = polygon_check(s, geometries)
        cands = []
        for o in osm:
            d = distance(s, o)
            if d is None:
                continue
            tier, reason, sim, addr = classify(s, o)
            cands.append({
                'site_id': s['site_id'], 'address': s['address'],
                'site_type': s['pansim_type'], 'polygon_check': status,
                'osm_id': o['poi_id'], 'osm_type': o['category'],
                'osm_name': o['name'], 'osm_address': o['osm_address'],
                'distance_m': d, 'tier': tier, 'reason': reason,
                'name_similarity': round(sim, 3), 'address_relation': addr,
                'osm_latitude': o['latitude'], 'osm_longitude': o['longitude'],
                'osm_url': 'https://www.openstreetmap.org/' + o['poi_id'],
            })
        cands.sort(key=lambda r: (-r['tier'], -r['name_similarity'], r['distance_m']))
        by_site[s['site_id']] = cands
        for i, c in enumerate(cands[:5], 1):
            rank_rows.append({'rank': i, **c})
        candidates += [c for c in cands if c['tier'] > 0 and status != 'OUTSIDE']

    # Egy OSM-objektumot legfeljebb egy intézmény foglalhat le.
    candidates.sort(key=lambda c: (-c['tier'], -c['name_similarity'], c['distance_m']))
    chosen, occupied = {}, set()
    for c in candidates:
        if c['site_id'] not in chosen and c['osm_id'] not in occupied:
            chosen[c['site_id']] = c
            occupied.add(c['osm_id'])

    proposals, lookup = [], {}
    for s in sites:
        c = chosen.get(s['site_id'])
        tier = c['tier'] if c else 0
        label = 'STRONG' if tier >= 4 else 'POSSIBLE' if tier == 3 else 'WEAK_PROXY' if tier else 'ZIP_COORDINATE'
        # Gyenge jelöltnél NEM írjuk át a koordinátát.
        adopt = bool(c and tier >= 3)
        row = {
            'site_id': s['site_id'], 'address': s['address'],
            'name': s['name'], 'type': s['pansim_type'],
            'zip_geo_quality': s.get('geo_quality', ''),
            'polygon_check': polygon_check(s, geometries),
            'proposal': label, 'reason': c['reason'] if c else '',
            'osm_id': c['osm_id'] if c else '',
            'distance_m': c['distance_m'] if c else '',
            'original_latitude': s['latitude'], 'original_longitude': s['longitude'],
            'test_latitude': c['osm_latitude'] if adopt else s['latitude'],
            'test_longitude': c['osm_longitude'] if adopt else s['longitude'],
            'review_required': 'YES'
        }
        proposals.append(row)
        lookup[s['site_id']] = row

    preview = []
    for r in combined:
        row = dict(r)
        p = lookup.get(r['site_id'])
        row['25c_proposal'] = p['proposal'] if p else 'ORIGINAL_OSM_UNCHANGED'
        row['25c_osm_id'] = p['osm_id'] if p else ''
        row['25c_test_latitude'] = p['test_latitude'] if p else r['latitude']
        row['25c_test_longitude'] = p['test_longitude'] if p else r['longitude']
        preview.append(row)

    write('01_top5_candidates.csv', rank_rows, list(rank_rows[0]))
    write('02_unique_proposals.csv', proposals, list(proposals[0]))
    write('03_295_site_test_preview.csv', preview, list(preview[0]))
    summary = Counter(p['proposal'] for p in proposals)
    report = [
        f'Helyszíncsoportok: {len(sites)}, OSM POI: {len(osm)}, előnézeti helyszín: {len(preview)}',
        f'Poligon ellenőrzés: {"VAN" if geometries else "NINCS; OSM-ek KSH 23959 besorolása ismert"}',
        'Javaslatok: ' + str(dict(summary)),
        f'Foglalt egyedi OSM-horgony: {len(occupied)}',
        'NINCS fix keresési távolság; a nagyon távoli jelöltet is külön kell mérlegelni.',
        'A típustól eltérő, cím nélküli POI NEM lesz automatikusan iskola/rendelő.',
        'A ZIP forrásadat és a 295 meglévő helyszín száma változatlan.',
        'Egy POI közelsége nem bizonyít épületazonosságot; minden horgony felülvizsgálandó.',
    ]
    (OUT / '04_report_hu.txt').write_text('\n'.join(report) + '\n', encoding='utf-8')
    print('\n'.join(report))
    print('Kimenet:', OUT)

if __name__ == '__main__':
    main()
