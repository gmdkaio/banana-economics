"""Clean and normalize all cached raw datasets into data/processed/ (.parquet and .csv).

Reads exclusively from data/raw/ and data/btd6_hard.json (no network access).
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

import openpyxl
import polars as pl

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw"
OUT = ROOT / "data" / "processed"


def norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", s).strip().lower()


def write_dual(df: pl.DataFrame, stem: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    df.write_parquet(OUT / f"{stem}.parquet")
    df.write_csv(OUT / f"{stem}.csv")
    print(f"OUT {stem:30s} rows={df.height:>6,d} cols={df.width:>2d}")


def build_owid() -> None:
    y = pl.read_csv(RAW / "owid_banana_yields.csv", infer_schema_length=20000)
    p = pl.read_csv(RAW / "owid_banana_production.csv", infer_schema_length=20000)
    y_col = [c for c in y.columns if c not in ("Entity", "Code", "Year")][0]
    p_col = [c for c in p.columns if c not in ("Entity", "Code", "Year")][0]
    y = y.with_columns(pl.col(y_col).cast(pl.Float64))
    p = p.with_columns(pl.col(p_col).cast(pl.Float64))
    df = (
        y.rename({"Entity": "entity", "Code": "code", "Year": "year", y_col: "yield_t_ha"})
        .join(
            p.rename({"Entity": "entity", "Code": "code", "Year": "year", p_col: "production_tonnes"}),
            on=["entity", "code", "year"],
            how="full",
            coalesce=True,
        )
        .sort(["entity", "year"])
    )
    write_dual(df, "owid_faostat_bananas")


def build_world_bank() -> None:
    wb = openpyxl.load_workbook(RAW / "worldbank_pink_sheet_monthly.xlsx", read_only=True, data_only=True)
    ws = wb["Monthly Prices"]
    rows_iter = ws.iter_rows(values_only=True)
    header_row = None
    for _ in range(10):
        row = next(rows_iter)
        if row and any(isinstance(v, str) and "Banana, Europe" in v for v in row):
            header_row = row
            break
    if header_row is None:
        raise RuntimeError("Could not locate Banana columns in World Bank Pink Sheet")

    eu_idx = next(i for i, v in enumerate(header_row) if isinstance(v, str) and "Banana, Europe" in v)
    us_idx = next(i for i, v in enumerate(header_row) if isinstance(v, str) and "Banana, US" in v)
    _units_row = next(rows_iter)  # ($/kg)

    records = []
    for row in rows_iter:
        period = row[0] if row else None
        if not isinstance(period, str) or not re.match(r"^\d{4}M\d{2}$", period.strip()):
            continue
        yr = int(period[:4])
        mo = int(period[5:7])
        eu_val = row[eu_idx] if eu_idx < len(row) else None
        us_val = row[us_idx] if us_idx < len(row) else None
        eu = float(eu_val) if isinstance(eu_val, (int, float)) else None
        us = float(us_val) if isinstance(us_val, (int, float)) else None
        records.append(
            {
                "date": f"{yr:04d}-{mo:02d}-01",
                "year": yr,
                "month": mo,
                "price_europe_usd_kg": eu,
                "price_us_usd_kg": us,
            }
        )
    df = pl.DataFrame(
        records,
        schema={
            "date": pl.String,
            "year": pl.Int64,
            "month": pl.Int64,
            "price_europe_usd_kg": pl.Float64,
            "price_us_usd_kg": pl.Float64,
        },
    ).sort(["year", "month"])
    write_dual(df, "worldbank_banana_prices")


def parse_ibge_sidra(path: Path) -> pl.DataFrame:
    raw = json.loads(path.read_text(encoding="utf-8"))
    rows = raw[1:]  # row 0 is metadata header
    var_map = {
        "216": "harvested_area_ha",
        "214": "quantity_tonnes",
        "112": "yield_kg_ha",
        "215": "production_value_k_brl",
    }
    recs = []
    for r in rows:
        var_name = var_map.get(str(r["D2C"]))
        if not var_name:
            continue
        val_str = str(r["V"]).strip()
        try:
            val = float(val_str)
        except ValueError:
            val = None
        recs.append(
            {
                "geo_level": r["NN"],
                "geo_code": str(r["D1C"]),
                "geo_name": r["D1N"],
                "year": int(r["D3C"]),
                "variable": var_name,
                "value": val,
            }
        )
    long_df = pl.DataFrame(recs, infer_schema_length=None)
    wide = (
        long_df.pivot(
            index=["geo_level", "geo_code", "geo_name", "year"],
            on="variable",
            values="value",
            aggregate_function="first",
        )
        .with_columns(
            (pl.col("production_value_k_brl") * 1000.0).alias("production_value_brl"),
        )
        .with_columns(
            pl.when(pl.col("quantity_tonnes") > 0)
            .then(pl.col("production_value_brl") / (pl.col("quantity_tonnes") * 1000.0))
            .otherwise(None)
            .alias("implied_price_brl_kg")
        )
        .drop("production_value_k_brl")
        .sort(["year", "geo_level", "geo_code"])
    )
    return wide


def build_ibge() -> None:
    uf_files = sorted(RAW.glob("ibge_pam_5457_uf_*.json"))
    muni_files = sorted(RAW.glob("ibge_pam_5457_muni_*.json"))
    if not uf_files or not muni_files:
        raise RuntimeError("Missing IBGE PAM raw files")
    write_dual(parse_ibge_sidra(uf_files[-1]), "ibge_pam_uf")
    muni_df = parse_ibge_sidra(muni_files[-1]).filter(
        pl.col("harvested_area_ha").is_not_null() & (pl.col("harvested_area_ha") > 0)
    )
    write_dual(muni_df, "ibge_pam_muni_2025")


def build_bcb() -> pl.DataFrame:
    def load_sgs(fname: str, col: str) -> pl.DataFrame:
        data = json.loads((RAW / fname).read_text(encoding="utf-8"))
        recs = []
        for item in data:
            d, m, y = item["data"].split("/")
            recs.append(
                {
                    "date": f"{y}-{m}-{d}",
                    "year": int(y),
                    "month": int(m),
                    col: float(item["valor"]),
                }
            )
        return pl.DataFrame(recs)

    selic_m = load_sgs("bcb_selic_monthly_4189.json", "selic_annual_pct")
    ipca_m = load_sgs("bcb_ipca_monthly_433.json", "ipca_monthly_pct")
    fx_m = load_sgs("bcb_usd_brl_monthly_3698.json", "usd_brl")

    df = (
        selic_m.join(ipca_m, on=["date", "year", "month"], how="full", coalesce=True)
        .join(fx_m, on=["date", "year", "month"], how="full", coalesce=True)
        .sort(["year", "month"])
    )
    # Build cumulative IPCA index normalized so latest available month = 100
    ipca_vals = df["ipca_monthly_pct"].fill_null(0.0).to_list()
    cum = []
    acc = 1.0
    for pct in ipca_vals:
        acc *= 1.0 + pct / 100.0
        cum.append(acc)
    latest = cum[-1] if cum else 1.0
    idx_100 = [100.0 * v / latest for v in cum]
    df = df.with_columns(pl.Series("ipca_index_latest100", idx_100))
    write_dual(df, "bcb_macro_monthly")
    return df


def _first_float(row: tuple) -> float | None:
    for v in row[1:6]:
        if isinstance(v, (int, float)):
            return float(v)
    return None


def build_conab(macro_df: pl.DataFrame) -> None:
    wb = openpyxl.load_workbook(RAW / "conab_banana_costs.xlsx", read_only=True, data_only=True)
    ipca_by_year = (
        macro_df.group_by("year")
        .agg(pl.col("ipca_index_latest100").mean().alias("ipca_yr"))
        .to_dict(as_series=False)
    )
    ipca_map = dict(zip(ipca_by_year["year"], ipca_by_year["ipca_yr"]))

    records = []
    for name in wb.sheetnames:
        if norm_text(name) in ("indice", "index"):
            continue
        ws = wb[name]
        rows = list(ws.iter_rows(values_only=True))
        m_yr = re.search(r"(20\d{2})", name)
        year = int(m_yr.group(1)) if m_yr else None

        # Parse sheet metadata from title/header rows
        header_blob = " | ".join(
            str(v) for r in rows[:8] for v in r[:6] if v is not None
        )
        h_norm = norm_text(header_blob)

        # Cultivar from sheet name
        n_norm = norm_text(name)
        if "terra" in n_norm:
            cultivar = "Terra"
        elif "caturra" in n_norm or "nanica" in n_norm:
            cultivar = "Caturra/Nanica"
        elif "prata" in n_norm:
            cultivar = "Prata"
        else:
            cultivar = "Other"

        # UF from sheet name (-BA-, -MG-, -SC-, -RS-, -ES-)
        m_uf = re.search(r"-([A-Z]{2})-20\d{2}", name)
        uf = m_uf.group(1) if m_uf else ""

        # Municipality from sheet name
        parts = name.split("-")
        muni = parts[1].strip() if len(parts) >= 3 else name

        if "alta tecnologia" in h_norm:
            tech_level = "Alta Tecnologia"
        elif "media tecnologia" in h_norm:
            tech_level = "Media Tecnologia"
        elif "baixa tecnologia" in h_norm:
            tech_level = "Baixa Tecnologia"
        else:
            tech_level = "Nao especificado"

        if "implantacao" in h_norm or "1o ano" in h_norm or "1 ano" in h_norm:
            stage = "Implantacao"
        elif "manutencao" in h_norm or "producao" in h_norm or "2o ano" in h_norm or "3o ano" in h_norm:
            stage = "Producao/Manutencao"
        else:
            stage = "Producao/Manutencao"

        # Extract yield (kg/ha)
        yield_kg_ha = None
        for r in rows[:10]:
            joined = " ".join(str(v) for v in r if v is not None)
            if "produtividade" in norm_text(joined):
                # Handle both numeric cell and string like "Produtividade Média: 25000,00 kg/ha"
                nums = [v for v in r if isinstance(v, (int, float)) and v > 500]
                if nums:
                    yield_kg_ha = float(nums[0])
                else:
                    m_num = re.search(r"(\d[\d\.]*(?:,\d+)?)\s*kg", joined, flags=re.I)
                    if m_num:
                        raw_n = m_num.group(1).replace(".", "").replace(",", ".")
                        yield_kg_ha = float(raw_n)
                break

        # Extract cost components (R$/ha is always the first numeric column)
        labor = 0.0
        fert = 0.0
        pest = 0.0
        mach = 0.0
        custeio = None
        other_var = None
        financial = None
        variable = None
        depreciation = None
        other_fixed = None
        fixed = None
        operating = None
        factor_inc = None
        total = None
        in_custeio = True

        for r in rows[6:]:
            if not r or r[0] is None:
                continue
            label = norm_text(str(r[0]))
            if "gestao da propriedade" in label:
                # Memo breakdown below Custo Operacional; stop to prevent double counting
                break
            val = _first_float(r)
            if val is None:
                continue
            if "total das despesas de custeio" in label:
                custeio = val
                in_custeio = False
                continue
            if in_custeio:
                if "mao-de-obra" in label or "mao de obra" in label:
                    labor += val
                elif "fertilizante" in label:
                    fert += val
                elif "agrotoxico" in label or "defensivo" in label:
                    pest += val
                elif (
                    "operacao com aviao" in label
                    or "operacao com maquina" in label
                    or "aluguel de maquina" in label
                    or "tratores e colheitadeiras" in label
                    or "conjunto de irrigacao" in label
                ):
                    mach += val
            elif "total das despesas pos-colheita" in label or "total das outras despesas" in label:
                other_var = (other_var or 0.0) + val
            elif "total das despesas financeiras" in label:
                financial = val
            elif label.startswith("custo variavel"):
                variable = val
            elif "total de depreciacoes" in label or "total das depreciacoes" in label:
                depreciation = val
            elif "total de outros custos fixos" in label or "total dos outros custos fixos" in label:
                other_fixed = val
            elif label.startswith("custo fixo"):
                fixed = val
            elif label.startswith("custo operacional"):
                operating = val
            elif "total de renda de fatores" in label or "total da renda de fatores" in label:
                factor_inc = val
            elif label.startswith("custo total"):
                total = val

        if operating is None or yield_kg_ha is None or year is None:
            continue

        ipca_y = ipca_map.get(year, 100.0)
        deflator = 100.0 / ipca_y if ipca_y else 1.0
        denom = total if (total is not None and total > 0) else operating
        records.append(
            {
                "sheet": name,
                "year": year,
                "uf": uf,
                "municipality": muni,
                "cultivar": cultivar,
                "tech_level": tech_level,
                "stage": stage,
                "yield_kg_ha": yield_kg_ha,
                "labor_brl_ha": labor,
                "fertilizer_brl_ha": fert,
                "pesticides_brl_ha": pest,
                "machinery_brl_ha": mach,
                "custeio_brl_ha": custeio,
                "other_var_brl_ha": other_var,
                "financial_brl_ha": financial,
                "variable_cost_brl_ha": variable,
                "depreciation_brl_ha": depreciation,
                "other_fixed_brl_ha": other_fixed,
                "fixed_cost_brl_ha": fixed,
                "operating_cost_brl_ha": operating,
                "factor_income_brl_ha": factor_inc,
                "total_cost_brl_ha": total,
                "has_factor_income": total is not None,
                "operating_cost_brl_kg": operating / yield_kg_ha,
                "total_cost_brl_kg": (total / yield_kg_ha) if total is not None else None,
                "operating_cost_real_2026_brl_ha": operating * deflator,
                "operating_cost_real_2026_brl_kg": (operating * deflator) / yield_kg_ha,
                "labor_share_op": labor / operating if operating > 0 else None,
                "fertilizer_share_op": fert / operating if operating > 0 else None,
                "pesticides_share_op": pest / operating if operating > 0 else None,
                "labor_share_ct": labor / denom if denom > 0 else None,
            }
        )

    df = pl.DataFrame(records, infer_schema_length=None).sort(["uf", "municipality", "cultivar", "year"])
    write_dual(df, "conab_banana_costs")


def build_sec_corporate() -> None:
    def extract_company(fname: str, ticker: str, rev_tags: list[str], cogs_tags: list[str]) -> list[dict]:
        data = json.loads((RAW / fname).read_text(encoding="utf-8"))
        entity = data.get("entityName", ticker)
        us = data["facts"].get("us-gaap", {})

        def annual_series(tags: list[str], instant: bool = False) -> dict[int, tuple[float, str]]:
            out: dict[int, tuple[float, str]] = {}
            for tag in tags:
                if tag not in us or "USD" not in us[tag]["units"]:
                    continue
                for r in us[tag]["units"]["USD"]:
                    if r.get("form") not in ("10-K", "20-F"):
                        continue
                    end = r.get("end", "")
                    if not end:
                        continue
                    # For flow items, require full-year duration (~350-380 days)
                    if not instant:
                        start = r.get("start", "")
                        if not start:
                            continue
                        y0, m0, d0 = map(int, start.split("-"))
                        y1, m1, d1 = map(int, end.split("-"))
                        days = (y1 - y0) * 365 + (m1 - m0) * 30 + (d1 - d0)
                        if not (340 <= days <= 385):
                            continue
                    # Use calendar/fiscal year of period end
                    fy = int(end[:4])
                    # Prefer latest filed record for each fiscal year
                    filed = r.get("filed", "")
                    prev = out.get(fy)
                    if prev is None or filed >= prev[2]:
                        out[fy] = (float(r["val"]), end, filed)
                if out:
                    break
            return {k: (v[0], v[1]) for k, v in out.items()}

        rev = annual_series(rev_tags)
        cogs = annual_series(cogs_tags)
        gp = annual_series(["GrossProfit"])
        op = annual_series(["OperatingIncomeLoss"])
        ni = annual_series(["NetIncomeLoss"])
        assets = annual_series(["Assets"], instant=True)

        years = sorted(set(rev) & set(op))
        rows = []
        for yr in years:
            if yr < 2019:
                continue
            r_val, p_end = rev[yr]
            c_val = cogs[yr][0] if yr in cogs else None
            g_val = gp[yr][0] if yr in gp else (r_val - c_val if c_val is not None else None)
            o_val = op[yr][0]
            n_val = ni[yr][0] if yr in ni else None
            a_val = assets[yr][0] if yr in assets else None
            rows.append(
                {
                    "ticker": ticker,
                    "entity_name": entity,
                    "fiscal_year": yr,
                    "period_end": p_end,
                    "revenue_usd": r_val,
                    "cogs_usd": c_val,
                    "gross_profit_usd": g_val,
                    "operating_income_usd": o_val,
                    "net_income_usd": n_val,
                    "total_assets_usd": a_val,
                    "gross_margin": g_val / r_val if (g_val is not None and r_val) else None,
                    "operating_margin": o_val / r_val if r_val else None,
                    "net_margin": n_val / r_val if (n_val is not None and r_val) else None,
                    "roa": n_val / a_val if (n_val is not None and a_val) else None,
                    "ebit_over_assets": o_val / a_val if a_val else None,
                }
            )
        return rows

    rows = []
    rows.extend(
        extract_company(
            "sec_companyfacts_dole.json",
            "DOLE",
            ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues"],
            ["CostOfRevenue", "CostOfGoodsAndServicesSold"],
        )
    )
    rows.extend(
        extract_company(
            "sec_companyfacts_fdp.json",
            "FDP",
            ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax"],
            ["CostOfGoodsAndServicesSold", "CostOfRevenue"],
        )
    )
    df = pl.DataFrame(rows, infer_schema_length=None).sort(["ticker", "fiscal_year"])
    write_dual(df, "sec_corporate_margins")


def build_btd6_table() -> None:
    d = json.loads((ROOT / "data" / "btd6_hard.json").read_text(encoding="utf-8"))
    base = d["base_tower"]
    rows = [
        {
            "path": "base",
            "path_label": "Base Tower",
            "tier": 0,
            "is_crosspath": False,
            "code": base["code"],
            "name": base["name"],
            "cost_medium": base["cost_medium"],
            "cost_hard": base["cost_hard"],
            "cumulative_cost_hard": base["cost_hard"],
            "direct_income_per_round": float(base["income_per_round"]),
            "bank_deposit_per_round": 0.0,
            "bank_interest_rate": 0.0,
            "bank_capacity": 0.0,
            "ability_cash_grant": 0.0,
            "ability_creates_debt": False,
            "auto_collect": bool(base["auto_collect"]),
            "sellback_rate": float(base["sellback_rate"]),
            "footprint_units": base["footprint_units"],
        }
    ]
    for pkey in ("top", "middle", "bottom"):
        pobj = d["paths"][pkey]
        for t in pobj["tiers"]:
            rows.append(
                {
                    "path": pkey,
                    "path_label": pobj["label"],
                    "tier": t["tier"],
                    "is_crosspath": False,
                    "code": t["code"],
                    "name": t["name"],
                    "cost_medium": t["cost_medium"],
                    "cost_hard": t["cost_hard"],
                    "cumulative_cost_hard": t["cumulative_cost_hard"],
                    "direct_income_per_round": float(t.get("direct_income_per_round", 0)),
                    "bank_deposit_per_round": float(t.get("bank_deposit_per_round", 0)),
                    "bank_interest_rate": float(t.get("bank_interest_rate_per_round", 0)),
                    "bank_capacity": float(t.get("bank_capacity", 0)),
                    "ability_cash_grant": float(t.get("ability_cash_grant", 0)),
                    "ability_creates_debt": bool(t.get("ability_creates_debt", False)),
                    "auto_collect": bool(t.get("auto_collect", False)),
                    "sellback_rate": float(t["sellback_rate"]),
                    "footprint_units": base["footprint_units"],
                }
            )
    for xp in d.get("optimal_crosspaths", []):
        pobj = d["paths"][xp["path"]]
        rows.append(
            {
                "path": xp["path"],
                "path_label": pobj["label"],
                "tier": xp["tier"],
                "is_crosspath": True,
                "code": xp["code"],
                "name": xp["name"],
                "cost_medium": xp["crosspath_cost_medium"],
                "cost_hard": xp["crosspath_cost_hard"],
                "cumulative_cost_hard": xp["cumulative_cost_hard"],
                "direct_income_per_round": float(xp.get("direct_income_per_round", 0)),
                "bank_deposit_per_round": float(xp.get("bank_deposit_per_round", 0)),
                "bank_interest_rate": float(xp.get("bank_interest_rate_per_round", 0)),
                "bank_capacity": float(xp.get("bank_capacity", 0)),
                "ability_cash_grant": float(xp.get("ability_cash_grant", 0)),
                "ability_creates_debt": bool(xp.get("ability_creates_debt", False)),
                "auto_collect": bool(xp.get("auto_collect", False)),
                "sellback_rate": float(xp["sellback_rate"]),
                "footprint_units": base["footprint_units"],
            }
        )
    df = pl.DataFrame(rows)
    write_dual(df, "btd6_hard_tiers")


def main() -> None:
    build_owid()
    build_world_bank()
    build_ibge()
    macro = build_bcb()
    build_conab(macro)
    build_sec_corporate()
    build_btd6_table()


if __name__ == "__main__":
    main()
