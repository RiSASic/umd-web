"""Real FFmpeg fixtures and sidecars, confined to a temporary directory."""

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

from app.config import ffmpeg_bin
from web_backend.postprocess import media


def clip(path, size="160x100", codec="libx264", fps=25, rate=44100):
    cmd = [ffmpeg_bin(), "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
           f"testsrc2=size={size}:rate={fps}:duration=2"]
    if rate:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=600:sample_rate={rate}:duration=2"]
    subprocess.check_call([*cmd, "-c:v", codec, "-g", str(fps), "-c:a", "aac", "-threads", "1", str(path)])
    return path


def frames(path):
    return subprocess.check_output([
        ffmpeg_bin(), "-nostdin", "-loglevel", "error", "-i", str(path), "-map", "0:v",
        "-fps_mode", "passthrough", "-threads", "1", "-f", "rawvideo", "-"
    ])


class Media(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.first = clip(cls.root / "a' b.mp4")
        cls.other = clip(cls.root / "other.mp4")
        cls.mixed = clip(cls.root / "mixed.mp4", "128x96", "mpeg4", 24, 32000)
        cls.silent = clip(cls.root / "silent.mp4", rate=None)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.progress = []
        self.row = dict(title="题目<&>", url="https://example.org/?a=1&b=2",
                        meta=json.dumps(dict(date="20250102", author="a&b", desc="x < y",
                                             tags=["u", "w\u0001"])))

    def process(self, kind, paths, cancelled=lambda: False, **params):
        return media.run(kind, paths, params, self.row, self.temp, self.progress.append, cancelled)

    def test_copy_merge(self):
        paths = [self.first, self.other]
        self.assertTrue(media.compatible(paths))
        output, = self.process("merge", paths, filename="same.mp4")
        self.assertEqual(output.name, "same.mp4")
        self.assertEqual(hashlib.sha256(frames(output)).digest(),
                         hashlib.sha256(frames(self.first) + frames(self.other)).digest())
        self.assertAlmostEqual(media._probe(output)[2], 4, delta=0.08)
        self.assertGreater(max(self.progress), 80)

    def test_normalize(self):
        paths = [self.first, self.mixed, self.silent]
        self.assertFalse(media.compatible(paths))
        with self.assertRaisesRegex(ValueError, "规格不同"):
            self.process("merge", paths)
        output, = self.process("merge", paths, reencode=True, filename="0", crf=26, preset="fast")
        v, a, duration = media._probe(output)
        self.assertEqual((v["width"], v["height"], v["codec_name"], v["r_frame_rate"]),
                         (160, 100, "h264", "30/1"))
        self.assertEqual((a["sample_rate"], a["codec_name"]), ("48000", "aac"))
        self.assertAlmostEqual(duration, 6, delta=0.12)
        self.assertGreater(max(self.progress), 90)

    def test_trim(self):
        original = self.first.read_bytes()
        for precise in (False, True):
            output, = self.process("trim", [self.first], precise=precise, start_sec=0.32,
                                   end_sec=1.52, filename=str(precise))
            media.verify(output)
            if precise:
                self.assertAlmostEqual(media._probe(output)[2], 1.2, delta=0.05)
                self.assertEqual(len(frames(output)), 30 * 160 * 100 * 3 // 2)
        self.assertEqual(original, self.first.read_bytes())
        with self.assertRaises(ValueError):
            self.process("trim", [self.first], start_sec=4, end_sec=5)

    def test_cancel_discards_staging(self):
        with self.assertRaises(InterruptedError):
            self.process("merge", [self.first, self.mixed], cancelled=lambda: bool(self.progress),
                         reencode=True)
        self.assertTrue(self.progress)
        self.assertEqual(list(self.temp.iterdir()), [])
        self.assertTrue(self.first.is_file())

    def test_reject(self):
        for param in (dict(filename="../bad"), dict(precise=True, crf=52)):
            with self.assertRaises(ValueError):
                self.process("trim", [self.first], end_sec=1, **param)
        invalid = self.temp / "invalid.mp4"
        invalid.write_bytes(b"ffconcat version 1.0\nfile 'other.mp4'")
        with self.assertRaises(ValueError):
            media.verify(invalid)

    def test_cbz(self):
        album = self.temp / "Album"
        album.mkdir()
        for i in ("10", "2", "1"):
            (album / (i + ".jpg")).write_bytes(i.encode())
        (album / "other.png").symlink_to(self.first)
        dest, = self.process("sidecar_cbz", [album])
        with zipfile.ZipFile(dest) as z:
            self.assertEqual(z.namelist(), ["1.jpg", "2.jpg", "10.jpg", "ComicInfo.xml"])
            self.assertTrue(all(f.compress_type == zipfile.ZIP_STORED for f in z.infolist()))
            self.assertEqual(z.read("2.jpg"), b"2")
            comic = ET.fromstring(z.read("ComicInfo.xml"))
            self.assertEqual(comic.findtext("PageCount"), "3")
            self.assertEqual(comic.findtext("Writer"), "a&b")
            self.assertEqual(comic.findtext("Web"), self.row["url"])

    def test_sidecars(self):
        folder = self.temp / "source"
        folder.mkdir()
        path = folder / "Movie.1.mp4"
        path.touch()
        path.with_suffix(".jpg").write_bytes(b"poster")
        path.with_suffix(".zh-Hans.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n<b>你好</b>")
        path.with_suffix(".vtt").write_text("WEBVTT\n\nid-1\n00:00.0 --> 00:01.0\nA &amp; B")
        path.with_suffix(".ass").write_text("[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,D,,0,0,0,,{\\i1}Hi, hi")
        path.with_suffix(".notes.txt").touch()
        path.with_suffix(".en.srt").symlink_to(self.first)
        self.assertEqual(len(media.companions(path)), 4)
        nfo, poster = self.process("sidecar_nfo", [path])
        root = ET.parse(nfo)
        self.assertEqual(root.findtext("title"), self.row["title"])
        self.assertEqual(root.findtext("plot"), "x < y")
        self.assertEqual(root.findtext("actor/name"), "a&b")
        self.assertEqual(root.findtext("premiered"), "2025-01-02")
        self.assertEqual(root.findtext("website"), self.row["url"])
        self.assertEqual([t.text for t in root.findall("tag")], ["u", "w"])
        self.assertEqual(poster.name, "Movie.1-poster.jpg")
        self.assertEqual(poster.read_bytes(), b"poster")
        for fmt in ("md", "txt"):
            out, = self.process("sidecar_text", [path], text_format=fmt)
            text = out.read_text()
            for phrase in ("你好", "A & B", "Hi, hi", "x < y", "a&b", self.row["url"]):
                self.assertIn(phrase, text)
            for phrase in ("00:00", "WEBVTT", "id-1", "<b>", "Dialogue:", "-->"):
                self.assertNotIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
