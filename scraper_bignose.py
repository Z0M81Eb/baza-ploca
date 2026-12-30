import csv
import html
import os
import re
import time
import requests

try:
    from curl_cffi import requests as cffi_requests
except Exception:
    cffi_requests = None

SITE_URL = "https://bignose.si"
API_URL = f"{SITE_URL}/wp-json/wc/store/v1/products"
CSV_FILENAME = "bignose_ploce.csv"
CATEGORIES = [33]  # records
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}


def kreiraj_sesiju():
    if cffi_requests is not None:
        return cffi_requests.Session(impersonate="chrome120")
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def sigurni_get(sesija, url, params=None, pokusaji=4):
    for i in range(pokusaji):
        try:
            r = sesija.get(url, params=params, headers=HEADERS, timeout=25)
            if r.status_code == 200:
                return r
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2.5 * (i + 1))
                continue
            print(f"   ⚠️ HTTP {r.status_code} za {url} {params}", flush=True)
            return None
        except Exception as e:
            print(f"   ⚠️ Greška ({i+1}/{pokusaji}): {e}", flush=True)
            time.sleep(2 * (i + 1))
    return None


def ocisti_naslov(raw):
    t = html.unescape(str(raw or ""))
    return re.sub(r"\s+", " ", t).strip()


def je_nevinil(naslov, cats):
    n = naslov.lower()
    cat_slugs = " ".join(c.get("slug", "").lower() for c in (cats or []))
    if any(x in cat_slugs for x in ["gramofon", "igle", "dvs", "merch", "oprema", "knjig", "cd", "cassette", "kaset"]):
        if not any(v in n for v in ["lp", "vinyl", "12\"", "7\""]):
            return True
    if re.search(r"\b(lp|vinyl|vinil|ep)\s*\+\s*(cd|dvd)\b", n):
        return False
    if re.search(r"\b(cd|2cd|3cd|dvd|blu-?ray|cassette|kaseta|turntable|slipmat|needle|stylus|t-shirt|hoodie|book|bag|tote)\b", n):
        return True
    return False


def odredi_stanje(naslov, cats, short_desc):
    blob = (naslov + " " + " ".join(c.get("slug", "") + " " + c.get("name", "") for c in (cats or [])) + " " + (short_desc or "")).lower()
    if any(x in blob for x in ["second hand", "second-hand", "rabljen", "used"]):
        return "Rabljeno"
    return "Novo"


def odredi_tip(naslov):
    u = naslov.upper()
    if any(x in u for x in [' 7"', " 7''", " 7″", "7 INCH", "SINGL"]):
        return 'Singl 7"'
    return "LP"


def izvuci_oznake_bignose(naslov, short_desc="", desc=""):
    oznake = []
    clean = html.unescape(re.sub(r"<[^>]+>", " ", f"{short_desc or ''} {desc or ''}"))
    comb = f"{naslov} {clean}"
    if not re.search(r"\b(knjiga|hardback|paperback|book)\b", naslov, re.I):
        if re.search(r"(?:^|[^0-9a-zA-Z])(?:1st|first|1\.|orig\.?|original)[\s\-/]+press(?:ing)?\b|\bprvo\s+izdanje\b|\bprva\s+izdaja\b", comb, re.I):
            oznake.append("1st_press")
        if re.search(r"\b(factory\s+sealed|sealed|zape[čc]a[ćc]en[oa]?|zape[čc]aten[oa]?)\b", clean, re.I) and "sealed with a kiss" not in comb.lower():
            oznake.append("sealed")
    return "|".join(oznake)


def scrape():
    t0 = time.time()
    sve = {}
    aktivni = set()
    greske = 0

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            r = csv.reader(f)
            next(r, None)
            for row in r:
                if len(row) >= 7:
                    sve[row[2]] = (row + [""])[:8]

    sesija = kreiraj_sesiju()
    print("🚀 Pokrećem scraper: Big Nose Shop Ljubljana (WC Store API)...", flush=True)

    for cat_id in CATEGORIES:
        page = 1
        while True:
            resp = sigurni_get(sesija, API_URL, params={"category": cat_id, "per_page": 100, "page": page})
            if resp is None:
                greske += 1
                break
            try:
                items = resp.json()
            except Exception:
                greske += 1
                break
            if not isinstance(items, list) or not items:
                break

            dodano = 0
            for p in items:
                if not p.get("is_in_stock", True):
                    continue
                naslov = ocisti_naslov(p.get("name", ""))
                link = (p.get("permalink") or "").strip()
                cats = p.get("categories") or []
                if not naslov or not link or je_nevinil(naslov, cats):
                    continue

                prices = p.get("prices") or {}
                mu_raw = prices.get("currency_minor_unit")
                minor = int(mu_raw) if mu_raw is not None else 2
                raw_p = prices.get("price") or prices.get("sale_price") or prices.get("regular_price") or "0"
                try:
                    cijena_val = float(raw_p) / (10 ** minor)
                except Exception:
                    continue
                if cijena_val <= 0:
                    continue

                imgs = p.get("images") or []
                slika = (imgs[0].get("src") or "").strip() if imgs else ""
                stanje = odredi_stanje(naslov, cats, p.get("short_description", ""))
                tip = odredi_tip(naslov)
                oznake = izvuci_oznake_bignose(naslov, p.get("short_description", ""), p.get("description", ""))

                sve[link] = [naslov, f"{cijena_val:.2f}", link, slika, stanje, stanje, tip, oznake]
                aktivni.add(link)
                dodano += 1

            print(f"   ⚡ Big Nose | Str. {page}: učitano {len(items)}, dostupnih LP: {dodano}", flush=True)
            total_pages = int(resp.headers.get("X-WP-TotalPages", 0) or 0)
            if len(items) < 100 or (total_pages and page >= total_pages):
                break
            page += 1
            time.sleep(0.35)

    if greske == 0 and len(aktivni) >= 50:
        prije = len(sve)
        sve = {k: v for k, v in sve.items() if k in aktivni}
        print(f"🧹 Očišćeno {prije - len(sve)} rasprodanih artikala.", flush=True)

    if sve:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla", "Oznake"])
            w.writerows((r + [""])[:8] for r in sve.values())
        print(f"🎉 Big Nose GOTOVO za {time.time()-t0:.1f}s! Pohranjeno {len(sve)} ploča.", flush=True)


if __name__ == "__main__":
    scrape()
