import requests
from bs4 import BeautifulSoup
from concurrent.futures import ThreadPoolExecutor
import threading
import csv
import os
import re
import time
import html
from urllib.parse import urljoin

try:
    from curl_cffi import requests as cffi_requests
    IMA_CURL_CFFI = True
except ImportError:
    IMA_CURL_CFFI = False

SITE_URL = "https://menartshop.hr"
CSV_FILENAME = "menart_katalog.csv"
BROJ_NITI = 5

VINYL_ARCHIVES = [
    ("https://menartshop.hr/format-glazba/lp/", "LP"),
    ("https://menartshop.hr/format-glazba/lp-cd/", "LP+CD"),
    ("https://menartshop.hr/format-glazba/cd-lp/", "CD+LP"),
    ("https://menartshop.hr/format-glazba/lp-dvd/", "LP+DVD"),
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://menartshop.hr/",
}

_thread_local = threading.local()


def dohvati_sesiju():
    s = getattr(_thread_local, "session", None)
    if s is None:
        s = requests.Session()
        s.headers.update(HEADERS)
        _thread_local.session = s
    return s


def sigurni_get(url, timeout=25, max_pokusaja=4):
    for pokusaj in range(1, max_pokusaja + 1):
        try:
            s = dohvati_sesiju()
            r = s.get(url, timeout=timeout)
            if r.status_code in (200, 404):
                return r
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After", 10 * pokusaj))
                time.sleep(min(wait, 60))
                continue
            if r.status_code == 403 and IMA_CURL_CFFI:
                rc = cffi_requests.get(url, headers=HEADERS, impersonate="chrome120", timeout=timeout)
                if rc.status_code in (200, 404):
                    return rc
        except Exception:
            pass
        time.sleep(1.5 * pokusaj)
    return None


def normaliziraj_link_proizvoda(href):
    if not href:
        return ""
    puni = urljoin(SITE_URL, href.strip())
    return puni.split("?")[0].rstrip("/") + "/"


def ocisti_url_slike(raw_url):
    if not raw_url:
        return ""
    val = html.unescape(str(raw_url)).strip()
    val_lower = val.lower()

    if val_lower.startswith("data:image") or any(
        x in val_lower for x in ["placeholder", "blank.", "spinner", "loader", ".svg", "1x1", "emoji", "gravatar"]
    ):
        return ""

    if val.startswith("//"):
        val = "https:" + val
    elif val.startswith("/"):
        val = urljoin(SITE_URL, val)

    if not val.startswith("http"):
        return ""

    return val.replace(" ", "%20")


def izvuci_najbolju_sliku(kartica):
    img = kartica.select_one("img.menart-product-card-image") or kartica.select_one("img")
    if not img:
        return ""

    # Preferiramo najveću rezoluciju iz srcset-a
    srcset = img.get("data-srcset") or img.get("srcset") or ""
    if srcset:
        kandidati = []
        for dio in srcset.split(","):
            dijelovi = dio.strip().split()
            if dijelovi:
                url_s = ocisti_url_slike(dijelovi[0])
                sirina = 0
                if len(dijelovi) > 1 and dijelovi[1].endswith("w") and dijelovi[1][:-1].isdigit():
                    sirina = int(dijelovi[1][:-1])
                if url_s:
                    kandidati.append((sirina, url_s))
        if kandidati:
            kandidati.sort(key=lambda x: x[0])
            return kandidati[-1][1]

    for attr in ["data-lazy-src", "data-src", "src"]:
        url_s = ocisti_url_slike(img.get(attr, ""))
        if url_s:
            return url_s

    return ""


