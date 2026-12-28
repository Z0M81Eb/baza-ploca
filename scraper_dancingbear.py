import requests
import csv
import os
import time
import html

SITE_URL = "https://dancingbear.hr"
API_PRODUCTS_URL = f"{SITE_URL}/wp-json/wc/store/v1/products"
API_CATEGORIES_URL = f"{SITE_URL}/wp-json/wc/store/v1/products/categories"
CSV_FILENAME = "dancingbear_ploce.csv"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": f"{SITE_URL}/",
}


def sigurni_get(session, url, params=None, max_retries=8, timeout=30):
    for pokusaj in range(1, max_retries + 1):
        try:
            res = session.get(url, params=params, timeout=timeout)
            if res.status_code in (200, 400):
                return res
            if res.status_code == 429:
                ra = res.headers.get("Retry-After", "")
                wait = int(ra) if ra.isdigit() else min(20 * pokusaj, 90)
                print(f" [429 — čekam {wait}s]", end=" ", flush=True)
                time.sleep(wait)
                continue
            print(f" [HTTP {res.status_code} — čekam {5 * pokusaj}s]", end=" ", flush=True)
            time.sleep(5 * pokusaj)
        except Exception:
            print(f" [Mrežna greška — čekam {5 * pokusaj}s]", end=" ", flush=True)
            time.sleep(5 * pokusaj)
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


def scrape_dancingbear():
    t_start = time.time()
    print(f"Trenutna radna mapa: {os.getcwd()}", flush=True)
    print("DANCING BEAR: Pokrećem filtrirani Vinyl API Sweep (category=Vinyl, instock)...", flush=True)

    sve_ploce = {}
    vidjeni_linkovi = set()
    uspjesno_skenirano = False

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    sve_ploce[row[2]] = row
        print(f"Učitano {len(sve_ploce)} postojećih ploča iz memorije.", flush=True)

    session = requests.Session()
    session.headers.update(HEADERS)

    vinyl_cat_id = otkrij_id_vinyl_kategorije(session)

    page = 1
    ukupno_stranica = None
    print("\n=== POKREĆEM SKENIRANJE ===", flush=True)

    while True:
        params = {
            "category": str(vinyl_cat_id),
            "stock_status": "instock",
            "per_page": 25,
            "page": page,
        }
        res = sigurni_get(session, API_PRODUCTS_URL, params=params)
        if res is None:
            print(f"\nUPOZORENJE: Prekid na stranici {page}. Preskačem brisanje starih ploča radi sigurnosti.", flush=True)
            break

        if res.status_code == 400:
            print(f"Stranica {page} -> Kraj arhive dosegnut.", flush=True)
            uspjesno_skenirano = True
            break

        if page == 1 and "X-WP-TotalPages" in res.headers:
            ukupno_stranica = int(res.headers["X-WP-TotalPages"])
            print(f"📊 API javlja: {res.headers.get('X-WP-Total', '?')} dostupnih vinila kroz {ukupno_stranica} stranica.", flush=True)

        data = res.json()
        if not data:
            print(f"Stranica {page} -> Paket prazan. Kraj arhive.", flush=True)
            uspjesno_skenirano = True
            break

        dodano_na_stranici = 0
        for item in data:
            if not item.get("is_in_stock", False):
                continue

            title = html.unescape(item.get("name", "Nepoznat naslov")).strip()
            link = item.get("permalink", "")
            if not link:
                continue

            prices = item.get("prices", {})
            raw_price = prices.get("price", "0")
            minor_unit = prices.get("currency_minor_unit", 2)
            try:
                price_val = float(raw_price) / (10 ** minor_unit)
                price = f"{price_val:.2f}"
            except Exception:
                price = "0.00"

            if price == "0.00":
                continue

            images = item.get("images", [])
            img_url = images[0].get("src", "") if images and isinstance(images, list) else ""
            if not img_url and link in sve_ploce and len(sve_ploce[link]) >= 4:
                img_url = sve_ploce[link][3]

            vidjeni_linkovi.add(link)
            sve_ploce[link] = [title, price, link, img_url, "Novo", "Novo", "Vinil"]
            dodano_na_stranici += 1

        if page == 1 or page % 25 == 0 or (ukupno_stranica and page >= ukupno_stranica):
            tot_str = f"/{ukupno_stranica}" if ukupno_stranica else ""
            print(f"⚡ Stranica {page}{tot_str} -> +{dodano_na_stranici} | Ukupno viđeno: {len(vidjeni_linkovi)}", flush=True)

        if ukupno_stranica and page >= ukupno_stranica:
            uspjesno_skenirano = True
            break

        page += 1
        time.sleep(0.75)

    if uspjesno_skenirano and len(vidjeni_linkovi) > 500:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in vidjeni_linkovi}
        obrisano = pocetni_broj - len(sve_ploce)
        print(f"\nAnaliza završena. Obrisano {obrisano} prodanih ploča koje više ne postoje na webshopu.", flush=True)

    with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
        writer.writerows(sve_ploce.values())

    print(f"Završeno za {time.time() - t_start:.1f}s! Baza je ažurna i sadrži {len(sve_ploce)} ploča.", flush=True)


if __name__ == "__main__":
    scrape_dancingbear()
