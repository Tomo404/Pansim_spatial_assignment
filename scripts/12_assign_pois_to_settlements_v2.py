"""PanSim 12 v2 — országos POI → OSM település → KSH azonosítás.

PyCharm: Run. Dependencies: pandas, shapely >= 2.
Megőrzi a korábbi 01–04 kimeneteket; további diagnosztikai fájlokat is ír.
NINCS nearest-settlement automatikus fallback.
"""
from __future__ import annotations
import json
import math
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd
from shapely.geometry import LineString, Point
from shapely.ops import polygonize, unary_union, nearest_points
from shapely.strtree import STRtree

ROOT = Path(__file__).resolve().parents[1]
OSM_FILE = ROOT / 'data/raw_ghsl/hungary_filtered.osm'
POI_FILE = ROOT / 'outputs/poi_preparation/01_national_poi_catalog.csv'
OUTPUT = ROOT / 'outputs/poi_settlement_assignment'
GHSL_MASTER = ROOT / 'outputs/ghsl_cell_weight_issues/01_all_settlement_cell_weight_summaries.csv'  # optional
GHSL_GLOB = 'outputs/ghsl_cells_*/02_settlement_ghsl_cell_weight_summary.csv'
# A GHSL master fájl helyét eltérő projektstruktúrában itt is megadhatod.
GHSL_MASTER_CANDIDATES = [
    GHSL_MASTER,
    ROOT / 'outputs/ghsl_cell_weight_validation/01_all_settlement_cell_weight_summaries.csv',
    ROOT / 'outputs/ghsl_weight_issues/01_all_settlement_cell_weight_summaries.csv',
]
CHECK_NEARBY_BOUNDARIES = True  # csak review: NEM jelent automatikus hozzárendelést
NEARBY_MAX_KM = 5.0


def norm(value):
    if value is None or pd.isna(value):
        return ''
    s = unicodedata.normalize('NFKD', str(value).lower())
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9]+', ' ', s)).strip()


def roman_to_int(s):
    vals = {'I':1,'V':5,'X':10,'L':50,'C':100,'D':500,'M':1000}
    s = s.upper()
    if not s or any(x not in vals for x in s):
        return None
    n = sum(-vals[c] if i + 1 < len(s) and vals[c] < vals[s[i+1]] else vals[c] for i,c in enumerate(s))
    return n if 1 <= n <= 23 else None


def settlement_key(value):
    s = str(value or '').strip()
    # XI. kerület, Budapest XI. kerület, Budapest 11. ker. etc.
    m = re.fullmatch(r'(?:budapest\s+)?([IVXLCDM]+)\.\s*ker(?:ület|ulet|\.)?', s, re.I)
    if m:
        n = roman_to_int(m.group(1))
        if n:
            return f'budapest {n}'
    m = re.fullmatch(r'budapest\s+0*([1-9]|1[0-9]|2[0-3])\.?\s*ker(?:ület|ulet|\.)?', s, re.I)
    if m:
        return f'budapest {int(m.group(1))}'
    return norm(s)


def load_reference():
    paths = sorted(ROOT.glob(GHSL_GLOB))
    for path in GHSL_MASTER_CANDIDATES:
        if path.is_file():
            paths.append(path)
    # Ha a teljes master máshol van, automatikusan keresünk név szerint is.
    paths += [p for p in ROOT.glob('outputs/**/01_all_settlement_cell_weight_summaries.csv') if p not in paths]
    bykey = defaultdict(set)
    provenance = defaultdict(set)
    for path in dict.fromkeys(paths):
        try:
            df = pd.read_csv(path, dtype={'settlement_ksh_code':'string'}, usecols=['settlement_ksh_code','settlement_name'])
        except (ValueError, pd.errors.EmptyDataError, FileNotFoundError):
            continue
        for name, code in df[['settlement_name','settlement_ksh_code']].dropna().itertuples(index=False, name=None):
            key = settlement_key(name)
            code = str(code).strip()
            if key and code:
                bykey[key].add(code)
                provenance[(key,code)].add(path.name)
    print(f'KSH referencia: {len(bykey):,} névkulcs, {len(set().union(*bykey.values())) if bykey else 0:,} kód, {len(paths)} fájl')
    return bykey, provenance


