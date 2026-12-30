"""
Tražim Ploču — Inkrementalni Metadata Bot (1st Press, Sealed, Godina, Država & Kataloški broj)

- Radi odvojeno od brzih dnevnih scrapera za cijene i zalihe.
- Svaku pojedinačnu ploču otvara SAMO JEDNOM u životu i trajno sprema rezultat u logs/metadata_cache.json.
- Prioritizira skuplje ploče pa se postupno spušta kroz cijeli katalog (do 100% pokrivenosti, uključujući i jeftine 1st press ploče!).
- Podržani shopovi: freebird, karma, woodstock, ezop (ezop radi na EU/HR IP-ju ili lokalno).
- Opcionalna Discogs API provjera za 1st Press (kad imamo kataloški broj ili godinu i DISCOGS_TOKEN).
"""

import csv
import html
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import cloudscraper
import requests
import urllib3
from bs4 import BeautifulSoup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

CACHE_FILE = os.path.join("logs", "metadata_cache.json")
DEFAULT_SHOPS = "woodstock,karma,freebird"
MAX_PER_SHOP = int(os.environ.get("MAX_PER_SHOP", "350") or 350)
MAX_DISCOGS_CHECKS = int(os.environ.get("MAX_DISCOGS_CHECKS", "300") or 300)
DISCOGS_TOKEN = (os.environ.get("DISCOGS_TOKEN") or "").strip()
WORKERS = int(os.environ.get("META_WORKERS", "3") or 3)

SHOPS_CONFIG = {
    "woodstock": {"csv": "woodstock_ploce.csv", "name": "Woodstock Shop"},
    "karma":     {"csv": "karma_ploce.csv",     "name": "Karma Vinil"},
    "freebird":  {"csv": "freebird_ploce.csv",  "name": "Free Bird Music Shop"},
    "ezop":      {"csv": "ezop_ploce.csv",      "name": "Ezop Antikvarijat"},
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "hr-HR,hr;q=0.9,en-US;q=0.8,en;q=0.7",
}

_thread_local = threading.local()
_discogs_lock = threading.Lock()
_discogs_last_call = 0.0
_discogs_used = 0


def get_scraper():
    s = getattr(_thread_local, "scraper", None)
    if s is None:
        s = cloudscraper.create_scraper(browser={"browser": "chrome", "platform": "windows", "desktop": True})
        s.headers.update(HEADERS)
        _thread_local.scraper = s
    return s


def fetch_html(url, timeout=22):
    for attempt in range(1, 4):
        try:
            r = get_scraper().get(url, timeout=timeout)
            if r.status_code == 200 and len(r.text) > 1000:
                return r.text, 200
            if r.status_code == 429:
                wait = int(float(r.headers.get("Retry-After", 12 * attempt) or 12))
                time.sleep(min(wait, 45))
                continue
            if r.status_code in (403, 404, 410):
                return "", r.status_code
        except Exception:
            pass
        time.sleep(1.5 * attempt)
    return "", 0


def is_reissue_or_repress(text):
    return bool(re.search(
        r"\b(reissue|repress|reizdanje|re-?issue|re-?press|remaster(?:ed)?|anniversary|rp|rm|re|180\s*g|200\s*g|colored|coloured)\b",
        text or "",
        re.I,
    ))


def detect_explicit_first_press(naslov, desc):
    if re.search(r"\b(knjiga|hardback|paperback|book)\b", naslov or "", re.I):
        return False
    comb = f"{naslov} {desc}"
    return bool(re.search(
        r"(?:^|[^0-9a-zA-Z])(?:1st|first|1\.|orig\.?|original)[\s\-/]+press(?:ing)?\b|\bprvo\s+izdanje\b|\b1\.\s*izdanje\b",
        comb,
        re.I,
    ))


