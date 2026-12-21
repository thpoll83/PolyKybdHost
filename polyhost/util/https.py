"""One TLS trust store for every `urllib` fetch the app makes.

⚠️ **On a python.org macOS build `urllib` has NO certificate store**, so HTTPS
fails (`CERTIFICATE_VERIFY_FAILED`) while `requests` (which bundles
`certifi`) works.

⚠️ **The context is the UNION of both stores, never a replacement**:
certifi alone would break a corporate MITM proxy whose root is only in the
SYSTEM store. Platform defaults first, then certifi's roots added, so nothing
that works today can stop working.
"""

from __future__ import annotations

import logging
import ssl

log = logging.getLogger("PolyHost")

# ⚠️ ONE dict, and the KEY'S PRESENCE is the "already tried" latch. A separate
# `_FAILED` bool is flagged by CodeQL `py/unused-global-variable` (read only by
# the next call), and deleting it on that advice would retry a failed build on
# every fetch (see `shortcut_icons.load_hints`). Absent = never tried; None =
# tried and failed; a context = ready.
_CACHE: dict = {}
_KEY = "context"


def ssl_context() -> ssl.SSLContext | None:
    """A verifying context trusting the platform's roots AND certifi's.

    None when it could not be built; callers then use the default
    (`context=None`), the old behaviour. Cached: building parses a few hundred
    certificates.
    """
    if _KEY in _CACHE:
        return _CACHE[_KEY]
    try:
        ctx = ssl.create_default_context()
        # Python 3.10+ refuses TLS 1.0/1.1 by default; stated here so no build or
        # OpenSSL configuration can lower it (CodeQL py/insecure-protocol).
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    except Exception as exc:
        # Verification stays ON: returning None falls back to urllib's own
        # default context, which also verifies. There is no path here that
        # disables checking.
        log.debug("Could not build an SSL context: %s", exc)
        _CACHE[_KEY] = None
        return None
    try:
        import certifi
        ctx.load_verify_locations(cafile=certifi.where())
    except Exception as exc:
        # certifi ships with `requests`, a hard dependency, so this is a broken
        # install rather than a normal state -- and the platform store alone is
        # still correct everywhere except the macOS case above.
        log.debug("certifi unavailable, using the platform trust store "
                  "only: %s", exc)
    _CACHE[_KEY] = ctx
    return ctx
