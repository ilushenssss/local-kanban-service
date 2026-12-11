import math
import time

from PyQt5.QtCore import QObject, QTimer, Qt
from PyQt5.QtWidgets import QLabel, QVBoxLayout, QWidget

from .store import RESTART_DELAY_SECONDS, Store


class ClientRestart(QObject):
    def __init__(self, window, started_at):
        super().__init__(window)
        self.window = window
        self.started_at = started_at
        self.restarting = False
        self.reading = False
        self.notice = None
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.poll)
        self.poll_timer.start(2000)
        self.countdown = QTimer(self)
        self.countdown.timeout.connect(self.tick)

    def poll(self):
        folder = self.window.folder
        if not folder or self.reading or self.notice is not None or self.restarting:
            return
        self.reading = True

        def done(requested_at, error):
            self.reading = False
            now = time.time()
            if (not self.poll_timer.isActive() or error or requested_at is None or self.window.folder != folder
                    or not self.started_at < requested_at <= now + RESTART_DELAY_SECONDS):
                return
            self.deadline = time.monotonic() + (requested_at + RESTART_DELAY_SECONDS - now)
            self.poll_timer.stop()
            self.show_notice()
            self.countdown.start(200)
            self.tick()

        self.window.work(lambda: Store.read_client_restart(folder), done, background=True)

    def show_notice(self):
        self.notice = QWidget(None, Qt.Tool | Qt.WindowStaysOnTopHint | Qt.CustomizeWindowHint | Qt.WindowTitleHint)
        self.notice.setAttribute(Qt.WA_ShowWithoutActivating)
        self.notice.setWindowTitle('Обновление TeamSync')
        layout = QVBoxLayout(self.notice)
        self.remaining = QLabel()
        self.remaining.setObjectName('Heading')
        layout.addWidget(self.remaining)
        label = QLabel('Сохраните изменения. Несохранённые данные могут быть потеряны при перезапуске.')
        label.setWordWrap(True)
        layout.addWidget(label)
        self.notice.setFixedWidth(410)
        self.notice.adjustSize()
        available = self.window.screen().availableGeometry()
        self.notice.move(available.center().x() - self.notice.width() // 2, available.top() + 24)

    def tick(self):
        seconds = math.ceil(self.deadline - time.monotonic())
        if seconds <= 0:
            self.restarting = True
            self.stop()
            self.window.exit_for_restart()
        else:
            minutes, seconds = divmod(seconds, 60)
            self.remaining.setText(f'TeamSync перезапустится через {minutes}:{seconds:02d}')
            if not self.notice.isVisible():
                self.notice.show()

    def stop(self):
        self.poll_timer.stop()
        self.countdown.stop()
        if self.notice is not None:
            self.notice.hide()
            self.notice.deleteLater()
            self.notice = None
