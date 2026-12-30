import csv
import html
import os
import re
import time
import cloudscraper
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://sareni-ducan.hr"
CSV_FILENAME = "sareni_ploce.csv"
API_PRODUCTS_URL = f"{SITE_URL}/wp-json/wc/store/v1/products"
API_CATEGORIES_URL = f"{SITE_URL}/wp-json/wc/store/v1/products/categories"


def kreiraj_sesiju():
    s = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "windows", "desktop": True}
    )
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
        "Connection": "keep-alive",
    })
    return s


def sigurni_get(sesija, url, params=None, max_pokusaja=5, timeout=25):
    for pokusaj in range(1, max_pokusaja + 1):
        try:
            r = sesija.get(url, params=params, timeout=timeout)
            if r.status_code in (200, 400):
                return r
            if r.status_code == 429:
                ra = r.headers.get("Retry-After", "")
                wait = int(float(ra)) if ra and ra.replace(".", "", 1).isdigit() else min(15 * pokusaj, 60)
                time.sleep(wait)
                continue
            time.sleep(3 * pokusaj)
        except Exception:
            time.sleep(3 * pokusaj)
    return None


def ocisti_naziv(sirovi_naslov):
    cisti = html.unescape(sirovi_naslov)
    cisti = cisti.replace("–", "-").replace("—", "-")
    return " ".join(cisti.split()).strip()


def je_nevinil(naslov):
    n = naslov.lower()
    if re.search(r"\b(lp|2lp|3lp|vinyl|vinil|ep)\s*\+\s*(cd|dvd|blu-?ray)\b", n):
        return False
    if re.search(r"\b(cd|2cd|3cd|dvd|blu-?ray|knjiga|strip|majica|t-shirt|kalendar)\b", n):
        if not re.search(r"\b(lp|2lp|3lp|vinyl|vinil|ac/dc|lcd soundsystem)\b", n):
            return True
    return False


def odredi_tip_artikla(naziv, opisi=""):
    kombinirano = (naziv + " " + opisi).upper()
    if any(oznaka in kombinirano for oznaka in [' 7"', " 7''", " 7″", " SINGLE "]):
        return 'Singl 7"'
    return "LP"


def otkrij_vinil_kategorije(sesija):
    print("🔎 Pretražujem API za kategorije gramofonskih ploča na Šarenom Dućanu...", flush=True)
    vinil_kategorije = {}
    r = sigurni_get(sesija, API_CATEGORIES_URL, params={"per_page": 100})
    if r is not None and r.status_code == 200:
        try:
            for kat in r.json():
                ime = kat.get("name", "")
                slug = kat.get("slug", "").lower()
                if "ploč" in ime.lower() or "ploce" in slug:
                    vinil_kategorije[kat["id"]] = ime
                    print(f"  ✅ Pronađena kategorija: {ime} (ID: {kat['id']})", flush=True)
        except Exception as e:
            print(f"⚠️ Greška pri API dohvatu kategorija: {e}", flush=True)
    return vinil_kategorije


def izvuci_autora_i_stanje(atributi):
    # Jedinstvena logika Šarenog Dućana: pa_autor + pa_grading
    autor = ""
    stanje_medija = ""
    stanje_omota = ""

    for attr in (atributi or []):
        tax = attr.get("taxonomy", "")
        ime = attr.get("name", "").lower()
        terms = attr.get("terms") or []
        if not terms:
            continue

        vrijednost = html.unescape(terms[0].get("name", "")).strip()
        if tax == "pa_autor" or ime in ("autor", "izvođač"):
            autor = vrijednost

        if tax == "pa_grading" or ime in ("stanje", "očuvanost"):
            v_up = vrijednost.upper()
            if v_up in ("NOVO", "SEALED", "NEW"):
                stanje_medija, stanje_omota = "Novo", "Novo"
            else:
                dijelovi = v_up.split("/")
                clean = {"M-": "NM", "MINT": "M", "SEALED": "Novo"}
                stanje_medija = clean.get(dijelovi[0].strip(), dijelovi[0].strip())
                raw_o = dijelovi[1].strip() if len(dijelovi) > 1 else stanje_medija
                stanje_omota = clean.get(raw_o, raw_o)

    return autor, stanje_medija, stanje_omota


def izvuci_oznake_sareni(naslov, opis, atributi):
    oznake = []
    clean_opis = re.sub(r"<[^>]+>", " ", opis or "")
    comb = f"{naslov} {clean_opis}"
    if not re.search(r"\b(knjiga|hardback|paperback|book)\b", naslov, re.I):
        if re.search(r"(?:^|[^0-9a-zA-Z])(?:1st|first|1\.|orig\.?|original)[\s\-/]+press(?:ing)?\b|\bprvo\s+izdanje\b", comb, re.I):
            oznake.append("1st_press")
    is_sealed = False
    for attr in (atributi or []):
        for t in (attr.get("terms") or []):
            if (t.get("name") or "").strip().upper() in ("SEALED", "SS"):
                is_sealed = True
    if not is_sealed and re.search(r"\b(factory\s+sealed|sealed|zape[čc]a[ćc]en[oa]?|tvorni[čc]ki\s+zapak)\b", clean_opis, re.I) and "sealed with a kiss" not in comb.lower():
        is_sealed = True
    if is_sealed:
        oznake.append("sealed")
    return "|".join(oznake)


