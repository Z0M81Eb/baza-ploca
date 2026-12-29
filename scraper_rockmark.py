import csv
import html
import os
import re
import time
import cloudscraper
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://www.rockmark.hr"
CSV_FILENAME = "rockmark_ploce.csv"
API_PRODUCTS_URL = f"{SITE_URL}/wp-json/wc/store/v1/products"
KATEGORIJA_ID = "777"  # Kategorija "CD / DVD / LP"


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


def je_li_vinil(naslov):
    n_up = naslov.upper()
    if re.search(r"\b(LP|2LP|3LP|VINYL|VINIL)\s*\+\s*(CD|DVD)\b", n_up):
        return True
    if re.search(r"\b(CD|2CD|3CD|DVD|BLU-RAY|KASETA|KAZETA)\b", n_up):
        return False
    oznake_vinila = [" LP", "-LP", "(LP)", "VINYL", "VINIL", " PLOČA", " PLOCA", " 2LP", " 3LP", ' 7"', ' 12"']
    return any(x in n_up for x in oznake_vinila)


def odredi_tip_artikla(naziv):
    n_up = naziv.upper()
    if any(oznaka in n_up for oznaka in [' 7"', " 7''", " 7″", " SINGLE"]):
        return 'Singl 7"'
    return "LP"


def scrape_rockmark():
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
    print(f"🚀 Pokrećem API dohvat Rockmark kataloga (Kat. ID: {KATEGORIJA_ID})...", flush=True)

    ukupno_stranica = 1
    trenutna_stranica = 1

    while trenutna_stranica <= ukupno_stranica:
        r = sigurni_get(sesija, API_PRODUCTS_URL, params={"per_page": 100, "page": trenutna_stranica, "category": KATEGORIJA_ID})
        if r is None:
            greske += 1
            break
        if r.status_code == 400:
            break

        if trenutna_stranica == 1 and "X-WP-TotalPages" in r.headers:
            ukupno_stranica = max(1, int(r.headers["X-WP-TotalPages"]))
            print(f"📂 API JAVLJA: {r.headers.get('X-WP-Total', '?')} artikala kroz {ukupno_stranica} str.", flush=True)

        proizvodi = r.json()
        if not proizvodi:
            break

        for p in proizvodi:
            if not p.get("is_purchasable", True) or not p.get("is_in_stock", True):
                continue

            naslov = ocisti_naziv(p.get("name", ""))
            link = (p.get("permalink") or "").strip()
            if not naslov or not link or not je_li_vinil(naslov):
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
            sve_ploce[link] = [naslov, cijena, link, slika_url, "Novo", "Novo", tip_artikla]
            aktivni_linkovi.add(link)

        trenutna_stranica += 1
        time.sleep(0.4)

    if greske == 0 and len(aktivni_linkovi) > 5:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        print(f"🧹 Očišćeno {pocetni_broj - len(sve_ploce)} rasprodanih artikala.", flush=True)
    else:
        print(f"⚠️ Oprez: Greške={greske}, aktivnih={len(aktivni_linkovi)}. Preskačem brisanje.", flush=True)

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            writer.writerows(sve_ploce.values())
        print(f"🎉 Rockmark GOTOVO za {time.time() - t_start:.1f}s! Ukupno {len(sve_ploce)} ploča.", flush=True)


if __name__ == "__main__":
    scrape_rockmark()
