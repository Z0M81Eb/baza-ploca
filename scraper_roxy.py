import csv
import html
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin
import cloudscraper
import urllib3
from bs4 import BeautifulSoup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://www.cdshop-roxy.com"
CSV_FILENAME = "roxy_ploce.csv"
BROJ_NITI = 5


def kreiraj_sesiju():
    s = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "desktop": True}
    )
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
    })
    return s


def sigurni_get(sesija, url, max_pokusaja=4, timeout=30):
    for pokusaj in range(1, max_pokusaja + 1):
        try:
            r = sesija.get(url, timeout=timeout)
            if r.status_code == 200:
                return r
            time.sleep(2.0 * pokusaj)
        except Exception:
            time.sleep(2.0 * pokusaj)
    return None


def ocisti_cijenu(sirovo):
    cisti = sirovo.replace("€", "").replace("EUR", "").strip()
    if cisti.endswith("."):
        cisti = cisti[:-1]
    cisti = cisti.replace(",", ".")
    try:
        val = float(cisti)
        if val > 0:
            return f"{val:.2f}"
    except Exception:
        pass
    return "0.00"


def odredi_tip(tip_sirovo):
    t_low = tip_sirovo.lower()
    if '7"' in t_low or "singl" in t_low:
        return 'Singl 7"'
    if '12"' in t_low or "maxi" in t_low:
        return 'Maxi 12"'
    return "LP"


def dohvati_katalog_linkove(sesija):
    print("🔎 Dohvaćam abecedne linkove iz RoxY naslovnice...", flush=True)
    r = sigurni_get(sesija, SITE_URL, max_pokusaja=4, timeout=25)
    if r is None:
        print("❌ Naslovnica RoxY nije dostupna.", flush=True)
        return []
    soup = BeautifulSoup(r.content, "html.parser")
    linkovi = set()
    ignoriraj = ["prodaja", "zamjena", "clanovi", "forme", "narudzba", "knjiga", "stalci"]

    for a in soup.select("a[href]"):
        href = a["href"].strip()
        if (href.endswith(".htm") or href.endswith(".html")) and not href.startswith("http"):
            if not any(ig in href.lower() for ig in ignoriraj):
                linkovi.add(urljoin(SITE_URL, href))

    return sorted(linkovi)


def obradi_stranicu(url):
    s = kreiraj_sesiju()
    t_start = time.time()
    stavke = []

    r = sigurni_get(s, url, max_pokusaja=4, timeout=30)
    if r is None:
        print(f"   ⚠️ Neuspjelo dohvaćanje {url}", flush=True)
        return False, [], 0

    soup = BeautifulSoup(r.content, "html.parser")
    redovi = soup.select("tr")
    grade_pat = re.compile(r"^(M|NM|M-|EX\+|EX-|EX|VG\+|VG-|VG|G\+|G-|G|F|P|NOVO|SEALED)$", re.I)

    def ocisti_ocjenu_roxy(val):
        c = val.strip().lstrip("-").strip().upper()
        if c in ("NOVO", "SEALED", "SS"):
            return "Novo"
        if c == "M-":
            return "NM"
        if c == "MINT":
            return "M"
        return c if grade_pat.match(c) else "VG"

    for tr in redovi:
        tdovi = tr.find_all(["td", "th"])
        cols = [td.get_text(" ", strip=True) for td in tdovi]
        if len(cols) < 8:
            continue

        medij_tip = cols[0].upper()
        format_tip = cols[1].upper()

        # Strogi anti-CD/DVD/Kazeta filter (RoxY specifičnost)
        if "CD" in medij_tip or "CD" in format_tip or "DVD" in medij_tip or "KAS" in medij_tip or "KAZ" in medij_tip:
            continue
        if "PLO" not in medij_tip and "LP" not in format_tip and '7"' not in format_tip and '12"' not in format_tip:
            continue

        izvodjac = html.unescape(cols[2].strip())
        naslov_albuma = html.unescape(cols[3].strip())
        puni_naslov = " ".join(f"{izvodjac} - {naslov_albuma}".split()).strip(" -")
        kondicija = cols[5].strip()
        cijena = ocisti_cijenu(cols[7].strip())
        if not puni_naslov or cijena == "0.00":
            continue

        slug = re.sub(r"[^a-z0-9]+", "-", puni_naslov.lower()).strip("-")
        jedinstveni_link = f"{url}#{slug}"

        stanje_medija = "VG"
        stanje_omota = "VG"
        if "/" in kondicija and kondicija != "/":
            dijelovi = kondicija.split("/")
            stanje_medija = ocisti_ocjenu_roxy(dijelovi[0])
            stanje_omota = ocisti_ocjenu_roxy(dijelovi[1]) if len(dijelovi) > 1 else stanje_medija
        elif kondicija and kondicija != "/":
            stanje_medija = ocisti_ocjenu_roxy(kondicija)
            stanje_omota = stanje_medija

        tip_artikla = odredi_tip(format_tip)
        stavke.append((jedinstveni_link, [puni_naslov, cijena, jedinstveni_link, "", stanje_medija, stanje_omota, tip_artikla]))

    print(f"   ⚡ {url.split('/')[-1]} ({time.time() - t_start:.1f}s) | Ploča: {len(stavke)}", flush=True)
    return True, stavke, len(stavke)


def scrape_roxy():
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

    sesija = kreiraj_sesiju()
    stranice = dohvati_katalog_linkove(sesija)
    if not stranice:
        print("❌ Nije pronađena niti jedna stranica kataloga. Zadržavam staru bazu.", flush=True)
        return

    print(f"📂 Pronađeno {len(stranice)} stranica kataloga. Pokrećem preuzimanje...", flush=True)
    ukupno_neuspjelih = 0

    with ThreadPoolExecutor(max_workers=BROJ_NITI) as executor:
        for ok, stavke, _ in executor.map(obradi_stranicu, stranice):
            if not ok:
                ukupno_neuspjelih += 1
            for link, red in stavke:
                # Zadrži postojeću sliku koju je ranije pronašao discogs_bot
                if not red[3] and link in sve_ploce and len(sve_ploce[link]) >= 4 and sve_ploce[link][3]:
                    red[3] = sve_ploce[link][3]
                sve_ploce[link] = red
                aktivni_linkovi.add(link)

    if ukupno_neuspjelih == 0 and len(aktivni_linkovi) > 100:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        print(f"\n🧹 Sinkronizacija završena! Uklonjeno {pocetni_broj - len(sve_ploce)} rasprodanih artikala.", flush=True)
    else:
        print(f"\n⚠️ Oprez: Zabilježeno {ukupno_neuspjelih} neuspjelih stranica. Preskačem brisanje stare baze.", flush=True)

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            writer.writerows(sve_ploce.values())
        print(f"🎉 RoxY GOTOVO za {time.time() - t_start:.1f}s! U bazi je {len(sve_ploce)} ploča.", flush=True)


if __name__ == "__main__":
    scrape_roxy()
