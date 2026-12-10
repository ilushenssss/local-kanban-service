import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from support import add_active_user
from kanban.private_chat import HEADER, MAX_TEXT, PROTOCOL_VERSION, STICKER_MARKER, PrivateChatTransport
from kanban.store import StickerRestricted, Store
from test_stickers import image_bytes


class PrivateChatTest(unittest.TestCase):
    def test_presence_expires_and_an_old_session_cannot_remove_a_new_session(self):
        with tempfile.TemporaryDirectory() as folder:
            alice = Store(folder, 'alice')
            alice.initialize_admin('alice')
            bob_id = add_active_user(alice, 'bob', 'Борис')
            bob = Store(folder, 'bob')
            with patch('kanban.store.time.time', return_value=1000):
                bob.publish_private_chat({'session': 'old'})
                bob.publish_private_chat({'session': 'new'})
                bob.clear_private_chat('old')
                self.assertEqual(alice.private_chat_candidates()[1], {bob_id})
            with patch('kanban.store.time.time', return_value=1180):
                self.assertEqual(alice.private_chat_candidates()[1], set())
                bob.publish_private_chat({'session': 'new'}, renew=True)
                self.assertEqual(alice.private_chat_candidates()[1], {bob_id})
                bob.clear_private_chat('new')
                self.assertEqual(alice.private_chat_candidates()[1], set())
                self.assertIsNone(bob.publish_private_chat({'session': 'new'}, renew=True))

    def test_group_retries_pending_members_without_storing_messages(self):
        with tempfile.TemporaryDirectory() as folder:
            alice = Store(folder, 'alice')
            alice.initialize_admin('alice')
            bob_id = add_active_user(alice, 'bob', 'Борис')
            irina_id = add_active_user(alice, 'irina', 'Ирина')
            members = tuple(sorted([alice.profile()['id'], bob_id, irina_id]))
            bob_messages, irina_messages, titles = [], [], []
            sender = PrivateChatTransport(alice, lambda *_: None, group_deliver=lambda *_: None)
            bob = PrivateChatTransport(Store(folder, 'bob'), lambda *_: None,
                                       group_deliver=lambda *args: bob_messages.append(args[1:]))
            irina = PrivateChatTransport(Store(folder, 'irina'), lambda *_: None,
                                         group_deliver=lambda *args: irina_messages.append(args[1:]),
                                         group_title=lambda *args: titles.append(args[1:]))
            try:
                sender.start()
                bob.start()
                message_id = uuid4().bytes
                body = 'Временная беседа'
                title = (1, sender.user_id, 'План выпуска')
                failed = sender.send_group(members, [bob_id, irina_id], message_id, body, title=title)
                self.assertEqual(set(failed), {irina_id})
                self.assertEqual(bob_messages[0][-2:], (body, message_id))
                self.assertEqual(bob_messages[0][0], members)
                irina.start()
                self.assertEqual(sender.send_group(members, failed, message_id, body, title=title), {})
                self.assertEqual([(group, value) for group, _, value in titles], [(members, title)])
                self.assertEqual(irina_messages, bob_messages)
                self.assertEqual(sender.send_group(members, [bob_id], message_id, body), {})
                self.assertEqual(len(bob_messages), 1)
                renamed = (2, sender.user_id, 'Готовность к выпуску')
                self.assertEqual(sender.send_group(members, [bob_id, irina_id], uuid4().bytes, None, title=renamed), {})
                self.assertEqual(titles[-1][-1], renamed)
                self.assertEqual((len(bob_messages), len(irina_messages)), (1, 1))
                png = image_bytes(96, 64)
                self.assertEqual(sender.send_group(members, [bob_id, irina_id], uuid4().bytes, png, sticker=True), {})
                self.assertEqual([inbox[-1][-2].width() for inbox in (bob_messages, irina_messages)], [96, 96])
                self.assertNotIn(body.encode(), alice.db.read_bytes())
                self.assertNotIn(renamed[2].encode(), alice.db.read_bytes())
                self.assertNotIn(png, alice.db.read_bytes())
                alice.set_user_restricted(irina_id, True)
                with self.assertRaisesRegex(ValueError, 'недоступен'):
                    sender.send_group(members, [bob_id], uuid4().bytes, 'Состав изменился')
            finally:
                for transport in (irina, bob, sender):
                    transport.stop()

    def test_delivery_is_deduplicated_and_requires_an_active_employee(self):
        with tempfile.TemporaryDirectory() as folder:
            alice = Store(folder, 'alice')
            alice.initialize_admin('alice')
            bob_id = add_active_user(alice, 'bob', 'Борис')
            bob = Store(folder, 'bob')
            inbox = []
            receipts = []
            typing = []
            sender = PrivateChatTransport(alice, lambda *args: None,
                                          lambda _, user, number: receipts.append((user, number)))
            recipient = PrivateChatTransport(bob, lambda _, user, name, text, number: inbox.append((user, name, text, number)),
                                             typing=lambda _, user, active: typing.append((user, active)))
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
                sender.send_typing(bob_id, True)
                sender.send_typing(bob_id, False)
                self.assertEqual(typing, [(sender.user_id, True), (sender.user_id, False)])
                self.assertEqual(len(inbox), 1)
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
                alice.set_stickers_restricted(bob_id, True)
                with self.assertRaises(StickerRestricted):
                    recipient.send_sticker(sender.user_id, uuid4().bytes, png)
                blocked = HEADER.pack(PROTOCOL_VERSION, recipient.user_id, recipient.session, sender.session)
                with self.assertRaises(StickerRestricted):
                    sender.receive(blocked + uuid4().bytes + STICKER_MARKER + png)
                recipient.send(sender.user_id, uuid4().bytes, 'Текст доступен')
                alice.set_stickers_restricted(bob_id, False)
                recipient.send_sticker(sender.user_id, uuid4().bytes, png)
                header = HEADER.pack(PROTOCOL_VERSION, sender.user_id, sender.session, recipient.session)
                for invalid in (b'a' * (MAX_TEXT + 1), STICKER_MARKER + b'broken png',
                                STICKER_MARKER + image_bytes(600, 400)):
                    with self.assertRaises(ValueError):
                        recipient.receive(header + uuid4().bytes + invalid)
                old_endpoint = {key: value for key, value in recipient.endpoint.items() if key not in ('stickers', 'typing')}
                bob.publish_private_chat(old_endpoint, renew=True)
                sender.send_typing(bob_id, True)
                self.assertEqual(len(typing), 2)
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
