"""Project analytics from the shared Redmine and Bugzilla snapshots."""
from collections import Counter, defaultdict
import datetime as dt
import html
import math

from PyQt5.QtCore import QDateTime, QTimeZone, Qt, pyqtSignal
from PyQt5.QtWidgets import (QGridLayout, QHeaderView, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                             QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .bugzilla import is_closed
from .charts import Chart, COLORS
from .presentation import date_text
from .redmine import status_key
from .widgets import DateField


def creation_day(value, zone):
    if not value:
        return None
    try:
        if len(value) == 10:
            return dt.date.fromisoformat(value)
        stamp = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=dt.timezone.utc)
        local = QDateTime.fromSecsSinceEpoch(math.floor(stamp.timestamp()), zone).date()
        return dt.date(local.year(), local.month(), local.day())
    except (AttributeError, TypeError, ValueError, OverflowError, OSError):
        return None


def month_number(day):
    return (day.year - 1) * 12 + day.month - 1


def summarize_project(timezone, ti, bugs, period):
    zone = QTimeZone(timezone.encode('utf-8'))
    if not zone.isValid():
        zone = QTimeZone.utc()
    start, end = (dt.date.fromisoformat(value) if value else None for value in period)
    earliest = latest = None
    undated = [0, 0]
    monthly = [Counter(), Counter()]
    assigned = [defaultdict(Counter), defaultdict(Counter)]
    names = [{}, {}]
    for index, records in enumerate((ti, bugs)):
        for record in records:
            if index == 1 and is_closed(record):
                continue
            day = creation_day(record.get('created_at'), zone)
            if day is None:
                undated[index] += 1
                continue
            earliest = min(day, earliest) if earliest else day
            latest = max(day, latest) if latest else day
            if (start and day < start) or (end and day > end):
                continue
            monthly[index][month_number(day)] += 1
            status = (record.get('status') or '').strip()
            if index == 0 and status_key(status) != 'ти открыто':
                continue
            person = (record.get('assignee') or '').strip()
            identifier = record.get('assignee_id')
            key = ('id', str(identifier).casefold()) if identifier else ('name', person.casefold())
            names[index][key] = person or str(identifier or 'Без исполнителя')
            assigned[index][key][status if index == 0 else status or 'Неизвестный статус'] += 1
    first, last = start or earliest or end, end or latest or start
    months = []
    if first and last:
        if first > last:
            first = last = start or end
        for number in range(month_number(first), month_number(last) + 1):
            year, month = divmod(number, 12)
            months.append((f'{month + 1:02d}.{year + 1:04d}', monthly[0][number], monthly[1][number]))
    people = [sorted(((names[i][key], counts) for key, counts in assigned[i].items()),
                     key=lambda row: (-sum(row[1].values()), row[0].casefold())) for i in range(2)]
    statuses = sorted({status for _, counts in people[1] for status in counts}, key=str.casefold)
    return {'people': people, 'statuses': statuses, 'months': months, 'undated': undated,
            'totals': [sum(counts.values()) for counts in monthly]}


