# -*- coding: utf-8 -*-
"""27 - PanSim: ZIP alkategoriak + OSM cimkek ellenorzese (CSAK AUDIT).

Bemenetek:
  data/reference/hungary_sites_v2.zip (vagy data/pansim_reference/...)
  outputs/poi_database_final/01_national_poi_database.csv (opcionalis, de ajanlott)
  outputs/national_registry_first_sites_26/{01,02,03,04}_*.csv

Kimenetek:
  outputs/registry_labels_subtypes_audit_27/01_registry_sites_enriched_preview.csv
  outputs/registry_labels_subtypes_audit_27/02_osm_label_candidate_review.csv
  outputs/registry_labels_subtypes_audit_27/03_suppressed_schools_without_direct_match.csv
  outputs/registry_labels_subtypes_audit_27/04_report_hu.txt

Sem a ZIP-et, sem a 26-os kimeneteit, sem az eredeti OSM/agent adatokat nem irja felul.
Nem bizonyit automatikus intezmenyazonossagot, es nem szamol valodi polygon-tavolsagot.
Python 3.10+, standard library.
"""
from __future__ import annotations

import csv
import io
import json
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
PREV = ROOT / 'outputs' / 'national_registry_first_sites_26'
OUT = ROOT / 'outputs' / 'registry_labels_subtypes_audit_27'
ZIP_PATHS = [ROOT / 'data' / 'reference' / 'hungary_sites_v2.zip',
             ROOT / 'data' / 'pansim_reference' / 'hungary_sites_v2.zip']
OSM_PATH = ROOT / 'outputs' / 'poi_database_final' / '01_national_poi_database.csv'

ZIP_MEMBERS = {
    'KIR': 'data/geocoded/kir_felhelyek_master_2025_geokodolt.csv',
    'SZIR': 'data/geocoded/szir_szakkepzo_felhelyek_2025_geokodolt.csv',
    'SZAP': 'data/geocoded/szap_bolcsodek_2026_geokodolt.csv',
    'NEAK_GP': 'data/geocoded/neak_haziorvosi_szolgalatok_202610_geokodolt.csv',
    'NEAK_DENTIST': 'data/geocoded/neak_fogorvosi_rendelok_202610_geokodolt.csv',
    'NEAK_OUTPATIENT': 'data/geocoded/neak_jarobeteg_rendelok_202610_geokodolt.csv',
    'NEAK_INPATIENT': 'data/geocoded/neak_fekvobeteg_osztalyok_202610_geokodolt.csv',
}

LABEL_KEYS = (
    'amenity', 'building', 'healthcare', 'healthcare:speciality',
    'school', 'isced:level', 'social_facility', 'social_facility:for',
    'operator', 'operator:type', 'name', 'addr:street', 'addr:housenumber',
    'addr:postcode',
)

# A kompatibilitas azt vizsgalja, hogy a cimke osszeegyeztetheto-e a
# ZIP szereppel. Ez NEM bizonyit azonos intezmenyt vagy fizikai epuletet.
OSM_ROLE_MAP = {
    'childcare': {'NURSERY'},
    'kindergarten': {'KINDERGARTEN'},
    'school': {'PRIMARY', 'SECONDARY', 'VOCATIONAL', 'OTHER_EDU'},
    'language_school': {'OTHER_EDU'},
    'music_school': {'OTHER_EDU'},
    'college': {'VOCATIONAL', 'OTHER_EDU'},  # szukseges tovabbi ellenorzes
    'university': {'UNIVERSITY'},
    'hospital': {'INPATIENT', 'OUTPATIENT'},
    'clinic': {'OUTPATIENT', 'GENERAL_PRACTICE'},
    'doctors': {'GENERAL_PRACTICE', 'OUTPATIENT'},
    'doctor': {'GENERAL_PRACTICE', 'OUTPATIENT'},
    'dentist': {'DENTAL'},
}


def readcsv(path: Path) -> list[dict]:
    with path.open('r', encoding='utf-8-sig', newline='') as fh:
        return list(csv.DictReader(fh))


