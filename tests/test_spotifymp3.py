"""Offline regression tests using synthetic media and temporary libraries."""

import json
import os
import queue
import shutil
import subprocess
import sys
import time
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import SpotifyMP3 as app


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "FFmpeg and FFprobe are required")
class MediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="spotify_tests_")
        cls.addClassCleanup(temporary.cleanup)
        # Windows TEMP can use an 8.3 alias, while the app resolves library paths.
        cls.root = Path(temporary.name).resolve()
        cls.audio = cls.root / "source.wav"
        app.ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=0.5", str(cls.audio))
        cls.front = cls.root / "front.jpg"
        cls.back = cls.root / "back.jpg"
        cls.custom = cls.root / "custom.jpg"
        for color, path in (("red", cls.front), ("blue", cls.back), ("green", cls.custom)):
            app.ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s=80x80",
                       "-frames:v", "1", str(path))

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(temporary.cleanup)
        self.library = Path(temporary.name)

    def make_track(self, name="track.mp3", *, pictures=False, version=4, back_first=False):
        path = self.library / name
        inputs = ["-i", str(self.audio)]
        maps = ["-map", "0:a:0"]
        artwork = []
        if pictures:
            pictures_in_order = (self.back, self.front) if back_first else (self.front, self.back)
            inputs += ["-i", str(pictures_in_order[0]), "-i", str(pictures_in_order[1])]
            maps += ["-map", "1:v:0", "-map", "2:v:0"]
            comments = ("Cover (back)", "Cover (front)") if back_first else ("Cover (front)", "Cover (back)")
            artwork = ["-c:v", "copy", "-disposition:v", "attached_pic",
                       "-metadata:s:v:0", "comment=" + comments[0],
                       "-metadata:s:v:1", "comment=" + comments[1]]
        app.ffmpeg(*inputs, *maps, "-c:a", "libmp3lame", *artwork,
                   "-id3v2_version", str(version), "-metadata", "artist= Artist ",
                   "-metadata", "title=Synthetic", "-metadata", "album=Album",
                   "-metadata", "custom=値", str(path))
        return path

    def assert_no_staging(self):
        self.assertEqual(list(self.library.glob(".spotify_*")), [])

    def test_edit_preserves_audio_tags_and_secondary_artwork(self):
        for version in (3, 4):
            with self.subTest(version=version):
                path = self.make_track(f"version{version}.mp3", pictures=True, version=version)
                info = app.probe_track(path)
                hashes = app.track_stream_hashes(path, info["cover_indices"])
                _, frames, offset = app.id3_frames(path)
                body = app.file_digest(path, offset)
                raw_pictures = [raw for name, raw in app.read_id3_frame_bytes(path, version, offset)
                                if name == "APIC"]

                self.assertEqual(app.update_track(path, title="東京"), path)
                updated = app.probe_track(path)
                self.assertEqual(updated["artist"], info["artist"])
                self.assertEqual(updated["title"], "東京")
                self.assertEqual(app.track_stream_hashes(path, updated["cover_indices"]), hashes)
                new_version, new_frames, new_offset = app.id3_frames(path)
                self.assertEqual(new_version, version)
                self.assertEqual(app.file_digest(path, new_offset), body)
                app.verify_id3_frames(frames, new_frames, {"TIT2"})

                app.update_track(path, custom_cover=self.custom)
                updated = app.probe_track(path)
                new_hashes = app.track_stream_hashes(path, updated["cover_indices"])
                self.assertEqual(len(new_hashes), 3)
                self.assertEqual(new_hashes[0], hashes[0])
                self.assertNotEqual(new_hashes[1], hashes[1])
                self.assertEqual(new_hashes[2], hashes[2])
                _, _, new_offset = app.id3_frames(path)
                new_pictures = [raw for name, raw in app.read_id3_frame_bytes(path, version, new_offset)
                                if name == "APIC"]
                self.assertEqual(new_pictures[1], raw_pictures[1])
                self.assertEqual(app.file_digest(path, new_offset), body)
        self.assert_no_staging()

    def test_no_changes_leave_file_untouched_and_missing_cover_can_be_added(self):
        path = self.make_track()
        signature = app.file_signature(path)
        original = path.read_bytes()
        with patch.object(app, "replace_protected_file") as replace:
            app.update_track(path)
        replace.assert_not_called()
        self.assertEqual(app.file_signature(path), signature)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(app.probe_track(path)["cover_indices"], [])
        app.update_track(path, custom_cover=self.custom)
        self.assertEqual(len(app.probe_track(path)["cover_indices"]), 1)
        self.assert_no_staging()

    def test_front_cover_replacement_with_back_cover_first(self):
        path = self.make_track(pictures=True, back_first=True)
        info = app.probe_track(path)
        self.assertEqual(info["front_cover"], info["cover_indices"][1])
        before = app.track_stream_hashes(path, info["cover_indices"])
        app.update_track(path, custom_cover=self.custom)
        updated = app.probe_track(path)
        after = app.track_stream_hashes(path, updated["cover_indices"])
        self.assertEqual(after[:2], before[:2])
        self.assertNotEqual(after[2], before[2])
        self.assert_no_staging()

    def test_single_picture_preview_and_front_cover_edit(self):
        for kind in ("back", "front"):
            with self.subTest(kind=kind):
                path = self.library / f"{kind}.mp3"
                app.ffmpeg("-i", str(self.audio), "-i", str(self.back),
                           "-map", "0:a", "-map", "1:v", "-c:v", "copy",
                           "-metadata:s:v", f"comment=Cover ({kind})", str(path))
                info = app.probe_track(path)
                before = app.track_stream_hashes(path, info["cover_indices"])
                app.update_track(path, custom_cover=self.custom)
                updated = app.probe_track(path)
                after = app.track_stream_hashes(path, updated["cover_indices"])
                self.assertEqual(after[:-1], before if kind == "back" else before[:1])
                self.assertNotEqual(after[-1], before[-1])
                self.assertEqual(updated["front_cover"], updated["cover_indices"][-1])
                self.assertEqual(info["preview_cover"], info["cover_indices"][0])
        self.assert_no_staging()

    def test_external_change_before_lock_is_rejected(self):
        path = self.make_track()
        external = path.read_bytes() + b"external change"

        def change_original(message):
            if message == "Replacing original MP3…":
                path.write_bytes(external)

        with self.assertRaises(ValueError):
            app.update_track(path, title="Edited", status=change_original)
        self.assertEqual(path.read_bytes(), external)
        self.assert_no_staging()

    def test_stale_selection_and_legacy_metadata_leave_original_untouched(self):
        path = self.make_track()
        worker = SimpleNamespace(messages=queue.Queue())
        app.SpotifyMP3App._select_worker(worker, path)
        kind, data = worker.messages.get_nowait()
        self.assertEqual(kind, "select_complete")
        _, signature, digest, _ = data
        changed = path.read_bytes().replace(b"Synthetic", b"Different")
        path.write_bytes(changed)
        os.utime(path, ns=(path.stat().st_atime_ns, signature[0]))
        self.assertEqual(app.file_signature(path), signature)
        with self.assertRaisesRegex(ValueError, "changed since"):
            app.update_track(path, title="Edit", expected_signature=signature, expected_digest=digest)
        self.assertEqual(path.read_bytes(), changed)
        legacy = changed + b"TAG" + bytes(125)
        path.write_bytes(legacy)
        with self.assertRaisesRegex(ValueError, "legacy"):
            app.update_track(path, title="Edit")
        self.assertEqual(path.read_bytes(), legacy)
        self.assert_no_staging()

    def test_edit_uses_one_snapshot_even_if_source_temporarily_changes(self):
        path = self.make_track(pictures=True)
        original = path.read_bytes()
        metadata = path.stat()
        info = app.probe_track(path)
        hashes = app.track_stream_hashes(path, info["cover_indices"])

        def temporary_change(message):
            if message == "Updating tags and artwork…":
                path.write_bytes(b"temporarily invalid MP3")
            elif message == "Replacing original MP3…":
                path.write_bytes(original)
                os.utime(path, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))

        app.update_track(path, title="Edited", status=temporary_change)
        updated = app.probe_track(path)
        self.assertEqual(updated["title"], "Edited")
        self.assertEqual(app.track_stream_hashes(path, updated["cover_indices"]), hashes)
        self.assert_no_staging()

    @unittest.skipUnless(os.name == "nt", "Windows sharing semantics")
    def test_windows_lock_denies_external_write(self):
        path = self.make_track()
        original = path.read_bytes()
        with path.open("r+b"):
            with self.assertRaises(OSError):
                app.update_track(path, title="Edited")
        self.assertEqual(path.read_bytes(), original)
        replace = app.windows_replace_file

        def try_write(staged, destination, backup):
            with self.assertRaises(OSError):
                destination.write_bytes(b"external change")
            self.assertTrue(destination.exists())
            return replace(staged, destination, backup)

        with patch.object(app, "windows_replace_file", side_effect=try_write):
            app.update_track(path, title="Edited")
        self.assertEqual(app.probe_track(path)["title"], "Edited")
        self.assert_no_staging()

    @unittest.skipUnless(os.name == "nt", "Windows native replacement")
    def test_windows_destination_conflict_restores_external_version(self):
        path = self.make_track()
        external = self.make_track("external.mp3", pictures=True)
        other = external.read_bytes()
        original = path.read_bytes()
        external_backup = self.library / "original-from-external-editor.bak"
        replace = app.windows_replace_file

        def competing_replacement(staged, destination, backup):
            if staged.name == "updated.tmp":
                replace(external, destination, external_backup)
            return replace(staged, destination, backup)

        with patch.object(app, "windows_replace_file", side_effect=competing_replacement):
            with self.assertRaisesRegex(ValueError, "competing file was restored"):
                app.update_track(path, title="Edited")
        self.assertEqual(path.read_bytes(), other)
        self.assertEqual(external_backup.read_bytes(), original)
        self.assert_no_staging()

    @unittest.skipUnless(os.name == "nt", "Windows native replacement")
    def test_windows_verification_blocks_replacement_and_write_until_backup_deletion(self):
        path = self.make_track()
        external = self.make_track("external.mp3", version=3)
        other = external.read_bytes()
        displaced = self.library / "external.bak"
        metadata, unlink = app.windows_file_metadata, Path.unlink
        attempts = []

        def compete(stage):
            attempts.append(stage)
            with self.assertRaises(OSError):
                app.windows_replace_file(external, path, displaced)
            with self.assertRaises(OSError):
                path.write_bytes(b"external write")

        def inspect(candidate):
            result = metadata(candidate)
            if candidate == path and app.probe_track(path)["title"] == "Edited":
                compete("verify")
            return result

        def remove(candidate, **kwargs):
            if candidate.suffix == ".bak":
                compete("dispose")
            return unlink(candidate, **kwargs)

        with patch.object(app, "windows_file_metadata", inspect), patch.object(Path, "unlink", remove):
            app.update_track(path, title="Edited")
        # Windows may require additional reads to repair ACL inheritance.
        self.assertEqual(attempts[-1], "dispose")
        self.assertEqual(set(attempts[:-1]), {"verify"})
        app.windows_replace_file(external, path, displaced)
        self.assertEqual(path.read_bytes(), other)
        self.assertEqual(app.probe_track(displaced)["title"], "Edited")
        self.assert_no_staging()

    @unittest.skipUnless(os.name == "nt", "Windows native replacement")
    def test_changes_before_verification_keep_original_and_external_data(self):
        for mode in ("write", "replace"):
            with self.subTest(mode=mode):
                path = self.make_track(mode + ".mp3")
                original = path.read_bytes()
                external = self.make_track(mode + "-external.mp3", pictures=True)
                other = external.read_bytes()
                replace = app.windows_replace_file

                def compete(staged, destination, backup):
                    replace(staged, destination, backup)
                    if mode == "write":
                        destination.write_bytes(other)
                    else:
                        replace(external, destination, self.library / "displaced.bak")

                with patch.object(app, "windows_replace_file", compete):
                    with self.assertRaisesRegex(RuntimeError, "destination changed"):
                        app.update_track(path, title="Edited")
                self.assertEqual(path.read_bytes(), other)
                backups = [p for p in app.recovery_files(self.library) if p.stem == mode]
                self.assertEqual([p.read_bytes() for p in backups], [original])

    @unittest.skipUnless(os.name == "nt", "Windows native replacement")
    def test_failed_rollback_keeps_competing_file(self):
        path = self.make_track()
        external = self.make_track("external.mp3", version=3)
        other = external.read_bytes()
        replace = app.windows_replace_file

        def compete(staged, destination, backup):
            if staged.suffix == ".bak":
                with self.assertRaises(OSError):
                    destination.write_bytes(b"external")
                raise PermissionError("rollback blocked")
            replace(external, destination, self.library / "original.bak")
            replace(staged, destination, backup)

        with patch.object(app, "windows_replace_file", compete):
            with self.assertRaisesRegex(RuntimeError, "Restoration"):
                app.update_track(path, title="Edited")
        self.assertEqual(app.probe_track(path)["title"], "Edited")
        self.assertEqual([p.read_bytes() for p in app.recovery_files(self.library)], [other])

    @unittest.skipUnless(os.name == "nt", "Windows native replacement")
    def test_competing_edit_during_rollback_is_retained(self):
        path = self.make_track()
        first = self.make_track("first-external.mp3", pictures=True)
        second = self.make_track("second-external.mp3", version=3)
        first_bytes, second_bytes = first.read_bytes(), second.read_bytes()
        replace = app.windows_replace_file

        def competing_replacement(staged, destination, backup):
            if staged.name == "updated.tmp":
                replace(first, destination, self.library / "first-displaced.bak")
            elif staged.suffix == ".bak":
                replace(second, destination, self.library / "second-displaced.bak")
            return replace(staged, destination, backup)

        with patch.object(app, "windows_replace_file", side_effect=competing_replacement):
            with self.assertRaisesRegex(RuntimeError, "Another file was changed during restoration"):
                app.update_track(path, title="Edited")
        self.assertEqual(path.read_bytes(), first_bytes)
        recovery = app.recovery_files(self.library)
        self.assertEqual(len(recovery), 1)
        self.assertEqual(recovery[0].read_bytes(), second_bytes)

    @unittest.skipIf(os.name == "nt", "POSIX non-overwriting publication")
    def test_posix_destination_conflict_preserves_both_files(self):
        path = self.make_track()
        original = path.read_bytes()
        other = self.make_track("external.mp3", pictures=True).read_bytes()
        publish = app.publish_new_file

        def competing_publication(staged, destination):
            if staged.name == "updated.tmp":
                destination.write_bytes(other)
            return publish(staged, destination)

        with patch.object(app, "publish_new_file", side_effect=competing_publication):
            with self.assertRaisesRegex(RuntimeError, "recoverable file"):
                app.update_track(path, title="Edited")
        self.assertEqual(path.read_bytes(), other)
        recovery = app.recovery_files(self.library)
        self.assertEqual(len(recovery), 1)
        self.assertEqual(recovery[0].read_bytes(), original)

    def test_failed_publication_restores_original(self):
        path = self.make_track()
        original = path.read_bytes()
        if os.name == "nt":
            with patch.object(app, "windows_replace_file", side_effect=OSError("simulated failure")):
                with self.assertRaises(OSError):
                    app.update_track(path, title="Edited")
        else:
            publish = app.publish_new_file

            def fail_publication(staged, destination):
                if staged.name == "updated.tmp":
                    raise OSError("simulated publication failure")
                return publish(staged, destination)

            with patch.object(app, "publish_new_file", side_effect=fail_publication):
                with self.assertRaises(OSError):
                    app.update_track(path, title="Edited")
        self.assertEqual(path.read_bytes(), original)
        self.assert_no_staging()

    @unittest.skipUnless(os.name == "nt", "Windows native replacement")
    def test_native_partial_failure_restores_missing_destination(self):
        path = self.make_track()
        original = path.read_bytes()

        def partial_failure(staged, destination, backup):
            destination.rename(backup)
            raise OSError("simulated native partial failure")

        with patch.object(app, "windows_replace_file", side_effect=partial_failure):
            with self.assertRaises(OSError):
                app.update_track(path, title="Edited")
        self.assertEqual(path.read_bytes(), original)
        self.assert_no_staging()

    @unittest.skipUnless(os.name == "nt", "NTFS streams and security")
    def test_windows_preserves_named_streams_and_filesystem_metadata(self):
        import ctypes

        path = self.make_track()
        streams = {":synthetic": b"arbitrary data", ":other": bytes(range(256))}
        for stream, data in streams.items():
            Path(str(path) + stream).write_bytes(data)
        # Exercise a non-default attribute in addition to the DACL, owner,
        # creation time, and streams checked by the metadata fingerprint.
        self.assertTrue(ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x22))
        metadata = app.windows_file_metadata(path)
        self.assertEqual(len(metadata[-1]), 2)
        app.update_track(path, title="Edited")
        self.assertEqual(app.windows_file_metadata(path), metadata)
        for stream, data in streams.items():
            self.assertEqual(Path(str(path) + stream).read_bytes(), data)
        self.assertEqual(app.probe_track(path)["title"], "Edited")
        self.assert_no_staging()

    @unittest.skipUnless(os.name == "nt" and shutil.which("icacls"), "Windows ACL tooling")
    def test_windows_preserves_explicit_acl(self):
        path = self.make_track()
        original = app.windows_file_metadata(path)
        app.run_tool(["icacls", str(path), "/inheritance:d"], timeout=10)
        app.run_tool(["icacls", str(path), "/grant", "*S-1-5-32-545:(R)"], timeout=10)
        changed = app.windows_file_metadata(path)
        if changed[2] == original[2]:
            self.skipTest("Filesystem did not expose a distinct ACL for the synthetic file")
        app.update_track(path, title="Edited")
        self.assertEqual(app.windows_file_metadata(path), changed)
        self.assert_no_staging()

    @unittest.skipUnless(os.name == "nt", "Windows metadata verification")
    def test_unverified_filesystem_metadata_retains_original_recovery(self):
        path = self.make_track()
        original = path.read_bytes()
        metadata = app.windows_file_metadata

        def inconsistent_metadata(candidate):
            value = metadata(candidate)
            if candidate == path and app.probe_track(path)["title"] == "Edited":
                return (value[0] ^ 0x2, *value[1:])
            return value

        with patch.object(app, "windows_file_metadata", side_effect=inconsistent_metadata):
            with self.assertRaisesRegex(RuntimeError, "preserve filesystem metadata"):
                app.update_track(path, title="Edited")
        recovery = app.recovery_files(self.library)
        self.assertEqual(len(recovery), 1)
        self.assertEqual(recovery[0].read_bytes(), original)

    @unittest.skipUnless(os.name == "nt", "Windows native replacement")
    def test_interrupted_replacement_keeps_track_at_expected_path(self):
        script = """
import os, sys
from pathlib import Path
import SpotifyMP3 as app
path, staged, when = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
replace = app.windows_replace_file
def interrupt(source, destination, backup):
    if when == 'before':
        os._exit(86)
    replace(source, destination, backup)
    os._exit(86)
app.windows_replace_file = interrupt
app.replace_protected_file(staged, path, app.file_signature(path), app.file_digest(path))
"""
        for when in ("before", "after"):
            with self.subTest(when=when):
                path = self.make_track(f"{when}.mp3")
                original = path.read_bytes()
                staged = self.make_track(f"{when}-edit.mp3", pictures=True)
                updated = staged.read_bytes()
                result = subprocess.run([sys.executable, "-B", "-c", script,
                                         str(path), str(staged), when],
                                        cwd=Path(app.__file__).parent, timeout=30)
                self.assertEqual(result.returncode, 86)
                self.assertTrue(path.exists())
                self.assertEqual(path.read_bytes(), original if when == "before" else updated)
                if when == "after":
                    recovery = app.recovery_files(self.library)
                    self.assertEqual(len(recovery), 1)
                    self.assertEqual(recovery[0].read_bytes(), original)

    def test_previous_interruption_detects_recoverable_missing_track(self):
        path = self.make_track()
        original = path.read_bytes()
        recovery = self.library / ".spotify_recovery_interrupted"
        recovery.mkdir()
        backup = recovery / path.with_suffix(".bak").name
        path.rename(backup)
        self.assertEqual(app.recovery_files(self.library), [backup])
        self.assertEqual(backup.read_bytes(), original)
        self.assertFalse(path.exists())

    def test_two_concurrent_edits_cannot_both_publish(self):
        path = self.make_track()
        signature = app.file_signature(path)
        digest = app.file_digest(path)
        barrier = threading.Barrier(2)
        results = queue.Queue()

        def synchronize(message):
            if message == "Replacing original MP3…":
                barrier.wait(timeout=30)

        def edit(title):
            try:
                app.update_track(path, title=title, expected_signature=signature,
                                 expected_digest=digest, status=synchronize)
                results.put((title, None))
            except Exception as error:
                results.put((title, error))

        threads = [threading.Thread(target=edit, args=(title,)) for title in ("First", "Second")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
            self.assertFalse(thread.is_alive())
        outcomes = [results.get_nowait() for _ in threads]
        winners = [title for title, error in outcomes if error is None]
        self.assertEqual(len(winners), 1, outcomes)
        self.assertEqual(app.probe_track(path)["title"], winners[0])
        self.assert_no_staging()

    def test_mocked_preparation_retry_and_creation_collision(self):
        run_tool = app.run_tool
        calls = []

        def fake_download(command, **kwargs):
            if command[0] != "yt-dlp":
                return run_tool(command, **kwargs)
            calls.append(command)
            folder = kwargs["cwd"]
            for name, source in (("preview.wav", self.audio), ("preview.jpg", self.front)):
                shutil.copyfile(source, folder / name)
            (folder / "preview.info.json").write_text(json.dumps({
                "id": "abcdefghijk", "ext": "wav", "artists": ["A", "B"], "track": "Synthetic"
            }), encoding="utf-8")

        with patch.object(app, "run_tool", side_effect=fake_download):
            with patch.object(app, "render_cover_preview_pair", side_effect=OSError("Popup unavailable")):
                draft = app.load_video_details("https://youtu.be/abcdefghijk")
            self.addCleanup(app.release_prepared, draft)
            self.assertEqual(list(self.library.iterdir()), [])
            self.assertTrue(draft["png"])
            self.assertIsNone(draft["expanded"])
            with self.assertRaises((OSError, subprocess.SubprocessError)):
                app.save_prepared(draft, self.library, custom_cover=self.library / "missing.jpg")
            self.assertTrue(draft["audio"].exists())
            self.assert_no_staging()
            encode = app.make_mp3

            def wrong_cover(audio, jpg, staged, artist, title):
                self.assertNotEqual(staged.suffix, ".mp3")
                encode(audio, self.back, staged, artist, title)

            with patch.object(app, "make_mp3", wrong_cover):
                with self.assertRaisesRegex(ValueError, "verify"):
                    app.save_prepared(draft, self.library)
            self.assertEqual(list(self.library.iterdir()), [])
            destination = self.library / "Beyoncé - 東京 [abcdefghijk].mp3"

            def competing_creation(message):
                if message == "Saving MP3…":
                    destination.write_bytes(b"existing file")

            with self.assertRaises(FileExistsError):
                app.save_prepared(draft, self.library, artist_override="Beyoncé", title_override="東京",
                                  status=competing_creation)
            self.assertEqual(destination.read_bytes(), b"existing file")
            destination.unlink()
            created = app.save_prepared(draft, self.library, artist_override="Beyoncé", title_override="東京")
            info = app.probe_track(created)
            self.assertEqual((info["artist"], info["title"]), ("Beyoncé", "東京"))
            self.assertEqual(len(info["cover_indices"]), 1)
            self.assertEqual(len(calls), 1)
            self.assertIn("--ignore-config", calls[0])
            self.assertIn("--no-playlist", calls[0])
            with self.assertRaises(FileExistsError):
                app.save_prepared(draft, self.library, artist_override="Beyoncé", title_override="東京")
            draft_folder = draft["audio"].parent
            app.release_prepared(draft)
            self.assertFalse(draft_folder.exists())
        self.assert_no_staging()

    def test_cli_verifies_before_publication_and_refuses_collisions(self):
        run_tool = app.run_tool
        destination = self.library / "Artist - Synthetic [abcdefghijk].mp3"

        def fake_download(command, **kwargs):
            if command[0] != "yt-dlp":
                return run_tool(command, **kwargs)
            folder = kwargs["cwd"]
            shutil.copyfile(self.audio, folder / "source.wav")
            (folder / "source.info.json").write_text(json.dumps({
                "id": "abcdefghijk", "ext": "wav", "artist": "Artist", "track": "Synthetic"
            }), encoding="utf-8")

        def competing_creation(message):
            if message == "Saving MP3…":
                destination.write_bytes(b"existing file")

        with patch.object(app, "run_tool", side_effect=fake_download):
            with patch.object(app, "track_stream_hashes", return_value=("audio", "wrong cover")):
                with self.assertRaisesRegex(ValueError, "verify"):
                    app.save("https://youtu.be/abcdefghijk", self.library, custom_cover=self.front)
                self.assertFalse(destination.exists())
                self.assert_no_staging()
            with self.assertRaises(FileExistsError):
                app.save("https://youtu.be/abcdefghijk", self.library, custom_cover=self.front,
                         status=competing_creation)
            self.assertEqual(destination.read_bytes(), b"existing file")
            destination.unlink()
            self.assertEqual(app.save("https://youtu.be/abcdefghijk", self.library,
                                      custom_cover=self.front), destination)
        self.assertEqual(app.probe_track(destination)["title"], "Synthetic")
        self.assert_no_staging()

    @unittest.skipUnless(shutil.which("ffplay"), "FFplay is required")
    def test_gui_player_follows_draft_creation_selection_and_edit(self):
        import tkinter as tk

        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk desktop unavailable: {error}")
        root.withdraw()
        output = self.library / "library"
        output.mkdir()
        config = self.library / "settings.json"
        app.store_output_folder(config, output)
        source = self.library / "source.wav"
        app.ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=12", str(source))
        thumbnail = self.library / "thumbnail.jpg"
        app.ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240",
                   "-frames:v", "1", str(thumbnail))
        gui = app.SpotifyMP3App(root, config)
        gui.messagebox = Mock()
        run_tool = app.run_tool
        retrievals = []

        def fake_download(command, **kwargs):
            if command[0] != "yt-dlp":
                return run_tool(command, **kwargs)
            retrievals.append(command)
            folder = kwargs["cwd"]
            shutil.copyfile(source, folder / "preview.wav")
            shutil.copyfile(thumbnail, folder / "preview.jpg")
            (folder / "preview.info.json").write_text(json.dumps({
                "id": "abcdefghijk", "ext": "wav", "artist": "Artist", "track": "Synthetic"
            }), encoding="utf-8")

        def wait_for(predicate, timeout=15):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                root.update()
                if predicate():
                    return
                time.sleep(0.05)
            self.fail(f"GUI state timed out: {gui.status_var.get()}, {gui.player.error}")

        try:
            with (patch.object(app, "run_tool", side_effect=fake_download),
                  patch.object(app, "dependency_commands", return_value=[]),
                  patch.dict(os.environ, {"SDL_AUDIODRIVER": "dummy"})):
                wait_for(lambda: not gui.refreshing)
                self.assertFalse(gui.song_form.grid_info())
                self.assertTrue(gui.choose_library_button.pack_info())
                alternate = self.library / "alternate"
                alternate.mkdir()
                alternate_track = self.make_track()
                alternate_track = alternate_track.rename(alternate / alternate_track.name)
                with patch.object(gui.dialog, "askdirectory", return_value=str(alternate)) as chooser:
                    gui.choose_library_button.invoke()
                    chooser.assert_called_once()
                wait_for(lambda: not gui.refreshing)
                self.assertEqual(list(gui.tracks.values()), [alternate_track])
                self.assertEqual(app.load_output_folder(config), alternate)
                with patch.object(app, "open_path") as open_folder:
                    gui.open_folder_button.invoke()
                    open_folder.assert_called_once_with(alternate)
                self.assertEqual(app.load_output_folder(config), alternate)
                with patch.object(gui.dialog, "askdirectory", return_value=str(output)):
                    gui.choose_library_button.invoke()
                wait_for(lambda: not gui.refreshing)
                link = "https://youtu.be/abcdefghijk"
                gui.url_var.set(link)
                self.assertFalse(gui.song_form.grid_info())
                cancelled_folders = []

                def wait_for_cancel(command, **kwargs):
                    self.assertEqual(command[0], "yt-dlp")
                    cancelled_folders.append(kwargs["cwd"])
                    app.tool_context.cancel.wait(5)
                    app.check_cancelled()
                    raise AssertionError("Preview worker did not receive cancellation")

                with patch.object(app, "run_tool", side_effect=wait_for_cancel):
                    gui.start_preview()
                    self.assertTrue(gui.cancel_preview_button.grid_info())
                    self.assertFalse(gui.load_button.grid_info())
                    gui.cancel_preview_button.invoke()
                    self.assertTrue(gui.cancel_preview_button.instate(["disabled"]))
                    wait_for(lambda: not gui.busy)
                self.assertEqual(gui.url_var.get(), link)
                self.assertTrue(cancelled_folders)
                self.assertFalse(cancelled_folders[0].exists())
                self.assertFalse(gui.cancel_preview_button.grid_info())
                self.assertTrue(gui.load_button.grid_info())
                gui.start_preview()
                self.assertFalse(gui.cancel_preview_button.instate(["disabled"]))
                self.assertFalse(gui.song_form.grid_info())
                self.assertTrue(gui.choose_library_button.instate(("disabled",)))
                wait_for(lambda: not gui.busy)
                self.assertTrue(gui.song_form.grid_info())
                self.assertTrue(gui.choose_library_button.pack_info())
                with (patch.object(gui, "_show_expanded_cover") as popup,
                      patch.object(gui, "_start_worker") as worker):
                    gui.expand_cover()
                    popup.assert_called_once_with(gui.video_preview["expanded"])
                    self.assertTrue(gui.video_preview["expanded"].startswith(b"\x89PNG"))
                    worker.assert_not_called()
                    self.assertFalse(gui.busy)
                draft = gui.video_preview["audio"]
                self.assertEqual(gui.player.path, draft)
                self.assertIsNone(gui.player.process)
                self.assertEqual(len(gui.player_buttons), 3)
                self.assertEqual(gui.player_row.master, gui.cover_row.master)
                self.assertEqual(gui.player_row.grid_info()["row"], gui.cover_row.grid_info()["row"])
                self.assertGreater(gui.player_row.grid_info()["column"], gui.cover_row.grid_info()["column"])
                transport = gui.player_play.master
                self.assertEqual(transport.grid_info()["columnspan"], 3)
                self.assertEqual(transport.grid_info()["sticky"], "")
                self.assertEqual(gui.player_elapsed.grid_info()["column"], 0)
                self.assertEqual(gui.player_scale.grid_info()["column"], 1)
                self.assertEqual(gui.player_total.grid_info()["column"], 2)
                self.assertEqual(gui.player_elapsed.cget("text"), "0:00")
                self.assertEqual(gui.player_total.cget("text"), app.playback_time(gui.player.duration))
                self.assertFalse(gui.player_error.grid_info())
                gui.player.error = "Playback failed. Check the audio file and output device. " + "Diagnostic " * 40
                gui._sync_player()
                wait_for(lambda: root.minsize()[1] >= gui.panel.winfo_reqheight())
                self.assertTrue(gui.player_error.grid_info())
                self.assertLessEqual(len(gui.player_error.cget("text")), 100)
                self.assertGreaterEqual(root.minsize()[1], gui.panel.winfo_reqheight())
                gui.player.error = ""
                gui._sync_player()
                root.update()
                self.assertFalse(gui.player_error.grid_info())
                play_image = str(gui.player_play.icons[0])
                pause_image = str(gui.pause_icons[0])
                self.assertEqual(str(gui.player_play.cget("image")[0]), play_image)
                self.assertEqual(list(output.iterdir()), [])
                gui.player_play.invoke()
                wait_for(lambda: gui.player.position > 0.2)
                self.assertEqual(str(gui.player_play.cget("image")[0]), pause_image)
                self.assertEqual(gui.player_play.cget("text"), "Pause")
                gui.player_forward.invoke()
                wait_for(lambda: gui.player.position > 10.2)
                gui.player_back.invoke()
                wait_for(lambda: 0 < gui.player.position < 2)
                gui.player_play.invoke()
                self.assertIsNone(gui.player.process)
                self.assertEqual(str(gui.player_play.cget("image")[0]), play_image)
                self.assertEqual(gui.player_play.cget("text"), "Play")
                gui.player_scale.set(gui.player.duration - 0.5)
                gui.player_play.invoke()
                wait_for(lambda: gui.player.process is None)
                self.assertEqual(gui.player.error, "")
                self.assertEqual(gui.player.position, gui.player.duration)
                self.assertEqual(str(gui.player_play.cget("image")[0]), play_image)
                gui.player_scale.set(6)
                self.assertAlmostEqual(gui.player.position, 6, places=1)
                gui.player_play.invoke()
                wait_for(lambda: gui.player.position > 6.2)
                process = gui.player.process
                event = SimpleNamespace(x=0, y=0)
                with patch.object(gui.player_scale, "get", side_effect=(3, 8, 9)):
                    gui._begin_seek(event)
                    gui._drag_seek(event)
                    gui.player.poll()
                    gui._sync_player()
                    self.assertEqual(gui.player_position.get(), 8)
                    self.assertIs(gui.player.process, process)
                    gui._end_seek(event)
                self.assertIsNot(gui.player.process, process)
                wait_for(lambda: gui.player.position > 9.2)
                gui.set_folder(self.library / "draft destination")
                self.assertIsNone(gui.player.process)
                self.assertEqual(gui.player.path, draft)
                self.assertEqual(gui.player.position, 0)
                wait_for(lambda: not gui.refreshing)
                gui.set_folder(output)
                wait_for(lambda: not gui.refreshing)
                gui.player_play.invoke()
                wait_for(lambda: gui.player.position > 0.2)
                gui.start_download()
                self.assertIsNone(gui.player.process)
                wait_for(lambda: not gui.busy and not gui.refreshing)
                saved = next(output.glob("*.mp3"))
                self.assertIsNone(gui.player.path)
                self.assertFalse(gui.song_form.grid_info())
                self.assertTrue(gui.choose_library_button.pack_info())
                self.assertEqual(str(gui.player_play.cget("image")[0]), play_image)
                self.assertFalse(draft.parent.exists())
                self.assertEqual(len(retrievals), 1)
                self.assertIsNone(gui.player.process)
                row = next(iter(gui.tracks))
                gui.tree.selection_set(row)
                gui.select_track()
                wait_for(lambda: not gui.busy and gui.editing_path == saved)
                self.assertIsNone(gui.player.process)
                self.assertEqual(gui.player.path, saved)
                with (patch.object(gui, "_show_expanded_cover") as popup,
                      patch.object(gui, "_start_worker") as worker):
                    gui.expand_cover()
                    popup.assert_called_once_with(gui.selected_track.info["expanded"])
                    worker.assert_not_called()
                    self.assertFalse(gui.busy)
                self.assertTrue(gui.song_form.grid_info())
                self.assertTrue(gui.choose_library_button.pack_info())
                gui.player_play.invoke()
                wait_for(lambda: gui.player.position > 0.2)
                self.assertTrue(gui.download_button.instate(["disabled"]))
                cover_stream = gui.selected_track.info["front_cover"]
                jpeg = app.ffmpeg(
                    "-i", str(saved), "-map", f"0:{cover_stream}", "-c:v", "copy",
                    "-f", "image2pipe", "-",
                ).stdout
                identical = self.library / "identical.jpg"
                identical.write_bytes(jpeg)
                with patch.object(gui.dialog, "askopenfilename", return_value=str(identical)):
                    gui.browse_cover_button.invoke()
                    wait_for(lambda: not gui.busy)
                identical_cover = gui.custom_cover
                self.assertIsNotNone(identical_cover)
                self.assertEqual(gui.cover_mode.get(), gui.CUSTOM)
                self.assertTrue(gui.download_button.instate(["disabled"]))
                with patch.object(gui.dialog, "askopenfilename", return_value=str(self.custom)):
                    gui.browse_cover_button.invoke()
                    wait_for(lambda: not gui.busy)
                self.assertFalse(gui.download_button.instate(["disabled"]))
                gui.undo_edit(event=object())
                self.assertIs(gui.custom_cover, identical_cover)
                self.assertTrue(gui.download_button.instate(["disabled"]))
                gui.redo_edit(event=object())
                self.assertEqual(gui.custom_cover.label, self.custom.name)
                gui.cover_mode.set(gui.KEEP)
                gui._cover_changed()
                self.assertTrue(gui.download_button.instate(["disabled"]))
                gui.title_var.set("  ")
                self.assertTrue(gui.download_button.instate(["disabled"]))
                gui.title_var.set("Edited")
                self.assertFalse(gui.download_button.instate(["disabled"]))
                gui.title_var.set("Synthetic")
                self.assertTrue(gui.download_button.instate(["disabled"]))
                gui.title_var.set("Edited")
                gui.undo_edit(event=object())
                self.assertEqual(gui.title_var.get(), "Synthetic")
                self.assertTrue(gui.download_button.instate(["disabled"]))
                gui.redo_edit(event=object())
                self.assertEqual(gui.title_var.get(), "Edited")
                self.assertFalse(gui.download_button.instate(["disabled"]))
                gui.undo_edit(event=object())
                gui.title_var.set("Edited")
                self.assertFalse(gui.redo_edits)
                with patch.object(gui.dialog, "askopenfilename", return_value=str(identical)):
                    gui.browse_cover_button.invoke()
                    wait_for(lambda: not gui.busy)
                self.assertTrue(gui.download_button.instate(["!disabled"]))
                gui.start_edit()
                self.assertIsNone(gui.player.process)
                wait_for(lambda: not gui.busy and not gui.refreshing)
                saved_info = app.probe_track(saved)
                self.assertEqual(saved_info["title"], "Edited")
                saved_cover = app.track_stream_hashes(saved, [saved_info["front_cover"]])[1]
                self.assertEqual(saved_cover, app.file_digest(identical).hex())
                self.assertIsNone(gui.player.path)
                self.assertFalse(gui.song_form.grid_info())
                gui.messagebox.showerror.assert_not_called()

                gui.tree.selection_set(next(iter(gui.tracks)))
                gui.select_track()
                wait_for(lambda: not gui.busy and gui.editing_path == saved)
                gui.player_play.invoke()
                wait_for(lambda: gui.player.position > 0.2)
                gui.clear_workspace()
                self.assertIsNone(gui.player.process)
                self.assertIsNone(gui.player.path)
                self.assertFalse(gui.song_form.grid_info())
                gui.tree.selection_set(next(iter(gui.tracks)))
                gui.select_track()
                wait_for(lambda: not gui.busy and gui.editing_path == saved)
                gui.player_play.invoke()
                wait_for(lambda: gui.player.position > 0.2)
                gui.set_folder(self.library / "other")
                self.assertIsNone(gui.player.process)
                self.assertIsNone(gui.player.path)
                self.assertFalse(gui.song_form.grid_info())
                self.assertTrue(gui.choose_library_button.pack_info())
                wait_for(lambda: not gui.refreshing)
        finally:
            gui._finish_close()

    def test_cover_workers_return_results_without_tk(self):
        worker = SimpleNamespace(messages=queue.Queue())
        thread = threading.Thread(target=app.SpotifyMP3App._cover_worker,
                                  args=(worker, self.front, "test"))
        thread.start()
        thread.join(timeout=40)
        self.assertFalse(thread.is_alive())
        kind, cover = worker.messages.get_nowait()
        self.assertEqual(kind, "cover_complete")
        self.assertTrue(cover.preview.startswith(b"\x89PNG"))
        self.assertTrue(cover.expanded.startswith(b"\x89PNG"))

    def test_cover_preview_failure_keeps_usable_artwork(self):
        with patch.object(app, "render_cover_preview_pair", side_effect=OSError("Popup unavailable")):
            cover = app.prepare_custom_cover(self.front, self.front.name)
        self.assertTrue(cover.preview.startswith(b"\x89PNG"))
        self.assertIsNone(cover.expanded)

        with patch.object(app, "render_cover_previews", side_effect=OSError("Previews unavailable")):
            cover = app.prepare_custom_cover(self.front, self.front.name)
        self.assertTrue(cover.jpeg.startswith(b"\xff\xd8"))
        self.assertFalse(cover.preview)
        self.assertIsNone(cover.expanded)

    def test_expanded_cover_zoom_and_dismissal(self):
        import tkinter as tk
        from tkinter import ttk

        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk desktop unavailable: {error}")
        try:
            root.withdraw()
            gui = SimpleNamespace(root=root, tk=tk, ttk=ttk, line="#888888", bg="#ffffff")
            gui._url_icon = lambda kind, color: app.SpotifyMP3App._url_icon(gui, kind, color)
            _, expanded = app.render_cover_previews(self.front)
            app.SpotifyMP3App._show_expanded_cover(gui, expanded)
            root.update()
            popup = next(widget for widget in root.winfo_children() if isinstance(widget, tk.Toplevel))
            canvas = next(widget for widget in popup.winfo_children() if isinstance(widget, tk.Canvas))
            item, = canvas.find_all()
            normal = canvas.itemcget(item, "image")
            canvas.event_generate("<ButtonRelease-1>", x=10, y=10)
            zoomed = canvas.itemcget(item, "image")
            self.assertNotEqual(zoomed, normal)
            self.assertEqual(canvas.coords(item), [-20.0, -20.0])
            canvas.event_generate("<ButtonPress-1>", x=10, y=10)
            canvas.event_generate("<B1-Motion>", x=35, y=27)
            canvas.event_generate("<ButtonRelease-1>", x=35, y=27)
            self.assertEqual(canvas.itemcget(item, "image"), zoomed)
            self.assertEqual(canvas.coords(item), [0.0, -3.0])
            canvas.event_generate("<ButtonRelease-1>", x=10, y=10)
            self.assertEqual(canvas.itemcget(item, "image"), normal)
            self.assertEqual(canvas.coords(item), [0.0, 0.0])
            popup.event_generate("<ButtonPress-1>", x=-5, y=-5,
                                 rootx=popup.winfo_rootx() - 5, rooty=popup.winfo_rooty() - 5)
            self.assertFalse(popup.winfo_exists())

            app.SpotifyMP3App._show_expanded_cover(gui, expanded)
            root.update()
            popup = next(widget for widget in root.winfo_children() if isinstance(widget, tk.Toplevel))
            self.assertIs(popup.focus_displayof(), popup)
            popup.event_generate("<Escape>")
            self.assertFalse(popup.winfo_exists())
            self.assertIsNone(root.grab_current())
        finally:
            root.destroy()

    def test_library_worker_returns_bounded_batches_and_recovery_paths(self):
        for index in range(125):
            (self.library / f"Track {index:03}.mp3").write_bytes(b"synthetic")
        recovery = self.library / ".spotify_recovery_example"
        recovery.mkdir()
        backup = recovery / "missing.bak"
        backup.write_bytes(b"original")
        worker = SimpleNamespace(scan_generation=1, messages=queue.Queue(),
                                 _scan_tags=lambda *_args: None)
        thread = threading.Thread(target=app.SpotifyMP3App._scan_library,
                                  args=(worker, 1, self.library, {}, "track", False))
        thread.start()
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        rows = []
        while True:
            kind, data = worker.messages.get_nowait()
            if kind == "folder_complete":
                self.assertEqual(data, (1, 125, [backup]))
                break
            self.assertEqual(kind, "folder_batch")
            self.assertLessEqual(len(data[1]), 50)
            rows.extend(data[1])
        self.assertEqual(len(rows), 125)
        self.assertEqual([row[3] for row in rows], sorted(row[3] for row in rows))


class WorkspaceTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows sharing semantics")
    def test_discard_locked_draft_retries_without_reusing_old_audio(self):
        gui = object.__new__(app.SpotifyMP3App)
        gui.pending_cleanup = []
        with tempfile.TemporaryDirectory() as root:
            temp = tempfile.TemporaryDirectory(dir=root)
            gui.video_preview = {"temp": temp}
            with (Path(temp.name) / "audio.wav").open("wb"):
                gui._discard_prepared()
                self.assertIsNone(gui.video_preview)
                self.assertEqual(gui.pending_cleanup, [temp])
            gui._discard_prepared()
            self.assertEqual(gui.pending_cleanup, [])
            self.assertFalse(Path(temp.name).exists())

    def test_failed_preparation_preserves_error_and_reports_locked_folder_on_close(self):
        gui = object.__new__(app.SpotifyMP3App)
        gui.messages = queue.Queue()
        gui.root = Mock()
        gui.progress = Mock()
        gui._clear_player = Mock()
        gui.messagebox = Mock()
        gui.pending_cleanup = []
        gui.video_preview = None
        gui.closing = True
        with tempfile.TemporaryDirectory() as root:
            temp = tempfile.TemporaryDirectory(dir=root)
            with (patch.object(app.tempfile, "TemporaryDirectory", return_value=temp),
                  patch.object(app, "run_tool", side_effect=ValueError("download failed")),
                  patch.object(temp, "cleanup", side_effect=PermissionError("locked"))):
                gui._preview_worker("https://youtu.be/abcdefghijk")
                self.assertEqual(gui.messages.get_nowait()[0], "status")
                self.assertEqual(gui.messages.get_nowait(), ("retained_temp", temp))
                self.assertEqual(gui.messages.get_nowait(), ("error", "download failed"))
                gui.messages.put(("retained_temp", temp))
                gui.messages.put(("error", "download failed"))
                gui._poll_messages()
                self.assertIn(temp.name, gui.messagebox.showwarning.call_args.args[1])
                gui.root.destroy.assert_called_once()
            temp.cleanup()

    def test_short_links_require_one_video(self):
        for url in ("https://youtu.be/abcdefghijk/?t=12", "https://youtube.com/watch?v=abcdefghijk",
                    "https://music.youtube.com/watch?v=abcdefghijk&list=x",
                    *(f"https://youtube.com/{kind}/abcdefghijk" for kind in ("live", "shorts", "embed"))):
            self.assertEqual(app.video_id(url), "abcdefghijk")
        with self.assertRaises(ValueError):
            app.video_id("https://youtu.be/abcdefghijk/extra")

    def test_locked_draft_does_not_stop_polling_and_retries_on_close(self):
        gui = object.__new__(app.SpotifyMP3App)
        gui.root = Mock()
        gui.progress = Mock()
        gui._clear_player = Mock()
        gui.messagebox = Mock()
        gui.status_var = Mock()
        gui.pending_recoveries = []
        gui.pending_cleanup = []
        gui.closing = False
        gui.selected_track = gui.video_preview = None
        gui._current_video_key = lambda: None
        gui._set_busy = Mock()
        gui.messages = queue.Queue()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        gui.messages.put(("preview_complete", {"temp": temp, "key": "abcdefghijk"}))
        gui.messages.put(("status", "Next message"))
        with patch.object(temp, "cleanup", side_effect=PermissionError("locked")):
            gui._poll_messages()
        gui.root.after.assert_called_once()
        gui.status_var.set.assert_called_with("Next message")
        gui._set_busy.assert_called_with(False)
        self.assertTrue(Path(temp.name).exists())
        gui._finish_close()
        self.assertFalse(Path(temp.name).exists())
        gui.root.destroy.assert_called_once()


