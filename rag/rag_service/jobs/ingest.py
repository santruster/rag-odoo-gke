"""Job `ingest`: download a fixed slice of the Odoo 18.0 docs (es_419), parse it by
section and store it with a reproducible fingerprint.

Fingerprint (teacher's question 1):
  - per page: sha256_html (raw bytes) and sha256_text (normalized text: what matters);
  - corpus_hash = sha256 of the sorted "(rel, sha256_text)" lines;
  - the commit of odoo/documentation@18.0 at download time (reference only).
The job compares against the previous corpus and lists added, removed and changed pages.

Output: <ARTIFACTS_URI>/corpus/<corpus_hash>/{pages.jsonl, manifest.json} + corpus/latest.json

  python -m rag_service.jobs.ingest [--max-pages 120] [--delay 0.5]
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import time
from collections import deque
from datetime import datetime, timezone
from urllib.parse import urldefrag, urljoin

import httpx
from bs4 import BeautifulSoup

from .. import artifacts
from ..config import load_settings
from ..textutil import normalize, sha256

log = logging.getLogger("ingest")

# Ventas + Inventario. Compras and Fabricación stay out on purpose: they are the
# "nearby module" used to test abstention.
DEFAULT_SECTIONS = [
    "applications/sales/sales/sales_quotations",
    "applications/sales/sales/invoicing",
    "applications/sales/sales/products_prices",
    "applications/inventory_and_mrp/inventory/shipping_receiving/daily_operations",
    "applications/inventory_and_mrp/inventory/shipping_receiving/removal_strategies",
    "applications/inventory_and_mrp/inventory/warehouses_storage",
]
USER_AGENT = "rag-odoo-gke/1.0 (academic project, UNLu)"
HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")
NOISE = ("script", "style", "img", "figure", "nav", "a.headerlink", "div.o_code_block_header")
DOCS_REPO_COMMIT_API = "https://api.github.com/repos/odoo/documentation/commits/18.0"


def fetch(url: str) -> str | None:
    """curl instead of a Python client: python-requests got read timeouts from odoo.com in the PoC."""
    cmd = ["curl", "-sS", "-L", "--compressed", "-m", "60", "-A", USER_AGENT, "-w", "\n%{http_code}", url]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        log.warning("%s: %s", url, proc.stderr.strip())
        return None
    body, _, code = proc.stdout.rpartition("\n")
    if code != "200":
        log.warning("%s: HTTP %s", url, code)
        return None
    return body


def is_allowed(url: str, base: str, sections: list[str]) -> bool:
    if not url.startswith(base):
        return False
    rel = url[len(base):]
    if not rel.endswith(".html"):
        return False
    return any(rel == f"{s}.html" or rel.startswith(f"{s}/") for s in sections)


def main_content(soup: BeautifulSoup):
    for selector in ("article#o_content div[role=main]", "div[role=main]", "article#o_content"):
        node = soup.select_one(selector)
        if node is not None:
            return node
    return None


def section_text(section) -> tuple[str, str]:
    """Heading and own text of a section (nested sections excluded)."""
    heading = ""
    parts = []
    for child in section.children:
        name = getattr(child, "name", None)
        if name == "section":
            continue
        if name in HEADINGS and not heading:
            heading = child.get_text(" ", strip=True)
            continue
        text = child.get_text(" ", strip=True) if name else str(child).strip()
        if text:
            parts.append(text)
    return heading, "\n".join(parts)


def parse_page(html: str, url: str, base: str) -> dict | None:
    soup = BeautifulSoup(html, "html.parser")
    main = main_content(soup)
    if main is None:
        return None
    for selector in NOISE:
        for node in main.select(selector):
            node.decompose()
    h1 = main.find("h1")
    title = h1.get_text(" ", strip=True) if h1 else (soup.title.get_text(strip=True) if soup.title else url)
    sections = []
    for section in main.find_all("section"):
        heading, text = section_text(section)
        if not text:
            continue
        sections.append({"anchor": section.get("id", ""), "heading": heading, "text": text})
    if not sections:
        sections.append({"anchor": "", "heading": "", "text": main.get_text("\n", strip=True)})
    links = [urldefrag(urljoin(url, a["href"]))[0] for a in soup.find_all("a", href=True)]
    page_text = "\n".join(f"{s['heading']}\n{s['text']}" for s in sections)
    return {
        "url": url, "rel": url[len(base):], "title": title, "sections": sections,
        "sha256_html": sha256(html), "sha256_text": sha256(normalize(page_text)), "links": links,
    }


def crawl(base: str, sections: list[str], max_pages: int, delay: float) -> list[dict]:
    queue = deque(f"{base}{s}.html" for s in sections)
    seen: set[str] = set(queue)
    pages: list[dict] = []
    while queue and len(pages) < max_pages:
        url = queue.popleft()
        html = fetch(url)
        if html is None:
            continue
        page = parse_page(html, url, base)
        if page is None:
            log.warning("%s: no main content", url)
            continue
        pages.append(page)
        log.info("[%3d] %s (%d sections)", len(pages), page["rel"], len(page["sections"]))
        for link in page.pop("links"):
            if link in seen or not is_allowed(link, base, sections):
                continue
            seen.add(link)
            queue.append(link)
        time.sleep(delay)
    return sorted(pages, key=lambda p: p["rel"])


def corpus_hash(pages: list[dict]) -> str:
    lines = sorted(f"{p['rel']}\t{p['sha256_text']}" for p in pages)
    return sha256("\n".join(lines))


def docs_commit() -> str | None:
    try:
        resp = httpx.get(DOCS_REPO_COMMIT_API, timeout=15, headers={"User-Agent": USER_AGENT})
    except httpx.HTTPError as exc:
        log.warning("cannot read odoo/documentation@18.0 commit: %s", exc)
        return None
    if resp.status_code != 200:
        log.warning("odoo/documentation commit API: HTTP %s", resp.status_code)
        return None
    return resp.json().get("sha")


def diff_pages(previous: dict | None, current: dict) -> dict:
    if previous is None:
        return {"previous_corpus_hash": None, "added": [], "removed": [], "changed": []}
    old = {p["rel"]: p["sha256_text"] for p in previous["pages"]}
    new = {p["rel"]: p["sha256_text"] for p in current["pages"]}
    return {
        "previous_corpus_hash": previous["corpus_hash"],
        "added": sorted(set(new) - set(old)),
        "removed": sorted(set(old) - set(new)),
        "changed": sorted(rel for rel in set(new) & set(old) if new[rel] != old[rel]),
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--max-pages", type=int, default=120)
    parser.add_argument("--delay", type=float, default=0.5, help="seconds between requests")
    parser.add_argument("--sections", nargs="*", default=DEFAULT_SECTIONS)
    args = parser.parse_args()

    settings = load_settings()
    base = settings.docs_base
    started = time.perf_counter()
    pages = crawl(base, args.sections, args.max_pages, args.delay)
    if not pages:
        raise SystemExit(f"no page downloaded from {base}: check the network or ODOO_DOCS_BASE")
    download_seconds = round(time.perf_counter() - started, 1)

    digest = corpus_hash(pages)
    manifest = {
        "base": base,
        "sections": args.sections,
        "downloaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "docs_repo_commit": docs_commit(),
        "license": "Odoo documentation, CC BY-SA 4.0",
        "corpus_hash": digest,
        "page_count": len(pages),
        "section_count": sum(len(p["sections"]) for p in pages),
        "word_count": sum(len(s["text"].split()) for p in pages for s in p["sections"]),
        "download_seconds": download_seconds,
        "pages": [{"rel": p["rel"], "title": p["title"], "sha256_html": p["sha256_html"],
                   "sha256_text": p["sha256_text"]} for p in pages],
    }

    latest_uri = artifacts.join(settings.artifacts_uri, "corpus", "latest.json")
    pointer = artifacts.read_json_or_none(latest_uri)
    previous = None if pointer is None else artifacts.read_json(artifacts.join(pointer["uri"], "manifest.json"))
    manifest["diff"] = diff_pages(previous, manifest)

    folder = artifacts.join(settings.artifacts_uri, "corpus", digest)
    artifacts.write_jsonl(artifacts.join(folder, "pages.jsonl"), pages)
    artifacts.write_json(artifacts.join(folder, "manifest.json"), manifest)
    artifacts.write_json(latest_uri, {"corpus_hash": digest, "uri": folder, "updated_at": manifest["downloaded_at"]})

    diff = manifest["diff"]
    summary = {k: manifest[k] for k in ("corpus_hash", "page_count", "section_count", "word_count",
                                        "download_seconds", "docs_repo_commit")}
    summary["same_as_previous"] = diff["previous_corpus_hash"] == digest
    summary["added"], summary["removed"], summary["changed"] = diff["added"], diff["removed"], diff["changed"]
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
