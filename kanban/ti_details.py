import uuid

from PyQt5.QtCore import QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import QBoxLayout, QLabel, QPushButton, QScrollArea, QTextBrowser, QVBoxLayout, QWidget

from . import redmine
from .avatars import avatar_resources
from .people import open_employee_profile
from .presentation import comments_html, date_text
from .store import AccessDenied
from .theme import TOKENS
from .widgets import MessageEdit


def ti_text(text, name=''):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    if name:
        label.setObjectName(name)
    return label


def ti_panel(parent, title):
    panel = QWidget()
    panel.setObjectName('TiPanel')
    panel.setAttribute(Qt.WA_StyledBackground)
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(8)
    layout.addWidget(ti_text(title, 'SectionTitle'))
    parent.addWidget(panel)
    return layout


def ti_page(tabs, title, content):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    content.setProperty('tiPage', True)
    content.setAttribute(Qt.WA_StyledBackground)
    scroll.setWidget(content)
    tabs.addTab(scroll, title)
    return scroll


class TiDiscussion(QWidget):
    def __init__(self, window, board_id, issue_id):
        super().__init__()
        self.window, self.store = window, window.store
        self.thread = board_id, issue_id
        self.active = True
        self.loading = self.sending = self.ready = False
        self.messages, self.avatars = [], {}
        self.retry = None

        layout = QVBoxLayout(self)
        self.timeline = QTextBrowser()
        self.timeline.setObjectName('ChatTimeline')
        self.timeline.setAccessibleName('Сообщения по ТИ')
        self.timeline.setOpenLinks(False)
        self.timeline.setOpenExternalLinks(False)
        self.timeline.anchorClicked.connect(self.open_profile)
        layout.addWidget(self.timeline, 1)
        self.editor = MessageEdit()
        self.editor.setAccessibleName('Сообщение по ТИ')
        self.editor.setPlaceholderText('Написать сообщение…')
        self.editor.setMaximumHeight(88)
        layout.addWidget(self.editor)
        self.status = ti_text('Загрузка обсуждения…', 'Muted')
        layout.addWidget(self.status)
        self.send_button = QPushButton('Отправить сообщение')
        self.send_button.setObjectName('primary')
        self.send_button.setAutoDefault(False)
        self.send_button.clicked.connect(self.send)
        self.editor.sendRequested.connect(self.send_button.click)
        layout.addWidget(self.send_button)
        self.editor.textChanged.connect(self.update_controls)
        self.update_controls()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(5000)

    def showEvent(self, event):
        super().showEvent(event)
        self.poll()

    def stop(self):
        self.active = False
        self.timer.stop()

    def work(self, fn, done):
        def finish(result, error):
            if self.active and self.window.store is self.store and not self.window.access_restricted:
                done(result, error)
        self.window.work(fn, finish)

    def open_profile(self, url):
        open_employee_profile(url, self, self.store, self.work, self.status, self.window.open_private_chat)

    def update_controls(self):
        enabled = self.ready and not self.sending
        self.editor.setReadOnly(not enabled)
        self.send_button.setEnabled(enabled and bool(self.editor.toPlainText().strip()))

    def show_error(self, error):
        if isinstance(error, AccessDenied):
            self.ready = False
            self.messages.clear()
            self.avatars.clear()
            self.timeline.clear()
            self.editor.set_mention_users([])
        self.status.setText(str(error) or 'Обсуждение временно недоступно.')
        self.update_controls()

    def poll(self):
        if not self.active or not self.isVisible() or self.loading or self.sending:
            return
        self.loading = True
        after = self.messages[-1]['id'] if self.messages else 0

        def done(result, error):
            self.loading = False
            if error:
                self.show_error(error)
                return
            entries, avatars, users = result
            self.editor.set_mention_users(users)
            if entries or not self.ready:
                self.messages.extend(entries)
                self.avatars.update(avatars)
                bar = self.timeline.verticalScrollBar()
                position, at_end = bar.value(), bar.value() >= bar.maximum() - 4
                sources = avatar_resources(self.timeline.document(), self.avatars)
                self.timeline.setHtml(comments_html(self.messages, self.store.login, timezone=self.window.timezone,
                                                    avatar_sources=sources))
                bar.setValue(bar.maximum() if at_end else position)
            self.ready = True
            if not self.retry:
                self.status.clear()
            self.update_controls()

        self.work(lambda: self.store.ti_discussion(*self.thread, after=after, include_mentions=True), done)

    def send(self):
        text = self.editor.toPlainText().strip()
        if not self.active or not self.ready or self.sending or not text:
            return
        if self.retry is None or self.retry[1] != text:
            self.retry = uuid.uuid4().hex, text
        request_id, text = self.retry
        self.sending = True
        self.status.setText('Отправка…')
        self.update_controls()

        def done(_result, error):
            self.sending = False
            if error:
                self.show_error(error)
                return
            self.retry = None
            self.editor.clear()
            self.status.clear()
            self.update_controls()
            self.poll()

        self.work(lambda: self.store.add_ti_comment(*self.thread, text, request_id), done)


