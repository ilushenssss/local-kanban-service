"""Read-only Kanban for the current user's imported UOT issues."""
from PyQt5.QtCore import QSize, Qt
from PyQt5.QtWidgets import QHBoxLayout, QListWidgetItem, QScrollArea, QStyledItemDelegate, QWidget

from .identification import project_card_column
from .presentation import date_text
from .redmine import column_name, status_key
from .theme import STAGE_COLORS


class UotBoard(QScrollArea):
    COLUMN_WIDTH = 260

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
                panel, cards = project_card_column(title, QStyledItemDelegate, tone=index % len(STAGE_COLORS))
                panel.setFixedWidth(self.COLUMN_WIDTH)
                cards.setObjectName('UotCards')
                cards.setWordWrap(True)
                cards.setDragEnabled(False)
                self.columns_layout.insertWidget(index, panel)
                self.columns[key] = panel, cards
        for key in order:
            cards = self.columns[key][1]
            rows = groups[key][1]
            if rows == [cards.item(index).data(Qt.UserRole) for index in range(cards.count())]:
                continue
            scroll = cards.verticalScrollBar()
            offset = scroll.value()
            cards.clear()
            metrics = cards.fontMetrics()
            width = self.COLUMN_WIDTH - scroll.sizeHint().width() - 40
            for task in rows:
                deadline = date_text(task['due_date']) if task['due_date'] else '—'
                title = metrics.elidedText(' '.join(task['title'].split()), Qt.ElideRight, width)
                text = '#{}\n{}\nСрок: {}'.format(task['id'], title, deadline)
                item = QListWidgetItem(text)
                item.setData(Qt.UserRole, task)
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                item.setSizeHint(QSize(0, 3 * metrics.lineSpacing() + 22))
                item.setToolTip('#{} · {}\n{}\nСрок: {}'.format(task['id'], task['status'] or 'Без статуса',
                                                               task['title'], deadline))
                cards.addItem(item)
            cards.counter.setText(str(len(rows)))
            cards.doItemsLayout()
            scroll.setValue(offset)
