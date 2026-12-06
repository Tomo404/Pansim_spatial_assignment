"""PanSim 14: a lakóhelyi GHSL-súlytáblából kimaradó POI-k ellenőrzése.

PyCharm -> Run. Függőségek: pandas, numpy, rasterio.
A 13-as kimeneteit és a POI-k koordinátáit NEM módosítja.
"""
from pathlib import Path
import json

import numpy as np
import pandas as pd
import rasterio

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / 'outputs/poi_ghsl_assignment/01_pois_with_ghsl_cells.csv'
RASTER = ROOT / 'data/raw_ghsl/Hungary.tif'
OUTPUT = ROOT / 'outputs/poi_ghsl_validation'
TARGET = 'VALID_GRID_CELL_NO_RESIDENTIAL_WEIGHT'

CATEGORY_NAMES = {
    '3': 'school_kindergarten', '4': 'industrial_office',
    '5': 'food_drink', '6': 'culture_entertainment',
    '7': 'commercial_services', '8': 'other_activities',
    '9': 'religious', '10': 'recreation', '11': 'prison',
    '12': 'hospital', '14': 'general_practice',
    '22': 'nursing_home', '44': 'university_college',
}


def tidy_category(value):
    if pd.isna(value) or str(value).strip() == '':
        return ''
    val = str(value).strip()
    return val[:-2] if val.endswith('.0') else val


def pixel_class(value, nodata):
    if not np.isfinite(value):
        return 'NODATA_OR_INVALID'
    if nodata is not None and np.isfinite(nodata) and np.isclose(value, nodata):
        return 'NODATA_OR_INVALID'
    if value < 0:
        return 'NEGATIVE_VALUE_REVIEW'
    if value == 0:
        return 'ZERO_POPULATION'
    if value < 1:
        return 'POPULATION_0_TO_1'
    if value < 2:
        return 'POPULATION_1_TO_2'
    if value < 3:
        return 'POPULATION_2_TO_3'
    return 'POPULATION_GE_3_REVIEW'


def write_csv(df, filename):
    dest = OUTPUT / filename
    df.to_csv(dest, index=False, encoding='utf-8-sig')
    print(f'  {filename}: {len(df):,} sor')


