import requests
import cloudscraper
from bs4 import BeautifulSoup
import csv
import os
import time
import html

try:
    from curl_cffi import requests as cffi_requests
    IMA_CURL_CFFI = True
except ImportError:
    IMA_CURL_CFFI = False

print(f"Trenutna radna mapa: {os.getcwd()}", flush=True)
print("KARMA VINIL: Pokrećem redovito skeniranje, osvježavanje i čišćenje baze...", flush=True)

BASE_URL = "https://www.karmavinil.com"
CSV_FILENAME = "karma_ploce.csv"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": f"{BASE_URL}/vinyl-ploce",
    "Connection": "keep-alive",
}


def kreiraj_sesiju():
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def kreiraj_cloud_sesiju():
    s = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "desktop": True}
    )
    s.headers.update(HEADERS)
    return s


def sigurni_get(url, sesija, cloud_sesija, max_pokusaja=4, timeout=25):
    for pokusaj in range(1, max_pokusaja + 1):
        klijenti = [sesija, cloud_sesija]
        for kli in klijenti:
            try:
                res = kli.get(url, timeout=timeout)
                if res.status_code == 404:
                    return res
                if res.status_code == 200 and len(res.text) > 5000:
                    low = res.text.lower()
                    if "security check" not in low and "just a moment" not in low:
                        return res
                if res.status_code == 429:
                    wait = int(res.headers.get("Retry-After", 15 * pokusaj))
                    print(f"[429, čekam {min(wait, 60)}s]", end=" ", flush=True)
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


def scrape_karma():
    sve_ploce = {}
    vidjeni_linkovi = set()
    uspjesno_skenirano = False

    # === 1. UČITAVANJE STARE BAZE ===
    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    sve_ploce[row[2]] = row
        print(f"Učitano {len(sve_ploce)} postojećih ploča iz memorije.", flush=True)
    else:
        print("CSV datoteka ne postoji, krećem ispočetka.", flush=True)

    sesija = kreiraj_sesiju()
    cloud_sesija = kreiraj_cloud_sesiju()

    # === 2. SKENIRANJE I OSVJEŽAVANJE (čista paginacija bez zabranjenih parametara iz robots.txt) ===
    page = 1
    while True:
        url = f"{BASE_URL}/vinyl-ploce" if page == 1 else f"{BASE_URL}/vinyl-ploce?page_number={page}"
        print(f"Skeniram stranicu {page}...", end=" ", flush=True)

        res = sigurni_get(url, sesija, cloud_sesija)
        if res is None:
            print(f"\n⚠️ Neuspješno dohvaćanje stranice {page}. Prekidam bez brisanja stare baze.", flush=True)
            break

        if res.status_code != 200:
            print(f"-> Kraj arhive (Kod: {res.status_code}).", flush=True)
            if page > 1:
                uspjesno_skenirano = True
            break

        soup = BeautifulSoup(res.text, "lxml")
        product_links = soup.find_all("a", class_="product-click")

        if not product_links:
            print("-> Nema više proizvoda. Kraj arhive.", flush=True)
            if page > 1:
                uspjesno_skenirano = True
            else:
                print("⚠️ Stranica 1 nije vratila proizvode — preskačem brisanje stare baze.", flush=True)
            break

        novih_na_stranici = 0
        novi_linkovi_str = 0

        for a_tag in product_links:
            rel_url = a_tag.get("href", "").strip()
            if not rel_url:
                continue
            full_url = BASE_URL + rel_url if not rel_url.startswith("http") else rel_url

            if full_url not in vidjeni_linkovi:
                novi_linkovi_str += 1
            vidjeni_linkovi.add(full_url)

            title = html.unescape(a_tag.get("title", "") or a_tag.text).strip()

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

            price = ""
            price_span = container.find(class_="price-value")
            if price_span:
                strong = price_span.find("strong")
                raw_p = strong.text if strong else price_span.text
                price = raw_p.replace("€", "").replace("EUR", "").replace(",", ".").strip()

            stanje_medija = "Rabljeno"
            stanje_omota = "Rabljeno"
            tip_artikla = "Vinil ploča"

            sve_vrijednosti = container.find_all("div", class_=lambda c: c and "text-right" in c)
            for div in sve_vrijednosti:
                tekst = div.text.strip().upper()
                if tekst in ["LP", '7"', '12"', "2LP", "CD", "MC", '10"']:
                    tip_artikla = tekst
                elif "/" in tekst or tekst in ["M", "NM", "EX", "VG+", "VG", "G", "F", "P", "SS"]:
                    if "/" in tekst:
                        dijelovi = tekst.split("/")
                        stanje_medija = dijelovi[0].strip()
                        stanje_omota = dijelovi[1].strip() if len(dijelovi) > 1 else stanje_medija
                    else:
                        stanje_medija = tekst
                        stanje_omota = tekst

            if title and price:
                if not image_url and full_url in sve_ploce and len(sve_ploce[full_url]) >= 4:
                    image_url = sve_ploce[full_url][3]
                sve_ploce[full_url] = [title, price, full_url, image_url, stanje_medija, stanje_omota, tip_artikla]
                novih_na_stranici += 1

        print(f"-> Pronađeno/ažurirano ploča: {novih_na_stranici} (novih linkova: {novi_linkovi_str})", flush=True)

        # Ako stranica ponavlja identične proizvode (kraj paginacije na ovom sustavu)
        if page > 1 and novi_linkovi_str == 0:
            print("-> Nema novih linkova na stranici. Kraj arhive.", flush=True)
            uspjesno_skenirano = True
            break

        page += 1
        time.sleep(0.8)

    # === 3. LOGIKA BRISANJA PRODANIH ===
    if uspjesno_skenirano and len(vidjeni_linkovi) > 100:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in vidjeni_linkovi}
        obrisano = pocetni_broj - len(sve_ploce)
        print(f"\nAnaliza završena. Obrisano {obrisano} prodanih ploča koje više ne postoje na webshopu.", flush=True)
    else:
        print(f"\nUPOZORENJE: Skripta nije završila čisto (viđeno {len(vidjeni_linkovi)} linkova). Preskačem brisanje starih ploča radi sigurnosti baze.", flush=True)

    # === 4. SPREMANJE ===
    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            writer.writerows(sve_ploce.values())
        print(f"Završeno! Baza je ažurna i sadrži {len(sve_ploce)} ploča.", flush=True)
    else:
        print("Nema podataka za spremanje.", flush=True)


if __name__ == "__main__":
    scrape_karma()
