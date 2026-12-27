"""Offline Web adapter tests. Run in the image with no network or production mounts."""
import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

from app import history, secure_store
from web_backend import main, service, tg_hub, xunlei
from web_backend.crypto import init_crypto


class SyncTests(unittest.TestCase):
    def test_share_routing(self):
        for link in ('https://drive.uc.cn/s/abcdef', 'https://pan.xunlei.com/s/abcde1'):
            self.assertTrue(service.is_pan_url(link))
            self.assertTrue(service.has_pan_link('分享 ' + link))

    def test_encrypted_state(self):
        init_crypto()
        with tempfile.TemporaryDirectory() as root, patch.object(xunlei, 'DATA', root):
            fn = xunlei.path('a'*32)
            data = {'cookies': [{'value': 'synthetic-only-test-cookie'}]}
            secure_store.write_json(fn, data)
            self.assertNotIn(b'synthetic-only-test-cookie', Path(fn).read_bytes())
            self.assertEqual(secure_store.read_json(fn), data)
            with self.assertRaises(ValueError):
                xunlei.path('../other')

    def test_upgrade_and_batch(self):
        with tempfile.TemporaryDirectory() as root:
            db = str(Path(root)/'history.db')
            media = Path(root)/'test.mp4'
            media.write_bytes(b'keep')
            h = history.History(db)
            with h.conn:
                h.conn.execute("DELETE FROM sections WHERE platform IN ('uc','xunlei')")
                h.conn.execute('PRAGMA user_version=9')
                h.conn.execute('DROP TABLE places')
                for i in range(3):
                    h.conn.execute("INSERT INTO downloads (vkey,filepath,url) VALUES (?,?,?)",
                                   ('Generic:movie', str(media), 'https://example.org/'+str(i)))
            h.conn.close()
            h = history.History(db)
            try:
                self.assertEqual(h.conn.execute('pragma user_version').fetchone()[0], 11)
                self.assertEqual(h.conn.execute("SELECT count(*) FROM sections WHERE platform IN ('uc','xunlei')").fetchone()[0], 2)
                with patch.object(main, 'get_service', return_value=Obj(history=h)):
                    for action in ('move','delete'):
                        r = main.history_batch(main.HistoryBatch(tab='downloads', ids=[1,2], action=action, section_id=1))
                        self.assertEqual(r['affected'], 2)
                self.assertEqual(h.conn.execute('SELECT id FROM downloads').fetchall(), [(3,)])
                self.assertEqual(media.read_bytes(), b'keep')
            finally:
                h.conn.close()


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_attachment(self):
        async def dialogs(**kw):
            yield Obj(entity=Obj(), id=42, name='Test', is_channel=False, is_group=False, unread_count=0, date=None)

        m = Obj(media=True, id=7, message='file', date=None,
                document=Obj(size=4, mime_type='application/pdf', attributes=[]))

        async def messages(*args, **kw):
            yield m

        async def download(msg, file, progress_callback):
            Path(file).write_bytes(b'data')
            await progress_callback(4,4)
            return file

        c = Obj(iter_dialogs=dialogs, iter_messages=messages, get_entity=AsyncMock(return_value=Obj()),
                get_messages=AsyncMock(return_value=m), download_media=download)
        hub = tg_hub.TgHubAdapter(None,None,None)
        hub.ensure_client = AsyncMock(return_value=c)
        self.assertEqual((await hub.list_dialogs())[0]['kind'], 'user')
        items = (await hub.list_messages(42, media_type='document'))['items']
        self.assertEqual([(i['dialog_id'],i['id']) for i in items], [(42,7)])
        with tempfile.TemporaryDirectory() as root:
            task = {'id':'test', 'filepath':str(Path(root)/'file.pdf')}
            result = await hub.download_message_media(42,7,task,asyncio.Event(),asyncio.Event(),lambda *a,**kw:None)
            self.assertEqual(Path(result).read_bytes(), b'data')
