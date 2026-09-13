"""
Shared across connectors: pulling a store's visual identity (favicon,
a banner image, an accent color) out of its homepage HTML so each deck
card can look distinct rather than like a generic row of list items.

Falls back gracefully everywhere — a store with no theme-color meta tag
still gets a color, just a deterministic pastel derived from its domain
rather than one it chose itself.
"""
from __future__ import annotations

import colorsys
import hashlib
from urllib.parse import urljoin

from bs4 import BeautifulSoup

# Kept inside the app's pastel palette (see frontend/src/index.css) so a
# store's auto-assigned accent never clashes with the base UI.
_FALLBACK_HUES = [262, 330, 205, 25, 150, 45, 285, 190]  # lilac, pink, blue, peach, mint, gold, violet, sky


def extract_identity(html: str, base_url: str, domain: str) -> dict:
    soup = BeautifulSoup(html, "lxml")

    favicon = None
    for rel in ("icon", "shortcut icon", "apple-touch-icon"):
        link = soup.find("link", rel=lambda v: v and rel in v.lower() if v else False)
        if link and link.get("href"):
            favicon = urljoin(base_url, link["href"])
            break
    if not favicon:
        favicon = urljoin(base_url, "/favicon.ico")

    banner = None
    og_image = soup.find("meta", property="og:image") or soup.find("meta", attrs={"name": "og:image"})
    if og_image and og_image.get("content"):
        banner = urljoin(base_url, og_image["content"])

    accent = None
    theme_color = soup.find("meta", attrs={"name": "theme-color"})
    if theme_color and theme_color.get("content"):
        candidate = theme_color["content"].strip()
        if candidate.startswith("#") and len(candidate) in (4, 7):
            accent = candidate

    if not accent:
        accent = _fallback_pastel(domain)

    return {"favicon": favicon, "banner": banner, "accent": accent}


def _fallback_pastel(seed: str) -> str:
    """Deterministic soft pastel from a domain name — same store always
    gets the same color, different stores are visually distinct."""
    digest = hashlib.sha256(seed.encode()).hexdigest()
    hue = _FALLBACK_HUES[int(digest[:2], 16) % len(_FALLBACK_HUES)]
    r, g, b = colorsys.hls_to_rgb(hue / 360, 0.82, 0.55)  # light, soft — matches the pastel base UI
    return "#{:02x}{:02x}{:02x}".format(int(r * 255), int(g * 255), int(b * 255))
