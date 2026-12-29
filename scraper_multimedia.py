import csv
import html
import os
import re
import time
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

try:
    from curl_cffi import requests as cffi_requests
except Exception:
    cffi_requests = None

SITE_URL = "https://www.multimedia-music.com"
BASE_LIST_URL = f"{SITE_URL}/lpizdanja.php"
CSV_FILENAME = "multimedia_ploce.csv"
RSD_TO_EUR = 117.15
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
}


def kreiraj_sesiju():
    if cffi_requests is not None:
        return cffi_requests.Session(impersonate="chrome120")
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def dohvati_html(sesija, url, pokusaji=4):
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


def parsiraj_stranicu(html_txt):
    # Multimedia Music PHP ima nezatvorene <td> tagove, pa dijelimo sirovi HTML po ćelijama width='20%'
    blokovi = re.split(r"<td[^>]*width=['\"]?20%['\"]?[^>]*>", html_txt, flags=re.I)
    stavke = []
    for blok in blokovi[1:]:
        # Odsijeci ako postoji </tr> ili sljedeći <table>
        blok = re.split(r"</tr>|<table", blok, maxsplit=1, flags=re.I)[0]
        if "RASPRODATO" in blok.upper():
            continue
        if not re.search(r"cart\.php\?action=add", blok, re.I):
            continue

        soup = BeautifulSoup(blok, "html.parser")
        art_link = soup.find("a", href=re.compile(r"artikal\.php\?izdanja_id=\d+", re.I))
        if not art_link:
            continue

        link = urljoin(SITE_URL + "/", art_link["href"].strip())
        img_el = soup.find("img", class_=re.compile(r"pic", re.I)) or soup.find("img")
        slika = ""
        if img_el and img_el.get("src"):
            slika = img_el["src"].strip()
            if slika.startswith("http://www.multimedia-music.com"):
                slika = slika.replace("http://", "https://", 1)
            elif not slika.startswith("http"):
                slika = urljoin(SITE_URL + "/", slika)
            if "domaca_img" in slika.lower() or "rasprodato" in slika.lower():
                slika = ""

        artist_el = soup.find("a", href=re.compile(r"artist\.php\?id=", re.I))
        artist = html.unescape(artist_el.get_text(" ", strip=True)) if artist_el else ""

        h3s = soup.find_all("h3")
        album = ""
        cijena_rsd = 0.0
        for h3 in h3s:
            txt = html.unescape(h3.get_text(" ", strip=True))
            m_price = re.search(r"Cena:\s*([\d.,]+)\s*din", txt, re.I)
            if m_price:
                s = m_price.group(1).replace(".", "").replace(",", ".")
                try:
                    cijena_rsd = float(s)
                except Exception:
                    cijena_rsd = 0.0
            elif artist_el and h3.find("a", href=re.compile(r"artist\.php", re.I)):
                continue
            else:
                cand = re.sub(r"\s*/\s*$", "", txt).strip()
                if cand and "cena:" not in cand.lower():
                    album = cand

        naslov = f"{artist} - {album}".strip(" -") if artist and album else (album or artist)
        naslov = re.sub(r"\s+", " ", naslov).strip()
        eur = cijena_rsd / RSD_TO_EUR
        if not naslov or eur <= 0.5:
            continue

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

    sesija = kreiraj_sesiju()
    print("🚀 Pokrećem scraper: Multimedia Music Beograd (HTML LP katalog, RSD -> EUR)...", flush=True)

    first_html = dohvati_html(sesija, BASE_LIST_URL)
    if not first_html:
        print("❌ Ne mogu učitati prvu stranicu Multimedia Musica.", flush=True)
        return

    s_vals = sorted(set(int(x) for x in re.findall(r"lpizdanja\.php\?s=(\d+)", first_html)))
    max_s = max(s_vals) if s_vals else 0
    all_s = [0] + list(range(180, max_s + 1, 180))
    print(f"📊 Otkriveno {len(all_s)} stranica (max s={max_s}).", flush=True)

    for idx, s_val in enumerate(all_s):
        html_txt = first_html if s_val == 0 else dohvati_html(sesija, f"{BASE_LIST_URL}?s={s_val}")
        if not html_txt:
            greske += 1
            continue
        rows = parsiraj_stranicu(html_txt)
        for row in rows:
            sve[row[2]] = row
            aktivni.add(row[2])
        print(f"   ⚡ Str. {idx+1}/{len(all_s)} (s={s_val}): dostupnih LP: {len(rows)}", flush=True)
        if s_val > 0:
            time.sleep(0.5)

    if greske == 0 and len(aktivni) >= 50:
        prije = len(sve)
        sve = {k: v for k, v in sve.items() if k in aktivni}
        print(f"🧹 Očišćeno {prije - len(sve)} rasprodanih artikala.", flush=True)

    if sve:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            w.writerows(sve.values())
        print(f"🎉 Multimedia Music GOTOVO za {time.time()-t0:.1f}s! Pohranjeno {len(sve)} ploča (EUR).", flush=True)


if __name__ == "__main__":
    scrape()
