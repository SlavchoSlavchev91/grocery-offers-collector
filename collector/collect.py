"""Collect weekly supermarket offers from Kaufland, Lidl, Fantastico, Billa and eBag (Bulgaria).

Writes:
  docs/offers.json  - every offer found, all stores, machine-readable
  docs/food.md      - food offers only, one line each, grouped by store/category
                      (this is the file the weekly-menu skill reads)
  docs/index.html   - small landing page with links and last-run status

Each store is collected independently: if one fails, the others are still written
and the failure is recorded in the "status" section of both files.
"""

from __future__ import annotations

import html
import json
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

DOCS = Path(__file__).resolve().parent.parent / "docs"
SOFIA = ZoneInfo("Europe/Sofia")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept-Language": "bg-BG,bg;q=0.9,en;q=0.8",
}

session = requests.Session()
session.headers.update(HEADERS)


def get(url: str, retries: int = 3) -> str:
    last = None
    for attempt in range(retries):
        try:
            r = session.get(url, timeout=60)
            r.raise_for_status()
            r.encoding = r.encoding or "utf-8"
            return r.text
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed: {last}")


def offer(store, category, name, price, old_price=None, unit=None, valid_from=None,
          valid_to=None, brand=None, note=None, url=None):
    return {
        "store": store,
        "category": category,
        "name": " ".join(str(name).split()),
        "brand": brand,
        "price_eur": price,
        "old_price_eur": old_price,
        "unit": unit,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "note": note,
        "url": url,
    }


# --------------------------------------------------------------------------- Kaufland

KAUFLAND_URL = "https://www.kaufland.bg/aktualni-predlozheniya/oferti.html"
# Categories that are food. Everything else (drinks, drogerie, toys, home...) is skipped in food.md.
KAUFLAND_FOOD = re.compile(
    r"Плодове|Месо|[Рр]иба|Млечни|Замразени|Консерви|Основни храни|Никулден|"
    r"Супер уикенд|Допълнителни предложения|Вземи 1"
)


def collect_kaufland() -> list[dict]:
    page = get(KAUFLAND_URL)
    decoder = json.JSONDecoder()
    out: list[dict] = []
    seen = set()
    for m in re.finditer(r"window\.SSR\['[^']+'\]\s*=\s*", page):
        try:
            data, _ = decoder.raw_decode(page, m.end())
        except json.JSONDecodeError:
            continue
        offer_data = (data.get("props") or {}).get("offerData") if isinstance(data, dict) else None
        if not offer_data:
            continue
        for cycle in offer_data.get("cycles", []):
            for cat in cycle.get("categories", []):
                cat_name = " ".join(cat.get("displayName", "").split())
                for o in cat.get("offers", []):
                    oid = o.get("offerId")
                    if oid in seen:
                        continue
                    seen.add(oid)
                    title = o.get("title", "")
                    subtitle = (o.get("subtitle") or "").replace("\n", " ")
                    name = f"{title} {subtitle}".strip()
                    price = o.get("price")
                    old_val = _eur(o.get("formattedOldPrice"))
                    card_price = _eur(o.get("loyaltyFormattedPrice"))
                    note = None
                    if price is None and card_price is not None:
                        # Card-only offer: the normal price fields are empty, the card price is the offer.
                        price = card_price
                        old_val = _eur(o.get("loyaltyFormattedOldPrice"))
                        note = "само с Kaufland Card"
                    elif card_price is not None and card_price != price:
                        note = f"с Kaufland Card: {card_price:.2f} €"
                    elif o.get("loyaltyDiscount"):
                        note = f"Kaufland Card: -{o['loyaltyDiscount']}%"
                    deal = " ".join((o.get("detailTitle") or "").split())
                    if re.search(r"ВЗЕМИ|\+1|БЕЗПЛАТНО", deal, re.IGNORECASE):
                        note = f"{note}, {deal}" if note else deal
                    if price is None:
                        continue
                    out.append(offer(
                        "Kaufland", cat_name, name, price, old_val, o.get("unit"),
                        o.get("dateFrom"), o.get("dateTo"),
                        note=note,
                    ))
    if not out:
        raise RuntimeError("no Kaufland offers found - page layout may have changed")
    return out


def _eur(s) -> float | None:
    if s is None:
        return None
    try:
        return float(str(s).replace("€", "").replace(",", ".").strip())
    except ValueError:
        return None


