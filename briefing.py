#!/usr/bin/env python3
"""DailyBriefing — Weekday morning briefing email.

Sends a styled HTML email every weekday at 7 AM Eastern via GitHub Actions.
Data sources: OpenWeatherMap (weather), Google Calendar iCal (calendar),
GitHub Gist (tasks), Anthropic Claude Haiku (greeting).
Delivery: Gmail SMTP with App Password — no OAuth dependencies.
"""

from __future__ import annotations

import datetime
import logging
import os
import re
import smtplib
import sys
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape as esc
from typing import Any

import icalendar
import pytz
import recurring_ical_events
import requests

try:
    import anthropic as _anthropic
    _ANTHROPIC_AVAILABLE = True
except ImportError:
    _ANTHROPIC_AVAILABLE = False

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("briefing")

# ── Constants ─────────────────────────────────────────────────────────────────
EASTERN = pytz.timezone("America/Indiana/Indianapolis")
DEMO = os.getenv("DAILYBRIEFING_DEMO") == "1"

if DEMO:
    from demo_data import (
        DEMO_WEATHER,
        DEMO_GREETING,
        DEMO_CALENDAR_EVENTS,
        DEMO_TASKS,
    )
    TASKS_URL = "https://gist.github.com/coreywininger/demo"


# ── Environment ───────────────────────────────────────────────────────────────
def load_env() -> dict[str, str]:
    """Load and validate required environment variables. Exits on missing keys."""
    required = [
        "OPENWEATHERMAP_API_KEY",
        "GMAIL_ADDRESS",
        "GMAIL_APP_PASSWORD",
        "PERSONAL_CALENDAR_ICAL_URL",
        "FAMILY_CALENDAR_ICAL_URL",
    ]
    # Tasks come from a private repo when TASKS_REPO_TOKEN is set, else from the Gist.
    if not os.environ.get("TASKS_REPO_TOKEN"):
        required += ["GIST_ID", "GIST_TOKEN"]
    env: dict[str, str] = {}
    missing: list[str] = []
    for key in required:
        val = os.environ.get(key, "")
        if val:
            env[key] = val
        else:
            missing.append(key)
    if missing:
        log.error("Missing required environment variables: %s", ", ".join(missing))
        sys.exit(1)
    env["ANTHROPIC_API_KEY"] = os.environ.get("ANTHROPIC_API_KEY", "")
    env["TASKS_REPO_TOKEN"] = os.environ.get("TASKS_REPO_TOKEN", "")
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    env["TASKS_REPO"] = os.environ.get("TASKS_REPO", "") or f"{owner}/tasks"
    return env


# ── Helpers ───────────────────────────────────────────────────────────────────
def today_eastern() -> datetime.date:
    return datetime.datetime.now(EASTERN).date()


def wind_cardinal(degrees: float) -> str:
    dirs = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
            "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return dirs[round(degrees / 22.5) % 16]


def weather_emoji(condition_id: int) -> str:
    if condition_id < 300:  return "⛈️"
    if condition_id < 400:  return "🌦️"
    if condition_id < 600:  return "🌧️"
    if condition_id < 700:  return "🌨️"
    if condition_id < 800:  return "🌫️"
    if condition_id == 800: return "☀️"
    if condition_id == 801: return "🌤️"
    if condition_id <= 803: return "⛅"
    return "☁️"


def weather_description(w: dict[str, Any]) -> str:
    cid, high, low = w["condition_id"], w["high"], w["low"]
    spd, dirn = w["wind_spd"], w["wind_dir"]
    if cid < 300:        sky = "Thunderstorms are expected today"
    elif cid < 400:      sky = "Light drizzle is in the forecast"
    elif cid < 500:      sky = "Rain showers expected throughout the day"
    elif cid < 600:      sky = "Rainy conditions expected today"
    elif cid < 700:      sky = "Snow is in the forecast today"
    elif cid < 800:      sky = "Foggy or hazy conditions expected"
    elif cid == 800:     sky = "Clear skies all day"
    elif cid == 801:     sky = "Mostly sunny with a few clouds"
    elif cid <= 803:     sky = "Partly cloudy skies expected"
    else:                sky = "Overcast skies throughout the day"
    temp_range = f"temperatures ranging from {low:.0f}° to {high:.0f}°F"
    if spd >= 20:
        wind_note = f" and gusty winds out of the {dirn} at {spd:.0f} mph"
    elif spd >= 10:
        wind_note = f" with a {spd:.0f} mph {dirn} breeze"
    else:
        wind_note = ""
    return f"{sky}, with {temp_range}{wind_note}."


