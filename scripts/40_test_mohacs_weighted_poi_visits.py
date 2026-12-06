
# -*- coding: utf-8 -*-
"""
40 - Mohacsi, tavolsaggal sulyozott POI-valasztasi TESZT.

Bemenetek:
- 39: agents es locations JSON
- 28: teljes orszagos POI tabla
- PanSim locationTypes.json

Nem modositja a 157-es agenslistat, a munkahelyeket
vagy a PanSim konfiguracioit.

Python 3.10+, csak standard library.
"""

from pathlib import Path
from collections import Counter, defaultdict
import csv
import gzip
import json
import math
import random


ROOT = Path(__file__).resolve().parents[1]

AGENTS_39 = (
    ROOT / "outputs/mohacs_pansim_integration_39"
    / "02_agent_location_preview_39.json"
)
LOCATIONS_39 = (
    ROOT / "outputs/mohacs_pansim_integration_39"
    / "01_locations_draft_39.json"
)
POIS_28 = (
    ROOT / "outputs/national_registry_first_sites_28"
    / "01_national_poi_registry_primary.csv"
)
LOCATION_TYPES = (
    ROOT / "data/pansim_reference/config/locationTypes.json"
)

OUT = ROOT / "outputs/mohacs_weighted_visits_40"

# Elso tesztparameterek - kesobb kalibralhatok.
RADIUS_KM = {
    5: 5.0,
    6: 8.0,
    7: 4.0,
    8: 5.0,
    9: 8.0,
    10: 8.0
}

DECAY_KM = {
    5: 1.2,
    6: 2.5,
    7: 1.0,
    8: 1.5,
    9: 3.0,
    10: 2.5
}

MAX_OPTIONS = 8
GRID_DEGREES = 0.02
SAMPLE_AGENTS_PER_TYPE = 2
SEED = 40
MOHACS_KSH = "23959"


def load_json(path):
    if not path.is_file():
        raise FileNotFoundError(f"Hianyzo bemenet: {path}")

    with path.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def csv_rows(path):
    if not path.is_file():
        raise FileNotFoundError(f"Hianyzo POI allomany: {path}")

    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)

        required = {
            "site_id", "pansim_type",
            "latitude", "longitude"
        }

        missing = required - set(reader.fieldnames or [])

        if missing:
            raise ValueError(
                f"Hianyzo oszlopok a 28-asban: {sorted(missing)}"
            )

        yield from reader


def write_csv(path, fields, records):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(records)


def number(value):
    try:
        v = float(str(value or "").replace(",", "."))
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def valid_hu(lon, lat):
    return (
        lon is not None
        and lat is not None
        and 16 <= lon <= 23
        and 45 <= lat <= 49
    )


def cell(lat, lon):
    return (
        math.floor(lat / GRID_DEGREES),
        math.floor(lon / GRID_DEGREES)
    )


def haversine(lat1, lon1, lat2, lon2):
    a1, a2 = math.radians(lat1), math.radians(lat2)
    dlat = a2 - a1
    dlon = math.radians(lon2 - lon1)

    h = (
        math.sin(dlat / 2) ** 2
        + math.cos(a1) * math.cos(a2)
        * math.sin(dlon / 2) ** 2
    )

    return 12742.0176 * math.asin(
        min(1.0, math.sqrt(max(0.0, h)))
    )


