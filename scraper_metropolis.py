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
    from curl_cffi import requests as cffi_requests
except Exception:
    cffi_requests = None

SITE_URL = "https://www.metropolismusic.rs"
BASE_LIST_URL = f"{SITE_URL}/prodavnica-ploca/albums.html"
CSV_FILENAME = "metropolis_ploce.csv"
RSD_TO_EUR = 117.15
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "sr,hr;q=0.9,en;q=0.8",
}


def kreiraj_sesiju():
    if cffi_requests is not None:
        return cffi_requests.Session(impersonate="chrome120")
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def dohvati_html(url, pokusaji=4):
    sesija = kreiraj_sesiju()
    for i in range(pokusaji):
        try:
            r = sesija.get(url, headers=HEADERS, timeout=30)
            if r.status_code == 200:
                return r.text
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2.5 * (i + 1))
                continue
            return None
        except Exception:
            time.sleep(2.0 * (i + 1))
    return None


def parsiraj_cijenu_rsd(txt):
    # Izvuci ISKLJUČIVO PRVI valjani broj cijene (sprječava spajanje akcijske i stare precrtane cijene!)
    m = re.search(r"\d+(?:[.,\s]\d{3})*(?:[.,]\d{1,2})?|\d+(?:[.,]\d+)?", str(txt or ""))
    if not m:
        return 0.0
    s = re.sub(r"\s+", "", m.group(0))
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "." in s and re.fullmatch(r"\d{1,3}(?:\.\d{3})+", s):
        s = s.replace(".", "")
    elif "," in s and re.fullmatch(r"\d{1,3}(?:,\d{3})+", s):
        s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except Exception:
        return 0.0


def parsiraj_stranicu(html_txt):
    soup = BeautifulSoup(html_txt, "html.parser")
    stavke = []
    boxes = soup.select('div[itemtype*="MusicAlbum"]')
    if not boxes:
        boxes = soup.select("div.shopBox01, div.shopBox02, div.shopBox03")
    for box in boxes:
        # Dostupno samo ako ima gumb za dodavanje u korpu
        basket = box.select_one('a[href*="/basket"]')
        if not basket:
            continue

        title_el = box.select_one('[itemprop="name"]')
        artist_el = box.select_one('[itemprop="byArtist"]')
        link_el = box.select_one("a[href]")
        if not title_el or not link_el:
            continue

        album = html.unescape(title_el.get_text(" ", strip=True))
        artist = html.unescape(artist_el.get_text(" ", strip=True)) if artist_el else ""
        naslov = f"{artist} - {album}".strip(" -") if artist else album
        naslov = re.sub(r"\s+", " ", naslov).strip()
        link = urljoin(SITE_URL, link_el["href"].strip())

        price_el = box.select_one(".priceG p")
        if price_el:
            # Ukloni staru/precrtanu cijenu (<span class="sale">6.899 RSD</span>) prije čitanja trenutne cijene
            for old_el in price_el.select(".sale, del, s, .old-price"):
                old_el.decompose()
            rsd = parsiraj_cijenu_rsd(price_el.get_text(" ", strip=True))
        else:
            rsd = 0.0
        eur = rsd / RSD_TO_EUR
        if eur <= 0.5 or eur > 3500:
            continue

        img_el = box.select_one('img[itemprop="image"]') or box.select_one("img")
        slika = ""
        if img_el and img_el.get("src"):
            slika = urljoin(SITE_URL, img_el["src"].strip())

        fmt_el = box.select_one(".priceG .format")
        fmt = (fmt_el.get_text(" ", strip=True) if fmt_el else "").upper()
        tip = 'Singl 7"' if any(x in fmt or x in naslov.upper() for x in ['7"', "SINGL", "SINGLE"]) else "LP"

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
                    try:
                        if float(row[1]) > 3500:
                            continue
                    except Exception:
                        pass
                    sve[row[2]] = row

    print("🚀 Pokrećem scraper: Metropolis Music Beograd (HTML LP katalog, RSD -> EUR)...", flush=True)
    first_html = dohvati_html(BASE_LIST_URL)
    if not first_html:
        print("❌ Ne mogu učitati prvu stranicu Metropolisa.", flush=True)
        return

    starts = [int(x) for x in re.findall(r"startfrom=(\d+)", first_html)]
    max_start = max(starts) if starts else 0
    all_starts = list(range(15, max_start + 1, 15))
    print(f"📊 Otkriveno ukupno {len(all_starts) + 1} stranica (max startfrom={max_start}).", flush=True)

    for row in parsiraj_stranicu(first_html):
        sve[row[2]] = row
        aktivni.add(row[2])

    def obradi_start(st):
        h = dohvati_html(f"{BASE_LIST_URL}?startfrom={st}")
        if not h:
            return st, None
        return st, parsiraj_stranicu(h)

    if all_starts:
        with ThreadPoolExecutor(max_workers=5) as ex:
            futs = [ex.submit(obradi_start, st) for st in all_starts]
            gotovo = 1
            total = len(all_starts) + 1
            for fut in as_completed(futs):
                st, rows = fut.result()
                gotovo += 1
                if rows is None:
                    greske += 1
                    continue
                for row in rows:
                    sve[row[2]] = row
                    aktivni.add(row[2])
                if gotovo % 20 == 0 or gotovo == total:
                    print(f"   ⚡ Obrađeno {gotovo}/{total} str. | Aktivnih LP: {len(aktivni)}", flush=True)

    if greske == 0 and len(aktivni) >= 50:
        prije = len(sve)
        sve = {k: v for k, v in sve.items() if k in aktivni}
        print(f"🧹 Očišćeno {prije - len(sve)} rasprodanih artikala.", flush=True)

    if sve:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            w.writerows(sve.values())
        print(f"🎉 Metropolis Music GOTOVO za {time.time()-t0:.1f}s! Pohranjeno {len(sve)} ploča (EUR).", flush=True)


if __name__ == "__main__":
    scrape()
