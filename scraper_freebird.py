import csv
import html
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin
import cloudscraper
import urllib3
from bs4 import BeautifulSoup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://freebird.hr"
CSV_FILENAME = "freebird_ploce.csv"
BROJ_NITI = 8
LIMIT_PO_STRANICI = 100

ZADANE_VINIL_KATEGORIJE = [
    ("LP", "https://freebird.hr/index.php?route=product/category&path=225_223", "LP"),
    ('7"', "https://freebird.hr/index.php?route=product/category&path=225_233", 'Singl 7"'),
    ('12" SINGLE', "https://freebird.hr/index.php?route=product/category&path=225_301", 'Maxi 12"'),
    ('10"', "https://freebird.hr/index.php?route=product/category&path=225_235", "LP"),
]

_thread_local = threading.local()


def kreiraj_sesiju():
    s = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "desktop": True}
    )
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9",
        "Referer": SITE_URL + "/",
        "Connection": "keep-alive",
    })
    return s


def dohvati_sesiju():
    s = getattr(_thread_local, "session", None)
    if s is None:
        s = kreiraj_sesiju()
        _thread_local.session = s
    return s


def sigurni_get(url, timeout=30):
    for pokusaj in range(1, 5):
        try:
            s = dohvati_sesiju()
            r = s.get(url, timeout=timeout)
            if r.status_code == 200 and len(r.text) > 2000:
                return r.text
            if r.status_code == 429:
                wait = int(float(r.headers.get("Retry-After", 10 * pokusaj) or 10))
                time.sleep(min(wait, 60))
                continue
            time.sleep(1.5 * pokusaj)
            _thread_local.session = kreiraj_sesiju()
        except Exception:
            time.sleep(1.5 * pokusaj)
            _thread_local.session = kreiraj_sesiju()
    return None


def otkrij_vinil_kategorije():
    print("🔎 Automatski otkrivam aktivne vinil kategorije na Free Birdu...", flush=True)
    html_tekst = sigurni_get(SITE_URL)
    if not html_tekst:
        return ZADANE_VINIL_KATEGORIJE
    soup = BeautifulSoup(html_tekst, "html.parser")
    otkrivene = []
    vidjeni_pathovi = set()
    for a in soup.select('a[href*="route=product/category"]'):
        href = html.unescape(a.get("href", "")).strip()
        tekst = " ".join(a.get_text(" ", strip=True).split())
        m_path = re.search(r"path=(225_\d+)", href)
        if not m_path:
            continue
        path_val = m_path.group(1)
        if path_val in vidjeni_pathovi:
            continue
        m_broj = re.search(r"\s+(\d+)$", tekst)
        if m_broj:
            if int(m_broj.group(1)) == 0:
                continue
            cisti_naziv = tekst[:m_broj.start()].strip()
        else:
            cisti_naziv = tekst
        vidjeni_pathovi.add(path_val)
        cisti_url = f"{SITE_URL}/index.php?route=product/category&path={path_val}"
        up = cisti_naziv.upper()
        if any(o in up for o in ['7"', "EP"]):
            tip = 'Singl 7"'
        elif '12"' in up and "SINGLE" in up:
            tip = 'Maxi 12"'
        else:
            tip = "LP"
        otkrivene.append((cisti_naziv, cisti_url, tip))
    return otkrivene if otkrivene else ZADANE_VINIL_KATEGORIJE


def normaliziraj_link_proizvoda(href):
    puni = urljoin(SITE_URL, html.unescape(str(href)).strip())
    m_id = re.search(r"product_id=(\d+)", puni)
    if m_id:
        return f"{SITE_URL}/index.php?route=product/product&product_id={m_id.group(1)}"
    return puni.split("&limit=")[0].split("&page=")[0].rstrip("/")


def normaliziraj_ocjenu(raw_g):
    g = raw_g.strip().upper()
    if g == "SEALED":
        return "Novo"
    if g == "MINT":
        return "M"
    if g == "M-":
        return "NM"
    return g


