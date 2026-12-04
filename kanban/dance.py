import math

from PyQt5.QtCore import QElapsedTimer, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import QDialog, QPushButton, QVBoxLayout, QWidget


class DanceStage(QWidget):
    def __init__(self, avatars):
        super().__init__()
        self.avatars = avatars
        self.setAccessibleName('Синхронный танец сотрудников')
        self.clock = QElapsedTimer()
        self.timer = QTimer(self)
        self.timer.setInterval(32)
        self.timer.timeout.connect(self.update)

    def showEvent(self, event):
        super().showEvent(event)
        self.clock.start()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        count = len(self.avatars)
        if not count:
            return
        columns = min(count, max(1, (self.width() - 24) // 108))
        rows = (count + columns - 1) // columns
        row_size, extra = divmod(count, rows)
        scale = max(.01, min(1.45, (self.width() - 24) / (108 * columns),
                             (self.height() - 24) / (150 * rows)))
        phase = self.clock.elapsed() / 1000 * math.tau / 1.65
        sway = math.sin(phase)
        bounce = -6 * math.cos(2 * phase)
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        painter.setPen(QPen(QColor('#b8f5e8'), 4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.translate(self.width() / 2, self.height() / 2 + 5)
        painter.scale(scale, scale)
        index = 0
        for row in range(rows):
            size = row_size + (row < extra)
            for col in range(size):
                painter.save()
                painter.translate((col - (size - 1) / 2) * 108, (row - (rows - 1) / 2) * 150)
                self.draw_dancer(painter, self.avatars[index], sway, bounce)
                painter.restore()
                index += 1

    @staticmethod
    def draw_dancer(painter, avatar, sway, bounce):
        head_x = 10 * sway
        shoulder_y = -4 + bounce
        hip = QPointF(3 * sway, 24 + bounce)
        body = QPainterPath(QPointF(head_x, -20 + bounce))
        body.quadTo(8 * sway, 4 + bounce, hip.x(), hip.y())
        painter.drawPath(body)
        arms = QPainterPath(QPointF(-54, 7 + 11 * sway))
        arms.quadTo(-28, shoulder_y - 19, 7 * sway, shoulder_y)
        arms.quadTo(28, shoulder_y - 19, 54, 7 + 11 * sway)
        painter.drawPath(arms)

        for side in (-1, 1):
            foot_x = side * 23 + 6 * sway
            foot_y = 63 - 13 * max(0, sway * side)
            leg = QPainterPath(hip)
            leg.quadTo(side * 22 + 7 * sway, 31 + bounce, foot_x, foot_y)
            leg.lineTo(foot_x + 10 * side, foot_y)
            painter.drawPath(leg)

        photo = QRectF(head_x - 25, -69 + bounce, 50, 50)
        painter.drawImage(photo, avatar)
        painter.drawEllipse(photo)


class DanceDialog(QDialog):
    def __init__(self, avatars, parent):
        super().__init__(parent, Qt.Dialog | Qt.FramelessWindowHint)
        self.setWindowTitle('Кайфонизатор')
        self.setAttribute(Qt.WA_TranslucentBackground)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        close = QPushButton('Закрыть')
        close.setCursor(Qt.PointingHandCursor)
        close.setToolTip('Закрыть кайфонизатор (Esc)')
        close.clicked.connect(self.reject)
        layout.addWidget(close, 0, Qt.AlignRight)
        self.stage = DanceStage(avatars)
        layout.addWidget(self.stage, 1)

        host = parent
        while host.parentWidget() is not None:
            host = host.parentWidget().window()
        self.setGeometry(QRect(host.mapToGlobal(QPoint()), host.size()))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(7, 17, 24, 222))
