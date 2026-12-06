# -*- coding: utf-8 -*-
"""PanSim 28 - ZIP-elsodleges, orszagos helyszin export (26 + 27 javitasa).

BEMENET (projekt gyokere):
  outputs/poi_database_final/01_national_poi_database.csv
  outputs/national_registry_first_sites_26/01_national_registry_first_sites_preview.csv
  outputs/national_registry_first_sites_26/02_osm_keep_replace_decisions.csv
  outputs/registry_labels_subtypes_audit_27/01_registry_sites_enriched_preview.csv
  outputs/registry_labels_subtypes_audit_27/02_osm_label_candidate_review.csv

KIMENET:
  outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv
  outputs/national_registry_first_sites_28/02_osm_replacement_decisions.csv
  outputs/national_registry_first_sites_28/03_manual_review_queue.csv
  outputs/national_registry_first_sites_28/04_report_hu.txt

FONTOS: semmilyen eredeti fajlt nem irunk felul. Ez egy uj, orszagos
helyszinadatbazis, NEM vegleges PanSim locations.json. A 26-oshoz kepest:
  - a 27-es ZIP-alkategoriakat es ellatasi szakteruleteket is megorzi,
  - a telepulesi szintu, bizonyitek nelkuli altalanos iskolatorlest megszunteti,
  - csak helyszinparhoz kotott, magasabb bizonyossagu OSM duplikatumot valt ki,
  - bizonytalan egyezeseket es a regi iskolakat ellenorzesre jeloli,
  - nincs automatikus agenthozzarendeles.

A nagy bizonyossagu szabaly is csak adatalapu megkozelites, nem kezi ellenorzessel
igazolt intezmenyazonossag. A kimenet PILOT: kesobbi kontroll szukseges.

Python 3.10+, standard library. A script helye: <projekt>/scripts/.
"""
from __future__ import annotations

import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORIGINAL_OSM = ROOT / 'outputs' / 'poi_database_final' / '01_national_poi_database.csv'
PREV26 = ROOT / 'outputs' / 'national_registry_first_sites_26'
PREV27 = ROOT / 'outputs' / 'registry_labels_subtypes_audit_27'
OUT = ROOT / 'outputs' / 'national_registry_first_sites_28'

# Ezek JELÖLÉSI szabályok, nem tudományosan validált geometriai küszöbök.
# Egyező utcacím mellett a koordináták legfeljebb 1000 m-re lehetnek egymástól.
MAX_ADDRESS_DISTANCE_M = 1000.0
# Csak névegyezés alapján szűkebb, 200 m-es távolság szükséges.
MAX_NAME_DISTANCE_M = 200.0
MIN_NAME_SIMILARITY = 0.90
# Az OSM címkének illeszkednie kell a ZIP-beli funkcióhoz.
OK_LABELS = {'ROLE_COMPATIBLE_NOT_IDENTITY_PROOF', 'BROADLY_COMPATIBLE_REVIEW'}
# Alacsony pontosságú ZIP geokód helyett az azonosított OSM helyszín koordinátája
# használható (a rekord többi adata továbbra is a ZIP-ből származik).
OSM_COORD_IF_LOW_PRECISION_ZIP = True
LOW_GEO = {'STREET', 'POSTCODE', 'SETTLEMENT', 'UNKNOWN', 'MISSING'}


def read_csv(path: Path):
    if not path.is_file():
        raise FileNotFoundError(f'Hiányzó bemeneti fájl: {path}')
    with path.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict], fields: list[str]):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)


def number(value):
    try:
        v = float(str(value).replace(',', '.'))
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None


def valid_coords(lat, lon):
    return (lat is not None and lon is not None
            and 45 <= lat <= 49 and 16 <= lon <= 23)


def osm_tags(row):
    try:
        v = json.loads(row.get('osm_tags_json') or '{}')
        return v if isinstance(v, dict) else {}
    except (ValueError, TypeError):
        return {}


