import csv
import re
import time
import requests
from bs4 import BeautifulSoup

try:
    from curl_cffi import requests as cffi_requests
except Exception:
    cffi_requests = None

try:
    import cloudscraper
except Exception:
    cloudscraper = None

BASE_URL = "https://tarantula.ba"
CAT_URL = "https://tarantula.ba/index.php?controller=category&id_category=34&page={page}"
CSV_OUT = "katalog_tarantula.csv"
BAM_TO_EUR = 1.95583

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "hr-HR,hr;q=0.9,bs;q=0.8,en;q=0.7",
}

NON_VINYL_RE = re.compile(
    r"\b(CD|DVD|BLU[\-\s]?RAY|KASETA|CASSETTE|MC|MAJICA|T[\-\s]?SHIRT|KNJIGA|STRIP|POSTER|FIGURE|FIGURA)\b",
    re.IGNORECASE,
)


def make_backends():
    backends = []
    if cffi_requests is not None:
        try:
            s_cffi = cffi_requests.Session(impersonate="chrome")
            s_cffi.headers.update(HEADERS)
            backends.append(("curl_cffi", s_cffi))
        except Exception:
            pass
    if cloudscraper is not None:
        try:
            s_cs = cloudscraper.create_scraper(browser={"browser": "chrome", "platform": "windows", "mobile": False})
            s_cs.headers.update(HEADERS)
            backends.append(("cloudscraper", s_cs))
        except Exception:
            pass
    s_req = requests.Session()
    s_req.headers.update(HEADERS)
    backends.append(("requests", s_req))
    return backends


def parse_price_eur(raw_text):
    if not raw_text:
        return None
    txt = raw_text.replace("\xa0", " ").strip()
    m = re.search(r"(\d[\d\.\s]*[,\.]\d{2}|\d+)", txt)
    if not m:
        return None
    num_str = m.group(1).replace(" ", "")
    if "," in num_str and "." in num_str:
        num_str = num_str.replace(".", "").replace(",", ".")
    elif "," in num_str:
        num_str = num_str.replace(",", ".")
    try:
        val = float(num_str)
    except ValueError:
        return None
    if val <= 0:
        return None
    eur = val if ("EUR" in txt.upper() or "€" in txt) else (val / BAM_TO_EUR)
    return f"{eur:.2f}"


def detect_format(title):
    t = title.upper()
    if re.search(r'\b7[\"\'\s]?|\bSINGL\b|\bSINGLE\b', t):
        return 'Singl 7"'
    if re.search(r'\b12[\"\'\s]?|\bMAXI\b', t):
        return 'Maxi 12"'
    return "LP"


def fetch_page(backends, url):
    last_info = ""
    for bname, sess in backends:
        for attempt in range(2):
            try:
                r = sess.get(url, timeout=25)
                if r.status_code == 200 and ("js-product-miniature" in r.text or "product_name" in r.text):
                    return r.text, bname
                t_m = re.search(r"<title[^>]*>(.*?)</title>", r.text, re.I | re.S)
                t_str = re.sub(r"\s+", " ", t_m.group(1)).strip() if t_m else ""
                last_info = f"{bname} HTTP={r.status_code} len={len(r.text)} title='{t_str[:60]}'"
            except Exception as e:
                last_info = f"{bname} ERR={e}"
            time.sleep(1.5)
    print(f"[WARN] Nema kartica na {url} ({last_info})")
    return None, None


def main():
    t0 = time.time()
    backends = make_backends()

    rows = []
    seen_ids = set()
    greske = 0
    skipped_oos = 0
    skipped_nonvinyl = 0

    for page in range(1, 50):
        url = CAT_URL.format(page=page)
        html, used_backend = fetch_page(backends, url)
        if html is None:
            if page == 1:
                greske += 1
            break

        soup = BeautifulSoup(html, "html.parser")
        cards = soup.select("#js-product-list article.js-product-miniature, article.js-product-miniature")
        if not cards:
            break

        new_on_page = 0
        for card in cards:
            pid = (card.get("data-id-product") or "").strip()
            name_a = card.select_one("a.product_name")
            if not name_a:
                continue

            title = (name_a.get("title") or name_a.get_text(" ", strip=True) or "").strip()
            title = re.sub(r"\s+", " ", title)
            href = (name_a.get("href") or "").strip()
            if not title or not href:
                continue

            uid = pid or href
            if uid in seen_ids:
                continue
            seen_ids.add(uid)
            new_on_page += 1

            add_btn = card.select_one("button.add-to-cart, button[data-button-action='add-to-cart']")
            flags_txt = " ".join(f.get_text(" ", strip=True).lower() for f in card.select(".product-flag li, .product-flags li"))
            if (
                not add_btn
                or add_btn.has_attr("disabled")
                or "out-of-stock" in flags_txt
                or "rasprod" in flags_txt
                or "nema na" in flags_txt
            ):
                skipped_oos += 1
                continue

            if NON_VINYL_RE.search(title) and not re.search(r"\b(LP|2LP|3LP|VINYL|VINIL)\b", title, re.IGNORECASE):
                skipped_nonvinyl += 1
                continue

            price_el = card.select_one(".product-price-and-shipping .price, .price")
            price_eur = parse_price_eur(price_el.get_text(" ", strip=True) if price_el else "")
            if not price_eur:
                continue

            img_el = card.select_one("img")
            img_url = ""
            if img_el:
                img_url = (img_el.get("data-full-size-image-url") or img_el.get("src") or "").strip()
                if img_url.startswith("/"):
                    img_url = BASE_URL + img_url

            sku = f"TAR-{pid}" if pid else f"TAR-{abs(hash(href)) % 1000000}"
            fmt = detect_format(title)

            rows.append({
                "SKU": sku,
                "Naziv": title,
                "Cijena": price_eur,
                "URL": href,
                "Slika": img_url,
                "Stanje_Ploce": "Novo",
                "Stanje_Medija": "M",
                "Stanje_Omota": "M",
                "Format": fmt,
            })

        print(f"Stranica {page} ({used_backend}): {len(cards)} kartica, novih={new_on_page}, ukupno_ok={len(rows)}")

        next_link = soup.select_one("a.next.js-search-link:not(.disabled), nav.pagination a[rel='next']")
        if not next_link or new_on_page == 0:
            break
        time.sleep(0.5)

    if rows and greske == 0:
        fieldnames = ["SKU", "Naziv", "Cijena", "URL", "Slika", "Stanje_Ploce", "Stanje_Medija", "Stanje_Omota", "Format"]
        with open(CSV_OUT, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        print(f"GOTOVO: {len(rows)} ploča zapisano u {CSV_OUT} (oos={skipped_oos}, nonvinyl={skipped_nonvinyl}) za {time.time()-t0:.1f}s")
    else:
        print(f"[WARN] Preskočeno prepisivanje CSV-a (greske={greske}, rows={len(rows)})")


if __name__ == "__main__":
    main()