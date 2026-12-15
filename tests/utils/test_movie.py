import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import ffmpeg
from PIL import Image

from zou.utils import movie


class MovieTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Generate the source clip once for the whole class. The tests only
        # need a 320x240 clip without soundtrack, and downloading one made
        # the suite depend on an external host.
        cls.source_dir = tempfile.mkdtemp()
        cls.source_path = str(Path(cls.source_dir) / "demo.m4v")
        ffmpeg.input(
            "testsrc=size=320x240:rate=25:duration=2", f="lavfi"
        ).output(
            cls.source_path, vcodec="mpeg4", pix_fmt="yuv420p", an=None
        ).overwrite_output().run(
            quiet=True
        )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.source_dir)

    def setUp(self):
        # Each test works on its own copy: add_empty_soundtrack() rewrites
        # the file in place.
        self.tmpdir = tempfile.mkdtemp()
        self.video_only_path = str(Path(self.tmpdir) / "demo.m4v")
        shutil.copyfile(self.source_path, self.video_only_path)
        # normalize_movie and the other helpers write their outputs to the
        # system temporary folder: keep them in this test's folder, which
        # tearDown removes.
        tempdir = patch.object(tempfile, "tempdir", self.tmpdir)
        tempdir.start()
        self.addCleanup(tempdir.stop)

    def tearDown(self):
        super().tearDown()
        shutil.rmtree(self.tmpdir)

    def test_soundtrack(self):
        filename = "test_soundtrack.m4v"
        video = str(Path(self.tmpdir) / filename)
        shutil.copyfile(self.video_only_path, video)

        self.assertFalse(movie.has_soundtrack(video))
        ret, _, err = movie.add_empty_soundtrack(video)
        self.assertEqual(ret, 0)
        # ffmpeg always writes the stream info to stderr: it is no error.
        self.assertIsNone(err)
        self.assertTrue(movie.has_soundtrack(video))

    def test_generate_tile_when_the_duration_is_underestimated(self):
        # A short reported duration makes the tile filter emit a second
        # sheet: the image2 muxer refuses to write it to a single file.
        with patch.object(movie, "get_movie_duration", return_value=1.0):
            tile_path = movie.generate_tile(self.video_only_path)
        try:
            self.assertEqual(Image.open(tile_path).size[1], 400)
        finally:
            os.remove(tile_path)

    def test_generate_tile_keeps_every_frame_of_a_short_duration(self):
        # cgwire/zou#1248: a probed duration a hair under the frame count
        # must not drop the last frame. 41 frames need 6 rows of 8.
        clip_path = str(Path(self.tmpdir) / "41_frames.m4v")
        ffmpeg.input(
            "testsrc=size=320x240:rate=25", f="lavfi", t=41 / 25
        ).output(
            clip_path, vcodec="mpeg4", pix_fmt="yuv420p", an=None
        ).overwrite_output().run(
            quiet=True
        )
        with patch.object(
            movie, "get_movie_duration", return_value=41 / 25 - 1e-9
        ):
            tile_path = movie.generate_tile(clip_path)
        try:
            self.assertEqual(Image.open(tile_path).size[1], 600)
        finally:
            os.remove(tile_path)

    def test_save_file_keeps_the_dotted_extension(self):
        from werkzeug.datastructures import FileStorage

        with open(self.video_only_path, "rb") as source:
            uploaded = FileStorage(source, filename="clip.webm")
            saved_path = movie.save_file(self.tmpdir, "abc", uploaded)
            other_path = movie.save_file(self.tmpdir, "abc", uploaded)
        self.assertRegex(
            os.path.basename(saved_path), r"^abc_[0-9a-f]{32}\.webm\.tmp$"
        )
        self.assertTrue(os.path.exists(saved_path))
        self.assertNotEqual(saved_path, other_path)

    def test_a_blocked_process_is_killed(self):
        process = subprocess.Popen(
            ["sleep", "60"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        with self.assertRaises(ffmpeg.Error) as raised:
            movie.wait_for_process(process, timeout=0.1)
        self.assertIn(b"stopped after", raised.exception.stderr)
        self.assertIsNotNone(process.returncode)

    def test_a_failed_encoding_leaves_no_movie(self):
        def fail_on_low_def(movie_path, task, target_path, *args, **kwargs):
            Path(target_path).write_bytes(b"partial")
            if "low def" in task:
                raise RuntimeError("killed")

        with patch.object(movie, "has_soundtrack", return_value=True):
            with patch.object(
                movie, "normalize_encoding", side_effect=fail_on_low_def
            ) as encode:
                with self.assertRaises(RuntimeError):
                    movie.normalize_movie(self.video_only_path, 25, 320, 240)
        targets = [call.args[2] for call in encode.call_args_list]
        self.assertEqual(len(targets), 2)
        for target in targets:
            self.assertFalse(os.path.exists(target))

    def test_empty_soundtrack_path_keeps_the_container(self):
        # A four letter extension used to be read as "tmp" then as the
        # whole path prefix, which sent ffmpeg to a folder that does not
        # exist.
        self.assertEqual(
            movie.get_empty_soundtrack_path("/tmp/zou/abc.mov.tmp"),
            "/tmp/zou/abc.mov.tmp_empty_audio.mov",
        )
        self.assertEqual(
            movie.get_empty_soundtrack_path("/tmp/zou/abc.mp4"),
            "/tmp/zou/abc.mp4_empty_audio.mp4",
        )
        # WebM refuses the aac track: the output goes to an mp4 container.
        self.assertEqual(
            movie.get_empty_soundtrack_path("/tmp/zou/abc.webm.tmp"),
            "/tmp/zou/abc.webm.tmp_empty_audio.mp4",
        )
        self.assertEqual(
            movie.get_empty_soundtrack_path("/tmp/zou/abc"),
            "/tmp/zou/abc_empty_audio.mp4",
        )

    def test_soundtrack_of_a_webm_upload(self):
        webm_path = str(Path(self.tmpdir) / "clip.webm.tmp")
        ffmpeg.input(
            "testsrc=size=320x240:rate=25:duration=1", f="lavfi"
        ).output(
            webm_path, vcodec="libvpx", pix_fmt="yuv420p", an=None, f="webm"
        ).overwrite_output().run(
            quiet=True
        )
        self.assertFalse(movie.has_soundtrack(webm_path))

        ret, _, _ = movie.add_empty_soundtrack(webm_path)

        self.assertEqual(ret, 0)
        self.assertTrue(movie.has_soundtrack(webm_path))

    def test_soundtrack_of_a_webm_upload_with_an_odd_width(self):
        # The mp4 container refuses the VP8 video as is, so the retry
        # re-encodes it with libx264, which needs even dimensions.
        webm_path = str(Path(self.tmpdir) / "odd.webm.tmp")
        ffmpeg.input(
            "testsrc=size=321x241:rate=25:duration=1", f="lavfi"
        ).output(
            webm_path, vcodec="libvpx", pix_fmt="yuv420p", an=None, f="webm"
        ).overwrite_output().run(
            quiet=True
        )

        ret, _, _ = movie.add_empty_soundtrack(webm_path)

        self.assertEqual(ret, 0)
        self.assertTrue(movie.has_soundtrack(webm_path))
        self.assertEqual(movie.get_movie_size(webm_path), (322, 242))

    def test_failed_soundtrack_leaves_no_temporary_file(self):
        # Both soundtrack runs fail after a partial write.
        popen = subprocess.Popen

        def failing_soundtrack_run(args, **kwargs):
            if "anullsrc" not in args:
                return popen(args, **kwargs)
            Path(args[-1]).write_bytes(b"partial")
            return SimpleNamespace(
                returncode=1, communicate=lambda timeout: (b"", b"failure")
            )

        with patch.object(
            movie.subprocess, "Popen", side_effect=failing_soundtrack_run
        ):
            ret, _, err = movie.add_empty_soundtrack(self.video_only_path)

        self.assertEqual(ret, 1)
        self.assertTrue(err)
        self.assertFalse(
            os.path.exists(
                movie.get_empty_soundtrack_path(self.video_only_path)
            )
        )

    def test_soundtrack_keeps_every_frame_of_a_movie_with_b_frames(self):
        # cgwire/zou#1310: the duration of an upload can change by a
        # fraction of a millisecond with the silent track, depending on the
        # encoder that wrote it, so the probe of the upload is shortened
        # here. A stream copy cut back to the old duration with -ss dropped
        # the first keyframe, whose dts is negative with B-frames, and every
        # frame up to the next one.
        clip_path = str(Path(self.tmpdir) / "b_frames.mp4")
        ffmpeg.input("testsrc=size=320x240:rate=24", f="lavfi", t=3).output(
            clip_path, vcodec="libx264", pix_fmt="yuv420p", bf=2, g=24, an=None
        ).overwrite_output().run(quiet=True)
        probe = ffmpeg.probe

        def probe_a_shorter_upload(path, **kwargs):
            result = probe(path, **kwargs)
            if path == clip_path:
                duration = float(result["format"]["duration"]) - 0.0003
                result["format"]["duration"] = f"{duration:.6f}"
            return result

        with patch.object(
            movie.ffmpeg, "probe", side_effect=probe_a_shorter_upload
        ):
            ret, _, _ = movie.add_empty_soundtrack(clip_path)

        self.assertEqual(ret, 0)
        self.assertTrue(movie.has_soundtrack(clip_path))
        video = ffmpeg.probe(clip_path, select_streams="v", count_frames=None)
        self.assertEqual(len(video["streams"]), 1)
        self.assertEqual(int(video["streams"][0]["nb_read_frames"]), 72)

    def test_normalize_encoding_rate_control(self):
        """
        The bitrate is the VBV cap with a buffer of the given factor; a
        zero factor keeps a plain average bitrate target.
        """
        calls = []

        def fake_output(*args, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                get_args=lambda: [],
                run_async=lambda **kwargs: SimpleNamespace(
                    returncode=0, communicate=lambda timeout: (None, None)
                ),
            )

        with patch.object(movie.ffmpeg, "output", fake_output):
            movie.normalize_encoding(
                self.video_only_path, "t", "/tmp/out.mp4", 25, 20, 320, 240
            )
            movie.normalize_encoding(
                self.video_only_path,
                "t",
                "/tmp/out.mp4",
                25,
                20,
                320,
                240,
                preset="slow",
                vbv_bufsize_factor=0,
            )
        self.assertEqual(calls[0]["b"], "20M")
        self.assertEqual(calls[0]["maxrate"], "20M")
        self.assertEqual(calls[0]["bufsize"], "40M")
        self.assertEqual(calls[0]["preset"], "medium")
        self.assertEqual(calls[1]["preset"], "slow")
        self.assertNotIn("maxrate", calls[1])
        self.assertNotIn("bufsize", calls[1])

    def get_stream_durations(self, path):
        streams = ffmpeg.probe(path)["streams"]
        return {
            stream["codec_type"]: float(stream["duration"])
            for stream in streams
        }

    def assert_audio_covers_video(self, path):
        # Firefox stalls on the last frames when the audio ends before the
        # video: the normalized audio must run to the end of the video.
        durations = self.get_stream_durations(path)
        self.assertGreaterEqual(durations["audio"], durations["video"] - 0.001)

    def test_normalize_pads_short_audio(self):
        video = str(Path(self.tmpdir) / "short_audio.mp4")
        ffmpeg.output(
            ffmpeg.input("testsrc=size=320x240:rate=25:duration=2", f="lavfi"),
            ffmpeg.input("sine=duration=1.8", f="lavfi"),
            video,
            vcodec="libx264",
            acodec="aac",
            pix_fmt="yuv420p",
        ).overwrite_output().run(quiet=True)

        high, low, _ = movie.normalize_movie(video, 25, 320, 240)
        self.assert_audio_covers_video(high)
        self.assert_audio_covers_video(low)

    def test_normalize_pads_added_soundtrack(self):
        # The silent track added to movies without sound ends a packet short.
        video = str(Path(self.tmpdir) / "no_audio.m4v")
        shutil.copyfile(self.video_only_path, video)

        high, low, _ = movie.normalize_movie(video, 25, 320, 240)
        self.assert_audio_covers_video(high)
        self.assert_audio_covers_video(low)
        self.assertEqual(movie.get_movie_size(high), (320, 240))

    def test_normalize_width_unspecified(self):
        filename = "test_normalize_no_width.m4v"
        video = str(Path(self.tmpdir) / filename)
        shutil.copyfile(self.video_only_path, video)

        width, height = movie.get_movie_size(video)
        normalized, _, _ = movie.normalize_movie(
            video, 5, None, int(height / 2)
        )
        width_norm, height_norm = movie.get_movie_size(normalized)
        self.assertEqual(width / 2, width_norm)
        self.assertEqual(height / 2, height_norm)

    def test_normalize_skip_high_def(self):
        # SKIP_NORMALIZATION_HIGHDEF and the remote normalization ask for
        # the low def version alone: no high def path, a single encoding.
        video = str(Path(self.tmpdir) / "test_normalize_skip_high_def.m4v")
        shutil.copyfile(self.video_only_path, video)

        high_def, low_def, err = movie.normalize_movie(
            video, 5, 320, 240, skip_high_def=True
        )

        self.assertIsNone(high_def)
        self.assertIsNone(err)
        self.assertEqual(movie.get_movie_size(low_def), (1280, 960))
        # No high def movie was encoded.
        self.assertEqual(
            sorted(os.listdir(self.tmpdir)),
            sorted(
                [
                    "demo.m4v",
                    os.path.basename(video),
                    os.path.basename(low_def),
                ]
            ),
        )

    def test_normalize_returns_the_error_of_a_failed_soundtrack(self):
        popen = subprocess.Popen

        def failing_soundtrack_run(args, **kwargs):
            if "anullsrc" not in args:
                return popen(args, **kwargs)
            return SimpleNamespace(
                returncode=1, communicate=lambda timeout: (b"", b"failure")
            )

        with patch.object(
            movie.subprocess, "Popen", side_effect=failing_soundtrack_run
        ):
            high_def, low_def, err = movie.normalize_movie(
                self.video_only_path, 25, 320, 240
            )

        self.assertTrue(err)
        self.assertFalse(os.path.exists(high_def))
        self.assertFalse(os.path.exists(low_def))

    def test_normalize_letterbox(self):
        # A 4:3 source normalized into a 16:9 canvas must be letterboxed
        # (pillarboxed here), not stretched: exact canvas dimensions, black
        # side bars, undistorted content in the center.
        source = str(Path(self.tmpdir) / "test_letterbox_source.m4v")
        ffmpeg.input("color=c=red:s=320x240:d=1", f="lavfi").output(
            source, r=5, vcodec="libx264", pix_fmt="yuv420p"
        ).overwrite_output().run(quiet=True)

        normalized, _, _ = movie.normalize_movie(source, 5, 320, 180)

        width_norm, height_norm = movie.get_movie_size(normalized)
        self.assertEqual(width_norm, 320)
        self.assertEqual(height_norm, 180)

        frame = str(Path(self.tmpdir) / "test_letterbox_frame.png")
        ffmpeg.input(normalized).output(
            frame, vframes=1
        ).overwrite_output().run(quiet=True)
        image = Image.open(frame).convert("RGB")

        # Side bars (4:3 into 16:9 -> 40px pillars) are black...
        left_r, left_g, left_b = image.getpixel((5, 90))
        self.assertLess(left_r + left_g + left_b, 30)
        # ...and the center keeps the undistorted red content.
        center_r, center_g, center_b = image.getpixel((160, 90))
        self.assertGreater(center_r, 150)
        self.assertLess(center_g + center_b, 120)

    def test_normalize_anamorphic_letterbox(self):
        # An anamorphic source (non-square pixels, 2.39 display inside a
        # 16:9 raster) must be de-anamorphed and letterboxed into the 16:9
        # project canvas, not squished to fill it. The tile-size route test
        # cannot catch this distortion, so assert on the pixels here.
        source = "./tests/fixtures/videos/test_preview_small.mp4"
        video = str(Path(self.tmpdir) / "test_anamorphic.mp4")
        shutil.copyfile(source, video)

        normalized, _, _ = movie.normalize_movie(video, 5, 1920, 1080)
        self.assertEqual(movie.get_movie_size(normalized), (1920, 1080))

        frame = str(Path(self.tmpdir) / "test_anamorphic_frame.png")
        ffmpeg.input(normalized).output(
            frame, vframes=1
        ).overwrite_output().run(quiet=True)
        image = Image.open(frame).convert("L")
        width, height = image.size

        # Top band is a black letterbox bar...
        top = image.crop((0, 0, width, 80)).tobytes()
        self.assertLess(sum(top) / len(top), 10)
        # ...while the center keeps the undistorted content.
        mid = image.crop(
            (0, height // 2 - 40, width, height // 2 + 40)
        ).tobytes()
        self.assertGreater(sum(mid) / len(mid), 30)

    def test_concat_demuxer_ignores_timecode_stream(self):
        # Previews exported from DaVinci Resolve carry a tmcd data stream
        # next to video and audio. The demuxer path must ignore it instead
        # of rejecting the movie (cgwire/kitsu#2184).
        videos = []
        for i in range(0, 2):
            video = str(Path(self.tmpdir) / f"{i}-tmcd.mp4")
            video_in = ffmpeg.input(
                "testsrc=size=320x240:rate=25:duration=1", f="lavfi"
            )
            audio_in = ffmpeg.input(
                "anullsrc=r=48000:cl=stereo:d=1", f="lavfi"
            )
            ffmpeg.output(
                video_in,
                audio_in,
                video,
                vcodec="libx264",
                pix_fmt="yuv420p",
                acodec="aac",
                shortest=None,
                timecode="01:00:00:00",
            ).overwrite_output().run(quiet=True)
            codec_types = [
                stream["codec_type"]
                for stream in ffmpeg.probe(video)["streams"]
            ]
            self.assertEqual(codec_types, ["video", "audio", "data"])
            videos.append((video, None))

        out = str(Path(self.tmpdir) / "out-tmcd.mp4")
        result = movie.build_playlist_movie(
            movie.concat_demuxer, videos, out, 320, 240, fps=25
        )
        self.assertTrue(result.get("success"))
        self.assertFalse(result.get("message"))
        self.assertEqual(movie.get_movie_size(out), (320, 240))

    def test_concat_demuxer_accepts_audio_first_files(self):
        # Stream order inside a container is free: some muxers write the
        # audio track first.
        videos = []
        for i in range(0, 2):
            video = str(Path(self.tmpdir) / f"{i}-audio-first.mp4")
            video_in = ffmpeg.input(
                "testsrc=size=320x240:rate=25:duration=1", f="lavfi"
            )
            audio_in = ffmpeg.input(
                "anullsrc=r=48000:cl=stereo:d=1", f="lavfi"
            )
            ffmpeg.output(
                audio_in,
                video_in,
                video,
                vcodec="libx264",
                pix_fmt="yuv420p",
                acodec="aac",
                shortest=None,
            ).overwrite_output().run(quiet=True)
            codec_types = [
                stream["codec_type"]
                for stream in ffmpeg.probe(video)["streams"]
            ]
            self.assertEqual(codec_types, ["audio", "video"])
            videos.append((video, None))

        out = str(Path(self.tmpdir) / "out-audio-first.mp4")
        result = movie.build_playlist_movie(
            movie.concat_demuxer, videos, out, 320, 240, fps=25
        )
        self.assertTrue(result.get("success"))
        self.assertFalse(result.get("message"))
        self.assertEqual(movie.get_movie_size(out), (320, 240))

    def test_concat_demuxer_keeps_frame_count(self):
        # AAC audio never ends exactly on a video frame boundary. The
        # playlist movie must still hold the exact sum of the shot frames.
        # The shots are encoded like the low def version normalize_movie
        # builds, at their own size instead of 1280 wide: the frame count
        # does not depend on it, the encoding time does.
        lengths = [37, 50, 61, 48, 73, 29]
        videos = []
        for i, length in enumerate(lengths):
            source = str(Path(self.tmpdir) / f"{i}-frame_count.mov")
            ffmpeg.output(
                ffmpeg.input("testsrc=size=320x240:rate=24", f="lavfi"),
                ffmpeg.input(
                    "sine=frequency=440:sample_rate=48000", f="lavfi"
                ),
                source,
                vframes=length,
                t=length / 24,
                pix_fmt="yuv420p",
            ).overwrite_output().run(quiet=True)
            normalized = str(Path(self.tmpdir) / f"{i}-frame_count.mp4")
            movie.normalize_encoding(
                source,
                "Compute low def version",
                normalized,
                24,
                6,
                320,
                240,
                keyframes=2,
            )
            videos.append((normalized, None))

        out = str(Path(self.tmpdir) / "out-frame_count.mp4")
        result = movie.build_playlist_movie(
            movie.concat_demuxer, videos, out, 320, 240, fps=24
        )
        self.assertTrue(result.get("success"))
        self.assertFalse(result.get("message"))
        probe = ffmpeg.probe(out, select_streams="v", count_frames=None)
        self.assertEqual(
            int(probe["streams"][0]["nb_read_frames"]), sum(lengths)
        )

    def make_shot(self, name, size="320x240", fps=25, rate=48000, **kwargs):
        """
        Write a movie of 3 seconds that is black and silent, then white with
        a tone for the last second. Return its path.
        """
        path = str(Path(self.tmpdir) / name)
        ffmpeg.output(
            ffmpeg.input(
                f"color=black:size={size}:rate={fps}:duration=3", f="lavfi"
            ).filter("drawbox", color="white", t="fill", enable="gte(t,2)"),
            ffmpeg.input(
                f"aevalsrc='if(gte(t,2),sin(2*PI*440*t),0)':s={rate}:d=3",
                f="lavfi",
            ),
            path,
            vcodec="libx264",
            pix_fmt="yuv420p",
            acodec="aac",
            **kwargs,
        ).overwrite_output().run(quiet=True)
        return path

    def assert_flashes_in_sync(self, path, expected):
        """
        Check that the image turns white and the tone starts at each of the
        expected times, in seconds.
        """
        _, log = (
            ffmpeg.input(path)
            .output(
                "-",
                format="null",
                vf="blackdetect=d=0.5:pix_th=0.5",
                af="silencedetect=n=-30dB:d=0.5",
            )
            .run(capture_stdout=True, capture_stderr=True)
        )
        for marker in (r"black_end:([\d.]+)", r"silence_end: ([\d.]+)"):
            times = [float(t) for t in re.findall(marker, log.decode())]
            self.assertEqual(len(times), len(expected), marker)
            for time, expected_time in zip(times, expected):
                self.assertAlmostEqual(time, expected_time, delta=0.1)

    def test_concat_demuxer_keeps_mixed_shots_in_sync(self):
        # The demuxer reads all the files with the stream order and the time
        # bases of the first one.
        shots = {
            "timecode": {"timecode": "01:00:00:00"},
            "sample rate": {"rate": 44100},
            "frame rate": {"fps": 30},
            "resolution": {"size": "160x90"},
        }
        for name, kwargs in shots.items():
            for is_first in (True, False):
                with self.subTest(name=name, is_first=is_first):
                    paths = [
                        self.make_shot("a.mp4"),
                        self.make_shot("b.mp4"),
                    ]
                    paths.insert(
                        0 if is_first else 1,
                        self.make_shot("other.mp4", **kwargs),
                    )
                    out = str(Path(self.tmpdir) / "out-mixed.mp4")
                    result = movie.build_playlist_movie(
                        movie.concat_demuxer,
                        [(path, None) for path in paths],
                        out,
                        320,
                        240,
                        fps=25,
                    )
                    self.assertTrue(result["success"])
                    self.assertFalse(result["message"])
                    self.assertEqual(movie.get_movie_size(out), (320, 240))
                    self.assertAlmostEqual(
                        movie.get_movie_duration(out), 9, delta=0.1
                    )
                    self.assert_flashes_in_sync(out, [2, 5, 8])

    def test_concat_demuxer_keeps_sync_after_a_silent_shot(self):
        # add_empty_soundtrack writes the audio first, at 44100 Hz.
        out = str(Path(self.tmpdir) / "out-silent.mp4")
        silent = str(Path(self.tmpdir) / "silent.mp4")
        ffmpeg.input(
            "color=black:size=320x240:rate=25:duration=1", f="lavfi"
        ).output(silent, pix_fmt="yuv420p").run(quiet=True)

        result = movie.build_playlist_movie(
            movie.concat_demuxer,
            [(silent, None), (self.make_shot("a.mp4"), None)],
            out,
            320,
            240,
            fps=25,
        )

        self.assertTrue(result["success"])
        self.assert_flashes_in_sync(out, [3])

    def test_concat_demuxer_reports_a_failed_ffmpeg_run(self):
        # libx264 refuses an odd width.
        out = str(Path(self.tmpdir) / "odd.mp4")
        source = "./tests/fixtures/videos/test_preview_small.mp4"
        result = movie.concat_demuxer([source], out, 321, 241)
        self.assertFalse(result["success"])
        self.assertTrue(result["message"])

    def test_concat_filter_reports_a_failed_ffmpeg_run(self):
        # libx264 refuses an odd width.
        out = str(Path(self.tmpdir) / "odd.mp4")
        source = "./tests/fixtures/videos/test_preview_small.mp4"
        result = movie.concat_filter([source], out, 321, 241)
        self.assertFalse(result["success"])
        self.assertTrue(result["message"])

    def test_concat_filter_testing(self):
        test_name = "test_concate_filter"
        self.concat_testing(movie.concat_filter, test_name)

    def concat_testing(self, method, test_name):
        videos = []
        width, height = movie.get_movie_size(self.video_only_path)
        for i in range(0, 2):
            filename = f"{i}-{test_name}.m4v"
            video = str(Path(self.tmpdir) / filename)
            shutil.copyfile(self.video_only_path, video)
            # Encoded like the high def version of normalize_movie, which
            # would also encode a 1280 wide low def one nothing here reads.
            movie.add_empty_soundtrack(video)
            normalized = str(Path(self.tmpdir) / f"{i}-{test_name}.mp4")
            movie.normalize_encoding(
                video,
                "Compute high def version",
                normalized,
                5,
                28,
                width,
                height,
                keyframes=2,
            )
            # 2nd item isn't used by build_playlist_movie
            videos.append((normalized, None))

        out = f"out-{test_name}.mp4"
        out = str(Path(self.tmpdir) / out)

        result = movie.build_playlist_movie(
            method, videos, out, width, height, fps=5
        )
        self.assertTrue(result.get("success"))
        self.assertFalse(result.get("message"))

        width_playlist, height_playlist = movie.get_movie_size(out)
        self.assertEqual(width, width_playlist)
        self.assertEqual(height, height_playlist)

    def test_create_tile(self):
        video_path = "./tests/fixtures/videos/test_preview_tiles.mp4"
        tile_path = movie.generate_tile(video_path)
        image = Image.open(tile_path)
        img_width, img_height = image.size
        os.remove(tile_path)

        # 44 frames at a 2.387 aspect ratio: 6 rows of 8 tiles of 239x100.
        self.assertEqual(img_width, 1912)
        self.assertEqual(img_height, 600)

    def test_create_tile_decodes_on_one_thread(self):
        """
        A tile build runs next to the API on the web host: ffmpeg must not
        take every core to decode the movie.
        """
        video_path = "./tests/fixtures/videos/test_preview_small.mp4"
        with patch.object(
            movie.ffmpeg, "input", wraps=ffmpeg.input
        ) as ffmpeg_input:
            tile_path = movie.generate_tile(video_path)
        os.remove(tile_path)
        self.assertEqual(ffmpeg_input.call_args.kwargs.get("threads"), 1)

    def test_get_movie_fps(self):
        for r_frame_rate, expected in [
            ("25/1", 25),
            ("25/2", 12.5),
            ("30000/1001", 29.97),
            ("24", 24),
            ("0/0", 25),
            ("garbage", 25),
        ]:
            fps = movie.get_movie_fps(
                video_track={"r_frame_rate": r_frame_rate}
            )
            self.assertAlmostEqual(fps, expected, places=2, msg=r_frame_rate)


class ExtractFrameTestCase(unittest.TestCase):
    def test_a_frame_past_the_end_is_a_value_error(self):
        # ffmpeg exits with 0 and writes no picture past the last frame.
        with self.assertRaises(ValueError):
            movie.extract_frame_from_movie(
                "./tests/fixtures/videos/test_preview_small.mp4", 500, 25
            )
