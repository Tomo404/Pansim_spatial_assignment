"""PanSim 15 - Orszagos, telepulesenkent lekerdezheto POI-adatbazis export.

PyCharm: Run. Csak pandas szukseges. Korabbi outputot nem ir felul.
A pontos POI helyet, OSM-cimkeit es GHSL-cellaazonositojat megtartja.
"""
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / 'outputs/poi_ghsl_assignment/01_pois_with_ghsl_cells.csv'
OUT = ROOT / 'outputs/poi_database_final'
REF_FILES_PATTERN = 'ghsl_cells_*/00_agent_dwelling_counts_by_settlement.csv'


def reference():
    paths = sorted((ROOT / 'outputs').glob(REF_FILES_PATTERN))
    if len(paths) != 20:
        raise ValueError(f'20 megyei/Budapest referenciat varunk; talalt: {len(paths)}. {paths}')
    parts = []
    for p in paths:
        d = pd.read_csv(p, dtype={'settlement_ksh_code': str}, low_memory=False)
        cols = ['settlement_ksh_code', 'settlement_name', 'county_name', 'agent_count']
        if set(cols) - set(d.columns):
            raise ValueError(f'Hianyzo referenciaoszlop: {p}: {set(cols)-set(d.columns)}')
        parts.append(d[cols].copy())
    ref = pd.concat(parts, ignore_index=True)
    ref['settlement_ksh_code'] = ref['settlement_ksh_code'].astype('string').str.strip()
    # Azonos kod tobb megyebol hiba, nem deduplikaljuk csendben.
    if ref['settlement_ksh_code'].isna().any() or ref['settlement_ksh_code'].eq('').any():
        raise ValueError('Ures KSH-kod a referenciaban')
    if ref['settlement_ksh_code'].duplicated().any():
        print(ref[ref['settlement_ksh_code'].duplicated(False)].to_string(index=False))
        raise ValueError('Ismetlodo KSH-kod a telepulesreferenciaban')
    if len(ref) != 3177:
        raise ValueError(f'3177 telepulest vartunk, kapott: {len(ref)}')
    return ref.sort_values('settlement_ksh_code').reset_index(drop=True)


