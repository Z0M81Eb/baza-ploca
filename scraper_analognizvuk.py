import cloudscraper
from requests.adapters import HTTPAdapter
from urllib3.util.ssl_ import create_urllib3_context
from bs4 import BeautifulSoup
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin
import urllib3
import threading
import csv
import os
import re
import time
import html

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://analogni-zvuk.hr"
BASE_CATEGORY_URL = "https://analogni-zvuk.hr/product-category/gramofonske-ploce/"
CSV_FILENAME = "analognizvuk_ploce.csv"
BROJ_NITI = 5

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://analogni-zvuk.hr/",
}

_thread_local = threading.local()


class LegacyTlsAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        ctx = create_urllib3_context()
        try:
            ctx.set_ciphers("DEFAULT@SECLEVEL=1")
        except Exception:
            pass
        kwargs["ssl_context"] = ctx
        return super(LegacyTlsAdapter, self).init_poolmanager(*args, **kwargs)


def kreiraj_sesiju():
    s = cloudscraper.create_scraper()
    s.mount("https://", LegacyTlsAdapter())
    return s


def dohvati_sesiju():
    s = getattr(_thread_local, "session", None)
    if s is None:
        s = kreiraj_sesiju()
        _thread_local.session = s
    return s


def dohvati_url(url, timeout=25, max_pokusaja=4):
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
        except Exception:
            _thread_local.session = kreiraj_sesiju()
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
    if val.startswith("//"):
        val = "https:" + val
    elif val.startswith("/"):
        val = urljoin(SITE_URL, val)
    if not val.startswith("http"):
        return ""
    val = re.sub(r"-\d+x\d+\.(jpg|jpeg|png|webp|gif)$", r".\1", val, flags=re.IGNORECASE)
    return val.replace(" ", "%20")


def izvuci_najbolju_sliku(img_el):
    if not img_el:
        return ""
    srcset = html.unescape(img_el.get("data-srcset", "") or img_el.get("srcset", "")).strip()
    if srcset:
        kandidati = []
        for dio in srcset.split(","):
            dijelovi = dio.strip().split()
            if dijelovi:
                url_s = ocisti_url_slike(dijelovi[0])
                sirina = 0
                if len(dijelovi) > 1 and dijelovi[1].endswith("w") and dijelovi[1][:-1].isdigit():
                    sirina = int(dijelovi[1][:-1])
                if url_s and "placeholder" not in url_s.lower():
                    kandidati.append((sirina, url_s))
        if kandidati:
            kandidati.sort(key=lambda x: x[0])
            return kandidati[-1][1]

    for attr in ["data-lazy-src", "data-src", "src"]:
        val = ocisti_url_slike(img_el.get(attr, ""))
        if val and "placeholder" not in val.lower():
            return val
    return ""


def izvuci_cijenu(kartica):
    price_el = kartica.select_one("span.price, .price-wrapper .price")
    if not price_el:
        return "0.00"

    # Preferiraj akcijsku cijenu (<ins>), inače prvu ne-precrtanu cijenu (ignoriramo <del> i 30-dnevnu baznu cijenu)
    ins_el = price_el.select_one("ins .woocommerce-Price-amount, ins bdi")
    if ins_el:
        tekst = ins_el.get_text(" ", strip=True)
    else:
        amounts = [
            el.get_text(" ", strip=True)
            for el in price_el.select(".woocommerce-Price-amount, bdi")
            if not el.find_parent("del")
        ]
        tekst = amounts[0] if amounts else price_el.get_text(" ", strip=True)

    tekst = tekst.replace("\xa0", " ").replace(".", "").replace(",", ".")
    m = re.search(r"(\d{1,4}\.\d{2})", tekst)
    if m:
        try:
            val = float(m.group(1))
            if val > 0:
                return f"{val:.2f}"
        except Exception:
            pass
    return "0.00"