# ── Section 1: Weather ────────────────────────────────────────────────────────
def fetch_weather(env: dict[str, str]) -> dict[str, Any]:
    """Returns structured weather data. On error returns dict with 'error' key."""
    if DEMO:
        return DEMO_WEATHER
    try:
        base = "https://api.openweathermap.org/data/2.5"
        params = {"q": "Bedford,IN,US", "units": "imperial", "appid": env["OPENWEATHERMAP_API_KEY"]}
        current  = requests.get(f"{base}/weather",  params=params, timeout=10).json()
        forecast = requests.get(f"{base}/forecast", params=params, timeout=10).json()

        today = today_eastern()
        today_temps = [
            entry["main"]["temp"]
            for entry in forecast.get("list", [])
            if datetime.datetime.fromtimestamp(entry["dt"], tz=EASTERN).date() == today
        ]
        high = max(today_temps) if today_temps else current["main"]["temp_max"]
        low  = min(today_temps) if today_temps else current["main"]["temp_min"]
        wd   = current["weather"][0]

        return {
            "temp":         current["main"]["temp"],
            "feels_like":   current["main"]["feels_like"],
            "conditions":   wd["description"].capitalize(),
            "condition_id": wd["id"],
            "wind_spd":     current["wind"]["speed"],
            "wind_dir":     wind_cardinal(current["wind"].get("deg", 0)),
            "high":         high,
            "low":          low,
            "alerts":       current.get("alerts", []),
            "error":        None,
        }
    except Exception as exc:
        log.error("Weather fetch failed: %s", exc)
        return {"error": str(exc)}


# ── Section 2: Calendar ───────────────────────────────────────────────────────
def fetch_calendar(env: dict[str, str]) -> list[dict[str, str]]:
    """Returns sorted list of today's events from both calendars via iCal URLs.

    Each event dict: {time_str, label, summary, sort_key}
    Falls back gracefully per calendar on error.
    """
    if DEMO:
        return DEMO_CALENDAR_EVENTS

    today = today_eastern()
    events: list[dict[str, str]] = []
    calendars = [
        (env["PERSONAL_CALENDAR_ICAL_URL"], "Personal"),
        (env["FAMILY_CALENDAR_ICAL_URL"],   "Family"),
    ]

    for url, label in calendars:
        try:
            resp = requests.get(url, timeout=15)
            resp.raise_for_status()
            cal        = icalendar.Calendar.from_ical(resp.text)
            day_events = recurring_ical_events.of(cal).at(today)

            for event in day_events:
                dtstart = event.get("DTSTART")
                if dtstart is None:
                    continue
                start = dtstart.dt
                if isinstance(start, datetime.datetime):
                    start_et = (
                        start.astimezone(EASTERN)
                        if start.tzinfo else EASTERN.localize(start)
                    )
                    time_str = start_et.strftime("%-I:%M %p")
                    sort_key = start_et.isoformat()
                else:
                    # All-day event (date object)
                    time_str = "All day"
                    sort_key = str(start)

                events.append({
                    "time_str": time_str,
                    "label":    label,
                    "summary":  str(event.get("SUMMARY", "(No title)")),
                    "sort_key": sort_key,
                })
        except Exception as exc:
            log.error("Calendar fetch failed for %s: %s", label, exc)
            events.append({
                "time_str": "—",
                "label":    label,
                "summary":  f"[Calendar unavailable: {exc}]",
                "sort_key": "",
            })

    events.sort(key=lambda x: x.get("sort_key", ""))
    return events


# ── Section 3: Tasks ──────────────────────────────────────────────────────────
def tasks_url(env: dict[str, str]) -> str:
    """Link used by the Tasks heading in the email."""
    if env.get("TASKS_REPO_TOKEN"):
        return f"https://github.com/{env['TASKS_REPO']}/blob/main/TASKS.md"
    return f"https://gist.github.com/{env['GIST_ID']}"


