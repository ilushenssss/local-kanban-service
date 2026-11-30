import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from kanban.private_chat import HEADER, MAX_TEXT, PROTOCOL_VERSION, STICKER_MARKER, PrivateChatTransport
from kanban.store import Store
from test_stickers import image_bytes


class PrivateChatTest(unittest.TestCase):
    def test_delivery_is_deduplicated_and_requires_an_active_employee(self):
        with tempfile.TemporaryDirectory() as folder:
            alice = Store(folder, 'alice')
            alice.initialize_admin('alice')
            bob_id = alice.save_user('bob', 'Борис')
            bob = Store(folder, 'bob')
            inbox = []
            receipts = []
            sender = PrivateChatTransport(alice, lambda *args: None,
                                          lambda _, user, number: receipts.append((user, number)))
            recipient = PrivateChatTransport(bob, lambda _, user, name, text, number: inbox.append((user, name, text, number)))
            sender.start()
            try:
                with self.assertRaisesRegex(ValueError, 'недоступен'):
                    sender.send(bob_id, uuid4().bytes, 'Нет получателя')
                recipient.start()
                message = 'Сообщение только в памяти'
                message_id = uuid4().bytes
                with patch.object(recipient, 'receive', wraps=recipient.receive) as receive:
                    sender.send(bob_id, message_id, message)
                    sender.send(bob_id, message_id, message)
                self.assertEqual(receive.call_count, 2)
                self.assertEqual(receive.call_args.args[0][HEADER.size:], message_id + message.encode('utf-8'))
                self.assertEqual(inbox, [(alice.profile()['id'], 'alice', message, message_id)])
                self.assertFalse(receipts)
                recipient.send_receipt(alice.profile()['id'], message_id)
                self.assertEqual(receipts, [(bob_id, message_id)])
                self.assertNotIn('public', alice.private_chat_peer(bob_id)[0])
                self.assertNotIn(message.encode('utf-8'), alice.db.read_bytes())
                png = image_bytes(96, 64)
                sticker_id = uuid4().bytes
                sender.send_sticker(bob_id, sticker_id, png)
                sender.send_sticker(bob_id, sticker_id, png)
                self.assertEqual(len(inbox), 2)
                self.assertEqual(inbox[-1][2].size().width(), 96)
                self.assertEqual(inbox[-1][3], sticker_id)
                self.assertNotIn(png, alice.db.read_bytes())
                header = HEADER.pack(PROTOCOL_VERSION, sender.user_id, sender.session, recipient.session)
                for invalid in (b'a' * (MAX_TEXT + 1), STICKER_MARKER + b'broken png',
                                STICKER_MARKER + image_bytes(600, 400)):
                    with self.assertRaises(ValueError):
                        recipient.receive(header + uuid4().bytes + invalid)
                old_endpoint = {key: value for key, value in recipient.endpoint.items() if key != 'stickers'}
                bob.publish_private_chat(old_endpoint, renew=True)
                with self.assertRaisesRegex(ValueError, 'обновить'):
                    sender.send_sticker(bob_id, uuid4().bytes, png)
                sender.send(bob_id, uuid4().bytes, 'Текст в прежний клиент')
                self.assertEqual(inbox[-1][2], 'Текст в прежний клиент')
                alice.set_user_restricted(bob_id, True)
                with self.assertRaisesRegex(ValueError, 'недоступен'):
                    sender.send(bob_id, uuid4().bytes, 'Доступ закрыт')
            finally:
                recipient.stop()
                sender.stop()
