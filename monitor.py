#!/usr/bin/env python3
"""Watch The Members Shelf collection and email on changes.

Detects: new products (name + price + photo), removed products, sold out items.
Also reports: back in stock, price changes.
"""
import html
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

IMG_WIDTH = 240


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
            images = p.get("images") or []
            products[str(p["id"])] = {
                "title": p["title"],
                "handle": p["handle"],
                "price_min": min(prices) if prices else None,
                "price_max": max(prices) if prices else None,
                "available": any(v.get("available") for v in variants),
                "image": images[0].get("src") if images else None,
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


def image_url(info):
    """Shopify CDN URL resized so the email stays light."""
    src = info.get("image")
    if not src:
        return None
    sep = "&" if "?" in src else "?"
    return f"{src}{sep}width={IMG_WIDTH}"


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


def html_card(info, detail=None, linked=True):
    """One product row: photo on the left, text on the right."""
    e = html.escape
    img = image_url(info)
    img_html = (
        f'<img src="{e(img)}" width="{IMG_WIDTH // 2}" alt="" '
        f'style="display:block;border-radius:6px;border:1px solid #ddd;">'
        if img
        else ""
    )
    if img and linked:
        img_html = f'<a href="{e(link(info))}">{img_html}</a>'
    title = e(info["title"])
    if linked:
        title = f'<a href="{e(link(info))}" style="color:#111;text-decoration:none;">{title}</a>'
    text = f'<div style="font-size:15px;font-weight:600;">{title}</div>'
    text += f'<div style="font-size:14px;color:#444;margin-top:2px;">{e(detail or fmt_price(info))}</div>'
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" style="margin:0 0 12px 0;">'
        f'<tr><td style="padding-right:12px;vertical-align:top;">{img_html}</td>'
        f'<td style="vertical-align:top;">{text}</td></tr></table>'
    )


def html_section(heading, cards):
    return (
        f'<h3 style="font-family:Arial,sans-serif;font-size:13px;letter-spacing:.06em;'
        f'color:#666;margin:22px 0 10px 0;">{html.escape(heading)}</h3>' + "".join(cards)
    )


def build_email(added, removed, sold_out, restocked, price_changed):
    text_parts, html_parts, subject_bits = [], [], []

    if added:
        subject_bits.append(f"{len(added)} new")
        text_parts.append("NEW PRODUCTS\n" + "\n".join(line(p) for p in added))
        html_parts.append(html_section("NEW PRODUCTS", [html_card(p) for p in added]))
    if sold_out:
        subject_bits.append(f"{len(sold_out)} sold out")
        text_parts.append("SOLD OUT\n" + "\n".join(line(p) for p in sold_out))
        html_parts.append(
            html_section(
                "SOLD OUT",
                [html_card(p, detail=f"{fmt_price(p)} - SOLD OUT") for p in sold_out],
            )
        )
    if removed:
        subject_bits.append(f"{len(removed)} removed")
        text_parts.append(
            "REMOVED FROM THE PAGE\n"
            + "\n".join(f"- {p['title']} | {fmt_price(p)}" for p in removed)
        )
        html_parts.append(
            html_section("REMOVED FROM THE PAGE", [html_card(p, linked=False) for p in removed])
        )
    if restocked:
        subject_bits.append(f"{len(restocked)} back in stock")
        text_parts.append("BACK IN STOCK\n" + "\n".join(line(p) for p in restocked))
        html_parts.append(
            html_section(
                "BACK IN STOCK",
                [html_card(p, detail=f"{fmt_price(p)} - back in stock") for p in restocked],
            )
        )
    if price_changed:
        subject_bits.append(f"{len(price_changed)} price change")
        text_parts.append(
            "PRICE CHANGES\n"
            + "\n".join(
                f"- {n['title']}: {fmt_price(o)} -> {fmt_price(n)}\n  {link(n)}"
                for o, n in price_changed
            )
        )
        html_parts.append(
            html_section(
                "PRICE CHANGES",
                [html_card(n, detail=f"{fmt_price(o)} -> {fmt_price(n)}") for o, n in price_changed],
            )
        )

    subject = "Members Shelf: " + ", ".join(subject_bits)
    shelf = f"{BASE}/collections/{COLLECTION}"
    text_body = "\n\n".join(text_parts) + f"\n\nCollection: {shelf}\n"
    html_body = (
        '<html><body style="font-family:Arial,sans-serif;color:#111;">'
        + "".join(html_parts)
        + f'<p style="margin-top:24px;font-size:13px;"><a href="{html.escape(shelf)}">'
        "Open the Members Shelf</a></p></body></html>"
    )
    return subject, text_body, html_body


def send_email(subject, text_body, html_body):
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = GMAIL_USER
    msg["To"] = TO_EMAIL
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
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
        subject, text_body, html_body = build_email(*changes)
        send_email(subject, text_body, html_body)  # if this raises, state is not saved and we retry next run
        print(f"Sent: {subject}")
    else:
        print("No changes.")

    STATE_FILE.write_text(json.dumps(new, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