def writecsv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open('w', encoding='utf-8-sig', newline='') as fh:
        wr = csv.DictWriter(fh, fieldnames=fields, extrasaction='ignore')
        wr.writeheader()
        wr.writerows(rows)


def record_id(src: str, r: dict, i: int) -> str:
    # Pontosan a 26-os szkriptben hasznalt forras-azonosito kepletek.
    if src == 'KIR':
        return 'KIR:' + str(r.get('felhely_id') or f'KIR_ROW_{i}')
    if src == 'SZIR':
        return 'SZIR:' + str(r.get('felhely_id') or f'SZIR_ROW_{i}')
    if src == 'SZAP':
        return f"SZAP:{r.get('szolgaltato_azon','N/A')}:{i}"
    if src == 'NEAK_GP':
        return f"NEAK_GP:{r.get('neak_kod','')}:{r.get('hsz_kod','')}:{i}"
    if src == 'NEAK_DENTIST':
        return f"NEAK_DENTIST:{r.get('NEAK kód','')}:{r.get('Szervezeti egység kódja ' + chr(92) + 'n(FIN kód)','')}:{i}"
    if src == 'NEAK_OUTPATIENT':
        return f"NEAK_OUTPATIENT:{r.get('NEAK kód','')}:{r.get('Rendelő azonosító','')}:{i}"
    return f"NEAK_INPATIENT:{r.get('NEAK kód','')}:{r.get('Osztálykód','')}:{i}"


def extra_fields(src: str, r: dict) -> dict:
    if src == 'KIR':
        return dict(nursery_type='', education_tasks=r.get('feladatok', ''),
                    health_specialty='', health_specialty_code='',
                    maintainer_type=r.get('fenntarto_tipus', ''),
                    size_value=r.get('letszam_osszes', ''), size_kind='KIR_STUDENTS')
    if src == 'SZIR':
        return dict(nursery_type='', education_tasks='SZIR: szakképzés',
                    health_specialty='', health_specialty_code='',
                    maintainer_type=r.get('Fenntartó típusa', ''),
                    size_value=r.get('letszam_szakkepzes', ''), size_kind='SZIR_STUDENTS')
    if src == 'SZAP':
        return dict(nursery_type=r.get('bolcsode_tipus', ''), education_tasks='',
                    health_specialty='', health_specialty_code='',
                    maintainer_type=r.get('fenntarto_tipus', ''),
                    size_value=r.get('ferohely', ''), size_kind='SZAP_REGISTERED_CAPACITY')
    if src == 'NEAK_OUTPATIENT':
        return dict(nursery_type='', education_tasks='',
                    health_specialty=r.get('Szakma megnevezése', ''),
                    health_specialty_code=r.get('Szakmakód', ''),
                    maintainer_type='', size_value='', size_kind='')
    if src == 'NEAK_INPATIENT':
        return dict(nursery_type='', education_tasks='',
                    health_specialty=r.get('Osztály megnevezése', ''),
                    health_specialty_code=r.get('Osztálykód', ''),
                    maintainer_type='', size_value='', size_kind='')
    return dict(nursery_type='', education_tasks='',
                health_specialty=('fogászat' if src == 'NEAK_DENTIST' else 'háziorvosi ellátás'),
                health_specialty_code='', maintainer_type='',
                size_value='', size_kind='')


def load_record_details(z: ZipFile, needed_ids: set[str]) -> dict[str, dict]:
    found = {}
    for src, member in ZIP_MEMBERS.items():
        with z.open(member) as stream:
            for i, r in enumerate(csv.DictReader(io.TextIOWrapper(
                    stream, encoding='utf-8-sig', newline='')), 1):
                rid = record_id(src, r, i)
                if rid in needed_ids:
                    found[rid] = extra_fields(src, r)
    return found


