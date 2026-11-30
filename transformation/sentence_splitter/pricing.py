"""Record the official CNY price page, and refuse stale configured peak prices."""
import re
from .common import digest, now, write_json


def capture_prices(cfg, destination):
    import requests
    from bs4 import BeautifulSoup
    response = requests.get(cfg["price_source"], timeout=25)
    response.raise_for_status()
    soup = BeautifulSoup(response.content, "html.parser")
    table = soup.select_one("main table")
    if table is None:
        raise ValueError("Cannot verify official price table; no paid call made")
    rows = [[c.get_text(" ", strip=True) for c in row.find_all(["td", "th"], recursive=False)]
            for row in table.select("tr")]
    models = [re.search(r"deepseek-[\w-]+", cell).group() for cell in rows[0][1:]]
    peaks = [[float(cell.removesuffix("元")) for cell in row[1:]] for row in rows
             if row and row[0] == "高峰时段"]
    if len(peaks) != 3 or any(len(row) != len(models) for row in peaks):
        raise ValueError("Official price format changed; inspect before paid calls")
    parsed = {model: {key: peaks[i][j] for i, key in enumerate(("input_hit", "input_miss", "output"))}
              for j, model in enumerate(models)}
    for role in ("splitter_model", "verifier_model"):
        model = cfg[role]
        if parsed.get(model) != cfg["prices_cny_per_million"][model]:
            raise ValueError("Configured prices differ from live official CNY peak prices")
    write_json(destination, {"fetched_at": now(), "url": cfg["price_source"], "page_sha256": digest(response.content),
        "official_table_rows": rows, "configured_prices_match": True, "peak_cny_per_million": parsed,
        "page_text": (soup.find("main") or soup).get_text(" ", strip=True),
        "interpretation": "actual debit not supplied; report half-peak to peak range using returned API usage"})