def izvuci_cijenu(kartica):
    price_box = kartica.select_one(".menart-product-card-price") or kartica.select_one(".price")
    if not price_box:
        return "0.00"

    # Ako postoji akcijska cijena (<ins>), uzmi nju; inače uzmi cijenu koja nije precrtana (<del>)
    ins_el = price_box.select_one("ins .woocommerce-Price-amount, ins bdi, ins")
    if ins_el:
        tekst = ins_el.get_text(" ", strip=True)
    else:
        # Preskoči eventualni <del> element
        amounts = [
            el.get_text(" ", strip=True)
            for el in price_box.select(".woocommerce-Price-amount, bdi")
            if not el.find_parent("del")
        ]
        tekst = amounts[-1] if amounts else price_box.get_text(" ", strip=True)

    tekst = tekst.replace("\xa0", " ").replace(".", "").replace(",", ".")
    brojevi = re.findall(r"(\d{1,4}\.\d{2})", tekst)
    if brojevi:
        try:
            val = float(brojevi[-1])
            if val > 0:
                return f"{val:.2f}"
        except Exception:
            pass
    return "0.00"


def parsiraj_kartice_na_stranici(soup, default_format):
    pronadjeno = []
    # Novi Menart dizajn koristi data-component-type="product_archive" za kartice u arhivi
    kartice = soup.select('[data-component-type="product_archive"][data-product-card]')
    if not kartice:
        kartice = [
            c for c in soup.select(".menart-product-card, [data-product-card]")
            if not c.find_parent(class_="embla__slide")
        ]

    ukupno_kartica = len(kartice)
    vidjeni_linkovi_na_str = set()

    for k in kartice:
        # Provjera dostupnosti: dostupni proizvodi imaju data-in-stock="1" na buy gumbu
        buy_slot = k.select_one("[data-buy-button]")
        if not buy_slot or buy_slot.get("data-in-stock") != "1":
            continue

        link_el = k.select_one("a[data-product-card-link][href]") or k.select_one('a[href*="/proizvod/"]')
        if not link_el or not link_el.get("href"):
            continue

        link = normaliziraj_link_proizvoda(link_el["href"])
        if not link or link in vidjeni_linkovi_na_str:
            continue

        title_el = k.select_one(".menart-product-card-title, h2, h3")
        naslov = title_el.get_text(" ", strip=True) if title_el else k.get("data-product-name", "")
        naslov = re.sub(r"\s+", " ", html.unescape(naslov)).strip()
        if not naslov:
            continue

        cijena = izvuci_cijenu(k)
        if cijena == "0.00":
            continue

        slika_url = izvuci_najbolju_sliku(k)

        vidjeni_linkovi_na_str.add(link)
        pronadjeno.append((link, [naslov, cijena, link, slika_url, "Novo", "Novo", default_format]))

    return pronadjeno, ukupno_kartica


def izvuci_max_stranicu(soup):
    brojevi = [1]
    for el in soup.select("ul.page-numbers a.page-numbers, ul.page-numbers span.page-numbers"):
        txt = el.get_text(strip=True)
        if txt.isdigit():
            brojevi.append(int(txt))
    return max(brojevi)


def obradi_stranicu_zadatka(args):
    base_url, page, format_oznaka = args
    url = base_url if page == 1 else f"{base_url}page/{page}/"
    res = sigurni_get(url, timeout=25)
    if res is None:
        return page, False, [], 0, False
    if res.status_code == 404:
        return page, True, [], 0, True
    if page > 1 and res.url.rstrip("/") == base_url.rstrip("/"):
        return page, True, [], 0, True

    soup = BeautifulSoup(res.text, "lxml")
    stavke, ukupno_kartica = parsiraj_kartice_na_stranici(soup, format_oznaka)
    return page, True, stavke, ukupno_kartica, False


