# Sparx Parent for Home Assistant

Collect homework data from the Sparx parent portal using a link from a parent
email and an existing Browserless v1 service. Supports Sparx Maths, Reader and
Science. This is an unofficial integration and is unaffiliated with Sparx Learning.

The first version focuses on data collection for dashboards and automations.
EduLink remains a separate integration. Each Sparx record includes a source,
product, assignment identifier where available, deadline, completion percentage,
status and the additional details exposed by the parent pages.

## Requirements

- Home Assistant 2026.12 or newer. This prototype is tested against 2026.12.1.
- Browserless v1, such as an existing `browserless/chrome` service.
- A current link from a Sparx parent email. A Reader link can access the overview
  and other enabled Sparx products for the same child.

Browserless v2 and Sockpuppet have different APIs and are not supported by this
initial version. A browser service is required because the normal HTTP request
encounters a browser challenge on the tested portal.

## Install

The repository must be public before the standard Home Assistant Marketplace can
read it. While it is private, use the manual installation below for testing.

### Marketplace

After the repository is public and the first release is published:

1. Open **Settings → Marketplace → Add from link**.
2. Enter `https://github.com/Nuuki9/sparx-homeassistant` and install the integration.
3. Follow any restart prompt, then open **Settings → Devices & services → Add integration**.
4. Choose **Sparx Parent**.

### Manual development installation

Copy `custom_components/sparx_parent` into your Home Assistant configuration's
`custom_components` directory and restart Home Assistant. Then add **Sparx Parent**
through Devices & services.

### Set up

Enter the Browserless address as it is reachable from Home Assistant. For containers
on the same Docker network this may be:

```text
http://playwright:3000/?stealth=1&--disable-web-security=true
```

An HTTP or WebSocket root URL is accepted. The integration uses Browserless v1's
`/function` HTTP API and launches isolated browser sessions with the connection
options. The defaults match the launch options used by the tested existing
ChangeDetection.io installation. Both options can be overridden in the URL.

Paste the full parent email link into the second field. Direct Sparx links and
Postmark tracking links are accepted. The tracking wrapper is decoded locally.
Token validity is learned from the original Sparx email. A link alone does not
establish its original date, so validity remains unknown until an email supplies it.
The date is displayed without a time, while the original timestamp is retained
internally for the countdown. Manually entered dates from earlier versions are
cleared during upgrade because their email provenance cannot be established.

Use the integration's **Configure** cog to change the browser address or supply a
replacement parent link later. A blank replacement link keeps the saved one.
Email ingestion settings appear first, followed by a separate homework sync section.
Connection changes are validated against the same child and school, including a
complete homework sync, before replacing the working configuration. Polling,
look-ahead and email settings remain editable while offline and do not change
the last successful sync timestamp. The **Reconfigure** menu uses the same fields.

The sync interval defaults to **30 minutes** and controls the 15:00–20:00 window.
The quieter period stays at two hours. **Outstanding homework look-ahead** defaults
to **7 days**. A value of 0 includes today; a value of 7 includes due dates up to
seven days after today, inclusively. Overdue work is excluded from outstanding
trackers. When the exact due time is known, work becomes overdue after that time;
otherwise it becomes overdue the day after its due date.

## Data exposed

One device is created for the child, with these entities:

