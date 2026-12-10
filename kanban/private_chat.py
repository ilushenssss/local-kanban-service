import socket
import socketserver
import struct
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from html import escape
from math import ceil
from uuid import uuid4

from PyQt5.QtCore import QEvent, QObject, QPointF, QRect, QSize, Qt, QTime, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap, QTextOption
from PyQt5.QtWidgets import (QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem, QPushButton, QScrollArea, QStackedWidget, QTextEdit,
                             QToolButton, QVBoxLayout, QWidget)

from .avatars import avatar_image
from .chat_typing import TypingLabel, TypingPublisher
from .sticker_pack import StickerInput, StickerPackDialog, show_sticker
from .stickers import MAX_PNG, STICKER_SIDE, prepare_sticker, read_image
from .store import StickerRestricted
from .theme import TOKENS, symbol_icon


MAX_TEXT = 8192
PROTOCOL_VERSION = 2
HEADER = struct.Struct('!BQ16s16s')
STICKER_MARKER = b'\xff'
TYPING_MARKER = b'\xfe'
GROUP_MARKER = b'\xfd'
GROUP_TITLE_MARKER = b'\xfc'
GROUP_TITLE_HEADER = struct.Struct('!QQH')
MAX_GROUP_TITLE = 80
MAX_GROUP_SIZE = 12
MAX_FRAME = (HEADER.size + 16 + 1 + max(MAX_PNG, MAX_TEXT) + 2 + 8 * MAX_GROUP_SIZE
             + 1 + GROUP_TITLE_HEADER.size + 4 * MAX_GROUP_TITLE)


def receive_frame(conn, max_size=MAX_FRAME):
    deadline = time.monotonic() + 6

    def read(size):
        data = bytearray()
        while len(data) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            conn.settimeout(remaining)
            chunk = conn.recv(size - len(data))
            if not chunk:
                raise EOFError()
            data.extend(chunk)
        return bytes(data)

    size = struct.unpack('!I', read(4))[0]
    if not 0 < size <= max_size:
        raise ValueError('Недопустимый размер сообщения.')
    return read(size)


def send_frame(conn, data):
    conn.sendall(struct.pack('!I', len(data)) + data)


class PrivateChatServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = 8

    def __init__(self, transport):
        self.transport = transport
        self.slots = threading.BoundedSemaphore(self.request_queue_size)
        super().__init__(('0.0.0.0', 0), PrivateChatHandler)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class PrivateChatHandler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            reply = self.server.transport.receive(receive_frame(self.request))
            send_frame(self.request, reply)
        except (OSError, EOFError, ValueError, struct.error):
            pass


