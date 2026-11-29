import contextlib, io, json, random, textwrap, time
from pathlib import Path
from playwright.sync_api import sync_playwright
import vinted_bot as b
import vinted_server as server

DBG = []

def add(label, value, width=105):
    text = f"{label}: {value}"
    DBG.extend(textwrap.wrap(text, width) or [label + ":"])

def explain(page, cat, brand, n=3):
    c = b.CATEGORIES[cat]
    page.goto(f"{b.BASE_URL}/catalog?search_text={b.quote_plus(brand)}&order=newest_first&price_to={c['max']}", wait_until="domcontentloaded")
    try:
        page.wait_for_selector('a[href*="/items/"]', timeout=15000)
    except Exception:
        DBG.append(f"{cat} {brand}: keine Artikel gefunden")
        return
    page.wait_for_timeout(4000)
    DBG.append(f"== {cat} {brand} | URL: {page.url} | Titel: {page.title()} ==")
    add("Body", page.inner_text("body")[:250].replace("\n", " | "))
    links = page.query_selector_all('a[href*="/items/"]')
    DBG.append(f"Artikel-Links: {len(links)}")
    for i, link in enumerate(links[:n], 1):
        info = link.evaluate("""el => {
            const p = el.parentElement, g = p ? p.parentElement : null;
            const attrs = {};
            for (const a of el.attributes) attrs[a.name] = a.value.slice(0, 150);
            return {attrs: attrs, own: el.innerText.slice(0, 120),
                    p1: p ? p.innerText.slice(0, 150) : "", p2: g ? g.innerText.slice(0, 150) : "",
                    html: (g || p || el).outerHTML.slice(0, 900)};
        }""")
        DBG.append(f"-- Artikel {i} --")
        add("attrs", json.dumps(info["attrs"], ensure_ascii=False))
        add("eigener Text", repr(info["own"]))
        add("Eltern-1 Text", repr(info["p1"]))
        add("Eltern-2 Text", repr(info["p2"]))
        add("HTML", info["html"])

DATA = Path("data")
DATA.mkdir(exist_ok=True)
HITS = DATA / "hits.json"
server.HITS_FILE = HITS
t0 = int(time.time())
first = not b.SEEN_FILE.exists()
raw = {} if first else json.loads(b.SEEN_FILE.read_text())
if isinstance(raw, list):
    raw = {"clothing": raw}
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
                    b.scan_brand(page, cat, brand, seen_by[cat], not quiet[cat])
                except Exception as e:
                    print(f"No items for {brand} (error: {e})")
                time.sleep(random.uniform(2, 4))
    explain(page, "clothing", "Prada")
    explain(page, "accessories", "Gucci")
    browser.close()
(DATA / "debug.txt").write_text("\n".join(DBG))
blocked = buf.getvalue().count("No items for")
hits = json.loads(HITS.read_text()) if HITS.exists() else []
cut = time.time() - 3 * 86400
HITS.write_text(json.dumps([h for h in hits if h["ts"] > cut]))
(DATA / "status.json").write_text(json.dumps({"last_run": int(time.time()), "blocked": blocked, "total": total}))
b.SEEN_FILE.write_text(json.dumps({c: sorted(v)[-20000:] for c, v in seen_by.items()}))
new_ids = sum(len(v) for v in seen_by.values()) - old_ids
new_hits = sum(1 for h in hits if h["ts"] >= t0)
print(f"scanned {total}, blocked {blocked}, new ids {new_ids}, new hits {new_hits}, in list {len(hits)}")
