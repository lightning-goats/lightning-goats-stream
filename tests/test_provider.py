"""Exercise the playback verifier with fake HLS playlists and in-memory media."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import verify_provider as viewer


class Playback(unittest.TestCase):
    def test_rejects_unexpected_media_origins(self):
        for u in ("http://foo.zap.stream/", "https://stream.zap.stream:444/a", "https://foo.zap.stream.evil/",
                  "https://foo.zap.stream@localhost/", "https://fake@foo.zap.stream/", "file:///etc/passwd",
                  "https://a.googlevideo.com/", "https://a.zap.stream/\nb", "https://127.0.0.1/"):
            with self.assertRaises(ValueError):
                viewer.allowed(u, "zap")
        self.assertTrue(viewer.allowed("https://edge.googlevideo.com/stream?itag=1", "youtube"))
        self.assertTrue(viewer.allowed("https://cdn.zap.stream/stream/1.m3u8", "zap"))

    def test_master_selects_1080_and_same_audio_group(self):
        pages = {"main": b"""#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="stereo",NAME="two",DEFAULT=YES,URI="separate"
#EXT-X-STREAM-INF:RESOLUTION=2560x1440
large
#EXT-X-STREAM-INF:RESOLUTION=1920x1080,AUDIO="stereo"
correct
#EXT-X-STREAM-INF:RESOLUTION=1280x720
small
""", "correct": b'#EXTM3U\n#EXT-X-MAP:URI="init"\n#EXTINF:2,\nold\n#EXTINF:2,\nlatest\n',
                 "init": b"header", "latest": b"frames"}
        base = "https://edge.zap.stream/"
        audio = []
        def get(url, provider, size):
            self.assertEqual(viewer.allowed(url, provider), url)
            self.assertLessEqual(size, 12_000_000)
            return pages[url[len(base):]]
        with patch.object(viewer, "fetch", side_effect=get):
            self.assertEqual(viewer.segment(base+"main", "zap", audio), b"headerframes")
            self.assertEqual(audio, [base+"separate"])

    def test_encrypted_and_recursive_lists_stop_without_media(self):
        for listing in (b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="example"\n#EXTINF:1,\nx\n',
                        b'#EXTM3U\n#EXT-X-STREAM-INF:RESOLUTION=1920x1080\nnext\n'):
            with patch.object(viewer, "fetch", return_value=listing) as download, self.assertRaises(ValueError):
                viewer.segment("https://test.zap.stream/list", "zap")
            self.assertLessEqual(download.call_count, 3)

    def test_local_mux_and_redacted_counts(self):
        run = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
                              "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100", "-t", "1.5",
                              "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-f", "mpegts", "pipe:1"],
                             stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=15)
        result = viewer.decode(run.stdout, {"lightning": "unmatched-value"})
        self.assertEqual(result["video"], 45)
        self.assertEqual(result["fps"], 30.0)
        self.assertGreater(result["audio"], 50)
        self.assertTrue(result["sound"])
        self.assertEqual(result["lightning_matches"], 0)
        self.assertNotIn("unmatched-value", json.dumps(result))
        self.assertEqual(result["corrupt"], 0)
