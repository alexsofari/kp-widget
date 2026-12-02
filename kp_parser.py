# kp_parser.py  —  просмотренные + «Буду смотреть» + описания и возрастной рейтинг
# pip install requests beautifulsoup4
import argparse, json, os, re, time
from datetime import datetime, timezone
import requests
from bs4 import BeautifulSoup

POSTER_SIZE = "268x402"
DETAILS_VERSION = 3
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

AGE_RE = re.compile(r"(?<!\d)(\d{1,2})\s*\+")
AGE_TOKEN_RE = re.compile(r"(\d{1,2})\s*\+")
MPAA_RE = re.compile(r"\b(NC-17|PG-13|PG|G|R)\b")
MPAA_TO_RU = {"G": "0+", "PG": "6+", "PG-13": "12+", "R": "16+", "NC-17": "18+"}


def ru_age(text):
    if not text:
        return None
    for m in AGE_RE.finditer(str(text)):
        n = int(m.group(1))
        if 0 <= n <= 21:
            return str(n) + "+"
    return None


def make_session():
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "ru-RU,ru;q=0.9"})
    return s


def fetch(s, url, tries=3):
    for attempt in range(tries):
        try:
            r = s.get(url, timeout=30)
            if "var it = " in r.text and len(r.text) < 20000:
                m = re.search(r"var it = (\{.*?\});", r.text, re.S)
                install = json.loads(m.group(1).encode().decode("unicode_escape"))["host"]
                s.get(install, timeout=30)
                r = s.get(url, timeout=30)
            if r.ok and ("/film/" in r.text or "/series/" in r.text):
                return r.text
        except Exception as e:
            print("fetch error", url, e)
        time.sleep(2 + attempt * 3)
    raise RuntimeError("Не удалось получить " + url)


def clean(t):
    return re.sub(r"\s+", " ", t or "").strip()


def extract_total(html):
    vals = []
    for m in re.finditer(r">\s*([\d\s\u00a0\u202f]+)\s*фильм[а-яё]*\s*<", html, re.I):
        raw = re.sub(r"[\s\u00a0\u202f]", "", m.group(1))
        if raw.isdigit():
            vals.append(int(raw))
    return max(vals) if vals else 0


def parse_list_page(html):
    soup = BeautifulSoup(html, "html.parser")
    items = []
    for a in soup.select('a[href^="/film/"], a[href^="/series/"]'):
        img = a.find("img")
        if not img:
            continue
        kind, fid = re.match(r"/(film|series)/(\d+)/", a["href"]).groups()
        rating = None
        for sp in a.parent.find_all("span"):
            t = sp.get_text(strip=True)
            if t.isdigit():
                rating = int(t)
                break
        cap = a.parent.find_next_sibling("a")
        title = (cap.select_one('[class*="title"]').get_text(strip=True)
                 if cap and cap.select_one('[class*="title"]') else img.get("alt", ""))
        sub = (cap.select_one('[class*="subtitle"]').get_text(strip=True)
               if cap and cap.select_one('[class*="subtitle"]') else "")
        y = re.search(r"(19|20)\d{2}", sub)
        path = re.sub(r"^.*?(get-kinopoisk-image/)", r"\1", img.get("src", ""))
        items.append({
            "id": int(fid), "type": kind, "title": title,
            "year": int(y.group(0)) if y else None, "info": sub, "rating": rating,
            "url": f"https://www.kinopoisk.ru/{kind}/{fid}/",
            "poster": "https://avatars.mds.yandex.net/" + re.sub(r"/\d+x\d+$", "/" + POSTER_SIZE, path),
        })
    pages = [int(x) for x in re.findall(r"\?page=(\d+)\"", html)]
    return items, extract_total(html), max(pages or [1])


def crawl_list(s, base, delay, drop_rating=False):
    first, total, pages = parse_list_page(fetch(s, base))
    seen = {(i["type"], i["id"]): i for i in first}
    for p in range(2, pages + 1):
        time.sleep(delay)
        got, page_total, _ = parse_list_page(fetch(s, base + f"?page={p}"))
        total = max(total, page_total)
        for i in got:
            seen.setdefault((i["type"], i["id"]), i)
        print(f"  страница {p}/{pages}: {len(got)}")
    out = list(seen.values())
    if drop_rating:
        for i in out:
            i["rating"] = None
    total = max(total, len(out))
    print(f"  итого {len(out)} | счётчик {total}")
    return out, total


LABELS = {
    "Год производства": "year_raw", "Страна": "country", "Жанр": "genre",
    "Время": "duration_raw", "Возраст": "age_raw", "Режиссер": "director",
    "Рейтинг MPAA": "mpaa_raw",
}


