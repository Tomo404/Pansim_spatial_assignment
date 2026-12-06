# -*- coding: utf-8 -*-
"""29b - ORSZAGOS PanSim agens / munkahely / POI igenyellenorzes.

A 29-es mohacsi ellenorzes ORSZAGOS megfeleloje, DE NEM oszt ki vegleges
iskolat, munkahely-epuletet vagy napi latogatast. Minden orszagos agenst
feldolgoz; a bejaro es kijaro dolgozokat is figyelembe veszi.

Bemenetek (a projekt gyokerehez kepest):
  data/raw_agents/144_agents_with_refined_health_status.csv
  outputs/**/04_dwelling_residence_cells.csv    (minden relevans lakocella-fajl)
  outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv
  data/pansim_reference/config/agentTypes_3.json
  data/pansim_reference/config/locationTypes.json
  scripts/23b_refine_mohacs_agent_types.py  (azonos besorolasi szabalyok)

Kimenet: outputs/national_poi_readiness_29b/
Csak ellenorzes: nem irja at a forrasokat, nem keszit agents.json/locations.json-t.
Standard Python 3.10+, kulso csomag nelkul.

NAGY ADAT: az orszagos agens CSV tobb GB is lehet. SQLite-ban tartjuk a
lakasokat es a munkahely-osszesitest. Nem toltjuk RAM-ba az osszes agenst.
A POI-lefedettseg TELEPULESEN BELULI tipuskinalat, nem tavolsagi vagy
kapacitas-alapu, es NEM bizonyit iskolai beiratkozast vagy POI-latogatast.
"""
from __future__ import annotations

import csv
import gzip
import importlib.util
import json
import math
import os
import random
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

ROOT = Path(os.environ.get('PANSIM_ROOT', str(Path(__file__).resolve().parents[1])))
AGENT_FILE = ROOT / 'data/raw_agents/157_agents_with_optimized_health_status.csv'
POI_FILE = ROOT / 'outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv'
CONFIG_DIR = ROOT / 'data/pansim_reference/config'
CLASSIFIER_FILE = ROOT / 'scripts/23b_refine_mohacs_agent_types.py'
OUT = ROOT / 'outputs/national_poi_readiness_29b'
SQLITE_FILE = OUT / '_29b_working.sqlite'

# Ha a projektben tobb regebbi/probafajl is azonos neven letezik,
# add meg ITT a tenyleges orszagos 04_dwelling_residence_cells.csv fajlokat.
# Ures lista eseten a script az outputs mappa minden ilyen nevu fajljat bevonja.
AREA_SLUGS = [
    "bacs_kiskun", "baranya", "bekes",
    "borsod_abauj_zemplen", "budapest",
    "csongrad_csanad", "fejer",
    "gyor_moson_sopron", "hajdu_bihar",
    "heves", "jasz_nagykun_szolnok",
    "komarom_esztergom", "nograd", "pest",
    "somogy", "szabolcs_szatmar_bereg",
    "tolna", "vas", "veszprem", "zala",
]

HOME_FILES = [
    f"outputs/residence_assignment_{slug}/"
    "04_dwelling_residence_cells.csv"
    for slug in AREA_SLUGS
]

SAMPLE_SIZE = 2000
BATCH_SIZE = 20000
PROGRESS_EVERY = 250000
# Kapcsolonkent egy sor / agens -> nagy, tomoritett fajl. Alapbol NEM keszul.
WRITE_ALL_AGENTS_GZ = False
# SQL adatbazis megtartasa ellenorzeshez (egyebkent a vegen torlodik).
KEEP_SQLITE = False

NO_WORK_IDS = {'', 'NO_WORK', 'NONE', 'NAN', 'NULL', '0'}
NO_TEAOR = {'', 'NO_TEAOR', 'NONE', 'NAN', 'NULL'}


def normal(value):
    s = unicodedata.normalize('NFKD', str(value or '').casefold())
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', s).split())


def valid_coord(a, b):
    try:
        lat, lon = float(str(a).replace(',', '.')), float(str(b).replace(',', '.'))
        return math.isfinite(lat) and math.isfinite(lon) and 45 <= lat <= 49 and 16 <= lon <= 23
    except (ValueError, TypeError):
        return False


