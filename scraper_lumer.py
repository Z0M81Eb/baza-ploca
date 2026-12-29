import csv
import html
import os
import re
import time
from urllib.parse import urljoin
import cloudscraper
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://lumer-shop.eu"
API_PRODUCTS_URL = f"{SITE_URL}/wp-json/wc/store/v1/products"
API_CATEGORIES_URL = f"{SITE_URL}/wp-json/wc/store/v1/products/categories"
CSV_FILENAME = "lumer_ploce.csv"

KLJUCNE_RIJECI = ["vinil", "vinyl", "lp", "ploča", "ploca", "record", '7"', '12"']
ZABRANJENE_RIJECI = ["majica", "pederuša", "torba", "kapa", "hoodie", "čarape", "cd", "kazeta", "kaset", "dvd", "karta", "ulaznica", "beanie", "dukserica"]


def kreiraj_sesiju():
    s = cloudscraper.create_scraper(browser={"browser": "chrome", "platform": "windows", "desktop": True})
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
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
            time.sleep(2.5 * pokusaj)
        except Exception:
            time.sleep(2.5 * pokusaj)
    return None


def je_li_ploca(naslov, url, kategorije=""):
    tekst = f"{naslov} {url} {kategorije}".lower()
    if any(z in tekst for z in ZABRANJENE_RIJECI):
        # Sačuvaj Lumer LP + T-shirt pakete ako u naslovu eksplicitno imaju LP / Vinyl
        if not re.search(r"\b(lp|2lp|vinyl|vinil)\b", naslov.lower()):
            return False
    if any(k in tekst for k in KLJUCNE_RIJECI):
        return True
    return False


def normaliziraj_link(href):
    if not href:
        return ""
    puni = urljoin(SITE_URL, href.strip())
    return puni.split("?")[0].rstrip("/") + "/"


def otkrij_glazbene_kategorije(sesija):
    ids = []
    r = sigurni_get(sesija, API_CATEGORIES_URL, params={"per_page": 100})
    if r is not None and r.status_code == 200:
        try:
            for k in r.json():
                slug = (k.get("slug") or "").lower()
                name = (k.get("name") or "").lower()
                if any(w in slug or w in name for w in ["vinyl", "vinil", "music", "glazb", "ploc", "ploč", "lp"]):
                    if k.get("count", 0) > 0:
                        ids.append(k["id"])
                        print(f"  ✅ Pronađena kategorija: {k.get('name')} (ID: {k['id']}, count: {k.get('count')})", flush=True)
        except Exception:
            pass
    return ids


def scrape_lumer():
    t_start = time.time()
    print("🚀 POKREĆEM LUMER SHOP SCRAPER (Brzi kategorizirani WC Store API)...", flush=True)

    sve_ploce = {}
    aktivni_linkovi = set()
    greske = 0

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    norm_k = normaliziraj_link(row[2])
                    row[2] = norm_k
                    sve_ploce[norm_k] = row
        print(f"📦 Učitano {len(sve_ploce)} postojećih ploča.", flush=True)

    sesija = kreiraj_sesiju()
    kat_ids = otkrij_glazbene_kategorije(sesija)
    targets = kat_ids if kat_ids else [None]

    for kat_id in targets:
        page = 1
        while True:
            params = {"per_page": 100, "page": page}
            if kat_id is not None:
                params["category"] = str(kat_id)

            res = sigurni_get(sesija, API_PRODUCTS_URL, params=params)
            if res is None:
                greske += 1
                break
            if res.status_code == 400:
                break
            try:
                data = res.json()
            except Exception:
                greske += 1
                break
            if not isinstance(data, list) or not data:
                break

            dodano = 0
            for item in data:
                if not item.get("is_in_stock", False):
                    continue
                title = re.sub(r"\s+", " ", html.unescape(item.get("name", ""))).strip()
                link = normaliziraj_link(item.get("permalink", ""))
                kategorije = " ".join(k.get("name", "") for k in (item.get("categories") or []))
                if not title or not link or not je_li_ploca(title, link, kategorije):
                    continue

                prices = item.get("prices") or {}
                raw_p = prices.get("price") or prices.get("sale_price") or prices.get("regular_price") or "0"
                mu_raw = prices.get("currency_minor_unit")
                minor = int(mu_raw) if mu_raw is not None else 2
                try:
                    val = float(raw_p) / (10 ** minor)
                    if val <= 0:
                        continue
                    price = f"{val:.2f}"
                except Exception:
                    continue

                images = item.get("images") or []
                img_url = images[0].get("src", "") if images else ""
                if not img_url and link in sve_ploce and len(sve_ploce[link]) >= 4:
                    img_url = sve_ploce[link][3]

                tip = 'Singl 7"' if any(x in title.lower() for x in [' 7"', " 7''", " single"]) else "LP"
                sve_ploce[link] = [title, price, link, img_url, "Novo", "Novo", tip]
                aktivni_linkovi.add(link)
                dodano += 1

            print(f"   ⚡ Kat {kat_id} | Str. {page} -> dostupnih LP: {dodano}", flush=True)
            total_pages = int(res.headers.get("X-WP-TotalPages", 0) or 0)
            if len(data) < 100 or (total_pages and page >= total_pages):
                break
            page += 1
            time.sleep(0.3)

    if greske == 0 and len(aktivni_linkovi) > 0:
        pocetni = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        print(f"🧹 Obrisano {pocetni - len(sve_ploce)} rasprodanih artikala.", flush=True)
    else:
        print(f"⚠️ Oprez: greške={greske}, aktivnih={len(aktivni_linkovi)}. Zadržavam staru bazu.", flush=True)

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            writer.writerows(sve_ploce.values())
        print(f"🎉 Lumer Shop GOTOVO za {time.time() - t_start:.1f}s! Ukupno: {len(sve_ploce)} ploča.", flush=True)


if __name__ == "__main__":
    scrape_lumer()
