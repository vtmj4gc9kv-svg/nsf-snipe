import contextlib, io, json, os, random, re, time
import requests
from pathlib import Path
from playwright.sync_api import sync_playwright
import vinted_bot as b
import vinted_server as server

VERSION = 2
EXTRA = {
    "clothing": ["cardigan", "knit", "jumper", "crewneck"],
    "accessories": ["börse", "borse", "purse", "täschchen", "portmonee"],
}
STATS = {}

JS = r"""() => {
  const re = /^product-item-id-\d+$/;
  const out = [];
  for (const a of document.querySelectorAll('a[href*="/items/"]')) {
    let el = a;
    while (el && !re.test((el.dataset && el.dataset.testid) || '')) el = el.parentElement;
    if (!el) continue;
    const img = el.querySelector('img[alt]');
    out.push({href: a.getAttribute('href') || '', alt: img ? img.getAttribute('alt') : '', text: el.innerText || ''});
  }
  return out;
}"""


def send_webpush(title, body, url):
    key = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    subs = [os.environ.get(f"PUSH_SUB_{i}", "").strip() for i in range(1, 5)]
    subs = [x for x in subs if x]
    if not key or not subs:
        count("push_ohne_konfiguration")
        return
    try:
        from pywebpush import webpush
    except Exception as e:
        STATS["push_fehler_import"] = repr(e)[:150]
        return
    payload = json.dumps({"title": title, "body": body, "url": url})
    for sub in subs:
        try:
            webpush(subscription_info=json.loads(sub), data=payload, vapid_private_key=key,
                    vapid_claims={"sub": "https://github.com/vtmj4gc9kv-svg/nsf-snipe"}, ttl=3600)
            count("push_ok")
        except Exception as e:
            count("push_fehler")
            STATS["push_letzter_fehler"] = repr(e)[:200]


def push(hit):
    body = f"{hit['brand']}: {hit['title']}\n{hit['price']:.2f} EUR, Gr. {hit['size'] or '-'}"
    send_webpush("MYTHIC " + hit["category"], body, hit["url"])
    topic = os.environ.get("NTFY_TOPIC", "")
    if topic:
        try:
            requests.post(f"https://ntfy.sh/{topic}", data=("MYTHIC " + hit["category"] + " - " + body).encode("utf-8"),
                          headers={"Click": hit["url"]}, timeout=10)
        except Exception as e:
            print("ntfy-Fehler:", e)


def count(key):
    STATS[key] = STATS.get(key, 0) + 1


def get_cond(alt, text):
    m = re.search(r"Zustand:\s*(.+?)(?:,\s*Größe:|,\s*\d[\d.]*\s*€|$)", alt)
    raw = m.group(1) if m else text
    return b.parse_condition(raw.replace(",", ""))


def evaluate_item(cat, brand, it):
    c = b.CATEGORIES[cat]
    alt, text = it["alt"] or "", it["text"] or ""
    title = re.split(r",\s*(?:Marke|Brand)\s*:", alt)[0].strip() or text.strip().split("\n")[0]
    bm = re.search(r"Marke:\s*(.+?),\s*(?:Zustand|Größe|\d)", alt)
    item_brand = (bm.group(1) if bm else text.strip().split("\n")[0]).lower()
    if not any(re.search(rf"(?<!\w){re.escape(a)}(?!\w)", item_brand) for a in b.BRANDS[brand]):
        return "x_brand", None
    tl = title.lower()
    if not any(k in tl for k in c["keywords"] + EXTRA[cat]):
        return "x_keyword", None
    if cat == "clothing" and any(k in tl for k in b.ACCESSORY_WORDS):
        return "x_accessory_word", None
    sm = re.search(r"Größe:\s*([^,]+)", alt) or re.search(r"^\s*(.+?)\s*·", text, re.M)
    size = sm.group(1).strip() if sm else ""
    if c["sizes"]:
        m2 = re.search(r"\b(XXS|XS|S|M|L|XL)\b", size.upper())
        if not m2 or m2.group(1) not in c["sizes"]:
            return "x_size", None
        size = m2.group(1)
    cond = get_cond(alt, text)
    price = b.parse_price(alt) or b.parse_price(text)
    if cond is None or price is None:
        return "x_cond_or_price_missing", None
    rarity = b.classify(cat, price, cond)
    if not rarity:
        return "x_rarity", None
    return "ok_" + rarity, {"category": cat, "rarity": rarity, "brand": brand, "title": title[:100],
                            "size": size, "condition": cond, "price": price}


