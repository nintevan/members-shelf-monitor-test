#!/usr/bin/env python3
"""Watch The Members Shelf collection and email on changes.

Detects: new products (name + price), removed products, sold out items.
Also reports: back in stock, price changes.
"""
import json
import os
import smtplib
import ssl
import sys
import time
import urllib.request
from email.message import EmailMessage
from pathlib import Path

BASE = "https://lstephendecants.com"
COLLECTION = "the-members-shelf"
STATE_FILE = Path("state.json")

TO_EMAIL = os.environ.get("TO_EMAIL", "")
GMAIL_USER = os.environ.get("GMAIL_USER", "")
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD", "")

USER_AGENT = (
    "PersonalStockWatcher/1.0 (personal use; one check every 15 minutes; "
    f"contact: {TO_EMAIL})"
)


def fetch_products():
    """Return {product_id: info} for every product in the collection."""
    products = {}
    page = 1
    while True:
        url = f"{BASE}/collections/{COLLECTION}/products.json?limit=250&page={page}"
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.load(resp)
        items = data.get("products", [])
        if not items:
            break
        for p in items:
            variants = p.get("variants", [])
            prices = [float(v["price"]) for v in variants if v.get("price") is not None]
            products[str(p["id"])] = {
                "title": p["title"],
                "handle": p["handle"],
                "price_min": min(prices) if prices else None,
                "price_max": max(prices) if prices else None,
                "available": any(v.get("available") for v in variants),
            }
        if len(items) < 250:
            break
        page += 1
        time.sleep(1)
    return products


def fmt_price(info):
    lo, hi = info.get("price_min"), info.get("price_max")
    if lo is None:
        return "price n/a"
    if hi is not None and hi != lo:
        return f"${lo:,.2f} - ${hi:,.2f}"
    return f"${lo:,.2f}"


def link(info):
    return f"{BASE}/products/{info['handle']}"


def line(info):
    status = "" if info["available"] else " [SOLD OUT]"
    return f"- {info['title']} | {fmt_price(info)}{status}\n  {link(info)}"


def diff(old, new):
    added = [new[i] for i in new if i not in old]
    removed = [old[i] for i in old if i not in new]
    sold_out, restocked, price_changed = [], [], []
    for i in new:
        if i not in old:
            continue
        o, n = old[i], new[i]
        if o["available"] and not n["available"]:
            sold_out.append(n)
        elif not o["available"] and n["available"]:
            restocked.append(n)
        if (o.get("price_min"), o.get("price_max")) != (n.get("price_min"), n.get("price_max")):
            price_changed.append((o, n))
    return added, removed, sold_out, restocked, price_changed


def build_email(added, removed, sold_out, restocked, price_changed):
    parts, subject_bits = [], []
    if added:
        subject_bits.append(f"{len(added)} new")
        parts.append("NEW PRODUCTS\n" + "\n".join(line(p) for p in added))
    if sold_out:
        subject_bits.append(f"{len(sold_out)} sold out")
        parts.append("SOLD OUT\n" + "\n".join(line(p) for p in sold_out))
    if removed:
        subject_bits.append(f"{len(removed)} removed")
        parts.append(
            "REMOVED FROM THE PAGE\n"
            + "\n".join(f"- {p['title']} | {fmt_price(p)}" for p in removed)
        )
    if restocked:
        subject_bits.append(f"{len(restocked)} back in stock")
        parts.append("BACK IN STOCK\n" + "\n".join(line(p) for p in restocked))
    if price_changed:
        subject_bits.append(f"{len(price_changed)} price change")
        parts.append(
            "PRICE CHANGES\n"
            + "\n".join(
                f"- {n['title']}: {fmt_price(o)} -> {fmt_price(n)}\n  {link(n)}"
                for o, n in price_changed
            )
        )
    subject = "Members Shelf: " + ", ".join(subject_bits)
    body = "\n\n".join(parts) + f"\n\nCollection: {BASE}/collections/{COLLECTION}\n"
    return subject, body


def send_email(subject, body):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = GMAIL_USER
    msg["To"] = TO_EMAIL
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context()) as s:
        s.login(GMAIL_USER, GMAIL_APP_PASSWORD)
        s.send_message(msg)


def main():
    new = fetch_products()

    if STATE_FILE.exists():
        old = json.loads(STATE_FILE.read_text())
    else:
        old = None

    # Guard against a broken/empty response being read as "everything removed".
    if not new and old:
        print("Feed returned no products; treating as an error and keeping old state.")
        sys.exit(1)

    if old is None:
        STATE_FILE.write_text(json.dumps(new, indent=2, sort_keys=True))
        print(f"Baseline saved with {len(new)} products. No email sent.")
        return

    changes = diff(old, new)
    if any(changes):
        subject, body = build_email(*changes)
        send_email(subject, body)  # if this raises, state is not saved and we retry next run
        print(f"Sent: {subject}")
    else:
        print("No changes.")

    STATE_FILE.write_text(json.dumps(new, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
