# Vanier Today

A one-page, phone-friendly version of G.P. Vanier Secondary's daily announcements PDF, for a QR code students can scan.

**Live page:** https://blythegirl77.github.io/gpv-daily/ (GitHub Pages, `main` branch, `/docs` folder)

## How it updates

A Claude scheduled task runs at about 11 pm Sunday–Thursday (Vancouver time), plus a 6:30 am Monday–Friday
retry in case a PDF went up late. Each run follows [`ROUTINE.md`](ROUTINE.md):

1. `scripts/update.py fetch` works out the next school day and finds its PDF
   (`…/uploads/sites/29/YYYY/MM/Announcements-for-Month-D.pdf`; the folder can be the month before).
   If that day is already published, or no PDF is posted (weekends, holidays), the run stops and the page keeps the
   last edition, with a notice saying which day it's from.
2. Claude reads the PDF and writes the day's content as JSON (rules: `PROMPT` and `SCHEMA` in `scripts/update.py`).
3. `scripts/update.py publish` checks it and fills `template.html` into `docs/index.html`, which is committed to `main`.

## Changing things

- **Look and layout:** edit `template.html`, then run `python3 scripts/update.py render`.
- **How announcements are rewritten or grouped:** edit `PROMPT` in `scripts/update.py`.
- **Schedule:** the scheduled tasks in Claude (claude.ai/code → scheduled tasks).

## Backup: Claude API

`.github/workflows/update.yml` can do the same job with the Claude API (Actions → "Update announcements (API backup)" → Run workflow).
It is manual only and needs an `ANTHROPIC_API_KEY` repository secret, which is billed separately from a Claude plan.
