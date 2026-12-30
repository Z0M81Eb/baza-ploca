import csv
import html
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests
from requests.adapters import HTTPAdapter
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

SITE_URL = "https://backstagerecords-zagreb.com"
CSV_FILENAME = "backstage_ploce.csv"
API_PRODUCTS_URL = f"{SITE_URL}/wp-json/wc/store/v1/products"
API_CATEGORIES_URL = f"{SITE_URL}/wp-json/wc/store/v1/products/categories"
BROJ_NITI = 3


def kreiraj_sesiju():
    s = requests.Session()
    adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8)
    s.mount("https://", adapter)
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
        "Connection": "keep-alive",
    })
    return s


def sigurni_get(sesija, url, params=None, max_pokusaja=5, timeout=40):
    last_err = ""
    for pokusaj in range(1, max_pokusaja + 1):
        try:
            r = sesija.get(url, params=params, timeout=timeout)
            if r.status_code in (200, 400):
                return r
            last_err = f"HTTP {r.status_code}"
            if r.status_code == 429:
                ra = r.headers.get("Retry-After", "")
                wait = int(float(ra)) if ra and ra.replace(".", "", 1).isdigit() else min(15 * pokusaj, 60)
                time.sleep(wait)
                continue
            time.sleep(3 * pokusaj)
        except Exception as e:
            last_err = str(e)
            time.sleep(3 * pokusaj)
    print(f"   ⚠️ Backstage API dohvat neuspio ({url}): {last_err}", flush=True)
    return None


def ocisti_naziv(sirovi_naslov):
    cisti = html.unescape(sirovi_naslov)
    cisti = cisti.replace("–", "-").replace("—", "-")
    return " ".join(cisti.split()).strip()


def je_nevinil(naslov):
    n = naslov.lower()
    if re.search(r"\b(lp|2lp|3lp|vinyl|vinil|ep)\s*\+\s*(cd|dvd|blu-?ray)\b", n):
        return False
    if re.search(r"\b(cd|2cd|3cd|dvd|blu-?ray|t-shirt|majic[ae]?|funko pop|kaset[ae]?|kazet[ae]?|cassette|casopis|časopis|knjiga|slipmat|gramofon)\b", n):
        if not re.search(r"\b(lp|2lp|3lp|vinyl|vinil|7\"|12\"|ac/dc|lcd soundsystem)\b", n):
            return True
    return False


def odredi_tip_artikla(naziv):
    n_up = naziv.upper()
    if ' 12" MAXI' in n_up or "MAXI 12" in n_up:
        return 'Maxi 12"'
    if any(oznaka in n_up for oznaka in [' 7"', " 7''", " 7″", " SINGLE"]):
        return 'Singl 7"'
    return "LP"


def otkrij_id_kategorije_vinila(sesija):
    print("🔎 Tražim ID WooCommerce kategorije za gramofonske ploče (Backstage)...", flush=True)
    r = sigurni_get(sesija, API_CATEGORIES_URL, params={"per_page": 100})
    if r is not None and r.status_code == 200:
        try:
            kategorije = r.json()
            for kat in kategorije:
                if "ploč" in kat.get("name", "").lower() or "vinyl" in kat.get("name", "").lower():
                    print(f"✅ Pronađena kategorija: {kat['name']} (ID: {kat['id']})", flush=True)
                    return kat["id"]
            for kat in kategorije:
                if "domać" in kat.get("name", "").lower() or "ex yu" in kat.get("name", "").lower():
                    print(f"✅ Pronađena zamjenska kategorija: {kat['name']} (ID: {kat['id']})", flush=True)
                    return kat["id"]
        except Exception as e:
            print(f"⚠️ Greška pri API dohvatu kategorija: {e}", flush=True)
    return None


def izvuci_oznake_backstage(p, naslov):
    oznake = []
    desc = html.unescape(re.sub(r"<[^>]+>", " ", (p.get("short_description") or "") + " " + (p.get("description") or "")))
    comb = f"{naslov} {desc}"
    if not re.search(r"\b(knjiga|hardback|paperback|book)\b", naslov, re.I):
        if re.search(r"(?:^|[^0-9a-zA-Z])(?:1st|first|1\.|orig\.?|original)[\s\-/]+press(?:ing)?\b|\bprvo\s+izdanje\b", comb, re.I):
            oznake.append("1st_press")
    is_sealed = False
    for attr in (p.get("attributes") or []):
        for t in (attr.get("terms") or []):
            tv = (t.get("name") or "").strip().upper()
            if tv in ("SEALED", "SS"):
                is_sealed = True
    if not is_sealed and re.search(r"\b(factory\s+sealed|sealed|zape[čc]a[ćc]en[oa]?|tvorni[čc]ki\s+zapak)\b", desc, re.I) and "sealed with a kiss" not in comb.lower():
        is_sealed = True
    if is_sealed:
        oznake.append("sealed")
    return "|".join(oznake)


