from unittest.mock import patch
from pathlib import Path
import tempfile
import sqlite3
import unittest
from PyQt5.QtCore import QByteArray, QBuffer, QIODevice, Qt
from PyQt5.QtGui import QImage
from support import add_active_user
from kanban.stickers import prepare_sticker, MAX_SOURCE
from kanban.store import AccessDenied, StickerRestricted, Store, SCHEMA
from tools.restore import restore


def image_bytes(width=900, height=450, fmt='PNG'):
    image = QImage(width, height, QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    image.setPixelColor(0, 0, Qt.red)
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.WriteOnly)
    assert image.save(buffer, fmt)
    return bytes(data)


class StickersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'data', 'alice')
        self.store.initialize_admin('alice')
        self.bid = self.store.board_action('Стикеры')
        bob = add_active_user(self.store, 'bob', 'bob')
        self.store.set_board_access(self.bid, [bob], self.store.profile()['id'])

    def test_resize_alpha_and_supported_formats(self):
        for fmt in ('PNG', 'JPEG', 'WEBP'):
            data, width, height = prepare_sticker(image_bytes(fmt=fmt))
            self.assertEqual((width, height), (512, 256))
            self.assertTrue(data.startswith(b'\x89PNG'))
            if fmt == 'PNG':
                self.assertEqual(QImage.fromData(data).pixelColor(200, 100).alpha(), 0)
        self.assertEqual(prepare_sticker(image_bytes(20, 10))[1:], (20, 10))
        for bad in (b'invalid', b'x' * (MAX_SOURCE + 1)):
            with self.assertRaises(ValueError):
                prepare_sticker(bad)

    def test_standard_pack_is_shared_but_admin_managed_and_preserves_chat_history(self):
        bob = Store(self.store.folder, 'bob')
        original = image_bytes()
        key = self.store.add_standard_sticker('Привет', original)
        self.assertEqual(self.store.add_standard_sticker('Привет', original), key)
        (read_key, name, sticker), = bob.standard_stickers()
        self.assertEqual((read_key, name), (key, 'Привет'))
        with self.assertRaises(AccessDenied):
            bob.add_standard_sticker('Тест', original)
        with self.assertRaises(AccessDenied):
            bob.remove_standard_sticker(key)
        message = bob.team_send_sticker(sticker, board_id=self.bid)
        self.store.remove_standard_sticker(key)
        self.assertEqual(bob.standard_stickers(), [])
        self.assertEqual(bob.team_sticker(message), sticker)

    def test_per_employee_sticker_restriction_applies_to_pack_and_board_send(self):
        bob = Store(self.store.folder, 'bob')
        user_id = bob.profile()['id']
        sticker = image_bytes(32, 32)
        self.store.add_standard_sticker('Привет', sticker)
        mid = bob.team_send_sticker(sticker, 'sticker-retry', board_id=self.bid)
        for role in ('employee', 'manager'):
            self.store.set_role(user_id, role)
            with self.assertRaises(AccessDenied):
                bob.set_stickers_restricted(user_id, True)
        self.assertTrue(self.store.set_stickers_restricted(user_id, True))
        reopened = Store(self.store.folder, 'bob')
        with self.assertRaises(StickerRestricted):
            reopened.standard_stickers()
        with self.assertRaises(StickerRestricted):
            reopened.team_send_sticker(sticker, 'sticker-retry', board_id=self.bid)
        self.assertTrue(reopened.team_sticker(mid))
        reopened.team_send('Текст доступен', board_id=self.bid)
        self.assertEqual(len(reopened.team_chat(board_id=self.bid)['messages']), 2)
        self.assertFalse(self.store.set_stickers_restricted(user_id, False))
        self.assertEqual(len(reopened.standard_stickers()), 1)
        self.assertGreater(reopened.team_send_sticker(sticker, board_id=self.bid), mid)

    def test_v3_upgrade_keeps_administrator_and_text_messages(self):
        folder = self.root / 'v3'
        folder.mkdir()
        with sqlite3.connect(folder / 'kanban.db') as c:
            c.executescript(SCHEMA)
            c.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'employee'")
            c.execute('ALTER TABLE boards ADD COLUMN owner_id INTEGER REFERENCES users(id)')
            c.execute("CREATE UNIQUE INDEX one_admin ON users(role) WHERE role='admin'")
            c.execute('CREATE TABLE access_history(id INTEGER PRIMARY KEY,actor TEXT,created_at TEXT,operation TEXT,payload TEXT)')
            c.execute("INSERT INTO users VALUES(1,'alice','Администратор','admin')")
            c.execute('CREATE TABLE team_messages(id INTEGER PRIMARY KEY,user_id INTEGER REFERENCES users(id),body TEXT,created_at TEXT)')
            c.execute("INSERT INTO team_messages VALUES(1,1,'Старое сообщение','2026-01-01')")
            c.execute("INSERT INTO boards(id,name,archived,created_at,owner_id) VALUES(10,'С-А',0,'2026-01-01',1)")
            c.execute("INSERT INTO settings VALUES('team_read:alice','1')")
            c.execute('PRAGMA user_version=3')
        upgraded = Store(folder, 'alice')
        self.assertEqual(upgraded.profile()['role'], 'admin')
        old = upgraded.team_chat()['messages'][0]
        self.assertEqual((old['body'], old['kind']), ('Старое сообщение', 'text'))
        self.assertEqual(old['board_id'], 10)
        self.assertEqual(len(upgraded.boards()), 1)
        with upgraded.connection() as c:
            self.assertEqual(c.execute("SELECT value FROM settings WHERE key LIKE 'board_read:%'").fetchone()[0], '1')
        mid = upgraded.team_send_sticker(image_bytes())
        self.assertTrue(upgraded.team_sticker(mid).startswith(b'\x89PNG'))

    def test_interrupted_file_write_does_not_publish_message(self):
        with patch('kanban.store.os.replace', side_effect=OSError('SMB unavailable')):
            with self.assertRaises(OSError):
                self.store.team_send_sticker(image_bytes(), 'interrupted')
        self.assertEqual(self.store.team_chat()['messages'], [])
        self.assertEqual(list((self.store.folder / 'attachments').glob('*.partial')), [])
        self.store.team_send_sticker(image_bytes(), 'interrupted')
        self.assertEqual(len(self.store.team_chat()['messages']), 1)

    def test_sticker_chat_retry_unread_and_backup_restore(self):
        png = image_bytes()
        mid = self.store.team_send_sticker(png, 'stable-request')
        self.assertEqual(mid, self.store.team_send_sticker(png, 'stable-request'))
        with self.assertRaises(ValueError):
            self.store.team_send_sticker(image_bytes(100, 100), 'stable-request')
        bob = Store(self.store.folder, 'bob')
        messages = bob.team_chat()
        self.assertEqual(messages['unread'], 1)
        self.assertEqual(len(messages['messages']), 1)
        self.assertEqual(messages['messages'][0]['kind'], 'sticker')
        data = bob.team_sticker(mid)
        bob.team_mark_read(mid)
        self.assertEqual(bob.team_chat()['unread'], 0)
        backup = self.store.backup(self.root / 'backups')
        restore(backup, self.root / 'restored')
        restored = Store(self.root / 'restored', 'bob')
        self.assertEqual(restored.team_sticker(mid), data)
        with self.store.connection() as c:
            name = c.execute('SELECT stored_name FROM team_stickers').fetchone()[0]
        (self.store.folder / 'attachments' / name).write_bytes(b'broken')
        with self.assertRaises(IOError):
            bob.team_sticker(mid)
        with self.assertRaises(IOError):
            self.store.backup(self.root / 'backups')