def load_tasks_markdown(env: dict[str, str]) -> str | None:
    """Returns the text of TASKS.md, or None if the Gist doesn't contain it."""
    if env.get("TASKS_REPO_TOKEN"):
        r = requests.get(
            f"https://api.github.com/repos/{env['TASKS_REPO']}/contents/TASKS.md",
            headers={
                "Authorization": f"Bearer {env['TASKS_REPO_TOKEN']}",
                "Accept":        "application/vnd.github.raw+json",
            },
            timeout=10,
        )
        r.raise_for_status()
        return r.content.decode("utf-8")

    r = requests.get(
        f"https://api.github.com/gists/{env['GIST_ID']}",
        headers={
            "Authorization": f"token {env['GIST_TOKEN']}",
            "Accept":        "application/vnd.github.v3+json",
        },
        timeout=10,
    )
    r.raise_for_status()
    tasks_file = r.json().get("files", {}).get("TASKS.md")
    return tasks_file.get("content", "") if tasks_file else None


def fetch_tasks(env: dict[str, str]) -> dict[str, Any]:
    """Returns {active: [...], waiting: [...], error: str|None} from TASKS.md."""
    if DEMO:
        return DEMO_TASKS
    try:
        content = load_tasks_markdown(env)
        if content is None:
            return {"active": [], "waiting": [], "error": "TASKS.md not found in gist."}
        today   = today_eastern()

        sections: dict[str, list[str]] = {}
        current: str | None = None
        for line in content.splitlines():
            if line.startswith("## "):
                current = line[3:].strip()
                sections[current] = []
            elif current is not None and line.strip().startswith("-"):
                sections[current].append(line.strip())

        def section_items(keys: list[str]) -> list[str]:
            for k in keys:
                if k in sections:
                    return sections[k]
            return []

        raw_active  = section_items(["Active", "active", "TODO", "To Do"])
        raw_waiting = section_items(["Waiting On", "Waiting", "waiting on", "waiting"])

        active = []
        for item in raw_active:
            text    = re.sub(r"^-\s*", "", item)
            overdue = any(
                datetime.date.fromisoformat(d) <= today
                for d in re.findall(r"\d{4}-\d{2}-\d{2}", text)
            )
            active.append({"text": text, "overdue": overdue})

        waiting = [re.sub(r"^-\s*", "", item) for item in raw_waiting]
        return {"active": active, "waiting": waiting, "error": None}

    except Exception as exc:
        log.error("Tasks fetch failed: %s", exc)
        return {"active": [], "waiting": [], "error": str(exc)}


# ── Greeting ──────────────────────────────────────────────────────────────────
def _greeting_fallback(weather: dict[str, Any], now: datetime.datetime) -> str:
    day = now.strftime("%A")
    day_openers = {
        "Monday":    "Hope you're ready to kick off the week",
        "Tuesday":   "Tuesday is yours",
        "Wednesday": "Halfway through the week",
        "Thursday":  "Almost to the weekend",
        "Friday":    "Happy Friday — enjoy it",
    }
    cid  = weather.get("condition_id", 800)
    temp = weather.get("temp", 70.0)
    if cid == 800:            weather_note = f"Clear skies and {temp:.0f}°F out there — looks like a good one."
    elif 801 <= cid <= 803:   weather_note = f"A few clouds but not bad at {temp:.0f}°F."
    elif cid == 804:          weather_note = f"Overcast today at {temp:.0f}°F."
    elif 500 <= cid < 600:    weather_note = f"Rainy day at {temp:.0f}°F — stay dry."
    elif 200 <= cid < 300:    weather_note = "Storms in the area today. Stay safe."
    elif 600 <= cid < 700:    weather_note = f"Snow outside at {temp:.0f}°F — bundle up."
    else:                     weather_note = f"Sitting at {temp:.0f}°F this morning."
    opener = day_openers.get(day, "Good morning")
    return f"Good morning, Corey. {opener}. {weather_note}"


