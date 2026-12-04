# Downdetector Spike Monitor

[![Open your Home Assistant instance and show the add app repository dialog with this repository URL pre-filled.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fdthomas946%2Fdowndetector-spike-monitor)
[![Open your Home Assistant instance and show the Downdetector Spike Monitor app.](https://my.home-assistant.io/badges/supervisor_addon.svg)](https://my.home-assistant.io/redirect/supervisor_addon/?addon=acd19929_downdetector_spike_monitor&repository_url=https%3A%2F%2Fgithub.com%2Fdthomas946%2Fdowndetector-spike-monitor)

A Home Assistant app that watches Downdetector for the companies, websites and countries you
care about, detects **spikes in user-reported problems**, and alerts you in Home Assistant —
including an hourly **national scan** that flags widespread outages and checks whether
Cloudflare is the likely common cause.

> **Built with AI assistance.** I designed it, set the requirements, and run and test it on my own
> Home Assistant, but most of the code was written with Claude (Anthropic's AI). It's MIT licensed and
> fully readable — review it like you would any third-party app, and please open an issue if you spot problems.

## Install

1. Click **Add repository** above (or in Home Assistant go to *Settings → Apps → App store →
   ⋮ → Repositories* and add `https://github.com/dthomas946/downdetector-spike-monitor`).
2. Install **Downdetector Spike Monitor** and start it.
3. Recommended:
   - **Mosquitto broker** app + MQTT integration — creates the sensors and the
     `downdetector/events` topic used for notifications.
   - **FlareSolverr** app (from the [alexbelgium repository](https://github.com/alexbelgium/hassio-addons)) —
     needed for the national scan; set the monitor's `flaresolverr_url` option to
     `http://db21ed7f-flaresolverr:8191/v1`. The monitor starts it only when needed and
     stops it afterwards, so you can turn off FlareSolverr's *Start on boot*.
4. Open **Downdetector** in the sidebar, add companies (search box) and a country (e.g. `US`).

No Downdetector account is needed. If you have a Downdetector **Enterprise API** key, set
`backend: enterprise` and your Client ID/Secret for full city-level data.

> Unofficial project — not affiliated with or endorsed by Downdetector. The default backend
> reads Downdetector's public web pages at a low rate (one national page per hour plus your
> watched companies); please keep polling intervals reasonable.

## How it works

```
 watchlist.yaml / REST ──► resolve ──► poll backend ──► spike detector ──► MQTT / webhook ──► HA
   company / url /            │          (enterprise API         (ratio, z-score,
   country / city             │           or unofficial scrape)   DD status, hysteresis)
                              └──► GET /status  /spikes  /search
```

## Layout (this repo is a Home Assistant add-on repository)
```
repository.yaml                     add-on repo manifest (add this repo URL in the Add-on Store)
downdetector_spike_monitor/         the add-on
  config.yaml  Dockerfile  run.sh   HA add-on packaging
  app/
    dd_client.py   Downdetector Enterprise API v2 client (OAuth client-credentials)
    backends.py    UnofficialBackend (public page scrape, default) + EnterpriseBackend
    spike.py       spike rules + hysteresis
    watchlist.py   YAML-backed watchlist: company | url | country | city
    monitor.py     polling loop + state
    ha_mqtt.py     HA MQTT discovery + events + webhook
    main.py        FastAPI REST API / entrypoint
  requirements.txt  watchlist.example.yaml
tests/                              pytest suite + a fake Downdetector server
docker-compose.yml  Dockerfile.standalone   run it outside Home Assistant
```

## Data source: two backends

| backend      | needs | company | url | country | city |
|--------------|-------|:-------:|:---:|:-------:|:----:|
| `unofficial` (default) | nothing | ✅ | ✅ | ✅ (every company in the site's `/companies/` directory) | national only* |
| `enterprise` | Downdetector Enterprise Client ID/Secret | ✅ | ✅ | ✅ | ✅ (`/reports?latitude&longitude`) |

### `unofficial` — no credentials (verified against the live site 2026-11-12)
downdetector.com is now a Next.js app; every `/status/<slug>/` page server-renders the
same numbers the Enterprise API returns: `stats.status` (`success|warning|danger`),
96 fifteen-minute points of `{timestampUtc, reportsValue, baselineValue}`, the top
problem indicators (e.g. *EC2*, *us-east-1*) and the top reporting cities. The
backend parses that payload directly — no JavaScript execution, no headless browser.
`/companies/` lists all ~2,900 US slugs, which is what powers `/search`, URL→company
matching, and `kind: country`.

**Cloudflare.** The site sits behind Cloudflare. The fetcher tries, in order:
1. `curl_cffi` with a Chrome TLS fingerprint (installed by default) — usually enough;
2. plain `httpx` with a browser User-Agent (if curl_cffi is missing);
3. **FlareSolverr** if `FLARESOLVERR_URL` is set (e.g. `http://flaresolverr:8191/v1`) —
   a self-hosted browser that solves challenges; there are community HA add-ons for it.

If polls log `Cloudflare challenge`, raise `poll_interval` and/or set up FlareSolverr.
\* The page lists the top ~10 reporting cities; those are exposed as a sensor attribute,
but per-city report counts need the enterprise `/reports` endpoint.

Country sites (downdetector.co.uk, .ca, …) run the same app and are handled by
`country:` on a watch entry, mapped in `COUNTRY_SITE_DOMAINS`.

### `enterprise` — official API
Auth is `POST /v2/tokens?grant_type=client_credentials` with HTTP Basic
(Client ID / Secret), then `Authorization: Bearer …`. One bulk `GET /v2/companies?ids=…`
per poll covers every watched company.

## National scan & widespread outages
Add a `country` entry (e.g. `US`). Instead of polling ~2,900 company pages, the add-on
fetches that country's Downdetector **homepage once an hour at HH:`national_scan_minute`**
(default :00). The homepage lists the ~47 most-reported services nationwide, each with
Downdetector's status and a 24 h report sparkline — any service with a real outage shows up there.

A **widespread outage** is declared when ≥ `widespread_min_services` (3) services are at
`danger` with ≥ `widespread_min_reports` (1,000) reports in a 15-min bucket within the last hour.
When that happens (and on each hourly scan while it lasts) the add-on checks
**Cloudflare's public status API** and reports whether Cloudflare has a major incident —
i.e. whether it's the likely common cause. Events `widespread_outage_started` /
`widespread_outage_cleared` go to `downdetector/events`; entities appear under the device
*Downdetector National (US)*. `POST /scan` (or **Scan now** in the dashboard) runs a scan immediately.

Watched companies whose own status page is blocked fall back to the national scan's numbers
whenever they appear in it.

**FlareSolverr** (`flaresolverr_url`) is used for the homepage and the company directory; it
gets those through Cloudflare reliably. Individual status pages are fetched directly.

**On demand (default):** when `flaresolverr_url` points at the FlareSolverr app
(`http://<repo>-flaresolverr:8191/v1`), the monitor starts that app only for the hourly
scan (and the occasional company-directory refresh), then stops it after a minute idle —
so its Chromium uses no memory between scans. It never stops FlareSolverr if it was already
running when the monitor needed it. Set FlareSolverr's own *Start on boot* off. Turn this off
with `flaresolverr_on_demand: false`. (This is why the app asks for Supervisor `manager`
access: it's only used to start/stop that one app.)

## Severity
Both tables sort by a **severity score** that needs a large multiple of normal *and* a meaningful
number of extra reports, so 3× on a tiny service doesn't outrank 3× on a big one:

    score = log2(reports / normal) × log10(reports − normal + 1)

| level | score | e.g. |
|---|---|---|
| Critical | ≥ 20 | 129,476 vs normal 5 → 75 |
| Major | ≥ 8 | 300 vs 10 → 12 |
| Minor | ≥ 3 | 3,000 vs 1,000 → 5.2 |
| Elevated | ≥ 1 | 45 vs 15 → 2.4 |
| Normal | < 1 | |

"Normal" for national-scan services is the 20th percentile of the 24 h sparkline (excluding the
last 3 h), and the lowest such estimate seen in the past 7 days — so a day-long outage can't
become the new normal.

## Dashboard
Open **Downdetector** in the Home Assistant sidebar (Ingress panel), or `http://<HA>:8099/` directly.
It shows active spikes, a 24-hour reports-vs-baseline chart and top reported problems per
service, and lets you add/remove watchlist entries and search Downdetector companies.

## Spike rules (`/config` shows the live values)
A target is *spiking* when any of these is true, and **current ≥ `spike_min_reports`**
for the numeric rules so a 1→6 blip on a quiet service never pages you:

| rule | default |
|---|---|
| Downdetector's own `status == danger` (`warning` too if `spike_warn_on_warning`) | on |
| current ≥ `spike_ratio` × baseline_current | 3× |
| z-score vs the previous 12 fifteen-minute buckets ≥ `spike_z` | 3.0 |
| hysteresis: clears only after `spike_clear_after` consecutive polls below 50 % of the trigger level | 2 |

Severity is `danger` when DD says danger or the ratio is ≥ 2× the threshold, else `warning`.

## Run standalone
```bash
pip install -r downdetector_spike_monitor/requirements.txt
cd downdetector_spike_monitor
export DD_CLIENT_ID=… DD_CLIENT_SECRET=…
export WATCHLIST_FILE=./watchlist.yaml  OPTIONS_FILE=/nonexistent
export MQTT_HOST=homeassistant.local MQTT_USER=mqtt MQTT_PASSWORD=…   # optional
uvicorn app.main:app --host 0.0.0.0 --port 8099
```
or `docker compose up` (see `docker-compose.yml`). Default is `BACKEND=unofficial`; set
`BACKEND=enterprise` plus `DD_CLIENT_ID/SECRET` if you have an Enterprise account.

Try it without any Downdetector account: `python tests/fake_server.py` in one shell,
then `DD_BASE_URL=http://127.0.0.1:8555/v2 DD_CLIENT_ID=x DD_CLIENT_SECRET=x …` —
the fake makes AWS "go down" five seconds after it starts.

## REST API (port 8099)
| method | path | purpose |
|---|---|---|
| GET | `/health` | liveness, last poll, last error |
| GET | `/status` | all targets' state + active spikes |
| GET | `/spikes` | active spikes only |
| GET | `/companies/{uid}` | one target (`aws`, `att@Little Rock`, …) |
| GET | `/search?name=&country=` | find Downdetector companies/slugs to add |
| GET | `/watchlist` | current entries |
| POST | `/watchlist` | add `{"kind":"company|url|country|city","value":…,"country":"US","latitude":…,"longitude":…,"companies":[…]}` |
| DELETE | `/watchlist/{key}` | remove by `kind:value:country` |
| POST | `/poll` | poll now |
| GET | `/config` | effective thresholds |

## Home Assistant
**Add-on (the "marketplace" path):** push this repo to GitHub, then in HA go to
*Settings → Add-ons → Add-on store → ⋮ → Repositories* and add the repo URL. Supervisor builds the image from `downdetector_spike_monitor/Dockerfile`. Mosquitto broker credentials are
picked up automatically via `services: mqtt:want`.

**Entities** (via MQTT discovery, one device per watched company):
`binary_sensor.downdetector_<slug>_outage_spike` (device class *problem*, attributes
carry ratio/z-score/reasons), `sensor…_reports_15m`, `sensor…_baseline`,
`sensor…_downdetector_status`.

**Events:** every spike start / escalation / clear is published to `downdetector/events`
and POSTed to `ha_webhook_url` if set — see `downdetector_spike_monitor/DOCS.md` for an automation.

**Going further toward a proper HACS integration:** the add-on route needs no custom
component and works today. If you later want a native `custom_components/downdetector`
integration (config flow UI for adding countries/cities/URLs, no MQTT), `dd_client.py`,
`spike.py` and `watchlist.py` port over unchanged as the coordinator's data layer.

## Tests
```bash
python -m pytest tests -q
```

## License

[MIT](LICENSE) © 2026 Darin Thomas
