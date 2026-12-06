# -*- coding: utf-8 -*-
"""29e - Orszagos telepulesnev-egyeztetes: a hosszu o/u hibak javitasa.

NEM irja at a 144-es agensforrast, a 28-as POI V1-et vagy a 29d kimeneteit.
Kimenet: outputs/national_poi_readiness_29e/

Alapelv: az EXACT nev-KSH egyezest eloszor valasztjuk, majd csak az
    ő -> o, ű -> u (es a nagybetus alakok) konverziot engedjuk az
    osszehasonlitasban. A tobbi ekezetet MEGORIZZUK, igy a
    Komlo / Kömlo es Komoró / Kömöro nem olvad egybe.

A szkript a meglevo 29d munkahely es home-to-work OSSZESITESEKET javitja.
Az eredeti 144-es adatokat csak OLVASSA, keresztellenorzeshez.
A munkacel KSH bizonyiteka a cimkeegyezes, NEM az allashely-szam
vagy a munkavallalok lakohelye. A munkavolumen kulon validalando.

Futtatas (a projekt gyokerebol):
    python scripts/29e_fix_long_vowel_city_keys_and_audit_workplaces.py

A szokasos projektstruktura helyett kornyezeti valtozok is hasznalhatok:
    PANSIM_ROOT, PANSIM_29D_DIR, PANSIM_POI_V1, PANSIM_AGENT_144,
    PANSIM_29E_OUT
Python 3.10+, csak standard library.
"""
from __future__ import annotations

import csv
import os
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(os.environ.get('PANSIM_ROOT', Path(__file__).resolve().parents[1]))
SRC = Path(os.environ.get('PANSIM_29D_DIR', ROOT / 'outputs/national_poi_readiness_29d'))
POI = Path(os.environ.get('PANSIM_POI_V1', ROOT / 'outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv'))
AGENTS = Path(os.environ.get('PANSIM_AGENT_144', ROOT / 'data/raw_agents/144_agents_with_refined_health_status.csv'))
OUT = Path(os.environ.get('PANSIM_29E_OUT', ROOT / 'outputs/national_poi_readiness_29e'))

FILES = {
    'home': '01_settlement_residents_commuting_29d.csv',
    'work': '02_national_workplace_inventory_29d.csv',
    'flow': '03_home_to_work_commuting_flows_29d.csv',
    'city': '04_city_resolution_audit_29d.csv',
}
AMBIGUOUS_LABELS = ('Komló', 'Kömlo', 'Komoró', 'Kömöro')
KNOWN_TARGET_KSH_COLUMNS = (
    'workplace_settlement_ksh_code', 'workplace_ksh_code', 'workplace_ksh',
    'work_settlement_ksh_code', 'work_ksh_code',
)


def stream_csv(path: Path):
    with path.open('r', encoding='utf-8-sig', newline='') as file:
        yield from csv.DictReader(file)


def write_csv(path: Path, fieldnames: list[str], records):
    with path.open('w', encoding='utf-8-sig', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(records)


def normalized_strict(text: str) -> str:
    s = unicodedata.normalize('NFC', str(text or '').casefold())
    return ' '.join(re.findall(r'[^\W_]+', s, flags=re.UNICODE))


def normalized_long_vowel(text: str) -> str:
    """Csak a hosszu ő/ű alakot kozelitjuk, mas ekezet megmarad."""
    return normalized_strict(text).replace('ő', 'o').replace('ű', 'u')


def clean_ksh(value: str) -> str:
    s = str(value or '').strip()
    return str(int(s)) if s.isdigit() else s


def to_int(value, label):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f'Hibas egesz szam: {label}={value!r}') from exc


def build_poi_index():
    if not POI.is_file():
        raise FileNotFoundError(f'Hianyzo V1 POI: {POI}')
    indexed = defaultdict(set)
    canonical = defaultdict(Counter)
    for r in stream_csv(POI):
        ksh = clean_ksh(r.get('settlement_ksh_code', ''))
        name = r.get('settlement', '').strip()
        if ksh and name:
            indexed[normalized_long_vowel(name)].add(ksh)
            canonical[ksh][name] += 1
    preferred = {k: cs.most_common(1)[0][0] for k, cs in canonical.items()}
    return indexed, preferred


