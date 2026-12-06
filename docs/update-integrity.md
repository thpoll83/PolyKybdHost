# Integrity checks on downloaded files

What the host downloads from GitHub, how each file is checked before it is used, and
what the checks do not cover. Code: `polyhost/services/updater.py` (the section
"Integrity of a downloaded file") and `polyhost/services/wincompose_install.py`.
Tests: `tests/services/download_integrity_test.py`.

## What is downloaded and how it is checked

| download | what it is | check |
|---|---|---|
| Host self-update (`UpdateInstaller`, `download_and_extract`) | GitHub's generated source archive of the release tag (`api.github.com/repos/thpoll83/PolyKybdHost/tarball/<tag>`, or `github.com/.../archive/refs/tags/<tag>.tar.gz` from the web lookup). The host release has no uploaded assets. | Length, when the server announces one, and the gzip CRC-32 of the whole file. No digest: GitHub publishes none for a generated source archive. |
| WinCompose installer (`InstallerDownloader`) | The setup `.exe` asset of the latest `thpoll83/wincompose` release | SHA-256 against the asset's `digest` in the release API, and the announced length |
| Firmware `.uf2` for a manual BOOTSEL flash (`FwUf2Downloader`) | The `.uf2` asset of the latest firmware release | SHA-256 against the asset's `digest` and the announced length, after the existing UF2 container check. The boot ROM checks no signature. After a digest mismatch or a wrong length the dialog does not offer the release page: a download in the browser gets neither check. The link stays away for that release, also when a later attempt fails for another reason, until a download of the same file (release tag and asset name, not the page address) passes the check that refused it. The length check counts as passed when the whole body was read without an error, also for a response without `Content-Length`. Two limits of this memory: when the dialog does not know the release and file of a failed attempt (no `.uf2` was selected), it hides the link while any refusal is held, also for another release. When an attempt for a file without a refusal fails and its page is the general latest-release address, the dialog shows that address, and the browser can open a newer release than the one the attempt read. A save without a digest comparison does not end a checksum refusal. A body that the HTTP client rejects as cut short or not decodable counts as a wrong length; a refused connection or a timeout does not. After any failed attempt the dialog hides "Show in folder", which would open the file of an earlier attempt. |
| Firmware `.bin` for the HID update (`FwUpDownloader`) | The `.bin` asset and its detached `.bin.sig` | Not checked by the host. The keyboard verifies the Ed25519 signature against the public key in the running firmware (`fw_pubkey`) before it applies the image, and asks for a key press when there is no valid signature. A digest comparison in the host would repeat a weaker form of that check. |

Font packs, the icon library and the DoomPack are files in the installed tree, not
downloads. Their own notes are in [`fontpack.md`](fontpack.md).

## The digest

GitHub's release API returns `"digest": "sha256:<64 hex digits>"` for every asset
uploaded since June 2025. `release_asset_digests(repo, tag)` reads it with one request
to `api.github.com/repos/<repo>/releases/tags/<tag>`. `published_sha256()` returns the
value for one asset name, or `None`.

- **Match**: the file is used. The log has
  `Download check: <name> matches the published SHA-256 <hex>.`
- **Mismatch**: `check_sha256()` raises `DownloadIntegrityError`. The downloaded file
  is deleted, nothing is started or saved, and the dialog shows
  `MSG_DOWNLOAD_CHECKSUM_MISMATCH`. The log has one ERROR line with both values:
  `Download check FAILED for <name>: SHA-256 is <hex>, GitHub published <hex>.`
- **No digest**: the file is used without the comparison, as before this check
  existed, and the log has a WARNING line
  (`GitHub publishes no SHA-256 for <name> ...`). This is the case for an asset
  uploaded before June 2025, for a `digest` value that is not `sha256:` followed by 64
  hex digits, and when the lookup fails (no network, HTTP 403 from the anonymous limit
  of 60 API requests per hour, an answer that is not the expected JSON). The choice
  keeps the install working for older releases and for a user behind the rate limit.
  The length check still runs.

The lookup happens at download time, on the download thread, and its result is not
cached.

## Incomplete or damaged files

- `check_complete()` compares the bytes received with `Content-Length` when the server
  sends one. `announced_length()` gives it the number, and gives 0 (no comparison) for
  a response with a `Content-Encoding`: there the header counts the encoded bytes and
  `requests` returns the decoded ones. All three downloads use it.
- `verify_gzip()` reads the whole update archive before anything is extracted, which
  checks the CRC-32 and the length in the gzip trailer. ⚠️ `tarfile` does not do this:
  it stops at the end-of-archive blocks and does not read the trailer, so an archive
  with a cut or damaged end extracts without an error
  (`test_an_archive_without_its_gzip_trailer_is_refused`).

Both raise `DownloadIntegrityError` with `MSG_DOWNLOAD_INCOMPLETE`. For the host
update this happens in `download_and_extract()`, before `apply_update()` copies
anything: the install tree is unchanged and the temporary folder is removed.

## What the checks do and do not protect against

A digest that comes from the same service as the file finds:

- a download that was cut short or changed before the host received it. The digest
  is computed over the bytes received, not over the saved file, so damage while or
  after the file is written is not found;
- a file on the download server (the CDN object behind `browser_download_url`) that
  is not the file the release API describes.

It does **not** protect against:

- **a compromised GitHub account or repository.** Someone who can publish or replace
  a release asset gets a matching digest from GitHub for the replaced file. Only a
  signature made with a key that is not on GitHub covers that case. The firmware
  `.bin` has one (the Ed25519 `.bin.sig`). The WinCompose installer, the `.uf2` and
  the host update have none.
- **a changed host update archive.** There is no digest to compare with. The CRC-32
  finds damage, not a deliberate change. The protection there is HTTPS to GitHub
  and nothing else. A digest becomes possible when the release workflow uploads the
  archive as a release asset and the updater installs that asset.
- a release that has no digest, or a failed lookup (see above).

## Adding a download

Call `published_sha256(repo, tag, asset_name)` before the download, hash the bytes
while writing them, then `check_complete()` and `check_sha256()` before the file is
used. Catch `DownloadIntegrityError`, delete the file and show `str(error)` through
`translate_message()`: both texts are `M_()` templates.
