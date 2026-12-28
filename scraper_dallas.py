import os
import csv
import re
import time
import html
import requests

DISCOGS_USER = "Dallas-Records"
API_INVENTORY_URL = f"https://api.discogs.com/users/{DISCOGS_USER}/inventory"
CSV_FILENAME = "dallas_ploce.csv"

HEADERS = {
    "User-Agent": "TrazimPlocuBot/3.0",
    "Accept": "application/json",
}

GRADE_MAP = {
    "mint (m)": "M",
    "near mint (nm or m-)": "NM",
    "very good plus (vg+)": "VG+",
    "very good (vg)": "VG",
    "good plus (g+)": "G+",
    "good (g)": "G",
    "fair (f)": "F",
    "poor (p)": "P",
}


def mapiraj_ocjenu(sirovo, default="Novo"):
    if not sirovo:
        return default
    s = str(sirovo).strip()
    low = s.lower()
    if low in GRADE_MAP:
        return GRADE_MAP[low]
    if low in ("generic", "not graded", "no cover"):
        return default
    m = re.search(r"\b(NM|M-|M|EX\+|EX-|EX|VG\+|VG-|VG|G\+|G-|G|F|P)\b", s.upper())
    if m:
        return "NM" if m.group(1) == "M-" else m.group(1)
    return default


def je_li_vinil(release):
    fmt = str(release.get("format", "")).lower()
    desc = str(release.get("description", "")).lower()
    tekst = f"{fmt} {desc}"

    vinil_oznake = ['vinyl', 'lp', '12"', '7"', '10"', 'flexi', 'lathe', 'shellac']
    if any(k in fmt for k in vinil_oznake):
        return True
    if not fmt and any(k in desc for k in ['(lp', ' lp', 'vinyl', '7"', '12"']):
        return True
    if any(z in fmt for z in ["cd", "cassette", "dvd", "blu-ray", "vhs", "file"]):
        return False
    return any(k in tekst for k in ["vinyl", "(lp"])


def odredi_tip_artikla(release):
    fmt = str(release.get("format", "")).upper()
    desc = str(release.get("description", "")).upper()
    if '7"' in fmt or "7''" in fmt or "SINGLE" in fmt and '12"' not in fmt and "LP" not in fmt:
        return 'Singl 7"'
    if '7"' in desc and "LP" not in desc:
        return 'Singl 7"'
    return "LP"


def izvuci_sliku(release):
    images = release.get("images") or []
    for img in images:
        uri = str(img.get("uri", "") or img.get("resource_url", "")).strip()
        if uri and "spacer.gif" not in uri.lower():
            return uri
    thumb = str(release.get("thumbnail", "")).strip()
    if thumb and "spacer.gif" not in thumb.lower():
        return thumb
    return ""


def sigurni_get(session, url, params=None, max_pokusaja=6, timeout=25):
    for pokusaj in range(1, max_pokusaja + 1):
        try:
            r = session.get(url, params=params, timeout=timeout)
            if r.status_code == 200:
                rem = r.headers.get("X-Discogs-Ratelimit-Remaining", "")
                if rem.isdigit() and int(rem) <= 2:
                    time.sleep(5)
                return r
            if r.status_code == 429:
                ra = r.headers.get("Retry-After", "")
                wait = int(ra) if ra.isdigit() else 65
                print(f"   ⏳ Discogs Rate Limit (429) — čekam {wait}s...", flush=True)
                time.sleep(wait)
                continue
            if r.status_code in (401, 403, 404):
                print(f"   ❌ Discogs API vratio HTTP {r.status_code}: {r.text[:160]}", flush=True)
                return r
            time.sleep(3 * pokusaj)
        except Exception as e:
            print(f"   ⚠️ Mrežna greška ({pokusaj}/{max_pokusaja}): {e}", flush=True)
            time.sleep(3 * pokusaj)
    return None


