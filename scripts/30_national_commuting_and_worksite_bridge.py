# -*- coding: utf-8 -*-
"""30 – Orszagos ingazasi forrasellenorzes es munkahely -> POI-hid (NEM vegleges kiosztas).

A teljes 144-es agensallomanyt egyszer, folyamatosan olvassa. Nem modositja az
agensforrast, a 29f-es WP-tablakat vagy a 28-as POI V1-et.

BEMENET:
  data/raw_agents/144_agents_with_refined_health_status.csv
  outputs/national_city_ksh_validation_29f/02_workplace_ksh_mapping_29f.csv
  outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv

FONTOS: 29f WP-azonositokhoz nincsenek vallalati cimek/epulet-azonositok. Igy
TEAOR + azonos KSH alapjan NEM allithato bizonyitott POI-azonossag. Az itt
kiirt POI-koordinatak KIZAROLAG terbeni proxik/jeloltek, NEM biztos munkahelyek.
A 'provisional_worksite_id' kulon azonositot kap, hogy az OSM / ZIP fizikai
helyszinazonositojat veletlenul se keverjuk egy szintetikus munkahelyevel.

FUTTATAS:
  python scripts/30_national_commuting_and_worksite_bridge.py
  python scripts/30_national_commuting_and_worksite_bridge.py --skip-agent-scan
  python scripts/30_national_commuting_and_worksite_bridge.py --agents ... --workplaces ... --pois ... --out ...

Python 3.10+, csak standard library.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import math
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_AGENTS = ROOT / 'data/raw_agents/157_agents_with_optimized_health_status.csv'
DEFAULT_WORKPLACES = ROOT / 'outputs/national_city_ksh_validation_29f/02_workplace_ksh_mapping_29f.csv'
DEFAULT_POIS = ROOT / 'outputs/national_registry_first_sites_28/01_national_poi_registry_primary.csv'
DEFAULT_OUT = ROOT / 'outputs/national_commuting_worksite_bridge_30'

OUTPUT_WORKPLACES = '01_workplace_poi_bridge_candidates.csv'
OUTPUT_COMMUTING = '02_commuting_by_home_ksh_from_144.csv'
OUTPUT_DUAL = '03_student_worker_dual_roles_from_144.csv'
OUTPUT_CONFLICTS = '04_workplace_source_consistency_flags.csv'
OUTPUT_SECTORS = '05_workplace_proxy_coverage_by_teaor.csv'
OUTPUT_REPORT = '06_report_hu.txt'

REQUIRED_WORKPLACE = {'workplace_id','work_city_original','workers','teaor','ksh_29f'}
REQUIRED_POI = {'site_id','settlement_ksh_code','latitude','longitude','pansim_type','source','roles'}
REQUIRED_AGENT = {'agent_id','settlement_ksh_code','employment_layer_status',
                  'school_attendance_status','schooling_type','workplace_id',
                  'workplace_settlement','workplace_teaor_code'}


def valid_path(path: Path, label: str) -> Path:
    if not path.is_file():
        raise FileNotFoundError(f'{label}: nem talalhato: {path}')
    return path


def reader(path: Path, required: set[str]):
    with path.open('r', encoding='utf-8-sig', newline='') as fh:
        r = csv.DictReader(fh)
        missing = required - set(r.fieldnames or [])
        if missing:
            raise ValueError(f'{path.name}: hianyzo oszlopok: {sorted(missing)}')
        yield from r


def csv_writer(path: Path, columns: list[str]):
    fh = path.open('w', encoding='utf-8-sig', newline='')
    w = csv.DictWriter(fh, columns, extrasaction='ignore')
    w.writeheader()
    return fh, w


def ksh(raw) -> str:
    s = str(raw or '').strip()
    if s.isdigit():
        return str(int(s))
    return ''


def number(raw):
    try:
        x = float(str(raw or '').strip().replace(',', '.'))
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def stable_index(key: str, n: int) -> int:
    # Nem hasznaljuk a Python valtozozasi hash()-et; reprodukalhato.
    b = hashlib.blake2b(key.encode('utf-8'), digest_size=8).digest()
    return int.from_bytes(b, 'big') % n


def teaor_sector(s: str) -> str:
    x = str(s or '').strip().upper()
    return x[0] if x and x[0] in 'ABCDEFGHIJKLMNOPQRSTU' else ''


def sector_poi_eligible(sector: str, poi: dict) -> bool:
    """Csak konzervativ *JELÖLT*-szabalyok. Egyik sem azonossag-bizonyitek."""
    t, src = poi['type'], poi['source']
    roles = poi['roles']
    amen = poi['amenity']
    if sector == 'P':
        return src == 'REGISTRY_EDU' or t == '44'
    if sector == 'Q':
        return src == 'REGISTRY_HEALTH' or t in {'12','14','22'}
    if sector == 'I':
        return t == '5' and any(x in (roles + ' ' + amen) for x in (
            'restaurant','cafe','bar','pub','fast_food','hotel','guest_house','food_court'))
    if sector == 'G':
        # Az altalanos PanSim 7-es kategoria nem azonos bolttal!
        return ('shop' in roles or 'supermarket' in roles or 'marketplace' in amen)
    if sector == 'K':
        return amen == 'bank' or 'bank' in roles
    if sector == 'O':
        return amen in {'townhall','courthouse','police'}
    if sector == 'R':
        return t == '6' and any(x in (roles + ' ' + amen) for x in (
            'cinema','theatre','arts_centre','museum'))
    return False


def load_pois(path: Path):
    by_ksh = defaultdict(list)
    by_ksh_sector = defaultdict(list)
    count = 0
    duplicate_ids = set()
    seen = set()
    for r in reader(path, REQUIRED_POI):
        sid = r['site_id'].strip()
        if sid in seen:
            duplicate_ids.add(sid)
            continue
        seen.add(sid)
        lat, lon = number(r['latitude']), number(r['longitude'])
        c = ksh(r['settlement_ksh_code'])
        if not sid or not c or lat is None or lon is None:
            continue
        p = {'id':sid,'ksh':c,'lat':lat,'lon':lon,
             'type':r['pansim_type'].strip(), 'source':r['source'].strip(),
             'roles':r.get('roles','').casefold(),
             'amenity':r.get('osm_amenity_28','').casefold()}
        by_ksh[c].append(p)
        count += 1
        for sector in ('P','Q','I','G','K','O','R'):
            if sector_poi_eligible(sector,p):
                by_ksh_sector[(c,sector)].append(p)
    if duplicate_ids:
        raise ValueError(f'POI site_id nem egyedi. Pelda: {list(duplicate_ids)[:3]}')
    return by_ksh, by_ksh_sector, count


def load_workplaces(path: Path):
    # WP -> (cel KSH, dolgozoszam, teaor, eredeti varos, hivatalos varos, verifikacio)
    wp = {}
    for r in reader(path, REQUIRED_WORKPLACE):
        wid = r['workplace_id'].strip()
        if not wid.startswith('WP_'):
            raise ValueError(f'Nem WP_* azonosito a 29f tablaban: {wid!r}')
        if wid in wp:
            raise ValueError(f'Duplikalt 29f munkahelyazonosito: {wid}')
        target = ksh(r['ksh_29f'])
        if not target:
            raise ValueError(f'Hianyzo cel-KSH a 29f tablaban: {wid}')
        try:
            count = int(r['workers'])
        except ValueError:
            raise ValueError(f'Ervenytelen dolgozoszam: {wid}') from None
        if count < 0:
            raise ValueError(f'Negativ dolgozoszam: {wid}')
        wp[wid] = (target,count,r['teaor'].strip(),r['work_city_original'].strip(),
                   r.get('official_city','').strip(),r.get('verification_29f','').strip())
    return wp


def write_wp_bridge(path: Path, wp: dict, by_ksh: dict, by_sector: dict):
    columns = ['workplace_id','workers_29f','teaor','target_ksh_29f','work_city_29f',
               'official_city_29f','verification_29f','provisional_worksite_id',
               'sector_candidate_poi_id','spatial_proxy_poi_id','proxy_latitude',
               'proxy_longitude','proxy_pansim_type','proxy_source',
               'evidence_status','final_physical_site_id','is_verified_workplace_poi']
    fh,w = csv_writer(path,columns)
    overview = Counter()
    by_teaor = Counter()
    sector_choice_count = Counter()
    try:
        for n,(wid,item) in enumerate(sorted(wp.items()),1):
            target,worker_count,teaor,raw_city,official,verification = item
            sector = teaor_sector(teaor)
            candidates = by_sector.get((target,sector),[])
            all_local = by_ksh.get(target,[])
            label = 'NO_POI_IN_TARGET_KSH'
            p = None
            sector_id = ''
            if candidates:
                p = candidates[stable_index(wid, len(candidates))]
                sector_id = p['id']
                label = 'SAME_KSH_AND_SECTOR_CANDIDATE_ONLY'
                sector_choice_count[p['id']] += 1
            elif all_local:
                p = all_local[stable_index(wid, len(all_local))]
                label = 'SAME_KSH_SPATIAL_PROXY_ONLY'
            overview[(label,'workplaces')] += 1
            overview[(label,'workers')] += worker_count
            by_teaor[(sector or 'UNKNOWN', label,'workplaces')] += 1
            by_teaor[(sector or 'UNKNOWN', label,'workers')] += worker_count
            w.writerow({
                'workplace_id':wid, 'workers_29f':worker_count,'teaor':teaor,
                'target_ksh_29f':target,'work_city_29f':raw_city,
                'official_city_29f':official,'verification_29f':verification,
                'provisional_worksite_id':'SYNWORK:'+wid,
                'sector_candidate_poi_id':sector_id,
                'spatial_proxy_poi_id':p['id'] if p else '',
                'proxy_latitude':p['lat'] if p else '',
                'proxy_longitude':p['lon'] if p else '',
                'proxy_pansim_type':p['type'] if p else '',
                'proxy_source':p['source'] if p else '',
                'evidence_status':label,
                'final_physical_site_id':'',
                'is_verified_workplace_poi':'0',
            })
            if n % 200000 == 0:
                print(f'  WP-hid: {n:,} munkahely')
    finally:
        fh.close()
    return overview,by_teaor,sector_choice_count


def emit_dual_agent(row, wp, writer):
    wid = row.get('workplace_id','').strip()
    target = wp.get(wid,('',0,'','','',''))[0]
    writer.writerow({
        'agent_id':row.get('agent_id',''),
        'home_ksh':ksh(row.get('settlement_ksh_code')),
        'age':row.get('exact_age',''),
        'school_attendance_status':row.get('school_attendance_status',''),
        'schooling_type':row.get('schooling_type',''),
        'employment_layer_status':row.get('employment_layer_status',''),
        'workplace_id':wid,
        'workplace_target_ksh_29f':target,
        'workplace_teaor_code':row.get('workplace_teaor_code',''),
        'two_activity_flags':'STUDY|WORK',
        'note':'NEM uj agent_tipus es NEM kesz napirend',
    })


def scan_agents(path: Path, wp: dict, out: Path):
    dual_columns = ['agent_id','home_ksh','age','school_attendance_status',
        'schooling_type','employment_layer_status','workplace_id',
        'workplace_target_ksh_29f','workplace_teaor_code','two_activity_flags','note']
    dh,dw = csv_writer(out/OUTPUT_DUAL,dual_columns)
    stats=Counter()
    dual_school=Counter()
    source_wp_counts=Counter()
    home_total=Counter()
    local_count=Counter()
    outgoing_count=Counter()
    incoming_count=Counter()
    unknown_wp_examples=[]
    mismatched_teaor_examples=[]
    mismatched_city_examples=[]
    try:
        for n,row in enumerate(reader(path,REQUIRED_AGENT),1):
            emp=row['employment_layer_status'].strip().upper()
            attend=row['school_attendance_status'].strip().upper()
            home=ksh(row['settlement_ksh_code'])
            wid=row['workplace_id'].strip()
            stats['agents'] += 1
            if home:
                home_total[home]+=1
            else:
                stats['missing_home_ksh'] += 1
            is_work=emp in {'EMP_DOM','EMP_FOREIGN'}
            is_student=attend=='SCHOOL'
            if is_student: stats['students_attendance_source']+=1
            if is_work: stats['employed_any']+=1
            if is_student and is_work:
                stats['students_and_employed'] += 1
                dual_school[(emp,row.get('schooling_type','').strip() or 'UNKNOWN')] += 1
                emit_dual_agent(row,wp,dw)
            if emp=='EMP_FOREIGN':
                stats['foreign_employed'] += 1
            elif emp=='EMP_DOM':
                stats['domestic_employed'] += 1
                if wid not in wp:
                    stats['domestic_missing_wp_in_29f'] += 1
                    if len(unknown_wp_examples)<100:
                        unknown_wp_examples.append((wid,row['agent_id'],emp))
                else:
                    source_wp_counts[wid]+=1
                    target,_,teaor,city,_,_=wp[wid]
                    if home:
                        if home==target:
                            stats['domestic_local_ksh']+=1
                            local_count[home]+=1
                        else:
                            stats['domestic_other_ksh']+=1
                            outgoing_count[home]+=1
                            incoming_count[target]+=1
                    if row.get('workplace_teaor_code','').strip().upper()!=teaor.upper():
                        stats['source_teaor_disagrees_wp_29f']+=1
                        if len(mismatched_teaor_examples)<100:
                            mismatched_teaor_examples.append((wid,row['agent_id'],
                              row['workplace_teaor_code'],teaor))
                    if row.get('workplace_settlement','').strip()!=city:
                        stats['source_city_text_disagrees_wp_29f']+=1
                        if len(mismatched_city_examples)<100:
                            mismatched_city_examples.append((wid,row['agent_id'],
                              row['workplace_settlement'],city))
            else:
                stats['not_domestic_employed']+=1
            if n%1000000==0:print(f'  144 agens ellenorzes: {n:,} sor')
    finally:
        dh.close()
    return (stats,dual_school,source_wp_counts,home_total,local_count,
            outgoing_count,incoming_count,unknown_wp_examples,
            mismatched_teaor_examples,mismatched_city_examples)


def run(args):
    agent_path=Path(args.agents)
    wp_path=valid_path(Path(args.workplaces),'29f WP mapping')
    poi_path=valid_path(Path(args.pois),'28 POI V1')
    if not args.skip_agent_scan:
        valid_path(agent_path,'144 eredeti agensek')
    out=Path(args.out)
    out.mkdir(parents=True,exist_ok=True)

    print('30: 29f WP mapping beolvasasa...')
    wp=load_workplaces(wp_path)
    print('30: 28-as orszagos V1 POI-k beolvasasa...')
    by_ksh,by_sector,poi_count=load_pois(poi_path)
    print('30: orszagos munkahely -> POI-jelolt/proxy kapcsolat kiirasa...')
    overview,by_teaor,reuse=write_wp_bridge(out/OUTPUT_WORKPLACES,wp,by_ksh,by_sector)
    sec_columns=['teaor_sector','evidence_status','workplaces','workers']
    with (out/OUTPUT_SECTORS).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=sec_columns)
        w.writeheader()
        for sector,label in sorted({(s,l) for s,l,k in by_teaor}):
            w.writerow({'teaor_sector':sector,'evidence_status':label,
                'workplaces':by_teaor[(sector,label,'workplaces')],
                'workers':by_teaor[(sector,label,'workers')]})

    report=[
        '30 - ORSZAGOS INGÁZÁS ES MUNKAHELY-POI HID - ELLENORZES + JELÖLTEK',
        f'29f szintetikus munkahelyek: {len(wp)}',
        f'29f dolgozok osszege: {sum(x[1] for x in wp.values())}',
        f'28-as POI V1 hasznalhato rekordok: {poi_count}',
        f'POI-val rendelkezo KSH-teruletek: {len(by_ksh)}',
        '',
        'JELÖLTI HELYKEZELÉS (nem bizonyitott munkahelyazonossag):',
    ]
    for label in ('SAME_KSH_AND_SECTOR_CANDIDATE_ONLY',
                  'SAME_KSH_SPATIAL_PROXY_ONLY','NO_POI_IN_TARGET_KSH'):
        report.append(f"  {label}: munkahely={overview[(label,'workplaces')]}, "
                      f"dolgozo={overview[(label,'workers')]}")
    if reuse:
        report.append('  Egy POI-ra javasolt szektoralapu WP maximum: '+str(max(reuse.values())))
    if args.skip_agent_scan:
        report+=['','A 144-es forras ellenorzese --skip-agent-scan miatt kimaradt.',
                 'A 02/03/04 kimenet a 144 ellenorzese nelkul nem keszul el.']
    else:
        print('30: teljes 144-es agensallomany streaming ellenorzese...')
        (stats,dual_school,source_wp_counts,home_total,local_count,
         outgoing_count,incoming_count,unknown_wp,teaor_diffs,city_diffs)=scan_agents(agent_path,wp,out)
        commute_cols=['home_or_target_ksh','resident_agents','local_workers',
          'outgoing_domestic_workers','incoming_domestic_workers','domestic_jobs_at_target',
          'note']
        with (out/OUTPUT_COMMUTING).open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=commute_cols);w.writeheader()
            for c in sorted(set(home_total)|set(local_count)|set(outgoing_count)|set(incoming_count)):
                w.writerow({'home_or_target_ksh':c,'resident_agents':home_total[c],
                  'local_workers':local_count[c],
                  'outgoing_domestic_workers':outgoing_count[c],
                  'incoming_domestic_workers':incoming_count[c],
                  'domestic_jobs_at_target':local_count[c]+incoming_count[c],
                  'note':'Azonossag KSH szerint, nem POI-azonossag'})
        disagreements=[]
        for wid,(target,n_workers,teaor,city,official,verification) in wp.items():
            got=source_wp_counts[wid]
            if got!=n_workers:
                disagreements.append({'issue':'WORKER_COUNT_DIFFERS_FROM_144',
                 'workplace_id':wid,'agent_id':'','value_144':got,'value_29f':n_workers})
        for wid,agent,emp in unknown_wp:
            disagreements.append({'issue':'EMP_DOM_WORKPLACE_NOT_IN_29F',
             'workplace_id':wid,'agent_id':agent,'value_144':emp,'value_29f':''})
        for wid,agent,a,b in teaor_diffs:
            disagreements.append({'issue':'TEAOR_DIFF_SAMPLE',
             'workplace_id':wid,'agent_id':agent,'value_144':a,'value_29f':b})
        for wid,agent,a,b in city_diffs:
            disagreements.append({'issue':'CITY_TEXT_DIFF_SAMPLE',
             'workplace_id':wid,'agent_id':agent,'value_144':a,'value_29f':b})
        with (out/OUTPUT_CONFLICTS).open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=['issue','workplace_id','agent_id','value_144','value_29f'])
            w.writeheader();w.writerows(disagreements)
        report+=['','A 144-ES FORRAS ONALLO ELLENORZESE:',
          f"  osszes agens: {stats['agents']}",
          f"  belfoldi dolgozo: {stats['domestic_employed']}",
          f"  kulfoldon dolgozo: {stats['foreign_employed']}",
          f"  tanulo es dolgozo is: {stats['students_and_employed']}",
          f"  helyben dolgozo, WP-hez rendelve: {stats['domestic_local_ksh']}",
          f"  masik KSH-ban dolgozo, WP-hez rendelve: {stats['domestic_other_ksh']}",
          f"  29f-ben nem talalt belfoldi WP-hivatkozas: {stats['domestic_missing_wp_in_29f']}",
          f"  WP dolgozoszam-elteresek 29f vs 144: {sum(1 for r in disagreements if r['issue']=='WORKER_COUNT_DIFFERS_FROM_144')}",
          f"  TEAOR-elteres agens rekordokban: {stats['source_teaor_disagrees_wp_29f']}",
          f"  munkahelyvaros-szoveg elteres agens rekordokban: {stats['source_city_text_disagrees_wp_29f']}",
          f"  hianyzo lako KSH: {stats['missing_home_ksh']}",
          '  MEGJEGYZES: az ingazas tovabbra is a 144-es eredeti workplace_id-kra es a 29f cel-KSH-kra epul.',
          '', 'KETTOS TANULO/DOLGOZO SZEREP (nem atipizalva):',
        ]
        for (emp,level),n in dual_school.most_common(15):
            report.append(f'  {emp} / {level}: {n}')
    report+=['','BIZTONSAGI KORLATOK:',
      '- A WP_* munkahelyekben nincs valodi cegcim vagy epulet-koordinata.',
      '- A sector_candidate_poi_id NEM egyenlo a munkahely bizonyitott helyszinevel.',
      '- A spatial_proxy_poi_id es annak koordinatai csak kolcsonzott terbeni kozelitesek.',
      '- A final_physical_site_id ures, is_verified_workplace_poi mindig 0.',
      '- NINCS agent type atiras, nincsenek vegleges napi orarendek vagy PanSim JSON-ok.',
      '- A 9 db 0 POI-s lakohelyteruletet nem tekintjuk automatikusan hibasnak.',
      '- Nem modosul a 144-es allomany, a POI V1 vagy a KSH/WP megfeleltetes.',
    ]
    (out/OUTPUT_REPORT).write_text('\n'.join(report)+'\n',encoding='utf-8')
    print('\n'.join(report[:17]))
    print(f'Kimenetek: {out}')


def main():
    ap=argparse.ArgumentParser(description='PanSim 30: orszagos commuting + WP -> POI jeloltek')
    ap.add_argument('--agents',default=str(DEFAULT_AGENTS))
    ap.add_argument('--workplaces',default=str(DEFAULT_WORKPLACES))
    ap.add_argument('--pois',default=str(DEFAULT_POIS))
    ap.add_argument('--out',default=str(DEFAULT_OUT))
    ap.add_argument('--skip-agent-scan',action='store_true',
                    help='Csak WP->POI-jeloltek, a 144-es forras validacioja nelkul')
    run(ap.parse_args())

if __name__=='__main__':
    main()
