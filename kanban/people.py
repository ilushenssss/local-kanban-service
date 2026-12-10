from PyQt5.QtCore import QRectF, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPixmap
from PyQt5.QtWidgets import (QDialog, QDialogButtonBox, QHeaderView, QLabel, QStyle,
                             QStyleOptionViewItem, QTreeWidget, QVBoxLayout)

from .avatars import avatar_image
from .theme import avatar_color


def employee_avatar(name, data):
    size = 38
    bounds = QRectF(0, 0, size, size)
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    image = avatar_image(data) if data else None
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    if image is not None and not image.isNull():
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        mask = QPainterPath()
        mask.addEllipse(bounds)
        painter.setClipPath(mask)
        painter.drawImage(bounds, image)
    else:
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(avatar_color(name)))
        painter.drawEllipse(bounds)
        painter.setPen(Qt.white)
        font = painter.font()
        font.setPixelSize(13)
        font.setWeight(QFont.DemiBold)
        painter.setFont(font)
        painter.drawText(bounds, Qt.AlignCenter, ''.join(word[0] for word in name.split()[:2]).upper())
    painter.end()
    return QIcon(pixmap)


class EmployeeList(QTreeWidget):
    profile_requested = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.setObjectName('EmployeeDirectory')
        self.setAccessibleName('Список сотрудников')
        self.setHeaderLabels(['Сотрудник', 'Активность', 'Стикеры', 'Начальник сектора', 'Доступ'])
        self.headerItem().setToolTip(1, 'Дата и время последней активности в TeamSync')
        self.headerItem().setToolTip(2, 'Галочка ограничивает доступ к стикерам')
        self.setAlternatingRowColors(True)
        self.setUniformRowHeights(True)
        self.setRootIsDecorated(False)
        self.setItemsExpandable(False)
        self.header().setStretchLastSection(False)
        self.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.header().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.header().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.setColumnHidden(2, True)
        self.setColumnHidden(3, True)
        self.show_activity(False)

    def show_activity(self, visible):
        self.setHeaderHidden(not visible)
        self.setColumnHidden(1, not visible)
        self.setColumnHidden(4, not visible)

    def mouseReleaseEvent(self, event):
        item = self.itemAt(event.pos())
        open_profile = item is not None and event.button() == Qt.LeftButton and self.columnAt(event.pos().x()) in (0, 1)
        if open_profile and item.data(0, Qt.CheckStateRole) is not None:
            option = self.viewOptions()
            option.rect = self.visualRect(self.indexFromItem(item, 0))
            option.features |= QStyleOptionViewItem.HasCheckIndicator
            check = self.style().subElementRect(QStyle.SE_ItemViewItemCheckIndicator, option, self)
            open_profile = not check.contains(event.pos())
        super().mouseReleaseEvent(event)
        if open_profile:
            self.profile_requested.emit(item)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.currentItem():
            self.profile_requested.emit(self.currentItem())
            event.accept()
            return
        super().keyPressEvent(event)


def open_employee_profile(url, owner, store, work, status, open_chat=None):
    if url.scheme() != 'employee':
        return
    try:
        user_id = int(url.path())
    except ValueError:
        return

    def done(profile, error):
        if not owner.isVisible():
            return
        if error:
            status.setText('Профиль сотрудника недоступен.')
            return
        dialog = QDialog(owner)
        dialog.setWindowTitle('Профиль сотрудника')
        dialog.setMinimumWidth(280)
        layout = QVBoxLayout(dialog)
        if profile['avatar']:
            photo = QLabel()
            photo.setAlignment(Qt.AlignCenter)
            photo.setPixmap(QPixmap.fromImage(avatar_image(profile['avatar'])))
            photo.setAccessibleName('Фото профиля')
            layout.addWidget(photo)
        name = QLabel(profile['display_name'])
        name.setTextFormat(Qt.PlainText)
        name.setObjectName('SectionTitle')
        name.setAlignment(Qt.AlignCenter)
        name.setWordWrap(True)
        layout.addWidget(name)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(dialog.reject)
        send_requested = False
        if open_chat and profile['can_message']:
            message = close.addButton('Написать сообщение', QDialogButtonBox.AcceptRole)
            message.setObjectName('primary')

            def send():
                nonlocal send_requested
                send_requested = True
                dialog.accept()

            message.clicked.connect(send)
        layout.addWidget(close)
        if dialog.exec_() == QDialog.Accepted and send_requested:
            open_chat(user_id, profile['display_name'])
        dialog.deleteLater()

    work(lambda: store.employee_profile(user_id), done)
