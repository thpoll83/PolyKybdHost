# Host releases — mechanics

Extracted from `CLAUDE.md` 2026-09-14. The prose is unchanged; only heading levels
and relative links were adjusted to suit a standalone file.

## Releases

Host releases are **GitHub Releases** (tag `vX.Y.Z`; version in `polyhost/_version.py`),
created by **publishing** — *not* by pushing a tag. Use the `polykybd-github-release`
skill to draft the notes and drive the flow. Mechanics (learned 2026-07):

- ⚠️ **A version bump that lands while your PR is open makes `polyhost/_version.py`
  conflict** (each merge's auto-bump PR changes `__patch__`). Resolve it by taking
  `main`'s `__patch__` and the higher `__protocol__` of the two sides, then run the full suite before pushing. On 2026-10-24 thpoll83/PolyKybdHost#454 and #455
  both conflicted this way (patch 50 against 51, protocol 25 against 24) after #452
  merged first.
- ⚠️ **`release.yml`'s first step asserts that `__version__` in the TAG's tree equals
  the tag's version, because the updater compares exactly those two numbers.** The host
  ships no built asset: `polyhost/services/updater.py` downloads
  `archive/refs/tags/<tag>.tar.gz` and decides an update exists by comparing the
  installed `__version__` against `_version_from_tag(tag)`. So a release published
  before its version bump merged hands the user a tarball whose `_version.py` still
  declares the previous number — the install succeeds, `__version__` never reaches the
  tag, and every later check offers the same update again. An endless update to itself,
  with nothing anywhere saying why.
  - wincompose shipped this through its own mechanism (wincompose#21): `PK-0.9.19`
    carries `WinCompose-Setup-0.9.18.exe`, its About tab reads 0.9.18, and `status.txt`
    could not be bumped for two weeks, because an install reporting 0.9.18 would have
    been offered an endless update to itself. `qmk_firmware` has the matching gate for
    `FW_VERSION`, where the asset FILENAMES come from the tag as well.
  - ⚠️ **On a mismatch it WITHDRAWS the release — marks it a prerelease over the API —
    because failing the job retracts nothing.** The firmware repo's copy prevents harm by
    not uploading; this workflow uploads nothing, so there is no asset to withhold (the
    updater installs GitHub's own `archive/refs/tags/<tag>.tar.gz`, which exists because
    the TAG exists), and on `release: published` the release is public before the step
    runs. A red job beside a live, installable, mislabelled release is a note nobody
    reads in time.
    - ⚠️ **It asks whether a release HOLDS the tag rather than inferring it from the
      event.** A force-push that MOVES a tag fires `push`, and that tag can already
      carry a release — which is exactly the recovery below, aimed at the wrong commit.
      So the withdrawal fires there too; "a tag push creates no release" was false in
      the one case this page actively asks for (Greptile P2 on #354). Only a **404**
      counts as "no release": a lookup that fails for any other reason says so loudly
      and tells the operator to check by hand, because an auth or network failure
      reading as "nothing to withdraw" is how a gate goes quiet — the same three-valued
      contract `scripts/publish_release.py` uses.
    - **`prerelease` is the lever because `releases/latest` excludes prereleases, and
      that is the only channel `updater.py` reads** — both its API path
      (`api.github.com/repos/<repo>/releases/latest`) and its rate-limit web fallback
      (`github.com/<repo>/releases/latest`, whose 3xx `Location` names the tag).
      ⚠️ **It stops new DISCOVERY; it does not cancel an offer already made.** An app
      that saw the release first holds it in `_pending_release`, and clicking passes
      that saved record to `UpdateInstaller`, whose tarball URL is the tag's — which
      still resolves. Such an app drops the offer on its next **successful** check
      (`_host_no_update`, pinned by `PENDING_AFTER_WITHDRAWN` in
      `tests/gui/host_client_test.py`; a check that ERRORED deliberately keeps it,
      since an unreachable GitHub says nothing about the release). So the exposure is
      one check cycle for whoever already had the offer, and nothing at all for anyone
      who did not. Fixing the tag is still the fix; the withdrawal buys time.
    - **Prerelease rather than delete, deliberately**: reversible by unchecking one box,
      keeps the notes, keeps the tag, and leaves the human decision (move the tag, or cut
      the next patch) where it was. The step still exits 1, and a PATCH that fails prints
      `COULD NOT WITHDRAW IT` rather than letting a live release read as handled.
    - The pre-publish defence is still `scripts/publish_release.py`, which refuses before
      anything is public; this backstops the routes that bypass the script — a release
      published by hand in the UI, or a hand-pushed tag. (Greptile P1 on #349 found the
      original detect-only version; the withdrawal was added 2026-10-10.)
  - **Recovery always ends in moving the tag; WHY it refused only decides whether a
    commit exists to move it to.**
    `scripts/publish_release.py` pins the tag to the oldest commit whose tree declares
    the version (`commit_for_version`), so a refusal means one of two things. ⚠️ **Both
    of them end in MOVING THE TAG.** Every trigger that can reach this step requires a
    tag to already exist — `push: tags: v*`, or the tag a published release names — so
    merging the bump never repairs the tag by itself. What differs between the two cases
    is only whether there is yet a commit to move it to.
    - **No commit declares the version** (the bump has not merged). Merge it first;
      until then there is nothing to point the tag at. Then move the tag, below.
      ⚠️ **Do not confuse this with `publish_release.py` refusing the same condition
      BEFORE any tag exists.** There, merging the bump genuinely is the whole fix,
      because the script then creates the tag at the pinned commit itself. Here the tag
      is already placed and wrong, and nothing but moving it will do.
    - **A commit declares it and the tag is elsewhere.** Move the tag straight away.

    **Moving the tag.** **Publishing never moves one** (`target_commitish` is
    documented as *"Unused if the Git tag already exists"*), so the release is built
    from wherever it points:
    `git tag -f v<ver> <commit declaring it>` then
    `git push --force origin refs/tags/v<ver>`.
    ⚠️ **Only while no release holds that tag.** This gate fires on
    `release: published`, so by the time you read its refusal a release usually DOES
    exist — already marked a prerelease by the step, so it is out of the updater's way
    but still there. **Delete it first**, then move the tag and publish. Two reasons: the tarball
    the updater hands people IS `archive/refs/tags/<tag>.tar.gz`, so what that tag
    points at is the product rather than a bookkeeping detail — **and only a CREATE
    re-runs this workflow**, since `publish_release.py` against a release that still
    exists merely edits its notes and fires no event. Deleting it makes the next run
    a create, which fires `release: published`; that is also why the `[skip ci]` on
    the bump commit does not matter here, since a release event ignores it where the
    tag-push trigger does not. If a release on that tag is already live
    and people may have installed from it, do not move it at all — cut the next
    patch version instead. (Nothing in the repo enforces this: there is no tag
    ruleset and no tag protection, so the force-push will simply succeed.)
    There is no `workflow_dispatch` on this workflow, so once the tag is right the
    route is to publish — the firmware repo's dispatch-based recovery has no equivalent
    here, and would be the wrong tool anyway.
  - ⚠️ **The check reads the TAG's tree**, which `actions/checkout` gives it with no
    `ref:` for both triggers here — so `main` drifting ahead of a prepared tag is
    harmless, which it always is, since every merge auto-bumps.

- ⚠️ **A `PROTOCOL_VERSION` bump means BOTH artifacts get released, and the check that
  catches it is the PUBLISHED versions, not the in-tree ones.** The existing "bump
  `__protocol__` in lockstep with `PROTOCOL_VERSION`" rule is about the *sources*, and
  it can be perfectly satisfied while the releases are a protocol apart. Measured
  2026-09-09: firmware `PolyKybd` and host `main` both read protocol 17, while the
  newest **published** host (v0.14.18) was still 16 — so a firmware-only release would
  have shipped protocol 17 to every user's protocol-16 app. Read the sibling's newest
  release (`list_releases`, then its `__protocol__`/`PROTOCOL_VERSION` at that tag)
  before drafting.
  - ⚠️ **Nothing downstream catches it, because the connect gate is NOT exact-match.**
    The host connects to any protocol `>= MIN_SUPPORTED_PROTOCOL` and gates each
    feature through `FEATURE_MIN_PROTOCOL`, so an old host pairs with new firmware and
    silently leaves the new features off — quieter than a refusal, and worse to
    diagnose. (The release skill's own pitfall claimed exact-match for a long time,
    which made the pairing read as self-enforcing when it is not.)
  - **Publish the host first, then the firmware** — the host is the side that has to
    understand the new protocol, so that order never leaves a user holding firmware
    their app cannot drive.

- ⚠️ **The host and firmware version numbers were deliberately aligned at 0.11.0
  (2026-08-05) — and they are NOT kept in lockstep after that.** The two are
  independent lines, each bumped by `bump-version.yml` from the labels on its own
  merged PRs, so a host-only or firmware-only change immediately re-separates them.
  That drift is expected and is **not** a bug to "fix": the thing that genuinely
  must move together is `__protocol__` / `PROTOCOL_VERSION` (see the connect-gate
  note in [`protocol-gate.md`](protocol-gate.md)), which is a different number entirely. Re-aligning the display
  versions is a cosmetic choice to make at a release, by landing a `bump:minor` PR
  that does **not** itself edit `_version.py` — the workflow bumps *after* merge, so
  an edited version file would be bumped on top of.

- **A pushed tag does NOT create a release.** Release tags land on the auto-bump
  `chore: … [skip ci]` commit (`bump-version.yml`), and `[skip ci]` suppresses the
  tag-push trigger — so `release.yml` runs on **`release: published`** (this workflow had
  in fact *never* run; host releases were always hand-created in the UI). No build assets
  (pure Python).
- **`scripts/publish_release.py`** — one OS-independent command (stdlib only, byte-identical
  to the qmk copy; it auto-detects the repo). It publishes the **newest prepared `<TAG>.md`
  on the `release-notes` branch** — the source of truth for what's ready, because the tree
  version drifts *ahead* (every PR merge auto-bumps it). `--dry-run`/`--tag`. It forces
  `encoding="utf-8"` on git output — on Windows the default cp1252 codec crashes on the
  emoji notes.
- **Crafted notes** live one-file-per-tag on the `release-notes` branch (`<TAG>.md`, first
  line `# <title>`, rest = body); `release.yml` applies them on `release: published` via
  `gh release edit`.
- ⚠️ **The bump lands through a PR of its own** (since 2026-10-09). `main` requires a
  pull request for every change, and a personal repository's ruleset cannot list the
  built-in `GITHUB_TOKEN` as a bypass actor, so the old direct push failed with `GH013`
  (#326's bump never landed). `bump-version.yml` now commits the bump to
  `bump/host-<version>-<run id>-<attempt>`, opens a PR with `GITHUB_TOKEN` and merges it
  at once (squash, else a merge commit), deleting the branch: #330 was the first.
  - It needs **Settings → Actions → General → "Allow GitHub Actions to create and approve
    pull requests"**, and a `main` rule that requires a PR and **nothing more**. A PR
    opened with `GITHUB_TOKEN` starts no workflows, so a required status check or
    approval would never be met and every bump would hang open.
  - For the same reason the bump PR's merge does not start `bump-version.yml` again
    (no loop), and CodeQL does not run on it.
  - The squash commit keeps the old subject, `chore: bump host version to X.Y.Z [skip ci]
    (#NNN)`, so the release anchors below still match.
  - A failed attempt can leave its `bump/…` branch or an open bump PR behind. Close it by
    hand and re-run the job; the attempt number keeps the retry's branch name unique.
  - The review bots that pick up a bump PR still spend quota on it: Sourcery and Revix
    did on #330. Greptile and Qodo did not.
  - The firmware repo meets the same rule the other way: its bump checks out with
    `secrets.BUMP_PAT`, a personal access token whose owner is on the `PolyKybd`
    bypass list, and pushes directly. That needs no extra PR, but its bump stops when
    the token expires (checkout fails to authenticate) or its owner leaves the bypass
    list (`GH013`); `keyboards/polykybd/docs/build/releases.md` there has both.
- **Version bump is label-driven**: the merged PR's `bump:major`/`bump:minor`/
  `bump:protocol` label (else patch) drives `bump-version.yml`. Bump `__protocol__` in
  lockstep with the firmware (see the connect-gate note in [`protocol-gate.md`](protocol-gate.md)).
  - ⚠️ **An open PR that bumps `__protocol__` conflicts after EVERY merge to `main`.**
    The bump rewrites `__patch__`, the line above `__protocol__` in `_version.py`, so git
    sees two edits to one hunk. host#327 went `dirty` that way when #330 landed 1.16.1
    (2026-10-09). The resolution is mechanical: keep `main`'s `__patch__` and the PR's
    `__protocol__`. Expect it once per merge while the PR is open.
  - ⚠️ **Since 1.0, patch (no label) is the default.** `bump:minor` is for a feature an
    owner would call new, the kind that names a release; a fix, a diagnostic, a developer
    tool or a small addition stays a patch even when it bumps the protocol. After 1.0
    nearly every PR took `bump:minor` (firmware 1.0.0 → 1.7.0 in six days, host 1.3.0 →
    1.15.0 in nine), and the maintainer asked for the 0.9.x habit back (2026-10-03).
  - **A minor release with no new feature of its own** (the maintainer names the
    number, as for 1.20.0) is a one-line docs PR labelled `bump:minor`. It must not
    edit `_version.py`: the workflow increases the minor and zeroes the patch after
    the merge.
  - ⚠️ **Set the label when the PR is OPENED (`issue_write`, `labels:`), never
    only ask for it in the body.** #212 (2026-09-04) asked for `bump:minor` in its
    body, was merged without it, and the label applied as the merge was happening
    landed 12 s too late — host went to **0.14.17**, not 0.15.0. Full note in
    `polykybd-claude/docs/repos/qmk_firmware.md` § Releases ("Before the merge means AT OPEN").
- ⚠️ **From Claude Code on the web you can neither push tags (git proxy 403 on
  `refs/tags/*`) nor create a release (no `gh`, no create-release MCP tool)** — stage the
  notes on the branch and hand the user `python scripts/publish_release.py`.
  The same proxy also **403s on branch DELETION** (`git push origin --delete
  <branch>`, verified 2026-08-18), so a leftover branch has to be removed in the
  GitHub UI — don't burn retries on it, and don't create scratch branches you
  can't clean up.

