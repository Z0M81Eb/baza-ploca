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

SITE_URL = "https://www.mascom.rs"
BASE_LIST_URL = f"{SITE_URL}/sr/muzika.1.90.html?pack[]=4&_limit=100"
CSV_FILENAME = "mascom_ploce.csv"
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
    # Izvuci ISKLJUČIVO PRVI valjani broj cijene (sprječava spajanje akcijske i stare cijene)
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
    # Glavni kontejner kataloga (preskače slider "Najprodavanije")
    for ul in soup.select("ul.items_group"):
        if ul.find_parent(class_=re.compile(r"best_selling|slider|other_items", re.I)):
            continue
        for li in ul.find_all("li", recursive=False):
            # Samo dostupni na stanju (imaju gumb "Dodajte u korpu" / add_to_cart)
            if not li.select_one("a.add_to_cart"):
                continue

            link_el = li.select_one("a.item_link") or li.select_one("a.item_img_link")
            if not link_el or not link_el.get("href"):
                continue
            link = urljoin(SITE_URL, link_el["href"].strip())

            artist_el = li.select_one("h3.artist_author")
            album_el = li.select_one("h4.album_book")
            artist = html.unescape(artist_el.get_text(" ", strip=True)) if artist_el else ""
            album = html.unescape(album_el.get_text(" ", strip=True)) if album_el else ""
            naslov = f"{artist} - {album}".strip(" -") if artist and album else (album or artist)
            naslov = re.sub(r"\s+", " ", naslov).strip()
            if not naslov:
                continue

            price_el = li.select_one(".item_price")
            if price_el:
                for old_el in price_el.select("del, s, .old_price, .old-price, .regular-price"):
                    old_el.decompose()
                rsd = parsiraj_cijenu_rsd(price_el.get_text(" ", strip=True))
            else:
                rsd = 0.0
            eur = rsd / RSD_TO_EUR
            if eur <= 0.5 or eur > 3500:
                continue

            img_el = li.select_one("img")
            slika = ""
            if img_el:
                src = img_el.get("data-src") or img_el.get("src") or ""
                if src:
                    slika = urljoin(SITE_URL, src.strip())

            tip = 'Singl 7"' if any(x in naslov.upper() for x in [' 7"', " 7''", "SINGL"]) else "LP"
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

    print("🚀 Pokrećem scraper: Mascom Store Beograd (HTML LP katalog, RSD -> EUR)...", flush=True)
    first_html = dohvati_html(BASE_LIST_URL)
    if not first_html:
        print("❌ Ne mogu učitati prvu stranicu Mascoma.", flush=True)
        return

    offsets = [int(x) for x in re.findall(r"offset=(\d+)", first_html)]
    max_offset = max(offsets) if offsets else 0
    all_offsets = list(range(100, max_offset + 1, 100))
    print(f"📊 Otkriveno ukupno {len(all_offsets) + 1} stranica (max offset={max_offset}).", flush=True)

    for row in parsiraj_stranicu(first_html):
        sve[row[2]] = row
        aktivni.add(row[2])

    def obradi_offset(off):
        h = dohvati_html(f"{BASE_LIST_URL}&offset={off}")
        if not h:
            return off, None
        return off, parsiraj_stranicu(h)

    if all_offsets:
        with ThreadPoolExecutor(max_workers=5) as ex:
            futs = [ex.submit(obradi_offset, off) for off in all_offsets]
            gotovo = 1
            total = len(all_offsets) + 1
            for fut in as_completed(futs):
                off, rows = fut.result()
                gotovo += 1
                if rows is None:
                    greske += 1
                    continue
                for row in rows:
                    sve[row[2]] = row
                    aktivni.add(row[2])
                if gotovo % 10 == 0 or gotovo == total:
                    print(f"   ⚡ Obrađeno {gotovo}/{total} str. | Aktivnih LP: {len(aktivni)}", flush=True)

    if greske == 0 and len(aktivni) >= 100:
        prije = len(sve)
        sve = {k: v for k, v in sve.items() if k in aktivni}
        print(f"🧹 Očišćeno {prije - len(sve)} rasprodanih artikala.", flush=True)

    if sve:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            w.writerows(sve.values())
        print(f"🎉 Mascom Store GOTOVO za {time.time()-t0:.1f}s! Pohranjeno {len(sve)} ploča (EUR).", flush=True)


if __name__ == "__main__":
    scrape()
