"""Shared board list and read-only date chart; all values come from Store."""
import datetime as dt
from PyQt5.QtCore import Qt, pyqtSignal, QRectF, QSignalBlocker
from PyQt5.QtGui import QPainter, QColor, QPen
from PyQt5.QtWidgets import (QWidget, QVBoxLayout, QLabel, QTableWidget, QTableWidgetItem, QHeaderView,
                             QStyledItemDelegate, QStackedWidget, QPushButton, QButtonGroup)
from .theme import TOKENS
from .presentation import date_text
from .redmine import issue_label


def display_switch(layout, board, listing, parent_layout, *, initial=0, extra=()):
    pages = QStackedWidget()
    group = QButtonGroup(pages)
    for index, (view, label) in enumerate(((board, 'Доска'), (listing, 'Список'), *extra)):
        pages.addWidget(view)
        control = QPushButton(label)
        control.setCheckable(True)
        control.setProperty('variant', 'segment')
        control.setAutoDefault(False)
        control.setChecked(index == initial)
        group.addButton(control, index)
        layout.addWidget(control)
    group.idClicked.connect(pages.setCurrentIndex)
    pages.view_controls = group.buttons()
    pages.setCurrentIndex(initial)
    parent_layout.addWidget(pages, 1)
    return pages


def update_filter_choices(combo, placeholder, choices):
    current = combo.currentData()
    options = [(placeholder, '')] + sorted(set(choices), key=lambda option: option[0].casefold())
    if options == [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())]:
        return
    with QSignalBlocker(combo):
        combo.clear()
        for label, value in options:
            combo.addItem(label, value)
        combo.setCurrentIndex(max(0, combo.findData(current)))


class ProjectList(QTableWidget):
    opened = pyqtSignal(object)

    def __init__(self, headings, main_column=1):
        super().__init__(0, len(headings))
        self.setHorizontalHeaderLabels(headings)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(main_column, QHeaderView.Stretch)
        self.verticalHeader().hide()
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.setAlternatingRowColors(True)
        self.entries = ()
        self.setEditTriggers(QTableWidget.NoEditTriggers)
        self.setSelectionBehavior(QTableWidget.SelectRows)
        self.cellActivated.connect(lambda row, _: self.opened.emit(self.item(row, 0).data(Qt.UserRole)))

    def set_entries(self, entries):
        self.entries = tuple(entries)
        if self.isVisible():
            self.render_rows()

    def showEvent(self, event):
        super().showEvent(event)
        self.render_rows()

    def render_rows(self):
        self.setRowCount(len(self.entries))
        for row, (key, values) in enumerate(self.entries):
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if column == 0:
                    item.setData(Qt.UserRole, key)
                self.setItem(row, column, item)


class Timeline(QStyledItemDelegate):
    def paint(self, p, option, index):
        item = index.data(Qt.UserRole)
        if not item:
            return super().paint(p, option, index)
        start, end, first, last = index.data(Qt.UserRole + 1)
        p.save()
        box = QRectF(option.rect).adjusted(8, 14, -8, -14)
        self.paint_track(p, option, box, first, last)
        p.setPen(Qt.NoPen)
        span = (last-first).days + 1
        x = box.x() + box.width() * (start-first).days / span
        width = max(4, box.width() * ((end-start).days + 1) / span)
        x = min(x, box.right() - min(4, box.width()))
        p.setBrush(QColor('#57a882' if item['completed_at'] else TOKENS['accent']))
        p.drawRoundedRect(QRectF(x, box.y(), min(width, box.right()-x), box.height()), 4, 4)
        p.restore()

    def paint_track(self, painter, option, box, first, last):
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(TOKENS['hover']))
        painter.drawRoundedRect(box, 4, 4)


class BoardView(QWidget):
    opened = pyqtSignal(object)
    def __init__(self, timeline=False):
        super().__init__()
        self.timeline = timeline
        layout = QVBoxLayout(self)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setObjectName('Muted')
        layout.addWidget(self.hint)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(['Задача', 'Колонка', 'Исполнитель', 'Срок', 'Период' if timeline else 'Стикеры'])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.verticalHeader().hide()
        if timeline:
            self.table.setItemDelegateForColumn(4, Timeline(self.table))
        self.table.cellActivated.connect(lambda row, col: self.opened.emit(self.table.item(row, 0).data(Qt.UserRole)))
        layout.addWidget(self.table)

    def update_data(self, tasks, columns):
        names = {c['id']: c['name'] for c in columns}
        ranges = []
        for task in tasks:
            if task['due_date']:
                end = dt.date.fromisoformat(task['due_date'])
                created = dt.date.fromisoformat(task['created_at'][:10])
                start, end = min(created, end), max(created, end)
                ranges.append((start, end))
        first = min((r[0] for r in ranges), default=dt.date.today())
        last = max((r[1] for r in ranges), default=first)
        self.hint.setText('Период: {} — {}. Между созданием и сроком; без срока — без полосы. Зависимости не заданы.'.format(date_text(first.isoformat()), date_text(last.isoformat())) if self.timeline else 'Задач: {}'.format(len(tasks)))
        self.table.setRowCount(len(tasks))
        for row, task in enumerate(tasks):
            title = task['title']
            if task.get('redmine_id'):
                number = issue_label(task['tracker_name'], task['redmine_id'], task['kris_progress'],
                                     references=task['issue_references'])
                title = '{} · {}'.format(number, title)
            values = [title, names.get(task['column_id'], ''), ', '.join(task['assignee_names']), date_text(task['due_date']), '' if self.timeline else ', '.join(task['labels'])]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if col == 0:
                    item.setData(Qt.UserRole, task)
                if col == 4 and self.timeline and task['due_date']:
                    end = dt.date.fromisoformat(task['due_date'])
                    created = dt.date.fromisoformat(task['created_at'][:10])
                    start, end = min(created, end), max(created, end)
                    item.setData(Qt.UserRole, task)
                    item.setData(Qt.UserRole+1, (start, end, first, last))
                    item.setToolTip('Создано: {} · Срок: {}'.format(date_text(task['created_at'][:10]), date_text(task['due_date'])))
                self.table.setItem(row, col, item)
            self.table.setRowHeight(row, 48)