def standardiziraj_ocjenu(sirovo):
    if not sirovo:
        return ""
    s = str(sirovo).strip().upper()

    if s in ["RABLJENO", "USED", "SECOND HAND", "VINIL", "LP"]:
        return ""
    if "NOVO" in s or "SEALED" in s or "UNPLAYED" in s:
        return "Novo"
    if "NEAR MINT" in s:
        return "NM"
    if "VERY GOOD PLUS" in s:
        return "VG+"
    if "VERY GOOD" in s:
        return "VG"
    if "EXCELLENT" in s:
        return "EX"

    m = re.search(r"(?<![A-Z])(NM|M-|M|EX\+|EX-|EX|VG\+|VG-|VG|G\+|G-|G|F|P)(?![A-Z0-9])", s)
    if m:
        ocjena = m.group(1)
        return "NM" if ocjena == "M-" else ocjena

    if "MINT" in s:
        return "M"
    return ""


def izvuci_ocjene_iz_teksta(sirovi_html_ili_tekst):
    if not sirovi_html_ili_tekst:
        return "", ""

    cisti_tekst = BeautifulSoup(str(sirovi_html_ili_tekst), "lxml").get_text(" ", strip=True)
    medij = ""
    omot = ""

    # 1. Eksplicitne oznake "Stanje ploče: VG+ Stanje omota: VG+"
    m_ploca = re.search(
        r"Stanje\s+plo[čc][ae]\s*:?\s*(NM|M-|M|EX\+|EX-|EX|VG\+|VG-|VG|G\+|G-|G|Novo|New|Sealed)(?![A-Za-z0-9])",
        cisti_tekst,
        re.I,
    )
    if m_ploca:
        medij = standardiziraj_ocjenu(m_ploca.group(1))

    m_omot = re.search(
        r"Stanje\s+omota\s*:?\s*(NM|M-|M|EX\+|EX-|EX|VG\+|VG-|VG|G\+|G-|G|Novo|New|Sealed)(?![A-Za-z0-9])",
        cisti_tekst,
        re.I,
    )
    if m_omot:
        omot = standardiziraj_ocjenu(m_omot.group(1))

    # 2. Skraćeni format "Ploča: VG+, Omot: VG"
    if not medij:
        m_k_ploca = re.search(
            r"plo[čc][ae]\s*:?\s*(NM|M-|M|EX\+|EX-|EX|VG\+|VG-|VG|G\+|G-|G|Novo)(?![A-Za-z0-9])",
            cisti_tekst,
            re.I,
        )
        if m_k_ploca:
            medij = standardiziraj_ocjenu(m_k_ploca.group(1))

    if not omot:
        m_k_omot = re.search(
            r"omot[a]?\s*:?\s*(NM|M-|M|EX\+|EX-|EX|VG\+|VG-|VG|G\+|G-|G|Novo)(?![A-Za-z0-9])",
            cisti_tekst,
            re.I,
        )
        if m_k_omot:
            omot = standardiziraj_ocjenu(m_k_omot.group(1))

    # 3. Kosa crta format (npr. "LP VG+/VG+ 2013. Season Of Mist")
    if not medij or not omot:
        m_slash = re.search(
            r"(?<![A-Za-z])(NM|M-|M|EX\+|EX-|EX|VG\+|VG-|VG|G\+|G-|G|F|P)\s*/\s*(NM|M-|M|EX\+|EX-|EX|VG\+|VG-|VG|G\+|G-|G|F|P)(?![A-Za-z0-9])",
            cisti_tekst,
        )
        if m_slash:
            if not medij:
                medij = standardiziraj_ocjenu(m_slash.group(1))
            if not omot:
                omot = standardiziraj_ocjenu(m_slash.group(2))

    # 4. Nove ploče
    if not medij and re.search(r"\b(nova ploča|tvornički zapakirano|sealed|unplayed)\b", cisti_tekst, re.I):
        medij = "Novo"
        omot = "Novo"

    return medij, omot


def izvuci_oznake_analogni(naslov, opis_tekst=""):
    oznake = []
    comb = f"{naslov} {opis_tekst or ''}"
    if not re.search(r"\b(knjiga|hardback|paperback|book)\b", naslov, re.I):
        if re.search(r"(?:^|[^0-9a-zA-Z])(?:1st|first|1\.|orig\.?|original)[\s\-/]+press(?:ing)?\b|\bprvo\s+izdanje\b", comb, re.I):
            oznake.append("1st_press")
        if re.search(r"\b(factory\s+sealed|sealed|tvorni[čc]ki\s+zapak|zape[čc]a[ćc]en[oa]?)\b", opis_tekst or "", re.I) and "sealed with a kiss" not in comb.lower():
            oznake.append("sealed")
    # Analogni Zvuk u naslovu često ima "(Label, 1973.)"
    m_meta = re.search(r"\(([^()]{2,45},\s*(?:19[5-9]\d|20[0-2]\d)\.?)\)", naslov)
    if m_meta:
        oznake.append(m_meta.group(1).strip(" .").replace("|", "/"))
    return "|".join(oznake)


