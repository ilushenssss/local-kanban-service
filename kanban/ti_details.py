from collections import Counter, defaultdict
from functools import partial
import uuid

from PyQt5.QtCore import QEvent, QRectF, QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QStandardItem, QStandardItemModel, QTextTable
from PyQt5.QtWidgets import (QBoxLayout, QComboBox, QHeaderView, QLabel, QPushButton, QScrollArea, QTableWidget,
                             QTableWidgetItem, QTextBrowser, QVBoxLayout, QWidget)

from . import installation, redmine
from .avatars import avatar_resources
from .messenger import message_context_menu, show_message_readers
from .people import open_employee_profile
from .presentation import comments_html, date_text
from .store import AccessDenied
from .theme import TOKENS
from .widgets import FitComboBox, MessageEdit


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


class KrisPlanAssignee(FitComboBox):
    def wheelEvent(self, event):
        event.ignore()


class KrisPlanTable(QTableWidget):
    assignments_changed = pyqtSignal()

    def __init__(self, points, assignees, people):
        super().__init__(0, 3)
        self.setObjectName('KrisPlanTable')
        self.setAccessibleName('План подзадач КРИС_ТИ')
        self.setHorizontalHeaderLabels(['Пункт изменения', 'Задача', 'Исполнитель'])
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(38)
        self.setEditTriggers(self.NoEditTriggers)
        self.setSelectionBehavior(self.SelectRows)
        self.setSelectionMode(self.SingleSelection)
        self.setWordWrap(True)
        self.setAlternatingRowColors(True)
        self.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.setColumnWidth(2, 240)

        model = self.assignee_model = QStandardItemModel(self)
        model.appendRow(QStandardItem('Исполнитель не задан'))
        names, logins, configured = defaultdict(set), {}, {}
        name_counts = Counter(redmine.status_key(person['display_name']) for person in people)
        for person in people:
            name, login = person['display_name'], person['login']
            index = model.rowCount()
            names[redmine.status_key(name)].add(index)
            if key := redmine.uot_name_key(name):
                names[key].add(index)
            logins[redmine.status_key(login)] = index
            caption = f'{name} ({login})' if name_counts[redmine.status_key(name)] > 1 else name
            item = QStandardItem(caption)
            item.setData(person.get('id'), Qt.UserRole)
            item.setData((name, login), Qt.UserRole + 1)
            model.appendRow(item)

        def find_assignee(name):
            key = redmine.status_key(name)
            if key in logins:
                return logins[key]
            matches = names.get(key) or names.get(redmine.uot_name_key(name))
            if matches and len(matches) == 1:
                return next(iter(matches))
            if key not in configured:
                configured[key] = model.rowCount()
                item = QStandardItem(f'{name} (из словаря)')
                item.setData((name, name), Qt.UserRole + 1)
                model.appendRow(item)
            return configured[key]

        self.assignee_indexes = {}
        for component, values in assignees.items():
            for kind, person in zip(installation.KRIS_COMPONENT_TASKS[component], values):
                if person:
                    self.assignee_indexes[self.assignment_key(component, kind)] = find_assignee(person)
        self.points = {number: dict(text=point['text'], component=point['component'],
                                   kinds=list(installation.KRIS_COMPONENT_TASKS[point['component']]), manual=False)
                       for number, point in enumerate(points, 1)}
        self.next_point = len(self.points) + 1
        self.render_points()

    @staticmethod
    def assignment_key(component, kind):
        return component, None if component == 'СОК' else kind

    def render_points(self):
        self.clearSpans()
        self.setRowCount(0)
        self.setRowCount(sum(len(point['kinds']) for point in self.points.values()))
        self.assignments = defaultdict(list)
        self.plan = []
        row = 0
        for number, point in self.points.items():
            component = point['component']
            kinds = point['kinds']
            if len(kinds) > 1:
                self.setSpan(row, 0, len(kinds), 1)
            prefix = '' if component == 'Приложение' else f'{component} · '
            caption = f'п.{number} · {prefix}{point["text"]}'
            item = QTableWidgetItem(caption)
            item.setToolTip(caption)
            self.setItem(row, 0, item)
            for kind in kinds:
                self.setItem(row, 1, QTableWidgetItem(kind))
                combo = KrisPlanAssignee()
                combo.setObjectName('KrisPlanAssignee')
                combo.setAccessibleName(f'{kind} · {point["text"]}')
                combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                combo.setModel(self.assignee_model)
                key = self.assignment_key(component, kind)
                combo.setCurrentIndex(self.assignee_indexes.get(key, 0))
                self.assignments[key].append(combo)
                combo.currentIndexChanged[int].connect(partial(self.set_assignment, key))
                self.setCellWidget(row, 2, combo)
                self.plan.append((number, component, kind, combo))
                row += 1
        self.update_duplicates()

    def add_point(self, text, *, component='Приложение'):
        self.points[self.next_point] = dict(text=text, component=component,
                                           kinds=list(installation.KRIS_COMPONENT_TASKS[component]), manual=True)
        self.next_point += 1
        first_row = self.rowCount()
        self.render_points()
        self.setCurrentCell(first_row, 1)
        self.scrollToItem(self.item(first_row, 1))
        self.assignments_changed.emit()

    def remove_selected(self, *, entire_point=False):
        row = self.currentRow()
        if row < 0:
            return
        number, _, kind, _ = self.plan[row]
        kinds = self.points[number]['kinds']
        if entire_point or len(kinds) == 1:
            del self.points[number]
        else:
            kinds.remove(kind)
        self.render_points()
        if self.rowCount():
            self.setCurrentCell(min(row, self.rowCount() - 1), 1)
        self.assignments_changed.emit()

    def selected_plan(self):
        rows = []
        for point, component, tracker, combo in self.plan:
            selected = combo.currentData(Qt.UserRole + 1)
            if selected is None:
                return []
            name, login = selected
            row = dict(point=point, component=component, tracker=tracker, name=name, login=login,
                       employee_id=combo.currentData())
            if self.points[point]['manual']:
                row['description'] = self.points[point]['text']
            rows.append(row)
        return rows

    def set_assignment(self, key, index):
        self.assignee_indexes[key] = index
        for combo in self.assignments[key]:
            with QSignalBlocker(combo):
                combo.setCurrentIndex(index)
        self.update_duplicates()
        self.assignments_changed.emit()

    def update_duplicates(self):
        groups = {(combos[0].currentIndex(), (component, None if component == 'БД ПИВ' else kind))
                  for (component, kind), combos in self.assignments.items()}
        counts = Counter(index for index, _ in groups)
        for combos in self.assignments.values():
            index = combos[0].currentIndex()
            duplicate = index > 0 and counts[index] > 1
            description = 'Сотрудник выбран для нескольких назначений' if duplicate else ''
            for combo in combos:
                if combo.property('duplicate') != duplicate:
                    combo.setProperty('duplicate', duplicate)
                    combo.setAccessibleDescription(description)
                    combo.setToolTip(description)
                    combo.style().unpolish(combo)
                    combo.style().polish(combo)


