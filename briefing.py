#!/usr/bin/env python3
"""Daily Morning Briefing — delivers a summary email every weekday at 7 AM Eastern."""

import base64
import datetime
import os
import re
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape as esc

import pytz
import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

try:
    import anthropic as _anthropic
    _ANTHROPIC_AVAILABLE = True
except ImportError:
    _ANTHROPIC_AVAILABLE = False

# ── Timezone ─────────────────────────────────────────────────────────────────
EASTERN = pytz.timezone("America/Indiana/Indianapolis")

# ── Demo mode ─────────────────────────────────────────────────────────────────
DEMO = os.getenv("DAILYBRIEFING_DEMO") == "1"

if DEMO:
    from demo_data import (
        DEMO_WEATHER,
        DEMO_GREETING,
        DEMO_CALENDAR_EVENTS,
        DEMO_TASKS,
        DEMO_EMAIL_HIGHLIGHTS,
    )
    # Referenced at render time by the Tasks-card header link (line 657).
    # Fetch functions short-circuit before touching the real GIST_ID env var,
    # but render_html runs under DEMO and needs a value here.
    GIST_ID = "demo"

# ── Environment ───────────────────────────────────────────────────────────────
if not DEMO:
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


def weather_description(w):
    """Returns a short plain-English summary of the day's conditions."""
    cid   = w["condition_id"]
    high  = w["high"]
    low   = w["low"]
    spd   = w["wind_spd"]
    dirn  = w["wind_dir"]

    if cid < 300:
        sky = "Thunderstorms are expected today"
    elif cid < 400:
        sky = "Light drizzle is in the forecast"
    elif cid < 500:
        sky = "Rain showers expected throughout the day"
    elif cid < 600:
        sky = "Rainy conditions expected today"
    elif cid < 700:
        sky = "Snow is in the forecast today"
    elif cid < 800:
        sky = "Foggy or hazy conditions expected"
    elif cid == 800:
        sky = "Clear skies all day"
    elif cid == 801:
        sky = "Mostly sunny with a few clouds"
    elif cid <= 803:
        sky = "Partly cloudy skies expected"
    else:
        sky = "Overcast skies throughout the day"

    temp_range = f"temperatures ranging from {low:.0f}° to {high:.0f}°F"

    if spd >= 20:
        wind_note = f" and gusty winds out of the {dirn} at {spd:.0f} mph"
    elif spd >= 10:
        wind_note = f" with a {spd:.0f} mph {dirn} breeze"
    else:
        wind_note = ""

    return f"{sky}, with {temp_range}{wind_note}."


def weather_emoji(condition_id):
    if condition_id < 300:
        return "⛈️"
    elif condition_id < 400:
        return "🌦️"
    elif condition_id < 600:
        return "🌧️"
    elif condition_id < 700:
        return "🌨️"
    elif condition_id < 800:
        return "🌫️"
    elif condition_id == 800:
        return "☀️"
    elif condition_id == 801:
        return "🌤️"
    elif condition_id <= 803:
        return "⛅"
    else:
        return "☁️"


# ── Section 1: Weather ────────────────────────────────────────────────────────
def fetch_weather():
    """Returns structured weather data as a dict."""
    if DEMO:
        return DEMO_WEATHER
    base   = "https://api.openweathermap.org/data/2.5"
    params = {"q": "Bedford,IN,US", "units": "imperial", "appid": WEATHER_API_KEY}

    current  = requests.get(f"{base}/weather",   params=params, timeout=10).json()
    forecast = requests.get(f"{base}/forecast",  params=params, timeout=10).json()

    today = today_eastern()
    today_temps = [
        entry["main"]["temp"]
        for entry in forecast.get("list", [])
        if datetime.datetime.fromtimestamp(entry["dt"], tz=EASTERN).date() == today
    ]
    high = max(today_temps) if today_temps else current["main"]["temp_max"]
    low  = min(today_temps) if today_temps else current["main"]["temp_min"]

    weather_data    = current["weather"][0]
    condition_id    = weather_data["id"]
    conditions      = weather_data["description"].capitalize()

    return {
        "temp":         current["main"]["temp"],
        "feels_like":   current["main"]["feels_like"],
        "conditions":   conditions,
        "condition_id": condition_id,
        "wind_spd":     current["wind"]["speed"],
        "wind_dir":     wind_cardinal(current["wind"].get("deg", 0)),
        "high":         high,
        "low":          low,
        "alerts":       current.get("alerts", []),
    }


