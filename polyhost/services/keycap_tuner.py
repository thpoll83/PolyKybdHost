"""Where the keycap tuner comes from, for the Developer > Keycap tuner menu.

Two sources:

* local: an HTML file in the host's cache folder, generated once by
  tools/gen_keycap_tuner.py from a qmk_firmware checkout and then opened offline.
  "Rebuild" generates it again, e.g. after a pull.
* remote: a link the developer stores in the settings (dev_tuner_remote_url),
  for a tuner someone else keeps up to date. Nothing is hard-coded: the link
  can be private to one account.

No Qt here, so the paths and the command can be tested on their own.
"""
import os
import sys

import platformdirs

TUNER_FILE = "keycap_tuner.html"
# The repository root of a source checkout: polyhost/services/ -> ../..
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def cache_path():
    """The local tuner file. It is regenerated on request, never edited."""
    return os.path.join(platformdirs.user_cache_dir("PolyHost"), TUNER_FILE)


def generator_script():
    """tools/gen_keycap_tuner.py of this checkout, or None when the host runs
    without the tools folder."""
    path = os.path.join(_REPO, "tools", "gen_keycap_tuner.py")
    return path if os.path.isfile(path) else None


def is_qmk_checkout(path):
    """True when `path` is a qmk_firmware checkout with the PolyKybd language data
    the generator reads."""
    return bool(path) and os.path.isdir(os.path.join(path, "keyboards", "polykybd", "lang"))


def guess_qmk_checkout():
    """A qmk_firmware folder next to this checkout, the usual layout, or None."""
    path = os.path.join(os.path.dirname(_REPO), "qmk_firmware")
    return path if is_qmk_checkout(path) else None


def generate_command(qmk, out):
    """argv that writes the tuner for every layout to `out`."""
    return [sys.executable, generator_script(), "--all", "--qmk", qmk, "--out", out]


def is_remote_url(url):
    """Only an https link with a host opens as the remote tuner."""
    if not isinstance(url, str):
        return False
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
    except ValueError:  # e.g. "https://[" (an unclosed IPv6 bracket)
        return False
    return parts.scheme.lower() == "https" and bool(host)