def izvuci_stanje_i_sliku_iz_htmla(product_url, naslov=""):
    img_url = ""
    medij = ""
    omot = ""
    oznake = izvuci_oznake_analogni(naslov, "")

    r = dohvati_url(product_url, timeout=20, max_pokusaja=3)
    if not r or r.status_code != 200:
        return img_url, "VG+", "VG+", oznake

    try:
        soup = BeautifulSoup(r.text, "lxml")

        og = soup.find("meta", property="og:image") or soup.find("meta", attrs={"name": "twitter:image"})
        if og and og.get("content"):
            img_url = ocisti_url_slike(og["content"])

        opis_panel = soup.select_one(".woocommerce-Tabs-panel--description, .product-short-description, .summary")
        if opis_panel:
            opis_txt = opis_panel.get_text(" ", strip=True)
            medij, omot = izvuci_ocjene_iz_teksta(opis_txt)
            oznake = izvuci_oznake_analogni(naslov, opis_txt)

        if not medij or not omot:
            m2, o2 = izvuci_ocjene_iz_teksta(soup.get_text(" ", strip=True))
            if not medij:
                medij = m2
            if not omot:
                omot = o2
    except Exception:
        pass

    if not medij:
        medij = "VG+"
    if not omot:
        omot = medij if medij == "Novo" else "VG+"

    return img_url, medij, omot, oznake


def parsiraj_stranicu_kataloga(html_tekst):
    soup = BeautifulSoup(html_tekst, "lxml")
    stavke = []
    kartice = soup.select("div.product, li.product")
    vidjeni = set()

    for k in kartice:
        klase = [c.lower() for c in (k.get("class") or [])]
        if "outofstock" in klase or ("instock" not in klase and "purchasable" not in klase):
            continue

        a_link = k.select_one('.name a[href], a[href*="/proizvod/"]')
        if not a_link or not a_link.get("href"):
            continue

        link = normaliziraj_link_proizvoda(a_link["href"])
        if not link or link in vidjeni:
            continue

        title_el = k.select_one(".woocommerce-loop-product__title, .name a, h2, h3")
        naslov = re.sub(r"\s+", " ", html.unescape(title_el.get_text(" ", strip=True))).strip() if title_el else ""
        if not naslov:
            continue

        cijena = izvuci_cijenu(k)
        if cijena == "0.00":
            continue

        img_url = izvuci_najbolju_sliku(k.select_one("img"))

        tip_artikla = "LP"
        if "product_cat-7" in klase or any(s in naslov.lower() for s in ['7"', "singl"]):
            tip_artikla = 'Singl 7"'

        vidjeni.add(link)
        stavke.append((link, naslov, cijena, img_url, tip_artikla))

    max_str = 1
    for el in soup.select(".page-numbers a, a.page-number, span.page-number"):
        t = el.get_text(strip=True)
        if t.isdigit():
            max_str = max(max_str, int(t))
        href = el.get("href", "") if el.name == "a" else ""
        m = re.search(r"/page/(\d+)/?", href)
        if m:
            max_str = max(max_str, int(m.group(1)))

    return stavke, len(kartice), max_str


def obradi_stranicu_kataloga(page):
    url = BASE_CATEGORY_URL if page == 1 else f"{BASE_CATEGORY_URL}page/{page}/"
    r = dohvati_url(url, timeout=25)
    if r is None:
        return page, False, [], 0, 1
    if r.status_code == 404:
        return page, True, [], 0, 1
    stavke, br_kartica, max_str = parsiraj_stranicu_kataloga(r.text)
    return page, True, stavke, br_kartica, max_str


def dopuni_ocjenu_stavke(stavka):
    link, naslov, cijena, img_url, tip_artikla = stavka
    deep_img, medij, omot, oznake = izvuci_stanje_i_sliku_iz_htmla(link, naslov)
    final_img = img_url or deep_img
    return link, [naslov, cijena, link, final_img, medij, omot, tip_artikla, oznake]