def odredi_stanje_iz_teksta(naziv, opis, kat_ime):
    if "naša izdanja" in kat_ime.lower():
        return "Novo", "Novo"
    kombinirano = (naziv + " " + opis).lower()
    if any(x in kombinirano for x in ["rabljeno", "polovno", "second hand"]):
        return "Rabljeno", "Rabljeno"
    if re.search(r"\b(vg\+|vg|nm|ex|mint|m-|g\+)\b", kombinirano):
        return "Rabljeno", "Rabljeno"
    return "Novo", "Novo"


def scrape_sareni():
    t_start = time.time()
    sve_ploce = {}
    aktivni_linkovi = set()
    greske = 0

    if os.path.exists(CSV_FILENAME):
        with open(CSV_FILENAME, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 7:
                    sve_ploce[row[2]] = (row + [""])[:8]
        print(f"📦 Učitano {len(sve_ploce)} postojećih zapisa iz {CSV_FILENAME}.", flush=True)

    sesija = kreiraj_sesiju()
    kategorije_mapa = otkrij_vinil_kategorije(sesija)
    if not kategorije_mapa:
        print("❌ Nisam uspio detektirati vinil kategorije — zadržavam staru bazu.", flush=True)
        return

    print("🚀 Pokrećem WooCommerce API dohvat (Šareni Dućan)...", flush=True)

    for kat_id, kat_ime in kategorije_mapa.items():
        ukupno_stranica = 1
        trenutna_stranica = 1

        while trenutna_stranica <= ukupno_stranica:
            r = sigurni_get(sesija, API_PRODUCTS_URL, params={"per_page": 100, "page": trenutna_stranica, "category": str(kat_id)})
            if r is None:
                greske += 1
                break
            if r.status_code == 400:
                break

            if trenutna_stranica == 1 and "X-WP-TotalPages" in r.headers:
                ukupno_stranica = max(1, int(r.headers["X-WP-TotalPages"]))
                print(f"📂 KATEGORIJA: {kat_ime} -> {r.headers.get('X-WP-Total', '?')} artikala kroz {ukupno_stranica} str.", flush=True)

            proizvodi = r.json()
            if not proizvodi:
                break

            for p in proizvodi:
                if not p.get("is_purchasable", True) or not p.get("is_in_stock", True):
                    continue

                cijene_blok = p.get("prices") or {}
                raw_cijena = cijene_blok.get("price") or cijene_blok.get("sale_price") or cijene_blok.get("regular_price") or "0"
                mu_raw = cijene_blok.get("currency_minor_unit")
                minor_unit = int(mu_raw) if mu_raw is not None else 2
                try:
                    val = float(raw_cijena) / (10 ** minor_unit)
                    if val <= 0:
                        continue
                    cijena = f"{val:.2f}"
                except Exception:
                    continue

                link = (p.get("permalink") or "").strip()
                sirovi_naslov = ocisti_naziv(p.get("name", ""))
                if not link or not sirovi_naslov or je_nevinil(sirovi_naslov):
                    continue

                opis = html.unescape(p.get("short_description", "") + " " + p.get("description", ""))
                slike = p.get("images") or []
                slika_url = slike[0].get("src", "") if slike and isinstance(slike, list) else ""
                if not slika_url and link in sve_ploce and len(sve_ploce[link]) >= 4:
                    slika_url = sve_ploce[link][3]

                autor, stanje_m_attr, stanje_o_attr = izvuci_autora_i_stanje(p.get("attributes", []))
                puni_naslov = f"{autor} - {sirovi_naslov}" if autor else sirovi_naslov
                tip_artikla = odredi_tip_artikla(sirovi_naslov, opis)

                if stanje_m_attr:
                    stanje_medija, stanje_omota = stanje_m_attr, stanje_o_attr
                else:
                    stanje_medija, stanje_omota = odredi_stanje_iz_teksta(sirovi_naslov, opis, kat_ime)

                oznake = izvuci_oznake_sareni(puni_naslov, opis, p.get("attributes", []))
                sve_ploce[link] = [puni_naslov, cijena, link, slika_url, stanje_medija, stanje_omota, tip_artikla, oznake]
                aktivni_linkovi.add(link)

            trenutna_stranica += 1
            time.sleep(0.4)

    if greske == 0 and len(aktivni_linkovi) > 20:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        print(f"🧹 Očišćeno {pocetni_broj - len(sve_ploce)} rasprodanih artikala.", flush=True)
    else:
        print(f"⚠️ Oprez: Greške={greske}, aktivnih={len(aktivni_linkovi)}. Preskačem brisanje.", flush=True)

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla", "Oznake"])
            writer.writerows((r + [""])[:8] for r in sve_ploce.values())
        print(f"🎉 Šareni Dućan GOTOVO za {time.time() - t_start:.1f}s! Ukupno {len(sve_ploce)} ploča.", flush=True)


if __name__ == "__main__":
    scrape_sareni()
