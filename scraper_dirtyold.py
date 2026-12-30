import csv
import html
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://www.dirtyoldempire.com"
API_PRODUCTS_URL = f"{SITE_URL}/wp-json/wc/store/v1/products"
API_CATEGORIES_URL = f"{SITE_URL}/wp-json/wc/store/v1/products/categories"
CSV_FILENAME = "dirtyold_ploce.csv"
BROJ_NITI = 4

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": f"{SITE_URL}/",
    "Connection": "keep-alive",
}


def kreiraj_sesiju():
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def sigurni_api_get(sesija, url, params=None, max_pokusaja=6, timeout=30):
    for pokusaj in range(1, max_pokusaja + 1):
        try:
            r = sesija.get(url, params=params, timeout=timeout)
            if r.status_code in (200, 400):
                return r
            if r.status_code == 429:
                ra = r.headers.get("Retry-After", "")
                wait = int(float(ra)) if ra and ra.replace(".", "", 1).isdigit() else min(15 * pokusaj, 90)
                print(f"   ⏳ HTTP 429 (pokušaj {pokusaj}/{max_pokusaja}) — čekam {wait}s...", flush=True)
                time.sleep(wait)
                continue
            print(f"   ⚠️ HTTP {r.status_code} (pokušaj {pokusaj}/{max_pokusaja}) — čekam {4 * pokusaj}s...", flush=True)
            time.sleep(4 * pokusaj)
        except Exception as e:
            print(f"   ⚠️ Mrežna greška ({pokusaj}/{max_pokusaja}): {e} — čekam {4 * pokusaj}s...", flush=True)
            time.sleep(4 * pokusaj)
    return None


def normaliziraj_link(href):
    if not href:
        return ""
    return str(href).strip().split("?")[0].rstrip("/") + "/"


def otkrij_id_kategorije_vinila(sesija):
    r = sigurni_api_get(sesija, API_CATEGORIES_URL, params={"per_page": 100})
    if r is not None and r.status_code == 200:
        try:
            for kat in r.json():
                if kat.get("slug", "").lower() == "vinil":
                    print(f"✅ Pronađena kategorija: {kat.get('name')} (ID: {kat.get('id')}, count: {kat.get('count')})", flush=True)
                    return kat["id"]
        except Exception:
            pass
    return 420


def je_nevinil(naslov, kat_slugs):
    if any(z in kat_slugs for z in ["pribor-accessories", "slipmat", "knjige", "majice", "merch", "cd", "kazete"]):
        if not any(v in naslov.lower() for v in ["lp", "vinyl", "vinil", '7"', '12"']):
            return True
    n = naslov.lower()
    if re.search(r"\b(lp|2lp|3lp|vinyl|vinil|ep)\s*\+\s*(cd|dvd|blu-?ray)\b", n):
        return False
    if re.search(r"\b(cd|2cd|3cd|cd2|cd3|dvd|blu-?ray|kazet[ae]?|kaset[ae]?|t-shirt|majica|hoodie|knjiga|slipmat|četka|zaštitni omot|vanjski omot|unutarnji omot|tekućina za čišćenje)\b", n):
        if not re.search(r"\b(lp|2lp|3lp|vinyl|vinil|ac/dc|lcd soundsystem)\b", n):
            return True
    return False


def odredi_tip_artikla(kategorije_slugs, naslov):
    if any(s in kategorije_slugs for s in ["single", "7-box-set"]):
        return 'Singl 7"'
    naslov_low = naslov.lower()
    if any(oznaka in naslov_low for oznaka in [' 7"', ' 7″', " 7''", " 7′"]):
        return 'Singl 7"'
    if '12" maxi' in naslov_low or "maxi 12" in naslov_low:
        return 'Maxi 12"'
    return "LP"


