# -*- coding: utf-8 -*-
"""29 - PanSim Mohács: ágens -> napi rutinhoz szükséges helyszínek, V1 POI alapján.

NEM puszta audit: konkrét agent_id -> site_id kapcsolatokat állít elő.
A kijelölt iskolák PROVIZÓRIUS beiratkozási helyek, a látogatói helyszínek
lehetséges opciók (nem dátum/idő szerinti napi mozgásesemények).

Bemenet, a projekt gyökeréhez képest:
 - outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv
 - outputs/mohacs_pansim_pilot_22/01_mohacs_agents_with_home_cells.csv
 - outputs/mohacs_pansim_agent_types_23b/01_refined_agent_type_candidates.csv

Kimenet: outputs/mohacs_poi_assignment_29/
Az eredeti adatokat NEM módosítja, NEM generál PanSim JSON-t.
Python 3.10+, csak standard library. Mentés: <projekt>/scripts/29_assign_mohacs_daily_poi_candidates.py
"""
from __future__ import annotations

import csv
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KSH = '23959'  # Mohács
POI_FILE = ROOT / 'outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv'
AGENT_FILE = ROOT / 'outputs/mohacs_pansim_pilot_22/01_mohacs_agents_with_home_cells.csv'
TYPE_FILE = ROOT / 'outputs/mohacs_pansim_agent_types_23b/01_refined_agent_type_candidates.csv'
OUT = ROOT / 'outputs/mohacs_poi_assignment_29'

# Első modellfeltevések. A távolság légvonalbeli, GHSL-lakócellától mérve.
RADII_KM = {3: 25.0, 44: 80.0, 5: 15.0, 6: 15.0, 7: 15.0,
            8: 15.0, 9: 20.0, 10: 25.0, 12: 50.0, 14: 30.0}
VISITOR_OPTION_COUNT = 3
GRID_DEGREES = 0.08
# Az OSM type=3 csak 'iskola' gyűjtőkategória, nem igazolt óvoda/általános iskola.
ALLOW_UNTYPED_OSM_SCHOOL_FALLBACK = False

LINK_COLS = [
    'agent_id', 'agent_typeID', 'requested_location_type', 'candidate_rank',
    'location_id', 'location_source', 'link_kind', 'distance_km', 'place_name',
    'place_roles', 'place_geo_quality', 'settlement_ksh_code', 'note',
]
ISSUE_COLS = ['agent_id', 'agent_typeID', 'requested_location_type', 'reason', 'reference_id', 'note']


def rows(path: Path):
    if not path.is_file():
        raise FileNotFoundError(f'Hiányzó bemenet: {path}\nA 22-es és a 23b szkript kimenetei is kellenek.')
    with path.open('r', encoding='utf-8-sig', newline='') as stream:
        yield from csv.DictReader(stream)


def write_rows(path, fields, data):
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(data)


def to_float(value):
    try:
        v = float(str(value).replace(',', '.'))
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def valid_hu(lat, lon):
    return lat is not None and lon is not None and 45 <= lat <= 49 and 16 <= lon <= 23


def distance_km(lat1, lon1, lat2, lon2):
    a, c = math.radians(lat1), math.radians(lat2)
    h = math.sin((c-a)/2)**2 + math.cos(a)*math.cos(c)*math.sin(math.radians(lon2-lon1)/2)**2
    return 12742.0176 * math.asin(min(1.0, math.sqrt(h)))


def tile(lat, lon):
    return math.floor(lat / GRID_DEGREES), math.floor(lon / GRID_DEGREES)


def parse_type_codes(value):
    return sorted(set(int(n) for n in re.findall(r'\d+', str(value or ''))))


def school_role(agent):
    """23b agent type informs education level; never infer enrolment from proximity."""
    tid = int(agent['pansim_typeID_23b'])
    if tid == 2:
        return ('KINDERGARTEN',)
    if tid == 3:
        return ('PRIMARY',)
    if tid == 4:
        detail = str(agent.get('schooling_type', '')).casefold()
        if any(word in detail for word in ('szakképz', 'szakmai képz', 'technikum', 'szakiskol')):
            return ('VOCATIONAL',)
        # A középfokú tanuló egyébként lehet szakképzésben is; nem zárjuk ki.
        return ('SECONDARY', 'VOCATIONAL')
    return ()


