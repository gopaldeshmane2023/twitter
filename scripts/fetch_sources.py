"""Collect motivational *inspiration* from permitted sources.

Collected text is stored with source URL + attribution metadata and is used only as
themes for original writing. Websites are fetched politely: robots.txt is honoured,
per-host delays are enforced, timeouts/retries are applied, and any failing source is
logged and skipped without stopping the run.

Usage:  python -m scripts.fetch_sources [--force] [--only SOURCE_ID]
"""
from __future__ import annotations

import argparse
import random
import re
import time
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import feedparser

from scripts import utils

log = utils.get_logger("fetch_sources")

MAX_IDEAS = 1500
MIN_HOST_DELAY_SECONDS = 2.0
ROBOTS_AGENT = "MotivationHubBot"

_robots_cache: dict[str, RobotFileParser | None] = {}
_last_hit: dict[str, float] = {}


class FetchError(Exception):
    """A source could not be fetched or parsed (non-fatal for the run)."""


def robots_allowed(url: str) -> bool:
    parts = urlparse(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    if origin not in _robots_cache:
        rp: RobotFileParser | None = RobotFileParser()
        try:
            resp = utils.http_request("GET", f"{origin}/robots.txt", retries=1, timeout=(5, 15))
            if resp.status_code == 200:
                rp.parse(resp.text.splitlines())
            elif resp.status_code in (401, 403):
                rp.disallow_all = True
            elif 400 <= resp.status_code < 500:
                rp.allow_all = True
            else:
                rp = None  # server error: be conservative
        except Exception as exc:  # network failure
            log.warning("robots.txt unreachable; skipping host", extra={"host": origin, "error": str(exc)})
            rp = None
        _robots_cache[origin] = rp
    rp = _robots_cache[origin]
    return bool(rp and rp.can_fetch(ROBOTS_AGENT, url))


def polite_get(url: str, check_robots: bool = True):
    if check_robots and not robots_allowed(url):
        raise FetchError(f"robots.txt disallows (or could not confirm) access to {url}")
    host = urlparse(url).netloc
    wait = MIN_HOST_DELAY_SECONDS - (time.monotonic() - _last_hit.get(host, 0.0))
    if wait > 0:
        time.sleep(wait)
    try:
        resp = utils.http_request("GET", url, retries=3, timeout=(5, 30))
    except Exception as exc:
        raise FetchError(f"network error for {url}: {exc}") from exc
    finally:
        _last_hit[host] = time.monotonic()
    if resp.status_code != 200:
        raise FetchError(f"HTTP {resp.status_code} for {url}")
    return resp


def make_idea(src: dict, text: str, kind: str, *, author: str | None = None, url: str | None = None,
              context: str = "") -> dict[str, Any]:
    return {
        "id": utils.text_hash(src["id"] + "|" + text)[:12],
        "text": text,
        "context": context,
        "kind": kind,
        "author": utils.sanitize_untrusted(author or "", 120) or None,
        "source_id": src["id"],
        "source_name": src["name"],
        "source_type": src["type"],
        "url": url or src["url"],
        "license": " ".join(str(src.get("license", "")).split()),
        "attribution": src.get("attribution", ""),
        "fetched_at": utils.iso(utils.utcnow()),
        "categories": [],
    }


# --------------------------------------------------------------------------- handlers
def fetch_zenquotes(src: dict) -> list[dict]:
    resp = polite_get(src["url"], check_robots=bool(src.get("check_robots", False)))
    try:
        data = resp.json()
    except ValueError as exc:
        raise FetchError("ZenQuotes returned invalid JSON") from exc
    if not isinstance(data, list):
        raise FetchError("ZenQuotes returned an unexpected payload")
    ideas = []
    for item in data[: int(src.get("max_items", 50))]:
        if not isinstance(item, dict) or not isinstance(item.get("q"), str):
            continue
        quote = utils.sanitize_untrusted(item["q"], 400)
        if "too many requests" in quote.lower():
            raise FetchError("ZenQuotes rate limit reached")
        if quote:
            ideas.append(make_idea(src, quote, "quote", author=item.get("a")))
    return ideas


def fetch_gutenberg(src: dict) -> list[dict]:
    resp = polite_get(src["url"], check_robots=True)
    resp.encoding = "utf-8"
    text = resp.text
    title_m = re.search(r"^Title:\s*(.+)$", text, re.MULTILINE)
    author_m = re.search(r"^Author:\s*(.+)$", text, re.MULTILINE)
    title = title_m.group(1).strip() if title_m else ""
    expected = src.get("expected_title_contains")
    if expected and expected.lower() not in title.lower():
        raise FetchError(f"book title {title!r} does not contain {expected!r}; check the ebook id")
    start, end = text.find("*** START OF"), text.find("*** END OF")
    if start < 0 or end < 0 or end <= start:
        raise FetchError("Gutenberg start/end markers not found")
    body = text[text.find("\n", start):end]
    pool = []
    for para in re.split(r"\n\s*\n", body):
        para = _clean_paragraph(para)
        if 90 <= len(para) <= 420 and para[-1] in ".!?" and not para.isupper() \
                and not re.match(r"(?i)^(chapter|book|contents|\[)", para) \
                and sum(c.isdigit() for c in para) <= 2:
            pool.append(para)
    if not pool:
        raise FetchError("no usable passages found")
    rng = random.Random(f"{src['id']}-{utils.utcnow().date()}")
    picked = rng.sample(pool, min(len(pool), int(src.get("max_items", 20))))
    author = author_m.group(1).strip() if author_m else None
    return [make_idea(src, utils.sanitize_untrusted(p, 450), "passage", author=author) for p in picked]


def _clean_paragraph(para: str) -> str:
    return re.sub(r"\s+", " ", para.replace("_", "")).strip()


def fetch_rss(src: dict) -> list[dict]:
    resp = polite_get(src["url"], check_robots=bool(src.get("check_robots", True)))
    parsed = feedparser.parse(resp.content)
    if not parsed.entries:
        raise FetchError("feed contained no entries")
    ideas = []
    for entry in parsed.entries[: int(src.get("max_items", 15))]:
        title = utils.sanitize_untrusted(entry.get("title", ""), 200)
        if not title:
            continue
        summary = utils.sanitize_untrusted(entry.get("summary", ""), 200)
        ideas.append(make_idea(src, title, "headline", url=entry.get("link") or src["url"], context=summary))
    return ideas


HANDLERS = {"zenquotes": fetch_zenquotes, "gutenberg": fetch_gutenberg, "rss": fetch_rss}


# --------------------------------------------------------------------------- helpers
def match_categories(text: str, categories: dict) -> list[str]:
    low = text.lower()
    scored = []
    for cid, cat in categories.items():
        if not cat.get("enabled", True):
            continue
        hits = sum(1 for kw in cat.get("keywords", []) if kw.lower() in low)
        if hits:
            scored.append((hits, cid))
    scored.sort(reverse=True)
    return [cid for _, cid in scored[:2]]


def is_due(state: dict, src: dict, now, force: bool) -> bool:
    if force:
        return True
    last = state.get(src["id"], {}).get("last_fetched")
    if not last:
        return True
    return utils.parse_iso(last) + timedelta(hours=float(src.get("fetch_every_hours", 24))) <= now


def run(force: bool = False, only: str | None = None) -> int:
    sources_cfg = utils.load_yaml(utils.CONFIG_DIR / "sources.yml").get("sources", [])
    categories = utils.load_yaml(utils.CONFIG_DIR / "categories.yml").get("categories", {})
    path = utils.DATA_DIR / "collected_content.json"
    store = utils.load_json(path, {"version": 1, "updated_at": None, "sources_state": {}, "ideas": []})
    state = store.setdefault("sources_state", {})
    ideas_by_id = {i["id"]: i for i in store.get("ideas", [])}
    now = utils.utcnow()
    ok = failed = 0

    for src in sources_cfg:
        if only and src.get("id") != only:
            continue
        missing = [k for k in ("id", "name", "url", "type") if not src.get(k)]
        if missing:
            log.error("source config incomplete", extra={"missing": missing})
            continue
        if not src.get("enabled", False):
            continue
        if not is_due(state, src, now, force):
            log.info("source not due", extra={"source": src["id"]})
            continue
        handler = HANDLERS.get(src["type"])
        if not handler:
            log.error("unknown source type", extra={"source": src["id"], "type": src["type"]})
            continue
        try:
            fresh = handler(src)
            for idea in fresh:
                idea["categories"] = match_categories(idea["text"] + " " + idea.get("context", ""), categories)
                ideas_by_id.setdefault(idea["id"], idea)
            state[src["id"]] = {"last_fetched": utils.iso(now), "status": "ok", "count": len(fresh), "error": None}
            log.info("source fetched", extra={"source": src["id"], "ideas": len(fresh)})
            ok += 1
        except FetchError as exc:
            prev = state.get(src["id"], {})
            state[src["id"]] = {**prev, "last_attempt": utils.iso(now), "status": "error", "error": str(exc)}
            log.warning("source unavailable; skipped", extra={"source": src["id"], "error": str(exc)})
            failed += 1
        except Exception as exc:  # never let one source break the run
            state[src["id"]] = {**state.get(src["id"], {}), "last_attempt": utils.iso(now), "status": "error",
                                "error": f"unexpected: {exc}"}
            log.exception("unexpected error in source", extra={"source": src["id"]})
            failed += 1

    cutoff = now - timedelta(days=int(utils.load_yaml(utils.CONFIG_DIR / "schedule.yml")
                                      .get("retention", {}).get("idea_days", 120)))
    ideas = [i for i in ideas_by_id.values() if utils.parse_iso(i["fetched_at"]) >= cutoff]
    ideas.sort(key=lambda i: i["fetched_at"], reverse=True)
    store["ideas"] = ideas[:MAX_IDEAS]
    store["updated_at"] = utils.iso(now)
    utils.save_json(path, store)
    log.info("collection finished", extra={"sources_ok": ok, "sources_failed": failed, "ideas_total": len(store["ideas"])})
    if failed and not ok:
        utils.gh_annotation("warning", "All due sources failed; existing ideas are kept.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--force", action="store_true", help="ignore fetch_every_hours")
    ap.add_argument("--only", help="fetch only this source id")
    args = ap.parse_args()
    return run(force=args.force, only=args.only)


if __name__ == "__main__":
    raise SystemExit(main())