def scrape_dallas():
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
        print(f"📦 Učitano {len(sve_ploce)} postojećih zapisa iz {CSV_FILENAME}.", flush=True)

    token = os.environ.get("DISCOGS_TOKEN", "").strip()
    if not token:
        print("❌ Greška: DISCOGS_TOKEN nije postavljen u okolini! Zadržavam postojeću bazu.", flush=True)
        return

    session = requests.Session()
    session.headers.update(HEADERS)
    session.headers["Authorization"] = f"Discogs token={token}"

    print(f"\n🚀 Pokrećem službeni Discogs API dohvat za prodavača '{DISCOGS_USER}'...", flush=True)

    page = 1
    total_pages = 1
    neuspjelih = 0

    while page <= total_pages:
        t_page = time.time()
        params = {
            "status": "For Sale",
            "per_page": 100,
            "page": page,
            "sort": "listed",
            "sort_order": "desc",
        }
        r = sigurni_get(session, API_INVENTORY_URL, params=params)
        if r is None or r.status_code != 200:
            neuspjelih += 1
            break

        data = r.json()
        pag = data.get("pagination", {})
        if page == 1:
            total_pages = max(1, int(pag.get("pages", 1)))
            print(f"📊 Discogs javlja: {pag.get('items', '?')} artikala kroz {total_pages} stranica.", flush=True)

        listings = data.get("listings", [])
        if not listings:
            break

        dodano = 0
        for item in listings:
            if str(item.get("status", "")).lower() != "for sale":
                continue

            release = item.get("release") or {}
            if not je_li_vinil(release):
                continue

            link = str(item.get("uri", "")).strip()
            if not link:
                listing_id = item.get("id")
                if not listing_id:
                    continue
                link = f"https://www.discogs.com/sell/item/{listing_id}"

            artist = html.unescape(str(release.get("artist", ""))).strip()
            title = html.unescape(str(release.get("title", ""))).strip()
            if artist and title:
                naslov = f"{artist} - {title}"
            else:
                naslov = html.unescape(str(release.get("description", ""))).strip()
            naslov = re.sub(r"\s+", " ", naslov).strip()
            if not naslov:
                continue

            price_obj = item.get("price") or {}
            try:
                val = float(price_obj.get("value", 0))
                if val <= 0:
                    continue
                cijena = f"{val:.2f}"
            except Exception:
                continue

            slika_url = izvuci_sliku(release)
            if not slika_url and link in sve_ploce and len(sve_ploce[link]) >= 4:
                slika_url = sve_ploce[link][3]

            comments = str(item.get("comments", "")).lower()
            medij = mapiraj_ocjenu(item.get("condition", ""), default="M")
            omot = mapiraj_ocjenu(item.get("sleeve_condition", ""), default=medij)
            if medij == "M" and ("sealed" in comments or "new" in comments or "novo" in comments):
                medij = "Novo"
                omot = "Novo"

            tip_artikla = odredi_tip_artikla(release)

            sve_ploce[link] = [naslov, cijena, link, slika_url, medij, omot, tip_artikla]
            aktivni_linkovi.add(link)
            dodano += 1

        print(
            f"   ⚡ Stranica {page}/{total_pages} ({time.time() - t_page:.1f}s): "
            f"+{dodano} vinila | Ukupno aktivnih: {len(aktivni_linkovi)}",
            flush=True,
        )
        page += 1
        time.sleep(1.1)

    if neuspjelih == 0 and len(aktivni_linkovi) >= 5:
        pocetni_broj = len(sve_ploce)
        sve_ploce = {k: v for k, v in sve_ploce.items() if k in aktivni_linkovi}
        obrisano = pocetni_broj - len(sve_ploce)
        print(f"\n🧹 Sinkronizacija završena! Uklonjeno {obrisano} rasprodanih/starih artikala.", flush=True)
    else:
        print(
            f"\n⚠️ Oprez: Neuspjelih stranica={neuspjelih}, aktivnih vinila={len(aktivni_linkovi)}. "
            f"Zadržavam postojeću bazu radi sigurnosti.",
            flush=True,
        )

    if sve_ploce:
        with open(CSV_FILENAME, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla"])
            writer.writerows(sve_ploce.values())
        ukupno_slika = sum(1 for v in sve_ploce.values() if len(v) >= 4 and v[3])
        print(
            f"🎉 GOTOVO za {time.time() - t_start:.1f}s! "
            f"U bazi je {len(sve_ploce)} Dallas ploča (Sa slikom: {ukupno_slika}).",
            flush=True,
        )


if __name__ == "__main__":
    scrape_dallas()
