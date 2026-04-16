#!/usr/bin/env python3
"""Daily Morning Briefing — delivers a summary email every weekday at 7 AM Eastern."""

import base64
import datetime
import os
import re
from email.mime.text import MIMEText

import pytz
import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

# ── Timezone ─────────────────────────────────────────────────────────────────
EASTERN = pytz.timezone("America/Indiana/Indianapolis")

# ── Environment ───────────────────────────────────────────────────────────────
WEATHER_API_KEY    = os.environ["OPENWEATHERMAP_API_KEY"]
GMAIL_ADDRESS      = os.environ["GMAIL_ADDRESS"]
FAMILY_CALENDAR_ID = os.environ["FAMILY_CALENDAR_ID"]
GIST_ID            = os.environ["GIST_ID"]
GIST_TOKEN         = os.environ["GIST_TOKEN"]


# ── Google credentials ────────────────────────────────────────────────────────
def get_credentials():
    return Credentials(
        token=None,
        refresh_token=os.environ["GOOGLE_REFRESH_TOKEN"],
        client_id=os.environ["GOOGLE_CLIENT_ID"],
        client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
        token_uri="https://oauth2.googleapis.com/token",
        scopes=[
            "https://www.googleapis.com/auth/gmail.send",
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/calendar.readonly",
        ],
    )


# ── Helpers ───────────────────────────────────────────────────────────────────
def wind_cardinal(degrees):
    dirs = ["N","NNE","NE","ENE","E","ESE","SE","SSE",
            "S","SSW","SW","WSW","W","WNW","NW","NNW"]
    return dirs[round(degrees / 22.5) % 16]


def today_eastern():
    return datetime.datetime.now(EASTERN).date()


# ── Section 1: Weather ────────────────────────────────────────────────────────
def fetch_weather():
    base = "https://api.openweathermap.org/data/2.5"
    params = {"q": "Bedford,IN,US", "units": "imperial", "appid": WEATHER_API_KEY}

    current = requests.get(f"{base}/weather", params=params, timeout=10).json()
    forecast = requests.get(f"{base}/forecast", params=params, timeout=10).json()

    # Today's high/low from 3-hour forecast buckets
    today = today_eastern()
    today_temps = [
        entry["main"]["temp"]
        for entry in forecast.get("list", [])
        if datetime.datetime.fromtimestamp(entry["dt"], tz=EASTERN).date() == today
    ]
    high = max(today_temps) if today_temps else current["main"]["temp_max"]
    low  = min(today_temps) if today_temps else current["main"]["temp_min"]

    temp       = current["main"]["temp"]
    feels_like = current["main"]["feels_like"]
    wind_spd   = current["wind"]["speed"]
    wind_dir   = wind_cardinal(current["wind"].get("deg", 0))
    conditions = current["weather"][0]["description"].capitalize()

    summary = (
        f"{conditions}. {temp:.0f}°F (feels like {feels_like:.0f}°F). "
        f"Wind {wind_dir} at {wind_spd:.0f} mph. "
        f"High {high:.0f}°F / Low {low:.0f}°F."
    )

    lines = ["WEATHER — Bedford, IN", summary]

    alerts = current.get("alerts", [])
    for alert in alerts:
        lines.append(f"ALERT: {alert['event']} — {alert['description'][:150]}")

    return "\n".join(lines)


# ── Section 2: Calendar ───────────────────────────────────────────────────────
def fetch_calendar():
    creds   = get_credentials()
    service = build("calendar", "v3", credentials=creds)

    today     = today_eastern()
    day_start = EASTERN.localize(datetime.datetime.combine(today, datetime.time.min)).isoformat()
    day_end   = EASTERN.localize(datetime.datetime.combine(today, datetime.time.max)).isoformat()

    calendars = [
        (GMAIL_ADDRESS,      "Personal"),
        (FAMILY_CALENDAR_ID, "Family"),
    ]

    events = []
    for cal_id, label in calendars:
        result = service.events().list(
            calendarId=cal_id,
            timeMin=day_start,
            timeMax=day_end,
            singleEvents=True,
            orderBy="startTime",
        ).execute()
        for e in result.get("items", []):
            start = e["start"].get("dateTime", e["start"].get("date", ""))
            events.append((start, label, e.get("summary", "(No title)")))

    lines = ["CALENDAR"]
    if not events:
        lines.append("No events today.")
        return "\n".join(lines)

    events.sort(key=lambda x: x[0])
    for start, label, summary in events:
        if "T" in start:
            dt       = datetime.datetime.fromisoformat(start).astimezone(EASTERN)
            time_str = dt.strftime("%-I:%M %p")
        else:
            time_str = "All day"
        lines.append(f"  {time_str}  [{label}] {summary}")

    return "\n".join(lines)


