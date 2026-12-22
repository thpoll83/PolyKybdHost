// poly-geo: the approximate location of the caller, from Cloudflare's own lookup
// of the request's IP address (request.cf). PolyKybd Host uses it, with the
// "Online location lookup" setting on, for the daylight brightness and the
// regional flags. Nothing is stored or logged: no binding but the rate limiter.

const HEADERS = {
  'Content-Type': 'application/json; charset=utf-8',
  'Cache-Control': 'no-store',
};

// request.cf fields are strings or missing; every field may be absent.
function str(v) {
  return typeof v === 'string' && v.length > 0 ? v : null;
}

function num(v) {
  const n = typeof v === 'number' ? v : parseFloat(v);
  return Number.isFinite(n) ? n : null;
}

export function geoRecord(cf) {
  const c = cf ?? {};
  return {
    lat: num(c.latitude),
    lon: num(c.longitude),
    timezone: str(c.timezone),
    countryCode: str(c.country),
    regionCode: str(c.regionCode),
  };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== '/v1/geo') {
      return new Response('not found', { status: 404, headers: { 'Cache-Control': 'no-store' } });
    }
    if (request.method !== 'GET') {
      return new Response('method not allowed', {
        status: 405, headers: { Allow: 'GET', 'Cache-Control': 'no-store' },
      });
    }
    const ip = request.headers.get('CF-Connecting-IP') ?? '';
    if (env.GEO_LIMITER && ip) {
      const { success } = await env.GEO_LIMITER.limit({ key: ip });
      if (!success) {
        return new Response('too many requests', {
          status: 429, headers: { 'Retry-After': '60', 'Cache-Control': 'no-store' },
        });
      }
    }
    return new Response(JSON.stringify(geoRecord(request.cf)), { status: 200, headers: HEADERS });
  },
};
