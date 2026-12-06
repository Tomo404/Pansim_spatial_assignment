"""
PanSim 20 - sampled audit of familiar, already-supported OSM amenities.

Question: among OSM schools, doctors and pharmacies found in a newer PBF but
absent from the final POI export BY OSM ID, what evidence can explain the gap?

Use PyCharm's Run button. Required: pip install osmium
Standard library only besides osmium. The existing POI DB is NEVER modified.

Inputs (under project root):
  outputs/poi_database_final/01_national_poi_database.csv
  data/raw_ghsl/hungary_filtered.osm (optional but strongly recommended)
  outputs/poi_preparation/01_national_poi_catalog.csv (optional)
  data/raw_ghsl/hungary-latest.osm.pbf (also checks alternative PBF paths)

Outputs: outputs/poi_existing_category_audit_20/
  01_full_category_inventory.csv
  02_sample_for_manual_review.csv
  03_category_gap_summary.csv
  04_method_notes.txt

A nearby OSM object is not automatically the same facility. An ID absent from
one snapshot is NOT proof of a missing or operating real-world institution.
"""
from __future__ import annotations

import csv
import hashlib
import math
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / 'outputs/poi_database_final/01_national_poi_database.csv'
LEGACY_XML = ROOT / 'data/raw_ghsl/hungary_filtered.osm'
ORIGINAL_CATALOG = ROOT / 'outputs/poi_preparation/01_national_poi_catalog.csv'
PBF_OPTIONS = [
    ROOT / 'data/raw_ghsl/hungary-latest.osm.pbf',
    ROOT / 'data/raw_ghsl/hungary-260916.osm.pbf',
    ROOT / 'data/raw_osm/hungary-latest.osm.pbf',
    ROOT / 'data/raw_osm/hungary-260916.osm.pbf',
]
OUT = ROOT / 'outputs/poi_existing_category_audit_20'
SAMPLE_TARGETS = {'school': 8, 'doctors': 6, 'pharmacy': 6}
RANDOM_SEED = 'pansim20-v1'
NEARBY_MAX_METERS = 120
MAX_EXAMPLE_NEIGHBORS = 3


def read_csv(path):
    with open(path, 'r', encoding='utf-8-sig', newline='') as handle:
        yield from csv.DictReader(handle)