def izvuci_stanje_backstage(atributi, naslov_low):
    # Jedinstvena logika Backstagea: pa_grading s raznim separatorima i tipfelerima
    stanje_medija = "Novo"
    stanje_omota = "Novo"

    for attr in (atributi or []):
        tax = attr.get("taxonomy", "")
        ime = attr.get("name", "").lower()
        if tax == "pa_grading" or ime == "stanje":
            terms = attr.get("terms") or []
            if terms:
                vrijednost = terms[0].get("name", "").strip()
                v_up = vrijednost.upper()
                if v_up in ("SEALED", "NOVO", "NEW", "SS"):
                    return "Novo", "Novo"
                if vrijednost:
                    if "/" in v_up:
                        dijelovi = v_up.split("/")
                    elif "." in v_up:
                        dijelovi = v_up.split(".")
                    elif v_up == "VG+VG+":
                        dijelovi = ["VG+", "VG+"]
                    elif v_up == "NM+NM":
                        dijelovi = ["NM", "NM"]
                    else:
                        dijelovi = [v_up]
                    clean_map = {"NEX": "EX", "X": "VG+", "M-": "NM", "SEALED": "Novo", "SS": "Novo", "MINT": "M"}
                    stanje_medija = clean_map.get(dijelovi[0].strip(), dijelovi[0].strip())
                    raw_omot = dijelovi[1].strip() if len(dijelovi) > 1 else stanje_medija
                    stanje_omota = clean_map.get(raw_omot, raw_omot)
            break

    if stanje_medija == "Novo" and any(w in naslov_low for w in ["rabljeno", "second hand", "polovno"]):
        return "Rabljeno", "Rabljeno"

    return stanje_medija, stanje_omota


def scrape_backstage():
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
    kategorija_id = otkrij_id_kategorije_vinila(sesija)

    base_params = {"per_page": 50}
    if kategorija_id:
        base_params["category"] = str(kategorija_id)

    print("🚀 Pokrećem paralelni WooCommerce API dohvat (Backstage Records)...", flush=True)
    r1 = sigurni_get(sesija, API_PRODUCTS_URL, params={**base_params, "page": 1})
    if r1 is None or r1.status_code != 200:
        print("❌ Prva stranica nije dostupna — zadržavam staru bazu.", flush=True)
        return

    ukupno_stranica = max(1, int(r1.headers.get("X-WP-TotalPages", 1) or 1))
    print(f"📊 API javlja: {r1.headers.get('X-WP-Total', '?')} artikala kroz {ukupno_stranica} stranica.", flush=True)

    def obradi_stavke(proizvodi):
        for p in proizvodi:
            if not p.get("is_purchasable", True) or not p.get("is_in_stock", True):
                continue

            naslov = ocisti_naziv(p.get("name", ""))
            link = (p.get("permalink") or "").strip()
            if not naslov or not link or je_nevinil(naslov):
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

            slike = p.get("images") or []
            slika_url = slike[0].get("src", "") if slike and isinstance(slike, list) else ""
            if not slika_url and link in sve_ploce and len(sve_ploce[link]) >= 4:
                slika_url = sve_ploce[link][3]

            tip_artikla = odredi_tip_artikla(naslov)
            stanje_medija, stanje_omota = izvuci_stanje_backstage(p.get("attributes", []), naslov.lower())
            oznake = izvuci_oznake_backstage(p, naslov)

            sve_ploce[link] = [naslov, cijena, link, slika_url, stanje_medija, stanje_omota, tip_artikla, oznake]
            aktivni_linkovi.add(link)

    obradi_stavke(r1.json())

    def dohvati_stranicu(pg):
        s = kreiraj_sesiju()
        r = sigurni_get(s, API_PRODUCTS_URL, params={**base_params, "page": pg})
        if r is None:
            return pg, None
        if r.status_code == 400:
            return pg, []
        try:
            return pg, r.json()
        except Exception:
            return pg, None

    if ukupno_stranica > 1:
        with ThreadPoolExecutor(max_workers=BROJ_NITI) as ex:
            futs = [ex.submit(dohvati_stranicu, pg) for pg in range(2, ukupno_stranica + 1)]
            gotovo = 1
            for fut in as_completed(futs):
                pg, items = fut.result()
                gotovo += 1
                if items is None:
                    greske += 1
                    continue
                obradi_stavke(items)
                if gotovo % 10 == 0 or gotovo == ukupno_stranica:
                    print(f"   ⚡ Obrađeno {gotovo}/{ukupno_stranica} str. | Aktivnih: {len(aktivni_linkovi)}", flush=True)

    if greske == 0 and len(aktivni_linkovi) > 50:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        print(f"\n🧹 Sinkronizacija završena! Uklonjeno {pocetni_broj - len(sve_ploce)} rasprodanih artikala.", flush=True)
    else:
        print(f"\n⚠️ Oprez: Greške={greske}, aktivnih={len(aktivni_linkovi)}. Preskačem brisanje starih.", flush=True)

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla", "Oznake"])
            writer.writerows((r + [""])[:8] for r in sve_ploce.values())
        ukupno_slika = sum(1 for v in sve_ploce.values() if len(v) >= 4 and v[3])
        print(f"🎉 Backstage Records GOTOVO za {time.time() - t_start:.1f}s! U bazi je {len(sve_ploce)} ploča (Sa slikom: {ukupno_slika}).", flush=True)


if __name__ == "__main__":
    scrape_backstage()
