"""Email the owner yesterday's numbers against the previous 7 days, with anything that needs attention.

Prints instead of sending unless --send. Days are UTC, matching the stats tables.
"""
import logging
from datetime import timedelta

import requests

from django.conf import settings
from django.core.management.base import BaseCommand
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.html import format_html_join

from jobs.services.email_service import email_service
from jobs.services.impact_metrics import competition, day_signal, impact_areas, weekly_audience

logger = logging.getLogger(__name__)

ROWS = [
    ("apply_clicks", "Apply clicks sent to employers"),
    ("job_views", "Job page views"),
    ("roles_seen", "Live roles re-seen at their source"),
    ("scout_searches", "Scout searches"),
    ("scout_unreviewed", "... of which Scout could not review"),
    ("accounts", "New accounts"),
    ("weekly_requests", "Weekly roundup signups requested"),
    ("weekly_requests_from_apply_prompt", "... of which from job pages (apply prompt and form)"),
    ("weekly_confirmed", "Weekly roundup signups confirmed"),
    ("claims_verified", "Employer pages claimed"),
    ("employer_offers_sent", "Employer offers sent"),
    ("features_sold", "Features sold ($49)"),
    ("posts_sold", "Job posts sold"),
    ("pro_checkouts", "Pro checkouts (trial starts and passes)"),
    ("pro_charges", "Pro charges collected (from Stripe reconciliation)"),
]
MONEY = ("features_sold", "posts_sold", "pro_charges")
LOW_BALANCE_USD = 5


def deepseek_balance():
    """USD left on the account Scout's review uses; 0 when unusable, None when it can't be read."""
    if not getattr(settings, "DEEPSEEK_API_KEY", ""):
        return None
    openrouter = "openrouter.ai" in settings.DEEPSEEK_BASE_URL
    url = settings.DEEPSEEK_BASE_URL + "/credits" if openrouter else "https://api.deepseek.com/user/balance"
    try:
        response = requests.get(url, timeout=15, headers={"Authorization": f"Bearer {settings.DEEPSEEK_API_KEY}"})
        response.raise_for_status()
        data = response.json()
        if openrouter:
            return float(data["data"]["total_credits"]) - float(data["data"]["total_usage"])
        if not data.get("is_available"):
            return 0.0
        return sum(float(b["total_balance"]) for b in data.get("balance_infos", []) if b.get("currency") == "USD")
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return None


def linkedin_draft():
    """A company-page post built from this month's numbers, for the owner to paste on Fridays."""
    areas = [a for a in impact_areas() if a["roles"] >= 10]
    levels = {r.label: r for r in competition("level", min_roles=10)}
    if len(areas) < 2:
        return ""
    quiet = min(areas, key=lambda a: a["per_role"])
    busy = max(areas, key=lambda a: a["per_role"])
    lines = [f"Where is it easiest to stand out in impact work right now?",
             "",
             f"Over the last 30 days on Remote Impact, {busy['label']} roles drew {busy['per_role']} apply clicks each. "
             f"{quiet['label']} roles drew {quiet['per_role']}, across {quiet['roles']:,} open roles."]
    entry, senior = levels.get("Entry Level"), levels.get("Senior")
    if entry and senior and senior.per_role and entry.per_role / senior.per_role >= 1.5:
        lines.append(f"Entry-level roles drew {entry.per_role / senior.per_role:.1f}x the clicks per role of senior ones.")
    lines += ["", "Live numbers for AI safety, effective altruism, global health, climate and more:",
              settings.SITE_URL.rstrip("/") + "/insights/ai-and-impact-work/"]
    return "\n".join(lines)


def linkedin_queue_size():
    from jobs.services.outreach import linkedin_queue
    try:
        return len(linkedin_queue()[0])
    except Exception:  # noqa: BLE001 - the signal must still send
        logger.exception("Could not build the LinkedIn outreach queue for the daily signal")
        return 0


