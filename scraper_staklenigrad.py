import requests
from bs4 import BeautifulSoup
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import os
import time
import re
import urllib3
import html

try:
    from curl_cffi import requests as cffi_requests
    IMA_CURL_CFFI = True
except ImportError:
    IMA_CURL_CFFI = False

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://antikvarijatstaklenigrad.hr"
API_PRODUCTS_URL = f"{SITE_URL}/wp-json/wc/store/v1/products"
API_CATEGORIES_URL = f"{SITE_URL}/wp-json/wc/store/v1/products/categories"
CSV_FILENAME = "scraper_staklenigrad.csv"
BROJ_NITI = 4

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Accept": "application/json, text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": f"{SITE_URL}/",
}


def create_session():
    s = requests.Session()
    s.headers.update(HEADERS)
    return s


def sigurni_get(session, url, params=None, timeout=20, max_pokusaja=3):
    for pokusaj in range(1, max_pokusaja + 1):
        try:
            r = session.get(url, params=params, timeout=timeout)
            if r.status_code == 200:
                return r
            if r.status_code == 429:
                wait = int(r.headers.get("Retry-After", 10 * pokusaj))
                time.sleep(min(wait, 60))
                continue
            if r.status_code == 403 and IMA_CURL_CFFI:
                r_cffi = cffi_requests.get(url, params=params, headers=HEADERS, impersonate="chrome120", timeout=timeout)
                if r_cffi.status_code == 200:
                    return r_cffi
        except Exception:
            pass
        time.sleep(2 * pokusaj)
    return None


def ocisti_url_slike(raw_url):
    if not raw_url:
        return ""
    val = html.unescape(str(raw_url)).strip()
    val = re.sub(r'-\d+x\d+\.(jpg|jpeg|png|webp|gif)$', r'.\1', val, flags=re.IGNORECASE)
    return val.replace(" ", "%20")


def normaliziraj_link(href):
    if not href:
        return ""
    return str(href).strip().split("?")[0].rstrip("/") + "/"


def otkrij_id_kategorije_ploca(session):
    r = sigurni_get(session, API_CATEGORIES_URL, params={"per_page": 100})
    if r is not None:
        try:
            for kat in r.json():
                slug = kat.get("slug", "").lower()
                ime = kat.get("name", "").lower()
                if "gramofonske-ploce" in slug or "gramofonske ploče" in ime:
                    print(f"✅ Pronađena kategorija: {kat.get('name')} (ID: {kat.get('id')}, count: {kat.get('count')})", flush=True)
                    return kat["id"]
        except Exception as e:
            print(f"⚠️ Greška pri čitanju kategorija: {e}", flush=True)
    return 690


def izvuci_oznake_wc(naslov, short_desc="", desc=""):
    oznake = []
    clean = html.unescape(re.sub(r"<[^>]+>", " ", f"{short_desc or ''} {desc or ''}"))
    comb = f"{naslov} {clean}"
    if not re.search(r"\b(knjiga|hardback|paperback|book)\b", naslov, re.I):
        if re.search(r"(?:^|[^0-9a-zA-Z])(?:1st|first|1\.|orig\.?|original)[\s\-/]+press(?:ing)?\b|\bprvo\s+izdanje\b", comb, re.I):
            oznake.append("1st_press")
        if re.search(r"\b(factory\s+sealed|sealed|zape[čc]a[ćc]en[oa]?|tvorni[čc]ki\s+zapak)\b", clean, re.I) and "sealed with a kiss" not in comb.lower():
            oznake.append("sealed")
    return "|".join(oznake)


def izvuci_detaljno_stanje(product_url):
    """
    Ulazi na stranicu pojedinačne ploče kako bi pronašao ocjene.
    Stakleni Grad drži stanje medija pod atributom "Broj stranica" ("Stanje vinila"),
    a stanje omota pod atributom "Uvez" ("Stanje ovitka").
    """
    session = create_session()
    stanje_medija = ""
    stanje_omota = ""

    r = sigurni_get(session, product_url, timeout=15, max_pokusaja=2)
    if r is not None and r.status_code == 200:
        soup = BeautifulSoup(r.text, "lxml")

        red_medij = soup.find("tr", class_=lambda x: x and "attribute_broj-stranica" in x)
        if red_medij:
            val_el = red_medij.find("td", class_="woocommerce-product-attributes-item__value")
            if val_el:
                stanje_medija = val_el.get_text(" ", strip=True)

        red_omot = soup.find("tr", class_=lambda x: x and "attribute_uvez" in x)
        if red_omot:
            val_el = red_omot.find("td", class_="woocommerce-product-attributes-item__value")
            if val_el:
                stanje_omota = val_el.get_text(" ", strip=True)

    def norm_grade(val):
        s = str(val).strip()
        low = s.lower()
        if "near mint" in low:
            return "NM"
        if "very good plus" in low:
            return "VG+"
        if "very good" in low:
            return "VG"
        if low in ("mint", "m"):
            return "M"
        if "novo" in low or "sealed" in low:
            return "Novo"
        return s

    stanje_medija = norm_grade(stanje_medija) if stanje_medija else "VG"
    stanje_omota = norm_grade(stanje_omota) if stanje_omota else "VG"

    return stanje_medija, stanje_omota


