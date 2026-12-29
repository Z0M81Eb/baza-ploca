import csv
import html
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

SITE_URL = "https://dancingbear.hr"
API_PRODUCTS_URL = f"{SITE_URL}/wp-json/wc/store/v1/products"
API_CATEGORIES_URL = f"{SITE_URL}/wp-json/wc/store/v1/products/categories"
CSV_FILENAME = "dancingbear_ploce.csv"
BROJ_NITI = 4

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": f"{SITE_URL}/",
}


def kreiraj_sesiju():
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def sigurni_get(session, url, params=None, max_retries=6, timeout=30):
    for pokusaj in range(1, max_retries + 1):
        try:
            res = session.get(url, params=params, timeout=timeout)
            if res.status_code in (200, 400):
                return res
            if res.status_code == 429:
                ra = res.headers.get("Retry-After", "")
                wait = int(float(ra)) if ra and ra.replace(".", "", 1).isdigit() else min(15 * pokusaj, 90)
                print(f"   ⏳ [429 — čekam {wait}s]", flush=True)
                time.sleep(wait)
                continue
            print(f"   ⚠️ [HTTP {res.status_code} — čekam {4 * pokusaj}s]", flush=True)
            time.sleep(4 * pokusaj)
        except Exception as e:
            print(f"   ⚠️ [Mrežna greška ({pokusaj}/{max_retries}): {e}]", flush=True)
            time.sleep(4 * pokusaj)
    return None


def otkrij_id_vinyl_kategorije(session):
    res = sigurni_get(session, API_CATEGORIES_URL, params={"per_page": 100}, max_retries=4)
    if res is not None and res.status_code == 200:
        try:
            for kat in res.json():
                if kat.get("slug", "").lower() == "vinyl":
                    print(f"✅ Pronađena kategorija: {kat.get('name')} (ID: {kat.get('id')}, count: {kat.get('count')})", flush=True)
                    return kat["id"]
        except Exception:
            pass
    return 7


def je_nevinil(naslov, kat_slugs):
    n = naslov.lower()
    if re.search(r"\b(lp|2lp|3lp|vinyl|vinil|ep)\s*\+\s*(cd|dvd|blu-?ray)\b", n):
        return False
    if any(x in kat_slugs for x in ["merch", "majice", "knjige", "gramofoni", "oprema", "pribor", "kazete", "dvd", "blu-ray"]):
        if not any(v in n for v in ["lp", "vinyl", "vinil", '7"', '12"']):
            return True
    if re.search(r"\b(cd|2cd|3cd|4cd|cd2|cd3|cd5|dvd|blu-?ray|mc|kazet[ae]?|kaset[ae]?|gramofon|turntable|slipmat|igla|zvučnica|majica|t-shirt|hoodie|knjiga|četka|tekućina za čišćenje)\b", n):
        if not re.search(r"\b(lp|2lp|3lp|vinyl|vinil|ac/dc|lcd soundsystem)\b", n):
            return True
    return False


def odredi_tip(naslov):
    u = naslov.upper()
    if any(x in u for x in [' 7"', " 7''", " 7″", " 7-INCH", " SINGL", " SINGLE"]):
        return 'Singl 7"'
    if any(x in u for x in [' 12" MAXI', " MAXI 12"]):
        return 'Maxi 12"'
    return "LP"


