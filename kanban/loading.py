import math

from PyQt5.QtCore import QElapsedTimer, QPointF, QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QPainter, QRadialGradient
from PyQt5.QtWidgets import QWidget


class LoadingOverlay(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.operations = {}
        self.clock = QElapsedTimer()
        self.timer = QTimer(self)
        self.timer.setInterval(32)
        self.timer.timeout.connect(self.update)
        self.points = []
        for index in range(165):
            y = 1 - 2 * (index + 0.5) / 165
            angle = index * math.pi * (3 - math.sqrt(5))
            r = math.sqrt(1 - y * y)
            self.points.append((r * math.cos(angle), y, r * math.sin(angle)))
        self.setCursor(Qt.WaitCursor)
        self.hide()

    def begin(self, message):
        token = object()
        self.operations[token] = message
        self.setAccessibleName(message)
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        if not self.timer.isActive():
            self.clock.start()
            self.timer.start()
        self.update()
        return token

    def end(self, token):
        self.operations.pop(token, None)
        if self.operations:
            self.setAccessibleName(next(reversed(self.operations.values())))
            self.update()
        else:
            self.timer.stop()
            self.hide()

    def paintEvent(self, event):
        if not self.operations:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor(7, 17, 24, 199))
        radius = min(79, self.width() * .16, self.height() * .19)
        center = QPointF(self.width() / 2, self.height() / 2 - 14)
        glow = QRadialGradient(center, radius * 1.65)
        glow.setColorAt(0, QColor(22, 185, 164, 60))
        glow.setColorAt(1, QColor(22, 185, 164, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(center, radius * 1.65, radius * 1.65)
        elapsed = self.clock.elapsed() / 1000
        angle = elapsed * .95
        cosine, sine = math.cos(angle), math.sin(angle)
        swirl = []
        for i, (x, y, z) in enumerate(self.points):
            h, depth = x * cosine - z * sine, x * sine + z * cosine
            v, depth = y * .92 - depth * .39, y * .39 + depth * .92
            scale = radius * (1 + .055 * math.sin(elapsed * 2.4 + i * .38)) / (1.21 - depth * .21)
            swirl.append((depth, h * scale, v * scale))
        for depth, x, y in sorted(swirl):
            light = (depth + 1) / 2
            painter.setBrush(QColor(102 + int(light * 125), 243, 224, 55 + int(light * 200)))
            size = 1.0 + light * 2
            painter.drawEllipse(center + QPointF(x, y), size, size)
        font = QFont(self.font())
        font.setPixelSize(16)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor('#edfdf9'))
        painter.drawText(QRectF(24, center.y() + radius + 24, self.width() - 48, 48),
                         Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, self.accessibleName())