class PlaybackTests(unittest.TestCase):
    def test_seek_bounds_and_unavailable_player(self):
        player = app.AudioPlayer()
        with patch.object(app.shutil, "which", return_value=None):
            player.load(Path("example.mp3"), "Example", (30, 0))
        self.assertIn("FFplay", player.error)
        player.play()
        self.assertIsNone(player.process)
        with patch.object(app.shutil, "which", return_value="ffplay"):
            player.load(Path("example.mp3"), "Example", (30, 0))
        player.seek(10)
        self.assertEqual(player.position, 10)
        player.seek(40)
        self.assertEqual(player.position, 30)
        player.seek(-10)
        self.assertEqual(player.position, 0)
        with patch.object(app.sp, "Popen", side_effect=OSError("missing device")):
            player.play()
        self.assertIn("missing device", player.error)
        player.clear()
        self.assertIsNone(player.path)

    @unittest.skipUnless(all(shutil.which(tool) for tool in ("ffmpeg", "ffprobe", "ffplay")),
                         "FFmpeg, FFprobe and FFplay are required")
    def test_real_player_transport_and_file_release(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "音楽 with spaces.mp3"
            app.ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=12", str(path))
            timing = app.inspect_playback(path)
            digest = app.file_digest(path)
            player = app.AudioPlayer()
            self.addCleanup(player.clear)

            def wait_for(predicate, timeout=5):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    player.poll()
                    if predicate():
                        return
                    time.sleep(0.05)
                self.fail(f"Playback did not reach expected state: {player.position}, {player.error}")

            # Exercise real decoding and clocks without playing sound on the user's speakers.
            with patch.dict(os.environ, {"SDL_AUDIODRIVER": "dummy"}):
                player.load(path, "Synthetic", timing)
                self.assertIsNone(player.process)
                player.play()
                wait_for(lambda: player.position > 0.2)
                player.seek(10)
                wait_for(lambda: player.position > 10.2)
                player.pause()
                self.assertIsNone(player.process)
                self.assertGreater(player.position, 10)
                player.seek(2)
                self.assertIsNone(player.process)
                player.play()
                wait_for(lambda: player.position > 2.2)
                player.stop()
                self.assertEqual(player.position, 0)
                player.seek(player.duration - 0.5)
                player.play()
                wait_for(lambda: player.process is None)
                self.assertEqual(player.error, "")
                self.assertEqual(player.position, player.duration)
                player.play()
                wait_for(lambda: 0 < player.position < 2)
                player.clear()
            self.assertEqual(app.file_digest(path), digest)
            with patch.dict(os.environ, {"SDL_AUDIODRIVER": "spotify_mp3_invalid_device"}):
                player.load(path, "Unavailable device", timing)
                player.play()
                wait_for(lambda: player.process is None)
                self.assertIn("audio file and output device", player.error)
            path.rename(path.with_name("released.mp3"))
            with patch.dict(os.environ, {"SDL_AUDIODRIVER": "dummy"}):
                player.load(path, "Missing", timing)
                player.play()
                wait_for(lambda: player.process is None)
                self.assertTrue(player.error)


class SubprocessTests(unittest.TestCase):
    def test_timeout_stops_stalled_child(self):
        start = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            app.run_tool([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.25)
        self.assertLess(time.monotonic() - start, 15)

    def test_cancellation_stops_child_and_worker_returns(self):
        cancel = threading.Event()
        results = queue.Queue()
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / "started"

            def run():
                app.tool_context.cancel = cancel
                try:
                    app.run_tool([sys.executable, "-c", "import pathlib, sys, time; "
                                  "pathlib.Path(sys.argv[1]).touch(); time.sleep(30)", str(marker)])
                except Exception as error:
                    results.put(error)
                finally:
                    del app.tool_context.cancel

            thread = threading.Thread(target=run)
            thread.start()
            try:
                deadline = time.monotonic() + 5
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(marker.exists())
            finally:
                cancel.set()
                thread.join(timeout=15)
            self.assertFalse(thread.is_alive())
            self.assertIsInstance(results.get_nowait(), app.OperationCancelled)

    def test_cli_timeout_returns_to_prompt(self):
        with (tempfile.TemporaryDirectory() as temporary,
              patch.object(app.shutil, "which", return_value="installed"),
              patch.object(app, "choose_output_folder", return_value=Path(temporary)),
              patch.object(app, "choose_cover", return_value=None),
              patch.object(app, "save", side_effect=subprocess.TimeoutExpired(["ffmpeg"], 30)),
              patch("builtins.input", side_effect=["https://youtu.be/abcdefghijk", "", "", ""]),
              patch("builtins.print") as output):
            app.cli_main()
        self.assertTrue(any("ffmpeg timed out after 30 seconds" in str(call)
                            for call in output.call_args_list))


if __name__ == "__main__":
    unittest.main()
