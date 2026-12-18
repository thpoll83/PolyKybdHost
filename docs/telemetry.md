# Telemetry — what PolyHost sends, and why it is built this way

PolyHost sends **one small anonymous report per install per day**. This document
is the complete description; if the code and this file ever disagree, the code
is wrong.

You can print the exact report that would be sent from your own machine:

```bash
polyctl telemetry preview
```

Turn it off with `polyctl telemetry disable`, in the tray GUI under
**Settings → Telemetry**, or by setting `telemetry_enabled: false` in
`settings.yaml`.

**How users find out.** There is deliberately **no first-run dialog** — a modal
that interrupts everyone on upgrade is a poor trade for a disclosure most people
dismiss unread, and it arrives *after* they have already installed. The
disclosure is instead: the **release notes** (which they read at download time,
before the app runs), the public
[Usage Data & Privacy](https://www.polykybd.org/software/telemetry/) page, this
document, and an INFO line the core logs on **every** start saying whether
telemetry is on and how to turn it off. ⚠️ That means the release notes for any
version that changes what is collected are **part of the disclosure, not
marketing** — if the payload gains a field, the notes have to say so.

## What is sent

```json
{
  "schema": 3,
  "install_id": "9f2c…",           // random uuid4, generated on this machine
  "host_version": "0.11.5",
  "host_protocol": 12,
  "os": "Windows", "os_release": "11", "arch": "AMD64",
  // Linux only; "" on Windows and macOS. See "Which desktop" below.
  "session": "", "desktop": "", "window_backend": "pywinctl",
  "python": "3.12",
  "mode": "daemon",
  "device": {
    "present": true, "connected": true,
    "name": "PolyKybd Split72",
    "fw_version": "0.11.4", "protocol": 37, "hw_version": "1.0",
    "fontpack": {"symbol": 5, "emoji": 1},
    // See "Counting keyboards" below. Empty before firmware protocol 37.
    "hw_ids": ["3c1f…", "a90e…"]
  },
  "counters": {
    "sessions": 1, "connects": 3, "reconnect_flaps": 0,
    "fw_flashes": 0, "fontpack_flashes": 0, "update_installs": 0
  }
}
```

The server adds the arrival time and a two-letter country derived from the
connection, then **discards the IP address**. Nothing else is stored.

### Which desktop (added in schema 2)

On Linux the host tracks the focused window through one of three different code
paths depending on the desktop, and they have different bugs. Without knowing
which one installs actually run on, a fix for the least-used path can cost as
much review as one that reaches everybody.

- `session` — the display server: `x11`, `wayland`, or `other`.
- `desktop` — the desktop environment: `gnome`, `kde`, `xfce`, `mate`,
  `cinnamon`, `lxqt`, `lxde`, `budgie`, `deepin`, `pantheon`, `unity`, `sway`,
  `hyprland`, `i3`, `river`, `niri`, `wlroots`, or `other`.
- `window_backend` — which of the four the host chose: `pywinctl`,
  `kde_win_reporter`, `gnome_wayland_reporter`, or `tiling_wm_reporter`.

All three are `""` on Windows and macOS, where the question does not apply.

The first two come from `XDG_SESSION_TYPE` and `XDG_CURRENT_DESKTOP`, which are
free text on your machine — a custom session can set them to anything, and some
distributions prefix their own name (Ubuntu sets `ubuntu:GNOME`). **The value
sent is never the text of those variables.** It is mapped to one of the names
listed above, and anything not on the list is sent as `other`. So a desktop we
have not heard of is counted, and never named.

### Counting keyboards (added in schema 3)

The `install_id` counts host installs, not keyboards: one keyboard on two
computers is two installs. To count keyboards, the host reads the unique ID of
each half's flash chip (firmware protocol 37+, `polyctl hwid`) and sends a hash
of it.

- Each half's 8-byte ID is hashed on its own with HMAC-SHA256 and a key that is
  the same in every host (`HW_ID_HASH_KEY` in `services/telemetry.py`). The
  first 32 hex digits are sent. The raw ID is never sent.
- The two hashes are ordered by the numeric value of the raw IDs, not by the
  hash text, so the pair is the same whichever half is plugged in to the
  computer.
- A replaced half changes one hash and keeps the other. The collector stores
  them as `hw_id_a` and `hw_id_b`. The hash that stays can move to the other
  column.
- With one half unplugged, or a slave on older firmware, the list has one hash.
  Before firmware protocol 37 it is empty.
- The list shows the halves the host read after the keyboard connected, not at
  the moment of the ping. The host reads the IDs on each connect, again after a
  failed read, and again when the other half was missing and the keyboard
  reports a state change (a split link that comes up). It reads at most
  `HW_ID_READS_PER_CONNECTION` (4) times per connection. A ping from a computer
  the keyboard was unplugged from sends the IDs read last. The emulated keyboard
  (`dev_mock_primary`) sends none.

The dashboard's keyboard count is an estimate. Two hashes in one report are
taken as one keyboard, and a new pair that shares one hash with an older pair as
a replaced half. A half moved from one keyboard to another links the two
keyboards into one group, so the count can be too low and the replacement count
too high. A shared half alone does not prove a replacement.

The keyboard name and hardware version in a report are compiled into the
firmware, so any RP2040 board flashed with it reports as a PolyKybd. The
dashboard therefore counts a keyboard only when both halves have sent an ID at
least once. A group that only ever sent one ID is shown as a single controller:
a bare RP2040 board, one half, or a keyboard whose other half never answered.

The dashboard leaves out every install that ever reported the emulated keyboard
(device name `PolyKybdMock`) and lists those installs only in its table. An
install counts as active when it sent at least one report in the 7 or 30 days
that end on the newest day in the data.

The key is public, so anyone who has your keyboard can compute its hash. The
hashes are persistent device identifiers: the same keyboard sends the same
hashes on every computer and after a reinstall, which is their purpose. The
report has no name, but someone who knows who owns a keyboard and can read the
reports can link those reports to that owner.

## What is never sent

The host application can see all of the following. None of it is collected:

- **window titles and application names** — the host reads these continuously to
  pick keycap overlays; they are the most sensitive thing it touches
- **keystrokes** — the host can inject them in developer mode; it never records
  them
- **your location** — the daylight-brightness feature may look up an approximate
  location; that never reaches telemetry
- user name, machine name, MAC address, the keyboard's raw flash IDs (only
  their hashes, see above)
