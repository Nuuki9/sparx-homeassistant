"""Evaluate delivery/token health and maintain one alert per child."""

import json
from dataclasses import dataclass
from datetime import datetime, timedelta

from homeassistant.components import persistent_notification
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .const import (
    CONF_EMAIL_ENTRY,
    CONF_EMAIL_LATE_DAYS,
    CONF_TOKEN_WARNING_DAYS,
    DEFAULT_EMAIL_LATE_DAYS,
    DEFAULT_TOKEN_WARNING_DAYS,
    DOMAIN,
    STALE_AFTER_HOURS,
    TOKEN_LIFETIME_DAYS,
)

MESSAGES = {
    "data_stale": "Homework has not synced successfully for 24 hours. The link, browser service or portal may need attention.",
    "email_setup": "No matching direct Sparx email has been confirmed. Check the mailbox, folder, child name and school mailing list. Ordinary forwarded emails are not matched.",
    "email_late": "The latest confirmed matching email is older than the configured delivery threshold. School holidays may explain the gap.",
    "email_unverified": "Automatic email access is still unverified after the configured follow-up period. Token expiry remains unknown.",
    "token_warning": "The active token is approaching its estimated expiry. A newer matching email may contain a replacement.",
    "token_urgent": "The active token has 24 hours or less until its estimated expiry. Check for a replacement link.",
    "token_expired": "The active token has reached its estimated 21-day lifetime. Live sync results determine whether access is still working.",
    "mail_auth": "The selected IMAP account needs authentication. Update its credentials in the IMAP integration.",
    "mail_unavailable": "Parent emails could not be checked for 24 hours. Check the IMAP connection and folder.",
    "email_invalid": "The newest matching email has no recognised parent link. Its format may have changed; a link can be supplied manually.",
    "identity_mismatch": "The newest matching link belongs to a different child or school. The working link has been preserved.",
    "link_validation": "The newest email link could not be validated for 24 hours. The working link has been preserved; check the link and browser service.",
}


@dataclass(frozen=True)
class HealthReport:
    severity: str
    reasons: tuple[str, ...]
    repair: bool


def evaluate_health(
    *,
    now: datetime,
    last_sync,
    baseline,
    valid_from,
    email_enabled,
    state: dict,
    late_days=DEFAULT_EMAIL_LATE_DAYS,
    warning_days=DEFAULT_TOKEN_WARNING_DAYS,
) -> HealthReport:
    reasons = []
    severity = "ok" if valid_from else "unknown"
    repair = False
    levels = {"ok": 0, "unknown": 0, "notice": 1, "warning": 2, "error": 3}

    def add(reason, level, needs_repair=False):
        nonlocal severity, repair
        reasons.append(reason)
        if levels[level] > levels[severity]:
            severity = level
        repair = repair or needs_repair

    if now - (last_sync or baseline) >= timedelta(hours=STALE_AFTER_HOURS):
        add("data_stale", "error", True)
    if valid_from is not None:
        remaining = valid_from + timedelta(days=TOKEN_LIFETIME_DAYS) - now
        if remaining <= timedelta(0):
            add("token_expired", "error", True)
        elif remaining <= timedelta(days=1):
            add("token_urgent", "error", True)
        elif remaining <= timedelta(days=warning_days):
            add("token_warning", "warning")
    if email_enabled:
        matched = dt_util.parse_datetime(state.get("latest_matching_date") or "")
        enabled_since = dt_util.parse_datetime(state.get("enabled_since") or "")
        if not state.get("source_verified_once", matched is not None) and state.get("last_successful_check"):
            add("email_setup", "notice")
            if enabled_since and now - enabled_since >= timedelta(days=TOKEN_LIFETIME_DAYS - warning_days):
                add("email_unverified", "warning", True)
        reference = matched or enabled_since
        if (
            late_days
            and reference is not None
            and state.get("last_successful_check")
            and now - reference > timedelta(days=late_days)
        ):
            add("email_late", "notice")
        code = state.get("failure_code")
        since = dt_util.parse_datetime(state.get("failure_since") or "")
        if code in ("mail_auth", "email_invalid", "identity_mismatch"):
            add(code, "error", True)
        elif code in ("mail_unavailable", "link_validation") and since and now - since >= timedelta(hours=24):
            add(code, "error", True)
    return HealthReport(severity, tuple(reasons), repair)


class SparxHealth:
    def __init__(self, coordinator):
        self.coordinator = coordinator

    def report(self, snapshot=None):
        c = self.coordinator
        data = snapshot if snapshot is not None else c.data
        return evaluate_health(
            now=dt_util.utcnow(),
            last_sync=dt_util.parse_datetime(data["last_successful_sync"]) if data else None,
            baseline=c.entry.created_at,
            valid_from=c.valid_from,
            email_enabled=c.email.enabled,
            state=c.email.state,
            late_days=int(c.entry.options.get(CONF_EMAIL_LATE_DAYS, DEFAULT_EMAIL_LATE_DAYS)),
            warning_days=int(c.entry.options.get(CONF_TOKEN_WARNING_DAYS, DEFAULT_TOKEN_WARNING_DAYS)),
        )

    def check(self, snapshot=None):
        c = self.coordinator
        report = self.report(snapshot)
        notification_id = f"{DOMAIN}_health_{c.entry.entry_id}"
        configuration_url = f"/config/integrations/integration/{DOMAIN}"
        message = "\n\n".join(MESSAGES[reason] for reason in report.reasons)
        message += f"\n\n[Open Sparx configuration]({configuration_url}). Use **Check emails now** or **Sync now** to test recovery."
        if "mail_auth" in report.reasons or "mail_unavailable" in report.reasons:
            message += "\n\n[Open IMAP configuration](/config/integrations/integration/imap)."
        if report.repair:
            # A Repair replaces the advisory notification, never duplicates it.
            ir.async_create_issue(
                c.hass,
                DOMAIN,
                c.issue_id,
                config_entry_id=c.entry.entry_id,
                is_fixable=True,
                is_persistent=True,
                severity=ir.IssueSeverity.ERROR if report.severity == "error" else ir.IssueSeverity.WARNING,
                translation_key="health",
                data={
                    "entry_id": c.entry.entry_id,
                    "imap_entry_id": c.entry.options.get(CONF_EMAIL_ENTRY),
                    "reauth": "mail_auth" in report.reasons,
                },
                translation_placeholders={
                    "name": c.entry.data["child"],
                    "details": message,
                    "configuration_url": configuration_url,
                },
            )
        else:
            ir.async_delete_issue(c.hass, DOMAIN, c.issue_id)
        signature = json.dumps(
            [
                report.reasons,
                report.repair,
                c.email.state.get("latest_matching_date"),
                c.valid_from.isoformat() if c.valid_from else None,
                c.entry.options.get(CONF_EMAIL_LATE_DAYS, DEFAULT_EMAIL_LATE_DAYS),
                c.entry.options.get(CONF_TOKEN_WARNING_DAYS, DEFAULT_TOKEN_WARNING_DAYS),
            ]
        )
        if signature == c.email.state.get("alert_signature"):
            return
        if report.reasons and not report.repair:
            persistent_notification.async_create(
                c.hass,
                message,
                title=f"Sparx: {c.entry.data['child']} needs attention",
                notification_id=notification_id,
            )
        else:
            persistent_notification.async_dismiss(c.hass, notification_id)
        c.email.state["alert_signature"] = signature
        c.email.store.async_delay_save(lambda: dict(c.email.state), 1)
