
"""PanSim 14c: investigate 471 POIs whose GHSL pixel is present in a DIFFERENT
settlement's residential cell reference. Diagnostic only: NO POI reassignment.

Run with PyCharm's Run button. Requires pandas and numpy only.
Inputs: outputs/poi_ghsl_validation_14b/01_high_population_poi_audit.csv
        outputs/poi_ghsl_assignment/01_pois_with_ghsl_cells.csv
Outputs: outputs/poi_ghsl_validation_14c/*.csv and *.txt
"""
from pathlib import Path
from collections import Counter, defaultdict
import pandas as pd
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / 'outputs/poi_ghsl_validation_14b/01_high_population_poi_audit.csv'
CATALOG = ROOT / 'outputs/poi_ghsl_assignment/01_pois_with_ghsl_cells.csv'
OUTPUT = ROOT / 'outputs/poi_ghsl_validation_14c'
TARGET_STATUS = 'CELL_IN_OTHER_SETTLEMENT_REFERENCE'


def read_data():
    for p in (INPUT, CATALOG):
        if not p.is_file():
            raise FileNotFoundError(f'Hiányzó fájl: {p}')
    a = pd.read_csv(INPUT, dtype={'poi_id':str, 'settlement_ksh_code':str,
                                 'other_settlement_ksh_in_same_cell':str}, low_memory=False)
    required = {'poi_id','audit_status','settlement_ksh_code',
                'other_settlement_ksh_in_same_cell','ghsl_global_cell_id',
                'osm_settlement_name','ghsl_global_row','ghsl_global_col'}
    if required - set(a.columns):
        raise ValueError(f'Hiányzó audit oszlopok: {required - set(a.columns)}')
    target = a[a['audit_status'].eq(TARGET_STATUS)].copy()
    if target.poi_id.duplicated().any():
        raise ValueError('Duplikált POI ID az auditban')
    print(f'Eltérő települési súlytáblával egyező POI-k: {len(target):,}')
    # Only the columns required for reverse settlement-name lookup.
    cols = ['settlement_ksh_code','osm_settlement_name','assignment_status',
            'ghsl_global_cell_id', 'ghsl_assignment_status', 'poi_id']
    c = pd.read_csv(CATALOG, usecols=cols, dtype={'settlement_ksh_code':str,'poi_id':str},
                    low_memory=False)
    return target, c


def get_names(catalog):
    """Names are labels from this POI catalog, not authoritative KSH metadata."""
    matches = catalog.loc[catalog.assignment_status.eq('MATCHED') &
                          catalog.settlement_ksh_code.notna() &
                          catalog.osm_settlement_name.notna(),
                          ['settlement_ksh_code','osm_settlement_name']].copy()
    names = {}
    for code, group in matches.groupby('settlement_ksh_code'):
        freq = group.osm_settlement_name.value_counts()
        names[str(code)] = str(freq.index[0])
    return names


def classify(record):
    """Heuristic labels only: no polygon test, no administrative correction."""
    method = str(record.get('coordinate_method','')).lower()
    own = str(record.get('osm_settlement_name','')).lower()
    other = str(record.get('other_settlement_name','')).lower()
    if 'mean' in method or 'approx' in method:
        return 'APPROXIMATE_GEOMETRY_REVIEW'
    if 'kerület' in own or 'kerület' in other:
        return 'BUDAPEST_DISTRICT_BOUNDARY_REVIEW'
    return 'INTER_SETTLEMENT_CELL_BOUNDARY_REVIEW'


def main():
    a, catalog = read_data()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    names = get_names(catalog)

    # A cell may occur in more than one other settlement reference. Expand
    # one POI into one row per alternate KSH, without losing POI identity.
    expanded = []
    for _, r in a.iterrows():
        raw = r.get('other_settlement_ksh_in_same_cell','')
        alternate_codes = [p.strip() for p in str(raw).replace(',', ';').split(';')
                           if p.strip() and p.strip().lower() not in {'nan', 'none'}]
        alternate_codes = sorted(set(alternate_codes))
        if not alternate_codes:
            alternate_codes = ['']
        for code in alternate_codes:
            entry = r.to_dict()
            entry['other_settlement_ksh_code'] = code
            entry['other_settlement_name'] = names.get(code, '(név nem található a POI-katalógusban)')
            entry['review_group'] = classify(entry)
            expanded.append(entry)
    detail = pd.DataFrame(expanded)
    detail.to_csv(OUTPUT / '01_cross_settlement_poi_details.csv', index=False, encoding='utf-8-sig')

    pairs = (detail.groupby(['settlement_ksh_code','osm_settlement_name',
                              'other_settlement_ksh_code','other_settlement_name', 'review_group'],
                             dropna=False)
             .agg(poi_count=('poi_id','nunique'), shared_grid_cells=('ghsl_global_cell_id','nunique'),
                  node_count=('coordinate_method',lambda s:(s == 'osm_node').sum()),
                  mean_pixel_population=('raster_population','mean'))
             .reset_index().sort_values(['poi_count','shared_grid_cells'], ascending=False))
    pairs.to_csv(OUTPUT / '02_settlement_pair_summary.csv', index=False, encoding='utf-8-sig')

    by_cell = (detail.groupby(['ghsl_global_cell_id','ghsl_global_row','ghsl_global_col',
                                'settlement_ksh_code','osm_settlement_name',
                                'other_settlement_ksh_code','other_settlement_name'], dropna=False)
               .agg(poi_count=('poi_id','nunique'), example_poi=('name','first'),
                    mean_pixel_population=('raster_population','mean'))
               .reset_index().sort_values(['poi_count'], ascending=False))
    by_cell.to_csv(OUTPUT / '03_shared_grid_cell_summary.csv', index=False, encoding='utf-8-sig')

    methods = (a.groupby(['coordinate_method'],dropna=False)
               .agg(poi_count=('poi_id','count'), unique_cells=('ghsl_global_cell_id','nunique'))
               .reset_index().sort_values('poi_count',ascending=False))
    methods.to_csv(OUTPUT / '04_coordinate_method_summary.csv', index=False, encoding='utf-8-sig')

    # Exact matching of existing POI residence record to cell, without guessing
    # which municipality the cell should belong to.
    note = [
        'PanSim 14c - cross-settlement GHSL cell audit',
        '================================================',
        f'Target POIs: {len(a)}',
        f'Expanded alternative-settlement links: {len(detail)}',
        f'Unique raster cells: {a.ghsl_global_cell_id.nunique()}',
        f'Settlement pairs: {len(pairs)}',
        'No records were changed in the source files.',
        'Cell sharing does NOT prove the OSM municipality or KSH is wrong.',
        'The original Nominatim clip polygons are not stored in these inputs.',
        'The other settlement name is inferred from the current POI catalog.',
        '14c review groups are heuristics; they are not verified geometry causes.',
        'Next step: inspect highest-count pairs against BOTH original clip polygons',
        'and OSM settlement boundaries, if geometry is available.',
    ]
    (OUTPUT / '05_method_notes.txt').write_text('\n'.join(note)+'\n',encoding='utf-8')

    if len(a) != a.poi_id.nunique():
        raise AssertionError('Not one record per target POI')
    if set(a.poi_id) != set(detail.poi_id):
        raise AssertionError('Expanded output dropped or added a POI')
    print('\n'.join(note[:6]))
    print('\nLeggyakoribb településpárok:')
    print(pairs[['osm_settlement_name','other_settlement_name','poi_count','shared_grid_cells']]
          .head(12).to_string(index=False))
    print('\nKész:', OUTPUT)


if __name__ == '__main__':
    main()