- file paths, overlay contents, keymaps

This is enforced by construction: `build_payload()` copies named fields only,
and the test suite asserts the payload's key set exactly matches a frozen list,
so a new field cannot arrive by accident when the internal status snapshot grows.

## Why it exists

With a handful of keyboards in the field, the questions that are otherwise
unanswerable are: *which host version is actually running*, *which firmware is
on the keyboards it talks to*, *did that update install succeed*, and *is
someone's split link flapping*. `reconnect_flaps` and `fw_flashes` are there for
the last two — they are the numbers that would otherwise require asking a tester
to send a log.

Note that with a small user base, "anonymous" means the report carries nothing
identifying — not that it is lost in a crowd. Until there are many installs, a
daily report is effectively per-device, and we would rather say so than imply an
anonymity set that does not exist yet.

## How it is built (and why not the OpenTelemetry SDK)

The client ships **no observability SDK and no credentials** — it does one
`POST` of the JSON above. The OpenTelemetry side, if and when we want
dashboards, lives in the collector (`telemetry-collector/`), for three reasons:

1. **Credentials.** Any OTLP write key shipped in an open-source client is a
   public key. Posting to our own unauthenticated, rate-limited, write-only
   endpoint is honest about that instead of pretending otherwise.
2. **Data model.** This is a census, not tracing. Sliced by
   `host_version × fw_version × os`, it is a handful of rows a day — trivial in
   a table, a label-cardinality problem in a metrics backend.
3. **Retention and portability.** Hosted observability free tiers forget after
   14–30 days, and version adoption is a question that spans months. Rows in our
   own database have no retention clock, and because the protocol boundary is at
   the collector, changing dashboard vendors never requires a PolyHost release.

## Operational guarantees

- **A dead endpoint is a no-op.** Five-second timeout, failures swallowed, no
  retry storm — a ping failure can never surface as an error or delay anything.
- **It never runs on the HID worker.** The reporter owns a daemon thread and
  reads only cached state, so it does no device I/O and cannot block the
  keyboard.
- **The throttle is persisted** in the cache directory, so restarting the app
  repeatedly does not produce repeated pings.
- **Counters survive a failed send** and ride along with the next one, so a
  laptop that was offline does not lose its history.
- **In daemon mode only the daemon reports.** The tray GUI is a client of it, so
  one install is one ping regardless of how many times you restart the GUI.

## Endpoint configuration

Reports go to `https://polyhost-telemetry.polykybd.workers.dev/v1/ping`
(`TELEMETRY_ENDPOINT` in `polyhost/settings.py`) — a Cloudflare Worker backed by a
D1 database we operate. Setting that string to empty disables sending entirely, for
the whole release.

Point a build somewhere else with
`polyctl settings set telemetry_endpoint https://…/v1/ping`, or at nothing at all
with `polyctl telemetry disable`. See
[`../telemetry-collector/SETUP.md`](../telemetry-collector/SETUP.md) if you want to
run your own collector.

<!-- Note for a future release: a share of installs on filtered corporate networks
     never reaches *.workers.dev, so the numbers are a floor. Moving to a Custom
     Domain fixes it for future clients only — already-shipped ones keep posting to
     the workers.dev address, so it must keep answering. -->

