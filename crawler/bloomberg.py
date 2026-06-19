"""Crawl today's Bloomberg articles and save each one as a .txt file in ./data.

Strategy:
  1. Pull Bloomberg's public news sitemap (lists recent article URLs + publish dates).
  2. Keep only URLs published today (UTC).
  3. For each URL, fetch the HTML and extract <title> + visible article text.
  4. Save to data/<sanitized-title>.txt

Caveat: Bloomberg actively blocks scrapers (Cloudflare + paywall). Many requests
will return 403 or a paywalled stub. For production use, prefer their API,
licensed feed, or a headless browser with a real session.
"""

from __future__ import annotations

import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

SITEMAP_URL = "https://www.bloomberg.com/feeds/bbiz/sitemap_news.xml"
OUTPUT_DIR = Path(__file__).resolve().parent.parent / "data"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

NS = {
    "sm": "http://www.sitemaps.org/schemas/sitemap/0.9",
    "news": "http://www.google.com/schemas/sitemap-news/0.9",
}


def fetch(client: httpx.Client, url: str) -> str | None:
    try:
        r = client.get(url, headers=HEADERS, timeout=20.0, follow_redirects=True)
    except httpx.HTTPError as e:
        print(f"  [error] {url}: {e}", file=sys.stderr)
        return None
    if r.status_code != 200:
        print(f"  [skip {r.status_code}] {url}", file=sys.stderr)
        return None
    return r.text


def todays_article_urls(sitemap_xml: str) -> list[tuple[str, str]]:
    """Return [(url, title)] for articles whose news:publication_date is today (UTC)."""
    today = datetime.now(timezone.utc).date()
    root = ET.fromstring(sitemap_xml)
    out: list[tuple[str, str]] = []
    for url_el in root.findall("sm:url", NS):
        loc = url_el.findtext("sm:loc", default="", namespaces=NS).strip()
        news_el = url_el.find("news:news", NS)
        if not loc or news_el is None:
            continue
        pub = news_el.findtext("news:publication_date", default="", namespaces=NS).strip()
        title = news_el.findtext("news:title", default="", namespaces=NS).strip()
        if not pub:
            continue
        try:
            pub_dt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
        except ValueError:
            continue
        if pub_dt.astimezone(timezone.utc).date() == today:
            out.append((loc, title))
    return out


def extract_article(html: str) -> tuple[str, str]:
    """Return (title, body_text). Falls back to <title> and concatenated <p>."""
    soup = BeautifulSoup(html, "html.parser")
    title = ""
    og = soup.find("meta", property="og:title")
    if og and og.get("content"):
        title = og["content"].strip()
    if not title and soup.title:
        title = soup.title.get_text(strip=True)

    article = soup.find("article") or soup
    paragraphs = [p.get_text(" ", strip=True) for p in article.find_all("p")]
    body = "\n\n".join(p for p in paragraphs if p)
    return title, body


_INVALID_FS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_filename(title: str, fallback: str) -> str:
    name = _INVALID_FS.sub(" ", title).strip()
    name = re.sub(r"\s+", " ", name)
    if not name:
        name = fallback
    if len(name) > 180:
        name = name[:180].rstrip()
    return f"{name}.txt"


def main() -> int:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with httpx.Client() as client:
        print(f"Fetching sitemap: {SITEMAP_URL}")
        sitemap = fetch(client, SITEMAP_URL)
        if not sitemap:
            print("Could not fetch sitemap. Aborting.", file=sys.stderr)
            return 1

        articles = todays_article_urls(sitemap)
        print(f"Found {len(articles)} articles published today.")

        saved = 0
        for i, (url, hint_title) in enumerate(articles, 1):
            print(f"[{i}/{len(articles)}] {url}")
            html = fetch(client, url)
            if not html:
                continue
            title, body = extract_article(html)
            title = title or hint_title
            if not body.strip():
                print("  [skip] empty body (likely paywall/block)", file=sys.stderr)
                continue
            slug_fallback = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1] or f"article-{i}"
            path = OUTPUT_DIR / safe_filename(title, slug_fallback)
            path.write_text(f"{title}\n{url}\n\n{body}\n", encoding="utf-8")
            saved += 1
            time.sleep(1.0)  # be polite

        print(f"Done. Saved {saved} articles to {OUTPUT_DIR}")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
