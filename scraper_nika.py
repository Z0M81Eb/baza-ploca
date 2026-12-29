import csv
import html
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

try:
    import cloudscraper
except Exception:
    cloudscraper = None

try:
    from curl_cffi import requests as cffi_requests
except Exception:
    cffi_requests = None

SITE_URL = "https://www.nika.si"
CSV_FILENAME = "nika_ploce.csv"
LP_FORMATS = [
    (6, "LP"),
    (7, "LP"),
    (8, "LP"),
    (9, 'Singl 7"'),
]
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "sl-SI,sl;q=0.9,hr;q=0.8,en;q=0.7",
}

ACTIVE_BACKEND = "requests"


def napravi_klijent(backend):
    if backend == "curl_cffi" and cffi_requests is not None:
        return cffi_requests.Session(impersonate="chrome124")
    if backend == "cloudscraper" and cloudscraper is not None:
        return cloudscraper.create_scraper()
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def odaberi_backend(test_url):
    global ACTIVE_BACKEND
    for b in ["requests", "cloudscraper", "curl_cffi"]:
        if b == "cloudscraper" and cloudscraper is None:
            continue
        if b == "curl_cffi" and cffi_requests is None:
            continue
        try:
            s = napravi_klijent(b)
            r = s.get(test_url, headers=HEADERS, timeout=25)
            has_cards = "product-card" in (r.text or "")
            if r.status_code == 200 and has_cards:
                ACTIVE_BACKEND = b
                print(f"✅ Aktivan backend: {b} (HTTP 200, len={len(r.text)})", flush=True)
                return r.text
            snippet = re.sub(r"\s+", " ", (r.text or "")[:160])
            print(f"   ⚠️ Backend {b}: HTTP {r.status_code} | has_cards={has_cards} | len={len(r.text or '')} | {snippet}", flush=True)
        except Exception as e:
            print(f"   ⚠️ Backend {b} greška: {e}", flush=True)
    return None


def dohvati_html(url, pokusaji=4):
    sesija = napravi_klijent(ACTIVE_BACKEND)
    for i in range(pokusaji):
        try:
            r = sesija.get(url, headers=HEADERS, timeout=25)
            if r.status_code == 200 and "product-card" in r.text:
                return r.text
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2.5 * (i + 1))
                continue
            return r.text if r.status_code == 200 else None
        except Exception:
            time.sleep(2.0 * (i + 1))
    return None


def parsiraj_cijenu_eur(txt):
    s = re.sub(r"[^0-9.,]", "", str(txt or ""))
    if not s:
        return 0.0
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except Exception:
        return 0.0


def parsiraj_stranicu(html_txt, default_tip):
    soup = BeautifulSoup(html_txt, "html.parser")
    stavke = []
    for card in soup.select("div.product-card"):
        title_el = card.select_one("a.title")
        if not title_el or not title_el.get("href"):
            continue
        link = urljoin(SITE_URL, title_el["href"].strip())
        album = html.unescape(title_el.get_text(" ", strip=True))
        artist_el = card.select_one(".artist")
        artist = html.unescape(artist_el.get_text(" ", strip=True)) if artist_el else ""
        naslov = f"{artist} - {album}".strip(" -") if artist else album
        naslov = re.sub(r"\s+", " ", naslov).strip()
        if not naslov:
            continue

        price_el = card.select_one(".price")
        eur = parsiraj_cijenu_eur(price_el.get_text(" ", strip=True) if price_el else "")
        if eur <= 0.5:
            continue

        img_el = card.select_one("img")
        slika = ""
        if img_el:
            src = img_el.get("data-src") or img_el.get("src") or ""
            if src:
                slika = urljoin(SITE_URL, src.strip())

        tip = default_tip
        if any(x in naslov.upper() for x in [' 7"', " 7''", "SINGL"]):
            tip = 'Singl 7"'

        stavke.append([naslov, f"{eur:.2f}", link, slika, "Novo", "Novo", tip])
    return stavke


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

    print("🚀 Pokrećem scraper: Nika Records Ljubljana (HTML LP/LP2/LP3/LPS na zalihi, EUR)...", flush=True)
    first_fmt_url = f"{SITE_URL}/Ponudba/type/24/format/6/stock/1/"
    first_probe = odaberi_backend(first_fmt_url)
    if not first_probe:
        print("❌ Nika.si nije dostupna s ovog runnera, zadržavam postojeću bazu.", flush=True)
        return

    for idx, (fmt_id, default_tip) in enumerate(LP_FORMATS):
        base_url = f"{SITE_URL}/Ponudba/type/24/format/{fmt_id}/stock/1/"
        first_html = first_probe if idx == 0 else dohvati_html(base_url)
        if not first_html:
            greske += 1
            print(f"   ⚠️ Format {fmt_id} nije dostupan.", flush=True)
            continue

        p_nums = [int(x) for x in re.findall(r"/p(\d+)\.html", first_html)]
        max_page = max(p_nums) if p_nums else 1
        print(f"📂 Format {fmt_id} ({default_tip}): otkriveno {max_page} stranica na zalihi.", flush=True)

        for row in parsiraj_stranicu(first_html, default_tip):
            sve[row[2]] = row
            aktivni.add(row[2])

        if max_page > 1:
            def obradi_pg(pg):
                h = dohvati_html(f"{base_url}p{pg}.html")
                if not h:
                    return pg, None
                return pg, parsiraj_stranicu(h, default_tip)

            with ThreadPoolExecutor(max_workers=8) as ex:
                futs = [ex.submit(obradi_pg, pg) for pg in range(2, max_page + 1)]
                gotovo = 1
                for fut in as_completed(futs):
                    pg, rows = fut.result()
                    gotovo += 1
                    if rows is None:
                        greske += 1
                        continue
                    for row in rows:
                        sve[row[2]] = row
                        aktivni.add(row[2])
                    if gotovo % 100 == 0 or gotovo == max_page:
                        print(f"   ⚡ Format {fmt_id}: {gotovo}/{max_page} str. | Ukupno aktivnih LP: {len(aktivni)}", flush=True)

    if greske == 0 and len(aktivni) >= 200:
        prije = len(sve)
        sve = {k: v for k, v in sve.items() if k in aktivni}
        print(f"🧹 Očišćeno {prije - len(sve)} rasprodanih artikala.", flush=True)

    if sve:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            w.writerows(sve.values())
        print(f"🎉 Nika Records GOTOVO za {time.time()-t0:.1f}s! Pohranjeno {len(sve)} ploča (EUR).", flush=True)


if __name__ == "__main__":
    scrape()