class PrivateChatTransport:
    def __init__(self, store, deliver, read_receipt=None, typing=None, group_deliver=None, group_title=None):
        self.store = store
        self.deliver = deliver
        self.read_receipt = read_receipt
        self.typing = typing
        self.group_deliver = group_deliver
        self.group_title = group_title
        self.session = uuid4().bytes
        self.seen = OrderedDict()
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.server = None
        self.user_id = None

    def start(self):
        hostname = socket.gethostname()
        try:
            addresses = socket.gethostbyname_ex(hostname)[2]
        except OSError:
            addresses = []
        with self.lock:
            if self.stopped.is_set():
                return
            self.server = PrivateChatServer(self)
            self.endpoint = {'session': self.session.hex(), 'version': PROTOCOL_VERSION, 'stickers': True,
                             'group_titles': self.group_title is not None,
                             'typing': self.typing is not None, 'groups': self.group_deliver is not None, 'addresses': list(
                dict.fromkeys([*addresses, hostname, '127.0.0.1']))[:8], 'port': self.server.server_address[1]}
            threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True).start()
        try:
            self.user_id = self.store.publish_private_chat(self.endpoint)
            if self.stopped.is_set():
                self.store.clear_private_chat(self.session.hex())
        except Exception:
            self.stop()
            raise

    def renew(self):
        if not self.stopped.is_set():
            return self.store.publish_private_chat(self.endpoint, renew=True)

    def stop(self):
        self.stopped.set()
        with self.lock:
            self.seen.clear()
            if self.server:
                self.server.shutdown()
                self.server.server_close()
                self.server = None

    def send(self, user_id, message_id, text):
        encoded = text.encode('utf-8')
        if not encoded or len(encoded) > MAX_TEXT:
            raise ValueError('Сообщение пустое или слишком длинное.')
        self.send_packet(user_id, message_id, encoded)

    def send_receipt(self, user_id, message_id):
        self.send_packet(user_id, message_id, b'')

    def send_typing(self, user_id, active):
        self.send_packet(user_id, uuid4().bytes, TYPING_MARKER + bytes([active]))

    def send_sticker(self, user_id, message_id, png):
        if not 0 < len(png) <= MAX_PNG:
            raise ValueError('Недопустимый размер стикера.')
        self.send_packet(user_id, message_id, STICKER_MARKER + png)

    def send_group(self, members, recipients, message_id, payload, *, sticker=False, title=None):
        if self.user_id not in members or not 3 <= len(members) <= MAX_GROUP_SIZE or tuple(sorted(set(members))) != members:
            raise ValueError('Некорректный состав беседы.')
        if not set(recipients) <= (set(members) - {self.user_id}):
            raise ValueError('Получатель не входит в беседу.')
        encoded = b'' if payload is None else (payload if sticker else payload.encode('utf-8'))
        if (payload is None and (title is None or sticker)
                or payload is not None and not 0 < len(encoded) <= (MAX_PNG if sticker else MAX_TEXT)):
            raise ValueError('Сообщение пустое или слишком длинное.')
        people = self.store.private_chat_people(members)
        if len(people) != len(members):
            raise ValueError('Один из участников беседы больше недоступен.')
        if sticker:
            self.store.check_sticker_access()
        roster = GROUP_MARKER + bytes([len(members)]) + struct.pack('!' + 'Q' * len(members), *members)
        body = (STICKER_MARKER if sticker else b'') + encoded
        metadata = b''
        if title is not None:
            revision, author, name = title
            if not 0 < revision < 2**64 or author not in members or len(name) > MAX_GROUP_TITLE:
                raise ValueError('Некорректное название беседы.')
            name = name.encode('utf-8')
            metadata = GROUP_TITLE_MARKER + GROUP_TITLE_HEADER.pack(revision, author, len(name)) + name

        def deliver(user_id):
            try:
                self.send_packet(user_id, message_id, body, group=roster, sticker=sticker, group_title=metadata)
            except (OSError, ValueError) as error:
                return user_id, f'{people[user_id]} — {error}'
            return user_id, ''

        with ThreadPoolExecutor(max_workers=4) as pool:
            return {user_id: error for user_id, error in pool.map(deliver, sorted(recipients)) if error}

    def send_packet(self, user_id, message_id, encoded, *, group=b'', sticker=False, group_title=b''):
        if self.stopped.is_set() or self.user_id is None:
            raise ValueError('Личная переписка сейчас недоступна.')
        peer, _ = self.store.private_chat_peer(user_id)
        sticker = sticker or encoded.startswith(STICKER_MARKER)
        local, _ = self.store.private_chat_peer(self.user_id, sticker_sender=sticker)
        if local['session'] != self.endpoint['session']:
            raise ValueError('Личная переписка активна в другом сеансе TeamSync.')
        if peer.get('version') != PROTOCOL_VERSION:
            raise ValueError('Попросите сотрудника обновить и перезапустить TeamSync.')
        if group and peer.get('groups') is not True:
            if not encoded:
                return
            raise ValueError('Для участия в беседе сотруднику нужно обновить и перезапустить TeamSync.')
        if group_title and peer.get('group_titles') is not True:
            if not encoded:
                return
            group_title = b''
        if encoded.startswith(TYPING_MARKER) and peer.get('typing') is not True:
            return
        if sticker and peer.get('stickers') is not True:
            raise ValueError('Для получения стикеров сотруднику нужно обновить и перезапустить TeamSync.')
        header = HEADER.pack(PROTOCOL_VERSION, self.user_id, self.session, bytes.fromhex(peer['session']))
        body = header + message_id + group + group_title + encoded
        for address in peer['addresses']:
            if self.stopped.is_set():
                break
            try:
                with socket.create_connection((address, peer['port']), timeout=1.2) as conn:
                    conn.settimeout(6)
                    send_frame(conn, body)
                    reply = receive_frame(conn, len(message_id))
                    if reply == message_id:
                        return
            except (OSError, EOFError, ValueError):
                continue
        raise ValueError('Не удалось доставить сообщение. Проверьте, что TeamSync открыт у сотрудника.')

    def receive(self, frame):
        version, sender_id, sender_session, target = HEADER.unpack_from(frame)
        if (self.stopped.is_set() or version != PROTOCOL_VERSION or target != self.session
                or not 0 < sender_id < 2**63):
            raise ValueError('Сеанс личной переписки закрыт.')
        body = frame[HEADER.size:]
        if len(body) < 16:
            raise ValueError('Недопустимый размер сообщения.')
        message_id, data = body[:16], body[16:]
        members = None
        title = None
        if data.startswith(GROUP_MARKER):
            if len(data) < 2 or not self.group_deliver or not 3 <= data[1] <= MAX_GROUP_SIZE:
                raise ValueError('Некорректная беседа.')
            count = data[1]
            boundary = 2 + count * 8
            if len(data) <= boundary:
                raise ValueError('Беседа не содержит сообщения.')
            members = struct.unpack_from('!' + 'Q' * count, data, 2)
            if (tuple(sorted(set(members))) != members or not all(0 < member < 2**63 for member in members)
                    or sender_id not in members or self.user_id not in members):
                raise ValueError('Некорректный состав беседы.')
            data = data[boundary:]
            if data.startswith(GROUP_TITLE_MARKER):
                start = 1 + GROUP_TITLE_HEADER.size
                if self.group_title is None or len(data) < start:
                    raise ValueError('Некорректное название беседы.')
                revision, author, length = GROUP_TITLE_HEADER.unpack_from(data, 1)
                end = start + length
                if not revision or author not in members or length > 4 * MAX_GROUP_TITLE or end > len(data):
                    raise ValueError('Некорректное название беседы.')
                name = data[start:end].decode('utf-8')
                if len(name) > MAX_GROUP_TITLE or any(not c.isprintable() for c in name):
                    raise ValueError('Некорректное название беседы.')
                title = revision, author, name.strip()
                data = data[end:]
        peer, name = self.store.private_chat_peer(sender_id, sticker_sender=data.startswith(STICKER_MARKER))
        if peer.get('version') != PROTOCOL_VERSION or peer['session'] != sender_session.hex():
            raise ValueError('Сеанс отправителя изменился.')
        if not data and members is None:
            if self.read_receipt is not None:
                self.read_receipt(self, sender_id, message_id)
            return message_id
        if data.startswith(TYPING_MARKER):
            if members or data not in (TYPING_MARKER + b'\0', TYPING_MARKER + b'\1'):
                raise ValueError('Недопустимый статус набора.')
            if self.typing is not None:
                self.typing(self, sender_id, bool(data[-1]))
            return message_id
        if not data:
            content = None
        elif data.startswith(STICKER_MARKER):
            if not 0 < len(data) - len(STICKER_MARKER) <= MAX_PNG:
                raise ValueError('Недопустимый размер стикера.')
            content = read_image(data[len(STICKER_MARKER):], STICKER_SIDE, png_only=True)
        else:
            if len(data) > MAX_TEXT:
                raise ValueError('Недопустимый размер сообщения.')
            content = data.decode('utf-8')
        if members:
            people = self.store.private_chat_people(members)
            if len(people) != len(members):
                raise ValueError('Один из участников беседы больше недоступен.')
        with self.lock:
            if self.stopped.is_set():
                raise ValueError('Сеанс личной переписки закрыт.')
            key = (sender_id, message_id, members)
            if key not in self.seen:
                if members:
                    if title is not None:
                        self.group_title(self, members, people, title)
                    if content is not None:
                        self.group_deliver(self, members, people, sender_id, content, message_id)
                else:
                    self.deliver(self, sender_id, name, content, message_id)
                self.seen[key] = None
                if len(self.seen) > 1024:
                    self.seen.popitem(last=False)
        return message_id


