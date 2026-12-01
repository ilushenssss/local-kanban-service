"""Read-only ИД cards from the board's Redmine basis project."""
from collections import defaultdict, deque

from PyQt5.QtCore import QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QPainterPath
from PyQt5.QtWidgets import (QLabel, QListView, QListWidget, QListWidgetItem, QPushButton, QScrollArea,
                             QHBoxLayout, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

from .board_views import ProjectList, display_switch, update_filter_choices
from .widgets import FitComboBox, configure_card_scrolling
from .cards import basis_chip_layout, chip_font, CHIP_TEXT_INSET
from .redmine import status_key
from .theme import STICKERS, TOKENS, STAGE_COLORS, card_refresh_rect, paint_card_refresh, symbol_icon


COLUMN_TITLES = (
    'Не привязаны и не утверждены',
    'Привязаны и не утверждены',
    'Не привязаны и утверждены',
    'Привязаны и утверждены',
)


def is_approved(card):
    return status_key(card['status']) == 'ти утверждено'


class ProjectCardDelegate(QStyledItemDelegate):
    @staticmethod
    def body_font(option):
        font = QFont(option.font)
        font.setPixelSize(12)
        font.setBold(False)
        return font

    def heading_font(self, option):
        font = self.body_font(option)
        font.setPixelSize(15)
        font.setBold(True)
        return font

    @staticmethod
    def paint_badge_background(painter, rect, color, border=None):
        painter.setPen(QColor(border) if border else Qt.NoPen)
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(rect, 4, 4)

    @staticmethod
    def paint_surface(painter, option, positive, *, show_stripe=True):
        box = option.rect.adjusted(2, 2, -2, -2)
        painter.setRenderHint(painter.Antialiasing)
        focused = option.state & (QStyle.State_Selected | QStyle.State_HasFocus)
        painter.setPen(QColor(TOKENS['accent' if focused else 'border']))
        painter.setBrush(QColor(TOKENS['background']))
        painter.drawRoundedRect(box, 9, 9)
        if not show_stripe:
            return box
        outline = QPainterPath()
        outline.addRoundedRect(QRectF(box), 9, 9)
        painter.save()
        painter.setClipPath(outline, Qt.IntersectClip)
        stripe = QColor('#59a479' if positive else TOKENS['danger'])
        painter.fillRect(QRect(box.x(), box.y(), box.width(), 4), stripe)
        painter.restore()
        return box


class IdentificationCard(ProjectCardDelegate):
    minimum_height = 129
    links_top = 89

    def link_chips(self, card, width, font):
        return basis_chip_layout(card.get('links', ()), max(1, width), chip_font(font))

    def sizeHint(self, option, index):
        height = self.minimum_height
        view = self.parent()
        width = view.viewport().width() - 2*view.spacing() - 28
        _, used_height = self.link_chips(index.data(Qt.UserRole) or {}, width, option.font)
        height = max(height, self.links_top + used_height + 11)
        return QSize(0, height)

    def paint(self, painter, option, index):
        card = index.data(Qt.UserRole)
        painter.save()
        box = self.paint_surface(painter, option, is_approved(card))
        left, top, width = box.x() + 12, box.y() + 8, box.width() - 24
        body_font = self.body_font(option)
        heading_font = self.heading_font(option)
        body_metrics = QFontMetrics(body_font)

        def text(value, x, y, span, color, bold=False, align=Qt.AlignLeft):
            painter.setFont(heading_font if bold else body_font)
            painter.setPen(QColor(color))
            painter.drawText(QRect(x, y, span, 22), Qt.AlignVCenter | align,
                             painter.fontMetrics().elidedText(value, Qt.ElideRight, span))

        def badge(value, x, y, max_width, colors):
            foreground, background = colors
            span = min(max_width, body_metrics.horizontalAdvance(value) + 9)
            self.paint_badge_background(painter, QRect(x, y, span, 20), background)
            text(value, x + 4, y - 1, span - 8, foreground, align=Qt.AlignHCenter)

        red, green = STICKERS[0], STICKERS[2]
        text(card['number'], left, top, width - 28, TOKENS['text'], bold=True)
        paint_card_refresh(painter, card_refresh_rect(option.rect))
        text(card.get('subject', ''), left, top + 22, width, TOKENS['secondary'])
        top += 22
        text('Согласовано:', left, top + 29, 90, TOKENS['secondary'])
        approval = card['approval'] or '—'
        key = status_key(approval)
        colors = {'да': green, 'нет': red}.get(key, (TOKENS['secondary'], TOKENS['hover']))
        badge(approval, left + 90, top + 30, width - 90, colors)
        if card['links']:
            painter.setPen(QColor(TOKENS['border']))
            painter.drawLine(left, option.rect.y()+82, left+width, option.rect.y()+82)
            chips, _ = self.link_chips(card, width, option.font)
            for label, rect, _ in chips:
                rect.translate(left, option.rect.y()+self.links_top)
                self.paint_badge_background(painter, rect, TOKENS['selection'])
                painter.setFont(chip_font(option.font))
                painter.setPen(QColor(TOKENS['selected_text']))
                painter.drawText(rect.adjusted(CHIP_TEXT_INSET, 0, -CHIP_TEXT_INSET, 0), Qt.AlignVCenter,
                                 painter.fontMetrics().elidedText(label, Qt.ElideRight, rect.width()-2*CHIP_TEXT_INSET))
        else:
            badge('Не привязано', left, top + 60, width, red)
        painter.restore()


class IdentificationCards(QListWidget):
    refresh_requested = pyqtSignal(object)
    opened = pyqtSignal(object)
    related = pyqtSignal(object)

    def mouseReleaseEvent(self, event):
        item = self.itemAt(event.pos())
        if item and event.button() == Qt.LeftButton and card_refresh_rect(self.visualItemRect(item)).contains(event.pos()):
            self.refresh_requested.emit(item.data(Qt.UserRole))
            event.accept()
            return
        if item and event.button() == Qt.LeftButton:
            card = item.data(Qt.UserRole)
            rect = self.visualItemRect(item)
            chips, _ = self.itemDelegate().link_chips(card, rect.width()-28, self.viewOptions().font)
            for (_, chip, _), target in zip(chips, card.get('link_targets', ())):
                if chip.translated(rect.x()+14, rect.y()+IdentificationCard.links_top).contains(event.pos()):
                    self.related.emit(target)
                    event.accept()
                    return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        item = self.currentItem()
        if item and event.key() == Qt.Key_R and event.modifiers() == Qt.ControlModifier:
            self.refresh_requested.emit(item.data(Qt.UserRole))
            event.accept()
            return
        if item and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.opened.emit(item.data(Qt.UserRole))
            event.accept()
            return
        super().keyPressEvent(event)


def project_card_column(title, delegate, minimum_width=210, list_type=QListWidget, *, tone=0, header_height=56):
    panel = QWidget()
    panel.setObjectName('ColumnPanel')
    panel.setAttribute(Qt.WA_StyledBackground)
    panel.setMinimumWidth(minimum_width)
    stack = QVBoxLayout(panel)
    stack.setContentsMargins(8, 5, 8, 8)
    stack.setSpacing(0)
    heading = QLabel(title)
    heading.setObjectName('ColumnTitle')
    heading.setTextFormat(Qt.PlainText)
    heading.setWordWrap(True)
    heading.setMinimumHeight(header_height)
    header = QHBoxLayout()
    dot = QLabel()
    dot.setFixedSize(8, 8)
    dot.setStyleSheet('background: {}; border-radius: 3px;'.format(STAGE_COLORS[tone]))
    header.addWidget(dot)
    header.addWidget(heading, 1)
    counter = QLabel('0')
    counter.setObjectName('CountBadge')
    header.addWidget(counter)
    stack.addLayout(header)
    cards = list_type()
    configure_card_scrolling(cards)
    cards.setObjectName('Cards')
    cards.setAccessibleName(title)
    cards.counter = counter
    if isinstance(cards, QListView):
        cards.setResizeMode(QListView.Adjust)
        cards.setSpacing(10)
    cards.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    cards.setItemDelegate(delegate(cards))
    stack.addWidget(cards, 1)
    return panel, cards


class IdentificationPage(QWidget):
    def __init__(self, refresh, refresh_card, open_card, open_related):
        super().__init__()
        self.snapshot = None
        self.query = ''
        self.status_key = ''
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 12)
        controls = QHBoxLayout()
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.PlainText)
        controls.addWidget(self.message, 1)
        self.status_filter = FitComboBox()
        self.status_filter.setAccessibleName('Фильтр ИД по статусу')
        self.status_filter.setMaximumWidth(210)
        controls.addWidget(self.status_filter)
        self.refresh_button = QPushButton(symbol_icon('refresh'), '')
        self.refresh_button.setProperty('symbol', 'refresh')
        self.refresh_button.setToolTip('Обновить ИД из Redmine')
        self.refresh_button.setAccessibleName(self.refresh_button.toolTip())
        self.refresh_button.setEnabled(False)
        self.refresh_button.setCursor(Qt.PointingHandCursor)
        self.refresh_button.clicked.connect(refresh)
        controls.addWidget(self.refresh_button)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        canvas = QWidget()
        canvas.setObjectName('BoardCanvas')
        columns = QHBoxLayout(canvas)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(12)
        self.columns = []
        for index, title in enumerate(COLUMN_TITLES):
            panel, cards = project_card_column(title, IdentificationCard, list_type=IdentificationCards, tone=index)
            cards.refresh_requested.connect(refresh_card)
            cards.opened.connect(open_card)
            cards.related.connect(open_related)
            cards.itemClicked.connect(lambda item: open_card(item.data(Qt.UserRole)))
            columns.addWidget(panel, 1)
            self.columns.append(cards)
        self.scroll.setWidget(canvas)
        self.listing = ProjectList(('Номер', 'Заголовок', 'Статус', 'Согласовано', 'Связанные ТИ'))
        self.listing.opened.connect(open_card)
        layout.addLayout(controls)
        self.views = display_switch(controls, self.scroll, self.listing, layout)
        self.status_filter.currentIndexChanged.connect(
            lambda: self.show_cards(*self.snapshot, query=self.query) if self.snapshot else None)

    def show_cards(self, board_id, project, cards, *, query=''):
        snapshot = (board_id, project, cards)
        update_filter_choices(self.status_filter, 'Все статусы',
                              ((card['status'], card['status']) for card in cards or () if card['status']))
        status = self.status_filter.currentData()
        if snapshot == self.snapshot and query == self.query and status == self.status_key:
            return
        self.snapshot = snapshot
        self.query = query
        self.status_key = status
        self.refresh_button.setEnabled(bool(project))
        if not project:
            message = 'Укажите проект поиска оснований в настройках доски.'
        elif cards is None:
            message = 'Загрузите карточки ИД из Redmine.'
        elif not cards:
            message = 'В проекте нет подходящих задач для ИД.'
        else:
            message = ''
        self.message.setText(message)
        groups = [[] for _ in self.columns]
        shown = []
        for card in cards or ():
            if status and status != card['status']:
                continue
            if status_key(query) not in status_key(' '.join((card['number'], card.get('subject') or '', card['status'] or ''))):
                continue
            shown.append(card)
            groups[2 * is_approved(card) + bool(card['links'])].append(card)
        if cards and not shown:
            self.message.setText('По запросу ничего не найдено.')
        for column, group in zip(self.columns, groups):
            self.update_column(column, group)
            column.counter.setText(str(len(group)))
        self.listing.set_entries((card, (card['number'], card.get('subject') or '', card['status'] or '—',
                                        card['approval'] or '—', ', '.join(card['links']) or 'Не привязано'))
                                 for card in shown)

    @staticmethod
    def update_column(column, cards):
        def key(card):
            return card.get('issue_id') or (card['number'], card.get('subject'))

        scrollbar = column.verticalScrollBar()
        position = scrollbar.value()
        existing = defaultdict(deque)
        for row in range(column.count()):
            item = column.item(row)
            existing[key(item.data(Qt.UserRole))].append(item)
        for row, card in enumerate(cards):
            matches = existing[key(card)]
            item = matches.popleft() if matches else QListWidgetItem()
            old_row = column.row(item)
            if old_row != row:
                if old_row >= 0:
                    column.takeItem(old_row)
                column.insertItem(row, item)
            if item.data(Qt.UserRole) != card:
                item.setData(Qt.UserRole, card)
                lines = [card['number']]
                if card.get('subject'):
                    lines.append(card['subject'])
                lines.extend(['Статус: ' + (card['status'] or '—'), 'Согласовано: ' + (card['approval'] or '—')])
                lines.extend(card['links'] or ['Не привязано'])
                summary = '\n'.join(lines)
                hint = 'Ctrl+R — обновить карточку'
                item.setData(Qt.AccessibleTextRole, summary)
                item.setData(Qt.AccessibleDescriptionRole, hint)
                item.setToolTip(summary + '\n' + hint)
        for items in existing.values():
            for item in items:
                column.takeItem(column.row(item))
        column.doItemsLayout()
        scrollbar.setValue(position)
