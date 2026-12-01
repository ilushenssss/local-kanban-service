"""Read-only views for the current user's imported UOT issues."""
import datetime as dt
import re

from PyQt5.QtCore import QDate, QPointF, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFontMetrics, QTextLayout, QTextOption
from PyQt5.QtWidgets import (QApplication, QBoxLayout, QDialog, QHBoxLayout, QHeaderView, QListWidgetItem, QPlainTextEdit,
                             QPushButton, QScrollArea, QVBoxLayout, QWidget)

from .board_views import ProjectList, Timeline
from .cards import set_card_data
from .identification import ProjectCardDelegate, project_card_column
from .presentation import date_text
from .redmine import column_name, status_key
from .theme import STAGE_COLORS, STICKERS, TOKENS
from .ti_details import ti_panel, ti_text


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
        return QSize(0, 42 + 2 * body + 2 * title)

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
        line(task.get('board_name') or 'УОТ', x, y, width - span - 4, TOKENS['secondary'])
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

    def set_tasks(self, tasks, mapping, project=''):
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
            rows = [self.card_data(task, project) for task in groups[key][1]]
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
    def card_data(task, project):
        due = QDate.fromString(task['due_date'], Qt.ISODate).toString(Qt.ISODate)
        start = QDate.fromString(task.get('start_date') or '', Qt.ISODate).toString(Qt.ISODate)
        return dict(task, number=task['id'], start_date=start, due_date=due, assignee_names=[task['assignee']],
                    board_name=project, kind=uot_kind(task),
                    priority=task.get('priority', ''), completed_at=task.get('closed_at'), labels=[], read_only=True)

    def open_item(self, item):
        self.opened.emit(item.data(Qt.UserRole)['id'])


def timeline_ticks(first, last, width):
    days = (last - first).days + 1
    slots = max(1, int(width // 72))
    step = (days + slots - 1) // slots
    for day in range(0, days, step):
        yield first + dt.timedelta(days=day), width * day / days


class UotTimelineHeader(QHeaderView):
    def __init__(self, parent):
        super().__init__(Qt.Horizontal, parent)
        self.period = None

    def paintSection(self, painter, rect, index):
        painter.save()
        super().paintSection(painter, rect, index)
        painter.restore()
        if index != 3 or not self.period:
            return
        width = rect.width() - 16
        painter.save()
        painter.setPen(QColor(TOKENS['secondary']))
        if rect.width() < 65:
            painter.drawText(rect, Qt.AlignCenter, 'Период')
            painter.restore()
            return
        for date, offset in timeline_ticks(*self.period, width):
            left = rect.left() + 8 + int(offset)
            label = f'{date:%d.%m.%Y}' if offset == 0 and width >= 100 else f'{date:%d.%m}'
            if left + painter.fontMetrics().horizontalAdvance(label) + 2 <= rect.right():
                painter.drawText(QRect(left + 2, rect.top(), rect.right() - left, rect.height()),
                                 Qt.AlignLeft | Qt.AlignVCenter, label)
        painter.restore()


class UotTimelineBar(Timeline):
    def paint_track(self, painter, option, box, first, last):
        painter.setPen(QColor(TOKENS['border']))
        for _, offset in timeline_ticks(first, last, box.width()):
            x = box.x() + offset
            painter.drawLine(QPointF(x, option.rect.top()), QPointF(x, option.rect.bottom()))
        today = dt.date.today()
        if first <= today <= last:
            x = box.x() + box.width() * (today - first).days / ((last - first).days + 1)
            painter.setPen(QColor(TOKENS['accent']))
            painter.drawLine(QPointF(x, option.rect.top()), QPointF(x, option.rect.bottom()))


class UotTimeline(ProjectList):
    def __init__(self):
        super().__init__(('Задача', 'Начало', 'Срок', 'Период'), main_column=3)
        self.setAccessibleName('Диаграмма Ганта УОТ')
        self.setHorizontalHeader(UotTimelineHeader(self))
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.Interactive)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        self.setColumnWidth(0, 240)
        self.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.verticalHeader().setDefaultSectionSize(42)
        self.setItemDelegateForColumn(3, UotTimelineBar(self))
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
            self.horizontalHeader().period = None
            heading.setText('Период')
            heading.setToolTip('')
            self.horizontalHeader().viewport().update()
            return
        first = min(start for start, _, _ in self.ranges.values())
        last = max(end for _, end, _ in self.ranges.values())
        self.horizontalHeader().period = first, last
        heading.setText('')
        heading.setToolTip(f'{first:%d.%m.%Y} — {last:%d.%m.%Y}')
        self.horizontalHeader().viewport().update()
        for row, (issue_id, (_, start_text, end_text, _)) in enumerate(self.entries):
            if issue_id in self.ranges:
                start, end, done = self.ranges[issue_id]
                item = self.item(row, 3)
                item.setData(Qt.UserRole, {'completed_at': done})
                item.setData(Qt.UserRole + 1, (start, end, first, last))
                item.setToolTip(f'Начало: {start_text} · Срок: {end_text}')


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