# ── Section 2: Calendar ───────────────────────────────────────────────────────
def fetch_calendar():
    """Returns a sorted list of event dicts: {time_str, label, summary}."""
    if DEMO:
        return DEMO_CALENDAR_EVENTS
    creds   = get_credentials()
    service = build("calendar", "v3", credentials=creds)

    today     = today_eastern()
    day_start = EASTERN.localize(datetime.datetime.combine(today, datetime.time.min)).isoformat()
    day_end   = EASTERN.localize(datetime.datetime.combine(today, datetime.time.max)).isoformat()

    calendars = [
        (GMAIL_ADDRESS,      "Personal"),
        (FAMILY_CALENDAR_ID, "Family"),
    ]

    raw_events = []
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
            raw_events.append((start, label, e.get("summary", "(No title)")))

    raw_events.sort(key=lambda x: x[0])

    events = []
    for start, label, summary in raw_events:
        if "T" in start:
            dt       = datetime.datetime.fromisoformat(start).astimezone(EASTERN)
            time_str = dt.strftime("%-I:%M %p")
        else:
            time_str = "All day"
        events.append({"time_str": time_str, "label": label, "summary": summary})

    return events


# ── Section 3: Tasks ──────────────────────────────────────────────────────────
def fetch_tasks():
    """Returns a dict with 'active' and 'waiting' lists of task strings."""
    if DEMO:
        return DEMO_TASKS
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
        return {"active": [], "waiting": [], "error": "Could not locate TASKS.md in gist."}

    content = tasks_file.get("content", "")
    today   = today_eastern()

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

    raw_active  = section_items(["Active", "active", "TODO", "To Do"])
    raw_waiting = section_items(["Waiting On", "Waiting", "waiting on", "waiting"])

    # Strip leading "- " and flag overdue items
    active = []
    for item in raw_active:
        text    = re.sub(r"^-\s*", "", item)
        overdue = any(
            datetime.date.fromisoformat(d) <= today
            for d in re.findall(r"\d{4}-\d{2}-\d{2}", text)
        )
        active.append({"text": text, "overdue": overdue})

    waiting = [re.sub(r"^-\s*", "", item) for item in raw_waiting]

    return {"active": active, "waiting": waiting}


# ── Section 4: Email highlights ───────────────────────────────────────────────
def fetch_email_highlights():
    """Returns a list of dicts: {sender, subject, snippet, unread}.

    Logic:
    - Fetch up to 20 unread Primary emails from the last 7 days.
    - If unread count < 10, backfill with most recent read Primary emails
      until total reaches 10.
    - Unread emails always appear first.
    """
    if DEMO:
        return DEMO_EMAIL_HIGHLIGHTS
    creds   = get_credentials()
    service = build("gmail", "v1", credentials=creds)

    unread_result = service.users().messages().list(
        userId="me", q="is:unread newer_than:7d category:primary", maxResults=20
    ).execute()
    unread_messages = unread_result.get("messages", [])

    read_messages = []
    if len(unread_messages) < 10:
        needed = 10 - len(unread_messages)
        read_result = service.users().messages().list(
            userId="me", q="is:read category:primary", maxResults=needed
        ).execute()
        read_messages = read_result.get("messages", [])

    today = today_eastern()

    def format_email_date(internal_date_ms):
        dt = datetime.datetime.fromtimestamp(int(internal_date_ms) / 1000, tz=EASTERN)
        if dt.date() == today:
            return dt.strftime("%-I:%M %p")
        return dt.strftime("%b %-d")

    def get_detail(msg, unread):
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
        date_str = format_email_date(detail.get("internalDate", 0))
        if "<" in sender:
            sender = sender.split("<")[0].strip().strip('"')
        return {"sender": sender, "subject": subject, "snippet": snippet[:120], "unread": unread, "date_str": date_str}

    emails = [get_detail(m, True)  for m in unread_messages]
    emails += [get_detail(m, False) for m in read_messages]

    return emails