def generate_greeting(weather: dict[str, Any], now: datetime.datetime, api_key: str) -> str:
    """Returns a daily greeting. Tries Claude Haiku first, falls back to template."""
    if DEMO:
        return DEMO_GREETING
    if weather.get("error"):
        return _greeting_fallback({"condition_id": 800, "temp": 70.0}, now)
    if _ANTHROPIC_AVAILABLE and api_key:
        try:
            client  = _anthropic.Anthropic(api_key=api_key)
            message = client.messages.create(
                model="claude-haiku-4-5-20251001",
                max_tokens=80,
                messages=[{"role": "user", "content": (
                    f"Write a warm, casual, one-sentence morning greeting for a person named Corey. "
                    f"Today is {now.strftime('%A')} in {now.strftime('%B')}. "
                    f"The weather is {weather['conditions']}, {weather['temp']:.0f}°F. "
                    f"Be friendly and natural. Address him by name. No quotes, just the sentence."
                )}],
            )
            return message.content[0].text.strip()
        except Exception as exc:
            log.warning("Claude greeting failed (%s), using fallback.", exc)
    return _greeting_fallback(weather, now)


# ── Renderers ─────────────────────────────────────────────────────────────────
def render_plain_text(
    weather: dict[str, Any],
    calendar: list[dict[str, str]],
    tasks: dict[str, Any],
    greeting: str,
) -> str:
    sections = []

    if greeting:
        sections.append(greeting)

    # Weather
    if weather.get("error"):
        sections.append(f"WEATHER\n  [Unavailable: {weather['error']}]")
    else:
        w = weather
        lines = [
            "WEATHER — Bedford, IN",
            (f"{w['conditions']}. {w['temp']:.0f}°F (feels like {w['feels_like']:.0f}°F). "
             f"Wind {w['wind_dir']} at {w['wind_spd']:.0f} mph. "
             f"High {w['high']:.0f}°F / Low {w['low']:.0f}°F."),
            weather_description(w),
        ]
        for alert in w.get("alerts", []):
            lines.append(f"ALERT: {alert['event']} — {alert['description'][:150]}")
        sections.append("\n".join(lines))

    # Calendar
    lines = ["CALENDAR"]
    if not calendar:
        lines.append("  No events today.")
    else:
        for ev in calendar:
            lines.append(f"  {ev['time_str']}  [{ev['label']}] {ev['summary']}")
    sections.append("\n".join(lines))

    # Tasks
    lines = ["TASKS"]
    if tasks.get("error"):
        lines.append(f"  [{tasks['error']}]")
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

    return "\n\n".join(sections)