def write_csv(path, rows, columns):
    with open(path, 'w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def num(value):
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def normalized(text):
    value = unicodedata.normalize('NFKD', str(text or '').casefold())
    return ''.join(char for char in value if not unicodedata.combining(char))


def distance_m(lat1, lon1, lat2, lon2):
    # Haversine distance between two coordinates in meters.
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2-p1
    dl = math.radians(lon2-lon1)
    a = math.sin(dp/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 6371000 * 2 * math.asin(min(1, math.sqrt(a)))


def tag_flags(tags):
    found = []
    for key, val in tags.items():
        if any(key.startswith(prefix + ':') for prefix in
               ('disused', 'abandoned', 'demolished', 'removed', 'razed', 'was', 'proposed', 'construction')):
            found.append(key)
        if key in ('disused', 'abandoned', 'demolished', 'construction') and str(val).lower() not in ('', 'no', 'false'):
            found.append(f'{key}={val}')
        if key == 'access' and val in ('private', 'no'):
            found.append(f'access={val}')
    return ';'.join(sorted(set(found)))


def find_pbf():
    for path in PBF_OPTIONS:
        if path.is_file():
            return path
    raise FileNotFoundError('No OSM PBF found. Searched: ' + ', '.join(str(x) for x in PBF_OPTIONS))


def baseline_index():
    """Index the original national POIs in small geographic tiles."""
    if not BASELINE.is_file():
        raise FileNotFoundError(f'Missing baseline: {BASELINE}')
    by_id = set()
    grid = defaultdict(list)
    for r in read_csv(BASELINE):
        oid = r.get('poi_id', '')
        if not oid or oid in by_id:
            raise ValueError(f'Missing or duplicate baseline POI ID: {oid}')
        by_id.add(oid)
        lat, lon = num(r.get('latitude')), num(r.get('longitude'))
        if lat is None or lon is None:
            continue
        # Tiles of ~0.01 degrees: 1.1 km in latitude; use 3x3 tiles below.
        tile = (math.floor(lat*100), math.floor(lon*100))
        grid[tile].append((oid, lat, lon, r.get('name',''),
                           r.get('osm_amenity', ''), r.get('settlement_name',''),
                           r.get('settlement_ksh_code','')))
    return by_id, grid


def neighbor_evidence(item, grid):
    lat, lon = item['lat'], item['lon']
    if lat is None or lon is None:
        return [], ''
    ti, tj = math.floor(lat*100), math.floor(lon*100)
    found = []
    for i in range(ti-1,ti+2):
        for j in range(tj-1,tj+2):
            for oid, y, x, name, amenity, settlement, ksh in grid.get((i,j), ()):
                d = distance_m(lat, lon, y, x)
                if d > NEARBY_MAX_METERS:
                    continue
                name_match = bool(item['name'] and name and normalized(item['name']) == normalized(name))
                amenity_match = amenity == item['amenity']
                found.append((d, oid, name, amenity, settlement, ksh, name_match, amenity_match))
    found.sort(key=lambda x: x[0])
    return found[:MAX_EXAMPLE_NEIGHBORS], ('POSSIBLE_SAME_FACILITY' if any(
        (f[0] <= 35 and f[7]) or (f[0] <= 100 and f[6]) for f in found) else '')


def scan_pbf(pbf, baseline_ids):
    """One streaming pass to collect candidate metadata and way node references."""
    try:
        import osmium
    except ImportError as e:
        raise RuntimeError('Install `osmium` into your PyCharm interpreter: python -m pip install osmium') from e
    wanted = set(SAMPLE_TARGETS)
    counts = Counter()
    missing = []
    node_ids_needed = set()

    class Handler(osmium.SimpleHandler):
        def __init__(self):
            super().__init__()
            self.scanned = 0

        def record(self, obj, kind):
            self.scanned += 1
            if self.scanned % 5_000_000 == 0:
                print(f'  PBF pass 1: {self.scanned:,} objects scanned...', flush=True)
            tags = obj.tags
            amenity = tags.get('amenity', '')
            if amenity not in wanted:
                return
            counts[(amenity, 'pbf_total')] += 1
            oid = f'{kind}/{obj.id}'
            if oid in baseline_ids:
                counts[(amenity, 'id_in_baseline')] += 1
                return
            counts[(amenity, 'missing_id')] += 1
            info = {
                'poi_id':oid, 'osm_type':kind, 'osm_id':int(obj.id),
                'amenity':amenity, 'name':tags.get('name', ''),
                'addr_city':tags.get('addr:city', ''),
                'addr_street':tags.get('addr:street', ''),
                'addr_housenumber':tags.get('addr:housenumber', ''),
                'operator':tags.get('operator', ''),
                'lat':None, 'lon':None,
                'object_version':str(obj.version),
                'object_timestamp':str(obj.timestamp) if obj.timestamp else '',
                'flags':tag_flags({t.k:t.v for t in tags}),
                'node_refs':[],
            }
            if kind == 'node':
                try:
                    if obj.location.valid():
                        info['lat'], info['lon'] = obj.location.lat, obj.location.lon
                except (ValueError, RuntimeError):
                    pass
            elif kind == 'way':
                info['node_refs'] = [int(n.ref) for n in obj.nodes]
                node_ids_needed.update(info['node_refs'])
            # Relation geometry is not inferred without assembling its members.
            missing.append(info)

        def node(self, o):
            self.record(o, 'node')
        def way(self, o):
            self.record(o, 'way')
        def relation(self, o):
            self.record(o, 'relation')

    Handler().apply_file(str(pbf))
    print(f'[1/4] Found {len(missing)} ID-missing objects. Way node refs to resolve: {len(node_ids_needed)}')

    # Second pass uses only the needed node coordinates, not a nationwide node cache.
    if node_ids_needed:
        coords = {}
        class NodeResolver(osmium.SimpleHandler):
            def __init__(self):
                super().__init__()
                self.scanned = 0

            def node(self, obj):
                self.scanned += 1
                if self.scanned % 5_000_000 == 0:
                    print(f'  PBF pass 2: {self.scanned:,} nodes scanned...', flush=True)
                if obj.id not in node_ids_needed:
                    return
                if obj.location.valid():
                    coords[int(obj.id)] = (obj.location.lat, obj.location.lon)
        NodeResolver().apply_file(str(pbf))
        for entry in missing:
            if entry['osm_type'] != 'way':
                continue
            points = [coords[r] for r in entry['node_refs'] if r in coords]
            if points:
                entry['lat'] = sum(y for y,x in points)/len(points)
                entry['lon'] = sum(x for y,x in points)/len(points)
            entry['geometry_coverage'] = f'{len(points)}/{len(entry["node_refs"])}'
        print(f'[2/4] Resolved coordinates for {len(coords)} referenced OSM nodes.')
    return missing, counts


def scan_original_xml(missing):
    """Check if these exact objects were already present in old FILTERED XML.
    Absence here is NOT evidence that the object did not exist historically.
    """
    if not LEGACY_XML.is_file():
        print('[3/4] No old filtered XML found; historical comparison skipped.')
        return False
    selected = {r['poi_id']:r for r in missing}
    context = ET.iterparse(LEGACY_XML, events=('start', 'end'))
    _, root = next(context)
    for event, elem in context:
        if event != 'end' or elem.tag not in ('node','way','relation'):
            # Keep child tags intact until their parent is complete.
            continue
        key = f'{elem.tag}/{elem.get("id")}'
        if key in selected:
            old_tags = {t.get('k'):t.get('v') for t in elem.findall('tag')}
            r = selected[key]
            r['present_in_old_filtered_osm'] = 'YES'
            r['old_amenity'] = old_tags.get('amenity','')
            r['old_name'] = old_tags.get('name','')
            r['old_version'] = elem.get('version','')
            r['old_timestamp'] = elem.get('timestamp','')
        root.clear()  # Essential: do not retain millions of emptied OSM elements in RAM.
    print('[3/4] Compared selected objects with the original filtered OSM XML.')
    return True


def stable_rank(entry):
    v = RANDOM_SEED + ':' + entry['poi_id']
    return hashlib.sha256(v.encode()).hexdigest()


def select_geographically_spread(rows, n):
    """Deterministic selection: spread across coarse geographical bins."""
    pool = sorted((r for r in rows if r['lat'] is not None and r['lon'] is not None), key=stable_rank)
    picked = []
    used_cells = set()
    for r in pool:
        cell = (math.floor(r['lat']*2), math.floor(r['lon']*2))
        if cell not in used_cells:
            picked.append(r)
            used_cells.add(cell)
            if len(picked) == n:
                return picked
    chosen = {r['poi_id'] for r in picked}
    for r in pool:
        if r['poi_id'] not in chosen:
            picked.append(r)
            if len(picked) == n:
                break
    return picked


def main():
    pbf = find_pbf()
    baseline_ids, grid = baseline_index()
    print('Baseline POIs:', len(baseline_ids))
    print('OSM PBF:', pbf)
    missing, counts = scan_pbf(pbf, baseline_ids)
    historical_check = scan_original_xml(missing)

    # The preparation catalog is OPTIONAL: it distinguishes lost-in-export from
    # never-in-original-catalog cases, without assuming either is a bug.
    original_ids = None
    if ORIGINAL_CATALOG.is_file():
        original_ids = {r.get('poi_id','') for r in read_csv(ORIGINAL_CATALOG)}

    for row in missing:
        row.setdefault('present_in_old_filtered_osm', 'NO' if historical_check else 'NOT_CHECKED')
        row.setdefault('old_amenity','')
        row.setdefault('old_name','')
        row.setdefault('old_version','')
        row.setdefault('old_timestamp','')
        row.setdefault('geometry_coverage','1/1' if row['osm_type']=='node' else '')
        row['present_in_original_catalog'] = (
            'YES' if row['poi_id'] in original_ids else 'NO'
        ) if original_ids is not None else 'NOT_CHECKED'
        nearby, potential_dup = neighbor_evidence(row, grid)
        row['nearby_count_within_120m'] = len(nearby)
        row['nearest_poi_id'] = nearby[0][1] if nearby else ''
        row['nearest_distance_m'] = round(nearby[0][0],1) if nearby else ''
        row['nearest_name'] = nearby[0][2] if nearby else ''
        row['nearest_amenity'] = nearby[0][3] if nearby else ''
        row['nearest_settlement'] = nearby[0][4] if nearby else ''
        row['nearest_ksh_code'] = nearby[0][5] if nearby else ''
        row['nearby_possible_duplicate'] = potential_dup
        if row['flags']:
            review = 'CHECK_INACTIVE_OR_ACCESS'
        elif potential_dup:
            review = 'POSSIBLE_SAME_FACILITY_DIFFERENT_OSM_ID'
        elif row['present_in_original_catalog']=='YES':
            review = 'ORIGINAL_CATALOG_BUT_NOT_FINAL_EXPORT'
        elif row['present_in_old_filtered_osm']=='YES' and row['old_amenity']==row['amenity']:
            review = 'IN_OLD_FILTERED_OSM_CHECK_PIPELINE'
        elif row['present_in_old_filtered_osm']=='YES':
            review = 'OLD_OBJECT_CHANGED_TAGS'
        else:
            review = 'UNKNOWN_SNAPSHOT_OR_FILTERING_DIFFERENCE'
        row['initial_review_label'] = review
        row['osm_url'] = 'https://www.openstreetmap.org/' + row['poi_id']
        row['manual_decision'] = ''
        row['manual_notes'] = ''
        # Saving only relevant tags limits the output file size.
        row.pop('node_refs', None)

    # Geographic diversity and category-specific sample quotas.
    sample = []
    for tag, n in SAMPLE_TARGETS.items():
        selected = select_geographically_spread([r for r in missing if r['amenity']==tag], n)
        sample.extend(selected)
        print(f'  {tag}: sampled {len(selected)} / requested {n}')

    fields = [
        'amenity','poi_id','osm_type','name','lat','lon','addr_city','addr_street',
        'addr_housenumber','operator','object_version','object_timestamp',
        'flags','geometry_coverage','present_in_old_filtered_osm','old_amenity',
        'old_name','old_version','old_timestamp','present_in_original_catalog',
        'nearby_count_within_120m','nearest_poi_id','nearest_distance_m','nearest_name',
        'nearest_amenity','nearest_settlement','nearest_ksh_code','nearby_possible_duplicate',
        'initial_review_label','osm_url','manual_decision','manual_notes'
    ]
    OUT.mkdir(parents=True, exist_ok=True)
    write_csv(OUT / '01_full_category_inventory.csv', missing, fields)
    write_csv(OUT / '02_sample_for_manual_review.csv', sample, fields)

    summary = []
    for tag in SAMPLE_TARGETS:
        sub = [r for r in missing if r['amenity']==tag]
        labels = Counter(r['initial_review_label'] for r in sub)
        summary.append({
            'amenity':tag,
            'pbf_total':counts[(tag,'pbf_total')],
            'baseline_by_id':counts[(tag,'id_in_baseline')],
            'missing_by_id':counts[(tag,'missing_id')],
            'present_in_old_filtered_xml':sum(r['present_in_old_filtered_osm']=='YES' for r in sub),
            'present_in_original_catalog':sum(r['present_in_original_catalog']=='YES' for r in sub),
            'possible_duplicate_by_proximity':sum(bool(r['nearby_possible_duplicate']) for r in sub),
            'lifecycle_or_access_flags':sum(bool(r['flags']) for r in sub),
            'missing_coordinates':sum(r['lat'] is None for r in sub),
            'sampled':sum(r['amenity']==tag for r in sample),
            'review_label_breakdown':'; '.join(f'{k}:{v}' for k,v in sorted(labels.items())),
        })
    write_csv(OUT / '03_category_gap_summary.csv', summary,
              ['amenity','pbf_total','baseline_by_id','missing_by_id',
               'present_in_old_filtered_xml','present_in_original_catalog',
               'possible_duplicate_by_proximity','lifecycle_or_access_flags',
               'missing_coordinates','sampled','review_label_breakdown'])

    notes = [
        'PanSim 20 - sampled gaps in already-supported OSM categories',
        f'PBF: {pbf}',
        f'Baseline: {BASELINE}',
        f'Old filtered XML compared: {historical_check} ({LEGACY_XML})',
        f'Original preparation catalog compared: {original_ids is not None} ({ORIGINAL_CATALOG})',
        f'Random seed for deterministic sample: {RANDOM_SEED}',
        f'Sample targets: {SAMPLE_TARGETS}',
        'Missing by OSM ID is not missing as a real-world institution.',
        'The old filtered XML is not the old FULL extract. Absence does not prove recent creation.',
        'PBF object timestamp is a last-edit timestamp, not a documented full extract date.',
        'Nearest-neighbor proximity suggests possible duplicates, not proven identical sites.',
        'Way coordinates use mean of available nodes. Relations are kept with no geometry.',
        'An OSM feature may be outside Hungary even if within the downloaded PBF extract.',
        'The script does not verify the facility is operating or PanSim compatible.',
        'No national POI data were modified. Review sampled entries manually before action.',
    ]
    (OUT / '04_method_notes.txt').write_text('\n'.join(notes)+'\n', encoding='utf-8')
    print('\nSummary:')
    for row in summary:
        print(f" {row['amenity']}: {row['pbf_total']} in PBF, "
              f"{row['missing_by_id']} ID-missing, "
              f"{row['present_in_old_filtered_xml']} in old filtered XML, "
              f"{row['possible_duplicate_by_proximity']} possible near duplicates")
    print('Output:', OUT)


if __name__ == '__main__':
    main()