def resolve_from_29d(raw_city, old_ksh, old_status, old_candidates, index):
    """Csak EDDIG feloldatlan nevet javitunk, es csak egyetlen KSH eseten."""
    if old_ksh:
        return old_ksh, old_status, '', 'PREVIOUSLY_RESOLVED'
    matches = index.get(normalized_long_vowel(raw_city), set())
    if not matches:
        return '', old_status, '', 'NO_LONG_VOWEL_MATCH'
    if len(matches) != 1:
        return '', old_status, '|'.join(sorted(matches)), 'AMBIGUOUS_LONG_VOWEL_MATCH'
    matched = next(iter(matches))
    # Korabban erzekelt esetleges tobbjeloltes listaval is ellenorizzuk.
    candidates = set(filter(None, str(old_candidates or '').split('|')))
    if candidates and matched not in candidates:
        return '', old_status, '|'.join(sorted(candidates)), 'CONFLICTS_WITH_PREVIOUS_CANDIDATES'
    return matched, 'UNIQUE_LONG_VOWEL_MATCH', '', 'NEW_UNIQUE_MATCH'


def preview_wp_pairs(considered: dict):
    """Azonos szektor es szomszedos WP ID: erdemes az eloallito kodot nezni.

    Ez a mintazat nem bizonyitja automatikusan, hogy ket munkahely duplikatum.
    """
    pair_specs = (('Komló', 'Kömlo'), ('Komoró', 'Kömöro'))
    result = []
    stats = Counter()
    for left_name, right_name in pair_specs:
        left = {i: r for i, r in considered.items() if r['city'] == left_name}
        right = {i: r for i, r in considered.items() if r['city'] == right_name}
        used_left = set()
        for i, r in sorted(right.items()):
            neighbor = None
            # A meglévő adatokban az első név ID-ja közvetlenül megelőzi a másodikat.
            for possible in (i - 1, i + 1):
                if possible in left and possible not in used_left and left[possible]['teaor'] == r['teaor']:
                    neighbor = possible
                    break
            if neighbor is None:
                continue
            used_left.add(neighbor)
            a = left[neighbor]
            equal_workers = a['workers'] == r['workers']
            stats[(left_name, 'paired_workplaces')] += 1
            stats[(left_name, 'identical_worker_counts')] += int(equal_workers)
            stats[(left_name, 'workers_on_second_label')] += r['workers']
            result.append({
                'city_a': left_name, 'city_b': right_name,
                'workplace_a': a['id'], 'workplace_b': r['id'],
                'teaor_a': a['teaor'], 'teaor_b': r['teaor'],
                'workers_a': a['workers'], 'workers_b': r['workers'],
                'same_worker_count': 'YES' if equal_workers else 'NO',
                'note': 'PAIR_PATTERN_NEEDS_WORKPLACE_GENERATOR_REVIEW_NOT_AUTO_DUPLICATE',
            })
        stats[(left_name, 'unpaired_second_label')] = len(right) - (
            stats[(left_name, 'paired_workplaces')]
        )
    return result, stats


