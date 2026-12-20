"""Checks for the parts that need neither Resolve nor the internet.

Run from the repository folder:  python -m unittest discover tests
"""
import importlib.util
import os
import tempfile
import unittest

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Direct Downloader.py")
spec = importlib.util.spec_from_file_location("direct_downloader", PATH)
dd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dd)


class Links(unittest.TestCase):
    def check(self, url, platform, multi=False, only_list=False):
        link = dd.classify_url(url)
        self.assertEqual((link["platform"], link["multi"], link["only_list"]),
                         (platform, multi, only_list), url)

    def test_youtube(self):
        self.check("https://www.youtube.com/watch?v=jNQXAC9IVRw", "YouTube")
        self.check("youtu.be/jNQXAC9IVRw?si=x", "YouTube")
        self.check("https://m.youtube.com/shorts/abcdefghijk", "YouTube")
        self.check("https://www.youtube.com/playlist?list=PL123", "YouTube", True, True)
        self.check("https://www.youtube.com/watch?v=a&list=PL123", "YouTube", True)
        self.check("https://www.youtube.com/watch?v=a&list=RDabc", "YouTube")     # endless mix
        self.check("https://www.youtube.com/@channel", "Unsupported")

    def test_spotify(self):
        self.check("https://open.spotify.com/track/abc", "Spotify")
        self.check("https://open.spotify.com/intl-de/album/abc?si=1", "Spotify", True, True)
        self.check("spotify:playlist:abc", "Spotify", True, True)
        self.check("https://open.spotify.com/episode/abc", "Unsupported")

    def test_instagram(self):
        self.check("https://www.instagram.com/reel/abc/", "Instagram")
        self.check("https://www.instagram.com/someone/p/abc/", "Instagram", True)
        self.check("https://www.instagram.com/someone/", "Unsupported")

    def test_lookalikes_and_rubbish(self):
        for url in ("https://notyoutube.com/watch?v=a", "https://youtube.com.evil.example/watch?v=a",
                    "hello world", "--exec=calc", "file:///C:/x"):
            self.check(url, "Unsupported")
        self.check("", "")


class Timecode(unittest.TestCase):
    def test_values_measured_in_resolve_21(self):
        self.assertEqual(dd.timecode_to_frames("01:00:00:00", 24), 86400)
        self.assertEqual(dd.timecode_to_frames("01:00:00:00", 23.976), 86400)
        self.assertEqual(dd.timecode_to_frames("01:00:00;00", 29.97), 107892)
        self.assertEqual(dd.timecode_to_frames("01:00:00;00", 59.94), 215784)

    def test_drop_frame_minute(self):
        before = dd.timecode_to_frames("01:00:59;29", 29.97)
        self.assertEqual(dd.timecode_to_frames("01:01:00;02", 29.97), before + 1)

    def test_bad_timecode(self):
        self.assertRaises(ValueError, dd.timecode_to_frames, None, 24)


class Placement(unittest.TestCase):
    CLIPS = [(100, 200), (400, 500)]

    def test_playhead_when_free(self):
        self.assertEqual(dd.choose_position(200, 200, self.CLIPS, self.CLIPS, 0), (200, "playhead"))
        self.assertEqual(dd.choose_position(900, 50, self.CLIPS, self.CLIPS, 0), (900, "playhead"))

    def test_end_when_anything_is_in_the_way(self):
        for playhead, length in ((150, 10), (90, 11), (200, 201), (0, 999)):
            self.assertEqual(dd.choose_position(playhead, length, self.CLIPS, self.CLIPS, 0), (500, "end"))

    def test_end_is_after_every_track(self):
        self.assertEqual(dd.choose_position(150, 10, self.CLIPS, self.CLIPS + [(600, 800)], 0), (800, "end"))

    def test_unknown_playhead_and_empty_timeline(self):
        self.assertEqual(dd.choose_position(None, 10, [], [], 86400), (86400, "end"))


class FilesAndVideo(unittest.TestCase):
    def test_names(self):
        self.assertEqual(dd.safe_filename('a<b>:"/\\|?*c. '), "a b c")
        self.assertEqual(dd.safe_filename("CON"), "_CON")
        self.assertEqual(dd.safe_filename("..."), "download")

    def test_unique_and_short_enough(self):
        with tempfile.TemporaryDirectory() as folder:
            first = dd.unique_path(folder, "musik_" + "x" * 400, ".mp3")
            self.assertLessEqual(len(first), dd.MAX_PATH_LENGTH)
            open(first, "w").close()
            second = dd.unique_path(folder, "musik_" + "x" * 400, ".mp3")
            self.assertTrue(second.endswith(" (2).mp3"))
            self.assertLessEqual(len(second), dd.MAX_PATH_LENGTH)

    def test_frame_rates(self):
        steady = [i * 1001 / 30000 for i in range(300)]
        self.assertEqual(dd.analyse_frame_times(steady), ((30000, 1001), False))
        rounded = [round(i * 1001 / 24000, 3) for i in range(300)]     # MKV/WebM rounding
        self.assertEqual(dd.analyse_frame_times(rounded), ((24000, 1001), False))
        gaps = [t for i, t in enumerate(steady) if not (50 < i < 100 and i % 2)]
        self.assertTrue(dd.analyse_frame_times(gaps)[1])


if __name__ == "__main__":
    unittest.main()
