# Heat pump dashboard

A read-only view of an IVT Greenline C ground-source heat pump with a Rego 600 controller, read through a Husdata H66 gateway.

The gateway sits on the home network. A Mac on that network polls the H66 home page, keeps a local history, and publishes compact JSON. GitHub Pages serves a static site from `docs/`, so the dashboard can be opened from anywhere.

```
Mac (launchd, /usr/bin/python3)
    |  HTTP GET /     every 15 seconds
    v
H66 gateway
    |
    v
SQLite  data/h66.db     (on the Mac, not in git)
    |
    v  about every 10 minutes, and only if a reading changed the files
docs/data/*.json  -- git commit and push -->  GitHub  -->  GitHub Pages

Same process, every poll: in-memory JSON --> local web server on the home network (port 8660)
```

There is one poller process. Every 15 seconds it reads the H66 and updates an in-memory copy of the JSON. A small web server thread inside the same process serves `docs/` and that in-memory JSON on the home network, so `http://<the Mac>:8660/` is a live dashboard (badge "Live · 15 s"). Only every 10 minutes does it write `docs/data/*.json` and push to GitHub. The public Pages site is therefore about 10 minutes behind, and says so.

The poller is Python 3 from the standard library only. It does not need pip packages, and it does not need the `gh` CLI.

## What you can see

- Whether the compressor is running or idle, and whether the diverter valve is on heating or hot water.
- Any active alarm, the last high-pressure trip (code 15), and how long the compressor had been running.
- Temperatures, including brine in and out, heat-carrier forward and return and the gap between them, hot gas, hot water, outdoor, and radiator return.
- Compressor, valve, and pump bands over 24 hours, 7 days, and 30 days.
- Lifetime hour counters, the heating / hot-water split, hours gained since polling started, and hours added per day and per week.
- A log of setpoint changes and of hot-water boost start and end.
- How old the published reading is. A live reading older than 20 minutes is marked stale.
- The garden sewage plant, on its own Sewage tab: water level, valve position, compressor, and the last 48 hours of cycles.
- Whole-house electricity, on its own tab: Smappee power, ČEZ D56d cheap and expensive costs, daily peaks, an EV supply ceiling, and the washing-machine plug.

Sensors that read about −48 °C are not fitted and are hidden. Power and kilowatt-hours are hidden while they read 0, which they do until the H66 power counter is configured.

## What the pump does not remember

The Rego 600 does not give the H66 a history. There is no start counter, no alarm count, and no energy total in the registers this gateway publishes. `CFAA` (power) and `5FAB` (kWh) stay at 0 until someone configures them on the H66.

The four hour counters are running totals:

| Register | Meaning | Captured value |
| --- | --- | --- |
| 6C55 | Compressor hours, heating | 10,035 h |
| 6C56 | Compressor hours, hot water | 13,033 h |
| 6C58 | Auxiliary hours, heating | 1,018 h |
| 6C59 | Auxiliary hours, hot water | 1,432 h |

The poller stores those totals each time it reads. Daily and weekly figures are the difference between snapshots. They start when polling starts. Nothing on the site reconstructs the years before that.

The controller’s own alarm list (menu row 11, service level K2) is only on the pump’s display. The H66 cannot read it. Code 15 in this project is whatever the poller saw on the home page, not a copy of that menu.

Yearly averages divide the totals by the pump’s age. The age is `commissioned_year` in the config, default **2004**, shown on the site as **approx., ~22 years**. It is not read from the pump. Change the year if it is wrong.

`1A07` is the diverter valve: 0 heating, 1 hot water. `1A20` is the alarm flag. `BA91` is the last alarm code and stays put after the alarm clears. 15 is the high pressure switch.

## Safety

The poller reads the gateway with GET only. The single exception is the optional Extra Hot Water boost (below), which can post register 7209 and nothing else, and only when Keith presses the Hubitat switch.

- The only HTTP call is `GET` of the gateway home page, path `/`.
- `/log` is on the allowlist so a future read could use it. The poller does not request it.
- A query string is rejected, so a settings link such as `?id=` cannot be fetched.
- `/config`, `/registers`, `/lcd`, and every other path are rejected.
- `poller/fetch.py`, the reader, has no request body and cannot post.
- `poller/boost.py` is the only module that can write, only register `7209`, and only when `hot_water_boost` is enabled in `config.json` (see below).

`tests/test_readonly.py` checks the allowlist, scans the poller source, and runs one poll against a local server, asserting the only request was `GET /`.