def detect_sealed_in_desc(naslov, desc):
    comb = f"{naslov} {desc}".lower()
    if "sealed with a kiss" in comb:
        return False
    return bool(re.search(
        r"\b(factory\s+sealed|still\s+sealed|sealed|zape[čc]a[ćc]en[oa]?|tvorni[čc]ki\s+zapak)\b",
        desc or "",
        re.I,
    ))


def clean_meta_token(val, max_len=42):
    v = re.sub(r"\s+", " ", html.unescape(str(val or ""))).strip(" -–|,;.:")
    return v.replace("|", "/")[:max_len]


# =========================================================================
# PARSERI PO POJEDINOJ TRGOVINI
# =========================================================================

def parse_freebird(html_text, naslov):
    # Free Bird drži potpuni strukturirani sažetak (HR: Izdanje/Napomena ili EN: Edition/Remark) u og:description / twitter:description
    soup = BeautifulSoup(html_text, "html.parser")
    meta_desc = ""
    for tag in soup.find_all("meta"):
        prop = (tag.get("property") or tag.get("name") or "").lower()
        if prop in ("og:description", "twitter:description", "description"):
            c = html.unescape(str(tag.get("content") or ""))
            if len(c) > len(meta_desc):
                meta_desc = c

    if not meta_desc:
        return {"fp": False, "sealed": False, "year": "", "catno": "", "meta": "", "reissue": False}

    ed_raw = ""
    m_ed = re.search(r"(?:Edition|Izdanje):\s*(.+?)(?=(?:Genre:|Style:|Remark:|Condition|[ŽZ]anr:|Stil:|Napomena:|Stanje|$))", meta_desc, re.I)
    if m_ed:
        ed_raw = clean_meta_token(m_ed.group(1), 65)

    remark = ""
    m_rem = re.search(r"(?:Remark|Napomena):\s*(.+?)(?=(?:Genre:|Style:|Edition:|Condition|[ŽZ]anr:|Stil:|Izdanje:|Stanje|$))", meta_desc, re.I)
    if m_rem:
        remark = m_rem.group(1).strip()

    year = ""
    m_y = re.search(r"\b(19[5-9]\d|20[0-2]\d)\b", f"{ed_raw} {remark}")
    if m_y:
        year = m_y.group(1)

    catno = ""
    if ed_raw and "," in ed_raw:
        catno = clean_meta_token(ed_raw.split(",", 1)[1].split(",")[0], 30)

    is_fp = detect_explicit_first_press(naslov, f"{ed_raw} {remark}")
    is_sealed = detect_sealed_in_desc(naslov, f"{meta_desc} {remark}")
    return {
        "fp": is_fp,
        "sealed": is_sealed,
        "year": year,
        "catno": catno,
        "meta": ed_raw,
        "reissue": is_reissue_or_repress(f"{naslov} {ed_raw} {remark}"),
    }


def parse_karma(html_text, naslov):
    year, label, catno, napomena = "", "", "", ""
    is_rare = False

    # Karma Vinil ima bogat JSON-LD na svakoj stranici proizvoda!
    for m in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', html_text, re.I | re.S):
        try:
            data = json.loads(m.group(1))
        except Exception:
            continue
        objs = data if isinstance(data, list) else [data]
        for obj in objs:
            if not isinstance(obj, dict):
                continue
            if obj.get("catalogNumber") and not catno:
                catno = clean_meta_token(obj.get("catalogNumber"), 30)
            rl = obj.get("recordLabel")
            if isinstance(rl, dict) and rl.get("name") and not label:
                label = clean_meta_token(rl.get("name"), 28)
            for prop in (obj.get("additionalProperty") or []):
                if not isinstance(prop, dict):
                    continue
                pname = str(prop.get("name") or "").strip().lower()
                pval = str(prop.get("value") or "").strip()
                if pname == "napomena" and pval:
                    napomena = pval
                elif pname == "raritet" and "rare" in pval.lower():
                    is_rare = True

    if napomena:
        m_y = re.search(r"\b(19[5-9]\d|20[0-2]\d)\b", napomena)
        if m_y:
            year = m_y.group(1)

    parts = [x for x in (year, label, catno) if x]
    meta = " · ".join(parts)
    is_fp = detect_explicit_first_press(naslov, napomena)
    is_sealed = detect_sealed_in_desc(naslov, napomena)
    return {
        "fp": is_fp,
        "sealed": is_sealed,
        "year": year,
        "catno": catno,
        "meta": meta,
        "rare": is_rare,
        "reissue": is_reissue_or_repress(f"{naslov} {napomena}"),
    }


