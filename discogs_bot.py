import os
import csv
import json
import time
import glob
import re
import urllib.parse
import requests

# =========================================================================
# POSTAVKE DISCOGS BOTA 2.0 (Cross-CSV + Novo/Mint zaštita + Smart RateLimit)
# =========================================================================
DISCOGS_TOKEN = os.environ.get("DISCOGS_TOKEN", "").strip()
MAX_DNEVNI_UPITI = int(os.environ.get("MAX_UPITI", "1500") or "1500")
TARGET_CSV = os.environ.get("TARGET_CSV", "ALL").strip()

OLD_PLACEHOLDER_MARKERS = ("tvoja-domena.hr", "spacer.gif", "woocommerce-placeholder", "shop.dallas.si")
REF_FRAGMENT = "#tp-ref=1"
NOT_FOUND_CACHE_PATH = os.path.join("logs", "discogs_not_found.json")
NOT_FOUND_TTL_DAYS = 30

# Trgovine koje prodaju isključivo nove ploče (koristi se za sigurnu Novo/Mint provjeru)
PURE_NEW_SHOPS = {
    "menart_ploce.csv",
    "crorec_ploce.csv",
    "dallas_ploce.csv",
    "dancingbear_ploce.csv",
    "pdv_ploce.csv",
    "rockmark_ploce.csv",
    "dirtyold_ploce.csv",
    "cedeterija_ploce.csv",
    "lumer_ploce.csv",
    "maldoror_ploce.csv",
    "backstage_ploce.csv",
    "staklenigrad_ploce.csv",
    "sareni_ploce.csv",
}

SECOND_HAND_SHOPS = {
    "roxy_ploce.csv",
    "karma_ploce.csv",
    "woodstock_ploce.csv",
    "freebird_ploce.csv",
    "ezop_ploce.csv",
    "analognizvuk_ploce.csv",
}
# =========================================================================


def je_neispravna_ili_prazna_slika(url):
    u = (url or "").strip()
    if not u:
        return True
    low = u.lower()
    if not low.startswith("http://") and not low.startswith("https://"):
        return True
    for marker in OLD_PLACEHOLDER_MARKERS:
        if marker in low:
            return True
    return False


def je_zamjenska_slika(url):
    low = (url or "").strip().lower()
    return ("discogs.com" in low) or (REF_FRAGMENT in low)


def je_novo_ili_mint(red, filename):
    """Vraća True ako je zapis nova ili Mint/Sealed ploča.
    Takve ploče smiju dobiti cross-CSV zamjensku sliku ISKLJUČIVO s druge nove/Mint ploče (ili čisti Discogs cover).
    """
    medij = (red[4] if len(red) > 4 else "").strip().lower()
    omot = (red[5] if len(red) > 5 else "").strip().lower()
    naslov = (red[0] if len(red) > 0 else "").strip().lower()

    sh_oznaka = re.compile(r"^(nm|m-|ex\+?|ex-|vg\+?|vg-|g\+?|g-|f|p|second\s*hand|rabljeno)\b", re.I)
    novo_mint = re.compile(r"^(novo|new|sealed|mint|m)\b", re.I)

    if medij and novo_mint.match(medij):
        return True
    if omot and novo_mint.match(omot) and not (medij and sh_oznaka.match(medij)):
        return True
    if "(novo)" in naslov or "(sealed)" in naslov:
        return True

    fname = os.path.basename(filename).lower()
    if fname in PURE_NEW_SHOPS:
        if medij and sh_oznaka.match(medij):
            return False
        return True

    return False


