# Grocery offers collector

Collects the weekly offers from **Kaufland**, **Lidl**, **Fantastico**, **Billa** and **eBag** (Bulgaria) every Friday evening
and publishes them on GitHub Pages, so Claude's weekly-menu task can read them.

| Output | What it is |
|---|---|
| `docs/food.md` | Food offers only, one line per product, grouped by store and category. Read by the menu skill. |
| `docs/offers.json` | Every offer from all five stores (incl. non-food), machine-readable. |
| `docs/index.html` | Landing page with last-run status. |

## How each store is read

- **Kaufland**: the offers page embeds all offers as JSON (`window.SSR[...]`) with categories and dates.
- **Lidl**: the food product-grid pages (`/h/...`) embed each product as JSON in `data-grid-data`.
- **Fantastico**: the "brochure for visually impaired" pages (`/special-offers/ssb/...`) list every product
  as a text table. Fantastico has price zones (Червен / Син / Зелен); each line says which zone it's for.
- **Billa**: Billa's official text brochure for visually impaired readers (`ssbbilla.site`), current and upcoming week.
- **eBag** (online delivery): the JSON feed behind its promo page, ~20 products per page, ~90 pages per run.
  Each line includes country of origin where eBag gives it.

No headless browser is needed. If one store fails, the others are still published and the failure shows in
the Status section of `food.md`.

## Schedule

`.github/workflows/collect.yml` runs Friday ~18:17 Sofia time, with a backup run Saturday ~03:17.
Use **Actions → Collect grocery offers → Run workflow** to run it by hand.

## Run locally

```bash
pip install -r requirements.txt
python collector/collect.py
```

## Maintenance

If a store changes its website, that store's status will show `FAILED`. The collector functions are
`collect_kaufland`, `collect_lidl`, `collect_fantastico`, `collect_billa` and `collect_ebag` in `collector/collect.py`; the Lidl food
category pages are listed in `LIDL_FOOD_PAGES`.
