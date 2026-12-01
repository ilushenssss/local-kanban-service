import time
from functools import partial
from uuid import uuid4

from PyQt5.QtCore import QEvent, QObject, Qt, QTimer
from PyQt5.QtWidgets import QLabel

from .store import CHAT_TYPING_SECONDS


class TypingLabel(QLabel):
    def __init__(self, placeholder=''):
        super().__init__()
        self.placeholder = placeholder
        self.setObjectName('Muted')
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(True)
        self.expiry = QTimer(self)
        self.expiry.setSingleShot(True)
        self.expiry.timeout.connect(lambda: self.show_people(()))
        self.show_people(())

    def show_people(self, names):
        self.expiry.stop()
        text = ''
        if len(names) == 1:
            text = f'{names[0]} печатает…'
        elif names:
            text = 'Печатают: ' + ', '.join(names[:2])
            if len(names) > 2:
                text += f' и ещё {len(names) - 2}'
            text += '…'
        self.setText(text or self.placeholder)
        self.setVisible(bool(text or self.placeholder))
        if text:
            self.expiry.start(CHAT_TYPING_SECONDS * 1000)


class TypingPublisher(QObject):
    def __init__(self, editor, worker, recipient):
        super().__init__(editor)
        self.editor = editor
        self.worker = worker
        self.recipient = recipient
        self.session = uuid4().hex
        self.last = 0
        self.pending = None
        self.sending = False
        self.active_target = None
        editor.installEventFilter(self)
        editor.textChanged.connect(self.changed)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Hide:
            self.clear()
        return False

    def changed(self):
        if not self.editor.isVisible() or self.editor.isReadOnly() or not self.editor.toPlainText().strip():
            self.clear()
            return
        stamp = time.monotonic()
        if self.active_target is not None and stamp - self.last < 2.5:
            return
        target = self.recipient(self.session)
        if target is not None:
            self.last = stamp
            self.active_target = target
            self.publish(partial(target, True))

    def clear(self):
        target, self.active_target = self.active_target, None
        if target is not None and time.monotonic() - self.last < CHAT_TYPING_SECONDS:
            self.publish(partial(target, False))

    def publish(self, update):
        self.pending = update
        if self.sending:
            return
        self.sending = True
        self.pending = None

        def done(_, error):
            self.sending = False
            if self.pending is not None:
                self.publish(self.pending)

        self.worker.work(update, done, background=True)