def main():
    if not INPUT.is_file():
        raise FileNotFoundError(f'Hiányzó 13-as kimenet: {INPUT}')
    if not RASTER.is_file():
        raise FileNotFoundError(f'Hiányzó GHSL raster: {RASTER}')
    OUTPUT.mkdir(parents=True, exist_ok=True)

    print('14 - GHSL POI coverage validation')
    df = pd.read_csv(INPUT, low_memory=False, dtype={'poi_id': str, 'settlement_ksh_code': str})
    required = {'poi_id', 'ghsl_assignment_status', 'ghsl_global_row', 'ghsl_global_col',
                'primary_pansim_category', 'settlement_ksh_code', 'osm_settlement_name'}
    if required - set(df.columns):
        raise ValueError(f'Hiányzó oszlopok: {sorted(required - set(df.columns))}')
    if df.poi_id.duplicated().any():
        raise ValueError('Duplikált poi_id!')

    affected = df.loc[df['ghsl_assignment_status'].eq(TARGET)].copy()
    print(f'Összes POI: {len(df):,}, vizsgálandó: {len(affected):,}')
    if affected.empty:
        print('Nincs ellenőrizendő POI.')
        return

    affected['pansim_category_code'] = affected['primary_pansim_category'].map(tidy_category)
    affected['pansim_category_name'] = affected['pansim_category_code'].map(CATEGORY_NAMES).fillna('OTHER_OR_UNKNOWN')
    affected['raster_population'] = np.nan
    affected['raster_pixel_class'] = 'INVALID_GRID_INDEX'
    affected['grid_index_check'] = 'NOT_CHECKED'

    rows = pd.to_numeric(affected['ghsl_global_row'], errors='coerce').to_numpy()
    cols = pd.to_numeric(affected['ghsl_global_col'], errors='coerce').to_numpy()
    with rasterio.open(RASTER) as src:
        if src.crs is None:
            raise ValueError('A raster CRS hiányzik')
        inside = (np.isfinite(rows) & np.isfinite(cols) &
                  (rows >= 0) & (rows < src.height) & (cols >= 0) & (cols < src.width) &
                  (rows == np.floor(rows)) & (cols == np.floor(cols)))
        valid_positions = np.flatnonzero(inside)
        xy = [src.xy(int(rows[i]), int(cols[i])) for i in valid_positions]
        # Masked=True -> NoData-k ellenőrzése akkor is, ha a raster belső maskot használ.
        values = list(src.sample(xy, indexes=1, masked=True))
        nodata = src.nodata
        for i, arr in zip(valid_positions, values):
            masked = bool(np.ma.getmaskarray(arr)[0])
            val = np.nan if masked else float(arr[0])
            affected.iloc[i, affected.columns.get_loc('raster_population')] = val
            affected.iloc[i, affected.columns.get_loc('raster_pixel_class')] = pixel_class(val, nodata)

        # Az eredetileg számított országos index és a POI raster-pozíciójának ellenőrzése.
        # EPSG:4326 esetén a longitude/latitude közvetlenül használható; más CRS-nél átalakítjuk.
        from rasterio.warp import transform as crs_transform
        if {'longitude', 'latitude'}.issubset(affected.columns):
            lon = pd.to_numeric(affected.longitude, errors='coerce').to_numpy()
            lat = pd.to_numeric(affected.latitude, errors='coerce').to_numpy()
            coord_ok = inside & np.isfinite(lon) & np.isfinite(lat)
            positions = np.flatnonzero(coord_ok)
            if len(positions):
                x, y = crs_transform('EPSG:4326', src.crs, lon[positions].tolist(), lat[positions].tolist())
                actual = [src.index(xx, yy) for xx, yy in zip(x, y)]
                checks = ['OK' if (r == int(rows[i]) and c == int(cols[i])) else 'MISMATCH'
                          for i, (r, c) in zip(positions, actual)]
                affected.iloc[positions, affected.columns.get_loc('grid_index_check')] = checks

        raster_metadata = {
            'raster_crs': str(src.crs), 'raster_width': src.width,
            'raster_height': src.height, 'nodata': str(src.nodata),
            'raster_resolution_x': src.res[0], 'raster_resolution_y': src.res[1],
        }

    # 01 - összes érintett POI, pixelnépesség és az eredeti címkék (ha rendelkezésre állnak).
    write_csv(affected, '01_nonresidential_pois_with_pixel_values.csv')

    # 02 - PanSim kategória x rasterpixel osztály (nem keverjük össze a POI-besorolással).
    by_category = (affected.groupby(['pansim_category_code', 'pansim_category_name', 'raster_pixel_class'],
                                    dropna=False).size().reset_index(name='poi_count'))
    write_csv(by_category, '02_category_by_pixel_class.csv')

    # 03 - eredeti OSM címkék eloszlása (nem automatikus név alapú kategorizálás).
    tags = []
    for column in ['osm_amenity', 'osm_shop', 'osm_leisure', 'osm_building']:
        if column in affected.columns:
            counts = affected[column].fillna('').astype(str).str.strip().value_counts()
            for key, count in counts.items():
                if key:
                    tags.append({'osm_tag_key': column.removeprefix('osm_'),
                                 'osm_tag_value': key, 'poi_count': int(count)})
    tags_df = pd.DataFrame(tags, columns=['osm_tag_key', 'osm_tag_value', 'poi_count'])
    tags_df = tags_df.sort_values('poi_count', ascending=False)
    write_csv(tags_df, '03_osm_tag_distribution.csv')

    # 04 - településenkénti arányok, minden MATCHED POI-hoz viszonyítva.
    all_hu = df[df['assignment_status'].eq('MATCHED')].copy()
    counts_all = all_hu.groupby(['settlement_ksh_code', 'osm_settlement_name'], dropna=False).size().rename('all_matched_pois')
    counts_missing = affected.groupby(['settlement_ksh_code', 'osm_settlement_name'], dropna=False).size().rename('outside_residential_weight_pois')
    per_settlement = pd.concat([counts_all, counts_missing], axis=1).fillna(0).reset_index()
    per_settlement['outside_residential_weight_pois'] = per_settlement['outside_residential_weight_pois'].astype(int)
    per_settlement['all_matched_pois'] = per_settlement['all_matched_pois'].astype(int)
    per_settlement['outside_share_percent'] = (100 * per_settlement['outside_residential_weight_pois'] /
                                               per_settlement['all_matched_pois'].replace(0, np.nan)).round(2)
    per_settlement = per_settlement.sort_values(['outside_residential_weight_pois', 'outside_share_percent'], ascending=False)
    write_csv(per_settlement, '04_settlement_coverage_review.csv')

    # 05 - pixelosztály szerinti összesítés.
    pixel_summary = (affected.groupby('raster_pixel_class').size().reset_index(name='poi_count')
                     .sort_values('poi_count', ascending=False))
    write_csv(pixel_summary, '05_pixel_population_summary.csv')

    # 06 - további ellenőrzést igénylő rekordok, de NEM automatikus áthelyezés.
    manual = affected[(affected.raster_pixel_class.isin(['POPULATION_GE_3_REVIEW', 'NODATA_OR_INVALID',
                                                        'NEGATIVE_VALUE_REVIEW', 'INVALID_GRID_INDEX'])) |
                      (affected.grid_index_check.eq('MISMATCH'))].copy()
    write_csv(manual, '06_priority_review_pois.csv')

    report = {
        'total_pois': int(len(df)), 'outside_residential_weight': int(len(affected)),
        'with_primary_category': int(affected['pansim_category_code'].ne('').sum()),
        'grid_index_mismatches': int(affected.grid_index_check.eq('MISMATCH').sum()),
        'priority_review_pois': int(len(manual)),
        'pixel_classes': {str(r.raster_pixel_class): int(r.poi_count) for r in pixel_summary.itertuples()},
        'raster': raster_metadata,
        'interpretation': ('POPULATION_GE_3_REVIEW does NOT prove an error: the GHSL residential weights '
                           'use clipped settlement polygons and fallbacks. Compare geometries before correcting.'),
    }
    (OUTPUT / '07_validation_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print('\nPIXEL SUMMARY')
    print(pixel_summary.to_string(index=False))
    print('Index mismatch:', report['grid_index_mismatches'])
    print('Elsődlegesen ellenőrzendő:', len(manual))
    print('Kész:', OUTPUT)


if __name__ == '__main__':
    main()