def scrape_dirtyold():
    t_start = time.time()
    sve_ploce = {}
    aktivni_linkovi = set()
    neuspjele_stranice = []

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    try:
                        if float(row[1]) > 3500:
                            continue
                    except Exception:
                        pass
                    norm_k = normaliziraj_link(row[2])
                    row[2] = norm_k
                    sve_ploce[norm_k] = row
        print(f"📦 Učitano {len(sve_ploce)} postojećih zapisa iz {CSV_FILENAME}.", flush=True)

    sesija = kreiraj_sesiju()
    kat_id = otkrij_id_kategorije_vinila(sesija)
    print(f"🚀 Pokrećem paralelni WC Store API dohvat za Dirty Old Shop (Kat. ID: {kat_id})...", flush=True)

    r1 = sigurni_api_get(sesija, API_PRODUCTS_URL, params={"category": str(kat_id), "stock_status": "instock", "per_page": 100, "page": 1})
    if r1 is None or r1.status_code != 200:
        print("❌ Prva stranica nije dostupna — zadržavam staru bazu.", flush=True)
        return

    ukupno_stranica = max(1, int(r1.headers.get("X-WP-TotalPages", 1) or 1))
    print(f"📊 API javlja: {r1.headers.get('X-WP-Total', '?')} dostupnih vinila kroz {ukupno_stranica} stranica.", flush=True)

    def obradi_stavke(proizvodi):
        for p in proizvodi:
            if not p.get("is_in_stock", False) or not p.get("is_purchasable", True):
                continue

            kat_slugs = [k.get("slug", "").lower() for k in (p.get("categories") or [])]
            naslov = re.sub(r"\s+", " ", html.unescape(p.get("name", ""))).strip()
            link = normaliziraj_link(p.get("permalink", ""))
            if not naslov or not link or je_nevinil(naslov, kat_slugs):
                continue

            prices = p.get("prices") or {}
            raw_price = prices.get("price") or prices.get("sale_price") or prices.get("regular_price") or "0"
            mu_raw = prices.get("currency_minor_unit")
            minor_unit = int(mu_raw) if mu_raw is not None else 2
            try:
                val = float(raw_price) / (10 ** minor_unit)
                if val <= 0 or val > 3500:
                    continue
                cijena = f"{val:.2f}"
            except Exception:
                continue

            slike = p.get("images") or []
            slika_url = slike[0].get("src", "").replace(" ", "%20") if slike else ""
            if not slika_url and link in sve_ploce and len(sve_ploce[link]) >= 4:
                slika_url = sve_ploce[link][3]

            tip_artikla = odredi_tip_artikla(kat_slugs, naslov)
            stanje = "Rabljeno" if any(r_kw in naslov.lower() for r_kw in ["second hand", "used", "rabljeno", "polovno"]) else "Novo"

            sve_ploce[link] = [naslov, cijena, link, slika_url, stanje, stanje, tip_artikla]
            aktivni_linkovi.add(link)

    obradi_stavke(r1.json())

    def dohvati_stranicu(pg):
        s = kreiraj_sesiju()
        r = sigurni_api_get(s, API_PRODUCTS_URL, params={"category": str(kat_id), "stock_status": "instock", "per_page": 100, "page": pg})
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
                    neuspjele_stranice.append(pg)
                    continue
                obradi_stavke(items)
                if gotovo % 15 == 0 or gotovo == ukupno_stranica:
                    print(f"   ⚡ Obrađeno {gotovo}/{ukupno_stranica} str. | Ukupno aktivnih: {len(aktivni_linkovi)}", flush=True)

    if not neuspjele_stranice and len(aktivni_linkovi) > 1000:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        print(f"\n🧹 Sinkronizacija završena! Uklonjeno {pocetni_broj - len(sve_ploce)} rasprodanih artikala.", flush=True)
    else:
        print(f"\n⚠️ Oprez: Neuspjele stranice ({neuspjele_stranice}) ili premalo artikala ({len(aktivni_linkovi)}). Zadržavam staru bazu.", flush=True)

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            writer.writerows(sve_ploce.values())
        ukupno_slika = sum(1 for v in sve_ploce.values() if len(v) >= 4 and v[3])
        print(f"🎉 Dirty Old Shop GOTOVO za {time.time() - t_start:.1f}s! U bazi je {len(sve_ploce)} ploča (Sa slikom: {ukupno_slika}).", flush=True)


if __name__ == "__main__":
    scrape_dirtyold()