class MessageText(QTextEdit):
    def __init__(self, text, outgoing):
        super().__init__()
        self.setObjectName('PrivateChatText')
        self.setFrameStyle(QFrame.NoFrame)
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setWordWrapMode(QTextOption.WordWrap)
        self.document().setDocumentMargin(0)
        self.document().documentLayout().documentSizeChanged.connect(self.fit_height)
        self.setPlainText(text)
        self.setAccessibleDescription('Исходящее сообщение' if outgoing else 'Входящее сообщение')

    def fit_height(self, size):
        self.setFixedHeight(max(self.fontMetrics().height(), ceil(size.height())))

    def wheelEvent(self, event):
        event.ignore()


class MessageSticker(QToolButton):
    def __init__(self, image, outgoing):
        super().__init__()
        self.image = image
        self.setObjectName('PrivateChatSticker')
        self.setAutoRaise(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setIcon(QIcon(QPixmap.fromImage(image)))
        self.setAccessibleName('Открыть стикер')
        self.setAccessibleDescription('Исходящий стикер' if outgoing else 'Входящий стикер')
        self.setToolTip('Открыть стикер')
        self.clicked.connect(lambda: show_sticker(self, self.image))

    def fit(self, width):
        size = self.image.size().scaled(width, 180, Qt.KeepAspectRatio)
        size = size.boundedTo(self.image.size()).expandedTo(QSize(1, 1))
        self.setIconSize(size)
        self.setFixedSize(size + QSize(4, 4))


class ReceiptIcon(QWidget):
    def __init__(self):
        super().__init__()
        self.state = ''
        self.setFixedSize(17, 13)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        color = TOKENS['selected_text'] if self.state == 'read' else TOKENS['muted']
        painter.setPen(QPen(QColor(color), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if self.state == 'partial':
            painter.drawEllipse(QPointF(8, 6), 2.5, 2.5)
        else:
            painter.drawLine(QPointF(2.5, 6.5), QPointF(5.5, 9.5))
            painter.drawLine(QPointF(5.5, 9.5), QPointF(11.5, 3.5))
            if self.state == 'read':
                painter.drawLine(QPointF(9.5, 9.5), QPointF(15.5, 3.5))


class MessageStamp(QWidget):
    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(3)
        self.time = QLabel(QTime.currentTime().toString('HH:mm'))
        self.time.setObjectName('PrivateChatTime')
        row.addWidget(self.time)
        self.receipt = ReceiptIcon()
        self.receipt.hide()
        row.addWidget(self.receipt)

    def set_receipt(self, state, description):
        self.receipt.state = state
        self.receipt.show()
        self.receipt.update()
        self.setToolTip(description)
        self.setAccessibleName(f'{self.time.text()} · {description}')


class MessageTimeline(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setObjectName('PrivateChatTimeline')
        self.setAccessibleName('История личной переписки')
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.horizontalScrollBar().setAccessibleName('Горизонтальная прокрутка личной переписки')
        canvas = QWidget()
        canvas.setObjectName('PrivateChatCanvas')
        self.rows = QVBoxLayout(canvas)
        self.rows.setContentsMargins(16, 14, 16, 14)
        self.rows.setSpacing(8)
        self.rows.addStretch(1)
        self.setWidget(canvas)
        self.bubbles = []
        self.follow = QTimer(self)
        self.follow.setSingleShot(True)
        self.follow.timeout.connect(self.scroll_to_end)

    def append_message(self, content, *, outgoing, author=None):
        bar = self.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        bubble = QFrame()
        bubble.setObjectName('PrivateChatBubble')
        bubble.setProperty('outgoing', outgoing)
        layout = QVBoxLayout(bubble)
        layout.setContentsMargins(12, 7, 12, 7)
        layout.setSpacing(2)
        if author:
            label = QLabel(author)
            label.setObjectName('PrivateChatTime')
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            layout.addWidget(label)
        body = MessageSticker(content, outgoing) if isinstance(content, QImage) else MessageText(content, outgoing)
        layout.addWidget(body)
        stamp = MessageStamp()
        layout.addWidget(stamp, 0, Qt.AlignRight)
        row_layout.addWidget(bubble, 0, Qt.AlignTop | (Qt.AlignRight if outgoing else Qt.AlignLeft))
        self.rows.insertWidget(self.rows.count() - 1, row, alignment=Qt.AlignLeft)
        body.ensurePolished()
        self.bubbles.append((bubble, body))
        self.fit_bubble(bubble, body)
        if at_end or outgoing:
            self.follow.start(0)
        return stamp

    def fit_bubble(self, bubble, body):
        margins = self.rows.contentsMargins()
        available = max(1, self.viewport().width() - margins.left() - margins.right())
        row = bubble.parentWidget()
        if isinstance(body, MessageSticker):
            body.fit(max(1, min(180, int(available * 0.75) - 30)))
            bubble.setFixedWidth(max(76, body.width() + 24))
            row.setMinimumHeight(bubble.sizeHint().height())
        else:
            text = body.toPlainText()
            measure = body.fontMetrics().horizontalAdvance
            natural = max(map(measure, text.splitlines()), default=0)
            preferred = min(max(76, natural + 26), int(available * 0.75), 540)
            document = body.document()
            document.setTextWidth(max(1, preferred - 26))
            width = max(preferred, ceil(document.size().width()) + 26)
            bubble.setFixedWidth(width)
            document.setTextWidth(max(1, width - 26))
            body.fit_height(document.size())
        row.setFixedWidth(max(available, bubble.width()))

    def resizeEvent(self, event):
        bar = self.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        super().resizeEvent(event)
        for bubble, body in self.bubbles:
            self.fit_bubble(bubble, body)
        if at_end:
            self.follow.start(0)

    def scroll_to_end(self):
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())


class PrivateConversation(QWidget):
    def __init__(self, name, send, parent):
        super().__init__(parent)
        self.retry = None
        self.pending_sticker = None
        self.pending_receipts = []
        self.ready_receipts = []
        self.receipts_in_flight = False
        self.outgoing_stamps = {}
        self.group_reads = {}
        self.group_failures = {}
        self.early_read = None
        self.avatar_loading = False
        self.peer_name = name
        self.group_members_label = name
        self.group_title = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QFrame()
        header.setObjectName('PrivateChatHeader')
        header_row = QHBoxLayout(header)
        header_row.setContentsMargins(16, 12, 16, 10)
        header_row.setSpacing(10)
        self.avatar = QLabel()
        self.avatar.setObjectName('TiPersonInitials')
        self.avatar.setAlignment(Qt.AlignCenter)
        self.avatar.setFixedSize(34, 34)
        self.set_avatar(None)
        header_row.addWidget(self.avatar)
        heading = QVBoxLayout()
        heading.setSpacing(3)
        header_row.addLayout(heading, 1)
        self.title = QLabel(name)
        self.title.setTextFormat(Qt.PlainText)
        self.title.setWordWrap(True)
        self.title.setObjectName('SectionTitle')
        heading.addWidget(self.title)
        self.typing = TypingLabel('История хранится до выхода из TeamSync')
        heading.addWidget(self.typing)
        self.rename = QPushButton('Название…')
        self.rename.setAutoDefault(False)
        self.rename.setAccessibleName('Изменить название беседы')
        self.rename.hide()
        header_row.addWidget(self.rename)
        layout.addWidget(header)
        self.timeline = MessageTimeline()
        layout.addWidget(self.timeline, 1)
        composer = QFrame()
        composer.setObjectName('PrivateChatComposer')
        compose = QVBoxLayout(composer)
        compose.setContentsMargins(14, 10, 14, 10)
        self.preview = QWidget()
        preview_row = QHBoxLayout(self.preview)
        preview_row.setContentsMargins(0, 0, 0, 0)
        self.preview_image = QLabel()
        self.preview_image.setAccessibleName('Предпросмотр стикера')
        preview_row.addWidget(self.preview_image)
        self.remove_sticker = QPushButton('Убрать стикер')
        self.remove_sticker.setAutoDefault(False)
        self.remove_sticker.clicked.connect(self.clear_sticker)
        preview_row.addWidget(self.remove_sticker)
        preview_row.addStretch()
        self.preview.hide()
        compose.addWidget(self.preview)
        self.input = StickerInput()
        self.input.setAcceptRichText(False)
        self.input.setWordWrapMode(QTextOption.WordWrap)
        self.input.setAccessibleName('Сообщение сотруднику')
        self.input.setPlaceholderText('Написать сообщение…')
        compose.addWidget(self.input)
        row = QHBoxLayout()
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        row.addWidget(self.status, 1)
        self.sticker_button = QPushButton('Стикеры')
        self.sticker_button.setAutoDefault(False)
        row.addWidget(self.sticker_button)
        self.send_button = QPushButton('Отправить')
        self.send_button.setObjectName('primary')
        self.send_button.setEnabled(False)
        self.send_button.clicked.connect(lambda: send(self))
        self.input.sendRequested.connect(self.send_button.click)
        self.input.textChanged.connect(self.update_send)
        row.addWidget(self.send_button)
        compose.addLayout(row)
        layout.addWidget(composer)
        self.input.document().documentLayout().documentSizeChanged.connect(self.fit_input)
        self.input.horizontalScrollBar().rangeChanged.connect(self.fit_input)
        self.fit_input()

    def fit_input(self):
        field = self.input
        margins = field.contentsMargins()
        frame_height = margins.top() + margins.bottom()
        scrollbar = field.horizontalScrollBar()
        if scrollbar.maximum() > 0:
            frame_height += scrollbar.sizeHint().height()
        line_height = field.fontMetrics().lineSpacing()
        text_height = max(2 * line_height, ceil(field.document().size().height()))
        field.setFixedHeight(min(text_height + frame_height, max(64, self.height() // 2)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_input()

    def set_avatar(self, data):
        pixmap = QPixmap.fromImage(avatar_image(data)) if data else QPixmap()
        if pixmap.isNull():
            self.avatar.setText(''.join(word[0].upper() for word in self.peer_name.split()[:2]) or '·')
            self.avatar.setAccessibleName('Инициалы собеседника')
        else:
            scale = self.avatar.devicePixelRatioF()
            pixmap = pixmap.scaled(self.avatar.size() * scale, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            pixmap.setDevicePixelRatio(scale)
            self.avatar.setPixmap(pixmap)
            self.avatar.setAccessibleName('Аватар собеседника')

    def update_send(self):
        has_sticker = self.pending_sticker is not None
        self.send_button.setEnabled(not self.input.isReadOnly() and (has_sticker or bool(self.input.toPlainText().strip())))

    def set_sending(self, sending):
        self.input.setReadOnly(sending)
        self.sticker_button.setEnabled(not sending)
        self.remove_sticker.setEnabled(not sending)
        self.update_send()

    def preview_sticker(self, png, image):
        self.pending_sticker = png, image
        self.preview_image.setPixmap(QPixmap.fromImage(image).scaled(80, 72, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.preview.show()
        self.update_send()

    def clear_sticker(self):
        self.pending_sticker = None
        self.preview.hide()
        self.preview_image.clear()
        self.update_send()


class PrivateChatLauncher(QPushButton):
    def __init__(self):
        super().__init__()
        self.setObjectName('PrivateChatLauncher')
        self.setProperty('symbol', 'private_chat')
        self.setIcon(symbol_icon('private_chat'))
        self.setIconSize(QSize(22, 22))
        self.setFixedSize(40, 40)
        self.setCursor(Qt.PointingHandCursor)
        self.set_unread(0)

    def set_unread(self, count):
        self.unread = count
        label = 'Личные переписки'
        if count:
            label += f'. Непрочитанных сообщений: {count}'
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.unread:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor('#56D4B6'))
        text = str(self.unread) if self.unread <= 99 else '99+'
        width = 24 if len(text) > 2 else 19
        badge = QRect(self.width() - width - 1, 1, width, 16)
        painter.drawRoundedRect(badge, 8, 8)
        font = painter.font()
        font.setPixelSize(9)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor('#123931'))
        painter.drawText(badge, Qt.AlignCenter, text)


class PrivateChatDialog(QDialog):
    unread_changed = pyqtSignal(int)
    conversation_read = pyqtSignal(object)

    def __init__(self, new_chat, parent):
        super().__init__(parent)
        self.setWindowTitle('Личные переписки')
        self.resize(860, 610)
        self.setMinimumSize(540, 400)
        self.conversations = {}
        self.items = {}
        self.unread = {}
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        sidebar = QFrame()
        sidebar.setObjectName('PrivateChatSidebar')
        sidebar.setFixedWidth(200)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(10, 12, 10, 10)
        side.setSpacing(8)
        add = QPushButton('Новая переписка…')
        add.clicked.connect(new_chat)
        side.addWidget(add)
        self.peers = QListWidget()
        self.peers.setObjectName('PrivateChatPeers')
        self.peers.setAccessibleName('Список личных переписок')
        self.peers.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.peers.currentItemChanged.connect(self.select)
        side.addWidget(self.peers, 1)
        layout.addWidget(sidebar)
        self.stack = QStackedWidget()
        empty = QLabel('Пока нет личных переписок')
        empty.setObjectName('Muted')
        empty.setAlignment(Qt.AlignCenter)
        empty.setWordWrap(True)
        self.stack.addWidget(empty)
        layout.addWidget(self.stack, 1)

    def conversation(self, user_id, name, send):
        chat = self.conversations.get(user_id)
        if chat is None:
            chat = self.conversations[user_id] = PrivateConversation(name, send, self.stack)
            self.stack.addWidget(chat)
            item = self.items[user_id] = QListWidgetItem(name)
            item.setData(Qt.UserRole, user_id)
            item.setData(Qt.UserRole + 1, name)
            item.setToolTip(name)
            self.peers.addItem(item)
            chat.timeline.verticalScrollBar().valueChanged.connect(lambda _: self.mark_current_read())
            chat.timeline.follow.timeout.connect(self.mark_current_read)
        return chat

    def select(self, item, previous=None):
        if item is None:
            return
        user_id = item.data(Qt.UserRole)
        chat = self.conversations[user_id]
        self.stack.setCurrentWidget(chat)
        if self.isVisible() and not self.isMinimized():
            self.mark_current_read()

    def mark_current_read(self):
        item = self.peers.currentItem()
        if item is None or not self.isVisible() or self.isMinimized() or not self.isActiveWindow():
            return
        user_id = item.data(Qt.UserRole)
        bar = self.conversations[user_id].timeline.verticalScrollBar()
        if bar.value() < bar.maximum() - 4 or self.unread.pop(user_id, None) is None:
            return
        item.setText(item.data(Qt.UserRole + 1))
        item.setData(Qt.AccessibleDescriptionRole, None)
        self.unread_changed.emit(sum(self.unread.values()))
        self.conversation_read.emit(user_id)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and self.isVisible() and self.isActiveWindow():
            self.mark_current_read()

    def show_conversation(self, user_id=None):
        if user_id is not None:
            self.peers.setCurrentItem(self.items[user_id])
        elif self.peers.currentItem() is None and self.items:
            self.peers.setCurrentRow(0)
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        self.mark_current_read()
        item = self.peers.currentItem()
        if item:
            self.conversations[item.data(Qt.UserRole)].input.setFocus()

    def mark_unread(self, user_id):
        count = self.unread[user_id] = self.unread.get(user_id, 0) + 1
        item = self.items[user_id]
        item.setText('({}) {}'.format(count, item.data(Qt.UserRole + 1)))
        item.setData(Qt.AccessibleDescriptionRole, 'Непрочитанных сообщений: {}'.format(count))
        self.unread_changed.emit(sum(self.unread.values()))

    def set_group_title(self, members, title):
        chat = self.conversations[members]
        if chat.group_title is not None and chat.group_title[:2] >= title[:2]:
            return
        chat.group_title = title
        chat.peer_name = title[2] or chat.group_members_label
        chat.title.setText(chat.peer_name)
        chat.avatar.setText(''.join(word[0].upper() for word in title[2].split()[:2]) or 'Г')
        roster = escape(chat.group_members_label)
        chat.title.setToolTip(f'<qt>{roster}</qt>')
        item = self.items[members]
        item.setData(Qt.UserRole + 1, chat.peer_name)
        count = self.unread.get(members, 0)
        item.setText(f'({count}) {chat.peer_name}' if count else chat.peer_name)
        tooltip = f'{escape(chat.peer_name)}<br>{roster}' if title[2] else roster
        item.setToolTip(f'<qt>{tooltip}</qt>')


class PrivateChats(QObject):
    delivered = pyqtSignal(object, 'qint64', str, object, object)
    read_received = pyqtSignal(object, 'qint64', object)
    typing_received = pyqtSignal(object, 'qint64', bool)
    group_delivered = pyqtSignal(object, object, object, 'qint64', object, object)
    group_title_received = pyqtSignal(object, object, object, object)
    unread_changed = pyqtSignal(int)
    incoming_message = pyqtSignal(object, str)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.transport = None
        self.ready = False
        self.renewing = False
        self.dialog = None
        self.timer = QTimer(self)
        self.timer.setInterval(60_000)
        self.timer.timeout.connect(self.renew)
        self.delivered.connect(self.receive)
        self.read_received.connect(self.receive_receipt)
        self.typing_received.connect(self.receive_typing)
        self.group_delivered.connect(self.receive_group)
        self.group_title_received.connect(self.receive_group_title)

    def start(self, store):
        if self.transport is not None:
            return
        transport = self.transport = PrivateChatTransport(store, self.delivered.emit, self.read_received.emit,
                                                          self.typing_received.emit, self.group_delivered.emit,
                                                          self.group_title_received.emit)
        self.error = ''

        def done(_, error):
            if self.transport is not transport:
                return
            if error:
                self.error = str(error)
                return
            self.ready = True
            self.timer.start()

        self.window.work(transport.start, done)

    def renew(self):
        transport = self.transport
        if transport is None or self.renewing:
            return
        self.renewing = True

        def done(user_id, error):
            self.renewing = False
            if self.transport is transport and not error and user_id is None:
                self.timer.stop()
                transport.stop()
                self.ready = False
                self.error = 'Личная переписка активна в другом сеансе TeamSync.'
            elif self.transport is transport and not error and self.dialog is not None:
                for peer_id in self.dialog.conversations:
                    self.flush_receipts(peer_id)

        self.window.work(transport.renew, done)

    def stop(self):
        self.timer.stop()
        if self.transport:
            transport = self.transport
            transport.stop()
            self.transport = None
            self.window.work(lambda: transport.store.clear_private_chat(transport.session.hex()),
                             lambda *_: None, background=True)
        self.ready = False
        if self.dialog:
            self.dialog.close()
            self.dialog.deleteLater()
            self.dialog = None
        self.unread_changed.emit(0)

    def window_dialog(self):
        if self.dialog is None:
            self.dialog = PrivateChatDialog(self.new_chat, self.window)
            self.dialog.unread_changed.connect(self.unread_changed.emit)
            self.dialog.conversation_read.connect(self.send_receipts)
            self.dialog.peers.currentItemChanged.connect(
                lambda item, _: self.load_avatar(item.data(Qt.UserRole)) if item is not None else None)
        return self.dialog

    def new_chat(self):
        transport = self.transport
        dialog = self.dialog
        if not self.ready or transport is None or dialog is None:
            return

        def loaded(result, error):
            if self.transport is not transport or self.dialog is not dialog or not dialog.isVisible():
                return
            if error:
                self.window.status.setText(str(error))
                return
            people, online = result
            picker = QDialog(dialog)
            picker.setWindowTitle('Новая переписка')
            picker.resize(420, 440)
            layout = QVBoxLayout(picker)
            users = QListWidget()
            users.setAccessibleName('Участники переписки')
            users.setIconSize(QSize(12, 12))
            dot = QPixmap(12, 12)
            dot.fill(Qt.transparent)
            painter = QPainter(dot)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor('#229654'))
            painter.drawEllipse(2, 2, 8, 8)
            painter.end()
            online_icon = QIcon(dot)
            items = {}
            for user_id, name in people.items():
                if user_id != transport.user_id:
                    item = items[user_id] = QListWidgetItem(name, users)
                    item.setData(Qt.UserRole, user_id)
                    item.setCheckState(Qt.Unchecked)
            layout.addWidget(users)
            title_label = QLabel('Название беседы')
            title = QLineEdit()
            title.setAccessibleName('Название беседы')
            title_label.setBuddy(title)
            title.setPlaceholderText('Необязательно')
            title.setMaxLength(MAX_GROUP_TITLE)
            layout.addWidget(title_label)
            layout.addWidget(title)
            actions = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
            create = actions.button(QDialogButtonBox.Ok)
            create.setText('Открыть')
            actions.button(QDialogButtonBox.Cancel).setText('Отмена')
            actions.accepted.connect(picker.accept)
            actions.rejected.connect(picker.reject)
            layout.addWidget(actions)

            def selected():
                return [users.item(row).data(Qt.UserRole) for row in range(users.count())
                        if users.item(row).checkState() == Qt.Checked]

            def enable_open():
                count = len(selected())
                create.setEnabled(0 < count < MAX_GROUP_SIZE)
                title_label.setVisible(count > 1)
                title.setVisible(count > 1)

            users.itemChanged.connect(enable_open)
            enable_open()

            def show_presence(active):
                for user_id, item in items.items():
                    is_online = user_id in active
                    text = 'TeamSync запущен' if is_online else 'Сеанс TeamSync не обнаружен'
                    if item.toolTip() != text:
                        item.setIcon(online_icon if is_online else QIcon())
                        item.setToolTip(text)
                        item.setData(Qt.AccessibleDescriptionRole, text)

            show_presence(online)
            presence_timer = QTimer(picker)
            presence_timer.setObjectName('PrivateChatPresenceTimer')
            presence_timer.setSingleShot(True)

            def refresh_presence():
                def done(current, error):
                    if not picker_open or self.transport is not transport:
                        return
                    if not error:
                        show_presence(current[1])
                    presence_timer.start(10000)

                self.window.work(transport.store.private_chat_candidates, done, background=True)

            presence_timer.timeout.connect(refresh_presence)
            presence_timer.start(10000)
            picker_open = True
            accepted = picker.exec_() == QDialog.Accepted
            picker_open = False
            presence_timer.stop()
            peers = selected()
            name = ' '.join(title.text().split())
            picker.deleteLater()
            if not accepted or self.transport is not transport or self.dialog is not dialog:
                return
            if len(peers) == 1:
                self.open(peers[0], people[peers[0]])
            elif 1 < len(peers) < MAX_GROUP_SIZE:
                members = tuple(sorted([transport.user_id, *peers]))
                chat = self.group_conversation(members, people)
                if name:
                    self.set_group_title(members, chat, name)
                dialog.show_conversation(members)

        self.window.work(transport.store.private_chat_candidates, loaded)

    def group_conversation(self, members, people):
        name = ', '.join(people[member] for member in members if member != self.transport.user_id)
        return self.conversation(members, 'Беседа · ' + name)

    def set_group_title(self, members, chat, name):
        current = chat.group_title
        if not current and not name or current and current[2] == name:
            return None
        if any(not c.isprintable() for c in name):
            chat.status.setText('Название содержит недопустимые символы.')
            return None
        title = ((current[0] if current else 0) + 1, self.transport.user_id, name)
        self.dialog.set_group_title(members, title)
        return title

    def rename_group(self, members, chat):
        transport = self.transport
        dialog = self.dialog
        if not self.ready or transport is None or transport.user_id is None:
            return
        current = chat.group_title[2] if chat.group_title else ''
        name, accepted = QInputDialog.getText(chat, 'Название беседы', 'Название', text=current)
        if not accepted or self.transport is not transport or self.dialog is not dialog:
            return
        name = ' '.join(name.split())
        if len(name) > MAX_GROUP_TITLE:
            chat.status.setText(f'Введите название длиной до {MAX_GROUP_TITLE} символов.')
            return
        title = self.set_group_title(members, chat, name)
        if title is None:
            return
        recipients = set(members) - {transport.user_id}
        message_id = uuid4().bytes

        def done(failed, error):
            if self.transport is transport and self.dialog is dialog and chat.group_title == title:
                if error or failed:
                    chat.status.setText('Название обновится у остальных участников при следующей доставке сообщения.')

        self.window.work(lambda: transport.send_group(members, recipients, message_id, None, title=title), done)

    def receive_group_title(self, transport, members, people, title):
        if self.transport is transport and not self.window.access_restricted:
            self.group_conversation(members, people)
            self.dialog.set_group_title(members, title)

    def conversation(self, user_id, name):
        dialog = self.window_dialog()
        existing = dialog.conversations.get(user_id)
        if existing is not None:
            return existing
        chat = dialog.conversation(user_id, name, lambda chat: self.send(user_id, chat))
        if isinstance(user_id, tuple):
            chat.avatar.setText('Г')
            chat.avatar.setAccessibleName('Групповая беседа')
            chat.rename.show()
            chat.rename.clicked.connect(lambda: self.rename_group(user_id, chat))
        chat.typing_publisher = TypingPublisher(chat.input, self.window, lambda _: self.typing_target(user_id))
        chat.sticker_button.clicked.connect(lambda: self.choose_sticker(chat))
        chat.input.imagePasted.connect(lambda png: self.prepare_chat_sticker(chat, png, pasted=True))
        self.load_avatar(user_id)
        return chat

    def load_avatar(self, user_id):
        dialog, store = self.dialog, self.window.store
        if dialog is None or store is None or isinstance(user_id, tuple):
            return
        chat = dialog.conversations[user_id]
        if chat.avatar_loading:
            return
        chat.avatar_loading = True

        def done(profile, error):
            if self.dialog is dialog and self.window.store is store:
                chat.avatar_loading = False
                if not error:
                    chat.set_avatar(profile['avatar'])

        self.window.work(lambda: store.employee_profile(user_id), done, background=True)

    def typing_target(self, user_id):
        if self.ready and self.transport and not isinstance(user_id, tuple):
            return partial(self.transport.send_typing, user_id)
        return None

    def receive_typing(self, transport, user_id, active):
        if self.transport is transport and self.dialog and not self.window.access_restricted:
            chat = self.dialog.conversations.get(user_id)
            if chat is not None:
                chat.typing.show_people((chat.peer_name,) if active else ())

    def open_inbox(self):
        dialog = self.window_dialog()
        dialog.show_conversation(next(iter(dialog.unread), None))

    def unread_count(self, user_id):
        return self.dialog.unread.get(user_id, 0) if self.dialog else 0

    def open_notification(self, user_id):
        if self.dialog and user_id in self.dialog.conversations:
            self.dialog.show_conversation(user_id)

    def open(self, user_id, name):
        chat = self.conversation(user_id, name)
        if self.dialog.stack.currentWidget() is chat:
            self.load_avatar(user_id)
        self.dialog.show_conversation(user_id)

    def receive(self, transport, user_id, name, content, message_id):
        if self.transport is transport and not self.window.access_restricted:
            chat = self.conversation(user_id, name)
            chat.typing.show_people(())
            chat.pending_receipts.append((user_id, message_id))
            self.dialog.mark_unread(user_id)
            chat.timeline.append_message(content, outgoing=False)
            QTimer.singleShot(0, self.dialog.mark_current_read)
            self.incoming_message.emit(user_id, name)

    def receive_group(self, transport, members, people, user_id, content, message_id):
        if self.transport is transport and not self.window.access_restricted:
            chat = self.group_conversation(members, people)
            chat.pending_receipts.append((user_id, message_id))
            self.dialog.mark_unread(members)
            chat.timeline.append_message(content, outgoing=False, author=people[user_id])
            QTimer.singleShot(0, self.dialog.mark_current_read)
            self.incoming_message.emit(members, chat.peer_name)

    def send_receipts(self, user_id):
        chat = self.dialog.conversations[user_id]
        chat.ready_receipts.extend(chat.pending_receipts)
        chat.pending_receipts.clear()
        self.flush_receipts(user_id)

    def flush_receipts(self, user_id):
        transport = self.transport
        chat = self.dialog.conversations[user_id]
        if not transport or not chat.ready_receipts or chat.receipts_in_flight:
            return
        messages, chat.ready_receipts = chat.ready_receipts, []
        chat.receipts_in_flight = True

        def deliver():
            failed = []
            for peer_id, message_id in messages:
                try:
                    transport.send_receipt(peer_id, message_id)
                except (OSError, ValueError):
                    failed.append((peer_id, message_id))
            return failed

        def done(remaining, error):
            if self.transport is not transport:
                return
            chat.receipts_in_flight = False
            if error or remaining:
                chat.ready_receipts[:0] = messages if error else remaining
            else:
                self.flush_receipts(user_id)

        self.window.work(deliver, done, background=True)

    @staticmethod
    def mark_stamp(stamp, read):
        stamp.set_receipt('read' if read else 'delivered', 'Прочитано' if read else 'Доставлено')

    def receive_receipt(self, transport, user_id, message_id):
        if self.transport is not transport or not self.dialog or self.window.access_restricted:
            return
        for key, group in self.dialog.conversations.items():
            if isinstance(key, tuple) and message_id in group.group_reads and user_id in key:
                read_by = group.group_reads[message_id]
                read_by.add(user_id)
                stamp = group.outgoing_stamps.get(message_id)
                if stamp is not None and message_id not in group.group_failures:
                    self.mark_stamp(stamp, read_by.issuperset(set(key) - {transport.user_id}))
                return
        chat = self.dialog.conversations.get(user_id)
        if not chat:
            return
        stamp = chat.outgoing_stamps.get(message_id)
        if stamp is not None:
            self.mark_stamp(stamp, True)
        elif chat.retry and chat.retry[1] == message_id:
            chat.early_read = message_id

    def choose_sticker(self, chat):
        store = self.window.store
        if not store or self.window.access_restricted or chat.input.isReadOnly():
            return
        dialog = StickerPackDialog(store, self.window.work, chat)
        if dialog.exec_() == QDialog.Accepted and dialog.selected_sticker:
            self.prepare_chat_sticker(chat, dialog.selected_sticker)
        dialog.deleteLater()

    def prepare_chat_sticker(self, chat, source, *, pasted=False):
        store = self.window.store
        if not store or self.window.access_restricted or chat.input.isReadOnly():
            return
        dialog = self.dialog
        chat.set_sending(True)
        chat.status.setText('Подготовка стикера…')

        def prepare():
            store.check_sticker_access()
            png = prepare_sticker(source)[0] if pasted else source
            return png, read_image(png, STICKER_SIDE, png_only=True)

        def done(result, error):
            if self.dialog is not dialog:
                return
            chat.set_sending(False)
            if error:
                chat.status.setText(str(error))
            else:
                chat.preview_sticker(*result)
                chat.input.setFocus()
                chat.status.clear()

        self.window.work(prepare, done)

    def send(self, user_id, chat):
        if chat.input.isReadOnly():
            return
        sticker = chat.pending_sticker
        payload = sticker[0] if sticker else chat.input.toPlainText().strip()
        if not payload:
            return
        if not self.ready:
            chat.status.setText(getattr(self, 'error', '') or 'Сеанс личной переписки ещё запускается.')
            return
        transport = self.transport
        if not chat.retry or chat.retry[0] != payload:
            chat.retry = payload, uuid4().bytes
        message_id = chat.retry[1]
        if isinstance(user_id, tuple):
            self.send_group(user_id, chat, payload, sticker, message_id)
            return
        chat.typing_publisher.clear()
        chat.set_sending(True)
        chat.status.setText('Отправка…')

        def done(_, error):
            if self.transport is not transport:
                return
            chat.set_sending(False)
            if error:
                if isinstance(error, StickerRestricted):
                    chat.retry = None
                    chat.clear_sticker()
                chat.status.setText(str(error))
                return
            stamp = chat.timeline.append_message(sticker[1] if sticker else payload, outgoing=True)
            chat.outgoing_stamps[message_id] = stamp
            self.mark_stamp(stamp, chat.early_read == message_id)
            chat.early_read = None
            if sticker:
                chat.clear_sticker()
            else:
                chat.input.clear()
            chat.status.clear()
            chat.retry = None

        deliver = transport.send_sticker if sticker else transport.send
        self.window.work(lambda: deliver(user_id, message_id, payload), done)

    def send_group(self, members, chat, payload, sticker, message_id):
        transport = self.transport
        recipients = set(members) - {transport.user_id}
        pending = chat.group_failures.get(message_id, recipients)
        read_by = chat.group_reads.setdefault(message_id, set())
        title = chat.group_title
        chat.set_sending(True)
        chat.status.setText('Отправка участникам беседы…')

        def done(failed, error):
            if self.transport is not transport:
                return
            chat.set_sending(False)
            if error:
                if isinstance(error, StickerRestricted):
                    chat.retry = None
                    chat.clear_sticker()
                chat.status.setText(str(error))
                return
            if failed:
                chat.group_failures[message_id] = set(failed)
            else:
                chat.group_failures.pop(message_id, None)
            delivered = len(recipients) - len(failed)
            stamp = chat.outgoing_stamps.get(message_id)
            if delivered and stamp is None:
                stamp = chat.timeline.append_message(sticker[1] if sticker else payload, outgoing=True)
                chat.outgoing_stamps[message_id] = stamp
            if failed:
                if stamp is not None:
                    stamp.set_receipt('partial', f'Доставлено {delivered} из {len(recipients)}')
                chat.status.setText('\n'.join([*failed.values(), 'Повторите отправку для оставшихся участников.']))
                return
            self.mark_stamp(stamp, read_by.issuperset(recipients))
            if sticker:
                chat.clear_sticker()
            else:
                chat.input.clear()
            chat.status.clear()
            chat.retry = None

        self.window.work(lambda: transport.send_group(members, pending, message_id, payload,
                                                      sticker=sticker is not None, title=title), done)