def kaufland_is_food(o: dict) -> bool:
    return bool(KAUFLAND_FOOD.search(o["category"] or ""))


# --------------------------------------------------------------------------- Lidl

LIDL_BASE = "https://www.lidl.bg"
# Food product-grid pages ("h" pages). Each page embeds its products as JSON in data-grid-data.
LIDL_FOOD_PAGES = {
    "Плодове и зеленчуци": "/h/plodove-i-zelenchutsi/h10071012",
    "Месо и месни деликатеси": "/h/meso-i-mesni-delikatesi/h10095752",
    "Риба и морски дарове": "/h/riba-i-morski-darove/h10071050",
    "Млечни продукти и яйца": "/h/mlechni-produkti-i-yaytsa/h10095761",
    "Хляб и тестени изделия": "/h/khlyab-i-testeni-izdeliya/h10096086",
    "Основни храни": "/h/osnovni-khrani/h10096095",
    "Масла, сосове и подправки": "/h/masla-sosove-i-podpravki/h10096110",
    "Охладени продукти": "/h/okhladeni-produkti/h10071020",
    "Зърнени закуски и продукти за мазане": "/h/z-rneni-zakuski-i-produkti-za-mazane/h10096153",
    "Замразени храни": "/h/zamrazeni-khrani/h10071049",
}


def _ts_to_date(ts) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(int(ts), SOFIA).date().isoformat()


def collect_lidl() -> list[dict]:
    out: list[dict] = []
    seen = set()
    errors = []
    for cat_name, path in LIDL_FOOD_PAGES.items():
        try:
            page = get(LIDL_BASE + path)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{cat_name}: {e}")
            continue
        soup = BeautifulSoup(page, "html.parser")
        for el in soup.select("[data-grid-data]"):
            try:
                d = json.loads(el["data-grid-data"])
            except (json.JSONDecodeError, KeyError):
                continue
            pid = d.get("productId") or d.get("itemId")
            if pid in seen:
                continue
            seen.add(pid)
            price = d.get("price") or {}
            if price.get("price") is None:
                continue
            note = None
            lp = d.get("lidlPlus") or []
            if lp:
                try:
                    lp_price = (lp[0].get("price") or {}).get("price")
                    note = f"Lidl Plus: {lp_price} €" if lp_price is not None else "Lidl Plus offer"
                except (AttributeError, IndexError):
                    note = "Lidl Plus offer"
            brand = (d.get("brand") or {}).get("name")
            out.append(offer(
                "Lidl", cat_name, d.get("fullTitle") or d.get("title"), price.get("price"),
                price.get("oldPrice"), (price.get("packaging") or {}).get("text"),
                _ts_to_date(d.get("storeStartDate")), _ts_to_date(d.get("storeEndDate")),
                brand=brand, note=note,
                url=LIDL_BASE + d["canonicalUrl"] if d.get("canonicalUrl") else None,
            ))
    if not out:
        raise RuntimeError("no Lidl offers found. " + "; ".join(errors))
    return out


# --------------------------------------------------------------------------- Fantastico

FANTASTICO_LIST = "https://www.fantastico.bg/special-offers"
DATE_RANGE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})\s*-\s*(\d{2})\.(\d{2})\.(\d{4})")


def _num(s: str):
    try:
        return float(s.replace(",", ".").strip())
    except ValueError:
        return None


