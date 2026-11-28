"""Record YOUR manual actions on READY posts. Nothing is ever marked POSTED automatically.

  python scripts/mark_posted.py --post-id GC-1A2B3C4D                  # I posted it (time = now)
  python scripts/mark_posted.py --post-id next --posted-at "2026-11-27 19:41"   # time in IST
  python scripts/mark_posted.py --post-id GC-1A2B3C4D --url https://x.com/The23GrowthCode/status/123
  python scripts/mark_posted.py --post-id GC-1A2B3C4D --retry          # put it back in the queue, picked first next time
  python scripts/mark_posted.py --post-id GC-1A2B3C4D --reject --reason "not happy with wording"

--post-id next  means the OLDEST READY post. A unique prefix of an id also works.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import utils

log = utils.get_logger("mark_posted")


class ActionError(Exception):
    pass


def resolve_post(state: utils.State, ref: str) -> dict:
    ref = ref.strip()
    if ref.lower() in ("next", "latest", ""):
        ready = sorted((p for p in state.posts if p["status"] == utils.READY), key=lambda p: p.get("ready_at", ""))
        if not ready:
            raise ActionError("There is no READY post to act on.")
        return ready[0]
    matches = [p for p in state.posts + state.history["posts"] if p["id"].upper().startswith(ref.upper())]
    if len(matches) != 1:
        raise ActionError(f"Post id {ref!r} matched {len(matches)} posts; use the full id (e.g. GC-1A2B3C4D).")
    return matches[0]


def confirm_posted(state: utils.State, ref: str, when, url: str | None = None) -> str:
    post = resolve_post(state, ref)
    if post["status"] == utils.POSTED:
        return f"{post['id']} is already POSTED ({utils.fmt_ist(post.get('posted_at'))}); nothing changed."
    if post["status"] != utils.READY:
        raise ActionError(f"{post['id']} is {post['status']}. Only READY posts can be confirmed as POSTED.")
    if when > utils.now_utc() + utils.timedelta_minutes(5):
        raise ActionError("posted_at is in the future; check the time (it is read as IST).")
    post["status"] = utils.POSTED
    post["posted_at"] = utils.iso(when)
    post["confirmed_at"] = utils.iso(utils.now_utc())
    if url:
        post["x_url"] = url.strip()
    state.queue["posts"] = [p for p in state.queue["posts"] if p["id"] != post["id"]]
    state.history["posts"].append(post)
    return f"{post['id']} marked POSTED at {utils.fmt_ist(post['posted_at'])}."


def retry_post(state: utils.State, ref: str) -> str:
    post = resolve_post(state, ref)
    if post["status"] != utils.READY:
        raise ActionError(f"{post['id']} is {post['status']}; only an unconfirmed READY post can be retried.")
    post.update(status=utils.QUEUED, scheduled_at=utils.iso(utils.now_utc()),
                retry_count=int(post.get("retry_count", 0)) + 1)
    for key in ("slot_id", "ready_at", "late"):
        post.pop(key, None)
    return f"{post['id']} returned to QUEUED and will be picked first by the next run."


def reject_post(state: utils.State, ref: str, reason: str) -> str:
    post = resolve_post(state, ref)
    if post["status"] == utils.POSTED:
        raise ActionError(f"{post['id']} is already POSTED and cannot be rejected.")
    state.queue["posts"] = [p for p in state.queue["posts"] if p["id"] != post["id"]]
    post.update(status=utils.REJECTED, rejected_at=utils.iso(utils.now_utc()),
                rejection_reasons=[reason or "rejected manually"])
    state.archive["posts"].append(post)
    return f"{post['id']} rejected and moved to the archive."


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--post-id", required=True, help="post id, unique prefix, or 'next' (oldest READY)")
    ap.add_argument("--posted-at", default="", help="when you posted, IST 'YYYY-MM-DD HH:MM' (default: now)")
    ap.add_argument("--url", default="", help="optional link to your X post")
    ap.add_argument("--retry", action="store_true", help="return a READY post to the queue")
    ap.add_argument("--reject", action="store_true", help="reject the post")
    ap.add_argument("--reason", default="", help="reason for --reject")
    args = ap.parse_args()
    try:
        ctx = utils.load_config()
        state = utils.State()
        if args.retry:
            msg = retry_post(state, args.post_id)
        elif args.reject:
            msg = reject_post(state, args.post_id, args.reason)
        else:
            msg = confirm_posted(state, args.post_id, utils.parse_when(args.posted_at), args.url or None)
        state.save(ctx["categories"]["categories"])
    except (ActionError, utils.DataError, ValueError) as exc:
        print(f"ERROR: {exc}")
        utils.gh_annotation("error", str(exc))
        return 1
    print(msg)
    utils.append_step_summary(f"**{msg}**")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
