# Changelog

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