def build_spatial_index():
    index = defaultdict(list)  # (PanSim type, grid_lat, grid_lon) -> POIs
    ids = set()
    counts = Counter()
    for p in rows(POI_FILE):
        sid = p.get('site_id', '')
        if not sid or sid in ids:
            raise ValueError(f'Üres vagy ismétlődő POI site_id: {sid!r}')
        ids.add(sid)
        typ = p.get('pansim_type', '').strip()
        try:
            code = int(typ)
        except ValueError:
            raise ValueError(f'Hibás PanSim POI kategória: {sid}: {typ!r}') from None
        counts[(p.get('source',''), code)] += 1
        if code not in RADII_KM:
            continue
        lat, lon = to_float(p.get('latitude')), to_float(p.get('longitude'))
        if not valid_hu(lat, lon):
            continue
        record = {
            'site_id': sid, 'lat': lat, 'lon': lon, 'type': code,
            'source': p.get('source',''), 'name': p.get('name',''),
            'roles': set(p.get('roles','').split('|')),
            'roles_text': p.get('roles',''), 'geo_quality': p.get('geo_quality',''),
            'ksh': p.get('settlement_ksh_code',''),
        }
        a,b=tile(lat,lon)
        index[(code,a,b)].append(record)
    return index, counts, len(ids)


def nearby(index, lat, lon, code, radius_km, limit, desired_roles=()):
    # Conservative geographic bounding rectangle, then exact Haversine distance.
    lat_diff = radius_km / 110.6
    lon_diff = radius_km / (111.0 * max(0.10, math.cos(math.radians(lat))))
    y0, x0 = tile(lat - lat_diff, lon - lon_diff)
    y1, x1 = tile(lat + lat_diff, lon + lon_diff)
    found = []
    for y in range(y0, y1+1):
        for x in range(x0, x1+1):
            for p in index.get((code,y,x), ()):
                if desired_roles:
                    if p['source'] != 'REGISTRY_EDU':
                        if not (ALLOW_UNTYPED_OSM_SCHOOL_FALLBACK and p['source'] == 'OSM'):
                            continue
                    elif not (p['roles'] & set(desired_roles)):
                        continue
                d = distance_km(lat, lon, p['lat'], p['lon'])
                if d <= radius_km:
                    found.append((d, p))
    # Tie-break deterministic; prioritise registry sites for same distance.
    found.sort(key=lambda x: (round(x[0],6), 0 if x[1]['source'].startswith('REGISTRY_') else 1, x[1]['site_id']))
    return found[:limit]


def link(a, code, site_id, source, kind, rank='', dist='', name='', roles='', geo='', ksh='', note=''):
    return {
        'agent_id': a['agent_id'], 'agent_typeID': a['pansim_typeID_23b'],
        'requested_location_type': code, 'candidate_rank': rank,
        'location_id': site_id, 'location_source': source, 'link_kind': kind,
        'distance_km': dist, 'place_name': name, 'place_roles': roles,
        'place_geo_quality': geo, 'settlement_ksh_code': ksh, 'note': note,
    }