| Sensor | Data |
| --- | --- |
| Homework outstanding | Integer count within the look-ahead, excluding completed and overdue work. `homework` contains just the matching assignments. |
| Maths / Reader / Science progress | Maths and Science use the percentage on the parent overview. Reader uses Sparx’s percentage below 100%, and can show the SRP ratio above it once Sparx reports at least 100%. Attributes describe only the current assignment for that subject. |
| Maths / Reader / Science due | Current assignment's deadline, including completed and overdue assignments. Uses a timestamp when the due time is known, otherwise a date. Unknown only when no deadline is available. Attributes describe that subject's current assignment. |
| Maths / Reader / Science homework outstanding | Binary sensors, on when that subject has outstanding work within the look-ahead, excluding overdue work. Attributes describe that subject's current assignment even when the flag is off. |
| Homework due today / tomorrow / this week | Integer counts of outstanding work due in the period, excluding overdue work and without look-ahead filtering. This week runs Monday through Sunday. `homework` contains just the matching assignments. |
| Outstanding homework calendar | All-day events on the due dates of outstanding items with known dates, without look-ahead filtering. Completed and overdue homework is removed. The exact deadline is retained in each event description. |
| Homework data status | Freshness, snapshot revision and sync diagnostics. |
| Observed overdue homework | Count and details of visible overdue assignments. Older catch-up coverage is unknown. |
| Last successful sync | The last time the complete snapshot was retrieved successfully. |
| Token valid from | Diagnostic date derived from the original Sparx email, displayed in Home Assistant's timezone. Unknown for manual links without a known original email date. |
| Token valid for | Diagnostic countdown in days, assuming the documented 21-day lifetime. Unknown when the original date is unknown. |
| Email ingestion | Diagnostic status of automatic email processing, with last-check time, original date of the last imported email and a credential-free error when applicable. |
| Last email imported | Diagnostic timestamp of the last successful automatic email import. Unknown until an email has been imported. |
| Latest Sparx email | Diagnostic original send timestamp of the latest matching direct email, even if its link cannot be imported. Retained after the email leaves the search window. |
| Sparx email age | Days since that matching email was sent. Unknown until one is found. |
| Attention required | Diagnostic binary sensor with severity and reason codes for delivery, token or sync issues. Available for your own alert automations. |
| Maths / Science - XP Level | The subject's current XP level. |
| Maths / Science - Total XP | The subject's cumulative XP, with long-term statistics enabled. |
| Reader - Total SRP | Cumulative Sparx Reading Points, with long-term statistics enabled. |
| Reader - Gold Reader | Binary sensor based on the portal's actual Gold Reader status banner, independently of homework stars. |
| Reader - Star Streak | Consecutive starred assignments, seeded from the visible history and retained across refreshes, restarts and replacement links. |
| Reader - Current Book | The first, most recently read book shown by the portal. Title as the state, with author, description and `progress_percent` attributes. If the latest book is finished, it remains shown until another book appears first. |
| Reader - Current Book progress | That book's completion percentage, separate from weekly SRP homework progress. |

A **Sync now** button requests an immediate homework refresh. **Check emails now**
checks the configured IMAP connection immediately, including when automatic ingestion
is disabled. Both remain available when homework data is stale; the email button
requires an IMAP connection to be selected. The look-ahead affects only the outstanding integer and
binary sensors. Due-date sensors show the current assignment regardless of status;
period counts and the calendar include all outstanding work that is not overdue.
Undated work remains in the unfiltered data, but cannot be
included in a dated window or placed on the calendar.

Each exposed assignment contains `subject`, `due_date`, `due_at`, `progress`, and
an `assignment` object with its identifier, status and available work details.
The work details include current task text for Maths/Science and `reading_points`
for Reader. The four count sensors expose these as a `homework` list, limited to
their counted assignments. Each subject's three entities expose the same fields
for that subject only. Account totals, previous assignments, reading history and
full page snapshots are omitted from these attributes.

The collected snapshot preserves the current assignment records internally,
including completed work, subject-page text and previous completion totals.
A collected incomplete assignment past its deadline is exposed with `assignment.status`
of `overdue`, separately from `outstanding`. Completion uses a scoped provider
status if one is collected, or Sparx’s reported percentage (100% or higher is
complete). For Reader, the display uses the higher of reported progress and
the SRP ratio only when reported progress reaches 100% and the SRP target is
positive. For example, reported 100% with 637/300 SRP displays 212.3%, while
reported 99% displays 99%. SRP values and the display basis are exposed
separately. Missing progress is unknown unless Sparx confirms no current homework.
Task details remain text rather than a common per-task schema. The integration
does not infer task titles or other information absent from the parent view.

