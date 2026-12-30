import csv
import html
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

CAT_URL = "https://www.on-parole.com/en/11-vinyl"
CSV_OUT = "katalog_onparole.csv"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
}


def detect_format(title):
    t = title.upper()
    if re.search(r'\b7[\"\']|\b7INCH\b|\b7-INCH\b', t) and not re.search(r'\bLP\b|\b2LP\b|\b3LP\b', t):
        return 'Singl 7"'
    if re.search(r'\b12[\"\']|\bMAXI\b|\b10[\"\']', t) and not re.search(r'\bLP\b|\b2LP\b', t):
        return 'Maxi 12"'
    return "LP"


def fetch_page(page):
    s = requests.Session()
    s.headers.update(HEADERS)
    for attempt in range(5):
        try:
            r = s.get(CAT_URL, params={"page": page}, timeout=25)
            if r.status_code == 200:
                return page, r.json(), None
        except Exception as e:
            err = str(e)
        time.sleep(1.2 * (attempt + 1))
    return page, None, f"Failed page {page}"


def parse_products(prods):
    out = []
    oos = 0
    for p in prods:
        if not p.get("add_to_cart_url"):
            oos += 1
            continue
        title = html.unescape(str(p.get("name") or "")).strip()
        title = re.sub(r"\s+", " ", title)
        href = str(p.get("url") or p.get("link") or "").strip()
        if not title or not href:
            continue
        try:
            val = float(p.get("price_amount") or 0)
        except Exception:
            continue
        if val <= 0:
            continue

        cover = p.get("cover") or {}
        img_url = ""
        if isinstance(cover, dict):
            img_url = (
                (cover.get("large") or {}).get("url")
                or (cover.get("medium") or {}).get("url")
                or (cover.get("bySize") or {}).get("large_default", {}).get("url")
                or ""
            )

        out.append({
            "Naslov": title,
            "Cijena": f"{val:.2f}",
            "URL_Proizvoda": href,
            "URL_Slike": str(img_url).strip(),
            "Tip_Artikla": detect_format(title),
            "Stanje_Medija": "Novo",
            "Stanje_Omota": "Novo",
        })
    return out, oos


def main():
    t0 = time.time()
    p1, d1, err1 = fetch_page(1)
    if d1 is None:
        raise SystemExit(f"NeuspjeÃ…Â¡no uÃ„Âitavanje stranice 1: {err1}")

    pages_count = int((d1.get("pagination") or {}).get("pages_count") or 1)
    print(f"On Parole: ukupno {pages_count} stranica ({(d1.get('pagination') or {}).get('total_items')} stavki)")

    all_pages = {1: d1.get("products") or []}
    greske = 0

    if pages_count > 1:
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = [ex.submit(fetch_page, pg) for pg in range(2, pages_count + 1)]
            for fut in as_completed(futs):
                pg, data, err = fut.result()
                if data is None:
                    print(f"[ERR] {err}")
                    greske += 1
                else:
                    all_pages[pg] = data.get("products") or []

    rows = []
    seen_urls = set()
    total_oos = 0
    for pg in sorted(all_pages.keys()):
        parsed, oos = parse_products(all_pages[pg])
        total_oos += oos
        for row in parsed:
            if row["URL_Proizvoda"] not in seen_urls:
                seen_urls.add(row["URL_Proizvoda"])
                rows.append(row)

    if len(rows) >= 500 and greske <= max(3, int(pages_count * 0.05)):
        fieldnames = ["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Tip_Artikla", "Stanje_Medija", "Stanje_Omota"]
        with open(CSV_OUT, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        print(f"ON PAROLE GOTOVO: {len(rows)} ploÃ„Âa zapisano u {CSV_OUT} (oos={total_oos}) za {time.time()-t0:.1f}s")
    else:
        print(f"[WARN] On Parole preskoÃ„Âeno (greske={greske}, rows={len(rows)})")


if __name__ == "__main__":
    main()