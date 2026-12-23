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

Install [Python 3](https://www.python.org/downloads/windows/) with Tcl/Tk support,
then open PowerShell and install the following tools. FFmpeg includes FFprobe,
and Deno provides JavaScript support for yt-dlp.

```powershell
winget install --id yt-dlp.yt-dlp -e
winget install --id Gyan.FFmpeg -e
winget install --id DenoLand.Deno -e
```

Open a new PowerShell window in the folder containing `SpotifyMP3.py`. You can
check that everything is installed with these commands. FFmpeg needs the
`libmp3lame` encoder to create MP3s.

```powershell
python -c "import tkinter; print(tkinter.TkVersion)"
Get-Command yt-dlp, ffmpeg, ffprobe, deno
ffmpeg -hide_banner -encoders | Select-String libmp3lame
```

If you'd like to paste cover art from your clipboard, install Pillow. This is
optional for anyone using YouTube thumbnails or saved image files.

```powershell
python -m pip install -r requirements.txt
```

Run `python SpotifyMP3.py` to open the app. If you prefer a command-line
version, run `python SpotifyMP3.py --cli` and follow the prompts. Enter a blank
link to exit.

## Create a track

1. Pick a folder for your music. The default is `Music\Spotify Local` under
   your home folder.
2. Paste a link to a YouTube video and press Enter or **Load details** to get
   the audio, song details and thumbnail. A playlist link must include a video ID.
3. Check the artist and title. You can leave either field blank to use the
   detected value. Keep the thumbnail, browse for a picture or press **Ctrl+P**
   to paste one. If there's no thumbnail, choose your own cover.
4. Click **Create MP3**. The app checks the tags and cover before saving and
   refuses to overwrite an existing file. If conversion fails, you can retry
   using the already downloaded audio.
5. In Spotify Desktop, enable Local Files and add your music folder as a source.

If you need to cancel a download or save, close the window and the app will
exit once the operation is safe to stop. Tool operations also have time limits.

## Edit a local MP3

The downloaded music list includes MP3s from your selected folder, including
those created with other apps. Select a song, update its details or cover art
and click **Save changes**. Press **X** or Esc to discard your edits.

The file keeps its original name, and the audio is saved without re-encoding.
Changing the cover replaces the front cover and keeps any other embedded
pictures. If there's no front cover, the app previews the first available
picture and adds a front cover when you choose a custom image.

Back up important tracks before editing them, and close any other tag editors
or players that might be using the files.

<details>
<summary>How the app handles files</summary>

New tracks use LAME V0. The app checks the tags with FFprobe and compares the
embedded cover with the chosen JPEG before saving. It also checks for filename
collisions before creating a new file.

For edits, the app verifies the encoded audio, artwork and unrelated metadata
before replacing the original. It preserves unchanged ID3v2.3 and ID3v2.4 frames,
including encoder metadata. Files with unsupported tags or frames may be refused
if the app cannot verify that the original information will be preserved.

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
  Filenames include the artist, title and YouTube video ID. Remove personal
  paths, links, song details and artwork before sharing screenshots or errors.

Testing has focused on Windows. macOS and Linux support is unverified,
particularly clipboard capture, opening files and replacing files in use.

## Regression tests

With FFmpeg and FFprobe installed, run `python -m unittest discover -s tests -v`.
The tests use synthetic media and temporary folders, and simulate YouTube downloads.

See [CHANGELOG.md](CHANGELOG.md) for the development version history.

## License

The project does not have an open-source license yet. External tools and
media have their own terms.
