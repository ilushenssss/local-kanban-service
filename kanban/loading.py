import math

from PyQt5.QtCore import QElapsedTimer, QEvent, QPointF, QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QPainter, QRadialGradient
from PyQt5.QtWidgets import QWidget


def sphere_points(count):
    points = []
    for index in range(count):
        y = 1 - 2 * (index + 0.5) / count
        angle = index * math.pi * (3 - math.sqrt(5))
        r = math.sqrt(1 - y * y)
        points.append((r * math.cos(angle), y, r * math.sin(angle)))
    return points


def paint_sphere(painter, center, radius, elapsed, points, *, small=False, dark=True):
    glow = QRadialGradient(center, radius * 1.65)
    glow.setColorAt(0, QColor(22, 185, 164, 60 if dark else 34))
    glow.setColorAt(1, QColor(22, 185, 164, 0))
    painter.setPen(Qt.NoPen)
    painter.setBrush(glow)
    painter.drawEllipse(center, radius * 1.65, radius * 1.65)
    angle = elapsed * .95
    cosine, sine = math.cos(angle), math.sin(angle)
    swirl = []
    for i, (x, y, z) in enumerate(points):
        h, depth = x * cosine - z * sine, x * sine + z * cosine
        v, depth = y * .92 - depth * .39, y * .39 + depth * .92
        scale = radius * (1 + .055 * math.sin(elapsed * 2.4 + i * .38)) / (1.21 - depth * .21)
        swirl.append((depth, h * scale, v * scale))
    for depth, x, y in sorted(swirl):
        light = (depth + 1) / 2
        color = (QColor(102 + int(light * 125), 243, 224, 55 + int(light * 200)) if dark
                 else QColor(0, 94 + int(light * 32), 83 + int(light * 32), 60 + int(light * 195)))
        painter.setBrush(color)
        size = .42 + light * .58 if small else 1.0 + light * 2
        painter.drawEllipse(center + QPointF(x, y), size, size)


class LoadingSphere(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(24, 24)
        self.points = sphere_points(42)
        self.clock = QElapsedTimer()
        self.timer = QTimer(self)
        self.timer.setInterval(32)
        self.timer.timeout.connect(self.update)

    def showEvent(self, event):
        self.clock.start()
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        dark = self.palette().window().color().lightness() < 128
        paint_sphere(painter, QPointF(12, 12), 7.5, self.clock.elapsed() / 1000, self.points, small=True, dark=dark)


class LoadingOverlay(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.operations = {}
        self.write_wait = ''
        self.clock = QElapsedTimer()
        self.timer = QTimer(self)
        self.timer.setInterval(32)
        self.timer.timeout.connect(self.update)
        self.points = sphere_points(165)
        self.setCursor(Qt.WaitCursor)
        window.installEventFilter(self)
        self.hide()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Resize and self.operations:
            self.setGeometry(watched.rect())
        return super().eventFilter(watched, event)

    def begin(self, message):
        token = object()
        self.operations[token] = message
        self.setAccessibleName(self.write_wait or message)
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
            self.setAccessibleName(self.write_wait or next(reversed(self.operations.values())))
            self.update()
        else:
            self.timer.stop()
            self.hide()

    def set_message(self, token, message):
        if token not in self.operations:
            return
        self.operations[token] = message
        if token is next(reversed(self.operations)):
            self.setAccessibleName(self.write_wait or message)
            self.update()

    def set_write_wait(self, message):
        self.write_wait = message
        if self.operations:
            self.setAccessibleName(message or next(reversed(self.operations.values())))
            self.update()

    def paintEvent(self, event):
        if not self.operations:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor(7, 17, 24, 199))
        radius = min(79, self.width() * .16, self.height() * .19)
        center = QPointF(self.width() / 2, self.height() / 2 - 14)
        paint_sphere(painter, center, radius, self.clock.elapsed() / 1000, self.points)
        font = QFont(self.font())
        font.setPixelSize(16)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor('#edfdf9'))
        label_top = center.y() + radius + 24
        painter.drawText(QRectF(24, label_top, self.width() - 48, max(0, self.height() - label_top - 12)),
                         Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, self.accessibleName())