def parse_woodstock(html_text, naslov):
    soup = BeautifulSoup(html_text, "html.parser")
    txt = soup.get_text("\n", strip=True)

    year, label, catno = "", "", ""
    m_y = re.search(r"Godina:\s*(19[5-9]\d|20[0-2]\d)", txt, re.I)
    if m_y:
        year = m_y.group(1)
    m_l = re.search(r"(?:Izdava[čc]|Label):\s*([^\n]{2,35})", txt, re.I)
    if m_l:
        label = clean_meta_token(m_l.group(1), 28)
    m_c = re.search(r"Katalo[šs]ki(?:\s+broj)?:\s*([^\n]{2,32})", txt, re.I)
    if m_c:
        catno = clean_meta_token(m_c.group(1), 28)

    parts = [x for x in (year, label, catno) if x]
    meta = " · ".join(parts)
    is_fp = detect_explicit_first_press(naslov, txt[:3000])
    is_sealed = detect_sealed_in_desc(naslov, txt[:2500])
    return {
        "fp": is_fp,
        "sealed": is_sealed,
        "year": year,
        "catno": catno,
        "meta": meta,
        "reissue": is_reissue_or_repress(f"{naslov} {txt[:2000]}"),
    }


def parse_ezop(html_text, naslov):
    soup = BeautifulSoup(html_text, "html.parser")
    txt = soup.get_text("\n", strip=True)

    year, country, catno = "", "", ""
    m_y = re.search(r"Godina(?:\s+izdanja)?:\s*(19[5-9]\d|20[0-2]\d)", txt, re.I)
    if m_y:
        year = m_y.group(1)
    m_d = re.search(r"Država:\s*([^\n]{2,28})", txt, re.I)
    if m_d:
        d = clean_meta_token(m_d.group(1), 24)
        country = "YU" if "jugoslav" in d.lower() else d
    m_c = re.search(r"Broj labela:\s*([^\n]{2,32})", txt, re.I)
    if m_c:
        catno = clean_meta_token(m_c.group(1), 30)

    parts = [x for x in (year, country, catno) if x]
    meta = " · ".join(parts)
    is_fp = detect_explicit_first_press(naslov, txt[:3000])
    is_sealed = detect_sealed_in_desc(naslov, txt[:2500])
    return {
        "fp": is_fp,
        "sealed": is_sealed,
        "year": year,
        "catno": catno,
        "meta": meta,
        "reissue": is_reissue_or_repress(f"{naslov} {txt[:2000]}"),
    }


PARSERS = {
    "freebird":  parse_freebird,
    "karma":     parse_karma,
    "woodstock": parse_woodstock,
    "ezop":      parse_ezop,
}


# =========================================================================
# OPCIONALNA DISCOGS VERIFIKACIJA ZA 1ST PRESS (PO KATALOŠKOM BROJU)
# =========================================================================

