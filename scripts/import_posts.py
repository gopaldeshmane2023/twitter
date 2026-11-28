"""Import posts (from Claude/Gemini web chats, Ollama output, or hand-written) into the queue.

Accepted input files
  * .json : a list of posts, or {"posts": [...]}. A post is a string or an object:
            {"text": "...", "category": "Mental Strength", "hashtags": ["#Grit"], "style": "contrarian"}
  * .txt/.md : posts separated by a line containing only ---
            Optional header lines at the top of a block:   category: Discipline & Consistency
                                                           style: two_liner
            Trailing hashtags (#Discipline #Habits) are detected automatically.

Every post is validated (quality_rules.yml), de-duplicated against the queue, history and
archive, scored, and then added as QUEUED. Rejected posts go to data/content_archive.json
with the reasons. Nothing is ever marked READY or POSTED here.

Usage:  python scripts/import_posts.py incoming/my_posts.txt [--source claude-web] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow `python scripts/import_posts.py`
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import duplicate_detector, quality_filter, utils

log = utils.get_logger("import_posts")
HEADER_RE = re.compile(r"^\s*(category|style|hashtags|source)\s*:\s*(.+?)\s*$", re.IGNORECASE)


def parse_input(path: Path) -> list[dict]:
    raw = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise utils.DataError(f"{path.name} is not valid JSON: {exc}") from exc
        items = data.get("posts") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise utils.DataError("JSON must be a list of posts or an object with a 'posts' list")
        out = []
        for item in items:
            if isinstance(item, str):
                out.append({"text": item})
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                out.append(item)
            else:
                out.append({"text": ""})
        return out
    blocks = [b for b in re.split(r"(?m)^\s*-{3,}\s*$", raw)]
    out = []
    for block in blocks:
        lines = block.strip().splitlines()
        meta: dict = {}
        while lines and HEADER_RE.match(lines[0]):
            m = HEADER_RE.match(lines.pop(0))
            meta[m.group(1).lower()] = m.group(2)
        text = "\n".join(lines).strip()
        if text or meta:
            out.append({"text": text, **meta})
    return out


def prepare(raw: dict, ctx: dict, source: str) -> tuple[dict, list[str]]:
    """Turn a raw item into a post dict (status QUEUED) plus pre-check problems."""
    cats = ctx["categories"]["categories"]
    body, tags_from_text = utils.split_hashtags(str(raw.get("text") or ""))
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip().strip("\"\u201c\u201d")
    given = raw.get("hashtags")
    if isinstance(given, str):
        given = re.findall(r"#?\w+", given)
    tags = [t if t.startswith("#") else "#" + t for t in (given or tags_from_text)]
    seen, clean_tags = set(), []
    for t in tags:
        if t.lower() not in seen:
            seen.add(t.lower())
            clean_tags.append(t)
    problems: list[str] = []
    category = utils.resolve_category(raw.get("category"), cats) if raw.get("category") else None
    if raw.get("category") and not category:
        problems.append(f"unknown category {raw.get('category')!r}")
    if not category and not problems:
        category = utils.guess_category(body, cats)
        if not category:
            problems.append("category missing and could not be guessed")
    style = str(raw.get("style") or "").strip().lower().replace(" ", "_").replace("-", "_")
    if style and style not in ctx["rules"]["styles"]:
        problems.append(f"unknown style {style!r}")
        style = ""
    chash = utils.content_hash(body) if body else ""
    post = {
        "id": utils.make_post_id(chash) if chash else "",
        "text": body,
        "category": category,
        "style": style or (quality_filter.guess_style(body) if body else None),
        "hashtags": clean_tags,
        "created_at": utils.iso(utils.now_utc()),
        "scheduled_at": None,
        "status": utils.QUEUED,
        "quality_score": 0,
        "content_hash": chash,
        "posted_at": None,
        "source": str(raw.get("source") or source),
    }
    return post, problems


def run_import(items: list[dict], state: utils.State, ctx: dict, source: str, dry_run: bool = False) -> dict:
    rules, cats = ctx["rules"], ctx["categories"]["categories"]
    generic = ctx["categories"].get("generic_hashtags", [])
    known = state.all_known(int(rules["duplicates"].get("archive_window", 500)))
    accepted: list[dict] = []
    rejected: list[tuple[dict, list[str]]] = []
    exact_skipped = 0
    now = utils.iso(utils.now_utc())

    for raw in items:
        post, problems = prepare(raw, ctx, source)
        if not post["text"]:
            rejected.append((post, ["empty text"]))
            continue
        verdict = quality_filter.evaluate({**post, "_generic_hashtags": generic}, rules, cats)
        post["quality_score"] = verdict.score
        reasons = problems + [r for r in verdict.reasons if not (problems and r == "category missing")]
        hit = duplicate_detector.find_duplicate(post["text"], known + accepted, rules)
        if hit:
            if duplicate_detector.is_exact(hit[1]):
                exact_skipped += 1
                continue  # silently skip exact repeats; they are already stored somewhere
            reasons.append(hit[1])
        if reasons:
            rejected.append((post, reasons))
        else:
            accepted.append(post)

    archive_ids = {p["id"] for p in state.archive["posts"]}
    if not dry_run:
        state.queue["posts"].extend(accepted)
        for post, reasons in rejected:
            if post["text"] and post["id"] not in archive_ids:
                post.update(status=utils.REJECTED, rejection_reasons=reasons, rejected_at=now)
                state.archive["posts"].append(post)
                archive_ids.add(post["id"])
        state.save(ctx["categories"]["categories"])
    return {"accepted": accepted, "rejected": rejected, "exact_duplicates_skipped": exact_skipped}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", help="path to .json or .txt/.md file")
    ap.add_argument("--source", default="manual", help="label stored with each post (e.g. claude-web, gemini-web, ollama)")
    ap.add_argument("--dry-run", action="store_true", help="show the result without saving")
    args = ap.parse_args()
    path = Path(args.file)
    if not path.is_file():
        print(f"File not found: {path}")
        return 2
    try:
        ctx = utils.load_config()
        items = parse_input(path)
        state = utils.State()
        result = run_import(items, state, ctx, args.source, args.dry_run)
    except (utils.DataError, ValueError) as exc:
        print(f"ERROR: {exc}")
        return 2
    print(f"\nRead {len(items)} posts from {path.name}")
    print(f"  Accepted (QUEUED): {len(result['accepted'])}")
    print(f"  Rejected:          {len(result['rejected'])}")
    print(f"  Exact repeats skipped: {result['exact_duplicates_skipped']}")
    for p in result["accepted"]:
        print(f"  + {p['id']} [{p['category']}] score {p['quality_score']}: {p['text'][:70].replace(chr(10), ' ')}")
    for p, reasons in result["rejected"]:
        print(f"  - {(p['text'] or '(empty)')[:60].replace(chr(10), ' ')!r}\n      {'; '.join(reasons)}")
    if args.dry_run:
        print("\nDRY RUN: nothing was saved.")
    else:
        queued = sum(1 for p in state.posts if p["status"] == utils.QUEUED)
        print(f"\nSaved. QUEUED posts available: {queued}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