def scrape_dancingbear():
    t_start = time.time()
    print("🚀 DANCING BEAR: Pokrećem brzi paralelni Vinyl API Sweep (per_page=100, instock)...", flush=True)

    sve_ploce = {}
    aktivni_linkovi = set()
    neuspjele_stranice = 0

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    sve_ploce[row[2]] = row
        print(f"📦 Učitano {len(sve_ploce)} postojećih ploča iz memorije.", flush=True)

    session = kreiraj_sesiju()
    vinyl_cat_id = otkrij_id_vinyl_kategorije(session)

    # Prvo provjeri per_page=100 (ako API smanji na manji limit, X-WP-TotalPages će točno reći koliko stranica ima!)
    first_res = sigurni_get(
        session,
        API_PRODUCTS_URL,
        params={"category": str(vinyl_cat_id), "stock_status": "instock", "per_page": 100, "page": 1},
    )
    if first_res is None or first_res.status_code != 200:
        print("❌ Prva stranica nije dostupna — zadržavam staru bazu bez brisanja.", flush=True)
        return

    first_data = first_res.json()
    if not isinstance(first_data, list) or not first_data:
        print("❌ Prazan odgovor na 1. stranici — zadržavam staru bazu.", flush=True)
        return

    actual_per_page = len(first_data)
    ukupno_stranica = max(1, int(first_res.headers.get("X-WP-TotalPages", 1) or 1))
    print(f"📊 API javlja: {first_res.headers.get('X-WP-Total', '?')} dostupnih vinila kroz {ukupno_stranica} stranica ({actual_per_page}/str).", flush=True)

    def obradi_stavke(data):
        dod = 0
        for item in data:
            if not item.get("is_in_stock", False):
                continue
            title = re.sub(r"\s+", " ", html.unescape(item.get("name", ""))).strip()
            link = (item.get("permalink") or "").strip()
            if not title or not link:
                continue

            kat_slugs = [k.get("slug", "").lower() for k in (item.get("categories") or [])]
            if je_nevinil(title, kat_slugs):
                continue

            prices = item.get("prices") or {}
            raw_price = prices.get("price") or prices.get("sale_price") or prices.get("regular_price") or "0"
            mu_raw = prices.get("currency_minor_unit")
            minor_unit = int(mu_raw) if mu_raw is not None else 2
            try:
                price_val = float(raw_price) / (10 ** minor_unit)
            except Exception:
                continue
            if price_val <= 0:
                continue

            images = item.get("images") or []
            img_url = (images[0].get("src") or "").strip() if images and isinstance(images, list) else ""
            if not img_url and link in sve_ploce and len(sve_ploce[link]) >= 4:
                img_url = sve_ploce[link][3]

            tip = odredi_tip(title)
            aktivni_linkovi.add(link)
            sve_ploce[link] = [title, f"{price_val:.2f}", link, img_url, "Novo", "Novo", tip]
            dod += 1
        return dod

    obradi_stavke(first_data)

    def dohvati_stranicu(pg):
        s = kreiraj_sesiju()
        r = sigurni_get(
            s,
            API_PRODUCTS_URL,
            params={"category": str(vinyl_cat_id), "stock_status": "instock", "per_page": 100, "page": pg},
        )
        if r is None:
            return pg, None
        if r.status_code == 400:
            return pg, []
        try:
            return pg, r.json()
        except Exception:
            return pg, None

    if ukupno_stranica > 1:
        with ThreadPoolExecutor(max_workers=BROJ_NITI) as ex:
            futs = [ex.submit(dohvati_stranicu, pg) for pg in range(2, ukupno_stranica + 1)]
            gotovo = 1
            for fut in as_completed(futs):
                pg, items = fut.result()
                gotovo += 1
                if items is None:
                    neuspjele_stranice += 1
                    continue
                obradi_stavke(items)
                if gotovo % 15 == 0 or gotovo == ukupno_stranica:
                    print(f"   ⚡ Obrađeno {gotovo}/{ukupno_stranica} str. | Aktivnih LP: {len(aktivni_linkovi)}", flush=True)

    if neuspjele_stranice == 0 and len(aktivni_linkovi) > 500:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        print(f"\n🧹 Sinkronizacija završena! Uklonjeno {pocetni_broj - len(sve_ploce)} rasprodanih ploča.", flush=True)
    else:
        print(f"\n⚠️ Oprez: Neuspjelih stranica: {neuspjele_stranice}, aktivnih: {len(aktivni_linkovi)}. Zadržavam postojeću bazu.", flush=True)

    with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
        writer.writerows(sve_ploce.values())

    print(f"🎉 Dancing Bear GOTOVO za {time.time() - t_start:.1f}s! U bazi je {len(sve_ploce)} ploča.", flush=True)


if __name__ == "__main__":
    scrape_dancingbear()