def read_csv(path):
    with path.open('r', encoding='utf-8-sig', newline='') as f:
        yield from csv.DictReader(f)


def write_csv(path, cols, items):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        w.writerows(items)


def clean_ksh(value):
    value = str(value or '').strip()
    return str(int(value)) if value.isdigit() else value


def selected_home_files():
    if HOME_FILES:
        files = [ROOT / p for p in HOME_FILES]
    else:
        files = sorted((ROOT / 'outputs').rglob('04_dwelling_residence_cells.csv'))
    files = [p for p in files if p.is_file()]
    if not files:
        raise FileNotFoundError('Nem talaltam 04_dwelling_residence_cells.csv-t az outputs alatt. '
                                'A HOME_FILES beallitassal adj meg konkret fajlokat.')
    return files


def prepare_db():
    OUT.mkdir(parents=True, exist_ok=True)
    if SQLITE_FILE.exists():
        SQLITE_FILE.unlink()  # csak sajat, ideiglenes 29b adatbazis
    conn = sqlite3.connect(str(SQLITE_FILE))
    conn.execute('PRAGMA journal_mode=MEMORY')
    conn.execute('PRAGMA synchronous=OFF')
    conn.execute('PRAGMA cache_size=-65536')  # 64 MiB
    conn.execute('CREATE TABLE homes (dwelling_id TEXT PRIMARY KEY, ksh TEXT NOT NULL, '
                 'lat TEXT, lon TEXT, cell TEXT, conflict INTEGER NOT NULL DEFAULT 0)')
    conn.execute('CREATE TABLE workplaces (wp_id TEXT PRIMARY KEY, city_raw TEXT, city_key TEXT, '
                 'teaor TEXT, workers INTEGER, city_conflict INTEGER, teaor_conflict INTEGER)')
    return conn


def create_homes(conn, files):
    print('Lakocella fajlok beolvasasa SQLite indexbe...')
    required = {'dwelling_id', 'settlement_ksh_code', 'latitude', 'longitude', 'cell_id'}
    sql = '''INSERT INTO homes(dwelling_id, ksh, lat, lon, cell, conflict)
             VALUES(?, ?, ?, ?, ?, 0)
             ON CONFLICT(dwelling_id) DO UPDATE SET
               conflict = CASE WHEN homes.ksh != excluded.ksh OR
                                    homes.lat != excluded.lat OR
                                    homes.lon != excluded.lon OR
                                    homes.cell != excluded.cell
                               THEN 1 ELSE homes.conflict END'''
    total, empty_ids = 0, 0
    for file in files:
        with file.open('r', encoding='utf-8-sig', newline='') as f:
            reader = csv.DictReader(f)
            miss = required - set(reader.fieldnames or [])
            if miss:
                raise ValueError(f'Hianyzo lakasmezok: {sorted(miss)}, fajl: {file}')
            batch = []
            for r in reader:
                did = r['dwelling_id'].strip()
                if not did:
                    empty_ids += 1
                    continue
                batch.append((did, clean_ksh(r['settlement_ksh_code']),
                              r['latitude'].strip(), r['longitude'].strip(), r['cell_id'].strip()))
                total += 1
                if len(batch) >= BATCH_SIZE:
                    conn.executemany(sql, batch)
                    conn.commit()
                    batch.clear()
                if total and total % PROGRESS_EVERY == 0:
                    print(f'  Lakocella forrassorok: {total:,}')
            if batch:
                conn.executemany(sql, batch)
                conn.commit()
            print('  Feldolgozva:', file)
    distinct = conn.execute('SELECT COUNT(*) FROM homes').fetchone()[0]
    collisions = conn.execute('SELECT COUNT(*) FROM homes WHERE conflict=1').fetchone()[0]
    print(f'Lakocella rekordok: {total:,}; egyedi dwelling_id: {distinct:,}; ellentmondasos ID: {collisions:,}')
    return total, distinct, collisions, empty_ids