def main():

    if MAX_OPTIONS < 1:
        raise ValueError("MAX_OPTIONS legyen legalabb 1.")

    if any(
        RADIUS_KM[t] <= 0 or DECAY_KM[t] <= 0
        for t in RADIUS_KM
    ):
        raise ValueError(
            "A sugar es a lecsengesi parameter legyen pozitiv."
        )

    OUT.mkdir(parents=True, exist_ok=True)

    locs = load_json(LOCATIONS_39)["places"]
    agents = load_json(AGENTS_39)["agents"]

    type_names = {
        int(t["ID"]): t["name"]
        for t in load_json(LOCATION_TYPES)["types"]
    }

    print("40 - MOHACSI SULYOZOTT POI-VALASZTAS")
    print("Az eredeti adatok valtozatlanok.\n")

    # --------------------------------------------------
    # 1. Meglevo PanSim helyszinek
    # --------------------------------------------------

    places = {}

    for p in locs:
        pid = str(p["ID"])

        if pid in places:
            raise ValueError(
                f"Ismetlodo helyszinazonosito: {pid}"
            )

        coord = p["coordinates"]

        if (
            len(coord) != 2
            or not valid_hu(number(coord[0]), number(coord[1]))
        ):
            raise ValueError(
                f"Hibas 39-es koordinata: {pid}"
            )

        places[pid] = p

    # --------------------------------------------------
    # 2. Orszagos POI-k terindexe
    # --------------------------------------------------

    index = defaultdict(list)
    site_info = {}
    poi_counter = Counter()

    print("28-as POI tabla beolvasasa...")

    for r in csv_rows(POIS_28):

        sid = str(r.get("site_id", "")).strip()

        if not sid or sid in site_info:
            raise ValueError(
                f"Ures vagy ismetlodo site_id: {sid!r}"
            )

        typ_text = str(r.get("pansim_type", "")).strip()

        if not typ_text.isdigit():
            raise ValueError(
                f"Hibas POI tipus: {sid}: {typ_text}"
            )

        typ = int(typ_text)

        # Csak szabadon valaszthato alkalmi helyszinek.
        if typ not in RADIUS_KM:
            continue

        lon = number(r.get("longitude"))
        lat = number(r.get("latitude"))

        if not valid_hu(lon, lat):
            poi_counter["skipped_invalid_coordinates"] += 1
            continue

        p = {
            "id": sid,
            "type": typ,
            "lon": lon,
            "lat": lat,
            "source": r.get("source", ""),
            "name": r.get("name", ""),
            "geo_quality": r.get("geo_quality", ""),
            "ksh": str(
                r.get("settlement_ksh_code", "")
            ).strip()
        }

        site_info[sid] = p

        i, j = cell(lat, lon)
        index[(typ, i, j)].append(p)

        poi_counter["indexed"] += 1

    print(
        f"Beindexelt alkalmi POI-k: "
        f"{poi_counter['indexed']:,}"
    )

    # --------------------------------------------------
    # 3. Sugaras terindex-kereses
    # --------------------------------------------------

    # Az azonos GHSL-cellaban levo otthonok
    # azonos kozeli POI-keszletet kapnak.
    cache = {}

    def nearby(lon, lat, typ):

        cache_key = (lon, lat, typ)

        if cache_key in cache:
            return cache[cache_key]

        radius = RADIUS_KM[typ]

        dlat = radius / 110.0
        dlon = radius / (
            111.0 * max(
                0.10,
                math.cos(math.radians(lat))
            )
        )

        row0, col0 = cell(
            lat - dlat, lon - dlon
        )
        row1, col1 = cell(
            lat + dlat, lon + dlon
        )

        matches = []

        for i in range(row0, row1 + 1):
            for j in range(col0, col1 + 1):

                for p in index.get((typ, i, j), ()):

                    d = haversine(
                        lat, lon,
                        p["lat"], p["lon"]
                    )

                    if d <= radius + 1e-9:
                        matches.append((d, p))

        # Determinisztikus sorrend.
        matches.sort(
            key=lambda x: (
                x[0],
                x[1]["id"]
            )
        )

        cache[cache_key] = matches[:MAX_OPTIONS]
        return cache[cache_key]

    # --------------------------------------------------
    # 4. Reprodukalhato mintagensek
    # --------------------------------------------------

    by_agent_type = defaultdict(list)
    agent_ids = set()

    for a in agents:

        aid = str(a["agent_id"])

        if not aid or aid in agent_ids:
            raise ValueError(
                f"Ures vagy duplikalt agent_id: {aid}"
            )

        agent_ids.add(aid)

        by_agent_type[
            int(a["typeID"])
        ].append(aid)

    rng = random.Random(SEED)
    example_ids = set()

    for tid, ids in sorted(by_agent_type.items()):
        selected = rng.sample(
            ids,
            min(SAMPLE_AGENTS_PER_TYPE, len(ids))
        )
        example_ids.update(selected)

    # --------------------------------------------------
    # 5. Sulyozott POI-jeloltek
    # --------------------------------------------------

    stats = defaultdict(Counter)

    site_demand = defaultdict(float)
    site_uniform = defaultdict(float)
    site_first = Counter()

    examples = []
    missing = []
    checks = Counter()
    active_agents = set()
    expected_demand_by_type = Counter()

    fields = [
        "agent_id",
        "agent_typeID",
        "activity_typeID",
        "candidate_rank",
        "site_id",
        "distance_km",
        "selection_probability",
        "source",
        "geo_quality",
        "site_ksh"
    ]

    full_path = (
        OUT / "01_weighted_candidates_40.csv.gz"
    )

    # A nagy jelolttabla tomoritve kerul kiirasra.
    with gzip.open(
        full_path,
        "wt",
        encoding="utf-8-sig",
        newline=""
    ) as stream:

        writer = csv.DictWriter(
            stream,
            fieldnames=fields
        )
        writer.writeheader()

        for n, a in enumerate(agents, 1):

            aid = str(a["agent_id"])
            tid = int(a["typeID"])
            refs = a.get("locations", [])

            homes = [
                r for r in refs
                if int(r["typeID"]) == 2
            ]

            if len(homes) != 1:
                raise ValueError(
                    f"Nem pontosan egy otthoni kapcsolat: {aid}"
                )

            home_id = homes[0]["locID"]

            if (
                home_id not in places
                or int(places[home_id]["type"]) != 2
            ):
                raise ValueError(
                    f"Hibas otthoni hivatkozas: {aid}"
                )

            lon, lat = places[
                home_id
            ]["coordinates"]

            # A 39-es alapjan az agens altal
            # igenyelt alkalmi helyszintipusok.
            needed = sorted({
                int(ref["typeID"])
                for ref in refs
                if int(ref["typeID"]) in RADIUS_KM
            })

            if needed:
                active_agents.add(aid)

            for typ in needed:

                s = stats[(tid, typ)]
                s["requested"] += 1

                hits = nearby(lon, lat, typ)

                if not hits:
                    s["no_poi"] += 1

                    missing.append({
                        "agent_id": aid,
                        "agent_typeID": tid,
                        "activity_typeID": typ,
                        "radius_km": RADIUS_KM[typ],
                        "reason": "NO_POI_WITHIN_RADIUS"
                    })
                    continue

                # -------------------------------------
                # Exponencialis tavolsagsulyozas
                # -------------------------------------

                d0 = DECAY_KM[typ]

                # A legkisebb tavolsag kivonasa
                # numerikusan stabilabb, es nem
                # valtoztatja meg a valoszinusegeket.
                weights = [
                    math.exp(
                        -(dist - hits[0][0]) / d0
                    )
                    for dist, _ in hits
                ]

                norm = math.fsum(weights)

                probabilities = [
                    w / norm
                    for w in weights
                ]

                psum = math.fsum(probabilities)

                if abs(psum - 1.0) > 1e-10:
                    raise ValueError(
                        f"Valoszinusegi osszeg nem 1: "
                        f"{aid}/{typ}"
                    )

                if any(
                    probabilities[i] + 1e-12
                    < probabilities[i + 1]
                    for i in range(
                        len(probabilities) - 1
                    )
                ):
                    raise ValueError(
                        f"Nem monoton tavolsagsulyok: "
                        f"{aid}/{typ}"
                    )

                # Varhato tavolsag a ket modszerrel.
                avg_weighted = math.fsum(
                    d * p
                    for (d, _), p
                    in zip(hits, probabilities)
                )

                avg_uniform = (
                    math.fsum(
                        d for d, _ in hits
                    ) / len(hits)
                )

                if avg_weighted > avg_uniform + 1e-9:
                    raise ValueError(
                        f"A sulyozas noveli a varhato tavolsagot: "
                        f"{aid}/{typ}"
                    )

                s["covered"] += 1
                s["options"] += len(hits)

                s["distance_weighted_sum"] += (
                    avg_weighted
                )
                s["distance_uniform_sum"] += (
                    avg_uniform
                )
                s["nearest_probability_sum"] += (
                    probabilities[0]
                )

                s["effective_options_sum"] += (
                    1.0 / math.fsum(
                        p * p for p in probabilities
                    )
                )

                expected_demand_by_type[typ] += 1

                # Jeloltek kiirasa.
                for rank, ((dist, p), prob) in enumerate(
                    zip(hits, probabilities), 1
                ):

                    output = {
                        "agent_id": aid,
                        "agent_typeID": tid,
                        "activity_typeID": typ,
                        "candidate_rank": rank,
                        "site_id": p["id"],
                        "distance_km": f"{dist:.5f}",
                        "selection_probability": f"{prob:.10f}",
                        "source": p["source"],
                        "geo_quality": p["geo_quality"],
                        "site_ksh": p["ksh"]
                    }

                    writer.writerow(output)

                    if aid in example_ids:
                        examples.append({
                            **output,
                            "site_name": p["name"]
                        })

                    key = (typ, p["id"])

                    site_demand[key] += prob

                    site_uniform[key] += (
                        1.0 / len(hits)
                    )

                    if rank == 1:
                        site_first[key] += 1

                    if (
                        p["ksh"]
                        and p["ksh"] != MOHACS_KSH
                    ):
                        checks[
                            "candidate_rows_other_ksh"
                        ] += 1

                    checks["candidate_rows"] += 1

                checks["groups_processed"] += 1

            if n % 5000 == 0:
                print(
                    f"Agensek feldolgozva: "
                    f"{n:,} / {len(agents):,}"
                )

    # --------------------------------------------------
    # 6. Osszesites agens- es helyszintipus szerint
    # --------------------------------------------------

    summary = []

    for (tid, typ), s in sorted(stats.items()):

        n = s["covered"]

        summary.append({
            "agent_typeID": tid,
            "activity_typeID": typ,
            "activity_name": type_names.get(typ, ""),
            "agents_requesting_type": int(s["requested"]),
            "agents_with_candidates": int(n),
            "agents_without_candidates": int(s["no_poi"]),
            "mean_candidates": (
                round(s["options"] / n, 3)
                if n else ""
            ),
            "weighted_mean_km": (
                round(s["distance_weighted_sum"] / n, 4)
                if n else ""
            ),
            "uniform_mean_km": (
                round(s["distance_uniform_sum"] / n, 4)
                if n else ""
            ),
            "mean_nearest_probability": (
                round(s["nearest_probability_sum"] / n, 4)
                if n else ""
            ),
            "mean_effective_options": (
                round(s["effective_options_sum"] / n, 4)
                if n else ""
            ),
            "radius_km": RADIUS_KM[typ],
            "decay_km": DECAY_KM[typ]
        })

    write_csv(
        OUT / "02_agent_type_summary_40.csv",
        list(summary[0]) if summary else [],
        summary
    )

    # --------------------------------------------------
    # 7. POI-k varhato terhelese
    # --------------------------------------------------

    site_rows = []

    for (typ, sid), value in site_demand.items():

        p = site_info[sid]

        site_rows.append({
            "activity_typeID": typ,
            "site_id": sid,
            "site_name": p["name"],
            "expected_weighted_choices": round(
                value, 5
            ),
            "expected_uniform_choices": round(
                site_uniform[(typ, sid)], 5
            ),
            "nearest_choice_agents": (
                site_first[(typ, sid)]
            ),
            "site_ksh": p["ksh"],
            "geo_quality": p["geo_quality"]
        })

    site_rows.sort(
        key=lambda r: (
            r["activity_typeID"],
            -r["expected_weighted_choices"],
            r["site_id"]
        )
    )

    write_csv(
        OUT / "03_site_expected_usage_40.csv",
        list(site_rows[0]) if site_rows else [],
        site_rows
    )

    # --------------------------------------------------
    # 8. Mintagensek es hianyok
    # --------------------------------------------------

    examples.sort(
        key=lambda r: (
            r["agent_typeID"],
            r["agent_id"],
            r["activity_typeID"],
            r["candidate_rank"]
        )
    )

    write_csv(
        OUT / "04_example_agent_probabilities_40.csv",
        list(examples[0])
        if examples else fields + ["site_name"],
        examples
    )

    write_csv(
        OUT / "05_uncovered_requests_40.csv",
        [
            "agent_id",
            "agent_typeID",
            "activity_typeID",
            "radius_km",
            "reason"
        ],
        missing
    )

    # --------------------------------------------------
    # 9. Varhato valasztasok megmaradasa
    # --------------------------------------------------

    conservation = {}

    for typ, n in sorted(
        expected_demand_by_type.items()
    ):

        observed = math.fsum(
            v
            for (t, _), v in site_demand.items()
            if t == typ
        )

        conservation[typ] = (
            abs(observed - n)
            < max(1e-5, n * 1e-9)
        )

    if not all(conservation.values()):
        raise ValueError(
            f"POI valasztasi osszegzes elter: "
            f"{conservation}"
        )

    # --------------------------------------------------
    # 10. Jelentes
    # --------------------------------------------------

    report = [
        "40 - MOHACSI TAVOLSAGSULYOZOTT POI TESZT",
        "",
        f"Pilot-agensek: {len(agents):,}",
        f"Erintett agensek alkalmi helyszinigennyel: "
        f"{len(active_agents):,}",
        f"Beindexelt ervenyes POI-k: "
        f"{poi_counter['indexed']:,}",
        f"Elvetett ervenytelen koordinatak: "
        f"{poi_counter['skipped_invalid_coordinates']:,}",
        f"Vizsgalt agens x helyszintipus kereskombinaciok: "
        f"{sum(s['requested'] for s in stats.values()):,}",
        f"Lefedett csoportok: "
        f"{checks['groups_processed']:,}",
        f"Sugaron belul POI nelkuli keresek: "
        f"{len(missing):,}",
        f"Kiirt sulyozott jeloltsorok: "
        f"{checks['candidate_rows']:,}",
        f"Eltero KSH kodu jeloltsorok: "
        f"{checks['candidate_rows_other_ksh']:,}",
        f"GHSL lakocella/tipus cache-bejegyzesek: "
        f"{len(cache):,}",
        "",
        "HELYSZINTIPUSONKENTI OSSZESITES:"
    ]

    for typ in sorted(RADIUS_KM):

        aggregate = Counter()

        for (atid, t), s in stats.items():
            if t == typ:
                aggregate.update(s)

        n = aggregate["covered"]

        if n:

            dw = (
                aggregate["distance_weighted_sum"] / n
            )
            du = (
                aggregate["distance_uniform_sum"] / n
            )
            pn = (
                aggregate["nearest_probability_sum"] / n
            )

            top_sites = [
                r for r in site_rows
                if r["activity_typeID"] == typ
            ]

            top_share = (
                top_sites[0][
                    "expected_weighted_choices"
                ] / n
                if top_sites else 0
            )

            report.append(
                f"  Type {typ}: "
                f"szukseges={aggregate['requested']:,}, "
                f"lefedett={n:,}, "
                f"hiany={aggregate['no_poi']:,}, "
                f"jelolt/agens="
                f"{aggregate['options']/n:.2f}, "
                f"atlagtav sulyozva={dw:.3f} km, "
                f"egyenletesen={du:.3f} km, "
                f"legkozelebbi atlag-P={pn:.1%}, "
                f"legterheltebb POI becsult reszesedese="
                f"{top_share:.1%}"
            )

        else:
            report.append(
                f"  Type {typ}: nincs lefedett keres."
            )

    report += [
        "",
        "ELLENORZESEK:",
        "  A jeloltek a keresesi sugaron belul vannak: OK",
        "  A valoszinusegek osszege csoportonkent 1: OK",
        "  A kozelebbi hely sulyozasa nem kisebb: OK",
        "  A sulyozott varhato tavolsag nem nagyobb: OK",
        "  A varhato valasztasok osszege megmarad: OK",
        "",
        "KORLATOK:",
        "- Egy hipotetikus valasztassal szamolunk",
        "  lefedett agensenkent es helyszintipusonkent.",
        "- Ez NEM tenyleges napi latogatas.",
        "- Az idozitest a PanSim rutinjai hatarozzak meg.",
        "- A PanSim agents.json formatuma nem tarol sulyt.",
        "- A 3/4/44 iskola/munkahely nem alkalmi celpont.",
        "- A 12/14 egeszsegugyi ellatas kulon modell.",
        "- A tavolsag legvonalbeli, GHSL cellakozepponttol.",
        "- Egyes POI koordinatak kozelito jelleguek.",
        "- A sugar, lecsenges es max jeloltszam",
        "  egyelore TESZTPARAMETER.",
        "- Helyszinkapacitast nem optimalizalunk.",
        "- A 39-es mohacsi pilot agenseit hasznaljuk.",
        "- Az eredeti allomanyok nem modosulnak."
    ]

    text = "\n".join(report) + "\n"

    (
        OUT / "06_report_hu_40.txt"
    ).write_text(
        text,
        encoding="utf-8"
    )

    print("\n" + text)
    print("Kimenet:", OUT)


if __name__ == "__main__":
    main()