class TiProgressBar(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(10)
        self.total = self.done = self.coding = 0
        self.setAccessibleName('Прогресс КРИС_ТИ')

    def set_progress(self, progress):
        data = progress or {}
        self.total = data.get('total', 0)
        self.done = data.get('done', 0)
        self.coding = redmine.kris_coding_count(progress)
        self.setAccessibleDescription(redmine.kris_progress_text(progress))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(TOKENS['hover']))
        if self.total:
            unit = self.width() / self.total
            done = self.done * unit
            painter.fillRect(QRectF(0, 0, done, self.height()), QColor(TOKENS['progress_done']))
            painter.fillRect(QRectF(done, 0, self.coding * unit, self.height()), QColor(TOKENS['progress_coding']))


class TiOverview(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName('TiOverview')
        self.columns = QBoxLayout(QBoxLayout.LeftToRight, self)
        self.columns.setContentsMargins(10, 12, 10, 12)
        self.columns.setSpacing(12)
        self.work, self.records = QVBoxLayout(), QVBoxLayout()
        self.columns.addLayout(self.work, 3)
        self.columns.addLayout(self.records, 2)
        self.columns.setAlignment(Qt.AlignTop)
        self.work.setAlignment(Qt.AlignTop)
        self.records.setAlignment(Qt.AlignTop)

        progress = ti_panel(self.work, 'Прогресс КРИС_ТИ')
        heading = progress.takeAt(0).widget()
        header = QBoxLayout(QBoxLayout.LeftToRight)
        header.addWidget(heading, 1)
        self.score = ti_text('', 'TiProgressScore')
        header.addWidget(self.score)
        progress.addLayout(header)
        self.bar = TiProgressBar()
        progress.addWidget(self.bar)
        self.legend = ti_text('', 'Muted')
        progress.addWidget(self.legend)

        deadlines = ti_panel(self.work, 'Ближайшие сроки')
        self.deadline_actions = QBoxLayout(QBoxLayout.LeftToRight)
        self.deadline_actions.addWidget(deadlines.takeAt(0).widget(), 1)
        deadlines.addLayout(self.deadline_actions)
        self.deadlines = ti_text('')
        deadlines.addWidget(self.deadlines)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        direction = QBoxLayout.LeftToRight if event.size().width() >= 690 else QBoxLayout.TopToBottom
        if self.columns.direction() != direction:
            self.columns.setDirection(direction)

    def set_progress(self, progress):
        self.score.setText(redmine.kris_progress_text(progress))
        data = progress or {}
        self.bar.set_progress(progress)
        if data.get('total'):
            done = self.bar.done
            coding = self.bar.coding
            self.legend.setText(f'Выполнено {done} · Кодирование {coding} · Осталось {max(0, self.bar.total - done - coding)}')
        else:
            self.legend.clear()
        self.legend.setVisible(bool(self.legend.text()))
        dated = sorted((entry for entry in data.get('coding', ()) if entry.get('due_date')),
                       key=lambda entry: entry['due_date'])
        lines = [f'{date_text(entry["due_date"])} · {entry["subject"]}' for entry in dated]
        self.deadlines.setText('\n'.join(lines or redmine.kris_coding_lines(progress)) or 'Нет загруженных сроков')