# ── Greeting ─────────────────────────────────────────────────────────────────
def _greeting_fallback(weather, now):
    """Template-based greeting using day of week and weather conditions."""
    day = now.strftime("%A")
    cid = weather["condition_id"]
    temp = weather["temp"]

    day_openers = {
        "Monday":    "Hope you're ready to kick off the week",
        "Tuesday":   "Tuesday is yours",
        "Wednesday": "Halfway through the week",
        "Thursday":  "Almost to the weekend",
        "Friday":    "Happy Friday — enjoy it",
    }

    if cid == 800:
        weather_note = f"Clear skies and {temp:.0f}°F out there — looks like a good one."
    elif 801 <= cid <= 803:
        weather_note = f"A few clouds but not bad at {temp:.0f}°F."
    elif cid == 804:
        weather_note = f"Overcast today at {temp:.0f}°F."
    elif 500 <= cid < 600:
        weather_note = f"Rainy day at {temp:.0f}°F — stay dry."
    elif 200 <= cid < 300:
        weather_note = f"Storms in the area today. Stay safe."
    elif 600 <= cid < 700:
        weather_note = f"Snow outside at {temp:.0f}°F — bundle up."
    else:
        weather_note = f"Sitting at {temp:.0f}°F this morning."

    opener = day_openers.get(day, "Good morning")
    return f"Good morning, Corey. {opener}. {weather_note}"


def generate_greeting(weather, now):
    """Returns a daily greeting. Tries Claude API first, falls back to template."""
    if DEMO:
        return DEMO_GREETING
    api_key = os.environ.get("ANTHROPIC_API_KEY")

    if _ANTHROPIC_AVAILABLE and api_key:
        try:
            client = _anthropic.Anthropic(api_key=api_key)
            day       = now.strftime("%A")
            month     = now.strftime("%B")
            temp      = weather["temp"]
            conditions = weather["conditions"]
            prompt = (
                f"Write a warm, casual, one-sentence morning greeting for a person named Corey. "
                f"Today is {day} in {month}. The weather is {conditions}, {temp:.0f}°F. "
                f"Be friendly and natural. Address him by name. No quotes, just the sentence."
            )
            message = client.messages.create(
                model="claude-haiku-4-5-20251001",
                max_tokens=80,
                messages=[{"role": "user", "content": prompt}],
            )
            return message.content[0].text.strip()
        except Exception as e:
            print(f"[greeting] Claude API failed ({e}), using fallback.")

    return _greeting_fallback(weather, now)


# ── Renderers ─────────────────────────────────────────────────────────────────
def render_plain_text(weather, calendar, tasks, emails, greeting=""):
    sections = []

    if greeting:
        sections.append(greeting)

    # Weather
    w = weather
    lines = [
        "WEATHER — Bedford, IN",
        (f"{w['conditions']}. {w['temp']:.0f}°F (feels like {w['feels_like']:.0f}°F). "
         f"Wind {w['wind_dir']} at {w['wind_spd']:.0f} mph. "
         f"High {w['high']:.0f}°F / Low {w['low']:.0f}°F."),
        weather_description(w),
    ]
    for alert in w["alerts"]:
        lines.append(f"ALERT: {alert['event']} — {alert['description'][:150]}")
    sections.append("\n".join(lines))

    # Calendar
    lines = ["CALENDAR"]
    if not calendar:
        lines.append("No events today.")
    else:
        for ev in calendar:
            lines.append(f"  {ev['time_str']}  [{ev['label']}] {ev['summary']}")
    sections.append("\n".join(lines))

    # Tasks
    lines = ["TASKS"]
    if tasks.get("error"):
        lines.append(f"  {tasks['error']}")
    else:
        if tasks["active"]:
            lines.append("Active:")
            for item in tasks["active"]:
                flag = "  *** DUE/OVERDUE ***" if item["overdue"] else ""
                lines.append(f"  - {item['text']}{flag}")
        else:
            lines.append("  No active tasks.")
        if tasks["waiting"]:
            lines.append("Waiting On:")
            for item in tasks["waiting"]:
                lines.append(f"  - {item}")
        else:
            lines.append("  Nothing pending.")
    sections.append("\n".join(lines))

    # Emails
    lines = ["EMAIL HIGHLIGHTS"]
    if not emails:
        lines.append("Inbox is quiet.")
    else:
        for em in emails:
            tag = "" if em["unread"] else "  [read]"
            lines.append(f"  {em['sender']} — {em['subject']}  {em['date_str']}{tag}")
            if em["snippet"]:
                lines.append(f"    {em['snippet']}")
    sections.append("\n".join(lines))

    return "\n\n".join(sections)