def extract_boundaries(path):
    """admin 8 magyar települések + admin 9 Budapest kerületek + admin 2 országok.
    Mindhárom csoportból csak ténylegesen zárható geometriák keletkeznek.
    """
    rels, wanted_ways = [], set()
    for _, e in ET.iterparse(path, events=('end',)):
        if e.tag == 'relation':
            tags = {t.get('k'):t.get('v') for t in e.findall('tag')}
            name = tags.get('name','')
            level = tags.get('admin_level','')
            district = level=='9' and settlement_key(name).startswith('budapest ')
            if tags.get('boundary')=='administrative' and (level in ('8','2') or district):
                members = [(m.get('ref'),m.get('role') or '') for m in e.findall('member') if m.get('type')=='way']
                wanted_ways.update(w for w,_ in members)
                rels.append({'osm_relation_id':e.get('id'),'name':name,'admin_level':level,
                             'country_code':tags.get('ISO3166-1:alpha2',''), 'members':members})
        if e.tag in ('node','way','relation'):e.clear()
    print(f'Határ-relationök (admin 2/8 és Bp 9): {len(rels):,}, way-ek: {len(wanted_ways):,}')
    ways, wanted_nodes = {},set()
    for _,e in ET.iterparse(path,events=('end',)):
        if e.tag=='way' and e.get('id') in wanted_ways:
            ids=[n.get('ref') for n in e.findall('nd')]
            ways[e.get('id')]=ids
            wanted_nodes.update(ids)
        if e.tag in ('node','way','relation'):e.clear()
    nodes={}
    for _,e in ET.iterparse(path,events=('end',)):
        if e.tag=='node' and e.get('id') in wanted_nodes and e.get('lon') and e.get('lat'):
            nodes[e.get('id')] = (float(e.get('lon')),float(e.get('lat')))
        if e.tag in ('node','way','relation'):e.clear()
    print(f'Határ-koordináták: {len(nodes):,}')
    boundaries,countries,issues=[],[],[]
    for r in rels:
        outer,inner=[],[]
        missing=0
        for wid,role in r['members']:
            ids=ways.get(wid)
            if not ids or any(n not in nodes for n in ids):
                missing+=1
                continue
            coords=[nodes[n] for n in ids]
            if len(coords)<2:continue
            line=LineString(coords)
            if role=='inner':inner.append(line)
            elif role in ('outer',''):outer.append(line)
        try:
            polygons=list(polygonize(unary_union(outer))) if outer else []
            geom=unary_union(polygons) if polygons else None
            if geom is not None and not geom.is_empty and inner:
                holes=list(polygonize(unary_union(inner)))
                if holes:geom=geom.difference(unary_union(holes))
            if geom is not None and not geom.is_valid:geom=geom.buffer(0)
            if geom is None or geom.is_empty:
                issues.append({'osm_relation_id':r['osm_relation_id'],'name':r['name'],
                               'admin_level':r['admin_level'],'reason':'no_closed_polygon','missing_segments':missing})
                continue
            record={k:v for k,v in r.items() if k!='members'}
            record['geometry']=geom
            record['missing_segments']=missing
            (countries if r['admin_level']=='2' else boundaries).append(record)
            if missing:
                issues.append({'osm_relation_id':r['osm_relation_id'],'name':r['name'],
                               'admin_level':r['admin_level'],'reason':'partial_geometry','missing_segments':missing})
        except Exception as ex:
            issues.append({'osm_relation_id':r['osm_relation_id'],'name':r['name'],
                           'admin_level':r['admin_level'],'reason':str(ex)[:160],'missing_segments':missing})
    return boundaries,countries,issues


def find_covering(pt, tree, records):
    if tree is None:return []
    return [records[int(i)] for i in tree.query(pt) if records[int(i)]['geometry'].covers(pt)]


def get_country(pt, tree, countries):
    found=find_covering(pt,tree,countries)
    code_set={c['country_code'].upper() for c in found if c['country_code']}
    if code_set=={'HU'}:return 'HU','COUNTRY_POLYGON',len(found)
    if len(code_set)==1 and 'HU' not in code_set:
        return next(iter(code_set)),'COUNTRY_POLYGON',len(found)
    if 'HU' in code_set:return '', 'COUNTRY_BOUNDARY_AMBIGUOUS',len(found)
    return '', 'COUNTRY_NOT_RESOLVED',len(found)