def collect_fantastico() -> list[dict]:
    listing = get(FANTASTICO_LIST)
    soup = BeautifulSoup(listing, "html.parser")
    # The "brochure for visually impaired" pages (/special-offers/ssb/...) list every product as text.
    links = []
    for a in soup.select("a[href*='/special-offers/ssb/']"):
        href = a["href"].strip()
        if href.startswith("/"):
            href = "https://www.fantastico.bg" + href
        if href not in links:
            links.append(href)
    if not links:
        raise RuntimeError("no Fantastico text brochures linked on /special-offers")

    out: list[dict] = []
    for url in links:
        page = get(url)
        bsoup = BeautifulSoup(page, "html.parser")
        m = DATE_RANGE.search(bsoup.get_text(" ", strip=True)[:3000])
        vf = vt = None
        if m:
            d1, m1, y1, d2, m2, y2 = m.groups()
            vf, vt = f"{y1}-{m1}-{d1}", f"{y2}-{m2}-{d2}"
        for table in bsoup.find_all("table"):
            cap = table.find("caption")
            if not cap or "Детайли за продукт" not in cap.get_text():
                continue
            name = cap.get_text(" ", strip=True).split(":", 1)[-1].strip()
            for tr in table.find_all("tr"):
                cells = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
                low = [c.lower() for c in cells]
                if "предишна цена" not in low or "нова цена" not in low:
                    continue
                try:
                    old = _num(cells[low.index("предишна цена") + 1])
                    new = _num(cells[low.index("нова цена") + 1])
                except IndexError:
                    continue
                if new is None:
                    continue
                unit = cells[0] or None
                color = cells[1] if len(cells) > 1 else ""
                # Fantastico stores are in price zones (Червен / Син / Зелен); each row is for one zone.
                note = f"зона: {color}" if color else None
                out.append(offer(
                    "Fantastico", f"Брошура {vf} - {vt}", name, new,
                    old if old != new else None, unit, vf, vt,
                    note=note, url=url,
                ))
    if not out:
        raise RuntimeError("Fantastico text brochure found but no products parsed - layout may have changed")
    return out


# --------------------------------------------------------------------------- Billa

BILLA_BASE = "https://ssbbilla.site"  # Billa's official text brochure (for visually impaired readers)
BILLA_PAGES = ["/catalog/sedmichna-broshura", "/catalog/predstoyashta-broshura"]  # current + upcoming
BILLA_VALID = re.compile(r"от\s+\S+\s+(\d{2})\.(\d{2})\.?\s*(?:(\d{4}))?.{0,5}?до\s+\S+\s+(\d{2})\.(\d{2})\.(\d{4})")
PRICE_NUM = re.compile(r"^\d+(?:[.,]\d+)?$")


def collect_billa() -> list[dict]:
    out: list[dict] = []
    errors = []
    for path in BILLA_PAGES:
        try:
            page = get(BILLA_BASE + path)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{path}: {e}")
            continue
        soup = BeautifulSoup(page, "html.parser")
        text = " ".join(soup.get_text(" ").split())
        vf = vt = None
        m = BILLA_VALID.search(text)
        if m:
            d1, m1, y1, d2, m2, y2 = m.groups()
            vf, vt = f"{y1 or y2}-{m1}-{d1}", f"{y2}-{m2}-{d2}"
        label = "Текуща брошура" if "sedmichna" in path else "Предстояща брошура"
        for prod in soup.select("div.product"):
            name_el = prod.select_one(".actualProduct")
            if not name_el:
                continue
            name = " ".join(name_el.get_text(" ").split())
            nums = [_num(s.get_text()) for s in prod.select("span.price") if PRICE_NUM.match(s.get_text().strip())]
            nums = [n for n in nums if n is not None]
            if not name or not nums:
                continue
            new = nums[-1]
            old = nums[0] if len(nums) >= 2 and nums[0] != new else None
            note = "само с Billa Card" if "billa card" in name.lower() else None
            out.append(offer("Billa", f"{label} {vf} - {vt}", name, new, old, None, vf, vt,
                             note=note, url=BILLA_BASE + path))
    if not out:
        raise RuntimeError("no Billa offers parsed. " + "; ".join(errors))
    return out


# --------------------------------------------------------------------------- eBag

EBAG_URL = "https://ebag.bg/categories/offers-products/json?mode=promo&page={page}"
# eBag top-level categories that are not food; skipped in food.md (kept in offers.json).
EBAG_NON_FOOD = re.compile(
    r"Напитки|Алкохол|Вино|Бира|Козметика|Дрогерия|Хигиена|Домакин|Дом |За дома|Бебе|Животни|"
    r"Аптека|Здраве|Цветя|Сладко|Снакс|Играчки|Офис|Техника"
)


def _ebag_period(s: str | None):
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})\s*-\s*(\d{2})/(\d{2})/(\d{4})", s or "")
    if not m:
        return None, None
    d1, m1, y1, d2, m2, y2 = m.groups()
    return f"{y1}-{m1}-{d1}", f"{y2}-{m2}-{d2}"


