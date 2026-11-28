"""Generate a batch of 30-90 original posts with a LOCAL Ollama model on YOUR computer.

  * No API key, no cloud service, no cost. Ollama must be installed and running locally.
  * Refuses to run inside GitHub Actions and refuses non-local Ollama hosts.
  * Output goes to incoming/generated_<timestamp>.json (already scored and de-duplicated).
    Then run:  python scripts/import_posts.py incoming/generated_<timestamp>.json --source ollama

Usage:
  python scripts/generate_local.py --count 60
  python scripts/generate_local.py --count 30 --model qwen2.5:7b --categories discipline,mental_strength
  python scripts/generate_local.py --count 45 --import-now      # also imports straight into the queue
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import duplicate_detector, import_posts, quality_filter, utils

log = utils.get_logger("generate_local")

STYLE_GUIDE = {
    "short_thought": "one powerful sentence, under 110 characters",
    "two_liner": "exactly two short lines: an observation, then a direct instruction",
    "life_lesson": "a practical life lesson in 2-3 sentences using a concrete everyday situation",
    "contrarian": "a respectful contrarian view that challenges a common belief, then offers a better one",
    "question": "a thoughtful question that makes the reader pause and reflect, optionally with a one-line follow-up",
    "mini_lesson": "a mini-lesson: one idea explained in 2-3 plain sentences, with one concrete example",
    "daily_challenge": "a small actionable challenge for today that takes under 15 minutes",
}

SYSTEM = """You write original posts for an X (Twitter) account called "The Growth Code" (tagline: Become 1% Better Every Day).
Rules:
- Every post must be completely original. Never quote, paraphrase, or attribute words to any person. Never name real people.
- No statistics, percentages, studies, scientific or medical claims, income promises or investment advice.
- Sound like a thoughtful human, not a brochure. Concrete, specific, plain words. Strong first line.
- Avoid clichés (comfort zone, never give up, dream big, level up, game changer, believe in yourself, journey).
- Do NOT start with: Remember, Imagine, Embrace, Unlock, Let's, Here's, In a world.
- No emojis, no links, no @mentions, no hashtags inside the text. Each post body is 60-230 characters.
- Do not write several variations of the same sentence; every post must make a different point.
Reply with ONLY a JSON object: {"posts":[{"text":"..."}]}"""


def ollama_base() -> str:
    host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").strip()
    if not host.startswith("http"):
        host = "http://" + host
    parsed = urlparse(host)
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("Refusing to use a non-local Ollama host. This project only uses Ollama on your own computer.")
    return host.rstrip("/")


def chat(base: str, model: str, system: str, user: str, temperature: float) -> str:
    body = json.dumps({
        "model": model, "stream": False, "format": "json",
        "options": {"temperature": temperature, "top_p": 0.95},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }).encode()
    req = urllib.request.Request(base + "/api/chat", data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            return json.loads(resp.read().decode())["message"]["content"]
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:200]
        raise RuntimeError(f"Ollama returned HTTP {exc.code}: {detail} (is the model downloaded? run: ollama pull {model})") from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise RuntimeError("Cannot reach Ollama at " + base + ". Start the Ollama app, or run `ollama serve`.") from exc


def parse_posts(content: str) -> list[str]:
    content = re.sub(r"^```(?:json)?|```$", "", content.strip(), flags=re.MULTILINE).strip()
    try:
        data = json.loads(content)
    except ValueError:
        start, end = content.find("{"), content.rfind("}")
        if start < 0 or end <= start:
            return []
        try:
            data = json.loads(content[start:end + 1])
        except ValueError:
            return []
    items = data.get("posts") if isinstance(data, dict) else data
    out = []
    for it in items if isinstance(items, list) else []:
        text = it.get("text") if isinstance(it, dict) else it
        if isinstance(text, str) and text.strip():
            out.append(text.strip())
    return out


def pick_hashtags(cat: dict, generic: list[str], rng: random.Random) -> list[str]:
    n = rng.choices([0, 1, 2], weights=[3, 4, 3])[0]  # 0-2 hashtags, "avoid unnecessary hashtags"
    pool = list(cat.get("hashtags", [])) + (generic[:1] if rng.random() < 0.15 else [])
    return rng.sample(pool, min(n, len(pool)))


def main() -> int:
    if os.environ.get("GITHUB_ACTIONS"):
        print("generate_local.py must be run on your own computer, never in GitHub Actions.")
        return 2
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", type=int, default=45, help="how many accepted posts to produce (30-90)")
    ap.add_argument("--model", default=os.environ.get("OLLAMA_MODEL", "llama3.2:3b"))
    ap.add_argument("--categories", default="", help="comma separated category ids (default: all, by weight)")
    ap.add_argument("--per-call", type=int, default=4, help="posts requested per model call")
    ap.add_argument("--temperature", type=float, default=0.9)
    ap.add_argument("--max-calls", type=int, default=0, help="safety limit on model calls (default: count*2)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--import-now", action="store_true", help="import into data/ after generating")
    args = ap.parse_args()
    if not 30 <= args.count <= 90:
        print("Please choose --count between 30 and 90.")
        return 2

    ctx = utils.load_config()
    cats = ctx["categories"]["categories"]
    rules = ctx["rules"]
    generic = ctx["categories"].get("generic_hashtags", [])
    chosen = [c.strip() for c in args.categories.split(",") if c.strip()] or list(cats)
    bad = [c for c in chosen if c not in cats]
    if bad:
        print(f"Unknown category id(s): {bad}. Valid: {list(cats)}")
        return 2
    rng = random.Random(args.seed)
    state = utils.State()
    known = state.all_known(int(rules["duplicates"].get("archive_window", 500)))
    base = ollama_base()
    weights = [float(cats[c].get("weight", 1)) for c in chosen]
    styles = list(STYLE_GUIDE)
    accepted: list[dict] = []
    max_calls = args.max_calls or args.count * 2
    calls = rejected = 0
    print(f"Generating {args.count} posts with model {args.model} at {base} (this can take several minutes)...")

    while len(accepted) < args.count and calls < max_calls:
        calls += 1
        cid = rng.choices(chosen, weights=weights)[0]
        style = rng.choice(styles)
        cat = cats[cid]
        user = (f"Category: {cat['name']} - {cat['description']}\n"
                f"Style: {STYLE_GUIDE[style]}\n"
                f"Write {args.per_call} different posts in this style. Each must make a distinct point.")
        try:
            posts = parse_posts(chat(base, args.model, SYSTEM, user, args.temperature))
        except RuntimeError as exc:
            print(f"ERROR: {exc}")
            return 1
        for text in posts:
            tags = pick_hashtags(cat, generic, rng)
            body, _ = utils.split_hashtags(text)
            body = body.strip().strip("\"\u201c\u201d")
            cand = {"text": body, "category": cid, "hashtags": tags, "style": style}
            v = quality_filter.evaluate({**cand, "_generic_hashtags": generic}, rules, cats)
            hit = duplicate_detector.find_duplicate(body, known + accepted, rules)
            if v.ok and not hit:
                accepted.append(cand)
            else:
                rejected += 1
            if len(accepted) >= args.count:
                break
        print(f"  call {calls}: accepted {len(accepted)}/{args.count} (rejected {rejected})")

    if not accepted:
        print("No acceptable posts were produced. Try a larger model (see README) or a lower --temperature.")
        return 1
    utils.INCOMING_DIR.mkdir(exist_ok=True)
    out = utils.INCOMING_DIR / f"generated_{utils.to_ist(utils.now_utc()).strftime('%Y%m%d_%H%M')}.json"
    utils.save_json(out, {"posts": accepted})
    print(f"\nSaved {len(accepted)} posts to {out.relative_to(utils.ROOT)}")
    if len(accepted) < args.count:
        print(f"Note: only {len(accepted)} of {args.count} passed the quality rules after {calls} calls.")
    if args.import_now:
        res = import_posts.run_import(import_posts.parse_input(out), state, ctx, "ollama")
        print(f"Imported {len(res['accepted'])} posts into data/publishing_queue.json")
    else:
        print(f"Next: python scripts/import_posts.py {out.relative_to(utils.ROOT)} --source ollama")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
