# -*- coding: utf-8 -*-
"""33 – PanSim: országos ingázás validálása FÜGGETLEN 2022-es népszámlálási adatokkal.

Nem generál és nem módosít ágenst, munkahelyet vagy POI-t.
A 31-es szkript 144-es ágensadatból előállított, ellenőrzött összesítéseiből
indul ki, így nem kell újra beolvasni 9,6 millió ágenst.

Fő kimenetek: outputs/national_commuting_validation_33/
    01_national_summary_33.csv
    02_commuting_categories_33.csv
    03_county_commuting_33.csv
    04_county_od_33.csv
    05_settlement_review_33.csv
    06_census_2022_comparison_33.csv
    07_county_mapping_review_33.csv
    08_integrity_checks_33.csv
    09_report_hu_33.txt
    10_historical_county_matrix_comparison_33.csv (csak --historical-matrix esetén)

A független nemzeti referencia kerekített számokból származik:
  2022-es népszámlálás: 4,719 millió foglalkoztatott, ebből
  2,745 millió helyben lakik és dolgozik, 1,974 millió más településen.
  Forrás: Czirfusz Márton (2026), Területi Statisztika 66(4), 458. oldal,
  DOI: 10.15196/TS660402.
  https://www.ksh.hu/statszemle_archive/terstat/2026/2026_04/ts660402.pdf

FONTOS: a népszámlálás definíciói (pl. napi ingázás / változó munkahely /
külföldi foglalkoztatottak) és a szintetikus 144-es állomány foglalkoztatotti
státuszai nem teljesen azonosak. A referencia nem célérték vagy kvóta.
Budapest kerületeit a népszámlálási összehasonlításban egy településként kezeljük,
ám a kerületi KSH-kódokat az alapadatokban továbbra is megtartjuk.

Futtatás a projekt gyökeréből:
  python scripts/33_validate_national_commuting_against_census.py

Opcionális korábbi megyei ingázási mátrix:
  python scripts/33_validate_national_commuting_against_census.py \
      --historical-matrix data/processed/commuting_matrix.csv

Python >=3.9, standard library (NEM szükséges pandas).
"""
from __future__ import annotations

import argparse
import csv
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FLOW_FILE = ROOT / 'outputs/national_commuting_audit_31/03_home_work_flows_31.csv'
SETTLEMENT_FILE = ROOT / 'outputs/national_commuting_audit_31/02_commuting_by_ksh_31.csv'
TOTALS_FILE = ROOT / 'outputs/national_commuting_audit_31/01_national_core_totals_31.csv'
POI_FILE = ROOT / 'outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv'
OUTPUT_DIR = ROOT / 'outputs/national_commuting_validation_33'

# Millióra kerekített értékek, tehát nem népszámlálási mikroadat-pontosságúak.
CENSUS_2022_EMPLOYED = 4_719_000
CENSUS_2022_LOCAL = 2_745_000
CENSUS_2022_OTHER_SETTLEMENT = 1_974_000
CENSUS_SOURCE = 'Czirfusz 2026, Területi Statisztika 66(4), p.458, 2022 census'
CENSUS_URL = 'https://www.ksh.hu/statszemle_archive/terstat/2026/2026_04/ts660402.pdf'

COUNTIES = {
    'baranya': 'Baranya', 'bacs-kiskun': 'Bács-Kiskun',
    'bekes': 'Békés', 'borsod-abauj-zemplen': 'Borsod-Abaúj-Zemplén',
    'budapest': 'Budapest', 'csongrad-csanad': 'Csongrád-Csanád',
    'fejer': 'Fejér', 'gyor-moson-sopron': 'Győr-Moson-Sopron',
    'hajdu-bihar': 'Hajdú-Bihar', 'heves': 'Heves',
    'jasz-nagykun-szolnok': 'Jász-Nagykun-Szolnok',
    'komarom-esztergom': 'Komárom-Esztergom', 'nograd': 'Nógrád',
    'pest': 'Pest', 'somogy': 'Somogy',
    'szabolcs-szatmar-bereg': 'Szabolcs-Szatmár-Bereg',
    'tolna': 'Tolna', 'vas': 'Vas', 'veszprem': 'Veszprém', 'zala': 'Zala',
}