class ProjectSummaryPage(QWidget):
    requested = pyqtSignal(tuple)
    bug_report_requested = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.project = None
        self.period = (None, None)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 12)
        self.title = QLabel('Сводка проекта')
        self.title.setObjectName('Heading')
        self.title.setTextFormat(Qt.PlainText)
        self.title.setWordWrap(True)
        layout.addWidget(self.title)
        filters = QHBoxLayout()
        self.start = DateField(caption='С даты', empty_text='Любая дата')
        self.end = DateField(caption='По дату', empty_text='Любая дата')
        self.start.clear_button.setAccessibleName('Сбросить дату начала')
        self.end.clear_button.setAccessibleName('Сбросить дату окончания')
        filters.addWidget(self.start)
        filters.addWidget(self.end)
        filters.addStretch()
        layout.addLayout(filters)
        self.period_error = QLabel()
        self.period_error.setObjectName('SummaryError')
        self.period_error.setWordWrap(True)
        self.period_error.hide()
        layout.addWidget(self.period_error)
        actions = QHBoxLayout()
        self.apply_button = QPushButton('Применить')
        self.apply_button.setObjectName('primary')
        self.apply_button.clicked.connect(self.apply_period)
        self.reset_button = QPushButton('Весь период')
        self.reset_button.clicked.connect(self.reset_period)
        actions.addWidget(self.apply_button)
        actions.addWidget(self.reset_button)
        actions.addStretch()
        report = QPushButton('Отчёт по анализу багов')
        report.clicked.connect(lambda: self.bug_report_requested.emit())
        actions.addWidget(report)
        layout.addLayout(actions)
        self.hint = QLabel()
        self.hint.setTextFormat(Qt.PlainText)
        self.hint.setWordWrap(True)
        self.hint.setObjectName('Muted')
        layout.addWidget(self.hint)
        self.undated = QLabel()
        self.undated.setObjectName('Muted')
        self.undated.setWordWrap(True)
        layout.addWidget(self.undated)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        layout.addWidget(self.scroll, 1)
        canvas = QWidget()
        self.grid = QGridLayout(canvas)
        self.grid.setContentsMargins(0, 0, 4, 8)
        self.grid.setSpacing(14)
        self.grid.setAlignment(Qt.AlignTop)
        self.scroll.setWidget(canvas)
        empty = 'За этот период нет данных.'
        self.ti_people = Chart('Открытые ТИ по исполнителям', empty_text=empty)
        self.ti_months = Chart('ТИ по месяцам', monthly=True, empty_text=empty)
        self.bug_people = Chart('Баги по исполнителям', empty_text=empty)
        self.bug_months = Chart('Баги по месяцам', monthly=True, empty_text=empty)
        self.legend = QLabel()
        self.legend.setTextFormat(Qt.RichText)
        self.legend.setWordWrap(True)
        self.legend.setObjectName('Muted')
        bugs_panel = QWidget()
        bugs_layout = QVBoxLayout(bugs_panel)
        bugs_layout.setContentsMargins(0, 0, 0, 0)
        bugs_layout.addWidget(self.bug_people)
        bugs_layout.addWidget(self.legend)
        self.details_button = QPushButton('Количество по статусам')
        self.details_button.setCheckable(True)
        bugs_layout.addWidget(self.details_button, 0, Qt.AlignLeft)
        self.details = QTableWidget()
        self.details.setAccessibleName('Количество багов по исполнителям и статусам')
        self.details.setEditTriggers(QTableWidget.NoEditTriggers)
        self.details.setAlternatingRowColors(True)
        self.details.verticalHeader().hide()
        self.details.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.details.setMaximumHeight(220)
        self.details.hide()
        self.details_button.toggled.connect(self.details.setVisible)
        self.details_button.toggled.connect(lambda checked: self.fill_details() if checked else None)
        bugs_layout.addWidget(self.details)
        self.panels = (self.ti_people, self.month_panel(self.ti_months), bugs_panel, self.month_panel(self.bug_months))
        self.columns = 0
        self.reflow(1)
        self.clear_results()

    def month_panel(self, chart):
        panel = QScrollArea()
        panel.setWidgetResizable(True)
        panel.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        panel.setAccessibleName(chart.title)
        panel.setFixedHeight(chart.height() + panel.horizontalScrollBar().sizeHint().height() + 4)
        panel.setWidget(chart)
        return panel

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reflow(2 if event.size().width() >= 860 else 1)

    def reflow(self, columns):
        if columns == self.columns:
            return
        self.columns = columns
        for index, panel in enumerate(self.panels):
            self.grid.addWidget(panel, index // columns, index % columns, Qt.AlignTop)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, int(columns == 2))

    def set_project(self, name):
        if name == self.project:
            return
        self.project = name
        self.title.setText('Сводка проекта · ' + name if name else 'Сводка проекта')
        self.start.set_value(None)
        self.end.set_value(None)
        self.period = (None, None)
        self.set_period_error('')
        self.clear_results()

    def set_period_error(self, message):
        self.period_error.setText(message)
        self.period_error.setVisible(bool(message))
        self.end.editor.setAccessibleDescription(message)
        self.end.editor.setToolTip(message)

    def apply_period(self):
        start, end = self.start.value(), self.end.value()
        if start and end and end < start:
            self.set_period_error('Дата «По дату» должна быть не раньше даты «С даты».')
            self.end.editor.setFocus()
            return
        self.set_period_error('')
        self.period = (start, end)
        self.requested.emit(self.period)

    def reset_period(self):
        self.start.set_value(None)
        self.end.set_value(None)
        self.apply_period()

    def clear_results(self):
        self.undated.clear()
        self.scroll.hide()

    def loading(self):
        self.hint.setText('Загрузка сводки…')

    def fail(self, message):
        self.clear_results()
        self.hint.setText('Не удалось загрузить сводку. ' + message)

    def update_results(self, stats):
        start, end = self.period
        period = ('С ' + date_text(start) + ' по ' + date_text(end) if start and end
                  else 'С ' + date_text(start) if start else 'По ' + date_text(end) if end else 'Весь период')
        ti_count, bug_count = stats['totals']
        info = f'{period} · ТИ: {ti_count} · Баги: {bug_count}'
        self.hint.setText(info if ti_count or bug_count else f'{info} · За этот период нет данных.')
        self.undated.setText('Без даты создания · ТИ: {} · Баги: {}'.format(*stats['undated']))
        ti, bugs = stats['people']
        self.ti_people.set_rows([(name, [(sum(counts.values()), COLORS[0])], str(sum(counts.values())))
                                 for name, counts in ti])
        for column, chart, color in ((1, self.ti_months, COLORS[0]), (2, self.bug_months, COLORS[1])):
            chart.set_rows([(row[0], [(row[column], color)], str(row[column])) for row in stats['months']])
        statuses = stats['statuses']
        colors = [COLORS[index] if index < len(COLORS) else
                  '#{:02x}{:02x}{:02x}'.format(85 + (index * 67) % 120, 85 + (index * 41) % 120, 85 + (index * 89) % 120)
                  for index in range(len(statuses))]
        self.legend.setText(' &nbsp; '.join(f'<span style="color:{color}">■</span> {html.escape(status)}'
                                          for status, color in zip(statuses, colors)))
        self.legend.setVisible(bool(statuses))
        self.bug_people.set_rows([(name, [(counts[status], color) for status, color in zip(statuses, colors)],
                                   str(sum(counts.values()))) for name, counts in bugs])
        self.detail_rows, self.detail_statuses = bugs, statuses
        if self.details_button.isChecked():
            self.fill_details()
        self.details_button.setVisible(bool(bugs))
        self.details.setVisible(bool(bugs) and self.details_button.isChecked())
        self.scroll.show()

    def fill_details(self):
        statuses = self.detail_statuses
        self.details.setColumnCount(2 + len(statuses))
        self.details.setHorizontalHeaderLabels(['Исполнитель', 'Всего', *statuses])
        self.details.setRowCount(len(self.detail_rows))
        for index, (name, counts) in enumerate(self.detail_rows):
            for column, value in enumerate([name, sum(counts.values()), *(counts[status] for status in statuses)]):
                self.details.setItem(index, column, QTableWidgetItem(str(value)))
