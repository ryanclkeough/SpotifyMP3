import base64
import hashlib
import json
import io
import math
import os
import re
import queue
import shutil
import subprocess as sp
import tempfile
import sys
import threading
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


__version__ = "0.4.0"


def video_id(link):
    url = urlsplit(link.strip())
    if url.scheme not in ("http", "https"):
        raise ValueError("Paste a full YouTube URL.")
    parts = url.path.strip("/").split("/")
    if url.hostname == "youtu.be":
        key = url.path.removeprefix("/").removesuffix("/")
    elif url.hostname in (
        "youtube.com", "www.youtube.com", "music.youtube.com", "m.youtube.com"
    ):
        if url.path == "/watch":
            key = parse_qs(url.query).get("v", [""])[0]
        elif len(parts) == 2 and parts[0] in ("shorts", "embed", "live"):
            key = parts[1]
        else:
            key = ""
    else:
        key = ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", key):
        raise ValueError("Expected a YouTube video link.")
    return key


def parse_path(value):
    """Accept typed paths and quoted paths from Windows drag-and-drop."""
    value = value.strip()
    if value.startswith("& "):
        value = value[2:].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1]
    if not value.strip():
        raise ValueError("Path cannot be empty.")
    return Path(os.path.expandvars(value)).expanduser().resolve()


def default_output_folder():
    # Resolve the current user's home at runtime; never hard-code a username.
    return Path.home() / "Music" / "Spotify Local"


def settings_path():
    # Keep settings separate from downloaded music and the replaceable script.
    config_parent = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_CONFIG_HOME")
    root = Path(config_parent) if config_parent else Path.home() / ".config"
    return root / "SpotifyMP3" / "settings.json"


def load_output_folder(config_file):
    try:
        settings = json.loads(Path(config_file).read_text(encoding="utf-8"))
        folder = settings.get("output_folder")
        if isinstance(folder, str) and folder.strip():
            return parse_path(folder)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return default_output_folder()


def store_output_folder(config_file, folder):
    config_file = Path(config_file)
    config_file.parent.mkdir(parents=True, exist_ok=True)
    path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=config_file.parent, delete=False
        ) as temp:
            path = Path(temp.name)
            json.dump({"output_folder": str(folder)}, temp, indent=2)
        path.replace(config_file)
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


def choose_output_folder():
    default = load_output_folder(settings_path())
    while True:
        value = input(f"Output folder [Enter for {default}]: ").strip()
        try:
            dest = parse_path(value) if value else default
            dest.mkdir(parents=True, exist_ok=True)
            store_output_folder(settings_path(), dest.resolve())
            return dest.resolve()
        except (OSError, ValueError) as error:
            print(f"Could not use that folder: {error}")


def browse_for_image():
    """Return the user-selected image, or None if the dialog is canceled."""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    try:
        root.withdraw()
        root.attributes("-topmost", True)
        filename = filedialog.askopenfilename(
            parent=root,
            title="Select Spotify cover artwork",
            filetypes=[
                ("Image files", "*.jpg *.jpeg *.png *.webp *.bmp *.gif *.tif *.tiff *.avif"),
                ("All files", "*.*"),
            ],
        )
        return Path(filename).resolve() if filename else None
    finally:
        root.destroy()


def choose_cover():
    while True:
        value = input(
            "Cover image [Enter = YouTube thumbnail, B = browse, or paste image path]: "
        ).strip()
        if not value:
            return None
        try:
            if value.lower() == "b":
                try:
                    art = browse_for_image()
                except Exception as error:
                    print(f"Could not open file picker: {error}")
                    print("Paste or drag the image's full path into this window instead.")
                    continue
                if art is None:
                    print("No image selected.")
                    continue
            else:
                art = parse_path(value)
            if not art.is_file():
                print("Image not found. Try again.")
                continue
            return art
        except (OSError, ValueError) as error:
            print(f"Could not use that image: {error}")


tool_context = threading.local()


class OperationCancelled(RuntimeError):
    pass


def check_cancelled():
    cancel = getattr(tool_context, "cancel", None)
    if cancel is not None and cancel.is_set():
        raise OperationCancelled("Operation cancelled.")


def stop_tool(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            sp.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                   stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=10,
                   creationflags=getattr(sp, "CREATE_NO_WINDOW", 0))
        except (OSError, sp.SubprocessError):
            pass
    else:
        import signal

        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()


