"""Read-only Kanban for the current user's imported UOT issues."""
from PyQt5.QtCore import QDate, Qt, pyqtSignal
from PyQt5.QtGui import QTextOption
from PyQt5.QtWidgets import (QDialog, QFormLayout, QHBoxLayout, QLabel, QListWidgetItem, QPlainTextEdit,
                             QPushButton, QScrollArea, QVBoxLayout, QWidget)

from .cards import CardDelegate, set_card_data
from .identification import project_card_column
from .presentation import date_text
from .redmine import column_name, status_key
from .theme import STAGE_COLORS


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
                panel, cards = project_card_column(title, CardDelegate, tone=index % len(STAGE_COLORS))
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
        return dict(task, number=task['id'], due_date=due, assignee_names=[task['assignee']],
                    priority=task.get('priority', ''), completed_at=task.get('closed_at'), labels=[], read_only=True)

    def open_item(self, item):
        self.opened.emit(item.data(Qt.UserRole)['id'])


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
