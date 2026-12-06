"""24 - Orszagos oktatasi helyszin audit: KIR/SZIR/SZAP ZIP vs korabbi OSM POI.

CSAK ELLENORZES. Nem merge-el, nem torol POI-t, nem allit elo PanSim JSON-t.
Python 3.10+, csak standard library. A fajl helye: projekt/scripts/.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
ZIP_PATHS = [
    ROOT / 'data' / 'reference' / 'hungary_sites_v2.zip',
    ROOT / 'data' / 'pansim_reference' / 'hungary_sites_v2.zip',
]
OSM_PATHS = [
    ROOT / 'outputs' / 'poi_database_final' / '01_national_poi_database.csv',
]
OUT = ROOT / 'outputs' / 'education_registry_osm_audit_24'
PILOT_SETTLEMENT = 'Mohács'
MAX_SEARCH_M = 1500  # keresesi maximum, NEM egyenlo az egyezes elfogadasaval
TOP_K = 3
GRID_DEG = 0.01

REGISTRY_FILES = {
    'KIR': 'data/geocoded/kir_felhelyek_master_2025_geokodolt.csv',
    'SZIR': 'data/geocoded/szir_szakkepzo_felhelyek_2025_geokodolt.csv',
    'SZAP': 'data/geocoded/szap_bolcsodek_2026_geokodolt.csv',
}

# Az OSM kulon oktatasi celpont lehet; ez NEM jelenti az eredeti POI modositasát.
EDU_AMENITIES = {'school', 'kindergarten', 'college', 'university', 'childcare',
                 'language_school', 'music_school'}
EDU_BUILDINGS = {'school', 'kindergarten', 'university', 'college'}


def norm(v: object) -> str:
    s = unicodedata.normalize('NFKD', str(v or '').casefold())
    s = ''.join(ch for ch in s if not unicodedata.combining(ch))
    s = s.replace('ß', 'ss')
    s = re.sub(r'[^a-z0-9]+', ' ', s)
    return ' '.join(s.split())


def num(v: object) -> float | None:
    try:
        f = float(str(v).replace(',', '.').strip())
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def valid_coords(lat: float | None, lon: float | None) -> bool:
    return lat is not None and lon is not None and 45 <= lat <= 49 and 16 <= lon <= 23


def haversine(a: float, b: float, c: float, d: float) -> float:
    p1, p2 = math.radians(a), math.radians(c)
    dp, dl = p2 - p1, math.radians(d - b)
    h = math.sin(dp / 2)**2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2)**2
    return 2 * 6371008.8 * math.asin(min(1, math.sqrt(h)))


def grid_key(lat: float, lon: float) -> tuple[int, int]:
    return math.floor(lat / GRID_DEG), math.floor(lon / GRID_DEG)


def geo_quality(geo: str) -> str:
    g = norm(geo).replace(' ', '_')
    if g.startswith('cim_pontos'):
        return 'ADDRESS_POINT'
    if g.startswith('utca_kozeppont'):
        return 'STREET_CENTRE'
    if g.startswith('utca_osm_szakasz'):
        return 'STREET_SEGMENT'
    if g.startswith('irsz_kozeppont'):
        return 'POSTCODE_CENTRE'
    if g.startswith('telepules_kozeppont'):
        return 'SETTLEMENT_CENTRE'
    return 'NO_RELIABLE_GEO'


def flag_true(s: object) -> bool:
    return str(s).strip().lower() in ('true', '1', 'igen', 'i')


def registry_row(source: str, r: dict, serial: int) -> dict:
    if source == 'KIR':
        name = r.get('felhely_nev') or r.get('intezmeny_nev') or ''
        city = r.get('telepules', '')
        postcode = r.get('irsz', '')
        address = r.get('cim', '')
        sid = r.get('felhely_id') or f'ROW{serial}'
        kinds = [lab for key, lab in (
            ('van_bolcsode', 'nursery'), ('van_ovoda', 'kindergarten'),
            ('van_alt_isk', 'school'), ('van_gimn', 'school'),
            ('van_szakkepzes', 'vocational')) if flag_true(r.get(key))]
        # Az egyesitett, egyeb jellegu nevelesi feladatok is nyilvantartasi rekordok.
        kinds = kinds or ['other_education']
        count = r.get('letszam_osszes', '')
        active = (r.get('statusz', '').strip().lower() == 'működő')
        status = r.get('statusz', '') or 'UNKNOWN'
    elif source == 'SZIR':
        name = r.get('Működési hely megnevezése') or r.get('Intézmény megnevezése') or ''
        city = r.get('Működési hely település', '')
        postcode = r.get('Működési hely irányítószám', '')
        address = r.get('cim') or r.get('Működési hely pontos címe', '')
        sid = r.get('felhely_id') or f'ROW{serial}'
        kinds = ['vocational']
        count = r.get('letszam_szakkepzes', '')
        active = True
        status = 'ACTIVE_ASSUMED_FROM_SOURCE'
    else:
        name = r.get('telephely_nev') or r.get('szolgaltato_nev') or ''
        city = r.get('telepules', '')
        postcode = r.get('irsz', '')
        address = r.get('utca_hsz') or r.get('telephely_cim', '')
        sid = f"{r.get('szolgaltato_azon') or 'NO_ID'}:{serial}"
        kinds = ['nursery']
        count = r.get('ferohely', '')
        active = True  # nem bizonyitott jelenlegi tenyleges mukodes
        status = 'REGISTERED_SOURCE'
    lat, lon = num(r.get('lat')), num(r.get('lon'))
    geo = str(r.get('geo_szint') or 'nincs')
    return {
        'registry_key': f'{source}:{sid}', 'source': source,
        'name': name.strip(), 'settlement': city.strip(), 'postcode': str(postcode).strip(),
        'address': str(address).strip(), 'kinds': '|'.join(sorted(set(kinds))),
        'registered_count_or_capacity': count,
        'count_semantics': ('KIR_letszam_osszes' if source == 'KIR' else
                            'SZIR_letszam_szakkepzes' if source == 'SZIR' else 'SZAP_ferohely'),
        'status': status, 'active_for_pilot': active,
        'lat': lat if valid_coords(lat, lon) else None,
        'lon': lon if valid_coords(lat, lon) else None,
        'geo_szint': geo, 'geo_quality': geo_quality(geo),
        '_norm_city': norm(city), '_norm_name': norm(name), '_norm_addr': norm(address),
    }


def load_registry(z: ZipFile) -> list[dict]:
    out = []
    for source, member in REGISTRY_FILES.items():
        if member not in z.namelist():
            raise FileNotFoundError(f'Hiányzó ZIP-tag: {member}')
        with z.open(member) as stream:
            reader = csv.DictReader(io.TextIOWrapper(stream, encoding='utf-8-sig', newline=''))
            for i, r in enumerate(reader, 1):
                out.append(registry_row(source, r, i))
    return out


def osm_kinds(row: dict, tags: dict) -> set[str]:
    am = str(row.get('osm_amenity', '') or tags.get('amenity', '')).strip().lower()
    bld = str(row.get('osm_building', '') or tags.get('building', '')).strip().lower()
    res = set()
    if am == 'kindergarten': res.add('kindergarten')
    if am == 'childcare': res.add('nursery')
    if am == 'school': res.add('school')
    if am in ('university', 'college'): res.add('university')
    if am in ('music_school', 'language_school'): res.add('other_education')
    if bld in EDU_BUILDINGS:
        res.add('kindergarten' if bld == 'kindergarten' else 'school' if bld == 'school'
                else 'university')
    if str(row.get('primary_pansim_category')) == '44': res.add('university')
    if str(row.get('primary_pansim_category')) == '3' and not res: res.add('school')
    if am in EDU_AMENITIES and not res: res.add('other_education')
    return res


def load_osm(path: Path) -> tuple[list[dict], dict[tuple[int, int], list[int]], list[int]]:
    poi, cells, edu_ids = [], defaultdict(list), []
    with path.open('r', encoding='utf-8-sig', newline='') as fd:
        reader = csv.DictReader(fd)
        for r in reader:
            lat, lon = num(r.get('latitude')), num(r.get('longitude'))
            if not valid_coords(lat, lon):
                continue
            try:
                tags = json.loads(r.get('osm_tags_json') or '{}')
                if not isinstance(tags, dict): tags = {}
            except json.JSONDecodeError:
                tags = {}
            kinds = osm_kinds(r, tags)
            obj = {
                'poi_id': r.get('poi_id', ''), 'name': r.get('name') or tags.get('name') or '',
                'settlement': r.get('settlement_name', ''),
                'postcode': str(tags.get('addr:postcode', '') or ''),
                'address': ' '.join(str(tags.get(k, '') or '') for k in ('addr:street', 'addr:housenumber')).strip(),
                'amenity': r.get('osm_amenity', '') or tags.get('amenity', ''),
                'building': r.get('osm_building', '') or tags.get('building', ''),
                'primary_type': r.get('primary_pansim_category', ''),
                'coordinate_method': r.get('coordinate_method', ''),
                'lat': lat, 'lon': lon, 'kinds': '|'.join(sorted(kinds)),
                '_norm_city': norm(r.get('settlement_name', '')),
                '_norm_name': norm(r.get('name') or tags.get('name') or ''),
                '_norm_addr': norm(' '.join(str(tags.get(k, '') or '') for k in ('addr:street', 'addr:housenumber'))),
            }
            idx = len(poi)
            poi.append(obj)
            cells[grid_key(lat, lon)].append(idx)
            if kinds: edu_ids.append(idx)
    return poi, cells, edu_ids


def compat(reg: dict, osm: dict) -> bool:
    r, o = set(reg['kinds'].split('|')), set(osm['kinds'].split('|'))
    if not o: return False
    if r & o: return True
    if 'other_education' in r: return True
    # A generikus iskola OSM-cimke nem kuloniti el a gimnaziumot/szakkepzest.
    if 'school' in o and ('vocational' in r or 'school' in r): return True
    if 'school' in r and 'vocational' in o: return True
    return False


def match_evidence(reg: dict, osm: dict, distance: float) -> dict:
    same_city = bool(reg['_norm_city'] and reg['_norm_city'] == osm['_norm_city'])
    name_sim = (SequenceMatcher(None, reg['_norm_name'], osm['_norm_name']).ratio()
                if reg['_norm_name'] and osm['_norm_name'] else 0.0)
    # Eltéro intézménynevek ugyanazon feladatellatasi helyen elofordulhatnak.
    raddr, oaddr = reg['_norm_addr'], osm['_norm_addr']
    exact_addr = bool(raddr and oaddr and raddr == oaddr and same_city)
    typ = compat(reg, osm)
    quality = reg['geo_quality']
    precise = quality == 'ADDRESS_POINT'
    medium = quality in ('STREET_CENTRE', 'STREET_SEGMENT')
    if distance <= 25: d_score = 30
    elif distance <= 75: d_score = 25
    elif distance <= 150: d_score = 18
    elif distance <= 300: d_score = 11
    elif distance <= 600: d_score = 5
    else: d_score = 0
    score = d_score + 18 * typ + 12 * same_city + (30 if exact_addr else 0) + round(name_sim * 28, 1)
    if not same_city: score -= 12
    if not typ: score -= 16
    if exact_addr and precise and typ and distance <= 180:
        level = 'STRONG_CANDIDATE_REVIEW'
    elif precise and typ and same_city and distance <= 120 and name_sim >= .66:
        level = 'STRONG_CANDIDATE_REVIEW'
    elif precise and typ and same_city and distance <= 250:
        level = 'POSSIBLE_CANDIDATE'
    elif medium and typ and same_city and distance <= 350 and (name_sim >= .70 or exact_addr):
        level = 'POSSIBLE_CANDIDATE'
    elif quality in ('POSTCODE_CENTRE', 'SETTLEMENT_CENTRE', 'NO_RELIABLE_GEO'):
        level = 'LOW_PRECISION_GEO_REVIEW'
    else:
        level = 'PROXIMITY_ONLY_REVIEW'
    return dict(score=score, classification=level, same_settlement=same_city,
                category_compatible=typ, name_similarity=round(name_sim, 3),
                same_written_address=exact_addr)


def nearby(reg: dict, points: list[dict], grid: dict, max_dist: int = MAX_SEARCH_M) -> list[tuple[dict, float]]:
    lat, lon = reg['lat'], reg['lon']
    if lat is None or lon is None: return []
    x, y = grid_key(lat, lon)
    # 1500m ~ 0.014 fok szelesseg / ~0.020 fok hosszusag Magyarorszagon.
    step_lat = max(1, math.ceil(max_dist / 110500 / GRID_DEG) + 1)
    step_lon = max(1, math.ceil(max_dist / 74000 / GRID_DEG) + 1)
    candidates = []
    for i in range(x - step_lat, x + step_lat + 1):
        for j in range(y - step_lon, y + step_lon + 1):
            for idx in grid.get((i, j), []):
                p = points[idx]
                # Gyors téglalapos eloszures, utana valos haversine.
                if abs(p['lat'] - lat) > .0142 or abs(p['lon'] - lon) > .021:
                    continue
                dist = haversine(lat, lon, p['lat'], p['lon'])
                if dist <= max_dist: candidates.append((p, dist))
    return candidates


def export_rows(path: Path, rows: list[dict], columns: list[str]) -> None:
    with path.open('w', encoding='utf-8-sig', newline='') as fd:
        writer = csv.DictWriter(fd, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def public_reg(r: dict) -> dict:
    return {k:v for k,v in r.items() if not k.startswith('_')}


def candidate_row(reg: dict, osm: dict, distance: float, match: dict, rank: int) -> dict:
    return {
        'registry_key': reg['registry_key'], 'source': reg['source'],
        'registry_name': reg['name'], 'registry_settlement': reg['settlement'],
        'registry_postcode': reg['postcode'], 'registry_address': reg['address'],
        'registry_kinds': reg['kinds'], 'registry_geo_quality': reg['geo_quality'],
        'registry_lat': reg['lat'], 'registry_lon': reg['lon'],
        'rank': rank, 'osm_poi_id': osm['poi_id'], 'osm_name': osm['name'],
        'osm_settlement': osm['settlement'], 'osm_address': osm['address'],
        'osm_kinds': osm['kinds'], 'osm_primary_pansim_category': osm['primary_type'],
        'osm_amenity': osm['amenity'], 'osm_building': osm['building'],
        'osm_coordinate_method': osm['coordinate_method'],
        'osm_lat': osm['lat'], 'osm_lon': osm['lon'],
        'distance_m': round(distance, 1), **match,
        'osm_url': ('https://www.openstreetmap.org/' + osm['poi_id']
                    if re.fullmatch(r'(node|way|relation)/\d+', osm['poi_id']) else ''),
    }


def main() -> None:
    print('24 - Országos oktatási ZIP/OSM összehasonlítás (csak audit)')
    zip_path = next((p for p in ZIP_PATHS if p.is_file()), None)
    osm_path = next((p for p in OSM_PATHS if p.is_file()), None)
    if not zip_path or not osm_path:
        print('Hiányzó bemenet. Keresett ZIP:', *ZIP_PATHS, sep='\n - ')
        print('Keresett POI:', *OSM_PATHS, sep='\n - ')
        return
    OUT.mkdir(parents=True, exist_ok=True)
    with ZipFile(zip_path) as z:
        registry = load_registry(z)
    print(f'Intézményi rekordok: {len(registry)}')
    osm, grid, edu_ids = load_osm(osm_path)
    print(f'OSM POI-k: {len(osm)}, oktatási jelöltek: {len(edu_ids)}')

    reg_cols = list(public_reg(registry[0]))
    export_rows(OUT / '01_registry_education_sites.csv', [public_reg(r) for r in registry], reg_cols)
    pairs, best, untyped_neighbors = [], [], []
    best_linked_osm = set()
    summary = defaultdict(Counter)
    moh_norm = norm(PILOT_SETTLEMENT)
    for index, r in enumerate(registry, 1):
        edu_candidates = []
        closest_other = None
        for p, dist in nearby(r, osm, grid):
            if not p['kinds']:
                if closest_other is None or dist < closest_other[1]: closest_other = (p, dist)
                continue
            evidence = match_evidence(r, p, dist)
            edu_candidates.append((p, dist, evidence))
        priority = {'STRONG_CANDIDATE_REVIEW': 0, 'POSSIBLE_CANDIDATE': 1,
                    'LOW_PRECISION_GEO_REVIEW': 2, 'PROXIMITY_ONLY_REVIEW': 3}
        edu_candidates.sort(key=lambda obj: (priority.get(obj[2]['classification'], 4),
                                             -obj[2]['score'], obj[1], obj[0]['poi_id']))
        choice = edu_candidates[:TOP_K]
        if choice:
            for rank, (p, dist, evidence) in enumerate(choice, 1):
                pairs.append(candidate_row(r, p, dist, evidence, rank))
            top = pairs[-len(choice)]
            best_linked_osm.add(top['osm_poi_id'])
            summary[(r['source'],r['geo_quality'])][top['classification']] += 1
            best.append({**public_reg(r), **{f'best_{k}':top[k] for k in (
                'osm_poi_id','osm_name','osm_address','osm_kinds','distance_m',
                'classification','same_settlement','category_compatible',
                'name_similarity','same_written_address','osm_coordinate_method','osm_url')}})
        else:
            status = 'NO_COORDINATES' if r['lat'] is None else 'NO_EDU_OSM_WITHIN_1500M'
            summary[(r['source'],r['geo_quality'])][status] += 1
            best.append({**public_reg(r), 'best_classification': status})
            if closest_other is not None:
                p, dist = closest_other
                untyped_neighbors.append({**public_reg(r), 'nearby_non_edu_poi_id':p['poi_id'],
                    'nearby_non_edu_name':p['name'], 'nearby_non_edu_amenity':p['amenity'],
                    'distance_m':round(dist,1), 'nearby_non_edu_url':f'https://www.openstreetmap.org/{p["poi_id"]}'})
        if index % 3000 == 0:
            print(f'Vizsgált intézményi rekordok: {index}/{len(registry)}')

    pair_cols = list(pairs[0]) if pairs else list(candidate_row(registry[0],osm[edu_ids[0]],0,match_evidence(registry[0],osm[edu_ids[0]],0),1))
    best_cols = reg_cols + ['best_'+k for k in ('osm_poi_id','osm_name','osm_address',
        'osm_kinds','distance_m','classification','same_settlement','category_compatible',
        'name_similarity','same_written_address','osm_coordinate_method','osm_url')]
    export_rows(OUT / '02_candidate_pairs_top3.csv', pairs, pair_cols)
    export_rows(OUT / '03_best_candidate_per_registry_site.csv', best, best_cols)
    export_rows(OUT / '04_mohacs_best_candidate_review.csv',
                [r for r in best if norm(r['settlement']) == moh_norm], best_cols)
    if untyped_neighbors:
        export_rows(OUT / '05_other_osm_near_registry_sites.csv', untyped_neighbors,
                    list(untyped_neighbors[0]))
    county_counts = Counter((r['source'],r['settlement']) for r in registry)
    class_counts = defaultdict(Counter)
    for row in best:
        class_counts[(row['source'],row['settlement'])][row['best_classification']] += 1
    rollup=[]
    for (source, city), n in sorted(county_counts.items()):
        c=class_counts[(source,city)]
        rollup.append({'source':source,'settlement':city,'total':n,
            'strong_candidate':c['STRONG_CANDIDATE_REVIEW'],
            'possible_candidate':c['POSSIBLE_CANDIDATE'],
            'low_geo_precision':c['LOW_PRECISION_GEO_REVIEW'],
            'proximity_only':c['PROXIMITY_ONLY_REVIEW'],
            'no_nearby_education_osm':c['NO_EDU_OSM_WITHIN_1500M'],
            'no_coordinates':c['NO_COORDINATES']})
    export_rows(OUT / '06_settlement_coverage.csv', rollup, list(rollup[0]))
    unchosen = [osm[idx] for idx in edu_ids if osm[idx]['poi_id'] not in best_linked_osm]
    pub_osm_cols = [k for k in osm[edu_ids[0]] if not k.startswith('_')] if edu_ids else []
    if pub_osm_cols:
        export_rows(OUT / '07_osm_education_not_top1.csv',
                    [{k:p[k] for k in pub_osm_cols} for p in unchosen],pub_osm_cols)
    groups=defaultdict(list)
    for r in registry:
        if r['_norm_city'] and r['_norm_addr']:
            groups[(r['_norm_city'],r['_norm_addr'])].append(r)
    duplicates=[]
    for (city, addr), g in groups.items():
        if len(g)<2: continue
        for r in g:
            duplicates.append({'city_key':city,'address_key':addr,'records_at_same_address':len(g),
                'registry_key':r['registry_key'],'source':r['source'],'name':r['name'],
                'settlement':r['settlement'],'address':r['address'],'status':r['status']})
    export_rows(OUT / '08_registry_same_address_groups.csv', duplicates,
            ['city_key','address_key','records_at_same_address','registry_key','source','name',
             'settlement','address','status'])
    totals=Counter(r['best_classification'] for r in best)
    source_ct=Counter(r['source'] for r in registry)
    moh_ct=Counter(r['best_classification'] for r in best if norm(r['settlement'])==moh_norm)
    lines=[
        '24 - OKTATASI INTEZMENYEK ORSZAGOS ZIP / OSM AUDIT (NEM MERGE)',
        f'ZIP: {zip_path}',f'OSM POI: {osm_path}',
        f'Regiszter rekordok: {len(registry)}; forrasonkent: {dict(source_ct)}',
        f'OSM teljes POI: {len(osm)}; oktatasi POI-jeloltek: {len(edu_ids)}',
        f'Keresesi sugar: {MAX_SEARCH_M} m, maximum {TOP_K} rangsorolt jelolt/rekord',
        '', 'ORSZAGOS LEGJOBB JELÖLT BESOROLASOK (NEM BIZONYITOTT AZONOSSAG):',
    ]
    lines.extend(f'  {k}: {v}' for k,v in totals.most_common())
    lines += ['',f'{PILOT_SETTLEMENT} KIR/SZIR/SZAP rekordszam: {sum(moh_ct.values())}']
    lines.extend(f'  {k}: {v}' for k,v in moh_ct.most_common())
    lines += ['',
        'FONTOS: a ZIP koordinatai reszben OSM-cimindexbol geokodoltak; a tavolsag nem fuggetlen igazolas.',
        'Az OSM pont lehet node vagy polygon szamitott kozeppontja; geometriai atfedes NEM vizsgalt.',
        'Irányítószám-/utcaközép geokódnál még a közeli találat is alacsony bizonyító erejű.',
        'Az intézményi feladatellátási hely és az épület nem feltétlenül 1:1.',
        'A KIR szunetelo rekordokat is listazzuk, statusz mezovel. Ne tekintsd oket automatikusan aktivnak.',
        'A FIR adatok nem geokodolt egyetemi épületlisták, ezért ez a script nem vonja be őket.',
        'A belso intezmenyi azonos cimek NEM biztos duplikatumok.',
        'A 07-es lista OSM pontjai csak a TOP1-ben nem szerepelnek: nem bizonyitottan hianyzo intezmenyek.',
        'NEM hozunk létre összefésült helyszínadatbázist, NEM módosítunk CSV-ket vagy PanSim inputot.',
        'Az OSM jelöltek ellenőrzés után szolgálhatnak összevetésre; az oktatás elsődleges forrása a ZIP marad.',
    ]
    (OUT/'09_report_hu.txt').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print('\n'.join(lines[:20]));print(f'\nKimenetek: {OUT}')


if __name__ == '__main__':
    main()
