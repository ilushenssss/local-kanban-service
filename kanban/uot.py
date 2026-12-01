"""Read-only views for the current user's imported UOT issues."""
import datetime as dt

from PyQt5.QtCore import QDate, QPointF, QRect, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFontMetrics, QTextLayout, QTextOption
from PyQt5.QtWidgets import (QDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QListWidgetItem, QPlainTextEdit,
                             QPushButton, QScrollArea, QVBoxLayout, QWidget)

from .board_views import ProjectList, Timeline
from .cards import set_card_data
from .identification import ProjectCardDelegate, project_card_column
from .presentation import date_text
from .redmine import column_name, status_key
from .theme import STAGE_COLORS, STICKERS, TOKENS


class UotCard(ProjectCardDelegate):
    def sizeHint(self, option, index):
        body = QFontMetrics(self.body_font(option)).height()
        title = QFontMetrics(self.heading_font(option)).lineSpacing()
        return QSize(0, 48 + 3 * body + 2 * title)

    def paint(self, painter, option, index):
        task = index.data(Qt.UserRole)
        if not task:
            return super().paint(painter, option, index)
        painter.save()
        box = self.paint_surface(painter, option, False, show_stripe=False)
        x, y, width = box.x() + 10, box.y() + 8, max(0, box.width() - 20)
        body_font = self.body_font(option)
        metrics = QFontMetrics(body_font)
        row_height = metrics.height() + 4
        muted = TOKENS['secondary'], TOKENS['hover']

        def line(value, left, top, span, color, background=None, align=Qt.AlignLeft):
            rect = QRect(left, top, max(0, span), row_height)
            if background:
                self.paint_badge_background(painter, rect, background)
                rect.adjust(6, 0, -6, 0)
            painter.setFont(body_font)
            painter.setPen(QColor(color))
            painter.drawText(rect, Qt.AlignVCenter | align,
                             metrics.elidedText(value, Qt.ElideRight, max(0, rect.width())))

        line(f"#{task['id']}", x, y, width // 3, TOKENS['secondary'])
        status = task['status'] or 'Без статуса'
        span = min(width * 2 // 3, metrics.horizontalAdvance(status) + 16)
        line(status, x + width - span, y, span, *(STICKERS[2] if task.get('completed_at') else muted))

        title = ' '.join(task['title'].split())
        heading = self.heading_font(option)
        title_metrics = QFontMetrics(heading)
        y += row_height + 5
        layout = QTextLayout(title, heading)
        wrap = QTextOption()
        wrap.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(wrap)
        layout.beginLayout()
        first = layout.createLine()
        if first.isValid():
            first.setLineWidth(width)
        layout.endLayout()
        painter.setFont(heading)
        painter.setPen(QColor(TOKENS['text']))
        if first.isValid():
            layout.draw(painter, QPointF(x, y))
            remaining = title[first.textLength():]
            painter.drawText(QRect(x, y + title_metrics.lineSpacing(), width, title_metrics.height()), Qt.AlignTop,
                             title_metrics.elidedText(remaining, Qt.ElideRight, width))
        y += 2 * title_metrics.lineSpacing() + 6

        start, due = task['start_date'], task['due_date']
        late = due and due < dt.date.today().isoformat() and not task['completed_at']
        half = width // 2
        line('Начало ' + (date_text(start) if start else '—'), x, y, half - 3, *muted)
        line('Срок ' + (date_text(due) if due else '—'), x + half + 3, y, width - half - 3,
             *(STICKERS[0] if late else muted))
        y += row_height + 5
        priority = task.get('priority', '')
        span = min(width * 2 // 5, metrics.horizontalAdvance(priority) + 16) if priority else 0
        line(task['assignee'] or 'Без исполнителя', x, y, width - span - 4, TOKENS['secondary'])
        if priority:
            colors = {'Срочный': STICKERS[0], 'Высокий': STICKERS[3], 'Низкий': STICKERS[2]}
            line(priority, x + width - span, y, span, *colors.get(priority, muted))
        painter.restore()


class UotBoard(QScrollArea):
    opened = pyqtSignal(int)
    COLUMN_WIDTH = 312

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.setAccessibleName('Доска УОТ')
        canvas = QWidget()
        self.columns_layout = QHBoxLayout(canvas)
        self.columns_layout.setContentsMargins(0, 0, 0, 4)
        self.columns_layout.setSpacing(12)
        self.columns_layout.addStretch()
        self.setWidget(canvas)
        self.columns = {}

    def set_tasks(self, tasks, mapping):
        groups = {}
        for task in tasks:
            status = ' '.join((task.get('status') or '').split())
            title = column_name(status, mapping) or 'Без статуса'
            key = status_key(title)
            column = groups.setdefault(key, (title, []))
            column[1].append(task)
        order = sorted(groups, key=lambda key: (key == 'без статуса', key))
        if order != list(self.columns) or any(groups[key][0] != self.columns[key][1].accessibleName() for key in order):
            for panel, _ in self.columns.values():
                self.columns_layout.removeWidget(panel)
                panel.hide()
                panel.deleteLater()
            self.columns.clear()
            for index, key in enumerate(order):
                title = groups[key][0]
                panel, cards = project_card_column(title, UotCard, tone=index % len(STAGE_COLORS))
                panel.setFixedWidth(self.COLUMN_WIDTH)
                cards.setWordWrap(True)
                cards.setSpacing(4)
                cards.setDragEnabled(False)
                cards.itemClicked.connect(self.open_item)
                cards.itemActivated.connect(self.open_item)
                self.columns_layout.insertWidget(index, panel)
                self.columns[key] = panel, cards
        for key in order:
            cards = self.columns[key][1]
            rows = [self.card_data(task) for task in groups[key][1]]
            if rows == [cards.item(index).data(Qt.UserRole) for index in range(cards.count())]:
                continue
            scroll = cards.verticalScrollBar()
            offset = scroll.value()
            cards.clear()
            for task in rows:
                item = QListWidgetItem()
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                set_card_data(item, task, 0)
                cards.addItem(item)
            cards.counter.setText(str(len(rows)))
            cards.doItemsLayout()
            scroll.setValue(offset)

    @staticmethod
    def card_data(task):
        due = QDate.fromString(task['due_date'], Qt.ISODate).toString(Qt.ISODate)
        start = QDate.fromString(task.get('start_date') or '', Qt.ISODate).toString(Qt.ISODate)
        return dict(task, number=task['id'], start_date=start, due_date=due, assignee_names=[task['assignee']],
                    priority=task.get('priority', ''), completed_at=task.get('closed_at'), labels=[], read_only=True)

    def open_item(self, item):
        self.opened.emit(item.data(Qt.UserRole)['id'])


class UotTimeline(ProjectList):
    def __init__(self):
        super().__init__(('Задача', 'Начало', 'Срок', 'Период'), main_column=3)
        self.setAccessibleName('Диаграмма Ганта УОТ')
        self.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)
        self.setColumnWidth(0, 240)
        self.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.verticalHeader().setDefaultSectionSize(42)
        self.setItemDelegateForColumn(3, Timeline(self))
        self.ranges = {}

    def set_tasks(self, tasks):
        entries, ranges = [], {}
        for task in tasks:
            dates = [QDate.fromString(task.get(key) or '', Qt.ISODate) for key in ('start_date', 'due_date')]
            start, end = [date.toPyDate() if date.isValid() else None for date in dates]
            message = 'Нужны обе даты'
            if start and end:
                if start <= end:
                    ranges[task['id']] = (start, end, bool(task.get('closed_at')))
                    message = ''
                else:
                    message = 'Срок раньше начала'
            entries.append((task['id'], (f"#{task['id']} · {task['title']}",
                                         *(date.toString('dd.MM.yyyy') or '—' for date in dates), message)))
        if tuple(entries) != self.entries or ranges != self.ranges:
            self.ranges = ranges
            self.set_entries(entries)

    def render_rows(self):
        super().render_rows()
        heading = self.horizontalHeaderItem(3)
        if not self.ranges:
            heading.setText('Период')
            return
        first = min(start for start, _, _ in self.ranges.values())
        last = max(end for _, end, _ in self.ranges.values())
        heading.setText(f'{first:%d.%m.%Y} — {last:%d.%m.%Y}')
        for row, (issue_id, (_, start_text, end_text, _)) in enumerate(self.entries):
            if issue_id in self.ranges:
                start, end, done = self.ranges[issue_id]
                item = self.item(row, 3)
                item.setData(Qt.UserRole, {'completed_at': done})
                item.setData(Qt.UserRole + 1, (start, end, first, last))
                item.setToolTip(f'Начало: {start_text} · Срок: {end_text}')


class UotTaskDialog(QDialog):
    def __init__(self, task, timezone, open_source, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(f'Задача УОТ #{task["id"]}')
        self.resize(870, 620)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)
        heading = QLabel(f'Задача УОТ #{task["id"]}')
        heading.setObjectName('Heading')
        root.addWidget(heading)
        content = QHBoxLayout()
        content.setSpacing(20)
        root.addLayout(content, 1)
        main = QVBoxLayout()
        content.addLayout(main, 3)
        title = QPlainTextEdit(task['title'])
        title.setFixedHeight(2 * title.fontMetrics().lineSpacing() + 26)
        description = QPlainTextEdit(task.get('description', ''))
        description.setPlaceholderText('Описание отсутствует в выгрузке')
        for caption, widget in (('Название', title), ('Описание', description)):
            label = QLabel(caption)
            label.setObjectName('fieldLabel')
            label.setBuddy(widget)
            widget.setReadOnly(True)
            widget.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            widget.setTabChangesFocus(True)
            widget.setAccessibleName(caption)
            main.addWidget(label)
            main.addWidget(widget, int(widget is description))

        properties = QScrollArea()
        properties.setWidgetResizable(True)
        properties.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        properties.setMinimumWidth(205)
        content.addWidget(properties, 2)
        panel = QWidget()
        form = QFormLayout(panel)
        form.setRowWrapPolicy(QFormLayout.WrapAllRows)
        form.setContentsMargins(12, 8, 12, 8)
        form.setVerticalSpacing(8)
        properties.setWidget(panel)
        progress = task.get('progress')
        for caption, value in (
            ('Проект', task['project']), ('Статус', task['status']), ('Исполнитель', task['assignee']),
            ('Приоритет', task.get('priority')), ('Срок', date_text(task['due_date']) if task['due_date'] else ''),
            ('Готовность', f'{progress}%' if progress is not None else ''), ('Тип задачи', task.get('tracker')),
            ('Автор', task.get('author')), ('Начало', date_text(task['start_date']) if task.get('start_date') else ''),
            ('Создано', date_text(task['created_at'], True, timezone) if task.get('created_at') else ''),
            ('Изменено', date_text(task['updated_at'], True, timezone) if task.get('updated_at') else ''),
            ('Закрыто', date_text(task['closed_at'], True, timezone) if task.get('closed_at') else ''),
        ):
            if not value and caption in ('Начало', 'Создано', 'Изменено', 'Закрыто'):
                continue
            label = QLabel(caption)
            label.setObjectName('fieldLabel')
            text = QLabel(value or '—')
            text.setTextFormat(Qt.PlainText)
            text.setWordWrap(True)
            text.setTextInteractionFlags(Qt.TextSelectableByMouse)
            form.addRow(label, text)
        actions = QHBoxLayout()
        root.addLayout(actions)
        if open_source:
            source = QPushButton('Открыть в Redmine')
            source.setAutoDefault(False)
            source.clicked.connect(open_source)
            actions.addWidget(source)
        actions.addStretch()
        close = QPushButton('Закрыть')
        close.clicked.connect(self.close)
        actions.addWidget(close)
