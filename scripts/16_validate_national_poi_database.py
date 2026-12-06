"""PanSim 16 - Fuggetlen ellenorzes a 15-os, atadhato POI exporthoz.

PyCharm: Run. Nem modositja a 15-os fajlokat. Csak pandas kell.
"""
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ORIGINAL = ROOT / 'outputs/poi_ghsl_assignment/01_pois_with_ghsl_cells.csv'
EXPORT = ROOT / 'outputs/poi_database_final'
OUT = ROOT / 'outputs/poi_database_validation'


def load(name, **kwargs):
    return pd.read_csv(EXPORT / name, low_memory=False, **kwargs)


def main():
    original = pd.read_csv(ORIGINAL, dtype={'poi_id': str, 'settlement_ksh_code': str}, low_memory=False)
    national = load('01_national_poi_database.csv', dtype={'poi_id': str, 'settlement_ksh_code': str})
    settlements = load('02_poi_counts_by_settlement.csv', dtype={'settlement_ksh_code': str})
    categories = load('03_poi_counts_by_category.csv', dtype={'settlement_ksh_code': str})
    exceptions = load('04_unassigned_and_foreign_pois.csv', dtype={'poi_id': str, 'settlement_ksh_code': str})

    checks = []
    def check(name, passed, detail):
        checks.append({'check': name, 'status': 'PASS' if passed else 'FAIL', 'detail': str(detail)})

    expected = original[
        original["assignment_status"].eq("MATCHED")
        & original["primary_pansim_category"].notna()
        ]
    check('all_source_pois_accounted', len(original) == len(national) + len(exceptions),
          f'{len(original)} = {len(national)} + {len(exceptions)}')
    check('unique_source_poi_ids', original.poi_id.notna().all() and original.poi_id.is_unique, 'original')
    check('unique_export_poi_ids', national.poi_id.notna().all() and national.poi_id.is_unique, 'national')
    check('no_overlap_or_loss', set(original.poi_id) == set(national.poi_id) | set(exceptions.poi_id)
          and not (set(national.poi_id) & set(exceptions.poi_id)), 'IDs and exclusions')
    check('export_matches_original_matched_ids', set(national.poi_id) == set(expected.poi_id), 'MATCHED only')
    check('reference_has_3177_unique_codes', len(settlements) == 3177 and
          settlements.settlement_ksh_code.notna().all() and settlements.settlement_ksh_code.is_unique,
          f'{len(settlements)} settlements')
    check('all_export_ksh_in_reference', national.settlement_ksh_code.notna().all() and
          set(national.settlement_ksh_code).issubset(set(settlements.settlement_ksh_code)), 'KSH')
    check('export_has_categories', national.primary_pansim_category.notna().all(), 'categories')
    check('export_has_coordinates', national[['latitude', 'longitude']].notna().all().all(), 'WGS84')
    check('all_export_rows_matched', national.assignment_status.eq('MATCHED').all(), 'MATCHED')
    check(
        "exceptions_are_not_exportable",
        (
                ~exceptions["assignment_status"].eq("MATCHED")
                | exceptions["primary_pansim_category"].isna()
        ).all(),
        "Non-MATCHED or uncategorized"
    )
    actual_by_ksh = national.groupby('settlement_ksh_code').size()
    observed = settlements.set_index('settlement_ksh_code')['total_pois'].astype(int)
    calculated = actual_by_ksh.reindex(observed.index, fill_value=0)
    diff = pd.DataFrame({'settlement_ksh_code': observed.index,
                         'exported_count': observed.to_numpy(),
                         'recalculated_count': calculated.to_numpy()})
    diff['difference'] = diff['exported_count'] - diff['recalculated_count']
    check('settlement_totals_exact', diff['difference'].eq(0).all(),
          f'wrong rows: {int(diff.difference.ne(0).sum())}')

    national_categories = national.copy()
    national_categories['primary_pansim_category'] = pd.to_numeric(
        national_categories['primary_pansim_category'], errors='coerce').astype('Int64')
    categories['primary_pansim_category'] = pd.to_numeric(
        categories['primary_pansim_category'], errors='coerce').astype('Int64')
    check('unique_settlement_category_pairs',
          not categories.duplicated(['settlement_ksh_code', 'primary_pansim_category']).any(), 'KSH + category')
    actual_cat = national_categories.groupby(['settlement_ksh_code', 'primary_pansim_category']).size()
    listed_cat = categories.set_index(['settlement_ksh_code', 'primary_pansim_category'])['poi_count'].astype(int)
    cat_diff = pd.DataFrame({'exported_count': listed_cat,
                             'recalculated_count': actual_cat.reindex(listed_cat.index, fill_value=0)}).reset_index()
    cat_diff['difference'] = cat_diff['exported_count'] - cat_diff['recalculated_count']
    check('category_totals_exact', cat_diff.difference.eq(0).all() and int(listed_cat.sum()) == len(national),
          f'wrong rows: {int(cat_diff.difference.ne(0).sum())}')
    check('all_categories_represented',
          set(actual_cat.index).issubset(set(listed_cat.index)), 'all occurring KSH x category pairs')

    # Az export ne valtoztassa meg a POI eredeti KSH-jat es koordinatait.
    compare = national[['poi_id', 'settlement_ksh_code', 'latitude', 'longitude']].merge(
        expected[['poi_id', 'settlement_ksh_code', 'latitude', 'longitude']],
        on='poi_id', how='outer', suffixes=('_export', '_source'), indicator=True, validate='one_to_one')
    same = compare['_merge'].eq('both') & compare['settlement_ksh_code_export'].eq(compare['settlement_ksh_code_source'])
    same &= compare['latitude_export'].eq(compare['latitude_source']) & compare['longitude_export'].eq(compare['longitude_source'])
    check('unchanged_poi_ksh_and_coordinates', same.all(), f'changed rows: {int((~same).sum())}')

    status = pd.DataFrame(checks)
    OUT.mkdir(parents=True, exist_ok=True)
    status.to_csv(OUT / '01_validation_checks.csv', index=False, encoding='utf-8-sig')
    diff.loc[diff.difference.ne(0)].to_csv(OUT / '02_settlement_count_mismatches.csv', index=False, encoding='utf-8-sig')
    cat_diff.loc[cat_diff.difference.ne(0)].to_csv(OUT / '03_category_count_mismatches.csv', index=False, encoding='utf-8-sig')
    settlements.sort_values('total_pois', ascending=False).to_csv(
        OUT / '04_settlements_ranked_by_poi_count.csv', index=False, encoding='utf-8-sig')
    settlements.loc[settlements.total_pois.eq(0)].to_csv(
        OUT / '05_settlements_without_pois.csv', index=False, encoding='utf-8-sig')
    categories.groupby('primary_pansim_category', as_index=False)['poi_count'].sum().to_csv(
        OUT / '06_national_counts_by_category.csv', index=False, encoding='utf-8-sig')

    print('\n16 - POI EXPORT VALIDACIO')
    print(status.to_string(index=False))
    print(f'\nNulla POI-s telepules: {int(settlements.total_pois.eq(0).sum())}')
    print('Output:', OUT)
    if status.status.eq('FAIL').any():
        raise AssertionError('A 16-os validacio FAIL ellenorzeseket talalt! Ne kuldd meg el a listat.')
    print('\nMINDEN ELLENORZES PASS - az export tovabbkuldheto, a lefedettseg korlataival.')


if __name__ == '__main__':
    main()
