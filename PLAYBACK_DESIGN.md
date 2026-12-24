# Integrated audio player

## Goal

Let users listen to the audio from within SpotifyMP3 to verify a newly created
MP3 and review songs already in the selected output folder.

## Interaction

Place the compact player in the upper form beside the cover artwork. Let the
player use the full form width when cover controls are hidden, including after
a successful creation. Use the existing colors, fonts and controls. The track
list should still show at least five rows at the minimum window size.

```text
Cover and options     Artist - Song title
                      [↶10] [▶] [10↷]    0:42 / 3:28
                      ━━━●─────────────────────────
```

- Selecting an existing track loads it into the editor and player together.
- After creating an MP3, load the exact saved file into the player. Keep it
  available even after the editor resets and the library refreshes.
- Also load the temporary source after Load details so users can
  check the audio before creating the MP3.
- Wait for the user to press Play whenever a source changes.
- A single icon button shows Play or Pause depending on the playback state.
  Pause holds the position and Play resumes from there. The curved ten-second
  buttons and slider allow users to return to the beginning.
- Rewind and fast-forward move 10 seconds, limited to the track's duration.
- The slider displays elapsed and total time. Clicking or dragging seeks to the
  selected position. While dragging, the thumb follows the user. Commit the
  seek on release to avoid launching a process for every mouse movement.
- Seeking before playback or while paused updates the position without starting audio.
- At the end, show the final playback position and allow Play to start again.
- Disable transport controls when no playable source is available. Show a
  concise player-specific error if playback fails.

## Implementation approach

Keep the single-script Tkinter application and use FFplay from the FFmpeg tool
suite for audio output. FFplay is already available in the current development
environment. Use FFprobe for a finite, positive duration. A missing FFplay
executable should disable playback with setup guidance while creation and tag
editing remain available. No new Python package is planned.

- Start one audio-only FFplay process at a time using argument-list subprocess
  calls, hidden console, no separate player window and automatic exit at EOF.
- Track the playback position using FFplay's audio clock where available.
  Restart the process from the chosen timestamp when seeking or resuming.
  This approach may produce a brief gap while FFplay reopens the media.
- Keep process management and playback state bounded independently of the
  existing media workers. Tkinter changes happen on the main thread.
- Stop and reap playback before creating, editing or deleting a referenced
  file. On Windows this prevents the integrated player from retaining a file
  handle during MP3 replacement or draft cleanup.
- Reset or unload the player on Clear, source change, folder change and close.
  Preserve an explicitly loaded saved file across an ordinary library refresh.
- Playback reads local audio only. It requires no further YouTube download,
  Spotify access, sidecar files or changes to audio, tags or artwork.

## Definition of Done

- [ ] The player is integrated beside the cover artwork. Three icon buttons
  provide rewind, Play/Pause and fast-forward. Controls and time display are
  understandable, keyboard accessible and at usable sizes.
- [x] Selecting a local MP3 loads its actual path, display name and duration.
  New selections replace the previous playback source without overlapping sound.
- [x] A successful creation loads the final MP3 for verification, including
  files with Unicode paths and embedded covers. The final MP3 remains available
  for replay after the library refresh.
- [x] Play/Pause, ten-second jumps and slider seeking work at the beginning,
  middle and end of a track. Pause/resume works, and source audio can be
  previewed before creation without another download.
- [x] The displayed elapsed time follows playback, remains stable during a
  drag and recovers correctly from completion, seeking and playback failures.
- [x] Controls are disabled appropriately during conflicting editing and
  conversion operations. Playback releases its file before replacement or
  temporary-folder cleanup. Clear, folder changes and close leave no player
  process behind.
- [x] Missing FFplay, unreadable media and playback-device errors produce
  actionable feedback without breaking creation or editing.
- [x] Playback alone leaves file contents, tags, artwork and paths unchanged.
  The existing creation, collision, retry, edit and recovery behavior passes
  the regression suite.
- [x] Automated tests exercise playback state, seek bounds, process failures,
  source transitions and cleanup using synthetic media and isolated settings.
- [ ] Native Windows GUI testing confirms audible playback, transport behavior,
  file release during save, and layout at normal and increased scaling.
- [x] README setup and usage describe the player and optional FFplay requirement.
  Report any environment-specific tests that could not be completed.

Implementation is in the working tree. Syntax checking and 36 regression tests
completed (34 passed, two skipped). New tests include real FFplay decoding and
clock-based transport with SDL's dummy audio output, plus native Tkinter
workflow tests with a synthetic library and simulated YouTube extraction.
An invalid SDL audio driver also exercised FFplay's device-startup failure
path. After moving playback beside the artwork, native Tkinter minimum-size
checks retained five track rows at both standard and increased font scaling,
with requested editing-window sizes of 700 × 578 and 768 × 745 pixels
respectively. Tests exercise the single transport button's Play/Pause image
changes and the player layout before and after creation. Manual listening,
physical mouse dragging, keyboard navigation and visual layout checks remain
open. The POSIX-specific
test and the Windows ACL test were skipped because the current environment
could not exercise those conditions.

## Outside the first version

Playlists, shuffle, repeat, equalizer, waveform, Spotify integration, playback
history and additional format-library management can be considered separately
if the verification-focused player proves useful.

## Tracking

This document is the design and acceptance checklist for the feature. A GitHub
feature issue can link to it once the design is agreed and sharing is authorized.
Implement on a separate branch and review through a pull request.
