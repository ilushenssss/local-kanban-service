from PyQt5.QtCore import QRectF, Qt
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import QBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from . import redmine
from .presentation import date_text
from .theme import TOKENS


def ti_text(text, name=''):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    if name:
        label.setObjectName(name)
    return label


def ti_panel(parent, title):
    panel = QWidget()
    panel.setObjectName('TiPanel')
    panel.setAttribute(Qt.WA_StyledBackground)
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(8)
    layout.addWidget(ti_text(title, 'SectionTitle'))
    parent.addWidget(panel)
    return layout


def ti_page(tabs, title, content):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    content.setProperty('tiPage', True)
    content.setAttribute(Qt.WA_StyledBackground)
    scroll.setWidget(content)
    tabs.addTab(scroll, title)
    return scroll


class TiProgressBar(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(10)
        self.total = self.done = self.coding = 0
        self.setAccessibleName('Прогресс КРИС_ТИ')

    def set_progress(self, progress):
        data = progress or {}
        self.total = data.get('total', 0)
        self.done = data.get('done', 0)
        self.coding = redmine.kris_coding_count(progress)
        self.setAccessibleDescription(redmine.kris_progress_text(progress))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(TOKENS['hover']))
        if self.total:
            unit = self.width() / self.total
            done = self.done * unit
            painter.fillRect(QRectF(0, 0, done, self.height()), QColor(TOKENS['progress_done']))
            painter.fillRect(QRectF(done, 0, self.coding * unit, self.height()), QColor(TOKENS['progress_coding']))


class TiOverview(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName('TiOverview')
        self.columns = QBoxLayout(QBoxLayout.LeftToRight, self)
        self.columns.setContentsMargins(10, 12, 10, 12)
        self.columns.setSpacing(12)
        self.work, self.records = QVBoxLayout(), QVBoxLayout()
        self.columns.addLayout(self.work, 3)
        self.columns.addLayout(self.records, 2)
        self.columns.setAlignment(Qt.AlignTop)
        self.work.setAlignment(Qt.AlignTop)
        self.records.setAlignment(Qt.AlignTop)

        progress = ti_panel(self.work, 'Прогресс КРИС_ТИ')
        heading = progress.takeAt(0).widget()
        header = QBoxLayout(QBoxLayout.LeftToRight)
        header.addWidget(heading, 1)
        self.score = ti_text('', 'TiProgressScore')
        header.addWidget(self.score)
        progress.addLayout(header)
        self.bar = TiProgressBar()
        progress.addWidget(self.bar)
        self.legend = ti_text('', 'Muted')
        progress.addWidget(self.legend)

        deadlines = ti_panel(self.work, 'Ближайшие сроки')
        self.deadline_actions = QBoxLayout(QBoxLayout.LeftToRight)
        self.deadline_actions.addWidget(deadlines.takeAt(0).widget(), 1)
        deadlines.addLayout(self.deadline_actions)
        self.deadlines = ti_text('')
        deadlines.addWidget(self.deadlines)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        direction = QBoxLayout.LeftToRight if event.size().width() >= 690 else QBoxLayout.TopToBottom
        if self.columns.direction() != direction:
            self.columns.setDirection(direction)

    def set_progress(self, progress):
        self.score.setText(redmine.kris_progress_text(progress))
        data = progress or {}
        self.bar.set_progress(progress)
        if data.get('total'):
            done = self.bar.done
            coding = self.bar.coding
            self.legend.setText(f'Выполнено {done} · Кодирование {coding} · Осталось {max(0, self.bar.total - done - coding)}')
        else:
            self.legend.clear()
        self.legend.setVisible(bool(self.legend.text()))
        dated = sorted((entry for entry in data.get('coding', ()) if entry.get('due_date')),
                       key=lambda entry: entry['due_date'])
        lines = [f'{date_text(entry["due_date"])} · {entry["subject"]}' for entry in dated]
        self.deadlines.setText('\n'.join(lines or redmine.kris_coding_lines(progress)) or 'Нет загруженных сроков')