def site_extras(site_id: str, mapping: dict[str, list[dict]], details: dict[str, dict]) -> dict:
    rows = mapping.get(site_id, [])
    sources = set()
    subtypes, tasks, specialties, specialty_codes, maintainers = [set() for _ in range(5)]
    sizes = []
    missing = 0
    for row in rows:
        rid = row['record_id']
        d = details.get(rid)
        sources.add(row.get('source', ''))
        if d is None:
            missing += 1
            continue
        for target, field in ((subtypes, 'nursery_type'), (tasks, 'education_tasks'),
                              (specialties, 'health_specialty'),
                              (specialty_codes, 'health_specialty_code'),
                              (maintainers, 'maintainer_type')):
            if d.get(field):
                target.add(str(d[field]).strip())
        if d.get('size_value') and d.get('size_kind'):
            sizes.append({'source':row['source'], 'kind':d['size_kind'],
                          'value':d['size_value'], 'record_id':rid})
    # Nem osszegezzuk automatikusan a kulonbozo definicioju letszamokat/ferohelyeket.
    return dict(registry_sources='|'.join(sorted(sources)),
                nursery_subtypes='|'.join(sorted(subtypes)),
                education_tasks='|'.join(sorted(tasks)),
                healthcare_specialties='|'.join(sorted(specialties)),
                healthcare_specialty_codes='|'.join(sorted(specialty_codes)),
                maintainer_types='|'.join(sorted(maintainers)),
                size_records_json=json.dumps(sizes, ensure_ascii=False),
                unmatched_registry_records=missing)


def read_osm_tags(path: Path, ids: set[str]) -> dict[str, dict]:
    by_id = {}
    if not path.is_file():
        return by_id
    with path.open('r', encoding='utf-8-sig', newline='') as fh:
        for r in csv.DictReader(fh):
            pid = r.get('poi_id', '')
            if pid not in ids:
                continue
            try:
                tags = json.loads(r.get('osm_tags_json') or '{}')
                if not isinstance(tags, dict):
                    tags = {}
            except (ValueError, TypeError):
                tags = {}
            if not tags.get('amenity') and r.get('osm_amenity'):
                tags['amenity'] = r['osm_amenity']
            if not tags.get('building') and r.get('osm_building'):
                tags['building'] = r['osm_building']
            by_id[pid] = {k:str(tags.get(k, '') or '') for k in LABEL_KEYS}
    return by_id


def classify_role_compatibility(roles_text: str, tags: dict, category: str) -> str:
    roles = set(filter(None, roles_text.split('|')))
    vals = []
    for key in ('amenity', 'building', 'healthcare'):
        v = str(tags.get(key, '')).strip().lower()
        if v:
            vals.append(v)
    mapped = set().union(*(OSM_ROLE_MAP.get(v, set()) for v in vals)) if vals else set()
    if not mapped:
        # Csak szeles PanSim kategoriara utalo jel, nem szakmai egyezes.
        if category in ('3', '44', '12', '14'):
            return 'NO_SPECIFIC_LABEL_REVIEW'
        return 'NO_RECOGNIZED_LABEL'
    if roles & mapped:
        if any(v in ('college', 'university', 'hospital', 'kindergarten') for v in vals):
            return 'BROADLY_COMPATIBLE_REVIEW'
        return 'ROLE_COMPATIBLE_NOT_IDENTITY_PROOF'
    # A bolcsode-ovoda kozos epuleteket ne tekintsuk biztos ellentmondasnak.
    if roles & {'NURSERY', 'KINDERGARTEN'} and mapped & {'NURSERY', 'KINDERGARTEN'}:
        return 'NURSERY_KINDERGARTEN_OVERLAP_REVIEW'
    # Mindenkeppen kezi ellenorzes, ez nem automatikus torlesi ok.
    return 'LABEL_ROLE_CONFLICT_REVIEW'


