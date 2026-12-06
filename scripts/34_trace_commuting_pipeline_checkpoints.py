# -*- coding: utf-8 -*-
"""34 – PanSim ingázási pipeline: előző kimenetek célzott visszaellenőrzése.

Kizárólag olvas! Semelyik ágenst, munkahelyet, POI-t nem írja át.

Ajánlott sorrend:
  python scripts/34_trace_commuting_pipeline_checkpoints.py --inventory
  python scripts/34_trace_commuting_pipeline_checkpoints.py --stage 99
  # Ha a 99-es és 144-es eltér: --stage 116, különben: --stage old.
  # Opcionális, ha a 31-es összesítés helyett a 144-et is közvetlenül ellenőriznéd:
  python scripts/34_trace_commuting_pipeline_checkpoints.py --stage 144

Az --stage old csak akkor számol települési arányt, ha az eredeti
worker fájlban van megbízható lakó-KSH oszlop. Nem találgatunk a nevekből.
A 90/95 csak előzetes státuszokat tartalmaz, nem kész belföldi munkahelyet.

Python 3.9+, csak standard library. A nagy ágenstáblákat soronként olvassa.
A WP->KSH index (kb. 929 ezer munkahely) egyszer kerül a memóriába.
"""
from __future__ import annotations
import argparse
import csv
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'outputs' / 'commuting_pipeline_trace_34'
MAPPING = ROOT / 'outputs/national_city_ksh_validation_29f/02_workplace_ksh_mapping_29f.csv'
BUDAPEST = ROOT / 'outputs/national_poi_readiness_29c/08_budapest_district_ksh_index_29c.csv'
BASELINE = ROOT / 'outputs/national_commuting_audit_31/01_national_core_totals_31.csv'
BASELINE_33 = ROOT / 'outputs/national_commuting_validation_33/01_national_summary_33.csv'

STAGES = {
    'old': [ROOT / 'data/raw_reference/agents_with_workplaces.csv'],
    '64': [ROOT / 'outputs/agent_attribute_generation/64_agents_with_activity_education_activity_calibrated.csv'],
    '90': [ROOT / 'outputs/agent_attribute_generation/foreign_workplace_assignment/90_agents_with_foreign_domestic_workplace_status.csv'],
    '95': [ROOT / 'outputs/agent_attribute_generation/foreign_workplace_assignment/95_agents_with_compact_foreign_domestic_workplace_status.csv'],
    '99': [ROOT / 'outputs/agent_attribute_generation/domestic_workplace_assignment/99_agents_with_domestic_workplaces_no_na_placeholders.csv',
           ROOT / 'outputs/agent_attribute_generation/domestic_workplace_assignment/99_agents_with_domestic_workplaces.csv'],
    '116': [ROOT / 'outputs/agent_attribute_generation/school_attendance_assignment/116_agents_with_school_attendance.csv'],
    '144': [ROOT / 'data/raw_agents/144_agents_with_refined_health_status.csv',
            ROOT / 'outputs/agent_attribute_generation/health_status_assignment/144_agents_with_refined_health_status.csv'],
}

NO_WP = {'', 'NAPP', 'NA', 'NO_WORK', 'NO_WORKPLACE', 'FOREIGN', 'FOREIGN_WORKPLACE', 'PENDING_DOM', 'PENDING_DOMESTIC_WORKPLACE'}
DOM_STATUS = {'EMP_DOM'}
FOREIGN_STATUS = {'EMP_FOREIGN'}
COUNTY_KEYS = ('county_name', 'county', 'residence_county')
HOME_KSH_KEYS = ('settlement_ksh_code', 'home_ksh', 'residence_ksh_code', 'residence_settlement_ksh_code')


def csv_reader(path):
    with path.open('r', encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError('Üres vagy hibás CSV: ' + str(path))
        yield from reader


def header(path):
    with path.open('r', encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f).fieldnames or [])


def choose(paths):
    return next((p for p in paths if p.is_file()), None)


def col(fields, options):
    return next((x for x in options if x in fields), None)


def clean_ksh(s):
    s = str(s or '').strip()
    return str(int(s)) if s.isdigit() else ''


def city_is_budapest(ksh, bp_codes):
    return bool(ksh) and ksh in bp_codes


def normalize_county(s):
    t = str(s or '').lower().strip()
    t = t.replace(' vármegye', '').replace(' megye', '')
    t = ''.join(c for c in unicodedata.normalize('NFD',t)
                if unicodedata.category(c) != 'Mn')
    return 'budapest' if t in {'fovaros','budapest fovaros'} else t


