"""Review a period's Bugzilla comments and export confirmed analyses."""
import csv
import datetime as dt
from io import StringIO
from math import ceil

from PyQt5.QtCore import QIODevice, QSaveFile, QSignalBlocker, Qt, pyqtSignal
from PyQt5.QtGui import QTextOption
from PyQt5.QtWidgets import (QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
                             QPushButton, QScrollArea, QSplitter, QTableWidget, QTableWidgetItem, QTextEdit,
                             QVBoxLayout, QWidget)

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
        self.bugs = []
        self.period = None
        self.timezone = 'UTC'
        root = QVBoxLayout(self)
        dates = QHBoxLayout()
        end = dt.date.today().replace(day=1) - dt.timedelta(days=1)
        self.start = DateField(end.replace(day=1).isoformat(), 'С даты', empty_text='Выберите дату')
        self.end = DateField(end.isoformat(), 'По дату', empty_text='Выберите дату')
        for field in (self.start, self.end):
            dates.addWidget(field)
        self.fetch = QPushButton('Загрузить баги')
        self.fetch.setObjectName('primary')
        self.fetch.clicked.connect(self.load)
        dates.addWidget(self.fetch)
        root.addLayout(dates)
        self.status = QLabel('Выберите период и загрузите комментарии отдела.')
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.results = QSplitter(Qt.Vertical)
        self.results.setChildrenCollapsible(False)
        root.addWidget(self.results, 1)
        self.table = QTableWidget(0, 4)
        self.table.setAccessibleName('Баги за выбранный период')
        self.table.setHorizontalHeaderLabels(['Баг', 'Заголовок', 'Комментариев', 'Анализов'])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.selectionModel().currentRowChanged.connect(self.select_bug)
        self.results.addWidget(self.table)
        panel = QWidget()
        details = QVBoxLayout(panel)
        details.setContentsMargins(0, 4, 0, 0)
        self.comments_title = QLabel('Комментарии')
        self.comments_title.setObjectName('SectionTitle')
        details.addWidget(self.comments_title)
        self.comments = QScrollArea()
        self.comments.setAccessibleName('Комментарии выбранного бага')
        self.comments.setWidgetResizable(True)
        self.comments.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        details.addWidget(self.comments)
        self.results.addWidget(panel)
        self.results.setSizes([270, 300])
        self.select_bug()
        actions = QHBoxLayout()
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
        self.results.setEnabled(not loading)
        if loading:
            self.status.setText('Загрузка комментариев из Bugzilla…')
            self.export.setEnabled(False)
        else:
            self.update_totals()

    def set_results(self, rows, start, end, timezone):
        self.rows = rows
        self.period = start, end
        self.timezone = timezone
        grouped = {}
        for row in rows:
            grouped.setdefault(row['bug'], []).append(row)
        self.bugs = list(grouped.values())
        with QSignalBlocker(self.table):
            self.table.clearContents()
            self.table.setRowCount(len(self.bugs))
            for i, comments in enumerate(self.bugs):
                row = comments[0]
                values = ('#' + row['bug'], row['title'], str(len(comments)), str(self.analysis_count(comments)))
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if column == 1:
                        item.setToolTip(value)
                    self.table.setItem(i, column, item)
            self.table.setCurrentCell(0 if self.bugs else -1, 0)
        self.select_bug()
        self.update_totals()

    def select_bug(self):
        index = self.table.currentRow()
        comments = self.bugs[index] if 0 <= index < len(self.bugs) else []
        self.comments_title.setText(f'Комментарии к багу #{comments[0]["bug"]}' if comments else 'Комментарии')
        content = QWidget()
        layout = QVBoxLayout(content)
        if not comments:
            hint = QLabel('За выбранный период комментариев нет.' if self.period else
                          'Загрузите баги за выбранный период.')
            hint.setObjectName('Muted')
            hint.setWordWrap(True)
            layout.addWidget(hint)
        for i, row in enumerate(comments):
            if i:
                separator = QFrame()
                separator.setObjectName('BugReportSeparator')
                separator.setFixedHeight(1)
                layout.addWidget(separator)
            header = QHBoxLayout()
            stamp = date_text(row['stamp'], True, self.timezone)
            metadata = QLabel(f'{row["author"]} · {stamp}')
            metadata.setObjectName('fieldLabel')
            metadata.setTextFormat(Qt.PlainText)
            metadata.setWordWrap(True)
            metadata.setTextInteractionFlags(Qt.TextSelectableByMouse)
            header.addWidget(metadata, 1)
            decision = QComboBox()
            decision.addItems(self.DECISIONS)
            decision.setAccessibleName(f'Решение по комментарию {i + 1} · {row["author"]} · {stamp}')
            decision.setCurrentIndex(self.decisions.get(row['id'], 0))
            decision.activated.connect(lambda value, comment_id=row['id']: self.set_decision(comment_id, value))
            header.addWidget(decision, alignment=Qt.AlignTop)
            layout.addLayout(header)
            body = QTextEdit()
            body.setObjectName('BugReportComment')
            body.setAccessibleName(f'Текст комментария {i + 1} · {row["author"]}')
            body.setReadOnly(True)
            body.setFrameShape(QFrame.NoFrame)
            body.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            body.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            body.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            body.setTabChangesFocus(True)
            body.document().documentLayout().documentSizeChanged.connect(
                lambda size, view=body: view.setFixedHeight(ceil(size.height())))
            body.setPlainText(row['text'])
            layout.addWidget(body)
        layout.addStretch()
        self.comments.setWidget(content)
        self.comments.verticalScrollBar().setValue(0)

    def set_decision(self, comment_id, value):
        index = self.table.currentRow()
        self.decisions[comment_id] = value
        self.table.item(index, 3).setText(str(self.analysis_count(self.bugs[index])))
        self.update_totals()

    def analysis_count(self, comments):
        return sum(self.decisions.get(comment['id']) == 1 for comment in comments)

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
                                f'Багов: {len(self.bugs)} · '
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
