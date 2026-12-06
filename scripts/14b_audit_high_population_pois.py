"""PanSim 14b — audit of the 566 POIs with GHSL population >= 3 but no
matching settlement-specific residential GHSL cell.

Pure diagnostic: no POI changes, no automatic reassignment.
Run directly in PyCharm. Requires pandas, numpy, rasterio (already used in 13).
Optional scipy is NOT required.

Methodological limitation: residential cell membership was created from Nominatim
settlement clips. These CSVs do not store the original Nominatim polygons, so
this script can diagnose grid/settlement mismatches but cannot prove which
polygon caused them. The script must not label any suspected cause as proven.
"""
from __future__ import annotations
from collections import Counter, defaultdict
from pathlib import Path
import csv
import math
import json
import numpy as np
import pandas as pd
import rasterio

ROOT = Path(__file__).resolve().parents[1]
PRIORITY_INPUT = ROOT / 'outputs/poi_ghsl_validation/06_priority_review_pois.csv'
ALL_POIS_INPUT = ROOT / 'outputs/poi_ghsl_assignment/01_pois_with_ghsl_cells.csv'
RASTER_PATH = ROOT / 'data/raw_ghsl/Hungary.tif'
OUTPUT = ROOT / 'outputs/poi_ghsl_validation_14b'
WEIGHTS_GLOB = 'ghsl_cells_*/01_settlement_ghsl_cell_weights.csv'

# Grid distance is only a proximity diagnostic, not a geographic proof.
# At Hungary's latitude the cells are about ~60-95 m in each direction.
NEARBY_RADIUS_CELLS = 3
DISTANCE_REPORT_THRESHOLD_CELLS = 5


def clean_code(v):
    return str(v).strip() if pd.notna(v) else ''


def read_priority():
    if not PRIORITY_INPUT.is_file():
        raise FileNotFoundError(f'Missing: {PRIORITY_INPUT}')
    df = pd.read_csv(PRIORITY_INPUT, dtype={'poi_id':str, 'settlement_ksh_code':str}, low_memory=False)
    needed = {'poi_id','settlement_ksh_code','raster_pixel_class','ghsl_global_row','ghsl_global_col', 'raster_population'}
    if not needed.issubset(df.columns):
        raise ValueError(f'Missing priority columns: {needed-set(df.columns)}')
    df = df.loc[df.raster_pixel_class.eq('POPULATION_GE_3_REVIEW')].copy()
    if df.poi_id.duplicated().any():
        raise ValueError('Duplicate poi_id in priority source')
    print(f'High-population review POIs: {len(df):,}')
    return df


def load_reference(raster):
    """Load all 20 counties separately; generate global row/col from original
    raster-coordinate cell centers, NOT local grid_x/y indices."""
    paths = sorted((ROOT / 'outputs').glob(WEIGHTS_GLOB))
    if len(paths) != 20:
        print(f'WARNING: found {len(paths)} residential cell files (expected 20)')
    if not paths:
        raise FileNotFoundError(f'No weights found: {WEIGHTS_GLOB}')
    by_ksh = defaultdict(set)
    by_pixel = defaultdict(set)
    source_count = Counter()
    invalid_rows = 0
    duplicate_rows = 0
    for p in paths:
        for part in pd.read_csv(p, usecols=['settlement_ksh_code','longitude','latitude'],
                                dtype={'settlement_ksh_code':str}, chunksize=100000):
            x = pd.to_numeric(part.longitude,errors='coerce').to_numpy(dtype=float)
            y = pd.to_numeric(part.latitude,errors='coerce').to_numpy(dtype=float)
            good = np.isfinite(x) & np.isfinite(y)
            if good.any():
                cols,rows=(~raster.transform)*(x[good],y[good])
                cols=np.floor(cols).astype('int64')
                rows=np.floor(rows).astype('int64')
                indices=np.flatnonzero(good)
                for idx,r,c in zip(indices,rows,cols):
                    ksh=clean_code(part.iloc[int(idx)].settlement_ksh_code)
                    if not ksh or not (0<=r<raster.height and 0<=c<raster.width):
                        invalid_rows+=1
                        continue
                    cell=(int(r),int(c))
                    if cell in by_ksh[ksh]:
                        duplicate_rows+=1
                    by_ksh[ksh].add(cell)
                    by_pixel[cell].add(ksh)
                    source_count[p.parent.name]+=1
            invalid_rows+=int((~good).sum())
        print(f'Loaded {p.parent.name}: {source_count[p.parent.name]:,} valid entries')
    print(f'Settlements with cells: {len(by_ksh):,}; unique grid cells: {len(by_pixel):,}; invalid: {invalid_rows:,}')
    # Efficient closest-cell queries: groups normally have ~100-1000 cells.
    arrays={k:np.asarray(list(v), dtype=np.int32).reshape((-1,2)) for k,v in by_ksh.items()}
    return by_ksh,by_pixel,arrays,source_count,invalid_rows,duplicate_rows


