# Initial documentation and testing

The initial documentation branch establishes a public, reproducible baseline
for the script already on `main`. Playback development is tracked separately.

## Definition of Done

- [x] `README.md` describes the app, Windows installation, creation,
  editing, troubleshooting, limitations and test commands.
- [x] `AGENTS.md` documents project-specific development, testing and release
  requirements.
- [x] `requirements.txt` identifies optional Python dependencies and explains
  how external tools are installed.
- [x] `.gitignore` excludes private handoffs, settings, generated media, logs,
  credentials and build artifacts.
- [x] `CHANGELOG.md` records the initial 0.1.0 development baseline and provides
  a place to document future changes. No release or tag is required.
- [x] `tests/test_spotifymp3.py` covers the original functionality, including
  URL validation, creation, metadata and artwork editing, file preservation,
  recovery, library scanning and subprocess cleanup.
- [x] Syntax checking and the baseline regression suite pass. Skipped tests and
  unverified integrations are documented.
- [ ] Review the proposed public files for personal information, generated
  assets and outdated instructions. Decide on licensing.
- [x] Keep `TODO.md` local until its tasks can be moved into GitHub Issues.
- [x] The script matches the original `main` commit. Playback code, tests and
  feature documentation remain on the playback branch.
- [ ] Review and commit the final documentation and baseline tests, then use a
  pull request for integration once authorized.

## Verification

The baseline suite ran 33 tests, with 31 passing and two skipped. The skipped
cases exercise POSIX replacement and an explicit Windows ACL that this test
environment could not establish. Live YouTube extraction, real clipboard
capture, Spotify indexing and manual desktop layout checks remain unverified.
The script was compared with `origin/main` and is identical.
