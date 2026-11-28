# The Growth Code - free content system (manual publishing)

**Brand:** The Growth Code  |  **Account:** [@The23GrowthCode](https://x.com/The23GrowthCode)  |  *Become 1% Better Every Day.*
**Timezone:** Asia/Kolkata (IST)  |  **Goal:** 3 original posts a day (07:00, 12:30, 19:30 IST)

This project keeps a library of original motivational posts, picks the right next one at each of your three daily
times, and puts it in a **ready-to-copy report**. **You** paste it into X and press Post, then confirm it. It costs nothing to run.

> **What this system does NOT do:** it never posts to X, never logs into X, never calls the X API or any AI API,
> and never marks a post as published by itself. Automatic posting to X is *not* part of this zero-cost design.

---

## How it works (the 7-step daily loop)

```
 you / Claude / Gemini / Ollama ──► incoming file ──► Import posts ──► QUEUED posts (data/publishing_queue.json)
                                                                         │
 07:00 / 12:30 / 19:30 IST  GitHub Actions "Daily prepare"  ◄────────────┘
        picks the best unused post, marks it READY, writes reports/daily_report.md
                                    │
 1. open the report      2. copy the READY post      3. paste & publish on X (by hand)
 4. run "Confirm posted" (GitHub Actions form, or a local script)  ──►  post becomes POSTED + timestamp
 5. next scheduled run selects another unused post
```

A post is only `POSTED` after **you** confirm it. Displaying it in a report never changes its status.

## What is free and what is not

| Part | Cost | Needs |
|---|---|---|
| GitHub repository + Actions (scheduled reports, confirmations, validation) | **Free** for public repos. Private repos have a monthly free-minutes allowance (check GitHub's current plan page). This project uses roughly 3-5 minutes of runner time per day. | A free GitHub account |
| Python scripts, JSON/YAML data | **Free** | Nothing |
| Generating posts with **Claude or Gemini in their web chat** | **No extra cost** if you already have an account/plan you can use | Your *existing* web account (no API) |
| Generating posts with **Ollama** (local AI) | **Free** software and open-source models; uses your own computer's CPU/GPU, RAM, disk and electricity | A Windows PC (8 GB RAM minimum, 16 GB comfortable) |
| X posting | **Free** - you post manually on x.com or the X app | Your X account (no developer account, no API) |
| Anything needing an API key | **Not used anywhere** | - |

There are no secrets to configure. The `.env.example` file is only for optional local Ollama settings.

---

## Folder layout

```
config/    categories.yml  schedule.yml  quality_rules.yml
data/      publishing_queue.json  posted_history.json  content_archive.json  category_stats.json  analytics_input.json
scripts/   generate_local.py  import_posts.py  validate_posts.py  select_daily_posts.py  mark_posted.py
           add_metrics.py  quality_filter.py  duplicate_detector.py  generate_report.py  utils.py
incoming/  put files to import here (examples included)
prompts/   claude_gemini_prompt.md  (copy/paste prompt for the web chats)
reports/   daily_report.md  weekly_report.md
.github/workflows/  daily_prepare.yml  confirm_posted.yml  import_posts.yml  validate_queue.yml  weekly_report.yml
```

The queue ships with **18 sample posts** (two per category) so the system works on day one. Replace or add to them whenever you like.

---

## Setup (about 15 minutes)

### 1. Create the GitHub repository
1. Sign in at github.com → **+** (top right) → **New repository**.
2. Name it `MotivationHub` (any name works). Choose **Public** (simplest for free Actions minutes) or Private.
3. Do not add a README/.gitignore (this project has them). Click **Create repository**.

### 2. Upload the project files
Easiest (no Git needed): unzip the project on your computer. On the new repo page click **uploading an existing file**,
drag in **everything inside the folder** (including the hidden `.github` folder - if your browser skips hidden folders,
use the Git route below). Click **Commit changes**.

With Git (recommended, handles hidden folders properly):
```bash
cd MotivationHub
git init -b main
git add .
git commit -m "Initial commit"
git remote add origin https://github.com/YOUR-USERNAME/MotivationHub.git
git push -u origin main
```
Check that `.github/workflows/` shows five files on GitHub.

### 3. Configure GitHub Actions permissions
**Settings → Actions → General → Workflow permissions → "Read and write permissions" → Save.**
(The workflows commit report/state files back to the repo. If you protect the `main` branch, allow GitHub Actions to push to it.)

### 4. Enable scheduled workflows
Open the **Actions** tab. If GitHub shows a button to enable workflows, click it. Then:
1. Click **Validate queue** → **Run workflow**. A green check means the configuration and sample posts are valid.
2. Click **Daily prepare (manual publishing)** → **Run workflow** (slot `auto`). After about a minute, open `reports/daily_report.md` - you will see your first READY post.

From then on the schedule runs by itself at **07:00, 12:30 and 19:30 IST**.

| Slot (IST) | UTC cron in `daily_prepare.yml` |
|---|---|
| 07:00 | `30 1 * * *` |
| 12:30 | `0 7 * * *` |
| 19:30 | `0 14 * * *` |

GitHub can start scheduled runs several minutes late (occasionally more) - this is handled safely, see *Late or missed runs*.

---

## Getting posts into the queue

You never need an API key. Pick any of these (you can mix them). Aim to keep **30+ QUEUED posts** in stock; reports warn you when fewer than 9 remain.

### Option A - Claude or Gemini web chat (free with your existing account)
1. Open `prompts/claude_gemini_prompt.md`, copy the prompt into a new chat at claude.ai or gemini.google.com.
2. Copy the reply into a plain text file, e.g. `claude_batch_1.txt`.
3. Upload it to the repo's `incoming/` folder: github.com → your repo → `incoming` → **Add file → Upload files** → Commit.
4. **Actions → Import posts → Run workflow** → file `incoming/claude_batch_1.txt`, source `claude-web` (tick *dry_run* first if you want a preview).
5. Open the run's **Summary**: it lists each accepted post with its score and each rejected post with the reason.

The web chats sometimes ignore rules; that is fine - the importer rejects anything that breaks `config/quality_rules.yml`
(statistics, famous-quote fragments, clichés, too many hashtags, duplicates...).

Accepted file formats: `.txt/.md` (posts separated by a line containing only `---`, optional `category:` / `style:` header lines, trailing hashtags) or `.json` (see `incoming/example_sample_posts.json`).

### Option B - Ollama on your Windows PC (optional, free, fully local)
Ollama runs open-source AI models **on your own computer**. GitHub Actions never touches it.

**Install**
1. Install Python 3.12 from python.org (tick *Add python.exe to PATH*), or in PowerShell: `winget install Python.Python.3.12`
2. Install Ollama: download the installer from **ollama.com/download** and run it, or: `winget install Ollama.Ollama`.
   Ollama then runs in the background (system tray) and listens only on `127.0.0.1:11434`.
3. Open PowerShell and download a model (one time):

| Model (pull command) | Approx. download | Memory needed | Notes |
|---|---|---|---|
| `ollama pull llama3.2:3b` | ~2 GB | 8 GB RAM | **Good default**, fast on CPU |
| `ollama pull gemma2:2b` | ~1.6 GB | 8 GB RAM | Lightest option, simpler writing |
| `ollama pull qwen2.5:7b` | ~4.7 GB | 16 GB RAM | Better writing quality, slower on CPU |
| `ollama pull llama3.1:8b` | ~4.9 GB | 16 GB RAM | Best quality of this list, slower |

Sizes/names are approximate and change over time - browse **ollama.com/library**. Check each model's licence if you plan commercial use.
Quick test: `ollama run llama3.2:3b "Write one short original sentence about starting before you feel ready."` (type `/bye` to exit).

**Generate a batch of 30-90 posts**
```powershell
cd path\to\MotivationHub
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python scripts\generate_local.py --count 60
```
Useful options: `--model qwen2.5:7b`, `--categories discipline,mental_strength`, `--count 30`, `--import-now`.
Generation takes minutes (CPU) - posts are already filtered for quality and duplicates and saved to `incoming\generated_YYYYMMDD_HHMM.json`.

**Validate and import into GitHub** (no merge conflicts):
1. Upload the generated file to the repo's `incoming/` folder on github.com (**Add file → Upload files**).
2. **Actions → Import posts → Run workflow**, file = that path, source = `ollama`.

(Or locally: `python scripts\import_posts.py incoming\generated_....json --source ollama`, then `git pull`, `git add data`, `git commit`, `git push`. Always `git pull` first; the bot also commits.)

If Ollama is not installed, nothing else changes - the rest of the system works with imported content.
`generate_local.py` refuses to run inside GitHub Actions and refuses non-local Ollama addresses.

### Option C - write your own
Type posts in the text format above (or edit the JSON) and import them the same way.

---

## Your daily routine

1. **Open the report.** On GitHub: `reports/daily_report.md` (or open the latest *Daily prepare* run → *Summary*).
2. **Copy the READY post.** Copy the text inside the grey box. (Optional: the "Open the X composer" link pre-fills x.com's compose box; you still press Post yourself.)
3. **Publish on X** manually (website or app) as @The23GrowthCode.
4. **Confirm it:** GitHub → **Actions → Confirm posted → Run workflow** → action `posted`, post_id = the ID in the report (or leave `next` for the oldest READY post). If you posted at a different time, enter it in IST as `2026-11-27 19:41`; blank means "now". Works from a phone browser too.
   *Locally instead:* `python scripts/mark_posted.py --post-id GC-1A2B3C4D`
5. The post is now `POSTED` with a timestamp in `data/posted_history.json`. The next scheduled run picks another unused post.

Other actions in the same form: **retry** (didn't post it - put it back; it is picked first next run), **reject** (discard it), **metrics** (record analytics, below).

**Safety rules built in**
- A READY post stays READY (and is never selected again) until you confirm, retry or reject it.
- If 3 READY posts pile up unconfirmed, new selection pauses and the report says so (limit configurable in `schedule.yml`).
- Each slot (e.g. `2026-11-27-evening`) is assigned at most once, so duplicate or repeated runs change nothing.

### Late or missed runs
- A late run attributes itself to the **most recent slot whose time has passed** and flags it "late" - still valid.
- A completely missed run loses nothing: unused posts simply stay QUEUED. Use *Daily prepare → Run workflow* with a slot (`morning`/`afternoon`/`evening`), `next`, or `auto` to catch up.
- Nothing is ever marked POSTED by a workflow, whatever happens.

---

## Reports

- **Daily:** `reports/daily_report.md` - every READY post with its ID, category, style, quality score, hashtags, scheduled IST time, copy-ready text and status **READY FOR MANUAL PUBLISHING**; today's slot table; queue health.
- **Weekly:** `reports/weekly_report.md`, generated every **Sunday ~20:00 IST** (or run *Weekly report* manually).

### Manual analytics (no X API)
X shows your numbers in **Post analytics** on x.com. Enter them yourself:
- **Per post:** *Confirm posted → action `metrics`* with post_id and any of impressions, likes, reposts, replies, profile visits, followers gained.
- **Account-level (no post_id):** action `metrics`, post_id blank, e.g. profile visits and followers gained for today.
- Locally: `python scripts/add_metrics.py --post-id GC-1A2B3C4D --impressions 1200 --likes 34 --reposts 5 --replies 3`

The weekly report shows best post, best category and slot, engagement rate **only where impressions were entered** ((likes+reposts+replies)/impressions), consistency (days with 3 posts, delay between scheduled and actual time), category distribution and recommendations. Anything not entered shows as "not entered" - nothing is estimated.

---

## Data format

`data/publishing_queue.json` holds `QUEUED` and `READY` posts; `posted_history.json` holds `POSTED`; `content_archive.json` holds `REJECTED`.

```json
{
  "id": "GC-02A1A527",
  "text": "Ambition without a calendar is just a mood. Put your goal on a date, then work backwards until tomorrow has a task.",
  "category": "success",
  "style": "contrarian",
  "hashtags": ["#Success", "#Goals"],
  "created_at": "2026-11-27T10:15:00Z",
  "scheduled_at": null,
  "status": "QUEUED",
  "quality_score": 100,
  "content_hash": "02a1a527....",
  "posted_at": null,
  "source": "claude-web"
}
```
When selected it gains `slot_id`, `scheduled_at` (the slot time), `ready_at`; when confirmed it moves to history with `posted_at` and `confirmed_at`.
**All stored timestamps are UTC (`...Z`).** Reports show IST. Times you type (`posted_at_ist`) are read as IST.
`category_stats.json` is rebuilt automatically from the other files on every change (never edit it by hand).
You may edit `text` only before import - the validator checks that `content_hash` matches.

### How posts are chosen
Highest `quality_score`, adjusted for variety: categories used recently are penalised (and the same category is never chosen twice in a row if an alternative exists or twice in one day), categories are balanced by their `weight` in `categories.yml`, and the same style twice in a row is discouraged. Tune everything in `config/schedule.yml`.

### Quality and duplicate rules (`config/quality_rules.yml`)
Rejected automatically: over 280 characters (including hashtags), more than 3 hashtags or hashtags outside the category's list, links/@mentions, statistics and health/finance claims, quotes and attributions, names of people, famous-quote fragments, clichéd openings/phrases, spam phrases, and exact/near-duplicates (character similarity, word overlap, identical openings) against the queue, history and archive. The 0-100 score rewards a short strong opening, concision, concrete wording, rhythm, originality and few hashtags.

---

## Changing things
- **Times:** edit the `cron:` lines in `.github/workflows/daily_prepare.yml` (UTC = IST − 5:30) *and* `slots[].time` in `config/schedule.yml`. Example: 08:00 IST = `30 2 * * *`.
- **Categories / weights / hashtags:** `config/categories.yml`.
- **Strictness:** `config/quality_rules.yml` (e.g. `min_quality_score`).

## Troubleshooting

| Problem | What to do |
|---|---|
| Workflow fails with "Permission denied / cannot push" | Settings → Actions → General → Workflow permissions → *Read and write*. If the branch is protected, allow Actions to push. |
| **Validate queue** fails | Open the run log: each `ERROR` names the file and post. Common causes: a JSON file edited by hand with a missing comma; `content_hash` mismatch because `text` was edited (re-import the post instead). |
| Report says "QUEUE EMPTY" / "Import more posts" | Import a new batch (Option A/B/C). |
| Report says "N READY posts are still unconfirmed" | Post & confirm them, or use `retry` / `reject`, then run *Daily prepare* again. |
| No report appeared at the scheduled time | GitHub schedules can be delayed. Check *Actions* for the run; if it is missing, run *Daily prepare* manually. Scheduled runs only work on the default branch, and GitHub may pause scheduled workflows in a public repo after about 60 days with no repository activity - re-enable under *Actions* if so. |
| Import rejected most posts | Read the reasons in the run summary (or `data/content_archive.json`); fix the prompt or text and re-import. Already-queued exact duplicates are skipped silently. |
| "Post id matched 0 posts" | Copy the ID exactly (e.g. `GC-1A2B3C4D`) or use `next`. |
| `generate_local.py` says it cannot reach Ollama | Start the Ollama app (tray icon) or run `ollama serve`; confirm the model with `ollama list`. |
| `generate_local.py` produces few posts | Use a larger model (`qwen2.5:7b`), lower `--temperature 0.7`, or generate per category. |
| Git push rejected locally | `git pull --rebase` first (the bot commits too). For imports prefer the *Import posts* workflow - it cannot conflict. |
| Posted something but forgot to confirm | Run *Confirm posted* with that post's ID and the IST time you posted. |
| Confirmed the wrong post | Edit nothing by hand; ask for the fix via a new `reject`/import, or correct `data/posted_history.json` carefully and run *Validate queue*. |

## Local commands cheat-sheet
```bash
python scripts/validate_posts.py                       # check everything
python scripts/import_posts.py incoming/FILE --dry-run # preview an import
python scripts/select_daily_posts.py --slot next       # prepare the upcoming slot
python scripts/generate_report.py --daily              # rebuild the daily report
python scripts/mark_posted.py --post-id next           # confirm the oldest READY post
python scripts/generate_report.py --weekly             # rebuild the weekly report
```