def normalize_county(value):
    s = str(value or '').casefold().strip().replace('–', '-').replace('—', '-')
    s = re.sub(r'\s+(vármegye|megye)\s*$', '', s)
    s = ''.join(ch for ch in unicodedata.normalize('NFD', s)
                if unicodedata.category(ch) != 'Mn')
    s = re.sub(r'\s+', ' ', s).strip()
    s = s.replace(' - ', '-').replace(' -', '-').replace('- ', '-')
    if s == 'csongrad':
        s = 'csongrad-csanad'
    if s in ('fovaros', 'budapest fovaros'):
        s = 'budapest'
    return COUNTIES.get(s, '')


def ksh(value):
    s = str(value or '').strip()
    if not s.isdigit():
        return ''
    return str(int(s))


def csv_iter(path, required):
    if not path.is_file():
        raise FileNotFoundError(f'Hiányzó bemeneti fájl: {path}')
    with path.open('r', encoding='utf-8-sig', newline='') as f:
        rdr = csv.DictReader(f)
        absent = set(required) - set(rdr.fieldnames or [])
        if absent:
            raise ValueError(f'{path} nem tartalmazza: {sorted(absent)}')
        yield from rdr


def write_csv(path, columns, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)


def pct(num, den):
    return round(100.0 * num / den, 4) if den else None


def load_totals(path):
    result = {}
    for r in csv_iter(path, ['metric', 'value']):
        result[r['metric']] = r['value'].strip()
    return result


def integer_metric(metrics, name):
    try:
        return int(metrics[name])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f'31-es főösszesítésben nem numerikus vagy hiányzó mutató: {name}')


def infer_counties_from_pois(path):
    """A V1 POI county mezője nem kanonikus; KSH-nként többségi megyét választunk.

    A 0-POI-s KSH-khoz NEM találunk ki megyét; azokat külön minőségjelzőbe tesszük.
    """
    votes = defaultdict(Counter)
    unrecognized = Counter()
    for row in csv_iter(path, ['settlement_ksh_code', 'county']):
        code = ksh(row['settlement_ksh_code'])
        if not code:
            continue
        county = normalize_county(row['county'])
        if county:
            votes[code][county] += 1
        else:
            unrecognized[row['county'].strip() or '<EMPTY>'] += 1

    mapping = {}
    review = []
    for code, count in votes.items():
        ordered = count.most_common()
        lead, lead_votes = ordered[0]
        total = sum(count.values())
        mapping[code] = lead
        if len(ordered) > 1:
            review.append({
                'ksh': code, 'selected_majority_county': lead,
                'majority_votes': lead_votes, 'total_normalized_votes': total,
                'other_counties_and_votes': '; '.join(f'{c}:{v}' for c,v in ordered[1:]),
                'majority_share_percent': pct(lead_votes, total),
                'note': 'V1 POI county inkonzisztencia; többségi választás csak statisztikai ellenőrzéshez',
            })
    for label, n in unrecognized.items():
        review.append({'ksh': '', 'selected_majority_county': '',
                       'majority_votes': 0, 'total_normalized_votes': n,
                       'other_counties_and_votes': label,
                       'majority_share_percent': '', 'note': 'Nem értelmezhető POI county érték'})
    return mapping, review


def load_settlements(path):
    records = {}
    needed = ['ksh', 'official_or_derived_city', 'residents',
              'domestic_employed_residents', 'foreign_employed_residents',
              'local_workers', 'outgoing_workers', 'incoming_workers', 'jobs_at_target']
    for r in csv_iter(path, needed):
        code = ksh(r['ksh'])
        if not code or code in records:
            raise ValueError(f'Érvénytelen/duplikált KSH a 31-es települési táblában: {code}')
        d = {'name':r['official_or_derived_city']}
        for field in needed[2:]:
            d[field] = int(r[field])
        records[code] = d
    return records


def load_flows(path, county_map):
    groups = Counter()
    county_od = Counter()
    per_home = Counter()
    per_work = Counter()
    unknown_pairs = Counter()
    rows_read = 0
    worker_count = 0
    for r in csv_iter(path, ['home_ksh', 'work_ksh', 'workers']):
        home, work = ksh(r['home_ksh']), ksh(r['work_ksh'])
        n = int(r['workers'])
        if not home or not work or n <= 0:
            raise ValueError(f'Érvénytelen OD sor: {r}')
        rows_read += 1
        worker_count += n
        per_home[home] += n
        per_work[work] += n
        hc, wc = county_map.get(home,''), county_map.get(work,'')
        if home == work:
            group = 'SAME_KSH'
        elif hc == wc == 'Budapest':
            group = 'BUDAPEST_OTHER_DISTRICT'
        elif not hc or not wc:
            group = 'UNKNOWN_COUNTY'
            unknown_pairs[(home, work, hc, wc)] += n
        elif hc == wc:
            group = 'SAME_COUNTY_OTHER_SETTLEMENT'
        else:
            group = 'OTHER_COUNTY'
        groups[group] += n
        if hc and wc:
            county_od[(hc,wc)] += n
    return groups, county_od, per_home, per_work, unknown_pairs, rows_read, worker_count


