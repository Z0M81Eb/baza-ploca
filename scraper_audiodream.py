import csv
import html
import re
import time
import requests

API_URL = "https://audiodream-shop.me/wp-json/wc/store/v1/products"
CAT_ID = 1076  # Vinil ploče
CSV_OUT = "katalog_audiodream.csv"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json",
}

NON_VINYL_RE = re.compile(
    r"\b(CD|DVD|BLU[\-\s]?RAY|KASETA|CASSETTE|GRAMOFON|POJAČALO|ZVUČNI|KABEL|IGLA|SLUŠALICE)\b",
    re.IGNORECASE,
)


def detect_format(title):
    t = title.upper()
    if re.search(r'\b7[\"\'\s]?|\bSINGL\b|\bSINGLE\b', t):
        return 'Singl 7"'
    if re.search(r'\b12[\"\'\s]?|\bMAXI\b', t):
        return 'Maxi 12"'
    return "LP"


def main():
    t0 = time.time()
    s = requests.Session()
    s.headers.update(HEADERS)

    rows = []
    seen_urls = set()
    greske = 0
    skipped_oos = 0
    skipped_nonvinyl = 0

    for page in range(1, 30):
        resp = None
        for attempt in range(3):
            try:
                r = s.get(API_URL, params={"category": CAT_ID, "per_page": 100, "page": page}, timeout=25)
                if r.status_code == 200:
                    resp = r
                    break
                if r.status_code == 400:
                    resp = r
                    break
            except Exception as e:
                print(f"[WARN] Page {page} attempt {attempt+1}: {e}")
            time.sleep(1.5 * (attempt + 1))

        if resp is None:
            greske += 1
            break
        if resp.status_code == 400:
            break

        items = resp.json()
        if not isinstance(items, list) or not items:
            break

        for it in items:
            if not it.get("is_in_stock", True):
                skipped_oos += 1
                continue

            title = html.unescape(str(it.get("name") or "")).strip()
            title = re.sub(r"\s+", " ", title)
            href = str(it.get("permalink") or "").strip()
            if not title or not href or href in seen_urls:
                continue
            seen_urls.add(href)

            if NON_VINYL_RE.search(title) and not re.search(r"\b(LP|2LP|3LP|VINYL|VINIL)\b", title, re.IGNORECASE):
                skipped_nonvinyl += 1
                continue

            prices = it.get("prices") or {}
            raw_p = prices.get("price") or prices.get("regular_price") or "0"
            mu_raw = prices.get("currency_minor_unit")
            minor_unit = int(mu_raw) if mu_raw is not None else 2
            try:
                val = float(raw_p) / (10 ** minor_unit)
            except Exception:
                continue
            if val <= 0:
                continue

            imgs = it.get("images") or []
            img_url = str(imgs[0].get("src") or "").strip() if imgs else ""

            rows.append({
                "Naslov": title,
                "Cijena": f"{val:.2f}",
                "URL_Proizvoda": href,
                "URL_Slike": img_url,
                "Tip_Artikla": detect_format(title),
                "Stanje_Medija": "Novo",
                "Stanje_Omota": "Novo",
            })

        print(f"Stranica {page}: {len(items)} stavki, ukupno_ok={len(rows)}")
        if len(items) < 100:
            break
        time.sleep(0.4)

    if rows and greske == 0:
        fieldnames = ["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Tip_Artikla", "Stanje_Medija", "Stanje_Omota"]
        with open(CSV_OUT, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        print(f"GOTOVO: {len(rows)} ploča zapisano u {CSV_OUT} (oos={skipped_oos}, nonvinyl={skipped_nonvinyl}) za {time.time()-t0:.1f}s")
    else:
        print(f"[WARN] Preskočeno prepisivanje CSV-a (greske={greske}, rows={len(rows)})")


if __name__ == "__main__":
    main()