def scan_brand2(page, cat, brand, seen, notify_ok):
    c = b.CATEGORIES[cat]
    page.goto(f"{b.BASE_URL}/catalog?search_text={b.quote_plus(brand)}&order=newest_first&price_to={c['max']}", wait_until="domcontentloaded")
    try:
        page.click("#onetrust-accept-btn-handler", timeout=1500)
    except Exception:
        pass
    try:
        page.wait_for_selector('[data-testid^="product-item-id-"] img', timeout=15000)
    except Exception:
        print(f"No items for {brand} (keine Karten)")
        return
    for it in page.evaluate(JS):
        href = it["href"]
        m = re.search(r"/items/(\d+)", href)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        count("neu_gesehen")
        status, hit = evaluate_item(cat, brand, it)
        count(status)
        if hit:
            path = href.split("?")[0]
            hit["url"] = path if path.startswith("http") else b.BASE_URL + path
            server.add_hit(hit)
            if notify_ok and hit["rarity"] == "mythic":
                push(hit)


if os.environ.get("PUSH_TEST") == "true":
    Path("data").mkdir(exist_ok=True)
    send_webpush("NSF Snipebot", "Test-Push funktioniert", "https://vtmj4gc9kv-svg.github.io/nsf-snipe/")
    Path("data/debug.txt").write_text(json.dumps(STATS, indent=1, sort_keys=True))
    raise SystemExit(0)


DATA = Path("data")
DATA.mkdir(exist_ok=True)
HITS = DATA / "hits.json"
server.HITS_FILE = HITS
t0 = int(time.time())
first = not b.SEEN_FILE.exists()
raw = {} if first else json.loads(b.SEEN_FILE.read_text())
if isinstance(raw, list):
    raw = {"clothing": raw}
if raw.get("_v") != VERSION:
    raw, first = {}, True
seen_by = {cat: set(raw.get(cat, [])) for cat in b.CATEGORIES}
quiet = {cat: first or cat not in raw for cat in b.CATEGORIES}
old_ids = sum(len(v) for v in seen_by.values())
buf, total = io.StringIO(), 0
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, args=["--disable-dev-shm-usage"])
    ctx = browser.new_context(locale="de-DE")
    page = ctx.new_page()
    page.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font") else r.continue_())
    with contextlib.redirect_stdout(buf):
        for cat, cfg in b.CATEGORIES.items():
            for brand in cfg["brands"]:
                total += 1
                try:
                    scan_brand2(page, cat, brand, seen_by[cat], not quiet[cat])
                except Exception as e:
                    print(f"No items for {brand} (error: {e})")
                time.sleep(random.uniform(2, 4))
    browser.close()
(DATA / "debug.txt").write_text(json.dumps(STATS, indent=1, sort_keys=True))
blocked = buf.getvalue().count("No items for")
hits = json.loads(HITS.read_text()) if HITS.exists() else []
cut = time.time() - 3 * 86400
HITS.write_text(json.dumps([h for h in hits if h["ts"] > cut]))
(DATA / "status.json").write_text(json.dumps({"last_run": int(time.time()), "blocked": blocked, "total": total}))
out = {c: sorted(v)[-20000:] for c, v in seen_by.items()}
out["_v"] = VERSION
b.SEEN_FILE.write_text(json.dumps(out))
new_ids = sum(len(v) for v in seen_by.values()) - old_ids
new_hits = sum(1 for h in hits if h["ts"] >= t0)
print(f"scanned {total}, blocked {blocked}, new ids {new_ids}, new hits {new_hits}, in list {len(hits)}")
