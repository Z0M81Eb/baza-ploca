import requests
import urllib3
import csv
import os
import re
import time
import html

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://www.dirtyoldempire.com"
API_PRODUCTS_URL = f"{SITE_URL}/wp-json/wc/store/v1/products"
API_CATEGORIES_URL = f"{SITE_URL}/wp-json/wc/store/v1/products/categories"
CSV_FILENAME = "dirtyold_ploce.csv"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": f"{SITE_URL}/",
    "Connection": "keep-alive",
}


def kreiraj_sesiju():
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def sigurni_api_get(sesija, url, params=None, max_pokusaja=7, timeout=30):
    for pokusaj in range(1, max_pokusaja + 1):
        try:
            r = sesija.get(url, params=params, timeout=timeout)
            if r.status_code == 200:
                return r
            if r.status_code == 400:
                return r
            if r.status_code == 429:
                ra = r.headers.get("Retry-After", "")
                wait = int(ra) if ra.isdigit() else min(15 * pokusaj, 90)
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


def odredi_tip_artikla(kategorije_slugs, naslov):
    if any(s in kategorije_slugs for s in ["single", "7-box-set"]):
        return 'Singl 7"'
    naslov_low = naslov.lower()
    if any(oznaka in naslov_low for oznaka in [' 7"', ' 7″', " 7''", " 7′"]):
        return 'Singl 7"'
    return "LP"


def scrape_dirtyold():
    t_start = time.time()
    sve_ploce = {}
    aktivni_linkovi = set()

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    norm_k = normaliziraj_link(row[2])
                    row[2] = norm_k
                    sve_ploce[norm_k] = row
        print(f"📦 Učitano {len(sve_ploce)} postojećih zapisa iz {CSV_FILENAME}.", flush=True)

    sesija = kreiraj_sesiju()
    kat_id = otkrij_id_kategorije_vinila(sesija)

    print(f"🚀 Pokrećem WooCommerce Store API dohvat za Dirty Old Shop (Kat. ID: {kat_id})...", flush=True)

    page = 1
    ukupno_stranica = 1
    neuspjele_stranice = []

    while page <= ukupno_stranica:
        t_p = time.time()
        params = {
            "category": str(kat_id),
            "stock_status": "instock",
            "per_page": 100,
            "page": page,
        }
        r = sigurni_api_get(sesija, API_PRODUCTS_URL, params=params)
        if r is None:
            print(f"   ❌ Stranica {page}/{ukupno_stranica} nije uspjela.", flush=True)
            neuspjele_stranice.append(page)
            page += 1
            continue

        if r.status_code == 400:
            break

        if page == 1 and "X-WP-TotalPages" in r.headers:
            ukupno_stranica = max(1, int(r.headers["X-WP-TotalPages"]))
            print(f"📊 API javlja: {r.headers.get('X-WP-Total', '?')} dostupnih vinila kroz {ukupno_stranica} stranica.", flush=True)

        proizvodi = r.json()
        if not proizvodi:
            break

        novih = 0
        for p in proizvodi:
            if not p.get("is_in_stock", False) or not p.get("is_purchasable", True):
                continue

            kat_slugs = [k.get("slug", "").lower() for k in p.get("categories", [])]
            if any(z in kat_slugs for z in ["pribor-accessories", "slipmat"]):
                continue

            link = normaliziraj_link(p.get("permalink", ""))
            if not link:
                continue

            naslov = re.sub(r"\s+", " ", html.unescape(p.get("name", ""))).strip()
            if not naslov:
                continue

            prices = p.get("prices", {})
            raw_price = prices.get("price", "0")
            minor_unit = int(prices.get("currency_minor_unit", 2))
            try:
                val = float(raw_price) / (10 ** minor_unit)
                if val <= 0:
                    continue
                cijena = f"{val:.2f}"
            except Exception:
                continue

            slike = p.get("images", [])
            slika_url = slike[0].get("src", "").replace(" ", "%20") if slike else ""
            if not slika_url and link in sve_ploce and len(sve_ploce[link]) >= 4:
                slika_url = sve_ploce[link][3]

            tip_artikla = odredi_tip_artikla(kat_slugs, naslov)
            stanje = "Rabljeni" if any(r_kw in naslov.lower() for r_kw in ["second hand", "used", "rabljeno"]) else "Novo"

            if link not in aktivni_linkovi:
                novih += 1
            sve_ploce[link] = [naslov, cijena, link, slika_url, stanje, stanje, tip_artikla]
            aktivni_linkovi.add(link)

        print(
            f"   ⚡ Stranica {page}/{ukupno_stranica} ({time.time() - t_p:.1f}s): "
            f"+{novih} dostupnih | Ukupno aktivnih: {len(aktivni_linkovi)}",
            flush=True,
        )
        page += 1
        time.sleep(0.5)

    if not neuspjele_stranice and len(aktivni_linkovi) > 1000:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        obrisano = pocetni_broj - len(sve_ploce)
        print(f"\n🧹 Sinkronizacija završena! Uklonjeno {obrisano} rasprodanih artikala.", flush=True)
    else:
        print(
            f"\n⚠️ Oprez: Neuspjele stranice ({neuspjele_stranice}) ili premalo artikala ({len(aktivni_linkovi)}). "
            f"Zadržavam postojeće artikle u bazi bez brisanja.",
            flush=True,
        )

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            writer.writerows(sve_ploce.values())
        ukupno_slika = sum(1 for v in sve_ploce.values() if len(v) >= 4 and v[3])
        print(
            f"🎉 GOTOVO za {time.time() - t_start:.1f}s! "
            f"U bazi je {len(sve_ploce)} dostupnih Dirty Old Shop vinila (Sa slikom: {ukupno_slika}).",
            flush=True,
        )


if __name__ == "__main__":
    scrape_dirtyold()
