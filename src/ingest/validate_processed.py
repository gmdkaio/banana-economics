"""Audit all processed tables for schema, coverage, unit bounds, and key summaries."""

from __future__ import annotations

from pathlib import Path
import polars as pl

ROOT = Path(__file__).resolve().parents[2]
PROC = ROOT / "data" / "processed"


def main() -> None:
    expected = [
        "owid_faostat_bananas",
        "worldbank_banana_prices",
        "ibge_pam_uf",
        "ibge_pam_muni_2025",
        "bcb_macro_monthly",
        "conab_banana_costs",
        "sec_corporate_margins",
        "btd6_hard_tiers",
    ]
    for stem in expected:
        pq = PROC / f"{stem}.parquet"
        csv = PROC / f"{stem}.csv"
        assert pq.exists() and csv.exists(), f"Missing {stem}"
        df = pl.read_parquet(pq)
        assert df.height > 0, f"Empty table: {stem}"

    # 1. OWID / FAOSTAT
    owid = pl.read_parquet(PROC / "owid_faostat_bananas.parquet")
    br_owid = owid.filter((pl.col("entity") == "Brazil") & pl.col("yield_t_ha").is_not_null())
    assert br_owid.height >= 50
    latest_yr = owid["year"].max()
    print(f"OWID/FAOSTAT: {owid.height:,d} rows, years {owid['year'].min()}-{latest_yr}, Brazil latest yield={br_owid.sort('year').tail(1)['yield_t_ha'][0]:.2f} t/ha")

    # 2. World Bank Pink Sheet
    wb = pl.read_parquet(PROC / "worldbank_banana_prices.parquet")
    wb_recent = wb.filter((pl.col("year") >= 2016) & pl.col("price_us_usd_kg").is_not_null())
    assert wb_recent.height >= 100
    print(f"World Bank:   {wb.height:,d} months ({wb['year'].min()}-{wb['year'].max()}), 2016+ US mean=${wb_recent['price_us_usd_kg'].mean():.2f}/kg, std=${wb_recent['price_us_usd_kg'].std():.2f}/kg")

    # 3. IBGE PAM
    ibge_uf = pl.read_parquet(PROC / "ibge_pam_uf.parquet")
    br_2025 = ibge_uf.filter((pl.col("geo_level") == "Brasil") & (pl.col("year") == ibge_uf["year"].max()))
    assert br_2025.height == 1
    muni = pl.read_parquet(PROC / "ibge_pam_muni_2025.parquet")
    assert muni.height >= 2000
    print(
        f"IBGE PAM:     UF rows={ibge_uf.height:,d} ({ibge_uf['year'].min()}-{ibge_uf['year'].max()}), "
        f"Brazil {br_2025['year'][0]} yield={br_2025['yield_kg_ha'][0]/1000:.2f} t/ha, "
        f"implied farm-gate=R${br_2025['implied_price_brl_kg'][0]:.2f}/kg; "
        f"2025 muni count={muni.height:,d}"
    )

    # 4. CONAB Costs
    conab = pl.read_parquet(PROC / "conab_banana_costs.parquet")
    assert conab.height >= 85, f"Expected >=85 CONAB sheets parsed, got {conab.height}"
    assert (conab["labor_share_op"].max() <= 0.85), "Suspicious labor share > 85% (possible double-counting)"
    c26 = conab.filter(pl.col("year") == 2026)
    print(f"CONAB Costs:  {conab.height} sheets ({conab['year'].min()}-{conab['year'].max()}), 2026 sheets={c26.height}")
    for row in c26.select(["municipality", "uf", "cultivar", "tech_level", "yield_kg_ha", "operating_cost_brl_ha", "operating_cost_brl_kg", "labor_share_op"]).iter_rows(named=True):
        print(
            f"  2026 {row['municipality']}/{row['uf']} ({row['cultivar']}, {row['tech_level']}): "
            f"yield={row['yield_kg_ha']/1000:.1f} t/ha, op_cost=R${row['operating_cost_brl_ha']:,.0f}/ha "
            f"(R${row['operating_cost_brl_kg']:.2f}/kg), labor={row['labor_share_op']*100:.1f}%"
        )

    # 5. BCB Macro
    bcb = pl.read_parquet(PROC / "bcb_macro_monthly.parquet")
    latest_selic = bcb.filter(pl.col("selic_annual_pct").is_not_null()).sort(["year", "month"]).tail(1)
    latest_fx = bcb.filter(pl.col("usd_brl").is_not_null()).sort(["year", "month"]).tail(1)
    print(
        f"BCB Macro:    {bcb.height} months ({bcb['year'].min()}-{bcb['year'].max()}), "
        f"latest Selic={latest_selic['selic_annual_pct'][0]:.2f}% ({latest_selic['date'][0]}), "
        f"latest USD/BRL={latest_fx['usd_brl'][0]:.2f} ({latest_fx['date'][0]})"
    )

    # 6. SEC Corporate Margins
    sec = pl.read_parquet(PROC / "sec_corporate_margins.parquet")
    assert sec.filter(pl.col("ticker") == "DOLE").height >= 4
    assert sec.filter(pl.col("ticker") == "FDP").height >= 4
    print("SEC Margins:")
    for t in ("DOLE", "FDP"):
        sub = sec.filter(pl.col("ticker") == t).sort("fiscal_year")
        print(
            f"  {t:4s} ({sub['fiscal_year'].min()}-{sub['fiscal_year'].max()}): "
            f"mean gross={sub['gross_margin'].mean()*100:.2f}%, "
            f"mean op={sub['operating_margin'].mean()*100:.2f}%, "
            f"mean EBIT/Assets={sub['ebit_over_assets'].mean()*100:.2f}%"
        )

    # 7. BTD6 Hard Tiers
    btd6 = pl.read_parquet(PROC / "btd6_hard_tiers.parquet")
    assert btd6.height == 25
    print(f"BTD6 Hard:    {btd6.height} rows (base + 15 pure upgrades + 9 optimal crosspaths)")
    print("ALL PROCESSED DATASET CHECKS PASSED")


if __name__ == "__main__":
    main()
