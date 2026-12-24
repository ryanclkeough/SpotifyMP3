# Working on SpotifyMP3

Read the current `SpotifyMP3.py` before editing. It is the source of truth.
Consult the local handoff if present. Keep this a lightweight, Windows-first
Tkinter utility with the GUI as the default and `--cli` available.
Ask before architectural changes or dependencies with significant trade-offs.

## Behavior to preserve

- Validate single-video URLs and build a canonical URL from the ID. Keep
  argument-list subprocess calls, `--ignore-config` and `--no-playlist`.
  Report missing tools without installing them. Keep Pillow optional.
- GUI preparation runs yt-dlp once per draft in system temp. Create locally
  from that draft. Keep it for retries after conversion errors. Clean up on
  failed preparation, clear, video change, track selection, success and close.
- Preserve independent artist and title overrides, artwork preview, custom
  file and clipboard covers, LAME V0 encoding and the video ID in filenames.
  Refuse filename collisions. Stage GUI writes with a non-MP3 extension.
- Edit locally with audio stream copy. Keep the path, other tags and existing
  artwork unless changed. Verify staged tags and covers, recheck the original
  file signature and replace on the same volume. On Windows verify the native
  replacement's displaced file and filesystem metadata before deleting the
  recovery backup. Protect recoverable copies on errors and concurrent edits.
- Keep Tk updates on the main thread and use the queue for worker results.
  Preserve the compact layout, usable track list, permanent paste and clear
  controls, shortcuts, busy states and dropdown selection after cancellation.
- Show playback only alongside an active prepared draft or selected track.
  Center transport controls above the slider, flank it with the elapsed and
  total time, and hide the player when the workspace resets after a save.
- Show the Save to section only alongside an active draft or selected track.
  Keep folder selection available from the downloaded music list when idle.

## Verification and release hygiene

- Check syntax with `python -m py_compile SpotifyMP3.py`. For behavior changes,
  use temporary folders, isolated settings, synthetic media and mocked yt-dlp.
  Never test against a personal library.
- For creation, check one retrieval, no early MP3, Unicode tags, artwork,
  retry, duplicate refusal and cleanup. For edits, use real FFmpeg and FFprobe
  to compare audio payloads, tags, covers and paths. Exercise missing artwork,
  locked files and external modifications.
- For Windows replacement changes, test process interruption before and after
  native replacement, named NTFS streams, permissions and attributes, and a
  competing destination replacement. Verify interrupted-save detection.
- Report what ran. Distinguish simulated extraction from live downloads and
  note untested Windows layout, clipboard and Spotify indexing behavior.
- Resolve user paths at runtime. Keep settings outside the repository and
  library. Exclude credentials, cookies, personal paths, media, logs and the
  local handoff from public changes. Review diffs even when ignore rules apply.
- Keep README and dependency instructions aligned with changes. If a script
  ZIP is requested, include only `SpotifyMP3.py`. Never commit, push, publish
  or release without explicit authorization.
- Never push directly to `main`. Push changes to a separate branch and use
  pull requests for integration.
- Name branches for the kind of change, such as `feature/local-tracks-workflow`,
  `fix/cover-preview`, or `docs/windows-setup`. Do not use the `codex/` prefix.