The H66’s own setting-count is shown on the dashboard. A read-only poller should not make that number rise.

Trade-style retries do not apply here. A failed read is logged and tried again on the next interval. A failed read never writes over the last good JSON, so a gateway outage leaves the site showing the previous reading until it becomes stale.

## Privacy

This repository is public. Anyone with the link can see temperatures, run hours, and alarms.

The published JSON and the site do not contain the gateway’s IP address, MAC address, or Wi-Fi signal. Those fields are parsed only so the tests can prove they are thrown away. They are not stored in SQLite and not written to `docs/data/`.

The pages send `noindex`, which keeps them out of search engines. The repository itself is still public. Do not put the gateway address, a token, or a password in a committed file. `config.json` is gitignored.

The example address in `config.example.json` is `192.0.2.65`, which is a documentation address, not the gateway.

## Preview data

`docs/data/*.json` is shipped with `"sample": true` so the site renders before the Mac has polled. The latest values match a captured H66 home page (alarm code 15, compressor idle, valve on hot water, the temperatures and hour counters from that page). The month of earlier points is a preview so the graphs and the alarm log have something to draw. It is not an archive from the pump. The first real export sets `"sample": false` and replaces these files.

## Layout

| Path | Role |
| --- | --- |
| `poller/` | Read, parse, store, detect events, export JSON, git publish |
| `tests/` | Parser, events, export privacy, read-only allowlist |
| `docs/` | The GitHub Pages site |
| `docs/data/` | `latest.json`, `series-24h.json`, `series-7d.json`, `series-30d.json`, `events.json`, `alarms.json`, `lifetime.json`, `runs.json`, `sewage.json`, `electricity.json` |
| `launchd/com.keith.h66poller.plist` | launchd template |
| `config.example.json` | Copy to `config.json` and edit |
| `data/h66.db` | Created on the Mac. Gitignored |

Events recorded locally: compressor start and stop, diverter valve changes, alarm raised and cleared (with every fitted register at the trip and the few samples before it), hot-water boost start and end, and changes to setting registers `0203`, `2204`, `2205`, `0207`, `0208`, `020B`, `7209`, `1215`, `B21B`, `1233`, `020A`, and `2210`.

Register `7209` is the extra-hot-water timer. The Rego counts it down itself, so the log records the start, the end, and any increase. It does not record every countdown step.

The published `events.json` is a short list (setpoint and boost history, plus the last fortnight of other events). Full alarm snapshots are in `alarms.json`. The SQLite file on the Mac keeps the full local history.

## Set up the Mac

The Mac needs to be on the same network as the H66. `/usr/bin/python3` and `git` are enough.

```bash
cd ~
git clone git@github.com:lillydog2468/h66-heatpump-dashboard.git
cd h66-heatpump-dashboard
python3 -m unittest discover -s tests
cp config.example.json config.json
```

Edit `config.json`:

- `h66_url` is the gateway’s home page. Use the address of the H66, with no path and no query. The poller always requests `/` on that host. The value in `config.example.json` is a documentation address, not a real gateway.
- `repo_path` is the clone, or leave `.` if launchd’s working directory is the clone.
- `poll_interval_seconds` defaults to 90, and is 15 on Keith's Mac. The minimum is 10.
- `export_interval_seconds` defaults to 600 (about 10 minutes). This is how often the JSON is written to disk and pushed to GitHub.
- `local_server_port` (for example 8660) turns on the local live dashboard. 0 or missing leaves it off. `local_server_bind` is `127.0.0.1` unless you set `0.0.0.0` to allow other devices on the home network. The server is read-only (GET and HEAD only) and has no login, so keep it to a home network.
- `raw_keep_hours` (default 36): samples older than this are thinned to one per 90 seconds. Runs, events and alarm snapshots are stored separately and are not thinned.
- `hubitat_push` is off unless `"enabled": true`. See "Hubitat push" below.
- `sewage` is off unless `"enabled": true`. See "Garden sewage plant" below.
- `commissioned_year` defaults to 2004.
- `git_push` should stay true once git auth works.

Check the gateway without writing anything:

```bash
python3 -m poller --dry-run
```

That prints a one-paragraph summary. It does not create the database and it does not touch git.

One real cycle, writing JSON locally but not pushing:

```bash
python3 -m poller --once --no-push
python3 -m http.server -d docs 8765
```

Open `http://127.0.0.1:8765/`. Then install launchd so it keeps running.

### launchd

Edit the three paths in `launchd/com.keith.h66poller.plist` if the clone is not `~/h66-heatpump-dashboard` under the user `keith`.