def unique_map(rows, key, label):
    out = {}
    for r in rows:
        k = r.get(key, '')
        if not k or k in out:
            raise ValueError(f'Hiányzó vagy duplikált {label}: {k!r}')
        out[k] = r
    return out


def add_pipe_flag(old: str, value: str):
    return '|'.join(sorted(set(filter(None, (old or '').split('|'))) | {value}))


def check_identity(site: dict, candidate: dict | None) -> tuple[bool, str]:
    """Csak 26-os, konkrétan kiválasztott OSM-horgonyt ellenőrizzük újra."""
    if candidate is None:
        return False, 'ANCHOR_MISSING_FROM_27_CANDIDATES'
    if candidate.get('site_ksh') != site.get('settlement_ksh_code'):
        return False, 'KSH_MISMATCH'
    if candidate.get('label_compatibility') not in OK_LABELS:
        return False, 'INCOMPATIBLE_OR_AMBIGUOUS_LABEL'
    # A 27-es címkefájl csak akkor teljes, ha az eredeti OSM valóban elérhető volt.
    if candidate.get('osm_full_tags_available') != '1':
        return False, 'OSM_TAGS_NOT_VERIFIED'
    d = number(candidate.get('distance_m'))
    if d is None:
        return False, 'MISSING_DISTANCE'
    status = candidate.get('match_status')
    if status == 'STRONG_ADDRESS':
        if candidate.get('same_address') == '1' and d <= MAX_ADDRESS_DISTANCE_M:
            return True, 'ZIP_PRIORITY_CONFIRMED_ADDRESS_AND_ROLE'
        return False, 'ADDRESS_DISTANCE_OR_ADDRESS_TEXT_REVIEW'
    if status == 'STRONG_NAME':
        sim = number(candidate.get('name_similarity'))
        if sim is not None and sim >= MIN_NAME_SIMILARITY and d <= MAX_NAME_DISTANCE_M:
            return True, 'ZIP_PRIORITY_STRONG_NAME_NEARBY_AND_ROLE'
        return False, 'NAME_MATCH_TOO_FAR_OR_WEAK'
    return False, 'NOT_CONFIRMED_IDENTITY_' + str(status or 'NONE')


def osm_to_site(raw: dict) -> dict:
    tags = osm_tags(raw)
    name = raw.get('name') or tags.get('name', '')
    address = ' '.join(str(x).strip() for x in (tags.get('addr:street'), tags.get('addr:housenumber')) if x)
    return {
        'site_id': 'POI:' + raw.get('poi_id', ''),
        'source': 'OSM',
        'settlement': raw.get('settlement_name', ''),
        'county': raw.get('county_name', ''),
        'settlement_ksh_code': raw.get('settlement_ksh_code', ''),
        'postcode': str(tags.get('addr:postcode') or ''),
        'name': str(name),
        'address': address,
        'pansim_type': raw.get('primary_pansim_category', ''),
        'activity_type_roles': raw.get('primary_pansim_category', ''),
        'roles': str(raw.get('osm_amenity') or tags.get('amenity') or raw.get('primary_pansim_category') or ''),
        'latitude': raw.get('latitude', ''),
        'longitude': raw.get('longitude', ''),
        'geo_quality': raw.get('coordinate_method', ''),
        'source_rows': '1',
        'source_details': 'OSM',
        'osm_poi_id': raw.get('poi_id', ''),
        'registry_id': '',
        'institution_names': '',
        'match_label': '',
        'match_distance_m': '',
        'review_flags': '',
    }


