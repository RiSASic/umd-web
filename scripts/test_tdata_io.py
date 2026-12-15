"""Run from project root with python -m unittest scripts.test_tdata_io."""
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from web_backend.tdata_io import extract, capacity


class ArchiveTests(unittest.TestCase):
    def check_invalid(self, members):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
            for name, body in members:
                z.writestr(name, body)
        with tempfile.TemporaryDirectory(dir='.') as root:
            with self.assertRaises(ValueError):
                extract(buf, Path(root), lambda _: None)
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_traversal(self):
        for name in ('../out', '/out', r'..\out', 'C:/out'):
            self.check_invalid([('first', b'ok'), (name, b'bad')])

    def test_link(self):
        link = zipfile.ZipInfo('symlink')
        link.external_attr = 0o120777 << 16
        self.check_invalid([(link, b'../out')])

    def test_count(self):
        self.check_invalid([(str(i), b'') for i in range(4097)])

    def test_ratio(self):
        self.check_invalid([('bomb', bytes(1000000))])

    def test_space(self):
        with patch('os.statvfs') as fs:
            fs.return_value.f_bavail = 0
            fs.return_value.f_frsize = 4096
            with self.assertRaisesRegex(ValueError, '空间'):
                capacity(1)
            fs.return_value.f_bavail = 1000000
            fs.return_value.f_favail = 5
            with self.assertRaisesRegex(ValueError, 'inode'):
                capacity(1)