```bash
cp launchd/com.keith.h66poller.plist ~/Library/LaunchAgents/
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.keith.h66poller.plist 2>/dev/null || true
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.keith.h66poller.plist
launchctl enable gui/$(id -u)/com.keith.h66poller
launchctl kickstart -k gui/$(id -u)/com.keith.h66poller
```

On an older macOS, `launchctl load ~/Library/LaunchAgents/com.keith.h66poller.plist` and `launchctl unload …` do the same job.

Logs:

```bash
tail -f ~/Library/Logs/h66poller.log
tail -f ~/Library/Logs/h66poller.err
```

A gateway that is off is logged and retried. The process stays up.

Uninstall:

```bash
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.keith.h66poller.plist
rm ~/Library/LaunchAgents/com.keith.h66poller.plist
```

The database `data/h66.db` can stay. Delete it only if you want the history to start again. Deleting it does not change the pump.

## Git push from the Mac

The poller commits and pushes only the JSON files under `docs/data/`. If they have not changed, it does nothing. It will not commit `config.json`, the database, or anything else. A push that fails is logged; the poller keeps reading.

There is no `gh` CLI on the Mac. Use either a deploy key or a fine-grained personal access token, limited to this repository.

### Deploy key

```bash
ssh-keygen -t ed25519 -f ~/.ssh/h66_dashboard -C "h66-poller"
```

Add `~/.ssh/h66_dashboard.pub` in GitHub → this repository → Settings → Deploy keys, with **Allow write access**.

`~/.ssh/config`:

```
Host github-h66
  HostName github.com
  User git
  IdentityFile ~/.ssh/h66_dashboard
  IdentitiesOnly yes
```

```bash
git remote set-url origin git@github-h66:lillydog2468/h66-heatpump-dashboard.git
git push origin main
```

The first push confirms the key. After that, launchd can push without a prompt.

### Fine-grained personal access token

Create a token at GitHub → Settings → Developer settings → Fine-grained tokens.

- Repository access: only `h66-heatpump-dashboard`
- Permissions: Contents, Read and write

```bash
git remote set-url origin https://github.com/lillydog2468/h66-heatpump-dashboard.git
git push origin main
```

Use your GitHub username and the token as the password. macOS Keychain stores it. Do not put the token in `config.json` or in the repository.

`git` on the Mac needs a name and email (`git config --global user.name` and `user.email`) or the commit step will fail and the log will say so. The JSON files are still written locally.

## GitHub Pages

In the repository: Settings → Pages → Build and deployment → Deploy from a branch → Branch `main`, folder `/docs` → Save.

The site is then:

https://lillydog2468.github.io/h66-heatpump-dashboard/

The first deploy can take a minute. After that, each push of `docs/data/` updates the readings. The browser fetches the JSON with `cache: "no-store"`.

## Point it at another gateway

Change `h66_url` in `config.json` and restart the job:

```bash
launchctl kickstart -k gui/$(id -u)/com.keith.h66poller
```

Use the home page URL only. The address stays in `config.json` on the Mac. It is not written into the JSON that gets pushed.

Environment variables override the file if you would rather not edit it: `H66_URL`, `H66_POLL_INTERVAL`, `H66_EXPORT_INTERVAL`, `H66_COMMISSIONED_YEAR`, `H66_REPO`, `H66_DB`, `H66_GIT_PUSH`, `H66_CONFIG`.

## Extra Hot Water boost (Hubitat switch)

Register `7209` (Extra Warm Water, 0 to 1440 minutes) heats the hot water to 65 C using the compressor plus the immersion heater, and the Rego counts the minutes down itself. A Hubitat virtual switch, **Extra Hot Water**, which is also shown in Apple Home, starts it for 120 minutes.

Display of `7209` on the site is unchanged: **Boost active, X min left** or **No boost**, with start and end events from the detector.

Config (in `config.json`, which is not committed; it reuses the `hubitat_push` Maker API address and token file):

    "hot_water_boost": {"enabled": true, "switch_device_id": <virtual switch>, "tariff_device_id": <HDO low tariff switch>, "minutes": 120, "grace_polls": 3}

The write is the same form the gateway's own settings page uses: a url-encoded POST to the home page with one field named `SETHP:7209`, for example `SETHP%3A7209=120.0`. Redirects are not followed. Nothing else is ever written; the tests check that.

Behaviour, once per poll (state is kept in the SQLite `meta` table, so a restart keeps a queued or running boost):

