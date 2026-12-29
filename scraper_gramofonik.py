import csv
import html
import os
import re
import time
import requests

try:
    from curl_cffi import requests as cffi_requests
except Exception:
    cffi_requests = None

SITE_URL = "https://prodavnicaploca.rs"
COLLECTION = "sve"
CSV_FILENAME = "gramofonik_ploce.csv"
RSD_TO_EUR = 117.15
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Referer": f"{SITE_URL}/collections/{COLLECTION}",
}


def kreiraj_sesiju():
    if cffi_requests is not None:
        return cffi_requests.Session(impersonate="chrome120")
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def sigurni_get(sesija, url, params=None, pokusaji=6):
    for i in range(pokusaji):
        try:
            r = sesija.get(url, params=params, headers=HEADERS, timeout=25)
            if r.status_code == 200:
                return r
            if r.status_code == 429:
                wait = float(r.headers.get("Retry-After", 0) or (4.0 * (i + 1)))
                print(f"   ⏳ Shopify 429 rate-limit, čekam {wait:.1f}s...", flush=True)
                time.sleep(wait)
                continue
            if r.status_code in (500, 502, 503, 504):
                time.sleep(3.0 * (i + 1))
                continue
            print(f"   ⚠️ HTTP {r.status_code} za {url}", flush=True)
            return None
        except Exception as e:
            print(f"   ⚠️ Greška ({i+1}/{pokusaji}): {e}", flush=True)
            time.sleep(2.5 * (i + 1))
    return None


def ocisti_naslov(raw):
    t = html.unescape(str(raw or ""))
    return re.sub(r"\s+", " ", t).strip()


def je_nevinil(p):
    ptype = (p.get("product_type") or "").lower()
    naslov = (p.get("title") or "").lower()
    if any(x in ptype for x in ["merch", "oprema", "gramofon", "cd", "dvd", "majic", "knjig", "torb", "ceger"]):
        if "vinyl" not in ptype and "lp" not in ptype and "ploč" not in ptype:
            return True
    if re.search(r"\b(lp|vinyl|vinil)\s*\+\s*(cd|dvd)\b", naslov):
        return False
    if re.search(r"\b(cd|2cd|3cd|dvd|blu-?ray|t-shirt|majica|hoodie|gramofon|turntable|slipmat|četka|zaštitni omot|igla|zvučnica|ceger|poklon vaučer|gift card)\b", naslov):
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

    sesija = kreiraj_sesiju()
    print("🚀 Pokrećem scraper: Gramofonik / Prodavnica ploča Beograd (Shopify JSON, RSD -> EUR)...", flush=True)
    try:
        sesija.get(f"{SITE_URL}/collections/{COLLECTION}", headers=HEADERS, timeout=15)
        time.sleep(1.2)
    except Exception:
        pass

    page = 1
    api_url = f"{SITE_URL}/collections/{COLLECTION}/products.json"
    while True:
        resp = sigurni_get(sesija, api_url, params={"limit": 250, "page": page})
        if resp is None:
            greske += 1
            break
        try:
            proizvodi = resp.json().get("products", [])
        except Exception:
            greske += 1
            break
        if not proizvodi:
            break

        dodano = 0
        for p in proizvodi:
            if je_nevinil(p):
                continue
            naslov = ocisti_naslov(p.get("title", ""))
            handle = (p.get("handle") or "").strip()
            if not naslov or not handle:
                continue
            link = f"{SITE_URL}/products/{handle}"

            varijante = p.get("variants") or []
            avail = next((v for v in varijante if v.get("available", False)), None)
            if not avail:
                continue

            try:
                rsd = float(avail.get("price", "0"))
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
            dodano += 1

        print(f"   ⚡ Str. {page}: pročitano {len(proizvodi)}, dostupnih LP: {dodano}", flush=True)
        if len(proizvodi) < 250:
            break
        page += 1
        time.sleep(1.8)

    if greske == 0 and len(aktivni) >= 50:
        prije = len(sve)
        sve = {k: v for k, v in sve.items() if k in aktivni}
        print(f"🧹 Očišćeno {prije - len(sve)} rasprodanih artikala.", flush=True)

    if sve:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            w.writerows(sve.values())
        print(f"🎉 Gramofonik GOTOVO za {time.time()-t0:.1f}s! Pohranjeno {len(sve)} ploča (EUR).", flush=True)


if __name__ == "__main__":
    scrape()
