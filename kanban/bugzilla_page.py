import json
from datetime import datetime
from html import escape

from PyQt5.QtCore import QDate, QPointF, QRect, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFontMetrics, QKeySequence, QTextLayout, QTextOption
from PyQt5.QtWidgets import (QBoxLayout, QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                             QListWidget, QListWidgetItem, QMenu, QPlainTextEdit, QPushButton,
                             QScrollArea, QShortcut, QTextBrowser, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)
from .bugzilla import DEADLINE_FIELD, assignee_initials, deadline_value, is_assigned_to, is_closed, xml_value_to_json
from .board_views import ProjectList, display_switch, update_filter_choices
from .identification import ProjectCardDelegate, project_card_column
from .presentation import date_text
from .theme import STICKERS, TOKENS, symbol_icon
from .widgets import DateField, FitComboBox


def field_text(value):
    if value is None or value == '':
        return '—'
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=xml_value_to_json)


def action_category(value):
    values = value if isinstance(value, list) else [value]
    return ' · '.join(dict.fromkeys(' '.join(item.split()) for item in values
                                    if isinstance(item, str) and item.strip())) or 'Без действия'


class BugzillaGrid(QListWidget):
    comment_requested = pyqtSignal(str)
    card_height = 114
    gap = 8

    def __init__(self):
        super().__init__()
        self.setViewMode(QListWidget.IconMode)
        self.setFlow(QListWidget.LeftToRight)
        self.setWrapping(True)
        self.setMovement(QListWidget.Static)
        self.setLayoutMode(QListWidget.Batched)
        self.setBatchSize(64)

    def resizeEvent(self, event):
        width = self.maximumViewportSize().width() - self.verticalScrollBar().sizeHint().width() - self.gap
        columns = 2 if width >= 400 else 1
        self.setGridSize(QSize(max(1, width // columns), self.card_height + self.gap))
        super().resizeEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Enter, Qt.Key_Return) and self.currentItem():
            if event.modifiers() == Qt.ControlModifier:
                self.comment_requested.emit(self.currentItem().data(Qt.UserRole)[0])
            else:
                self.itemClicked.emit(self.currentItem())
            event.accept()
            return
        super().keyPressEvent(event)


class BugzillaCard(ProjectCardDelegate):
    def sizeHint(self, option, index):
        if not index.data(Qt.UserRole):
            return super().sizeHint(option, index)
        grid = self.parent()
        if isinstance(grid, QTreeWidget):
            return QSize(0, BugzillaGrid.card_height)
        return QSize(max(1, grid.gridSize().width() - grid.gap), grid.card_height)

    def paint(self, painter, option, index):
        card = index.data(Qt.UserRole)
        if not card:
            return super().paint(painter, option, index)
        number, (title, ti, action), linked, initials, limit = card
        painter.save()
        box = self.paint_surface(painter, option, linked, show_stripe=False)
        left, top = box.x() + 8, box.y() + 9
        width = box.width() - 16
        if width < 32:
            painter.restore()
            return

        painter.setFont(self.heading_font(option))
        painter.setPen(QColor(TOKENS['text']))
        metrics = painter.fontMetrics()
        number_width = min(metrics.horizontalAdvance(number) + 3, width * 2 // 5)
        painter.drawText(QRect(left, top, number_width, 18), Qt.AlignTop | Qt.AlignLeft,
                         metrics.elidedText(number, Qt.ElideRight, number_width))

        font = self.body_font(option)
        metrics = QFontMetrics(font)
        date = QDate.fromString(limit, Qt.ISODate)
        date_text = date.toString('dd.MM.yy') if date.isValid() else limit
        max_left_width = width * 2 // 5
        if date.isValid() and metrics.horizontalAdvance(date_text) + 3 > max_left_width:
            date_text = date.toString('dd.MM')
        left_width = max(number_width, min(metrics.horizontalAdvance(date_text) + 3, max_left_width))
        if date_text:
            painter.setFont(font)
            painter.setPen(QColor(TOKENS['secondary']))
            painter.drawText(QRect(left, top + 21, left_width, 18), Qt.AlignVCenter | Qt.AlignLeft,
                             metrics.elidedText(date_text, Qt.ElideRight, left_width))
        painter.setPen(QColor(TOKENS['border']))
        painter.drawLine(left + left_width + 3, top, left + left_width + 3, box.bottom() - 8)
        painter.setPen(QColor(TOKENS['text']))
        title_x = left + left_width + 8
        title_width = width - left_width - 8
        layout = QTextLayout(title, font)
        wrap = QTextOption()
        wrap.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(wrap)
        layout.beginLayout()
        offset = 0
        y = top
        for _ in range(1):
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(title_width)
            line.setPosition(QPointF(0, y - top))
            offset = line.textStart() + line.textLength()
            y += metrics.lineSpacing()
        layout.endLayout()
        layout.draw(painter, QPointF(title_x, top))
        painter.setFont(font)
        painter.drawText(QRect(title_x, y, title_width, metrics.height()), Qt.AlignTop | Qt.AlignLeft,
                         metrics.elidedText(title[offset:], Qt.ElideRight, title_width))

        badges_width = title_width
        if initials:
            size = min(width // 3, max(22, metrics.horizontalAdvance(initials) + 8))
            rect = QRect(left + width - size, box.bottom() - 23, size, 19)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(TOKENS['selection']))
            painter.drawRoundedRect(rect, 9, 9)
            painter.setPen(QColor(TOKENS['selected_text']))
            painter.drawText(rect, Qt.AlignCenter, metrics.elidedText(initials, Qt.ElideRight, size))
            badges_width -= size + 5
        ti_colors = (TOKENS['selected_text'], TOKENS['selection']) if linked else STICKERS[0] if ti != '—' else (
            TOKENS['muted'], TOKENS['properties'])
        for value, badge_y, available, (foreground, background), border in (
            (ti, top+metrics.lineSpacing()*2+5, title_width, ti_colors, None),
            (action, box.bottom()-23, badges_width, (TOKENS['secondary'], TOKENS['properties']), TOKENS['field_border']),
        ):
            span = max(0, min(available, metrics.horizontalAdvance(value) + 12))
            rect = QRect(title_x, badge_y, span, 19)
            self.paint_badge_background(painter, rect, background, border)
            painter.setPen(QColor(foreground))
            painter.drawText(rect, Qt.AlignCenter, metrics.elidedText(value, Qt.ElideRight, max(0, span - 10)))
        painter.restore()


class BugzillaGroups(QTreeWidget):
    card_requested = pyqtSignal(str)
    comment_requested = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setColumnCount(1)
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setIndentation(0)
        self.setItemsExpandable(False)
        self.itemClicked.connect(self.open_item)

    def open_item(self, item):
        card = item.data(0, Qt.UserRole)
        if card:
            self.card_requested.emit(card[0])

    def keyPressEvent(self, event):
        item = self.currentItem()
        card = item.data(0, Qt.UserRole) if item else None
        if card and event.key() in (Qt.Key_Enter, Qt.Key_Return):
            signal = self.comment_requested if event.modifiers() == Qt.ControlModifier else self.card_requested
            signal.emit(card[0])
            event.accept()
            return
        super().keyPressEvent(event)


class BugzillaPage(QWidget):
    def __init__(self, refresh, open_bug, open_in_browser, comment_bug, can_comment):
        super().__init__()
        self.open_bug, self.comment_bug, self.can_comment = open_bug, comment_bug, can_comment
        self.open_in_browser = open_in_browser
        self.snapshot = None
        self.linked = frozenset()
        self.login = ''
        self.query = ''
        self.filter_values = ()
        self.loading = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 12)
        actions = QHBoxLayout()
        self.refresh_button = QPushButton(symbol_icon('refresh'), '')
        self.refresh_button.setProperty('symbol', 'refresh')
        self.refresh_button.setToolTip('Выгрузить баги из Bugzilla по фильтрам')
        self.refresh_button.setAccessibleName(self.refresh_button.toolTip())
        self.refresh_button.setCursor(Qt.PointingHandCursor)
        self.refresh_button.clicked.connect(refresh)
        self.assignee_filter = FitComboBox()
        self.assignee_filter.setAccessibleName('Фильтр багов по исполнителю')
        self.assignee_filter.setMaximumWidth(180)
        actions.addWidget(self.assignee_filter)
        self.action_filter = FitComboBox()
        self.action_filter.setAccessibleName('Фильтр багов по дальнейшему действию')
        self.action_filter.setMaximumWidth(180)
        actions.addWidget(self.action_filter)
        actions.addStretch()
        layout.addLayout(actions)
        self.progress = QLabel('Запрос к Bugzilla…')
        self.progress.setObjectName('Muted')
        self.progress.hide()
        layout.addWidget(self.progress)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        canvas = QWidget()
        canvas.setObjectName('BoardCanvas')
        columns = QHBoxLayout(canvas)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(12)
        self.columns = []
        for index, title in enumerate(('Не привязаны', 'Привязаны')):
            panel, cards = project_card_column(title, BugzillaCard, minimum_width=180, list_type=BugzillaGrid, tone=index)
            cards.setSpacing(0)
            cards.itemClicked.connect(lambda item: self.open_bug(item.data(Qt.UserRole)[0]))
            cards.comment_requested.connect(self.comment_bug)
            cards.setContextMenuPolicy(Qt.CustomContextMenu)
            cards.customContextMenuRequested.connect(lambda point, cards=cards: self.bug_menu(cards, point))
            columns.addWidget(panel, 1)
            self.columns.append(cards)
        panel, self.mine = project_card_column('Мои баги', BugzillaCard, minimum_width=180, list_type=BugzillaGroups, tone=4)
        self.mine.setObjectName('BugzillaGroups')
        self.mine.card_requested.connect(self.open_bug)
        self.mine.comment_requested.connect(self.comment_bug)
        self.mine.setContextMenuPolicy(Qt.CustomContextMenu)
        self.mine.customContextMenuRequested.connect(lambda point: self.bug_menu(self.mine, point))
        columns.addWidget(panel, 1)
        self.scroll.setWidget(canvas)
        self.listing = ProjectList(('Номер', 'Срок', 'Баг', 'Дальнейшее действие', 'Исполнитель'), main_column=2)
        self.listing.opened.connect(self.open_bug)
        self.views = display_switch(actions, self.scroll, self.listing, layout)
        for combo in (self.assignee_filter, self.action_filter):
            combo.currentIndexChanged.connect(
                lambda: self.show_cards(self.snapshot, self.linked, self.login, query=self.query))
        self.show_cards(())

    def set_loading(self, loading):
        self.loading = loading
        self.refresh_button.setEnabled(not loading)
        if loading:
            self.progress.setText('Запрос к Bugzilla…')
        self.progress.setVisible(loading)

    def set_progress(self, message):
        if self.loading:
            self.progress.setText(message)

    def bug_menu(self, cards, point):
        card = cards.indexAt(point).data(Qt.UserRole)
        if not card:
            return
        number = card[0]
        menu = QMenu(cards)
        menu.addAction('Открыть карточку', lambda: self.open_bug(number))
        menu.addAction('Открыть в Bugzilla', lambda: self.open_in_browser(number))
        if self.can_comment():
            menu.addAction('Написать комментарий…', lambda: self.comment_bug(number))
        menu.exec_(cards.viewport().mapToGlobal(point))

    def show_cards(self, cards, linked=(), login='', *, query=''):
        snapshot = tuple(card for card in cards if not is_closed(card))
        linked = frozenset(linked)
        if snapshot != self.snapshot:
            update_filter_choices(self.assignee_filter, 'Все исполнители', (
                (card.get('assigned_to_name') or card['assigned_to'], card['assigned_to'])
                for card in snapshot if card.get('assigned_to')))
            categories = {action_category(card['cf_event_1']) for card in snapshot}
            update_filter_choices(self.action_filter, 'Все действия', ((label, label) for label in categories))
        assignee_filter, action_filter = self.assignee_filter.currentData(), self.action_filter.currentData()
        if (snapshot == self.snapshot and linked == self.linked and login == self.login and query == self.query
                and (assignee_filter, action_filter) == self.filter_values):
            return
        self.snapshot = snapshot
        self.linked = linked
        self.login = login
        self.query = query
        self.filter_values = assignee_filter, action_filter
        views = [*self.columns, self.mine]
        scroll_positions = [column.verticalScrollBar().value() for column in views]
        for column in views:
            column.clear()
        groups = {}
        listing = []
        query = query.casefold().strip().lstrip('#')
        for bug in snapshot:
            if assignee_filter and bug.get('assigned_to') != assignee_filter:
                continue
            category = action_category(bug['cf_event_1'])
            if action_filter and category != action_filter:
                continue
            if query and not any(query in field_text(value).casefold() for value in
                                 (bug['id'], bug['summary'], bug['cf_cr_num'], bug['cf_event_1'])):
                continue
            is_linked = str(bug['id']).lstrip('0') in linked
            number = str(bug['id'])
            title = ' '.join(field_text(bug['summary']).split())
            if len(title) > 100:
                title = title[:99].rstrip() + '…'
            lines = [title,
                     field_text(bug['cf_cr_num']),
                     field_text(bug['cf_event_1'])]
            limit = bug.get(DEADLINE_FIELD) or ''
            card = (number, lines, is_linked, assignee_initials(bug), limit)
            summary = '\n'.join([number, *lines])
            if limit:
                summary += '\nСрок: ' + limit
            assignee = bug.get('assigned_to_name') or bug.get('assigned_to')
            listing.append((number, (number, limit or '—', field_text(bug['summary']),
                                     field_text(bug['cf_event_1']), assignee or '—')))
            description = f'Исполнитель: {assignee}. ' if assignee else ''
            tooltip = summary + '\n' + description + 'Нажмите, чтобы открыть карточку. Действия доступны в контекстном меню.'
            accessibility = description + 'Enter — открыть карточку. Действия доступны в контекстном меню.'
            if is_assigned_to(bug, login):
                groups.setdefault(category, []).append((card, summary, tooltip, accessibility))
                continue
            item = QListWidgetItem()
            item.setData(Qt.UserRole, card)
            item.setData(Qt.AccessibleTextRole, summary)
            item.setToolTip(tooltip)
            item.setData(Qt.AccessibleDescriptionRole, accessibility)
            self.columns[int(is_linked)].addItem(item)
        for category, cards in sorted(groups.items(), key=lambda pair: (pair[0] == 'Без действия', pair[0].casefold())):
            heading = QTreeWidgetItem(self.mine, [category])
            heading.setFlags(Qt.ItemIsEnabled)
            heading.setSizeHint(0, QSize(0, 30))
            for card, summary, tooltip, accessibility in cards:
                item = QTreeWidgetItem()
                item.setData(0, Qt.UserRole, card)
                item.setData(0, Qt.AccessibleTextRole, summary)
                item.setToolTip(0, tooltip)
                item.setData(0, Qt.AccessibleDescriptionRole, accessibility)
                heading.addChild(item)
            heading.setExpanded(True)
        for column, position in zip(views, scroll_positions):
            column.doItemsLayout()
            column.verticalScrollBar().setValue(position)
        for column in self.columns:
            column.counter.setText(str(column.count()))
        self.mine.counter.setText(str(sum(map(len, groups.values()))))
        self.listing.set_entries(listing)


class BugCommentTimeline(QTextBrowser):
    def loadResource(self, kind, url):
        return None

    def resizeEvent(self, event):
        bar = self.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        super().resizeEvent(event)
        if at_end:
            bar.setValue(bar.maximum())


class TiBugBatchDialog(QDialog):
    def __init__(self, label, parent, *, editable):
        super().__init__(parent)
        self.setWindowTitle(f'Изменить баги · {label}')
        self.resize(620, 510)
        self.pending = False
        self.editable = editable
        self.workflow = {}
        layout = QVBoxLayout(self)
        hint = QLabel('Выбранные изменения будут отправлены во все доступные открытые баги из карточки ТИ.')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.bugs = QListWidget()
        self.bugs.setAccessibleName('Связанные баги')
        self.bugs.setWordWrap(True)
        layout.addWidget(self.bugs, 1)
        form = QFormLayout()
        self.action = FitComboBox()
        self.assignee = FitComboBox()
        self.status_choice = FitComboBox()
        for label, field in (('Дальнейшее действие', self.action), ('Исполнитель', self.assignee),
                             ('Состояние', self.status_choice)):
            field.addItem('Оставить как есть', None)
            field.currentIndexChanged.connect(self.update_submit)
            form.addRow(label, field)
        self.resolution_label = QLabel('Решение')
        self.resolution = FitComboBox()
        form.addRow(self.resolution_label, self.resolution)
        self.change_deadline = QCheckBox('Изменить срок')
        self.deadline = DateField(empty_text='Без срока')
        self.deadline.setToolTip('Если отмечено «Изменить срок», пустая дата очистит срок в Bugzilla.')
        form.addRow(self.change_deadline, self.deadline)
        self.comment = QPlainTextEdit()
        self.comment.setAccessibleName('Общий комментарий')
        self.comment.setMaximumHeight(100)
        self.comment.textChanged.connect(self.update_submit)
        form.addRow('Комментарий', self.comment)
        layout.addLayout(form)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        footer = QHBoxLayout()
        footer.addStretch(1)
        self.close_button = QPushButton('Закрыть')
        self.close_button.clicked.connect(self.reject)
        self.submit = QPushButton('Отправить во все баги')
        self.submit.setObjectName('primary')
        self.submit.setAutoDefault(False)
        footer.addWidget(self.close_button)
        footer.addWidget(self.submit)
        layout.addLayout(footer)
        self.set_ready(False)
        self.status_choice.currentIndexChanged.connect(self.update_resolution)
        self.resolution.currentIndexChanged.connect(self.update_submit)
        self.change_deadline.toggled.connect(self.update_submit)
        self.update_resolution()

    def set_workflow(self, workflow):
        self.workflow = workflow
        for name in workflow:
            self.status_choice.addItem(name, name)

    def update_resolution(self):
        options = self.workflow.get(self.status_choice.currentData(), {})
        resolutions = options.get('resolutions', ())
        self.resolution.clear()
        if resolutions:
            self.resolution.addItem('Выберите решение', None)
            for value in resolutions:
                self.resolution.addItem(value, value)
        self.resolution_label.setVisible(bool(resolutions))
        self.resolution.setVisible(bool(resolutions))
        self.resolution.setEnabled(self.ready and bool(resolutions))
        self.comment.setPlaceholderText('Обязательный комментарий для перехода' if options.get('comment_required') else '')
        self.update_submit()

    def changes(self):
        fields = {key: field.currentData()
                  for key, field in (('cf_event_1', self.action), ('assigned_to', self.assignee),
                                     ('status', self.status_choice), ('resolution', self.resolution))
                  if field.currentData() is not None}
        if self.change_deadline.isChecked():
            fields[DEADLINE_FIELD] = self.deadline.text()
        return fields

    def set_ready(self, ready, *, pending=False):
        self.ready = ready
        self.pending = pending
        self.comment.setReadOnly(not ready)
        for field in (self.action, self.assignee, self.status_choice, self.resolution):
            field.setEnabled(ready and field.count() > 1)
        self.change_deadline.setEnabled(ready and self.editable)
        self.close_button.setEnabled(not pending)
        self.update_submit()

    def update_submit(self):
        comment = self.comment.toPlainText().strip()
        options = self.workflow.get(self.status_choice.currentData(), {})
        self.deadline.setEnabled(self.ready and self.editable and self.change_deadline.isChecked())
        self.submit.setEnabled(self.ready and bool(self.changes() or comment)
                               and (not options.get('resolutions') or self.resolution.currentData() is not None)
                               and (not options.get('comment_required') or bool(comment)))

    def reject(self):
        if not self.pending:
            super().reject()


class BugEditDialog(QDialog):
    def __init__(self, number, open_in_browser, save, send_comment, parent, read_comments=None, open_ti=None,
                 *, comment_login=''):
        super().__init__(parent)
        self.setWindowTitle(f'Баг #{number} · Bugzilla')
        self.setMinimumWidth(470)
        self.resize(850, 640)
        self.pending = True
        self.can_comment = False
        self.editable = set()
        self.original = {}
        self.initial = {}
        self.comment_entries = {}
        self.comment_login = comment_login
        self.comments_loaded = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 17, 20, 15)
        subtitle = QLabel(f'Bugzilla  /  #{number}')
        subtitle.setObjectName('Muted')
        layout.addWidget(subtitle)
        self.title = QLabel()
        self.title.setTextFormat(Qt.PlainText)
        self.title.setWordWrap(True)
        self.title.setObjectName('Heading')
        layout.addWidget(self.title)
        self.description = QLabel()
        self.description.setTextFormat(Qt.PlainText)
        self.description.setWordWrap(True)
        self.edit_columns = QBoxLayout(QBoxLayout.LeftToRight)
        self.edit_columns.setSpacing(14)
        layout.addLayout(self.edit_columns, 1)
        edit_panel = QWidget()
        form = QFormLayout(edit_panel)
        self.action = FitComboBox()
        self.deadline = DateField()
        self.ti = QLineEdit()
        self.assignee = FitComboBox()
        for combo in (self.action, self.assignee):
            combo.setMinimumContentsLength(18)
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.fields = {'cf_event_1': self.action, DEADLINE_FIELD: self.deadline,
                       'cf_cr_num': self.ti, 'assigned_to': self.assignee}
        for label, widget in zip(('Дальнейшее действие', 'Срок', 'ТИ', 'Исполнитель'), self.fields.values()):
            widget.setAccessibleName(label)
            form.addRow(label, widget)
        self.description_toggle = QPushButton('Описание бага')
        self.description_toggle.setAutoDefault(False)
        self.description_toggle.setCheckable(True)
        self.description_toggle.hide()
        form.addRow(self.description_toggle)
        description_scroll = QScrollArea()
        description_scroll.setWidgetResizable(True)
        description_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        description_scroll.setMaximumHeight(150)
        description_scroll.setWidget(self.description)
        description_scroll.hide()
        self.description_toggle.toggled.connect(description_scroll.setVisible)
        form.addRow(description_scroll)
        self.edit_columns.addWidget(edit_panel, 2, Qt.AlignTop)
        self.discussion = QWidget()
        self.discussion.setObjectName('BugDiscussion')
        self.discussion.setAttribute(Qt.WA_StyledBackground)
        discussion_layout = QVBoxLayout(self.discussion)
        discussion_layout.setContentsMargins(12, 10, 12, 12)
        discussion_header = QHBoxLayout()
        discussion_title = QLabel('Комментарии')
        discussion_title.setObjectName('SectionTitle')
        discussion_header.addWidget(discussion_title)
        self.comment_count = QLabel()
        self.comment_count.setObjectName('CountBadge')
        self.comment_count.hide()
        discussion_header.addWidget(self.comment_count)
        discussion_header.addStretch()
        discussion_layout.addLayout(discussion_header)
        self.older_comments = QPushButton()
        self.older_comments.setCheckable(True)
        self.older_comments.setAutoDefault(False)
        self.older_comments.toggled.connect(
            lambda expanded: self.render_comment_history(position='top' if expanded else 'end'))
        self.older_comments.hide()
        discussion_layout.addWidget(self.older_comments, alignment=Qt.AlignLeft)
        self.comment_history = BugCommentTimeline()
        self.comment_history.setObjectName('BugCommentTimeline')
        self.comment_history.setAccessibleName('Комментарии Bugzilla')
        self.comment_history.setOpenLinks(False)
        self.comment_history.setOpenExternalLinks(False)
        self.comment_history.setLineWrapMode(QTextBrowser.WidgetWidth)
        self.comment_history.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.comment_history.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.comment_history.document().setDocumentMargin(8)
        self.comment_history.setMinimumHeight(125)
        self.comment_history.hide()
        discussion_layout.addWidget(self.comment_history, 1)
        self.discussion_state = QLabel()
        self.discussion_state.setObjectName('Muted')
        self.discussion_state.setTextFormat(Qt.PlainText)
        self.discussion_state.setWordWrap(True)
        self.discussion_state.hide()
        discussion_layout.addWidget(self.discussion_state)
        self.read_comments_button = QPushButton('Загрузить комментарии')
        self.read_comments_button.setAutoDefault(False)
        self.read_comments_button.clicked.connect(lambda: read_comments(self) if read_comments else None)
        self.read_comments_button.setVisible(read_comments is not None)
        self.read_comments_button.setEnabled(False)
        discussion_layout.addWidget(self.read_comments_button, alignment=Qt.AlignLeft)
        self.status = QLabel('Загрузка из Bugzilla…')
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        self.undo_deadline_button = QPushButton('Отменить изменение срока')
        self.undo_deadline_button.setAutoDefault(False)
        self.undo_deadline_button.clicked.connect(self.undo_deadline_change)
        self.undo_deadline_button.hide()
        layout.addWidget(self.undo_deadline_button, alignment=Qt.AlignLeft)
        self.comment_section = QWidget()
        comment_layout = QVBoxLayout(self.comment_section)
        comment_layout.setContentsMargins(0, 4, 0, 4)
        label = QLabel('Новый комментарий')
        label.setObjectName('fieldLabel')
        self.comment = QPlainTextEdit()
        self.comment.setAccessibleName('Комментарий к багу')
        self.comment.setPlaceholderText('Напишите комментарий…')
        self.comment.setMaximumHeight(88)
        label.setBuddy(self.comment)
        comment_layout.addWidget(label)
        comment_layout.addWidget(self.comment)
        comment_actions = QHBoxLayout()
        self.comment_status = QLabel()
        self.comment_status.setTextFormat(Qt.PlainText)
        self.comment_status.setWordWrap(True)
        comment_actions.addWidget(self.comment_status, 1)
        self.send_button = QPushButton('Отправить')
        self.send_button.setAutoDefault(False)
        self.send_button.setObjectName('primary')
        self.send_button.setToolTip('Отправить комментарий (Ctrl+Enter)')
        self.send_button.clicked.connect(lambda: send_comment(self))
        for key in ('Ctrl+Return', 'Ctrl+Enter'):
            shortcut = QShortcut(QKeySequence(key), self.comment)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(self.send_button.click)
        comment_actions.addWidget(self.send_button)
        comment_layout.addLayout(comment_actions)
        discussion_layout.addWidget(self.comment_section)
        self.edit_columns.addWidget(self.discussion, 3)
        self.comment_section.hide()
        buttons = QHBoxLayout()
        page = QPushButton('Открыть в Bugzilla')
        page.clicked.connect(open_in_browser)
        buttons.addWidget(page)
        if open_ti:
            related = QPushButton('Связанные ТИ')
            related.setAutoDefault(False)
            related.clicked.connect(open_ti)
            buttons.addWidget(related)
        buttons.addStretch()
        close = QPushButton('Закрыть')
        close.clicked.connect(self.reject)
        buttons.addWidget(close)
        self.save_button = QPushButton('Сохранить')
        self.save_button.setObjectName('primary')
        self.save_button.clicked.connect(lambda: save(self))
        buttons.addWidget(self.save_button)
        layout.addLayout(buttons)
        self.action.currentIndexChanged.connect(self.update_save)
        self.deadline.changed.connect(self.update_save)
        self.ti.textChanged.connect(self.update_save)
        self.assignee.currentIndexChanged.connect(self.update_save)
        self.comment.textChanged.connect(self.update_save)
        self.set_pending(True)

    def load(self, bug, choices, editable, *, can_comment=False, cached_deadline=None):
        self.original = bug
        self.title.setText(str(bug.get('summary') or ''))
        description = bug.get('description') or ''
        self.description.setText(str(description))
        self.description_toggle.setVisible(bool(description))
        actions, assignees, warnings = choices
        original_action = bug.get('cf_event_1')
        multiple = isinstance(original_action, list)
        current_assignee = bug.get('assigned_to') or ''
        for widget, current, options in (
                (self.action, original_action, [(value, [value] if multiple else value) for value in actions or ()]),
                (self.assignee, current_assignee, [(label, account) for account, label in sorted(
                    (assignees or {}).items(), key=lambda item: item[1].casefold())])):
            widget.addItem(field_text(current), current)
            for label, value in options:
                if value != current:
                    widget.addItem(label, value)
        deadline = deadline_value(bug.get(DEADLINE_FIELD, cached_deadline))
        self.deadline.set_value(deadline)
        if DEADLINE_FIELD not in bug and deadline:
            self.deadline.setToolTip('Последний срок, сохранённый на доске. Bugzilla не подтвердила его актуальность.')
        ti = bug.get('cf_cr_num')
        self.ti.setText(field_text(ti) if ti is not None else '')
        if editable:
            self.editable = {field for field in self.fields if field in bug}
            self.editable.add(DEADLINE_FIELD)
            if not actions:
                self.editable.discard('cf_event_1')
            if not assignees:
                self.editable.discard('assigned_to')
            if DEADLINE_FIELD not in bug and not deadline:
                warnings = [*warnings, 'Текущий срок недоступен в Bugzilla. Можно выбрать новую дату.']
        self.initial = self.values()
        self.status.setText('\n'.join(warnings) if editable else 'Просмотр')
        self.save_button.setVisible(editable)
        self.can_comment = can_comment
        self.comment_section.setVisible(self.can_comment)
        self.read_comments_button.setEnabled(True)
        self.set_pending(False)

    def set_discussion_state(self, message):
        self.discussion_state.setText(message)
        self.discussion_state.setVisible(bool(message))

    def show_comment_history(self, comments, *, posted=False):
        for comment in comments:
            if comment.get('count') in (0, '0'):
                description = str(comment.get('text') or '')
                if description and not self.description.text():
                    self.description.setText(description)
                    self.description_toggle.show()
            elif comment.get('id') is not None:
                try:
                    self.comment_entries[int(comment['id'])] = comment
                except (TypeError, ValueError):
                    continue
        first_load = not self.comments_loaded
        if not posted:
            self.comments_loaded = True
            self.set_discussion_state('')
        self.comment_history.show()
        self.render_comment_history(position='end' if first_load or posted else 'keep')

    def render_comment_history(self, *, position='keep'):
        entries = [self.comment_entries[key] for key in sorted(self.comment_entries)]
        older = max(0, len(entries)-3)
        show_older = self.older_comments.isChecked()
        self.older_comments.setVisible(bool(older))
        self.older_comments.setText('Скрыть ранние комментарии' if show_older else f'Более ранние комментарии ({older})')
        self.comment_count.setText(str(len(entries)))
        self.comment_count.setAccessibleName('Комментариев: {}'.format(len(entries)))
        self.comment_count.setVisible(self.comments_loaded or bool(entries))
        blocks = []
        timezone = getattr(self.parentWidget(), 'timezone', 'UTC')
        for entry in entries if show_older else entries[-3:]:
            creator = str(entry.get('creator') or '').strip()
            own = entry.get('own') or bool(creator and creator.casefold() == self.comment_login.casefold())
            author = 'Вы' if own else escape(creator or 'Автор не указан')
            timestamp = entry.get('creation_time') or entry.get('time')
            if isinstance(timestamp, datetime):
                timestamp = timestamp.isoformat()
            stamp = escape(date_text(timestamp, True, timezone)) if timestamp else ''
            body = escape(str(entry.get('text') or '').replace('\r\n', '\n').replace('\r', '\n'))
            body = body.replace('\n', '<br>')
            background = TOKENS['selection'] if own else TOKENS['background']
            blocks.append(f'<table width="96%" align="center" cellspacing="0" cellpadding="10" bgcolor="{background}"><tr><td>'
                          f'<b style="color:{TOKENS["text"]}">{author}</b> &nbsp; '
                          f'<span style="color:{TOKENS["muted"]};font-size:9pt">{stamp}</span>'
                          f'<p style="margin-top:5px;white-space:pre-wrap;color:{TOKENS["text"]}">{body}</p></td></tr></table>')
        bar = self.comment_history.verticalScrollBar()
        offset = bar.value()
        at_end = offset >= bar.maximum() - 4
        self.comment_history.setHtml('<br>'.join(blocks) or '<p>Комментариев пока нет.</p>')
        if position == 'top':
            bar.setValue(0)
        elif position == 'end' or at_end:
            bar.setValue(bar.maximum())
        else:
            bar.setValue(offset)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'edit_columns'):
            wide = event.size().width() >= 730
            self.edit_columns.setDirection(QBoxLayout.LeftToRight if wide else QBoxLayout.TopToBottom)
            self.edit_columns.setStretch(0, 2 if wide else 0)

    def values(self):
        return {'cf_event_1': self.action.currentData(), DEADLINE_FIELD: self.deadline.text(),
                'cf_cr_num': self.ti.text(), 'assigned_to': self.assignee.currentData()}

    def changes(self):
        return {field: value for field, value in self.values().items()
                if field in self.editable and value != self.initial[field]}

    def update_save(self):
        changes = self.changes()
        self.save_button.setEnabled(not self.pending and bool(changes))
        self.send_button.setEnabled(self.can_comment and not self.pending and bool(self.comment.toPlainText().strip()))
        if DEADLINE_FIELD not in changes:
            self.undo_deadline_button.hide()

    def undo_deadline_change(self):
        self.deadline.set_value(self.initial[DEADLINE_FIELD])
        self.status.setText('Изменение срока отменено. Нажмите «Сохранить», чтобы отправить остальные поля.')

    def set_pending(self, pending):
        self.pending = pending
        if pending:
            self.undo_deadline_button.hide()
        for field, widget in self.fields.items():
            widget.setEnabled(not pending and field in self.editable)
        self.comment.setReadOnly(pending)
        self.update_save()

    def reject(self):
        if not self.pending:
            super().reject()