| State | What happens |
| --- | --- |
| idle, switch pressed, alarm `1A20` active | Refused, switch turned back off |
| idle, switch pressed, `7209` already above 0 | Adopted as running, nothing posted |
| idle, switch pressed, tariff switch **on** (cheap rate) | Post `7209 = 120`, running |
| idle, switch pressed, tariff switch **off** (expensive rate) | Switch stays on, state `queued_for_cheap_rate` |
| queued, switch turned off | Queue cancelled |
| queued, alarm active | Queue cancelled, switch turned off |
| queued, tariff switch turns on | Post `7209 = 120`, running |
| running, switch turned off early | Post `7209 = 0`, idle |
| running, alarm active | Post `7209 = 0`, switch turned off, idle |
| running, `7209` back to 0 | Finished, switch turned off, idle |

After posting, the poller allows `grace_polls` (3) reads for `7209` to show above 0. If it never does, it logs an error and turns the switch off. A Hubitat outage is logged and retried on the next poll, never fatal; if a finished boost's switch cannot be turned off, it keeps retrying and will not start a second boost. Every step is stored as a `boost_control` event. The token is read in memory only and is never logged.

## Tests

```bash
python3 -m unittest discover -s tests
```

The fixture under `tests/fixtures/` is a captured home page with the address and MAC replaced by documentation values.


## Live grid draw (Smappee, local dashboard only)

The H66 'Power consumption' register (CFAA) only adds up watt figures typed into the gateway by hand, and they are all 0 W, so it measures nothing. The live grid draw comes from the Smappee at the mains instead:

- Source: one read-only `GET http://<smappee>/gateway/apipublic/reportInstantaneousValues` (no logon, nothing written to the Smappee). See `poller/grid.py`.
- Config (in `config.json`, see `config.example.json`): `"grid_power": {"enabled": true, "url": "http://10.23.1.22", "timeout_seconds": 3}`. Off unless enabled.
- It is read on a worker thread at the start of each poll, beside the H66 read. If the Smappee is slow or down the value is simply empty (null, shown as a dash) and the H66 reading is stored as normal.
- Stored in the `samples` table as nullable columns `grid_w` (total watts), `grid_a` (sum of the three phase currents), `grid_v` and `grid_phases` (JSON `[[W, A], ...]` for L1 to L3). They are added by `ALTER TABLE` at start-up if missing.
- Shown as the full-width 'Grid draw' card on the local dashboard, in the top strip, and as a 'Grid draw' graph. The live JSON is `/data/latest.json` (`grid.watts`, `grid.amps`, `grid.volts`, `grid.phases`) and the `grid_w` / `grid_a` fields in the live series points.
- Privacy: the household's electricity use is stripped from every file written under `docs/data`, so it is never committed or pushed. It exists only in the local SQLite database and the local live server.

## Compressor and immersion runs

`docs/data/runs.json` (and the "Compressor & immersion runs" section of the page) comes from the stored samples:

- Compressor: register `1A01`. Each run is labelled heating, hot water, or mixed from the diverter valve `1A07`.
- Immersion (add heat): `1A02` (step 1), `1A03` (step 2), or `3104` above 0. Each run says which step or steps were on.
- A run starts at the first poll that sees the unit on and stops at the first poll that sees it off, so times are good to about 15 seconds. If the poller loses contact with a run open, the run ends at the last time it was seen on and is marked as estimated (shown with "≈").
- Run hours for the last 24 hours and 7 days, and the Rego's lifetime run-hour counters.
- No kWh, and no estimated kWh: the H66's power and energy registers (`CFAA`, `5FAB`) read 0 because nothing is configured, so the page shows run times and hours only.

## Hubitat push (optional, off by default)

`poller/hubitat.py` can push changed readings to Hubitat virtual devices through the Maker API. Set `hubitat_push.enabled` to true in `config.json` (never in git) with `base_url`, the token (`token_file` pointing at a file outside the repo, which the poller reads in memory and never logs; or `H66_HUBITAT_TOKEN`; or `access_token`), and a `devices` list of `{"source", "device_id", "kind"}`. Sources are `compressor`, `immersion`, `add_step1`, `add_step2`, `valve_hot_water`, `alarm`, `alarm_code`, `flow_temp`, `return_temp`, `outdoor_temp`, `hot_water_top_temp`, `rad_return`, `brine_in`, `brine_out`. Kinds are `switch` (on/off), `contact` (open/close), `variable` (an integer, for example `setVariable/15`), and `number` (a command such as `setTemperature`, sent only when the value moves by `min_change`).