def issue(a, code, reason, reference_id='', note=''):
    return {'agent_id': a['agent_id'], 'agent_typeID': a['pansim_typeID_23b'],
            'requested_location_type': code, 'reason': reason,
            'reference_id': reference_id, 'note': note}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    print('29 - Mohács: ágens -> POI helyszínjelöltek (ZIP-OSM V1).')
    print('POI térindex betöltése...')
    index, poi_counts, poi_count = build_spatial_index()
    print(f'  Országos POI-k: {poi_count:,}')

    classified = {}
    for r in rows(TYPE_FILE):
        aid = r.get('agent_id','')
        if not aid or aid in classified:
            raise ValueError('Hiányzó/duplikált agent_id a 23b kimenetében')
        classified[aid] = r

    print('Korábbi mohácsi ágensek összeillesztése...')
    home_agents = []
    seen = set()
    for r in rows(AGENT_FILE):
        aid = r.get('agent_id','')
        if not aid or aid in seen:
            raise ValueError('Hiányzó/duplikált agent_id a 22-es kimenetében')
        if r.get('settlement_ksh_code','') != KSH:
            raise ValueError(f'Nem mohácsi ágens a 22-es adatban: {aid}')
        seen.add(aid)
        c = classified.get(aid)
        if c is None:
            raise ValueError(f'A 22-es ágens nem szerepel a 23b-ben: {aid}')
        home_agents.append({**r, **c})
    if not home_agents or seen != set(classified):
        raise ValueError('A 22-es és 23b ágenshalmaz nem egyezik (vagy üres).')

    links = []
    unresolved = []
    work_refs = []
    usage = Counter()
    coverage_need = Counter()
    coverage_found = Counter()
    relation_kinds = Counter()
    school_site_assignments = Counter()
    home_missing = 0
    for a in home_agents:
        aid = a['agent_id']
        tid = int(a['pansim_typeID_23b'])
        lat = to_float(a.get('home_latitude'))
        lon = to_float(a.get('home_longitude'))
        has_coord = valid_hu(lat,lon)
        if not has_coord:
            home_missing += 1
        needed = parse_type_codes(a.get('required_location_types',''))
        if not needed:
            raise ValueError(f'Nincsenek napi rutin helyszíntípusok a 23b rekordjában: {aid}')
        workplace_id = a.get('workplace_id','').strip()
        home_id = 'HOME:' + a.get('dwelling_id','').strip() if a.get('dwelling_id','').strip() else ''
        work_refs.append({
            'agent_id': aid, 'agent_typeID':tid,
            'dwelling_id':a.get('dwelling_id',''), 'home_location_reference':home_id,
            'home_cell_id':a.get('home_cell_id',''),
            'workplace_id_existing':workplace_id,
            'workplace_settlement_existing':a.get('workplace_settlement',''),
            'workplace_teaor_code_existing':a.get('workplace_teaor_code',''),
            'workplace_POI_relation': 'NOT_ESTABLISHED' if workplace_id else 'NO_WORKPLACE_ID',
        })
        for code in needed:
            coverage_need[(tid,code)] += 1
            if code == 2:  # home is an agent/dwelling relation, not a POI
                if home_id:
                    z = link(a,2,home_id,'DWELLING','HOME_REFERENCE',rank=1,
                             note='Lakohely-hivatkozas: meg nem PanSim locations.json helyszin')
                    links.append(z);relation_kinds[z['link_kind']]+=1
                    coverage_found[(tid,code)]+=1
                else:
                    unresolved.append(issue(a,2,'MISSING_DWELLING_ID'))
                continue
            if code == 4:  # preserve original WP ID, do NOT invent an OSM workplace
                unresolved.append(issue(a,4,'WORKPLACE_PHYSICAL_POI_NOT_LINKED',workplace_id,
                                        'A WP_* munkahelyazonosito letezik, de nem azonos egy fizikai POI-val.'))
                continue
            if code in (1,33):
                unresolved.append(issue(a,code,'REQUIRES_SEPARATE_LOCATION_MODEL','',
                                        'Kozterulet / classroom megoldas kell, nem tetszoleges OSM POI.'))
                continue
            if not has_coord:
                unresolved.append(issue(a,code,'MISSING_HOME_COORDINATES'))
                continue
            if code not in RADII_KM:
                unresolved.append(issue(a,code,'UNHANDLED_LOCATION_TYPE'))
                continue
            desired = school_role(a) if code == 3 else ()
            if code == 3 and not desired:
                unresolved.append(issue(a,code,'NO_EDUCATION_ROLE_FOR_AGENT_TYPE'))
                continue
            limit = 1 if code in (3,44) else VISITOR_OPTION_COUNT
            hits = nearby(index, lat, lon, code, RADII_KM[code], limit, desired)
            if not hits:
                unresolved.append(issue(a,code,'NO_COMPATIBLE_POI_IN_RADIUS','',
                        f'Max {RADII_KM[code]} km, role={"|".join(desired) if desired else "type"}'))
                continue
            coverage_found[(tid,code)] += 1
            for rank,(dist,p) in enumerate(hits,1):
                if code == 3:
                    kind = 'SCHOOL_PROVISIONAL_NOT_ENROLMENT_PROOF'
                    note = '3-5 ev: koralapu ovoda-kovetkeztetes; egyebkent iskolai kapcsolat nem igazolt'
                elif code == 44:
                    kind = 'UNIVERSITY_PROVISIONAL_NOT_ENROLMENT_PROOF'
                    note = 'Nem bizonyitott egyetemi beiratkozas / ingazas'
                else:
                    kind = 'VISITOR_CANDIDATE_NOT_SCHEDULED_VISIT'
                    note = 'A napirendhez hasznalhato potencialis latogatasi opcio'
                z = link(a,code,p['site_id'],p['source'],kind,rank,
                         f'{dist:.3f}',p['name'],p['roles_text'],p['geo_quality'],p['ksh'],note)
                links.append(z)
                relation_kinds[kind] += 1
                if rank == 1:
                    usage[(p['site_id'],code)] += 1
                    if code in (3,44):
                        school_site_assignments[p['site_id']] += 1

    write_rows(OUT/'01_agent_location_links.csv',LINK_COLS,links)
    write_rows(OUT/'02_unresolved_location_requests.csv',ISSUE_COLS,unresolved)
    write_rows(OUT/'03_site_first_choice_usage.csv',
               ['site_id','requested_location_type','first_choice_agents'],
               [{'site_id':s,'requested_location_type':t,'first_choice_agents':n}
                for (s,t),n in sorted(usage.items())])
    write_rows(OUT/'04_agent_home_workplace_references.csv',
               ['agent_id','agent_typeID','dwelling_id','home_location_reference','home_cell_id',
                'workplace_id_existing','workplace_settlement_existing','workplace_teaor_code_existing',
                'workplace_POI_relation'], work_refs)
    coverage = []
    for (tid,code),n in sorted(coverage_need.items()):
        found=coverage_found[(tid,code)]
        coverage.append({'agent_typeID':tid,'required_location_type':code,
                         'agents_requiring_type':n,'agents_with_reference_or_candidate':found,
                         'agents_without_reference_or_candidate':n-found,
                         'coverage_percent':f'{100*found/n:.2f}'})
    write_rows(OUT/'05_required_type_coverage.csv',
               ['agent_typeID','required_location_type','agents_requiring_type',
                'agents_with_reference_or_candidate','agents_without_reference_or_candidate',
                'coverage_percent'],coverage)

    issues_by_reason = Counter(x['reason'] for x in unresolved)
    same_site_school = sorted(school_site_assignments.items(), key=lambda x:(-x[1],x[0]))[:10]
    report = [
        '29 - MOHÁCS: ÁGENS -> HELYSZÍN HOZZÁRENDELÉSI PRÓBA (POI V1)',
        f'Ágensek: {len(home_agents)}', f'Országos V1 POI-k: {poi_count}',
        f'Kapcsolati sorok (otthon, iskola, latogatasi jeloltek): {len(links)}',
        f'Feloldatlan kérés-sorok: {len(unresolved)}',
        f'Hiányos otthoni koordinátájú ágensek: {home_missing}',
        '', 'KAPCSOLATTÍPUSOK:',
        *[f'  {k}: {v}' for k,v in relation_kinds.most_common()],
        '', 'FEL NEM OLDOTT KÉRÉSEK:',
        *[f'  {k}: {v}' for k,v in issues_by_reason.most_common()],
        '', 'LEGTÖBB DIÁKKAL ELSŐ HELYEN SZEREPLŐ ISKOLAI HELYSZÍNEK (csak figyelmeztetés):',
        *[f'  {sid}: {n}' for sid,n in same_site_school],
        '', 'KORLÁTOK:',
        '- A 22-es GHSL otthoni pont cellaközép, nem pontos lakcím.',
        '- A rutinszükségletek a 23b klaszszifikációból jönnek; nem történik napi idopont szerinti szimulacio.',
        '- Az oktatási site egyetlen legközelebbi megfelelő címkéjű jelölt, nem ellenőrzött beiratkozás.',
        '- A látogatásokhoz 3 lehetséges helyszín szerepel: nincs automatikus tényleges látogatás.',
        '- A helyszín-kapacitás/diáklétszám nem kényszer: különböző források adatai nem összegezhetők vakon.',
        '- A munkahely ID-t megőrizzük, de nem találunk ki véletlen POI-t WP_* helyett.',
        '- Az 1-es közterület és 33-as classroom a PanSim helyszínmodellben külön megoldandó.',
        '- V1 OSM type=3 alapú iskola fallback nincs bekapcsolva: a ZIP szerepkör az elsődleges.',
        '- Csak Mohács lakói: egyes kiválasztott helyszínek lehetnek Mohácson kívül.',
        '- A PanSim agents.json/locations.json még nem készült el.',
        '- A forrásfájlokat ez a script NEM írja felül.',
    ]
    (OUT/'06_report_hu.txt').write_text('\n'.join(report)+'\n',encoding='utf-8')
    print('\n'.join(report[:8]))
    print('Kimenet:',OUT)


if __name__ == '__main__':
    main()