def kris_plan_text(plan):
    project = plan['project_name'] or f'#{plan["project_id"]}'
    lines = [f'Проект Redmine: {project}', f'Версия: {plan["version_name"]} (#{plan["version_id"]})', '']
    if plan['root_id']:
        lines.append(f'Родительская задача уже существует: #{plan["root_id"]} · {plan["root_subject"]}')
    else:
        assigned = plan['parent']['assigned_to_id']
        lines.extend([f'Создать родительскую задачу: {plan["root_subject"]}',
                      f'Трекер КРИС_ТИ · Исполнитель: текущий пользователь Redmine (#{assigned})'])
    lines.append('')
    for task in plan['tasks']:
        payload = task['payload']
        state = f'Уже существует #{task["existing_id"]}' if task['existing_id'] else 'Создать'
        assignee = f'{task["assignee"]} (#{payload["assigned_to_id"]})'
        lines.extend([f'{state} · {payload["subject"]}', f'{task["tracker"]} · Исполнитель: {assignee}'])
        if status := task.get('status_name'):
            lines.append(f'Статус: {status}')
        if description := payload.get('description'):
            lines.append(description)
        lines.append('')
    return '\n'.join(lines).rstrip()


def ti_page(tabs, title, content):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    content.setProperty('tiPage', True)
    content.setAttribute(Qt.WA_StyledBackground)
    scroll.setWidget(content)
    tabs.addTab(scroll, title)
    return scroll