def collect_ebag(max_pages: int = 150) -> list[dict]:
    out: list[dict] = []
    session.headers["X-Requested-With"] = "XMLHttpRequest"
    try:
        for page in range(1, max_pages + 1):
            data = json.loads(get(EBAG_URL.format(page=page)))
            for x in data.get("results", []):
                cat = (x.get("seo_category") or "").split("/")[0] or None
                vf, vt = _ebag_period(x.get("promo_period"))
                price = _num(str(x.get("price_promo_eur") or x.get("current_price_eur") or ""))
                old = _num(str(x.get("price_eur") or ""))
                if price is None:
                    continue
                brand = x.get("brand")
                if isinstance(brand, dict):
                    brand = brand.get("name")
                notes = []
                if x.get("country_of_origin"):
                    notes.append(f"произход: {x['country_of_origin']}")
                if x.get("is_bio"):
                    notes.append("био")
                if not x.get("is_available", True):
                    notes.append("изчерпан")
                out.append(offer(
                    "eBag", cat, x.get("name"), price, old if old != price else None,
                    x.get("unit_weight_text"), vf, vt, brand=brand,
                    note=", ".join(notes) or None,
                    url=f"https://ebag.bg/{x['url_slug']}/{x['id']}" if x.get("url_slug") else None,
                ))
            if not data.get("next"):
                break
            time.sleep(0.5)  # be polite: ~90 pages per run
    finally:
        session.headers.pop("X-Requested-With", None)
    if not out:
        raise RuntimeError("no eBag offers returned")
    return out


def ebag_is_food(o: dict) -> bool:
    return not EBAG_NON_FOOD.search(o["category"] or "")


# --------------------------------------------------------------------------- output

def fmt_price(o):
    p = f"{o['price_eur']:.2f} €" if isinstance(o["price_eur"], (int, float)) else str(o["price_eur"])
    if isinstance(o.get("old_price_eur"), (int, float)):
        p += f" (преди {o['old_price_eur']:.2f} €)"
    return p


def write_outputs(results: dict, status: dict, generated: str):
    DOCS.mkdir(parents=True, exist_ok=True)
    all_offers = [o for store in results.values() for o in store]
    (DOCS / "offers.json").write_text(
        json.dumps({"generated": generated, "status": status, "offers": all_offers},
                   ensure_ascii=False, indent=1),
        encoding="utf-8",
    )

    header = [
        f"Generated: {generated} (Europe/Sofia)",
        "Status: " + "; ".join(f"{s}: {st}" for s, st in status.items()),
        "Format: name | price (old price) | unit | valid from - to | note",
    ]

    all_lines = ["# Weekly food offers - Kaufland, Lidl, Fantastico, Billa, eBag (Sofia)", ""] + header
    store_pages = []
    for store, offers in results.items():
        body = store_food_lines(store, offers)
        all_lines += [""] + body
        slug = store.lower()
        page_lines = [f"# {store} - food offers", ""] + header + [""] + body
        _write_text_page(DOCS / f"food-{slug}.html", f"{store} food offers", page_lines)
        store_pages.append((store, f"food-{slug}.html", status.get(store, "")))
    (DOCS / "food.md").write_text("\n".join(all_lines) + "\n", encoding="utf-8")

    rows = "".join(
        f"<li><a href='{href}'>{html.escape(store)}</a>: {html.escape(st)}</li>"
        for store, href, st in store_pages
    )
    (DOCS / "index.html").write_text(
        "<!doctype html><meta charset='utf-8'><title>Grocery offers</title>"
        "<h1>Weekly grocery offers</h1>"
        f"<p>Last run: {html.escape(generated)} (Europe/Sofia)</p>"
        f"<p>Food offers per store:</p><ul>{rows}</ul>"
        "<p>All stores in one file: <a href='food.md'>food.md</a> &middot; "
        "raw data: <a href='offers.json'>offers.json</a></p>",
        encoding="utf-8",
    )
    (DOCS / ".nojekyll").write_text("", encoding="utf-8")