def save_csv(path, columns, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def inventory():
    rows = []
    for stage, choices in STAGES.items():
        p = choose(choices)
        h = header(p) if p else []
        rows.append({
            'stage': stage, 'file_exists': int(p is not None), 'file_path': str(p or choices[0]),
            'size_gib': round(p.stat().st_size / 1024**3, 3) if p else '',
            'has_home_ksh': int(bool(col(h, HOME_KSH_KEYS))),
            'has_home_county': int(bool(col(h, COUNTY_KEYS))),
            'has_employment_status': int('employment_layer_status' in h),
            'has_workplace_id': int('workplace_id' in h),
            'has_workplace_county': int('workplace_county' in h),
            'has_old_worker_assignment_method': int('domestic_worker_assignment_method' in h),
            'has_old_worker_fallback': int('old_worker_fallback_level' in h or 'fallback_level' in h),
            'city_ratio_comparable': int(bool(col(h, HOME_KSH_KEYS)) and 'workplace_id' in h and stage in ('old','99','116','144')),
            'note': 'Még nincs kész domestic munkahely-kiosztás' if stage in ('64','90','95') else 'Lehetséges ingázási ellenőrző pont',
        })
    save_csv(OUT / '01_checkpoint_inventory_34.csv', list(rows[0]), rows)
    print('\nCheckpoint leltár:')
    for r in rows:
        print(f"{r['stage']:>4}: {'MEGVAN' if r['file_exists'] else 'HIÁNYZIK'} | saját KSH={r['has_home_ksh']} | munkahely={r['has_workplace_id']} | {r['file_path']}")
    print('\nLeltár:', OUT / '01_checkpoint_inventory_34.csv')
    return rows


def load_mapping():
    if not MAPPING.is_file():
        raise FileNotFoundError(f'Munkahely->KSH index hiányzik: {MAPPING}')
    wp = {}
    conflicts = 0
    for r in csv_reader(MAPPING):
        wid = (r.get('workplace_id') or '').strip()
        ksh = clean_ksh(r.get('ksh_29f'))
        if not wid or not ksh:
            continue
        if wid in wp and wp[wid] != ksh:
            conflicts += 1
        wp[wid] = ksh
    if conflicts:
        raise ValueError(f'Ütköző munkahely-KSH hozzárendelések: {conflicts}')
    return wp


def load_bp():
    if not BUDAPEST.is_file():
        raise FileNotFoundError('A 29c-s Budapest kerület-KSH táblát nem találom: ' + str(BUDAPEST))
    codes = set()
    for r in csv_reader(BUDAPEST):
        code = clean_ksh(r.get('ksh_if_unambiguous'))
        if code:
            codes.add(code)
    if len(codes) != 23:
        raise ValueError(f'Budapest kerületekből {len(codes)} kódot kaptam, 23 helyett!')
    return codes


def load_baseline():
    if not BASELINE.is_file():
        return {}
    result = {}
    for r in csv_reader(BASELINE):
        try: result[r.get('metric','')] = int(r.get('value',''))
        except (ValueError, TypeError): pass
    return result


def profile_stage(stage, wp, bp):
    path = choose(STAGES[stage])
    if path is None:
        raise FileNotFoundError('Nem található a ' + stage + '-es checkpoint: ' + str(STAGES[stage]))
    h = header(path)
    has_status = 'employment_layer_status' in h
    hcol = col(h, HOME_KSH_KEYS)
    hc_col = col(h, COUNTY_KEYS)
    fc = 'workplace_county' if 'workplace_county' in h else None
    if 'workplace_id' not in h:
        raise ValueError(f'{stage}: nincs workplace_id oszlop, csak a leltár számítható.')
    if not has_status and stage != 'old':
        raise ValueError(f'{stage}: hiányzik employment_layer_status, nem tudjuk eldönteni a domestic státuszt.')
    stage_counts = Counter()
    category_counts = defaultdict(Counter)
    home_counts = defaultdict(Counter)
    for i, row in enumerate(csv_reader(path), 1):
        stage_counts['all_rows'] += 1
        status = (row.get('employment_layer_status') or '').strip().upper()
        wid = (row.get('workplace_id') or '').strip()
        if stage == 'old':
            domestic = wid.upper() not in NO_WP
            foreign = False
        else:
            domestic = status in DOM_STATUS
            foreign = status in FOREIGN_STATUS
        if foreign:
            stage_counts['foreign'] += 1
        if not domestic:
            if not foreign: stage_counts['other'] += 1
            continue
        stage_counts['domestic'] += 1
        method = (row.get('domestic_worker_assignment_method') or row.get('workplace_assignment_source') or 'UNKNOWN').strip().upper()
        if stage == 'old': method = 'OLD_SOURCE'
        fallback = (row.get('old_worker_fallback_level') or row.get('fallback_level') or 'UNKNOWN').strip()
        groups = [('all', 'ALL'), ('assignment_method', method), ('old_fallback', fallback)]
        if wid.upper() in NO_WP:
            stage_counts['domestic_bad_workplace_id'] += 1
            for k in groups: category_counts[k]['domestic'] += 1
            continue
        wk = wp.get(wid, '')
        hk = clean_ksh(row.get(hcol)) if hcol else ''
        hc = normalize_county(row.get(hc_col)) if hc_col else ''
        wc = normalize_county(row.get(fc)) if fc else ''
        old_hc = normalize_county(row.get('old_worker_residence_county')) if 'old_worker_residence_county' in h else ''
        if not wk: stage_counts['workplace_not_mapped'] += 1
        if not hk: stage_counts['home_ksh_missing_or_not_available'] += 1
        for group in groups:
            d = category_counts[group]
            d['domestic'] += 1
            if wk and hk:
                d['valid_ksh_pair'] += 1
                if wk == hk:
                    d['same_ksh'] += 1
                elif city_is_budapest(wk, bp) and city_is_budapest(hk, bp):
                    d['budapest_other_district'] += 1
                else:
                    d['different_municipality'] += 1
            if hc and old_hc and old_hc not in {'napp','na','none'}:
                d['old_worker_residence_county_known'] += 1
                if hc != old_hc: d['agent_vs_old_worker_residence_county_changed'] += 1
            if hc and wc and hc not in {'napp','na','none'} and wc not in {'napp','na','none'}:
                d['valid_county_pair'] += 1
                if hc == wc: d['same_county'] += 1
                else: d['other_county'] += 1
        if wk and hk:
            d = home_counts[hk]
            d['workers'] += 1
            if wk == hk or (wk in bp and hk in bp):
                d['local_bp_merged'] += 1
        if i % 1_000_000 == 0:
            print(f'  {stage}: {i:,} sor feldolgozva')
    # Clear KSH comparability: no implicit zero when home KSH is absent.
    p = category_counts[('all','ALL')]
    valid = p['valid_ksh_pair']
    local_bp = p['same_ksh'] + p['budapest_other_district']
    valid_county = p['valid_county_pair']
    stats = {
        'stage': stage, 'file_path': str(path), **stage_counts,
        'has_home_ksh_field': int(hcol is not None),
        'home_ksh_column': hcol or '',
        'has_home_county_field': int(hc_col is not None),
        'valid_ksh_pairs': valid,
        'same_ksh': p['same_ksh'],
        'budapest_cross_district': p['budapest_other_district'],
        'same_municipality_bp_merged': local_bp,
        'local_share_bp_merged_pct': round(100*local_bp/valid,4) if valid else '',
        'local_share_strict_ksh_pct': round(100*p['same_ksh']/valid,4) if valid else '',
        'valid_county_pairs': valid_county,
        'old_worker_residence_county_known': p['old_worker_residence_county_known'],
        'agent_vs_old_worker_residence_county_changed': p['agent_vs_old_worker_residence_county_changed'],
        'same_county': p['same_county'],
        'same_county_share_pct': round(100*p['same_county']/valid_county,4) if valid_county else '',
    }
    save_csv(OUT / f'02_stage_summary_{stage}_34.csv',list(stats),[stats])
    methods = []
    for (kind,key),v in sorted(category_counts.items(),key=lambda x:(x[0][0],-x[1]['domestic'],x[0][1])):
        row = {'stage':stage,'group':kind,'category':key,**v}
        row['local_share_bp_merged_pct'] = round(100*(v['same_ksh']+v['budapest_other_district'])/v['valid_ksh_pair'],4) if v['valid_ksh_pair'] else ''
        row['same_county_share_pct'] = round(100*v['same_county']/v['valid_county_pair'],4) if v['valid_county_pair'] else ''
        methods.append(row)
    method_columns=['stage','group','category','domestic','valid_ksh_pair','same_ksh','budapest_other_district','different_municipality','valid_county_pair','same_county','other_county','old_worker_residence_county_known','agent_vs_old_worker_residence_county_changed','local_share_bp_merged_pct','same_county_share_pct']
    save_csv(OUT/f'03_assignment_method_breakdown_{stage}_34.csv',method_columns,methods)
    home_rows=[]
    for k,v in home_counts.items():
        home_rows.append({'home_ksh':k,'workers':v['workers'],'local_bp_merged':v['local_bp_merged'],
            'local_share_pct':round(100*v['local_bp_merged']/v['workers'],4)})
    home_rows.sort(key=lambda x:-x['workers'])
    save_csv(OUT/f'04_home_ksh_summary_{stage}_34.csv',['home_ksh','workers','local_bp_merged','local_share_pct'],home_rows)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory',action='store_true',help='Csak létező korábbi kimenetek és oszlopok leltára.')
    parser.add_argument('--stage', choices=['old','99','116','144'],help='Egyetlen checkpoint teljes ingázási profilja.')
    args=parser.parse_args()
    OUT.mkdir(parents=True,exist_ok=True)
    inventory()
    if args.inventory or args.stage is None:
        print('\nKövetkező javasolt lépés: python scripts/34_trace_commuting_pipeline_checkpoints.py --stage 99')
        return
    wp=load_mapping()
    bp=load_bp()
    print(f'WP->KSH: {len(wp):,}; Budapest KSH: {len(bp)}')
    stats=profile_stage(args.stage,wp,bp)
    print('\nCheckpoint eredmény:')
    for key,value in stats.items():
        if key!='file_path': print(f'  {key}: {value}')
    baseline=load_baseline()
    if baseline:
        print('\n144/31 referencia (a 144-es újraolvasása nélkül):')
        keys=['agent_rows_total','domestic_employed_agents','foreign_employed_agents','same_home_work_ksh']
        for k in keys: print('  ',k,baseline.get(k,'n/a'))
        ref = {}
        if BASELINE_33.is_file():
            for row in csv_reader(BASELINE_33):
                try: ref[row.get('metric','')] = float(row.get('value',''))
                except (ValueError,TypeError): pass
        bp_local_ref = ref.get('local_same_municipality_bp_merged')
        if bp_local_ref is not None and stats['valid_ksh_pairs']:
            ref_workers = baseline.get('domestic_employed_agents',0)
            p_ref = 100*bp_local_ref/ref_workers if ref_workers else None
            if p_ref is not None:
                print(f'  Budapestet összevont referenciaarány: {p_ref:.4f}%')
                print(f'  Aktuális ({args.stage}) arány: {stats["local_share_bp_merged_pct"]}%')
                print(f'  Aránykülönbség: {stats["local_share_bp_merged_pct"]-p_ref:+.4f} százalékpont')
                comparisons = [
                    {'metric':'all_rows','stage_value':stats['all_rows'],'reference_144':baseline.get('agent_rows_total'),'difference':stats['all_rows']-baseline.get('agent_rows_total',0)},
                    {'metric':'domestic','stage_value':stats['domestic'],'reference_144':ref_workers,'difference':stats['domestic']-ref_workers},
                    {'metric':'same_municipality_bp_merged','stage_value':stats['same_municipality_bp_merged'],'reference_144':int(bp_local_ref),'difference':stats['same_municipality_bp_merged']-int(bp_local_ref)},
                    {'metric':'local_share_bp_merged_pct','stage_value':stats['local_share_bp_merged_pct'],'reference_144':round(p_ref,4),'difference':round(stats['local_share_bp_merged_pct']-p_ref,4)},
                ]
                save_csv(OUT/f'05_comparison_to_144_{args.stage}_34.csv',list(comparisons[0]),comparisons)
        if stats['valid_ksh_pairs'] != stats['domestic']:
            print('  FIGYELEM: nincs minden belföldi dolgozóhoz KSH-pár; a helyi arány csak a feloldott párokra vonatkozik.')
        if args.stage == '99':
            print('  KÖVETKEZŐ: ha a 99-es és 144-es arány/eloszlás megegyezik, vizsgáld a régi worker forrást (--stage old).')
            print('  Ha eltérnek, először a 116-os checkpointot ellenőrizzük (--stage 116).')
    print('\nKimenetek:', OUT)

if __name__=='__main__':main()