def scrape_stakleni_grad():
    t_start = time.time()
    sve_ploce = {}
    aktivni_linkovi = set()

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    row = (row + [""])[:8]
                    norm_k = normaliziraj_link(row[2])
                    row[2] = norm_k
                    sve_ploce[norm_k] = row
        print(f"📦 Učitano {len(sve_ploce)} postojećih zapisa iz {CSV_FILENAME}.", flush=True)

    print("⚡ Pokrećem WooCommerce Store API dohvat za Antikvarijat Stakleni Grad...", flush=True)
    session = create_session()
    kat_id = otkrij_id_kategorije_ploca(session)

    kandidati = []
    page = 1
    ukupno_stranica = 1
    uspjesno_skenirano = False

    while page <= ukupno_stranica:
        r = sigurni_get(
            session,
            API_PRODUCTS_URL,
            params={"category": str(kat_id), "per_page": 100, "page": page},
            timeout=20,
        )
        if r is None:
            print(f"❌ Neuspješno dohvaćanje API stranice {page}. Prekidam.", flush=True)
            return

        if page == 1 and "X-WP-TotalPages" in r.headers:
            ukupno_stranica = max(1, int(r.headers["X-WP-TotalPages"]))
            print(f"📊 API javlja: {r.headers.get('X-WP-Total', '?')} artikala kroz {ukupno_stranica} stranica.", flush=True)

        proizvodi = r.json()
        if not proizvodi:
            uspjesno_skenirano = True
            break

        for p in proizvodi:
            if not p.get("is_in_stock", True):
                continue

            naslov = re.sub(r"\s+", " ", html.unescape(p.get("name", ""))).strip()
            link = normaliziraj_link(p.get("permalink", ""))
            if not naslov or not link:
                continue

            prices = p.get("prices", {})
            raw_price = prices.get("price", "0")
            minor_unit = int(prices.get("currency_minor_unit", 2))
            try:
                val = float(raw_price) / (10 ** minor_unit)
                if val <= 0:
                    continue
                cijena = f"{val:.2f}"
            except Exception:
                continue

            slike = p.get("images", [])
            slika_url = ocisti_url_slike(slike[0].get("src", "")) if slike else ""
            tip_artikla = 'Singl 7"' if any(k in naslov.lower() for k in ['7"', "singl"]) else "LP"
            oznake = izvuci_oznake_wc(naslov, p.get("short_description", ""), p.get("description", ""))

            kandidati.append((link, naslov, cijena, slika_url, tip_artikla, oznake))

        if page >= ukupno_stranica:
            uspjesno_skenirano = True
        page += 1
        time.sleep(0.5)

    if not kandidati:
        print("⚠️ API nije vratio nijednu dostupnu ploču. Zadržavam postojeću bazu.", flush=True)
        return

    print(f"🔎 Provjeravam ocjene stanja za {len(kandidati)} ploča...", flush=True)
    za_dohvat_ocjena = []
    for link, naslov, cijena, slika_url, tip_artikla, oznake in kandidati:
        aktivni_linkovi.add(link)
        if link in sve_ploce and sve_ploce[link][4] and sve_ploce[link][5]:
            medij = "NM" if "near mint" in sve_ploce[link][4].lower() else sve_ploce[link][4]
            omot = "NM" if "near mint" in sve_ploce[link][5].lower() else sve_ploce[link][5]
            stare_oz = sve_ploce[link][7] if len(sve_ploce[link]) >= 8 else ""
            sve_ploce[link] = [naslov, cijena, link, slika_url or sve_ploce[link][3], medij, omot, tip_artikla, oznake or stare_oz]
        else:
            za_dohvat_ocjena.append((link, naslov, cijena, slika_url, tip_artikla, oznake))

    if za_dohvat_ocjena:
        print(f"   📄 Otvaram stranice za {len(za_dohvat_ocjena)} novih ploča radi ocjena...", flush=True)
        with ThreadPoolExecutor(max_workers=BROJ_NITI) as executor:
            future_map = {executor.submit(izvuci_detaljno_stanje, item[0]): item for item in za_dohvat_ocjena}
            for future in as_completed(future_map):
                link, naslov, cijena, slika_url, tip_artikla, oznake = future_map[future]
                medij, omot = future.result()
                sve_ploce[link] = [naslov, cijena, link, slika_url, medij, omot, tip_artikla, oznake]

    if uspjesno_skenirano and len(aktivni_linkovi) >= 5:
        pocetni = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        print(f"🧹 Sinkronizacija završena! Uklonjeno {pocetni - len(sve_ploce)} rasprodanih artikala.", flush=True)

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla", "Oznake"])
            writer.writerows((r + [""])[:8] for r in sve_ploce.values())

        print(f"🎉 GOTOVO za {time.time() - t_start:.1f}s! U bazi je {len(sve_ploce)} ploča u datoteci {CSV_FILENAME}.", flush=True)


if __name__ == "__main__":
    scrape_stakleni_grad()