def info_table(soup):
    out = {}
    for el in soup.find_all(["div", "span", "li", "td"]):
        t = el.get_text(strip=True)
        if t in LABELS and LABELS[t] not in out and el.parent is not None:
            txt = clean(el.parent.get_text(" ", strip=True))
            val = clean(txt.replace(t, "", 1)).strip(" :—-")
            if val and len(val) < 220:
                out[LABELS[t]] = val
    return out


def minutes(text):
    h = re.search(r"(\d+)\s*ч", text or "")
    m = re.search(r"(\d+)\s*мин", text or "")
    total = (int(h.group(1)) * 60 if h else 0) + (int(m.group(1)) if m else 0)
    if not total:
        d = re.search(r"^(\d+)$", (text or "").strip())
        if d:
            total = int(d.group(1))
    return total or None


def standalone_age(soup, limit=3000):
    """Возраст в шапке фильма — отдельный токен вида 6+ / 18+."""
    for el in soup.find_all(["span", "div", "a", "p"], limit=limit):
        t = el.get_text(strip=True)
        if t and len(t) <= 4:
            m = AGE_TOKEN_RE.fullmatch(t)
            if m:
                n = int(m.group(1))
                if 0 <= n <= 21:
                    return str(n) + "+"
    return None


def age_near_original(soup, title_orig):
    if not title_orig:
        return None
    target = clean(title_orig).lower()
    if not target:
        return None
    for el in soup.find_all(["span", "div", "a", "h1", "h2"], limit=3000):
        t = clean(el.get_text(strip=True)).lower()
        if t and t == target:
            p = el.parent
            for _ in range(3):
                if p is None:
                    break
                a = ru_age(p.get_text(" ", strip=True))
                if a:
                    return a
                p = p.parent
    return None


def parse_details(html):
    soup = BeautifulSoup(html, "html.parser")
    out = {}

    ld = {}
    for sc in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(sc.string or sc.get_text() or "{}")
        except Exception:
            continue
        pool = data if isinstance(data, list) else [data]
        if isinstance(data, dict) and isinstance(data.get("@graph"), list):
            pool = pool + data["@graph"]
        for obj in pool:
            if isinstance(obj, dict) and str(obj.get("@type", "")).lower() in (
                    "movie", "tvseries", "creativework", "videoobject", "tvepisode"):
                ld = obj
                break
        if ld:
            break

    ld_age = None
    ld_mpaa = None
    if ld:
        out["title_orig"] = clean(ld.get("alternateName"))
        out["description"] = clean(ld.get("description"))
        cr = clean(ld.get("contentRating"))
        ld_age = ru_age(cr)
        if not ld_age and cr:
            mm = MPAA_RE.search(cr)
            if mm:
                ld_mpaa = mm.group(1)
        dm = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?", ld.get("duration") or "")
        if dm and (dm.group(1) or dm.group(2)):
            out["duration_min"] = int(dm.group(1) or 0) * 60 + int(dm.group(2) or 0)
        ar = ld.get("aggregateRating") or {}
        if isinstance(ar, dict) and ar.get("ratingValue"):
            try:
                out["kp_rating"] = round(float(str(ar["ratingValue"]).replace(",", ".")), 1)
            except Exception:
                pass
        g = ld.get("genre")
        if isinstance(g, list):
            out["genre"] = ", ".join([str(x) for x in g])
        elif isinstance(g, str):
            out["genre"] = g

    for sel in ('[class*="shortDescription"]', '[class*="tagline"]',
                '[data-tid*="short-description"]', '[class*="styles_topText"]'):
        el = soup.select_one(sel)
        if el:
            txt = clean(el.get_text(" ", strip=True))
            if 25 <= len(txt) <= 420:
                out["description"] = txt
                break

    if not out.get("description"):
        for sel in ('[itemprop="description"]', '[class*="synopsis"]',
                    '[class*="styles_paragraph"]', '[class*="film-synopsis"]'):
            el = soup.select_one(sel)
            if el:
                txt = clean(el.get_text(" ", strip=True))
                if len(txt) > 40:
                    out["description"] = txt[:700]
                    break

    if not out.get("description"):
        for attrs in ({"property": "og:description"}, {"name": "description"}):
            el = soup.find("meta", attrs=attrs)
            if el and el.get("content"):
                out["description"] = clean(el["content"])[:700]
                break

    if not out.get("title_orig"):
        for sel in ('[class*="originalTitle"]', '[class*="styles_original"]',
                    '[itemprop="alternativeHeadline"]'):
            el = soup.select_one(sel)
            if el:
                txt = clean(el.get_text(" ", strip=True))
                if txt and len(txt) < 160:
                    out["title_orig"] = txt
                    break

    table = info_table(soup)
    for k in ("country", "genre", "director"):
        if not out.get(k) and table.get(k):
            out[k] = table[k]
    if not out.get("duration_min") and table.get("duration_raw"):
        out["duration_min"] = minutes(table["duration_raw"])

    mpaa = ld_mpaa
    if not mpaa:
        mm = MPAA_RE.search(table.get("mpaa_raw") or "")
        if mm:
            mpaa = mm.group(1)
    if mpaa:
        out["mpaa"] = mpaa

    age = ru_age(table.get("age_raw"))
    if not age:
        age = ld_age
    if not age:
        age = age_near_original(soup, out.get("title_orig"))
    if not age:
        age = standalone_age(soup)
    if not age:
        for sel in ('[class*="styles_age"]', '[class*="ageRating"]',
                    '[class*="restriction"]', '[data-tid*="age"]',
                    '[itemprop="contentRating"]'):
            el = soup.select_one(sel)
            if el:
                age = ru_age(el.get("content") or el.get_text(" ", strip=True))
                if age:
                    break
    if age:
        out["age"] = age
        out["age_src"] = "ru"
    elif mpaa and MPAA_TO_RU.get(mpaa):
        out["age"] = MPAA_TO_RU[mpaa]
        out["age_src"] = "mpaa"
    else:
        out.pop("age", None)
        out.pop("age_src", None)

    out["v"] = DETAILS_VERSION
    return {k: v for k, v in out.items() if v}


