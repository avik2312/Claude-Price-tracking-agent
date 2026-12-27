import json, os, re, datetime as dt
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
from pywebpush import webpush

SYM = {"EUR": "€", "GBP": "£", "USD": "$"}
CLOSE = 1.05  # within 5% of the 12-month low

def num(s): return float(str(s).replace(",", ""))

def structured(page, cur):
    for text in page.locator('script[type="application/ld+json"]').all_text_contents():
        try: stack = [json.loads(text)]
        except ValueError: continue
        while stack:
            n = stack.pop()
            if isinstance(n, list): stack += n
            elif isinstance(n, dict):
                if n.get("priceCurrency") == cur and n.get("price"): return num(n["price"])
                stack += n.values()
    for p in ("og", "product"):
        a = page.locator(f'meta[property="{p}:price:amount"]')
        c = page.locator(f'meta[property="{p}:price:currency"]')
        if a.count() and c.count() and c.first.get_attribute("content") == cur:
            return num(a.first.get_attribute("content"))

def visible(page, cur):
    """Fallback: the first price shown after the product heading."""
    body = page.inner_text("body")
    head = page.locator("h1").first.inner_text().strip()
    at = body.lower().find(head.lower())
    if at < 0: return None
    near = body[at:at + 300]
    money = re.escape(SYM[cur]) + r"\s?([\d,]+(?:\.\d\d)?)"
    m = re.search(r"Now\s*" + money, near, re.I) or re.search(money, near)
    return num(m.group(1)) if m else None

def fetch(browser, item):
    page = browser.new_page(locale="en-GB")
    try:
        r = page.goto(item["url"], timeout=60000, wait_until="domcontentloaded")
        if not r or r.status >= 400: raise RuntimeError(f"page returned {r and r.status}")
        page.wait_for_timeout(5000)
        price = structured(page, item["currency"]) or visible(page, item["currency"])
        if not price: raise RuntimeError(f"no {item['currency']} price found")
        return price
    finally:
        page.close()

def update(rec, item, price, today):
    cutoff = str(dt.date.fromisoformat(today) - dt.timedelta(days=365))
    hist = [h for h in rec.get("history", []) if cutoff <= h[0] != today]
    prev = hist[-1][1] if hist else None
    hist.append([today, price])
    values = [h[1] for h in hist]
    reason = None
    if item.get("target") and price <= item["target"]: reason = "At your target price"
    elif min(values) < max(values) and price <= min(values) * CLOSE:
        reason = "At its 12-month low" if price == min(values) else "Close to its 12-month low"
    elif prev and price < prev: reason = "Price dropped"
    new = bool(reason) and rec.get("alerted") != price
    rec.update(history=hist, reason=reason, alerted=price if reason else None, error=None, checked=today)
    return new

def notify(title, body):
    raw = os.environ.get("PUSH")
    if not raw: return print("PUSH secret not set, no notification sent")
    cfg = json.loads(raw)
    try:
        webpush(cfg["sub"], json.dumps({"title": title, "body": body}), vapid_private_key=cfg["key"],
                vapid_claims={"sub": "https://github.com/" + os.environ.get("GITHUB_REPOSITORY", "")})
    except Exception as e:
        print("::warning::Notification failed:", e)

def main():
    items = json.load(open("items.json"))
    data = json.load(open("data.json")) if os.path.exists("data.json") else {}
    today = str(dt.date.today())
    out = {}
    if os.environ.get("TEST") == "workflow_dispatch":
        notify("Low Watch", "Test notification")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for item in items:
            rec = data.get(item["url"], {})
            sellers = []
            for url in [item["url"], *item.get("more", [])]:
                q = {"url": url, "host": urlparse(url).netloc.removeprefix("www.")}
                try:
                    q["price"] = fetch(browser, {**item, "url": url})
                except Exception as e:
                    q["error"] = str(e).splitlines()[0][:150]
                    print("::warning::", item["name"], q["host"], q["error"])
                sellers.append(q)
            found = [q for q in sellers if "price" in q]
            if found:
                best = min(found, key=lambda q: q["price"])
                if update(rec, item, best["price"], today):
                    notify(rec["reason"], f"{item['name']}: {SYM[item['currency']]}{best['price']:g} at {best['host']}")
                print(item["name"], best["price"], best["host"])
            else:
                rec.update(error="no seller could be read", checked=today)
                if not rec.get("warned"):
                    notify("Price check failed", item["name"])
            rec["sellers"] = sellers
            rec["warned"] = bool(rec.get("error"))
            out[item["url"]] = {**rec, "name": item["name"], "url": item["url"], "currency": item["currency"]}
        browser.close()
    json.dump(out, open("data.json", "w"), indent=1)

if __name__ == "__main__": main()