def main():
    if not INPUT.is_file():
        raise FileNotFoundError(INPUT)
    ref = reference()
    poi = pd.read_csv(INPUT, dtype={'poi_id': str, 'settlement_ksh_code': str}, low_memory=False)
    required = {'poi_id', 'assignment_status', 'settlement_ksh_code', 'primary_pansim_category',
                'latitude', 'longitude', 'osm_tags_json', 'ghsl_global_cell_id'}
    if required - set(poi.columns):
        raise ValueError(f'Hianyzo POI oszlopok: {required - set(poi.columns)}')
    if poi['poi_id'].isna().any() or poi['poi_id'].duplicated().any():
        raise ValueError('Hianyzo vagy duplikalt poi_id az inputban')

    # Csak a településhez rendelt, kategorizált POI-k kerülnek az exportba.
    valid_poi_mask = (
            poi["assignment_status"].eq("MATCHED")
            & poi["primary_pansim_category"].notna()
    )

    matched = poi.loc[valid_poi_mask].copy()
    exceptions = poi.loc[~valid_poi_mask].copy()

    print("Kategorizált, magyar településhez rendelt POI-k:", len(matched))
    print("Kivételek (külföldi, bizonytalan vagy kategorizálatlan):", len(exceptions))

    if len(matched) + len(exceptions) != len(poi):
        raise AssertionError('POI veszteseg a szures soran')
    if matched['settlement_ksh_code'].isna().any():
        raise ValueError('MATCHED POI-nal nincs KSH-kod')
    unknown = sorted(set(matched['settlement_ksh_code']) - set(ref['settlement_ksh_code']))
    if unknown:
        raise ValueError(f'KSH-kodok hianyoznak a referenciabol: {unknown[:20]}')
    if matched['primary_pansim_category'].isna().any():
        raise ValueError('MATCHED POI-nal hianyzik a PanSim-kategoria')
    if matched['latitude'].isna().any() or matched['longitude'].isna().any():
        raise ValueError('MATCHED POI-nal hianyzik a koordinata')

    # A kimenetben az eredeti osszes oszlop megmarad, plusz az ellenorzott nev/megye.
    matched = matched.merge(ref[['settlement_ksh_code', 'settlement_name', 'county_name']],
                            on='settlement_ksh_code', how='left', validate='many_to_one')
    matched['primary_pansim_category'] = matched['primary_pansim_category'].astype(int)
    counts = matched.groupby('settlement_ksh_code').size().rename('total_pois').reset_index()
    by_settlement = ref.merge(counts, on='settlement_ksh_code', how='left', validate='one_to_one')
    by_settlement['total_pois'] = by_settlement['total_pois'].fillna(0).astype(int)
    by_settlement['pois_per_1000_agents'] = (
        1000 * by_settlement['total_pois'] / pd.to_numeric(by_settlement['agent_count'], errors='coerce').replace(0, float('nan'))
    ).round(3)

    categories = sorted(matched['primary_pansim_category'].unique())
    cat_counts = (matched.groupby(['settlement_ksh_code', 'primary_pansim_category'])
                  .size().rename('poi_count').reset_index())
    full_index = pd.MultiIndex.from_product(
        [ref['settlement_ksh_code'].tolist(), categories],
        names=['settlement_ksh_code', 'primary_pansim_category'])
    by_category = (cat_counts.set_index(['settlement_ksh_code', 'primary_pansim_category'])
                   .reindex(full_index, fill_value=0).reset_index())
    by_category = by_category.merge(ref[['settlement_ksh_code', 'settlement_name', 'county_name']],
                                    on='settlement_ksh_code', how='left', validate='many_to_one')
    by_category = by_category[['settlement_ksh_code', 'settlement_name', 'county_name',
                               'primary_pansim_category', 'poi_count']]
    if int(by_settlement['total_pois'].sum()) != len(matched):
        raise AssertionError('Hibas telepulesi osszeg')
    if int(by_category['poi_count'].sum()) != len(matched):
        raise AssertionError('Hibas kategoria-osszeg')

    OUT.mkdir(parents=True, exist_ok=True)
    matched.to_csv(OUT / '01_national_poi_database.csv', index=False, encoding='utf-8-sig')
    by_settlement.to_csv(OUT / '02_poi_counts_by_settlement.csv', index=False, encoding='utf-8-sig')
    by_category.to_csv(OUT / '03_poi_counts_by_category.csv', index=False, encoding='utf-8-sig')
    exceptions.to_csv(OUT / '04_unassigned_and_foreign_pois.csv', index=False, encoding='utf-8-sig')
    overview = pd.DataFrame([
        {'metric': 'input_pois', 'value': len(poi)},
        {'metric': 'matched_hungarian_pois', 'value': len(matched)},
        {'metric': 'exception_pois', 'value': len(exceptions)},
        {'metric': 'reference_settlements', 'value': len(ref)},
        {'metric': 'settlements_with_pois', 'value': int(by_settlement['total_pois'].gt(0).sum())},
        {'metric': 'settlements_without_pois', 'value': int(by_settlement['total_pois'].eq(0).sum())},
        {'metric': 'category_codes', 'value': len(categories)},
    ])
    overview.to_csv(OUT / '05_export_summary.csv', index=False, encoding='utf-8-sig')
    print('\n15 - POI EXPORT KESZ')
    print(overview.to_string(index=False))
    print('\nTop 15 telepules POI-szam szerint:')
    print(by_settlement.nlargest(15, 'total_pois')[['settlement_name', 'county_name', 'total_pois']].to_string(index=False))
    print('\nOutput:', OUT)


if __name__ == '__main__':
    main()
