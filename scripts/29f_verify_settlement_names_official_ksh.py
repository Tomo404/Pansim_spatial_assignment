# -*- coding: utf-8 -*-
"""29f - Orszagos telepulesnev ellenorzes HIVATALOS KSH Helysegnevtarral.

A 29e CSV-ket ellenorzi; az eredeti PanSim agent-, POI- es munkahely-adatokat
nem irja felul. Online csak egyszer, az aktualis KSH Excel letoltesere csatlakozik.
A KSH Excel a data/reference/hnt_letoltes_2026.xlsx fajlban gyorsitotarazodik.

Futtatas a projekt gyokerebol:
  pip install openpyxl
  python scripts/29f_verify_settlement_names_official_ksh.py
  python scripts/29f_verify_settlement_names_official_ksh.py --refresh
  python scripts/29f_verify_settlement_names_official_ksh.py --ksh-file data/reference/hnt_letoltes_2026.xlsx

A KSH hitelesites nem bizonyitja, hogy a munkahelygeneralo tenylegesen helyes
celtelepulest rendelt az agenshez. A nevegyegyezes es az eredeti generalt
adatok helyessege KULON kerdesek.
"""
from __future__ import annotations

import argparse
import csv
import difflib
import re
import unicodedata
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_KSH = ROOT / 'data' / 'reference' / 'hnt_letoltes_2026.xlsx'
KSH_URL = 'https://www.ksh.hu/docs/helysegnevtar/hnt_letoltes_2026.xlsx'
SRC_DIR = ROOT / 'outputs' / 'national_poi_readiness_29e'
AUDIT_29E = SRC_DIR / '04_city_resolution_audit_29e.csv'
WORKPLACES_29E = SRC_DIR / '02_national_workplace_inventory_29e.csv'
OUT_DIR = ROOT / 'outputs' / 'national_city_ksh_validation_29f'

# Ezeket kozvetlenul a 29e-ben hasznalt KSH-megfeleltetes ellenorzesi pontjaikent
# alkalmazzuk. Hibas hivatalos-adat oszlop detektalasanak kockazatat csokkentik.
REFERENCE = {
    'Győr': '25584', 'Debrecen': '15130', 'Komló': '26408',
    'Kömlő': '14535', 'Komoró': '27146', 'Kömörő': '23612',
    'Őrbottyán': '8545',
}


def plain(s):
    return ' '.join(str(s or '').strip().casefold().split())


def name_key(s):
    """Csak a tipikus hosszu maganhangzo-vesztest engedi meg: ő/o es ű/u.

    Komló (komló) es Kömlő (kömlo) kulonbozo kulcs marad!
    """
    return plain(s).replace('ő', 'o').replace('ű', 'u')


def header_key(s):
    s = unicodedata.normalize('NFKD', plain(s))
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return re.sub(r'[^a-z0-9]+', ' ', s).strip()


def ksh_clean(v):
    if v is None or isinstance(v, bool):
        return ''
    if isinstance(v, (int, float)):
        if not (0 < v < 100000) or int(v) != v:
            return ''
        return str(int(v))
    s = str(v).strip()
    if re.fullmatch(r'\d{1,5}(?:\.0+)?', s):
        return str(int(float(s)))
    return ''


def open_csv(path):
    return path.open('r', encoding='utf-8-sig', newline='')


def write_csv(path, rows, fieldnames):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)