Every mapped value is pushed once at start-up (to replace a virtual device's placeholder), then only changes.

It sends only changes, at most one update per device per `min_interval_seconds`, from a background thread with a short timeout, so Hubitat being slow or away cannot hold up the poll. It never talks to the heat pump.

## Garden sewage plant (read-only)

The Sewage tab reads five Hubitat devices and never sends them a command. A GET of `/device/fullJson/<id>` gives the current switch, and a GET of `/device/eventsJson/<id>` gives recent switch events. Nothing is posted, and the poller never calls `/on`, `/off`, or `/device/runmethod` on these devices.

| Device | Id | Meaning |
| --- | --- | --- |
| Sewage float switch | 375 | `on` = high water, `off` = low water |
| Sewage compressor plug | 488 | `on` = compressor running. A continuous run over 12 hours shows a warning badge |
| Sewage agitation | 463 | `on` while an aeration/agitation cycle is active |
| Sewage bubbles 1 | 421 | Pulse for valve Position 1 (Aeration): air bubbles into container 1 only, normally 15 seconds |
| Sewage bubbles 2 | 461 | Pulse for valve Position 2 (Pumping): air into the container 1 airlift, lifting water across into container 2, normally 15 seconds |

The valve position is inferred from the most recent `switch: on` between 461 (pumping) and 421 (aeration). If either relay is currently on, the page shows **Moving…**. If both 421 and 461 are on together, the page shows a fault banner: those two actuators must never be on at the same time.

Config (in `config.json`, not committed). Off unless enabled. If `hubitat_url` is omitted, the host is taken from `hubitat_push.base_url` when that is set:

```
"sewage": {
  "enabled": true,
  "hubitat_url": "http://HUBITAT-HOST",
  "timeout_seconds": 3,
  "float_device_id": 375,
  "compressor_device_id": 488,
  "agitation_device_id": 463,
  "aeration_valve_device_id": 421,
  "pumping_valve_device_id": 461,
  "long_run_hours": 12,
  "history_hours": 48
}
```

The poller stores the switch events in SQLite and publishes `docs/data/sewage.json`: the current snapshot plus a 48 hour timeline of float changes, valve switches, agitation, and compressor runs with durations. The last pump-down is the time from high water to low water. The same file also carries `rule_activity`, a feed of the Hubitat sewage rules as they fire, built from the `producedBy` and `triggered` fields on each event. Each entry keeps the plain-English `summary` and also carries a short `label` plus `kind` / `kinds` for the Sewage tab icons. Closely spaced `command-on` and `switch: on` rows from the same rule are collapsed into one entry, and the 15 second valve-pulse finish is folded into the matching valve move. A Hubitat miss is logged and retried; it never stops the heat pump poll, and a failed read leaves the last good sewage JSON in place. If sewage polling is off, the published preview file is left as it is.

The Hubitat address stays in `config.json`. It is not written into `sewage.json`.

## Whole house electricity (read-only)

The Whole house electricity tab reads the Smappee logger CSVs on the Mac. It never writes those files, and the browser never talks to a LAN address. The page reads `docs/data/electricity.json` only, so it works on the local Mac server and on GitHub Pages.

| File | Columns |
| --- | --- |
| `smappee.csv` | `timestamp,L1,L2,L3,total` in watts, ISO-8601 with the Europe/Prague offset |
| `washing_plug.csv` | `timestamp,switch,power_w,energy_kwh` from Hubitat device 498 |
| `heatpump.csv` | provisional heat-pump monitor, same power columns as `smappee.csv`. May be stale or offline |

Energy is each reading held until the next one. A house gap longer than 6 hours, or a washing-machine gap longer than 5 minutes, is left out of the totals and shown as a break in the chart. The last reading is not stretched to now once it is more than 10 minutes old.

ČEZ D56d, Europe/Prague, VAT included: cheap NT 3.37 Kč/kWh, expensive VT 4.14 Kč/kWh. VT runs 07:15–08:15, 12:35–13:35, 19:15–20:15 and 22:35–24:00.

Config (in `config.json`, not committed). Off unless enabled:

```
"electricity": {
  "enabled": true,
  "smappee_log_dir": "/Users/keithdudman/smappee_log",
  "publish_public": true
}
```

When `electricity.enabled` is true the poller writes `docs/data/electricity.json` for the local dashboard. The file is committed and pushed only when `publish_public` is also true. Heat pump documents still go through `public_doc()`, which keeps the live Smappee grid draw off the published heat pump JSON.