def read_pois():
    if not POI_FILE.is_file():
        raise FileNotFoundError(f'Hianyzo orszagos POI V1: {POI_FILE}')
    ksh_names = defaultdict(Counter)
    type_count = Counter()       # (ksh, PanSim type)
    edu_role_count = Counter()   # (ksh, role)
    types_all = Counter()
    sources = Counter()
    ids = set()
    for p in read_csv(POI_FILE):
        sid = p.get('site_id', '').strip()
        if not sid or sid in ids:
            raise ValueError(f'POI site_id ures/duplikalt: {sid!r}')
        ids.add(sid)
        ksh = clean_ksh(p.get('settlement_ksh_code', ''))
        city = str(p.get('settlement', '')).strip()
        raw_type = p.get('pansim_type', '').strip()
        if not raw_type.isdigit():
            raise ValueError(f'Hibas PanSim POI type: {sid}: {raw_type!r}')
        typ = int(raw_type)
        type_count[(ksh, typ)] += 1
        types_all[typ] += 1
        sources[p.get('source', '')] += 1
        if city and ksh:
            ksh_names[ksh][city] += 1
        if typ == 3 and p.get('source') == 'REGISTRY_EDU':
            for role in set(p.get('roles', '').split('|')):
                if role.strip():
                    edu_role_count[(ksh, role.strip().upper())] += 1
    # Nev -> egy/tobb KSH. Budapest tobb kerulet; nem rendelunk egyet onkenyesen.
    name_by_ksh = {ksh: names.most_common(1)[0][0] for ksh, names in ksh_names.items()}
    ksh_by_name = defaultdict(set)
    for ksh, city in name_by_ksh.items():
        ksh_by_name[normal(city)].add(ksh)
    return name_by_ksh, ksh_by_name, type_count, edu_role_count, types_all, sources, len(ids)


def load_rules():
    for f in (AGENT_FILE, CLASSIFIER_FILE, CONFIG_DIR/'agentTypes_3.json', CONFIG_DIR/'locationTypes.json'):
        if not f.is_file():
            raise FileNotFoundError(f'Hianyzo bemenet: {f}')
    spec = importlib.util.spec_from_file_location('pansim_23b_rules', CLASSIFIER_FILE)
    if spec is None or spec.loader is None:
        raise ImportError('Nem sikerult betolteni a 23b klasszifikaciojat.')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, 'classify'):
        raise AttributeError('23b fajlban nincs classify(row) fuggveny')
    with (CONFIG_DIR/'agentTypes_3.json').open('r', encoding='utf-8-sig') as f:
        agents = json.load(f)
    with (CONFIG_DIR/'locationTypes.json').open('r', encoding='utf-8-sig') as f:
        locations = json.load(f)
    allowed = {int(x['ID']) for x in locations['types']}
    required = {}
    names = {}
    for typ in agents['types']:
        tid = int(typ['ID'])
        names[tid] = typ['name']
        needs = {int(locations[k]) for k in ('publicSpace', 'home', 'hospital', 'doctor')}
        for sched in typ['schedulesUnique']:
            for event in sched['schedule']:
                needs.add(int(event['type']))
        if needs - allowed:
            raise ValueError(f'Agent type {tid}: ismeretlen helyszintipus: {needs-allowed}')
        required[tid] = tuple(sorted(needs))
    return module.classify, required, names


def school_roles(tid, schooling_text):
    if tid == 2:
        return ('KINDERGARTEN',)
    if tid == 3:
        return ('PRIMARY',)
    if tid == 4:
        text = str(schooling_text or '').casefold()
        if any(x in text for x in ('szakképz', 'szakmai képz', 'technikum', 'szakiskol')):
            return ('VOCATIONAL',)
        return ('SECONDARY', 'VOCATIONAL')
    return ()


def resolve_city(city_key, ksh_by_name):
    if not city_key:
        return '', 'DESTINATION_MISSING'
    matches = ksh_by_name.get(city_key, ())
    if len(matches) == 1:
        return next(iter(matches)), 'UNIQUE_NAME_KSH_FROM_POIS'
    if len(matches) > 1:
        return '', 'MULTIPLE_KSH_SAME_CITY_NAME_OR_BUDAPEST'
    return '', 'NAME_NOT_FOUND_IN_V1_POIS'


