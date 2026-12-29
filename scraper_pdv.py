import csv
import html
import os
import re
import time
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://www.pdv.com.hr"
CSV_FILENAME = "pdv_ploce.csv"

ZADANE_VINIL_KOLEKCIJE = ["vinyl-lp", "2lp", "3lp", "4lp", "12", "10", "7"]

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


def sigurni_get(sesija, url, params=None, max_pokusaja=6, timeout=25):
    for pokusaj in range(1, max_pokusaja + 1):
        try:
            r = sesija.get(url, params=params, timeout=timeout)
            if r.status_code == 200:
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


def otkrij_vinil_kolekcije(sesija):
    r = sigurni_get(sesija, f"{SITE_URL}/collections.json", params={"limit": 250}, max_pokusaja=4)
    if r is None:
        return ZADANE_VINIL_KOLEKCIJE

    otkrivene = []
    try:
        for col in r.json().get("collections", []):
            handle = col.get("handle", "").lower()
            title = col.get("title", "").lower()
            if "care" in handle or "care" in title or "pribor" in title:
                continue
            if any(k in title for k in ["vinyl", "vinil", "lp", "ploč"]):
                if col.get("products_count", 1) > 0:
                    otkrivene.append(col["handle"])
    except Exception:
        pass

    return otkrivene if otkrivene else ZADANE_VINIL_KOLEKCIJE


def ocisti_naziv(sirovi_naslov):
    cisti = html.unescape(sirovi_naslov)
    cisti = cisti.replace("–", "-").replace("—", "-")
    return " ".join(cisti.split()).strip()


def odredi_tip_artikla(naslov, product_type, col_handle):
    if col_handle == "7":
        return 'Singl 7"'
    n_up = (naslov + " " + product_type).upper()
    if any(oznaka in n_up for oznaka in [' 7"', " 7''", " 7″", " SINGLE"]):
        return 'Singl 7"'
    if ' 12" MAXI' in n_up or "MAXI 12" in n_up:
        return 'Maxi 12"'
    return "LP"


def je_li_vinil(proizvod):
    ptype = proizvod.get("product_type", "").lower()
    naslov = proizvod.get("title", "").lower()
    if re.search(r"\b(lp|2lp|3lp|vinyl|vinil)\s*\+\s*(cd|dvd)\b", naslov):
        return True
    if any(x in ptype for x in ["cd", "dvd", "merchandise", "t-shirt", "majica", "hoodie", "kazeta", "digital", "slipmat", "book", "knjiga"]):
        if "vinyl" not in ptype and "lp" not in ptype:
            return False
    if any(x in naslov for x in [" - cd", "(cd)", "t-shirt", "majica", "slipmat", "kazeta", "cassette"]):
        return False
    return True


def scrape_pdv():
    t_start = time.time()
    sve_ploce = {}
    aktivni_linkovi = set()

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    sve_ploce[row[2]] = row
        print(f"📦 Učitano {len(sve_ploce)} postojećih zapisa iz {CSV_FILENAME}.", flush=True)

    sesija = kreiraj_sesiju()
    kolekcije = otkrij_vinil_kolekcije(sesija)
    print(f"🚀 Pokrećem Shopify API dohvat po vinil kolekcijama: {kolekcije}", flush=True)

    neuspjelih_kolekcija = 0

    for col in kolekcije:
        col_url = f"{SITE_URL}/collections/{col}/products.json"
        page = 1

        while True:
            r = sigurni_get(sesija, col_url, params={"limit": 250, "page": page})
            if r is None:
                neuspjelih_kolekcija += 1
                break

            proizvodi = r.json().get("products", [])
            if not proizvodi:
                break

            dodano = 0
            for p in proizvodi:
                if not je_li_vinil(p):
                    continue

                naslov = ocisti_naziv(p.get("title", ""))
                handle = p.get("handle", "")
                if not naslov or not handle:
                    continue
                link = f"{SITE_URL}/products/{handle}"

                varijante = p.get("variants") or []
                dostupna_varijanta = next((v for v in varijante if v.get("available", False)), None)
                if not dostupna_varijanta:
                    continue

                try:
                    val = float(dostupna_varijanta.get("price", "0"))
                    if val <= 0:
                        continue
                    cijena = f"{val:.2f}"
                except Exception:
                    continue

                slike = p.get("images") or []
                slika_url = slike[0].get("src", "") if slike else ""
                tip_artikla = odredi_tip_artikla(naslov, p.get("product_type", ""), col)
                tags_low = [t.lower() for t in (p.get("tags") or [])]
                stanje = "Rabljeno" if any("second hand" in t or "rabljeno" in t for t in tags_low) else "Novo"

                sve_ploce[link] = [naslov, cijena, link, slika_url, stanje, stanje, tip_artikla]
                aktivni_linkovi.add(link)
                dodano += 1

            print(f"   ⚡ {col} str. {page}: pročitano {len(proizvodi)}, dostupnih LP: {dodano}", flush=True)
            if len(proizvodi) < 250:
                break
            page += 1
            time.sleep(0.9)

        time.sleep(0.5)

    if neuspjelih_kolekcija == 0 and len(aktivni_linkovi) > 50:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        print(f"🧹 Očišćeno {pocetni_broj - len(sve_ploce)} rasprodanih artikala.", flush=True)
    else:
        print(f"⚠️ Oprez: neuspjelih kolekcija={neuspjelih_kolekcija}, aktivnih={len(aktivni_linkovi)}. Zadržavam bazu.", flush=True)

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            writer.writerows(sve_ploce.values())
        print(f"🎉 PDV GOTOVO za {time.time() - t_start:.1f}s! Pohranjeno {len(sve_ploce)} ploča.", flush=True)


if __name__ == "__main__":
    scrape_pdv()