def load_cache(path):
    if os.path.exists(path):
        try:
            return json.load(open(path, encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_cache(path, cache):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    json.dump(cache, open(path, "w", encoding="utf-8"), ensure_ascii=False)


def needs_refresh(d, force):
    if d is None or force:
        return True
    if d.get("v") != DETAILS_VERSION:
        return True
    if not ru_age(d.get("age")) and not d.get("mpaa"):
        return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--alias", default="alexsofari")
    ap.add_argument("--out", default="site/kp.json")
    ap.add_argument("--cache", default="cache/details.json")
    ap.add_argument("--delay", type=float, default=0.5)
    ap.add_argument("--max-details", type=int, default=900)
    ap.add_argument("--refresh-details", action="store_true")
    a = ap.parse_args()

    s = make_session()
    root_url = f"https://www.kinopoisk.ru/user/{a.alias}/movies/"

    print("Просмотренные:")
    watched, wtotal = crawl_list(s, root_url + "voted-watched/", a.delay)
    time.sleep(a.delay)
    print("Буду смотреть:")
    planned, ptotal = crawl_list(s, root_url + "planned-to-watch/", a.delay, drop_rating=True)

    cache = load_cache(a.cache)
    fetched = 0
    with_age = 0
    for m in planned:
        key = f"{m['type']}:{m['id']}"
        d = cache.get(key)
        if needs_refresh(d, a.refresh_details):
            if fetched >= a.max_details:
                d = d or {}
            else:
                try:
                    time.sleep(a.delay)
                    fresh = parse_details(fetch(s, m["url"]))
                    d = dict(d or {})
                    d.update(fresh)
                    fetched += 1
                except Exception as e:
                    print("  описание не получено:", key, e)
                    d = d or {}
                d["v"] = DETAILS_VERSION
                d["ts"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                cache[key] = d
                if fetched % 25 == 0:
                    save_cache(a.cache, cache)
                    print(f"  карточек обновлено: {fetched}")
        d = d or {}
        for k, v in d.items():
            if k not in ("ts", "v", "age_checked") and v:
                m[k] = v
        age = ru_age(m.get("age"))
        if age:
            m["age"] = age
            m.setdefault("age_src", "ru")
        else:
            m.pop("age", None)
            mp = (m.get("mpaa") or "").upper()
            if mp in MPAA_TO_RU:
                m["age"] = MPAA_TO_RU[mp]
                m["age_src"] = "mpaa"
            else:
                m.pop("age_src", None)
        if m.get("age"):
            with_age += 1
    save_cache(a.cache, cache)
    print("Обновлено карточек:", fetched, "| с возрастом:", with_age, "из", len(planned), "| в кэше:", len(cache))

    data = {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "profile": f"https://www.kinopoisk.ru/user/{a.alias}/",
        "watched_total": max(wtotal, len(watched)),
        "planned_total": max(ptotal, len(planned)),
        "items": watched,
        "planned": planned,
    }
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    json.dump(data, open(a.out, "w", encoding="utf-8"), ensure_ascii=False)
    print("Сохранено:", a.out, "| просмотрено", data["watched_total"], "| в планах", data["planned_total"])


main()
