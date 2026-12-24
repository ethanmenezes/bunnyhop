#!/usr/bin/env python3
"""
Northeastern seat watcher.

Checks Banner every few minutes and, when a seat opens in a CRN you're watching,
sends you two texts:
  Text 1: the course and its meeting times
  Text 2: just the CRN (easy to copy into registration)

Run:   python seat_watcher.py           (keeps checking until you stop it with Ctrl+C)
Test:  python seat_watcher.py --test    (sends both texts for the first CRN right away)

Needs:  pip install requests
"""
import argparse
import os
import random
import re
import smtplib
import time
from datetime import datetime
from email.message import EmailMessage

import requests

# ===================== SETTINGS =====================
TERM = "202730"                 # Spring 2027 in Northeastern's format (year + 30). Confirm in Banner.
CRNS = ["30477", "39427", "40858"]       # CRNs to watch
# Optional: exact course names to show. Any CRN not listed here uses Banner's name.
COURSE_NAMES = {
    # "30477": "FINA 2730 - Fintech and Financial Innovation",
}
CHECK_EVERY_SECONDS = 180       # 3 minutes (plus a little random delay)
SEND_METHOD = "telegram"        # "telegram", "email", or "twilio"

# Telegram: set these environment variables
#   TELEGRAM_TOKEN (from @BotFather), TELEGRAM_CHAT_ID (your chat id)
# Twilio: set these environment variables
#   TWILIO_SID, TWILIO_TOKEN, TWILIO_FROM (your Twilio number), MY_PHONE (e.g. +16175551234)
# Email-to-text: set these environment variables
#   GMAIL_ADDRESS, GMAIL_APP_PASSWORD, SMS_GATEWAY (e.g. 6175551234@tmomail.net)
# ====================================================

BASE = "https://nubanner.neu.edu/StudentRegistrationSsb/ssb"
DAYS = [("monday", "Mon"), ("tuesday", "Tue"), ("wednesday", "Wed"), ("thursday", "Thu"),
        ("friday", "Fri"), ("saturday", "Sat"), ("sunday", "Sun")]


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def new_session():
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0 (personal seat watcher)"
    s.post(f"{BASE}/term/search", params={"mode": "search"}, data={"term": TERM}, timeout=20)
    return s


def get_seats(s, crn):
    """Returns (open seats, number of people on the waitlist)."""
    r = s.get(f"{BASE}/searchResults/getEnrollmentInfo",
              params={"term": TERM, "courseReferenceNumber": crn}, timeout=20)
    r.raise_for_status()

    def grab(label):
        m = re.search(label + r":\s*</span>\s*<span[^>]*>\s*(-?\d+)", r.text)
        return int(m.group(1)) if m else None

    seats = grab("Enrollment Seats Available")
    if seats is None:
        raise ValueError(f"Couldn't read seats for CRN {crn} (check the CRN and TERM)")
    return seats, grab("Wait List Actual") or 0


def get_course_name(s, crn):
    if crn in COURSE_NAMES:
        return COURSE_NAMES[crn]
    r = s.post(f"{BASE}/searchResults/getClassDetails",
               data={"term": TERM, "courseReferenceNumber": crn}, timeout=20)

    def span(field):
        m = re.search(rf'id="{field}"[^>]*>\s*([^<]+)', r.text)
        return m.group(1).strip() if m else ""

    name = " ".join(p for p in [span("subject"), span("courseNumber")] if p)
    title = span("courseTitle")
    if title:
        name = f"{name} - {title}" if name else title
    return name or f"CRN {crn}"


def fmt_time(t):  # "1335" -> "1:35pm"
    h, m = int(t[:2]), t[2:]
    return f"{(h - 1) % 12 + 1}:{m}{'am' if h < 12 else 'pm'}"


def get_times_and_professor(s, crn):
    """Returns (schedule lines, professor names)."""
    r = s.get(f"{BASE}/searchResults/getFacultyMeetingTimes",
              params={"term": TERM, "courseReferenceNumber": crn}, timeout=20)
    times, profs = [], []
    for item in r.json().get("fmt", []):
        mt = item.get("meetingTime", {})
        days = "/".join(abbr for key, abbr in DAYS if mt.get(key))
        if mt.get("beginTime") and mt.get("endTime"):
            times.append(f"{days} {fmt_time(mt['beginTime'])}-{fmt_time(mt['endTime'])}")
        for f in item.get("faculty", []):
            name = f.get("displayName", "")
            if ", " in name:  # "Last, First" -> "First Last"
                last, first = name.split(", ", 1)
                name = f"{first} {last}"
            if name:
                profs.append(name)
    schedule = "\n".join(dict.fromkeys(times)) or "Time TBA"
    professor = ", ".join(dict.fromkeys(profs)) or "TBA"
    return schedule, professor


def send_text(body):
    if SEND_METHOD == "telegram":
        r = requests.post(
            f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendMessage",
            data={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": body},
            timeout=20,
        )
        r.raise_for_status()
    elif SEND_METHOD == "twilio":
        sid = os.environ["TWILIO_SID"]
        r = requests.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
            auth=(sid, os.environ["TWILIO_TOKEN"]),
            data={"From": os.environ["TWILIO_FROM"], "To": os.environ["MY_PHONE"], "Body": body},
            timeout=20,
        )
        r.raise_for_status()
    else:
        msg = EmailMessage()
        msg["From"] = os.environ["GMAIL_ADDRESS"]
        msg["To"] = os.environ["SMS_GATEWAY"]
        msg.set_content(body)
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
            smtp.login(os.environ["GMAIL_ADDRESS"], os.environ["GMAIL_APP_PASSWORD"])
            smtp.send_message(msg)


def alert(s, crn, seats, waitlist):
    name = get_course_name(s, crn)
    schedule, professor = get_times_and_professor(s, crn)
    send_text(crn)
    time.sleep(3)  # keeps the two messages in order
    send_text(f"Seats open: {seats}\n{name}\nProfessor: {professor}\n{schedule}")
    log(f"Alerted about CRN {crn}: {name}, {professor}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--test", action="store_true",
                        help="send both texts for the first CRN now, then exit")
    parser.add_argument("--minutes", type=float, default=0,
                        help="stop after this many minutes (0 = run forever)")
    args = parser.parse_args()
    stop_at = time.time() + args.minutes * 60 if args.minutes else None

    s = new_session()
    if args.test:
        seats, waitlist = get_seats(s, CRNS[0])
        alert(s, CRNS[0], seats, waitlist)
        return

    alerted = set()  # CRNs already texted about while still open
    log(f"Watching {', '.join(CRNS)} for term {TERM}. Ctrl+C to stop.")
    while True:
        try:
            for crn in CRNS:
                seats, waitlist = get_seats(s, crn)
                if seats > 0 and crn not in alerted:
                    alert(s, crn, seats, waitlist)
                    alerted.add(crn)
                elif seats <= 0:
                    alerted.discard(crn)  # re-alert if it fills up and opens again
                time.sleep(1)
            log("Checked. No new openings." if not alerted else f"Open and already texted: {sorted(alerted)}")
        except Exception as e:
            log(f"Error: {e}. Starting a fresh session.")
            s = new_session()
        wait = CHECK_EVERY_SECONDS + random.randint(0, 30)
        if stop_at and time.time() + wait > stop_at:
            log("Time's up for this run.")
            return
        time.sleep(wait)


if __name__ == "__main__":
    main()
