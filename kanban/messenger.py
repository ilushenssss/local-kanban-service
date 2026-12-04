"""Shared local team chat, separate from task discussions; no network services."""
import uuid
from functools import partial
from PyQt5.QtCore import Qt, QTimer, QSize, QUrl, QPoint
from PyQt5.QtGui import QImage, QPixmap, QTextDocument, QTextTable
from PyQt5.QtWidgets import QAction, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTextEdit, QTextBrowser, QDialog, QDialogButtonBox, QListWidget, QSizePolicy
from .theme import TOKENS, set_symbol
from .widgets import ElidedLabel
from .presentation import comments_html
from .stickers import prepare_sticker
from .store import StickerRestricted
from .avatars import avatar_resources
from .chat_typing import TypingLabel, TypingPublisher
from .people import open_employee_profile
from .sticker_pack import StickerInput, StickerPackDialog, show_sticker


class StickerTimeline(QTextBrowser):
    def loadResource(self, kind, url):
        return None


def message_context_menu(timeline, position, message_tables, show_readers):
    table = timeline.cursorForPosition(position).currentTable()
    message_id = message_tables.get(table.firstPosition()) if table else None
    menu = timeline.createStandardContextMenu(position)
    if message_id is not None:
        action = menu.actions()[0] if menu.actions() else None
        menu.insertSeparator(action)
        readers = QAction('Кто прочитал…', menu)
        readers.triggered.connect(lambda: show_readers(message_id))
        menu.insertAction(menu.actions()[0], readers)
    menu.exec_(timeline.viewport().mapToGlobal(position))
    menu.deleteLater()


def show_message_readers(owner, names):
    dialog = QDialog(owner)
    dialog.setWindowTitle('Прочитали сообщение')
    layout = QVBoxLayout(dialog)
    if names:
        listing = QListWidget()
        listing.addItems(names)
        layout.addWidget(listing)
    else:
        layout.addWidget(QLabel('Пока никто не прочитал сообщение.'))
    actions = QDialogButtonBox()
    close = actions.addButton('Закрыть', QDialogButtonBox.RejectRole)
    close.clicked.connect(dialog.reject)
    layout.addWidget(actions)
    dialog.exec_()
    dialog.deleteLater()


class ChatBubble(QPushButton):
    def __init__(self, parent):
        super().__init__(parent)
        self._unread = 0
        self.setObjectName('ChatLauncher')
        self.setMinimumWidth(34)
        self.setFixedHeight(34)
        set_symbol(self, 'chat', '#FFFFFF')
        self.setIconSize(QSize(18, 18))
        self.setCursor(Qt.PointingHandCursor)
        self.unread = 0

    @property
    def unread(self):
        return self._unread

    @unread.setter
    def unread(self, count):
        self._unread = count
        self.setText('99+' if count > 99 else str(count) if count else '')
        self.setAccessibleName('Открыть чат доски. Непрочитанных: {}'.format(count))
        self.setToolTip('Чат доски. Непрочитанных: {}'.format(count))

