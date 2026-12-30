import csv
import html
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import cloudscraper
import requests
from bs4 import BeautifulSoup

try:
    from curl_cffi import requests as cffi_requests
    IMA_CURL_CFFI = True
except ImportError:
    IMA_CURL_CFFI = False

BASE_URL = "https://www.karmavinil.com"
CSV_FILENAME = "karma_ploce.csv"
BROJ_NITI = 4
BATCH_VELICINA = 8

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": f"{BASE_URL}/vinyl-ploce",
    "Connection": "keep-alive",
}

_thread_local = threading.local()


def dohvati_klijente():
    pair = getattr(_thread_local, "clients", None)
    if pair is None:
        s = requests.Session()
        s.headers.update(HEADERS)
        cs = cloudscraper.create_scraper(browser={"browser": "chrome", "platform": "windows", "desktop": True})
        cs.headers.update(HEADERS)
        pair = (s, cs)
        _thread_local.clients = pair
    return pair


def sigurni_get(url, max_pokusaja=4, timeout=25):
    sesija, cloud_sesija = dohvati_klijente()
    for pokusaj in range(1, max_pokusaja + 1):
        for kli in (sesija, cloud_sesija):
            try:
                res = kli.get(url, timeout=timeout)
                if res.status_code == 404:
                    return res
                if res.status_code == 200 and len(res.text) > 5000:
                    low = res.text.lower()
                    if "security check" not in low and "just a moment" not in low:
                        return res
                if res.status_code == 429:
                    ra = res.headers.get("Retry-After", "")
                    wait = int(float(ra)) if ra and ra.replace(".", "", 1).isdigit() else (15 * pokusaj)
                    print(f"   ⏳ [429, čekam {min(wait, 60)}s]", flush=True)
                    time.sleep(min(wait, 60))
            except Exception:
                pass
        if IMA_CURL_CFFI:
            try:
                res = cffi_requests.get(url, headers=HEADERS, impersonate="chrome120", timeout=timeout)
                if res.status_code == 200 and len(res.text) > 5000 and "security check" not in res.text.lower():
                    return res
            except Exception:
                pass
        time.sleep(2 * pokusaj)
    return None


def ocisti_cijenu(raw_p):
    s = str(raw_p or "").replace("€", "").replace("EUR", "").strip()
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(",", ".")
    m = re.search(r"(\d+(?:\.\d{1,2})?)", s)
    if not m:
        return ""
    try:
        val = float(m.group(1))
        return f"{val:.2f}" if val > 0 else ""
    except Exception:
        return ""


def normaliziraj_ocjenu(val):
    g = str(val or "").strip().upper()
    mapa = {
        "SS": "Novo",
        "SEALED": "Novo",
        "NOVO": "Novo",
        "MINT": "M",
        "M-": "NM",
        "E": "EX",
        "E+": "EX+",
        "E-": "EX-",
    }
    if g in mapa:
        return mapa[g]
    if re.match(r"^(M|NM|EX\+|EX-|EX|VG\+|VG-|VG|G\+|G-|G|F|P)$", g):
        return g
    return "Rabljeno"


def normaliziraj_tip(raw_tip, title):
    t = str(raw_tip or "").strip().upper()
    if t in ("CD", "MC", "DVD", "KASETA", "KAZETA"):
        return "NEVINIL"
    if t == '7"' or any(x in title.upper() for x in [' 7"', " 7''", " SINGL", " SINGLE"]):
        return 'Singl 7"'
    if t == '12"' and "MAXI" in title.upper():
        return 'Maxi 12"'
    return "LP"