def nearest_dist(rows, point):
    """Return nearest cell in grid-cell units, not meters."""
    if rows is None or len(rows)==0:
        return float('nan'), None
    diff=rows.astype(np.int64)-np.asarray(point, dtype=np.int64)
    sq=np.einsum('ij,ij->i',diff,diff)
    i=int(np.argmin(sq))
    return math.sqrt(float(sq[i])), (int(rows[i,0]),int(rows[i,1]))


def audit(df,reference,pixel_lookup,arrays,raster):
    output=[]
    for n,item in enumerate(df.itertuples(index=False),start=1):
        d=item._asdict()
        ksh=clean_code(d.get('settlement_ksh_code'))
        r=int(d['ghsl_global_row'])
        c=int(d['ghsl_global_col'])
        this=(r,c)
        same=(ksh in pixel_lookup.get(this,set()))
        other=sorted(pixel_lookup.get(this,set())-{ksh})
        direct_neighbours=[]
        for dr in range(-NEARBY_RADIUS_CELLS,NEARBY_RADIUS_CELLS+1):
            for dc in range(-NEARBY_RADIUS_CELLS,NEARBY_RADIUS_CELLS+1):
                if dr==0 and dc==0:continue
                if (r+dr,c+dc) in reference.get(ksh,set()):
                    direct_neighbours.append((r+dr,c+dc))
        dist,near=nearest_dist(arrays.get(ksh),this)
        if same:
            reason='REFERENCE_MATCH_CONTRADICTION'
        elif other:
            reason='CELL_IN_OTHER_SETTLEMENT_REFERENCE'
        elif not ksh or ksh not in arrays:
            reason='NO_RESIDENTIAL_REFERENCE_FOR_KSH'
        elif dist<=NEARBY_RADIUS_CELLS:
            reason='NEAR_OWN_SETTLEMENT_RESIDENTIAL_CELL'
        elif dist<=DISTANCE_REPORT_THRESHOLD_CELLS:
            reason='MODERATE_DISTANCE_TO_OWN_REFERENCE'
        else:
            reason='FAR_FROM_OWN_RESIDENTIAL_REFERENCE'
        # A cause is not established: cell threshold, geolocation and
        # settlement boundary differences may all contribute.
        d.update({
            'audit_status':reason,
            'cell_in_own_reference':same,
            'other_settlement_ksh_in_same_cell':';'.join(other),
            'other_settlement_count_same_cell':len(other),
            'nearby_own_cell_count_3pixel_radius':len(direct_neighbours),
            'nearest_own_cell_distance_grid_units':round(dist,3) if np.isfinite(dist) else '',
            'nearest_own_cell_global_row':near[0] if near else '',
            'nearest_own_cell_global_col':near[1] if near else '',
            'coordinate_method_review':str(d.get('coordinate_method','')),
            'note':'DIAGNOSTIC_ONLY_NOT_PROVEN_BOUNDARY_CAUSE',
        })
        output.append(d)
    return pd.DataFrame(output)


def main():
    if not RASTER_PATH.is_file():raise FileNotFoundError(f'Missing raster: {RASTER_PATH}')
    OUTPUT.mkdir(parents=True,exist_ok=True)
    pois=read_priority()
    if pois.empty:
        print('No qualifying POIs; nothing to audit.')
        return
    with rasterio.open(RASTER_PATH) as raster:
        if raster.crs is None:raise ValueError('Raster missing CRS')
        by_ksh,by_pixel,arrays,sources,invalid,dupes=load_reference(raster)
        result=audit(pois,by_ksh,by_pixel,arrays,raster)
    assert len(result)==len(pois)
    # Non-geometric summaries
    summary=(result.groupby('audit_status',dropna=False).size().reset_index(name='poi_count')
             .sort_values('poi_count',ascending=False))
    settlement=(result.groupby(['settlement_ksh_code','osm_settlement_name','audit_status'],dropna=False)
                .size().reset_index(name='poi_count').sort_values('poi_count',ascending=False))
    category=(result.groupby(['primary_pansim_category','audit_status'],dropna=False)
              .size().reset_index(name='poi_count').sort_values('poi_count',ascending=False))
    result.to_csv(OUTPUT/'01_high_population_poi_audit.csv',index=False,encoding='utf-8-sig')
    summary.to_csv(OUTPUT/'02_audit_status_summary.csv',index=False,encoding='utf-8-sig')
    settlement.to_csv(OUTPUT/'03_audit_by_settlement.csv',index=False,encoding='utf-8-sig')
    category.to_csv(OUTPUT/'04_audit_by_category.csv',index=False,encoding='utf-8-sig')
    metadata={'input_high_population_pois':int(len(pois)),'audited_pois':int(len(result)),
              'reference_files':int(len(sources)),'reference_invalid_rows':int(invalid),
              'reference_duplicate_rows':int(dupes),
              'limitations':'Old Nominatim polygons not provided; status describes cell proximity or overlap, never proven boundary cause.'}
    (OUTPUT/'05_method_notes.json').write_text(json.dumps(metadata,indent=2,ensure_ascii=False),encoding='utf-8')
    print('\nAUDIT SUMMARY')
    print(summary.to_string(index=False))
    print(f'\nOutput: {OUTPUT}')

if __name__=='__main__':
    main()