class Messenger(QWidget):
    def __init__(self, window, board_id=None, board_name=""):
        super().__init__(window)
        self.window = window
        self.board_id = board_id
        self.board_name = board_name
        self.active = board_id is not None
        self.setObjectName('Messenger')
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.messages = []
        self.avatars = {}
        self.loading = False
        self.sending = False
        self.reading = False
        self.read_cursor = 0
        self.retry = None
        self.markup = None
        self.message_tables = {}
        self.stickers = {}
        self.missing_stickers = set()
        self.sticker = None
        self.sticker_retry = None
        self.preparing = False
        self.bubble = ChatBubble(window.workspace_footer)
        window.workspace_footer_layout.insertWidget(window.workspace_footer_layout.count() - 1, self.bubble)
        self.bubble.clicked.connect(self.open_chat)
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        title = ElidedLabel()
        title.setTextFormat(Qt.PlainText)
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        title.setText('Чат · ' + board_name if board_id else 'Выберите доску для чата')
        self.title_label = title
        title.setObjectName('SectionTitle')
        top.addWidget(title, 1)
        hide = QPushButton('Свернуть')
        hide.setToolTip('Свернуть чат')
        hide.clicked.connect(self.hide)
        top.addWidget(hide)
        layout.addLayout(top)
        self.timeline = StickerTimeline()
        self.timeline.setOpenLinks(False)
        self.timeline.setOpenExternalLinks(False)
        self.timeline.anchorClicked.connect(self.view_sticker)
        self.timeline.anchorClicked.connect(self.view_profile)
        self.timeline.anchorClicked.connect(self.view_task)
        self.timeline.setReadOnly(True)
        self.timeline.setContextMenuPolicy(Qt.CustomContextMenu)
        self.timeline.customContextMenuRequested.connect(self.message_menu)
        layout.addWidget(self.timeline, 1)
        self.typing = TypingLabel()
        layout.addWidget(self.typing)
        self.input = StickerInput()
        self.input.imagePasted.connect(self.paste_sticker)
        self.input.setAcceptRichText(False)
        self.input.setPlaceholderText('Сообщение участникам доски…')
        self.input.setMaximumHeight(90)
        layout.addWidget(self.input)
        self.typing_publisher = TypingPublisher(self.input, window, self.typing_target)
        self.send_button = QPushButton('Отправить')
        self.send_button.setObjectName('primary')
        self.send_button.clicked.connect(self.send)
        self.input.sendRequested.connect(self.send_button.click)
        actions = QHBoxLayout()
        self.image_button = QPushButton('Стикеры')
        self.image_button.setToolTip('Открыть стандартные стикеры. Своё изображение можно вставить через Ctrl+V.')
        self.image_button.clicked.connect(self.choose_sticker)
        actions.addWidget(self.image_button)
        actions.addWidget(self.send_button)
        layout.addLayout(actions)
        self.preview = QWidget()
        preview_layout = QVBoxLayout(self.preview)
        self.preview_image = QLabel()
        self.preview_image.setAlignment(Qt.AlignCenter)
        preview_layout.addWidget(self.preview_image)
        preview_actions = QHBoxLayout()
        self.sticker_button = QPushButton('Отправить стикер')
        self.sticker_button.clicked.connect(self.send_sticker)
        self.remove_button = QPushButton('Убрать')
        self.remove_button.clicked.connect(self.remove_sticker)
        preview_actions.addWidget(self.sticker_button)
        preview_actions.addWidget(self.remove_button)
        preview_layout.addLayout(preview_actions)
        layout.addWidget(self.preview)
        self.preview.hide()
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        self.timeline.verticalScrollBar().valueChanged.connect(lambda: QTimer.singleShot(0, self.mark_read))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(3000)
        self.hide()
        self.bubble.setVisible(self.active)
        self.input.setEnabled(self.active)
        self.send_button.setEnabled(self.active)
        self.image_button.setEnabled(self.active)
        self.reposition()

    def showEvent(self, event):
        super().showEvent(event)
        self.bubble.hide()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.typing.show_people(())
        self.bubble.setVisible(self.active and getattr(self.window, "messenger", None) is self)

    def deactivate(self):
        self.active = False
        self.timer.stop()
        self.hide()
        self.bubble.hide()

    def activate(self, opened=False):
        self.active = self.board_id is not None
        if not self.active:
            return
        self.timer.start()
        self.bubble.show()
        self.reposition()
        if opened:
            self.open_chat()
        else:
            self.poll()

    def reposition(self):
        w = self.window
        bounds = w.centralWidget().geometry().adjusted(12, 8, -16, -8)
        bottom = min(bounds.bottom(), w.workspace_footer.mapTo(w, QPoint()).y() - 8)
        top = max(bounds.top(), min(60, bottom - self.minimumSizeHint().height() + 1))
        width = min(376, bounds.width())
        if width > 0 and bottom >= top:
            self.setGeometry(bounds.right() - width + 1, top, width, bottom - top + 1)
        self.raise_()
        overlay = getattr(w, 'loading_overlay', None)
        if overlay is not None and overlay.operations:
            overlay.raise_()

    def open_chat(self):
        if not self.active:
            return
        self.missing_stickers.clear()
        self.reposition()
        self.show()
        self.reposition()
        self.end()
        self.poll()

    def end(self):
        bar = self.timeline.verticalScrollBar()
        bar.setValue(bar.maximum())
        QTimer.singleShot(0, self.mark_read)

    def typing_target(self, session):
        if self.active and self.window.store:
            return partial(self.window.store.set_chat_typing, 'board', self.board_id, session)
        return None

    def poll(self):
        if not self.active or self.loading or not self.window.store:
            return
        store = self.window.store
        self.loading = True
        after = self.messages[-1]['id'] if self.messages else 0
        def done(result, error):
            self.loading = False
            if self.window.store is not store or not self.active:
                return
            if error:
                self.typing.show_people(())
                self.status.setText('Чат недоступен. Повторная проверка выполняется автоматически; введённый текст сохранён.')
                return
            if not self.retry and not self.sticker_retry and not self.preparing:
                self.status.setText('Некоторые стикеры недоступны. Загрузка повторится автоматически.' if result.get('image_errors') else '')
            self.messages.extend(result['messages'])
            self.avatars = result['avatars']
            self.stickers.update(result.get('stickers', {}))
            self.missing_stickers.update(result['missing_stickers'])
            self.update_unread(result['unread'])
            if self.isVisible():
                self.typing.show_people(result.get('typing', ()))
            self.render()
            self.mark_read()
        missing = [m['id'] for m in self.messages if m.get('kind') == 'sticker'
                   and m['id'] not in self.stickers and m['id'] not in self.missing_stickers]
        include_typing = self.isVisible()
        def read():
            result = store.team_chat(after, board_id=self.board_id, include_typing=include_typing)
            ids = missing + [m['id'] for m in result['messages'] if m.get('kind') == 'sticker']
            result['stickers'] = {}
            result['missing_stickers'] = set()
            for mid in ids:
                try:
                    result['stickers'][mid] = store.team_sticker(mid)
                except FileNotFoundError:
                    result['missing_stickers'].add(mid)
                except (OSError, ValueError):
                    result['image_errors'] = True
            return result
        self.window.work(read, done)

    def update_unread(self, count):
        if self.bubble.unread != count:
            self.bubble.unread = count

    def render(self):
        if not self.window.store:
            return
        def sticker_html(entry):
            mid = entry['id']
            data = self.stickers.get(mid)
            if data is None:
                if mid in self.missing_stickers:
                    return 'Файл стикера отсутствует'
                return 'Стикер недоступен — повторная загрузка…'
            image = QImage.fromData(data, 'PNG')
            url = QUrl('sticker:{}'.format(mid))
            self.timeline.document().addResource(QTextDocument.ImageResource, url, image)
            size = image.size().scaled(180, 180, Qt.KeepAspectRatio)
            return '<a href="sticker:{0}"><img src="sticker:{0}" width="{1}" height="{2}" alt="Фотостикер — открыть" /></a>'.format(mid, size.width(), size.height())
        sources = avatar_resources(self.timeline.document(), self.avatars)
        markup = comments_html(self.messages, self.window.store.login, sticker_html, getattr(self.window, 'timezone', 'UTC'),
                               avatar_sources=sources, link_tasks=True)
        if markup == self.markup:
            return
        bar = self.timeline.verticalScrollBar()
        bottom = bar.value() >= bar.maximum()-4
        position = bar.value()
        self.timeline.setHtml(markup)
        frames = (frame for frame in self.timeline.document().rootFrame().childFrames() if isinstance(frame, QTextTable))
        self.message_tables = {frame.firstPosition(): message['id'] for frame, message in zip(frames, self.messages)}
        self.markup = markup
        bar.setValue(bar.maximum() if bottom else position)
        if bottom:
            QTimer.singleShot(0, self.end)

    def message_menu(self, position):
        message_context_menu(self.timeline, position, self.message_tables, self.show_readers)

    def show_readers(self, message_id):
        store = self.window.store
        if not store or not self.active or self.window.access_restricted:
            return

        def done(names, error):
            if self.window.store is not store or not self.active or not self.isVisible() or self.window.access_restricted:
                return
            if error:
                self.status.setText(str(error))
                return
            show_message_readers(self, names)

        self.window.work(lambda: store.team_message_readers(self.board_id, message_id), done)

    def view_task(self, url):
        if url.scheme() != 'board-task' or not self.active or not self.window.store:
            return
        window, store, board_id = self.window, self.window.store, self.board_id

        def done(task_id, error):
            if window.store is not store or not self.active or window.access_restricted:
                return
            if error:
                self.status.setText(str(error))
            else:
                window.open_personal_task({'id': task_id})

        window.work(lambda: store.board_task_id(board_id, int(url.path())), done)

    def mark_read(self):
        if not self.isVisible() or self.window.isMinimized() or not self.window.isActiveWindow() or not self.messages or self.reading:
            return
        bar = self.timeline.verticalScrollBar()
        if bar.value() < bar.maximum()-4:
            return
        latest = self.messages[-1]['id']
        if latest <= self.read_cursor:
            return
        self.reading = True
        def done(value, error):
            self.reading = False
            if not error:
                self.read_cursor = value
                self.poll()
                if hasattr(self.window, 'notifications'):
                    self.window.notifications.poll()
        self.window.work(lambda: self.window.store.team_mark_read(latest, board_id=self.board_id), done)

    def send(self):
        if not self.active or self.sending or self.sticker_retry or not self.window.store:
            return
        if not self.retry:
            text = self.input.toPlainText()
            if not text.strip():
                return
            self.retry = (uuid.uuid4().hex, text)
        request_id, text = self.retry
        self.typing_publisher.clear()
        self.sending = True
        self.send_button.setEnabled(False)
        def done(value, error):
            self.sending = False
            self.send_button.setEnabled(True)
            if error:
                self.status.setText('Отправка не подтверждена. Повтор безопасен; текст сохранён.')
                return
            self.retry = None
            if self.input.toPlainText() == text:
                self.input.clear()
            self.status.clear()
            self.poll()
        self.window.work(lambda: self.window.store.team_send(text, request_id, board_id=self.board_id), done)

    def choose_sticker(self):
        if not self.active or self.sending or self.retry or self.sticker_retry or self.preparing:
            self.status.setText('Сначала завершите текущую отправку')
            return
        dialog = StickerPackDialog(self.window.store, self.window.work, self)
        if dialog.exec_() == QDialog.Accepted and dialog.selected_sticker:
            self.preview_sticker(dialog.selected_sticker)
        dialog.deleteLater()

    def paste_sticker(self, data):
        if not self.active or self.sending or self.retry or self.sticker_retry or self.preparing:
            self.status.setText('Сначала завершите текущую отправку')
            return
        store = self.window.store
        if not store:
            return

        def prepare():
            store.check_sticker_access()
            return prepare_sticker(data)

        self.prepare_image(prepare)

    def prepare_image(self, fn):
        self.preparing = True
        self.image_button.setEnabled(False)
        self.status.setText('Подготовка фотостикера…')
        def done(result, error):
            self.preparing = False
            self.image_button.setEnabled(True)
            if error:
                self.status.setText('Не удалось подготовить стикер: ' + str(error))
                return
            self.preview_sticker(result[0])
        self.window.work(fn, done)

    def preview_sticker(self, data):
        self.sticker = data
        self.preview_image.setPixmap(QPixmap.fromImage(QImage.fromData(data)).scaled(
            140, 140, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.preview.show()
        self.status.setText('Предпросмотр. Нажмите «Отправить стикер».')

    def remove_sticker(self):
        if not self.sending and not self.sticker_retry:
            self.sticker = None
            self.preview.hide()
            self.status.clear()

    def send_sticker(self):
        if self.sending or self.retry or self.preparing or not self.sticker or not self.window.store:
            return
        if not self.sticker_retry:
            self.sticker_retry = (uuid.uuid4().hex, self.sticker)
        rid, data = self.sticker_retry
        self.typing_publisher.clear()
        self.sending = True
        for button in (self.send_button, self.image_button, self.sticker_button, self.remove_button):
            button.setEnabled(False)
        self.status.setText('Отправка стикера…')
        def done(value, error):
            self.sending = False
            self.send_button.setEnabled(True)
            self.image_button.setEnabled(True)
            self.sticker_button.setEnabled(True)
            if error:
                if isinstance(error, StickerRestricted):
                    self.sticker_retry = None
                    self.remove_button.setEnabled(True)
                    self.sticker_button.setText('Отправить стикер')
                    self.remove_sticker()
                    self.status.setText(str(error))
                else:
                    self.sticker_button.setText('Повторить стикер')
                    self.status.setText('Отправка не подтверждена. Повторите стикер: дубликат не появится.')
                return
            self.sticker_retry = None
            self.remove_button.setEnabled(True)
            self.sticker_button.setText('Отправить стикер')
            self.remove_sticker()
            self.poll()
        self.window.work(lambda: self.window.store.team_send_sticker(data, rid, board_id=self.board_id), done)

    def view_profile(self, url):
        if self.active and self.window.store:
            open_employee_profile(url, self, self.window.store, self.window.work, self.status,
                                  self.window.open_private_chat)

    def view_sticker(self, url):
        if url.scheme() != 'sticker':
            return
        try:
            data = self.stickers[int(url.path())]
        except (ValueError, KeyError):
            return
        show_sticker(self, QImage.fromData(data, 'PNG'))
