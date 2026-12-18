/**
 * PolyHost telemetry collector — Cloudflare Worker in front of D1.
 *
 * This is the piece that lets the client stay dumb: it ships no observability
 * SDK and no credential, just a JSON POST. Everything that needs to be
 * changeable without shipping a host release lives here — validation, the
 * privacy rules, retention, and (later) an OTLP export to whatever dashboard
 * backend we are using that year.
 *
 * Privacy rules enforced here, not client-side, because here they can be fixed:
 *  - the client IP is used for the country lookup and then dropped; it is never
 *    stored, logged or forwarded;
 *  - only allow-listed fields are persisted, so a client that ever sends more
 *    than it should does not get it written down;
 *  - one row per install per UTC day (a UNIQUE index + INSERT OR IGNORE), which
 *    doubles as the rate limit.
 */

const MAX_BODY_BYTES = 8 * 1024;
const SUPPORTED_SCHEMAS = new Set([1, 2, 3]);

// Field caps. A payload is machine-generated, so anything longer is either a
// bug or an attempt to fill the database; truncating beats rejecting because a
// slightly-too-long version string should not lose the whole ping.
const LIMITS = {
  install_id: 64,
  host_version: 32,
  os: 32,
  os_release: 32,
  session: 16,
  desktop: 32,
  window_backend: 32,
  arch: 32,
  python: 16,
  mode: 32,
  device_name: 64,
  fw_version: 32,
  hw_version: 32,
};

const str = (v, max) => (typeof v === 'string' ? v.slice(0, max) : '');
/** Accept only a known value. The host already buckets `session`/`desktop` and
 *  picks `window_backend` from a closed set, but the body is untrusted input —
 *  a host that skipped the bucketing (or a hand-rolled POST) must not be able
 *  to write free text into a column we then keep forever. Anything unknown
 *  lands as '' rather than rejecting the ping: one odd field should not cost
 *  the whole day's row. */
const oneOf = (v, allowed) => (typeof v === 'string' && allowed.has(v) ? v : '');
const SESSIONS = new Set(['x11', 'wayland', 'other']);
const DESKTOPS = new Set([
  'gnome', 'kde', 'xfce', 'mate', 'cinnamon', 'lxqt', 'lxde', 'budgie',
  'deepin', 'pantheon', 'unity', 'sway', 'hyprland', 'i3', 'river', 'niri',
  'wlroots', 'other',
]);
const WINDOW_BACKENDS = new Set([
  'pywinctl', 'kde_win_reporter', 'gnome_wayland_reporter', 'tiling_wm_reporter',
]);
/** Schema 3+: the keyboard's hardware ID hashes, at most two (one per half),
 *  each 32 lowercase hex digits. The host sends them ordered by the raw ID, so
 *  the first is hw_id_a and the second hw_id_b. Anything else is dropped. */
const HW_ID_HASH = /^[a-f0-9]{32}$/;
function hwIds(v) {
  if (!Array.isArray(v)) return ['', ''];
  const ok = v.filter((h) => typeof h === 'string' && HW_ID_HASH.test(h)).slice(0, 2);
  return [ok[0] ?? '', ok[1] ?? ''];
}
const int = (v) => (Number.isFinite(v) ? Math.trunc(v) : null);
const bool = (v) => (v ? 1 : 0);

/** Keep a small JSON map of number values (fontpack versions, counters). */
function jsonMap(v, maxKeys = 32) {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return '{}';
  const out = {};
  for (const [k, val] of Object.entries(v).slice(0, maxKeys)) {
    const n = int(val);
    if (n !== null) out[String(k).slice(0, 32)] = n;
  }
  return JSON.stringify(out);
}

function validate(payload) {
  if (!payload || typeof payload !== 'object') return 'not an object';
  if (!SUPPORTED_SCHEMAS.has(payload.schema)) return 'unsupported schema';
  const id = payload.install_id;
  if (typeof id !== 'string' || !/^[a-f0-9]{16,64}$/i.test(id)) {
    return 'bad install_id';
  }
  return null;
}