def izvuci_oznake_iz_opisa(naslov, opis_tekst):
    oznake = []
    comb = f"{naslov} {opis_tekst or ''}"
    if not re.search(r"\b(knjiga|hardback|paperback|book)\b", naslov, re.I):
        if re.search(r"(?:^|[^0-9a-zA-Z])(?:1st|first|1\.|orig\.?|original)[\s\-/]+press(?:ing)?\b|\bprvo\s+izdanje\b|\b1\.\s*izdanje\b", comb, re.I):
            oznake.append("1st_press")
        if re.search(r"(?:Condition(?:\s+\w+)?|Remark)\s*:\s*[^|]*\bSEALED\b|\b(factory\s+sealed|tvorni[čc]ki\s+zapak|zape[čc]a[ćc]en[oa]?)\b", opis_tekst or "", re.I):
            if "sealed with a kiss" not in comb.lower():
                oznake.append("sealed")
    m_ed = re.search(r"Edition:\s*(.+?)(?=(?:Genre:|Style:|Remark:|Condition|$))", opis_tekst or "", re.I)
    if m_ed:
        ed = re.sub(r"\s+", " ", m_ed.group(1)).strip(" -–|,;.")
        if ed and len(ed) <= 75:
            oznake.append(ed.replace("|", "/"))
    return "|".join(oznake)


def izvuci_stanja_iz_opisa(opis_tekst):
    medij = "VG+"
    omot = "VG+"
    if not opis_tekst:
        return medij, omot

    grade_pat = r'(SEALED|MINT|NM|M-|EX\+|EX-|EX|VG\+|VG-|VG|G\+|G-|G|F|P)'

    m_rec = re.search(rf'Condition records:\s*{grade_pat}', opis_tekst, re.I)
    if m_rec:
        medij = normaliziraj_ocjenu(m_rec.group(1))

    m_slv = re.search(rf'Condition sleeve:\s*{grade_pat}', opis_tekst, re.I)
    if m_slv:
        omot = normaliziraj_ocjenu(m_slv.group(1))

    if not m_rec and not m_slv:
        m_gen = re.search(rf'Condition:\s*{grade_pat}', opis_tekst, re.I)
        if m_gen:
            g = normaliziraj_ocjenu(m_gen.group(1))
            medij = g
            omot = g

    return medij, omot


def parsiraj_stranicu_kataloga(html_tekst, zadani_tip):
    soup = BeautifulSoup(html_tekst, "html.parser")
    stavke = []
    kartice = soup.select("div.product-thumb")
    vidjeni = set()

    for k in kartice:
        if "out-of-stock" in " ".join(k.get("class", [])).lower() or not k.select_one("a.btn-cart"):
            continue
        a_name = k.select_one("div.name a[href]") or k.select_one("a.product-img[href]")
        if not a_name:
            continue
        link = normaliziraj_link_proizvoda(a_name.get("href", ""))
        if not link or link in vidjeni:
            continue

        naslov = re.sub(r"\s+", " ", html.unescape(a_name.get_text(" ", strip=True))).strip()
        if not naslov:
            continue

        el_cijena = k.select_one("span.price-new, span.price-normal, div.price")
        if not el_cijena:
            continue
        cijena_tekst = el_cijena.get_text(" ", strip=True).split("Ex Tax")[0].replace(",", ".")
        m_cijena = re.search(r"(\d+(?:\.\d{1,2})?)", cijena_tekst)
        if not m_cijena or float(m_cijena.group(1)) <= 0:
            continue
        cijena = f"{float(m_cijena.group(1)):.2f}"

        img_el = k.select_one("img")
        slika_url = urljoin(SITE_URL, img_el.get("src", "").strip()) if img_el and img_el.get("src") else ""

        opis_el = k.select_one("div.description")
        opis_tekst = html.unescape(opis_el.get_text(" ", strip=True)) if opis_el else ""
        stanje_medija, stanje_omota = izvuci_stanja_iz_opisa(opis_tekst)
        oznake = izvuci_oznake_iz_opisa(naslov, opis_tekst)

        vidjeni.add(link)
        red = [naslov, cijena, link, slika_url, stanje_medija, stanje_omota, zadani_tip, oznake]
        stavke.append((link, red))

    max_str = 1
    for a in soup.select("ul.pagination a[href]"):
        m_p = re.search(r"[?&]page=(\d+)", a["href"])
        if m_p and int(m_p.group(1)) > max_str:
            max_str = int(m_p.group(1))

    return stavke, len(kartice), max_str


