import os
import csv
import time
import datetime
import requests
import glob
import urllib.parse
import re

# =========================================================================
# ⚙️ POSTAVKE DISCOGS BOTA
# =========================================================================
DISCOGS_TOKEN = os.environ.get("DISCOGS_TOKEN")
MAX_DNEVNI_UPITI = 800  # Globalni limit po jednom pokretanju
# Može se postaviti putem env varijable FALLBACK_SLIKA_URL (inače ostaje prazan string ili stari sentinel)
OLD_PLACEHOLDER_URL = "https://tvoja-domena.hr/wp-content/uploads/fallback-ploca.jpg"
FALLBACK_SLIKA_URL = os.environ.get("FALLBACK_SLIKA_URL", OLD_PLACEHOLDER_URL).strip()
# =========================================================================


def pametno_ciscenje(naslov, obrni_ime=False):
    dijelovi = naslov.split("-", 1)

    if len(dijelovi) == 2:
        izvodjac = dijelovi[0].strip()
        album = dijelovi[1].strip()

        # Pametni Swap: Okrećemo prve dvije riječi (npr. "SPRINGSTEEN BRUCE" u "BRUCE SPRINGSTEEN")
        if obrni_ime:
            izv_rijeci = izvodjac.split()
            if len(izv_rijeci) == 2:
                izvodjac = f"{izv_rijeci[1]} {izv_rijeci[0]}"

        cisti = f"{izvodjac} {album}"
    else:
        cisti = naslov.replace("-", " ")

    cisti = re.sub(r"(?i)\.{1,3}\s*LP\d*\b", " ", cisti)
    cisti = re.sub(r"(?i)\bLP\d*\b", " ", cisti)
    cisti = re.sub(
        r"(?i)\b(white|black|red|blue|green|yellow|colored|coloured|remastered|clear|180g)\s+vinyl\b",
        " ",
        cisti,
    )
    cisti = re.sub(r"(?i)\b(remastered|ost)\b", " ", cisti)
    cisti = re.sub(r"\(.*?\)", " ", cisti)

    return re.sub(r"\s+", " ", cisti).strip()


def nadi_sliku(upit, max_pokusaja=3):
    if not DISCOGS_TOKEN:
        print("❌ Greška: Nije pronađen DISCOGS_TOKEN u sustavu!")
        return None

    url = f"https://api.discogs.com/database/search?q={urllib.parse.quote(upit)}&type=master&token={DISCOGS_TOKEN}"
    headers = {"User-Agent": "TrazimPlocuBot/3.0"}

    for _ in range(max_pokusaja):
        try:
            r = requests.get(url, headers=headers, timeout=12)

            if r.status_code == 429:
                print("⚠️ Discogs Rate Limit pogođen! Čekam 65 sekundi...")
                time.sleep(65)
                continue

            if r.status_code == 200:
                podaci = r.json()
                if podaci.get("results"):
                    slika_url = podaci["results"][0].get("cover_image", "")
                    if "spacer.gif" in slika_url or "default" in slika_url:
                        return ""
                    return slika_url
                return ""
            return None
        except Exception as e:
            print(f"Greška mreže za {upit}: {e}")
            return None

    return None


def je_fallback(url_slike):
    return url_slike in (FALLBACK_SLIKA_URL, OLD_PLACEHOLDER_URL)


def pokreni_bota():
    csv_datoteke = sorted(glob.glob("*.csv"))
    upita_potroseno = 0

    if not csv_datoteke:
        print("Nema CSV datoteka za analizu.")
        return

    # 1. krug: Prioritet imaju zapisi BEZ slike (da se novi artikli uvijek prvi dopune).
    # 2. krug (samo 1. u mjesecu ako ostane kvote): Ponovna provjera zapisa s fallback slikom.
    je_prvi_u_mjesecu = datetime.datetime.utcnow().day == 1
    krugovi = ["prazne", "fallback"] if je_prvi_u_mjesecu else ["prazne"]

    for krug in krugovi:
        if upita_potroseno >= MAX_DNEVNI_UPITI:
            break
        print(f"\n🔄 Pokrećem krug: {krug.upper()}...", flush=True)

        for file in csv_datoteke:
            if upita_potroseno >= MAX_DNEVNI_UPITI:
                break

            with open(file, "r", encoding="utf-8") as f:
                reader = list(csv.reader(f))

            if len(reader) < 2:
                continue

            header = reader[0]
            redovi = reader[1:]
            azurirano = 0

            for i, red in enumerate(redovi):
                if len(red) < 4:
                    continue

                trenutna_slika = red[3].strip()
                if krug == "prazne":
                    treba_traziti = not trenutna_slika
                else:
                    treba_traziti = je_fallback(trenutna_slika)

                if not treba_traziti:
                    continue

                cisti_naslov = pametno_ciscenje(red[0], obrni_ime=False)
                print(f"🔎 [{upita_potroseno + 1}/{MAX_DNEVNI_UPITI}] ({file}) Tražim: {cisti_naslov}", flush=True)

                pronadjena_slika = nadi_sliku(cisti_naslov)
                upita_potroseno += 1
                time.sleep(1.5)

                if pronadjena_slika == "" and "-" in red[0] and upita_potroseno < MAX_DNEVNI_UPITI:
                    obrnuti_naslov = pametno_ciscenje(red[0], obrni_ime=True)
                    if obrnuti_naslov != cisti_naslov:
                        print(f"   🔄 Pokušavam ponovno s obrnutim imenom: {obrnuti_naslov}", flush=True)
                        pronadjena_slika = nadi_sliku(obrnuti_naslov)
                        upita_potroseno += 1
                        time.sleep(1.5)

                if pronadjena_slika:
                    print(f"  ✅ Nađeno: {pronadjena_slika}", flush=True)
                    redovi[i][3] = pronadjena_slika
                    azurirano += 1
                elif pronadjena_slika == "":
                    if FALLBACK_SLIKA_URL and trenutna_slika != FALLBACK_SLIKA_URL:
                        print("  ❌ Nema na Discogsu -> Postavljam Fallback sliku.", flush=True)
                        redovi[i][3] = FALLBACK_SLIKA_URL
                        azurirano += 1

                if upita_potroseno >= MAX_DNEVNI_UPITI:
                    print(f"\n⏸️ Dosegnut globalni dnevni limit od {MAX_DNEVNI_UPITI} upita. Bot staje za danas.", flush=True)
                    break

            if azurirano > 0:
                with open(file, "w", newline="", encoding="utf-8") as f:
                    writer = csv.writer(f)
                    writer.writerow(header)
                    writer.writerows(redovi)
                print(f"💾 Spremljeno {azurirano} promjena u {file}!", flush=True)


if __name__ == "__main__":
    pokreni_bota()