def verify_first_press_discogs(naslov, year, catno):
    """
    Ako imamo DISCOGS_TOKEN i kataloški broj (catno) + godinu (<= 2015),
    provjerava na Discogs API-ju je li izdanje original bez oznake Reissue/Repress
    i poklapa li se godina s Master izdanjem.
    """
    global _discogs_last_call, _discogs_used
    if not DISCOGS_TOKEN or not catno or len(catno) < 4:
        return False

    with _discogs_lock:
        if _discogs_used >= MAX_DISCOGS_CHECKS:
            return False
        wait = 1.15 - (time.time() - _discogs_last_call)
        if wait > 0:
            time.sleep(wait)
        _discogs_last_call = time.time()
        _discogs_used += 1

    try:
        artist_part = naslov.split(" - ")[0].split(" – ")[0].strip()[:40]
        params = {
            "catno": catno,
            "type": "release",
            "format": "vinyl",
            "per_page": 3,
        }
        if artist_part:
            params["q"] = artist_part
        if year:
            params["year"] = year

        r = requests.get(
            "https://api.discogs.com/database/search",
            params=params,
            headers={
                "User-Agent": "TrazimPlocuMetaBot/1.0 (+https://trazimplocu.hr)",
                "Authorization": f"Discogs token={DISCOGS_TOKEN}",
            },
            timeout=12,
        )
        if r.status_code != 200:
            return False
        results = (r.json() or {}).get("results") or []
        if not results:
            return False
        top = results[0]
        fmts = " ".join(str(x) for x in (top.get("format") or [])).lower()
        if any(bad in fmts for bad in ("reissue", "repress", "remastered", "unofficial")):
            return False

        rel_year = str(top.get("year") or "").strip()
        master_id = top.get("master_id")
        if master_id and rel_year.isdigit():
            # Provjeri godinu mastera (mora se poklapati s godinom izdanja!)
            with _discogs_lock:
                wait2 = 1.15 - (time.time() - _discogs_last_call)
                if wait2 > 0:
                    time.sleep(wait2)
                _discogs_last_call = time.time()
                _discogs_used += 1
            rm = requests.get(
                f"https://api.discogs.com/masters/{master_id}",
                headers={
                    "User-Agent": "TrazimPlocuMetaBot/1.0 (+https://trazimplocu.hr)",
                    "Authorization": f"Discogs token={DISCOGS_TOKEN}",
                },
                timeout=12,
            )
            if rm.status_code == 200:
                m_year = str((rm.json() or {}).get("year") or "").strip()
                if m_year.isdigit() and int(m_year) == int(rel_year):
                    return True
                return False
        return False
    except Exception:
        return False


def build_oznake_string(entry, is_novo_row=False):
    parts = []
    if entry.get("fp"):
        parts.append("1st_press")
    # Sealed bedž NIKAD na nova izdanja, samo na Second Hand / arhivske ploče!
    if entry.get("sealed") and not is_novo_row:
        parts.append("sealed")
    meta = (entry.get("meta") or "").strip()
    if meta:
        parts.append(meta)
    return "|".join(parts)


def load_cache():
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def save_cache(cache):
    os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, separators=(",", ":"))


