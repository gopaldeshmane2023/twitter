"""Generate reports/daily_report.md (copy-ready posts) or reports/weekly_report.md (manual analytics).

  python scripts/generate_report.py --daily
  python scripts/generate_report.py --weekly

Reports are derived entirely from the data files and never change post status.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import utils

STATUS_TEXT = {utils.READY: "READY FOR MANUAL PUBLISHING", utils.POSTED: "POSTED",
               utils.QUEUED: "QUEUED", utils.REJECTED: "REJECTED"}


# --------------------------------------------------------------------------- daily
def _post_block(post: dict, cats: dict, brand: dict) -> list[str]:
    cat = cats.get(post["category"], {})
    copy_text = utils.compose_text(post["text"], post["hashtags"])
    suggested = post["hashtags"] or cat.get("hashtags", [])[:2]
    label = "Hashtags in the post" if post["hashtags"] else "Suggested hashtags (optional, not in the text)"
    intent = "https://x.com/intent/post?text=" + quote(copy_text, safe="")
    late = " (late run - still valid)" if post.get("late") else ""
    return [
        f"### {post['id']}  -  {STATUS_TEXT[post['status']]}", "",
        f"- **Scheduled time:** {utils.fmt_ist(post.get('scheduled_at'))}{late}",
        f"- **Post ID:** `{post['id']}`",
        f"- **Category:** {cat.get('name', post['category'])}",
        f"- **Style:** {post.get('style') or '-'}   |   **Quality score:** {post.get('quality_score')}/100",
        f"- **{label}:** {' '.join(suggested) if suggested else 'none'}",
        f"- **Publishing status:** **{STATUS_TEXT[post['status']]}**", "",
        "**Copy-ready text** (copy everything inside the box):", "",
        "```text", copy_text, "```", "",
        f"[Open the X composer with this text pre-filled]({intent}) - you still press Post yourself.", "",
        f"After you have posted it: run workflow **Confirm posted** with action `posted` and post_id `{post['id']}`.", "",
    ]


def build_daily(state: utils.State, ctx: dict, now) -> str:
    brand = ctx["schedule"]["brand"]
    cats = ctx["categories"]["categories"]
    today = utils.to_ist(now).date()
    ready = sorted((p for p in state.posts if p["status"] == utils.READY), key=lambda p: p.get("scheduled_at", ""))
    queued = [p for p in state.posts if p["status"] == utils.QUEUED]
    L = [f"# {brand['name']} - Daily Publishing Report", "",
         f"_{brand['tagline']}_  |  Account: [{brand['x_handle']}]({brand['profile_url']})", "",
         f"Generated: **{utils.fmt_ist(now)}**  (all times IST)", "",
         "> This system never posts to X for you. Posts stay **READY** until you confirm them yourself.", ""]

    L += ["## Action needed", ""]
    if ready:
        L.append(f"**{len(ready)} post(s) READY FOR MANUAL PUBLISHING.** Oldest first:")
        L.append("")
        for p in ready:
            L += _post_block(p, cats, brand)
    else:
        L += ["Nothing is waiting for you right now.", ""]

    L += ["## Today's slots", "", "| Slot | Time (IST) | Post ID | Status |", "|---|---|---|---|"]
    for slot in ctx["schedule"]["slots"]:
        sid = f"{today.isoformat()}-{slot['id']}"
        post = next((p for p in state.posts + state.history["posts"] if p.get("slot_id") == sid), None)
        if post:
            status = STATUS_TEXT[post["status"]]
            if post["status"] == utils.POSTED:
                status += " at " + utils.fmt_ist(post.get("posted_at"), "%H:%M IST")
            L.append(f"| {slot['id']} | {slot['time']} | `{post['id']}` | {status} |")
        else:
            h, m = (int(x) for x in slot["time"].split(":"))
            upcoming = utils.to_ist(now).replace(hour=h, minute=m, second=0, microsecond=0) > utils.to_ist(now)
            L.append(f"| {slot['id']} | {slot['time']} | - | {'Upcoming' if upcoming else 'No post assigned (run missed, paused or queue empty)'} |")
    L.append("")

    L += ["## Queue health", "", f"- QUEUED posts available: **{len(queued)}**",
          f"- READY awaiting confirmation: **{len(ready)}**",
          f"- POSTED so far: **{len(state.history['posts'])}**"]
    low = int(ctx["schedule"]["selection"].get("low_queue_threshold", 9))
    if len(queued) == 0:
        L.append("- **WARNING: the queue is empty. Import more posts (see README).**")
    elif len(queued) < low:
        L.append(f"- **Warning: fewer than {low} QUEUED posts left. Import more soon.**")
    cap = int(ctx["schedule"]["selection"].get("max_pending_ready", 3))
    if len(ready) >= cap:
        L.append(f"- **Warning: {len(ready)} unconfirmed READY posts - new selections are paused until you confirm/retry/reject.**")
    by_cat = Counter(p["category"] for p in queued)
    L += ["", "| Category | QUEUED |", "|---|---|"]
    L += [f"| {c['name']} | {by_cat.get(cid, 0)} |" for cid, c in cats.items()]
    L += ["", "## How to confirm", "",
          "1. GitHub → **Actions** → **Confirm posted** → **Run workflow** → action `posted`, post_id = the ID above "
          "(or `next` for the oldest READY post). Optionally enter the time you posted (IST).",
          "2. Or locally: `python scripts/mark_posted.py --post-id GC-XXXXXXXX`",
          "3. Changed your mind? Use action `retry` (re-queue, picked first next time) or `reject`.", ""]
    return "\n".join(L)


# --------------------------------------------------------------------------- weekly
def _latest_metrics(store: dict) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    for e in sorted(store.get("entries", []), key=lambda x: x.get("recorded_at", "")):
        if e.get("post_id"):
            latest[e["post_id"]] = e
    return latest


def _rate(m: dict | None) -> float | None:
    if not m or not m.get("impressions"):
        return None
    return (m.get("likes", 0) + m.get("reposts", 0) + m.get("replies", 0)) / m["impressions"]


def _interactions(m: dict | None) -> int:
    return sum((m or {}).get(k, 0) for k in ("likes", "reposts", "replies"))


def build_weekly(state: utils.State, ctx: dict, store: dict, now) -> str:
    brand = ctx["schedule"]["brand"]
    cats = ctx["categories"]["categories"]
    target = int(ctx["schedule"].get("weekly", {}).get("target_posts_per_week", 21))
    end = utils.to_ist(now).date()
    days = [end - timedelta(days=i) for i in range(6, -1, -1)]
    posted = [p for p in state.history["posts"] if p.get("posted_at") and utils.to_ist(utils.parse_iso(p["posted_at"])).date() in days]
    metrics = _latest_metrics(store)
    per_day = Counter(utils.to_ist(utils.parse_iso(p["posted_at"])).date() for p in posted)
    L = [f"# {brand['name']} - Weekly Report", "",
         f"_{brand['tagline']}_", "",
         f"Period: **{days[0].isoformat()} to {days[-1].isoformat()}** (IST). Generated {utils.fmt_ist(now)}.", "",
         "> Metrics below come from numbers you entered manually. Missing numbers are shown as 'not entered' and never estimated.", ""]

    L += ["## Posting consistency", "",
          f"- Posts confirmed as POSTED: **{len(posted)} of {target}** planned ({len(posted) / target * 100:.0f}%)",
          f"- Days with all {len(ctx['schedule']['slots'])} posts: **{sum(1 for d in days if per_day[d] >= len(ctx['schedule']['slots']))} of 7**",
          f"- Days with no post: **{sum(1 for d in days if per_day[d] == 0)}**", "",
          "| Day | Posted |", "|---|---|"]
    L += [f"| {d.strftime('%a %d %b')} | {per_day[d]} |" for d in days]
    delays = []
    for p in posted:
        if p.get("scheduled_at"):
            delays.append((utils.parse_iso(p["posted_at"]) - utils.parse_iso(p["scheduled_at"])).total_seconds() / 60)
    if delays:
        delays.sort()
        L += ["", f"- Median delay between scheduled time and your posting: **{delays[len(delays) // 2]:.0f} min**"]
    L.append("")

    L += ["## Category distribution", "", "| Category | Posts | Share |", "|---|---|---|"]
    dist = Counter(p["category"] for p in posted)
    for cid, c in cats.items():
        n = dist.get(cid, 0)
        L.append(f"| {c['name']} | {n} | {n / len(posted) * 100:.0f}% |" if posted else f"| {c['name']} | 0 | - |")
    L.append("")

    measured = [p for p in posted if p["id"] in metrics]
    L += ["## Performance", "", f"- Posts with metrics entered: **{len(measured)} of {len(posted)}**"]
    imps = sum(metrics[p["id"]].get("impressions", 0) for p in measured)
    inter = sum(_interactions(metrics[p["id"]]) for p in measured)
    L.append(f"- Total impressions (entered): **{imps}**; interactions: **{inter}**")
    if imps:
        L.append(f"- Overall engagement rate: **{inter / imps * 100:.2f}%** (likes + reposts + replies / impressions)")
    week_dates = {d.isoformat() for d in days}
    acct = [e for e in store.get("entries", []) if not e.get("post_id") and e.get("date") in week_dates]
    visits = sum(e.get("profile_visits", 0) for e in acct) + sum(metrics[p["id"]].get("profile_visits", 0) for p in measured)
    gained = sum(e.get("followers_gained", 0) for e in acct) + sum(metrics[p["id"]].get("followers_gained", 0) for p in measured)
    has_visits = any("profile_visits" in e for e in acct) or any("profile_visits" in metrics[p["id"]] for p in measured)
    has_gain = any("followers_gained" in e for e in acct) or any("followers_gained" in metrics[p["id"]] for p in measured)
    L.append(f"- Profile visits: **{visits if has_visits else 'not entered'}**")
    L.append(f"- Followers gained: **{gained if has_gain else 'not entered'}**")
    L.append("")

    L += ["### Best-performing post", ""]
    rated = [p for p in measured if _rate(metrics[p["id"]]) is not None]
    if rated:
        best = max(rated, key=lambda p: _rate(metrics[p["id"]]))
        basis = f"engagement rate {_rate(metrics[best['id']]) * 100:.2f}%"
    elif measured:
        best = max(measured, key=lambda p: _interactions(metrics[p["id"]]))
        basis = f"{_interactions(metrics[best['id']])} interactions (no impressions entered, so no rate)"
    else:
        best = None
    if best:
        L += [f"> {best['text'].replace(chr(10), ' ')}", "",
              f"`{best['id']}` - {cats.get(best['category'], {}).get('name', best['category'])} - {basis}."]
    else:
        L.append("Not enough data: enter metrics with the **Confirm posted** workflow (action `metrics`).")
    L.append("")

    by_cat, by_slot = defaultdict(list), defaultdict(list)
    for p in rated:
        r = _rate(metrics[p["id"]])
        by_cat[p["category"]].append(r)
        by_slot[p.get("slot_id", "-")[11:] or "-"].append(r)
    L += ["### Best-performing category", ""]
    if by_cat:
        L += ["| Category | Posts | Avg engagement rate |", "|---|---|---|"]
        for cid, rs in sorted(by_cat.items(), key=lambda kv: -sum(kv[1]) / len(kv[1])):
            L.append(f"| {cats.get(cid, {}).get('name', cid)} | {len(rs)} | {sum(rs) / len(rs) * 100:.2f}% |")
    else:
        L.append("Not enough data (needs impressions plus likes/reposts/replies for at least one post).")
    L.append("")
    if by_slot:
        L += ["### Time-slot performance", "", "| Slot | Posts | Avg engagement rate |", "|---|---|---|"]
        for s, rs in sorted(by_slot.items(), key=lambda kv: -sum(kv[1]) / len(kv[1])):
            L.append(f"| {s} | {len(rs)} | {sum(rs) / len(rs) * 100:.2f}% |")
        L.append("")

    queued = sum(1 for p in state.posts if p["status"] == utils.QUEUED)
    recs = []
    if len(posted) < target:
        recs.append(f"You confirmed {len(posted)} of {target} posts. If you posted more than that, confirm them so reports stay accurate; otherwise try to publish each READY post close to its slot time.")
    if len(measured) < max(3, len(posted) // 2):
        recs.append("Enter metrics for more posts (impressions, likes, reposts, replies) 24-48 hours after posting so the best-category analysis works.")
    if by_cat and len(by_cat) >= 2:
        ranked = sorted(by_cat.items(), key=lambda kv: -sum(kv[1]) / len(kv[1]))
        recs.append(f"'{cats[ranked[0][0]]['name']}' led on engagement; consider raising its weight in config/categories.yml (small samples - treat as a hint).")
    if posted:
        top_share = max(dist.values()) / len(posted)
        if top_share > 0.35:
            recs.append("One category made up over 35% of posts; check category weights or the QUEUED mix for balance.")
        missing = [cats[c]["name"] for c in cats if dist.get(c, 0) == 0]
        if missing:
            recs.append("No posts this week in: " + ", ".join(missing) + ".")
    if queued < 21:
        recs.append(f"Only {queued} QUEUED posts remain. Import 30-90 fresh posts before the queue runs dry.")
    if not recs:
        recs.append("Keep the current plan; nothing needs changing.")
    L += ["## Recommendations for next week", ""] + [f"- {r}" for r in recs] + [""]
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--daily", action="store_true")
    g.add_argument("--weekly", action="store_true")
    args = ap.parse_args()
    try:
        ctx = utils.load_config()
        state = utils.State()
        now = utils.now_utc()
        utils.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        if args.weekly:
            store = utils.load_json(utils.ANALYTICS_FILE, {"version": 1, "entries": []})
            text, name = build_weekly(state, ctx, store, now), "weekly_report.md"
        else:
            text, name = build_daily(state, ctx, now), "daily_report.md"
        (utils.REPORTS_DIR / name).write_text(text, encoding="utf-8", newline="\n")
    except (utils.DataError, ValueError) as exc:
        print(f"ERROR: {exc}")
        utils.gh_annotation("error", str(exc))
        return 2
    print(f"Wrote reports/{name}")
    utils.append_step_summary(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