Achievement sensors remain available even when no homework is currently assigned,
subject to the same 24-hour freshness rule as other subject data. Missing metrics
and books appear as unknown. The current book description is collected from its
read-only summary dialog; if that optional dialog cannot be read, the description
is unknown while other data continues to sync.

### Reader recognition

Gold Reader status and homework stars are different measures. The integration
reads Gold Reader directly from the portal rather than guessing from stars. See
[Sparx's explanation](https://support.sparxreader.com/en/articles/801803-gold-reader-status).

Star Streak counts consecutive **assignments**, rather than calendar weeks, so a
holiday with no homework does not itself break a streak. An awarded current star
counts immediately. A current assignment without a star remains pending until its
deadline; it does not break the previous streak while there is time to earn one.
An unstarred assignment after its deadline breaks the streak.

The portal currently exposes the last five assignments plus the current one.
If every visible assignment is starred, the streak may have begun earlier: the
sensor's `at_least` attribute is true, indicating a confirmed minimum. The `since`
attribute is the oldest counted assignment's due date, and `pending_due_date`
identifies an active unstarred assignment where applicable. Stored results allow
streaks to grow beyond the visible history without counting repeat polls as new
assignments. Unknown results or a gap beyond the visible history stop the count at
what can be confirmed. A fresh installation cannot recover earlier invisible stars.

Deadlines use **Europe/London**, including daylight saving. Dates without a year
use the nearest matching calendar date. Unknown due times remain unset in attributes.

Polling follows Home Assistant's configured timezone:

- From 15:00 to 20:00, at the configured interval (30 minutes by default).
- Outside that window, at 20:00, 22:00, 00:00, 02:00, 04:00, 06:00, 08:00, 10:00,
  12:00 and 14:00.
- The faster window starts with a poll at 15:00. A manual refresh keeps the next
  scheduled wall-clock slot. Interval slots are anchored at 15:00, with a switch
  to the quiet schedule at 20:00. Initial setup and restarts also request a refresh.

A failed subject read rejects the whole refresh, so a partial page cannot replace
a complete snapshot. Existing homework values remain available for up to 24 hours
after the last complete sync. After that they become unavailable. A local health
clock checks freshness and updates the validity countdown every minute, even
between network polls. Diagnostics and Sync now remain available.

After 24 hours without a successful sync, Home Assistant creates a **Repair**. It
includes a link to the Sparx configuration page, and its **Fix** button opens the
connection form. Opening or cancelling the form leaves the issue in place. A
successful sync clears the stale-data reason; other unresolved health issues may
remain. Each child has a separate combined alert, as described below.

The last complete snapshot is cached across restarts. The first setup requires a
successful refresh. On later restarts, cached data less than 24 hours old remains
available during connection failures; older homework data is unavailable.

Large homework attributes are excluded from recorder history. Their current value
is available to templates and automations. The integration keeps the latest
full snapshot, rather than an archive of every weekly homework. The small dated
star results are retained separately within the cache to maintain the Star Streak.

## Family Hub snapshot (schema 1)

Call `sparx_parent.get_snapshot` with the child's `config_entry_id` and
request a response. The action reads the cached observation without contacting
Sparx. For example, a Home Assistant script can use:

```yaml
action: sparx_parent.get_snapshot
data:
  config_entry_id: YOUR_SPARX_CONFIG_ENTRY_ID
response_variable: sparx_snapshot
```

Discover the **Homework data status** sensor on the child's integration device
using its `data_role: homework_snapshot` attribute. The action target is the
sensor's `config_entry_id`, independent of its name or entity ID. Observe both
its state and `snapshot_revision` attribute. Revisions are opaque and change
on new successful observations and relevant local deadline transitions.
A failed attempt leaves the cached observation and revision intact. A stale
response retains the original `observed_at` and reports `data_status: stale`.
Consumers should keep stale observations out of fresh homework decisions.

A shortened example (fields unrelated to this assignment are omitted):

```json
{
  "schema_version": 1,
  "source": "sparx",
  "config_entry_id": "example-entry",
  "child": "Example Student",
  "snapshot_revision": "2026-12-10T16:00:00+00:00/0/1",
  "observed_at": "2026-12-10T16:00:00+00:00",
  "data_status": "fresh",
  "subjects": [{
    "subject_id": "reader",
    "subject_name": "Reader",
    "data_status": "fresh",
    "coverage": {"current": "observed", "older_catch_up": "unknown"},
    "observed_overdue_count": 0,
    "assignments": [{
      "assignment_id": "reader:2026-12-11",
      "native_assignment_id": null,
      "identity_basis": "due_date",
      "identity_confidence": "low",
      "role": "current",
      "status": "complete",
      "completion": "complete",
      "completion_basis": "reported_percent",
      "due_date": "2026-12-11",
      "due_at": null,
      "due_timezone": "Europe/London",
      "due_precision": "date",
      "reported_percent": 100,
      "display_percent": 212.3,
      "display_basis": "srp_ratio",
      "reading_points": {"earned": 637, "target": 300}
    }]
  }]
}
```

Match native assignment IDs within the entry and subject. A due-date reference
is provisional and can change with a deadline edit. A null ID supplies no
durable identity. Disappearance or rollover never establishes completion.
Current coverage is `observed`, `no_current_homework`, or `unknown`.
An empty assignment list is confirmed empty only with explicit
`no_current_homework` for that scope. A missing subject is unknown. Observed
overdue counts refer only to known incomplete assignments whose visible
deadline has passed. Zero observed overdue work is compatible with unknown older
catch-up coverage for Maths, Reader and Science.

Recognition and book observations have their own fields. The export includes
up to six visible dated star results and ten visible book records, where available.
It omits full portal text and credential URLs. Missing optional metrics do not
prevent homework publication. A failed required read preserves the previous
snapshot and its timestamp, including if a previously observed subject disappears.
The status sensor shows the last attempt, last full success, failure streak and
next scheduled sync. **Download diagnostics** supplies a sanitised report for
troubleshooting.

### Updating from 0.5.0

Existing entities retain their IDs. Reader homework progress can display a
different value when Sparx reports under 100% or the SRP ratio is lower than
Sparx's reported percentage. The Current Book entity gains a progress attribute
and its numeric companion remains available. Reader SRP and Maths/Science XP
use the `total` state class so downward corrections reduce the recorded sum.
Existing statistics are retained. Any sums affected by the old reset handling
remain as recorded and can be corrected in Home Assistant if needed.

## Automatic email ingestion

Email ingestion is optional and uses an existing Home Assistant **IMAP** connection.
It can read Sparx emails from a normal Gmail inbox containing unrelated mail; a
dedicated mailbox, forwarding rule or automation is not required.

After setting up the child with a current parent link:

1. Open **Sparx Parent → Configure**.
2. Enable **Import links from email automatically**.
3. Select your **Existing IMAP connection**.
4. Set **Child name in email subjects** to the name used in the weekly subject,
   for example `Daniel`. It defaults to the name from the verified portal.
5. Save. Enabling ingestion or changing its account or child name starts a check
   immediately. Changing homework polling or alert thresholds does not force a
   mailbox check. Use **Check emails now** to check manually at any time.

The IMAP connection is managed only in Configure, rather than through an entity.
Selecting an account does not automatically enable ingestion if it was disabled.

The selected IMAP connection must be loaded, and its configured folder must
contain the parent emails. If Gmail filters archive them out of the Inbox, choose
a connection watching the appropriate folder instead. Our reader uses the saved
connection settings to open a separate short-lived session. The existing IMAP
connection's search, folder and credentials are not changed or duplicated.

The server search selects undeleted messages from `parentupdates@sparx.co.uk`,
containing the stable weekly subject text and the configured child's name, within
the last 21 days. Read and unread messages are both eligible. Headers are checked
first; full email content is fetched only for new, eligible candidates. Up to 20
recent matching headers are inspected per check.

An exact sender check and subject pattern then extract the child's name from
`A weekly update on <child>'s Sparx homework`. Straight and typographic apostrophes
are supported. Names route messages to an existing child integration; a subject
line alone does not create a new device or establish identity. The candidate link
must still read the same school, child and every enabled subject successfully
before it replaces the working link. Separate child integrations can use the same
mailbox with their respective subject names.

Matching new-message events trigger an immediate check. Periodic checks are a
fallback: once every **24 hours** while homework syncing is healthy and the token
has more than 24 hours remaining, or every **3 hours** when its validity is unknown,
it has 24 hours or less remaining, homework syncing is failing/stale, or an email
check/import has failed. The existing
local health clock decides when a mail check is due; it does not query Gmail on
each clock tick. Restarting Home Assistant respects the saved last-check time.
Enabling ingestion or changing its account or child name starts a fresh check immediately.

The periodic search catches emails missed while Home Assistant was stopped,
excluded by the existing IMAP search (for example, read messages), or when several
children received messages together. It does not depend on the built-in IMAP event
reporting every matching message. Homework polling retains its existing schedule
independently of email checks.

Each child uses their own newest matching email and retains just one successful
checkpoint: its original date and fingerprint, rather than a history of processed
emails. Repeated checks or restarts do not import that message again. Older emails
cannot replace a link with a known newer date. A resent email containing the same
known token does not extend its validity. Temporary failures leave the working
link in place and retry on subsequent checks. A failed newest link does not cause
a fallback to an older one. Emails remain in the mailbox; selecting the newest
one does not delete the others.

The reader uses `BODY.PEEK` and logs out without changing message flags, marking
mail read, moving, deleting or expunging messages. It retains only the latest
checkpoint and diagnostic dates, rather than an email archive. The token is saved only through
the existing validated connection update. Automatic ingestion calls that update
internally, without placing full messages on the event bus or in automation traces.
The mailbox account permissions remain those granted to the IMAP connection;
searching only Sparx messages limits processing, not account access.

Use **Email ingestion**, **Latest Sparx email** and **Last email imported** to check
operation. The status shows **Checking** while a request runs, **No matching email**
after an empty search, or a result/error afterwards. Delivery age, import time and
the active token's original date are separate: receiving an unusable email must
not make an old token look newer.

Automatic matching expects the original Sparx sender and subject. Ordinary forwards
with a different sender or an `Fwd:` subject are excluded. They can still use the
manual action below when an original link and date are preserved. Arrange direct
delivery from the school for reliable automatic ingestion.

### Delivery and token health

The integration maintains at most one advisory notification or Repair per child.
Related conditions share the same alert, changes update it, and recovery clears it.
Unchanged advisory notifications are not repeatedly recreated after dismissal.
Alerts include links to the relevant settings. Repair **Fix** opens Sparx Configure,
or the source IMAP reauthentication flow for a definite authentication failure.

| Condition | Default response |
| --- | --- |
| First successful mailbox check finds no matching direct email | Nonblocking advisory to check the folder, child name and school mailing list. A manually supplied link can continue working. |
| Latest matching email is older than 8 days | Advisory only, since holidays may explain the gap. Configure the threshold or set it to 0 to disable this warning. |
| Active token has 6 days or less remaining | Warning notification. Configure this threshold from 1 to 20 days; the default corresponds to an email about 15 days old. |
| Active token has 24 hours or less remaining, or reaches its estimated expiry | Repair. Expiry is an estimate based on 21 days; homework availability still follows successful syncs. |
| IMAP access or candidate-link validation fails temporarily | Diagnostic error, retrying every 3 hours. A continuous failure lasting 24 hours becomes a Repair. |
| Definite IMAP authentication failure, missing link in a matching email, or wrong child/school | Immediate Repair. The working link is preserved. |
| No matching email has ever been confirmed | Delivery remains unverified. With ingestion enabled, follow-up uses the time it was enabled: the normal delivery advisory, then a Repair after 15 days by default. No expiry date is invented. |
| No complete homework sync for 24 hours | Repair and unavailable homework entities; diagnostics and both buttons remain accessible. |

The unverified-access follow-up period is 21 days minus the token warning threshold.
The latest confirmed email date is retained beyond the 21-day search window, so
its age continues to increase. Turning automatic ingestion off suppresses delivery
and mailbox-failure alerts; token and homework-sync health are still monitored.
Home Assistant notifications are local persistent notifications, not phone pushes.
Use **Attention required** and its attributes to build your preferred notifications.

## Manual email or link import

In **Developer tools → Actions**, select **Sparx Parent: Import parent email or link**,
choose the integration, and paste the next link or email body.

```yaml
action: sparx_parent.import_email
data:
  entry_id: YOUR_SPARX_CONFIG_ENTRY_ID
  message: "PARENT_LINK_OR_EMAIL_BODY"
```

The candidate must load every enabled subject successfully and identify the same
school and child before it replaces the current link. A failed candidate preserves
the working link. This manual action remains available alongside automatic ingestion.

If the supplied message contains a recognised original Sparx Date header, the
integration uses it as `Token valid from`. Attached messages and common inline
forwarded headers are supported. It does not use the forwarding parent's Date
header. A replacement manual link resets validity to unknown unless its original
email is supplied. Updating the browser alone preserves the known email-derived
date. Dates cannot be entered separately in the configuration or import action.

The portal link is an access credential. It is stored in Home Assistant's config
entry storage and included in HA backups. It is omitted from sensor attributes and
integration error messages. The message passed to the import action contains the
credential, so Home Assistant automation traces or service-call tooling may retain
that payload. Keep real links, emails and browser captures out of this repository.

## Development and validation

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/ruff check .
.venv/bin/ruff format --check .
```

The browser collector is exercised against a real Browserless v1 service during
development. Automated tests use synthetic data and cover link decoding, date
boundaries and Home Assistant's setup, polling and replacement-link paths.
GitHub Actions also run hassfest and Marketplace validation. Marketplace validation
runs after the repository is public because it reads repository metadata from GitHub.

This is a prototype. Installation and a successful sync on the target Home
Assistant instance remain part of the first-release acceptance check.

### Planned: overdue and catch-up homework

The parent FAQ wording for Maths and Reader describes catching up on previous
homework through the live summary. Overdue work can therefore remain actionable
and needs its own reporting. Science's equivalent behaviour has not been verified.

The current integration can label a collected current assignment as overdue when
its deadline passes. It does not yet discover and enumerate older catch-up
assignments after they leave the current-assignment view. Previous completion
totals alone do not establish which assignments still need work.

Implementation is deferred until a live catch-up example is available. Use that
example to identify the portal's fields and navigation, then add separate overdue
reporting with the subject, original deadline, progress and assignment details.
Preserve stable assignment identities as work moves from current to catch-up,
and verify that completing it removes it from the overdue results. Add synthetic
regression examples for both overdue and cleared states. Check Science separately
before treating its catch-up support as present or absent.

Upcoming/outstanding trackers continue to exclude overdue work. The observed
overdue sensor and snapshot cover visible assignments. A complete count of
older catch-up work requires representative portal observations.

## License

Source code is MIT. See [LICENSE](LICENSE). The Sparx Learning logo is excluded
from the code licence and remains the property of its rights holder. The icon was
supplied by the user from [Brandfetch](https://brandfetch.com/sparxmaths.com?view=library&library=default&collection=logos&asset=idURYNBRjV).