# ── Section 3: Tasks ──────────────────────────────────────────────────────────
def fetch_tasks():
    headers = {
        "Authorization": f"token {GIST_TOKEN}",
        "Accept": "application/vnd.github.v3+json",
    }
    r = requests.get(
        f"https://api.github.com/gists/{GIST_ID}",
        headers=headers,
        timeout=10,
    )
    r.raise_for_status()

    files      = r.json().get("files", {})
    tasks_file = files.get("TASKS.md")
    if not tasks_file:
        return "TASKS\nCould not locate TASKS.md in gist."

    content = tasks_file.get("content", "")
    today   = today_eastern()

    # Parse markdown sections (## Heading → list items)
    sections: dict[str, list[str]] = {}
    current = None
    for line in content.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            sections[current] = []
        elif current is not None and line.strip().startswith("-"):
            sections[current].append(line.strip())

    def section_items(keys):
        for k in keys:
            if k in sections:
                return sections[k]
        return []

    lines = ["TASKS"]

    # Active
    active = section_items(["Active", "active", "TODO", "To Do"])
    if active:
        lines.append("Active:")
        for item in active:
            flag = ""
            for d in re.findall(r"\d{4}-\d{2}-\d{2}", item):
                if datetime.date.fromisoformat(d) <= today:
                    flag = "  *** DUE/OVERDUE ***"
                    break
            lines.append(f"  {item}{flag}")
    else:
        lines.append("  No active tasks.")

    # Waiting On
    waiting = section_items(["Waiting On", "Waiting", "waiting on", "waiting"])
    if waiting:
        lines.append("Waiting On:")
        for item in waiting:
            lines.append(f"  {item}")
    else:
        lines.append("  Nothing pending.")

    return "\n".join(lines)


# ── Section 4: Email highlights ───────────────────────────────────────────────
def fetch_email_highlights():
    creds   = get_credentials()
    service = build("gmail", "v1", credentials=creds)

    result   = service.users().messages().list(
        userId="me", q="is:unread newer_than:1d", maxResults=20
    ).execute()
    messages = result.get("messages", [])

    if not messages:
        return "EMAIL HIGHLIGHTS\nInbox is quiet."

    lines = ["EMAIL HIGHLIGHTS"]
    for msg in messages[:15]:
        detail  = service.users().messages().get(
            userId="me",
            id=msg["id"],
            format="metadata",
            metadataHeaders=["From", "Subject"],
        ).execute()
        hdrs    = {h["name"]: h["value"] for h in detail.get("payload", {}).get("headers", [])}
        sender  = hdrs.get("From", "Unknown")
        subject = hdrs.get("Subject", "(No subject)")
        snippet = detail.get("snippet", "")

        # Clean up sender: strip email address, keep display name
        if "<" in sender:
            sender = sender.split("<")[0].strip().strip('"')

        lines.append(f"  {sender} — {subject}")
        if snippet:
            lines.append(f"    {snippet[:120]}")

    return "\n".join(lines)


# ── Section 5: Send email ─────────────────────────────────────────────────────
def send_email(subject, body):
    creds   = get_credentials()
    service = build("gmail", "v1", credentials=creds)

    msg             = MIMEText(body)
    msg["to"]       = GMAIL_ADDRESS
    msg["from"]     = GMAIL_ADDRESS
    msg["subject"]  = subject

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    service.users().messages().send(userId="me", body={"raw": raw}).execute()
    print(f"Sent: {subject}")


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    now     = datetime.datetime.now(EASTERN)
    subject = f"Morning Briefing — {now.strftime('%A, %B %-d, %Y')}"

    print("Fetching weather...")
    weather = fetch_weather()

    print("Fetching calendar...")
    calendar = fetch_calendar()

    print("Fetching tasks...")
    tasks = fetch_tasks()

    print("Fetching email highlights...")
    email_highlights = fetch_email_highlights()

    body = "\n\n".join([weather, calendar, tasks, email_highlights])

    print("\n" + "=" * 60)
    print(body)
    print("=" * 60 + "\n")

    send_email(subject, body)


if __name__ == "__main__":
    main()
