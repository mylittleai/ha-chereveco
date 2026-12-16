# ha-chereveco

Home Assistant as the backup store for chereveco's
settings ring. chereveco is a small appliance (departures, markets, energy, weather) on ESP32
boards that share their settings, secrets included, in a *ring* led by one board, the *hub*.
This integration keeps a complete, lasting copy of each site's ring, which the site's hub keeps
up to date, so a site can be restored when every board has been wiped.

Home Assistant is a store, not a member: it never changes a site's settings and never contacts
a board. The protocol is chereveco's `docs/ring-protocol.md`, sections 10-12, and its ADR 0022.

## What you get

- **One entry per site** ("Example"), added by backing the site up.
- **A device for the site**, with its last complete backup, the number of settings held and the
  hub board.
- **A device for each board** the hub reports, linked to the site, with its model (the board
  type) and firmware (its build), and a **Connected** sensor: on if the hub saw the board in the
  last 15 minutes. **Last seen** and **IP address** sensors are there but off until you enable
  them: each hub report changes them, and history would record every change.
- Everything about the boards is as the site's hub reported it.

## Backing up a site

1. Settings → Devices & services → Add integration → **Chereveco**. Home Assistant shows the
   address to enter, such as `ha.example.com:8123` (a name, if your network has one, survives a move).
2. On the hub board's web page, under **Back up to Home Assistant**, enter that address. The
   board shows a 6-digit code. Type it into Home Assistant, then tap **Allow** on the board.
3. The site gets its entry, titled by its name. Its boards appear with the hub's next report, within a
   few minutes.

Backing up the same site again keeps its copy.

## Restoring a board

When a board has lost its settings (wiped, or replaced), it can take the site back from Home
Assistant. If other boards of the site still work, joining the site from the board is simpler.

1. The site's entry → **Configure** → Submit. This opens a 10-minute window for that site alone.
2. On the wiped board, choose **Restore from Home Assistant**, enter Home Assistant's address if
   it asks, and pick the site. The board shows a 6-digit code: type it into Home Assistant, then
   tap **Allow** on the board.
3. The board downloads the site's settings, checks them all and saves them in one step, then
   offers to join the site's hub or to become the hub.

The window works once. Closing the dialog closes it, and ends a pairing still waiting for its
code. While no window is open, Home Assistant lists no site to anyone who asks.

## Diagnostics

A site's diagnostics (the entry's ⋮ menu → Download diagnostics) list its settings by name and
time stamp, say which are secret, and give the boards as the hub reported them with their
addresses redacted. They never contain a setting's value or the site's key.

## Deleting

- **Delete the site's entry** to forget the site: its key and settings go, and its hub is told
  that Home Assistant no longer backs it (the hub's Settings > Site then offers to forget the
  store). The boards keep working.
- **Delete a board's device** to remove it from the list. A board still in the site comes back
  with the hub's next report and keeps its access: this changes only the list.

## Security

- **Home Assistant holds every backed-up site's secrets** (Wi-Fi is not among them), as it holds
  other integrations' keys. They live in their own private files under `.storage`
  (`chereveco.site.<ring id>`) and are never logged. **Keep Home Assistant's backups encrypted**
  (the default since 2025.1): they contain these files.
- The boards talk to Home Assistant over plain HTTP on its own port, as ESPHome devices do:
  every message is encrypted and authenticated by the site's key (or, while pairing, by the
  pairing's key), so the views at `/ring/v1/` don't use Home Assistant's login. Each request
  proves itself; bodies are capped at 20 KB before they are read, and pairing is rate-limited.
- Pairing binds the operation, the site and both roles into the code, and the code is never
  shown in Home Assistant: only the board shows it.

## Limits

At most 16 sites, 256 settings each, and 32 boards per site. Home Assistant can't keep an
integration's entity out of its history, so the sensors that change with every hub report are
off until you enable them; Connected's on and off are recorded, like any connectivity sensor.
If every site is deleted and Home Assistant restarts, the integration isn't
loaded and a forgotten hub gets 404 rather than 410; it then reports the backup as failing.

## Development

Everything (Python 3.14, uv's cache, the virtual environment) lives in `.toolchain/`, which git
ignores. Install uv with Homebrew, then:

    bin/uv sync
    bin/uv run pytest

`custom_components/chereveco/ring/` is a copy of chereveco's `tools/ring/`, and
`tests/fixtures/store-vectors.json` of its store vectors: change them there and copy them
across. chereveco's `bin/test-host` checks they are identical.