def main():
    original_rows = read_csv(ORIGINAL_OSM)
    osm_by_id = unique_map(original_rows, 'poi_id', 'OSM poi_id')
    prev26 = read_csv(PREV26 / '01_national_registry_first_sites_preview.csv')
    decisions26 = read_csv(PREV26 / '02_osm_keep_replace_decisions.csv')
    registry = read_csv(PREV27 / '01_registry_sites_enriched_preview.csv')
    candidates = read_csv(PREV27 / '02_osm_label_candidate_review.csv')

    old_osm = unique_map([r for r in prev26 if r.get('source') == 'OSM'], 'osm_poi_id', '26-os aktív OSM')
    reg26 = unique_map([r for r in prev26 if r.get('source', '').startswith('REGISTRY_')], 'site_id', '26-os registry ID')
    reg27 = unique_map(registry, 'site_id', '27-es registry ID')
    old_decisions = unique_map(decisions26, 'poi_id', '26-os döntés OSM ID')
    if set(reg26) != set(reg27):
        raise ValueError('A 26-os es a 27-es REGISTRY helyszinek nem egyeznek. A fajlok nem ugyanahhoz a futashoz tartoznak.')
    if set(old_decisions) != set(osm_by_id):
        raise ValueError('Az eredeti OSM poi_id-k nem egyeznek a 26-os dontesfajl ID-ival. Ellenorizd a bemenetek verziojat.')

    pair_map = defaultdict(list)
    for c in candidates:
        pair_map[(c.get('site_id'), c.get('osm_id'))].append(c)

    # Csak a 26-os, egyedileg kiválasztott horgonyokat használjuk. A 27-es
    # további jelöltjei nem válnak automatikusan bizonyított egyezéssé.
    accepted = {}
    by_osm = defaultdict(list)
    registry_checks = {}
    for s in registry:
        oid = s.get('osm_poi_id', '')
        if not oid:
            continue
        if oid not in osm_by_id:
            raise ValueError(f'27-es horgony nem szerepel az eredeti OSM-ben: {oid}')
        matches = pair_map.get((s['site_id'], oid), [])
        ok, why = check_identity(s, matches[0] if len(matches) == 1 else None)
        if ok:
            by_osm[oid].append(s['site_id'])
        registry_checks[s['site_id']] = (oid, ok, why)

    # Többszörösen kiosztott OSM horgonyt ne szüntessünk meg automatikusan.
    for oid, ids in by_osm.items():
        if len(ids) == 1:
            accepted[oid] = ids[0]
        else:
            for siteid in ids:
                registry_checks[siteid] = (oid, False, 'MULTIPLE_REGISTRY_ANCHORS_SAME_OSM')

    # 1. A ZIP az elsődleges forrás minden használható, aktív regiszterhelyszínre.
    columns = list(registry[0].keys()) + [
        'replacement_decision_28', 'match_evidence_28', 'coordinate_source_28',
        'osm_amenity_28', 'osm_building_28', 'osm_healthcare_28',
    ]
    all_sites = []
    review = []
    reg_counts = Counter()
    for original in registry:
        s = dict(original)
        oid, ok, why = registry_checks.get(s['site_id'], ('', False, 'NO_OSM_ANCHOR'))
        if oid and (oid not in accepted or accepted[oid] != s['site_id']):
            s['review_flags'] = add_pipe_flag(s.get('review_flags', ''), 'OSM_MATCH_REQUIRES_REVIEW_28')
            review.append({
                'record_type': 'REGISTRY_ANCHOR', 'site_id': s['site_id'], 'osm_poi_id': oid,
                'settlement': s.get('settlement',''), 'name': s.get('name',''),
                'reason': why, 'prior_decision_26':'SUPPRESS_OSM_LINKED_TO_REGISTRY',
                'new_decision_28':'KEEP_BOTH_REVIEW',
            })
        s['replacement_decision_28'] = ('REGISTRY_REPLACES_HIGH_CONFIDENCE_OSM'
                                        if oid in accepted and accepted[oid] == s['site_id']
                                        else 'REGISTRY_PRIMARY_NO_HIGH_CONFIDENCE_MATCH')
        s['match_evidence_28'] = why
        s['coordinate_source_28'] = 'ZIP_GEOCODE'
        tags = osm_tags(osm_by_id[oid]) if oid else {}
        s['osm_amenity_28'] = str(tags.get('amenity',''))
        s['osm_building_28'] = str(tags.get('building',''))
        s['osm_healthcare_28'] = str(tags.get('healthcare',''))
        if (OSM_COORD_IF_LOW_PRECISION_ZIP and oid in accepted
                and accepted[oid] == s['site_id'] and s.get('geo_quality') in LOW_GEO):
            o = osm_by_id[oid]
            lat, lon = number(o.get('latitude')), number(o.get('longitude'))
            if valid_coords(lat, lon):
                s['latitude'], s['longitude'] = o['latitude'], o['longitude']
                s['coordinate_source_28'] = 'MATCHED_OSM_REPRESENTATIVE_POINT'
                s['review_flags'] = add_pipe_flag(s.get('review_flags',''), 'OSM_COORD_PROXY_NOT_POLYGON_GEOMETRY')
        all_sites.append(s)
        reg_counts[s['source']] += 1

    # 2. Országosan minden OSM objektumot újraértékelünk. A 26-os korábbi,
    # teljes településre kiterjedő oktatási elhagyási szabályát NEM ismételjük meg.
    osm_audit = []
    osm_counts = Counter()
    skip_invalid_coords = 0
    for oid, orig in osm_by_id.items():
        old_rule = old_decisions[oid]['decision']
        is_matched = oid in accepted
        if is_matched:
            new_rule = 'REPLACED_BY_ZIP_HIGH_CONFIDENCE_MATCH'
        elif old_rule == 'SUPPRESS_PRIMARY_OSM_EDU_3_ZIP_PRIORITY':
            new_rule = 'RESTORE_OSM_SCHOOL_UNTIL_DIRECT_MATCH'
        elif old_rule == 'SUPPRESS_OSM_LINKED_TO_REGISTRY':
            new_rule = 'RESTORE_OSM_UNCERTAIN_MATCH'
        else:
            new_rule = 'KEEP_OSM_NOT_CONFIRMED_DUPLICATE'

        lat, lon = number(orig.get('latitude')), number(orig.get('longitude'))
        usable = valid_coords(lat, lon)
        keep = not is_matched and usable
        if not usable:
            skip_invalid_coords += 1
        osm_audit.append({
            'osm_poi_id':oid, 'settlement_ksh_code': orig.get('settlement_ksh_code',''),
            'name':orig.get('name',''), 'old_decision_26':old_rule,
            'new_decision_28': new_rule, 'included_in_28':int(keep),
            'matched_registry_site_id':accepted.get(oid, ''),
            'invalid_coordinates':int(not usable),
        })
        osm_counts[new_rule] += 1
        if not keep:
            continue
        s = dict(old_osm[oid]) if oid in old_osm else osm_to_site(orig)
        tags = osm_tags(orig)
        s.update({
            'replacement_decision_28':new_rule, 'match_evidence_28':'',
            'coordinate_source_28':'OSM_ORIGINAL',
            'osm_amenity_28':str(tags.get('amenity') or orig.get('osm_amenity') or ''),
            'osm_building_28':str(tags.get('building') or orig.get('osm_building') or ''),
            'osm_healthcare_28':str(tags.get('healthcare') or ''),
        })
        if old_rule.startswith('SUPPRESS_'):
            s['review_flags'] = add_pipe_flag(s.get('review_flags',''), 'RESTORED_AFTER_26_FOR_REVIEW')
            review.append({
                'record_type':'RESTORED_OSM', 'site_id':s['site_id'], 'osm_poi_id':oid,
                'settlement':s.get('settlement',''), 'name':s.get('name',''),
                'reason':('NO_HIGH_CONFIDENCE_MATCH_AT_SPECIFIC_SITE' if 'PRIMARY_OSM_EDU_3' in old_rule
                          else 'PREVIOUS_ANCHOR_DID_NOT_PASS_28'),
                'prior_decision_26':old_rule, 'new_decision_28':new_rule,
            })
        all_sites.append(s)

    # 3. Kompatibilitas / duplikátum ellenőrzések.
    allids = [r['site_id'] for r in all_sites]
    if len(allids) != len(set(allids)):
        raise ValueError('Duplikált site_id az új országos kimenetben!')
    registry_rows = sum(r.get('source','').startswith('REGISTRY_') for r in all_sites)
    osm_rows = len(all_sites) - registry_rows
    if registry_rows != len(registry):
        raise ValueError('Eltűnt egy registry helyszín az új kimenetből!')
    if osm_rows != sum(int(x['included_in_28']) for x in osm_audit):
        raise ValueError('Az OSM döntésfájl és az új adatbázis eltér!')
    if len(osm_audit) != len(original_rows):
        raise ValueError('Az eredeti OSM sorok egy része nem kapott döntést!')

    # Minden oszlop megőrzendő akkor is, ha az OSM-oldalon üres.
    columns = list(dict.fromkeys(columns))
    OUT.mkdir(parents=True, exist_ok=True)
    write_csv(OUT / '01_national_poi_registry_primary.csv', all_sites, columns)
    write_csv(OUT / '02_osm_replacement_decisions.csv', osm_audit,
              ['osm_poi_id','settlement_ksh_code','name','old_decision_26','new_decision_28',
               'included_in_28','matched_registry_site_id','invalid_coordinates'])
    write_csv(OUT / '03_manual_review_queue.csv', review,
              ['record_type','site_id','osm_poi_id','settlement','name','reason',
               'prior_decision_26','new_decision_28'])

    report = [
        '28 - ORSZAGOS ZIP-ELSODLEGES HELYSZINADATBAZIS (NEM PanSim JSON)',
        f'Bemeneti OSM rekordok: {len(original_rows)}',
        f'ZIP alapu helyszinek (27 altipusokkal): {registry_rows}',
        f'OSM helyszinek az uj tablaban: {osm_rows}',
        f'VEGSO ORSZAGOS HELYSZINEK: {len(all_sites)}',
        f'Automatikusan kivaltott OSM azonossag-jeloltek (uj, szigorubb szabaly): {len(accepted)}',
        f'26 altalanos szabalyabol visszaemelt iskolak: {osm_counts["RESTORE_OSM_SCHOOL_UNTIL_DIRECT_MATCH"]}',
        f'26 korabbi, de nem bizonyitottan egyezo OSM horgony visszaemelve: {osm_counts["RESTORE_OSM_UNCERTAIN_MATCH"]}',
        f'Kezi ellenorzesre jelolt sorok: {len(review)}',
        f'Hianyzo vagy ervenytelen OSM koordinatak (nem exportaltuk): {skip_invalid_coords}',
        'ZIP forrasok: ' + str(dict(reg_counts)),
        'OSM dontesek: ' + str(dict(osm_counts)),
        '',
        'AZ ADATBAZIS ALLAPOTA:',
        '- Ez uj orszagos CSV, nem irja felul az eredeti OSM fajlt.',
        '- A ZIP az elsoleges forras, de a nem igazoltan duplikalt OSM helyek megmaradnak.',
        '- Iskola pusztan a telepulesi KSH-lefedettseg miatt mar nem tunik el.',
        '- Az orvosi szolgaltatasok es a fizikai epuletek nem mindig 1:1 kapcsolatban allnak.',
        '- A geokodolt koordinatak, foleg a polygon reprezentativ pontjai, bizonytalanok lehetnek.',
        '- A `nursery_subtypes`, `education_tasks`, `healthcare_specialties` mezok megmaradnak.',
        '- A 3-as nursery/oktatas PanSim tipus tovabbra is felulvizsgalando.',
        '- A feloldatlan 26-os registry helyszinek es a nem aktiv rekordok nem kerulnek ebbe a tablaba.',
        '- A manual review queue-ban maradhatnak valos duplikatumok; a teljes feldolgozas meg nem validalt.',
        '- Sem a ZIP, sem az eredeti OSM, sem az agens adatbazis nem valtozik.',
    ]
    (OUT / '04_report_hu.txt').write_text('\n'.join(report) + '\n', encoding='utf-8')
    print('\n'.join(report[:13]))
    print('Kimenet:', OUT)


if __name__ == '__main__':
    main()