def obradi_stranicu_zadatka(kat_url, page, zadani_tip):
    url = f"{kat_url}&limit={LIMIT_PO_STRANICI}{'&page=' + str(page) if page > 1 else ''}"
    html_tekst = sigurni_get(url)
    if not html_tekst:
        return page, False, [], 0, 1
    stavke, br_kartica, max_str = parsiraj_stranicu_kataloga(html_tekst, zadani_tip)
    return page, True, stavke, br_kartica, max_str


def scrape_freebird():
    t_start = time.time()
    sve_ploce = {}
    aktivni_linkovi = set()
    neuspjelih_stranica = 0

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    row = (row + [""])[:8]
                    sve_ploce[normaliziraj_link_proizvoda(row[2])] = row
        print(f"📦 Učitano {len(sve_ploce)} postojećih zapisa.", flush=True)

    kategorije = otkrij_vinil_kategorije()
    print(f"🚀 Pokrećem Free Bird paralelni sweep ({BROJ_NITI} niti, {len(kategorije)} kategorija)...", flush=True)

    with ThreadPoolExecutor(max_workers=BROJ_NITI) as executor:
        for naziv_kat, kat_url, tip_artikla in kategorije:
            print(f"\n📂 Kategorija: '{naziv_kat}' ({tip_artikla})", flush=True)
            _, ok1, stavke1, _, max_pages = obradi_stranicu_zadatka(kat_url, 1, tip_artikla)
            if not ok1:
                neuspjelih_stranica += 1
                print(f"   ⚠️ Stranica 1 nije uspjela za '{naziv_kat}'.", flush=True)
                continue

            for link, red in stavke1:
                if len(red) >= 8 and not red[7] and link in sve_ploce and len(sve_ploce[link]) >= 8 and sve_ploce[link][7]:
                    red[7] = sve_ploce[link][7]
                sve_ploce[link] = red
                aktivni_linkovi.add(link)

            print(f"   📊 Stranica: {max_pages} | Str. 1: +{len(stavke1)}", flush=True)

            if max_pages > 1:
                futs = [executor.submit(obradi_stranicu_zadatka, kat_url, p, tip_artikla) for p in range(2, max_pages + 1)]
                gotovo = 1
                for fut in as_completed(futs):
                    page, ok, stavke, _, _ = fut.result()
                    gotovo += 1
                    if not ok:
                        neuspjelih_stranica += 1
                        continue
                    for link, red in stavke:
                        if len(red) >= 8 and not red[7] and link in sve_ploce and len(sve_ploce[link]) >= 8 and sve_ploce[link][7]:
                            red[7] = sve_ploce[link][7]
                        sve_ploce[link] = red
                        aktivni_linkovi.add(link)
                    if gotovo % 25 == 0 or gotovo == max_pages:
                        print(f"   ⚡ '{naziv_kat}': {gotovo}/{max_pages} str. | Aktivnih: {len(aktivni_linkovi)}", flush=True)

    if neuspjelih_stranica == 0 and len(aktivni_linkovi) > 1000:
        pocetni = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        print(f"\n🧹 Sinkronizacija završena! Uklonjeno {pocetni - len(sve_ploce)} rasprodanih ploča.", flush=True)
    else:
        print(f"\n⚠️ Oprez: Neuspjelih stranica: {neuspjelih_stranica}, aktivnih: {len(aktivni_linkovi)}. Zadržavam staru bazu bez brisanja.", flush=True)

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla", "Oznake"])
            writer.writerows((r + [""])[:8] for r in sve_ploce.values())
        print(f"🎉 Free Bird GOTOVO za {time.time() - t_start:.1f}s! U bazi je {len(sve_ploce)} ploča.", flush=True)


if __name__ == "__main__":
    scrape_freebird()
