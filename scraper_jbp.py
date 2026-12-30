import csv
import html
import re
import time
import requests

API_URL = "https://jbp.si/wp-json/wc/store/v1/products"
CAT_ID = 303  # LP (gramofonska-plosca)
CSV_OUT = "katalog_jbp.csv"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json",
}


def detect_format(title):
    t = title.upper()
    if re.search(r'\b7[\"\']|\bSINGL\b|\bSINGLE\b', t) and not re.search(r'\bLP\b|\b2LP\b|\b3LP\b', t):
        return 'Singl 7"'
    if re.search(r'\b12[\"\']|\bMAXI\b', t):
        return 'Maxi 12"'
    return "LP"


def extract_oznake(title, short_desc="", desc=""):
    oznake = []
    clean = html.unescape(re.sub(r"<[^>]+>", " ", f"{short_desc or ''} {desc or ''}"))
    comb = f"{title} {clean}"
    if not re.search(r"\b(knjiga|hardback|paperback|book)\b", title, re.I):
        if re.search(r"(?:^|[^0-9a-zA-Z])(?:1st|first|1\.|orig\.?|original)[\s\-/]+press(?:ing)?\b|\bprvo\s+izdanje\b|\bprva\s+izdaja\b", comb, re.I):
            oznake.append("1st_press")
        if re.search(r"\b(factory\s+sealed|sealed|zape[čc]a[ćc]en[oa]?|zape[čc]aten[oa]?)\b", clean, re.I) and "sealed with a kiss" not in comb.lower():
            oznake.append("sealed")
    return "|".join(oznake)


def main():
    t0 = time.time()
    s = requests.Session()
    s.headers.update(HEADERS)

    rows = []
    seen_urls = set()
    greske = 0
    skipped_oos = 0

    for page in range(1, 30):
        resp = None
        for attempt in range(3):
            try:
                r = s.get(API_URL, params={"category": CAT_ID, "per_page": 100, "page": page}, timeout=25)
                if r.status_code in (200, 400):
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

            # Provjeri je li second hand po kategorijama ili nazivu
            cat_slugs = " ".join(str(c.get("slug") or "").lower() for c in (it.get("categories") or []))
            is_sh = ("2nd-hand" in cat_slugs) or ("rabljeno" in cat_slugs) or ("2nd hand" in title.lower())
            stanje = "Rabljeno" if is_sh else "Novo"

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
                "Stanje_Medija": stanje,
                "Stanje_Omota": stanje,
                "Oznake": extract_oznake(title, it.get("short_description", ""), it.get("description", "")),
            })

        print(f"JBP stranica {page}: {len(items)} stavki, ukupno_ok={len(rows)}")
        if len(items) < 100:
            break
        time.sleep(0.3)

    if rows and greske == 0:
        fieldnames = ["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Tip_Artikla", "Stanje_Medija", "Stanje_Omota", "Oznake"]
        with open(CSV_OUT, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        print(f"JBP GOTOVO: {len(rows)} ploča zapisano u {CSV_OUT} (oos={skipped_oos}) za {time.time()-t0:.1f}s")
    else:
        print(f"[WARN] JBP preskočeno (greske={greske}, rows={len(rows)})")


if __name__ == "__main__":
    main()