def national_coverage(ksh, tid, loc, schooling, dwelling_ok, wp_ok, type_count, edu_role_count):
    if loc == 2:
        return ('HOME_REFERENCE_PRESENT' if dwelling_ok else 'MISSING_DWELLING_REFERENCE', 0)
    if loc == 1:
        return 'SEPARATE_PUBLIC_SPACE_MODEL_REQUIRED', 0
    if loc == 33:
        return 'SEPARATE_CLASSROOM_MODEL_REQUIRED', 0
    if loc == 4:
        return ('WP_REFERENCE_PRESENT_NOT_PHYSICAL_POI' if wp_ok else
                'WP_REFERENCE_MISSING'), 0
    if loc == 3:
        roles = school_roles(tid, schooling)
        n = sum(edu_role_count[(ksh, role)] for role in roles)
        if not roles:
            return 'EDUCATION_ROLE_NOT_DETERMINED', 0
        return ('COMPATIBLE_ZIP_EDUCATION_IN_HOME_KSH' if n else
                'NO_COMPATIBLE_ZIP_EDUCATION_IN_HOME_KSH'), n
    n = type_count[(ksh, loc)]
    return ('POI_TYPE_PRESENT_IN_HOME_KSH' if n else 'NO_POI_TYPE_IN_HOME_KSH'), n


def flush_workplaces(conn, buffer):
    if not buffer:
        return
    sql = '''INSERT INTO workplaces(wp_id,city_raw,city_key,teaor,workers,city_conflict,teaor_conflict)
             VALUES(?,?,?,?,?,?,?)
             ON CONFLICT(wp_id) DO UPDATE SET
               workers = workplaces.workers + excluded.workers,
               city_conflict = MAX(workplaces.city_conflict, excluded.city_conflict,
                                   CASE WHEN workplaces.city_key != excluded.city_key THEN 1 ELSE 0 END),
               teaor_conflict = MAX(workplaces.teaor_conflict, excluded.teaor_conflict,
                                    CASE WHEN workplaces.teaor != excluded.teaor THEN 1 ELSE 0 END)'''
    conn.executemany(sql, [tuple(row) for row in buffer.values()])
    conn.commit()
    buffer.clear()