def render_html(
    weather: dict[str, Any],
    calendar: list[dict[str, str]],
    tasks: dict[str, Any],
    now: datetime.datetime,
    greeting: str,
    tasks_link: str,
) -> str:
    date_str = now.strftime("%A, %B %-d, %Y")

    # ── Weather card ─────────────────────────────────────────────────────────
    if weather.get("error"):
        weather_card_inner = f'<div style="font-size:14px; color:#8a8aad; font-style:italic;">[Weather unavailable: {esc(weather["error"])}]</div>'
    else:
        w      = weather
        emoji  = weather_emoji(w["condition_id"])
        alert_html = ""
        if w.get("alerts"):
            event_text = esc(w["alerts"][0].get("event", "Weather Alert"))
            alert_html = f"""
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:12px;">
          <tr>
            <td style="background-color:#2d1f1f; border-left:3px solid #ef5350; border-radius:6px; padding:10px 14px; font-size:13px; color:#ef9a9a;">
              &#9888;&#65039; {event_text}
            </td>
          </tr>
        </table>"""
        weather_card_inner = f"""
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
        {alert_html}"""

    # ── Calendar rows ─────────────────────────────────────────────────────────
    if not calendar:
        cal_rows = '<div style="font-size:14px; color:#8a8aad; font-style:italic;">No events scheduled today.</div>'
    else:
        rows = []
        for i, ev in enumerate(calendar):
            is_last  = (i == len(calendar) - 1)
            border   = "" if is_last else "border-bottom:1px solid #2a2a4a;"
            if ev["label"] == "Family":
                badge_bg, badge_color = "#2a3a3a", "#ffb74d"
            else:
                badge_bg, badge_color = "#2a3a5c", "#81c784"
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
        active_html  = f'<div style="font-size:14px; color:#8a8aad; font-style:italic;">[{esc(tasks["error"])}]</div>'
        waiting_html = ""
    else:
        if tasks["active"]:
            overdue_span = '<span style="color:#ef5350; font-weight:600;"> — OVERDUE</span>'
            task_rows = [
                f'<tr><td style="padding:6px 0; font-size:14px; color:#e0e0e0;">'
                f'<span style="color:#ffb74d; margin-right:6px;">&#9679;</span>'
                f'{esc(item["text"])}{overdue_span if item["overdue"] else ""}'
                f'</td></tr>'
                for item in tasks["active"]
            ]
            active_html = f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="padding-bottom:14px;">{"".join(task_rows)}\n        </table>'
        else:
            active_html = '<div style="font-size:14px; color:#8a8aad; font-style:italic; padding-bottom:14px;">No active tasks.</div>'

        if tasks["waiting"]:
            wait_rows = [
                f'<tr><td style="padding:6px 0; font-size:14px; color:#e0e0e0;">'
                f'<span style="color:#8a8aad; margin-right:6px;">&#9679;</span>{esc(item)}</td></tr>'
                for item in tasks["waiting"]
            ]
            waiting_html = f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{"".join(wait_rows)}\n        </table>'
        else:
            waiting_html = '<div style="font-size:14px; color:#8a8aad; font-style:italic;">Nothing pending.</div>'

    # ── Assemble ──────────────────────────────────────────────────────────────
    greeting_row = (
        f'<tr><td style="font-size:15px; color:#c5c5e8; font-style:italic; padding-top:10px;">{esc(greeting)}</td></tr>'
        if greeting else ""
    )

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
      {greeting_row}
    </table>
  </td></tr>

  <!-- Divider -->
  <tr><td bgcolor="#1a1a2e" style="padding:0 24px; background-color:#1a1a2e;">
    <div style="height:1px; background-color:#3a3a5c;"></div>
  </td></tr>

  <!-- WEATHER CARD -->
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
        {weather_card_inner}
      </td></tr>
    </table>
  </td></tr>

  <!-- CALENDAR CARD -->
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

  <!-- TASKS CARD -->
  <tr><td bgcolor="#1a1a2e" style="padding:8px 24px; background-color:#1a1a2e;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#16213e" style="background-color:#16213e; border-radius:12px; border:1px solid #2a2a4a;">
      <tr><td bgcolor="#16213e" style="padding:20px; background-color:#16213e;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
          <tr>
            <td style="font-size:16px; font-weight:700; color:#ffb74d; padding-bottom:12px;">
              <a href="{tasks_link}" style="color:#ffb74d; text-decoration:none;">&#9745;&#65039; Tasks</a>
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
def send_email(
    subject: str,
    html_body: str,
    plain_body: str,
    gmail_address: str,
    app_password: str,
) -> None:
    """Send the briefing via Gmail SMTP with App Password. No OAuth required."""
    msg             = MIMEMultipart("alternative")
    msg["From"]     = gmail_address
    msg["To"]       = gmail_address
    msg["Subject"]  = subject
    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body,  "html",  "utf-8"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(gmail_address, app_password)
        smtp.sendmail(gmail_address, gmail_address, msg.as_string())
    log.info("Sent: %s", subject)


# ── Main ──────────────────────────────────────────────────────────────────────
def main() -> None:
    env = {} if DEMO else load_env()
    now = datetime.datetime.now(EASTERN)

    log.info("Fetching weather...")
    weather = fetch_weather(env)

    log.info("Fetching calendar...")
    calendar = fetch_calendar(env)

    log.info("Fetching tasks...")
    tasks = fetch_tasks(env)

    log.info("Generating greeting...")
    greeting = generate_greeting(weather, now, env.get("ANTHROPIC_API_KEY", ""))
    log.info("Greeting: %s", greeting)

    link     = TASKS_URL if DEMO else tasks_url(env)
    subject  = f"Morning Briefing — {now.strftime('%A, %B %-d, %Y')}"
    plain    = render_plain_text(weather, calendar, tasks, greeting)
    html     = render_html(weather, calendar, tasks, now, greeting, link)

    if DEMO:
        import pathlib
        out = pathlib.Path("docs/sample-briefing.html")
        out.parent.mkdir(exist_ok=True)
        out.write_text(html)
        log.info("[DEMO] Wrote %s (%d bytes). No email sent.", out, len(html))
    else:
        send_email(subject, html, plain, env["GMAIL_ADDRESS"], env["GMAIL_APP_PASSWORD"])


if __name__ == "__main__":
    main()