def render_html(weather, calendar, tasks, emails, now, greeting=""):
    date_str = now.strftime("%A, %B %-d, %Y")
    w        = weather
    emoji    = weather_emoji(w["condition_id"])

    # ── Weather alert bar ─────────────────────────────────────────────────────
    alert_html = ""
    if w["alerts"]:
        event_text = esc(w["alerts"][0].get("event", "Weather Alert"))
        alert_html = f"""
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:12px;">
          <tr>
            <td style="background-color:#2d1f1f; border-left:3px solid #ef5350; border-radius:6px; padding:10px 14px; font-size:13px; color:#ef9a9a;">
              &#9888;&#65039; {event_text}
            </td>
          </tr>
        </table>"""

    # ── Calendar rows ─────────────────────────────────────────────────────────
    if not calendar:
        cal_rows = '<div style="font-size:14px; color:#8a8aad; font-style:italic;">No events scheduled today.</div>'
    else:
        rows = []
        for i, ev in enumerate(calendar):
            is_last   = (i == len(calendar) - 1)
            border    = "" if is_last else "border-bottom:1px solid #2a2a4a;"
            if ev["label"] == "Family":
                badge_bg    = "#2a3a3a"
                badge_color = "#ffb74d"
            else:
                badge_bg    = "#2a3a5c"
                badge_color = "#81c784"
            rows.append(f"""
          <tr>
            <td style="padding:8px 0; {border}">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
                <tr>
                  <td width="90" style="font-size:13px; font-weight:600; color:#81c784; vertical-align:top;">{esc(ev['time_str'])}</td>
                  <td style="vertical-align:top;">
                    <div style="font-size:14px; color:#ffffff; font-weight:500;">{esc(ev['summary'])}</div>
                    <div style="font-size:12px; color:#8a8aad; padding-top:2px;">
                      <span style="background-color:{badge_bg}; border-radius:4px; padding:2px 8px; font-size:11px; color:{badge_color};">{esc(ev['label'])}</span>
                    </div>
                  </td>
                </tr>
              </table>
            </td>
          </tr>""")
        cal_rows = f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{"".join(rows)}\n        </table>'

    # ── Task rows ─────────────────────────────────────────────────────────────
    if tasks.get("error"):
        active_html  = f'<div style="font-size:14px; color:#8a8aad; font-style:italic;">{esc(tasks["error"])}</div>'
        waiting_html = ""
    else:
        if tasks["active"]:
            overdue_span = '<span style="color:#ef5350; font-weight:600;"> — OVERDUE</span>'
            task_rows = []
            for item in tasks["active"]:
                flag = overdue_span if item["overdue"] else ""
                task_rows.append(
                    f'<tr><td style="padding:6px 0; font-size:14px; color:#e0e0e0;">'
                    f'<span style="color:#ffb74d; margin-right:6px;">&#9679;</span>'
                    f'{esc(item["text"])}{flag}'
                    f'</td></tr>'
                )
            task_items = "".join(task_rows)
            active_html = f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="padding-bottom:14px;">{task_items}\n        </table>'
        else:
            active_html = '<div style="font-size:14px; color:#8a8aad; font-style:italic; padding-bottom:14px;">No active tasks.</div>'

        if tasks["waiting"]:
            wait_items = "".join(
                f'<tr><td style="padding:6px 0; font-size:14px; color:#e0e0e0;">'
                f'<span style="color:#8a8aad; margin-right:6px;">&#9679;</span>{esc(item)}</td></tr>'
                for item in tasks["waiting"]
            )
            waiting_html = f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{wait_items}\n        </table>'
        else:
            waiting_html = '<div style="font-size:14px; color:#8a8aad; font-style:italic;">Nothing pending.</div>'

    # ── Email rows ────────────────────────────────────────────────────────────
    if not emails:
        email_rows = '<div style="font-size:14px; color:#8a8aad; font-style:italic;">Inbox is quiet.</div>'
    else:
        rows = []
        for i, em in enumerate(emails):
            is_last     = (i == len(emails) - 1)
            border      = "" if is_last else "border-bottom:1px solid #2a2a4a;"
            sender_color = "#ffffff" if em["unread"] else "#8a8aad"
            subject_color = "#ce93d8" if em["unread"] else "#6a6a8d"
            unread_dot  = '<span style="display:inline-block;width:7px;height:7px;border-radius:50%;background:#4fc3f7;margin-right:7px;vertical-align:middle;"></span>' if em["unread"] else '<span style="display:inline-block;width:7px;height:7px;margin-right:7px;"></span>'
            rows.append(f"""
          <tr>
            <td style="padding:10px 0; {border}">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
                <tr>
                  <td style="font-size:14px; color:{sender_color}; font-weight:500;">{unread_dot}{esc(em['sender'])}</td>
                  <td align="right" style="font-size:12px; color:#5a5a7a; white-space:nowrap; padding-left:8px;">{esc(em['date_str'])}</td>
                </tr>
              </table>
              <div style="font-size:13px; color:{subject_color}; padding-top:3px; padding-left:14px;">{esc(em['subject'])}</div>
              {"" if not em['snippet'] else f'<div style="font-size:12px; color:#8a8aad; padding-top:3px; padding-left:14px;">{esc(em["snippet"])}</div>'}
            </td>
          </tr>""")
        email_rows = f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{"".join(rows)}\n        </table>'

    # ── Assemble full HTML ────────────────────────────────────────────────────
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Morning Briefing</title>
</head>
<body bgcolor="#1a1a2e" style="margin:0; padding:0; background-color:#1a1a2e; font-family:'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; color:#e0e0e0;">

