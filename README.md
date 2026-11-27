# Vanier Today

A one-page, phone-friendly version of G.P. Vanier Secondary's daily announcements PDF, for a QR code students can scan.

- **Page:** `docs/index.html`, published by GitHub Pages at a fixed URL.
- **Daily update:** `.github/workflows/update.yml` runs at 11 pm Sunday–Thursday (Vancouver time) and publishes the next school day's announcements. A 6:30 am Monday–Friday retry catches PDFs posted late. Each run does nothing if that day is already published, or if no PDF is posted (weekends, holidays), so the page keeps the last edition and tells students which day it is from.
- **How it works:** `scripts/update.py` finds the PDF (`…/uploads/sites/29/YYYY/MM/Announcements-for-Month-D.pdf`, where the folder can be the month before), sends it to Claude to rewrite as short cards, and fills `template.html`.

## One-time setup

1. **API key:** create a key at console.anthropic.com. In this repo: Settings → Secrets and variables → Actions → New repository secret, name `ANTHROPIC_API_KEY`.
2. **GitHub Pages:** Settings → Pages → Source "Deploy from a branch" → Branch `main`, folder `/docs` → Save. The site appears at `https://blythegirl77.github.io/gpv-daily/`.
3. **Test run:** Actions → Update announcements → Run workflow. Optionally enter a date such as `2026-11-26` and tick "force".

## Changing things

- **Look and layout:** edit `template.html`, then run `python scripts/update.py --render-only` (or wait for the next daily run).
- **How announcements are rewritten or grouped:** edit `PROMPT` in `scripts/update.py`.
- **Schedule:** the `cron` lines in the workflow (times are UTC; each run has a summer and a winter trigger).
- **Model:** set a repository variable or env `CLAUDE_MODEL` (default `claude-opus-5-5`). Cost is roughly 10–20¢ per day the page actually updates.

If a run fails, GitHub emails the repo owner and the page simply keeps the previous day's content.