# Non-food words for stores whose offers have no usable category (Fantastico, Billa) - case-insensitive.
NON_FOOD = re.compile(
    r"препарат|почистващ|перилен|прах за пране|омекотител|капсули за пране|таблетки за съдомиялна|"
    r"шампоан|балсам за коса|душ гел|сапун|паста за зъби|четка за зъби|дезодорант|крем за|лосион|"
    r"превръзки|тампони|пелени|мокри кърпи|тоалетна хартия|кухненска ролка|салфетки|торби|фолио|"
    r"храна за кучета|храна за котки|за котки|за кучета|котешка|кучешка|"
    r"бира|вино|водка|уиски|ракия|джин|ром |ликьор|шампанско|пенливо|"
    r"напитка|газирана|енергийна|кола |сок |нектар|вода |минерална|"
    r"шоколад|бонбони|вафла|бисквити|чипс|снакс|желирани|дъвки|кроасан с какао|"
    r"кафе|капсули|чай |"
    r"батерии|свещ|играчка|чорапи|гирлянд|играчки|"
    # baby/infant products and accessories (the family's children are 5 and 7)
    r"биберон|шише |лъжичка|дозатор|залъгалка|тоалетно мляко|мляко за след слънце|"
    r"адаптирано мляко|преходно|nan \d|\d+м\+|пюре hipp|пюре bebivita|пюре bionino|пюре gerber|"
    r"пюре bebelan|пюре бебелан|bebivita|bionino|gerber|bebelan|бебелан|hipp|organix|"
    r"за гризачи|сено |животни",
    re.IGNORECASE,
)


def is_food(store: str, o: dict) -> bool:
    if not isinstance(o.get("price_eur"), (int, float)):
        return False
    if store == "Kaufland" and not kaufland_is_food(o):
        return False
    if store == "eBag" and not ebag_is_food(o):
        return False
    return not NON_FOOD.search(f" {o['name']} ")


def store_food_lines(store: str, offers: list[dict]) -> list[str]:
    offers = [o for o in offers if is_food(store, o)]
    if store == "Fantastico":
        offers = merge_fantastico_zones(offers)
    lines = [f"## {store} ({len(offers)} food offers)"]
    by_cat: dict[str, list] = {}
    for o in offers:
        by_cat.setdefault(o["category"] or "Брошура", []).append(o)
    for cat, items in by_cat.items():
        lines += ["", f"### {cat}"]
        for o in sorted(items, key=lambda x: x["name"]):
            parts = [o["name"], fmt_price(o), o.get("unit") or "",
                     f"{o.get('valid_from') or '?'} - {o.get('valid_to') or '?'}"]
            if o.get("note"):
                parts.append(o["note"])
            lines.append("- " + " | ".join(parts))
    return lines


def merge_fantastico_zones(offers: list[dict]) -> list[dict]:
    """Fantastico lists each product once per price zone. Merge into one line per product."""
    merged: dict[tuple, dict] = {}
    for o in offers:
        key = (o["name"], o["valid_from"], o["valid_to"])
        zone = (o.get("note") or "").replace("зона: ", "") or "?"
        if key not in merged:
            m = dict(o)
            m["_zones"] = {}
            merged[key] = m
        merged[key]["_zones"][zone] = (o["price_eur"], o.get("old_price_eur"))
    out = []
    for m in merged.values():
        zones = m.pop("_zones")
        prices = {p for p, _ in zones.values()}
        if len(prices) == 1:
            m["note"] = "същата цена във всички зони" if len(zones) > 1 else f"зона: {next(iter(zones))}"
        else:
            m["note"] = "по зони: " + ", ".join(f"{z} {p:.2f} €" for z, (p, _) in sorted(zones.items()))
            red = zones.get("Червен")
            if red:
                m["price_eur"], m["old_price_eur"] = red
        out.append(m)
    return out


def _write_text_page(path: Path, title: str, lines: list[str]):
    path.write_text(
        "<!doctype html><html lang='bg'><meta charset='utf-8'>"
        f"<title>{html.escape(title)}</title><body><pre>"
        + html.escape("\n".join(lines))
        + "</pre></body></html>\n",
        encoding="utf-8",
    )


def main() -> int:
    generated = datetime.now(SOFIA).strftime("%Y-%m-%d %H:%M")
    collectors = {
        "Kaufland": collect_kaufland,
        "Lidl": collect_lidl,
        "Fantastico": collect_fantastico,
        "Billa": collect_billa,
        "eBag": collect_ebag,
    }
    results, status = {}, {}
    for store, fn in collectors.items():
        try:
            offers = fn()
            results[store] = offers
            status[store] = f"ok, {len(offers)} offers"
        except Exception as e:  # noqa: BLE001
            results[store] = []
            status[store] = f"FAILED: {e}"
        print(f"{store}: {status[store]}", flush=True)
    write_outputs(results, status, generated)
    # Fail the workflow only if every store failed, so a single broken store still publishes the rest.
    return 0 if any(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
