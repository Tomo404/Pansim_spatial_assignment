
# -*- coding: utf-8 -*-
"""
40b - Mohacsi alkalmi POI-valasztas:
legkozelebbi 8 / 20 / osszes a sugaron belul.

Csak osszehasonlitas, nem modositja az eredeti adatokat.
"""

from pathlib import Path
from collections import Counter, defaultdict
import csv
import json
import math
import random


ROOT = Path(__file__).resolve().parents[1]

AGENTS = (
    ROOT / "outputs/mohacs_pansim_integration_39"
    / "02_agent_location_preview_39.json"
)
LOCATIONS = (
    ROOT / "outputs/mohacs_pansim_integration_39"
    / "01_locations_draft_39.json"
)
POIS = (
    ROOT / "outputs/national_registry_first_sites_28"
    / "01_national_poi_registry_primary.csv"
)

OUT = ROOT / "outputs/mohacs_weighted_visits_40b"

RADIUS = {
    5: 5.0,
    6: 8.0,
    7: 4.0,
    8: 5.0,
    9: 8.0,
    10: 8.0
}

DECAY = {
    5: 1.2,
    6: 2.5,
    7: 1.0,
    8: 1.5,
    9: 3.0,
    10: 2.5
}

METHODS = {
    "NEAREST_8": 8,
    "NEAREST_20": 20,
    "ALL_IN_RADIUS": None
}

GRID = 0.02
MOHACS_KSH = "23959"
RNG_SEED = 40


def read_json(path):
    with path.open(encoding="utf-8-sig") as file:
        return json.load(file)


def write_csv(path, rows, columns):
    with path.open(
        "w", newline="", encoding="utf-8-sig"
    ) as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def num(value):
    try:
        v = float(str(value).replace(",", "."))
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None


def grid_cell(lat, lon):
    return (
        math.floor(lat / GRID),
        math.floor(lon / GRID)
    )


def distance_km(lat1, lon1, lat2, lon2):
    a = math.radians(lat1)
    b = math.radians(lat2)
    dlat = b - a
    dlon = math.radians(lon2 - lon1)

    h = (
        math.sin(dlat / 2) ** 2
        + math.cos(a) * math.cos(b)
        * math.sin(dlon / 2) ** 2
    )

    return 12742.0176 * math.asin(
        min(1.0, math.sqrt(max(0.0, h)))
    )


