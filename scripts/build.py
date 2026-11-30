#!/usr/bin/env python3
"""Validate the journal data and bundle it for the site.

Reads data/trip.json + data/entries.json, checks every entry, and writes
site/data.js (window.JOURNAL = {...}). The page loads data.js and photos/*.

Usage: python3 scripts/build.py
"""
import datetime
import html
import json
import math
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Food score rubric: each question 1–10; dish score = weighted average (also 1–10).
# Ambiance is recorded per meal but never counts toward the food scores.
# Weights are percent of the score (sum 100). Order = the order questions are asked/sent.
RUBRIC = {"flavour": 50, "texture": 20, "value": 20, "presentation": 10}


def dish_score(qs, eid, label):
    missing = [k for k in RUBRIC if not isinstance(qs.get(k), (int, float))]
    if missing:
        fail(f"{eid}: {label} scores missing {missing}")
    for k, v in qs.items():
        if k not in RUBRIC:
            fail(f"{eid}: unknown {label} score '{k}' (use {list(RUBRIC)})")
        if not 1 <= v <= 10:
            fail(f"{eid}: {label}.{k} must be 1–10")
    # Round half up to one decimal — must match weighted() in site/index.html.
    return math.floor(sum(qs[k] * w for k, w in RUBRIC.items()) * 10 / sum(RUBRIC.values()) + 0.5) / 10


# Local currency per US dollar (approximate, fixed for the trip). THB from the Atlas plan (Nov 11);
# TWD from converters around Nov 19, 2026. Add a currency here before using it in an entry.
FX = {"USD": 1, "THB": 33.5, "TWD": 32.9}
# The family site (Vercel). Share links and iMessage preview pages point here.
SITE = "https://mattsfoodjournal.vercel.app"


def check_amount(v, eid, label):
    if not isinstance(v, (int, float)) or v < 0:
        fail(f"{eid}: {label} must be a non-negative number")


MEALS = {"breakfast", "lunch", "dinner", "snack", "dessert", "drink", "market"}


def avg_score(vals):
    # Round half up to one decimal — must match avg() in site/index.html.
    return math.floor(sum(vals) * 10 / len(vals) + 0.5) / 10


def round1(x):
    return math.floor(x * 10 + 0.5 + 1e-9) / 10


def tagged(x, t):
    return isinstance(x, dict) and t in (x.get("tags") or [])


def meal_parts(e):
    if not isinstance(e.get("rating"), (int, float)):
        return []
    parts = [(e["rating"], 1 if tagged(e, "dessert") or tagged(e, "drink") else 2)]
    sd = e.get("sides") or {}
    if isinstance(sd.get("rating"), (int, float)):
        parts.append((sd["rating"], 1))
    else:
        parts += [(it["rating"], 1) for it in sd.get("items", []) if isinstance(it, dict) and isinstance(it.get("rating"), (int, float))]
    dz = (e.get("dessert") or {}).get("rating")
    if isinstance(dz, (int, float)):
        parts.append((dz, 1))
    parts += [(d["rating"], DRINK_WEIGHT) for d in e.get("drinks", []) if isinstance(d.get("rating"), (int, float))]
    return parts


def spot_score(e):
    # Must match spotScore() in site/index.html (the page recomputes it with live db scores).
    if e.get("meal") == "drink":
        return None
    if e.get("meal") == "market":
        rs = [it for it in e.get("items", []) if isinstance(it.get("rating"), (int, float))]
        if rs and (e.get("spread") or len(e.get("items", [])) > 1):
            return items_score(e, rs)
        return None
    parts = meal_parts(e)
    if not parts:
        return None
    return round1(sum(v * w for v, w in parts) / sum(w for _, w in parts))