def nearest_boundary_info(pt, tree, boundaries):
    """Candidate only; closest degree geometry is merely diagnostic, not used to assign."""
    if not CHECK_NEARBY_BOUNDARIES:return '', '', ''
    deg=NEARBY_MAX_KM/80.0
    ids=tree.query(pt.buffer(deg))
    if not len(ids):return '', '', ''
    found=min((boundaries[int(i)] for i in ids), key=lambda x:x['geometry'].distance(pt))
    loc=nearest_points(pt,found['geometry'])[1]
    # Approximate haversine to closest boundary point, not to settlement center.
    phi1,phi2=math.radians(pt.y),math.radians(loc.y)
    dphi=phi2-phi1; dl=math.radians(loc.x-pt.x)
    a=math.sin(dphi/2)**2+math.cos(phi1)*math.cos(phi2)*math.sin(dl/2)**2
    km=6371*2*math.atan2(math.sqrt(a), math.sqrt(max(0,1-a)))
    return found['name'],found['osm_relation_id'],round(km,3)


def assign():
    OUTPUT.mkdir(parents=True,exist_ok=True)
    for p in (OSM_FILE,POI_FILE):
        if not p.is_file():raise FileNotFoundError(f'Hiányzó fájl: {p}')
    ref, _ = load_reference()
    boundaries,countries,issues=extract_boundaries(OSM_FILE)
    print(f'Település/kerület határok: {len(boundaries):,}; országpoligonok: {len(countries)}')
    pd.DataFrame(issues,columns=['osm_relation_id','name','admin_level','reason','missing_segments']).to_csv(
        OUTPUT/'04_boundary_geometry_issues.csv',index=False,encoding='utf-8-sig')
    if not boundaries:raise RuntimeError('Nincsenek használható OSM-településhatárok.')
    btree=STRtree([x['geometry'] for x in boundaries])
    ctree=STRtree([x['geometry'] for x in countries]) if countries else None
    hu_country=next((c for c in countries if c['country_code']=='HU'),None)
    trusted_hu_polygon = hu_country is not None and hu_country['missing_segments']==0
    print('Magyar országpoligon teljes:',trusted_hu_polygon)
    df=pd.read_csv(POI_FILE,dtype={'osm_id':'string','poi_id':'string'},low_memory=False)
    rows, review, counts=[],[],Counter()
    for index, r in enumerate(df.itertuples(index=False)):
        rec=r._asdict();lat=rec.get('latitude');lon=rec.get('longitude')
        raw=rec.get('osm_tags_json')
        try:tags=json.loads(raw) if isinstance(raw,str) and raw.strip() else {}
        except json.JSONDecodeError:tags={}
        city=tags.get('addr:city','')
        country_tag=(tags.get('addr:country','') or '').upper().strip()
        pt=Point(float(lon),float(lat)) if pd.notna(lat) and pd.notna(lon) else None
        match=find_covering(pt,btree,boundaries) if pt else []
        district=[b for b in match if b['admin_level']=='9']
        if district:match=district
        selected=match[0] if len(match)==1 else None
        key=settlement_key(selected['name']) if selected else ''
        codes=sorted(ref.get(key,set())) if selected else []
        ksh=codes[0] if len(codes)==1 else ''
        # Teljes országpoligon ellenőrzése drága: csak nem bizonyított magyar KSH esetekben.
        if pt is None:
            country,country_basis,country_matches = '','NO_COORDINATES',0
        elif ksh and len(match)==1:
            country,country_basis,country_matches = 'HU','UNIQUE_KSH_BOUNDARY',0
        else:
            country,country_basis,country_matches = get_country(pt,ctree,countries)
        # Country proof: only confident complete Hungarian polygon can imply FOREIGN by exclusion.
        if not country and pt and trusted_hu_polygon and not hu_country['geometry'].covers(pt):
            country='FOREIGN_UNSPECIFIED';country_basis='OUTSIDE_COMPLETE_HU_POLYGON'
        # addr:country is weaker than polygon evidence, never overwrite conflicting geometry.
        if not country and country_tag in {'SK','AT','RO','UA','HR','SI','RS','HU'}:
            country=country_tag;country_basis='OSM_ADDR_COUNTRY_ONLY'
        foreign = country not in ('','HU')
        if pt is None:status='MISSING_COORDINATES'
        elif foreign:status='FOREIGN'
        elif not match:status='NO_BOUNDARY_MATCH'
        elif len(match)>1:status='AMBIGUOUS_BOUNDARY'
        elif len(codes)>1:status='AMBIGUOUS_KSH_REFERENCE'
        elif not ksh:status='BOUNDARY_MATCH_KSH_UNRESOLVED'
        else:status='MATCHED'
        city_key=settlement_key(city) if city else ''
        city_conflict=bool(selected and city and city_key not in {key,'budapest' if key.startswith('budapest ') else key})
        country_conflict=bool(country_tag and country in ('HU','SK','AT','RO','UA','HR','SI','RS') and country_tag!=country)
        need_review=status!='MATCHED' or city_conflict or country_conflict or (selected is not None and selected['missing_segments']>0)
        near_name=near_id=near_km=''
        if status in ('NO_BOUNDARY_MATCH','AMBIGUOUS_BOUNDARY') and pt:
            near_name,near_id,near_km=nearest_boundary_info(pt,btree,boundaries)
        out={'poi_id':rec['poi_id'],'osm_type':rec['osm_type'],'osm_id':rec['osm_id'],
             'name':rec.get('name'),'latitude':lat,'longitude':lon,
             'coordinate_method':rec.get('coordinate_method',''),
             'primary_pansim_category':rec.get('primary_pansim_category'),
             'osm_boundary_relation_id':selected['osm_relation_id'] if selected else '',
             'osm_settlement_name':selected['name'] if selected else '',
             'settlement_ksh_code':ksh if status!='FOREIGN' else '',
             'osm_addr_city':city,'osm_addr_country':country_tag,
             'country_code':country,'country_evidence':country_basis,
             'assignment_status':status,'addr_city_conflict':city_conflict,
             'addr_country_conflict':country_conflict,'boundary_matches':len(match),
             'matching_relation_ids':';'.join(b['osm_relation_id'] for b in match),
             'ksh_candidate_codes':';'.join(codes),
             'boundary_missing_segments':selected['missing_segments'] if selected else '',
             'closest_boundary_name_review_only':near_name,
             'closest_boundary_osm_id_review_only':near_id,
             'closest_boundary_distance_km_review_only':near_km,
             'osm_amenity':tags.get('amenity',''),'osm_shop':tags.get('shop',''),
             'osm_leisure':tags.get('leisure',''),'osm_building':tags.get('building',''),
             'osm_tags_json':raw}
        rows.append(out)
        if need_review:review.append(out)
        counts[status]+=1
        if (index+1)%30000==0:print(f'Feldolgozva: {index+1:,} POI')
    frame=pd.DataFrame(rows)
    frame.to_csv(OUTPUT/'01_pois_with_osm_settlement.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(review,columns=frame.columns).to_csv(OUTPUT/'02_poi_settlement_review.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame([{'assignment_status':s,'poi_count':n} for s,n in sorted(counts.items())]).to_csv(
        OUTPUT/'03_assignment_summary.csv',index=False,encoding='utf-8-sig')
    # Detailed no-boundary/missing-coordinate cases incl original OSM tags and diagnostic candidate only.
    frame[frame.assignment_status.isin(['NO_BOUNDARY_MATCH','MISSING_COORDINATES','AMBIGUOUS_BOUNDARY'])].to_csv(
        OUTPUT/'05_unmatched_poi_diagnostics.csv',index=False,encoding='utf-8-sig')
    frame[frame.assignment_status=='FOREIGN'].to_csv(OUTPUT/'06_foreign_pois.csv',index=False,encoding='utf-8-sig')
    frame[frame.assignment_status=='BOUNDARY_MATCH_KSH_UNRESOLVED'].groupby(
        ['osm_settlement_name','osm_boundary_relation_id'],dropna=False).size().reset_index(name='poi_count').sort_values('poi_count',ascending=False).to_csv(
        OUTPUT/'07_unresolved_ksh_by_osm_settlement.csv',index=False,encoding='utf-8-sig')
    frame[frame['osm_settlement_name'].fillna('').str.contains('koml|komor|köml|kömör',case=False,regex=True)].to_csv(
        OUTPUT/'08_similar_settlement_name_audit.csv',index=False,encoding='utf-8-sig')
    print('Kész:',OUTPUT)
    for s,n in sorted(counts.items()):print(f'  {s}: {n:,}')
    print('Fontos: közeli település csak diagnosztika; nincs automatikus áthelyezés.')


if __name__=='__main__':
    assign()
