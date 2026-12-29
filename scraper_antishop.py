import csv
import html
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

try:
    import cloudscraper
except Exception:
    cloudscraper = None

try:
    from curl_cffi import requests as cffi_requests
except Exception:
    cffi_requests = None

SITE_URL = "https://antishop.rs"
API_URL = f"{SITE_URL}/wp-json/wc/store/v1/products"
CSV_FILENAME = "antishop_ploce.csv"
CATEGORY_ID = 4421  # ploce
RSD_TO_EUR = 117.15
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "sr-RS,sr;q=0.9,hr;q=0.8,en;q=0.7",
}

ACTIVE_BACKEND = "requests"


def napravi_klijent(backend):
    if backend == "curl_cffi" and cffi_requests is not None:
        return cffi_requests.Session(impersonate="chrome124")
    if backend == "cloudscraper" and cloudscraper is not None:
        return cloudscraper.create_scraper()
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def odaberi_backend():
    global ACTIVE_BACKEND
    for b in ["requests", "cloudscraper", "curl_cffi"]:
        if b == "cloudscraper" and cloudscraper is None:
            continue
        if b == "curl_cffi" and cffi_requests is None:
            continue
        try:
            s = napravi_klijent(b)
            r = s.get(API_URL, params={"category": CATEGORY_ID, "per_page": 100, "page": 1}, headers=HEADERS, timeout=25)
            ct = (r.headers.get("Content-Type") or "").lower()
            if r.status_code == 200 and "json" in ct:
                ACTIVE_BACKEND = b
                print(f"✅ Aktivan backend: {b} (HTTP 200, Total={r.headers.get('X-WP-Total', '?')})", flush=True)
                return r.json(), int(r.headers.get("X-WP-TotalPages", 0) or 0)
            snippet = re.sub(r"\s+", " ", (r.text or "")[:140])
            print(f"   ⚠️ Backend {b}: HTTP {r.status_code} | CT={ct} | {snippet}", flush=True)
        except Exception as e:
            print(f"   ⚠️ Backend {b} greška: {e}", flush=True)
    return None, 0


def dohvati_stranicu(page):
    sesija = napravi_klijent(ACTIVE_BACKEND)
    for i in range(4):
        try:
            r = sesija.get(
                API_URL,
                params={"category": CATEGORY_ID, "per_page": 100, "page": page},
                headers=HEADERS,
                timeout=30,
            )
            if r.status_code == 200:
                return page, r.json(), int(r.headers.get("X-WP-TotalPages", 0) or 0)
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2.5 * (i + 1))
                continue
            return page, None, 0
        except Exception:
            time.sleep(2 * (i + 1))
    return page, None, 0


def ocisti_naslov(raw):
    t = html.unescape(str(raw or ""))
    return re.sub(r"\s+", " ", t).strip()


def je_nevinil(naslov):
    n = naslov.lower()
    if re.search(r"\b(lp|vinyl|vinil|ep)\s*\+\s*(cd|dvd)\b", n):
        return False
    if re.search(r"\b(cd|2cd|3cd|dvd|blu-?ray|kaseta|kazeta|majica|t-shirt|duks|knjiga|četka|zaštita|omot|slipmat|gramofon|igla)\b", n):
        return True
    return False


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
                    sve[row[2]] = row

    print("🚀 Pokrećem scraper: Anti Shop Beograd (WC Store API, RSD -> EUR)...", flush=True)
    first_items, total_pages = odaberi_backend()
    if not isinstance(first_items, list) or not first_items:
        print("❌ Prva stranica nije dostupna ni s jednim backendom, prekidam bez brisanja stare baze.", flush=True)
        return

    print(f"📊 Otkriveno ukupno {total_pages} stranica (100/str).", flush=True)

    def obradi_stavke(items):
        for p in items:
            if not p.get("is_in_stock", True):
                continue
            naslov = ocisti_naslov(p.get("name", ""))
            link = (p.get("permalink") or "").strip()
            if not naslov or not link or je_nevinil(naslov):
                continue

            prices = p.get("prices") or {}
            mu_raw = prices.get("currency_minor_unit")
            minor = int(mu_raw) if mu_raw is not None else 2
            raw_p = prices.get("price") or prices.get("sale_price") or prices.get("regular_price") or "0"
            try:
                rsd = float(raw_p) / (10 ** minor)
                eur = rsd / RSD_TO_EUR
            except Exception:
                continue
            if eur <= 0.5:
                continue

            imgs = p.get("images") or []
            slika = (imgs[0].get("src") or "").strip() if imgs else ""
            tip = 'Singl 7"' if any(x in naslov.upper() for x in [' 7"', " 7''", "SINGL", "SINGLE"]) else "LP"

            sve[link] = [naslov, f"{eur:.2f}", link, slika, "Novo", "Novo", tip]
            aktivni.add(link)

    obradi_stavke(first_items)

    if total_pages > 1:
        with ThreadPoolExecutor(max_workers=5) as ex:
            futs = [ex.submit(dohvati_stranicu, pg) for pg in range(2, total_pages + 1)]
            gotovo = 1
            for fut in as_completed(futs):
                pg, items, _ = fut.result()
                gotovo += 1
                if items is None:
                    greske += 1
                    continue
                obradi_stavke(items)
                if gotovo % 15 == 0 or gotovo == total_pages:
                    print(f"   ⚡ Obrađeno {gotovo}/{total_pages} str. | Aktivnih LP: {len(aktivni)}", flush=True)

    if greske == 0 and len(aktivni) >= 200:
        prije = len(sve)
        sve = {k: v for k, v in sve.items() if k in aktivni}
        print(f"🧹 Očišćeno {prije - len(sve)} rasprodanih artikala.", flush=True)

    if sve:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            w.writerows(sve.values())
        print(f"🎉 Anti Shop GOTOVO za {time.time()-t0:.1f}s! Pohranjeno {len(sve)} ploča (EUR).", flush=True)


if __name__ == "__main__":
    scrape()
