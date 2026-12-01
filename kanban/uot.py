"""Read-only views for the current user's imported UOT issues."""
import datetime as dt
import re

from PyQt5.QtCore import QDate, QDateTime, QLocale, QPointF, QRect, QSignalBlocker, QSize, QTimeZone, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFontMetrics, QPainter, QTextLayout, QTextOption
from PyQt5.QtWidgets import (QApplication, QBoxLayout, QButtonGroup, QDialog, QGridLayout, QHBoxLayout, QListView, QListWidget,
                             QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QStyle, QVBoxLayout, QWidget)

from .cards import set_card_data
from .identification import ProjectCardDelegate, project_card_column
from .presentation import date_text
from .redmine import column_name, status_key
from .theme import STAGE_COLORS, STICKERS, TOKENS
from .ti_details import ti_panel, ti_text
from .widgets import DateField


KINDS = (
    ('Согласовать', r'согласова|approv', 4),
    ('Проработать', r'проработ|анализ|investigat|analy[sz]', 1),
    ('Проверить', r'провери|проверка|тестир|review|verify|test', 3),
    ('Подготовить', r'подготов|разработ|prepare|develop', 2),
)


def uot_kind(task):
    for text in (task['title'], task.get('tracker') or ''):
        for label, pattern, _ in KINDS:
            if re.search(pattern, text, re.IGNORECASE):
                return label
    return 'Другое'


def uot_overdue(task, today):
    due = QDate.fromString(task.get('due_date') or '', Qt.ISODate)
    if not due.isValid() or task.get('closed_at'):
        return False
    status = status_key(task.get('status') or '')
    closed = status == 'готово' or status.startswith(
        ('закрыт', 'выполнен', 'завершен', 'завершён', 'решен', 'решён', 'отклонен', 'отклонён',
         'closed', 'resolved', 'done', 'rejected'))
    return not closed and due.toPyDate() < today