<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#1a1a2e" style="background-color:#1a1a2e; padding:20px 0;">
<tr><td align="center" bgcolor="#1a1a2e" style="background-color:#1a1a2e;">

<table role="presentation" width="600" cellpadding="0" cellspacing="0" bgcolor="#1a1a2e" style="max-width:600px; width:100%; background-color:#1a1a2e;">

  <!-- Header -->
  <tr><td bgcolor="#1a1a2e" style="padding:24px 24px 16px 24px; text-align:center; background-color:#1a1a2e;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
      <tr>
        <td style="font-size:28px; font-weight:700; color:#ffffff; letter-spacing:0.5px;">
          &#9728;&#65039; Morning Briefing
        </td>
      </tr>
      <tr>
        <td style="font-size:14px; color:#8a8aad; padding-top:6px;">
          {esc(date_str)} &nbsp;&bull;&nbsp; Bedford, IN
        </td>
      </tr>
      {f'<tr><td style="font-size:15px; color:#c5c5e8; font-style:italic; padding-top:10px;">{esc(greeting)}</td></tr>' if greeting else ''}
    </table>
  </td></tr>

  <!-- Divider -->
  <tr><td bgcolor="#1a1a2e" style="padding:0 24px; background-color:#1a1a2e;">
    <div style="height:1px; background-color:#3a3a5c;"></div>
  </td></tr>

  <!-- ============ WEATHER CARD ============ -->
  <tr><td bgcolor="#1a1a2e" style="padding:16px 24px; background-color:#1a1a2e;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#16213e" style="background-color:#16213e; border-radius:12px; border:1px solid #2a2a4a;">
      <tr><td bgcolor="#16213e" style="padding:20px; background-color:#16213e;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
          <tr>
            <td style="font-size:16px; font-weight:700; color:#4fc3f7; padding-bottom:12px;">
              <a href="https://www.google.com/search?q=weather+Bedford+IN" style="color:#4fc3f7; text-decoration:none;">&#127326;&#65039; Weather</a>
            </td>
          </tr>
        </table>
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="padding-bottom:12px;">
          <tr>
            <td width="50%" style="vertical-align:top;">
              <div style="font-size:36px; font-weight:700; color:#ffffff;">{w['temp']:.0f}&#176;F</div>
              <div style="font-size:13px; color:#8a8aad;">Feels like {w['feels_like']:.0f}&#176;F</div>
            </td>
            <td width="50%" style="vertical-align:top; text-align:right;">
              <div style="font-size:15px; color:#e0e0e0;">{emoji} {esc(w['conditions'])}</div>
              <div style="font-size:13px; color:#8a8aad; padding-top:4px;">&#127788;&#65039; Wind: {w['wind_spd']:.0f} mph {esc(w['wind_dir'])}</div>
              <div style="font-size:13px; color:#8a8aad; padding-top:2px;">High {w['high']:.0f}&#176; &nbsp;/&nbsp; Low {w['low']:.0f}&#176;</div>
            </td>
          </tr>
        </table>
        <div style="font-size:13px; color:#a0a0c0; padding-top:10px; border-top:1px solid #2a2a4a;">{esc(weather_description(w))}</div>
        {alert_html}
      </td></tr>
    </table>
  </td></tr>

  <!-- ============ CALENDAR CARD ============ -->
  <tr><td bgcolor="#1a1a2e" style="padding:8px 24px; background-color:#1a1a2e;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#16213e" style="background-color:#16213e; border-radius:12px; border:1px solid #2a2a4a;">
      <tr><td bgcolor="#16213e" style="padding:20px; background-color:#16213e;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
          <tr>
            <td style="font-size:16px; font-weight:700; color:#81c784; padding-bottom:12px;">
              <a href="https://calendar.google.com" style="color:#81c784; text-decoration:none;">&#128197; Calendar</a>
            </td>
          </tr>
        </table>
        {cal_rows}
      </td></tr>
    </table>
  </td></tr>

  <!-- ============ TASKS CARD ============ -->
  <tr><td bgcolor="#1a1a2e" style="padding:8px 24px; background-color:#1a1a2e;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#16213e" style="background-color:#16213e; border-radius:12px; border:1px solid #2a2a4a;">
      <tr><td bgcolor="#16213e" style="padding:20px; background-color:#16213e;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
          <tr>
            <td style="font-size:16px; font-weight:700; color:#ffb74d; padding-bottom:12px;">
              <a href="https://gist.github.com/coreywininger/{GIST_ID}" style="color:#ffb74d; text-decoration:none;">&#9745;&#65039; Tasks</a>
            </td>
          </tr>
        </table>
        <div style="font-size:12px; font-weight:600; color:#8a8aad; text-transform:uppercase; letter-spacing:1px; padding-bottom:8px;">Active</div>
        {active_html}
        <div style="font-size:12px; font-weight:600; color:#8a8aad; text-transform:uppercase; letter-spacing:1px; padding-bottom:8px;">Waiting On</div>
        {waiting_html}
      </td></tr>
    </table>
  </td></tr>

  <!-- ============ EMAIL HIGHLIGHTS CARD ============ -->
  <tr><td bgcolor="#1a1a2e" style="padding:8px 24px; background-color:#1a1a2e;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#16213e" style="background-color:#16213e; border-radius:12px; border:1px solid #2a2a4a;">
      <tr><td bgcolor="#16213e" style="padding:20px; background-color:#16213e;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
          <tr>
            <td style="font-size:16px; font-weight:700; color:#ce93d8; padding-bottom:12px;">
              <a href="https://mail.google.com" style="color:#ce93d8; text-decoration:none;">&#128233; Email Highlights</a>
            </td>
          </tr>
        </table>
        {email_rows}
      </td></tr>
    </table>
  </td></tr>

  <!-- Footer -->
  <tr><td bgcolor="#1a1a2e" style="padding:20px 24px 8px 24px; background-color:#1a1a2e;">
    <div style="height:1px; background-color:#3a3a5c;"></div>
  </td></tr>
  <tr><td bgcolor="#1a1a2e" style="padding:8px 24px 24px 24px; text-align:center; background-color:#1a1a2e;">
    <div style="font-size:12px; color:#5a5a7a;">
      Generated by DailyBriefing &nbsp;&bull;&nbsp; GitHub Actions &nbsp;&bull;&nbsp; <span style="color:#8a8aad;">Have a great day, Corey.</span>
    </div>
  </td></tr>

