# DailyBriefing

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)

An automated morning briefing that emails me weather, calendar, tasks, and inbox highlights every weekday at 7 AM Eastern. Runs on GitHub Actions — no server, no local machine dependency.

> Full write-up: **[How I built DailyBriefing](https://coreymark.com/projects/dailybriefing/)** on coreymark.com.

![DailyBriefing sample email — dark-themed cards showing weather, calendar, tasks, and email highlights](docs/sample-briefing.png)

## What it does

A single HTML email each weekday morning covering:

- Current weather + forecast (OpenWeatherMap, Bedford IN)
- Personal + family Google Calendar events for the day
- Active task list (pulled from a private GitHub Gist)
- Unread Primary-inbox email highlights (Gmail API)
- An AI-generated daily greeting (Claude Haiku; template fallback)

## Architecture

```
GitHub Actions (weekday cron, 7 AM ET)
        |
        └── briefing.py
                ├── OpenWeatherMap API  → weather
                ├── Google Calendar API → events (personal + family)
                ├── GitHub Gist API     → TASKS.md
                ├── Gmail API (read)    → unread Primary emails
                ├── Anthropic API       → daily greeting
                └── Gmail API (send)    → HTML email to me
```

No database, no server, no container. One Python script, one cron workflow, all secrets in GitHub Actions.

## Tech stack

| Component | Tech |
|---|---|
| Orchestration | GitHub Actions |
| Language | Python 3.11+ |
| Weather | OpenWeatherMap |
| Calendar + Email | Google Calendar API, Gmail API (OAuth2) |
| Tasks | GitHub Gist |
| Greeting | Anthropic API (Claude Haiku) |

## Repo layout

```
briefing.py                # main script (data fetch + HTML render + Gmail send)
demo_data.py               # synthetic payloads for DEMO_MODE (no credentials)
.github/workflows/
  daily-briefing.yml       # weekday 7 AM ET cron trigger
requirements.txt           # Python dependencies
docs/
  sample-briefing.png      # screenshot embedded above (rendered via DEMO_MODE)
LICENSE
README.md
```

Deep walkthrough lives at [coreymark.com/projects/dailybriefing/](https://coreymark.com/projects/dailybriefing/).

## Required GitHub Secrets

Set these under `Settings → Secrets and variables → Actions`:

| Secret | Purpose |
|---|---|
| `GOOGLE_CLIENT_ID` | OAuth2 client ID |
| `GOOGLE_CLIENT_SECRET` | OAuth2 client secret |
| `GOOGLE_REFRESH_TOKEN` | Long-lived refresh token |
| `OPENWEATHERMAP_API_KEY` | Weather API key |
| `GMAIL_ADDRESS` | Recipient address |
| `FAMILY_CALENDAR_ID` | Shared calendar ID (optional) |
| `GIST_ID` | Private Gist containing TASKS.md |
| `GIST_TOKEN` | PAT with `gist` scope |
| `ANTHROPIC_API_KEY` | Claude API key (optional — falls back to template greeting) |

## Setup

The [full walkthrough on coreymark.com](https://coreymark.com/projects/dailybriefing/) covers Google Cloud project setup, OAuth2 refresh-token generation, and the cron/DST caveats. High-level steps:

1. Fork or clone this repo.
2. Create a Google Cloud project, enable the Calendar and Gmail APIs, configure an OAuth2 client (Desktop app), and generate a refresh token locally.
3. Grab an OpenWeatherMap API key, create a private Gist for your TASKS.md, create a GitHub PAT with `gist` scope, and (optional) get an Anthropic API key.
4. Add all the above as GitHub Secrets in this repo.
5. Enable the workflow under the Actions tab. It'll run Mon–Fri at 7 AM ET going forward; trigger it manually once with `workflow_dispatch` to verify.

## Demo mode

To render a sample briefing with synthetic data — no API calls, no credentials, no Gmail send:

```bash
DAILYBRIEFING_DEMO=1 python briefing.py
```

This writes the rendered HTML to `docs/sample-briefing.html` using the fake payloads in `demo_data.py`. Useful for iterating on the template without needing live data or risking an accidental email send. The screenshot above was generated this way.

## Notes

- Cron is UTC — 7 AM ET shifts by an hour with DST. See the blog post for the trade-off.
- OAuth2 app is in Test mode; refresh tokens may be revoked after 6 months of inactivity.
- Free tier only — GitHub Actions free minutes, OpenWeatherMap free tier, Google APIs free for personal use.

## License

MIT — see `LICENSE`.

## Author

Built by [Corey Wininger](https://coreymark.com). Sharing as a reference pattern; not accepting contributions.
