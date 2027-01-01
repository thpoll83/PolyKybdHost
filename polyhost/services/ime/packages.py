"""The files for the text conversion: for Japanese a dictionary and a font (36 MB to download,
103 MB on disk), for Chinese a font and word lists (11 MB, 16 MB).

Most are in Python packages on PyPI, whose files never change under one address. Only the
listed files are unpacked, nothing is installed and no code of them runs:

- mozcpy: the dictionary of Mozc (Google's open-source Japanese input method), compiled for
  MeCab.
- matplotlib-fontja: the font IPAexGothic (IPA Font License 1.0).
- zhplot: the font Noto Sans SC (OFL 1.1). It has the traditional characters too, in the shapes
  that mainland China uses.

The Chinese word lists are our own file, made by scripts/build_chinese_words.py (sources and
licenses in the README.md in it). The address names a commit of polykybd-docs, so that its
content cannot change.

The folder appears when everything in it is complete."""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass

from polyhost.services.font_downloader import DownloadCancelled, DownloadError, default_cache_dir
from polyhost.util.https import ssl_context

FONT = "ipaexg.ttf"
CHINESE_FONT = "NotoSansSC-Regular.ttf"


@dataclass(frozen=True)
class Package:
    url: str
    size: int
    sha256: str
    files: tuple            # (name in the archive, size)


JAPANESE = (
    Package("https://files.pythonhosted.org/packages/44/43/"
            "4c1974add0a408ffca5871066785f13d5b8ca764c2e0b7e460a1c056f344/"
            "mozcpy-0.3.0-py3-none-any.whl", 32153113,
            "e21ef6fa5a7c520e22a618edf119cb67f9b6b78f76790b68b14526401e799db3",
            (("mozcpy/dic/char.bin", 262208), ("mozcpy/dic/dicrc", 270),
             ("mozcpy/dic/matrix.bin", 14279172), ("mozcpy/dic/sys.dic", 82769958),
             ("mozcpy/dic/unk.dic", 2932))),
    Package("https://files.pythonhosted.org/packages/32/d8/"
            "7c0487747902ced21faf4cc6f9cfd8467a845261908dbdaf9e256faa9119/"
            "matplotlib_fontja-1.1.0-py2.py3-none-any.whl", 4175561,
            "930603aaffd420ad89a6cf3399f074b14e939e8e349843ed1cb558ac97c8c94a",
            ((f"matplotlib_fontja/fonts/{FONT}", 6099900),
             ("matplotlib_fontja/fonts/IPA_Font_License_Agreement_v1.0.txt", 20447))),
)

CHINESE = (
    Package("https://files.pythonhosted.org/packages/db/f9/"
            "c22988291c0ae3e60fa410e32eee6dbd69626c3fb0fcc1512d6a03b26bd4/"
            "zhplot-1.0.0-py3-none-any.whl", 6311725,
            "a5dccc5fc1116eafaa54d99c903ad74836e3ab9f5bdc45d27c29a97202268a2a",
            ((f"zhplot/fonts/{CHINESE_FONT}", 10560616), ("zhplot/fonts/OFL.txt", 4387))),
    Package("https://raw.githubusercontent.com/thpoll83/polykybd-docs/"
            "0f82f473f2139ca2c4553798233c9e67226a41cc/public/ime/chinese-words-1.zip", 4976135,
            "d8e290c90d9bfda6278557f9c2ff11c57ec0338f602b36cfba798026eb3cf2e5",
            (("cangjie.txt.xz", 134756), ("cn.txt.xz", 2250840), ("tw.txt.xz", 2588824),
             ("README.md", 1307))),
)


def folder(name: str = "ja-1", root: str | None = None) -> str:
    """`name`: "ja-1" or "zh-1"."""
    return os.path.join(root or os.path.dirname(default_cache_dir()), "ime", name)


def installed(path: str, packages) -> bool:
    """Are all files there with their sizes? (A cache cleaner can take single files.)"""
    try:
        return all(os.path.getsize(os.path.join(path, os.path.basename(name))) == size
                   for p in packages for name, size in p.files)
    except OSError:
        return False


def _fetch(package: Package, to: str, step, cancel, timeout: float) -> None:
    req = urllib.request.Request(package.url, headers={"User-Agent": "PolyKybdHost"})
    sha, done = hashlib.sha256(), 0
    with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as resp, open(to, "wb") as f:
        while chunk := resp.read(256 * 1024):
            if cancel is not None and cancel.is_set():
                raise DownloadCancelled()
            done += len(chunk)
            if done > package.size:
                break
            sha.update(chunk)
            f.write(chunk)
            step(len(chunk))
    if done != package.size or sha.hexdigest() != package.sha256:
        raise DownloadError(f"{os.path.basename(package.url)} is not the expected file "
                            f"({done} of {package.size} bytes)")


def install(path: str, packages, progress=None, cancel=None, timeout: float = 60.0) -> None:
    """Download and unpack into `path`. progress(done bytes, all bytes). Raises OSError,
    DownloadError or DownloadCancelled, and leaves nothing behind then."""
    total, done = sum(p.size for p in packages), 0

    def step(n):
        nonlocal done
        done += n
        if progress is not None:
            progress(done, total)

    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="part-", dir=parent)
    try:
        out = os.path.join(tmp, "out")
        os.mkdir(out)
        for package in packages:
            archive = os.path.join(tmp, "archive")
            _fetch(package, archive, step, cancel, timeout)
            with zipfile.ZipFile(archive) as z:
                for name, _size in package.files:
                    with z.open(name) as src, open(os.path.join(out, os.path.basename(name)), "wb") as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
        if not installed(out, packages):
            raise DownloadError("the unpacked files do not have the expected sizes")
        shutil.rmtree(path, ignore_errors=True)
        os.replace(out, path)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
