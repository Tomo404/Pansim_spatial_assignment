"""Compare Overpass POI category membership before and after filtering.

Place the two JSON input files in data/reference/poi_filtering/ of the project,
then run this script from PyCharm. No extra packages are required.
"""
from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INPUT_DIR = PROJECT_ROOT / 'data' / 'reference' / 'poi_filtering'
BEFORE_JSON = INPUT_DIR / 'overpass_results_before_filtering.json'
AFTER_JSON = INPUT_DIR / 'overpass_results_after_filtering.json'
OUTPUT_DIR = PROJECT_ROOT / 'outputs' / 'poi_filtering_validation'


def load_memberships(path: Path):
    with path.open('r', encoding='utf-8') as file:
        data = json.load(file)
    membership = defaultdict(set)
    records = {}
    category_counts = {}
    duplicate_in_category = []
    for category, types in data.items():
        category_counts[category] = 0
        if not isinstance(types, dict):
            raise ValueError(f'Expected category object at {category}: {path}')
        seen = set()
        for group, items in types.items():
            if not isinstance(items, list):
                raise ValueError(f'Expected list at {category}/{group}: {path}')
            for obj in items:
                osm_type = str(obj.get('type', group.removesuffix('s')))
                osm_id = obj.get('id')
                if osm_id is None:
                    raise ValueError(f'Missing OSM ID in {path}, category={category}')
                key = (osm_type, str(osm_id))
                if key in seen:
                    duplicate_in_category.append((category, *key))
                seen.add(key)
                category_counts[category] += 1
                membership[key].add(category)
                records.setdefault(key, obj)
    return membership, records, category_counts, duplicate_in_category


def write_csv(name: str, columns: list[str], rows: list[dict]):
    path = OUTPUT_DIR / name
    with path.open('w', encoding='utf-8-sig', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    print(f'Wrote: {path}')


def main():
    for path in (BEFORE_JSON, AFTER_JSON):
        if not path.exists():
            raise FileNotFoundError(f'Missing input: {path}')
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    before, before_records, before_counts, before_duplicates = load_memberships(BEFORE_JSON)
    after, after_records, after_counts, after_duplicates = load_memberships(AFTER_JSON)
    categories = sorted(set(before_counts) | set(after_counts))
    keys = sorted(set(before) | set(after))
    lost = set(before) - set(after)
    added = set(after) - set(before)

    write_csv('01_category_counts_before_after.csv',
              ['category', 'before', 'after', 'difference'],
              [{'category': c, 'before': before_counts.get(c, 0),
                'after': after_counts.get(c, 0),
                'difference': after_counts.get(c, 0) - before_counts.get(c, 0)}
               for c in categories])

    records = []
    changed = []
    for key in keys:
        old = before.get(key, set())
        new = after.get(key, set())
        obj = after_records.get(key) or before_records.get(key) or {}
        tags = obj.get('tags') or {}
        row = {
            'osm_type': key[0], 'osm_id': key[1],
            'name': tags.get('name', ''),
            'amenity': tags.get('amenity', ''),
            'shop': tags.get('shop', ''),
            'old_categories': '|'.join(sorted(old)),
            'new_categories': '|'.join(sorted(new)),
            'removed_categories': '|'.join(sorted(old - new)),
            'added_categories': '|'.join(sorted(new - old)),
            'old_category_count': len(old),
            'new_category_count': len(new),
            'latitude': obj.get('lat', ''),
            'longitude': obj.get('lon', ''),
            'osm_tags_json': json.dumps(tags, ensure_ascii=False, sort_keys=True),
        }
        records.append(row)
        if old != new:
            changed.append(row)

    cols = ['osm_type', 'osm_id', 'name', 'amenity', 'shop',
            'old_categories', 'new_categories', 'removed_categories',
            'added_categories', 'old_category_count', 'new_category_count',
            'latitude', 'longitude', 'osm_tags_json']
    write_csv('02_all_unique_pois_with_categories.csv', cols, records)
    write_csv('03_changed_category_memberships.csv', cols, changed)
    write_csv('04_remaining_multicategory_pois.csv', cols,
              [row for row in records if row['new_category_count'] > 1])

    summary = [
        ('before_category_entries', sum(before_counts.values())),
        ('after_category_entries', sum(after_counts.values())),
        ('before_unique_objects', len(before)),
        ('after_unique_objects', len(after)),
        ('objects_lost', len(lost)),
        ('objects_added', len(added)),
        ('objects_with_changed_categories', len(changed)),
        ('before_multicategory_objects', sum(len(v) > 1 for v in before.values())),
        ('after_multicategory_objects', sum(len(v) > 1 for v in after.values())),
        ('duplicate_entries_within_category_before', len(before_duplicates)),
        ('duplicate_entries_within_category_after', len(after_duplicates)),
    ]
    write_csv('00_filtering_summary.csv', ['metric', 'value'],
              [{'metric': name, 'value': value} for name, value in summary])
    print('\nVALIDATION SUMMARY')
    for name, value in summary:
        print(f'  {name}: {value}')
    if lost or added:
        print('WARNING: Object sets differ! Inspect output 02/03.')
    else:
        print('OK: No unique OSM objects lost or added.')


if __name__ == '__main__':
    main()