def main():
    needed_files = {
        'sites': PREV / '01_national_registry_first_sites_preview.csv',
        'decisions': PREV / '02_osm_keep_replace_decisions.csv',
        'mapping': PREV / '03_registry_records_to_address_sites.csv',
        'candidates': PREV / '04_registry_osm_match_candidates.csv',
    }
    missing = [str(p) for p in needed_files.values() if not p.is_file()]
    if missing:
        raise FileNotFoundError('26-os kimeneti fajlok hianyoznak:\n' + '\n'.join(missing))
    zpath = next((p for p in ZIP_PATHS if p.is_file()), None)
    if zpath is None:
        raise FileNotFoundError('Nem talalom a hungary_sites_v2.zip fajlt. Ellenorizd a ZIP_PATHS-t.')

    sites = readcsv(needed_files['sites'])
    decisions = readcsv(needed_files['decisions'])
    mappings = readcsv(needed_files['mapping'])
    candidates = readcsv(needed_files['candidates'])
    by_site = defaultdict(list)
    for m in mappings:
        by_site[m['site_id']].append(m)
    needed_ids = {m['record_id'] for m in mappings}
    with ZipFile(zpath) as z:
        details = load_record_details(z, needed_ids)

    registry = [s for s in sites if s.get('source', '').startswith('REGISTRY_')]
    enriched = []
    by_id = {}
    for s in registry:
        row = dict(s)
        row.update(site_extras(s['site_id'], by_site, details))
        enriched.append(row)
        by_id[s['site_id']] = row

    selected_osm_ids = {r['osm_id'] for r in candidates if r.get('osm_id')}
    selected_osm_ids |= {r['poi_id'] for r in decisions
                        if r.get('decision') == 'SUPPRESS_PRIMARY_OSM_EDU_3_ZIP_PRIORITY'}
    osm_tags = read_osm_tags(OSM_PATH, selected_osm_ids)
    # A 26-os 02-es fajl amenity adatot tartalmaz eredeti OSM hianyaban is.
    osm_amenity = {r['poi_id']:r.get('osm_amenity', '') for r in decisions}
    audit = []
    role_counts = Counter()
    for c in candidates:
        row = dict(c)
        site = by_id.get(c['site_id'], {})
        tags = osm_tags.get(c['osm_id'], {})
        if not tags:
            tags = {'amenity':osm_amenity.get(c['osm_id'], '')}
        label = classify_role_compatibility(site.get('roles', ''),
                                            tags, c.get('osm_category', ''))
        role_counts[label] += 1
        row.update({
            'registry_roles':site.get('roles', ''),
            'registry_nursery_subtypes':site.get('nursery_subtypes', ''),
            'registry_education_tasks':site.get('education_tasks', ''),
            'registry_healthcare_specialties':site.get('healthcare_specialties', ''),
            'osm_amenity':tags.get('amenity', ''),
            'osm_building':tags.get('building', ''),
            'osm_healthcare':tags.get('healthcare', ''),
            'osm_healthcare_speciality':tags.get('healthcare:speciality', ''),
            'osm_school':tags.get('school', ''),
            'osm_isced_level':tags.get('isced:level', ''),
            'osm_social_facility':tags.get('social_facility', ''),
            'osm_operator':tags.get('operator', ''),
            'label_compatibility':label,
            'distance_interpretation':'HAVERSINE_REPRESENTATIVE_POINTS_NOT_POLYGON_DISTANCE',
            'distance_warning':('GT2KM_REVIEW' if parsefloat(c.get('distance_m')) is not None
                                and parsefloat(c.get('distance_m')) > 2000 else ''),
            'osm_full_tags_available':int(c['osm_id'] in osm_tags),
        })
        audit.append(row)

    directly_linked = {c['osm_id'] for c in candidates
                       if c.get('match_status', '').startswith('STRONG_') or
                       c.get('match_status') == 'PROVISIONAL_SINGLE_HOSPITAL'}
    # Ezek csak a 26-os felkinalt jeloltek, nem a tenylegesen letrejott csatolasok.
    # A teljes csoport a szeles telepulesi politika miatt lett elhagyva.
    suppressed_school = []
    for d in decisions:
        if d.get('decision') != 'SUPPRESS_PRIMARY_OSM_EDU_3_ZIP_PRIORITY':
            continue
        row = dict(d)
        row['strong_candidate_offered_in_26'] = int(d['poi_id'] in directly_linked)
        row['risk_flag'] = ('REVIEW_NO_STRONG_CANDIDATE'
                            if d['poi_id'] not in directly_linked else
                            'REVIEW_STRONG_CANDIDATE_NOT_SELECTED')
        tags = osm_tags.get(d['poi_id'], {})
        row['osm_building'] = tags.get('building', '')
        row['osm_school'] = tags.get('school', '')
        row['osm_name'] = tags.get('name', '')
        suppressed_school.append(row)

    OUT.mkdir(parents=True, exist_ok=True)
    extra_fields = ['registry_sources','nursery_subtypes','education_tasks',
                    'healthcare_specialties','healthcare_specialty_codes',
                    'maintainer_types','size_records_json','unmatched_registry_records']
    writecsv(OUT / '01_registry_sites_enriched_preview.csv', enriched,
             list(sites[0].keys()) + extra_fields)
    audit_keys = ['registry_roles','registry_nursery_subtypes', 'registry_education_tasks',
                  'registry_healthcare_specialties','osm_amenity','osm_building',
                  'osm_healthcare','osm_healthcare_speciality','osm_school',
                  'osm_isced_level','osm_social_facility','osm_operator',
                  'label_compatibility','distance_interpretation','distance_warning',
                  'osm_full_tags_available']
    writecsv(OUT / '02_osm_label_candidate_review.csv', audit,
             list(candidates[0].keys()) + audit_keys if candidates else audit_keys)
    writecsv(OUT / '03_suppressed_schools_without_direct_match.csv', suppressed_school,
             list(decisions[0].keys()) + ['strong_candidate_offered_in_26','risk_flag',
                                          'osm_building','osm_school','osm_name'])

    report = [
        '27 - ZIP ALKATEGORIAK ES OSM CIMKEK - CSAK AUDIT',
        f'26-os aktiv registry helyszinek: {len(enriched)}',
        f'26-os forras rekordok (03): {len(mappings)}',
        f'ZIP-ben sikeresen visszakeresett rekordok: {len(details)} / {len(needed_ids)}',
        f'Bolcsode alkategoriaertékkel rendelkezo site-ok: {sum(bool(s["nursery_subtypes"]) for s in enriched)}',
        f'26-os OSM parjeloltek: {len(audit)}',
        f'Eredeti OSM cimkek elerhetok: {OSM_PATH.is_file()}',
        f'OSM cimkes jeloltek: {sum(c["osm_full_tags_available"] for c in audit)}',
        f'Cimke/role kategoriak: {dict(role_counts)}',
        f'26-os altalanosan elhagyott OSM iskolak: {len(suppressed_school)}',
        f'Ezek kozul nincs erosen rangsorolt jelolt: {sum(not s["strong_candidate_offered_in_26"] for s in suppressed_school)}',
        '',
        'FIGYELEM: Ez az ellenorzes nem modosítja a 26-os aktiv helyszineket.',
        'A 26-os tavolsagok reprezentativ pontok kozotti Haversine-tavolsagok.',
        'A polygonok csucspont-atlagabol kepzett reprezentativ pont nem geometriai tavolsag.',
        'Sem tavolsag, sem egyezo cimke nem bizonyit egyetlen fizikai epuletet.',
        'A letszamokat/ferohelyeket az eltero jelentestartalom miatt nem osszegeztuk.',
        'Az erosen vagy gyengen egyezo OSM pontokat is kezi kontroll utan szabad torolni.',
    ]
    (OUT / '04_report_hu.txt').write_text('\n'.join(report) + '\n', encoding='utf-8')
    print('\n'.join(report))
    print('Kimenet:', OUT)


def parsefloat(v):
    try:
        return float(str(v).replace(',', '.'))
    except (ValueError, TypeError):
        return None


if __name__ == '__main__':
    main()