def main():

    OUT.mkdir(parents=True, exist_ok=True)

    print(
        "40b - MOHACSI POI-JELOLTVALASZTAS "
        "OSSZEHASONLITAS"
    )

    # 1. Otthoni helyszinek
    place_rows = read_json(LOCATIONS)["places"]
    homes = {}
    seen_places = set()

    for place in place_rows:
        pid = str(place["ID"])

        if pid in seen_places:
            raise ValueError(
                f"Duplikalt location ID: {pid}"
            )

        seen_places.add(pid)

        if int(place["type"]) == 2:
            lon, lat = map(
                float, place["coordinates"]
            )
            homes[pid] = (lon, lat)

    # 2. Agensek es helyszinigenyek
    agents = read_json(AGENTS)["agents"]

    group_counts = Counter()
    request_counts = Counter()
    samples = defaultdict(list)
    agent_ids = set()

    for agent in agents:

        aid = str(agent["agent_id"])

        if aid in agent_ids:
            raise ValueError(
                f"Duplikalt agent ID: {aid}"
            )

        agent_ids.add(aid)
        refs = agent["locations"]

        home_ids = [
            r["locID"]
            for r in refs
            if int(r["typeID"]) == 2
        ]

        if (
            len(home_ids) != 1
            or home_ids[0] not in homes
        ):
            raise ValueError(
                f"Hibas otthoni kapcsolat: {aid}"
            )

        lon, lat = homes[home_ids[0]]

        types = {
            int(r["typeID"])
            for r in refs
            if int(r["typeID"]) in RADIUS
        }

        for typ in types:
            group_counts[(lon, lat, typ)] += 1
            request_counts[typ] += 1
            samples[typ].append((aid, lon, lat))

    # Kategoriankent ket reprodukalhato mintagens
    selected_samples = defaultdict(list)
    rng = random.Random(RNG_SEED)

    for typ, entries in sorted(samples.items()):
        selected = rng.sample(
            entries, min(2, len(entries))
        )

        for aid, lon, lat in selected:
            selected_samples[
                (lon, lat, typ)
            ].append(aid)

    # 3. POI-terindex
    index = defaultdict(list)
    indexed_ids = set()
    invalid_coords = 0

    with POIS.open(
        newline="", encoding="utf-8-sig"
    ) as file:

        reader = csv.DictReader(file)

        mandatory = {
            "site_id", "pansim_type",
            "latitude", "longitude"
        }

        columns = set(reader.fieldnames or [])

        if not mandatory.issubset(columns):
            raise ValueError(
                "POI oszlopok hianyoznak: "
                f"{mandatory - columns}"
            )

        for row in reader:

            typ_val = num(row["pansim_type"])

            if (
                typ_val is None
                or int(typ_val) not in RADIUS
            ):
                continue

            typ = int(typ_val)
            sid = str(row["site_id"]).strip()

            if not sid or sid in indexed_ids:
                raise ValueError(
                    f"Duplikalt/ures site ID: {sid}"
                )

            indexed_ids.add(sid)

            lat = num(row["latitude"])
            lon = num(row["longitude"])

            if (
                lat is None
                or lon is None
                or not (
                    45 <= lat <= 49
                    and 16 <= lon <= 23
                )
            ):
                invalid_coords += 1
                continue

            ksh = str(
                row.get("settlement_ksh_code", "")
            ).strip()

            info = (sid, lat, lon, ksh)

            index[
                (typ, *grid_cell(lat, lon))
            ].append(info)

    # 4. Sugaras POI-kereses
    def candidates(lon, lat, typ):

        radius = RADIUS[typ]
        dlat = radius / 110.0

        dlon = radius / (
            110.0 * max(
                0.1,
                math.cos(math.radians(lat))
            )
        )

        i0, j0 = grid_cell(
            lat - dlat, lon - dlon
        )
        i1, j1 = grid_cell(
            lat + dlat, lon + dlon
        )

        hits = []

        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):

                for sid, slat, slon, ksh in index.get(
                    (typ, i, j), ()
                ):

                    d = distance_km(
                        lat, lon, slat, slon
                    )

                    if d <= radius + 1e-9:
                        hits.append((d, sid, ksh))

        hits.sort(
            key=lambda x: (x[0], x[1])
        )

        return hits

    # 5. Harom modszer osszehasonlitasa
    totals = defaultdict(Counter)
    load = defaultdict(float)
    sample_rows = []
    missing = Counter()
    processed = 0

    for (
        lon, lat, typ
    ), multiplicity in sorted(group_counts.items()):

        hits = candidates(lon, lat, typ)

        if not hits:
            missing[typ] += multiplicity
            continue

        for method, limit in METHODS.items():

            if limit is None:
                items = hits
            else:
                items = hits[:limit]

            d0 = DECAY[typ]

            weights = [
                math.exp(
                    -(d - items[0][0]) / d0
                )
                for d, _, _ in items
            ]

            norm = math.fsum(weights)

            probabilities = [
                w / norm for w in weights
            ]

            # Valoszinusegi es geometriai ellenorzesek
            if abs(
                math.fsum(probabilities) - 1.0
            ) > 1e-10:
                raise ValueError(
                    "A valoszinusegek osszege nem 1."
                )

            if any(
                probabilities[i] + 1e-12
                < probabilities[i + 1]
                for i in range(
                    len(probabilities) - 1
                )
            ):
                raise ValueError(
                    "A tavolsagsulyok nem monotonok."
                )

            if any(
                d > RADIUS[typ] + 1e-8
                for d, _, _ in items
            ):
                raise ValueError(
                    "Sugaron kivuli POI!"
                )

            s = totals[(method, typ)]

            s["covered"] += multiplicity
            s["options"] += (
                multiplicity * len(items)
            )

            expected_distance = math.fsum(
                p * d
                for p, (d, _, _) in zip(
                    probabilities, items
                )
            )

            uniform_distance = (
                math.fsum(
                    x[0] for x in items
                ) / len(items)
            )

            s["expected_distance_km"] += (
                multiplicity * expected_distance
            )

            s["uniform_distance_km"] += (
                multiplicity * uniform_distance
            )

            s["nearest_probability"] += (
                multiplicity * probabilities[0]
            )

            s["effective_options"] += (
                multiplicity
                / math.fsum(
                    p * p for p in probabilities
                )
            )

            s["probability_after_8"] += (
                multiplicity
                * math.fsum(probabilities[8:])
            )

            s["probability_after_20"] += (
                multiplicity
                * math.fsum(probabilities[20:])
            )

            s["outside_mohacs"] += (
                multiplicity * math.fsum(
                    p
                    for p, (_, _, ksh) in zip(
                        probabilities, items
                    )
                    if ksh and ksh != MOHACS_KSH
                )
            )

            # Becsult POI-terheles es mintak
            for rank, (
                p, (d, sid, ksh)
            ) in enumerate(
                zip(probabilities, items), 1
            ):

                load[(method, typ, sid)] += (
                    multiplicity * p
                )

                for aid in selected_samples.get(
                    (lon, lat, typ), ()
                ):

                    if rank <= 10:
                        sample_rows.append({
                            "agent_id": aid,
                            "location_type": typ,
                            "method": method,
                            "rank": rank,
                            "site_id": sid,
                            "distance_km": round(d, 4),
                            "probability": round(p, 8),
                            "site_ksh": ksh
                        })

        processed += 1

        if processed % 1000 == 0:
            print(
                "  feldolgozott lakocella/tipus "
                f"csoportok: {processed:,}"
            )

    # 6. Osszesites
    summary_rows = []

    for typ in sorted(RADIUS):

        for method in METHODS:

            s = totals[(method, typ)]
            n = int(s["covered"])

            if not n:
                summary_rows.append({
                    "location_type": typ,
                    "method": method,
                    "requested_agents": request_counts[typ],
                    "covered_agents": 0,
                    "missing_agents": missing[typ]
                })
                continue

            method_loads = sorted(
                (
                    value
                    for (m, t, _), value in load.items()
                    if m == method and t == typ
                ),
                reverse=True
            )

            if abs(
                math.fsum(method_loads) - n
            ) > max(1e-6, n * 1e-9):
                raise ValueError(
                    "A varhato POI-valasztasok "
                    f"osszege elter: {method}/{typ}"
                )

            summary_rows.append({
                "location_type": typ,
                "method": method,
                "requested_agents": request_counts[typ],
                "covered_agents": n,
                "missing_agents": missing[typ],
                "mean_options": round(
                    s["options"] / n, 2
                ),
                "mean_expected_distance_km": round(
                    s["expected_distance_km"] / n, 4
                ),
                "mean_uniform_distance_km": round(
                    s["uniform_distance_km"] / n, 4
                ),
                "mean_nearest_probability_pct": round(
                    100 * s["nearest_probability"] / n, 2
                ),
                "mean_effective_options": round(
                    s["effective_options"] / n, 2
                ),
                "probability_outside_first_8_pct": round(
                    100 * s["probability_after_8"] / n, 2
                ),
                "probability_outside_first_20_pct": round(
                    100 * s["probability_after_20"] / n, 2
                ),
                "other_ksh_probability_pct": round(
                    100 * s["outside_mohacs"] / n, 2
                ),
                "top_1_site_share_pct": round(
                    100 * method_loads[0] / n, 2
                ),
                "top_3_sites_share_pct": round(
                    100 * math.fsum(
                        method_loads[:3]
                    ) / n, 2
                )
            })

    summary_rows.sort(
        key=lambda x: (
            x["location_type"],
            list(METHODS).index(x["method"])
        )
    )

    write_csv(
        OUT / "01_comparison_by_type_40b.csv",
        summary_rows,
        list(summary_rows[0]) if summary_rows else []
    )

    sample_rows.sort(
        key=lambda r: (
            r["location_type"],
            r["agent_id"],
            r["method"],
            r["rank"]
        )
    )

    write_csv(
        OUT / "02_example_probabilities_40b.csv",
        sample_rows,
        [
            "agent_id", "location_type",
            "method", "rank", "site_id",
            "distance_km", "probability", "site_ksh"
        ]
    )

    # 7. Szoveges jelentes
    report = [
        "40b - MOHACSI POI-VALASZTAS: 8 / 20 / TELJES SUGAR",
        f"Agensek: {len(agents):,}",
        f"Agens/helyszintipus keresek: "
        f"{sum(request_counts.values()):,}",
        f"Le nem fedett keresek: {sum(missing.values()):,}",
        f"Ervenyes beindexelt POI-k: "
        f"{len(indexed_ids) - invalid_coords:,}",
        f"Ervenytelen POI-koordinatak: {invalid_coords:,}",
        f"Egyedi lakocella/helyszintipus csoportok: "
        f"{len(group_counts):,}",
        "",
        "TIPUSONKENTI OSSZEHASONLITAS:"
    ]

    for row in summary_rows:

        if not row.get("covered_agents"):
            report.append(
                f"  Type {row['location_type']} / "
                f"{row['method']}: nincs lefedett keres"
            )
            continue

        report.append(
            f"  Type {row['location_type']} / "
            f"{row['method']}: "
            f"jeloltek={row['mean_options']:.2f}, "
            f"vart tav="
            f"{row['mean_expected_distance_km']:.3f} km, "
            f"top1 POI="
            f"{row['top_1_site_share_pct']:.1f}%, "
            f"top3 POI="
            f"{row['top_3_sites_share_pct']:.1f}%, "
            f"esely a 8 legkozelebbin kivul="
            f"{row['probability_outside_first_8_pct']:.1f}%"
        )

    report += [
        "",
        "FONTOS:",
        "- A valasztasi eselyek egy hipotetikus latogatasra",
        "  vonatkoznak, nem napi latogatasi darabszamok.",
        "- A latogatasi gyakorisagot a PanSim rutinjai adjak.",
        "- A tavolsag legvonalbeli, GHSL-lakocellabol.",
        "- Egyes POI-koordinatak becsultek.",
        "- Iskolat, munkahelyet es egeszsegugyi",
        "  ellatast nem modellezunk itt.",
        "- Kapacitas- es idoeloszlas-optimalizacio nincs.",
        "- Az eredeti allomanyok nem modosulnak."
    ]

    text = "\n".join(report) + "\n"

    (
        OUT / "03_report_hu_40b.txt"
    ).write_text(text, encoding="utf-8")

    print("\n" + text)
    print("Kimeneti mappa:", OUT)


if __name__ == "__main__":
    main()