def main():
    print('29b - ORSZAGOS agens, bejaro/ingazo dolgozo es POI lefedettseg AUDIT')
    classify, required, agent_names = load_rules()
    (city_by_ksh, ksh_by_city, poi_by_ksh_type, edu_by_ksh_role,
     poi_types, poi_sources, n_pois) = read_pois()
    print(f'POI V1: {n_pois:,} helyszin; {len(city_by_ksh):,} KSH-hoz van POI-beli telepulesnev')
    files = selected_home_files()
    conn = prepare_db()
    try:
        residence_stats = create_homes(conn, files)
        @lru_cache(maxsize=120000)
        def home_lookup(dwelling_id):
            return conn.execute('SELECT ksh,lat,lon,cell,conflict FROM homes WHERE dwelling_id=?',
                                (dwelling_id,)).fetchone()

        per_home = defaultdict(Counter)
        flow = Counter()
        coverage = Counter()
        coverage_sizes = {}  # az egyes tipusoknal helyi POI-k szama
        flags = Counter()
        first_flag_example = {}
        work_buffer = {}
        types = Counter()
        employment = Counter()
        name_resolution = Counter()
        distinct_home_ksh = set()
        total = 0
        sample = []
        rng = random.Random(20261110)
        agent_summary_cols = ['agent_id','home_ksh','agent_typeID','employment_layer_status',
                              'workplace_id','workplace_settlement','workplace_teaor_code',
                              'home_lookup','commute_class','type_review_flags']
        agent_gz = None
        agent_writer = None
        if WRITE_ALL_AGENTS_GZ:
            agent_gz = gzip.open(OUT/'09_all_agents_compact_audit.csv.gz', 'wt',
                                 encoding='utf-8-sig', newline='')
            agent_writer = csv.DictWriter(agent_gz, fieldnames=agent_summary_cols)
            agent_writer.writeheader()
        required_cols = {'agent_id','dwelling_id','settlement_ksh_code','exact_age',
                         'school_attendance_status','schooling_type','employment_layer_status',
                         'workplace_id','workplace_settlement','workplace_teaor_code'}
        try:
            with AGENT_FILE.open('r', encoding='utf-8-sig', newline='') as src:
                reader = csv.DictReader(src)
                absent = required_cols - set(reader.fieldnames or [])
                if absent:
                    raise ValueError(f'Hianyzo oszlopok az orszagos agens CSV-ben: {sorted(absent)}')
                for a in reader:
                    total += 1
                    aid = a['agent_id'].strip()
                    home_ksh = clean_ksh(a.get('settlement_ksh_code'))
                    did = a.get('dwelling_id','').strip()
                    emp = a.get('employment_layer_status','').strip().upper()
                    wp = a.get('workplace_id','').strip()
                    workplace_city = a.get('workplace_settlement','').strip()
                    workplace_key = normal(workplace_city)
                    teaor = a.get('workplace_teaor_code','').strip()
                    flagset = []
                    h = home_lookup(did) if did else None
                    home_ok = h is not None and not h[4]
                    if not aid:
                        flagset.append('EMPTY_AGENT_ID')
                    if not home_ksh:
                        flagset.append('MISSING_HOME_KSH')
                    if not did:
                        flagset.append('MISSING_DWELLING_ID')
                    elif h is None:
                        flagset.append('DWELLING_NOT_FOUND_IN_RESIDENCE_TABLE')
                    elif h[4]:
                        flagset.append('CONFLICTING_DWELLING_DUPLICATES')
                    if h and clean_ksh(h[0]) != home_ksh:
                        flagset.append('DWELLING_KSH_DISAGREES_WITH_AGENT')
                        home_ok = False
                    if h and not valid_coord(h[1], h[2]):
                        flagset.append('DWELLING_MISSING_VALID_COORDINATES')
                    home_city = city_by_ksh.get(home_ksh, '')
                    home_city_key = normal(home_city)
                    if not home_city:
                        flagset.append('HOME_KSH_NOT_IN_POI_CITY_INDEX')
                    try:
                        c = classify(a)  # ugyanaz a besorolas, mint a 23b mohacsi pilotban
                        tid = int(c['pansim_typeID_23b'])
                        if tid not in required:
                            raise ValueError(f'{tid} nincs a PanSim agentTypes konfiguracioban')
                        type_flags = c['review_flags_23b']
                    except (ValueError, TypeError, KeyError) as ex:
                        flagset.append('AGENT_TYPE_CLASSIFICATION_ERROR')
                        tid = -1
                        type_flags = type(ex).__name__
                    types[tid] += 1
                    employment[emp] += 1
                    per_home[home_ksh]['residents'] += 1
                    distinct_home_ksh.add(home_ksh)
                    wp_ok = bool(wp) and wp.upper() not in NO_WORK_IDS and wp.upper().startswith('WP_')
                    commute_class = ''
                    if emp == 'EMP_DOM':
                        per_home[home_ksh]['domestic_employed'] += 1
                        if not wp_ok:
                            flagset.append('EMP_DOM_WITHOUT_WP_ID')
                        if teaor.upper() in NO_TEAOR:
                            flagset.append('EMP_DOM_WITHOUT_TEAOR')
                        if not workplace_key or workplace_key in ('no work','foreign','none'):
                            flagset.append('EMP_DOM_WITHOUT_TARGET_SETTLEMENT')
                        _, dest_quality = resolve_city(workplace_key,ksh_by_city)
                        name_resolution[dest_quality] += 1
                        if dest_quality != 'UNIQUE_NAME_KSH_FROM_POIS':
                            flagset.append('WORK_CITY_KSH_NOT_UNIQUE_OR_MISSING')
                        flow[(home_ksh,workplace_key,workplace_city)] += 1
                        if home_city_key and workplace_key:
                            if home_city_key == workplace_key:
                                commute_class = 'SAME_CITY_BY_NAME'
                                per_home[home_ksh]['same_city_workers'] += 1
                            else:
                                commute_class = 'OUTGOING_BY_CITY_NAME'
                                per_home[home_ksh]['outgoing_workers'] += 1
                        else:
                            commute_class = 'UNKNOWN_HOME_OR_WORK_CITY'
                            per_home[home_ksh]['uncertain_commute'] += 1
                        if wp_ok:
                            if wp not in work_buffer:
                                work_buffer[wp] = [wp,workplace_city,workplace_key,teaor,1,0,0]
                            else:
                                old = work_buffer[wp]
                                if old[2] != workplace_key: old[5] = 1
                                if old[3] != teaor: old[6] = 1
                                old[4] += 1
                    elif emp == 'EMP_FOREIGN':
                        per_home[home_ksh]['foreign_employed'] += 1
                        commute_class = 'FOREIGN_WORK_NOT_DOMESTIC_POI'
                    else:
                        per_home[home_ksh]['not_domestic_or_foreign_employed'] += 1
                        commute_class = 'NOT_EMPLOYED'
                        if wp_ok:
                            flagset.append('NONEMPLOYED_WITH_WP_ID')
                    if tid >= 0:
                        if c.get('dual_student_employee') == 'YES':
                            flagset.append('STUDENT_AND_EMPLOYED_DUAL_ROLE')
                        for code in required[tid]:
                            label, n_loc = national_coverage(home_ksh,tid,code,
                                        a.get('schooling_type',''),home_ok,wp_ok,
                                        poi_by_ksh_type,edu_by_ksh_role)
                            key = (home_ksh,tid,code,label)
                            coverage[key] += 1
                            coverage_sizes[key] = n_loc
                    for f in flagset:
                        flags[f] += 1
                        first_flag_example.setdefault(f, aid)
                    summary = dict(agent_id=aid, home_ksh=home_ksh, agent_typeID=tid,
                                   employment_layer_status=emp, workplace_id=wp,
                                   workplace_settlement=workplace_city,
                                   workplace_teaor_code=teaor,
                                   home_lookup='FOUND' if home_ok else 'MISSING_OR_INVALID',
                                   commute_class=commute_class, type_review_flags=type_flags)
                    if agent_writer:
                        agent_writer.writerow(summary)
                    if len(sample) < SAMPLE_SIZE:
                        sample.append(summary)
                    else:
                        j = rng.randrange(total)
                        if j < SAMPLE_SIZE:
                            sample[j] = summary
                    if total % BATCH_SIZE == 0:
                        flush_workplaces(conn, work_buffer)
                    if total % PROGRESS_EVERY == 0:
                        print(f'  Feldolgozott orszagos agensek: {total:,}; '
                              f'egyezett dwellings cache: {home_lookup.cache_info().hits:,}')
        finally:
            if agent_gz:
                agent_gz.close()
        flush_workplaces(conn, work_buffer)
        if total == 0:
            raise ValueError('Ures orszagos agens fajl')

        # 01: minden telepules lakoi; bejovok csak ahol a cel KSH egyertelmuen feloldhato.
        incoming_ksh = Counter()
        incoming_from_other_ksh = Counter()
        incoming_cityonly = Counter()
        commute_rows = []
        for (home_ksh, city_key, city_raw), n in sorted(flow.items()):
            target_ksh, status = resolve_city(city_key,ksh_by_city)
            if status == 'UNIQUE_NAME_KSH_FROM_POIS':
                incoming_ksh[target_ksh] += n
                if target_ksh != home_ksh:
                    incoming_from_other_ksh[target_ksh] += n
            elif city_key:
                incoming_cityonly[city_key] += n
            commute_rows.append({
                'home_ksh':home_ksh, 'home_city_from_pois':city_by_ksh.get(home_ksh,''),
                'work_city_original':city_raw, 'work_city_normalized':city_key,
                'workplace_target_ksh_if_unique':target_ksh,
                'target_ksh_resolution':status, 'worker_count':n,
                'home_city_equals_target_name': ('YES' if normal(city_by_ksh.get(home_ksh,'')) == city_key
                                                 and city_key else 'NO_OR_UNKNOWN'),
            })
        write_csv(OUT/'03_home_to_work_commuting_flows.csv',
                  ['home_ksh','home_city_from_pois','work_city_original','work_city_normalized',
                   'workplace_target_ksh_if_unique','target_ksh_resolution','worker_count',
                   'home_city_equals_target_name'], commute_rows)
        poi_total_per_ksh = Counter()
        for (ksh, _typ), n in poi_by_ksh_type.items():
            poi_total_per_ksh[ksh] += n
        home_rows = []
        for ksh in sorted(per_home):
            rec = per_home[ksh]
            home_rows.append({
                'home_ksh':ksh, 'city_from_pois':city_by_ksh.get(ksh,''),
                'residents':rec['residents'], 'domestic_employed_residents':rec['domestic_employed'],
                'foreign_employed_residents':rec['foreign_employed'],
                'local_workers_by_name':rec['same_city_workers'],
                'outgoing_workers_by_name':rec['outgoing_workers'],
                'incoming_workers_exact_ksh':incoming_ksh[ksh],
                'incoming_workers_from_other_ksh':incoming_from_other_ksh[ksh],
                'uncertain_commuter_classification':rec['uncertain_commute'],
                'net_intercity_workforce_flow_estimate':incoming_from_other_ksh[ksh] - rec['outgoing_workers'],
                'poi_count':poi_total_per_ksh[ksh],
                'note':'INCOMING_UNDERCOUNT_POSSIBLE: city names ambiguous/Budapest not allocated to district',
            })
        write_csv(OUT/'01_settlement_residents_commuting.csv',
                  ['home_ksh','city_from_pois','residents','domestic_employed_residents',
                   'foreign_employed_residents','local_workers_by_name','outgoing_workers_by_name',
                   'incoming_workers_exact_ksh','incoming_workers_from_other_ksh',
                   'uncertain_commuter_classification',
                   'net_intercity_workforce_flow_estimate','poi_count','note'], home_rows)

        # 02: minden egyedi WP_* munkahely egyszer; ki mit jelentett munkakornek / telepulesnek.
        work_cols = ['workplace_id','workers','workplace_city','workplace_city_ksh_if_unique',
                     'city_resolution','teaor','conflicting_city_labels','conflicting_teaor_labels',
                     'physical_poi_relation']
        wp_count = conn.execute('SELECT COUNT(*) FROM workplaces').fetchone()[0]
        wp_conflict_city = conn.execute('SELECT COUNT(*) FROM workplaces WHERE city_conflict=1').fetchone()[0]
        wp_conflict_teaor = conn.execute('SELECT COUNT(*) FROM workplaces WHERE teaor_conflict=1').fetchone()[0]
        with (OUT/'02_national_workplace_inventory.csv').open('w', encoding='utf-8-sig', newline='') as f:
            w = csv.DictWriter(f, fieldnames=work_cols)
            w.writeheader()
            for wp_id,city_raw,city_key,teaor,n,cc,tc in conn.execute(
                'SELECT wp_id,city_raw,city_key,teaor,workers,city_conflict,teaor_conflict FROM workplaces ORDER BY wp_id'
            ):
                dest, status = resolve_city(city_key,ksh_by_city)
                w.writerow({'workplace_id':wp_id,'workers':n,'workplace_city':city_raw,
                            'workplace_city_ksh_if_unique':dest,'city_resolution':status,
                            'teaor':teaor,'conflicting_city_labels':cc,
                            'conflicting_teaor_labels':tc,
                            'physical_poi_relation':'NOT_ESTABLISHED'})

        # 04: a PanSim rutin altal kert tipusok / telepulesi POI-kinalat (NEM vegleges kiosztas)
        cov_rows = []
        for (ksh,tid,loc,label),n in sorted(coverage.items()):
            cov_rows.append({'home_ksh':ksh,'city_from_pois':city_by_ksh.get(ksh,''),
                             'agent_typeID':tid,'agent_type_name':agent_names[tid],
                             'required_location_type':loc, 'availability_status':label,
                             'local_compatible_poi_count':coverage_sizes[(ksh,tid,loc,label)],
                             'agents_with_this_requirement':n})
        write_csv(OUT/'04_national_required_type_coverage.csv',
                  ['home_ksh','city_from_pois','agent_typeID','agent_type_name',
                   'required_location_type','availability_status',
                   'local_compatible_poi_count','agents_with_this_requirement'],cov_rows)
        write_csv(OUT/'05_agent_data_review_flags.csv',
                  ['flag','agents_affected','first_example_agent_id'],
                  [{'flag':k,'agents_affected':v,'first_example_agent_id':first_flag_example[k]}
                   for k,v in flags.most_common()])
        write_csv(OUT/'06_poi_type_by_settlement.csv',
                  ['settlement_ksh_code','city_from_pois','pansim_type','poi_count'],
                  [{'settlement_ksh_code':ksh,'city_from_pois':city_by_ksh.get(ksh,''),
                    'pansim_type':t,'poi_count':n}
                   for (ksh,t),n in sorted(poi_by_ksh_type.items())])
        write_csv(OUT/'07_sample_agents.csv',agent_summary_cols,sample)
        write_csv(OUT/'08_ambiguous_destination_city_totals.csv',
                  ['work_city_normalized','domestic_workers_not_uniquely_ksh_resolved','reason'],
                  [{'work_city_normalized':city,'domestic_workers_not_uniquely_ksh_resolved':n,
                    'reason':resolve_city(city,ksh_by_city)[1]}
                   for city,n in incoming_cityonly.most_common()])

        n_dom = employment['EMP_DOM']
        report = [
            '29b - ORSZAGOS PanSim AGENS / POI / MUNKAHELY AUDIT (NEM HELYSZINKIOSZTAS)',
            f'Orszagos agenstortenet (feldolgozott sorok): {total}',
            f'Egyedi POI V1: {n_pois}',
            f'Otthoni KSH-k az agensekben: {len(distinct_home_ksh)}',
            f'Lakocella bemeneti fajlok: {len(files)}',
            f'Lakocella forrassor/egyedi ID/ellentmondasos ID/ures ID: {residence_stats}',
            f'Egyedi WP_* munkahelyazonositok: {wp_count}',
            f'Eltoro varosmegnevezesu WP ID-k: {wp_conflict_city}',
            f'Eltoro TEAOR-u WP ID-k: {wp_conflict_teaor}',
            f'Hazai dolgozo (EMP_DOM): {n_dom}',
            f'Kulfoldi dolgozo (EMP_FOREIGN): {employment["EMP_FOREIGN"]}',
            f'KSH-ra egyertelmuen feloldott hazai munkacel: {name_resolution["UNIQUE_NAME_KSH_FROM_POIS"]}',
            f'Nem egyertelmuen feloldott hazai munkacel: {n_dom - name_resolution["UNIQUE_NAME_KSH_FROM_POIS"]}',
            f'Hazai munkahelycel KSH-ra feloldva (helyi dolgozokkal egyutt): {sum(incoming_ksh.values())}',
            f'Mas telepulesrol bejaro dolgozok (feloldott KSH): {sum(incoming_from_other_ksh.values())}',
            '', 'AGENSTIPUSOK (23b-alapelvek az osszes agensre):',
            *[f'  {k}: {v}  {agent_names.get(k, "UNKNOWN")}' for k,v in sorted(types.items())],
            '', 'ELLENORZESI ZASZLOK:',
            *[f'  {k}: {v}' for k,v in flags.most_common()],
            '', 'FONTOS KORLATOK:',
            '- Minden orszagos agens feldolgozasra kerul, a korabbi 23b besorolast ujrafuttatjuk.',
            '- A helyszinlefedettseg az OTTHONI KSH teruleten beluli tipusok darabszama, nem tavolsagvizsgalat.',
            '- Az ingazasi cel a workplace_settlement neven alapul; Budapest keruletek es az azonos nevu telepulesek nem egyertelmuek.',
            '- A bejovok darabszama EZERT KSH szinten ALULBECSLES lehet; a 08-as fajl sorolja a feloldatlan varosokat.',
            '- A nettó ingazási egyenleg csak tájékoztató becslés, az eltérő célfeloldási pontosság miatt.',
            '- Az otthoni KSH-n belul nem elerheto iskola NEM bizonyitja, hogy nincs kozeli masik telepulesen.',
            '- A tanulok iskola-telepules szerinti bejarasahoz nincs explicit iskolaazonosito; azt kesobb kell modellezni.',
            '- A WP_* munkahelyazonosito nincs automatikusan fizikai POI-hoz rendelve.',
            '- A 29-es csak mohacsi jelolt-hozzarendeles volt; ez a 29b az orszagos minosegi/lefedettsegi alap.',
            '- A lekert location type lista a PanSim agentTypes_3.json / locationTypes.json konfiguraciobol jon.',
            '- A POI / ZIP helyszinek eredetije es az agens CSV nem modosul, nincs PanSim JSON generalas.',
            '- Az all-agents reszletes export alapbol ki van kapcsolva; WRITE_ALL_AGENTS_GZ=True kapcsoloval bekapcsolhato.',
        ]
        (OUT/'10_report_hu.txt').write_text('\n'.join(report)+'\n', encoding='utf-8')
        print('\n'.join(report[:16]))
        print('Kimenet:',OUT)
    finally:
        conn.close()
        if not KEEP_SQLITE and SQLITE_FILE.exists():
            SQLITE_FILE.unlink()


if __name__ == '__main__':
    main()