class TiDiscussion(QWidget):
    def __init__(self, window, board_id, issue_id, *, comment_id=None):
        super().__init__()
        self.window, self.store = window, window.store
        self.thread = board_id, issue_id
        self.active = True
        self.loading = self.sending = self.ready = False
        self.messages, self.avatars = [], {}
        self.message_frames, self.message_tables = [], {}
        self.comment_id = comment_id
        self.reading = False
        self.retry = None

        layout = QVBoxLayout(self)
        self.timeline = QTextBrowser()
        self.timeline.setObjectName('ChatTimeline')
        self.timeline.setAccessibleName('Сообщения по ТИ')
        self.timeline.setOpenLinks(False)
        self.timeline.setOpenExternalLinks(False)
        self.timeline.anchorClicked.connect(self.open_profile)
        self.timeline.setContextMenuPolicy(Qt.CustomContextMenu)
        self.timeline.customContextMenuRequested.connect(
            lambda position: message_context_menu(self.timeline, position, self.message_tables, self.show_readers))
        layout.addWidget(self.timeline, 1)
        self.editor = MessageEdit()
        self.editor.setAccessibleName('Сообщение по ТИ')
        self.editor.setPlaceholderText('Написать сообщение…')
        self.editor.setMaximumHeight(88)
        layout.addWidget(self.editor)
        self.status = ti_text('Загрузка обсуждения…', 'Muted')
        layout.addWidget(self.status)
        self.send_button = QPushButton('Отправить сообщение')
        self.send_button.setObjectName('primary')
        self.send_button.setAutoDefault(False)
        self.send_button.clicked.connect(self.send)
        self.editor.sendRequested.connect(self.send_button.click)
        layout.addWidget(self.send_button)
        self.editor.textChanged.connect(self.update_controls)
        self.update_controls()
        self.read_timer = QTimer(self)
        self.read_timer.setSingleShot(True)
        self.read_timer.timeout.connect(self.mark_visible_read)
        self.timeline.verticalScrollBar().valueChanged.connect(lambda _: self.read_timer.start(0))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(5000)

    def showEvent(self, event):
        super().showEvent(event)
        self.timeline.window().installEventFilter(self)
        self.poll()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.WindowActivate:
            self.read_timer.start(0)
        return super().eventFilter(watched, event)

    def stop(self):
        self.active = False
        self.timer.stop()
        self.read_timer.stop()

    def work(self, fn, done):
        def finish(result, error):
            if self.active and self.window.store is self.store and not self.window.access_restricted:
                done(result, error)
        self.window.work(fn, finish)

    def open_profile(self, url):
        open_employee_profile(url, self, self.store, self.work, self.status, self.window.open_private_chat)

    def update_controls(self):
        enabled = self.ready and not self.sending
        self.editor.setReadOnly(not enabled)
        self.send_button.setEnabled(enabled and bool(self.editor.toPlainText().strip()))

    def show_error(self, error):
        if isinstance(error, AccessDenied):
            self.ready = False
            self.messages.clear()
            self.avatars.clear()
            self.message_frames.clear()
            self.message_tables.clear()
            self.timeline.clear()
            self.editor.set_mention_users([])
        self.status.setText(str(error) or 'Обсуждение временно недоступно.')
        self.update_controls()

    def poll(self):
        if not self.active or not self.isVisible() or self.loading or self.sending:
            return
        self.loading = True
        after = self.messages[-1]['id'] if self.messages else 0

        def done(result, error):
            self.loading = False
            if error:
                self.show_error(error)
                return
            entries, avatars, users = result
            self.editor.set_mention_users(users)
            if entries or not self.ready:
                self.messages.extend(entries)
                self.avatars.update(avatars)
                bar = self.timeline.verticalScrollBar()
                position, at_end = bar.value(), bar.value() >= bar.maximum() - 4
                sources = avatar_resources(self.timeline.document(), self.avatars)
                self.timeline.setHtml(comments_html(self.messages, self.store.login, timezone=self.window.timezone,
                                                    avatar_sources=sources))
                frames = (frame for frame in self.timeline.document().rootFrame().childFrames()
                          if isinstance(frame, QTextTable))
                self.message_frames = list(zip(frames, self.messages))
                self.message_tables = {frame.firstPosition(): entry['id'] for frame, entry in self.message_frames}
                if self.comment_id is not None:
                    layout = self.timeline.document().documentLayout()
                    target = next((frame for frame, entry in self.message_frames if entry['id'] == self.comment_id), None)
                    if target is not None:
                        position = int(layout.frameBoundingRect(target).top())
                        at_end = False
                    self.comment_id = None
                bar.setValue(bar.maximum() if at_end else position)
            self.ready = True
            if not self.retry:
                self.status.clear()
            self.update_controls()
            self.read_timer.start(0)

        self.work(lambda: self.store.ti_discussion(*self.thread, after=after, include_mentions=True), done)

    def mark_visible_read(self):
        dialog = self.timeline.window()
        if (not self.active or not self.ready or self.reading or not self.isVisible()
                or not dialog.isActiveWindow() or dialog.isMinimized()):
            return
        top = self.timeline.verticalScrollBar().value()
        bottom = top + self.timeline.viewport().height()
        layout = self.timeline.document().documentLayout()
        visible = []
        for frame, entry in self.message_frames:
            if entry['seen'] or entry['login'] == self.store.login:
                continue
            bounds = layout.frameBoundingRect(frame)
            if bounds.top() >= bottom:
                break
            overlap = min(bottom, bounds.bottom()) - max(top, bounds.top())
            if bounds.height() > 0 and overlap >= min(32, bounds.height()):
                visible.append(entry)
        if not visible:
            return
        self.reading = True
        ids = [entry['id'] for entry in visible]

        def done(_result, error):
            self.reading = False
            if isinstance(error, AccessDenied):
                self.show_error(error)
            elif not error:
                for entry in visible:
                    entry['seen'] = True
                self.window.notifications.refresh_after_read()
                self.read_timer.start(0)

        self.work(lambda: self.store.mark_ti_comments_read(*self.thread, ids), done)

    def show_readers(self, comment_id):
        def done(names, error):
            if not self.isVisible():
                return
            if error:
                self.show_error(error)
            else:
                show_message_readers(self, names)

        self.work(lambda: self.store.ti_comment_readers(*self.thread, comment_id), done)

    def send(self):
        text = self.editor.toPlainText().strip()
        if not self.active or not self.ready or self.sending or not text:
            return
        if self.retry is None or self.retry[1] != text:
            self.retry = uuid.uuid4().hex, text
        request_id, text = self.retry
        self.sending = True
        self.status.setText('Отправка…')
        self.update_controls()

        def done(_result, error):
            self.sending = False
            if error:
                self.show_error(error)
                return
            self.retry = None
            self.editor.clear()
            self.status.clear()
            self.update_controls()
            self.poll()

        self.work(lambda: self.store.add_ti_comment(*self.thread, text, request_id), done)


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