def read_historical_matrix(path):
    od = Counter()
    for r in csv_iter(path,['residence_county','workplace_county','count']):
        orig=normalize_county(r['residence_county'])
        dest=normalize_county(r['workplace_county'])
        if not orig or not dest:
            raise ValueError(f'Történeti mátrixban ismeretlen megye: {r}')
        od[(orig,dest)] += int(r['count'])
    return od


def historical_comparison(current, historical):
    """Különböző létszámú állományoknál megyén belüli CÉLMEGOSZLÁSOK.

    Nem 'független' népszámlálási összevetés: a régi pipeline is ebből
    a mátrixból sorsolhatott. Legfeljebb a megyei mintázat megőrzését méri.
    """
    here=Counter(); there=Counter()
    for (origin, target), n in current.items(): here[origin]+=n
    for (origin, target), n in historical.items(): there[origin]+=n
    rows=[]
    for orig in sorted(set(here)|set(there)):
        for dest in sorted(COUNTIES.values()):
            a=current.get((orig,dest),0)
            b=historical.get((orig,dest),0)
            pa=(a/here[orig]) if here[orig] else 0
            pb=(b/there[orig]) if there[orig] else 0
            rows.append({'home_county':orig,'work_county':dest,
                         'model_workers':a,'historical_matrix_count':b,
                         'model_share_of_home_county_pct':round(pa*100,4),
                         'historical_share_of_home_county_pct':round(pb*100,4),
                         'difference_percentage_points':round((pa-pb)*100,4),
                         'note':'Korábbi megyei OD inputhoz viszonyít; nem független külső adat'})
    return rows


