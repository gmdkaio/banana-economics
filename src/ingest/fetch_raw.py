"""Download and cache all primary real-world datasets with SHA-256 provenance.

All raw snapshots land in data/raw/ and are indexed in data/raw/manifest.json.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = ROOT / "data" / "raw"

UA = "banana-economics/0.1 (kaio research project; contact: github.com/gmdkaio/banana-economics)"


def save_raw(
    manifest: list[dict],
    rel_name: str,
    url: str,
    content: bytes,
    note: str = "",
) -> Path:
    out = RAW_DIR / rel_name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(content)
    rec = {
        "file": str(out.relative_to(ROOT)),
        "url": url,
        "bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }
    if note:
        rec["note"] = note
    manifest.append(rec)
    print(f"OK  {rel_name:42s} ({len(content):>10,d} bytes)")
    return out


def fetch_owid(client: httpx.Client, manifest: list[dict]) -> None:
    targets = [
        (
            "owid_banana_yields.csv",
            "https://ourworldindata.org/grapher/banana-yields.csv?v=1&csvType=full&useColumnShortNames=false",
            "OWID / FAOSTAT banana yields (t/ha)",
        ),
        (
            "owid_banana_yields.metadata.json",
            "https://ourworldindata.org/grapher/banana-yields.metadata.json?v=1&csvType=full&useColumnShortNames=false",
            "OWID banana yields metadata",
        ),
        (
            "owid_banana_production.csv",
            "https://ourworldindata.org/grapher/banana-production.csv?v=1&csvType=full&useColumnShortNames=false",
            "OWID / FAOSTAT banana production (tonnes)",
        ),
    ]
    for name, url, note in targets:
        r = client.get(url, timeout=60.0)
        r.raise_for_status()
        save_raw(manifest, name, str(r.url), r.content, note)


def fetch_world_bank(client: httpx.Client, manifest: list[dict]) -> None:
    portal = "https://www.worldbank.org/en/research/commodity-markets"
    candidates = [
        "https://thedocs.worldbank.org/en/doc/74e8be41ceb20fa0da750cda2f6b9e4e-0050012026/related/CMO-Historical-Data-Monthly.xlsx",
    ]
    try:
        page = client.get(portal, timeout=45.0)
        page.raise_for_status()
        found = re.findall(
            r"https://thedocs\.worldbank\.org/[^\s\"'<>]+CMO-Historical-Data-Monthly\.xlsx",
            page.text,
        )
        candidates = list(dict.fromkeys(found + candidates))
    except Exception as exc:  # noqa: BLE001
        print(f"WARN World Bank portal scrape failed ({exc}); using fallback URL")

    for url in candidates:
        try:
            r = client.get(url, timeout=90.0)
            if r.status_code == 200 and r.content[:2] == b"PK":
                save_raw(
                    manifest,
                    "worldbank_pink_sheet_monthly.xlsx",
                    str(r.url),
                    r.content,
                    "World Bank Commodity Markets Pink Sheet monthly prices",
                )
                return
        except Exception as exc:  # noqa: BLE001
            print(f"WARN World Bank candidate {url} failed: {exc}")
    raise RuntimeError("Could not download World Bank Pink Sheet .xlsx")


def fetch_ibge_pam(client: httpx.Client, manifest: list[dict]) -> None:
    meta_url = "https://servicodados.ibge.gov.br/api/v3/agregados/5457/metadados"
    r_meta = client.get(meta_url, timeout=60.0)
    r_meta.raise_for_status()
    save_raw(
        manifest,
        "ibge_pam_5457_metadata.json",
        str(r_meta.url),
        r_meta.content,
        "IBGE SIDRA PAM Table 5457 metadata",
    )
    meta = r_meta.json()

    # Locate exact classification ID and Banana category ID from metadata
    class_id = None
    banana_cat_id = None
    for cls in meta.get("classificacoes", []):
        for cat in cls.get("categorias", []):
            if "banana" in cat.get("nome", "").lower():
                class_id = cls["id"]
                banana_cat_id = cat["id"]
                break
        if class_id is not None:
            break
    if class_id is None or banana_cat_id is None:
        raise RuntimeError("Could not find Banana classification in IBGE 5457 metadata")

    # Variables: 216 (harvested area ha), 214 (quantity t), 112 (yield kg/ha), 215 (value mil BRL)
    var_ids = "216,214,112,215"
    # Determine available periods from metadata
    period_start = meta.get("periodicidade", {}).get("inicio", 2000)
    period_end = meta.get("periodicidade", {}).get("fim", 2024)
    start_yr = max(int(period_start), 2008)
    end_yr = int(period_end)
    years_csv = ",".join(str(y) for y in range(start_yr, end_yr + 1))

    # Brazil + all States (UFs) across 2008..latest
    uf_url = (
        f"https://apisidra.ibge.gov.br/values/t/5457/n1/all/n3/all"
        f"/v/{var_ids}/p/{years_csv}/c{class_id}/{banana_cat_id}?formato=json"
    )
    r_uf = client.get(uf_url, timeout=90.0)
    r_uf.raise_for_status()
    save_raw(
        manifest,
        f"ibge_pam_5457_uf_{start_yr}_{end_yr}.json",
        str(r_uf.url),
        r_uf.content,
        f"IBGE PAM 5457 Banana Brazil + States ({start_yr}-{end_yr}, c{class_id}={banana_cat_id})",
    )

    # All municipalities for latest year (for municipal productivity distribution)
    muni_url = (
        f"https://apisidra.ibge.gov.br/values/t/5457/n6/all"
        f"/v/{var_ids}/p/{end_yr}/c{class_id}/{banana_cat_id}?formato=json"
    )
    r_muni = client.get(muni_url, timeout=120.0)
    r_muni.raise_for_status()
    save_raw(
        manifest,
        f"ibge_pam_5457_muni_{end_yr}.json",
        str(r_muni.url),
        r_muni.content,
        f"IBGE PAM 5457 Banana all municipalities ({end_yr})",
    )


def fetch_conab(client: httpx.Client, manifest: list[dict]) -> None:
    direct_urls = [
        "https://www.gov.br/conab/pt-br/atuacao/informacoes-agropecuarias/custos-de-producao/arquivos-custo-de-producao/agricolas/serie-historica-custos-banana-2008-a-2026.xlsx",
        "https://www.gov.br/conab/pt-br/atuacao/informacoes-agropecuarias/custos-de-producao/arquivos-custo-de-producao/agricolas/serie-historica-custos-banana-2008-a-2026.xlsx/@@download/file",
    ]
    for url in direct_urls:
        try:
            r = client.get(url, timeout=90.0)
            if r.status_code == 200 and (r.content[:2] == b"PK" or r.content[:4] == b"\xd0\xcf\x11\xe0"):
                ext = "xlsx" if r.content[:2] == b"PK" else "xls"
                save_raw(
                    manifest,
                    f"conab_banana_costs.{ext}",
                    str(r.url),
                    r.content,
                    "CONAB historical banana cost of production spreadsheet (2008-2026)",
                )
                return
        except Exception as exc:  # noqa: BLE001
            print(f"WARN CONAB direct URL {url} failed: {exc}")

    # Fallback: scrape CONAB agricolas listing
    page_url = (
        "https://www.gov.br/conab/pt-br/atuacao/informacoes-agropecuarias/"
        "custos-de-producao/planilhas-de-custos-de-producao/copy_of_agricolas"
    )
    r_page = client.get(page_url, timeout=60.0)
    r_page.raise_for_status()
    hrefs = re.findall(r'href=["\']([^"\']*banana[^"\']*)["\']', r_page.text, flags=re.I)
    for raw_href in dict.fromkeys(hrefs):
        url = "https://www.gov.br" + raw_href if raw_href.startswith("/") else raw_href
        try_urls = [url[:-5] + "/@@download/file", url] if url.endswith("/view") else [url, url.rstrip("/") + "/@@download/file"]
        for u in try_urls:
            try:
                r = client.get(u, timeout=90.0)
                if r.status_code == 200 and (r.content[:2] == b"PK" or r.content[:4] == b"\xd0\xcf\x11\xe0"):
                    ext = "xlsx" if r.content[:2] == b"PK" else "xls"
                    save_raw(
                        manifest,
                        f"conab_banana_costs.{ext}",
                        str(r.url),
                        r.content,
                        "CONAB historical banana cost of production spreadsheet",
                    )
                    return
            except Exception as exc:  # noqa: BLE001
                print(f"WARN CONAB scraped URL {u} failed: {exc}")
    raise RuntimeError(f"Could not download CONAB banana spreadsheet (found hrefs={hrefs[:5]})")


def fetch_bcb(client: httpx.Client, manifest: list[dict]) -> None:
    # BCB SGS allows max 10-year window for daily series (432), full range for monthly (4189, 433, 3698)
    series = [
        ("bcb_selic_meta_432.json", 432, "01/01/2017", "27/12/2026", "BCB SGS 432 Meta Selic (% p.a., daily)"),
        ("bcb_selic_monthly_4189.json", 4189, "01/01/2008", "27/12/2026", "BCB SGS 4189 Selic monthly annualized (% p.a.)"),
        ("bcb_ipca_monthly_433.json", 433, "01/01/2008", "27/12/2026", "BCB SGS 433 IPCA monthly inflation (%)"),
        ("bcb_usd_brl_monthly_3698.json", 3698, "01/01/2008", "27/12/2026", "BCB SGS 3698 USD/BRL monthly average sell rate"),
    ]
    for name, code, start, end, note in series:
        url = (
            f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{code}/dados"
            f"?formato=json&dataInicial={start}&dataFinal={end}"
        )
        r = client.get(url, timeout=60.0)
        r.raise_for_status()
        save_raw(manifest, name, str(r.url), r.content, note)


def fetch_sec_equities(client: httpx.Client, manifest: list[dict]) -> None:
    sec_headers = {"User-Agent": "banana-economics-research kaio@example.com"}
    r_map = client.get(
        "https://www.sec.gov/files/company_tickers.json",
        headers=sec_headers,
        timeout=45.0,
    )
    r_map.raise_for_status()
    tickers_data = r_map.json()
    cik_by_ticker = {
        v["ticker"].upper(): str(v["cik_str"]).zfill(10)
        for v in tickers_data.values()
    }
    known_ciks = {"FDP": "0001047340"}
    for ticker in ("DOLE", "FDP"):
        cik = cik_by_ticker.get(ticker) or known_ciks.get(ticker)
        if not cik:
            print(f"WARN Ticker {ticker} not found in SEC company_tickers.json")
            continue
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
        r = client.get(url, headers=sec_headers, timeout=90.0)
        r.raise_for_status()
        save_raw(
            manifest,
            f"sec_companyfacts_{ticker.lower()}.json",
            str(r.url),
            r.content,
            f"SEC EDGAR XBRL companyfacts for {ticker} (CIK {cik})",
        )


def main() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    manifest: list[dict] = []
    errors: list[str] = []

    with httpx.Client(headers={"User-Agent": UA}, follow_redirects=True) as client:
        for label, fn in [
            ("OWID/FAOSTAT", fetch_owid),
            ("World Bank Pink Sheet", fetch_world_bank),
            ("IBGE SIDRA PAM 5457", fetch_ibge_pam),
            ("CONAB Banana Costs", fetch_conab),
            ("BCB SGS Macro", fetch_bcb),
            ("SEC EDGAR DOLE/FDP", fetch_sec_equities),
        ]:
            try:
                fn(client, manifest)
            except Exception as exc:  # noqa: BLE001
                msg = f"{label}: {exc}"
                print(f"ERR {msg}")
                errors.append(msg)

    manifest_path = RAW_DIR / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "files": manifest,
                "errors": errors,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"\nManifest written: {manifest_path} ({len(manifest)} files, {len(errors)} errors)")
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