def run_tool(command, **kwargs):
    # Suppress child console windows when the GUI is started on Windows.
    flags = getattr(sp, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    timeout = kwargs.pop("timeout", 900 if command[0] == "yt-dlp" else 300)
    check_cancelled()
    pending_input = kwargs.pop("input", None)
    # Use temporary files instead of pipes so a stalled input reader or an
    # inherited output handle cannot block the timeout/cancellation loop.
    with (tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as output,
          tempfile.TemporaryFile() as errors):
        if pending_input is not None:
            source.write(pending_input)
            source.seek(0)
        with sp.Popen(command, stdin=source if pending_input is not None else sp.DEVNULL,
                      stdout=output, stderr=errors, creationflags=flags,
                      start_new_session=os.name != "nt", **kwargs) as process:
            deadline = time.monotonic() + timeout
            try:
                while True:
                    check_cancelled()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise sp.TimeoutExpired(command, timeout)
                    try:
                        process.wait(timeout=min(0.25, remaining))
                        break
                    except sp.TimeoutExpired:
                        continue
            except BaseException:
                stop_tool(process)
                process.wait()
                raise
            output.seek(0)
            errors.seek(0)
            stdout, stderr = output.read(), errors.read()
            if process.returncode:
                raise sp.CalledProcessError(process.returncode, command, stdout, stderr)
            return sp.CompletedProcess(command, process.returncode, stdout, stderr)


def ffmpeg(*args, **kwargs):
    return run_tool(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n", *args], **kwargs)


def describe_error(error):
    if isinstance(error, sp.TimeoutExpired):
        command = error.cmd[0] if isinstance(error.cmd, (list, tuple)) else error.cmd
        return f"{Path(command).name} timed out after {error.timeout:g} seconds. Try again."
    if isinstance(error, sp.CalledProcessError):
        details = error.stderr or error.stdout or b""
        if isinstance(details, bytes):
            details = details.decode("utf-8", errors="replace")
        lines = details.strip().splitlines()
        message = "\n".join(lines[-8:])[:1700]
        if message:
            return message
    return str(error)


def dependency_commands():
    commands = []
    if not shutil.which("yt-dlp"):
        commands.append("winget install --id yt-dlp.yt-dlp -e")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        commands.append("winget install --id Gyan.FFmpeg -e")
    return commands


@dataclass(frozen=True)
class PreparedCover:
    jpeg: bytes
    preview: bytes
    label: str
    expanded: bytes | None = None
    source_digest: str | None = None


def make_cover(art, jpg):
    if isinstance(art, PreparedCover):
        Path(jpg).write_bytes(art.jpeg)
        return
    # Convert common still-image formats into a compatible JPEG.
    # Keep the original aspect ratio, use the first frame of animated images,
    # and limit very large artwork without enlarging smaller images.
    is_clipboard = isinstance(art, bytes)
    ffmpeg(
        "-i", "pipe:0" if is_clipboard else str(art), "-map", "0:v:0", "-frames:v", "1",
        "-vf", "scale=w='min(1600,iw)':h='min(1600,ih)':force_original_aspect_ratio=decrease",
        "-c:v", "mjpeg", "-pix_fmt", "yuvj420p", "-q:v", "2", str(jpg),
        timeout=30,
        **({"input": art} if is_clipboard else {}),
    )


def render_cover_previews(source, stream="0:v:0"):
    """Decode the artwork once and return thumbnail and popup PNGs."""
    try:
        return render_cover_preview_pair(source, stream)
    except (OSError, ValueError, sp.SubprocessError):
        thumbnail = ffmpeg(
            "-i", str(source), "-map", stream, "-frames:v", "1",
            "-vf", "scale=72:54:force_original_aspect_ratio=decrease",
            "-c:v", "png", "-f", "image2pipe", "-", timeout=15,
        ).stdout
        return thumbnail, None


def render_cover_preview_pair(source, stream):
    with tempfile.TemporaryDirectory(prefix="spotify_preview_") as tmp:
        expanded = Path(tmp) / "expanded.png"
        thumbnail = ffmpeg(
            "-i", str(source), "-filter_complex",
            f"[{stream}]split[small][large];"
            "[small]scale=72:54:force_original_aspect_ratio=decrease[thumbnail];"
            "[large]scale=1560:1560:force_original_aspect_ratio=decrease[popup]",
            "-map", "[popup]", "-frames:v", "1", "-c:v", "png", "-f", "image2", "-update", "1",
            str(expanded),
            "-map", "[thumbnail]", "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "-",
            timeout=15,
        ).stdout
        return thumbnail, expanded.read_bytes()


def prepare_custom_cover(art, label):
    """Capture the exact JPEG to preview and embed, independent of its source."""
    with tempfile.TemporaryDirectory(prefix="spotify_cover_") as tmp:
        folder = Path(tmp)
        if isinstance(art, bytes):
            source_digest = hashlib.sha256(art).hexdigest()
        else:
            # Hash and convert the same bytes even if the selected file changes.
            source = folder / ("source" + Path(art).suffix)
            shutil.copyfile(art, source)
            art = source
            source_digest = file_digest(source).hex()
        jpg = folder / "cover.jpg"
        make_cover(art, jpg)
        try:
            preview, expanded = render_cover_previews(jpg)
        except (OSError, ValueError, sp.SubprocessError):
            preview, expanded = b"", None
        return PreparedCover(jpg.read_bytes(), preview, label, expanded, source_digest)


def grab_clipboard_cover():
    """Return PNG artwork and a small PNG preview; no image file is saved."""
    try:
        from PIL import Image, ImageGrab
    except ImportError as error:
        raise RuntimeError(
            "Clipboard images require Pillow. Install it in PowerShell with:\n"
            "py -m pip install Pillow\n\nThen try Paste image again."
        ) from error
    captured = ImageGrab.grabclipboard()
    if isinstance(captured, list):
        if len(captured) != 1:
            raise ValueError("Copy a single image or image file first.")
        with Image.open(captured[0]) as opened:
            captured = opened.copy()
    if not isinstance(captured, Image.Image):
        raise ValueError("No image in the clipboard. Copy an image or take a screenshot first.")
    with captured:
        art = captured.convert("RGBA" if "A" in captured.getbands() else "RGB")
        art.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        full = io.BytesIO()
        art.save(full, format="PNG")
        art.thumbnail((72, 54), Image.Resampling.LANCZOS)
        preview = io.BytesIO()
        art.save(preview, format="PNG")
        return full.getvalue(), preview.getvalue()


def make_mp3(audio, jpg, mp3, artist, title):
    ffmpeg(
        "-i", str(audio), "-i", str(jpg),
        "-map", "0:a:0", "-map", "1:v:0", "-map_metadata", "-1",
        "-c:a", "libmp3lame", "-q:a", "0", "-c:v", "copy",
        "-id3v2_version", "3",
        "-metadata", "artist=" + artist,
        "-metadata", "title=" + title,
        "-metadata:s:v", "comment=Cover (front)",
        "-disposition:v", "attached_pic", "-f", "mp3", str(mp3),
    )


def track_metadata(info, artist_override="", title_override=""):
    artists = info.get("artists")
    if isinstance(artists, (list, tuple)):
        artists = ", ".join(str(value).strip() for value in artists if value)
    structured_artist = artists or info.get("artist")
    artist = structured_artist or info.get("uploader") or "Unknown"
    title = info.get("track") or info.get("title") or "Untitled"
    if not info.get("track"):
        title = re.sub(
            r"\s*[\[(]official (music )?(video|audio)[\])]\s*$",
            "", title, flags=re.I,
        )
        if " - " in title:
            prefix, song = title.split(" - ", 1)
            if not structured_artist or prefix.casefold() == str(structured_artist).casefold():
                artist, title = structured_artist or prefix, song
    # Each override is independent. Blank or whitespace-only fields leave
    # the corresponding automatically detected value untouched.
    artist = (artist_override or "").strip() or artist.strip() or "Unknown"
    title = (title_override or "").strip() or title.strip() or "Untitled"
    return artist, title


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".webp", ".png", ".avif", ".bmp", ".gif"}


def find_thumbnail(folder, stem):
    return next(
        (path for path in Path(folder).glob(stem + ".*")
         if path.suffix.lower() in IMAGE_EXTENSIONS), None
    )


def release_prepared(details):
    """Release app-owned temporary audio, never touch the user's library."""
    if details and details.get("temp") is not None:
        details["temp"].cleanup()


def load_video_details(link, status=lambda message: None, *, retain_temp=None):
    """Fetch audio, metadata and artwork together; no final MP3 yet."""
    key = video_id(link)
    temp = tempfile.TemporaryDirectory(prefix="spotify_prepare_")
    folder = Path(temp.name)
    try:
        status("Fetching audio and video details…")
        command = [
            "yt-dlp", "--ignore-config", "--no-playlist",
            "--write-info-json", "--write-thumbnail", "-f", "bestaudio/best",
            "-o", "preview.%(ext)s", "--", "https://www.youtube.com/watch?v=" + key,
        ]
        run_tool(command, cwd=folder)
        info = json.loads((folder / "preview.info.json").read_text(encoding="utf-8"))
        if info.get("id") and info["id"] != key:
            raise ValueError("YouTube returned a different video. Check the link and retry.")
        ext = info.get("ext", "")
        if not re.fullmatch(r"[a-zA-Z0-9]+", ext):
            raise ValueError("The downloaded audio has an unexpected file type.")
        audio = folder / ("preview." + ext)
        if not audio.is_file() or not audio.stat().st_size:
            raise ValueError("The source audio was not downloaded. Try loading again.")
        artist, title = track_metadata(info)
        jpeg = png = expanded = None
        art = find_thumbnail(folder, "preview")
        if art is not None:
            status("Preparing cover preview…")
            jpg = folder / "cover.jpg"
            try:
                make_cover(art, jpg)
                jpeg = jpg.read_bytes()
                png, expanded = render_cover_previews(jpg)
            except (OSError, ValueError, sp.SubprocessError):
                pass
        # The lifetime of the temp directory follows the editing draft.
        check_cancelled()
        return {"key": key, "artist": artist, "title": title, "audio": audio,
                "temp": temp, "jpeg": jpeg, "png": png, "expanded": expanded}
    except BaseException:
        try:
            temp.cleanup()
        except OSError as error:
            if retain_temp is None:
                raise RuntimeError(f"Could not remove temporary audio in {folder}: {error}") from error
            retain_temp(temp)
        raise


def publish_new_file(staged, destination):
    """Publish a complete file atomically, refusing an occupied destination."""
    if os.name == "nt":
        Path(staged).rename(destination)
    else:
        # A same-volume hard link fails if the destination already exists.
        # The temporary directory owns the remaining link and removes it.
        os.link(staged, destination)


def new_track_destination(dest, artist, title, key):
    name = (re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", artist + " - " + title)[:115].rstrip(". ")
            + " [" + key + "]")
    final_mp3 = dest / (name + ".mp3")
    if final_mp3.exists():
        raise FileExistsError(f"Already saved: {final_mp3.name}. Move or rename it before retrying.")
    return final_mp3


def encode_new_track(audio, jpg, staged, final_mp3, artist, title, status):
    expected_cover = file_digest(jpg).hex()
    status("Creating MP3 from prepared audio…")
    make_mp3(audio, jpg, staged, artist, title)
    info = probe_track(staged)
    if (info["artist"] != artist or info["title"] != title
            or info["cover_indices"] != [info["front_cover"]]
            or track_stream_hashes(staged, info["cover_indices"])[1] != expected_cover):
        raise ValueError("Could not verify the new MP3 tags or cover. Try creating it again.")
    if final_mp3.exists():
        raise FileExistsError(f"Already saved: {final_mp3.name}.")
    status("Saving MP3…")
    check_cancelled()
    publish_new_file(staged, final_mp3)
    return final_mp3


def save_prepared(details, dest, custom_cover=None, *, artist_override="",
                  title_override="", status=lambda message: None):
    """Encode an already downloaded source locally, without another yt-dlp call."""
    audio = Path(details["audio"])
    if not audio.is_file():
        raise ValueError("The temporary audio is no longer available. Clear and reload the link.")
    dest = Path(dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    artist = artist_override.strip() or details["artist"]
    title = title_override.strip() or details["title"]
    final_mp3 = new_track_destination(dest, artist, title, details["key"])
    with tempfile.TemporaryDirectory(prefix=".spotify_create_", dir=dest) as tmp:
        folder = Path(tmp)
        jpg, staged = folder / "cover.jpg", folder / "song.tmp"
        if custom_cover is not None:
            status("Preparing custom cover…")
            make_cover(custom_cover, jpg)
        elif details.get("jpeg") is not None:
            jpg.write_bytes(details["jpeg"])
        else:
            raise ValueError("The thumbnail is unavailable. Choose a custom picture.")
        return encode_new_track(audio, jpg, staged, final_mp3, artist, title, status)


def save(link, dest, custom_cover=None, status=lambda message: None, *,
         artist_override="", title_override="", thumbnail_bytes=None):
    key = video_id(link)
    dest = Path(dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".spotify_mp3_", dir=dest) as tmp:
        folder = Path(tmp)
        jpg = folder / "cover.jpg"
        mp3 = folder / "song.tmp"

        # Prepare the supplied picture first, so an unusable file fails
        # before downloading anything. It takes precedence over the thumbnail.
        if custom_cover is not None:
            status("Preparing custom cover…")
            make_cover(custom_cover if isinstance(custom_cover, bytes)
                       else Path(custom_cover).resolve(), jpg)

        if custom_cover is None and thumbnail_bytes is not None:
            jpg.write_bytes(thumbnail_bytes)
        command = ["yt-dlp", "--ignore-config", "--no-playlist", "--write-info-json"]
        if custom_cover is None and thumbnail_bytes is None:
            command.append("--write-thumbnail")
        command += [
            "-f", "bestaudio/best", "-o", "source.%(ext)s",
            "--", "https://www.youtube.com/watch?v=" + key,
        ]
        status("Downloading audio from YouTube…")
        run_tool(command, cwd=folder)

        info = json.loads((folder / "source.info.json").read_text(encoding="utf-8"))
        artist, title = track_metadata(info, artist_override, title_override)
        if custom_cover is None and thumbnail_bytes is None:
            status("Preparing YouTube thumbnail…")
            art = find_thumbnail(folder, "source")
            if art is None:
                raise ValueError("No YouTube thumbnail found. Retry with a custom picture.")
            make_cover(art, jpg)

        audio = folder / ("source." + info["ext"])
        if not audio.is_file():
            raise FileNotFoundError(f"Downloaded audio could not be found: {audio.name}")

        final_mp3 = new_track_destination(dest, artist, title, key)
        return encode_new_track(audio, jpg, mp3, final_mp3, artist, title, status)



def file_signature(path):
    stat = Path(path).stat()
    return (stat.st_mtime_ns, stat.st_size, stat.st_ino)


def file_digest(path, offset=0):
    """Hash an entire file or its contents after a specified offset."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        file.seek(offset)
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.digest()


def probe_track(path):
    """Read the actual ID3 tags and identify the embedded front cover."""
    data = json.loads(run_tool(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams",
         "-of", "json", str(path)], timeout=15,
    ).stdout)
    streams = data.get("streams", [])
    if not any(stream.get("codec_type") == "audio" for stream in streams):
        raise ValueError("This file doesn't contain readable audio.")
    tags = {key.lower(): value for key, value in data.get("format", {}).get("tags", {}).items()}
    covers = [stream for stream in streams
              if stream.get("codec_type") == "video"
              and stream.get("disposition", {}).get("attached_pic")]
    front = next((stream for stream in covers
                  if "front" in stream.get("tags", {}).get("comment", "").lower()), None)
    return {"artist": tags.get("artist", ""), "title": tags.get("title", ""),
            "tags": tags,
            "playback": playback_timing(data.get("format", {})),
            "cover_indices": [stream["index"] for stream in covers],
            "front_cover": front["index"] if front else None,
            "preview_cover": (front or covers[0])["index"] if covers else None}


def playback_timing(format_info):
    try:
        duration = float(format_info.get("duration", 0))
        start = float(format_info.get("start_time", 0))
    except (ValueError, TypeError):
        return None
    if math.isfinite(duration) and duration > 0 and math.isfinite(start):
        return duration, start
    return None


def inspect_playback(path):
    """Playback metadata is optional even when creation or editing succeeds."""
    try:
        return probe_track(path)["playback"]
    except (OSError, ValueError, sp.SubprocessError, OperationCancelled):
        return None


def track_label(path, info):
    artist, title = info["artist"], info["title"]
    return " - ".join(value for value in (artist, title) if value) or re.sub(
        r" \[[A-Za-z0-9_-]{11}\]$", "", Path(path).stem)


def id3_size(raw):
    """Decode the 28-bit size used by ID3 headers and ID3v2.4 frames."""
    if len(raw) != 4 or any(value >= 128 for value in raw):
        raise ValueError("Invalid ID3 tag size. Original kept.")
    return sum(value << (7 * (3 - index)) for index, value in enumerate(raw))


def check_mp3_start(header):
    # A valid MPEG Layer III frame must immediately follow the leading tag.
    # FFmpeg otherwise skips leading junk, potentially including hidden tags.
    if (len(header) < 4 or header[0] != 0xff or header[1] & 0xe6 != 0xe2
            or header[1] & 0x18 == 0x08 or header[2] & 0xf0 == 0xf0
            or header[2] & 0x0c == 0x0c):
        raise ValueError("This MP3 has unverified data before the audio. Original kept.")


def check_embedded_metadata(file, audio_offset):
    """Refuse plausible additional tag blocks anywhere after the leading tag."""
    file.seek(audio_offset)
    check_mp3_start(file.read(4))
    file.seek(audio_offset)
    overlap = b""
    for chunk in iter(lambda: file.read(1024 * 1024), b""):
        data = overlap + chunk
        if (re.search(rb"ID3[\x02-\x04].{2}[\x00-\x7f]{4}", data, re.DOTALL)
                or b"APETAGEX" in data or b"LYRICSBEGIN" in data):
            raise ValueError("This MP3 has additional embedded metadata that cannot be safely edited. Original kept.")
        # Longest marker is eleven bytes. Retain its potential partial prefix.
        overlap = data[-10:]


def id3_frames(path):
    """Fingerprint plain ID3v2.3/2.4 frames; refuse formats we cannot verify."""
    frames = Counter()
    with Path(path).open("rb") as file:
        file_size = os.fstat(file.fileno()).st_size
        # FFmpeg can omit legacy and trailing tag formats when remuxing MP3s.
        for offset, marker in ((128, b"TAG"), (32, b"APETAGEX"),
                               (10, b"3DI"), (9, b"LYRICS200"), (9, b"LYRICSEND")):
            if file_size >= offset:
                file.seek(-offset, os.SEEK_END)
                if file.read(len(marker)) == marker:
                    raise ValueError("This MP3 has legacy or trailing metadata that cannot be safely edited. Original kept.")
        file.seek(0)
        header = file.read(10)
        if header.startswith(b"APETAGEX"):
            raise ValueError("This MP3 has APE metadata that cannot be safely edited. Original kept.")
        if not header.startswith(b"ID3"):
            check_embedded_metadata(file, 0)
            return None, frames, 0
        if len(header) != 10 or header[3] not in (3, 4) or header[4:6] != b"\0\0":
            raise ValueError("This MP3 uses an ID3 format or flags that cannot be safely edited. Original kept.")
        version = header[3]
        size = id3_size(header[6:10])
        if size > file_size - 10:
            raise ValueError("The ID3 tag is truncated. Original kept.")
        remaining = size
        while remaining:
            frame = file.read(min(10, remaining))
            remaining -= len(frame)
            if frame and frame[0] == 0:
                # Padding may only follow the final frame and must be all zero.
                if any(frame):
                    raise ValueError("Invalid ID3 padding. Original kept.")
                while remaining:
                    chunk = file.read(min(remaining, 1024 * 1024))
                    if not chunk or any(chunk):
                        raise ValueError("Invalid ID3 padding. Original kept.")
                    remaining -= len(chunk)
                break
            if (len(frame) != 10 or not re.fullmatch(rb"[A-Z0-9]{4}", frame[:4])
                    or frame[8:10] != b"\0\0"):
                raise ValueError("This MP3 has unsupported or malformed ID3 frames. Original kept.")
            length = id3_size(frame[4:8]) if version == 4 else int.from_bytes(frame[4:8], "big")
            if not 0 < length <= remaining:
                raise ValueError("Invalid ID3 frame length. Original kept.")
            digest = hashlib.sha256(frame)
            remaining -= length
            while length:
                chunk = file.read(min(length, 1024 * 1024))
                if not chunk:
                    raise ValueError("The ID3 frame is truncated. Original kept.")
                digest.update(chunk)
                length -= len(chunk)
            frames[(frame[:4].decode("ascii"), digest.hexdigest())] += 1
        check_embedded_metadata(file, 10 + size)
    return version, frames, 10 + size


def verify_id3_frames(original, updated, changed):
    # Only the frames the user explicitly changes may differ.
    original = Counter({frame: count for frame, count in original.items() if frame[0] not in changed})
    updated = Counter({frame: count for frame, count in updated.items() if frame[0] not in changed})
    differences = (original - updated) + (updated - original)
    if differences:
        names = ", ".join(sorted({frame[0] for frame in differences}))
        raise ValueError(f"Could not preserve all original ID3 metadata ({names}). Original kept.")


def read_id3_frame_bytes(path, version, offset):
    """Read raw frames after id3_frames has checked their structure."""
    if version is None:
        return []
    frames = []
    with Path(path).open("rb") as file:
        file.seek(10)
        while file.tell() < offset:
            header = file.read(10)
            if not header or header[0] == 0:
                break
            length = id3_size(header[4:8]) if version == 4 else int.from_bytes(header[4:8], "big")
            frames.append((header[:4].decode("ascii"), header + file.read(length)))
    return frames


def merge_id3_tags(path, staged, original_version, original_offset, changed,
                   cover_position=None, cover_count=0):
    """Keep original frames verbatim and use the muxer's explicitly edited frames."""
    version, _, offset = id3_frames(staged)
    if original_version is not None and version != original_version:
        raise ValueError("The ID3 tag version changed during editing. Original kept.")
    original = read_id3_frame_bytes(path, original_version, original_offset)
    updated = read_id3_frame_bytes(staged, version, offset)
    # Keep every unrelated picture frame byte-for-byte, including its type,
    # description and image data. The muxer only supplies the replacement.
    if "APIC" in changed:
        images = [raw for name, raw in updated if name == "APIC"]
        if len(images) != 1 or sum(name == "APIC" for name, _ in original) != cover_count:
            raise ValueError("Could not identify the artwork to replace. Original kept.")
        positions = [index for index, (name, _) in enumerate(original) if name == "APIC"]
        front_position = None
        for index, position in enumerate(positions):
            payload = original[position][1][10:]
            mime_end = payload.find(b"\0", 1)
            if mime_end < 0 or mime_end + 1 >= len(payload):
                raise ValueError("Invalid artwork frame. Original kept.")
            if payload[mime_end + 1] == 3:  # ID3 front cover
                front_position = index
                break
        if cover_position != front_position:
            raise ValueError("Could not identify the artwork to replace. Original kept.")
        if cover_position is None:
            original.append(("APIC", images[0]))
        else:
            original[positions[cover_position]] = ("APIC", images[0])
    metadata_changes = changed - {"APIC"}
    frames = [raw for name, raw in original if name not in metadata_changes]
    frames.extend(raw for name, raw in updated if name in metadata_changes)
    size = sum(map(len, frames))
    if size >= 1 << 28:
        raise ValueError("The updated ID3 tag is too large. Original kept.")
    header = b"ID3" + bytes((original_version or version or 3, 0, 0))
    header += bytes((size >> shift) & 127 for shift in (21, 14, 7, 0))
    with Path(staged).open("wb") as output:
        output.write(header)
        for frame in frames:
            output.write(frame)
    return 10 + size


@contextmanager
def protect_original_writes(path, *, allow_replace=True, repair_acl=False):
    """Deny ordinary writes and serialize edits to the selected file."""
    if os.name != "nt":
        import fcntl

        with Path(path).open("rb") as original:
            fcntl.flock(original.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield original
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class Overlapped(ctypes.Structure):
        _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t),
                    ("offset", wintypes.DWORD), ("offset_high", wintypes.DWORD),
                    ("event", wintypes.HANDLE)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
    kernel.LockFileEx.restype = wintypes.BOOL
    # ReplaceFileW requires share-delete. Its backup captures the actual
    # displaced file, so a concurrent rename cannot silently discard it.
    # Repairing an ACL requires WRITE_DAC and denies sharing for deletion.
    access = 0x80000000 | (0x40000 if repair_acl else 0)
    sharing = 0x1 | 0x4 if allow_replace else 0x1
    handle = kernel.CreateFileW(str(path), access, sharing, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    with os.fdopen(fd, "rb") as original:
        # Lock a byte beyond the file to coordinate other app instances.
        lock = Overlapped(offset=0xfffffffe, offset_high=0x7fffffff)
        if not kernel.LockFileEx(handle, 0x1 | 0x2, 0, 1, 0, ctypes.byref(lock)):
            raise ctypes.WinError(ctypes.get_last_error())
        yield original


def windows_replace_file(staged, path, backup):
    """Replace a name with native metadata merging and a persistent backup."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.ReplaceFileW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                    wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID]
    kernel.ReplaceFileW.restype = wintypes.BOOL
    # Zero flags: fail if Windows cannot merge attributes or ACLs.
    if not kernel.ReplaceFileW(str(path.absolute()), str(staged.absolute()),
                               str(backup.absolute()), 0, None, None):
        raise ctypes.WinError(ctypes.get_last_error())


def windows_file_metadata(path):
    """Fingerprint named data streams, permissions, attributes and creation time."""
    import ctypes
    from ctypes import wintypes

    class StreamData(ctypes.Structure):
        _fields_ = [("size", ctypes.c_longlong), ("name", wintypes.WCHAR * 296)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.FindFirstStreamW.argtypes = [wintypes.LPCWSTR, ctypes.c_int,
                                        ctypes.POINTER(StreamData), wintypes.DWORD]
    kernel.FindFirstStreamW.restype = wintypes.HANDLE
    kernel.FindNextStreamW.argtypes = [wintypes.HANDLE, ctypes.POINTER(StreamData)]
    kernel.FindNextStreamW.restype = wintypes.BOOL
    kernel.FindClose.argtypes = [wintypes.HANDLE]
    data = StreamData()
    handle = kernel.FindFirstStreamW(str(path), 0, ctypes.byref(data), 0)
    streams = {}
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error != 38:  # ERROR_HANDLE_EOF
            raise ctypes.WinError(error)
    else:
        try:
            while True:
                if data.name != "::$DATA":
                    streams[data.name] = file_digest(str(path) + data.name)
                if not kernel.FindNextStreamW(handle, ctypes.byref(data)):
                    error = ctypes.get_last_error()
                    if error != 38:
                        raise ctypes.WinError(error)
                    break
        finally:
            kernel.FindClose(handle)

    security = ctypes.WinDLL("advapi32", use_last_error=True)
    security.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID,
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    security.GetFileSecurityW.restype = wintypes.BOOL
    required = wintypes.DWORD()
    # Owner, group and discretionary access control list.
    security.GetFileSecurityW(str(path), 0x7, None, 0, ctypes.byref(required))
    if not required.value:
        raise ctypes.WinError(ctypes.get_last_error())
    descriptor = ctypes.create_string_buffer(required.value)
    if not security.GetFileSecurityW(str(path), 0x7, descriptor, required.value,
                                      ctypes.byref(required)):
        raise ctypes.WinError(ctypes.get_last_error())
    stat = path.stat()
    # Archive is normally set when a file changes. Creation time must survive.
    attributes = stat.st_file_attributes & ~(0x20 | 0x80)
    birthtime = getattr(stat, "st_birthtime_ns", stat.st_ctime_ns)
    return attributes, birthtime, descriptor.raw, streams


def restore_windows_dacl(original, descriptor):
    """Restore inheritance flags on the verified handle only."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    security = ctypes.WinDLL("advapi32", use_last_error=True)
    security.SetKernelObjectSecurity.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID]
    security.SetKernelObjectSecurity.restype = wintypes.BOOL
    if not security.SetKernelObjectSecurity(msvcrt.get_osfhandle(original.fileno()),
                                            0x4, ctypes.create_string_buffer(descriptor)):
        raise ctypes.WinError(ctypes.get_last_error())


def locked_file_matches(original, signature, digest):
    def signature_matches():
        stat = os.fstat(original.fileno())
        return (stat.st_mtime_ns, stat.st_size, stat.st_ino) == signature

    if not signature_matches():
        return False
    original.seek(0)
    actual = hashlib.sha256()
    for chunk in iter(lambda: original.read(1024 * 1024), b""):
        actual.update(chunk)
    return actual.digest() == digest and signature_matches()


def finish_windows_publication(path, source_signature, digest, metadata, backup, *, keep_backup=False):
    """Commit a save or restoration while denying writes and pathname replacement."""
    # Only request WRITE_DAC if native replacement changed the descriptor.
    # Revalidate the file after reopening with the additional permission.
    for repair in (False, True):
        with protect_original_writes(path, allow_replace=False, repair_acl=repair) as current:
            # Merging alternate streams can change the modification time.
            signature = file_signature(path)
            if signature[1:] != source_signature[1:] or not locked_file_matches(current, signature, digest):
                raise RuntimeError(f"The destination changed during replacement. "
                                   f"The recovery file is at:\n{backup}")
            actual = windows_file_metadata(path)
            if actual[2] != metadata[2]:
                if not repair:
                    continue
                restore_windows_dacl(current, metadata[2])
                actual = windows_file_metadata(path)
            if actual != metadata:
                raise RuntimeError(f"The replacement could not be verified to preserve filesystem "
                                   f"metadata. The displaced file is at:\n{backup}")
            if not keep_backup:
                backup.unlink()
            return signature


def restore_missing_destination(path, backup):
    if backup.exists() and not path.exists():
        try:
            publish_new_file(backup, path)
        except OSError:
            # A competing file or sharing violation may prevent restoration.
            # The backup remains available for manual recovery.
            pass


def restore_windows_conflict(path, backup, staged_signature, staged_digest):
    """Restore a displaced external version, keeping any further competing edit."""
    rollback_name = ("competing-version.bak" if backup.name.casefold() == "competing-edit.bak"
                     else "competing-edit.bak")
    rollback = backup.parent / rollback_name
    displaced_signature = file_signature(backup)
    displaced_digest = file_digest(backup)
    displaced_metadata = windows_file_metadata(backup)
    with protect_original_writes(path) as current:
        if not locked_file_matches(current, staged_signature, staged_digest):
            raise RuntimeError(f"The destination changed again. The displaced file is at:\n{backup}")
        try:
            windows_replace_file(backup, path, rollback)
        except OSError as error:
            restore_missing_destination(path, backup if backup.exists() else rollback)
            raise RuntimeError(f"Restoration could not be completed. Check the recovery "
                               f"folder at:\n{backup.parent}") from error
    if (file_signature(rollback) != staged_signature or file_digest(rollback) != staged_digest):
        raise RuntimeError(f"Another file was changed during restoration. Preserve both the "
                           f"destination and the recovery file at:\n{rollback}")
    finish_windows_publication(path, displaced_signature, displaced_digest, displaced_metadata, rollback)


def replace_windows_track(staged, path, signature, digest, backup):
    staged_signature = file_signature(staged)
    staged_digest = file_digest(staged)
    with protect_original_writes(path) as original:
        if not locked_file_matches(original, signature, digest):
            raise ValueError("The original MP3 changed during editing. Original kept.")
        # Refuse before altering anything if the filesystem metadata cannot
        # be inspected. ReplaceFileW merges streams and security attributes.
        original_metadata = windows_file_metadata(path)
        try:
            windows_replace_file(staged, path, backup)
        except OSError as error:
            if backup.exists():
                restore_missing_destination(path, backup)
                if backup.exists():
                    raise RuntimeError(f"Replacement could not be completed. Preserve the "
                                       f"recovery file at:\n{backup}") from error
            raise

    # The backup is the file actually displaced by ReplaceFileW, even if
    # another application changed the destination after the final check.
    try:
        backup_matches = file_signature(backup) == signature and file_digest(backup) == digest
        backup_metadata = windows_file_metadata(backup)
        if backup_matches and backup_metadata != original_metadata:
            raise RuntimeError(f"The replacement could not be verified to preserve filesystem "
                               f"metadata. The displaced file is at:\n{backup}")
        edited_signature = finish_windows_publication(
            path, staged_signature, staged_digest, backup_metadata, backup, keep_backup=not backup_matches)
        if not backup_matches:
            restore_windows_conflict(path, backup, edited_signature, staged_digest)
            raise ValueError("The destination changed during editing. The competing file was restored.")
    except OSError as error:
        raise RuntimeError(f"Replacement verification or recovery failed. Check the recovery "
                           f"folder at:\n{backup.parent}") from error


def replace_posix_track(staged, path, signature, digest, backup):
    """Use non-overwriting publication on systems with advisory locks."""
    with protect_original_writes(path) as original:
        if not locked_file_matches(original, signature, digest):
            raise ValueError("The original MP3 changed during editing. Original kept.")
        os.rename(path, backup)
        try:
            if file_signature(backup) != signature or file_digest(backup) != digest:
                raise ValueError("The original MP3 changed during editing.")
            publish_new_file(staged, path)
        except BaseException:
            try:
                publish_new_file(backup, path)
                backup.unlink()
            except OSError as error:
                raise RuntimeError(f"Could not restore the original MP3 without overwriting "
                                   f"another file. The recoverable file is at:\n{backup}") from error
            raise
        if file_signature(backup) != signature or file_digest(backup) != digest:
            raise RuntimeError(f"The edit was saved, but the original changed during "
                               f"replacement. A recovery file is at:\n{backup}")
        backup.unlink()


def replace_protected_file(staged, path, signature, digest):
    """Keep the original recoverable until replacement has been verified."""
    recovery = Path(tempfile.mkdtemp(prefix=".spotify_recovery_", dir=path.parent))
    backup = recovery / path.with_suffix(".bak").name
    try:
        if os.name == "nt":
            replace_windows_track(staged, path, signature, digest, backup)
        else:
            replace_posix_track(staged, path, signature, digest, backup)
    finally:
        # Never remove an occupied recovery directory.
        try:
            recovery.rmdir()
        except OSError:
            pass


def preserve_audio_bytes(path, staged, original_offset, staged_offset):
    """Keep every byte after the original leading ID3 tag, including non-audio data."""
    with Path(path).open("rb") as original, Path(staged).open("r+b") as output:
        original.seek(original_offset)
        output.seek(staged_offset)
        shutil.copyfileobj(original, output, length=1024 * 1024)
        output.truncate()
    if file_digest(path, original_offset) != file_digest(staged, staged_offset):
        raise ValueError("Could not preserve the original MP3 data. Original kept.")


def track_stream_hashes(path, cover_indices):
    """Hash the encoded audio and selected cover packets without decoding."""
    maps = ["-map", "0:a:0"]
    for index in cover_indices:
        maps += ["-map", f"0:{index}"]
    output = ffmpeg(
        "-i", str(path), *maps, "-c", "copy", "-f", "streamhash",
        "-hash", "sha256", "-", timeout=60,
    ).stdout.decode("ascii")
    hashes = tuple(line.rsplit(",", 1)[-1].strip().lower()
                   for line in output.splitlines() if line and not line.startswith("#"))
    if len(hashes) != 1 + len(cover_indices) or any(
            not re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes):
        raise ValueError("Could not verify MP3 audio and artwork. Original kept.")
    return hashes


def effective_tag(value, original):
    return value.strip() if value != original and value.strip() else original


def update_track(path, artist="", title="", custom_cover=None, *,
                 expected_signature=None, expected_digest=None, status=lambda message: None):
    """Replace tags/artwork at the same path, without re-encoding audio."""
    path = Path(path)
    if path.is_symlink():
        raise ValueError("Select the original MP3 rather than a symbolic link.")
    if path.suffix.lower() != ".mp3" or not path.is_file():
        raise ValueError("The selected MP3 is no longer available.")
    signature = file_signature(path)
    if expected_signature is not None and signature != expected_signature:
        raise ValueError("The MP3 changed since you selected it. Clear and select it again.")
    with tempfile.TemporaryDirectory(prefix=".spotify_edit_", dir=path.parent) as tmp:
        folder = Path(tmp)
        # All reads used to build the edit come from one stable copy. The
        # original must still match this exact copy when we acquire the lock.
        snapshot = folder / "source.tmp"
        shutil.copyfile(path, snapshot)
        digest = file_digest(snapshot)
        if expected_digest is not None and digest != expected_digest:
            raise ValueError("The MP3 changed since you selected it. Clear and select it again.")
        if file_signature(path) != signature:
            raise ValueError("The MP3 changed while being read. Original kept.")
        original = probe_track(snapshot)
        artist = effective_tag(artist, original["artist"])
        title = effective_tag(title, original["title"])
        changed_frames = set()
        if artist != original["artist"]:
            changed_frames.add("TPE1")
        if title != original["title"]:
            changed_frames.add("TIT2")
        if custom_cover is not None:
            changed_frames.add("APIC")
        if not changed_frames:
            if (file_signature(path) != signature or file_digest(path) != digest
                    or file_signature(path) != signature):
                raise ValueError("The original MP3 changed during editing. Original kept.")
            return path
        id3_version, original_frames, original_offset = id3_frames(snapshot)
        # Avoid exposing a second playable .mp3 to Spotify's folder scanner.
        # FFmpeg writes the same MP3 format under a temporary extension;
        # only the original path becomes visible after publication.
        result = folder / "updated.tmp"
        inputs = ["-i", str(snapshot)]
        maps = ["-map", "0:a:0"]
        cover_indices = original["cover_indices"]
        cover_position = None
        if custom_cover is not None:
            if original["front_cover"] is not None:
                cover_position = cover_indices.index(original["front_cover"])
            status("Preparing custom cover…")
            jpg = folder / "cover.jpg"
            make_cover(custom_cover, jpg)
            inputs += ["-i", str(jpg)]
            maps += ["-map", "1:v:0"]
        else:
            for index in cover_indices:
                maps += ["-map", f"0:{index}"]
        art_args = []
        if custom_cover is not None or cover_indices:
            art_args = ["-c:v", "copy", "-disposition:v", "attached_pic"]
            if custom_cover is not None:
                art_args += ["-metadata:s:v:0", "title=Cover",
                             "-metadata:s:v:0", "comment=Cover (front)"]
        status("Updating tags and artwork…")
        ffmpeg(
            *inputs, *maps, "-map_metadata", "0", "-c:a", "copy",
            *art_args, "-id3v2_version", str(id3_version or 3),
            "-metadata", "artist=" + artist, "-metadata", "title=" + title,
            "-f", "mp3", str(result),
        )
        # The muxer generates the updated leading ID3 tag, but can discard
        # metadata elsewhere in the MP3. Keep the complete original body.
        updated_offset = merge_id3_tags(snapshot, result, id3_version, original_offset, changed_frames,
                                        cover_position, len(cover_indices))
        preserve_audio_bytes(snapshot, result, original_offset, updated_offset)
        _, updated_frames, _ = id3_frames(result)
        verify_id3_frames(original_frames, updated_frames, changed_frames)
        # Validate the new file before replacing the original. The temporary
        # directory is beside the MP3 so replacement is on the same volume.
        updated = probe_track(result)
        expected_covers = len(cover_indices) + int(custom_cover is not None and cover_position is None)
        if (updated["artist"] != artist or updated["title"] != title
                or (custom_cover is not None and updated["front_cover"] is None)
                or len(updated["cover_indices"]) != expected_covers):
            raise ValueError("The updated tags or artwork could not be verified. Original kept.")
        original_tags = {key: value for key, value in original["tags"].items()
                         if key not in ("artist", "title")}
        updated_tags = {key: value for key, value in updated["tags"].items()
                        if key not in ("artist", "title")}
        if original_tags != updated_tags:
            raise ValueError("Could not preserve all original metadata. Original kept.")
        expected_hashes = list(track_stream_hashes(snapshot, cover_indices))
        if custom_cover is not None:
            replacement_hash = hashlib.sha256(jpg.read_bytes()).hexdigest()
            if cover_position is None:
                expected_hashes.append(replacement_hash)
            else:
                expected_hashes[1 + cover_position] = replacement_hash
        if track_stream_hashes(result, updated["cover_indices"]) != tuple(expected_hashes):
            raise ValueError("The updated audio or artwork differs from what was expected. Original kept.")
        status("Replacing original MP3…")
        check_cancelled()
        # Full-file verification catches even timestamp-preserving writes;
        # check the file signature again after reading and before replacement.
        try:
            replace_protected_file(result, path, signature, digest)
        except OSError as error:
            raise OSError("Could not replace the MP3. Close any player using it and retry. "
                          "The original file has been kept.") from error
    return path


def cli_main():
    missing = False
    for exe, package in (("yt-dlp", "yt-dlp.yt-dlp"), ("ffmpeg", "Gyan.FFmpeg"),
                         ("ffprobe", "Gyan.FFmpeg")):
        if not shutil.which(exe):
            print(f"Missing {exe}. Install with: winget install --id {package} -e")
            missing = True
    if missing:
        print("Open a new terminal after installation.")
        return
    if not shutil.which("deno"):
        print("For YouTube JavaScript support, you may need: winget install --id DenoLand.Deno -e")
    print("Spotify MP3 Downloader")
    print("Use for downloads you have permission to make.")
    dest = choose_output_folder()
    for backup in recovery_files(dest):
        print(f"Interrupted or conflicting save recovery file: {backup}")
    while True:
        link = input("\nYouTube URL (Enter to quit): ").strip()
        if not link:
            break
        try:
            video_id(link)
            artist = input("Artist(s) [Enter for automatic]: ").strip()
            title = input("Song title [Enter for automatic]: ").strip()
            cover = choose_cover()
            mp3 = save(link, dest, cover, status=print,
                       artist_override=artist, title_override=title)
            print(f"\nMP3: {mp3}")
        except (OSError, ValueError, KeyError, sp.SubprocessError) as error:
            print(f"Could not finish: {describe_error(error)}")


def folder_tracks(folder):
    """List MP3s present in the selected folder, newest first."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    entries = []
    for path in folder.iterdir():
        if path.suffix.lower() != ".mp3" or not path.is_file():
            continue
        try:
            stat = path.stat()
            entries.append((path, stat.st_mtime, stat.st_size))
        except OSError:
            continue
    return sorted(entries, key=lambda entry: entry[1], reverse=True)


def recovery_files(folder):
    """Find backups from interrupted or conflicting edits without restoring over a track."""
    return sorted(path for directory in Path(folder).glob(".spotify_recovery_*")
                  if directory.is_dir() and not directory.is_symlink()
                  for path in directory.glob("*.bak") if path.is_file())


def open_path(path):
    path = str(path)
    if os.name == "nt":
        os.startfile(path)
    elif sys.platform == "darwin":
        sp.Popen(["open", path])
    else:
        sp.Popen(["xdg-open", path])


class AudioPlayer:
    """Own one FFplay process and its reported audio clock."""

    def __init__(self):
        self.path = None
        self.label = ""
        self.duration = self.start_time = self.position = 0.0
        self.error = ""
        self.process = None
        self.reader = None
        self.samples = queue.Queue(maxsize=1)
        self.clock = None
        self.diagnostic = ""
        self.started = 0.0

    def load(self, path, label, timing):
        self.clear()
        self.path = Path(path)
        self.label = label
        if not shutil.which("ffplay"):
            self.error = "FFplay is unavailable. Install the full FFmpeg tool suite."
        elif timing is None:
            self.error = "Could not read audio duration."
        else:
            self.duration, self.start_time = timing

    def clear(self):
        self.stop()
        self.path = None
        self.label = ""
        self.duration = self.start_time = 0.0
        self.error = ""

    def _read_clock(self, stream):
        clock = None
        diagnostic = ""
        with stream:
            for line in stream:
                # FFplay reports its actual master audio clock in seconds.
                match = re.match(r"\s*(-?\d+(?:\.\d+)?)\s+M-A:", line)
                if match:
                    clock = float(match.group(1))
                elif "fd=" not in line and line.strip("\x1b[2K\r\n "):
                    diagnostic = line.strip()[:400]
                else:
                    continue
                # Keep only the latest sample even if the GUI is briefly blocked.
                try:
                    self.samples.get_nowait()
                except queue.Empty:
                    pass
                self.samples.put_nowait((clock, diagnostic))

    def _update_position(self):
        try:
            self.clock, self.diagnostic = self.samples.get_nowait()
        except queue.Empty:
            pass
        if self.clock is not None:
            self.position = min(self.duration, max(self.position, self.clock - self.start_time))

    def play(self):
        if self.process is not None or self.path is None or not self.duration:
            return
        if self.position >= self.duration:
            self.position = 0.0
        self.error = ""
        self.clock = None
        self.diagnostic = ""
        command = ["ffplay", "-hide_banner", "-loglevel", "warning", "-stats",
                   "-nodisp", "-autoexit", "-vn", "-sn", "-protocol_whitelist", "file",
                   "-ss", f"{self.position:.3f}", "-i", str(self.path)]
        try:
            self.process = sp.Popen(
                command, stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.PIPE,
                text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(sp, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except OSError as error:
            self.error = f"Could not start FFplay: {error}"
            return
        self.reader = threading.Thread(target=self._read_clock, args=(self.process.stderr,), daemon=True)
        self.reader.start()
        self.started = time.monotonic()

    def _reap(self):
        self.process.wait()
        self.reader.join()
        self._update_position()
        self.process = self.reader = None

    def poll(self):
        if self.process is None:
            return
        self._update_position()
        result = self.process.poll()
        if result is None:
            if self.clock is None and time.monotonic() - self.started > 10:
                self.pause()
                self.error = "Playback did not start. Check the audio output device."
            return
        self._reap()
        if result != 0 or self.clock is None or self.position < self.duration - 1.0:
            self.error = "Playback failed. Check the audio file and output device."
            if self.diagnostic:
                self.error += " " + self.diagnostic
        else:
            self.position = self.duration

    def pause(self):
        if self.process is not None:
            self.process.kill()
            self._reap()

    def stop(self):
        self.pause()
        self.position = 0.0

    def seek(self, position):
        playing = self.process is not None
        self.pause()
        self.position = min(self.duration, max(0.0, position))
        if playing and self.position < self.duration:
            self.play()


def playback_time(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes}:{seconds:02d}"


@dataclass(frozen=True)
class SelectedTrack:
    path: Path
    signature: tuple
    digest: bytes
    info: dict


class SpotifyMP3App:
    """Desktop frontend. The worker never updates Tkinter from its own thread."""

    THUMBNAIL = "YouTube thumbnail"
    CUSTOM = "Custom picture"
    KEEP = "Keep current cover"

    def __init__(self, root, config_file=None):
        import tkinter as tk
        from tkinter import ttk, filedialog, messagebox

        self.root = root
        self.tk = tk
        self.ttk = ttk
        self.dialog = filedialog
        self.messagebox = messagebox
        self.config_file = Path(config_file) if config_file else settings_path()
        self.folder = load_output_folder(self.config_file)
        self.messages = queue.Queue()
        self.busy = False
        self.operation = None
        self.cancel_event = None
        self.closing = False
        self.video_preview = None
        self.pending_cleanup = []
        self.preview_image = None
        self.custom_cover = None
        self.cover_directory = Path.home()
        self.controls = []
        self.tracks = {}
        self.track_dates = {}
        self.track_labels = {}
        self.sort_column = "modified"
        self.sort_descending = True
        self.selected_track = None
        self.undo_edits = []
        self.redo_edits = []
        self.editor_snapshot = None
        self.restoring_edit = False
        self.tag_cache = {}
        self.scan_generation = 0
        self.refreshing = False
        self.pending_recoveries = []
        self.reported_recoveries = set()
        self.player = AudioPlayer()
        self.player_dragging = False

        self.url_var = tk.StringVar()
        self.artist_var = tk.StringVar()
        self.title_var = tk.StringVar()
        self.folder_var = tk.StringVar(value=str(self.folder))
        self._last_cover_mode = self.THUMBNAIL
        self.cover_mode = tk.StringVar(value=self._last_cover_mode)
        self.cover_mode.trace_add("write", self._remember_cover_mode)
        self.status_var = tk.StringVar(value="Paste a YouTube link to get started.")
        self.count_var = tk.StringVar(value="0 tracks")
        self.cover_name = tk.StringVar()
        self.edit_state = tk.StringVar()

        self._style()
        self._build()
        self.artist_var.trace_add("write", self._sync_save_button)
        self.title_var.trace_add("write", self._sync_save_button)
        self.url_var.trace_add("write", self._url_changed)
        self._sync_mode()
        self._cover_changed()
        self.refresh_tracks()
        self.url_entry.focus_set()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(80, self._poll_messages)
        root.after(100, self._poll_player)

    @property
    def editing_path(self):
        return self.selected_track.path if self.selected_track else None

    def _fit_minimum(self):
        # Reserve the actual requested height of the five-row track list,
        # even at higher system font scaling.
        width = max(700, self.panel.winfo_reqwidth())
        height = self.panel.winfo_reqheight()
        self.root.minsize(width, height)

    def _style(self):
        root = self.root
        root.title("Spotify MP3")
        root.minsize(700, 1)

        self.bg = "#f7f7f5"
        self.ink = "#272b29"
        self.muted = "#737a76"
        self.line = "#dedfdb"
        self.accent = "#245c4a"
        self.accent_hover = "#1b4b3c"
        root.configure(background=self.bg)
        self.app_icon = self._music_icon()
        root.iconphoto(True, self.app_icon, self.app_icon.subsample(2))

        from tkinter import font as tkfont
        family = "Segoe UI" if os.name == "nt" else tkfont.nametofont("TkDefaultFont").actual("family")
        self.font = family
        style = self.ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=(family, 10), background=self.bg, foreground=self.ink)
        style.configure("TFrame", background=self.bg)
        style.configure("TLabel", background=self.bg, foreground=self.ink)
        style.configure("Section.TLabel", font=(family, 11, "bold"))
        style.configure("Subtle.TLabel", foreground=self.muted, font=(family, 9))
        style.configure("Field.TLabel", foreground=self.ink, font=(family, 10))
        style.configure("Warning.TLabel", background="#fff1d9", foreground="#795016",
                        font=(family, 9), padding=(9, 5))
        style.configure("TButton", padding=(9, 5), background="#ffffff",
                        foreground=self.ink, borderwidth=1, bordercolor=self.line,
                        lightcolor="#ffffff", darkcolor=self.line, relief="flat")
        style.map("TButton",
                  background=[("disabled", "#f0f0ed"), ("active", "#eaece8")],
                  foreground=[("disabled", "#a0a49f")])
        style.configure("Primary.TButton", font=(family, 10, "bold"),
                        padding=(16, 7), background=self.accent, foreground="#ffffff",
                        bordercolor=self.accent, lightcolor=self.accent, darkcolor=self.accent)
        style.map("Primary.TButton",
                  background=[("disabled", "#b8c2bc"), ("active", self.accent_hover)],
                  foreground=[("disabled", "#ffffff"), ("active", "#ffffff")])
        style.configure("UrlIcon.TButton", padding=(4, 3), background="#ffffff",
                        borderwidth=0, bordercolor="#ffffff", lightcolor="#ffffff",
                        darkcolor="#ffffff", relief="flat")
        style.map("UrlIcon.TButton", background=[("disabled", "#ffffff"),
                                                   ("active", "#e9eeeb")])
        style.configure("PlayerIcon.TButton", padding=(4, 2), borderwidth=0,
                        background=self.bg, lightcolor=self.bg, darkcolor=self.bg)
        style.map("PlayerIcon.TButton", background=[("disabled", self.bg),
                                                      ("active", "#e9eeeb")])
        style.configure("CoverClose.TButton", padding=5, background="#303633",
                        borderwidth=0, bordercolor="#303633", lightcolor="#303633",
                        darkcolor="#303633", relief="flat")
        style.map("CoverClose.TButton",
                  background=[("pressed", "#923b36"), ("active", "#b84b45")],
                  bordercolor=[("pressed", "#923b36"), ("active", "#b84b45")],
                  lightcolor=[("pressed", "#923b36"), ("active", "#b84b45")],
                  darkcolor=[("pressed", "#923b36"), ("active", "#b84b45")])
        style.configure("TEntry", padding=(7, 5), fieldbackground="#ffffff",
                        bordercolor=self.line, lightcolor="#ffffff", darkcolor=self.line)
        style.map("TEntry", bordercolor=[("focus", self.accent)],
                  fieldbackground=[("readonly", "#ffffff"), ("disabled", "#f0f0ed")],
                  foreground=[("readonly", self.ink), ("disabled", "#929892")])
        style.configure(
            "TCombobox", padding=6, fieldbackground="#ffffff",
            background="#ffffff", bordercolor=self.line, arrowcolor=self.ink,
            foreground=self.ink, selectforeground=self.ink, selectbackground="#deebe4",
        )
        # Keep the entry's selected text readable when the Windows popdown
        # temporarily takes focus. Clam's inherited !focus selection colors
        # can otherwise make the current value appear blank.
        style.map(
            "TCombobox",
            fieldbackground=[("disabled", "#f0f0ed"), ("readonly", "#ffffff")],
            foreground=[("disabled", "#929892"), ("!disabled", self.ink)],
            selectforeground=[("disabled", "#929892"), ("!disabled", self.ink)],
            selectbackground=[("!focus", "#ffffff"), ("focus", "#deebe4")],
        )
        style.configure("TSeparator", background=self.line)
        style.configure("Treeview", background="#ffffff", fieldbackground="#ffffff",
                        foreground=self.ink, borderwidth=1, bordercolor=self.line,
                        rowheight=26, relief="flat")
        style.configure("Treeview.Heading", background="#eeefec", foreground=self.muted,
                        font=(family, 9, "bold"), padding=(8, 5), relief="solid",
                        borderwidth=1, bordercolor=self.line, lightcolor=self.line,
                        darkcolor=self.line)
        style.map("Treeview", background=[("selected", "#deebe4")],
                  foreground=[("selected", "#204735")])
        style.configure("Horizontal.TProgressbar", thickness=3, background=self.accent,
                        troughcolor="#e3e7e1", borderwidth=0, lightcolor=self.accent,
                        darkcolor=self.accent)

    def _music_icon(self):
        img = self.tk.PhotoImage(width=32, height=32)
        for rect in ((4, 1, 28, 31), (1, 4, 31, 28), (2, 2, 30, 30)):
            img.put(self.accent, to=rect)
        # Musical note with a right arrow, indicating conversion to audio.
        for rect in ((12, 6, 15, 21), (12, 6, 21, 9), (19, 8, 21, 13),
                     (7, 18, 13, 24), (6, 20, 14, 23),
                     (17, 21, 26, 23), (23, 18, 25, 20),
                     (25, 20, 27, 24), (23, 24, 25, 26)):
            img.put("#ffffff", to=rect)
        return img

    def _url_icon(self, kind, color):
        """Small monochrome symbols that look consistent without an icon font."""
        if kind in ("play", "pause", "backward", "forward"):
            return self._playback_icon(kind, color)
        img = self.tk.PhotoImage(width=18, height=18)
        if kind == "clear":
            for i in range(5, 13):
                img.put(color, to=(i, i, i + 2, i + 2))
                img.put(color, to=(17 - i, i, 19 - i, i + 2))
        elif kind == "folder":
            for rect in ((2, 5, 8, 7), (2, 7, 16, 8), (2, 8, 3, 15),
                         (15, 8, 16, 15), (2, 14, 16, 15)):
                img.put(color, to=rect)
        elif kind == "open_folder":
            for rect in ((1, 6, 7, 8), (1, 8, 8, 9), (1, 9, 2, 16),
                         (1, 15, 15, 16), (14, 10, 15, 16),
                         (10, 2, 17, 4), (15, 2, 17, 9)):
                img.put(color, to=rect)
            for step in range(7):
                x, y = 8 + step, 10 - step
                img.put(color, to=(x, y, x + 2, y + 2))
        elif kind == "refresh":
            # Antialias the circular stroke against the icon-button background.
            rgb = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
            for y in range(18):
                for x in range(18):
                    dx, dy = x - 8.5, y - 8.5
                    angle = math.degrees(math.atan2(dy, dx))
                    if -32 < angle < 20:
                        continue
                    opacity = min(1, max(0, 1.35 - abs(math.hypot(dx, dy) - 6)))
                    if opacity:
                        shade = "#" + "".join(f"{round(255 + (c - 255) * opacity):02x}" for c in rgb)
                        img.put(shade, to=(x, y))
            img.put(color, to=(13, 2, 15, 8))
            img.put(color, to=(9, 6, 15, 8))
        else:
            # Clipboard outline and small top clip.
            for rect in ((4, 4, 14, 5), (4, 5, 5, 15), (13, 5, 14, 15),
                         (4, 14, 14, 15), (7, 2, 11, 6), (6, 7, 12, 8),
                         (6, 10, 12, 11)):
                img.put(color, to=rect)
        return img

    def _playback_icon(self, kind, color):
        img = self.tk.PhotoImage(width=24, height=24)
        if kind == "play":
            for x in range(7, 19):
                extent = (19 - x) * 0.65
                img.put(color, to=(x, round(12 - extent), x + 1, round(12 + extent)))
        elif kind == "pause":
            for rect in ((6, 5, 10, 19), (14, 5, 18, 19)):
                img.put(color, to=rect)
        else:
            # Mirror the curved transport arrow, leaving the seconds readable.
            backward = kind == "backward"
            for y in range(24):
                for x in range(24):
                    dx, dy = x - 11.5, y - 12.5
                    angle = math.degrees(math.atan2(dy, dx))
                    stroke = 8.2 <= math.hypot(dx, dy) <= 10.0 and not (-95 < angle < -27)
                    arrow = 15 <= x <= 20 and abs(y - 4) <= (20 - x) * 0.8
                    if stroke or arrow:
                        target_x = 23 - x if backward else x
                        img.put(color, to=(target_x, y, target_x + 1, y + 1))
            for rect in ((7, 10, 9, 11), (8, 10, 10, 17), (7, 16, 11, 17),
                         (12, 10, 16, 11), (12, 11, 13, 16),
                         (15, 11, 16, 16), (12, 16, 16, 17)):
                img.put(color, to=rect)
        return img

    def _icon_button(self, parent, kind, label, command):
        button = self.ttk.Button(
            parent, text=label, style="UrlIcon.TButton", command=command)
        button.icons = (self._url_icon(kind, self.ink), self._url_icon(kind, "#a7ada8"))
        button.configure(image=(button.icons[0], "disabled", button.icons[1]))
        self._tooltip(button, lambda: button.cget("text"))
        return button

    def _tooltip(self, widget, text):
        state = {"job": None, "window": None}

        def hide(_event=None):
            if state["job"] is not None:
                self.root.after_cancel(state["job"])
                state["job"] = None
            if state["window"] is not None:
                state["window"].destroy()
                state["window"] = None

        def show():
            state["job"] = None
            tip = self.tk.Toplevel(self.root)
            tip.overrideredirect(True)
            tip.geometry(f"+{widget.winfo_rootx()}+{widget.winfo_rooty() + widget.winfo_height() + 4}")
            label = text() if callable(text) else text
            self.ttk.Label(tip, text=label, padding=(6, 4), relief="solid", wraplength=360).pack()
            state["window"] = tip

        def enter(_event=None):
            hide()
            state["job"] = self.root.after(500, show)

        widget.bind("<Enter>", enter, add="+")
        widget.bind("<Leave>", hide, add="+")
        widget.bind("<ButtonPress>", hide, add="+")

    def paste_url(self):
        if self.busy or self.editing_path is not None:
            return
        try:
            self.url_var.set(self.root.clipboard_get().strip())
            self.url_entry.focus_set()
        except self.tk.TclError:
            self.status_var.set("Clipboard does not contain a link.")

    def _build(self):
        root = self.root
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)

        panel = self.panel = self.ttk.Frame(root, padding=(20, 14, 20, 14))
        panel.grid(row=0, column=0, sticky="nsew")
        panel.columnconfigure(0, weight=1, minsize=660)
        panel.rowconfigure(9, weight=1)

        self._build_link(panel)
        self._build_editor(panel)
        self._build_actions(panel)
        self._build_library(panel)

    def _build_link(self, panel):
        ttk = self.ttk

        ttk.Label(panel, text="YouTube link", style="Field.TLabel").grid(
            row=1, column=0, sticky="w", pady=(0, 5))
        url_row = ttk.Frame(panel)
        url_row.grid(row=2, column=0, sticky="ew")
        url_row.columnconfigure(0, weight=1)
        self.url_box = self.tk.Frame(url_row, background="#ffffff", highlightthickness=1,
                                     highlightbackground=self.line, highlightcolor=self.accent)
        self.url_box.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.url_box.columnconfigure(0, weight=1)
        self.url_entry = self.tk.Entry(self.url_box, textvariable=self.url_var,
                                       font=(self.font, 10), background="#ffffff",
                                       foreground=self.ink, insertbackground=self.ink,
                                       disabledbackground="#ffffff", disabledforeground=self.muted,
                                       relief="flat", borderwidth=0, highlightthickness=0)
        self.url_entry.grid(row=0, column=0, sticky="ew", padx=(8, 2), pady=5)
        self.paste_icon = self._url_icon("paste", self.ink)
        self.clear_icon = self._url_icon("clear", self.ink)
        self.paste_icon_disabled = self._url_icon("paste", "#a7ada8")
        self.clear_icon_disabled = self._url_icon("clear", "#a7ada8")
        self.paste_link_button = ttk.Button(
            self.url_box, text="Paste link", image=(self.paste_icon, "disabled",
                                                     self.paste_icon_disabled),
            style="UrlIcon.TButton", command=self.paste_url)
        self.paste_link_button.grid(row=0, column=1, sticky="ns", padx=(0, 2))
        self.clear_button = ttk.Button(
            self.url_box, text="Clear workspace", image=(self.clear_icon, "disabled",
                                                           self.clear_icon_disabled),
            style="UrlIcon.TButton", command=self.clear_workspace)
        self.clear_button.grid(row=0, column=2, sticky="ns", padx=(0, 3))
        self._tooltip(self.paste_link_button, "Paste link")
        self._tooltip(self.clear_button, "Clear workspace")
        self.load_button = ttk.Button(url_row, text="Load details", width=12,
                                      command=self.start_preview)
        self.load_button.grid(row=0, column=1, sticky="ns")
        self.cancel_preview_button = ttk.Button(
            url_row, text="Cancel", width=12, command=self.cancel_preview)
        self.cancel_preview_button.grid(row=0, column=1, sticky="ns")
        self.cancel_preview_button.grid_remove()
        self.url_entry.bind("<Return>", lambda _: self.start_preview())

    def _build_editor(self, panel):
        from tkinter import font as tkfont

        ttk = self.ttk
        root = self.root

        metadata = self.metadata_panel = ttk.Frame(panel)
        metadata.grid(row=3, column=0, sticky="ew", pady=(8, 0))
        metadata.columnconfigure(0, weight=1, uniform="metadata")
        metadata.columnconfigure(1, weight=1, uniform="metadata")

        ttk.Label(metadata, text="Artist(s)", style="Field.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 5))
        ttk.Label(metadata, text="Song title", style="Field.TLabel").grid(
            row=0, column=1, sticky="w", padx=(8, 0), pady=(0, 5))
        self.artist_entry = ttk.Entry(metadata, textvariable=self.artist_var)
        self.artist_entry.grid(row=1, column=0, sticky="ew", padx=(0, 8))
        self.title_entry = ttk.Entry(metadata, textvariable=self.title_var)
        self.title_entry.grid(row=1, column=1, sticky="ew", padx=(8, 0))
        self.metadata_hint = ttk.Label(metadata, text="Leave either blank to use video metadata.",
                                       style="Subtle.TLabel")
        self.metadata_hint.grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(5, 0))
        root.bind("<Control-z>", self.undo_edit)
        root.bind("<Control-y>", self.redo_edit)
        for entry in (self.artist_entry, self.title_entry):
            entry.bind("<Control-z>", self.undo_edit)
            entry.bind("<Control-y>", self.redo_edit)

        form = self.song_form = ttk.Frame(panel)
        form.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        form.columnconfigure(2, weight=1)

        self.cover_label = ttk.Label(form, text="Cover", style="Field.TLabel")
        self.cover_label.grid(row=0, column=0, sticky="w", padx=(0, 16), pady=(0, 8))
        cover_row = self.cover_row = ttk.Frame(form)
        cover_row.grid(row=0, column=1, sticky="w", pady=(0, 8))
        self.cover_choice = ttk.Combobox(
            cover_row, state="readonly", textvariable=self.cover_mode,
            values=(self.THUMBNAIL, self.CUSTOM), width=18,
            exportselection=False, postcommand=self._restore_cover_choice,
        )
        self.cover_choice.grid(row=0, column=1, sticky="w", padx=(0, 6))
        self.cover_choice.bind("<<ComboboxSelected>>", self._cover_changed)
        # Run after native Tk bindings finish opening/dismissing the popup.
        # Do not override its normal selection or Escape behavior.
        for event in ("<FocusIn>", "<FocusOut>", "<Escape>"):
            self.cover_choice.bind(event, self._schedule_cover_restore, add="+")
        root.bind("<Control-p>", self.paste_cover)
        root.bind("<Control-P>", self.paste_cover)

        # Keep the artwork on the same row as its controls instead of
        # consuming a separate tall preview row.
        self.art_detail = self.tk.Frame(cover_row, background="#ffffff", highlightthickness=1,
                                        highlightbackground=self.line, width=103, height=60)
        self.art_detail.grid(row=0, column=0, rowspan=2, sticky="w", padx=(0, 8))
        self.art_detail.grid_propagate(False)
        self.art_detail.columnconfigure(0, minsize=73, weight=1)
        self.art_detail.rowconfigure(0, weight=1, uniform="art")
        self.art_detail.rowconfigure(1, weight=1, uniform="art")
        self.preview = self.tk.Label(
            self.art_detail, background="#e8eae6", foreground=self.muted,
            font=(self.font, 9), relief="flat", anchor="center",
        )
        self.preview.grid(row=0, column=0, rowspan=2, sticky="nsew")
        self.preview.bind("<ButtonRelease-1>", self.expand_cover)
        self.browse_cover_button = self._icon_button(
            self.art_detail, "folder", "Choose cover image", self.browse_cover)
        self.browse_cover_button.grid(row=0, column=1, sticky="nsew")
        self.paste_cover_button = self._icon_button(
            self.art_detail, "paste", "Paste cover image (Ctrl+P)", self.paste_cover)
        self.paste_cover_button.grid(row=1, column=1, sticky="nsew")
        cover_font = self.cover_font = tkfont.Font(root=root, family=self.font, size=9)
        cover_description = self.tk.Label(
            cover_row, textvariable=self.cover_name, font=cover_font,
            background=self.bg, foreground=self.muted, width=24, height=2,
            wraplength=cover_font.measure("0" * 24), anchor="nw", justify="left")
        cover_description.grid(row=1, column=1, sticky="w", pady=(3, 0))
        self._tooltip(cover_description, self.cover_name.get)

        player_row = self.player_row = ttk.Frame(form)
        player_row.grid(row=0, column=2, sticky="ew", padx=(12, 0), pady=(0, 8))
        player_row.columnconfigure(1, weight=1)
        transport = ttk.Frame(player_row)
        transport.grid(row=0, column=0, columnspan=3)
        self.player_back = self._icon_button(transport, "backward", "Rewind 10 seconds",
                                            lambda: self._jump_playback(-10))
        self.player_play = self._icon_button(transport, "play", "Play", self._toggle_playback)
        self.pause_icons = (self._playback_icon("pause", self.ink),
                            self._playback_icon("pause", "#a7ada8"))
        self.player_forward = self._icon_button(transport, "forward", "Fast-forward 10 seconds",
                                               lambda: self._jump_playback(10))
        self.player_buttons = (self.player_back, self.player_play, self.player_forward)
        for column, button in enumerate(self.player_buttons):
            button.configure(style="PlayerIcon.TButton")
            button.grid(row=0, column=column, padx=1)
        self.player_elapsed = ttk.Label(player_row, text="0:00", style="Subtle.TLabel", anchor="w")
        self.player_elapsed.grid(row=1, column=0, sticky="ew", padx=(0, 4))
        self.player_total = ttk.Label(player_row, text="0:00", style="Subtle.TLabel", anchor="e")
        self.player_total.grid(row=1, column=2, sticky="ew", padx=(4, 0))
        player_row.columnconfigure(0, uniform="playback_time")
        player_row.columnconfigure(2, uniform="playback_time")
        self.player_position = self.tk.DoubleVar(value=0)
        self.player_scale = ttk.Scale(player_row, from_=0, to=1, variable=self.player_position,
                                      orient="horizontal", takefocus=True, command=self._scale_changed)
        self.player_scale.grid(row=1, column=1, sticky="ew")
        self.player_scale.bind("<Button-1>", self._begin_seek)
        self.player_scale.bind("<B1-Motion>", self._drag_seek)
        self.player_scale.bind("<ButtonRelease-1>", self._end_seek)
        self.player_error = ttk.Label(player_row, style="Subtle.TLabel", wraplength=200)
        self.player_error.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(2, 0))
        self.player_error.grid_remove()
        self._tooltip(self.player_error, lambda: self.player.error)
        self._sync_player()

        ttk.Label(form, text="Save to", style="Field.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, 16))
        folder_row = ttk.Frame(form)
        folder_row.grid(row=2, column=1, columnspan=2, sticky="ew")
        folder_row.columnconfigure(0, weight=1)
        folder_box = self.tk.Frame(folder_row, background="#ffffff", highlightthickness=1,
                                   highlightbackground=self.line)
        folder_box.grid(row=0, column=0, sticky="ew")
        folder_box.columnconfigure(0, weight=1)
        self.folder_entry = self.tk.Entry(
            folder_box, textvariable=self.folder_var, state="readonly",
            font=(self.font, 10), readonlybackground="#ffffff", foreground=self.ink,
            relief="flat", borderwidth=0, highlightthickness=0)
        self.folder_entry.grid(row=0, column=0, sticky="ew", padx=(8, 2), pady=5)
        self.reset_folder_button = ttk.Button(
            folder_row, text="Default", command=self.reset_folder)
        self.reset_folder_button.grid(row=0, column=2, padx=(5, 0))

    def _build_actions(self, panel):
        ttk = self.ttk

        actions = self.actions = ttk.Frame(panel)
        actions.grid(row=5, column=0, sticky="ew", pady=(9, 0))
        actions.columnconfigure(0, weight=1)
        self.status_label = ttk.Label(
            actions, textvariable=self.status_var, style="Subtle.TLabel", wraplength=400)
        self.status_label.grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.download_button = ttk.Button(
            actions, style="Primary.TButton", text="Create MP3", width=13, command=self.start_download)
        self.download_button.grid(row=0, column=1, sticky="e")
        self.edit_state_label = ttk.Label(
            actions, style="Subtle.TLabel", textvariable=self.edit_state,
        )
        self.edit_state_label.grid(row=0, column=1, sticky="e", padx=(0, 8))
        self.download_button.grid_configure(column=2)
        self.edit_state_label.grid_remove()
        self.progress = ttk.Progressbar(panel, mode="indeterminate")
        self.progress.grid(row=6, column=0, sticky="ew", pady=(7, 0))
        self.progress.grid_remove()

    def _build_library(self, panel):
        from tkinter import font as tkfont

        ttk = self.ttk
        root = self.root

        ttk.Separator(panel, orient="horizontal").grid(
            row=7, column=0, sticky="ew", pady=(10, 8))

        list_header = ttk.Frame(panel)
        list_header.grid(row=8, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(list_header, text="Local Tracks", style="Section.TLabel").pack(side="left")
        ttk.Label(list_header, textvariable=self.count_var, style="Subtle.TLabel").pack(
            side="left", padx=(8, 0))
        self.refresh_button = self._icon_button(list_header, "refresh", "Refresh tracks", self.refresh_tracks)
        self.open_folder_button = self._icon_button(
            list_header, "open_folder", "Open current folder", self.open_folder)
        self.open_folder_button.pack(side="right")
        self.choose_library_button = self._icon_button(
            list_header, "folder", "Choose folder", self.browse_folder)
        self.choose_library_button.pack(side="right", padx=(0, 4))
        self.refresh_button.pack(side="right", padx=(0, 6))

        listing = ttk.Frame(panel)
        listing.grid(row=9, column=0, sticky="nsew")
        listing.columnconfigure(0, weight=1)
        listing.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(
            listing, columns=("track", "modified"), show="headings", selectmode="browse",
            height=5,
        )
        self.tree.heading("track", text="Track", command=lambda: self.sort_tracks("track"))
        self.tree.column("track", width=430, minwidth=190, stretch=True)
        self.tree.heading("modified", text="Last Modified ▼", command=lambda: self.sort_tracks("modified"))
        heading_font = tkfont.Font(root=root, font=ttk.Style(root).lookup("Treeview.Heading", "font"))
        date_width = max(145, heading_font.measure("Last Modified ▼") + 24)
        self.tree.column("modified", width=date_width, minwidth=date_width, stretch=False)
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.track_divider = self.tk.Frame(self.tree, background=self.line, borderwidth=0)
        self.tree.bind("<Configure>", self._position_track_divider, add="+")
        for event in ("<B1-Motion>", "<ButtonRelease-1>"):
            self.tree.bind(event, lambda _: root.after_idle(self._position_track_divider), add="+")
        scrollbar = ttk.Scrollbar(listing, orient="vertical", command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.bind("<<TreeviewSelect>>", self.select_track)
        self.tree.bind("<Button-1>", self._click_track)
        self.tree.bind("<KeyPress>", self._guard_tree_input)
        self.tree.bind("<Escape>", lambda _: self.clear_workspace())
        self.tree.bind("<Double-1>", self.open_track)
        self.tree.bind("<Return>", self.open_track)
        self.controls = [
            self.url_entry, self.paste_link_button, self.load_button, self.artist_entry, self.title_entry,
            self.cover_choice,
            self.browse_cover_button, self.paste_cover_button,
            self.reset_folder_button, self.download_button, self.clear_button,
            self.refresh_button, self.choose_library_button, self.open_folder_button,
        ]

    def _sync_player(self):
        player = self.player
        available = bool(player.duration) and not self.busy
        for widget in (*self.player_buttons, self.player_scale):
            widget.configure(state="normal" if available else "disabled")
        playing = player.process is not None
        icons = self.pause_icons if playing else self.player_play.icons
        self.player_play.configure(text="Pause" if playing else "Play",
                                   image=(icons[0], "disabled", icons[1]))
        error_text = player.error if len(player.error) <= 100 else player.error[:99] + "…"
        if self.player_error.cget("text") != error_text:
            self.player_error.configure(text=error_text)
            if error_text:
                self.player_error.grid()
            else:
                self.player_error.grid_remove()
            self.root.after(15, self._fit_minimum)
        limit = max(1e-6, player.duration)
        if float(self.player_scale.cget("to")) != limit:
            self.player_scale.configure(to=limit)
        if not self.player_dragging:
            self.player_position.set(player.position)
        self.player_elapsed.configure(text=playback_time(self.player_position.get()))
        self.player_total.configure(text=playback_time(player.duration))

    def _poll_player(self):
        if self.closing:
            return
        self.player.poll()
        self._sync_player()
        self.root.after(100, self._poll_player)

    def _load_player(self, path, label, timing):
        self.player_dragging = False
        self.player.load(path, label, timing)
        self._sync_player()

    def _clear_player(self):
        self.player_dragging = False
        self.player.clear()
        self._sync_player()

    def _toggle_playback(self):
        if self.busy:
            return
        if self.player.process is None:
            self.player.play()
        else:
            self.player.pause()
        self._sync_player()

    def _jump_playback(self, seconds):
        if not self.busy:
            self.player.poll()
            self.player.seek(self.player.position + seconds)
            self._sync_player()

    def _scale_changed(self, value):
        if not self.busy and not self.player_dragging:
            self.player.seek(float(value))
            self._sync_player()

    def _begin_seek(self, event):
        if not self.busy and self.player.duration:
            self.player_scale.focus_set()
            self.player_dragging = True
            self._drag_seek(event)
        return "break"

    def _drag_seek(self, event):
        if self.player_dragging:
            self.player_position.set(self.player_scale.get(event.x, event.y))
            self._sync_player()
        return "break"

    def _end_seek(self, event):
        if self.player_dragging:
            self._drag_seek(event)
            self.player_dragging = False
            self.player.seek(self.player_position.get())
            self._sync_player()
        return "break"

    def _current_video_key(self):
        try:
            return video_id(self.url_var.get())
        except ValueError:
            return None

    def _url_changed(self, *_args):
        if self.editing_path is not None:
            return
        current_key = self._current_video_key()
        if self.video_preview is not None and self.video_preview["key"] != current_key:
            # A different video must never inherit the old song's tags or art.
            self._discard_prepared()
            self.artist_var.set("")
            self.title_var.set("")
            self.custom_cover = None
            self._set_cover_modes(self.THUMBNAIL)
            self._reset_edit_history()
            self.status_var.set("Load details for the new link.")
        self._sync_mode()

    def start_preview(self):
        if self.busy or self.editing_path is not None:
            return
        url = self.url_var.get().strip()
        try:
            key = video_id(url)
            if self.video_preview is not None and self.video_preview["key"] == key:
                return
            missing = dependency_commands()
            if missing:
                raise RuntimeError(
                    "Install the missing tools in PowerShell, then reopen the app:\n\n"
                    + "\n".join(missing))
        except (RuntimeError, ValueError, OSError) as error:
            self.messagebox.showerror("Could not load details", str(error), parent=self.root)
            return
        self.operation = "preview"
        self.cancel_event = None
        self._clear_player()
        self.status_var.set("Loading video details…")
        self._set_busy(True)
        self._start_worker(self._preview_worker, url)

    def cancel_preview(self):
        if self.busy and self.operation == "preview" and not self.closing:
            self.cancel_event.set()
            self.cancel_preview_button.configure(state="disabled")
            self.status_var.set("Cancelling…")

    def _preview_worker(self, url):
        try:
            details = load_video_details(
                url, status=lambda msg: self.messages.put(("status", msg)),
                retain_temp=lambda temp: self.messages.put(("retained_temp", temp)))
            details["playback"] = inspect_playback(details["audio"])
            self.messages.put(("preview_complete", details))
        except OperationCancelled:
            self.messages.put(("preview_cancelled", None))
        except Exception as error:
            self.messages.put(("error", describe_error(error)))

    def browse_cover(self):
        if self.busy or not (self.editing_path is not None or self.video_preview is not None):
            return
        selected = self.dialog.askopenfilename(
            parent=self.root, title="Choose cover artwork",
            initialdir=str(self.cover_directory),
            filetypes=[
                ("Images", "*.jpg *.jpeg *.png *.webp *.bmp *.gif *.tif *.tiff *.avif"),
                ("All files", "*.*"),
            ],
        )
        if selected:
            path = Path(selected).resolve()
            self.cover_directory = path.parent
            self._start_cover_worker(path, path.name)

    def paste_cover(self, _event=None):
        if self.busy or not (self.editing_path is not None or self.video_preview is not None):
            return "break"
        self._start_cover_worker(None, "Pasted image  ·  Ctrl+P to replace")
        return "break"

    def _start_cover_worker(self, source, label):
        self.operation = "cover"
        self.status_var.set("Preparing cover…")
        self._set_busy(True)
        self._start_worker(self._cover_worker, source, label)

    def _cover_worker(self, source, label):
        try:
            if source is None:
                source, _ = grab_clipboard_cover()
            self.messages.put(("cover_complete", prepare_custom_cover(source, label)))
        except Exception as error:
            self.messages.put(("error", describe_error(error)))

    def _custom_cover_source(self):
        if self.custom_cover is None:
            raise ValueError("Choose or paste your custom cover image first.")
        return self.custom_cover

    def _cover_modes(self):
        return (self.KEEP, self.CUSTOM) if getattr(self, "editing_path", None) else (self.THUMBNAIL, self.CUSTOM)

    def _remember_cover_mode(self, *_args):
        """Retain the last real choice, ignoring transient empty values."""
        value = self.cover_mode.get()
        if value in self._cover_modes():
            self._last_cover_mode = value
        elif value != self._last_cover_mode:
            self.cover_mode.set(self._last_cover_mode)

    def _restore_cover_choice(self):
        """Synchronize the displayed value after a dropdown is dismissed."""
        self._remember_cover_mode()
        mode = self._last_cover_mode
        if self.cover_choice.get() != mode:
            self.cover_choice.set(mode)
        if not self.busy:
            self.cover_choice.selection_clear()
        return mode

    def _schedule_cover_restore(self, _event=None):
        self.root.after_idle(self._restore_cover_choice)

    def _cover_changed(self, _event=None):
        mode = self._restore_cover_choice()
        self._sync_save_button()
        if mode == self.THUMBNAIL and getattr(self, "video_preview", None) is None:
            self.preview.configure(image="", cursor="", width=1, height=1)
            self.preview_image = None
            self.art_detail.grid_remove()
            return
        self.art_detail.grid()
        self._update_preview()
        self.root.after(15, self._fit_minimum)

    def _update_preview(self):
        self.preview.configure(image="", cursor="", text="No cover", width=1, height=1)
        self.preview_image = None
        self.preview.grid()
        if self.cover_mode.get() == self.THUMBNAIL:
            details = self.video_preview or {}
            self.cover_name.set("YouTube thumbnail" if details.get("jpeg")
                                else "Thumbnail unavailable. Choose a custom picture.")
            if details.get("jpeg") and not details.get("png"):
                self.cover_name.set("Thumbnail loaded; preview unavailable.")
            if details.get("png"):
                try:
                    self.preview_image = self.tk.PhotoImage(data=base64.b64encode(details["png"]))
                    self.preview.configure(image=self.preview_image, text="", width=72, height=54)
                    self.preview.configure(cursor="hand2")
                    self.preview.grid()
                except self.tk.TclError:
                    self.cover_name.set("Thumbnail loaded; preview unavailable.")
            return
        if self.cover_mode.get() == self.CUSTOM:
            cover = self.custom_cover
            self.cover_name.set(cover.label if cover else "Choose or paste an image (Ctrl+P).")
            if cover is None:
                return
            if not cover.preview:
                self.cover_name.set("Custom image ready; preview unavailable.")
                self.preview.configure(text="No preview")
                return
            try:
                self.preview_image = self.tk.PhotoImage(
                    data=base64.b64encode(cover.preview))
                self.preview.configure(image=self.preview_image, text="", width=72, height=54)
                self.preview.configure(cursor="hand2")
                self.preview.grid()
            except self.tk.TclError:
                self.cover_name.set("Custom image ready; preview unavailable.")
                self.preview.configure(text="No preview")
            return
        if self.cover_mode.get() == self.KEEP:
            info = self.selected_track.info if self.selected_track else {}
            self.cover_name.set("Embedded cover" if info.get("preview_cover") is not None else "No embedded cover")
            if info.get("preview"):
                try:
                    self.preview_image = self.tk.PhotoImage(data=base64.b64encode(info["preview"]))
                    self.preview.configure(image=self.preview_image, text="", width=72, height=54, cursor="hand2")
                except self.tk.TclError:
                    self.preview.configure(text="No preview")
            elif info.get("preview_cover") is not None:
                self.preview.configure(text="No preview")

    def expand_cover(self, _event=None):
        if self.busy or self.preview_image is None:
            return
        mode = self.cover_mode.get()
        if mode == self.THUMBNAIL:
            expanded = self.video_preview.get("expanded")
        elif mode == self.KEEP:
            expanded = self.selected_track.info.get("expanded")
        else:
            expanded = self.custom_cover.expanded
        if expanded:
            self._show_expanded_cover(expanded)

    def _show_expanded_cover(self, output):
        try:
            image = self.tk.PhotoImage(data=base64.b64encode(output))
            limit = max(1, min(520, self.root.winfo_screenwidth() - 80,
                               self.root.winfo_screenheight() - 120))
            factor = math.ceil(max(image.width(), image.height()) / (3 * limit))
            normal = image.subsample(3 * factor)
            zoomed = image.subsample(factor) if factor > 1 else image
        except self.tk.TclError as error:
            self.messagebox.showerror("Could not open cover", describe_error(error), parent=self.root)
            return
        window = self.tk.Toplevel(self.root)
        # Configure the borderless window before mapping it. On Windows a
        # transient override-redirect window can end up behind its owner.
        window.withdraw()
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.configure(background=self.line)
        canvas = self.tk.Canvas(window, width=normal.width(), height=normal.height(),
                                background=self.bg, cursor="hand2",
                                borderwidth=0, highlightthickness=0)
        canvas.pack(padx=1, pady=1)
        cover_item = canvas.create_image(0, 0, image=normal, anchor="nw")
        is_zoomed = False
        drag_start = None
        moved = False
        close_button = self.ttk.Button(window, text="Close preview",
                                       style="CoverClose.TButton", cursor="hand2",
                                       command=window.destroy)
        close_button.icon = self._url_icon("clear", "#ffffff")
        close_button.configure(image=close_button.icon)
        close_button.place(relx=1, x=-7, y=7, anchor="ne")

        def position_zoom(x, y):
            canvas.coords(cover_item, max(normal.width() - zoomed.width(), min(0, x)),
                          max(normal.height() - zoomed.height(), min(0, y)))

        def begin_pan(event):
            nonlocal drag_start, moved
            moved = False
            if is_zoomed:
                left, top = canvas.coords(cover_item)
                drag_start = event.x_root, event.y_root, left, top

        def pan(event):
            nonlocal moved
            if drag_start is None:
                return
            start_x, start_y, left, top = drag_start
            dx, dy = event.x_root - start_x, event.y_root - start_y
            if moved or max(abs(dx), abs(dy)) >= 4:
                moved = True
                position_zoom(left + dx, top + dy)

        def dismiss_outside(event):
            x = event.x_root - window.winfo_rootx()
            y = event.y_root - window.winfo_rooty()
            if not (0 <= x < window.winfo_width() and 0 <= y < window.winfo_height()):
                window.destroy()

        def click_cover(event):
            nonlocal is_zoomed, drag_start, moved
            dragged = moved
            drag_start = None
            moved = False
            if not dragged and event.widget is canvas:
                is_zoomed = not is_zoomed
                canvas.itemconfigure(cover_item, image=zoomed if is_zoomed else normal)
                if is_zoomed:
                    position_zoom(event.x * (1 - zoomed.width() / normal.width()),
                                  event.y * (1 - zoomed.height() / normal.height()))
                else:
                    canvas.coords(cover_item, 0, 0)
                canvas.configure(cursor="fleur" if is_zoomed else "hand2")

        def dismiss_if_unfocused():
            if window.winfo_exists():
                focused = window.focus_displayof()
                if focused is None or focused.winfo_toplevel() is not window:
                    window.destroy()

        canvas.bind("<ButtonPress-1>", begin_pan)
        canvas.bind("<B1-Motion>", pan)
        window.bind("<ButtonPress-1>", dismiss_outside)
        window.bind("<ButtonRelease-1>", click_cover)
        window.bind("<Escape>", lambda _: window.destroy())
        window.bind("<FocusOut>", lambda _: window.after_idle(dismiss_if_unfocused))
        window.update_idletasks()
        x = max(0, min(self.root.winfo_screenwidth() - window.winfo_reqwidth(),
                       self.root.winfo_rootx() + (self.root.winfo_width() - window.winfo_reqwidth()) // 2))
        y = max(0, min(self.root.winfo_screenheight() - window.winfo_reqheight(),
                       self.root.winfo_rooty() + (self.root.winfo_height() - window.winfo_reqheight()) // 2))
        window.geometry(f"+{x}+{y}")
        window.deiconify()
        window.lift()

        def activate():
            if window.winfo_exists():
                window.grab_set()
                window.focus_force()

        # Finish dispatching the click that opened the artwork before grabbing
        # the mouse so that its release cannot dismiss the new window.
        window.after_idle(activate)

    def browse_folder(self):
        selected = self.dialog.askdirectory(
            parent=self.root, title="Choose Local Tracks folder",
            initialdir=str(self.folder if self.folder.is_dir() else Path.home()),
            mustexist=True,
        )
        if selected:
            self.set_folder(Path(selected).resolve())

    def reset_folder(self):
        self.set_folder(default_output_folder())

    def set_folder(self, folder):
        if self.editing_path is not None:
            self.clear_workspace(focus=False)
        elif self.video_preview is not None:
            # The prepared audio still belongs to the draft, even when the
            # destination changes. Reset playback and keep that preview usable.
            self.player.stop()
            self._sync_player()
        else:
            self._clear_player()
        self.folder = Path(folder).expanduser().resolve()
        self.folder_var.set(str(self.folder))
        try:
            store_output_folder(self.config_file, self.folder)
            self.status_var.set("Local Tracks folder saved.")
        except OSError as error:
            self.status_var.set("Folder selected for this session; settings could not be saved.")
            self.messagebox.showwarning("Settings", describe_error(error), parent=self.root)
        self.refresh_tracks()

    def refresh_tracks(self):
        if self.busy:
            return
        self.scan_generation += 1
        generation = self.scan_generation
        self.refreshing = True
        self.tree.configure(selectmode="none")
        self.tree.delete(*self.tree.get_children())
        self.tracks.clear()
        self.track_dates.clear()
        self.track_labels.clear()
        self.pending_recoveries = []
        self.count_var.set("Loading tracks…")
        threading.Thread(target=self._scan_library,
                         args=(generation, self.folder, self.tag_cache.copy(),
                               self.sort_column, self.sort_descending), daemon=True).start()

    def _scan_library(self, generation, folder, cache, sort_column, descending):
        try:
            entries = folder_tracks(folder)
            recoveries = recovery_files(folder)
            rows = []
            pending = []
            for index, (path, modified, size) in enumerate(entries):
                if generation != self.scan_generation:
                    return
                key = str(index)
                label = re.sub(r" \[[A-Za-z0-9_-]{11}\]$", "", path.stem)
                try:
                    signature = file_signature(path)
                    cached = cache.get(path)
                    if cached and cached[0] == signature:
                        label = track_label(path, cached[1])
                    else:
                        pending.append((key, path, signature))
                except OSError:
                    pass
                date = datetime.fromtimestamp(modified).strftime("%b %d, %Y")
                rows.append((key, path, modified, label, date))
            rows.sort(key=(lambda row: row[3].casefold()) if sort_column == "track"
                      else (lambda row: row[2]), reverse=descending)
            for start in range(0, len(rows), 50):
                if generation != self.scan_generation:
                    return
                self.messages.put(("folder_batch", (generation, rows[start:start + 50])))
            self.messages.put(("folder_complete", (generation, len(rows), recoveries)))
            if pending and shutil.which("ffprobe"):
                self._scan_tags(generation, pending)
                self.messages.put(("tag_scan_complete", generation))
        except (OSError, ValueError, OverflowError) as error:
            self.messages.put(("folder_error", (generation, describe_error(error))))

    def _finish_refresh(self, generation, count, recoveries):
        if generation != self.scan_generation:
            return
        selected_key = next((key for key, path in self.tracks.items()
                             if path == self.editing_path), None)
        if selected_key is not None:
            self.tree.selection_set(selected_key)
            self.tree.focus(selected_key)
        elif self.editing_path is not None and not self.busy:
            self.clear_workspace(focus=False)
        self.refreshing = False
        self.tree.configure(selectmode="none" if self.busy else "browse")
        self.count_var.set(f"{count} track" + ("s" if count != 1 else ""))
        self.pending_recoveries = [path for path in recoveries if path not in self.reported_recoveries]

    def sort_tracks(self, column=None):
        if self.refreshing:
            return
        if column is not None:
            if self.busy:
                return
            if column == self.sort_column:
                self.sort_descending = not self.sort_descending
            else:
                self.sort_column = column
                self.sort_descending = column == "modified"
        rows = self.tree.get_children()
        if self.sort_column == "track":
            key = lambda row: self.track_labels[row].casefold()
        else:
            key = self.track_dates.__getitem__
        self.tree.set_children("", *sorted(rows, key=key, reverse=self.sort_descending))
        for name, title in (("track", "Track"), ("modified", "Last Modified")):
            if name == self.sort_column:
                title += " ▼" if self.sort_descending else " ▲"
            self.tree.heading(name, text=title)

    def _position_track_divider(self, _event=None):
        # Keep the line below the header so its native resize handle remains usable.
        y = 2
        while self.tree.identify_region(10, y) == "heading":
            y += 1
        x = self.tree.column("track", "width") + 1
        self.track_divider.place(x=x, y=y, width=1, relheight=1, height=-y - 1)

    def _scan_tags(self, generation, entries):
        for key, path, signature in entries:
            if generation != self.scan_generation:
                return
            try:
                info = probe_track(path)
                if file_signature(path) == signature:
                    self.messages.put(("track_tags", (generation, key, path, signature, info)))
            except (OSError, ValueError, sp.SubprocessError):
                continue

    def _guard_tree_input(self, _event=None):
        if self.busy or self.refreshing:
            return "break"

    def _click_track(self, event):
        if self.busy or self.refreshing:
            return "break"
        if self.tree.identify_region(event.x, event.y) == "cell":
            row = self.tree.identify_row(event.y)
            if row and row in self.tree.selection():
                self.clear_workspace(focus=False)
                return "break"

    def select_track(self, _event=None):
        if self.busy or self.refreshing:
            return
        selected = self.tree.selection()
        if not selected:
            if self.editing_path is not None:
                self.clear_workspace(focus=False)
            return
        path = self.tracks.get(selected[0])
        if path is None or path == self.editing_path:
            return
        self.operation = "select"
        self._clear_player()
        self.status_var.set("Reading track…")
        self._set_busy(True)
        self._start_worker(self._select_worker, path)

    def _select_worker(self, path):
        try:
            if not shutil.which("ffprobe"):
                raise RuntimeError("FFprobe is required to edit MP3s. Install Gyan.FFmpeg using winget.")
            signature = file_signature(path)
            digest = file_digest(path)
            info = probe_track(path)
            if info["preview_cover"] is not None and shutil.which("ffmpeg"):
                try:
                    info["preview"], info["expanded"] = render_cover_previews(
                        path, f"0:{info['preview_cover']}")
                except (OSError, ValueError, sp.SubprocessError):
                    pass
            if info["front_cover"] is not None:
                try:
                    info["front_digest"] = track_stream_hashes(path, [info["front_cover"]])[1]
                except (OSError, ValueError, sp.SubprocessError):
                    pass
            if file_signature(path) != signature:
                raise ValueError("This MP3 changed while it was being read. Try selecting it again.")
            self.messages.put(("select_complete", (path, signature, digest, info)))
        except Exception as error:
            self.messages.put(("error", describe_error(error)))

    def _finish_selection(self, path, signature, digest, info):
        self._discard_prepared()
        self.selected_track = SelectedTrack(path, signature, digest, info)
        self.tag_cache[path] = (signature, {key: info[key] for key in ("artist", "title")})
        key_match = re.search(r" \[([A-Za-z0-9_-]{11})\]$", path.stem)
        self.url_var.set("https://www.youtube.com/watch?v=" + key_match.group(1) if key_match else "")
        self.artist_var.set(info["artist"])
        self.title_var.set(info["title"])
        self.custom_cover = None
        self._set_cover_modes(self.KEEP)
        self._reset_edit_history()
        self._sync_mode()
        self.status_var.set("Editing existing track. Save changes or Clear.")
        self._load_player(path, track_label(path, info), info["playback"])

    def _set_cover_modes(self, mode):
        self._last_cover_mode = mode
        self.cover_choice.configure(values=self._cover_modes())
        self.cover_mode.set(mode)
        self._cover_changed()

    def _sync_mode(self):
        editing = self.editing_path is not None
        details = self.video_preview
        current_key = self._current_video_key()
        preview_ready = bool(details and details["key"] == current_key)
        show_details = editing or preview_ready
        can_load = bool(current_key) and not editing and not self.busy and not preview_ready

        self.url_entry.configure(state="disabled" if editing or self.busy else "normal")
        # Normal clipboard shortcuts work in the entry. One explicit button
        # loads the details, and Enter does the same.
        self.load_button.configure(
            state="normal" if can_load else "disabled",
            text="Ready" if preview_ready else (
                "Loading…" if self.busy and self.operation == "preview" else "Load details"),
        )
        # Reserve the controls' places in every state so entering a link
        # never resizes the window or shifts the surrounding layout.
        self.paste_link_button.configure(state="disabled" if editing or self.busy else "normal")
        self.clear_button.configure(state="normal" if not self.busy and
                                    (editing or self.url_var.get().strip()) else "disabled")
        if self.busy and self.operation == "preview":
            self.cancel_preview_button.configure(
                state="disabled" if self.cancel_event and self.cancel_event.is_set() else "normal")
            self.load_button.grid_remove()
            self.cancel_preview_button.grid()
        else:
            self.cancel_preview_button.grid_remove()
            self.load_button.grid()

        # Hide the entire song-specific form until a preview is ready or
        # an existing MP3 is selected.
        if show_details:
            self.metadata_panel.grid()
            self.song_form.grid()
            self.download_button.grid()
        else:
            self.metadata_panel.grid_remove()
            self.song_form.grid_remove()
            self.download_button.grid_remove()
        # Reserve the same action-row space in both new and existing track forms.
        self.actions.rowconfigure(0, minsize=self.edit_state_label.winfo_reqheight() if show_details else 0)
        self.actions.columnconfigure(1, minsize=self.edit_state_label.winfo_reqwidth() + 8 if show_details else 0)

        editable = show_details and not self.busy
        for entry in (self.artist_entry, self.title_entry, self.browse_cover_button,
                      self.paste_cover_button):
            entry.configure(state="normal" if editable else "disabled")
        self.cover_choice.configure(state="readonly" if editable else "disabled")

        if editing:
            self.edit_state_label.grid()
            hint = "Leave either blank to keep its current tag."
        else:
            self.edit_state_label.grid_remove()
            hint = "Review the detected details or enter your own."
        self.metadata_hint.configure(text=hint)
        button_text = "Save changes" if editing else "Create MP3"
        if self.busy:
            button_text = {"edit": "Saving…", "download": "Creating…"}.get(
                self.operation, button_text)
        self.download_button.configure(
            text=button_text,
        )
        self.root.after(15, self._fit_minimum)
        self._sync_save_button()

    def _replacement_cover(self):
        cover = self.custom_cover
        if self.cover_mode.get() != self.CUSTOM or cover is None:
            return None
        existing = self.selected_track.info.get("front_digest")
        if existing and (existing == cover.source_digest
                         or existing == hashlib.sha256(cover.jpeg).hexdigest()):
            return None
        return cover

    def _has_pending_edit(self):
        info = self.selected_track.info
        return (
            effective_tag(self.artist_var.get(), info["artist"]) != info["artist"]
            or effective_tag(self.title_var.get(), info["title"]) != info["title"]
            or self._replacement_cover() is not None
        )

    def _editor_values(self):
        return (self.artist_var.get(), self.title_var.get(), self.cover_mode.get(),
                self.custom_cover)

    def _editor_active(self):
        return self.selected_track is not None or self.video_preview is not None

    def _reset_edit_history(self):
        self.undo_edits.clear()
        self.redo_edits.clear()
        self.editor_snapshot = self._editor_values() if self._editor_active() else None

    def _record_edit(self):
        if not self.busy and not self.restoring_edit and self._editor_active():
            current = self._editor_values()
            if self.editor_snapshot is not None and current != self.editor_snapshot:
                self.undo_edits.append(self.editor_snapshot)
                del self.undo_edits[:-100]
                self.redo_edits.clear()
            self.editor_snapshot = current

    def _restore_edit(self, source, destination):
        if self.busy or not self._editor_active() or not source:
            return
        destination.append(self._editor_values())
        artist, title, mode, cover = source.pop()
        self.restoring_edit = True
        try:
            self.custom_cover = cover
            self.artist_var.set(artist)
            self.title_var.set(title)
            self._set_cover_modes(mode)
            self.editor_snapshot = self._editor_values()
        finally:
            self.restoring_edit = False

    def undo_edit(self, event=None):
        self._restore_edit(self.undo_edits, self.redo_edits)
        return "break" if event is not None and self._editor_active() else None

    def redo_edit(self, event=None):
        self._restore_edit(self.redo_edits, self.undo_edits)
        return "break" if event is not None and self._editor_active() else None

    def _sync_save_button(self, *_args):
        self._record_edit()
        track = self.selected_track
        enabled = self.video_preview is not None
        if track is not None:
            pending = self._has_pending_edit()
            enabled = pending
            if self.cover_mode.get() == self.CUSTOM and self.custom_cover is None:
                enabled = False
            if not self.busy:
                self.edit_state.set("Unsaved changes" if pending else "")
        else:
            self.edit_state.set("")
        self.download_button.configure(state="normal" if enabled and not self.busy else "disabled")

    def _discard_prepared(self):
        details = self.video_preview
        if details and details.get("audio") is not None and details["audio"] == self.player.path:
            self._clear_player()
        self.video_preview = None
        self._cleanup_drafts(details)

    def _cleanup_drafts(self, *drafts):
        # A sharing violation can leave a partially deleted draft. Retry only
        # its directory, never make that draft available for conversion again.
        pending, self.pending_cleanup = self.pending_cleanup, []
        pending.extend(d["temp"] for d in drafts if d and d.get("temp") is not None)
        for temp in pending:
            try:
                temp.cleanup()
            except OSError:
                self.pending_cleanup.append(temp)

    def clear_workspace(self, focus=True):
        if self.busy:
            return
        self._clear_player()
        self.selected_track = None
        self._discard_prepared()
        selected = self.tree.selection()
        if selected:
            self.tree.selection_remove(*selected)
        self.url_var.set("")
        self.artist_var.set("")
        self.title_var.set("")
        self.custom_cover = None
        self._set_cover_modes(self.THUMBNAIL)
        self._reset_edit_history()
        self._sync_mode()
        self.status_var.set("Paste a YouTube link to get started.")
        if focus:
            self.url_entry.focus_set()

    def open_folder(self):
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            open_path(self.folder)
        except OSError as error:
            self.messagebox.showerror("Could not open folder", str(error), parent=self.root)

    def open_track(self, event=None):
        if self.busy or self.refreshing:
            return
        if (event is not None and event.type == self.tk.EventType.ButtonPress
                and self.tree.identify_region(event.x, event.y) != "cell"):
            return
        selection = self.tree.selection()
        if selection:
            path = self.tracks.get(selection[0])
            if path:
                try:
                    open_path(path)
                except OSError as error:
                    self.messagebox.showerror("Could not open track", str(error), parent=self.root)

    def _set_busy(self, busy):
        self.busy = busy
        if busy:
            self.player_dragging = False
            self.player.pause()
        self._sync_player()
        for widget in self.controls:
            state = "readonly" if widget is self.cover_choice else "normal"
            widget.configure(state="disabled" if busy else state)
        # Block row selections during processing; selecting another track
        # must never change the operation currently in progress.
        self.tree.configure(selectmode="none" if busy or self.refreshing else "browse")
        if busy:
            self.progress.grid()
            self.progress.start(12)
        else:
            self.progress.stop()
            self.progress.grid_remove()
            self._cover_changed()
        self._sync_mode()

    def _start_worker(self, target, *args):
        cancel = self.cancel_event = threading.Event()

        def run():
            tool_context.cancel = cancel
            try:
                target(*args)
            finally:
                del tool_context.cancel

        threading.Thread(target=run, daemon=True).start()

    def start_download(self):
        if self.busy:
            return
        if self.editing_path is not None:
            self.start_edit()
            return
        artist = self.artist_var.get().strip()
        title = self.title_var.get().strip()
        try:
            key = video_id(self.url_var.get().strip())
            details = self.video_preview
            if details is None or details["key"] != key:
                raise ValueError("Load the video details before creating the MP3.")
            artist = artist or details["artist"]
            title = title or details["title"]
            cover = None
            if self._restore_cover_choice() == self.CUSTOM:
                cover = self._custom_cover_source()
            elif details["jpeg"] is None:
                raise ValueError("The thumbnail is unavailable. Choose a custom picture.")
            if not Path(details["audio"]).is_file():
                raise ValueError("The temporary audio is unavailable. Clear and reload the link.")
            if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
                raise RuntimeError("Install FFmpeg and FFprobe: winget install --id Gyan.FFmpeg -e")
            dest = self.folder
            dest.mkdir(parents=True, exist_ok=True)
        except (RuntimeError, ValueError, OSError) as error:
            self.messagebox.showerror("Could not start", str(error), parent=self.root)
            return
        self.operation = "download"
        self.status_var.set("Preparing MP3…")
        self._set_busy(True)
        self._start_worker(self._download_worker, details, dest, cover, artist, title)

    def start_edit(self):
        track = self.selected_track
        if self.busy or track is None:
            return
        self._restore_cover_choice()
        if not self._has_pending_edit():
            return
        try:
            if self.cover_mode.get() == self.CUSTOM:
                self._custom_cover_source()
            cover = self._replacement_cover()
            if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
                raise RuntimeError("Install FFmpeg and FFprobe: winget install --id Gyan.FFmpeg -e")
            args = (track.path, self.artist_var.get(), self.title_var.get(),
                    cover, track.signature, track.digest)
        except (OSError, RuntimeError, ValueError) as error:
            self.messagebox.showerror("Could not start", str(error), parent=self.root)
            return
        self.operation = "edit"
        self.status_var.set("Preparing changes…")
        self._set_busy(True)
        self._start_worker(self._edit_worker, *args)

    def _edit_worker(self, path, artist, title, cover, signature, digest):
        try:
            mp3 = update_track(path, artist, title, cover, expected_signature=signature,
                               expected_digest=digest,
                               status=lambda msg: self.messages.put(("status", msg)))
            try:
                unchanged = file_signature(mp3) == signature
            except OSError:
                unchanged = False
            kind = "edit_unchanged" if unchanged else "edit_complete"
            self.messages.put((kind, mp3))
        except Exception as error:
            self.messages.put(("error", describe_error(error)))

    def _download_worker(self, details, dest, cover, artist="", title=""):
        try:
            mp3 = save_prepared(
                details, dest, cover, status=lambda msg: self.messages.put(("status", msg)),
                artist_override=artist, title_override=title,
            )
            self.messages.put(("complete", mp3))
        except Exception as error:
            self.messages.put(("error", describe_error(error)))

    def _poll_messages(self):
        deadline = time.monotonic() + 0.015
        try:
            while time.monotonic() < deadline:
                kind, data = self.messages.get_nowait()
                if kind == "retained_temp":
                    self.pending_cleanup.append(data)
                    continue
                if self.closing:
                    if kind in ("status", "track_tags", "tag_scan_complete", "folder_batch",
                                "folder_complete", "folder_error"):
                        continue
                    self._finish_close(data if kind == "preview_complete" else None)
                    return
                if kind == "status":
                    if not (self.operation == "preview" and self.cancel_event
                            and self.cancel_event.is_set()):
                        self.status_var.set(data)
                elif kind == "preview_cancelled":
                    self.operation = None
                    self._set_busy(False)
                    self.status_var.set("Loading cancelled. Load details to retry.")
                elif kind == "select_complete":
                    self.operation = None
                    self._finish_selection(*data)
                    self._set_busy(False)
                elif kind == "cover_complete":
                    self.custom_cover = data
                    self.cover_mode.set(self.CUSTOM)
                    self.operation = None
                    self._set_busy(False)
                    self.status_var.set("Custom image ready.")
                elif kind == "preview_complete":
                    if self.editing_path is None and self._current_video_key() == data["key"]:
                        self._discard_prepared()
                        self.video_preview = data
                        self.artist_var.set(data["artist"])
                        self.title_var.set(data["title"])
                        self.operation = None
                        self._set_busy(False)
                        self._reset_edit_history()
                        self._load_player(data["audio"], "Draft · " + data["artist"] + " - " + data["title"],
                                          data["playback"])
                        self.status_var.set("Audio ready. Review and create MP3." if data["jpeg"]
                                            else "Audio ready. Choose a custom cover.")
                    else:
                        self._cleanup_drafts(data)
                        self.operation = None
                        self._set_busy(False)
                        self.status_var.set("Link changed. Load the new details.")
                elif kind in ("complete", "edit_complete", "edit_unchanged"):
                    self.tag_cache.pop(data, None)
                    self.operation = None
                    self._set_busy(False)
                    self.clear_workspace()
                    self.refresh_tracks()
                    self.status_var.set({"complete": "MP3 saved.", "edit_complete": "Track updated.",
                                         "edit_unchanged": "No changes to save."}[kind])
                elif kind == "folder_batch":
                    generation, rows = data
                    if generation == self.scan_generation:
                        for key, path, modified, label, date in rows:
                            self.tracks[key] = path
                            self.track_dates[key] = modified
                            self.track_labels[key] = label
                            self.tree.insert("", "end", iid=key, values=(label, date))
                elif kind == "folder_complete":
                    self._finish_refresh(*data)
                elif kind == "folder_error":
                    generation, error = data
                    if generation == self.scan_generation:
                        self._finish_refresh(generation, len(self.tracks), [])
                        self.status_var.set(f"Could not read folder: {error}")
                elif kind == "track_tags":
                    generation, key, path, signature, info = data
                    if generation == self.scan_generation and self.tracks.get(key) == path:
                        self.tag_cache[path] = (signature, info)
                        label = track_label(path, info)
                        self.track_labels[key] = label
                        self.tree.set(key, "track", label)
                elif kind == "tag_scan_complete":
                    if data == self.scan_generation and self.sort_column == "track":
                        self.sort_tracks()
                elif kind == "error":
                    operation = self.operation
                    self.operation = None
                    self._set_busy(False)
                    if operation == "select":
                        self.clear_workspace(focus=False)
                    action = {"preview": "Load details", "edit": "Save",
                              "download": "Create MP3", "select": "Read track",
                              "cover": "Prepare cover"}.get(operation, "Processing")
                    self.status_var.set(action + " failed. You can retry.")
                    self.messagebox.showerror(action + " failed", data, parent=self.root)
        except queue.Empty:
            pass
        if self.pending_recoveries and not self.busy and not self.closing:
            paths = self.pending_recoveries
            self.pending_recoveries = []
            self.reported_recoveries.update(paths)
            excerpt = "\n".join(map(str, paths[:5]))
            if len(paths) > 5:
                excerpt += f"\n… and {len(paths) - 5} more in the recovery folders."
            self.messagebox.showwarning(
                "Recovery files found",
                "A previous save may have been interrupted or conflicted with another edit. "
                "Wait for any other active save to finish, then inspect the recovery file "
                "and its destination before restoring:\n\n" + excerpt, parent=self.root)
        self.root.after(15 if not self.messages.empty() else 80, self._poll_messages)

    def close(self):
        if self.closing:
            return
        if self.busy:
            if self.messagebox.askyesno(
                    "Cancel operation?", "Cancel the current operation and close when it is safe?",
                    parent=self.root):
                if not self.busy:
                    self._finish_close()
                    return
                self.closing = True
                if self.cancel_event is not None:
                    self.cancel_event.set()
                self.status_var.set("Cancelling…")
            return
        self._finish_close()

    def _finish_close(self, pending_preview=None):
        self.closing = True
        self._clear_player()
        self.progress.stop()
        self._cleanup_drafts(pending_preview, self.video_preview)
        self.video_preview = None
        if self.pending_cleanup:
            paths = "\n".join(temp.name for temp in self.pending_cleanup)
            self.messagebox.showwarning("Temporary audio retained",
                                        "Could not remove these temporary folders:\n" + paths,
                                        parent=self.root)
        self.root.destroy()


def gui_main():
    import tkinter as tk

    root = tk.Tk()
    SpotifyMP3App(root)
    root.mainloop()


if __name__ == "__main__":
    try:
        if "--version" in sys.argv:
            print(f"SpotifyMP3 {__version__}")
        elif "--cli" in sys.argv:
            cli_main()
        else:
            gui_main()
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
