import csv
import html
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import cloudscraper
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://maldoror.hr"
CSV_FILENAME = "maldoror_ploce.csv"
API_PRODUCTS_URL = f"{SITE_URL}/wp-json/wc/store/v1/products"
API_CATEGORIES_URL = f"{SITE_URL}/wp-json/wc/store/v1/products/categories"
BROJ_NITI = 4


def kreiraj_sesiju():
    s = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "desktop": True}
    )
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
        "Connection": "keep-alive",
    })
    return s


def sigurni_get(sesija, url, params=None, max_pokusaja=5, timeout=25):
    for pokusaj in range(1, max_pokusaja + 1):
        try:
            r = sesija.get(url, params=params, timeout=timeout)
            if r.status_code in (200, 400):
                return r
            if r.status_code == 429:
                ra = r.headers.get("Retry-After", "")
                wait = int(float(ra)) if ra and ra.replace(".", "", 1).isdigit() else min(15 * pokusaj, 60)
                time.sleep(wait)
                continue
            time.sleep(3 * pokusaj)
        except Exception:
            time.sleep(3 * pokusaj)
    return None


def ocisti_naziv(sirovi_naslov):
    cisti = html.unescape(sirovi_naslov)
    cisti = cisti.replace("–", "-").replace("—", "-")
    return " ".join(cisti.split()).strip()


def je_nevinil(naslov):
    n = naslov.lower()
    if re.search(r"\b(lp|2lp|3lp|vinyl|vinil|ep)\s*\+\s*(cd|dvd|blu-?ray)\b", n):
        return False
    if re.search(r"\b(cd|2cd|3cd|cd2|cd3|dvd|blu-?ray|mc|kazet[ae]?|kaset[ae]?|majica|t-shirt|hoodie|prišivak|patch|knjiga|kalendar|slipmat)\b", n):
        if not re.search(r"\b(lp|2lp|3lp|vinyl|vinil|7\"|12\"|ac/dc|lcd soundsystem)\b", n):
            return True
    return False


def odredi_tip_artikla(naziv):
    n_up = naziv.upper()
    if ' 12" MAXI' in n_up or "MAXI 12" in n_up:
        return 'Maxi 12"'
    if any(oznaka in n_up for oznaka in [' 7"', " 7''", " 7″", " SINGLE "]):
        return 'Singl 7"'
    return "LP"


def otkrij_vinil_kategorije(sesija):
    print("🔎 Pretražujem API za kategorije gramofonskih ploča na Maldororu...", flush=True)
    vinil_kategorije = []
    r = sigurni_get(sesija, API_CATEGORIES_URL, params={"per_page": 100})
    if r is not None and r.status_code == 200:
        try:
            for kat in r.json():
                ime = kat.get("name", "").lower()
                slug = kat.get("slug", "").lower()
                if "ploče" in ime or "ploce" in slug or "vinyl" in ime or "lp" in ime.split():
                    if "cd" not in ime:
                        vinil_kategorije.append(kat["id"])
                        print(f"  ✅ Pronađena vinil kategorija: {kat['name']} (ID: {kat['id']})", flush=True)
        except Exception as e:
            print(f"⚠️ Greška pri API dohvatu kategorija: {e}", flush=True)
    return vinil_kategorije


def scrape_maldoror():
    t_start = time.time()
    sve_ploce = {}
    aktivni_linkovi = set()
    greske = 0

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    sve_ploce[row[2]] = row
        print(f"📦 Učitano {len(sve_ploce)} postojećih zapisa iz {CSV_FILENAME}.", flush=True)

    sesija = kreiraj_sesiju()
    kategorije_ids = otkrij_vinil_kategorije(sesija)
    if not kategorije_ids:
        print("❌ Nisam uspio detektirati nijednu vinil kategoriju — zadržavam staru bazu.", flush=True)
        return

    print("🚀 Pokrećem paralelni WooCommerce API dohvat (Maldoror)...", flush=True)

    def obradi_stavke(proizvodi):
        for p in proizvodi:
            if not p.get("is_purchasable", True) or not p.get("is_in_stock", True):
                continue

            naslov = ocisti_naziv(p.get("name", ""))
            link = (p.get("permalink") or "").strip()
            if not naslov or not link or je_nevinil(naslov):
                continue

            cijene_blok = p.get("prices") or {}
            raw_cijena = cijene_blok.get("price") or cijene_blok.get("sale_price") or cijene_blok.get("regular_price") or "0"
            mu_raw = cijene_blok.get("currency_minor_unit")
            minor_unit = int(mu_raw) if mu_raw is not None else 2
            try:
                val = float(raw_cijena) / (10 ** minor_unit)
                if val <= 0:
                    continue
                cijena = f"{val:.2f}"
            except Exception:
                continue

            slike = p.get("images") or []
            slika_url = slike[0].get("src", "") if slike and isinstance(slike, list) else ""
            if not slika_url and link in sve_ploce and len(sve_ploce[link]) >= 4:
                slika_url = sve_ploce[link][3]

            tip_artikla = odredi_tip_artikla(naslov)
            stanje = "Rabljeno" if any(x in naslov.lower() for x in ["rabljeno", "second hand", "polovno"]) else "Novo"

            sve_ploce[link] = [naslov, cijena, link, slika_url, stanje, stanje, tip_artikla]
            aktivni_linkovi.add(link)

    def dohvati_stranicu(kat_id, pg):
        s = kreiraj_sesiju()
        r = sigurni_get(s, API_PRODUCTS_URL, params={"per_page": 100, "page": pg, "category": str(kat_id)})
        if r is None:
            return pg, None
        if r.status_code == 400:
            return pg, []
        try:
            return pg, r.json()
        except Exception:
            return pg, None

    for kat_id in kategorije_ids:
        r1 = sigurni_get(sesija, API_PRODUCTS_URL, params={"per_page": 100, "page": 1, "category": str(kat_id)})
        if r1 is None or r1.status_code != 200:
            greske += 1
            continue

        ukupno_stranica = max(1, int(r1.headers.get("X-WP-TotalPages", 1) or 1))
        print(f"📂 KATEGORIJA ID {kat_id} -> {r1.headers.get('X-WP-Total', '?')} artikala kroz {ukupno_stranica} str.", flush=True)
        obradi_stavke(r1.json())

        if ukupno_stranica > 1:
            with ThreadPoolExecutor(max_workers=BROJ_NITI) as ex:
                futs = [ex.submit(dohvati_stranicu, kat_id, pg) for pg in range(2, ukupno_stranica + 1)]
                for fut in as_completed(futs):
                    pg, items = fut.result()
                    if items is None:
                        greske += 1
                        continue
                    obradi_stavke(items)

    if greske == 0 and len(aktivni_linkovi) > 20:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        print(f"\n🧹 Sinkronizacija završena! Uklonjeno {pocetni_broj - len(sve_ploce)} rasprodanih artikala.", flush=True)
    else:
        print(f"\n⚠️ Oprez: Greške={greske}, aktivnih={len(aktivni_linkovi)}. Preskačem brisanje starih zapisa.", flush=True)

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            writer.writerows(sve_ploce.values())
        ukupno_slika = sum(1 for v in sve_ploce.values() if len(v) >= 4 and v[3])
        print(f"🎉 Maldoror GOTOVO za {time.time() - t_start:.1f}s! U bazi je {len(sve_ploce)} ploča (Sa slikom: {ukupno_slika}).", flush=True)


if __name__ == "__main__":
    scrape_maldoror()
