# SpotifyMP3

SpotifyMP3 is a small Windows-focused desktop app for preparing music for
[Spotify Local Files](https://support.spotify.com/us/article/local-files/).
You can create an MP3 from a YouTube link or update the artist, title and cover
art of a song already on your computer. Everything is saved locally, and you
can use the app without signing in to Spotify.

Loading a link downloads the audio and artwork. Before doing so, make sure
the [YouTube Terms of Service](https://www.youtube.com/static?template=terms)
allow you to access and download the content and that you have the rights
to use the audio and artwork. SpotifyMP3 is an independent project with no
affiliation with Spotify or YouTube.

## Getting started on Windows

Install [Python 3.13](https://www.python.org/downloads/windows/) with Tcl/Tk support
and add Python to PATH. The regression tests were run with Python 3.13.17.
Open PowerShell and install the following tools. FFmpeg includes FFprobe,
and Deno provides JavaScript support for yt-dlp.

```powershell
winget install --id yt-dlp.yt-dlp -e
winget install --id Gyan.FFmpeg -e
winget install --id DenoLand.Deno -e
```

Download or clone this repository. If you download the ZIP from GitHub, extract
it first. Open a new PowerShell window in the folder containing `SpotifyMP3.py`. You can
check that everything is installed with these commands. FFmpeg needs the
`libmp3lame` encoder to create MP3s.

```powershell
python -c "import tkinter; print(tkinter.TkVersion)"
Get-Command yt-dlp, ffmpeg, ffprobe, deno
ffmpeg -hide_banner -encoders | Select-String libmp3lame
```

The integrated player uses FFplay, included in full FFmpeg builds. Run
`Get-Command ffplay` to check whether it is available. You can still create and
edit MP3s without it.

If you'd like to paste cover art from your clipboard, install Pillow. This is
optional for anyone using YouTube thumbnails or saved image files.

```powershell
python -m pip install -r requirements.txt
```

Run `python SpotifyMP3.py` to open the app. To create MP3s from the command line,
run `python SpotifyMP3.py --cli` and follow the prompts. Enter a blank link to
exit. Editing existing tracks is available in the desktop app.

Run `python SpotifyMP3.py --version` to check which version you have.

## Create a track

1. Pick a folder for your music using the folder icon above the **Local Tracks**
   list. The default is `Music\Spotify Local` under your home folder.
2. Paste a link to a YouTube video and press Enter or **Load details** to get
   the audio, song details and thumbnail. Individual video links from playlists
   work too, but playlist-only links are unsupported.
3. Check the artist and title. You can leave either field blank to use the
   detected value. Keep the thumbnail, browse for a picture or press **Ctrl+P**
   to paste one. If there's no thumbnail, choose your own cover.
   Press the Play icon beside the cover to preview the downloaded audio.
   **Save to** shows the destination and lets you reset it to the default.
   The plain folder icon beside Refresh changes the folder for Local Tracks and
   new MP3s. The folder with the outward arrow opens the current folder in Explorer.
4. Click **Create MP3**. The app checks the tags and cover before saving and
   refuses to overwrite an existing file. If conversion fails, you can retry
   using the already downloaded audio. Once the MP3 is saved, select it in
   the **Local Tracks** list to listen again.
5. In Spotify Desktop, enable Local Files and add your music folder as a source.

While a link is loading, **Cancel** replaces **Load details**. Click it to stop
loading and keep the link ready to retry. To cancel a save and exit, close the window and confirm. The app
waits until the operation is safe to stop. Tool operations also have time limits.

## Edit a local MP3

The **Local Tracks** list includes MP3s directly in your selected folder,
including those created with other apps. Select a song, update its details or
cover art and click **Save changes**. Leave either text field blank to keep its
current tag. **Save changes** is available when the artist, title, or cover has
changed. Selecting another track, clicking the selected track again, or clearing
the editor discards unsaved edits.

Use **Ctrl+Z** to undo and **Ctrl+Y** to redo artist, title, and cover changes
in the current editor, including while preparing a new track. The history ends
when you save or leave that track.

Click the cover thumbnail to open a larger preview. Click a spot on the image
to zoom in 3× around it, then drag to pan. Click again to zoom out. Use the X or
click outside the preview to close it.

Selecting a song also loads it into the player. Use Play and Pause to listen
or resume from your current position, the curved rewind and fast-forward icons
to jump 10 seconds, or the slider to seek. Resuming or seeking may briefly
interrupt the audio. Playback releases the file when a save begins.
The player appears beside the cover only while a song is ready to create or
selected for editing. Elapsed and total time appear on either side of the slider.

The file keeps its original name, and the audio is saved without re-encoding.
Changing the cover replaces the front cover and keeps any other embedded
pictures. If there's no front cover, the app previews the first available
picture and adds a front cover when you choose a custom image.

Back up important tracks before editing them, and close any other tag editors
or players that might be using the files.

<details>
<summary>How the app handles files</summary>

New tracks use LAME V0. Both the desktop and command-line workflows check the
tags with FFprobe and compare the embedded cover with the chosen JPEG before saving. It also checks for filename
collisions before creating a new file.

For edits, the app verifies the encoded audio, artwork and unrelated metadata
before replacing the original. It preserves unchanged ID3v2.3 and ID3v2.4 frames,
including encoder metadata. The app may refuse files with older tag formats
(such as ID3v1 or ID3v2.2) or unsupported ID3 flags when it cannot verify that
the original information will be preserved.

Windows saves use native file replacement with a recovery backup. The app checks
named data streams, permissions, attributes and creation time, and blocks writes
and replacement during final verification and backup removal. Other apps can
change the file once the lock closes. If a competing change is detected, the app
tries to restore that version and reports any remaining recovery files. On other
platforms it temporarily moves the original to a backup before saving the edit.

The app remembers your folder in `%LOCALAPPDATA%\SpotifyMP3\settings.json`.
If `LOCALAPPDATA` is unset, it uses `XDG_CONFIG_HOME` or `~/.config` as the
parent directory. Draft audio lives in the system temporary directory, while
creation and editing also use temporary folders inside your music folder.
A crash may leave temporary files behind. The desktop app retries draft cleanup
when you clear another draft or close the app, and lists any remaining folders
when you exit.

</details>

## Troubleshooting

- If Spotify shows duplicates after editing a song, check your music folder
  for extra files before deleting anything. Try turning Local Files off and
  back on in Spotify.
- If a download fails, check that yt-dlp is up to date and have a look at its
  [JavaScript setup guide](https://github.com/yt-dlp/yt-dlp/wiki/EJS).
  SpotifyMP3 runs yt-dlp with `--ignore-config`.
- If the app reports recovery files, look inside the `.spotify_recovery_`
  folders next to your tracks for `.bak` files. Wait for any save to finish and
  check the destination before restoring a backup. Keep both files if they differ.
- The app reads metadata from your chosen folder, so use MP3s you trust.
  Newly created MP3 filenames include the artist, title and YouTube video ID. Remove personal
  paths, links, song details and artwork before sharing screenshots or errors.

Testing has focused on Windows. macOS and Linux support is unverified,
particularly clipboard capture, opening files and replacing files in use.

## Regression tests

With FFmpeg and FFprobe installed, run the following commands from the repository folder.

```powershell
python -m py_compile SpotifyMP3.py
python -m unittest discover -s tests -v
```

The tests use synthetic media and temporary folders, and simulate YouTube downloads.
The Windows suite covers file replacement and recovery. Playback tests use
FFplay when installed, with a simulated audio device. Live YouTube downloads,
clipboard capture, Spotify indexing and manual desktop layout remain unverified.

## Continuous integration

GitHub Actions runs on pull requests into `main`, pushes to `main`, and manual
requests from the Actions tab.

- Use **Windows tests** and **Python lint** as the required checks for merging
  into `main`. Both appear in the pull request's checks summary.
- Open **Windows tests → Report coverage** in the Actions run to see branch and
  statement coverage. Coverage has no minimum, and **Code smells (advisory)**
  reports Pylint findings for review.
- CodeQL runs on the same events and weekly when the repository is public.
  Check **Actions → CodeQL** for scan status and **Security → Code scanning**
  for findings. Dependabot checks Python and GitHub Actions dependencies weekly.

To run the CI checks locally, install the development dependencies in a virtual
environment and ensure FFmpeg, FFprobe and FFplay are on PATH.

```powershell
python -m pip install -r requirements-dev.txt
python -m py_compile SpotifyMP3.py
python -m ruff check SpotifyMP3.py tests
python -m coverage run -m unittest discover -s tests -v
python -m coverage report
python -m pylint --exit-zero --score=n SpotifyMP3.py
```

See [CHANGELOG.md](CHANGELOG.md) for the development version history.

## License

SpotifyMP3 is licensed under the [MIT License](LICENSE). External tools and
media have their own terms.