def main():
    p=argparse.ArgumentParser(description='PanSim 33: független országos ingázási validáció')
    p.add_argument('--flows',type=Path,default=FLOW_FILE)
    p.add_argument('--settlements',type=Path,default=SETTLEMENT_FILE)
    p.add_argument('--totals',type=Path,default=TOTALS_FILE)
    p.add_argument('--pois',type=Path,default=POI_FILE)
    p.add_argument('--out',type=Path,default=OUTPUT_DIR)
    p.add_argument('--historical-matrix',type=Path,default=None,
                   help='Opcionális KORÁBBI residence_county/workplace_county/count OD tábla')
    p.add_argument('--review-min-workers',type=int,default=1000)
    args=p.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)

    totals=load_totals(args.totals)
    domestic=integer_metric(totals,'domestic_employed_agents')
    foreign=integer_metric(totals,'foreign_employed_agents')
    all_agents=integer_metric(totals,'agent_rows_total')
    occupied=integer_metric(totals,'occupied_dwelling_ids_in_144')
    workplaces=integer_metric(totals,'unique_workplaces_29f')
    poi_count=integer_metric(totals,'poi_v1_total')

    print('POI-k alapján megye–KSH index...')
    ksh_counties, mapping_review=infer_counties_from_pois(args.pois)
    print('31-es települési és OD adatok...')
    settlements=load_settlements(args.settlements)
    (groups,county_od,per_home,per_work,unknown_pairs,
     row_count,flow_total)=load_flows(args.flows,ksh_counties)

    strict_local=groups['SAME_KSH']
    bp_interdistrict=groups['BUDAPEST_OTHER_DISTRICT']
    true_local=strict_local+bp_interdistrict
    outbound=domestic-true_local
    classified=sum(groups.values())
    census_local_pct=pct(CENSUS_2022_LOCAL,CENSUS_2022_EMPLOYED)
    synthetic_local_pct=pct(true_local,domestic)
    missing_county=sum(unknown_pairs.values())

    core=[
       ('all_agents_144',all_agents,'31 / 144'),
       ('domestic_workers_144',domestic,'31 / 144'),
       ('foreign_workers_144',foreign,'31 / 144'),
       ('all_employed_144',domestic+foreign,'31 / 144'),
       ('unique_lived_in_ksh_144',integer_metric(totals,'home_ksh_units_with_agents'),'31 / 144'),
       ('occupied_dwelling_ids_144',occupied,'31 / 144 (not canonical housing stock)'),
       ('synthetic_workplaces',workplaces,'31 / 29f'),
       ('poi_v1',poi_count,'31 / V1'),
       ('county_map_ksh_count',len(ksh_counties),'V1 POI-majority county mapping'),
       ('od_rows_31',row_count,'31 / 144 derived flows'),
       ('workers_in_od',flow_total,'31 / 144 derived flows'),
       ('strict_local_same_ksh',strict_local,'31 OD'),
       ('budapest_cross_district_workers',bp_interdistrict,'31 OD'),
       ('local_same_municipality_bp_merged',true_local,'31 OD derived'),
       ('different_municipality_bp_merged',outbound,'31 OD derived'),
       ('unclassified_county_workers',missing_county,'V1 county mapping limitation'),
       ('local_share_same_ksh_pct',pct(strict_local,domestic),'31 OD'),
       ('local_share_bp_merged_pct',synthetic_local_pct,'31 OD derived'),
       ('census_2022_local_pct_approx',census_local_pct,CENSUS_SOURCE),
       ('difference_census_minus_model_pp_approx',round(census_local_pct-synthetic_local_pct,4),'Definition differences; not a calibration target'),
    ]
    write_csv(args.out/'01_national_summary_33.csv', ['metric','value','source'],
              [dict(metric=m,value=v,source=s) for m,v,s in core])

    categories=[
      ('SAME_KSH','Ugyanaz a KSH-terület, Budapest esetében ugyanaz a kerület'),
      ('BUDAPEST_OTHER_DISTRICT','Budapest másik kerületében dolgozik'),
      ('SAME_COUNTY_OTHER_SETTLEMENT','Ugyanaz a megye, másik település'),
      ('OTHER_COUNTY','Más megye/főváros'),
      ('UNKNOWN_COUNTY','Hiányzó vagy bizonytalan megye megfeleltetés'),
    ]
    write_csv(args.out/'02_commuting_categories_33.csv',
              ['category','explanation','workers','share_of_domestic_pct'],
              [dict(category=k,explanation=label,workers=groups[k],
                    share_of_domestic_pct=pct(groups[k],domestic)) for k,label in categories])

    county_resident=Counter(); county_domestic=Counter();county_foreign=Counter()
    settlement_review=[]
    uncovered=Counter()
    for code,rec in settlements.items():
        co=ksh_counties.get(code,'')
        if co:
            county_resident[co]+=rec['residents']
            county_domestic[co]+=rec['domestic_employed_residents']
            county_foreign[co]+=rec['foreign_employed_residents']
        else:
            uncovered[code]=rec['domestic_employed_residents']
        n=rec['domestic_employed_residents']
        if n>=args.review_min_workers and (rec['local_workers']==0 or (rec['local_workers']/n)<0.03):
            settlement_review.append({
                'ksh':code,'city':rec['name'],'county_from_poi':co or 'UNKNOWN',
                'domestic_employed_residents':n,
                'same_ksh_local_workers':rec['local_workers'],
                'same_ksh_local_share_pct':pct(rec['local_workers'],n),
                'jobs_at_target':rec['jobs_at_target'],
                'incoming_workers':rec['incoming_workers'],
                'outgoing_workers':rec['outgoing_workers'],
                'review_reason':'LOW_LOCAL_SHARE_UNDER_3PCT',
            })
    settlement_review.sort(key=lambda r:(r['same_ksh_local_share_pct'], -r['domestic_employed_residents']))
    write_csv(args.out/'05_settlement_review_33.csv',
              ['ksh','city','county_from_poi','domestic_employed_residents',
               'same_ksh_local_workers','same_ksh_local_share_pct',
               'jobs_at_target','incoming_workers','outgoing_workers','review_reason'],settlement_review)

    county_in=Counter();county_out=Counter(); county_same=Counter()
    for (a,b),n in county_od.items():
        county_in[b]+=n
        county_out[a]+=n
        if a==b:county_same[a]+=n
    county_rows=[]
    for name in sorted(COUNTIES.values()):
        home_total=county_out[name]
        work_total=county_in[name]
        within=county_same[name]
        county_rows.append(dict(county=name,residents=county_resident[name],
           domestic_employed_residents=county_domestic[name],
           foreign_employed_residents=county_foreign[name],
           workers_with_known_county=home_total,
           workers_within_same_county=within,
           workers_to_other_county=home_total-within,
           incoming_from_other_county=work_total-within,
           jobs_in_county_known=work_total,
           same_county_share_pct=pct(within,home_total),
           net_jobs_minus_resident_workers=work_total-home_total))
    write_csv(args.out/'03_county_commuting_33.csv',
              ['county','residents','domestic_employed_residents','foreign_employed_residents',
               'workers_with_known_county','workers_within_same_county',
               'workers_to_other_county','incoming_from_other_county','jobs_in_county_known',
               'same_county_share_pct','net_jobs_minus_resident_workers'],county_rows)
    write_csv(args.out/'04_county_od_33.csv',
              ['home_county','work_county','workers','share_of_known_home_county_pct'],
              [dict(home_county=a,work_county=b,workers=n,
                    share_of_known_home_county_pct=pct(n,county_out[a]))
               for (a,b),n in sorted(county_od.items(),key=lambda x:(x[0][0],-x[1]))])

    comparison=[
        ('employed','Összes foglalkoztatott: külföldiek a modellben külön',
         domestic+foreign,CENSUS_2022_EMPLOYED,'NOT_SAME_DEFINITION'),
        ('local_workers','Helyben dolgozó: Budapest egy település',
         true_local,CENSUS_2022_LOCAL,'COMPARABLE_APPROX_NOT_IDENTICAL'),
        ('other_settlement','Eltérő településen dolgozó: Budapest összevonva',
         outbound,CENSUS_2022_OTHER_SETTLEMENT,'COMPARABLE_APPROX_NOT_IDENTICAL'),
        ('local_share_pct','Helyben dolgozók aránya: modellben belföldi nevező',
         synthetic_local_pct,census_local_pct,'DENOMINATORS_DIFFER'),
    ]
    write_csv(args.out/'06_census_2022_comparison_33.csv',
        ['metric','interpretation','synthetic_144','census_2022_approx',
         'difference_synthetic_minus_reference','comparability','source_url'],
        [dict(metric=m,interpretation=label,synthetic_144=a,census_2022_approx=b,
              difference_synthetic_minus_reference=round(a-b,4),
              comparability=note,source_url=CENSUS_URL)
         for m,label,a,b,note in comparison])

    for code,n in uncovered.items():
        mapping_review.append(dict(ksh=code,selected_majority_county='',majority_votes=0,
             total_normalized_votes=0,other_counties_and_votes='',majority_share_percent='',
             note=f'KSH megvan a 31-ben, de hiányzik a POI-alapú megyeindexből; lakó belföldi dolgozó: {n}'))
    mapping_review.extend(dict(ksh=f'{a}->{b}',selected_majority_county=f'{x}->{y}',
          majority_votes=n,total_normalized_votes='',other_counties_and_votes='',
          majority_share_percent='',note='Nem besorolható OD megye szerint')
          for (a,b,x,y),n in unknown_pairs.most_common(150))
    write_csv(args.out/'07_county_mapping_review_33.csv',
        ['ksh','selected_majority_county','majority_votes','total_normalized_votes',
         'other_counties_and_votes','majority_share_percent','note'],mapping_review)

    checks=[]
    def check(name,actual,expected,explanation):
        checks.append(dict(check=name,result='OK' if actual==expected else 'FAIL',
                           actual=actual,expected=expected,note=explanation))
    check('31_OD_workers_equals_144_domestic',flow_total,domestic,
          'Az OD-ból számolt dolgozók egyeznek a 144 belföldi dolgozóival')
    check('OD_groups_partition',classified,domestic,
          'Az 5 kategória pontosan felosztja a belföldi dolgozókat')
    check('31_local_same_KSH_unchanged',strict_local,integer_metric(totals,'same_home_work_ksh'),
          'Nem változik a 31-ben számolt helyi arány')
    check('31_home_counts_complete',sum(per_home.values()),domestic,
          'Minden belföldi dolgozónak van lakó-KSH-ja')
    check('31_work_counts_complete',sum(per_work.values()),domestic,
          'Minden belföldi dolgozónak van cél-KSH-ja')
    check('31_settlement_counts_complete',sum(r['domestic_employed_residents'] for r in settlements.values()),
          domestic,'31-es települési összesítő = 31-es ágensszám')
    check('county_and_unknown_groups_complete',sum(county_od.values())+missing_county,domestic,
          'Megyeileg besorolható + ismeretlen = minden dolgozó')
    check('31_dwelling_ID_conflicts',integer_metric(totals,'dwelling_id_home_ksh_conflicts_in_144'),0,
          'Korábbi 144-es integrity teszt, nem ismételt ágensszintű ellenőrzés')
    write_csv(args.out/'08_integrity_checks_33.csv',
              ['check','result','actual','expected','note'],checks)

    historical_note='Nem lett korábbi megyei ingázási mátrix megadva.'
    if args.historical_matrix is not None:
        hist=read_historical_matrix(args.historical_matrix)
        hrows=historical_comparison(county_od,hist)
        write_csv(args.out/'10_historical_county_matrix_comparison_33.csv',
              ['home_county','work_county','model_workers','historical_matrix_count',
               'model_share_of_home_county_pct','historical_share_of_home_county_pct',
               'difference_percentage_points','note'],hrows)
        historical_note=(f'Korábbi megyei ingázási mátrix: {args.historical_matrix}\n'
                         'FONTOS: ez a tavaszi/korábbi bemenet, nem külső független referencia;'
                         ' eltérő generálási fázis lehet.')

    any_fail=any(r['result']=='FAIL' for r in checks)
    report=[
        '33 - ORSZÁGOS INGÁZÁS VALIDÁLÁSA: 2022 NÉPSZÁMLÁLÁS + MEGYEI O-D',
        'NINCS ÚJRAGENERÁLÁS. NINCS POI-KIOSZTÁS. 144-ES ALAPFORRÁS NEM MÓDOSUL.',
        '', 'A 31-ES, 144-BŐL SZÁRMAZÓ FŐÖSSZEGEK',
        f'Ágensek: {all_agents:,}; lakott KSH-területek: {integer_metric(totals,"home_ksh_units_with_agents"):,}',
        f'Hivatkozott egyedi lakások: {occupied:,} (NEM teljes országos lakásállomány)',
        f'Szintetikus munkahelyek: {workplaces:,}; POI V1: {poi_count:,}',
        f'Belföldi dolgozók: {domestic:,}; külföldön dolgozók: {foreign:,}',
        '', 'INGÁZÁSI KATEGÓRIÁK',
    ]
    for category,label in categories:
        report.append(f'{label}: {groups[category]:,} ({pct(groups[category],domestic):.2f}%)')
    report.extend([
        '', f'Szigorúan azonos KSH: {strict_local:,} ({pct(strict_local,domestic):.2f}%)',
        f'Budapest kerületei egy településként: {true_local:,} ({synthetic_local_pct:.2f}%)',
        f'2022-es népszámlálási országos helyben dolgozás: ~{census_local_pct:.2f}%',
        f'Különbség: {synthetic_local_pct-census_local_pct:+.2f} százalékpont (NEM egzakt összevetés)',
        f'Nem besorolható megyepárban lévő dolgozók: {missing_county:,}',
        f'A legalább {args.review_min_workers:,} dolgozós és <3%-os helyi arányú KSH-k: {len(settlement_review):,}',
        f'V1 POI megyeindexből hiányzó lakott KSH-k: {len(uncovered):,}',
        '', 'MÓDSZERTANI KORLÁTOK',
        'A KSH 2022 népszámlálási számok millióra kerekített független országos mutatók.',
        'A modell domestic munkahely-kiosztást kezel, a külföldi dolgozók külön státuszúak.',
        'A szimulált workplace settlement nem garantált tényleges napi közlekedést.',
        'A megye a POI V1 county mezőjének normalizált, többségi KSH-azonosítójából jön.',
        'A 0-POI-s KSH-k megyei besorolása nem tippelhető; külön jelölést kap.',
        'Nem használunk fizikai távolságot vagy menetidőt. A területi átsorolás csak audit.',
        'A tavaszi megyei ingázási mátrix nem független validációs forrás.',
        '', 'TÖRTÉNETI MÁTRIX',historical_note,
        '', 'FÜGGETLEN FORRÁS',CENSUS_SOURCE,CENSUS_URL,
        '', 'INTEGRITÁSELLENŐRZÉSEK: ' + ('VAN FAIL – vizsgálni kell!' if any_fail else 'minden OK'),
    ])
    (args.out/'09_report_hu_33.txt').write_text('\n'.join(report)+'\n',encoding='utf-8')
    print('\n'.join(report[:21])); print('Kimenet:',args.out)
    if any_fail:
        raise RuntimeError('A 33-as integritásellenőrzések közt FAIL van. Részletek: 08_integrity_checks_33.csv')


if __name__ == '__main__':
    main()
