# DailyBriefing

Automated weekday morning briefing delivered via HTML email at 7:00 AM Eastern.

## What It Does

Aggregates five data sources into a single styled email:

- **Weather** — Current conditions, temperature, wind, and alerts for Bedford, IN (OpenWeatherMap API)
- **Calendar** — Personal and family events from Google Calendar
- **Tasks** — Active and waiting items from TASKS.md (synced via GitHub Gist)
- **Email Highlights** — Actionable unread messages from the last 24 hours (Gmail API)

## How It Works

A Python script runs on a GitHub Actions cron schedule. All credentials are stored as GitHub Secrets — no local machine dependency.

```
GitHub Actions (weekdays, 7 AM ET)
  └── briefing.py
        ├── OpenWeatherMap API → Weather
        ├── Google Calendar API → Events
        ├── GitHub Gist API → Tasks
        ├── Gmail API (read) → Email scan
        └── Gmail API (send) → HTML briefing email
```

## Setup

See the full technical documentation in the MiniGuru workspace:
`reference/dailybriefing-documentation.md`

## Built With

Python, GitHub Actions, Google OAuth2, OpenWeatherMap API, Gmail API, Google Calendar API
