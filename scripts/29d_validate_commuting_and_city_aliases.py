# -*- coding: utf-8 -*-
"""29d - Orszagos munkacel-nevek ES ingazasi anomaliak ellenorzese.

A 29c OSSZESITETT bemeneteit hasznalja; nem olvas be 9.6 M egyedi agenst.
Egyetlen biztosan bizonyitott nev-KSH feloldast ad hozza:
  Porrogszentpal -> 28510 (Somogy; KSH torzsszam 28510).
  Hivatalos 7 jegyu kod: 1428510, lsd. kormany.hu 2022-es Tuzifaprogram-listaja.

A Kömlo (Komlo / Kömlo) es Kömöro (Komoro / Kömöro) neveket
NEM oldja fel onkenyesen; a munkahely-generalo forrasban ellenorizendo.
A forras CSV-ket es PanSim bemeneteket soha nem irja felul.

Bemenet:
  outputs/national_poi_readiness_29c/{01,02,03,06,07,09}_*.csv
Kimenet:
  outputs/national_poi_readiness_29d/
Futtatas: python scripts/29d_validate_commuting_and_city_aliases.py
Python 3.10+, standard library.
"""
from __future__ import annotations

import csv
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'outputs' / 'national_poi_readiness_29c'
OUT = ROOT / 'outputs' / 'national_poi_readiness_29d'

FILES = {
    'home': '01_settlement_residents_commuting_29c.csv',
    'work': '02_national_workplace_inventory_29c.csv',
    'flow': '03_home_to_work_commuting_flows_29c.csv',
    'cities': '06_city_resolution_audit_29c.csv',
    'unresolved': '07_unresolved_work_targets_29c.csv',
    'zero_poi': '09_home_ksh_without_pois_29c.csv',
}
# Csak forrassal, egyedi KSH-val ellenorzott kivetelek.
OFFICIAL_CITY_OVERRIDES = {
    'Porrogszentpál': ('28510', 'VERIFIED_EXTERNAL_KSH_NO_POI'),
}
# Nagyobb telepuleseknél irrealisan alacsony helyi foglalkoztatas ellenorzese.
MIN_EMPLOYED_FOR_COMMUTE_FLAG = 5000
MIN_LOCAL_SHARE = 0.03  # csak figyelmeztetes, nem javitja a flow-kat


def rows(name):
    with (SRC / FILES[name]).open('r', encoding='utf-8-sig', newline='') as f:
        yield from csv.DictReader(f)


def integer(value, label='value'):
    try:
        return int(str(value).strip())
    except (ValueError, TypeError) as e:
        raise ValueError(f'Ervenytelen egesz szam ({label}): {value!r}') from e


def ksh(value):
    s = str(value or '').strip()
    return str(int(s)) if s.isdigit() else s


def write(path, fields, values):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        w.writeheader()
        w.writerows(values)


def apply_alias(original_city, old_target, old_status):
    """Nem modositja a nem-egyertelmu Komlo / Komoro eseteket."""
    alias = OFFICIAL_CITY_OVERRIDES.get(original_city.strip())
    if alias and not old_target:
        return alias[0], alias[1]
    return old_target, old_status