def scrape_analogni():
    t_start = time.time()
    print("🚀 ANALOGNI ZVUK: Pokrećem HTML katalog skeniranje + pametno keširanje ocjena...", flush=True)
    sve_ploce = {}
    vidjeni_linkovi = set()

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    row = (row + [""])[:8]
                    norm_k = normaliziraj_link_proizvoda(row[2])
                    row[2] = norm_k
                    sve_ploce[norm_k] = row
        print(f"📦 Učitano {len(sve_ploce)} postojećih ploča iz baze.", flush=True)

    _, ok1, stavke1, br_kartica1, max_pages = obradi_stranicu_kataloga(1)
    if not ok1 or br_kartica1 == 0:
        print("❌ Neuspješno dohvaćanje 1. stranice kataloga. Prekidam bez izmjene baze.", flush=True)
        return

    print(f"✅ Stranica 1/{max_pages}: pronađeno {len(stavke1)} dostupnih ploča.", flush=True)
    svi_kandidati = list(stavke1)
    neuspjelih_stranica = 0

    with ThreadPoolExecutor(max_workers=BROJ_NITI) as executor:
        if max_pages > 1:
            for i in range(2, max_pages + 1, BROJ_NITI * 2):
                blok = list(range(i, min(i + BROJ_NITI * 2, max_pages + 1)))
                t_b = time.time()
                rezultati = list(executor.map(obradi_stranicu_kataloga, blok))
                dodano_b = 0
                for page, ok, stavke, _, _ in rezultati:
                    if not ok:
                        neuspjelih_stranica += 1
                        continue
                    svi_kandidati.extend(stavke)
                    dodano_b += len(stavke)
                print(
                    f"   ⚡ Stranice {blok[0]:03d}-{blok[-1]:03d}/{max_pages} ({time.time() - t_b:.1f}s): "
                    f"+{dodano_b} dostupnih | Ukupno: {len(svi_kandidati)}",
                    flush=True,
                )

        # Za postojeće ploče zadržavamo već provjerene ocjene; otvaramo proizvod samo za nove ili nepotpune
        za_dubinsku_provjeru = []
        for link, naslov, cijena, img_url, tip_artikla in svi_kandidati:
            vidjeni_linkovi.add(link)
            stari = sve_ploce.get(link)
            if stari and len(stari) >= 7 and stari[4] and stari[5] and (img_url or stari[3]):
                stare_oz = stari[7] if len(stari) >= 8 and stari[7] else izvuci_oznake_analogni(naslov, "")
                sve_ploce[link] = [naslov, cijena, link, img_url or stari[3], stari[4], stari[5], tip_artikla, stare_oz]
            else:
                za_dubinsku_provjeru.append((link, naslov, cijena, img_url, tip_artikla))

        if za_dubinsku_provjeru:
            print(f"\n🔎 Izvlačim ocjene (VG+/VG/NM) za {len(za_dubinsku_provjeru)} novih/neocijenjenih ploča...", flush=True)
            for idx, (link, red) in enumerate(executor.map(dopuni_ocjenu_stavke, za_dubinsku_provjeru), 1):
                sve_ploce[link] = red
                if idx % 50 == 0 or idx == len(za_dubinsku_provjeru):
                    print(f"   ⚡ Ocijenjeno {idx}/{len(za_dubinsku_provjeru)} (Zadnja: {red[4]}/{red[5]})", flush=True)

    if neuspjelih_stranica == 0 and len(vidjeni_linkovi) > 100:
        pocetni = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in vidjeni_linkovi}
        print(f"\n🧹 Sinkronizacija prodanih ploča završena (Obrisano: {pocetni - len(sve_ploce)}).", flush=True)
    else:
        print(f"\n⚠️ Zabilježeno {neuspjelih_stranica} neuspjelih stranica — zadržavam postojeće zapise radi sigurnosti.", flush=True)

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla", "Oznake"])
            writer.writerows((r + [""])[:8] for r in sve_ploce.values())
        print(f"🎉 Gotovo za {time.time() - t_start:.1f}s! Ukupno u CSV-u: {len(sve_ploce)} ploča s čistim ocjenama.", flush=True)


if __name__ == "__main__":
    scrape_analogni()