def health_alerts(today):
    """Problems that stop Scout working: failing AI reviews and a low AI credit balance."""
    alerts = []
    if today["scout_searches"] >= 5 and today["scout_unreviewed"] >= 0.3 * today["scout_searches"]:
        alerts.append(f"Scout could not review {today['scout_unreviewed']} of {today['scout_searches']} searches, so those people saw "
                      "no matches. The AI review call is failing.")
    balance = deepseek_balance()
    if balance is not None and balance < LOW_BALANCE_USD:
        alerts.append(f"AI credit balance is ${balance:.2f}. Scout returns no matches when it runs out. "
                      "Top up at openrouter.ai/settings/credits or platform.deepseek.com.")
    return alerts


def build_signal(day):
    today = day_signal(day)
    history = [day_signal(day - timedelta(days=n)) for n in range(1, 8)]
    rows = [{"key": key, "label": label, "value": today[key],
             "average": round(sum(h[key] for h in history) / len(history), 1)} for key, label in ROWS]
    alerts = []
    sales = sum(today[k] for k in MONEY)
    if sales:
        alerts.append(f"{sales} paid event{'s' if sales != 1 else ''} yesterday. Check Stripe and thank the customer.")
    if today["roles_seen"] == 0:
        alerts.append("No live role was re-seen at its source. Imports or verify_ats_jobs may be failing: check /var/log/easyclaw_import*.log and easyclaw_ats_verify.log.")
    same_day_last_week = history[-1]["apply_clicks"]
    if same_day_last_week >= 50 and today["apply_clicks"] < 0.6 * same_day_last_week:
        alerts.append(f"Apply clicks fell to {today['apply_clicks']} from {same_day_last_week} on the same day last week.")
    alerts += health_alerts(today)
    if today["claims_verified"]:
        alerts.append("An employer claimed their page. They are your warmest lead this week.")
    queued = linkedin_queue_size()
    if queued:
        alerts.append(f"{queued} employer{'s are' if queued != 1 else ' is'} ready for a personal LinkedIn note today: "
                      f"{settings.SITE_URL.rstrip('/')}/admin/outreach/#linkedin-today")
    audience = weekly_audience()
    subject = (f"Remote Impact {day:%a %d %b}: {today['apply_clicks']} apply clicks, "
               f"{today['weekly_confirmed']} new subscribers, {sales} sale{'s' if sales != 1 else ''}")
    post = linkedin_draft() if day.weekday() == 3 else ""
    return {"day": day, "rows": rows, "alerts": alerts, "audience": audience, "subject": subject, "linkedin_post": post}


class Command(BaseCommand):
    help = "Email the owner yesterday's Remote Impact signal (prints unless --send)."

    def add_arguments(self, parser):
        parser.add_argument("--send", action="store_true")
        parser.add_argument("--alerts-only", action="store_true",
                            help="Email only when Scout reviews are failing or AI credit is low; otherwise send nothing.")

    def handle(self, *args, **options):
        if options["alerts_only"]:
            return self.send_alerts(options["send"])
        signal = build_signal(timezone.localdate() - timedelta(days=1))
        text = render_to_string("emails/daily_signal.txt", signal)
        if not options["send"]:
            self.stdout.write(signal["subject"] + "\n\n" + text)
            return
        sent = email_service.send_email(settings.OWNER_REPORT_EMAIL, signal["subject"],
                                        render_to_string("emails/daily_signal.html", signal), text=text)
        self.stdout.write(("Sent" if sent else "Failed to send") + f": {signal['subject']}")

    def send_alerts(self, send):
        alerts = health_alerts(day_signal(timezone.localdate() - timedelta(days=1)))
        if not alerts:
            self.stdout.write("No alerts")
            return
        subject = f"Remote Impact: {len(alerts)} problem{'s' if len(alerts) != 1 else ''} need{'' if len(alerts) != 1 else 's'} attention"
        text = "\n\n".join(alerts)
        if not send:
            self.stdout.write(subject + "\n\n" + text)
            return
        html = format_html_join("", "<p>{}</p>", ((alert,) for alert in alerts))
        sent = email_service.send_email(settings.OWNER_REPORT_EMAIL, subject, html, text=text)
        self.stdout.write(("Sent" if sent else "Failed to send") + f": {subject}")
