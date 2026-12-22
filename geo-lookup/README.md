# poly-geo: location lookup Worker

A Cloudflare Worker that tells PolyKybd Host its approximate location over HTTPS. It
replaces the plain-HTTP free tier of ip-api.com (PolyKybdHost #1258).

## What it answers

`GET https://poly-geo.polykybd.workers.dev/v1/geo`

```json
{"lat": 48.2, "lon": 16.37, "timezone": "Europe/Vienna", "countryCode": "AT", "regionCode": "9"}
```

The values come from Cloudflare's own lookup of the caller's IP address (`request.cf`:
`latitude`, `longitude`, `timezone`, `country`, `regionCode`). Every field can be
`null` when Cloudflare does not know it. `lat` and `lon` are numbers.

- Another path answers 404, another method 405.
- More than 10 requests per minute from one IP address answer 429 (`GEO_LIMITER`).
- Every answer has `Cache-Control: no-store`.

## What it keeps

Nothing. The Worker has no storage binding and logs neither the IP address nor the
location. The host asks only with *Online location lookup* on, at most once a day after a
success and once an hour after a failure.

## Limits

Its requests count toward the Workers Free plan's 100,000 requests a day, which it shares
with the telemetry collector and the agent relay (polykybd-telemetry-data `usage.yml`
watches that limit).

## Deploy

`.github/workflows/deploy-geo-lookup.yml` deploys it on a push to `main` that changes
`geo-lookup/`, with the same `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` secrets as
the telemetry collector. On a pull request it only runs `wrangler deploy --dry-run`.