def scan_original_144(expected_city_counts: Counter):
    """Ellenorzes: a 29d eredeti nevei valoban szerepelnek-e a 144 forrasban?

    Nem modositja az agenseket. A forras csak akkor marad ki, ha nem letezik.
    """
    if not AGENTS.is_file():
        return ['144_SOURCE_NOT_AVAILABLE_ON_THIS_SYSTEM'], [], Counter(), []
    by_name = Counter()
    by_home = Counter()
    independent = Counter()
    sample = []
    total_dom = 0
    with AGENTS.open('r', encoding='utf-8-sig', newline='') as file:
        reader = csv.DictReader(file)
        header = list(reader.fieldnames or [])
        required = {'employment_layer_status', 'workplace_settlement', 'workplace_id', 'settlement_ksh_code'}
        if not required.issubset(header):
            raise ValueError('144 forras oszlopok hianyoznak: ' + ', '.join(sorted(required - set(header))))
        src_ksh_fields = [x for x in KNOWN_TARGET_KSH_COLUMNS if x in header]
        for n, r in enumerate(reader, 1):
            if r['employment_layer_status'].strip().upper() != 'EMP_DOM':
                continue
            total_dom += 1
            city = r['workplace_settlement'].strip()
            by_name[city] += 1
            if city in AMBIGUOUS_LABELS:
                home = clean_ksh(r['settlement_ksh_code'])
                by_home[(city, home)] += 1
                if len(sample) < 60 and sum(x['workplace_city'] == city for x in sample) < 15:
                    item = {
                        'agent_id': r.get('agent_id',''),
                        'home_ksh': home,
                        'workplace_city': city,
                        'workplace_id': r.get('workplace_id',''),
                        'workplace_teaor': r.get('workplace_teaor_code',''),
                    }
                    for f in src_ksh_fields:
                        item[f] = r.get(f, '')
                    sample.append(item)
                for f in src_ksh_fields:
                    independent[(city, f, clean_ksh(r.get(f, '')))] += 1
            if n % 2000000 == 0:
                print(f'  144-es forras: {n:,} agenssor beolvasva')
    if sum(expected_city_counts.values()) != total_dom:
        raise ValueError(f'144 munkavallalok szama nem egyezik: {total_dom} != {sum(expected_city_counts.values())}. '
                         'Valoszinuleg nem ugyanaz a forrasverzio, mint a 29b futtatasanal.')
    mismatch = [(city, expected, by_name[city]) for city, expected in expected_city_counts.items()
                if by_name[city] != expected]
    if mismatch:
        raise ValueError(f'144 es 29d telepulesi dolgozoszam elter, elso 8: {mismatch[:8]}')
    rows = [{'workplace_city': city, 'home_ksh': hk, 'employee_count_144': n}
            for (city, hk), n in sorted(by_home.items())]
    flags = [f'144_SCANNED_DOMESTIC_WORKERS={total_dom}',
             f'144_SOURCE_INDEPENDENT_WORK_TARGET_KSH_COLUMNS={"|".join(src_ksh_fields) or "NONE"}',
             f'144_SOURCE_WORKPLACE_COLUMN_NAMES={"|".join(x for x in header if "work" in x.lower())}']
    for (city, field, k), n in sorted(independent.items()):
        flags.append(f'144_INDEPENDENT_KSH raw={city} field={field} value={k or "EMPTY"} workers={n}')
    return flags, rows, by_name, sample


