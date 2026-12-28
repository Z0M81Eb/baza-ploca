import requests
import urllib3
import csv
import os
import time
import html

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://www.pdv.com.hr"
CSV_FILENAME = "pdv_ploce.csv"

ZADANE_VINIL_KOLEKCIJE = ["vinyl-lp", "2lp", "3lp", "4lp", "12", "10", "7"]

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


def odredi_tip_artikla(naziv, product_type, col_handle):
    if col_handle == "7":
        return 'Singl 7"'
    n_up = (naziv + " " + product_type).upper()
    if any(oznaka in n_up for oznaka in [' 7"', " 7''", " 7″", " SINGLE"]):
        return 'Singl 7"'
    return "LP"


def je_li_vinil(proizvod):
    ptype = proizvod.get("product_type", "").lower()
    naslov = proizvod.get("title", "").lower()

    if any(x in ptype for x in ["cd", "dvd", "merchandise", "t-shirt", "majica", "hoodie", "kazeta", "digital", "slipmat", "book", "knjiga"]):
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
    print(f"\n🚀 Pokrećem Shopify API dohvat po vinil kolekcijama: {kolekcije}", flush=True)

    ukupno_artikala_iz_api = 0
    neuspjelih_kolekcija = 0

    for col in kolekcije:
        col_url = f"{SITE_URL}/collections/{col}/products.json"
        page = 1
        print(f"\n📂 Kolekcija: {col}", flush=True)

        while True:
            t_page = time.time()
            r = sigurni_get(sesija, col_url, params={"limit": 250, "page": page})
            if r is None:
                print(f"   ❌ Kolekcija '{col}', stranica {page} nije uspjela.", flush=True)
                neuspjelih_kolekcija += 1
                break

            proizvodi = r.json().get("products", [])
            if not proizvodi:
                break

            ukupno_artikala_iz_api += len(proizvodi)
            dodano_na_stranici = 0

            for p in proizvodi:
                if not je_li_vinil(p):
                    continue

                naslov = ocisti_naziv(p.get("title", ""))
                handle = p.get("handle", "")
                if not naslov or not handle:
                    continue
                link = f"{SITE_URL}/products/{handle}"

                varijante = p.get("variants", [])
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

                slike = p.get("images", [])
                slika_url = slike[0].get("src", "") if slike else ""

                tip_artikla = odredi_tip_artikla(naslov, p.get("product_type", ""), col)
                tags_low = [t.lower() for t in p.get("tags", [])]
                stanje = "Rabljeni" if any("second hand" in t or "rabljeno" in t for t in tags_low) else "Novo"

                sve_ploce[link] = [naslov, cijena, link, slika_url, stanje, stanje, tip_artikla]
                aktivni_linkovi.add(link)
                dodano_na_stranici += 1

            print(
                f"   ⚡ Stranica {page} ({time.time() - t_page:.1f}s) | "
                f"Pročitano: {len(proizvodi)} | Dostupnih vinila: {dodano_na_stranici}",
                flush=True,
            )

            if len(proizvodi) < 250:
                break
            page += 1
            time.sleep(1.0)

        time.sleep(0.8)

    if neuspjelih_kolekcija == 0 and len(aktivni_linkovi) > 50:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        obrisano = pocetni_broj - len(sve_ploce)
        print(f"\n🧹 Sinkronizacija završena! Uklonjeno {obrisano} rasprodanih artikala iz stare baze.", flush=True)
    else:
        print(
            f"\n⚠️ Oprez: Zadržavam staru bazu (neuspjelih kolekcija: {neuspjelih_kolekcija}, aktivnih: {len(aktivni_linkovi)}).",
            flush=True,
        )

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            writer.writerows(sve_ploce.values())
        ukupno_slika = sum(1 for v in sve_ploce.values() if len(v) >= 4 and v[3])
        print(
            f"🎉 GOTOVO za {time.time() - t_start:.1f}s! Ukupno pročitano {ukupno_artikala_iz_api} shop artikala. "
            f"U bazi je pohranjeno {len(sve_ploce)} dostupnih PDV vinila (Sa slikom: {ukupno_slika}).",
            flush=True,
        )


if __name__ == "__main__":
    scrape_pdv()