def slug(s):
    # Must match slug() in site/index.html.
    s = unicodedata.normalize("NFKD", str(s)).lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def write_share_pages(entries, trip):
    """One tiny page per dish (and per item in an outing) under site/d/: Open Graph tags so iMessage shows a
    photo card ("Dish · 9.0/10"), then it forwards to the dish on the family site."""
    out = ROOT / "site/d"
    if out.exists():
        for f in out.glob("*.html"):
            f.unlink()
    out.mkdir(exist_ok=True)
    regions = trip.get("regions", {})

    def page(name, title, desc, img, target):
        h = html.escape
        url = f"{SITE}/d/{name}.html"
        og_img = f'<meta property="og:image" content="{h(SITE + "/" + img)}">\n<meta name="twitter:card" content="summary_large_image">\n' if img else ""
        (out / f"{name}.html").write_text(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{h(title)}</title>
<meta property="og:site_name" content="Dishspatch">
<meta property="og:type" content="article">
<meta property="og:title" content="{h(title)}">
<meta property="og:description" content="{h(desc)}">
<meta property="og:url" content="{h(url)}">
{og_img}<meta http-equiv="refresh" content="0; url={h(target)}">
<script>location.replace({json.dumps(target)});</script>
</head><body style="font-family:system-ui,sans-serif;background:#f4eedb;color:#12251a;padding:24px">
<p><a href="{h(target)}">{h(title)}</a></p></body></html>
""")

    for e in entries:
        where = ", ".join(x for x in [(e.get("place") or {}).get("name"), (e.get("place") or {}).get("area") or regions.get(e["region"])] if x)
        when = datetime.date.fromisoformat(e["date"]).strftime("%a %-d %b")
        desc = " · ".join(x for x in ["Dishspatch", where, when] if x)
        sc = e.get("spot", e.get("rating"))
        photo = (e.get("photos") or [{}])[0].get("src")
        page(e["id"], e["dish"] + (f" · {sc:.1f}/10" if isinstance(sc, (int, float)) else ""), desc, photo, f"/#dish-{e['id']}")
        if e.get("meal") == "market" and len(e.get("items", [])) > 1:
            for it in e["items"]:
                r = it.get("rating")
                t = it["name"] + (f" · {r:.1f}/10" if isinstance(r, (int, float)) else "") + f" · {e['dish']}"
                page(f"{e['id']}--{slug(it['name'])}", t, desc, it.get("photo") or photo, f"/#dish-{e['id']}/{slug(it['name'])}")


DRINK_WEIGHT = 0.5  # a drink counts half as much as a food item in every spot score (agreed Nov 30)


def wmean(pairs):
    return sum(r * w for r, w in pairs) / sum(w for _, w in pairs)


def items_score(e, its):
    # Item-list entries — must match itemsScore() in site/index.html. its = the scored items.
    # Spread, or 3 items or fewer: average. More than 3: top half (rounded up) 75%, bottom half 25%.
    # Drinks (tagged drink) weigh half as much as food everywhere.
    pairs = [(it["rating"], DRINK_WEIGHT if tagged(it, "drink") else 1) for it in its]
    if e.get("spread") or len(pairs) <= 3:
        x = wmean(pairs)
    else:
        s = sorted(pairs, key=lambda p: -p[0])
        k = math.ceil(len(s) / 2)
        x = 0.75 * wmean(s[:k]) + 0.25 * wmean(s[k:])
    return round1(x)


def fail(msg):
    sys.exit(f"build: {msg}")


def main():
    trip = json.loads((ROOT / "data/trip.json").read_text())
    entries = json.loads((ROOT / "data/entries.json").read_text())
    dates = {d["date"]: d for d in trip["days"]}
    ids = set()
    for e in entries:
        eid = e.get("id") or fail(f"entry without id: {e}")
        if eid in ids:
            fail(f"duplicate id {eid}")
        ids.add(eid)
        if e.get("date") not in dates:
            fail(f"{eid}: date {e.get('date')} is not a trip day")
        if not e.get("dish"):
            fail(f"{eid}: missing dish")
        if e.get("meal") and e["meal"] not in MEALS:
            fail(f"{eid}: meal must be one of {sorted(MEALS)}")
        sc = e.get("scores") or {}
        if e.get("meal") == "drink":
            # Drinks: ONE overall score, no four-question rubric.
            if "main" in sc:
                fail(f"{eid}: drinks take one overall score — use scores.overall, not scores.main")
            if "overall" in sc:
                if not isinstance(sc["overall"], (int, float)) or not 1 <= sc["overall"] <= 10:
                    fail(f"{eid}: scores.overall must be 1–10")
                e["rating"] = sc["overall"]
        elif "overall" in sc:
            fail(f"{eid}: scores.overall is for drinks only (meal: drink)")
        c = e.get("course")
        if c is not None and (e.get("meal") != "market" or c not in MEALS - {"market", "drink"}):
            fail(f"{eid}: course (the meal label for a market-style entry) must be breakfast|lunch|dinner|snack|dessert, on meal: market only")
        if "spread" in e and (e.get("meal") != "market" or e["spread"] is not True):
            fail(f"{eid}: spread: true marks a sit-down meal of several dishes, on meal: market only")
        if "drinks" in e:
            # Drinks with a meal: their own list, each scored on its own. Never put a drink in sides.
            ds = e["drinks"]
            if e.get("meal") in ("market", "drink") or not isinstance(ds, list) or not ds:
                fail(f"{eid}: drinks: [{{name, rating?, note?}}] goes on a meal entry (market items and lone drinks use their own fields)")
            for d in ds:
                if not isinstance(d, dict) or not d.get("name"):
                    fail(f"{eid}: each drink is an object with a name")
                if "rating" in d and (not isinstance(d["rating"], (int, float)) or not 1 <= d["rating"] <= 10):
                    fail(f"{eid}: drink {d['name']} rating must be 1–10")
        for it in (e.get("sides") or {}).get("items", []):
            if isinstance(it, dict) and "drink" in (it.get("tags") or []):
                fail(f"{eid}: {it['name']} is a drink: put it in drinks, not sides")
        TAGS = {"dessert", "drink", "side"}
        bad = lambda x: isinstance(x, dict) and "tags" in x and (not isinstance(x["tags"], list) or not set(x["tags"]) <= TAGS)
        if bad(e) or any(bad(it) for it in e.get("items", [])) or any(bad(it) for it in (e.get("sides") or {}).get("items", [])):
            fail(f"{eid}: tags must be a list drawn from {sorted(TAGS)}")
        if "seq" in e and not isinstance(e["seq"], int):
            fail(f"{eid}: seq (order within the day) must be an integer")
        if e.get("meal") == "market":
            # Street market: many small items, each ONE flat 1–10 score + a blurb.
            # The market's score is the average of its scored items.
            if sc:
                fail(f"{eid}: markets score each item (items[].rating), not scores")
            items = e.get("items")
            if not isinstance(items, list) or not items:
                fail(f"{eid}: a market needs items: [{{name, rating?, note?}}]")
            seen = set()
            for it in items:
                if not isinstance(it, dict) or not it.get("name"):
                    fail(f"{eid}: market items must be objects with a name")
                if it["name"] in seen:
                    fail(f"{eid}: duplicate market item {it['name']}")
                seen.add(it["name"])
                if it.get("photo") and it["photo"] not in [ph["src"] for ph in e.get("photos", [])]:
                    fail(f"{eid}: market item '{it['name']}' photo must be one of the entry's photos")
                if "scores" in it:
                    # Optional full review of one item: the four rubric questions; its rating is computed from them.
                    it["rating"] = dish_score(it["scores"], eid, f"item '{it['name']}'")
                ir = it.get("rating")
                if ir is not None and not (isinstance(ir, (int, float)) and 1 <= ir <= 10):
                    fail(f"{eid}: market item '{it['name']}' rating must be 1–10")
            rs = [it for it in items if isinstance(it.get("rating"), (int, float))]
            if rs:
                e["rating"] = items_score(e, rs)
        elif "items" in e:
            fail(f"{eid}: items are for markets only (meal: market)")
        if "main" in sc:
            e["rating"] = dish_score(sc["main"], eid, "main")
        if "sides" in sc:
            fail(f"{eid}: sides take one overall score — use sides.rating, not scores.sides")
        a = e.get("ambiance")
        if a is not None and not (1 <= a <= 10):
            fail(f"{eid}: ambiance must be 1–10")
        r = e.get("rating")
        if r is not None and not (0 <= r <= 10):
            fail(f"{eid}: rating must be 0–10")
        sides = e.get("sides")
        if sides is not None:
            if not isinstance(sides.get("items", []), list):
                fail(f"{eid}: sides.items must be a list")
            # Items are plain names, or {"name", "rating"?, "note"?} for noteworthy sides.
            for it in sides.get("items", []):
                if isinstance(it, dict):
                    if not it.get("name"):
                        fail(f"{eid}: side item without a name")
                    ir = it.get("rating")
                    if ir is not None and not (1 <= ir <= 10):
                        fail(f"{eid}: side '{it['name']}' rating must be 1–10")
                elif not isinstance(it, str):
                    fail(f"{eid}: side items must be names or objects")
            sr = sides.get("rating")
            if sr is not None and not (0 <= sr <= 10):
                fail(f"{eid}: sides.rating must be 0–10")
        # Dessert: like sides but ONE overall score — {"rating"?, "items": [names], "note"?}.
        dz = e.get("dessert")
        if dz is not None:
            if not isinstance(dz.get("items", []), list) or not all(isinstance(x, str) for x in dz.get("items", [])):
                fail(f"{eid}: dessert.items must be a list of names")
            dr = dz.get("rating")
            if dr is not None and not (1 <= dr <= 10):
                fail(f"{eid}: dessert.rating must be 1–10")
        # Legacy single price in baht → per-item price object.
        if "priceThb" in e:
            e.setdefault("price", {"currency": "THB", "main": e.pop("priceThb")})
            if e.get("priceNote"):
                e["price"]["note"] = e.pop("priceNote")
        pr = e.get("price")
        if pr is not None:
            if pr.get("currency") not in FX:
                fail(f"{eid}: price.currency must be one of {list(FX)}")
            if "main" in pr:
                check_amount(pr["main"], eid, "price.main")
            for n, a in (pr.get("sides") or {}).items():
                check_amount(a, eid, f"price.sides[{n}]")
        for p in e.get("photos", []):
            if not re.fullmatch(r"photos/[a-z0-9-]+\.jpg", p["src"]):
                fail(f"{eid}: bad photo path {p['src']}")
            if not (ROOT / p["src"]).exists():
                fail(f"{eid}: photo missing on disk {p['src']}")
        # Region defaults to the itinerary's region for that day.
        e.setdefault("region", dates[e["date"]]["region"])
        if e["region"] not in trip["regions"]:
            fail(f"{eid}: unknown region {e['region']}")
    order = {m: i for i, m in enumerate(["breakfast", "lunch", "snack", "dinner", "market", "dessert", "drink"])}
    # seq (optional) = Matt's order within a day; then time, then meal type.
    entries.sort(key=lambda e: (e["date"], e.get("seq", 0), e.get("time") or "", order.get(e.get("course") or e.get("meal"), 9)))
    for e in entries:
        sp = spot_score(e)
        if sp is not None:
            e["spot"] = sp
    write_share_pages(entries, trip)
    bundle = {"trip": trip, "rubric": RUBRIC, "fx": FX, "site": SITE, "entries": entries}
    js = "window.JOURNAL = " + json.dumps(bundle, ensure_ascii=False, indent=1) + ";\n"
    (ROOT / "site/data.js").write_text(js)
    print(f"build: {len(entries)} entries, {sum(len(e.get('photos', [])) for e in entries)} photos → site/data.js")


if __name__ == "__main__":
    main()