def main():
    for key, path in FILES.items():
        if not (SRC / path).is_file():
            raise FileNotFoundError(f'Hianyzo 29d {key}: {SRC / path}')
    OUT.mkdir(parents=True, exist_ok=True)
    index, canonical = build_poi_index()
    print('29e - Hosszu ő/ű betuk megorzese es munkahely-nev egyeztetes')

    city_records = list(stream_csv(SRC / FILES['city']))
    changed = {}
    raw_counts = Counter()
    alias_rows = []
    for r in city_records:
        city = r['work_city_original']
        workers = to_int(r['worker_count'], 'worker_count')
        raw_counts[city] += workers
        old_ksh = clean_ksh(r['resolved_ksh_29d'])
        k, status, choices, action = resolve_from_29d(
            city, old_ksh, r['resolution_29d'], r.get('possible_ksh_29c',''), index)
        # A korabbi ACCENTLESS_FALLBACK is csak akkor megbizhato, ha
        # az ő/ű-specifikus egyeztetes is ugyanazt az EGY KSH-t adja.
        if r['resolution_29d'] == 'UNIQUE_ACCENTLESS_FALLBACK':
            matches = index.get(normalized_long_vowel(city), set())
            if matches != {old_ksh}:
                raise ValueError('Korabbi fallback es uj ő/ű egyeztetes elter: '
                                 f'{city}: {old_ksh} vs {sorted(matches)}')
            action = 'CONFIRMED_EXISTING_FALLBACK_WITH_STRICT_LONG_VOWEL_RULE'
            status = 'UNIQUE_LONG_VOWEL_MATCH_CONFIRMED'
        changed[city] = (k, status, action)
        updated = dict(r)
        updated.update(resolved_ksh_29e=k, resolution_29e=status,
                       canonical_city_name_29e=canonical.get(k, ''),
                       decision_29e=action)
        alias_rows.append(updated)
    write_csv(OUT / '04_city_resolution_audit_29e.csv',
              list(alias_rows[0].keys()), alias_rows)
    write_csv(OUT / '05_name_alias_catalogue_29e.csv',
              ['raw_city','workers','original_resolution','resolution_29e','ksh_29e',
               'canonical_city','decision'],
              ({'raw_city': r['work_city_original'], 'workers':r['worker_count'],
                'original_resolution':r['resolution_29d'],
                'resolution_29e':r['resolution_29e'],
                'ksh_29e':r['resolved_ksh_29e'],
                'canonical_city':r['canonical_city_name_29e'],
                'decision':r['decision_29e']}
               for r in alias_rows if r['decision_29e'] != 'PREVIOUSLY_RESOLVED'))

    # A 929k WP_ helyszin KSH-jat a 29d es 29e nevfeloldassal ellenorizzuk.
    affected_wps = {}
    wp_total = 0
    wp_count = 0
    corrected_wp_workers = 0
    path = SRC / FILES['work']
    with path.open('r', encoding='utf-8-sig', newline='') as fi:
        reader = csv.DictReader(fi)
        columns = list(reader.fieldnames or []) + ['workplace_target_ksh_29e',
                    'city_resolution_29e', 'canonical_city_name_29e']
        with (OUT / '02_national_workplace_inventory_29e.csv').open('w', encoding='utf-8-sig', newline='') as fo:
            writer = csv.DictWriter(fo, fieldnames=columns)
            writer.writeheader()
            for r in reader:
                wp_count += 1
                workers = to_int(r['workers'],'workers')
                wp_total += workers
                city = r['workplace_city']
                if city not in changed:
                    raise ValueError(f'A WP_ varos nem szerepel a 29d city auditban: {city}')
                key, quality, action = changed[city]
                old = clean_ksh(r['workplace_city_ksh_resolved_29d'])
                if old and key != old:
                    raise ValueError(f'Mar feloldott WP_ KSH-t megvaltoztatnank: {city}, {old}, {key}')
                if not old and key:
                    corrected_wp_workers += workers
                r.update(workplace_target_ksh_29e=key, city_resolution_29e=quality,
                         canonical_city_name_29e=canonical.get(key, ''))
                writer.writerow(r)
                if city in AMBIGUOUS_LABELS:
                    m = re.fullmatch(r'WP_(\d+)', r['workplace_id'].strip())
                    if m:
                        affected_wps[int(m.group(1))] = {
                            'id': r['workplace_id'], 'city': city, 'teaor': r['teaor'], 'workers': workers
                        }
                if wp_count % 250000 == 0:
                    print(f'  WP_ rekordok: {wp_count:,}')

    pair_rows, pair_counts = preview_wp_pairs(affected_wps)
    write_csv(OUT / '06_suspicious_workplace_pairs_29e.csv',
              ['city_a','city_b','workplace_a','workplace_b','teaor_a','teaor_b',
               'workers_a','workers_b','same_worker_count','note'], pair_rows)

    # Folyamatadatok: minden home -> work kulon, es a helyi/bejaro/kijaro szamok KSH alapon.
    local, outgoing, incoming, incoming_external, unresolved = (Counter() for _ in range(5))
    flow_total, corrected_flow_workers = 0, 0
    with (SRC / FILES['flow']).open('r', encoding='utf-8-sig', newline='') as fi:
        reader = csv.DictReader(fi)
        columns = list(reader.fieldnames or []) + ['workplace_target_ksh_29e',
                   'target_ksh_resolution_29e', 'commute_class_29e']
        with (OUT / '03_home_to_work_commuting_flows_29e.csv').open('w', encoding='utf-8-sig', newline='') as fo:
            writer = csv.DictWriter(fo, fieldnames=columns)
            writer.writeheader()
            for r in reader:
                city = r['work_city_original']
                if city not in changed:
                    raise ValueError(f'Flow varos nem szerepel a 29d city auditban: {city}')
                key, quality, action = changed[city]
                old = clean_ksh(r['workplace_target_ksh_29d'])
                if old and key != old:
                    raise ValueError(f'Mar feloldott flow KSH-t megvaltoztatnank: {city}, {old}, {key}')
                n = to_int(r['worker_count'], 'worker_count')
                flow_total += n
                hk = clean_ksh(r['home_ksh'])
                if not old and key:
                    corrected_flow_workers += n
                if not key:
                    unresolved[hk] += n
                    klass = 'UNRESOLVED_TARGET'
                else:
                    incoming[key] += n
                    if hk == key:
                        local[hk] += n
                        klass = 'LOCAL_EXACT_KSH'
                    else:
                        outgoing[hk] += n
                        incoming_external[key] += n
                        klass = 'OUTGOING_EXACT_KSH'
                r.update(workplace_target_ksh_29e=key,
                         target_ksh_resolution_29e=quality,
                         commute_class_29e=klass)
                writer.writerow(r)
    if flow_total != wp_total:
        raise ValueError(f'Folyamat es WP dolgozoosszeg nem egyezik: {flow_total} != {wp_total}')
    if corrected_flow_workers != corrected_wp_workers:
        raise ValueError(f'Javitott KSH dolgozoi nem egyeznek WP es flow kozott: '
                         f'{corrected_flow_workers} != {corrected_wp_workers}')

    home_rows = []
    homes_count = 0
    for r in stream_csv(SRC / FILES['home']):
        home_ksh = clean_ksh(r['home_ksh'])
        employed = to_int(r['domestic_employed_residents'], 'domestic_employed_residents')
        if local[home_ksh] + outgoing[home_ksh] + unresolved[home_ksh] != employed:
            raise ValueError(f'Lakos KSH dolgozoszam elter: {home_ksh}')
        new = dict(r)
        new.update(local_workers_exact_ksh_29e=local[home_ksh],
                   outgoing_workers_exact_ksh_29e=outgoing[home_ksh],
                   workers_with_unresolved_destination_29e=unresolved[home_ksh],
                   incoming_workers_exact_ksh_29e=incoming[home_ksh],
                   incoming_workers_from_other_ksh_29e=incoming_external[home_ksh],
                   net_commuting_resolved_only_29e=incoming_external[home_ksh]-outgoing[home_ksh])
        home_rows.append(new)
        homes_count += 1
    write_csv(OUT / '01_settlement_residents_commuting_29e.csv',
              list(home_rows[0].keys()), home_rows)

    # Opcionális, de ajanlott ellenorzes a TENYLEGES 144-es forrasbol.
    original_flags, source_home_rows, original_counter, source_samples = scan_original_144(raw_counts)
    write_csv(OUT / '07_144_source_problem_names_by_home_29e.csv',
              ['workplace_city','home_ksh','employee_count_144'], source_home_rows)
    sample_fields = ['agent_id','home_ksh','workplace_city','workplace_id','workplace_teaor']
    for item in source_samples:
        for field in item:
            if field not in sample_fields:
                sample_fields.append(field)
    write_csv(OUT / '08_144_source_samples_29e.csv',sample_fields,source_samples)

    total_resolved = sum(local.values()) + sum(outgoing.values())
    unresolved_people = sum(unresolved.values())
    fixed_names = [(r['work_city_original'],r['worker_count'],r['resolved_ksh_29e'],
                    r['canonical_city_name_29e']) for r in alias_rows if r['decision_29e']=='NEW_UNIQUE_MATCH']
    message = [
        '29e - ORSZAGOS Ő/Ű NÉVEGYEZTETÉS, MUNKAHELY KSH ES 144-ES FORRASELLENORZES',
        f'Munkahelyek: {wp_count}; dolgozok: {wp_total}',
        f'Ujonnan, egyertelmuen feloldott munkacelok: {corrected_wp_workers}',
        f'29e feloldott munkacelok: {total_resolved}',
        f'29e feloldatlan munkacelok: {unresolved_people}',
        f'Helyben dolgozok (azonos KSH): {sum(local.values())}',
        f'Mas KSH-ba ingazok: {sum(outgoing.values())}',
        f'Uj egyedi nevfeloldasok: {fixed_names}',
        'A hosszu ő/ű osszehasonlitas kozben MINDEN mas ekezet valtozatlan marad.',
        'A 144-es vagy 28-as forras soha nem modosul. A korrekt nev-KSH parositas NEM bizonyitja a munkahelyi volumen realitását.',
        'FELTUNŐ WP_ PAROS MINTAZAT (nem automatikus duplikatum):',
    ]
    for (name, metric), value in sorted(pair_counts.items()):
        message.append(f'  {name} - {metric}: {value}')
    message += ['144-es forrasellenorzes:'] + ['  ' + flag for flag in original_flags]
    if original_counter:
        for name in AMBIGUOUS_LABELS:
            message.append(f'  144 forras {name}: {original_counter[name]} dolgozo')
    message.append('FONTOS: a munkahelyek tulkepezese/duplikalasa csak az eredeti munkahely-eloallito adatokkal es szabalyokkal dontheto el.')
    (OUT/'09_report_hu_29e.txt').write_text('\n'.join(message)+'\n', encoding='utf-8')
    print('\n'.join(message[:11]))
    print('Kimenet:', OUT)


if __name__ == '__main__':
    main()