function toRow(payload, country, now) {
  const dev = payload.device && typeof payload.device === 'object' ? payload.device : {};
  // Schema 3 only: an older host never sends hw_ids, so its columns stay ''.
  const [hwA, hwB] = payload.schema >= 3 ? hwIds(dev.hw_ids) : ['', ''];
  return {
    received_at: now.toISOString(),
    day: now.toISOString().slice(0, 10),
    install_id: str(payload.install_id, LIMITS.install_id),
    schema_version: int(payload.schema),
    country: str(country, 8),
    host_version: str(payload.host_version, LIMITS.host_version),
    host_protocol: int(payload.host_protocol),
    os: str(payload.os, LIMITS.os),
    os_release: str(payload.os_release, LIMITS.os_release),
    // Schema 2+. A schema-1 host sends none of these; '' is the correct
    // reading of "this install never told us", and is what the columns
    // already hold for every row written before the migration.
    session: oneOf(payload.session, SESSIONS),
    desktop: oneOf(payload.desktop, DESKTOPS),
    window_backend: oneOf(payload.window_backend, WINDOW_BACKENDS),
    arch: str(payload.arch, LIMITS.arch),
    python: str(payload.python, LIMITS.python),
    mode: str(payload.mode, LIMITS.mode),
    device_present: bool(dev.present),
    device_connected: bool(dev.connected),
    device_name: str(dev.name, LIMITS.device_name),
    fw_version: str(dev.fw_version, LIMITS.fw_version),
    device_protocol: int(dev.protocol),
    hw_version: str(dev.hw_version, LIMITS.hw_version),
    fontpack: jsonMap(dev.fontpack),
    // Schema 3+. '' for an older host, older firmware or a half without an ID.
    hw_id_a: hwA,
    hw_id_b: hwB,
    counters: jsonMap(payload.counters),
  };
}

const INSERT = `
INSERT OR IGNORE INTO ping (
  received_at, day, install_id, schema_version, country,
  host_version, host_protocol, os, os_release, session, desktop,
  window_backend, arch, python, mode,
  device_present, device_connected, device_name, fw_version, device_protocol,
  hw_version, fontpack, hw_id_a, hw_id_b, counters, raw
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === 'GET' && url.pathname === '/') {
      // Deliberately no read API: this Worker can only be written to. Query the
      // data with `wrangler d1 execute`, or point a dashboard at D1 directly.
      return new Response('PolyHost telemetry collector. POST /v1/ping\n', {
        headers: { 'content-type': 'text/plain' },
      });
    }
    if (url.pathname !== '/v1/ping') return new Response('not found', { status: 404 });
    if (request.method !== 'POST') {
      return new Response('method not allowed', { status: 405, headers: { allow: 'POST' } });
    }

    // Per-IP rate limit (see wrangler.toml for why this is here and not in the
    // WAF). Checked BEFORE reading the body so a flood costs as little as
    // possible. Best-effort by design — it is enforced per location, not
    // globally — which is fine: this caps abuse volume, while correctness of the
    // counts comes from UNIQUE(install_id, day).
    const ip = request.headers.get('CF-Connecting-IP') ?? '';
    if (env.PING_LIMITER && ip) {
      const { success } = await env.PING_LIMITER.limit({ key: ip });
      if (!success) return new Response('slow down', { status: 429 });
    }

    // Limit on BYTES, not characters: request.text() would hand back a decoded
    // string whose .length counts UTF-16 code units, so a multibyte payload
    // could sail past an 8 KiB check while being far larger on the wire.
    const raw = await request.arrayBuffer();
    if (raw.byteLength > MAX_BODY_BYTES) {
      return new Response('payload too large', { status: 413 });
    }

    let payload;
    try {
      payload = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(raw));
    } catch {
      return new Response('bad json', { status: 400 });
    }

    const problem = validate(payload);
    if (problem) return new Response(problem, { status: 400 });

    // request.cf.country is derived from the connection; the IP itself never
    // leaves this function.
    const row = toRow(payload, request.cf?.country ?? '', new Date());

    try {
      await env.DB.prepare(INSERT)
        .bind(
          row.received_at, row.day, row.install_id, row.schema_version, row.country,
          row.host_version, row.host_protocol, row.os, row.os_release,
          row.session, row.desktop, row.window_backend, row.arch,
          row.python, row.mode, row.device_present, row.device_connected,
          row.device_name, row.fw_version, row.device_protocol, row.hw_version,
          row.fontpack, row.hw_id_a, row.hw_id_b, row.counters, JSON.stringify(row),
        )
        .run();
    } catch (e) {
      // Never tell the client anything useful about the store, and never make a
      // storage problem the client's problem: it treats any non-2xx as "try
      // again tomorrow", which is the correct behaviour here too.
      console.error('insert failed', e.message);
      return new Response('', { status: 503 });
    }

    // 204 whether the row was new or a same-day duplicate — the client has
    // nothing to do differently, and it should not learn what we already hold.
    return new Response('', { status: 204 });
  },
};