def scrape_menart_html():
    t_start = time.time()
    sve_ploce = {}
    vidjeni_linkovi = set()
    uspjesno_skenirano = False
    neuspjelih_stranica = 0

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    norm_k = normaliziraj_link_proizvoda(row[2])
                    row[2] = norm_k
                    sve_ploce[norm_k] = row
        print(f"📦 Učitano {len(sve_ploce)} postojećih ploča iz memorije.", flush=True)

    print("\n🚀 Pokrećem HTML skeniranje Menart vinilnih arhiva...", flush=True)

    with ThreadPoolExecutor(max_workers=BROJ_NITI) as executor:
        for base_url, format_oznaka in VINYL_ARCHIVES:
            print(f"\n📂 Skeniram arhivu: {base_url} ({format_oznaka})", flush=True)
            res1 = sigurni_get(base_url, timeout=25)
            if res1 is None or res1.status_code != 200:
                print(f"   ❌ Neuspješno dohvaćanje 1. stranice ({res1.status_code if res1 else 'ERR'}).", flush=True)
                neuspjelih_stranica += 1
                continue

            soup1 = BeautifulSoup(res1.text, "lxml")
            max_pages = izvuci_max_stranicu(soup1)
            stavke1, br_kartica1 = parsiraj_kartice_na_stranici(soup1, format_oznaka)

            for link, red in stavke1:
                if not red[3] and link in sve_ploce and sve_ploce[link][3]:
                    red[3] = sve_ploce[link][3]
                sve_ploce[link] = red
                vidjeni_linkovi.add(link)

            print(f"   ✅ Stranica 1/{max_pages}: {len(stavke1)}/{br_kartica1} na zalihi.", flush=True)

            if max_pages <= 1:
                if format_oznaka == "LP":
                    uspjesno_skenirano = True
                continue

            praznih_zaredom = 0 if stavke1 else 1
            for i in range(2, max_pages + 1, BROJ_NITI):
                blok = list(range(i, min(i + BROJ_NITI, max_pages + 1)))
                zadaci = [(base_url, p, format_oznaka) for p in blok]
                t_b = time.time()
                rezultati = list(executor.map(obradi_stranicu_zadatka, zadaci))

                dodano_bloku = 0
                kraj_arhive = False
                for page, ok, stavke, br_kartica, is_eof in rezultati:
                    if not ok:
                        neuspjelih_stranica += 1
                        continue
                    if is_eof or br_kartica == 0:
                        kraj_arhive = True
                        continue
                    if not stavke:
                        praznih_zaredom += 1
                    else:
                        praznih_zaredom = 0
                        for link, red in stavke:
                            if not red[3] and link in sve_ploce and sve_ploce[link][3]:
                                red[3] = sve_ploce[link][3]
                            sve_ploce[link] = red
                            vidjeni_linkovi.add(link)
                            dodano_bloku += 1

                print(
                    f"   ⚡ Stranice {blok[0]:03d}-{blok[-1]:03d}/{max_pages} ({time.time() - t_b:.1f}s): "
                    f"+{dodano_bloku} na zalihi | Ukupno: {len(vidjeni_linkovi)}",
                    flush=True,
                )

                # Menart sortira dostupne artikle prve; 5 uzastopnih stranica s 0 dostupnih znači kraj dostupnih
                if kraj_arhive or praznih_zaredom >= 5:
                    print("   ℹ️ Dosegnut kraj dostupnih artikala u ovoj arhivi.", flush=True)
                    if format_oznaka == "LP":
                        uspjesno_skenirano = True
                    break

            if format_oznaka == "LP" and neuspjelih_stranica == 0:
                uspjesno_skenirano = True

    if uspjesno_skenirano and neuspjelih_stranica == 0 and len(vidjeni_linkovi) > 500:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in vidjeni_linkovi}
        obrisano = pocetni_broj - len(sve_ploce)
        print(f"\n🧹 Analiza završena. Obrisano {obrisano} rasprodanih ploča.", flush=True)
    else:
        print(
            f"\n⚠️ Pronađeno ukupno {len(vidjeni_linkovi)} ploča (neuspjelih str: {neuspjelih_stranica}). "
            f"Zadržavam postojeće u bazi.",
            flush=True,
        )

    if sve_ploce:
        zaglavlja = ["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"]
        with open(CSV_FILENAME, mode="w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(zaglavlja)
            writer.writerows(sve_ploce.values())
        ukupno_slika = sum(1 for v in sve_ploce.values() if len(v) >= 4 and v[3])
        print(
            f"🎉 GOTOVO za {time.time() - t_start:.1f}s! "
            f"U bazi je ukupno {len(sve_ploce)} ploča (od toga sa slikom: {ukupno_slika}).",
            flush=True,
        )


if __name__ == "__main__":
    scrape_menart_html()