</table>

</td></tr>
</table>

</body>
</html>"""


# ── Send ──────────────────────────────────────────────────────────────────────
def send_email(subject, html_body, plain_body):
    creds   = get_credentials()
    service = build("gmail", "v1", credentials=creds)

    msg             = MIMEMultipart("alternative")
    msg["to"]       = GMAIL_ADDRESS
    msg["from"]     = GMAIL_ADDRESS
    msg["subject"]  = subject
    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body,  "html",  "utf-8"))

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
    emails = fetch_email_highlights()

    print("Generating greeting...")
    greeting = generate_greeting(weather, now)
    print(f"Greeting: {greeting}")

    plain = render_plain_text(weather, calendar, tasks, emails, greeting)
    html  = render_html(weather, calendar, tasks, emails, now, greeting)

    print("\n" + "=" * 60)
    print(plain)
    print("=" * 60 + "\n")

    if DEMO:
        out_path = os.path.join("docs", "sample-briefing.html")
        os.makedirs("docs", exist_ok=True)
        with open(out_path, "w") as f:
            f.write(html)
        print(f"[DAILYBRIEFING_DEMO] Wrote {out_path} ({len(html)} bytes). No email sent.")
    else:
        send_email(subject, html, plain)


if __name__ == "__main__":
    main()