def download_ksh(target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        KSH_URL,
        headers={'User-Agent': 'Mozilla/5.0 (PanSim; academic data verification)',
                 'Accept': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,*/*'}
    )
    temp = target.with_name(target.name + '.part')
    try:
        with urllib.request.urlopen(req, timeout=35) as res, temp.open('wb') as out:
            while True:
                block = res.read(1024 * 1024)
                if not block:
                    break
                out.write(block)
        with temp.open('rb') as f:
            if f.read(2) != b'PK':
                raise ValueError('A KSH valasza nem ervenyes XLSX (ZIP) formatum.')
        temp.replace(target)
    except Exception:
        temp.unlink(missing_ok=True)
        raise


def determine_columns(head, examples):
    """Helysegnev + torzsszam oszlopot felismeri, de NEM talalgat vakon."""
    nh = [header_key(x) for x in head]
    name_options = [i for i, h in enumerate(nh)
                    if ('helyseg' in h and ('megnevez' in h or 'nev' in h))
                    or h in {'telepules neve', 'telepules megnevezese', 'helyseg'}]
    code_options = [i for i, h in enumerate(nh)
                    if ('torzsszam' in h or 'ksh kod' in h or 'telepulesazonosito' in h)]
    if not name_options:
        return None
    name_col = name_options[0]
    if code_options:
        return name_col, code_options[0]
    # Fallback: egy 2026-os KSH Excel oszlopnevenek elterese eseten a referencia
    # varosok 2026-os torzsszamai alapjan is kiderithetjuk a kod oszlopat.
    # Csak legalabb 4 egyszerre megfelelo referencia eseten fogadjuk el.
    scores = Counter()
    for row in examples:
        if len(row) <= name_col:
            continue
        name = str(row[name_col] or '').strip()
        expected = REFERENCE.get(name)
        if not expected:
            continue
        for j, val in enumerate(row):
            if j != name_col and ksh_clean(val) == expected:
                scores[j] += 1
    if scores and scores.most_common(1)[0][1] >= 4:
        return name_col, scores.most_common(1)[0][0]
    return None


def read_hnt(path: Path, min_count=3000):
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise RuntimeError('Hianyzik az openpyxl. Telepites: pip install openpyxl') from exc
    wb = load_workbook(path, read_only=True, data_only=True)
    candidates = []
    try:
        for ws in wb.worksheets:
            # A HNT a nyito, leiro sorok utan tartalmazza a fejlécet.
            head_rows = []
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i >= 18:
                    break
                head_rows.append(tuple(row))
            chosen = None
            for i, head in enumerate(head_rows):
                # For code fallback evidence, use a limited full pass only if necessary.
                guess = determine_columns(head, ())
                if guess:
                    chosen = (i, guess[0], guess[1])
                    break
            if chosen is None:
                continue
            start, name_col, code_col = chosen
            entries = {}
            duplicate_name_ksh = defaultdict(set)
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i <= start:
                    continue
                if max(name_col, code_col) >= len(row):
                    continue
                name = str(row[name_col] or '').strip()
                code = ksh_clean(row[code_col])
                if not name or not code:
                    continue
                duplicate_name_ksh[name].add(code)
                entries[(name, code)] = None
            n_codes = len({c for _, c in entries})
            candidates.append((n_codes, ws.title, entries, duplicate_name_ksh))
    finally:
        wb.close()
    if not candidates:
        raise RuntimeError('A KSH Excelben nem talaltam egyertelmu helységnev es torzsszam fejlecet. '
                           'Kerlek, ne hasznald feltetelezett automatikus hozzarendelessel.')
    n_codes, sheet, entries, duplicates = max(candidates, key=lambda v: v[0])
    if n_codes < min_count:
        raise RuntimeError(f'A felismert {sheet!r} munkalap csak {n_codes} kulonbozo KSH-kodot '
                           'tartalmaz; ez nem teljes orszagos HNT. Ellenorizd a letoltott fajlt.')
    actual = defaultdict(set)
    for name, code in entries:
        actual[plain(name)].add(code)
    for name, expected in REFERENCE.items():
        if expected not in actual.get(plain(name), set()):
            raise RuntimeError(f'A KSH adattabla vagy a kod-oszlop felismerese gyanus: '
                               f'{name} nem a vart {expected} azonosítóval szerepel.')
    return sheet, sorted(entries), duplicates


def build_name_index(entries):
    exact = defaultdict(set)
    tolerant = defaultdict(set)
    code_names = defaultdict(set)
    for name, code in entries:
        exact[plain(name)].add((name, code))
        tolerant[name_key(name)].add((name, code))
        code_names[code].add(name)
    return exact, tolerant, code_names


def match_name(name, old_code, exact, tolerant):
    p = plain(name)
    if re.search(r'budapest\s+\d{1,2}\.+\s*ker', p):
        return old_code, '', 'BUDAPEST_DISTRICT_FROM_29E_NOT_VERIFIED_BY_HNT', ''
    choices = exact.get(p, set())
    method = 'OFFICIAL_EXACT'
    if not choices:
        choices = tolerant.get(name_key(name), set())
        method = 'OFFICIAL_LONG_VOWEL_FALLBACK'
    if len({code for _, code in choices}) == 1:
        name2, code = sorted(choices)[0]
        if old_code and code != old_code:
            return old_code, name2, 'OFFICIAL_CONFLICT_REVIEW', code
        return code, name2, method, ''
    if len({code for _, code in choices}) > 1:
        return old_code, '', 'AMBIGUOUS_OFFICIAL_NAME', '|'.join(sorted({code for _, code in choices}))
    return old_code, '', 'NOT_FOUND_IN_OFFICIAL_GAZETTEER_REVIEW', ''


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--ksh-file', type=Path, default=DEFAULT_KSH)
    ap.add_argument('--refresh', action='store_true', help='Friss KSH Excel letoltes, cache felulirasaval')
    ap.add_argument('--no-network', action='store_true', help='Csak a mar elerheto KSH Excel hasznalata')
    args = ap.parse_args()
    ksh_path = args.ksh_file if args.ksh_file.is_absolute() else ROOT / args.ksh_file
    if not AUDIT_29E.is_file() or not WORKPLACES_29E.is_file():
        raise FileNotFoundError(f'29e bemeneti fajlok hianyoznak: {AUDIT_29E}, {WORKPLACES_29E}')
    if args.refresh or not ksh_path.exists():
        if args.no_network:
            raise FileNotFoundError(f'KSH HNT Excel nem talalhato: {ksh_path}')
        print('Letoltom a KSH 2026-os hivatalos helységnevtarat...')
        try:
            download_ksh(ksh_path)
        except (OSError, urllib.error.URLError, ValueError) as e:
            raise RuntimeError('A KSH Excel automatikus letoltese nem sikerult: '
                               f'{e}\nToltsd le bongeszoben: {KSH_URL}\n'
                               f'Masold ide: {ksh_path}\nMajd futtasd ujra.') from e
    print('KSH 2026 helységnevtar feldolgozasa:', ksh_path)
    sheet, entries, dup = read_hnt(ksh_path)
    exact, tolerant, codes = build_name_index(entries)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    write_csv(OUT_DIR/'04_ksh_canonical_settlements_29f.csv',
              ({'official_city_name': n, 'ksh_code': c} for n,c in entries),
              ['official_city_name','ksh_code'])

    with open_csv(AUDIT_29E) as f:
        source_rows = list(csv.DictReader(f))
    decision = {}
    summary = Counter()
    city_rows = []
    problems = []
    names_for_suggest = sorted({n for n,_ in entries})
    for r in source_rows:
        raw = r['work_city_original']
        previous = ksh_clean(r.get('resolved_ksh_29e', ''))
        code, canonical, status, other = match_name(raw, previous, exact, tolerant)
        if status == 'NOT_FOUND_IN_OFFICIAL_GAZETTEER_REVIEW':
            suggestions = '|'.join(difflib.get_close_matches(raw, names_for_suggest, n=3, cutoff=0.79))
        else:
            suggestions = ''
        d = {
            'raw_city': raw, 'workers': r.get('worker_count', ''),
            'ksh_29e': previous, 'ksh_29f': code,
            'official_city': canonical, 'verification_29f': status,
            'official_candidate_if_conflict': other, 'nonbinding_name_suggestions': suggestions,
        }
        decision[raw] = d
        summary[status] += int(r.get('worker_count') or 0)
        city_rows.append(d)
        if status in {'OFFICIAL_CONFLICT_REVIEW','AMBIGUOUS_OFFICIAL_NAME',
                      'NOT_FOUND_IN_OFFICIAL_GAZETTEER_REVIEW'}:
            problems.append(d)
    cols = ['raw_city','workers','ksh_29e','ksh_29f','official_city',
            'verification_29f','official_candidate_if_conflict','nonbinding_name_suggestions']
    write_csv(OUT_DIR/'01_city_official_validation_29f.csv', city_rows, cols)
    write_csv(OUT_DIR/'03_manual_review_official_disagreements_29f.csv', problems, cols)

    # Visszakeresheto, egyszeru WP -> KSH kimenet az orszagos POI hozzarendeleshez.
    # Eltérés esetén NEM csereli le a regi KSH-t, review statuszban marad.
    counts = Counter()
    outwork = OUT_DIR/'02_workplace_ksh_mapping_29f.csv'
    with open_csv(WORKPLACES_29E) as f, outwork.open('w',encoding='utf-8-sig',newline='') as g:
        fields = ['workplace_id','work_city_original','workers','teaor',
                  'ksh_29f','official_city','verification_29f']
        w = csv.DictWriter(g, fieldnames=fields)
        w.writeheader()
        for row in csv.DictReader(f):
            d = decision.get(row.get('workplace_city',''))
            if d is None:
                raise RuntimeError(f'Hiányzik a 29e auditbol a munkahelyi varos: '
                                   f"{row.get('workplace_city')!r}")
            n = int(row.get('workers') or 0)
            counts['workplaces'] += 1
            counts['workers'] += n
            if d['verification_29f'].startswith('OFFICIAL_') and 'REVIEW' not in d['verification_29f']:
                counts['officially_verified_workers'] += n
            elif d['verification_29f'].startswith('BUDAPEST_DISTRICT'):
                counts['previous_district_workers'] += n
            else:
                counts['review_workers'] += n
            w.writerow({
                'workplace_id': row['workplace_id'],
                'work_city_original':row.get('workplace_city',''),
                'workers':n, 'teaor':row.get('teaor',''),
                'ksh_29f':d['ksh_29f'], 'official_city':d['official_city'],
                'verification_29f':d['verification_29f']})

    lines = [
        '29f - HIVATALOS KSH 2026 TELEPULESNEV ELLENORZES (NEM POI-KIOSZTAS)',
        f'KSH XLSX forras: {KSH_URL}',
        f'Fajl: {ksh_path}', f'Munkalap: {sheet}',
        f'Hivatalos nev-kod parok: {len(entries)}; egyedi kodok: {len(codes)}',
        f'29e egyedi munkacel varosnevek: {len(city_rows)}',
        f'Munkahelyek: {counts["workplaces"]}; dolgozok: {counts["workers"]}',
        f'Hivatalosan ellenorzott, nem-budapesti dolgozok: {counts["officially_verified_workers"]}',
        f'Budapesti keruleti KSH 29e-bol orokolve: {counts["previous_district_workers"]}',
        f'Meg mindig manual review-t igenylo dolgozok: {counts["review_workers"]}',
        'Feloldas oka szerinti dolgozoszamok:',
        *[f'  {key}: {n}' for key,n in sorted(summary.items())],
        'FONTOS: A Budapest keruleti KSH azonosito nem a KSH helységnevtar '
        'telepules-szintu listajabol kerult megerositesre.',
        'A 144-es eredeti agentelemeket, OSM-et, ZIP-et es a 29e eredmenyeket nem modositottuk.',
        'A nevek KSH validacioja nem igazolja a nagy helyi/ingazasi aranyok hitelesseget.'
    ]
    report = OUT_DIR/'05_report_hu_29f.txt'
    report.write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print('\n'.join(lines))

if __name__ == '__main__':
    main()