def ocisti_kljuc_za_usporedbu(naslov):
    """Normalizirani ključ (izvođač + album) za strogo uparivanje između CSV-ova."""
    s = pametno_ciscenje(naslov, obrni_ime=False).lower()
    s = re.sub(r"[^a-z0-9čćžšđ]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def pametno_ciscenje(naslov, obrni_ime=False, samo_a_strana=False):
    txt = (naslov or "").replace("–", "-").replace("—", "-")
    dijelovi = txt.split("-", 1)

    if len(dijelovi) == 2:
        izvodjac = dijelovi[0].strip()
        album = dijelovi[1].strip()

        if samo_a_strana and "/" in album:
            album = album.split("/", 1)[0].strip()

        # Pametni Swap: npr. "SPRINGSTEEN BRUCE" -> "BRUCE SPRINGSTEEN"
        if obrni_ime:
            izv_rijeci = izvodjac.split()
            if len(izv_rijeci) == 2:
                izvodjac = f"{izv_rijeci[1]} {izv_rijeci[0]}"

        cisti = f"{izvodjac} {album}"
    else:
        cisti = txt.replace("-", " ")
        if samo_a_strana and "/" in cisti:
            cisti = cisti.split("/", 1)[0].strip()

    # Ukloni zagrade s izdavačkim napomenama (Rare, Promo, Prvo izdanje, 180g, Remastered...)
    cisti = re.sub(r"\(.*?\)", " ", cisti)
    cisti = re.sub(r"\[.*?\]", " ", cisti)
    cisti = re.sub(r"(?i)\.{1,3}\s*LP\d*\b", " ", cisti)
    cisti = re.sub(r"(?i)\b(\d*LP|2LP|3LP|EP|7\"|12\"|10\"|180g|140g)\b", " ", cisti)
    cisti = re.sub(
        r"(?i)\b(white|black|red|blue|green|yellow|orange|purple|pink|gold|silver|crystal|cobalt|amber|"
        r"clear|transparent|translucent|splatter|marbled|colored|coloured|picture|limited|ltd|deluxe|"
        r"anniversary|edition|reissue|remastered|remaster|vinyl|viny|sea|ost|promo|rare|orig|original)\b",
        " ",
        cisti,
    )
    cisti = re.sub(r"\s+", " ", cisti).strip(" -/.,")
    return cisti


def ucitaj_not_found_cache():
    if not os.path.exists(NOT_FOUND_CACHE_PATH):
        return {}
    try:
        with open(NOT_FOUND_CACHE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def spremi_not_found_cache(cache):
    os.makedirs(os.path.dirname(NOT_FOUND_CACHE_PATH), exist_ok=True)
    with open(NOT_FOUND_CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)


def je_u_not_found_cacheu(cache, kljuc):
    ts = cache.get(kljuc)
    if not ts:
        return False
    return (time.time() - float(ts)) < (NOT_FOUND_TTL_DAYS * 86400)


def _discogs_get(sesija, upit, tip="master", max_pokusaja=3):
    url = (
        f"https://api.discogs.com/database/search"
        f"?q={urllib.parse.quote(upit)}&type={tip}&per_page=3&token={DISCOGS_TOKEN}"
    )
    for _ in range(max_pokusaja):
        try:
            r = sesija.get(url, timeout=15)
            rem = r.headers.get("X-Discogs-Ratelimit-Remaining")
            if r.status_code == 429:
                print("⚠️ Discogs Rate Limit (429) — čekam 62s...", flush=True)
                time.sleep(62)
                continue
            if r.status_code == 200:
                podaci = r.json()
                for res in podaci.get("results", []):
                    slika_url = (res.get("cover_image") or "").strip()
                    if slika_url and "spacer.gif" not in slika_url and "default" not in slika_url:
                        if rem is not None and int(rem) <= 2:
                            time.sleep(5)
                        else:
                            time.sleep(1.05)
                        return slika_url
                if rem is not None and int(rem) <= 2:
                    time.sleep(5)
                else:
                    time.sleep(1.05)
                return ""
            if r.status_code in (500, 502, 503, 504):
                time.sleep(4)
                continue
            return None
        except Exception as e:
            print(f"   ⚠️ Greška mreže za '{upit}': {e}", flush=True)
            time.sleep(2)
            return None
    return None


def nadi_sliku_na_discogsu(sesija, izvorni_naslov, budzet_preostalo):
    """Pametna pretraga: master -> (A-strana za singlove) -> obrnuto ime -> release fallback."""
    if not DISCOGS_TOKEN:
        print("❌ Greška: Nije pronađen DISCOGS_TOKEN u sustavu!", flush=True)
        return None, 0

    potroseno = 0
    kandidati = []
    c1 = pametno_ciscenje(izvorni_naslov, obrni_ime=False, samo_a_strana=False)
    if c1:
        kandidati.append((c1, "master"))

    # Za 7" singlove tipa "Abba - Chiquitita / Lovelight", probaj samo A-stranu
    if "/" in izvorni_naslov:
        c_a = pametno_ciscenje(izvorni_naslov, obrni_ime=False, samo_a_strana=True)
        if c_a and c_a != c1:
            kandidati.append((c_a, "master"))

    # Za obrnuto ime (npr. "MITCHELL JONI - HEJRA")
    if "-" in izvorni_naslov or "–" in izvorni_naslov:
        c_swap = pametno_ciscenje(izvorni_naslov, obrni_ime=True, samo_a_strana=("/" in izvorni_naslov))
        if c_swap and c_swap not in [k[0] for k in kandidati]:
            kandidati.append((c_swap, "master"))

    # Fallback na type=release (hvata 7" singlove i ex-Yu izdanja bez master zapisa!)
    glavni_release_upit = (
        pametno_ciscenje(izvorni_naslov, obrni_ime=False, samo_a_strana=True)
        if "/" in izvorni_naslov
        else c1
    )
    if glavni_release_upit:
        kandidati.append((glavni_release_upit, "release"))

    for upit, tip in kandidati:
        if potroseno >= budzet_preostalo:
            break
        rez = _discogs_get(sesija, upit, tip=tip)
        potroseno += 1
        if rez is None:
            return None, potroseno
        if rez:
            return rez, potroseno

    return "", potroseno


def oznaci_kao_zamjensku(url):
    u = (url or "").strip()
    if not u:
        return ""
    if "discogs.com" in u.lower() or REF_FRAGMENT in u:
        return u
    return u + REF_FRAGMENT


def pokreni_bota():
    svi_csv = sorted(glob.glob("*.csv"))
    if not svi_csv:
        print("Nema CSV datoteka za analizu.", flush=True)
        return

    # Učitaj sve CSV-ove u memoriju radi Cross-CSV indeksa i čišćenja starog placeholder URL-a
    baze = {}
    indeks_novo = {}
    indeks_sve = {}
    ocisceno_starih = 0

    for fname in svi_csv:
        with open(fname, "r", encoding="utf-8") as f:
            reader = list(csv.reader(f))
        if len(reader) < 2:
            continue

        header = reader[0]
        redovi = reader[1:]
        promijenjen = False

        for red in redovi:
            if len(red) < 4:
                continue
            slika = red[3].strip()

            # Ukloni pokvareni tvoja-domena.hr placeholder URL
            if slika and any(m in slika.lower() for m in OLD_PLACEHOLDER_MARKERS):
                red[3] = ""
                promijenjen = True
                ocisceno_starih += 1
                continue

            if je_neispravna_ili_prazna_slika(slika):
                continue

            kljuc = ocisti_kljuc_za_usporedbu(red[0])
            if len(kljuc) < 5:
                continue

            cista_slika = slika.split("#", 1)[0]
            je_nm = je_novo_ili_mint(red, fname)
            je_orig = not je_zamjenska_slika(slika)

            # Indeks za NOVE/MINT ploče: ISKLJUČIVO slike s drugih novih/Mint ploča (ili čist Discogs cover)
            if je_nm and je_orig and kljuc not in indeks_novo:
                indeks_novo[kljuc] = cista_slika

            # Opći indeks za rabljene ploče (preferira slike novih izdanja ako ih ima)
            if kljuc not in indeks_sve:
                indeks_sve[kljuc] = cista_slika
            elif je_nm and je_orig:
                indeks_sve[kljuc] = cista_slika

        baze[fname] = {"header": header, "redovi": redovi, "promijenjen": promijenjen}

    print(
        f"📚 Učitano {len(baze)} CSV-ova | Indeks NOVO/MINT: {len(indeks_novo)} | Opći indeks: {len(indeks_sve)} | Očišćeno tvoja-domena.hr: {ocisceno_starih}",
        flush=True,
    )

    # Odredi ciljne CSV datoteke
    if TARGET_CSV and TARGET_CSV.upper() != "ALL":
        cilj = TARGET_CSV if TARGET_CSV.endswith(".csv") else f"{TARGET_CSV}.csv"
        if cilj not in baze:
            print(f"❌ Ciljni CSV '{cilj}' nije pronađen!", flush=True)
            return
        ciljni_csv = [cilj]
    else:
        ciljni_csv = sorted(baze.keys())

    # =====================================================================
    # FAZA 1: CROSS-CSV POPUNJAVANJE (0 API UPITA, STROGA NOVO/MINT ZAŠTITA)
    # =====================================================================
    cross_popunjeno = 0
    for fname in ciljni_csv:
        pod = baze[fname]
        for red in pod["redovi"]:
            if len(red) < 4 or not je_neispravna_ili_prazna_slika(red[3]):
                continue
            kljuc = ocisti_kljuc_za_usporedbu(red[0])
            if len(kljuc) < 5:
                continue

            if je_novo_ili_mint(red, fname):
                # STROGO PRAVILO: Nova/Mint ploča smije dobiti zamjensku sliku SAMO od druge nove/Mint ploče!
                kandidat = indeks_novo.get(kljuc)
            else:
                kandidat = indeks_novo.get(kljuc) or indeks_sve.get(kljuc)

            if kandidat:
                red[3] = oznaci_kao_zamjensku(kandidat)
                pod["promijenjen"] = True
                cross_popunjeno += 1

    print(f"⚡ Faza 1 (Cross-CSV matching): popunjeno {cross_popunjeno} omota bez ijednog Discogs API poziva!", flush=True)

    # =====================================================================
    # FAZA 2: DISCOGS API (ROUND-ROBIN PO TRGOVINAMA + PAMETNI CACHE)
    # =====================================================================
    if not DISCOGS_TOKEN:
        print("⚠️ DISCOGS_TOKEN nije postavljen — spremam samo Cross-CSV promjene.", flush=True)
    else:
        not_found_cache = ucitaj_not_found_cache()
        sesija = requests.Session()
        sesija.headers.update({"User-Agent": "TrazimPlocuBot/4.0"})

        # Pripremi redove koji još trebaju sliku po svakom CSV-u
        redovi_za_obradu = {}
        for fname in ciljni_csv:
            lista = []
            for idx, red in enumerate(baze[fname]["redovi"]):
                if len(red) < 4 or not je_neispravna_ili_prazna_slika(red[3]):
                    continue
                kljuc = ocisti_kljuc_za_usporedbu(red[0])
                if len(kljuc) < 3 or je_u_not_found_cacheu(not_found_cache, kljuc):
                    continue
                lista.append((idx, kljuc))
            if lista:
                redovi_za_obradu[fname] = lista
                print(f"   📋 {fname}: {len(lista)} kandidata za Discogs", flush=True)

        upita_potroseno = 0
        discogs_nadjeno = 0
        discogs_cache_sesija = {}  # Unutar iste sesije ne ponavljaj isti upit

        # Round-robin po blokovima od 20 po trgovini (pošteno za sve, uključujući Roxy!)
        aktivni_fajlovi = list(redovi_za_obradu.keys())
        pozicije = {f: 0 for f in aktivni_fajlovi}

        while aktivni_fajlovi and upita_potroseno < MAX_DNEVNI_UPITI:
            sljedeci_aktivni = []
            for fname in aktivni_fajlovi:
                if upita_potroseno >= MAX_DNEVNI_UPITI:
                    break

                lista = redovi_za_obradu[fname]
                pos = pozicije[fname]
                korak = 0
                blok_limit = 20 if len(aktivni_fajlovi) > 1 else MAX_DNEVNI_UPITI

                while pos < len(lista) and korak < blok_limit and upita_potroseno < MAX_DNEVNI_UPITI:
                    idx, kljuc = lista[pos]
                    pos += 1
                    red = baze[fname]["redovi"][idx]
                    naslov = red[0]

                    # Provjeri je li isti naslov već pronađen ranije u ovoj sesiji
                    if kljuc in discogs_cache_sesija:
                        cached_url = discogs_cache_sesija[kljuc]
                        if cached_url:
                            red[3] = cached_url
                            baze[fname]["promijenjen"] = True
                            discogs_nadjeno += 1
                        continue

                    budzet = MAX_DNEVNI_UPITI - upita_potroseno
                    print(f"🔎 [{upita_potroseno + 1}/{MAX_DNEVNI_UPITI}] ({fname}) Tražim: {naslov[:70]}", flush=True)
                    slika_url, utroseno = nadi_sliku_na_discogsu(sesija, naslov, budzet)
                    upita_potroseno += utroseno
                    korak += utroseno

                    if slika_url:
                        print(f"   ✅ Nađeno ({utroseno} req): {slika_url}", flush=True)
                        red[3] = slika_url
                        baze[fname]["promijenjen"] = True
                        discogs_cache_sesija[kljuc] = slika_url
                        discogs_nadjeno += 1
                    elif slika_url == "":
                        print("   ❌ Nema na Discogsu (zapisano u cache na 30 dana, CSV ostaje čist).", flush=True)
                        not_found_cache[kljuc] = int(time.time())
                        discogs_cache_sesija[kljuc] = ""

                pozicije[fname] = pos
                if pos < len(lista):
                    sljedeci_aktivni.append(fname)

            aktivni_fajlovi = sljedeci_aktivni

        spremi_not_found_cache(not_found_cache)
        print(
            f"\n🏁 Discogs faza gotova: potrošeno {upita_potroseno}/{MAX_DNEVNI_UPITI} upita | pronađeno {discogs_nadjeno} novih omota.",
            flush=True,
        )

    # Spremi sve izmijenjene CSV-ove (uključujući one gdje je samo očišćen tvoja-domena.hr)
    spremljeno_fajlova = 0
    for fname, pod in baze.items():
        if pod["promijenjen"]:
            with open(fname, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(pod["header"])
                writer.writerows(pod["redovi"])
            spremljeno_fajlova += 1
            print(f"💾 Spremljen ažurirani {fname}", flush=True)

    print(f"✅ Ukupno spremljeno {spremljeno_fajlova} CSV datoteka.", flush=True)


if __name__ == "__main__":
    pokreni_bota()