def parsiraj_stranicu(page_num):
    url = f"{BASE_URL}/vinyl-ploce" if page_num == 1 else f"{BASE_URL}/vinyl-ploce?page_number={page_num}"
    res = sigurni_get(url)
    if res is None:
        return page_num, "ERR", []
    if res.status_code == 404:
        return page_num, "EOF", []
    if res.status_code != 200:
        return page_num, "ERR", []

    soup = BeautifulSoup(res.text, "html.parser")
    product_links = soup.find_all("a", class_="product-click")
    if not product_links:
        return page_num, "EOF", []

    stavke = []
    for a_tag in product_links:
        rel_url = a_tag.get("href", "").strip()
        if not rel_url:
            continue
        full_url = BASE_URL + rel_url if not rel_url.startswith("http") else rel_url
        title = re.sub(r"\s+", " ", html.unescape(a_tag.get("title", "") or a_tag.text)).strip()

        container = a_tag.parent
        for _ in range(5):
            if container and container.find(class_="price-value"):
                break
            if container:
                container = container.parent
        if not container:
            continue

        image_url = ""
        img_tag = container.find("img")
        if img_tag:
            img_src = img_tag.get("data-src") or img_tag.get("data-original") or img_tag.get("src") or ""
            if img_src and not img_src.startswith("data:image") and "placeholder" not in img_src.lower():
                image_url = BASE_URL + img_src if not img_src.startswith("http") else img_src

        price_span = container.find(class_="price-value")
        raw_p = ""
        if price_span:
            strong = price_span.find("strong")
            raw_p = strong.text if strong else price_span.text
        price = ocisti_cijenu(raw_p)
        if not title or not price:
            continue

        stanje_medija = "Rabljeno"
        stanje_omota = "Rabljeno"
        raw_tip = "LP"
        oznake_list = []

        sve_vrijednosti = container.find_all("div", class_=lambda c: c and "text-right" in c)
        for div in sve_vrijednosti:
            tekst = div.text.strip().upper()
            if tekst in ["LP", '7"', '12"', "2LP", "3LP", "CD", "MC", "DVD", '10"']:
                raw_tip = tekst
            elif "/" in tekst or tekst in ["M", "NM", "M-", "EX", "EX+", "EX-", "E", "VG+", "VG", "VG-", "G", "G+", "F", "P", "SS", "SEALED"]:
                if tekst in ("SS", "SEALED") or tekst.startswith("SS/") or "SEALED" in tekst:
                    if "sealed" not in oznake_list:
                        oznake_list.append("sealed")
                if "/" in tekst:
                    dijelovi = tekst.split("/")
                    stanje_medija = normaliziraj_ocjenu(dijelovi[0])
                    stanje_omota = normaliziraj_ocjenu(dijelovi[1]) if len(dijelovi) > 1 else stanje_medija
                else:
                    stanje_medija = normaliziraj_ocjenu(tekst)
                    stanje_omota = stanje_medija

        if not re.search(r"\b(knjiga|hardback|paperback|book)\b", title, re.I):
            if re.search(r"(?:^|[^0-9a-zA-Z])(?:1st|first|1\.|orig\.?|original)[\s\-/]+press(?:ing)?\b|\bprvo\s+izdanje\b", title, re.I):
                oznake_list.append("1st_press")

        tip_artikla = normaliziraj_tip(raw_tip, title)
        if tip_artikla == "NEVINIL":
            continue

        stavke.append((full_url, [title, price, full_url, image_url, stanje_medija, stanje_omota, tip_artikla, "|".join(oznake_list)]))

    return page_num, "OK", stavke


def scrape_karma():
    t_start = time.time()
    print("🚀 KARMA VINIL: Pokrećem paralelno skeniranje (čista ?page_number= paginacija)...", flush=True)

    sve_ploce = {}
    vidjeni_linkovi = set()
    greske = 0
    dosegnut_kraj = False

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    sve_ploce[row[2]] = (row + [""])[:8]
        print(f"📦 Učitano {len(sve_ploce)} postojećih ploča iz memorije.", flush=True)

    # Provjeri 1. stranicu prvo
    _, st1, stavke1 = parsiraj_stranicu(1)
    if st1 != "OK" or not stavke1:
        print("❌ Stranica 1 nije dostupna — zadržavam staru bazu.", flush=True)
        return

    for url, red in stavke1:
        if not red[3] and url in sve_ploce and len(sve_ploce[url]) >= 4:
            red[3] = sve_ploce[url][3]
        if len(red) >= 8 and not red[7] and url in sve_ploce and len(sve_ploce[url]) >= 8 and sve_ploce[url][7]:
            red[7] = sve_ploce[url][7]
        sve_ploce[url] = red
        vidjeni_linkovi.add(url)

    page = 2
    with ThreadPoolExecutor(max_workers=BROJ_NITI) as ex:
        while not dosegnut_kraj and page <= 400:
            batch_pages = list(range(page, page + BATCH_VELICINA))
            rezultati = sorted(
                [fut.result() for fut in as_completed([ex.submit(parsiraj_stranicu, p) for p in batch_pages])],
                key=lambda x: x[0],
            )

            for pnum, status, stavke in rezultati:
                if status == "ERR":
                    greske += 1
                    print(f"   ⚠️ Stranica {pnum} greška.", flush=True)
                    continue
                if status == "EOF":
                    dosegnut_kraj = True
                    break

                novi_na_str = 0
                for url, red in stavke:
                    if url not in vidjeni_linkovi:
                        novi_na_str += 1
                    if not red[3] and url in sve_ploce and len(sve_ploce[url]) >= 4:
                        red[3] = sve_ploce[url][3]
                    if len(red) >= 8 and not red[7] and url in sve_ploce and len(sve_ploce[url]) >= 8 and sve_ploce[url][7]:
                        red[7] = sve_ploce[url][7]
                    sve_ploce[url] = red
                    vidjeni_linkovi.add(url)

                if novi_na_str == 0:
                    dosegnut_kraj = True
                    break

            print(f"   ⚡ Obrađeno do str. {batch_pages[-1]} | Aktivnih ploča: {len(vidjeni_linkovi)}", flush=True)
            page += BATCH_VELICINA
            time.sleep(0.3)

    if dosegnut_kraj and greske == 0 and len(vidjeni_linkovi) > 100:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in vidjeni_linkovi}
        print(f"\n🧹 Sinkronizacija završena! Uklonjeno {pocetni_broj - len(sve_ploce)} rasprodanih ploča.", flush=True)
    else:
        print(f"\n⚠️ Oprez: kraj={dosegnut_kraj}, greške={greske}, viđeno={len(vidjeni_linkovi)}. Zadržavam staru bazu.", flush=True)

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla", "Oznake"])
            writer.writerows((r + [""])[:8] for r in sve_ploce.values())
        print(f"🎉 Karma Vinil GOTOVO za {time.time() - t_start:.1f}s! U bazi je {len(sve_ploce)} ploča.", flush=True)


if __name__ == "__main__":
    scrape_karma()