def process_shop(shop_key, cache, max_items):
    cfg = SHOPS_CONFIG.get(shop_key)
    if not cfg:
        return
    csv_path = cfg["csv"]
    if not os.path.exists(csv_path):
        print(f"⚠️ [{shop_key}] CSV {csv_path} ne postoji, preskačem.", flush=True)
        return

    with open(csv_path, "r", encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader, None) or ["Naslov", "Cijena", "URL_Proizvoda", "URL_Slike", "Stanje_Medija", "Stanje_Omota", "Tip_Artikla", "Oznake"]
        rows = [(r + [""])[:8] for r in reader if len(r) >= 7]

    if len(header) < 8:
        header = (header + ["Oznake"])[:8]

    # Pronađi neobrađene retke i sortiraj od NAJSKUPLJE prema NAJJEFTINIJOJ
    todo = []
    for idx, r in enumerate(rows):
        url = r[2].strip()
        if not url or url in cache:
            continue
        try:
            prc = float(str(r[1]).replace(",", "."))
        except Exception:
            prc = 0.0
        todo.append((prc, idx, r))

    todo.sort(key=lambda x: x[0], reverse=True)
    batch = todo[:max_items]
    print(f"\n🔎 [{cfg['name']}] Ukupno={len(rows)} | Već u cacheu={len(rows) - len(todo)} | Obrađujem sada={len(batch)}", flush=True)

    parser_fn = PARSERS[shop_key]
    blocked_streak = 0
    ok_cnt = 0
    fp_cnt = 0
    se_cnt = 0
    meta_cnt = 0

    def worker(item):
        prc, idx, r = item
        url = r[2].strip()
        naslov = r[0].strip()
        html_text, status = fetch_html(url)
        if not html_text:
            return idx, url, status, None
        parsed = parser_fn(html_text, naslov)
        # Ako nemamo eksplicitni 1st_press, nije reissue, a imamo kataloški broj (i godina <= 2015 ako je poznata) -> Discogs provjera!
        yr_ok = (not parsed.get("year")) or (int(parsed["year"]) <= 2015)
        if not parsed["fp"] and not parsed.get("reissue") and parsed.get("catno") and yr_ok:
            if verify_first_press_discogs(naslov, parsed.get("year", ""), parsed["catno"]):
                parsed["fp"] = True
        return idx, url, 200, parsed

    if batch:
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            futs = [ex.submit(worker, it) for it in batch]
            for i, fut in enumerate(as_completed(futs), 1):
                idx, url, status, parsed = fut.result()
                if status == 403:
                    blocked_streak += 1
                    if blocked_streak >= 8:
                        print(f"   ⛔ [{cfg['name']}] Previše 403 odgovora — sigurno prekidam ovaj shop.", flush=True)
                        break
                    continue
                if parsed is None:
                    continue
                blocked_streak = 0
                ok_cnt += 1
                entry = {
                    "fp": bool(parsed.get("fp")),
                    "sealed": bool(parsed.get("sealed")),
                    "meta": (parsed.get("meta") or "")[:80],
                    "ts": int(time.time()),
                }
                cache[url] = entry
                if entry["fp"]:
                    fp_cnt += 1
                if entry["sealed"]:
                    se_cnt += 1
                if entry["meta"]:
                    meta_cnt += 1

                if i % 50 == 0 or i == len(batch):
                    print(f"   ⚡ [{cfg['name']}] {i}/{len(batch)} | 1stPress=+{fp_cnt} | Sealed=+{se_cnt} | Meta=+{meta_cnt}", flush=True)

    # Primijeni sav cache na CSV (uključujući i ranije keširane zapise!)
    applied = 0
    for r in rows:
        url = r[2].strip()
        if url in cache:
            is_novo = (r[4].strip().lower() == "novo")
            oz = build_oznake_string(cache[url], is_novo_row=is_novo)
            if oz:
                r[7] = oz
                applied += 1

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)

    print(f"✅ [{cfg['name']}] Zapisano {csv_path} (ukupno s oznakama: {applied}, novo obrađeno: {ok_cnt}).", flush=True)


def main():
    t0 = time.time()
    target_env = (os.environ.get("TARGET_SHOPS") or DEFAULT_SHOPS).strip().lower()
    if target_env == "all":
        shops = list(SHOPS_CONFIG.keys())
    else:
        shops = [s.strip() for s in target_env.split(",") if s.strip() in SHOPS_CONFIG]

    if not shops:
        print("❌ Nije odabran nijedan valjani shop.", flush=True)
        return

    cache = load_cache()
    print(f"🚀 Tražim Ploču Metadata Bot | Shopovi: {', '.join(shops)} | Max/shop: {MAX_PER_SHOP} | Cache: {len(cache)} | Discogs token: {'DA' if DISCOGS_TOKEN else 'NE'}", flush=True)

    for sh in shops:
        process_shop(sh, cache, MAX_PER_SHOP)
        save_cache(cache)

    print(f"\n🎉 Metadata Bot GOTOVO za {time.time() - t0:.1f}s! Ukupno u trajnom cacheu: {len(cache)} ploča (Discogs upita: {_discogs_used}).", flush=True)


if __name__ == "__main__":
    main()
