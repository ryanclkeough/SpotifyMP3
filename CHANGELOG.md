# Changelog

## 0.4.0 (in development)

- Rename the library to Local Tracks. Use the plain folder icon to change the library and save destination, or the folder with an outward arrow to open the current folder.
- Enable Save changes only when the artist, title, or cover differs from the selected track. Use Ctrl+Z and Ctrl+Y to undo and redo unsaved edits in the current editor.
- Replace Load details with Cancel while a link is loading. Cancelling keeps the app open and leaves the link ready to retry.
- Prepare the larger cover preview alongside the thumbnail so clicking the artwork opens it without another conversion.
- Click a spot on the expanded cover to zoom in 3×. Drag to pan, click again to zoom out, or close with the X or an outside click.
- Share MP3 creation and verification between the desktop and command-line workflows. Both check tags and artwork before saving a new file.

## 0.3.0 (in development)

- Add GitHub Actions for automated Windows regression tests, syntax checks, Ruff linting, code coverage and Pylint maintainability reports.
- Configure CodeQL security scans and weekly Dependabot dependency updates.

## 0.2.0 (in development)

- Preview downloaded audio before creating an MP3.
- Select an existing track to load it in the integrated player beside the cover artwork.
- Play or pause, jump back or forward 10 seconds, and seek with the progress slider.
- Center playback controls above the slider with elapsed and total time on opposite ends. Hide the player outside the song editor.
- Show the Save to section only in the song editor, with a compact Choose folder button in the idle library.
- Release playback file handles before converting audio or saving edits.
- Add playback and desktop workflow regression tests, and a `--version` command.

## 0.1.1 (in development)

- Add Windows setup, usage and troubleshooting documentation.
- Document development and testing guidelines, optional dependencies and repository ignore rules.
- Add offline regression tests for track creation, editing and recovery.
- Add the MIT license.

## 0.1.0

- Create MP3s from individual YouTube links, with editable artist, title and cover artwork.
- Edit local MP3 tags and artwork while preserving audio and unrelated metadata.
- Download the source once per new track, so a failed conversion can be retried without downloading it again.
- Prevent duplicate filenames and verify tags and artwork before saving a new MP3 in the desktop app.
- Use recovery backups during Windows saves and report any that need manual attention after failed or conflicting edits.
- Remember the selected music folder between sessions and scan existing tracks in the background.
