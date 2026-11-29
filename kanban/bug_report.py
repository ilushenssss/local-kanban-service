"""Review a period's Bugzilla comments and export confirmed analyses."""
import csv
import datetime as dt
from io import StringIO

from PyQt5.QtCore import QIODevice, QSaveFile, Qt, pyqtSignal
from PyQt5.QtWidgets import (QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
                             QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from .presentation import date_text
from .widgets import DateField


class BugAnalysisReport(QDialog):
    requested = pyqtSignal(object, object)
    DECISIONS = ('Не проверен', 'Анализ', 'Не анализ')

    def __init__(self, parent=None):
        super().__init__(parent)
        self.resize(920, 645)
        self.setWindowTitle('Отчёт по анализу багов')
        self.rows, self.decisions = [], {}
        self.period = None
        self.timezone = 'UTC'
        root = QVBoxLayout(self)
        dates = QHBoxLayout()
        end = dt.date.today().replace(day=1) - dt.timedelta(days=1)
        self.start = DateField(end.replace(day=1).isoformat(), 'С даты', empty_text='Выберите дату')
        self.end = DateField(end.isoformat(), 'По дату', empty_text='Выберите дату')
        for field in (self.start, self.end):
            dates.addWidget(field)
        self.fetch = QPushButton('Загрузить комментарии')
        self.fetch.setObjectName('primary')
        self.fetch.clicked.connect(self.load)
        dates.addWidget(self.fetch)
        root.addLayout(dates)
        self.status = QLabel('Выберите период и загрузите комментарии отдела.')
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(['Баг', 'Заголовок', 'Автор', 'Дата комментария', 'Решение'])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.currentCellChanged.connect(self.select_comment)
        root.addWidget(self.table, 2)
        self.comment = QPlainTextEdit()
        self.comment.setReadOnly(True)
        self.comment.setPlaceholderText('Выберите строку, чтобы прочитать комментарий.')
        self.comment.setAccessibleName('Полный текст комментария')
        root.addWidget(self.comment, 1)
        actions = QHBoxLayout()
        self.decision = QComboBox()
        self.decision.addItems(self.DECISIONS)
        self.decision.setAccessibleName('Решение по выбранному комментарию')
        self.decision.setEnabled(False)
        self.decision.activated.connect(self.set_decision)
        actions.addWidget(self.decision)
        actions.addStretch()
        self.export = QPushButton('Скачать подтверждённый анализ (CSV)')
        self.export.setEnabled(False)
        self.export.clicked.connect(self.save_csv)
        actions.addWidget(self.export)
        close = QPushButton('Закрыть')
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        root.addLayout(actions)

    def load(self):
        start, end = self.start.value(), self.end.value()
        if not start or not end or end < start:
            self.status.setText('Укажите обе даты. Дата окончания должна быть не раньше даты начала.')
            return
        self.requested.emit(dt.date.fromisoformat(start), dt.date.fromisoformat(end))

    def set_loading(self, loading):
        self.fetch.setEnabled(not loading)
        self.start.setEnabled(not loading)
        self.end.setEnabled(not loading)
        if loading:
            self.status.setText('Загрузка комментариев из Bugzilla…')
            self.export.setEnabled(False)

    def set_results(self, rows, start, end, timezone):
        self.rows = rows
        self.period = start, end
        self.timezone = timezone
        self.table.clearContents()
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            values = ('#' + row['bug'], row['title'], row['author'], date_text(row['stamp'], True, timezone),
                      self.DECISIONS[self.decisions.get(row['id'], 0)])
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                self.table.setItem(i, column, item)
        self.table.setCurrentCell(0 if rows else -1, 0)
        self.select_comment()
        self.update_totals()

    def select_comment(self):
        index = self.table.currentRow()
        row = self.rows[index] if 0 <= index < len(self.rows) else None
        self.comment.setPlainText(row['text'] if row else '')
        self.decision.setEnabled(row is not None)
        self.decision.setCurrentIndex(self.decisions.get(row['id'], 0) if row else 0)

    def set_decision(self, value):
        index = self.table.currentRow()
        if 0 <= index < len(self.rows):
            self.decisions[self.rows[index]['id']] = value
            self.table.item(index, 4).setText(self.DECISIONS[value])
            self.update_totals()

    def selected_bugs(self):
        bugs = {}
        for row in self.rows:
            if self.decisions.get(row['id']) == 1:
                bugs.setdefault(row['bug'], []).append(row)
        return bugs

    def update_totals(self):
        confirmed = len(self.selected_bugs())
        self.export.setEnabled(bool(confirmed) and self.fetch.isEnabled())
        if self.period:
            self.status.setText(f'{self.period[0]:%d.%m.%Y} — {self.period[1]:%d.%m.%Y} · '
                                f'Багов: {len({row["bug"] for row in self.rows})} · '
                                f'Комментариев: {len(self.rows)} · Подтверждено багов: {confirmed}')

    def save_csv(self):
        selected = self.selected_bugs()
        if not selected:
            return
        path, _ = QFileDialog.getSaveFileName(self, 'Скачать отчёт', 'TeamSync-анализ-багов.csv', 'CSV (*.csv)')
        if not path:
            return
        output = StringIO(newline='')
        writer = csv.writer(output, delimiter=';')
        writer.writerow(('Баг', 'Заголовок', 'Продукт', 'Авторы анализа', 'Даты комментариев', 'Ссылки', 'Период'))
        for number, rows in selected.items():
            dates = [date_text(row['stamp'], True, self.timezone) for row in rows]
            values = (number, rows[0]['title'], rows[0]['product'],
                      '\n'.join(dict.fromkeys(row['author'] for row in rows)), '\n'.join(dates),
                      '\n'.join(row['url'] for row in rows), ' — '.join(day.isoformat() for day in self.period))
            writer.writerow(["'" + value if value.lstrip().startswith(('=', '+', '-', '@')) else value for value in values])
        payload = output.getvalue().encode('utf-8-sig')
        file = QSaveFile(path)
        if not file.open(QIODevice.WriteOnly) or file.write(payload) != len(payload) or not file.commit():
            self.status.setText('Не удалось сохранить CSV.')
        else:
            self.status.setText('Отчёт сохранён.')