def main():
    for label, fname in FILES.items():
        if not (SRC / fname).is_file():
            raise FileNotFoundError(f'Hianyzo bemenet ({label}): {SRC / fname}')
    OUT.mkdir(parents=True, exist_ok=True)

    home = {}
    for r in rows('home'):
        key = ksh(r['home_ksh'])
        if not key or key in home:
            raise ValueError('Hianyzo/duplikalt home KSH: ' + str(key))
        home[key] = r
    zero_poi = {ksh(r['home_ksh']): r for r in rows('zero_poi')}
    for city, (target, _status) in OFFICIAL_CITY_OVERRIDES.items():
        if target not in zero_poi or target not in home:
            raise ValueError(f'A biztonsagos alias nincs jelen a 09-es nulla-POI-s listaban: {city} -> {target}')
        if integer(home[target]['poi_count']) != 0:
            raise ValueError(f'A {city} -> {target} KSH-n megis van POI; ujraellenorzes kell.')

    # Munkahelyleltar: a 929 ezer munkahelyet soronkent dolgozzuk fel.
    wc = ['workplace_city_ksh_resolved_29d', 'city_resolution_29d']
    work_total, work_count, work_revised = 0, 0, 0
    with (SRC / FILES['work']).open('r', encoding='utf-8-sig', newline='') as fi:
        rd = csv.DictReader(fi)
        fields = list(rd.fieldnames or []) + wc
        with (OUT / '02_national_workplace_inventory_29d.csv').open('w', encoding='utf-8-sig', newline='') as fo:
            wr = csv.DictWriter(fo, fieldnames=fields)
            wr.writeheader()
            for r in rd:
                work_count += 1
                work_total += integer(r['workers'], 'workers')
                old = ksh(r.get('workplace_city_ksh_resolved_29c', ''))
                new, status = apply_alias(r['workplace_city'], old, r['city_resolution_29c'])
                r.update(workplace_city_ksh_resolved_29d=new, city_resolution_29d=status)
                if new != old:
                    work_revised += integer(r['workers'])
                wr.writerow(r)

    local, outgoing, incoming, incoming_external, unknown = (Counter() for _ in range(5))
    target_jobs = Counter()
    target_names = Counter()
    flow_total, flow_revised = 0, 0
    ambiguous_home = defaultdict(Counter)  # city -> home KSH -> workers
    with (SRC / FILES['flow']).open('r', encoding='utf-8-sig', newline='') as fi:
        rd = csv.DictReader(fi)
        fields = list(rd.fieldnames or []) + [
            'workplace_target_ksh_29d', 'target_ksh_resolution_29d', 'commute_class_29d'
        ]
        with (OUT / '03_home_to_work_commuting_flows_29d.csv').open('w', encoding='utf-8-sig', newline='') as fo:
            wr = csv.DictWriter(fo, fieldnames=fields)
            wr.writeheader()
            for r in rd:
                hk = ksh(r['home_ksh'])
                if hk not in home:
                    raise ValueError('Flow ismeretlen home KSH-ra hivatkozik: ' + hk)
                n = integer(r['worker_count'], 'worker_count')
                if n < 0:
                    raise ValueError('Negativ flow workers')
                city = r['work_city_original']
                old = ksh(r.get('workplace_target_ksh_29c', ''))
                new, status = apply_alias(city, old, r['target_ksh_resolution_29c'])
                flow_total += n
                if new != old:
                    flow_revised += n
                if new:
                    target_jobs[new] += n
                    target_names[new] += 1
                    incoming[new] += n
                    if new == hk:
                        local[hk] += n
                        klass = 'LOCAL_EXACT_KSH'
                    else:
                        outgoing[hk] += n
                        incoming_external[new] += n
                        klass = 'OUTGOING_EXACT_KSH'
                else:
                    unknown[hk] += n
                    ambiguous_home[city][hk] += n
                    klass = 'UNRESOLVED_DESTINATION'
                r.update(workplace_target_ksh_29d=new, target_ksh_resolution_29d=status,
                         commute_class_29d=klass)
                wr.writerow(r)

    if flow_total != work_total:
        raise ValueError(f'A 29c flow es WP inventory osszeg elter: {flow_total} vs. {work_total}')
    if flow_revised != work_revised:
        raise ValueError(f'Az alias-javitassal erintett flow es WP dolgozoszam elter: {flow_revised} vs {work_revised}')

    results = []
    anomalies = []
    for key, r in sorted(home.items()):
        employed = integer(r['domestic_employed_residents'])
        now = local[key] + outgoing[key] + unknown[key]
        if now != employed:
            raise ValueError(f'Nem egyezo dolgozoszam a lako-KSH teruleten {key}: {now} != {employed}')
        share = (local[key] / employed) if employed else 0
        row = dict(r)
        row.update(local_workers_exact_ksh_29d=local[key], outgoing_workers_exact_ksh_29d=outgoing[key],
                   workers_with_unresolved_destination_29d=unknown[key], incoming_workers_exact_ksh_29d=incoming[key],
                   incoming_workers_from_other_ksh_29d=incoming_external[key],
                   net_commuting_resolved_only_29d=incoming_external[key]-outgoing[key],
                   local_worker_share_29d=f'{share:.6f}')
        if key == OFFICIAL_CITY_OVERRIDES['Porrogszentpál'][0] and not row.get('city_from_pois'):
            row['city_from_pois'] = 'Porrogszentpál (KSH ellenorzott, nincs POI)'
        results.append(row)
        if employed >= MIN_EMPLOYED_FOR_COMMUTE_FLAG and share < MIN_LOCAL_SHARE:
            anomalies.append({
                'home_ksh': key, 'city_from_pois': row.get('city_from_pois', ''),
                'employed_residents': employed, 'local_workers': local[key],
                'local_share': f'{share:.2%}',
                'outgoing_workers': outgoing[key], 'unresolved_workers': unknown[key],
                'warning': 'CHECK_UPSTREAM_WORKPLACE_ASSIGNMENT_OR_COMMUTING_MODEL',
            })
    home_fields = list(next(iter(home.values())).keys()) + [
        'local_workers_exact_ksh_29d', 'outgoing_workers_exact_ksh_29d',
        'workers_with_unresolved_destination_29d', 'incoming_workers_exact_ksh_29d',
        'incoming_workers_from_other_ksh_29d', 'net_commuting_resolved_only_29d',
        'local_worker_share_29d'
    ]
    write(OUT / '01_settlement_residents_commuting_29d.csv', home_fields, results)
    a_fields = ['home_ksh','city_from_pois','employed_residents','local_workers',
                'local_share','outgoing_workers','unresolved_workers','warning']
    write(OUT / '05_low_local_employment_share_review_29d.csv', a_fields,
          sorted(anomalies, key=lambda r:(float(r['local_share'].strip('%')), -r['employed_residents'])))

    # Varos-osszesito (megkulonbozteti az ellenorzott aliast es a bizonytalan neveket).
    city_rows = []
    city_ambiguous = {}
    for r in rows('cities'):
        old = ksh(r['resolved_ksh_29c'])
        new, status = apply_alias(r['work_city_original'], old, r['resolution_29c'])
        if not new and integer(r['worker_count']) > 0:
            city_ambiguous[r['work_city_original']] = r
        city_rows.append(dict(r, resolved_ksh_29d=new, resolution_29d=status,
                              review_needed=('YES' if not new else 'NO')))
    write(OUT / '04_city_resolution_audit_29d.csv', list(city_rows[0].keys()), city_rows)

    # Kozvetlen szarmazasi adat a ket ambivalens nevhez. Nem bizonyitek
    # a munkacel-KSH-jara; csak segit visszakovetni az eredeti forrast.
    candidate_rows = []
    for city, r in sorted(city_ambiguous.items()):
        candidates = r.get('possible_ksh_29c', '').split('|')
        for candidate in candidates:
            if not candidate:
                candidate_rows.append({
                    'ambiguous_city': city, 'possible_target_ksh': '', 'possible_target_city': '',
                    'possible_target_residents': '', 'total_workers_for_name': r['worker_count'],
                    'workers_living_in_candidate_ksh_and_targeting_ambiguous_name': '',
                    'note': 'NO_KSH_CANDIDATE_REVIEW_SOURCE',
                })
                continue
            c = home.get(candidate, {})
            candidate_rows.append({
                'ambiguous_city': city, 'possible_target_ksh': candidate,
                'possible_target_city': c.get('city_from_pois', ''),
                'possible_target_residents': c.get('residents', ''),
                'total_workers_for_name': r['worker_count'],
                'workers_living_in_candidate_ksh_and_targeting_ambiguous_name': ambiguous_home[city][candidate],
                'note': 'DO_NOT_AUTO_ASSIGN_ON_DISTANCE_OR_STRING_SIMILARITY',
            })
    write(OUT / '06_ambiguous_city_candidates_29d.csv', [
        'ambiguous_city','possible_target_ksh','possible_target_city','possible_target_residents',
        'total_workers_for_name','workers_living_in_candidate_ksh_and_targeting_ambiguous_name','note'],
          candidate_rows)

    all_local = sum(local.values())
    all_outgoing = sum(outgoing.values())
    all_unresolved = sum(unknown.values())
    all_incoming = sum(incoming.values())
    if all_local + all_outgoing + all_unresolved != flow_total:
        raise AssertionError('Hibas orszagos osszesites.')
    lines = [
        '29d - MUNKACEL KSH ES INGÁZAS BIZTONSAGOS JAVITASA / NEM POI-KIOSZTAS',
        f'Munkahelyek szama: {work_count}; dolgozok: {work_total}',
        f'29d biztosan javitott cel-KSH dolgozok: {flow_revised}',
        f'Munkacel-KSH feloldott dolgozok: {all_incoming}',
        f'Munkacel-KSH feloldatlan dolgozok: {all_unresolved}',
        f'Helyben dolgozo (azonos KSH): {all_local}',
        f'Mas KSH-ban dolgozo: {all_outgoing}',
        f'Helyben dolgozok aranya a feloldottak kozott: {all_local/all_incoming:.2%}',
        f'Nagyobb telepulesek, nagyon alacsony helyi arannyal (<{MIN_LOCAL_SHARE:.0%}): {len(anomalies)}',
        f'Tovabbra is bizonytalan telepulesnevek: {len(city_ambiguous)}',
        '',
        'JAVITOTT: Porrogszentpal -> 28510. A 09-es 0-POI-s KSH sem hibas.',
        'NEM JAVITOTT: Kömlo / Kömöro; eredeti munkahely-generalo forras ellenorizendo.',
        'FONTOS: a helyi munkavegzes alacsony aranya lehet korabbi kiosztasi hiba;',
        'nem bizonyitja egyedul a hiba forrasat, de orszagos POI-kiosztas elott ellenorizendo.',
        'A 29b lakocella duplikatum es diak+dolgozo kettos szerep megoldatlan marad.',
        'Az eredeti forrasfajlok nem valtoztak; nem keszul PanSim agents/locations JSON.',
    ]
    (OUT / '07_report_hu_29d.txt').write_text('\n'.join(lines)+'\n', encoding='utf-8')
    print('\n'.join(lines))


if __name__ == '__main__':
    main()
