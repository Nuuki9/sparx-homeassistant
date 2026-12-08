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
The original Sparx email date and time is optional. Leave it unset when unknown.

Use the integration's **Configure** cog to change the browser address or supply a
replacement parent link later. A blank replacement link keeps the saved one.
Connection changes are validated against the same child and school, including a
complete homework sync, before replacing the working configuration. Polling,
look-ahead and date-only changes remain editable while offline and do not change
the last successful sync timestamp. The **Reconfigure** menu uses the same fields.

The sync interval defaults to **30 minutes** and controls the 15:00–20:00 window.
The quieter period stays at two hours. **Outstanding homework look-ahead** defaults
to **7 days**. A value of 0 includes today and overdue work; a value of 7 includes
due dates up to seven days after today, inclusively, as well as overdue work.

## Data exposed

One device is created for the child, with these entities:

| Sensor | Data |
| --- | --- |
| Homework outstanding | Integer count within the look-ahead, including overdue items. `homework` contains the matching records. `all_homework` retains every collected record, including completed work. |
| Maths / Reader / Science progress | The percentage shown on the parent overview. |
| Maths / Reader / Science due | Earliest outstanding deadline as a timestamp. Attributes contain all outstanding records for that subject, without look-ahead filtering. Unknown when none is outstanding. |
| Maths / Reader / Science homework outstanding | Binary sensors, on when that subject has outstanding work within the look-ahead, including overdue work. Attributes contain matching records. |
| Homework due today / tomorrow / this week | Integer counts of all outstanding work due in the period, without look-ahead filtering. This week runs Monday through Sunday. Attributes contain matching records. |
| Outstanding homework calendar | All-day events on the due dates of every outstanding item with a known due date, without look-ahead filtering. Completed homework is removed. The exact deadline is retained in each event description. |
| Last successful sync | The last time the complete snapshot was retrieved successfully. |
| Token valid from | Diagnostic timestamp from the original Sparx email or a date explicitly supplied by you. Unknown for manual links without a known original date. |
| Token valid for | Diagnostic countdown in days, assuming the documented 21-day lifetime. Unknown when the original date is unknown. |

A **Sync now** button requests an immediate refresh. It remains available when the
homework data is stale. The look-ahead affects only the outstanding integer and
binary sensors. Due-date sensors, period counts and the calendar retain all
outstanding work. Undated work remains in the unfiltered data, but cannot be
included in a dated window or placed on the calendar.

The structured records preserve the subject summary, previous completion totals,
the parent subject page text, accessible history labels, Reader book details and
reading points, and the current assignment task page where available. Source text
is retained because the three products expose different fields. The integration
does not infer information the portal does not provide, such as task titles that
are absent from the parent view.

`source` is `sparx`, `product` is `maths`, `reader` or `science`, and `status` is
`outstanding`, `complete` or `no_current_homework`. Reader percentage stays at the
portal's 100% cap, while `reading_points` preserves earned points and target.
Task details are currently preserved as page text and labels rather than a common
per-task schema. Individual historical records are limited to what the portal
renders; the previous completion fraction is not a full historical assignment list.

Deadlines use **Europe/London**, including daylight saving. Dates without a year
use the nearest matching calendar date. Original deadline text remains available.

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
between network polls. The three diagnostics and Sync now remain available.

After 24 hours without a successful sync, Home Assistant creates a **Repair**. It
includes a link to the Sparx configuration page, and its **Fix** button opens the
connection form. Opening or cancelling the form leaves the issue in place. A
successful sync clears it automatically. Each child has a separate Repair.

The last complete snapshot is cached across restarts. The first setup requires a
successful refresh. On later restarts, cached data less than 24 hours old remains
available during connection failures; older homework data is unavailable.

Large homework attributes are excluded from recorder history. Their current value
is available to templates and automations. The integration keeps the latest
snapshot, not an accumulating archive of every weekly homework.

## Import the next parent email

The first version provides an import action. It does not yet monitor an inbox.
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
the working link. Once automatic email ingestion is connected, it can call this
same import action.

If the supplied message contains a recognised original Sparx Date header, the
integration uses it as `Token valid from`. Attached messages and common inline
forwarded headers are supported. It does not use the forwarding parent's Date
header. A replacement manual link resets validity to unknown unless an original
date is supplied. Updating the browser alone preserves the known date. The optional
`token_valid_from` action field can explicitly supply the original date and time.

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

## License

Source code is MIT. See [LICENSE](LICENSE). The Sparx Learning logo is excluded
from the code licence and remains the property of its rights holder. The icon was
supplied by the user from [Brandfetch](https://brandfetch.com/sparxmaths.com?view=library&library=default&collection=logos&asset=idURYNBRjV).
