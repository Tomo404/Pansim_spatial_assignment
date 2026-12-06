
"""PanSim 17: low-POI settlement coverage audit.
Run from PyCharm. Requires pandas.
Does not modify the existing POI database.
"""

from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "outputs/poi_database_final"
OUT = ROOT / "outputs/poi_low_coverage_audit"

LOW_THRESHOLD = 3
CONTROL_EACH_GROUP = 15


def main():
    src = BASE / "02_poi_counts_by_settlement.csv"
    poi_src = BASE / "01_national_poi_database.csv"

    if not src.is_file() or not poi_src.is_file():
        raise FileNotFoundError(
            f"Missing input files: {src} and {poi_src}"
        )

    d = pd.read_csv(
        src,
        dtype={"settlement_ksh_code": str},
        low_memory=False
    )

    required = {
        "settlement_ksh_code",
        "settlement_name",
        "county_name",
        "agent_count",
        "total_pois",
    }

    if required - set(d.columns):
        raise ValueError(
            f"Missing columns: {required - set(d.columns)}"
        )

    if (
        d["settlement_ksh_code"].isna().any()
        or not d["settlement_ksh_code"].is_unique
    ):
        raise ValueError("Missing or duplicate KSH codes.")

    for col in ["agent_count", "total_pois"]:
        d[col] = pd.to_numeric(d[col], errors="raise")

        if (
            d[col].isna().any()
            or (d[col] < 0).any()
            or (d[col] % 1 != 0).any()
        ):
            raise ValueError(f"Invalid values in {col}")

        d[col] = d[col].astype("int64")

    # Independently verify the settlement counts
    # against the actual national POI database.
    poi = pd.read_csv(
        poi_src,
        usecols=["poi_id", "settlement_ksh_code"],
        dtype={
            "poi_id": str,
            "settlement_ksh_code": str,
        },
        low_memory=False
    )

    if poi["poi_id"].isna().any() or poi["poi_id"].duplicated().any():
        raise ValueError("Invalid or duplicated POI IDs.")

    actual_counts = poi.groupby("settlement_ksh_code").size()

    d["recounted_pois"] = (
        d["settlement_ksh_code"]
        .map(actual_counts)
        .fillna(0)
        .astype("int64")
    )

    if not d["total_pois"].equals(d["recounted_pois"]):
        raise ValueError(
            "Settlement POI counts do not match the national database."
        )

    if not set(poi["settlement_ksh_code"]).issubset(
        set(d["settlement_ksh_code"])
    ):
        raise ValueError("POIs contain unknown settlement codes.")

    # Population-based POI density.
    d["pois_per_1000_agents"] = (
        d["total_pois"]
        .div(d["agent_count"].replace(0, float("nan")))
        .mul(1000)
        .round(3)
    )

    d["poi_group"] = d["total_pois"].apply(
        lambda n: str(n) if n <= LOW_THRESHOLD else "4+"
    )

    d["population_group"] = pd.cut(
        d["agent_count"],
        bins=[-1, 99, 299, 599, 999, 1999, float("inf")],
        labels=[
            "0-99",
            "100-299",
            "300-599",
            "600-999",
            "1000-1999",
            "2000+",
        ],
    )

    # Comparison with similarly sized settlements.
    reference = (
        d.groupby("population_group", observed=True)
        .agg(
            reference_n=("settlement_ksh_code", "size"),
            group_median_pois=("total_pois", "median"),
            group_q25_pois=(
                "total_pois",
                lambda x: x.quantile(0.25)
            ),
        )
        .reset_index()
    )

    d = d.merge(
        reference,
        on="population_group",
        how="left",
        validate="many_to_one"
    )

    d["below_population_group_q25"] = (
        d["total_pois"] < d["group_q25_pois"]
    )

    d["poi_to_population_group_median"] = (
        d["total_pois"]
        .div(d["group_median_pois"].replace(0, float("nan")))
        .round(3)
    )

    # Review priority: heuristic, not proof of missing POIs.
    def priority(row):
        n = row["total_pois"]
        pop = row["agent_count"]

        if n == 0:
            return "P1_ZERO"

        if n == 1 and pop >= 500:
            return "P1_LARGE_ONE"

        if n <= 3 and pop >= 1000:
            return "P1_LARGE_LOW"

        if n == 1:
            return "P2_ONE"

        if n <= 3 and (
            pop >= 500 or row["below_population_group_q25"]
        ):
            return "P2_LOW_FOR_SIZE"

        if n <= 3:
            return "P3_SMALL_LOW"

        return "CONTROL"

    d["review_priority"] = d.apply(priority, axis=1)

    priority_order = {
        "P1_ZERO": 0,
        "P1_LARGE_ONE": 1,
        "P1_LARGE_LOW": 2,
        "P2_ONE": 3,
        "P2_LOW_FOR_SIZE": 4,
        "P3_SMALL_LOW": 5,
        "CONTROL": 6,
    }

    d["priority_order"] = d["review_priority"].map(priority_order)

    d = d.sort_values(
        ["priority_order", "total_pois", "agent_count"],
        ascending=[True, True, False]
    )

    OUT.mkdir(parents=True, exist_ok=True)

    d.to_csv(
        OUT / "01_all_settlements_with_coverage.csv",
        index=False,
        encoding="utf-8-sig"
    )

    low = d[d["total_pois"] <= LOW_THRESHOLD].copy()

    low.to_csv(
        OUT / "02_low_poi_settlements_0_to_3.csv",
        index=False,
        encoding="utf-8-sig"
    )

    d[d["total_pois"] == 0].to_csv(
        OUT / "03_zero_poi_settlements.csv",
        index=False,
        encoding="utf-8-sig"
    )

    d[d["total_pois"] == 1].to_csv(
        OUT / "04_one_poi_settlements.csv",
        index=False,
        encoding="utf-8-sig"
    )

    summary = (
        d.groupby(
            ["population_group", "poi_group"],
            observed=True
        )
        .agg(
            settlement_count=("settlement_ksh_code", "size"),
            total_agents=("agent_count", "sum"),
            total_pois=("total_pois", "sum"),
        )
        .reset_index()
    )

    summary.to_csv(
        OUT / "05_population_by_poi_count.csv",
        index=False,
        encoding="utf-8-sig"
    )

    # Control sample from settlements with more than 3 POIs.
    controls = pd.concat([
        group.sample(
            n=min(len(group), CONTROL_EACH_GROUP),
            random_state=42
        )
        for _, group in d[
            d["total_pois"] > LOW_THRESHOLD
        ].groupby("population_group", observed=True)
    ]).sort_values("agent_count")

    controls.to_csv(
        OUT / "06_control_settlement_sample.csv",
        index=False,
        encoding="utf-8-sig"
    )

    print("Total settlements:", len(d))
    print("Total exported POIs:", len(poi))
    print("Settlements with 0-3 POIs:", len(low))

    print("\nPOI counts:")
    print(
        d["total_pois"]
        .value_counts()
        .reindex(range(4), fill_value=0)
        .to_string()
    )

    print("\nReview priorities:")
    print(low["review_priority"].value_counts().to_string())

    print("\nLargest low-POI settlements:")
    print(
        low.sort_values("agent_count", ascending=False)[
            [
                "settlement_name",
                "county_name",
                "agent_count",
                "total_pois",
                "review_priority",
            ]
        ].head(15).to_string(index=False)
    )

    print("\nOutput folder:", OUT)


if __name__ == "__main__":
    main()