class UotCard(ProjectCardDelegate):
    def sizeHint(self, option, index):
        body = QFontMetrics(self.body_font(option)).height()
        title = QFontMetrics(self.heading_font(option)).lineSpacing()
        size = index.data(Qt.SizeHintRole)
        return QSize(size.width() if size else 0, 42 + 2 * body + 2 * title)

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
        kind = task['kind']
        tone = next((tone for label, _, tone in KINDS if label == kind), None)
        span = min(width * 2 // 3, metrics.horizontalAdvance(kind) + 16)
        colors = STICKERS[tone] if tone is not None else (TOKENS['selected_text'], TOKENS['selection'])
        line(kind, x + width - span, y, span, *colors)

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

        painter.setPen(QColor(TOKENS['border']))
        painter.drawLine(x, y, x + width, y)
        y += 6
        due = task['due_date']
        late = uot_overdue(task, dt.date.today())
        deadline = ('Просрочено · ' if late else '') + date_text(due) if due else 'Без срока'
        span = min(width * 2 // 3, metrics.horizontalAdvance(deadline) + 20)
        footer = task['assignee'] if task.get('show_assignee') else task.get('board_name')
        line(footer or 'УОТ', x, y, width - span - 4, TOKENS['secondary'])
        color = TOKENS['danger'] if late else TOKENS['secondary']
        icon_x, icon_y = x + width - span, y + (row_height - 10) // 2
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QColor(color))
        painter.drawRoundedRect(QRect(icon_x, icon_y, 11, 10), 2, 2)
        painter.drawLine(icon_x, icon_y + 3, icon_x + 10, icon_y + 3)
        line(deadline, icon_x + 15, y, span - 15, color, align=Qt.AlignRight)
        painter.restore()


class UotBoard(QScrollArea):
    opened = pyqtSignal(int)
    COLUMN_WIDTH = 312
    STAGES = {'новая': 0, 'новые': 0, 'новый': 0, 'в работе': 1, 'на проверке': 2, 'готово': 4, 'завершено': 4}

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

    def set_tasks(self, tasks, mapping, project='', *, show_assignee=False):
        groups = {}
        for task in tasks:
            status = ' '.join((task.get('status') or '').split())
            title = column_name(status, mapping) or 'Без статуса'
            key = status_key(title)
            column = groups.setdefault(key, (title, []))
            column[1].append(task)
        order = sorted(groups, key=lambda key: (self.STAGES.get(key, 6 if key == 'без статуса' else 5), key))
        if order != list(self.columns) or any(groups[key][0] != self.columns[key][1].accessibleName() for key in order):
            for panel, _ in self.columns.values():
                self.columns_layout.removeWidget(panel)
                panel.hide()
                panel.deleteLater()
            self.columns.clear()
            for index, key in enumerate(order):
                title = groups[key][0]
                tone = self.STAGES.get(key, index % len(STAGE_COLORS))
                panel, cards = project_card_column(title, UotCard, tone=tone, header_height=34)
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
            rows = [self.card_data(task, project, show_assignee) for task in groups[key][1]]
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
    def card_data(task, project, show_assignee=False):
        due = QDate.fromString(task['due_date'], Qt.ISODate).toString(Qt.ISODate)
        start = QDate.fromString(task.get('start_date') or '', Qt.ISODate).toString(Qt.ISODate)
        return dict(task, number=task['id'], start_date=start, due_date=due, assignee_names=[task['assignee']],
                    board_name=project, show_assignee=show_assignee, kind=uot_kind(task),
                    priority=task.get('priority', ''), completed_at=task.get('closed_at'), labels=[], read_only=True)

    def open_item(self, item):
        self.opened.emit(item.data(Qt.UserRole)['id'])


def uot_period(task):
    start, end = (QDate.fromString(task.get(key) or '', Qt.ISODate) for key in ('start_date', 'due_date'))
    if start.isValid() and end.isValid() and start > end:
        return None
    if not start.isValid() and not end.isValid():
        return None
    return (start if start.isValid() else end), (end if end.isValid() else start)


def uot_bar_tone(task, mapped, today):
    status = status_key(task.get('status') or '')
    stage = status_key(mapped or '')
    if uot_overdue(task, today.toPyDate()):
        return 'red'
    if task.get('closed_at') or status == 'готово' or re.match(
            r'закрыт|выполнен|заверш[её]н|реш[её]н|отклон[её]н|closed|resolved|done|rejected', status):
        return 'green'
    if stage in ('готово', 'завершено'):
        return 'green'
    if re.search(r'провер|согласовани|готово к|review|feedback|testing|approval', stage or status):
        return 'yellow'
    if re.search(r'в работе|в процессе|progress|assigned|назначен', stage or status):
        return 'blue'
    return 'neutral'


class UotGanttGrid(QWidget):
    HEADER_HEIGHT = 36
    ROW_HEIGHT = 78
    GROUP_HEIGHT = 48

    def __init__(self, rows, first, days, today, opened, group_starts=()):
        super().__init__()
        self.first, self.days, self.today = first, days, today
        self.step = 1 if days == 28 else 7
        self.locale = QLocale('ru_RU')
        self.bars = []
        self.row_tops, self.group_tops = [], []
        y = self.HEADER_HEIGHT
        last = first.addDays(days - 1)
        for index, (task, start, end, tone, caption) in enumerate(rows):
            if index in group_starts:
                self.group_tops.append(y)
                y += self.GROUP_HEIGHT
            self.row_tops.append(y)
            y += self.ROW_HEIGHT
            left = first.daysTo(max(first, start))
            right = first.daysTo(min(last, end)) + 1
            button = QPushButton(self)
            button.setObjectName('UotBar')
            button.setProperty('tone', tone)
            button.setToolTip(f"{task['title']} · {self.interval_text(start, end)} · {caption}")
            button.setAccessibleName(f"#{task['id']} · {button.toolTip()}")
            button.clicked.connect(lambda _, issue_id=task['id']: opened.emit(issue_id))
            self.bars.append((left, right, caption, button))
        self.setMinimumWidth(days * (27 if self.step == 1 else 12))
        self.setFixedHeight(y)

    @staticmethod
    def interval_text(start, end):
        first = start.toString('dd.MM.yyyy')
        return first if start == end else f"{first} — {end.toString('dd.MM.yyyy')}"

    def resizeEvent(self, event):
        super().resizeEvent(event)
        for y, (left, right, caption, button) in zip(self.row_tops, self.bars):
            x = left * self.width() // self.days
            width = max(1, right * self.width() // self.days - x - 4)
            button.setGeometry(x + 2, y + (self.ROW_HEIGHT - 25) // 2, width, 25)
            button.setText(button.fontMetrics().elidedText(caption, Qt.ElideRight, max(0, width - 10)))

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(event.rect(), QColor(TOKENS['background']))
        p.fillRect(0, 0, self.width(), self.HEADER_HEIGHT, QColor(TOKENS['column']))
        for day in range(self.days):
            date = self.first.addDays(day)
            left = day * self.width() // self.days
            right = (day + 1) * self.width() // self.days
            if date == self.today:
                p.fillRect(left, 0, right - left, self.height(), QColor(TOKENS['selection']))
            elif date.dayOfWeek() > 5:
                p.fillRect(left, self.HEADER_HEIGHT, right - left, self.height() - self.HEADER_HEIGHT,
                           QColor(TOKENS['hover']))
            p.setPen(QColor(TOKENS['accent'] if date == self.today else TOKENS['border']))
            p.drawLine(left, 0 if day % self.step == 0 else self.HEADER_HEIGHT, left, self.height())
            if day % self.step == 0:
                width = (day + self.step) * self.width() // self.days - left
                p.setPen(QColor(TOKENS['text']))
                label = str(date.day()) if self.step == 1 else self.locale.toString(date, 'd MMM')
                p.drawText(QRect(left, 0, width, self.HEADER_HEIGHT), Qt.AlignCenter, label)
        for y in self.group_tops:
            p.fillRect(0, y, self.width(), self.GROUP_HEIGHT, QColor(TOKENS['selection']))
        p.setPen(QColor(TOKENS['border']))
        for y in (*self.row_tops, *self.group_tops):
            p.drawLine(0, y, self.width(), y)


def gantt_assignee_groups(items, task_for):
    groups = {}
    for item in items:
        task = task_for(item)
        name = task['assignee'] or 'Без исполнителя'
        _, group = groups.setdefault(task.get('assignee_id') or name, (name, []))
        group.append(item)
    return sorted(groups.values(), key=lambda entry: entry[0].casefold())


def gantt_assignee_heading(name):
    heading = ti_text(name, 'UotAssigneeHeading')
    heading.setFixedHeight(UotGanttGrid.GROUP_HEIGHT)
    heading.setToolTip(name)
    return heading


class UotTimelineTask(QWidget):
    def __init__(self, task, period, opened, show_assignee=False):
        super().__init__()
        self.setFixedSize(220, UotGanttGrid.ROW_HEIGHT)
        row = QVBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        button = QPushButton()
        button.setObjectName('UotTimelineTask')
        button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        reference = f"#{task['id']}"
        label = f"{reference} · {task['title']} · {period}"
        if show_assignee:
            label = f"{reference} · {task['assignee']} · {task['title']} · {period}"
        button.setAccessibleName(label)
        button.setToolTip(button.accessibleName())
        button.clicked.connect(lambda: opened.emit(task['id']))
        row.addWidget(button, 1)
        labels = QVBoxLayout(button)
        labels.setContentsMargins(9, 3, 9, 3)
        labels.setSpacing(0)
        title = ti_text(' '.join(task['title'].split()), 'SectionTitle')
        title.ensurePolished()
        layout = QTextLayout(title.text(), title.font())
        wrap = QTextOption()
        wrap.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(wrap)
        layout.beginLayout()
        first = layout.createLine()
        if first.isValid():
            first.setLineWidth(194)
        layout.endLayout()
        if first.isValid():
            length = first.textLength()
            text = title.text()
            rest = title.fontMetrics().elidedText(text[length:], Qt.ElideRight, 194)
            title.setText(f'{text[:length].rstrip()}\n{rest}' if rest else text)
        title.setWordWrap(False)
        identity = ti_text(reference, 'TiReference')
        identity.ensurePolished()
        identity.setText(identity.fontMetrics().elidedText(reference, Qt.ElideRight, 194))
        identity.setWordWrap(False)
        for label in (identity, title, ti_text(period, 'Muted')):
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
            labels.addWidget(label)


class UotUnscheduled(QListWidget):
    def __init__(self):
        super().__init__()
        self.setAccessibleName('Задачи без периода')
        self.setViewMode(QListView.IconMode)
        self.setResizeMode(QListView.Adjust)
        self.setMovement(QListView.Static)
        self.setGridSize(QSize(280, 114))
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setItemDelegate(UotCard(self))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        columns = max(1, self.viewport().width() // self.gridSize().width())
        rows = (self.count() + columns - 1) // columns
        self.setFixedHeight(rows * self.gridSize().height() + self.height() - self.viewport().height())


class UotTimeline(QWidget):
    opened = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.setAccessibleName('Диаграмма Ганта УОТ')
        self.today = QDate.currentDate()
        self.days = 28
        self.first = self.today.addDays(1 - self.today.dayOfWeek())
        self.snapshot = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.toolbar = QBoxLayout(QBoxLayout.LeftToRight)
        period = QHBoxLayout()
        self.period_label = ti_text('', 'SectionTitle')
        period.addWidget(self.period_label)
        for label, direction, name in (('‹', -1, 'Предыдущий период'), ('›', 1, 'Следующий период')):
            button = QPushButton(label)
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.clicked.connect(lambda _, direction=direction: self.set_period(self.first.addDays(direction * self.days)))
            period.addWidget(button)
        self.date = DateField(self.first.toString(Qt.ISODate))
        self.date.clear_button.hide()
        self.date.editor.setFixedWidth(171)
        self.date.editor.setKeyboardTracking(False)
        self.date.editor.setAccessibleName('Перейти к дате')
        self.date.editor.setToolTip('Перейти к неделе выбранной даты')
        self.date.editor.setMinimumDate(QDate(1, 1, 1))
        self.date.editor.setMaximumDate(QDate(9999, 12, 31))
        self.date.changed.connect(lambda: self.set_period(self.date.editor.date()))
        period.addWidget(self.date, 0, Qt.AlignLeft)
        today = QPushButton('Сегодня')
        today.clicked.connect(lambda: self.set_period(self.today))
        period.addWidget(today)
        period.addStretch()
        self.toolbar.addLayout(period)
        scale_layout = QHBoxLayout()
        scale_layout.addStretch()
        scale = QButtonGroup(self)
        for weeks in (4, 12):
            button = QPushButton(f'{weeks} недели' if weeks == 4 else f'{weeks} недель')
            button.setCheckable(True)
            button.setChecked(weeks == 4)
            button.setProperty('variant', 'segment')
            scale.addButton(button, weeks * 7)
            scale_layout.addWidget(button)
        scale.idClicked.connect(lambda days: self.set_period(self.first, days))
        self.toolbar.addLayout(scale_layout)
        root.addLayout(self.toolbar)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        root.addWidget(self.scroll, 1)
        self.grid = None
        self.unscheduled = None
        self.show_unscheduled = True
        self.set_period(self.first)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        direction = QBoxLayout.LeftToRight if event.size().width() >= 710 else QBoxLayout.TopToBottom
        if self.toolbar.direction() != direction:
            self.toolbar.setDirection(direction)

    def set_period(self, date, days=None):
        if days:
            self.days = days
        if not date.isValid():
            date = QDate(1, 1, 1)
        latest = QDate(9999, 12, 31).addDays(1 - self.days)
        monday = min(date, latest)
        self.first = monday.addDays(1 - monday.dayOfWeek())
        end = self.first.addDays(self.days - 1)
        locale = QLocale('ru_RU')
        self.period_label.setText(f"{locale.toString(self.first, 'd MMM')} — {locale.toString(end, 'd MMM yyyy')}")
        with QSignalBlocker(self.date):
            self.date.editor.setDate(self.first)
        self.render()

    def set_tasks(self, tasks, project='', mapping=None, timezone='UTC', *, show_assignee=False):
        zone = QTimeZone(timezone.encode())
        today = QDateTime.currentDateTimeUtc().toTimeZone(zone if zone.isValid() else QTimeZone.utc()).date()
        update = (tasks, project, mapping or {}, today, show_assignee)
        if update == self.snapshot:
            return
        if self.snapshot is None and self.today != today:
            self.first = today.addDays(1 - today.dayOfWeek())
        self.today = today
        self.snapshot = update
        self.set_period(self.first)

    def render(self):
        tasks, project, mapping, _, show_assignee = self.snapshot or ([], '', {}, self.today, False)
        last = self.first.addDays(self.days - 1)
        rows, unscheduled = [], []
        outside = 0
        for task in tasks:
            period = uot_period(task)
            if period is None:
                unscheduled.append(task)
                continue
            start, end = period
            if start > last or end < self.first:
                outside += 1
                continue
            status = task.get('status') or ''
            tone = uot_bar_tone(task, mapping.get(status_key(status), ''), self.today)
            rows.append((task, start, end, tone, status or 'Без статуса'))
        rows.sort(key=lambda row: (row[1].toJulianDay(), row[0]['id']))
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(8)
        self.grid = None
        self.unscheduled = None
        if rows:
            sheet = QGridLayout()
            sheet.setSpacing(0)
            heading = ti_text('Задача', 'UotTimelineHeader')
            heading.setFixedHeight(UotGanttGrid.HEADER_HEIGHT)
            sheet.addWidget(heading, 0, 0)
            left = QVBoxLayout()
            left.setSpacing(0)
            groups = gantt_assignee_groups(rows, lambda row: row[0]) if show_assignee else [(None, rows)]
            ordered_rows, group_starts = [], set()
            for name, entries in groups:
                if name is not None:
                    group_starts.add(len(ordered_rows))
                    left.addWidget(gantt_assignee_heading(name))
                for task, start, end, _, _ in entries:
                    period = UotGanttGrid.interval_text(start, end)
                    left.addWidget(UotTimelineTask(task, period, self.opened, show_assignee))
                ordered_rows.extend(entries)
            sheet.addLayout(left, 1, 0, Qt.AlignTop)
            right = QScrollArea()
            right.setWidgetResizable(True)
            right.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            right.setAccessibleName('Шкала сроков, горизонтальная прокрутка')
            self.grid = UotGanttGrid(ordered_rows, self.first, self.days, self.today, self.opened, group_starts)
            right.setWidget(self.grid)
            scrollbar = right.style().pixelMetric(QStyle.PM_ScrollBarExtent)
            right.setFixedHeight(self.grid.height() + scrollbar + 2 * right.frameWidth())
            sheet.addWidget(right, 0, 1, 2, 1)
            sheet.setColumnStretch(1, 1)
            layout.addLayout(sheet)
        else:
            layout.addWidget(ti_text('В этом периоде нет запланированных задач.', 'Muted'))
        if outside:
            layout.addWidget(ti_text(f'Задач за пределами периода: {outside}', 'Muted'))
        if unscheduled:
            panel = ti_panel(layout, '')
            panel.takeAt(0).widget().deleteLater()
            toggle = QPushButton(f'Без периода · {len(unscheduled)}')
            toggle.setProperty('variant', 'settings')
            toggle.setCheckable(True)
            toggle.setChecked(self.show_unscheduled)
            panel.addWidget(toggle)
            if show_assignee:
                self.unscheduled = QWidget()
                groups_layout = QVBoxLayout(self.unscheduled)
                groups_layout.setContentsMargins(0, 0, 0, 0)
                for name, entries in gantt_assignee_groups(unscheduled, lambda task: task):
                    groups_layout.addWidget(gantt_assignee_heading(name))
                    groups_layout.addWidget(self.unscheduled_cards(entries, project, show_assignee=True))
            else:
                self.unscheduled = self.unscheduled_cards(unscheduled, project)
            panel.addWidget(self.unscheduled)
            self.unscheduled.setVisible(self.show_unscheduled)
            toggle.toggled.connect(self.unscheduled.setVisible)
            toggle.toggled.connect(lambda expanded: setattr(self, 'show_unscheduled', expanded))
        layout.addStretch()
        y = self.scroll.verticalScrollBar().value()
        self.scroll.setWidget(content)
        self.scroll.verticalScrollBar().setValue(y)

    def unscheduled_cards(self, tasks, project, *, show_assignee=False):
        cards = UotUnscheduled()
        for task in tasks:
            item = QListWidgetItem()
            item.setSizeHint(QSize(272, 106))
            set_card_data(item, UotBoard.card_data(task, project, show_assignee), 0)
            cards.addItem(item)
        cards.itemClicked.connect(lambda item: self.opened.emit(item.data(Qt.UserRole)['id']))
        cards.itemActivated.connect(lambda item: self.opened.emit(item.data(Qt.UserRole)['id']))
        return cards


DESCRIPTION_SECTIONS = (
    ('Цель', r'цель|зачем|goal|objective'),
    ('Контекст', r'контекст|предпосылки|причина|context|background'),
    ('Шаги', r'шаги|что сделать|план работ|steps|actions'),
    ('Ожидаемый результат', r'ожидаемый результат|результат|что сдать|expected result|deliverable'),
    ('Критерии приёмки', r'критерии при[её]мки|условия готовности|acceptance criteria|definition of done'),
    ('Материалы', r'материалы|ссылки|вложения|references|attachments'),
)


def description_sections(text):
    sections = {}
    current = None
    for line in text.splitlines():
        caption, _, value = re.sub(r'^\s*(?:#{1,6}|h[1-6]\.)\s+', '', line).partition(':')
        caption = caption.strip(' *').strip()
        section = next((name for name, pattern in DESCRIPTION_SECTIONS if re.fullmatch(pattern, caption, re.I)), None)
        if section:
            current = sections.setdefault(section, [])
            if value.strip():
                current.append(value.strip())
        elif current is not None:
            current.append(line)
    return [(label, body) for label, _ in DESCRIPTION_SECTIONS
            if (body := '\n'.join(sections.get(label, ())).strip())]


class UotTaskDialog(QDialog):
    def __init__(self, task, timezone, open_source, parent=None):
        super().__init__(parent)
        self.issue_id = task['id']
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(f'Задача УОТ #{task["id"]}')
        self.resize(930, 650)
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)
        root.addWidget(ti_text('Личное / УОТ', 'Muted'))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        canvas = QWidget()
        canvas.setAttribute(Qt.WA_StyledBackground)
        canvas.setProperty('tiPage', True)
        scroll.setWidget(canvas)
        root.addWidget(scroll, 1)
        body = QVBoxLayout(canvas)
        body.setContentsMargins(12, 12, 12, 12)
        body.setSpacing(12)

        identity = QWidget()
        identity.setObjectName('TiIdentity')
        identity.setAttribute(Qt.WA_StyledBackground)
        intro = QVBoxLayout(identity)
        intro.setContentsMargins(14, 10, 14, 12)
        badges = QHBoxLayout()
        badges.addWidget(ti_text(f'Redmine · #{task["id"]}', 'TiReference'))
        badges.addWidget(ti_text(uot_kind(task), 'FactChip'))
        badges.addWidget(ti_text(task['status'] or 'Без статуса', 'FactChip'))
        overdue = uot_overdue(task, dt.date.today())
        if overdue:
            badge = ti_text('Просрочено', 'FactChip')
            badge.setProperty('tone', 'red')
            badges.addWidget(badge)
        badges.addStretch(1)
        intro.addLayout(badges)
        heading = ti_text(task['title'], 'Heading')
        heading.setTextInteractionFlags(Qt.TextSelectableByMouse)
        intro.addWidget(heading)
        intro.addWidget(ti_text(' · '.join(filter(None, (task['project'], task['assignee']))), 'Muted'))
        body.addWidget(identity)

        self.columns = QBoxLayout(QBoxLayout.LeftToRight)
        self.columns.setSpacing(12)
        body.addLayout(self.columns, 1)
        main, facts = QVBoxLayout(), QVBoxLayout()
        main.setAlignment(Qt.AlignTop)
        facts.setAlignment(Qt.AlignTop)
        self.columns.addLayout(main, 2)
        self.columns.addLayout(facts, 1)

        description = task.get('description') or ''
        panel = ti_panel(main, 'Описание задачи')
        editor = QPlainTextEdit(description)
        editor.setObjectName('UotDescription')
        editor.setReadOnly(True)
        editor.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        editor.setTabChangesFocus(True)
        editor.setAccessibleName('Описание')
        editor.setPlaceholderText('В Redmine нет описания.')
        editor.setFixedHeight(min(310, max(110, (editor.blockCount() + 2) * editor.fontMetrics().lineSpacing())))
        sections = description_sections(description)
        if sections:
            for label, value in sections:
                panel.addWidget(ti_text(label, 'SectionTitle'))
                text = ti_text(value)
                text.setTextInteractionFlags(Qt.TextSelectableByMouse)
                panel.addWidget(text)
            self.add_disclosure(panel, 'Исходный текст Redmine', editor)
        else:
            panel.addWidget(editor)

        guide = ti_text('Цель, контекст, шаги, ожидаемый результат, критерии приёмки и материалы.')
        self.add_disclosure(ti_panel(main, 'Оформление поручения'), 'Как оформить описание', guide)

        panel = ti_panel(facts, 'Сроки и ответственные')
        progress = task.get('progress')
        fields = [('Исполнитель', task['assignee']), ('Приоритет', task.get('priority')),
                  ('Начало', date_text(task.get('start_date'))), ('Срок', date_text(task.get('due_date'))),
                  ('Готовность', f'{progress}%' if progress is not None else '—')]
        for name, value in fields:
            panel.addWidget(ti_text(name, 'Muted'))
            field = ti_text(value or '—', 'fieldLabel')
            if name == 'Срок' and overdue:
                field.setObjectName('FactChip')
                field.setProperty('tone', 'red')
            field.setTextInteractionFlags(Qt.TextSelectableByMouse)
            panel.addWidget(field)
        if open_source:
            source = QPushButton('Открыть в Redmine')
            source.setAutoDefault(False)
            source.clicked.connect(open_source)
            panel.addWidget(source, 0, Qt.AlignLeft)

        metadata = [('Тип задачи', task.get('tracker')), ('Автор', task.get('author'))]
        metadata.extend((label, date_text(task[key], True, timezone)) for label, key in
                        (('Создано', 'created_at'), ('Изменено', 'updated_at'), ('Закрыто', 'closed_at')) if task.get(key))
        if entries := [f'{label} · {value}' for label, value in metadata if value]:
            self.add_disclosure(panel, 'Дополнительные сведения', ti_text('\n'.join(entries), 'Muted'))

        actions = QHBoxLayout()
        root.addLayout(actions)
        feedback = ti_text('', 'Muted')
        actions.addWidget(feedback, 1)
        copy = QPushButton('Копировать описание')
        copy.setEnabled(bool(description))
        copy.setAutoDefault(False)

        def copy_description():
            QApplication.clipboard().setText(description)
            feedback.setText('Описание скопировано')

        copy.clicked.connect(copy_description)
        actions.addWidget(copy)
        close = QPushButton('Закрыть')
        close.clicked.connect(self.close)
        actions.addWidget(close)
        close.setFocus()

    @staticmethod
    def add_disclosure(panel, title, content):
        toggle = QPushButton(title)
        toggle.setProperty('variant', 'settings')
        toggle.setCheckable(True)
        toggle.setAutoDefault(False)
        content.hide()
        toggle.toggled.connect(content.setVisible)
        panel.addWidget(toggle)
        panel.addWidget(content)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        direction = QBoxLayout.LeftToRight if event.size().width() >= 700 else QBoxLayout.TopToBottom
        if self.columns.direction() != direction:
            self.columns.setDirection(direction)
