import copy
import csv
import datetime as dt
import getpass
import hashlib
from io import StringIO
import json
import sqlite3
from pathlib import Path
import tempfile
import uuid
from functools import partial
from PyQt5 import sip
from PyQt5.QtCore import Qt, QTimer, QObject, QRunnable, QThreadPool, pyqtSignal, pyqtSlot, QUrl, QDate, QPoint, QSize, QEvent, QElapsedTimer, QTimeZone, QSignalBlocker, QSaveFile, QIODevice, QStandardPaths
from PyQt5.QtCore import QAbstractAnimation, QEasingCurve, QPropertyAnimation
from PyQt5.QtGui import QDesktopServices, QDrag, QIcon, QPixmap
from PyQt5.QtWidgets import (QApplication, QMainWindow, QWidget, QHBoxLayout, QVBoxLayout, QBoxLayout,
    QListWidget, QListWidgetItem, QPushButton, QLabel, QLineEdit, QTextEdit, QTextBrowser, QPlainTextEdit, QComboBox,
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QGridLayout, QMessageBox, QInputDialog,
    QScrollArea, QFileDialog, QTabWidget, QTableWidget, QTableWidgetItem, QHeaderView, QMenu, QWidgetAction, QTabBar, QSplitter, QSpinBox,
    QStackedWidget, QTreeWidget, QTreeWidgetItem, QSizePolicy)
from .store import (Store, Busy, Conflict, AccessDenied, AccessRestricted, DatabaseTooNew,
                    ACTIVITY_INTERVAL_SECONDS, RESTRICTED_SCREEN_TEXT)
from . import bugzilla, installation, kris_creation, redmine, ti_coding
from .widgets import RegistrySelection, DateField, DeadlineCalendar, ChecklistEditor, PriorityCombo, PrioritySelector, MessageEdit, FitComboBox, ElidedLabel
from .presentation import history_html, date_text, comments_html
from .cards import (Cards, EXPANDED_ROLE, DETAILS_ROLE, BUG_ALERT_INTERVAL_MS, bug_deadline_text, bug_mismatch_text,
                    set_card_notice, update_cards)
from .chat_typing import TypingLabel, TypingPublisher
from .client_restart import ClientRestart
from .loading import LoadingOverlay, LoadingSphere
from .identification import IdentificationPage
from .bugzilla_page import BugEditDialog, BugzillaPage, TiBugBatchDialog
from .bug_report import BugAnalysisReport
from .html_export import export_work_boards, shared_html_path
from .statistics import StatisticsPage
from .project_summary import ProjectSummaryPage, creation_day, summarize_project
from .uot import KINDS, UotBoard, UotTaskDialog, UotTimeline, uot_kind, uot_overdue
from .ti_details import KrisPlanTable, TiDiscussion, TiOverview, kris_plan_text, ti_page, ti_panel, ti_text
from .kris_assignees_dialog import KrisAssigneesDialog
from .my_tasks import MyTasksPage
from .board_views import BoardView, ProjectList, display_switch
from .messenger import Messenger
from .people import EmployeeList, employee_avatar, open_employee_profile
from .dance import DanceDialog
from .private_chat import PrivateChatLauncher, PrivateChats
from .notifications import Notifications
from .board_badges import BoardBadgeDelegate
from .avatars import avatar_image, avatar_resources
from .credentials import PasswordStore
from .kris_queue import KrisQueue, STATES as KRIS_REQUEST_STATES
from .spellcheck import SpellTextEdit, SpellLineEdit, spell_engine
from .stickers import MAX_SOURCE
from .sticker_pack import StickerPackDialog
from .theme import apply_theme, theme_settings, symbol_icon, set_symbol, NAVIGATION, STAGE_COLORS


class QuietStatus(QLabel):
    """Reserve space only while there is useful feedback to show."""
    def setText(self, text):
        super().setText(text)
        self.setVisible(bool(text))

    def clear(self):
        self.setText('')


class KrisStatusCombo(FitComboBox):
    options_requested = pyqtSignal()
    transition_context = None

    def showPopup(self):
        if self.transition_context is not None:
            super().showPopup()
        else:
            self.options_requested.emit()

    def set_transitions(self, options):
        for status_id, name in options.items():
            self.addItem(name, status_id)

    def open_transitions(self):
        if not self.isVisible() or not self.isEnabled() or self.count() == 1:
            return
        self.setFocus()
        super().showPopup()

    def clear_transitions(self):
        self.setCurrentIndex(0)
        while self.count() > 1:
            self.removeItem(self.count() - 1)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Home, Qt.Key_End, Qt.Key_PageUp, Qt.Key_PageDown,
                          Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter, Qt.Key_F4):
            self.showPopup()
            event.accept()
        elif event.text() and event.text().isprintable():
            event.ignore()
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event):
        event.ignore()


class KrisApprovalTable(QTableWidget):
    def __init__(self, row_count):
        super().__init__(row_count, 4)
        self.setObjectName('KrisApprovalTable')
        self.setAccessibleName('Согласование приложений')
        self.setHorizontalHeaderLabels(['Название', 'Назначена', 'Статус', 'Срок'])
        self.setEditTriggers(QTableWidget.NoEditTriggers)
        self.setSelectionBehavior(QTableWidget.SelectRows)
        self.setSelectionMode(QTableWidget.SingleSelection)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setWordWrap(True)
        self.setTextElideMode(Qt.ElideRight)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSizeAdjustPolicy(QTableWidget.AdjustToContents)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        header = self.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        header.setSectionResizeMode(QHeaderView.Fixed)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        vertical = self.verticalHeader()
        vertical.hide()
        vertical.setMinimumSectionSize(48)
        vertical.setSectionResizeMode(QHeaderView.ResizeToContents)
        vertical.sectionResized.connect(self.fit_height)

    def fit_height(self):
        height = self.horizontalHeader().height() + self.verticalHeader().length() + 2 * self.frameWidth() + 2
        self.setFixedHeight(height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            width = self.viewport().width()
            status_width = min(182, max(134, width * 32 // 100))
            due_width = max(80, min(112, width * 17 // 100))
            self.setColumnWidth(0, max(70, (width - status_width - due_width) * 40 // 100))
            self.setColumnWidth(2, status_width)
            self.setColumnWidth(3, due_width)
            self.resizeRowsToContents()
            self.fit_height()


class Signals(QObject):
    result = pyqtSignal(object, object)

    def __init__(self):
        super().__init__()
        self.callback = None

    @pyqtSlot(object, object)
    def deliver(self, result, error):
        callback, self.callback = self.callback, None
        self.deleteLater()
        callback(result, error)


class Job(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.signals = Signals()

    def run(self):
        try:
            outcome = self.fn(), None
        except Exception as error:
            outcome = None, error
        if not sip.isdeleted(self.signals):
            try:
                self.signals.result.emit(*outcome)
            except RuntimeError:
                if not sip.isdeleted(self.signals):
                    raise


class Async:
    def init_async(self):
        self.jobs = set()

    def work(self, fn, callback, *, background=False):
        job = Job(fn)
        if not background:
            self.jobs.add(job)
        def done(result, error):
            self.jobs.discard(job)
            if not sip.isdeleted(self):
                callback(result, error)
        job.signals.setParent(self)
        job.signals.callback = done
        job.signals.result.connect(job.signals.deliver, Qt.QueuedConnection)
        QThreadPool.globalInstance().start(job)


def button(text, fn, parent_layout, variant=None):
    b = QPushButton(text)
    b.clicked.connect(fn)
    b.setAutoDefault(False)
    b.setCursor(Qt.PointingHandCursor)
    if variant:
        b.setProperty('variant', variant)
        if variant == 'primary':
            b.setObjectName('primary')
    parent_layout.addWidget(b)
    return b


def icon_button(name, label, fn, layout, *, color=None):
    control = button('', fn, layout, 'icon')
    control.setToolTip(label)
    control.setAccessibleName(label)
    control.setIconSize(QSize(18, 18))
    set_symbol(control, name, color)
    return control


def style_form(form):
    form.setRowWrapPolicy(QFormLayout.WrapAllRows)
    form.setVerticalSpacing(8)
    for row in range(form.rowCount()):
        item = form.itemAt(row, QFormLayout.LabelRole)
        if item and item.widget():
            item.widget().setObjectName('fieldLabel')


def error_text(error):
    return str(error) or type(error).__name__


class DropFiles(QListWidget):
    files = pyqtSignal(list)
    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setToolTip('Перетащите файлы из Проводника или нажмите «Добавить файлы»')
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()
    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)
    def dropEvent(self, event):
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.files.emit(paths)
            event.acceptProposedAction()


class CatalogDialog(QDialog, Async):
    changed = pyqtSignal()

    def __init__(self, store, board_id, kind, parent=None, *, select_user_id=None):
        super().__init__(parent)
        self.init_async()
        self.store, self.board_id, self.kind = store, board_id, kind
        self.select_user_id = select_user_id
        self.edit_id = None
        self.can_manage = False
        self.retry = None
        self.delete_retry = None
        self.setWindowTitle('Сотрудники' if kind == 'users' else 'Метки доски')
        if kind == 'users':
            screen = self.screen().availableGeometry()
            self.resize(min(940, screen.width() - 24), min(700, screen.height() - 40))
        else:
            self.resize(540, 540)
        root = QVBoxLayout(self)
        heading = QLabel(self.windowTitle())
        heading.setObjectName('Heading')
        if kind == 'users':
            root.setContentsMargins(20, 16, 20, 16)
            root.setSpacing(12)
            header = QHBoxLayout()
            header.addWidget(heading)
            self.employee_count = QLabel()
            self.employee_count.setObjectName('CountBadge')
            self.employee_count.hide()
            header.addWidget(self.employee_count)
            header.addStretch()
            self.employee_search = QLineEdit()
            self.employee_search.setClearButtonEnabled(True)
            self.employee_search.setPlaceholderText('Поиск по имени')
            self.employee_search.setAccessibleName('Поиск сотрудников')
            self.employee_search.setMinimumWidth(210)
            self.employee_search.textChanged.connect(self.filter_employees)
            header.addWidget(self.employee_search)
            root.addLayout(header)
        else:
            root.addWidget(heading)
        self.list = EmployeeList() if kind == 'users' else QListWidget()
        self.edit_intro = QLabel('Галочка рядом с именем ограничивает доступ к TeamSync.'
                                 if kind == 'users' else 'Метки доступны всем задачам этой доски.')
        self.edit_intro.setObjectName('Muted')
        self.edit_intro.setWordWrap(True)
        if kind == 'users':
            self.list.setIconSize(QSize(38, 38))
            self.list.itemChanged.connect(self.change_restriction)
            self.list.profile_requested.connect(self.open_profile)
        else:
            root.addWidget(self.edit_intro)
        root.addWidget(self.list, 1)
        controls = root
        if kind == 'users':
            self.employee_editor = QFrame()
            self.employee_editor.setObjectName('EmployeeEditor')
            controls = QVBoxLayout(self.employee_editor)
            controls.setContentsMargins(12, 8, 12, 10)
            controls.setSpacing(6)
            controls.addWidget(self.edit_intro)
            root.addWidget(self.employee_editor)
            self.employee_editor.hide()
        self.edit_form = QWidget()
        form = QFormLayout(self.edit_form)
        form.setContentsMargins(0, 0, 0, 0)
        form.setRowWrapPolicy(QFormLayout.WrapAllRows)
        self.login = QLineEdit()
        self.login.setPlaceholderText('Например, ivanov')
        self.name = SpellLineEdit()
        self.name.setPlaceholderText('Иванов Иван' if kind == 'users' else 'Например, Документы')
        if kind == 'users':
            form.addRow('Пользователь Windows', self.login)
        form.addRow('ФИО сотрудника' if kind == 'users' else 'Название метки', self.name)
        style_form(form)
        if kind == 'users':
            form.setRowWrapPolicy(QFormLayout.DontWrapRows)
        controls.addWidget(self.edit_form)
        actions = QHBoxLayout()
        self.save_button = button('Добавить', self.save_entry, actions, 'primary')
        self.edit_button = button('Изменить имя' if kind == 'users' else 'Переименовать', self.edit_entry, actions)
        if kind == 'labels':
            self.delete_button = button('Удалить', self.delete_entry, actions, 'danger')
        if kind == 'users':
            actions.addStretch()
            controls.addLayout(actions)
            actions = QHBoxLayout()
            self.dance_button = button('Кайфонизатор', self.open_dance, actions, 'quiet')
            self.dance_button.setEnabled(False)
            actions.addStretch()
        button('Закрыть', self.reject, actions)
        root.addLayout(actions)
        self.status = QLabel('Загрузка справочника…')
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        root.addWidget(self.status)
        self.load()

    def filter_employees(self):
        words = self.employee_search.text().casefold().split()
        shown = 0
        total = self.list.topLevelItemCount()
        for index in range(total):
            item = self.list.topLevelItem(index)
            row = item.data(0, Qt.UserRole)
            search_text = f"{row['display_name']} {row.get('login', '')}".casefold()
            matches = all(word in search_text for word in words)
            item.setHidden(not matches)
            shown += matches
        if self.list.currentItem() and self.list.currentItem().isHidden():
            self.list.setCurrentItem(None)
        self.employee_count.setText(f'{shown} из {total}' if words else str(total))
        self.employee_count.setAccessibleName(f'Показано сотрудников: {shown} из {total}')
        self.employee_count.show()
        if words:
            self.status.setText('' if shown else 'Сотрудники не найдены.')

    def open_dance(self):
        avatars = []
        for index in range(self.list.topLevelItemCount()):
            row = self.list.topLevelItem(index).data(0, Qt.UserRole)
            if row.get('avatar') and not (image := avatar_image(row['avatar'])).isNull():
                avatars.append(image)
        if not avatars:
            self.status.setText('У сотрудников в списке пока нет аватарок.')
            return
        dialog = DanceDialog(avatars, self)
        dialog.exec_()
        dialog.deleteLater()

    def open_profile(self, item):
        user_id = item.data(0, Qt.UserRole)['id']
        window = self.parentWidget()
        open_chat = getattr(window, 'open_private_chat', None)

        open_employee_profile(QUrl(f'employee:{user_id}'), self, self.store, self.work, self.status, open_chat)

    def load(self):
        self.save_button.setEnabled(False)
        def done(data, error):
            if error:
                self.status.setText(error_text(error) + '. Закройте и откройте справочник для повтора.')
                return
            allowed = self.can_manage = data.get('permissions', {}).get('manage', False)
            show_activity = data['permissions'].get('view_activity', False)
            selected_user = self.select_user_id
            self.select_user_id = None
            if self.kind == 'users':
                self.list.show_activity(show_activity)
                self.list.setColumnHidden(2, not allowed)
                self.list.setColumnHidden(3, not allowed)
                self.employee_editor.setVisible(allowed)
                self.employee_search.setPlaceholderText('Имя или логин' if allowed else 'Поиск по имени')
                if selected_user is not None:
                    self.employee_search.clear()
            self.save_button.setEnabled(allowed)
            self.edit_button.setEnabled(allowed)
            if self.kind == 'labels':
                self.delete_button.setEnabled(allowed)
            self.list.clear()
            rows = sorted(data[self.kind], key=lambda x: (x.get('display_name') or x.get('name')).casefold())
            for row in rows:
                if self.kind == 'labels':
                    item = QListWidgetItem(row['name'])
                    item.setData(Qt.UserRole, row)
                    self.list.addItem(item)
                    continue
                title = row['display_name']
                item = QTreeWidgetItem([title])
                item.setData(0, Qt.UserRole, row)
                item.setSizeHint(0, QSize(0, 52))
                item.setIcon(0, employee_avatar(row['display_name'], row['avatar']))
                item.setToolTip(0, f"{title} · {row['login']}" if allowed else title)
                if show_activity:
                    stamp = row['last_active_at']
                    item.setText(1, date_text(stamp, True, data['timezone']) if stamp else 'Нет данных')
                    item.setText(4, 'Ограничен' if row['restricted'] else 'Разрешён')
                if not allowed:
                    item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
                    if row['restricted']:
                        item.setToolTip(0, 'Доступ к TeamSync ограничен')
                        item.setData(0, Qt.AccessibleDescriptionRole, 'Доступ к TeamSync ограничен')
                elif row['role'] == 'admin':
                    item.setToolTip(0, 'Доступ действующего администратора нельзя ограничить')
                else:
                    item.setCheckState(0, Qt.Checked if row['restricted'] else Qt.Unchecked)
                    item.setData(0, Qt.AccessibleDescriptionRole, 'Ограничить доступ к TeamSync')
                    item.setCheckState(2, Qt.Checked if row['stickers_restricted'] else Qt.Unchecked)
                    item.setData(2, Qt.AccessibleDescriptionRole, 'Ограничить доступ к стикерам')
                    item.setToolTip(2, 'Ограничить выбор и отправку стикеров в чатах')
                if allowed:
                    item.setCheckState(3, Qt.Checked if row['uot_sector_head'] else Qt.Unchecked)
                    item.setData(3, Qt.AccessibleDescriptionRole, 'Начальник сектора')
                    item.setToolTip(3, 'Показывать задачи всех сотрудников в УОТ')
                self.list.addTopLevelItem(item)
                if allowed and row['id'] == selected_user:
                    self.list.setCurrentItem(item)
                    self.list.scrollToItem(item)
            if self.kind == 'users':
                self.status.clear()
                self.filter_employees()
                self.dance_button.setEnabled(True)
            else:
                self.status.setText('Записей: {}'.format(len(rows)))
        self.work(self.store.employee_directory if self.kind == 'users' else lambda: self.store.catalogs(self.board_id),
                  done)

    def change_restriction(self, item, column):
        fields = {0: 'restricted', 2: 'stickers_restricted', 3: 'uot_sector_head'}
        if column not in fields or not self.can_manage:
            return
        row = item.data(0, Qt.UserRole)
        field = fields[column]
        restricted = item.checkState(column) == Qt.Checked
        if (column != 3 and row['role'] == 'admin') or restricted == bool(row[field]):
            return

        def apply_check(value):
            blocker = QSignalBlocker(self.list)
            item.setCheckState(column, Qt.Checked if value else Qt.Unchecked)
            item.setData(0, Qt.UserRole, dict(row, **{field: value}))
            if column == 0:
                item.setText(4, 'Ограничен' if value else 'Разрешён')
            del blocker

        if self.jobs or self.retry:
            apply_check(row[field])
            return
        message = None
        if column == 0 and restricted:
            message, accepted = QInputDialog.getMultiLineText(
                self, f'Ограничить доступ · {row["display_name"]}',
                'Сообщение на экране блокировки. Оставьте поле пустым для стандартного текста.')
            if not accepted:
                apply_check(row[field])
                return
        self.list.setEnabled(False)
        self.save_button.setEnabled(False)
        self.edit_button.setEnabled(False)
        self.status.setText('Сохранение…')

        def done(result, error):
            self.list.setEnabled(True)
            self.save_button.setEnabled(True)
            self.edit_button.setEnabled(True)
            if error:
                apply_check(row[field])
                self.status.setText(error_text(error))
                return
            apply_check(result)
            if column == 3:
                self.status.setText('Общий обзор УОТ включён' if result else 'Общий обзор УОТ отключён')
            else:
                subject = 'Доступ к стикерам' if column == 2 else 'Доступ'
                self.status.setText(subject + (' ограничен' if result else ' восстановлен'))
            self.changed.emit()

        setter = {0: self.store.set_user_restricted, 2: self.store.set_stickers_restricted,
                  3: self.store.set_uot_sector_head}[column]
        options = {'message': message} if column == 0 and restricted else {}
        self.work(lambda: setter(row['id'], restricted, **options), done)

    def edit_entry(self):
        if not self.can_manage or self.jobs or self.retry or self.delete_retry or not self.list.currentItem():
            return
        item = self.list.currentItem()
        row = item.data(0, Qt.UserRole) if self.kind == 'users' else item.data(Qt.UserRole)
        self.edit_id = row['id']
        self.edit_name = row.get('name')
        if self.kind == 'users':
            self.login.setText(row['login'])
            self.login.setReadOnly(True)
        self.name.setText(row.get('display_name') or row['name'])
        self.save_button.setText('Сохранить')
        self.name.setFocus()

    def save_entry(self):
        if not self.can_manage or self.jobs or self.delete_retry:
            return
        payload = (self.login.text(), self.name.text(), self.edit_id)
        if not self.retry:
            self.retry = (uuid.uuid4().hex, payload)
        rid, payload = self.retry
        login, name, user_id = payload
        self.save_button.setEnabled(False)
        self.status.setText('Сохранение…')
        def apply():
            if self.kind == 'users':
                return self.store.save_user(login, name, user_id, rid)
            if user_id is not None:
                return self.store.edit_label(self.board_id, user_id, name, rid, self.edit_name)
            return self.store.add_label(self.board_id, name, rid)
        def done(result, error):
            self.save_button.setEnabled(True)
            if error:
                if isinstance(error, ValueError):
                    self.retry = None
                self.status.setText(error_text(error) + '. Повторное нажатие безопасно.')
                return
            self.retry = None
            if (self.login.text(), self.name.text(), self.edit_id) == payload:
                self.edit_id = None
                self.login.setReadOnly(False)
                self.login.clear()
                self.name.clear()
                self.save_button.setText('Добавить')
            self.changed.emit()
            self.load()
        self.work(apply, done)

    def delete_entry(self):
        if self.jobs or self.retry or (not self.delete_retry and not self.list.currentItem()):
            return
        row = self.delete_retry[1] if self.delete_retry else self.list.currentItem().data(Qt.UserRole)
        text = 'Удалить метку «{}»? Она будет снята со всех задач этой доски ({}). История задач сохранится.'.format(row['name'], row.get('task_count', 0))
        if not self.delete_retry and QMessageBox.question(self, 'Удалить метку', text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        if not self.delete_retry:
            self.delete_retry = (uuid.uuid4().hex, row)
        rid = self.delete_retry[0]
        self.save_button.setEnabled(False)
        self.name.setEnabled(False)
        def done(result, error):
            self.save_button.setEnabled(True)
            self.name.setEnabled(True)
            if error:
                if isinstance(error, ValueError):
                    self.delete_retry = None
                self.status.setText(error_text(error) + '. Повторите удаление: повтор безопасен.')
                return
            self.delete_retry = None
            self.edit_id = None
            self.name.clear()
            self.save_button.setText('Добавить')
            self.changed.emit()
            self.load()
        self.work(lambda: self.store.edit_label(self.board_id, row['id'], None, rid, row['name']), done)

    def reject(self):
        if self.jobs:
            self.status.setText('Дождитесь завершения операции')
            return
        if (self.name.text().strip() or self.login.text().strip() or self.retry or self.delete_retry) and QMessageBox.question(self, 'Несохранённые данные', 'Закрыть справочник без сохранения введённых данных?', QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        super().reject()

    def closeEvent(self, event):
        if self.jobs:
            event.ignore()
        else:
            event.ignore()
            self.reject()


class AccessDialog(QDialog, Async):
    """Shared native list/form workflow for roles and board membership."""
    changed = pyqtSignal()
    ROLE_NAMES = {'admin': 'Администратор', 'manager': 'Менеджер', 'employee': 'Сотрудник'}

    def __init__(self, store, board_id=None, parent=None):
        super().__init__(parent)
        self.init_async()
        self.store, self.board_id = store, board_id
        self.setWindowTitle('Участники доски' if board_id else 'Роли сотрудников')
        self.resize(560, 520)
        root = QVBoxLayout(self)
        hint = QLabel('Отметьте сотрудников, которым доступна вся доска.' if board_id else
                      'Администратор один. Назначение нового передаст ему все права; прежний станет менеджером.')
        hint.setWordWrap(True)
        root.addWidget(hint)
        self.list = QListWidget()
        root.addWidget(self.list, 1)
        self.task_editors = set()
        self.task_right = QCheckBox('Создавать и изменять задачи на этой доске')
        self.task_right.setToolTip('Действует только на этой доске')
        self.task_right.hide()
        self.task_right.toggled.connect(self.set_task_right)
        root.addWidget(self.task_right)
        self.list.itemChanged.connect(self.membership_changed)
        self.choice = FitComboBox()
        form = QFormLayout()
        form.addRow('Владелец доски' if board_id else 'Роль сотрудника', self.choice)
        root.addLayout(form)
        self.list.currentItemChanged.connect(self.select_user)
        actions = QHBoxLayout()
        self.save_button = button('Сохранить доступ' if board_id else 'Назначить роль', self.save, actions, 'primary')
        button('Закрыть', self.reject, actions)
        root.addLayout(actions)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        root.addWidget(self.status)
        self.load()

    def select_user(self, item, previous):
        if item and self.board_id is None:
            self.choice.setCurrentIndex(self.choice.findData(item.data(Qt.UserRole)['role']))
        if self.board_id is not None:
            self.update_task_right()

    def update_task_right(self):
        item = self.list.currentItem()
        row = item.data(Qt.UserRole) if item else None
        eligible = bool(row and row['role'] == 'employee' and item.checkState() == Qt.Checked)
        self.task_right.setEnabled(eligible and not row['restricted'])
        with QSignalBlocker(self.task_right):
            self.task_right.setChecked(eligible and row['id'] in self.task_editors)

    def membership_changed(self, item):
        self.update_access_row(item, item.data(Qt.UserRole))
        self.update_task_right()

    def set_task_right(self, granted):
        item = self.list.currentItem()
        if not item:
            return
        row = item.data(Qt.UserRole)
        if granted:
            self.task_editors.add(row['id'])
        else:
            self.task_editors.discard(row['id'])
        self.update_access_row(item, row)

    def update_access_row(self, item, row):
        caption = row['display_name'] + ' · ' + row['login'] + ' · ' + self.ROLE_NAMES[row['role']]
        if self.board_id and row['id'] in self.task_editors and item.checkState() == Qt.Checked:
            caption += ' · Может изменять задачи'
        if item.text() != caption:
            item.setText(caption)

    def load(self):
        self.save_button.setEnabled(False)
        self.status.setText('Загрузка…')
        def done(data, error):
            if error:
                self.status.setText(error_text(error) + '. Закройте и откройте окно для повтора.')
                return
            self.list.clear()
            self.choice.clear()
            if self.board_id is None:
                for role, title in self.ROLE_NAMES.items():
                    self.choice.addItem(title, role)
                rows = data
            else:
                rows = data['users']
                self.choice.setEnabled(data['can_transfer'])
                self.task_right.setVisible(data['can_transfer'])
                self.task_editors = {row['id'] for row in rows if row['task_editor'] and row['role'] == 'employee'}
            for row in rows:
                item = QListWidgetItem()
                item.setData(Qt.UserRole, row)
                if self.board_id:
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    item.setCheckState(Qt.Checked if row['member'] or row['id'] == data['owner_id'] or row['role'] == 'admin' else Qt.Unchecked)
                    if row['id'] == data['owner_id'] or row['role'] == 'admin':
                        item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
                    if row['role'] in ('manager', 'admin'):
                        self.choice.addItem(row['display_name'] + ' · ' + row['login'], row['id'])
                self.update_access_row(item, row)
                self.list.addItem(item)
            if self.board_id:
                self.choice.setCurrentIndex(self.choice.findData(data['owner_id']))
                if self.list.count():
                    self.list.setCurrentRow(0)
                self.update_task_right()
            elif self.list.count():
                self.list.setCurrentRow(0)
            self.save_button.setEnabled(True)
            self.status.setText('Пользователей: ' + str(len(rows)))
        self.work(lambda: self.store.board_access(self.board_id) if self.board_id else self.store.access_users(), done)

    def save(self):
        if self.jobs or (not self.board_id and not self.list.currentItem()):
            return
        if self.board_id:
            members = [self.list.item(i).data(Qt.UserRole)['id'] for i in range(self.list.count()) if self.list.item(i).checkState() == Qt.Checked]
            owner = self.choice.currentData()
            editors = self.task_editors.intersection(members) if self.choice.isEnabled() else None
            action = lambda: self.store.set_board_access(self.board_id, members, owner, task_editors=editors)
            text = 'Сохранить выбранный доступ к доске? Снятые отметки отзовут доступ сотрудников.'
        else:
            row = self.list.currentItem().data(Qt.UserRole)
            role = self.choice.currentData()
            action = lambda: self.store.set_role(row['id'], role)
            text = 'Назначить сотруднику «{}» роль «{}»?'.format(row['display_name'], self.ROLE_NAMES[role])
        if QMessageBox.question(self, self.windowTitle(), text, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.save_button.setEnabled(False)
        self.status.setText('Сохранение…')
        def done(result, error):
            self.save_button.setEnabled(True)
            if error:
                self.status.setText(error_text(error))
                return
            self.changed.emit()
            self.load()
        self.work(action, done)

    def reject(self):
        if self.jobs:
            self.status.setText('Дождитесь завершения операции')
            return
        super().reject()


class TaskDialog(QDialog, Async):
    changed = pyqtSignal()
    def __init__(self, store, columns, data, parent=None):
        super().__init__(parent)
        self.init_async()
        self.store, self.columns = store, columns
        self.data = copy.deepcopy(data)
        self.notice_pending = False
        self.notice_snapshot = data.get("notification_cursor", 0)
        self.notice_read = data.get("notification_read", 0)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle('Задача №' + str(data['number']) if data.get('id') else 'Новая задача')
        self.resize(1180, 740)
        self.setMinimumSize(640, 480)
        self.pending = False
        self.retry = None
        self.conflict_current = None
        self.comment_retry = None
        self.upload_queue = []
        root = QVBoxLayout(self)
        root.setSizeConstraint(QVBoxLayout.SetMinimumSize)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)
        heading = QLabel('Задача №{}'.format(data['number']) if data.get('id') else 'Новая задача')
        heading.setObjectName('Heading')
        root.addWidget(heading)
        self.tabs = QTabWidget()
        self.tabs.tabBar().setExpanding(False)
        self.tabs.tabBar().setElideMode(Qt.ElideRight)
        self.tabs.tabBar().setUsesScrollButtons(True)
        self.task_splitter = QSplitter(Qt.Horizontal)
        root.addWidget(self.task_splitter, 1)
        self.task_splitter.addWidget(self.tabs)
        page = QWidget()
        page.setObjectName('scrollBody')
        form_columns = QHBoxLayout(page)
        form = QFormLayout()
        properties = QFormLayout()
        properties.setRowWrapPolicy(QFormLayout.WrapAllRows)
        properties.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form_columns.addLayout(form, 3)
        form_columns.addLayout(properties, 2)
        form_columns.setContentsMargins(12, 20, 12, 16)
        form_columns.setSpacing(20)
        form.setContentsMargins(0, 0, 0, 0)
        properties.setContentsMargins(0, 0, 0, 0)
        form.setFormAlignment(Qt.AlignTop)
        properties.setFormAlignment(Qt.AlignTop)
        form.setVerticalSpacing(8)
        form.setRowWrapPolicy(QFormLayout.WrapAllRows)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.title = SpellLineEdit(data.get('title', ''))
        self.title.setPlaceholderText('Что нужно сделать?')
        self.description = SpellTextEdit()
        self.description.setPlaceholderText('Подробности, контекст и ожидаемый результат…')
        self.description.setMinimumHeight(110)
        self.description.setMaximumHeight(160)
        self.description.setAcceptRichText(False)
        self.description.setPlainText(data.get('description', ''))
        self.catalog_data = {'users': [], 'labels': []}
        self.catalog_pending = False
        self.catalog_ready = False
        self.assignees = RegistrySelection('Выберите исполнителей', data.get('assignees', []))
        self.labels = RegistrySelection('Выберите метки', data.get('labels', []), colored=True)
        self.priority = PrioritySelector()
        self.priority.setCurrentText(data.get('priority', 'Обычный'))
        self.due = DateField(data.get('due_date'))
        self.column = FitComboBox()
        for c in columns:
            self.column.addItem(c['name'], c['id'])
        self.column.setCurrentIndex(max(0, self.column.findData(data['column_id'])))
        self.archived = QCheckBox('Задача в архиве')
        self.archived.setChecked(bool(data.get('archived')))
        form.addRow('Название', self.title)
        form.addRow('Описание', self.description)
        properties.addRow('Исполнители', self.assignees)
        properties.addRow('Метки', self.labels)
        properties.addRow('Приоритет', self.priority)
        properties.addRow('Срок', self.due)
        if data.get('id'):
            properties.addRow('Статус', self.column)
            properties.addRow('Архивирование', self.archived)
        else:
            self.column.hide()
        self.checklist = ChecklistEditor(data.get('checklist', []))
        form.addRow('Чек-лист', self.checklist)
        self.checklist.list.setMinimumHeight(64)
        self.checklist.list.setMaximumHeight(100)
        dates = QLabel('Создано: {}\nИзменено: {}\nЗавершено: {}'.format(data.get('created_at', '—'), data.get('updated_at', '—'), data.get('completed_at') or '—'))
        dates.setTextFormat(Qt.PlainText)
        self.dates = dates
        if data.get('id'):
            dates.setObjectName('Muted')
            dates.setToolTip('Время событий в UTC')
        style_form(form)
        style_form(properties)
        self.task_page = page
        self.tabs.addTab(page, 'Задача')
        comments_page = QWidget()
        comments_layout = QVBoxLayout(comments_page)
        chat_heading = QLabel('Обсуждение')
        chat_heading.setObjectName('ChatHeading')
        comments_layout.addWidget(chat_heading)
        self.comments = QTextBrowser()
        self.comments.setOpenLinks(False)
        self.comments.setOpenExternalLinks(False)
        self.comments.anchorClicked.connect(lambda url: open_employee_profile(
            url, self, self.store, self.work, self.status, getattr(self.parentWidget(), 'open_private_chat', None)))
        self.comments.setReadOnly(True)
        self.comments.setObjectName('ChatTimeline')
        comments_layout.addWidget(self.comments)
        self.comment_typing = TypingLabel()
        comments_layout.addWidget(self.comment_typing)
        self.comment_text = MessageEdit()
        self.comment_text.setAcceptRichText(False)
        self.comment_text.setMaximumHeight(120)
        self.comment_text.setPlaceholderText('Написать сообщение…')
        self.comment_text.setMaximumHeight(88)
        comments_layout.addWidget(self.comment_text)
        self.comment_typing_publisher = TypingPublisher(self.comment_text, self, self.comment_typing_target)
        self.comment_button = button('Отправить сообщение', self.add_comment, comments_layout, 'primary')
        self.comment_text.sendRequested.connect(self.comment_button.click)
        self.comments.verticalScrollBar().valueChanged.connect(lambda: QTimer.singleShot(0, self.acknowledge_comments))
        self.chat_page = comments_page
        self.task_splitter.addWidget(comments_page)
        comments_page.setMinimumHeight(180)
        self.task_splitter.setChildrenCollapsible(False)
        self.task_splitter.setStretchFactor(0, 3)
        self.task_splitter.setStretchFactor(1, 2)
        self.task_splitter.setSizes([600, 380])
        attachments_page = QWidget()
        attach_layout = QVBoxLayout(attachments_page)
        self.attachments = DropFiles()
        self.attachments.files.connect(self.add_files)
        self.attachments.itemDoubleClicked.connect(lambda _: self.download(True))
        attach_layout.addWidget(self.attachments)
        self.file_button = button('Добавить файлы…', self.choose_files, attach_layout)
        button('Открыть', lambda: self.download(True), attach_layout)
        button('Скачать как…', lambda: self.download(False), attach_layout)
        self.tabs.addTab(attachments_page, 'Вложения')
        self.history = QTextEdit()
        self.history_markup = ''
        self.history.setReadOnly(True)
        self.tabs.addTab(self.history, 'История')
        self.status = QLabel('')
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        root.addWidget(self.status)
        conflict_bar = QHBoxLayout()
        self.compare_button = button('Сравнить версии', self.compare, conflict_bar)
        self.rebase_button = button('Использовать актуальную версию как основу', self.rebase, conflict_bar)
        self.compare_button.hide()
        self.rebase_button.hide()
        root.addLayout(conflict_bar)
        actions = QHBoxLayout()
        if data.get('id') and getattr(parent, 'my_tasks', None) is not None and parent.pages.currentWidget() is parent.my_tasks:
            def open_source():
                source = parent.board_items.get(data['board_id'])
                if source is not None and self.close():
                    parent.select_tree_board(source, 0)
            button('Исходная доска', open_source, actions)
        actions.addStretch()
        self.save_button = button('Сохранить задачу', self.save, actions, 'primary')
        self.save_button.setMinimumWidth(172)
        self.save_button.setAutoDefault(False)
        self.save_button.setDefault(False)
        self.subscribed = bool(data.get('subscribed'))
        self.subscribe_button = button('Подписаться', self.toggle_subscription, actions)
        self.subscribe_button.setVisible(bool(data.get('id')))
        self.update_subscription_label()
        button('Закрыть', self.close, actions).setMinimumWidth(100)
        root.addLayout(actions)
        self.initial_scroll_timer = QTimer(self)
        self.initial_scroll_timer.setSingleShot(True)
        self.initial_scroll_timer.timeout.connect(self.scroll_chat_to_end)
        self.comments.verticalScrollBar().actionTriggered.connect(self.initial_scroll_timer.stop)
        self.chat_initial_scroll = True
        self.last_read_comment = 0
        self.read_pending = False
        self.render_extras(data)
        self.initial = self.payload()
        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self.refresh_extras)
        self.refresh_timer.start(5000)
        self.extras_pending = False
        self.load_catalogs()

    def payload(self):
        checklist = self.checklist.values()
        p = {k: self.data[k] for k in ['id', 'version', 'board_id'] if k in self.data}
        p.update(title=self.title.text(), description=self.description.toPlainText(), assignees=self.assignees.values(), labels=self.labels.values(), priority=self.priority.currentText(), due_date=self.due.text().strip() or None, column_id=self.column.currentData(), archived=self.archived.isChecked(), checklist=checklist)
        return p

    def render_extras(self, d):
        self.notice_snapshot = max(self.notice_snapshot, d.get('notification_cursor', 0))
        QTimer.singleShot(0, self.acknowledge_task_notifications)
        self.timestamps = [d.get(key) for key in ('created_at', 'updated_at', 'completed_at')]
        self.render_dates()
        self.comment_entries = d.get('comments', [])
        self.comment_typing.show_people(d.get('typing', ()))
        self.avatars = d.get('avatars', {})
        assignee_avatars = {login: self.avatars[login] for login in d.get('assignees', []) if login in self.avatars}
        if assignee_avatars != getattr(self, 'assignee_avatars', None):
            self.assignee_avatars = assignee_avatars
            self.assignees.set_icons({login: QIcon(QPixmap.fromImage(avatar_image(image)))
                                      for login, image in assignee_avatars.items()})
        self.render_comments()
        QTimer.singleShot(0, self.acknowledge_comments)
        selected = self.attachments.currentItem()
        selected_id = selected.data(Qt.UserRole)['id'] if selected else None
        self.attachments.clear()
        for x in d.get('attachments', []):
            item = QListWidgetItem(x['original_name'] + ' · ' + str(x['size']) + ' байт')
            item.setData(Qt.UserRole, x)
            self.attachments.addItem(item)
            if x['id'] == selected_id:
                self.attachments.setCurrentItem(item)
        self.history_entries = d.get('history', [])
        self.render_history()
        self.subscribe_button.setVisible(bool(d.get('id')))
        if not self.pending:
            self.subscribed = bool(d.get('subscribed'))
            self.update_subscription_label()
        for b in (self.comment_button, self.file_button, self.subscribe_button):
            b.setEnabled(bool(d.get('id')) and not self.pending)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'task_splitter'):
            self.task_splitter.setOrientation(Qt.Vertical if self.width() < 1000 else Qt.Horizontal)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.scroll_chat_to_end)
        self.initial_scroll_timer.start(50)
        QTimer.singleShot(0, self.acknowledge_task_notifications)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and hasattr(self, 'notice_snapshot'):
            QTimer.singleShot(0, self.acknowledge_task_notifications)

    def acknowledge_task_notifications(self):
        if not self.isVisible() or not self.isActiveWindow() or self.isMinimized() or self.notice_pending or not self.data.get('id'):
            return
        snapshot = self.notice_snapshot
        if snapshot <= self.notice_read:
            return
        self.notice_pending = True
        def done(value, error):
            self.notice_pending = False
            if not error:
                self.notice_read = value
                self.changed.emit()
                owner = self.parentWidget()
                if hasattr(owner, 'notifications'):
                    owner.notifications.poll()
                if self.notice_snapshot > self.notice_read:
                    QTimer.singleShot(0, self.acknowledge_task_notifications)
        self.work(lambda: self.store.mark_task_notifications_read(self.data['id'], snapshot), done)

    def scroll_chat_to_end(self):
        self.comments.document().documentLayout().documentSize()
        bar = self.comments.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.chat_initial_scroll = False
        self.acknowledge_comments()

    def acknowledge_comments(self):
        if not self.isVisible() or not self.chat_page.isVisible() or self.read_pending or not self.data.get('id'):
            return
        if self.comments.verticalScrollBar().value() < self.comments.verticalScrollBar().maximum() - 4:
            return
        latest = max((x['id'] for x in self.comment_entries), default=0)
        if latest <= self.last_read_comment:
            return
        self.read_pending = True
        def done(value, error):
            self.read_pending = False
            if not error:
                self.last_read_comment = value
                self.changed.emit()
        self.work(lambda: self.store.mark_read(self.data['id'], latest), done)

    def display_timezone(self):
        return getattr(self.parentWidget(), 'timezone', 'UTC')

    def render_dates(self):
        dates = [date_text(value, True, self.display_timezone()) for value in self.timestamps]
        self.dates.setText('Создано: {}\nИзменено: {}\nЗавершено: {}'.format(*dates))

    def render_comments(self):
        sources = avatar_resources(self.comments.document(), self.avatars)
        entries = sorted(self.comment_entries, key=lambda entry: (entry['created_at'], entry['id']))
        markup = comments_html(entries, self.store.login, timezone=self.display_timezone(), avatar_sources=sources)
        if markup != getattr(self, 'comments_markup', None):
            bar = self.comments.verticalScrollBar()
            at_bottom = getattr(self, 'chat_initial_scroll', True) or bar.value() >= bar.maximum() - 4
            position = bar.value()
            self.comments.setHtml(markup)
            bar.setValue(bar.maximum() if at_bottom else position)
            self.comments_markup = markup
            if at_bottom:
                QTimer.singleShot(0, self.scroll_chat_to_end)

    def render_history(self):
        markup = history_html(self.history_entries, self.columns, self.catalog_data['users'], self.display_timezone())
        if markup != self.history_markup:
            scroll = self.history.verticalScrollBar().value()
            self.history.setHtml(markup)
            self.history.verticalScrollBar().setValue(scroll)
            self.history_markup = markup

    def can_save_task(self):
        key = 'edit' if self.data.get('id') else 'create'
        return self.catalog_data.get('permissions', {}).get(key, False)

    def apply_task_permissions(self):
        editable = self.can_save_task()
        self.title.setReadOnly(not editable)
        self.description.setReadOnly(not editable)
        for field in (self.assignees, self.labels, self.priority, self.due, self.column, self.checklist):
            field.setEnabled(editable)
        self.archived.setEnabled(editable and self.catalog_data.get('permissions', {}).get('archive', False))
        self.save_button.setEnabled(editable and not self.pending)

    def load_catalogs(self):
        if self.catalog_pending:
            return
        self.catalog_pending = True
        if not self.catalog_ready:
            self.save_button.setEnabled(False)
        def done(data, error):
            self.catalog_pending = False
            if error:
                if isinstance(error, AccessDenied):
                    self.catalog_data['permissions'] = {}
                self.apply_task_permissions()
                self.status.setText('Справочники недоступны: ' + error_text(error) + '. Откройте справочник для повтора.')
                return
            self.catalog_ready = True
            self.catalog_data = data
            self.apply_task_permissions()
            columns = data['columns']
            if columns != self.columns:
                selected, caption = self.column.currentData(), self.column.currentText()
                self.columns = columns
                self.column.blockSignals(True)
                self.column.clear()
                for column in columns:
                    self.column.addItem(column['name'], column['id'])
                if self.column.findData(selected) < 0:
                    self.column.addItem(caption + ' (удалена — выберите другую)', selected)
                self.column.setCurrentIndex(self.column.findData(selected))
                self.column.blockSignals(False)
            users = sorted(data['users'], key=lambda u: u['display_name'].casefold())
            self.comment_text.set_mention_users(users)
            self.assignees.set_options([(u['login'], u['display_name'] + ' · ' + u['login']) for u in users])
            self.labels.set_options([(x['name'], x['name']) for x in sorted(data['labels'], key=lambda l: l['name'].casefold())])
            self.render_history()
        def read():
            catalogs = self.store.catalogs(self.data['board_id'])
            catalogs['columns'] = self.store.columns(self.data['board_id'])
            return catalogs
        self.work(read, done)

    def open_catalog(self, kind):
        dialog = CatalogDialog(self.store, self.data['board_id'], kind, self)
        dialog.changed.connect(self.load_catalogs)
        dialog.exec_()
        self.load_catalogs()

    def refresh_extras(self):
        if self.extras_pending or self.pending:
            return
        self.load_catalogs()
        if not self.data.get('id'):
            return
        self.extras_pending = True
        tid = self.data['id']
        include_typing = self.chat_page.isVisible()
        def done(d, error):
            self.extras_pending = False
            if error:
                self.comment_typing.show_people(())
                self.status.setText('Нет обновления: ' + error_text(error) + '. Введённые данные остаются в форме.')
                return
            self.render_extras(d)
            if d['version'] != self.data['version']:
                self.status.setText('Есть изменения коллег. Ваша форма сохранена; при записи потребуется сравнить версии.')
        self.work(lambda: self.store.detail(tid, include_typing=include_typing), done)

    def comment_typing_target(self, session):
        if self.data.get('id') and not self.pending:
            return partial(self.store.set_chat_typing, 'task', self.data['id'], session)
        return None

    def busy(self, enabled):
        self.pending = enabled
        self.save_button.setEnabled(not enabled and self.can_save_task())
        self.comment_button.setEnabled(not enabled and bool(self.data.get('id')))
        self.file_button.setEnabled(not enabled and bool(self.data.get('id')))
        self.subscribe_button.setEnabled(not enabled and bool(self.data.get('id')))
        self.tabs.setEnabled(not enabled)
        self.rebase_button.setEnabled(not enabled)

    def save(self):
        if not self.catalog_ready:
            self.status.setText('Дождитесь загрузки справочников')
            return
        if not self.can_save_task():
            self.status.setText('Нет права создавать или изменять задачи на этой доске')
            return
        if self.checklist.has_draft():
            self.checklist.add_entry()
        p = self.payload()
        if not p['title'].strip():
            self.status.setText('Введите название задачи')
            self.title.setFocus()
            return
        try:
            if p['due_date']:
                dt.date.fromisoformat(p['due_date'])
        except ValueError:
            self.status.setText('Срок должен иметь формат ГГГГ-ММ-ДД')
            self.due.setFocus()
            return
        if not self.retry:
            self.retry = (uuid.uuid4().hex, copy.deepcopy(p))
        rid, payload = self.retry
        self.busy(True)
        self.status.setText('Сохранение…')
        def done(result, error):
            self.busy(False)
            if error:
                self.status.setText(error_text(error))
                if isinstance(error, Conflict):
                    self.conflict_current = error.current
                    self.compare_button.show()
                    self.rebase_button.show()
                    self.retry = None
                elif isinstance(error, ValueError):
                    self.retry = None
                return
            self.data.update(id=result['id'], version=result['version'])
            self.retry = None
            self.initial = dict(payload, id=result['id'], version=result['version'])
            self.status.setText('Сохранено' if self.payload() == self.initial else 'Предыдущая запись подтверждена. Новые изменения остаются в форме; сохраните их отдельно.')
            self.changed.emit()
            if self.payload() == self.initial and not self.comment_text.toPlainText().strip() and not self.upload_queue and not self.comment_retry and not self.checklist.has_draft():
                self.close_saved_when_idle()
            else:
                self.status.setText('Задача сохранена. В карточке остались новые изменения или неотправленные данные.')
                self.refresh_extras()
        self.work(lambda: self.store.save_task(payload, rid), done)

    def close_saved_when_idle(self):
        if self.payload() != self.initial or self.comment_text.toPlainText().strip() or self.checklist.has_draft():
            return
        if self.jobs:
            QTimer.singleShot(50, self.close_saved_when_idle)
            return
        self.close()

    def compare(self):
        if not self.conflict_current:
            return
        d = QDialog(self)
        d.setWindowTitle('Сравнение: ваши данные и текущая версия')
        d.resize(950, 620)
        layout = QHBoxLayout(d)
        for title, value in [('Ваши данные', self.payload()), ('Текущая версия', self.conflict_current)]:
            col = QVBoxLayout()
            col.addWidget(QLabel(title))
            text = QTextEdit()
            text.setReadOnly(True)
            text.setPlainText(json.dumps(value, ensure_ascii=False, indent=2))
            col.addWidget(text)
            layout.addLayout(col)
        d.exec_()

    def rebase(self):
        if not self.conflict_current:
            return
        if QMessageBox.question(self, 'Разрешение конфликта', 'После сравнения отредактируйте свою форму. Следующее сохранение заменит текущие поля задачи вашими значениями. Продолжить?', QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.data['version'] = self.conflict_current['version']
        if self.column.currentData() not in {c['id'] for c in self.columns}:
            self.column.setCurrentIndex(self.column.findData(self.conflict_current['column_id']))
        self.conflict_current = None
        self.compare_button.hide()
        self.rebase_button.hide()
        self.status.setText('Ваш текст оставлен в форме. Проверьте поля и нажмите «Сохранить».')

    def update_subscription_label(self):
        self.subscribe_button.setText('Отписаться' if self.subscribed else 'Подписаться')

    def toggle_subscription(self):
        if self.pending or not self.data.get('id'):
            return
        enabled = not self.subscribed
        self.busy(True)
        def done(result, error):
            self.busy(False)
            if error:
                self.status.setText('Не удалось изменить подписку: ' + error_text(error))
                return
            self.subscribed = result
            self.update_subscription_label()
            self.status.setText('Подписка включена' if result else 'Подписка отключена')
        self.work(lambda: self.store.subscribe(self.data['id'], enabled), done)

    def add_comment(self):
        if self.pending or not self.data.get('id'):
            return
        text = self.comment_text.toPlainText()
        if not text.strip():
            self.status.setText('Введите комментарий')
            return
        if self.comment_retry and text != self.comment_retry[1]:
            self.status.setText('Для безопасного повтора верните прежний текст комментария')
            return
        if not self.comment_retry:
            self.comment_retry = (uuid.uuid4().hex, text)
        rid, text = self.comment_retry
        tid = self.data['id']
        self.comment_typing_publisher.clear()
        self.busy(True)
        def done(result, error):
            self.busy(False)
            if error:
                self.status.setText(error_text(error) + '. Повторите добавление: дубликат не появится.')
                return
            self.comment_retry = None
            self.comment_text.clear()
            self.status.setText('Комментарий добавлен')
            self.refresh_extras()
        self.work(lambda: self.store.comment(tid, text, rid), done)

    def choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, 'Добавить вложения')
        self.add_files(paths)

    def add_files(self, paths):
        if self.pending or not self.data.get('id'):
            self.status.setText('Сначала сохраните задачу и дождитесь завершения операции')
            return
        if self.upload_queue:
            self.status.setText('Сначала повторите незавершённую загрузку')
            self.upload_next()
            return
        self.upload_queue = [(path, uuid.uuid4().hex) for path in paths]
        self.upload_next()

    def upload_next(self):
        if not self.upload_queue:
            self.refresh_extras()
            self.changed.emit()
            return
        path, rid = self.upload_queue[0]
        tid = self.data['id']
        self.busy(True)
        self.status.setText('Загрузка: ' + Path(path).name)
        def done(result, error):
            self.busy(False)
            if error:
                self.status.setText(error_text(error) + '. Нажмите «Добавить файлы» для повтора незавершённой загрузки.')
                return
            self.upload_queue.pop(0)
            self.status.setText('Вложение добавлено')
            self.upload_next()
        self.work(lambda: self.store.attach(tid, path, rid), done)

    def download(self, open_file):
        item = self.attachments.currentItem()
        if not item or self.pending:
            return
        attachment = item.data(Qt.UserRole)
        if open_file:
            folder = Path(tempfile.mkdtemp(prefix='kanban-'))
            dest = str(folder / Path(attachment['original_name']).name)
        else:
            dest, _ = QFileDialog.getSaveFileName(self, 'Скачать вложение', attachment['original_name'])
            if not dest:
                return
            if Path(dest).exists():
                self.status.setText('Файл уже существует. Выберите другое имя; замена не выполняется.')
                return
        self.busy(True)
        def done(path, error):
            self.busy(False)
            if error:
                self.status.setText('Не удалось получить вложение: ' + error_text(error))
            elif open_file:
                if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
                    self.status.setText('Нет приложения для открытия файла. Скачайте вложение.')
            else:
                self.status.setText('Файл сохранён: ' + path)
        self.work(lambda: self.store.download(attachment['id'], dest), done)

    def reject(self):
        self.close()

    def closeEvent(self, event):
        if self.pending or self.jobs:
            self.status.setText('Дождитесь завершения операции')
            event.ignore()
            return
        dirty = self.checklist.has_draft() or self.payload() != self.initial or bool(self.comment_text.toPlainText().strip()) or bool(self.upload_queue) or bool(self.retry) or bool(self.comment_retry)
        if dirty and QMessageBox.question(self, 'Несохранённые данные', 'Закрыть карточку и потерять несохранённые изменения или данные для повтора?', QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            event.ignore()
            return
        self.refresh_timer.stop()
        event.accept()


class BoardCreateDialog(QDialog):
    def __init__(self, can_create_shared, folder, projects, current_project, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Создать доску')
        self.setMinimumWidth(400)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.folder = FitComboBox()
        if can_create_shared:
            self.folder.addItem('Рабочие доски', 'work')
            self.folder.addItem('Проекты', 'projects')
        self.folder.addItem('Личное', 'personal')
        self.folder.setCurrentIndex(max(0, self.folder.findData(folder)))
        self.project = FitComboBox()
        self.project.setEditable(True)
        self.project.setInsertPolicy(QComboBox.NoInsert)
        self.project.addItems(projects)
        self.project.setEditText(current_project)
        self.project.lineEdit().setPlaceholderText('Выберите проект или введите название')
        self.name = QLineEdit()
        self.name.setPlaceholderText('Название доски')
        for label, field in (('Папка', self.folder), ('Проект', self.project), ('Название доски', self.name)):
            form.addRow(label, field)
            field.setAccessibleName(label)
        style_form(form)
        self.project_label = form.labelForField(self.project)
        layout.addLayout(form)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        actions.addStretch()
        self.create = button('Создать доску', self.accept, actions, 'primary')
        self.create.setDefault(True)
        button('Отмена', self.reject, actions)
        layout.addLayout(actions)
        self.folder.currentIndexChanged.connect(self.update_fields)
        self.project.currentTextChanged.connect(self.update_fields)
        self.name.textChanged.connect(self.update_fields)
        self.update_fields()
        self.name.setFocus()

    def update_fields(self):
        folder = self.folder.currentData()
        in_project = folder == 'projects'
        self.project.setVisible(in_project)
        self.project_label.setVisible(in_project)
        name = self.name.text().strip()
        project = self.project.currentText().strip()
        error = ''
        if in_project and ' / ' in project:
            error = 'Введите название одного проекта без разделителя « / ».'
        elif folder == 'work' and ' / ' in name:
            error = 'Для создания доски в проекте выберите папку «Проекты».'
        self.status.setText(error)
        self.status.setVisible(bool(error))
        self.create.setEnabled(bool(name and (project or not in_project) and not error))

    def accept(self):
        if self.create.isEnabled():
            super().accept()

    def values(self):
        folder = self.folder.currentData()
        name = self.name.text().strip()
        if folder == 'projects':
            name = '{} / {}'.format(self.project.currentText().strip(), name)
        return name, folder == 'personal'


class ColumnsDialog(QDialog):
    def __init__(self, columns, parent=None, *, project=False):
        super().__init__(parent)
        self.setWindowTitle('Колонки')
        self.resize(720, 440)
        self.original = columns
        self.project = project
        self.removed = {}
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('Порядок строк задаёт порядок колонок. Лимит 0 — без ограничения.'))
        headings = ['Название', 'Завершение', 'Лимит']
        if project:
            headings.append('Отображать подробную информацию')
        self.table = QTableWidget(0, len(headings))
        self.table.setHorizontalHeaderLabels(headings)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        if project:
            self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        layout.addWidget(self.table)
        for c in columns:
            self.add_row(c)
        actions = QHBoxLayout()
        button('Добавить', lambda: self.add_row({'name': 'Новая колонка', 'is_done': 0, 'wip_limit': 0}), actions)
        button('Выше', lambda: self.move(-1), actions)
        button('Ниже', lambda: self.move(1), actions)
        button('Удалить колонку…', self.remove_column, actions)
        layout.addLayout(actions)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText('Сохранить')
        buttons.button(QDialogButtonBox.Cancel).setText('Отмена')
        buttons.accepted.connect(self.validate_columns)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def validate_columns(self):
        try:
            values = self.values()
            if not values or any(not x['name'].strip() for x in values):
                raise ValueError('Укажите название каждой колонки.')
            if sum(x['is_done'] for x in values) > 1:
                raise ValueError('Отметьте только одну колонку завершения.')
        except ValueError as error:
            QMessageBox.warning(self, 'Проверьте колонки', str(error))
            return
        self.accept()

    def add_row(self, c):
        row = self.table.rowCount()
        self.table.insertRow(row)
        for i, value in enumerate([c['name'], 'да' if c['is_done'] else '', str(c.get('wip_limit') or 0)]):
            item = QTableWidgetItem(value)
            if i == 0:
                item.setData(Qt.UserRole, c.get('id'))
            elif i == 1:
                item.setText('Завершение')
                item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if c['is_done'] else Qt.Unchecked)
            self.table.setItem(row, i, item)
        if self.project:
            item = QTableWidgetItem()
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if c.get('show_ti_details', True) else Qt.Unchecked)
            self.table.setItem(row, 3, item)

    def move(self, delta):
        row = self.table.currentRow()
        target = row + delta
        if row < 0 or target < 0 or target >= self.table.rowCount():
            return
        for col in range(self.table.columnCount()):
            a = self.table.takeItem(row, col)
            b = self.table.takeItem(target, col)
            self.table.setItem(row, col, b)
            self.table.setItem(target, col, a)
        self.table.setCurrentCell(target, 0)

    def remove_column(self):
        row = self.table.currentRow()
        if row < 0:
            QMessageBox.information(self, 'Выберите колонку', 'Сначала выберите строку колонки.')
            return
        if self.table.rowCount() <= 1:
            QMessageBox.information(self, 'Последняя колонка', 'На доске должна остаться хотя бы одна колонка.')
            return
        source = self.table.item(row, 0).data(Qt.UserRole)
        if source:
            candidates = [(self.table.item(i, 0).data(Qt.UserRole), self.table.item(i, 0).text())
                          for i in range(self.table.rowCount()) if i != row and self.table.item(i, 0).data(Qt.UserRole)]
            if not candidates:
                QMessageBox.information(self, 'Сначала сохраните колонки', 'Сохраните новую колонку, чтобы перенести в неё задачи.')
                return
            names = ['{} · №{}'.format(name, cid) for cid, name in candidates]
            choice, ok = QInputDialog.getItem(self, 'Удаление колонки',
                'Все задачи, включая архивные, будут перенесены. Выберите колонку:', names, 0, False)
            if not ok:
                return
            target = candidates[names.index(choice)][0]
            if QMessageBox.question(self, 'Удалить колонку?',
                    'Колонка «{}» будет удалена после сохранения. Задачи перейдут в «{}».'.format(
                        self.table.item(row, 0).text(), candidates[names.index(choice)][1]),
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return
            self.removed[source] = target
            for old, dest in list(self.removed.items()):
                if dest == source:
                    self.removed[old] = target
        self.table.removeRow(row)

    def values(self):
        values = []
        for row in range(self.table.rowCount()):
            limit = int(self.table.item(row, 2).text())
            if limit < 0:
                raise ValueError('Лимит не может быть отрицательным')
            done = self.table.item(row, 1).checkState() == Qt.Checked
            values.append({'id': self.table.item(row, 0).data(Qt.UserRole), 'name': self.table.item(row, 0).text(), 'is_done': done, 'wip_limit': limit or None})
            if self.project:
                values[-1]['show_ti_details'] = self.table.item(row, 3).checkState() == Qt.Checked
        return values


class MainWindow(QMainWindow, Async):
    sppi_progress = pyqtSignal(int, str)
    sppi_card_saved = pyqtSignal(int)
    auto_refresh_started = pyqtSignal()
    bugzilla_progress = pyqtSignal(str)
    redmine_progress = pyqtSignal(str)
    write_wait_changed = pyqtSignal(object, bool)

    def __init__(self, folder, redmine_url='', redmine_statuses=None, installation_base=None, restart_started_at=None):
        super().__init__()
        self.init_async()
        self.folder = folder
        self.installation_base = installation_base
        self.installation_error = ''
        if installation_base is not None:
            try:
                self.folder = installation.load_folder(installation_base)
            except (OSError, ValueError, KeyError, TypeError):
                self.installation_error = 'Не удалось прочитать настройки установки. Откройте «Настройки → Интеграции → Подключение…».'
        self.redmine_url = redmine_url
        self.redmine_statuses = {redmine.status_key(k): v.strip() for k, v in (redmine_statuses or {}).items()}
        self.redmine_client = None
        self.redmine_login = None
        self.bugzilla_config = {'url': '', 'domain': ''}
        self.bugzilla_session = None
        self.saved_passwords = PasswordStore()
        self.password_epochs = {'redmine': 0, 'bugzilla': 0}
        self.saved_bugzilla_login = ''
        self.bugzilla_cards = {}
        self.bugzilla_counts = {}
        self.bugzilla_links = {}
        self.bugzilla_loading = False
        self.html_exporting = False
        self.redmine_refresh_message = ''
        self.sppi_view_board = None
        self.sppi_view_dirty = False
        self.store = None
        self.activity_timer = QElapsedTimer()
        self.private_chats = PrivateChats(self)
        self.access_restricted = False
        self.hidden_task_dialogs = set()
        self.board_id = None
        self.columns_data = []
        self.dialogs = set()
        self.loading = False
        self.mutating = False
        self.pending_action = None
        self.generation = 0
        self.drag_active = False
        self.refresh_deferred = False
        self.last_snapshot = None
        self.expanded_task_ids = set()
        self.expanded_ti_ids = set()
        self.board_counts = {}
        self.task_notice_counts = {}
        self.timezone = 'UTC'
        self.setWindowTitle('TeamSync')
        self.resize(1400, 850)
        self.setMinimumSize(900, 600)
        central = self.workspace_page = QWidget()
        self.window_pages = QStackedWidget()
        self.window_pages.addWidget(central)
        self.restricted_page = QLabel(RESTRICTED_SCREEN_TEXT)
        self.restricted_page.setTextFormat(Qt.PlainText)
        self.restricted_page.setAlignment(Qt.AlignCenter)
        self.restricted_page.setWordWrap(True)
        self.restricted_page.setStyleSheet(
            'QLabel { background-color: white; color: black; font-size: 36px; font-weight: bold; padding: 36px; }')
        self.window_pages.addWidget(self.restricted_page)
        self.setCentralWidget(self.window_pages)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.sidebar = sidebar = QWidget()
        sidebar.setObjectName('side')
        sidebar.setAttribute(Qt.WA_StyledBackground, True)
        sidebar.setFixedWidth(240)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(16, 14, 16, 16)
        side.setSpacing(6)
        brand_row = QHBoxLayout()
        self.brand_row = brand_row
        brand = QLabel('TeamSync')
        self.brand_name = brand
        brand.setObjectName('appName')
        logo = QLabel()
        logo.setObjectName('SystemLogo')
        logo.setFixedSize(35, 35)
        logo.setAlignment(Qt.AlignCenter)
        logo_path = Path(__file__).parent / 'assets' / 'teamsync-logo.png'
        logo.setPixmap(QPixmap(str(logo_path)).scaled(32, 32, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        brand_row.addWidget(logo)
        brand_row.addWidget(brand, 1)
        self.collapse_button = button('', self.collapse_sidebar, brand_row, 'quiet')
        self.collapse_button.setToolTip('Свернуть навигацию')
        self.collapse_button.setAccessibleName('Свернуть навигацию')
        set_symbol(self.collapse_button, 'menu', NAVIGATION['nav_text'])
        self.collapse_button.setIconSize(QSize(22, 22))
        self.collapse_button.setFixedSize(36, 36)
        side.addLayout(brand_row)
        side.addSpacing(14)
        self.boards_list = QListWidget()
        self.boards_list.hide()
        self.boards_list.currentItemChanged.connect(self.select_board)
        self.board_tree = QTreeWidget()
        self.board_tree.setObjectName('WorkspaceTree')
        self.board_tree.setIconSize(QSize(16, 16))
        self.board_tree.setColumnCount(2)
        self.board_tree.setHeaderLabels(['Доска', 'Уведомления'])
        self.board_tree.setHeaderHidden(True)
        self.board_tree.header().setStretchLastSection(False)
        self.board_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.board_tree.header().setSectionResizeMode(1, QHeaderView.Fixed)
        self.board_tree.setColumnWidth(1, 33)
        self.board_tree.setItemDelegate(BoardBadgeDelegate(self.board_tree))
        self.board_tree.setIndentation(14)
        self.board_tree.setAccessibleName('Рабочие доски, проекты и личное')
        self.board_items = {}
        self.manageable_project_boards = set()
        self.my_tasks_item = None
        self.uot_item = None
        self.create_project_item = None
        self.create_kris_item = None
        self.kris_requests_item = None
        self.kris_projects = []
        self.kris_queue_running = False
        self.kris_worker = None
        self.board_tree.itemClicked.connect(self.select_tree_board)
        self.board_tree.itemActivated.connect(self.select_tree_board)
        self.board_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.board_tree.customContextMenuRequested.connect(self.project_context_menu)
        side.addWidget(self.board_tree, 1)
        self.create_board_button = button('Создать доску', lambda: self.create_board(), side, 'quiet')
        self.create_board_button.setToolTip('Создать доску в доступной папке')
        self.create_board_button.setEnabled(False)
        side.addSpacing(7)
        self.report_nav = button('Отчёты', lambda: self.pages.setCurrentWidget(self.statistics), side, 'quiet')
        set_symbol(self.report_nav, 'list', NAVIGATION['nav_text'])
        self.report_nav.setCheckable(True)
        self.users_button = button('Сотрудники', lambda: self.open_catalog('users'), side, 'quiet')
        set_symbol(self.users_button, 'users', NAVIGATION['nav_text'])
        set_symbol(self.create_board_button, 'plus', NAVIGATION['nav_text'])
        self.work_archive_button = button('Архив задач', self.show_task_archive, side, 'quiet')
        set_symbol(self.work_archive_button, 'archive', NAVIGATION['nav_text'])
        self.theme_button = button('Тёмная тема', self.toggle_theme, side, 'quiet')
        self.theme_button.setCheckable(True)
        self.theme_button.setChecked(theme_settings().value('dark', False, type=bool))
        self.theme_button.hide()
        self.profile_button = QPushButton(getpass.getuser())
        self.profile_button.setObjectName('Profile')
        self.profile_button.setCursor(Qt.PointingHandCursor)
        self.profile_button.setIconSize(QSize(30, 30))
        self.profile_button.setAccessibleName('Мой профиль')
        self.profile_button.setToolTip('Открыть настройки профиля')
        self.profile_button.setEnabled(False)
        self.profile_button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.profile_button.clicked.connect(self.open_avatar_settings)
        self.private_chat_button = PrivateChatLauncher()
        self.private_chat_button.setEnabled(False)
        self.private_chat_button.clicked.connect(self.private_chats.open_inbox)
        self.private_chats.unread_changed.connect(self.private_chat_button.set_unread)
        self.profile_snapshot = None
        footer = QWidget()
        footer.setObjectName('SidebarFooter')
        footer.setAttribute(Qt.WA_StyledBackground, True)
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(0, 8, 0, 0)
        footer_layout.setSpacing(6)
        footer_layout.addWidget(self.profile_button, 1)
        footer_layout.addWidget(self.private_chat_button)
        set_symbol(self.private_chat_button, 'private_chat', NAVIGATION['nav_text'])
        self.sidebar_footer, self.sidebar_footer_layout = footer, footer_layout
        self.sidebar_rail = QWidget()
        rail = QVBoxLayout(self.sidebar_rail)
        rail.setContentsMargins(0, 0, 0, 0)
        rail.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        icon_button('board', 'Доски и проекты', self.show_sidebar_boards, rail, color=NAVIGATION['nav_text'])
        icon_button('task', 'Мои задачи', lambda: self.pages.setCurrentWidget(self.my_tasks), rail, color=NAVIGATION['nav_text'])
        icon_button('users', 'Сотрудники', self.users_button.click, rail, color=NAVIGATION['nav_text'])
        side.addWidget(self.sidebar_rail, 1)
        self.sidebar_rail.hide()
        side.addSpacing(14)
        side.addWidget(footer)
        root.addWidget(sidebar)
        surface = QWidget()
        surface.setObjectName('content')
        workspace = QVBoxLayout(surface)
        workspace.setContentsMargins(0, 0, 0, 0)
        workspace.setSpacing(0)
        root.addWidget(surface, 1)
        header = QWidget()
        header.setObjectName('Header')
        header.setAttribute(Qt.WA_StyledBackground, True)
        header.setMinimumHeight(88)
        self.header_layout = top = QHBoxLayout(header)
        top.setContentsMargins(24, 13, 20, 13)
        top.setSpacing(12)
        self.board_title = ElidedLabel()
        self.board_title.setText('Выберите доску')
        self.board_title.setTextFormat(Qt.PlainText)
        self.board_title.setObjectName('BoardName')
        self.board_title.setMinimumWidth(90)
        self.board_title.setMinimumHeight(35)
        self.board_title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        names = QVBoxLayout()
        names.setSpacing(2)
        self.board_breadcrumb = ElidedLabel()
        self.board_breadcrumb.setText('Рабочее пространство')
        self.board_breadcrumb.setObjectName('Breadcrumb')
        self.board_breadcrumb.setTextFormat(Qt.PlainText)
        self.board_breadcrumb.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        names.addWidget(self.board_breadcrumb)
        names.addWidget(self.board_title)
        top.addLayout(names, 2)
        self.view_switch = FitComboBox()
        self.view_switch.setObjectName('ViewSwitch')
        self.view_switch.setAccessibleName('Вид рабочей области')
        self.search = QLineEdit()
        self.search.setPlaceholderText('Номер или заголовок')
        self.search.setAccessibleName('Поиск задач')
        self.search.addAction(symbol_icon('search', color='#718B96'), QLineEdit.LeadingPosition)
        self.search.setMaximumWidth(360)
        self._search_in_header = True
        top.addWidget(self.search, 2)
        self.clear_search_button = icon_button('clear', 'Очистить поиск', self.search.clear, top)
        self.view_switch.setMinimumWidth(150)
        top.addWidget(self.view_switch)
        self.new_task_button = button('Добавить задачу', self.new_task, top, 'primary')
        self.new_task_button.setMinimumWidth(153)
        self.new_task_button.setIcon(symbol_icon('plus', color='#FFFFFF'))
        self.settings_button = icon_button('settings', 'Настройки', self.workspace_menu, top)
        self.notification_button = icon_button('bell', 'Уведомления', self.open_notifications, top)
        self.notification_button.setObjectName('NotificationLauncher')
        self.notification_button.setProperty('symbol', 'bell')
        self.notification_button.setIcon(symbol_icon('bell'))
        self.notification_button.setIconSize(QSize(22, 22))
        self.notification_button.setMinimumWidth(51)
        self.update_notification_button(0)
        self.retry_button = button('Повторить', self.retry_mutation, top)
        self.retry_button.hide()
        workspace.addWidget(header)
        self.narrow_search_row = QWidget()
        self.narrow_search_row.setObjectName('Header')
        self.narrow_search_row.setAttribute(Qt.WA_StyledBackground, True)
        self.narrow_search_layout = QHBoxLayout(self.narrow_search_row)
        self.narrow_search_layout.setContentsMargins(20, 0, 16, 8)
        workspace.addWidget(self.narrow_search_row)
        self.narrow_search_row.hide()
        self.board_tabs = QTabBar()
        self.board_tabs.hide()
        self.board_tabs.currentChanged.connect(self.select_board_tab)
        self.pages = QTabWidget()
        self.pages.tabBar().hide()
        board_page = QWidget()
        self.statistics = StatisticsPage()
        self.my_tasks = MyTasksPage()
        self.my_tasks.opened.connect(self.open_personal_task)
        self.my_tasks.details_requested.connect(self.load_card_details)
        self.list_view = BoardView()
        self.gantt_view = BoardView(timeline=True)
        for view in (self.list_view, self.gantt_view):
            view.opened.connect(self.open_task)
        for page, caption in [(board_page, 'Канбан-доска'), (self.list_view, 'Список'),
                              (self.gantt_view, 'Диаграмма Ганта'), (self.statistics, 'Сводка'),
                              (self.my_tasks, 'Мои задачи')]:
            self.pages.addTab(page, caption)
            self.view_switch.addItem(caption)
        self.uot_page = QWidget()
        uot_layout = QVBoxLayout(self.uot_page)
        uot_layout.setContentsMargins(20, 16, 20, 12)
        uot_header = QHBoxLayout()
        self.uot_info = QLabel('Загрузка задач УОТ…')
        self.uot_info.setObjectName('Muted')
        self.uot_info.setTextFormat(Qt.PlainText)
        self.uot_info.setWordWrap(True)
        uot_header.addWidget(self.uot_info, 1)
        self.uot_project = None
        self.uot_snapshot = None
        self.detail_windows = {}
        uot_layout.addLayout(uot_header)
        uot_controls = QHBoxLayout()
        self.uot_search = QLineEdit()
        self.uot_search.setPlaceholderText('Номер или название')
        self.uot_search.setAccessibleName('Поиск задач УОТ')
        self.uot_search.setClearButtonEnabled(True)
        uot_controls.addWidget(self.uot_search, 1)
        self.uot_kind = FitComboBox()
        self.uot_kind.setAccessibleName('Тип поручения УОТ')
        self.uot_kind.addItems(['Все поручения', *(name for name, _, _ in KINDS), 'Другое'])
        uot_controls.addWidget(self.uot_kind)
        self.uot_overdue = QPushButton('Просрочено')
        self.uot_overdue.setCheckable(True)
        self.uot_overdue.setProperty('variant', 'segment')
        uot_controls.addWidget(self.uot_overdue)
        uot_layout.addLayout(uot_controls)
        self.uot_list = ProjectList(('Номер', 'Задача', 'Статус', 'Срок', 'Исполнитель', 'Приоритет'))
        self.uot_list.setAccessibleName('Мои задачи УОТ')
        self.uot_board = UotBoard()
        self.uot_timeline = UotTimeline()
        self.uot_board.opened.connect(self.open_uot_task)
        self.uot_list.opened.connect(self.open_uot_task)
        self.uot_timeline.opened.connect(self.open_uot_task)
        uot_views = QHBoxLayout()
        uot_views.addStretch(1)
        uot_layout.addLayout(uot_views)
        self.uot_views = display_switch(uot_views, self.uot_board, self.uot_list, uot_layout,
                                        extra=((self.uot_timeline, 'Диаграмма Ганта'),))
        self.uot_search.textChanged.connect(self.render_uot_tasks)
        self.uot_kind.currentIndexChanged.connect(self.render_uot_tasks)
        self.uot_overdue.toggled.connect(self.render_uot_tasks)
        self.pages.addTab(self.uot_page, 'УОТ')
        self.view_switch.currentIndexChanged.connect(self.pages.setCurrentIndex)
        self.pages.currentChanged.connect(
            lambda index: self.view_switch.setCurrentIndex(index) if index < self.view_switch.count() else None)
        self.pages.currentChanged.connect(self.update_navigation)
        self.pages.currentChanged.connect(self.page_changed)
        self.board_content = QStackedWidget()
        self.board_content.addWidget(self.pages)
        self.displayed_boards = {}
        self.board_loading_page = QWidget()
        self.board_loading_page.setObjectName('BoardLoadingPage')
        loading_layout = QVBoxLayout(self.board_loading_page)
        loading_layout.addStretch()
        self.board_loading_sphere = LoadingSphere()
        self.board_loading_sphere.setAccessibleName('Загрузка доски')
        loading_layout.addWidget(self.board_loading_sphere, alignment=Qt.AlignHCenter)
        self.board_loading_message = ti_text('Загрузка доски…', 'Muted')
        self.board_loading_message.setAlignment(Qt.AlignCenter)
        loading_layout.addWidget(self.board_loading_message)
        loading_layout.addStretch()
        self.board_content.addWidget(self.board_loading_page)
        workspace.addWidget(self.board_content, 1)
        board_layout = QVBoxLayout(board_page)
        board_layout.setContentsMargins(0, 0, 0, 0)
        self.project_sections = QTabWidget()
        self.project_sections.setObjectName('ProjectSections')
        tab_bar = self.project_sections.tabBar()
        tab_bar.setObjectName('ProjectSectionTabs')
        tab_bar.setAccessibleName('Разделы проектной доски')
        tab_bar.setExpanding(False)
        tab_bar.setUsesScrollButtons(True)
        tab_bar.setElideMode(Qt.ElideRight)
        tab_bar.hide()
        self.project_sections_board = None
        board_layout.addWidget(self.project_sections)
        self.project_sync_status = QLabel()
        self.project_sync_status.setObjectName('Muted')
        self.project_sync_status.setTextFormat(Qt.PlainText)
        self.project_sync_status.setWordWrap(True)
        self.project_sync_status.setContentsMargins(20, 1, 20, 5)
        board_layout.addWidget(self.project_sync_status)
        self.project_sync_status.hide()
        self.project_sync = {}
        current_work = QWidget()
        self.project_sections.addTab(current_work, 'Текущие работы')
        self.identification_page = IdentificationPage(self.refresh_identification, self.refresh_identification_card,
                                                      self.open_identification_card, self.open_board_ti)
        self.project_sections.addTab(self.identification_page, 'ИД')
        self.bugzilla_page = BugzillaPage(lambda: self.export_bugzilla_bug(mode='bulk'), self.open_bugzilla_card,
                                          self.open_bugzilla_page, self.comment_bugzilla_bug, self.can_comment_bug)
        self.bugzilla_progress.connect(self.bugzilla_page.set_progress, Qt.QueuedConnection)
        self.project_sections.addTab(self.bugzilla_page, 'Баги')
        self.project_summary = ProjectSummaryPage()
        self.summary_request = 0
        self.project_summary.requested.connect(lambda period: self.load_project_summary(period, foreground=True))
        self.project_summary.bug_report_requested.connect(self.open_bug_analysis_report)
        self.project_sections.addTab(self.project_summary, 'Сводка')
        for index, name in enumerate(('board', 'doc', 'bug')):
            self.project_sections.setTabIcon(index, symbol_icon(name, color='#718B96'))
        self.project_sections.currentChanged.connect(self.project_section_changed)
        content = QVBoxLayout(current_work)
        content.setContentsMargins(20, 11, 20, 12)
        content.setSpacing(10)
        self.board_sync_actions = QWidget()
        self.board_sync_actions.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        sync_actions = QHBoxLayout(self.board_sync_actions)
        sync_actions.setContentsMargins(0, 0, 0, 0)
        sync_actions.setSpacing(8)
        sync_actions.setAlignment(Qt.AlignRight)
        self.import_sppi_button = button('Выгрузить', self.import_sppi_ti, sync_actions)
        set_symbol(self.import_sppi_button, 'download')
        self.import_sppi_button.setToolTip('Проверить проект СППИ, добавить новые ТИ и обновить загруженные')
        self.refresh_ti_button = icon_button('refresh', 'Обновить уже добавленные ТИ по их ID в Redmine',
                                             self.refresh_workspace, sync_actions)
        for control in (self.identification_page.refresh_button, self.bugzilla_page.refresh_button):
            control.setProperty('variant', 'icon')
            control.setIconSize(QSize(18, 18))
            sync_actions.addWidget(control)
        self.uot_refresh_button = icon_button('refresh', 'Обновить задачи УОТ из Redmine', self.refresh_uot, sync_actions)
        self.board_refresh_button = icon_button('refresh', 'Обновить текущий раздел', self.refresh_visible_section,
                                                sync_actions)
        self.board_sync_actions.hide()
        top.insertWidget(top.indexOf(self.settings_button), self.board_sync_actions)
        toolbar = QWidget()
        toolbar.setObjectName('WorkspaceToolbar')
        toolbar.setAttribute(Qt.WA_StyledBackground, True)
        self.board_toolbar = QBoxLayout(QBoxLayout.LeftToRight, toolbar)
        self.board_toolbar.setContentsMargins(0, 2, 0, 2)
        self.board_toolbar.setSpacing(8)
        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.board_toolbar.addLayout(filters, 1)
        board_actions = QHBoxLayout()
        board_actions.setSpacing(8)
        board_actions.setAlignment(Qt.AlignRight)
        self.board_toolbar.addLayout(board_actions)
        self.assignee_filter = FitComboBox()
        self.assignee_filter.addItem('Все исполнители', '')
        self.assignee_filter.setAccessibleName('Фильтр по исполнителю')
        self.assignee_filter.setMaximumWidth(192)
        self.label_filter = FitComboBox()
        self.label_filter.addItem('Все стикеры', '')
        self.label_filter.setAccessibleName('Фильтр по стикеру')
        self.label_filter.setMaximumWidth(148)
        filters.addWidget(self.assignee_filter)
        filters.addWidget(self.label_filter)
        self.filter_toggle = button('Фильтры', lambda: self.advanced_filters.setVisible(not self.advanced_filters.isVisible()), filters)
        set_symbol(self.filter_toggle, 'filter')
        self.saved_filter_button = button('Наборы фильтров', self.saved_filter_menu, filters)
        set_symbol(self.saved_filter_button, 'bookmark')
        filters.addStretch()
        self.archive_ti_button = icon_button('archive', 'Показать архив ТИ', lambda: self.archive_filter.toggle(), board_actions)
        self.archive_ti_button.setCheckable(True)
        content.addWidget(toolbar)
        self.filter_message = QLabel()
        self.filter_message.setWordWrap(True)
        self.filter_message.setTextFormat(Qt.PlainText)
        self.filter_message.hide()
        content.addWidget(self.filter_message)
        self.advanced_filters = QWidget()
        advanced_layout = QVBoxLayout(self.advanced_filters)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        advanced = QHBoxLayout()
        self.quick = FitComboBox()
        self.quick.addItems(['Все задачи', 'Мои задачи', 'Просроченные', 'Без исполнителя'])
        advanced.addWidget(self.quick)
        self.priority_filter = PriorityCombo()
        self.priority_filter.insertItem(0, 'Все приоритеты')
        self.priority_filter.setCurrentIndex(0)
        advanced.addWidget(self.priority_filter)
        self.archive_filter = QCheckBox('Архив')
        advanced.addWidget(self.archive_filter)
        self.archive_filter.toggled.connect(self.archive_ti_button.setChecked)
        advanced.addStretch()
        advanced_layout.addLayout(advanced)
        deadlines = QHBoxLayout()
        self.due_from = DateField(caption='Срок с')
        self.due_to = DateField(caption='по')
        deadlines.addWidget(self.due_from)
        deadlines.addWidget(self.due_to)
        button('Сбросить', self.reset_filters, deadlines)
        advanced_layout.addLayout(deadlines)
        self.advanced_filters.hide()
        content.addWidget(self.advanced_filters)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.ti_list_view = BoardView()
        self.ti_list_view.opened.connect(self.open_task)
        self.ti_listing_data = ([], [])
        self.project_work_views = display_switch(board_actions, self.scroll, self.ti_list_view, content)
        self.project_work_views.currentChanged.connect(self.render_ti_list)
        self.sppi_log_board = None
        self.sppi_log_lines = [ElidedLabel() for _ in range(4)]
        self.sppi_log = QWidget()
        self.sppi_log.setAccessibleName('Журнал проверки ТИ')
        log_layout = QVBoxLayout(self.sppi_log)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_layout.setSpacing(2)
        log_header = QHBoxLayout()
        heading = QLabel('Последние строки выгрузки')
        heading.setObjectName('SectionTitle')
        log_header.addWidget(heading, 1)
        download = button('Скачать CSV', self.export_sppi_log, log_header)
        set_symbol(download, 'download')
        log_layout.addLayout(log_header)
        for line in self.sppi_log_lines:
            line.setObjectName('Muted')
            line.setTextFormat(Qt.PlainText)
            line.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            line.hide()
            log_layout.addWidget(line)
        self.sppi_log.hide()
        content.addWidget(self.sppi_log)
        self.sppi_progress.connect(self.show_sppi_progress, Qt.QueuedConnection)
        self.sppi_card_saved.connect(self.refresh_sppi_board, Qt.QueuedConnection)
        self.workspace_footer = statusbar = QWidget()
        statusbar.setObjectName('WorkspaceFooter')
        statusbar.setAttribute(Qt.WA_StyledBackground, True)
        status_layout = QHBoxLayout(statusbar)
        status_layout.setContentsMargins(24, 1, 16, 1)
        status_layout.setSpacing(8)
        statusbar.setMinimumHeight(38)
        self.workspace_status = QLabel('Подключение…')
        self.workspace_status.setObjectName('WorkspaceContext')
        status_layout.addWidget(self.workspace_status)
        self.auto_refresh_indicator = QWidget(statusbar)
        indicator_layout = QHBoxLayout(self.auto_refresh_indicator)
        indicator_layout.setContentsMargins(0, 0, 0, 0)
        indicator_layout.setSpacing(4)
        self.auto_refresh_sphere = LoadingSphere()
        indicator_layout.addWidget(self.auto_refresh_sphere)
        self.auto_refresh_label = QLabel('Идет фоновое обновление')
        self.auto_refresh_label.setObjectName('WorkspaceFooterStatus')
        indicator_layout.addWidget(self.auto_refresh_label)
        status_layout.addWidget(self.auto_refresh_indicator)
        self.auto_refresh_indicator.hide()
        self.auto_refresh_started.connect(self.show_auto_refresh_indicator, Qt.QueuedConnection)
        self.status = QuietStatus()
        self.status.setObjectName('WorkspaceFooterStatus')
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        status_layout.addWidget(self.status, 1)
        self.write_wait_label = QLabel('Ожидание операции с более высоким приоритетом…')
        self.write_wait_label.setObjectName('WorkspaceFooterStatus')
        self.write_wait_label.setWordWrap(True)
        self.write_wait_label.hide()
        status_layout.addWidget(self.write_wait_label, 1)
        self.waiting_writes = 0
        self.write_wait_changed.connect(self.show_write_wait, Qt.QueuedConnection)
        self.workspace_status.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        status_layout.addStretch()
        self.board_chat_button = icon_button('chat', 'Чат доски', lambda: self.messenger.open_chat(),
                                             status_layout, color='#FFFFFF')
        self.board_chat_button.setObjectName('ChatLauncher')
        self.board_chat_button.setMinimumWidth(34)
        self.board_chat_button.setFixedHeight(34)
        self.board_chat_button.hide()
        self.theme_icon = icon_button('sun' if self.theme_button.isChecked() else 'moon',
                                      'Переключить тему', self.theme_button.click, status_layout)
        workspace.addWidget(statusbar)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.timeout.connect(self.refresh)
        self.search.textChanged.connect(self.filters_changed)
        self.assignee_filter.currentIndexChanged.connect(self.filters_changed)
        self.label_filter.currentIndexChanged.connect(self.filters_changed)
        self.due_from.changed.connect(self.filters_changed)
        self.due_to.changed.connect(self.filters_changed)
        self.quick.currentIndexChanged.connect(self.filters_changed)
        self.priority_filter.currentIndexChanged.connect(self.filters_changed)
        self.archive_filter.toggled.connect(self.filters_changed)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(5000)
        self.auto_refresh_minutes = 0
        self.auto_refresh_running = False
        self.auto_refresh_redmine = False
        self.auto_refresh_timer = QTimer(self)
        self.auto_refresh_timer.timeout.connect(self.poll_auto_refresh)
        self.auto_refresh_timer.start(15000)
        self.kris_queue_timer = QTimer(self)
        self.kris_queue_timer.timeout.connect(self.poll_kris_queue)
        self.kris_queue_timer.start(15000)
        self.card_lists = []
        self.messenger = Messenger(self)
        self.board_chats = {None: self.messenger}
        self.notifications = Notifications(self)
        self.private_chats.incoming_message.connect(self.notifications.observe_private)
        self.loading_overlay = LoadingOverlay(self)
        self.restart_requested = False
        self.restart_monitor = ClientRestart(self, restart_started_at) if restart_started_at is not None else None
        QApplication.instance().installEventFilter(self)
        self.connect_store()

    def activate_detail_window(self, key):
        dialog = self.detail_windows.get(key)
        if dialog is not None:
            if dialog.isMinimized():
                dialog.showNormal()
            dialog.raise_()
            dialog.activateWindow()
        return dialog

    def show_detail_window(self, key, dialog):
        self.detail_windows[key] = dialog

        def closed():
            if self.detail_windows.get(key) is dialog:
                del self.detail_windows[key]
            dialog.deleteLater()

        dialog.finished.connect(closed)
        dialog.setWindowModality(Qt.NonModal)
        if key[0] in ('ti', 'identification', 'bug', 'uot'):
            self.show_card_window(dialog)
        else:
            dialog.show()

    @staticmethod
    def show_card_window(dialog):
        animation = QPropertyAnimation(dialog, b'windowOpacity', dialog)
        animation.setObjectName('CardOpeningAnimation')
        animation.setDuration(160)
        animation.setStartValue(0.55)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QEasingCurve.OutCubic)
        dialog.setWindowOpacity(animation.startValue())
        dialog.show()
        animation.start(QAbstractAnimation.DeleteWhenStopped)

    def work_with_loading(self, fn, callback, message, *, owner=None, progress=None):
        target = self if owner is None or sip.isdeleted(owner) else owner
        overlay = getattr(target, 'loading_overlay', None)
        if overlay is None:
            overlay = target.loading_overlay = LoadingOverlay(target)
        token = overlay.begin(message)
        if target is self:
            self.workspace_page.setEnabled(False)

        def advance(text):
            if not sip.isdeleted(overlay):
                overlay.set_message(token, text)

        if progress is not None:
            progress.connect(advance, Qt.QueuedConnection)

        def done(result, error):
            if progress is not None:
                progress.disconnect(advance)
            if not sip.isdeleted(overlay):
                overlay.end(token)
                if target is self and not overlay.operations:
                    self.workspace_page.setEnabled(True)
            callback(result, error)

        self.work(fn, done)

    def show_write_wait(self, store, waiting):
        if self.store is store:
            self.waiting_writes += 1 if waiting else -1
            active = self.waiting_writes > 0
            self.write_wait_label.setVisible(active)
            self.loading_overlay.set_write_wait(self.write_wait_label.text() if active else '')

    def eventFilter(self, watched, event):
        if event.type() in (
                QEvent.KeyPress, QEvent.KeyRelease, QEvent.Shortcut, QEvent.ShortcutOverride,
                QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick,
                QEvent.Wheel, QEvent.ContextMenu, QEvent.TouchBegin):
            widget = watched
            while widget is not None and not isinstance(widget, QWidget):
                widget = widget.parent()
            window = QWidget.window(widget) if widget is not None else None
            overlay = getattr(window, 'loading_overlay', None)
            if self.bugzilla_loading and self.loading_overlay.operations:
                owner = window
                while owner is not None and owner is not self:
                    owner = owner.parentWidget()
                if owner is self:
                    overlay = self.loading_overlay
            if overlay is not None and overlay.operations:
                event.accept()
                return True
        if event.type() in (QEvent.KeyPress, QEvent.MouseButtonPress, QEvent.Wheel, QEvent.TouchBegin):
            widget = watched
            while isinstance(widget, QWidget):
                if widget is self:
                    self.record_activity()
                    break
                widget = widget.parentWidget()
        return super().eventFilter(watched, event)

    def record_activity(self):
        if self.store is None or self.access_restricted:
            return
        if self.activity_timer.isValid() and self.activity_timer.elapsed() < ACTIVITY_INTERVAL_SECONDS * 1000:
            return
        self.activity_timer.start()
        QThreadPool.globalInstance().start(Job(self.store.record_activity))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, 'search'):
            return
        if hasattr(self, 'messenger'):
            self.messenger.reposition()
        self.reflow_board_toolbar()
        wide = self.width() >= 1200
        if wide != getattr(self, '_search_in_header', False):
            self._search_in_header = wide
            if wide:
                self.header_layout.insertWidget(1, self.search, 2)
                self.header_layout.insertWidget(2, self.clear_search_button)
                self.header_layout.addWidget(self.retry_button)
            else:
                self.narrow_search_layout.addWidget(self.search, 1)
                self.narrow_search_layout.addWidget(self.clear_search_button)
                self.narrow_search_layout.addWidget(self.retry_button)
            self.search.setMaximumWidth(360 if wide else 16777215)
            self.header_layout.setSpacing(12 if wide else 8)
            self.narrow_search_row.setVisible(not wide and not self.summary_visible()
                                              and self.pages.currentWidget() not in (self.my_tasks, self.uot_page))

    def reflow_board_toolbar(self):
        filters, actions = (self.board_toolbar.itemAt(index).layout() for index in range(2))
        margins = self.board_toolbar.parentWidget().parentWidget().layout().contentsMargins()
        available = self.width() - self.sidebar.width() - margins.left() - margins.right()
        needed = filters.minimumSize().width() + actions.minimumSize().width() + self.board_toolbar.spacing()
        direction = QBoxLayout.TopToBottom if needed > available else QBoxLayout.LeftToRight
        if self.board_toolbar.direction() != direction:
            self.board_toolbar.setDirection(direction)

    def update_navigation(self, index=None):
        uot = self.pages.currentWidget() is self.uot_page
        personal = uot or self.pages.currentWidget() is self.my_tasks
        show_search = not personal and not self.summary_visible()
        self.search.setVisible(show_search)
        self.clear_search_button.setVisible(show_search)
        self.narrow_search_row.setVisible(not self._search_in_header and show_search)
        self.report_nav.setChecked(self.pages.currentWidget() is self.statistics)
        board_node = self.board_items.get(self.board_id)
        node = self.uot_item if uot else self.my_tasks_item if personal else board_node
        title = node.text(0) if node is not None else 'Выберите доску'
        if node is not None and self.board_tree.currentItem() is not node:
            self.board_tree.setCurrentItem(node)
        project_board = self.board_id if board_node is not None and board_node.parent().parent() is not None else None
        if not personal and project_board:
            self.board_breadcrumb.setText('Проекты  ›  ' + board_node.parent().text(0))
            self.board_title.setText(board_node.text(0))
        else:
            self.board_breadcrumb.setText('Личное' if personal or
                                          (board_node is not None and board_node.parent().indexOfChild(self.my_tasks_item) >= 0)
                                          else 'Рабочие доски')
            self.board_title.setText(title)
        context = 'Redmine' if uot else 'Redmine и Bugzilla' if project_board and not personal else 'Рабочее пространство'
        self.workspace_status.setText(context if self.store else 'Подключение…')
        if project_board != self.project_sections_board:
            self.project_sections_board = project_board
            self.project_summary.set_project(board_node.parent().text(0) if project_board else None)
            self.sppi_log.setVisible(project_board is not None and project_board == self.sppi_log_board)
            self.identification_page.show_cards(None, '', None)
            self.render_bugzilla_cards()
            self.project_sections.setCurrentIndex(0)
            self.project_sections.tabBar().setVisible(project_board is not None)
        self.render_project_sync()
        self.update_board_controls()

    def render_project_sync(self):
        project = self.project_sections_board
        visible = project is not None and project == self.board_id and self.pages.currentIndex() == 0
        self.project_sync_status.setVisible(visible)
        if not visible:
            return
        stamps = self.project_sync.get(project, {})
        values = [f'{label}: ' + (date_text(stamps[source], True, self.timezone) if source in stamps else '—')
                  for source, label in (('ti', 'ТИ'), ('id', 'ИД'), ('bugs', 'Баги'))]
        self.project_sync_status.setText('Последнее обновление · ' + '  |  '.join(values))

    def project_section_changed(self):
        self.update_navigation()
        self.generation += 1
        self.debounce.start(0)
        if self.summary_visible():
            self.load_project_summary()

    def summary_visible(self):
        return self.pages.currentIndex() == 0 and self.project_sections.currentWidget() is self.project_summary

    def load_project_summary(self, period=None, *, foreground=False):
        if not self.summary_visible() or not self.store or self.access_restricted:
            return
        store, board_id = self.store, self.board_id
        if board_id is None or board_id != self.project_sections_board:
            return
        page = self.project_summary
        period = page.period if period is None else period
        self.summary_request += 1
        request = self.summary_request
        page.loading()
        config_base = self.redmine_config_base()
        has_bugzilla = bool(self.bugzilla_config['url'])

        def read():
            employees, warning = [], ''
            if has_bugzilla:
                try:
                    employees = installation.load_bugzilla_employees(config_base)
                    if not bugzilla.employee_scope(employees)[0]:
                        warning = 'Добавьте сотрудников в employees_bugs.json.'
                except ValueError as error:
                    warning = str(error)
            return summarize_project(*store.project_summary_data(board_id, employees), period), warning

        def done(result, error):
            if (request != self.summary_request or not self.summary_visible() or self.store is not store
                    or self.board_id != board_id or self.access_restricted):
                return
            if isinstance(error, AccessRestricted):
                self.set_access_restricted(True, error.screen_message)
            elif error:
                page.fail(error_text(error))
            else:
                stats, warning = result
                page.update_results(stats)
                stamp = dt.datetime.now(dt.timezone.utc).isoformat()
                page.hint.setText(page.hint.text() + '\nПоследний расчёт: ' + date_text(stamp, True, self.timezone))
                if warning:
                    page.hint.setText(page.hint.text() + '\nСводка по багам недоступна. ' + warning)

        if foreground:
            self.work_with_loading(read, done, 'Расчёт сводки проекта…')
        else:
            self.work(read, done)

    def open_bug_analysis_report(self):
        store, board_id, config = self.store, self.board_id, self.bugzilla_config
        if not store or self.access_restricted or board_id is None or board_id != self.project_sections_board:
            return
        if not config['url'] or not config['domain']:
            self.status.setText('Укажите адрес и домен Bugzilla в «Настройки → Интеграции → Подключение…».')
            return
        dialog = BugAnalysisReport(self)
        dialog.setWindowTitle('Отчёт по анализу багов · ' + self.board_items[board_id].parent().text(0))

        def fetch(start, end):
            login = self.bugzilla_login_for(config)
            scope = config['url'], login
            epoch = self.password_epochs['bugzilla']
            credentials = self.prompt_bugzilla_export(login, self.bugzilla_password(scope), 'bulk')
            if credentials is None:
                return
            _, password, remember = credentials
            dialog.set_loading(True)

            def read():
                context = store.bug_report_context(board_id, config)
                project, timezone = context
                zone = QTimeZone(timezone.encode('utf-8'))
                if not zone.isValid():
                    zone = QTimeZone.utc()
                employees = installation.load_bugzilla_employees(self.redmine_config_base())
                rows = bugzilla.department_comments(config['url'], project, employees, config['domain'], start, end,
                                                   lambda stamp: creation_day(stamp, zone), login=login, password=password)
                if store.bug_report_context(board_id, config) != context:
                    raise ValueError('Настройки проекта изменились. Повторите загрузку.')
                return rows, timezone

            def done(result, error):
                if sip.isdeleted(dialog) or not dialog.isVisible() or self.store is not store or self.access_restricted:
                    return
                dialog.set_loading(False)
                if error:
                    if isinstance(error, bugzilla.BugzillaAuthError):
                        self.reject_bugzilla_password(scope, password)
                    if isinstance(error, AccessRestricted):
                        self.set_access_restricted(True, error.screen_message)
                        return
                    if isinstance(error, AccessDenied):
                        dialog.set_results([], start, end, 'UTC')
                    dialog.status.setText(error_text(error))
                    return
                self.bugzilla_session = (*scope, password)
                rows, timezone = result
                dialog.set_results(rows, start, end, timezone)
                if remember:
                    dialog.status.setText(dialog.status.text() + self.remember_password('bugzilla', epoch, *scope, password))

            self.work(read, done)

        dialog.requested.connect(fetch)
        dialog.exec_()
        dialog.deleteLater()

    def update_board_controls(self):
        empty_section = self.pages.currentIndex() == 0 and self.project_sections.currentIndex() != 0
        uot = self.pages.currentWidget() is self.uot_page
        self.view_switch.setVisible(not uot and not (self.pages.currentIndex() == 0 and
                                                    self.project_sections_board == self.board_id and self.board_id is not None))
        permissions = getattr(self, 'permissions', {})
        project = self.project_sections_board == self.board_id and self.board_id is not None
        can_create = permissions.get('sync_integrations' if project else 'create', False)
        current_work = self.pages.currentIndex() == 0 and not empty_section
        self.new_task_button.setVisible(not empty_section and self.pages.currentWidget() not in (self.my_tasks, self.uot_page))
        board_pending = self.board_content.currentWidget() is self.board_loading_page
        self.new_task_button.setEnabled(not board_pending and can_create and bool(self.board_id) and (current_work or not project))
        self.archive_ti_button.setVisible(project and current_work)
        self.archive_ti_button.setChecked(self.archive_filter.isChecked())
        for control in self.project_work_views.view_controls:
            control.setVisible(project and current_work)
        self.reflow_board_toolbar()
        ready = not self.mutating and not self.pending_action
        can_sync = permissions.get('sync_integrations', False)
        section = self.project_sections.currentWidget() if project and self.pages.currentIndex() == 0 else None
        refresh_controls = (
            (self.import_sppi_button, project and current_work and not board_pending),
            (self.refresh_ti_button, project and current_work and not board_pending),
            (self.identification_page.refresh_button, section is self.identification_page and not board_pending),
            (self.bugzilla_page.refresh_button, section is self.bugzilla_page and not board_pending),
            (self.uot_refresh_button, uot and can_sync),
            (self.board_refresh_button, self.store is not None and not uot and (
                board_pending or section is None or section is self.project_summary)),
        )
        for control, visible in refresh_controls:
            control.setVisible(visible)
        self.board_sync_actions.setVisible(any(visible for _, visible in refresh_controls))
        self.uot_refresh_button.setEnabled(can_sync and ready and bool(self.uot_project))
        self.refresh_ti_button.setEnabled(ready and not board_pending)
        self.import_sppi_button.setEnabled(ready and not board_pending and can_create)
        self.board_refresh_button.setEnabled(ready)

    def apply_menu_permissions(self, menu):
        permissions = getattr(self, 'permissions', {})
        for action in menu.actions():
            if action.isCheckable() or action.isSeparator():
                continue
            text = action.text()
            if text in ('Роли сотрудников', 'Набор стандартных стикеров…', 'Резервная копия', 'Часовой пояс…', 'Проект поиска оснований…',
                        'Проект СППИ…', 'Проект УОТ…', 'Исключения выгрузки УОТ…', 'Автообновление досок…',
                        'Перезапустить у всех'):
                action.setEnabled(permissions.get('admin', False))
            elif text == 'Выгрузить баг из Bugzilla…':
                action.setEnabled(self.store is not None and not self.access_restricted and not self.bugzilla_loading)
            elif text == 'Открыть рабочие доски в HTML':
                action.setEnabled(self.store is not None and not self.access_restricted and not self.html_exporting)
            elif text == 'Подключение…':
                action.setEnabled((self.store is None and self.installation_base is not None)
                                  or permissions.get('admin', False))
            elif text == 'Создать доску':
                action.setEnabled(bool(permissions))
            elif text == 'Участники доски':
                action.setEnabled(bool(self.board_id) and permissions.get('manage', False) and permissions.get('share', False))
            elif text != 'Обновить':
                action.setEnabled(bool(self.board_id) and permissions.get('manage', False))

    def open_access(self, board_id=None):
        if not self.store:
            return
        dialog = AccessDialog(self.store, board_id, self)
        dialog.changed.connect(self.refresh)
        dialog.exec_()

    def open_work_boards_html(self):
        store = self.store
        if store is None or self.access_restricted or self.html_exporting:
            return
        output = shared_html_path(store.db, store.login)
        self.html_exporting = True
        self.status.setText('Подготовка рабочих досок для браузера…')

        def done(_, error):
            self.html_exporting = False
            if self.store is not store or self.access_restricted:
                return
            if isinstance(error, AccessRestricted):
                self.set_access_restricted(True, error.screen_message)
            elif error:
                self.status.setText('Не удалось подготовить HTML. ' + error_text(error))
            elif QDesktopServices.openUrl(QUrl.fromLocalFile(str(output))):
                self.status.setText('Рабочие доски открыты в браузере.')
            else:
                self.status.setText(f'Откройте готовый HTML вручную. {output}')

        self.work(lambda: export_work_boards(store.db, store.login, output), done)

    def workspace_menu(self):
        menu = QMenu(self)
        action = menu.addAction
        alerts, spelling, background = self.notifications.add_settings(menu)
        theme = action('Тёмная тема')
        theme.setCheckable(True)
        theme.setChecked(self.theme_button.isChecked())
        theme.toggled.connect(lambda dark: self.theme_button.click() if dark != self.theme_button.isChecked() else None)
        board_actions = [
            action('Участники доски', lambda: self.open_access(self.board_id)),
            action('Колонки доски', self.edit_columns),
            action('Метки доски', lambda: self.open_catalog('labels')),
            action('Переименовать доску', lambda: self.board_action('rename')),
            action('Архивировать доску', lambda: self.board_action('archive')),
        ]
        project_actions = []
        if self.board_id is not None and self.project_sections_board == self.board_id:
            project_actions = [
                action('Проект поиска оснований…', self.edit_basis_project),
                action('Проект СППИ…', self.edit_sppi_project),
            ]
        board = self.boards_list.currentItem()
        board_name = board.text() if board is not None else 'Текущая доска'
        kris_delegation = action('Делегирование создания КРИС ТИ…', self.edit_kris_delegation)
        kris_login = action('Вход Redmine для очереди…', self.edit_kris_queue_login)
        categories = (
            ('Общие', (
                ('Оформление и ввод', (theme, spelling)),
                ('Поведение окна', (background,)),
            )),
            ('Уведомления', (('', alerts),)),
            ('Доска', (
                (board_name, board_actions),
                ('Просмотр и обновление', (action('Обновить', self.refresh_workspace),
                                          action('Открыть рабочие доски в HTML', self.open_work_boards_html))),
            )),
            ('Интеграции', (
                ('Подключение и синхронизация', (action('Подключение…', self.open_connection_settings),
                                               action('Автообновление досок…', self.edit_auto_refresh))),
                (board_name, project_actions),
                ('УОТ', (action('Проект УОТ…', self.edit_uot_project),
                         action('Исключения выгрузки УОТ…', self.edit_uot_exclusions))),
                ('Bugzilla', (action('Выгрузить баг из Bugzilla…', self.export_bugzilla_bug),)),
            )),
            ('Администрирование', (
                ('Сотрудники', (action('Роли сотрудников', lambda: self.open_access()),)),
                ('Рабочее пространство', (action('Часовой пояс…', self.change_timezone),
                                          action('Набор стандартных стикеров…', self.open_sticker_pack),
                                          action('Резервная копия', self.backup),
                                          action('Перезапустить у всех', self.request_workspace_restart))),
            )),
            ('История создания КРИС ТИ', (
                ('', (kris_delegation, kris_login)),
            )),
        )
        self.apply_menu_permissions(menu)
        permissions = getattr(self, 'permissions', {})
        kris_delegation.setEnabled(permissions.get('sync_integrations', False))
        kris_login.setEnabled(permissions.get('sync_integrations', False) and not permissions.get('admin', False))

        dialog = QDialog(self)
        dialog.setWindowTitle('Настройки')
        screen = self.screen().availableGeometry()
        dialog.resize(min(1500, screen.width() - 32), min(900, screen.height() - 40))
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 16, 20, 16)
        heading = QLabel('Настройки')
        heading.setObjectName('Heading')
        layout.addWidget(heading)
        tabs = QTabWidget()
        settings_tabs = tabs.tabBar()
        settings_tabs.setObjectName('WorkspaceSettingsTabs')
        settings_tabs.setAccessibleName('Разделы настроек')
        settings_tabs.setExpanding(False)
        settings_tabs.setUsesScrollButtons(True)
        settings_tabs.setElideMode(Qt.ElideNone)
        layout.addWidget(tabs, 1)
        selected = None

        def choose(item):
            nonlocal selected
            selected = item
            dialog.accept()

        for title, groups in categories:
            available = [(name, [item for item in items if item.isEnabled()]) for name, items in groups]
            if not any(items for _, items in available):
                continue
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            content = QWidget()
            content.setObjectName('scrollBody')
            actions = QVBoxLayout(content)
            actions.setContentsMargins(2, 14, 8, 8)
            actions.setSpacing(6)
            for name, items in available:
                if not items:
                    continue
                if actions.count():
                    actions.addSpacing(10)
                if name:
                    actions.addWidget(ti_text(name, 'SectionTitle'))
                for item in items:
                    if item.isCheckable():
                        control = QCheckBox(item.text())
                        control.setChecked(item.isChecked())
                        control.toggled.connect(item.setChecked)
                        actions.addWidget(control)
                    else:
                        button(item.text(), lambda _=False, item=item: choose(item), actions, 'settings')
            history = title == 'История создания КРИС ТИ' and self.store is not None
            if history:
                history_panel, load_history = self.kris_history_panel()
                actions.addWidget(history_panel, 1)
            else:
                actions.addStretch()
            scroll.setWidget(content)
            index = tabs.addTab(scroll, title)
            if history:
                tabs.currentChanged.connect(lambda current, page=index, load=load_history: load() if current == page else None)
            if title == getattr(self, 'last_settings_tab', ''):
                tabs.setCurrentIndex(index)

        close = QHBoxLayout()
        close.addStretch()
        button('Закрыть', dialog.reject, close)
        layout.addLayout(close)
        dialog.exec_()
        self.last_settings_tab = tabs.tabText(tabs.currentIndex())
        dialog.deleteLater()
        if selected is not None:
            selected.trigger()
        menu.deleteLater()

    def open_sticker_pack(self):
        if not self.store or self.access_restricted or not self.permissions.get('admin', False):
            return
        dialog = StickerPackDialog(self.store, self.work, self, manage=True)
        dialog.exec_()
        dialog.deleteLater()

    def open_avatar_settings(self):
        store = self.store
        if store is None or self.access_restricted:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Мой профиль')
        dialog.setMinimumWidth(320)
        layout = QVBoxLayout(dialog)
        profile = QHBoxLayout()
        preview = QLabel()
        preview.setFixedSize(64, 64)
        preview.setAlignment(Qt.AlignCenter)
        profile.addWidget(preview)
        description = QLabel()
        description.setTextFormat(Qt.PlainText)
        description.setWordWrap(True)
        profile.addWidget(description, 1)
        layout.addLayout(profile)
        actions = QHBoxLayout()
        choose_button = QPushButton('Выбрать фото…')
        remove_button = QPushButton('Удалить аватар')
        actions.addWidget(choose_button)
        actions.addWidget(remove_button)
        layout.addLayout(actions)
        status = QuietStatus()
        status.setWordWrap(True)
        layout.addWidget(status)
        if self.saved_passwords.available:
            for service, label in (('redmine', 'Redmine'), ('bugzilla', 'Bugzilla')):
                forget = QPushButton(f'Забыть пароль {label}')
                forget.clicked.connect(lambda checked=False, service=service, label=label:
                                       status.setText(self.forget_password(service, label)))
                layout.addWidget(forget)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        current = None
        finished = False

        def update_preview():
            if current:
                pixmap = QPixmap.fromImage(avatar_image(current))
                preview.setPixmap(pixmap.scaled(preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
            else:
                preview.clear()
            preview.setAccessibleName('Текущий аватар' if current else 'Аватар отсутствует')
            name = self.profile_snapshot[0] if self.profile_snapshot else store.login
            description.setText(name + ('\nФото профиля' if current else '\nАватар не добавлен'))

        def run(action, *, saving=False):
            choose_button.setEnabled(False)
            remove_button.setEnabled(False)
            status.setText('Сохранение…' if saving else 'Загрузка…')

            def done(result, error):
                nonlocal current
                if self.store is not store:
                    return
                if isinstance(error, AccessRestricted):
                    self.set_access_restricted(True, error.screen_message)
                    return
                if saving and error is None:
                    self.update_profile_button(self.profile_snapshot[0] if self.profile_snapshot else store.login, result)
                    self.refresh()
                    self.messenger.poll()
                    for task in self.dialogs:
                        task.refresh_extras()
                if finished:
                    return
                if error is None:
                    current = result
                    update_preview()
                choose_button.setEnabled(True)
                remove_button.setEnabled(bool(current))
                status.setText(error_text(error) if error else ('Сохранено' if saving else ''))

            self.work(action, done)

        def choose():
            name, _ = QFileDialog.getOpenFileName(dialog, 'Выберите фото профиля', '',
                                                  'Изображения (*.png *.jpg *.jpeg *.webp)')
            if not name:
                return

            def save():
                with Path(name).open('rb') as source:
                    return store.set_avatar(source.read(MAX_SOURCE + 1))

            run(save, saving=True)

        choose_button.clicked.connect(choose)
        remove_button.clicked.connect(lambda: run(lambda: store.set_avatar(None), saving=True))
        update_preview()
        run(store.own_avatar)
        dialog.exec_()
        finished = True
        dialog.deleteLater()

    def update_profile_button(self, name, image):
        permissions = getattr(self, 'permissions', {})
        role = ('Администратор' if permissions.get('admin') else
                'Менеджер' if permissions.get('create_board') else 'Сотрудник')
        if (name, image) == self.profile_snapshot and role == getattr(self, 'profile_role', None):
            return
        self.profile_snapshot = (name, image)
        self.profile_role = role
        metrics = self.profile_button.fontMetrics()
        available_width = max(0, self.profile_button.width() - self.profile_button.iconSize().width() - 24)
        display = '' if self.sidebar.width() < 100 else '\n'.join(
            metrics.elidedText(line, Qt.ElideRight, available_width) for line in (name, role))
        self.profile_button.setText(display.replace('&', '&&'))
        self.profile_button.setToolTip(name + '\nОткрыть настройки профиля')
        self.profile_button.setIcon(QIcon(QPixmap.fromImage(avatar_image(image))) if image
                                    else symbol_icon('users', color=NAVIGATION['nav_text']))
        self.profile_button.setEnabled(True)

    def export_bugzilla_bug(self, *, mode='single'):
        store = self.store
        if store is None or self.access_restricted or self.bugzilla_loading:
            return
        board_id = self.project_sections_board if self.project_sections_board == self.board_id else None
        if mode != 'single':
            node = self.board_items.get(board_id)
            if node is None:
                return
            project, board = node.parent().text(0), node.text(0)
        config = self.bugzilla_config
        if not config['url'] or not config['domain']:
            self.status.setText('Администратору нужно указать адрес и домен Bugzilla в «Настройки → Интеграции → Подключение…».')
            return
        source_login = self.redmine_login or store.login
        login = self.bugzilla_login_for(config)
        scope = (config['url'], login)
        epoch = self.password_epochs['bugzilla']
        export = self.prompt_bugzilla_export(login, self.bugzilla_password(scope), mode)
        if export is None or self.access_restricted or self.store is not store:
            return
        number, password, remember = export

        def done(result, error):
            nonlocal password
            used_password, password = password, None
            self.bugzilla_loading = False
            self.bugzilla_page.set_loading(False)
            if self.access_restricted or self.store is not store:
                return
            if self.bugzilla_config != config or (self.redmine_login or store.login) != source_login:
                return
            if error:
                if isinstance(error, bugzilla.BugzillaAuthError):
                    self.reject_bugzilla_password(scope, used_password)
                elif isinstance(error, AccessRestricted):
                    self.set_access_restricted(True, error.screen_message)
                self.status.setText(error_text(error))
                return
            self.bugzilla_session = (*scope, used_password)
            warning = self.remember_password('bugzilla', epoch, *scope, used_password) if remember else ''
            if mode != 'single':
                if board_id in self.board_items and result is not None:
                    self.apply_bugzilla_snapshot(board_id, result)
                    self.status.setText(f'Выгружено багов из Bugzilla: {len(result["cards"])}' + warning
                                        + result.get('deadline_warning', ''))
                    if self.summary_visible():
                        self.load_project_summary()
                return
            raw, snapshot, notice = result
            if board_id in self.board_items and snapshot is not None:
                self.apply_bugzilla_snapshot(board_id, snapshot)
                if self.summary_visible():
                    self.load_project_summary()
            self.status.setText(f'Баг #{number} загружен из Bugzilla' + warning)
            self.show_bugzilla_json(number, raw, notice)

        def load():
            if store.bugzilla_settings() != config:
                raise bugzilla.BugzillaError('Настройки Bugzilla изменились. Обновите TeamSync и повторите выгрузку.')
            if mode != 'single':
                warning = self.sync_board_bugs(store, board_id, project, board, config, login, password,
                                               progress=self.bugzilla_progress.emit)
                snapshot = store.bugzilla_board_snapshot(board_id)
                if snapshot is not None and warning:
                    snapshot['deadline_warning'] = ' ' + warning
                return snapshot
            raw = bugzilla.read_bug(scope[0], number, login=login, password=password)
            if board_id is None:
                return raw, None, ''
            try:
                employees = installation.load_bugzilla_employees(self.redmine_config_base())
            except ValueError as error:
                return raw, None, error_text(error)
            card = bugzilla.board_card(raw, number, employees, deadline_zone=self.bugzilla_deadline_zone(store))
            store.save_bugzilla_cards(board_id, config, {number: card})
            notice = ('Баг добавлен во вкладку «Баги».' if card is not None else
                      'Баг не добавлен на доску. Закрытые баги и баги других исполнителей исключаются.')
            return raw, store.bugzilla_board_snapshot(board_id), notice

        self.bugzilla_loading = True
        self.bugzilla_page.set_loading(True)
        self.status.setText('Запрос к Bugzilla…' if mode != 'single' else f'Загрузка бага #{number} из Bugzilla…')
        self.work_with_loading(lambda: store.write_priority.run(load), done, self.status.text(),
                               progress=self.bugzilla_progress if mode != 'single' else None)

    @staticmethod
    def bugzilla_deadline_zone(store):
        timezone_id = store.timezone(default='')
        zone = QTimeZone(timezone_id.encode('utf-8')) if timezone_id else QTimeZone.systemTimeZone()
        return zone if zone.isValid() else QTimeZone.utc()

    def sync_board_bugs(self, store, board_id, project, board, config, login, password, *, progress=None):
        shared = store.bugzilla_board_snapshot(board_id)
        employees = installation.load_bugzilla_employees(self.redmine_config_base())
        deadline_zone = self.bugzilla_deadline_zone(store)
        summary = {}
        linked_details = dict.fromkeys(store.board_linked_bug_ids(board_id))

        def page_received(checked, matched):
            progress(f'Проверено в Bugzilla: {checked} · Подходят для доски: {matched}')

        if progress is not None:
            progress(f'Поиск продукта и версий в Bugzilla · {project} / {board}')
        cards = bugzilla.search_board_bugs(config['url'], project, board, employees, login=login, password=password,
                                          summary=summary, deadline_zone=deadline_zone, linked_details=linked_details,
                                          progress=page_received if progress is not None else None)
        deadlines, ti_refs, warning = {}, {}, ''
        missing = set()
        for number in store.board_linked_bug_ids(board_id):
            details = linked_details.get(number)
            if details is None:
                details = cards.get(number, summary.get(number, {}))
            if bugzilla.is_closed(details):
                continue
            deadline = bugzilla.valid_deadline(details.get(bugzilla.DEADLINE_FIELD), deadline_zone)
            if deadline:
                deadlines[number] = deadline
            reference = details.get('cf_cr_num')
            if bugzilla.ti_reference_keys(reference):
                ti_refs[number] = reference
            if bugzilla.DEADLINE_FIELD not in details or 'cf_cr_num' not in details:
                missing.add(number)
        if missing:
            if progress is not None:
                progress(f'Загрузка сроков и привязок · Связанных багов: {len(missing)}')
            try:
                deadlines.update(bugzilla.read_linked_deadlines(config['url'], missing, login=login, password=password,
                                                                 deadline_zone=deadline_zone, ti_references=ti_refs))
            except bugzilla.BugzillaAuthError:
                raise
            except (ValueError, OSError):
                deadlines = ti_refs = None
                warning = 'Не удалось обновить часть сроков и привязок по связанным багам.'
        if progress is not None:
            progress(f'Сохранение на доске · Багов: {len(cards)}')
        store.save_bugzilla_cards(board_id, config, cards, replace=True,
                                  revision=shared['revision'] if shared else None, board_name=f'{project} / {board}',
                                  summary=summary, linked_deadlines=deadlines, linked_ti_refs=ti_refs)
        return warning

    def can_comment_bug(self, board_id=None):
        if board_id is None:
            board_id = self.project_sections_board if self.board_id == self.project_sections_board else None
        return self.store is not None and not self.access_restricted and board_id in self.board_items

    def open_bugzilla_page(self, number):
        if self.access_restricted:
            return
        try:
            url = bugzilla.bug_page_url(self.bugzilla_config['url'], number)
        except bugzilla.BugzillaError as error:
            self.status.setText(error_text(error))
            return
        if not QDesktopServices.openUrl(QUrl(url)):
            self.status.setText('Не удалось открыть страницу бага в браузере.')

    def open_bugzilla_card(self, number, *, focus_comment=False, board_id=None):
        if not self.can_comment_bug(board_id):
            return
        board_id = self.board_id if board_id is None else board_id
        store = self.store
        key = ('bug', board_id, number)
        existing = self.activate_detail_window(key)
        if existing is not None:
            if focus_comment and existing.can_comment:
                existing.comment.setFocus()
            return
        config = self.bugzilla_config.copy()
        if board_id is None or not config['url'] or not config['domain']:
            return
        source_login = self.redmine_login or store.login
        login = self.bugzilla_login_for(config)
        scope = config['url'], login
        epoch = self.password_epochs['bugzilla']
        credentials = self.prompt_bugzilla_export(login, self.bugzilla_password(scope), 'comment')
        if credentials is None or self.access_restricted or self.store is not store:
            return
        _, password, remember = credentials
        base = self.redmine_config_base()
        deadline_zone = None

        def same_session():
            return (self.store is store and self.can_comment_bug(board_id)
                    and self.bugzilla_config == config and (self.redmine_login or store.login) == source_login)

        def read():
            return bugzilla.read_bug_details(config['url'], number, login=login, password=password,
                                              deadline_zone=deadline_zone)

        def load():
            nonlocal deadline_zone
            _, card = store.require_bugzilla_card(board_id, config, number, include_card=True)
            deadline_zone = self.bugzilla_deadline_zone(store)
            bug = read()
            cached_deadline = card.get(bugzilla.DEADLINE_FIELD)
            editable = not bugzilla.is_closed(bug)
            if not editable:
                return bug, (None, None, []), cached_deadline, editable
            try:
                employees = installation.load_bugzilla_employees(base)
            except ValueError:
                employees = []
            choices = bugzilla.bug_edit_choices(config['url'], bug, employees, login=login, password=password)
            return bug, choices, cached_deadline, editable

        def handle_error(dialog, error):
            dialog.set_pending(False)
            dialog.status.setText(error_text(error))
            if isinstance(error, bugzilla.BugzillaAuthError):
                self.reject_bugzilla_password(scope, password)
            elif isinstance(error, AccessRestricted):
                self.set_access_restricted(True, error.screen_message)

        def read_comments(dialog):
            if not same_session():
                return
            dialog.read_comments_button.setEnabled(False)
            dialog.read_comments_button.hide()
            dialog.set_discussion_state('Загрузка комментариев из Bugzilla…')

            def fetch():
                store.require_bugzilla_card(board_id, config, number)
                return bugzilla.read_bug_comments(config['url'], number, login=login, password=password)

            def done(comments, error):
                if sip.isdeleted(dialog) or not same_session():
                    return
                if error:
                    dialog.read_comments_button.setText('Повторить загрузку комментариев')
                    dialog.read_comments_button.setToolTip(error_text(error))
                    dialog.read_comments_button.setEnabled(True)
                    dialog.read_comments_button.show()
                    dialog.set_discussion_state('Не удалось загрузить комментарии. ' + error_text(error))
                    if isinstance(error, AccessRestricted):
                        self.set_access_restricted(True, error.screen_message)
                    return
                dialog.read_comments_button.hide()
                dialog.show_comment_history(comments)

            self.work_with_loading(fetch, done, 'Загрузка комментариев из Bugzilla…', owner=dialog)

        def save(dialog):
            fields = dialog.changes()
            if not fields or dialog.pending or not same_session():
                return
            deadline_field = bugzilla.DEADLINE_FIELD

            def comparable(bug, field):
                value = bug.get(field)
                return bugzilla.deadline_value(value) if field == deadline_field else value

            deadline_from_cache = deadline_field not in dialog.original
            original = {field: dialog.initial[field] if field == deadline_field else comparable(dialog.original, field)
                        for field in fields}
            dialog.set_pending(True)
            dialog.status.setText('Сохранение в Bugzilla…')

            def submit():
                revision, card = store.require_bugzilla_card(board_id, config, number, include_card=True)
                current = read()
                if bugzilla.is_closed(current):
                    raise bugzilla.BugzillaError('Баг закрыт в Bugzilla.')
                comparison = current
                if deadline_field not in current and deadline_from_cache:
                    comparison = {**current, deadline_field: card.get(deadline_field)}
                if any(comparable(comparison, field) != value for field, value in original.items()
                       if field != deadline_field or field in comparison):
                    raise bugzilla.BugzillaError('Поля бага изменились в Bugzilla. Откройте карточку заново.')
                response = bugzilla.update_bug_fields(config['url'], number, fields, login=login, password=password)
                try:
                    updated = read()
                except (OSError, ValueError):
                    if deadline_field in fields:
                        bugzilla.require_deadline_confirmation(fields[deadline_field], response, {}, deadline_zone=deadline_zone)
                    return dict(current, **fields), None
                if deadline_field in fields:
                    bugzilla.require_deadline_confirmation(fields[deadline_field], response, updated, deadline_zone=deadline_zone)
                    updated.setdefault(deadline_field, fields[deadline_field])
                snapshot_card = updated
                if deadline_field not in updated:
                    snapshot_card = {**updated, deadline_field: current.get(deadline_field, card.get(deadline_field))}
                try:
                    store.save_bugzilla_cards(board_id, config, {number: snapshot_card}, revision=revision)
                    return updated, store.bugzilla_board_snapshot(board_id)
                except (OSError, ValueError, Busy, sqlite3.Error):
                    return updated, None

            def done(result, error):
                if sip.isdeleted(dialog):
                    return
                if error:
                    handle_error(dialog, error)
                    if isinstance(error, bugzilla.BugzillaFieldPermissionError) and deadline_field in fields and len(fields) > 1:
                        dialog.undo_deadline_button.show()
                    return
                updated, snapshot = result
                if same_session() and snapshot is not None:
                    self.apply_bugzilla_snapshot(board_id, snapshot)
                message = f'Баг #{number} сохранён в Bugzilla.'
                if snapshot is None:
                    message += ' Обновите вкладку «Баги».'
                self.status.setText(message)
                dialog.status.setText(message)
                dialog.original = updated
                if deadline_field in updated:
                    dialog.deadline.set_value(bugzilla.deadline_value(updated[deadline_field]))
                    dialog.deadline.setToolTip('')
                dialog.initial = dialog.values()
                dialog.set_pending(False)
                if not dialog.comment.toPlainText():
                    dialog.accept()

            self.work_with_loading(lambda: store.write_priority.run(submit), done,
                                   'Сохранение в Bugzilla…', owner=dialog)

        def send_comment(dialog):
            nonlocal password
            comment = dialog.comment.toPlainText().strip()
            if not comment or not dialog.can_comment or dialog.pending or not same_session():
                return
            remember_comment = False
            comment_epoch = self.password_epochs['bugzilla']
            if self.bugzilla_session is None or self.bugzilla_session[:2] != scope:
                credentials = self.prompt_bugzilla_export(login, None, 'comment', owner=dialog)
                if credentials is None or not same_session():
                    return
                _, password, remember_comment = credentials
            dialog.set_pending(True)
            dialog.comment_status.setText('Отправка…')

            def submit():
                store.require_bugzilla_comment(board_id, config, number)
                return bugzilla.add_bug_comment(config['url'], number, comment, login=login, password=password)

            def done(result, error):
                if sip.isdeleted(dialog):
                    return
                if error:
                    dialog.set_pending(False)
                    dialog.comment_status.setText(error_text(error) + ' Текст сохранён. Перед повтором проверьте страницу бага.')
                    if isinstance(error, bugzilla.BugzillaAuthError):
                        self.reject_bugzilla_password(scope, password)
                    elif isinstance(error, AccessRestricted):
                        self.set_access_restricted(True, error.screen_message)
                    return
                warning = ''
                if same_session():
                    self.bugzilla_session = (*scope, password)
                    if remember_comment:
                        warning = self.remember_password('bugzilla', comment_epoch, *scope, password)
                dialog.comment.clear()
                dialog.comment_status.setText('Комментарий отправлен.' + warning)
                dialog.show_comment_history([{'id': result, 'own': True, 'text': comment,
                                               'creation_time': dt.datetime.now(dt.timezone.utc)}], posted=True)
                dialog.set_pending(False)

            self.work_with_loading(submit, done, 'Отправка комментария в Bugzilla…', owner=dialog)

        def loaded(result, error):
            if sip.isdeleted(dialog):
                return
            if error:
                handle_error(dialog, error)
                return
            if not same_session():
                dialog.set_pending(False)
                dialog.reject()
                return
            self.bugzilla_session = (*scope, password)
            bug, choices, cached_deadline, editable = result
            open_bug = not bugzilla.is_closed(bug)
            dialog.load(bug, choices, editable,
                        can_comment=open_bug, cached_deadline=cached_deadline)
            if remember:
                warning = self.remember_password('bugzilla', epoch, *scope, password)
                if warning:
                    dialog.status.setText((dialog.status.text() + '\n' + warning.strip()).strip())
            if focus_comment and dialog.can_comment:
                dialog.comment.setFocus()
            if dialog.isVisible():
                read_comments(dialog)

        def open_related_ti():
            def done(tasks, error):
                if sip.isdeleted(dialog) or not same_session():
                    return
                if error:
                    dialog.status.setText(error_text(error))
                    return
                linked = [task for task in tasks if any(number in bugzilla.reference_ids(value)
                          for value in task['issue_references'].get('bugs', ()))]
                if not linked:
                    dialog.status.setText('Баг отсутствует в списках багов ТИ этой доски.')
                elif len(linked) == 1:
                    self.show_redmine_task(dict(linked[0], redmine_id=linked[0]['issue_id']))
                else:
                    menu = QMenu(dialog)
                    for task in linked:
                        label = redmine.issue_label(task['tracker_name'], task['issue_id'], task['kris_progress'],
                                                    references=task['issue_references'])
                        menu.addAction(label, lambda _=False, item=task: self.show_redmine_task(
                            dict(item, redmine_id=item['issue_id'])))
                    menu.exec_(self.cursor().pos())

            self.work(lambda: store.redmine_tasks(board_id, include_archived=True), done)

        dialog = BugEditDialog(number, lambda: self.open_bugzilla_page(number), save, send_comment, self,
                               read_comments, open_related_ti, comment_login=login)
        self.work_with_loading(load, loaded, f'Загрузка бага #{number} из Bugzilla…', owner=dialog)
        self.show_detail_window(key, dialog)

    def comment_bugzilla_bug(self, number):
        if self.can_comment_bug():
            self.open_bugzilla_card(number, focus_comment=True)

    def edit_ti_bugs(self, task, owner):
        board_id, issue_id = task['board_id'], task['issue_id']
        if not self.can_comment_bug(board_id) or task['archived']:
            return
        store, config = self.store, self.bugzilla_config.copy()
        if not all(config.get(key) for key in ('url', 'domain')):
            return
        url = config['url']
        login = self.bugzilla_login_for(config)
        scope = url, login
        epoch = self.password_epochs['bugzilla']
        credentials = self.prompt_bugzilla_export(login, self.bugzilla_password(scope), 'comment', owner=owner)
        if credentials is None or self.store is not store or self.access_restricted:
            return
        _, password, remember = credentials
        auth = {'login': login, 'password': password}
        base = self.redmine_config_base()
        label = redmine.issue_label(task['tracker_name'], issue_id, task['kris_progress'],
                                    references=task['issue_references'])
        dialog = TiBugBatchDialog(label, owner)
        bugs = {}
        skipped = []
        deadline_zone = None

        def read(number):
            return bugzilla.read_bug_details(url, number, deadline_zone=deadline_zone, **auth)

        def error_message(error):
            if isinstance(error, bugzilla.BugzillaAuthError):
                self.reject_bugzilla_password(scope, password)
            if isinstance(error, AccessRestricted):
                self.set_access_restricted(True, error.screen_message)
            return error_text(error)

        def load():
            nonlocal deadline_zone
            targets = store.ti_bug_targets(board_id, issue_id, config)
            deadline_zone = self.bugzilla_deadline_zone(store)
            found, unavailable = {}, []
            for number in sorted(targets, key=int):
                try:
                    bug = read(number)
                except bugzilla.BugzillaAuthError:
                    raise
                except (ValueError, OSError) as error:
                    unavailable.append(f'#{number} · {error_text(error)}')
                    continue
                if bugzilla.is_closed(bug):
                    unavailable.append(f'#{number} · Закрыт')
                else:
                    found[number] = bug
            choices = None, None, []
            workflow = {}
            if found:
                try:
                    employees = installation.load_bugzilla_employees(base)
                except ValueError:
                    employees = []
                first, *related = found.values()
                choices = bugzilla.bug_edit_choices(url, first, employees, related=related, **auth)
                try:
                    workflow = bugzilla.common_bug_statuses(url, found.values(), **auth)
                    if not workflow:
                        choices[2].append('Для этих багов нет общего перехода по состоянию.')
                except bugzilla.BugzillaAuthError:
                    raise
                except (ValueError, OSError):
                    choices[2].append('Не удалось загрузить состояния Bugzilla.')
            return found, unavailable, choices, workflow

        def loaded(result, error):
            if error:
                dialog.set_ready(False)
                dialog.status.setText(error_message(error))
                return
            found, unavailable, (actions, assignees, warnings), workflow = result
            bugs.update(found)
            skipped.extend(unavailable)
            for number, bug in bugs.items():
                dialog.bugs.addItem(f"#{number} · {bug.get('summary') or 'Без заголовка'}")
            dialog.bugs.addItems(skipped)
            for action in actions or ():
                dialog.action.addItem(action, action)
            for account, name in sorted((assignees or {}).items(), key=lambda item: item[1].casefold()):
                dialog.assignee.addItem(name, account)
            dialog.set_workflow(workflow)
            if bugs and actions == []:
                warnings.append('Для этих багов нет общего дальнейшего действия.')
            warning = ''
            if self.store is store and self.bugzilla_config == config and not self.access_restricted:
                self.bugzilla_session = (*scope, password)
                if remember:
                    warning = self.remember_password('bugzilla', epoch, *scope, password)
            if not bugs:
                warnings.append('Нет доступных открытых багов.')
            dialog.status.setText('\n'.join(warnings) + warning)
            dialog.set_ready(bool(bugs))

        def submit():
            fields = dialog.changes()
            comment = dialog.comment.toPlainText().strip()
            if (dialog.pending or not (fields or comment) or self.store is not store
                    or not self.can_comment_bug(board_id) or self.bugzilla_config != config):
                return
            target_status = fields.get('status')
            transition = dialog.workflow.get(target_status, {})

            def value(bug, key):
                current = bug.get(key)
                return bugzilla.deadline_value(current) if key == bugzilla.DEADLINE_FIELD else current

            dialog.set_ready(False, pending=True)
            dialog.status.setText('Отправка в Bugzilla…')

            def send():
                snapshot = store.bugzilla_board_snapshot(board_id)
                cache = snapshot['cards'] if snapshot else {}
                previous_deadlines = snapshot.get('linked_deadlines', {}) if snapshot else {}
                linked_deadlines = dict(previous_deadlines)
                updated, results, stop = {}, [], None
                success = 0
                for number in bugs:
                    if stop is not None:
                        results.append(f'#{number} · Не отправлено')
                        continue
                    try:
                        store.write_priority.wait()
                        if number not in store.ti_bug_targets(board_id, issue_id, config):
                            raise AccessDenied('Баг больше не связан с этой ТИ.')
                        current = read(number)
                        if bugzilla.is_closed(current):
                            raise bugzilla.BugzillaError('Баг закрыт в Bugzilla.')
                        changes = fields.copy()
                        if 'cf_event_1' in changes and isinstance(current.get('cf_event_1'), list):
                            changes['cf_event_1'] = [changes['cf_event_1']]
                        if target_status == current.get('status'):
                            changes.pop('status', None)
                            changes.pop('resolution', None)
                        elif target_status and not transition.get('resolutions') and current.get('resolution'):
                            changes['resolution'] = ''
                        changes = {key: desired for key, desired in changes.items()
                                   if key == 'resolution' or value(current, key) != desired}
                        if any(value(current, key) != value(bugs[number], key) for key in changes):
                            raise bugzilla.BugzillaError('Поля изменились после открытия окна. Проверьте баг.')
                        if changes:
                            response = bugzilla.update_bug_fields(url, number, changes, comment=comment, **auth)
                            confirmed = {}
                            if 'status' in changes or bugzilla.DEADLINE_FIELD in changes:
                                try:
                                    confirmed = read(number)
                                except bugzilla.BugzillaAuthError:
                                    raise
                                except (ValueError, OSError):
                                    pass
                            if bugzilla.DEADLINE_FIELD in changes:
                                bugzilla.require_deadline_confirmation(changes[bugzilla.DEADLINE_FIELD], response, confirmed,
                                                                       deadline_zone=deadline_zone)
                            if 'status' in changes:
                                server_changes = (response.get('changes') or {}).get('status') or {}
                                if confirmed.get('status', server_changes.get('added')) != target_status:
                                    raise bugzilla.BugzillaError('Bugzilla не подтвердила состояние. Проверьте баг перед повтором.')
                            saved = {**current, **changes, **confirmed}
                            if number in cache:
                                updated[number] = {**cache[number], **saved}
                            elif bugzilla.is_closed(saved):
                                linked_deadlines.pop(number, None)
                            elif bugzilla.DEADLINE_FIELD in changes:
                                if date := bugzilla.valid_deadline(changes[bugzilla.DEADLINE_FIELD]):
                                    linked_deadlines[number] = date
                                else:
                                    linked_deadlines.pop(number, None)
                        elif comment:
                            bugzilla.add_bug_comment(url, number, comment, **auth)
                        success += 1
                        results.append(f'#{number} · {"Отправлено" if changes or comment else "Значения уже установлены"}')
                    except (bugzilla.BugzillaAuthError, AccessRestricted) as error:
                        stop = error
                        results.append(f'#{number} · {error_text(error)}')
                    except (ValueError, OSError, Busy, sqlite3.Error) as error:
                        results.append(f'#{number} · {error_text(error)}')
                refreshed = None
                cache_warning = ''
                if snapshot and (updated or linked_deadlines != previous_deadlines):
                    try:
                        store.save_bugzilla_cards(board_id, config, updated, revision=snapshot['revision'],
                                                  linked_deadlines=linked_deadlines)
                        refreshed = store.bugzilla_board_snapshot(board_id)
                    except (ValueError, OSError, Busy, sqlite3.Error):
                        cache_warning = ' Обновите вкладку «Баги», чтобы увидеть изменения.'
                return success, results, refreshed, stop, cache_warning

            def sent(result, error):
                dialog.set_ready(False)
                if error:
                    dialog.status.setText(error_message(error))
                    return
                success, results, snapshot, stop, warning = result
                if stop:
                    error_message(stop)
                if snapshot is not None and self.store is store and self.bugzilla_config == config:
                    self.apply_bugzilla_snapshot(board_id, snapshot)
                dialog.bugs.clear()
                dialog.bugs.addItems(results + skipped)
                message = f'Обработано: {success} из {len(bugs)}.'
                if success != len(bugs):
                    message += ' Перед повторной отправкой проверьте результаты на страницах багов.'
                dialog.status.setText(message + warning)
                self.status.setText(message + warning)

            self.work_with_loading(lambda: store.write_priority.run(send), sent,
                                   'Отправка изменений в Bugzilla…', owner=dialog)

        dialog.submit.clicked.connect(submit)
        dialog.set_ready(False, pending=True)
        dialog.status.setText('Загрузка связанных багов из Bugzilla…')
        self.work_with_loading(load, loaded, 'Загрузка связанных багов из Bugzilla…', owner=dialog)
        dialog.setWindowModality(Qt.WindowModal)
        dialog.exec_()
        dialog.deleteLater()

    def prompt_bugzilla_export(self, login, password, mode, *, owner=None):
        if mode != 'single' and password is not None:
            return None, password, False
        dialog = QDialog(owner or self)
        if owner is not None:
            dialog.setWindowModality(Qt.WindowModal)
        dialog.setWindowTitle({'single': 'Выгрузить баг из Bugzilla', 'bulk': 'Выгрузить баги по фильтрам',
                               'comment': 'Вход в Bugzilla'}[mode])
        dialog.setMinimumWidth(370)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        bug_id = QLineEdit() if mode == 'single' else None
        if bug_id is not None:
            form.addRow('ID бага', bug_id)
        login_label = QLabel(login)
        login_label.setTextFormat(Qt.PlainText)
        form.addRow('Логин Bugzilla', login_label)
        password_input = None
        remember = None
        if password is None:
            password_input = QLineEdit()
            password_input.setEchoMode(QLineEdit.Password)
            form.addRow('Пароль Bugzilla', password_input)
            remember = self.remember_password_checkbox(form)
        style_form(form)
        layout.addLayout(form)
        error_label = QLabel()
        error_label.setWordWrap(True)
        layout.addWidget(error_label)

        def validate():
            if bug_id is not None:
                try:
                    bugzilla.bug_number(bug_id.text())
                except bugzilla.BugzillaError as error:
                    error_label.setText(error_text(error))
                    bug_id.setFocus()
                    return
            if password_input is not None and not password_input.text():
                error_label.setText('Введите пароль Bugzilla.')
                password_input.setFocus()
                return
            dialog.accept()

        actions = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        actions.button(QDialogButtonBox.Ok).setText('Войти' if mode == 'comment' else 'Выгрузить')
        actions.button(QDialogButtonBox.Cancel).setText('Отмена')
        actions.accepted.connect(validate)
        actions.rejected.connect(dialog.reject)
        layout.addWidget(actions)
        accepted = dialog.exec_() == QDialog.Accepted
        remember_password = bool(remember and remember.isChecked())
        if accepted:
            number = bugzilla.bug_number(bug_id.text()) if bug_id is not None else None
            if password_input is not None:
                password = password_input.text()
        if password_input is not None:
            password_input.clear()
        dialog.deleteLater()
        return (number, password, remember_password) if accepted else None

    def apply_bugzilla_snapshot(self, board_id, snapshot):
        if board_id == self.board_id:
            self.generation += 1
        self.bugzilla_cards[board_id] = snapshot['cards']
        self.bugzilla_counts[board_id] = len(snapshot['cards'])
        if snapshot.get('updated'):
            self.project_sync.setdefault(board_id, {})['bugs'] = snapshot['updated']
        self.render_project_sync()
        self.render_bugzilla_cards()

    def render_bugzilla_cards(self):
        board_id = self.project_sections_board
        cards = self.load_bugzilla_cards(board_id)
        login = self.bugzilla_login_for(self.bugzilla_config)
        self.bugzilla_page.show_cards(cards.values(), self.bugzilla_links.get(board_id, ()), login,
                                      query=self.search.text() if self.project_sections.currentWidget() is self.bugzilla_page else '')
        self.render_bugzilla_count()

    def render_bugzilla_count(self):
        board_id = self.project_sections_board
        count = self.bugzilla_counts.get(board_id)
        if count is None:
            count = len(self.load_bugzilla_cards(board_id))
        index = self.project_sections.indexOf(self.bugzilla_page)
        self.project_sections.setTabText(index, f'Баги · {count}' if count else 'Баги')

    def bugzilla_cache_path(self, board_id):
        local = QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation)
        if not local:
            return None
        scope = json.dumps([str(self.store.folder), self.store.login, self.bugzilla_config, board_id], sort_keys=True)
        key = hashlib.sha256(scope.encode('utf-8')).hexdigest()
        return Path(local) / 'TeamSync' / 'bugzilla' / f'{key}.json'

    def load_bugzilla_cards(self, board_id):
        if self.access_restricted or self.store is None or board_id is None or not self.bugzilla_config['url']:
            return {}
        if board_id not in self.bugzilla_cards:
            path = self.bugzilla_cache_path(board_id)
            self.bugzilla_cards[board_id] = bugzilla.load_board_cache(path) if path else {}
        return self.bugzilla_cards[board_id]

    def reset_bugzilla_session(self):
        self.bugzilla_session = None

    def remember_password_checkbox(self, form):
        if not self.saved_passwords.available:
            return None
        remember = QCheckBox('Запомнить пароль на этом компьютере')
        form.addRow(remember)
        return remember

    def remember_password(self, service, epoch, url, login, password):
        if epoch != self.password_epochs[service] or not self.saved_passwords.available:
            return ''
        try:
            self.saved_passwords.save(service, url, login, password)
        except OSError:
            return ' Не удалось сохранить пароль на этом компьютере.'
        if service == 'bugzilla':
            self.saved_bugzilla_login = login
        return ''

    def forget_password(self, service, label):
        self.password_epochs[service] += 1
        try:
            self.saved_passwords.forget(service)
        except OSError:
            return f'Не удалось удалить сохранённые пароли {label}.'
        if service == 'bugzilla':
            self.saved_bugzilla_login = ''
        return f'Сохранённые пароли {label} удалены.'

    def forget_rejected_password(self, service, url, login, password):
        try:
            self.saved_passwords.forget_rejected(service, url, login, password)
        except OSError:
            pass

    def reject_bugzilla_password(self, scope, password):
        self.reset_bugzilla_session()
        self.forget_rejected_password('bugzilla', *scope, password)

    def bugzilla_login_for(self, config):
        if self.redmine_login:
            return bugzilla.bugzilla_login(self.redmine_login, config['domain'])
        session = self.bugzilla_session
        if session and session[0] == config['url']:
            return session[1]
        if self.saved_bugzilla_login and self.saved_bugzilla_login.partition('@')[2].casefold() == config['domain'].casefold():
            return self.saved_bugzilla_login
        return bugzilla.bugzilla_login(self.store.login if self.store else '', config['domain'])

    def bugzilla_password(self, scope):
        session = self.bugzilla_session
        if session and session[:2] == scope:
            return session[2]
        saved = self.saved_passwords.load('bugzilla', *scope)
        return saved[1] if saved else None

    def show_bugzilla_json(self, number, raw, notice=''):
        if not isinstance(raw, str) or not raw.strip():
            self.status.setText(f'Bugzilla не вернула JSON для бага #{number}.')
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f'Баг #{number} · Bugzilla')
        dialog.resize(760, 460)
        layout = QVBoxLayout(dialog)
        preview = QPlainTextEdit()
        preview.setReadOnly(True)
        preview.setLineWrapMode(QPlainTextEdit.NoWrap)
        preview.setAccessibleName('Ответ Bugzilla в формате JSON')
        preview.setPlainText(raw)
        layout.addWidget(preview)
        status = QLabel(notice)
        status.setTextFormat(Qt.PlainText)
        status.setWordWrap(True)
        layout.addWidget(status)

        def save():
            path, _ = QFileDialog.getSaveFileName(dialog, 'Сохранить ответ Bugzilla',
                                                  f'bugzilla-{number}.json', 'JSON (*.json)')
            if not path or self.access_restricted:
                return
            content = raw.encode('utf-8')
            output = QSaveFile(path)
            if not output.open(QIODevice.WriteOnly) or output.write(content) != len(content) or not output.commit():
                status.setText('Не удалось сохранить JSON. Проверьте доступ к выбранной папке.')
            else:
                status.setText('JSON сохранён')

        actions = QHBoxLayout()
        actions.addStretch()
        button('Сохранить JSON…', save, actions, 'primary')
        button('Закрыть', dialog.accept, actions)
        layout.addLayout(actions)
        dialog.exec_()
        dialog.deleteLater()

    def open_connection_settings(self):
        if self.loading or self.mutating or self.pending_action:
            self.status.setText('Дождитесь завершения текущей операции.')
            return
        store = self.store
        if store is not None and not getattr(self, 'permissions', {}).get('admin', False):
            return
        folder, url, statuses = self.folder or '', self.redmine_url, self.redmine_statuses
        if not folder and not self.installation_error and self.installation_base is not None:
            try:
                folder, url, statuses = installation.legacy_settings(self.installation_base)
            except (OSError, ValueError):
                pass

        class ConnectionDialog(QDialog):
            def reject(self):
                if self.isEnabled():
                    super().reject()

        dialog = ConnectionDialog(self)
        dialog.setWindowTitle('Подключение TeamSync')
        dialog.setMinimumWidth(490)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        folder_input = QLineEdit(str(folder))
        folder_input.setPlaceholderText('Папка с kanban.db')
        folder_input.setReadOnly(self.installation_base is None)
        folder_row = QHBoxLayout()
        folder_row.addWidget(folder_input, 1)

        def select_folder():
            selected = QFileDialog.getExistingDirectory(dialog, 'Папка с kanban.db', folder_input.text())
            if selected:
                folder_input.setText(selected)

        browse = button('Выбрать…', select_folder, folder_row)
        browse.setEnabled(not folder_input.isReadOnly())
        form.addRow('Папка базы', folder_row)
        folder_input.setAccessibleName('Папка базы')
        url_input = QLineEdit(url)
        url_input.setPlaceholderText('https://redmine.example.org')
        url_input.setAccessibleName('Адрес Redmine')
        form.addRow('Адрес Redmine', url_input)
        mapping_input = QTextEdit()
        mapping_input.setAcceptRichText(False)
        mapping_input.setAccessibleName('Статусы Redmine')
        mapping_input.setPlaceholderText('Новый = Проект ТИ\nОткрыт = ТИ открыто')
        mapping_input.setPlainText('\n'.join('{} = {}'.format(k, v) for k, v in statuses.items()))
        mapping_input.setMaximumHeight(130)
        form.addRow('Статусы Redmine', mapping_input)
        original_bugzilla = self.bugzilla_config
        bugzilla_url = QLineEdit(original_bugzilla['url'])
        bugzilla_url.setPlaceholderText('https://bugs.example.org/bugzilla')
        bugzilla_url.setAccessibleName('Адрес Bugzilla')
        form.addRow('Адрес Bugzilla', bugzilla_url)
        bugzilla_domain = QLineEdit(original_bugzilla['domain'])
        bugzilla_domain.setPlaceholderText('example.org')
        bugzilla_domain.setAccessibleName('Почтовый домен Bugzilla')
        form.addRow('Почтовый домен Bugzilla', bugzilla_domain)
        style_form(form)
        layout.addLayout(form)
        hint = QLabel('Укажите соответствия по одному на строку. Если поле пустое, колонки подбираются по названию статуса.')
        if self.installation_base is not None:
            hint.setText(hint.text() + '\nПри переходе на другую базу используются её настройки Redmine и Bugzilla.')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        status = QLabel()
        status.setTextFormat(Qt.PlainText)
        status.setWordWrap(True)
        layout.addWidget(status)
        actions = QHBoxLayout()
        actions.addStretch()
        button('Сохранить', lambda: save_settings(), actions, 'primary')
        button('Отмена', dialog.reject, actions)
        layout.addLayout(actions)
        saved = {}

        def save_settings():
            raw_folder = folder_input.text().strip()
            if not raw_folder:
                status.setText('Укажите папку с существующей базой TeamSync.')
                folder_input.setFocus()
                return
            target = Path(raw_folder).expanduser()
            if not target.is_absolute():
                status.setText('Укажите полный путь к папке базы.')
                folder_input.setFocus()
                return
            url = url_input.text().strip()
            mapping = {}
            try:
                bugzilla_config = bugzilla.connection_settings(bugzilla_url.text(), bugzilla_domain.text())
                if url:
                    redmine.validate_url(url)
                for line in mapping_input.toPlainText().splitlines():
                    if not line.strip():
                        continue
                    source, _, destination = line.partition('=')
                    key = redmine.status_key(source)
                    if not key or not destination.strip() or key in mapping:
                        raise ValueError('Каждая строка должна содержать уникальный статус и название колонки через «=».')
                    mapping[key] = destination.strip()
            except ValueError as error:
                status.setText(str(error))
                return

            def apply():
                if store is not None and store.profile()['role'] != 'admin':
                    raise ValueError('Изменить подключение может администратор текущей базы.')
                if not (target / 'kanban.db').is_file():
                    raise ValueError('В указанной папке нет kanban.db.')
                same_database = store is not None and target == store.folder
                destination = store if same_database else Store(target)
                if destination.profile()['role'] != 'admin':
                    raise ValueError('Сохранить подключение может администратор выбранной базы.')
                redmine_config = destination.redmine_settings()
                save_redmine = same_database or (store is None and redmine_config is None and (url or mapping))
                save_bugzilla = ((same_database and bugzilla_config != original_bugzilla)
                                 or (store is None and any(bugzilla_config.values())))
                if save_redmine or save_bugzilla:
                    if store is None and save_bugzilla and not bugzilla_config['url']:
                        bugzilla_config['url'] = destination.bugzilla_settings()['url']
                    result = destination.set_connection_settings(
                        redmine={'url': url, 'statuses': mapping} if save_redmine else None,
                        bugzilla_config=bugzilla_config if save_bugzilla else None,
                    )
                else:
                    result = {'redmine': redmine_config, 'bugzilla': destination.bugzilla_settings()}
                if self.installation_base is not None and self.folder != str(target):
                    installation.save_folder(self.installation_base, target)
                return result

            def done(result, error):
                dialog.setEnabled(True)
                if error:
                    status.setText(error_text(error))
                    return
                saved.update(folder=str(target), **result)
                dialog.accept()

            status.setText('Сохранение…')
            dialog.setEnabled(False)
            self.work(apply, done)

        dialog.exec_()
        dialog.deleteLater()
        if not saved:
            return
        if store is not None and Path(saved['folder']) != store.folder:
            self.status.setText('Путь сохранён. Полностью выйдите из TeamSync и запустите его снова.')
            return
        self.installation_error = ''
        self.folder = saved['folder']
        self.apply_redmine_settings(saved['redmine'])
        self.apply_bugzilla_settings(saved['bugzilla'])
        self.refresh()

    def apply_redmine_settings(self, settings):
        if settings is None:
            return
        if settings['url'] != self.redmine_url:
            self.redmine_client = None
            self.redmine_login = None
            self.reset_bugzilla_session()
        self.redmine_url = settings['url']
        self.redmine_statuses = settings['statuses']

    def apply_bugzilla_settings(self, settings):
        if settings != self.bugzilla_config:
            self.bugzilla_config = settings
            self.reset_bugzilla_session()
            saved = self.saved_passwords.load('bugzilla', settings['url']) if settings['url'] else None
            self.saved_bugzilla_login = saved[0] if saved else ''
            self.bugzilla_cards.clear()
            self.bugzilla_counts.clear()
            self.render_bugzilla_cards()

    def change_timezone(self):
        zones = sorted({bytes(zone).decode('ascii') for zone in QTimeZone.availableTimeZoneIds()})
        if 'UTC' not in zones:
            zones.insert(0, 'UTC')
        index = zones.index(self.timezone) if self.timezone in zones else zones.index('UTC')
        name, accepted = QInputDialog.getItem(self, 'Часовой пояс', 'Часовой пояс для всех сотрудников', zones, index, False)
        if not accepted or name == self.timezone:
            return

        def done(value, error):
            if error:
                self.status.setText('Часовой пояс не сохранён: ' + error_text(error))
                return
            self.set_display_timezone(value)
            self.status.setText('Часовой пояс сохранён: ' + value)
        self.work(lambda: self.store.set_timezone(name), done)

    def set_display_timezone(self, name):
        if name == self.timezone:
            return
        self.timezone = name
        self.render_project_sync()
        if self.pages.currentWidget() is self.uot_page:
            self.render_uot_tasks()
        for dialog in self.dialogs:
            dialog.render_dates()
            dialog.render_history()
            dialog.render_comments()
        for chat in self.board_chats.values():
            chat.render()

    def open_notifications(self):
        self.notifications.open_inbox()

    def update_notification_button(self, count):
        self.notification_button.setText('99+' if count > 99 else str(count) if count else '')
        label = 'Уведомления · непрочитанных: {}'.format(count)
        self.notification_button.setAccessibleName(label)
        self.notification_button.setToolTip(label)

    def update_unread_notifications(self, tasks, chat, timezone, joins=(), ti=()):
        counts = {}
        for event in tasks:
            tid = event['task_id']
            counts[tid] = counts.get(tid, 0) + 1
        if counts != self.task_notice_counts:
            self.task_notice_counts = counts
            self.my_tasks.update_notices(counts)
            for cards in self.card_lists:
                for row in range(cards.count()):
                    self.update_card_notice(cards.item(row))
        self.update_notification_button(len(tasks) + len(chat) + len(joins) + len(ti))
        self.set_display_timezone(timezone)

    def update_card_notice(self, item):
        set_card_notice(item, self.task_notice_counts.get(item.data(Qt.UserRole)['id'], 0))

    def board_settings_menu(self):
        menu = QMenu(self)
        menu.addAction('Создать доску', lambda: self.create_board())
        menu.addAction('Переименовать доску', lambda: self.board_action('rename'))
        menu.addAction('Архивировать доску', lambda: self.board_action('archive'))
        self.apply_menu_permissions(menu)
        menu.exec_(self.sidebar.mapToGlobal(self.sidebar.rect().center()))

    def project_context_menu(self, point):
        item = self.board_tree.itemAt(point)
        if item is None or self.access_restricted:
            return
        menu = QMenu(self.board_tree)
        if item.data(0, Qt.UserRole + 1) == 'project' and self.permissions.get('sync_integrations'):
            project = item.text(0)
            menu.addAction('ФПО', lambda: self.open_kris_assignees(project))
        elif (bid := item.data(0, Qt.UserRole)) in self.manageable_project_boards:
            name = item.data(0, Qt.UserRole + 2)
            archive = menu.addAction('Архивировать доску…', lambda: self.archive_board(bid, name))
            delete = menu.addAction('Удалить доску…', lambda: self.delete_project_board(bid, name))
            ready = not self.mutating and not self.pending_action
            archive.setEnabled(ready)
            delete.setEnabled(ready)
        if menu.actions():
            menu.exec_(self.board_tree.viewport().mapToGlobal(point))
        menu.deleteLater()

    def open_kris_assignees(self, project):
        if self.store is None or self.access_restricted or not self.permissions.get('sync_integrations'):
            return
        store, base = self.store, self.redmine_config_base()

        def read(client, _rid, _statuses):
            store.require_kris_project_settings(project)
            project_id = installation.load_redmine_project_id(base, project)
            systems = installation.load_kris_assignee_project(base, project, allow_missing=True)
            members, _groups = kris_creation.project_members(client, project_id)
            return (project_id, systems, members), []

        def loaded(result, error):
            if self.store is not store or self.access_restricted:
                return
            if error or result is None:
                self.status.setText(error or 'Не удалось загрузить ФПО.')
                return
            project_id, systems, members = result

            def save(revised, completed):
                def write():
                    with store.exclusive():
                        store.require_kris_project_settings(project)
                        if installation.load_redmine_project_id(base, project) != project_id:
                            raise ValueError('Проект КРИС_ТИ изменился. Откройте таблицу ФПО заново.')
                        installation.save_kris_assignee_project(base, project, systems, revised)

                def saved(_result, failure):
                    if not sip.isdeleted(dialog):
                        completed(error_text(failure) if failure else '')
                    if failure is None:
                        self.status.setText('Исполнители ФПО сохранены.')

                self.work_with_loading(write, saved, 'Сохранение исполнителей ФПО…', owner=dialog)

            dialog = KrisAssigneesDialog(project, project_id, systems, members, save, self)
            dialog.exec_()
            dialog.deleteLater()

        self.redmine_operation(read, 'ФПО загружены', completed=loaded, refresh_board=False,
                               busy_message='Загрузка ФПО и участников Redmine…')

    def collapse_sidebar(self):
        collapsed = self.sidebar.width() > 100
        self.sidebar.setFixedWidth(64 if collapsed else 240)
        for widget in self.sidebar.findChildren(QWidget):
            if widget in (self.collapse_button, self.sidebar_footer, self.sidebar_rail, self.theme_button):
                continue
            if widget.parentWidget() is self.sidebar:
                widget.setVisible(not collapsed)
        self.sidebar_rail.setVisible(collapsed)
        self.brand_row.setDirection(QHBoxLayout.TopToBottom if collapsed else QHBoxLayout.LeftToRight)
        self.sidebar_footer_layout.setDirection(QHBoxLayout.TopToBottom if collapsed else QHBoxLayout.LeftToRight)
        self.sidebar_footer_layout.setAlignment(Qt.AlignHCenter if collapsed else Qt.Alignment())
        if self.profile_snapshot:
            name, image = self.profile_snapshot
            self.profile_snapshot = None
            self.update_profile_button(name, image)
        self.boards_list.hide()
        self.board_tabs.hide()
        self.collapse_button.setText('')
        self.collapse_button.setAccessibleName('Развернуть меню' if collapsed else 'Свернуть меню')
        self.collapse_button.setToolTip('Развернуть меню' if collapsed else 'Свернуть меню')
        self.sidebar.layout().invalidate()
        self.sidebar.layout().activate()
        self.reflow_board_toolbar()

    def show_sidebar_boards(self):
        menu = QMenu(self)

        def populate(parent, items):
            for item in items:
                if item.childCount():
                    child = parent.addMenu(item.icon(0), item.text(0))
                    populate(child, (item.child(index) for index in range(item.childCount())))
                else:
                    entry = parent.addAction(item.icon(0), item.text(0),
                                             lambda _=False, node=item: self.select_tree_board(node, 0))
                    entry.setEnabled(not item.isDisabled())

        populate(menu, (self.board_tree.topLevelItem(i) for i in range(self.board_tree.topLevelItemCount())))
        menu.exec_(self.sidebar_rail.mapToGlobal(self.sidebar_rail.rect().topRight()))

    def show_task_archive(self):
        if self.board_id is None:
            return
        self.pages.setCurrentIndex(0)
        self.project_sections.setCurrentIndex(0)
        self.archive_filter.setChecked(True)
        self.advanced_filters.show()
        self.refresh()

    def select_tree_board(self, item, column):
        action = item.data(0, Qt.UserRole + 1)
        if action in ('my_tasks', 'uot'):
            self.pages.setCurrentWidget(self.uot_page if action == 'uot' else self.my_tasks)
            return
        if action in ('create_personal', 'create_project'):
            self.create_board('personal' if action == 'create_personal' else 'projects')
            return
        if action == 'create_kris':
            self.open_project_kris_creation()
            return
        if action == 'kris_requests':
            self.open_kris_request_history()
            return
        if action == 'personal_archive':
            self.restore_personal_board()
            return
        board_id = item.data(0, Qt.UserRole)
        if board_id is not None:
            index = next((i for i in range(self.board_tabs.count()) if self.board_tabs.tabData(i) == board_id), -1)
            if index == self.board_tabs.currentIndex():
                self.pages.setCurrentIndex(0)
                self.refresh()
            else:
                self.board_tabs.setCurrentIndex(index)

    def toggle_theme(self):
        dark = self.theme_button.isChecked()
        theme_settings().setValue('dark', dark)
        apply_theme(QApplication.instance(), dark)
        set_symbol(self.theme_icon, 'sun' if dark else 'moon')
        spell_engine().changed.emit()
        caption = 'Светлая тема' if dark else 'Тёмная тема'
        if self.sidebar.width() < 100:
            self.theme_button.setProperty('fullText', caption)
            self.theme_button.setToolTip(caption)
            self.theme_button.setText(caption[:1])
        else:
            self.theme_button.setText(caption)

    def saved_filter_key(self):
        login = self.store.login if self.store else getpass.getuser()
        return 'board_filters/' + login.encode('utf-8').hex()

    def saved_filters(self):
        try:
            return json.loads(theme_settings().value(self.saved_filter_key(), '{}', type=str))
        except ValueError:
            return {}

    def saved_filter_menu(self):
        if not self.store:
            return
        menu = QMenu(self)
        menu.addAction('Сохранить текущие…', lambda: self.name_saved_filter())
        for name, values in sorted(self.saved_filters().items(), key=lambda pair: pair[0].casefold()):
            entry = menu.addMenu(name.replace('&', '&&'))
            entry.addAction('Применить', lambda checked=False, values=values: self.apply_saved_filter(values))
            entry.addAction('Переименовать…', lambda checked=False, name=name: self.name_saved_filter(name))
            entry.addAction('Удалить…', lambda checked=False, name=name: self.delete_saved_filter(name))
        anchor = self.saved_filter_button
        menu.exec_(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def name_saved_filter(self, previous=None):
        presets = self.saved_filters()
        caption = 'Переименовать набор' if previous else 'Сохранить набор'
        name, ok = QInputDialog.getText(self, caption, 'Название набора', text=previous or '')
        name = name.strip()
        if not ok or name == previous:
            return
        if not name or name in presets:
            QMessageBox.information(self, caption, 'Введите новое непустое название набора.')
            return
        if previous:
            values = presets.pop(previous)
        else:
            values = self.filters()
            values.update(quick=self.quick.currentIndex(), assignee=self.assignee_filter.currentData())
        presets[name] = values
        self.write_saved_filters(presets)

    def delete_saved_filter(self, name):
        if QMessageBox.question(self, 'Удалить набор', 'Удалить набор «{}»?'.format(name),
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            presets = self.saved_filters()
            presets.pop(name, None)
            self.write_saved_filters(presets)

    def write_saved_filters(self, presets):
        settings = theme_settings()
        settings.setValue(self.saved_filter_key(), json.dumps(presets, ensure_ascii=False))
        settings.sync()
        if settings.status() != settings.NoError:
            self.status.setText('Не удалось записать наборы фильтров в локальные настройки.')

    def apply_saved_filter(self, values):
        controls = (self.search, self.quick, self.priority_filter, self.assignee_filter,
                    self.label_filter, self.archive_filter, self.due_from, self.due_to)
        blockers = [QSignalBlocker(control) for control in controls]
        self.search.setText(values['query'])
        self.quick.setCurrentIndex(values['quick'])
        self.priority_filter.setCurrentIndex(max(0, self.priority_filter.findText(values['priority'])))
        self.archive_filter.setChecked(values['archived'])
        self.due_from.set_value(values['due_from'])
        self.due_to.set_value(values['due_to'])
        missing = []
        for combo, key in ((self.assignee_filter, 'assignee'), (self.label_filter, 'label')):
            value = values.get(key) or ''
            index = combo.findData(value)
            if value and index < 0:
                missing.append(value)
            combo.setCurrentIndex(max(0, index))
        del blockers
        self.filters_changed()
        self.advanced_filters.show()
        self.filter_message.setText('Недоступны на этой доске, пропущены: ' + ', '.join(missing) if missing else '')
        self.filter_message.setVisible(bool(missing))

    def reset_filters(self):
        self.filter_message.hide()
        self.search.clear()
        for combo in (self.quick, self.priority_filter, self.assignee_filter, self.label_filter):
            combo.setCurrentIndex(0)
        self.archive_filter.setChecked(False)
        self.due_from.set_value(None)
        self.due_to.set_value(None)
        self.filters_changed()

    def new_task_in_column(self, column_id):
        if self.project_sections_board == self.board_id:
            return
        if not getattr(self, 'permissions', {}).get('create', False):
            self.status.setText('Нет права создавать задачи на этой доске')
            return
        if not self.store or not self.board_id:
            return
        self.open_task({'board_id': self.board_id, 'column_id': column_id, 'title': ''})

    def set_access_restricted(self, restricted, message=''):
        if restricted:
            self.restricted_page.setText(message or RESTRICTED_SCREEN_TEXT)
        if restricted == self.access_restricted:
            return
        self.access_restricted = restricted
        self.window_pages.setCurrentWidget(self.restricted_page if restricted else self.workspace_page)
        if restricted:
            self.uot_snapshot = None
            for dialog in list(self.detail_windows.values()):
                QDialog.reject(dialog)
            self.summary_request += 1
            self.project_summary.clear_results()
            self.private_chats.stop()
            self.notifications.clear_private()
            self.redmine_client = None
            self.redmine_login = None
            self.reset_bugzilla_session()
            self.bugzilla_cards.clear()
            self.bugzilla_counts.clear()
            self.render_bugzilla_cards()
            self.last_snapshot = None
            self.displayed_boards.clear()
            self.generation += 1
            self.messenger.deactivate()
            self.hidden_task_dialogs = {dialog for dialog in self.dialogs if dialog.isVisible()}
            for dialog in self.findChildren(QDialog):
                if dialog.isVisible():
                    dialog.hide()
        else:
            if self.store:
                self.private_chats.start(self.store)
            self.render_bugzilla_cards()
            visible = {self.board_tabs.tabData(i) for i in range(self.board_tabs.count())}
            for dialog in self.hidden_task_dialogs & self.dialogs:
                if dialog.data['board_id'] in visible:
                    dialog.show()
            self.hidden_task_dialogs.clear()
            if not self.messenger.active:
                self.messenger.activate()

    def connect_store(self):
        if not self.folder:
            self.status.setText(self.installation_error or
                                'Администратору нужно указать папку базы в «Настройки → Интеграции → Подключение…».')
            return
        if self.loading:
            return
        self.loading = True
        def done(store, error):
            self.loading = False
            if isinstance(error, AccessRestricted):
                self.set_access_restricted(True, error.screen_message)
                return
            if isinstance(error, DatabaseTooNew):
                self.status.setText(str(error))
                return
            if error:
                self.status.setText('Общая папка недоступна: ' + error_text(error) + '. Проверьте путь в «Настройки → Интеграции → Подключение…» и нажмите «Обновить».')
                return
            self.uot_snapshot = None
            self.store = store
            self.waiting_writes = 0
            self.write_wait_label.hide()
            self.loading_overlay.set_write_wait('')

            def notify_wait(waiting):
                if not sip.isdeleted(self):
                    self.write_wait_changed.emit(store, waiting)

            store.write_priority.on_wait = notify_wait
            self.displayed_boards.clear()
            self.last_snapshot = None
            self.project_sync.clear()
            self.record_activity()
            self.private_chats.start(store)
            self.private_chat_button.setEnabled(True)
            self.notifications.poll()
            self.refresh(foreground=True)
        def connect():
            if self.installation_base is not None and not (Path(self.folder) / 'kanban.db').is_file():
                raise ValueError('В указанной папке нет kanban.db')
            return Store(self.folder)

        self.work_with_loading(connect, done, 'Подключение к TeamSync…')

    def filters_changed(self, *args):
        count = sum(bool(v) for v in (self.assignee_filter.currentData(), self.label_filter.currentData(), self.due_from.value(), self.due_to.value()))
        self.filter_toggle.setText('Фильтры ({})'.format(count) if count else 'Фильтры')
        self.generation += 1
        self.debounce.start(300)

    def update_board_badges(self, counts):
        self.board_counts = counts
        for board_id, chat in self.board_chats.items():
            chat.update_unread(counts.get(board_id, {}).get('chat', 0))
        def update_item(item):
            bid = item.data(0, Qt.UserRole)
            if bid is not None:
                badge = counts.get(bid, {'chat': 0, 'tasks': 0, 'total': 0})
                total = badge['total']
                title = item.data(0, Qt.UserRole + 2) or item.text(0)
                tooltip = '{}\nЧат: {} · Задачи: {}'.format(title, badge['chat'], badge['tasks'])
                item.setToolTip(0, tooltip)
            else:
                total = sum(update_item(item.child(index)) for index in range(item.childCount()))
                tooltip = 'Непрочитанных уведомлений: {}'.format(total)
            item.setText(1, '99+' if total > 99 else (str(total) if total else ''))
            item.setToolTip(1, tooltip)
            return total

        for row in range(self.board_tree.topLevelItemCount()):
            update_item(self.board_tree.topLevelItem(row))

    def activate_board_chat(self, board_id, name=''):
        if self.messenger.board_id == board_id:
            if name:
                self.messenger.board_name = name
                self.messenger.title_label.setText("Чат · " + name)
            return
        opened = self.messenger.isVisible()
        self.messenger.deactivate()
        if board_id not in self.board_chats:
            self.board_chats[board_id] = Messenger(self, board_id, name)
        self.messenger = self.board_chats[board_id]
        self.update_board_chat_button()
        if not self.access_restricted:
            self.messenger.activate(opened)

    def update_board_chat_button(self):
        chat = getattr(self, 'messenger', None)
        button = self.board_chat_button
        count = chat.unread if chat else 0
        button.setText('99+' if count > 99 else str(count) if count else '')
        label = f'Чат доски · непрочитанных: {count}'
        button.setAccessibleName(label)
        button.setToolTip(label)
        button.setVisible(bool(chat and chat.active and not chat.isVisible() and not self.access_restricted))

    def show_board_chat(self, board_id):
        if self.access_restricted:
            return
        for index in range(self.board_tabs.count()):
            if self.board_tabs.tabData(index) == board_id:
                self.board_tabs.setCurrentIndex(index)
                self.board_id = board_id
                self.activate_board_chat(board_id, self.board_tabs.tabText(index))
                self.messenger.open_chat()
                return
        self.status.setText('Доступ к доске отозван или доска архивирована. Обновите список досок.')
        self.refresh()

    def show_task_notification(self, task_id):
        self.open_personal_task({'id': task_id})

    def select_board_tab(self, index):
        if index < 0:
            return
        if self.summary_visible():
            self.project_summary.clear_results()
            self.project_summary.loading()
        self.board_id = self.board_tabs.tabData(index)
        title = self.board_tabs.tabText(index)
        node = self.board_items.get(self.board_id)
        self.board_title.setText(node.text(0) if node is not None else title)
        self.board_title.setToolTip(title)
        self.activate_board_chat(self.board_id, title)
        self.generation += 1
        self.pages.setCurrentIndex(0)
        self.refresh()

    def open_personal_task(self, task):
        task_id = task['id']
        def done(context, error):
            if error:
                self.status.setText('Не удалось открыть задачу: ' + error_text(error))
                return
            detail, columns = context
            for dialog in self.dialogs:
                if dialog.data.get('id') == task_id and dialog.isVisible():
                    dialog.render_extras(detail)
                    dialog.raise_()
                    dialog.activateWindow()
                    return
            self.show_task_dialog(detail, columns)
        self.work(lambda: self.store.task_context(task_id), done)

    def page_changed(self, index):
        self.generation += 1
        self.refresh()

    def select_board(self, current, previous):
        self.board_id = current.data(Qt.UserRole) if current else None
        self.activate_board_chat(self.board_id, current.text() if current else "")
        self.generation += 1
        self.refresh()

    def filters(self):
        quick = self.quick.currentIndex()
        return {'query': self.search.text(), 'priority': self.priority_filter.currentText() if self.priority_filter.currentIndex() else '', 'archived': self.archive_filter.isChecked(), 'assignee': getpass.getuser() if quick == 1 else (self.assignee_filter.currentData() or ''), 'overdue': quick == 2, 'unassigned': quick == 3, 'label': self.label_filter.currentData() or '', 'due_from': self.due_from.text().strip(), 'due_to': self.due_to.text().strip()}

    def drag_state_changed(self, active):
        self.drag_active = active
        if not active and self.refresh_deferred:
            self.refresh_deferred = False
            self.debounce.start(0)

    def show_board_loading(self, error=''):
        page = self.pages.currentIndex()
        pending = page in (0, 1, 2, 3) and self.displayed_boards.get(page) != self.board_id
        if pending:
            self.board_loading_sphere.setVisible(not error)
            self.board_loading_message.setText(error or 'Загрузка доски…')
            self.project_sync_status.hide()
        self.board_content.setCurrentWidget(self.board_loading_page if pending else self.pages)
        return pending

    def refresh(self, *, foreground=False):
        if self.drag_active:
            self.refresh_deferred = True
            return
        pending_write = self.pending_action and not self.access_restricted
        if self.store:
            was_pending = self.board_content.currentWidget() is self.board_loading_page
            message = 'Запись не завершена. Нажмите «Повторить запись».' if pending_write and not self.mutating else ''
            pending = self.show_board_loading(message)
            if pending != was_pending:
                self.update_board_controls()
                if not pending:
                    self.render_project_sync()
        live_sppi = self.mutating and self.sppi_view_board is not None and self.sppi_view_board == self.board_id
        if self.loading or (not live_sppi and (self.mutating or pending_write)):
            return
        if not self.store:
            self.connect_store()
            return
        f = self.filters()
        page = self.pages.currentIndex()
        view = ('board', 'list', 'timeline', 'statistics', 'personal', 'uot')[page]
        generation = self.generation
        bid = self.board_id
        store = self.store
        if page == 0 and self.project_sections.currentWidget() is self.identification_page and self.project_sections_board == bid:
            view = 'identification'
        elif page == 0 and self.project_sections.currentWidget() is self.bugzilla_page and self.project_sections_board == bid:
            view = 'bugs'
        elif self.summary_visible() and self.project_sections_board == bid:
            view = 'project_summary'
        self.loading = True
        if live_sppi:
            self.sppi_view_dirty = False
        def read():
            return store.board_snapshot(bid, f, view)
        def done(result, error):
            self.loading = False
            if self.store is not store:
                self.debounce.start(0)
                return
            if live_sppi and not self.mutating:
                self.debounce.start(0)
            elif (self.mutating and self.sppi_view_board == self.board_id and self.sppi_view_dirty
                  and not self.debounce.isActive()):
                self.debounce.start(300)
            if self.drag_active:
                self.refresh_deferred = True
                return
            if (live_sppi and not self.mutating) or (not live_sppi and (
                    self.mutating or (self.pending_action and not self.access_restricted))):
                return
            if generation != self.generation:
                self.debounce.start(1)
                return
            if isinstance(error, AccessRestricted):
                self.set_access_restricted(True, error.screen_message)
                return
            if error:
                self.show_board_loading('Не удалось загрузить доску. Повторите обновление.')
                self.status.setText('Обновление не выполнено: ' + error_text(error) + '. Можно повторить. Открытые формы сохранены.')
                return
            snapshot = (view, result, dt.date.today().isoformat(),
                        f.get('query') if view in ('identification', 'bugs') else None)
            if (snapshot == self.last_snapshot and bid == result[1]
                    and self.board_content.currentWidget() is self.pages):
                self.redmine_refresh_message = ''
                return
            self.last_snapshot = snapshot
            boards, selected, columns, tasks, totals, catalogs, personal = result
            self.permissions = catalogs.get('permissions', {})
            self.manageable_project_boards = set(catalogs.get('manageable_project_boards', ()))
            self.auto_refresh_minutes = catalogs.get('auto_refresh_minutes', 0)
            self.update_profile_button(*catalogs['profile'])
            self.apply_redmine_settings(catalogs.get('redmine'))
            self.apply_bugzilla_settings(catalogs['bugzilla'])
            self.users_button.setEnabled(True)
            self.create_board_button.setEnabled(True)
            if view == 'uot':
                self.render_uot(personal)
            elif page == 4:
                self.my_tasks.update_data(personal)
            elif page == 3:
                self.statistics.update_data(tasks, columns)
            elif page == 2:
                self.gantt_view.update_data(tasks, columns)
            elif page == 1:
                self.list_view.update_data(tasks, columns)
            structure = [(b['id'], b['name'], b['personal']) for b in boards]
            structure_changed = structure != getattr(self, 'tree_structure', None)
            if structure_changed:
                self.tree_structure = structure
                self.rebuild_board_tree(structure)
                for (_, board_id, _), dialog in list(self.detail_windows.items()):
                    if board_id is not None and board_id not in self.board_items:
                        QDialog.reject(dialog)
                for stored_board in self.bugzilla_cards.keys() - self.board_items.keys():
                    del self.bugzilla_cards[stored_board]
                for stored_board in self.bugzilla_counts.keys() - self.board_items.keys():
                    del self.bugzilla_counts[stored_board]
                for stored_board in self.bugzilla_links.keys() - self.board_items.keys():
                    del self.bugzilla_links[stored_board]
            self.create_project_item.setDisabled(not self.permissions.get('create_board', False))
            self.kris_projects = catalogs.get('kris_projects', [])
            delegated = self.permissions.get('kris_delegated', False)
            direct = self.permissions.get('sync_integrations', False)
            self.create_kris_item.setHidden(not (direct or delegated))
            self.create_kris_item.setDisabled(not self.kris_projects)
            self.kris_requests_item.setHidden(not (direct or delegated))
            wanted = [(b['id'], b['name']) for b in boards]
            current = [(self.board_tabs.tabData(i), self.board_tabs.tabText(i)) for i in range(self.board_tabs.count())]
            self.board_tabs.blockSignals(True)
            if wanted != current:
                while self.board_tabs.count():
                    self.board_tabs.removeTab(0)
                for board_id, name in wanted:
                    index = self.board_tabs.addTab(name)
                    self.board_tabs.setTabData(index, board_id)
            self.board_tabs.setCurrentIndex(next((i for i in range(self.board_tabs.count()) if self.board_tabs.tabData(i) == selected), -1))
            self.board_tabs.blockSignals(False)
            if bid != selected:
                self.filter_message.hide()
            self.update_catalog_filters(catalogs)
            if page in (0, 1, 2) and f != self.filters():
                self.debounce.start(1)
            self.board_id = selected
            if 'project_sync' in catalogs:
                self.project_sync[selected] = catalogs['project_sync']
            if 'bugzilla_count' in catalogs:
                count = catalogs['bugzilla_count']
                if count is not None:
                    self.bugzilla_counts[selected] = count
                elif self.bugzilla_counts.pop(selected, None) is not None:
                    self.bugzilla_cards.pop(selected, None)
            self.activate_board_chat(selected, next((b["name"] for b in boards if b["id"] == selected), ""))
            for chat_board_id, chat in self.board_chats.items():
                if chat_board_id is not None and not any(b["id"] == chat_board_id for b in boards):
                    chat.deactivate()
                    chat.messages.clear()
                    chat.avatars.clear()
                    chat.stickers.clear()
                    chat.missing_stickers.clear()
                    chat.timeline.clear()
                    chat.markup = None
            self.boards_list.blockSignals(True)
            self.boards_list.clear()
            for b in boards:
                item = QListWidgetItem(b['name'])
                item.setData(Qt.UserRole, b['id'])
                self.boards_list.addItem(item)
                if b['id'] == selected:
                    self.boards_list.setCurrentItem(item)
                    self.board_title.setText(b['name'])
                    self.board_title.setToolTip(b['name'])
            self.boards_list.blockSignals(False)
            if not selected:
                self.board_title.setText('Создайте первую доску')
            self.update_board_badges(self.board_counts)
            self.update_navigation()
            self.render_bugzilla_count()
            self.columns_data = columns
            if view == 'identification':
                self.identification_page.show_cards(selected, catalogs.get('identification_project'), tasks,
                                                    query=f.get('query', ''))
                self.project_sections.setTabText(1, 'ИД · {}'.format(len(tasks)) if tasks is not None else 'ИД')
            elif view == 'bugs' and selected is not None:
                self.bugzilla_links[selected] = catalogs['linked_bug_ids']
                if tasks is None:
                    self.bugzilla_cards.pop(selected, None)
                else:
                    self.bugzilla_cards[selected] = tasks['cards']
                self.render_bugzilla_cards()
            elif view == 'board':
                self.render_board(selected, columns, tasks, totals)
                if self.project_sections_board == selected:
                    self.ti_listing_data = tasks, columns
                    self.render_ti_list()
                    count = sum(totals.values())
                    self.project_sections.setTabText(0, 'Текущие работы · {}'.format(count))
            if page in (0, 1, 2, 3):
                self.displayed_boards[page] = selected
            self.show_board_loading()
            self.update_board_controls()
            recovering_access = self.access_restricted
            self.set_access_restricted(False)
            if view == 'project_summary' and (structure_changed or recovering_access):
                self.project_summary.clear_results()
                self.load_project_summary()
            if self.mutating:
                return
            if self.redmine_refresh_message:
                self.status.setText(self.redmine_refresh_message)
                self.redmine_refresh_message = ''
            else:
                self.status.clear()
        if foreground:
            self.work_with_loading(read, done, 'Обновление данных TeamSync…')
        else:
            self.work(read, done)

    def rebuild_board_tree(self, structure):
        self.board_tree.clear()
        self.board_items.clear()
        work = QTreeWidgetItem(self.board_tree, ['Рабочие доски'])
        projects = QTreeWidgetItem(self.board_tree, ['Проекты'])
        private = QTreeWidgetItem(self.board_tree, ['Личное'])
        private.setToolTip(0, 'Мои задачи и доски, видимые только вам')
        for folder in (work, projects, private):
            folder.setExpanded(True)
            folder.setIcon(0, symbol_icon('folder', color=NAVIGATION['nav_text']))

        self.my_tasks_item = QTreeWidgetItem(private, ['Мои задачи'])
        self.my_tasks_item.setFirstColumnSpanned(True)
        self.my_tasks_item.setData(0, Qt.UserRole + 1, 'my_tasks')
        self.my_tasks_item.setIcon(0, symbol_icon('task', color=NAVIGATION['nav_accent']))
        self.uot_item = QTreeWidgetItem(private, ['УОТ'])
        self.uot_item.setFirstColumnSpanned(True)
        self.uot_item.setData(0, Qt.UserRole + 1, 'uot')
        self.uot_item.setIcon(0, symbol_icon('folder', color=NAVIGATION['nav_accent']))
        create = QTreeWidgetItem(private, ['＋ Создать доску'])
        create.setFirstColumnSpanned(True)
        create.setData(0, Qt.UserRole + 1, 'create_personal')
        create.setToolTip(0, 'Создать личную доску — доступна только вам')

        groups = {}
        for board_id, name, personal_board in structure:
            project, separator, title = name.partition(' / ')
            if personal_board:
                parent, title = private, name
            elif separator:
                if project not in groups:
                    groups[project] = QTreeWidgetItem(projects, [project])
                    groups[project].setData(0, Qt.UserRole + 1, 'project')
                    groups[project].setExpanded(True)
                    groups[project].setToolTip(0, project)
                    groups[project].setIcon(0, symbol_icon('folder', color=NAVIGATION['nav_text']))
                parent = groups[project]
            else:
                parent, title = work, name
            item = QTreeWidgetItem(parent, [title])
            item.setData(0, Qt.UserRole, board_id)
            item.setData(0, Qt.UserRole + 2, name)
            item.setToolTip(0, name)
            item.setIcon(0, symbol_icon('board', color=NAVIGATION['nav_text']))
            self.board_items[board_id] = item

        self.create_project_item = QTreeWidgetItem(projects, ['＋ Создать доску'])
        self.create_project_item.setFirstColumnSpanned(True)
        self.create_project_item.setData(0, Qt.UserRole + 1, 'create_project')
        self.create_project_item.setToolTip(0, 'Создание доски в проекте доступно менеджеру и администратору')
        self.create_kris_item = QTreeWidgetItem(projects, ['Создать КРИС ТИ'])
        self.create_kris_item.setFirstColumnSpanned(True)
        self.create_kris_item.setData(0, Qt.UserRole + 1, 'create_kris')
        self.kris_requests_item = QTreeWidgetItem(projects, ['Мои заявки КРИС ТИ'])
        self.kris_requests_item.setFirstColumnSpanned(True)
        self.kris_requests_item.setData(0, Qt.UserRole + 1, 'kris_requests')

        archive = QTreeWidgetItem(private, ['Архив личных досок…'])
        archive.setFirstColumnSpanned(True)
        archive.setData(0, Qt.UserRole + 1, 'personal_archive')

    def render_board(self, board_id, columns, tasks, totals):
        board = None
        structure = (board_id, columns, self.project_sections_board == board_id)
        if structure != getattr(self, 'card_structure', None):
            self.card_structure = structure
            self.expanded_task_ids.clear()
            board = QWidget()
            board.setObjectName('BoardCanvas')
            row = QHBoxLayout(board)
            row.setSizeConstraint(QHBoxLayout.SetMinimumSize)
            inset = 0 if structure[2] else 4
            row.setContentsMargins(inset, 6, inset, 6)
            row.setSpacing(12)
            self.card_lists = []
            for column_index, column in enumerate(columns):
                panel = QWidget()
                panel.setObjectName('ColumnPanel')
                panel.setProperty('tone', column_index % 5)
                panel.setAttribute(Qt.WA_StyledBackground, True)
                panel.setMinimumWidth(210 if structure[2] else 236)
                panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
                layout = QVBoxLayout(panel)
                layout.setContentsMargins(6, 4, 6, 6)
                layout.setSpacing(10)
                label = QLabel(column['name'])
                label.setTextFormat(Qt.PlainText)
                label.setWordWrap(True)
                label.setObjectName('ColumnTitle')
                label.setMinimumHeight(56)
                header_row = QHBoxLayout()
                dot = QLabel()
                dot.setFixedSize(8, 8)
                dot.setStyleSheet('background: {}; border-radius: 3px;'.format(STAGE_COLORS[column_index % 5]))
                header_row.addWidget(dot)
                label.setText(column['name'])
                header_row.addWidget(label, 1)
                counter = QLabel()
                counter.setObjectName('CountBadge')
                header_row.addWidget(counter)
                options = None
                if structure[2]:
                    options = icon_button('more', 'Настройки колонки',
                                          lambda _=False, cid=column['id']: self.ti_column_menu(cid), header_row)
                layout.addLayout(header_row)
                add_task = button('Добавить задачу', lambda checked=False, cid=column['id']: self.new_task_in_column(cid), layout)
                add_task.setObjectName('AddColumnTask')
                set_symbol(add_task, 'plus')
                add_task.setVisible(board_id != self.project_sections_board)
                add_task.setCursor(Qt.PointingHandCursor)
                can_collapse_ti = structure[2] and redmine.status_key(column['name']) == 'ти открыто'
                cards = Cards(column['id'], self.expanded_task_ids,
                              expanded_ti_ids=self.expanded_ti_ids if can_collapse_ti else None)
                cards.counter = counter
                cards.column_options = options
                cards.add_task = add_task
                cards.empty_hint = QLabel('Нет карточек')
                cards.empty_hint.setObjectName('Muted')
                cards.empty_hint.setAlignment(Qt.AlignCenter)
                layout.removeWidget(add_task)
                layout.addWidget(cards.empty_hint)
                cards.details_requested.connect(self.load_card_details)
                cards.redmine_refresh_requested.connect(self.refresh_ti_card)
                cards.redmine_relation_requested.connect(self.follow_ti_relation)
                cards.itemClicked.connect(lambda item: self.open_task(item.data(Qt.UserRole)))
                cards.itemSelectionChanged.connect(lambda cards=cards: self.exclusive_selection(cards))
                cards.moved.connect(self.move_task)
                cards.dragging.connect(self.drag_state_changed)
                cards.setContextMenuPolicy(Qt.CustomContextMenu)
                cards.customContextMenuRequested.connect(lambda point, cards=cards: self.card_menu(cards, point))
                layout.addWidget(cards)
                layout.addWidget(add_task)
                layout.addStretch(1)
                row.addWidget(panel, 1)
                self.card_lists.append(cards)
            if not columns:
                row.addWidget(QLabel('Создайте доску, чтобы добавить задачи.'))
        tasks_by_column = {}
        for task in tasks:
            tasks_by_column.setdefault(task['column_id'], []).append(task)
        for column, cards in zip(columns, self.card_lists):
            count = totals.get(column['id'], 0)
            limit = column['wip_limit']
            warning = bool(limit and count > limit)
            cards.counter.setText(str(count) + (' / ' + str(limit) if limit else '') + (' Лимит превышен' if warning else ''))
            cards.counter.setToolTip('Лимит превышен' if warning else 'Количество задач')
            cards.add_task.setEnabled(self.permissions.get('create', False))
            cards.setDragEnabled(self.permissions.get('edit', False))
            cards.setAcceptDrops(self.permissions.get('edit', False))
            if cards.column_options is not None:
                cards.column_options.setVisible(self.permissions.get('manage', False))
        update_cards({cards.column_id: cards for cards in self.card_lists}, tasks_by_column,
                     self.task_notice_counts, self.expanded_task_ids)
        for cards in self.card_lists:
            cards.empty_hint.setVisible(not cards.count())
        if board is not None:
            self.scroll.setWidget(board)

    def render_ti_list(self, _=None):
        if self.project_work_views.currentWidget() is self.ti_list_view:
            self.ti_list_view.update_data(*self.ti_listing_data)

    def load_card_details(self, item):
        task = item.data(Qt.UserRole)
        key = (task['id'], task['version'])
        pending = getattr(self, 'pending_card_details', set())
        self.pending_card_details = pending
        if key in pending:
            return
        pending.add(key)
        def done(details, error):
            pending.discard(key)
            lists = self.card_lists + list(self.my_tasks.card_lists.values())
            for cards in lists:
                for row in range(cards.count()):
                    current = cards.item(row)
                    data = current.data(Qt.UserRole)
                    if (data['id'], data['version']) != key or not current.data(EXPANDED_ROLE):
                        continue
                    start = cards.visualItemRect(current).height()
                    if error:
                        current.setData(DETAILS_ROLE, dict(data, details_error=True, description='Подробности недоступны: ' + error_text(error)))
                    elif details['version'] == key[1]:
                        current.setData(DETAILS_ROLE, dict(data, **details))
                    else:
                        self.refresh()
                    cards.animate_card_height(current, start)
        self.work(lambda: self.store.card_details(task['id']), done)

    def update_catalog_filters(self, catalogs):
        assignees = [(u['login'], u['display_name']) for u in sorted(catalogs['users'], key=lambda u: u['display_name'].casefold())]
        labels = [(l['name'], l['name']) for l in sorted(catalogs['labels'], key=lambda l: l['name'].casefold())]
        people, departments = catalogs.get('ti_filters', ((), ()))
        assignees += [('redmine:' + person, person + ' · ТИ') for person in people]
        labels += [('redmine:' + department, department + ' · Отдел') for department in departments]
        for combo, options, placeholder in ((self.assignee_filter, assignees, 'Все исполнители'),
                                             (self.label_filter, labels, 'Все метки')):
            selected = combo.currentData()
            if [(combo.itemData(i), combo.itemText(i)) for i in range(combo.count())] == [('', placeholder)] + options:
                continue
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(placeholder, '')
            for value, label in options:
                combo.addItem(label, value)
            combo.setCurrentIndex(max(0, combo.findData(selected)))
            combo.blockSignals(False)

    def open_catalog(self, kind, *, select_user_id=None):
        if not self.store or (kind == 'labels' and not self.board_id):
            self.status.setText('Сначала выберите доску и подключитесь к данным')
            return
        key = ('catalog', self.board_id if kind == 'labels' else None, kind)
        existing = self.activate_detail_window(key)
        if existing is not None:
            if select_user_id is not None:
                existing.select_user_id = select_user_id
                existing.load()
            return
        dialog = CatalogDialog(self.store, self.board_id, kind, self, select_user_id=select_user_id)
        dialog.changed.connect(self.refresh)
        self.show_detail_window(key, dialog)

    def open_private_chat(self, user_id, name):
        if self.store is not None and not self.access_restricted:
            self.private_chats.open(user_id, name)

    def show_join_notification(self, user_id):
        if self.store is not None and not self.access_restricted:
            self.open_catalog('users', select_user_id=user_id)

    def exclusive_selection(self, source):
        if source.selectedItems():
            for cards in self.card_lists:
                if cards is not source:
                    cards.clearSelection()

    def selected_task(self):
        for cards in self.card_lists:
            if cards.selectedItems():
                return cards.selectedItems()[0].data(Qt.UserRole)
        return None

    def open_selected(self):
        task = self.selected_task()
        if task:
            self.open_task(task)
        else:
            self.status.setText('Выберите задачу')

    def open_task(self, task):
        if task.get('redmine_id'):
            self.show_redmine_task(task)
            return
        if task.get('id') and 'history' not in task:
            self.open_personal_task(task)
        else:
            self.show_task_dialog(task, self.columns_data)

    def show_task_dialog(self, task, columns):
        if self.access_restricted:
            return
        d = TaskDialog(self.store, columns, task, self)
        self.dialogs.add(d)
        d.changed.connect(self.refresh)
        d.destroyed.connect(lambda: self.dialogs.discard(d))
        self.show_card_window(d)

    def open_identification_card(self, card, *, board_id=None):
        if self.access_restricted:
            return
        board_id = self.board_id if board_id is None else board_id
        key = ('identification', board_id, card.get('issue_id') or card['number'])
        if self.activate_detail_window(key) is not None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(card['number'] + ' · ИД')
        dialog.setMinimumWidth(440)
        layout = QVBoxLayout(dialog)
        heading = QLabel(card.get('subject') or card['number'])
        heading.setTextFormat(Qt.PlainText)
        heading.setWordWrap(True)
        heading.setObjectName('Heading')
        layout.addWidget(heading)
        form = QFormLayout()
        for label, value in (('Номер', card['number']), ('Статус', card['status']), ('Согласовано', card['approval'])):
            field = QLabel(value or '—')
            field.setTextFormat(Qt.PlainText)
            field.setWordWrap(True)
            form.addRow(label, field)
        style_form(form)
        layout.addLayout(form)
        layout.addWidget(QLabel('Связанные ТИ'))
        for target in card.get('link_targets', ()):
            def follow(_=False, data=target):
                self.open_board_ti(data)
            link = button(target['label'], follow, layout, 'chip')
            set_symbol(link, 'doc')
        if not card.get('link_targets'):
            layout.addWidget(QLabel('Не привязано'))
        button('Закрыть', dialog.accept, layout)
        self.show_detail_window(key, dialog)

    def open_board_ti(self, target):
        if self.access_restricted:
            return
        node = self.board_items.get(target['board_id'])
        if node is None:
            self.status.setText('Связанная доска недоступна.')
            return
        self.select_tree_board(node, 0)
        self.update_navigation()
        self.project_sections.setCurrentIndex(0)
        self.search.clear()
        task = {'board_id': target['board_id'], 'redmine_id': target['issue_id']}
        if target.get('discussion'):
            task['discussion'] = True
            task['comment_id'] = target.get('comment_id')
        self.show_redmine_task(task)

    def related_identification(self, number, board_id):
        store = self.store

        def done(snapshot, error):
            if self.store is not store or self.access_restricted:
                return
            if error or snapshot[1] != board_id:
                self.status.setText(error_text(error) if error else 'Проектная доска недоступна.')
                return
            card = next((entry for entry in snapshot[3] or () if entry['number'] == number), None)
            if card is None:
                self.status.setText('Основание не найдено в загруженных ИД этой доски.')
                return
            if self.board_id == board_id:
                self.pages.setCurrentIndex(0)
                self.project_sections.setCurrentWidget(self.identification_page)
                self.search.clear()
            self.open_identification_card(card, board_id=board_id)

        self.work(lambda: store.board_snapshot(board_id, {}, 'identification'), done)

    def follow_ti_relation(self, kind, value, task):
        if self.access_restricted or task['board_id'] not in self.board_items:
            return
        if kind == 'basis':
            self.related_identification(value, task['board_id'])
            return
        board_id = task['board_id']
        if self.board_id == board_id:
            self.pages.setCurrentIndex(0)
            self.project_sections.setCurrentWidget(self.bugzilla_page)
            self.search.clear()
        if value in self.load_bugzilla_cards(board_id):
            self.open_bugzilla_card(value, board_id=board_id)
        else:
            self.open_bugzilla_page(value)

    def show_redmine_task(self, task):
        store = self.store
        if not store or self.access_restricted:
            return

        board_id, issue_id = task['board_id'], task['redmine_id']
        key = ('ti', board_id, issue_id)

        def activate_existing():
            dialog = self.activate_detail_window(key)
            if dialog is not None and task.get('discussion'):
                dialog.open_discussion(task.get('comment_id'))
            return dialog is not None

        if activate_existing():
            return

        def load():
            tasks = store.redmine_tasks(board_id, issue_id=issue_id, include_archived=True,
                                        include_bug_deadline=True, include_uot=True)
            return tasks, store.columns(board_id), store.catalogs(board_id)['permissions']

        def done(result, error):
            if self.store is not store or self.access_restricted:
                return
            if error:
                self.status.setText(error_text(error))
                return
            if board_id not in self.board_items or activate_existing():
                return
            tasks, columns, card_permissions = result
            current = next((entry for entry in tasks if entry['issue_id'] == issue_id), None)
            if current is None:
                return
            dialog = QDialog(self)
            progress = current['kris_progress']
            label = redmine.issue_label(current['tracker_name'], current['issue_id'], progress,
                                        references=current['issue_references'])
            dialog.setWindowTitle('{} #{} · Redmine'.format(label, current['issue_id']))
            available = self.screen().availableGeometry()
            width = min(1040, available.width() - 24)
            height = min(760, available.height() - 48)
            dialog.setMinimumWidth(min(430, width))
            layout = QVBoxLayout(dialog)
            layout.setContentsMargins(16, 10, 16, 12)
            layout.setSpacing(10)
            board_item = self.board_items.get(current['board_id'])
            context = 'Карточка ТИ' + (f'  /  {board_item.text(0)}' if board_item is not None else '')
            window_bar = QHBoxLayout()
            window_bar.addWidget(ti_text(context, 'Muted'), 1)
            coding_button = None
            if not current['archived'] and (card_permissions['sync_integrations'] or card_permissions['kris_delegated']):
                coding_button = button('В кодирование', lambda: send_to_coding(), window_bar, 'primary')
            close_top = button('×', dialog.reject, window_bar, 'chip')
            close_top.setAccessibleName('Закрыть карточку ТИ')
            close_top.setFixedSize(32, 32)
            layout.addLayout(window_bar)

            identity = QWidget()
            identity.setObjectName('TiIdentity')
            identity.setAttribute(Qt.WA_StyledBackground)
            identity_layout = QVBoxLayout(identity)
            identity_layout.setContentsMargins(14, 12, 14, 14)
            identity_layout.setSpacing(8)
            meta = QHBoxLayout()
            meta.setSpacing(8)
            reference = ti_text(label, 'TiReference')
            reference.setToolTip(f'Redmine #{current["issue_id"]}')
            reference.setTextInteractionFlags(Qt.TextSelectableByMouse)
            meta.addWidget(reference)
            source_url = None
            if self.redmine_url:
                source_url = QUrl(f'{self.redmine_url.rstrip("/")}/issues/{current["issue_id"]}')
            source = button('Redmine', lambda: open_redmine(), meta, 'chip')
            source.setAccessibleName('Открыть задачу ТИ в Redmine')
            source.setEnabled(source_url is not None)
            source.setToolTip('Открыть задачу в браузере' if source_url is not None else 'Адрес Redmine не настроен')
            status_combo = status_save = approve = None
            can_edit_status = not current['archived'] and card_permissions['edit_external'] and columns
            if can_edit_status:
                status_combo = FitComboBox()
                status_combo.setAccessibleName('Статус задачи ТИ')
                status_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
                status_combo.setMinimumContentsLength(8)
                status_combo.setMaximumWidth(320)
                for column in columns:
                    status_combo.addItem(column['name'], column['id'])
                    status_combo.setItemData(status_combo.count() - 1, column['name'], Qt.ToolTipRole)
                status_combo.setCurrentIndex(status_combo.findData(current['column_id']))
                status_combo.setToolTip(current['status'])
                meta.addWidget(status_combo, 1)
                approve = button('Согласовать', lambda: approve_cz(), meta, 'chip')
                approve.setToolTip(f'Установить «Да» в поле «{redmine.CZ_APPROVAL_FIELD}» в Redmine')
                status_save = QPushButton('Сохранить статус')
                status_save.setAutoDefault(False)
                status_save.setEnabled(False)
            else:
                meta.addWidget(ti_text(current['status'], 'FactChip'))
            meta.addStretch()
            identity_layout.addLayout(meta)
            identity_layout.addWidget(ti_text(current['title'], 'Heading'))
            references = current['issue_references']
            people = references.get('ti_responsible') or []
            initials = ''
            if people:
                role = 'Ответственный за выпуск ТИ'
                name = ', '.join(person['name'] for person in people)
                if len(people) == 1:
                    initials = people[0].get('initials') or ''
            else:
                role = 'Исполнитель в Redmine'
                name = (references.get('summary') or {}).get('assignee')
            if name:
                person = QHBoxLayout()
                if initials:
                    avatar = ti_text(initials, 'TiPersonInitials')
                    avatar.setAlignment(Qt.AlignCenter)
                    avatar.setFixedSize(34, 34)
                    person.addWidget(avatar)
                captions = QVBoxLayout()
                captions.setSpacing(2)
                captions.addWidget(ti_text(role, 'Muted'))
                captions.addWidget(ti_text(name, 'fieldLabel'))
                person.addLayout(captions, 1)
                identity_layout.addLayout(person)
            layout.addWidget(identity)

            tabs = QTabWidget()
            tabs.setObjectName('TiDetailTabs')
            tabs.setAccessibleName('Разделы карточки ТИ')
            tab_bar = tabs.tabBar()
            tab_bar.setObjectName('TiDetailTabBar')
            tab_bar.setExpanding(False)
            tab_bar.setUsesScrollButtons(True)
            tab_bar.setElideMode(Qt.ElideNone)
            overview = TiOverview()
            overview.set_progress(progress)
            ti_page(tabs, 'Обзор', overview)
            button('Все подзадачи', lambda: tabs.setCurrentIndex(1), overview.deadline_actions, 'quiet')
            layout.addWidget(tabs, 1)

            check = references.get('check_sheet')
            check_panel = ti_panel(overview.records, 'Лист проверки')
            check_badge = ti_text(check or 'Нет данных', 'FactChip')
            check_badge.setProperty('tone', redmine.APPROVAL_COLORS.get(redmine.status_key(check or '')))
            check_panel.addWidget(check_badge, alignment=Qt.AlignLeft)

            basis_panel = ti_panel(overview.records, 'Основания')
            for value in references.get('basis', ()):
                number = redmine.basis_number(value)
                status = references.get('basis_statuses', {}).get(value)
                if number:
                    def basis(_=False, entry=number):
                        self.follow_ti_relation('basis', entry, current)
                    chip = button(number, basis, basis_panel, 'chip')
                    chip.setObjectName('TiBasisChip')
                    chip.setProperty('tone', redmine.basis_tone(status))
                    chip.setToolTip(status or 'Задача не найдена')
                    basis_panel.setAlignment(chip, Qt.AlignLeft)
                    basis_panel.addWidget(ti_text(status or 'Задача не найдена', 'Muted'))
                else:
                    chip = ti_text(value, 'FactChip')
                    chip.setProperty('tone', redmine.basis_tone(status))
                    basis_panel.addWidget(chip, alignment=Qt.AlignLeft)
            if not references.get('basis'):
                basis_panel.addWidget(ti_text('Нет оснований', 'Muted'))

            bug_panel = ti_panel(overview.records, 'Связанные баги')
            bug_deadline_badge = ti_text(bug_deadline_text(current), 'FactChip')
            bug_deadline_badge.setProperty('tone', current['bug_deadline_tone'])
            bug_panel.addWidget(bug_deadline_badge, alignment=Qt.AlignLeft)
            linked_entries = QVBoxLayout()
            bug_panel.addLayout(linked_entries)
            unlinked_panel = ti_panel(overview.records, 'Непривязанные баги')
            unlinked_entries = QVBoxLayout()
            unlinked_panel.addLayout(unlinked_entries)
            link_bugs_button = None
            if not current['archived'] and source_url is not None:
                link_bugs_button = button('Привязать баги', lambda: link_bugs(), unlinked_panel, 'chip')
            alert_buttons = []
            timer = QTimer(dialog)

            def blink_bugs():
                phase = not alert_buttons[0].property('bugAlert')
                for chip in alert_buttons:
                    chip.setProperty('bugAlert', phase)
                    chip.style().unpolish(chip)
                    chip.style().polish(chip)
                    chip.update()

            timer.timeout.connect(blink_bugs)
            dialog.finished.connect(timer.stop)

            def bug_chip(panel, number):
                def open_bug():
                    self.follow_ti_relation('bug', number, current)
                chip = button('#' + number, open_bug, panel, 'chip')
                panel.setAlignment(chip, Qt.AlignLeft)
                return chip

            def render_bug_links():
                timer.stop()
                alert_buttons.clear()
                for entries in (linked_entries, unlinked_entries):
                    while entries.count():
                        widget = entries.takeAt(0).widget()
                        widget.hide()
                        widget.deleteLater()
                numbers = dict.fromkeys(number for raw in current['issue_references'].get('bugs', ())
                                        for number in bugzilla.reference_numbers(raw))
                mismatches = current.get('mismatched_bugs', {})
                for number in numbers:
                    chip = bug_chip(linked_entries, number)
                    if number in mismatches:
                        warning = bug_mismatch_text(number, mismatches[number])
                        chip.setToolTip(warning)
                        chip.setAccessibleDescription(warning)
                        chip.setProperty('bugAlert', True)
                        alert_buttons.append(chip)
                    else:
                        chip.setToolTip(f'Баг #{number} · Bugzilla')
                if alert_buttons:
                    timer.start(BUG_ALERT_INTERVAL_MS)
                if not numbers:
                    linked_entries.addWidget(ti_text('Нет связанных багов', 'Muted'))
                elif (self.can_comment_bug(board_id) and not current['archived']
                      and all(self.bugzilla_config.get(key) for key in ('url', 'domain'))):
                    button('Изменить все баги ТИ…',
                           lambda: self.edit_ti_bugs(current, dialog),
                           linked_entries, 'chip')
                unlinked = current.get('unlinked_bugs', ())
                for number in unlinked:
                    chip = bug_chip(unlinked_entries, number)
                    chip.setToolTip(f'Баг #{number} · Найден по номеру ТИ в Bugzilla')
                    chip.setProperty('bugAlert', True)
                unlinked_panel.parentWidget().setVisible(bool(unlinked))

            render_bug_links()

            dialog_open = True
            parent_id = (progress or {}).get('parent_id')
            subtasks = (progress or {}).get('subtasks') or []
            kris_create = None
            kris_manual = None
            kris_plan = None
            delegated_status = delegated_assignee = None
            drafts = {}
            checked = set()
            shared = {}
            message = QuietStatus()
            message.setWordWrap(True)
            message.setTextFormat(Qt.PlainText)
            message.clear()

            def open_redmine(url=source_url):
                if url is not None and not self.access_restricted and not QDesktopServices.openUrl(url):
                    message.setText('Не удалось открыть задачу в браузере.')

            def update_status_button():
                if status_combo is not None:
                    target = status_combo.currentData()
                    status_save.setEnabled(status_combo.isEnabled() and target is not None and target != current['column_id'])
                    status_combo.setToolTip(current['status'] if target == current['column_id'] else status_combo.currentText())

            def coding_column():
                return next((entry['name'] for entry in columns if entry['id'] == current['column_id']), '')

            def update_coding_button(busy=False):
                if coding_button is not None:
                    coding_button.setEnabled(not busy and redmine.status_key(coding_column()) in redmine.TI_CODING_COLUMNS)
                    coding_button.setToolTip('Перевести баги и отправить заявку на кодирование КРИС ТИ'
                                             if coding_button.isEnabled() else
                                             'Доступно в колонках «Согласовано с РП» и «ТИ открыто»')

            def set_busy(busy):
                if status_combo is not None:
                    status_combo.setEnabled(not busy)
                    approve.setEnabled(not busy)
                    update_status_button()
                if link_bugs_button is not None:
                    link_bugs_button.setEnabled(not busy)
                update_coding_button(busy)
                for row, subtask in enumerate(subtasks):
                    enabled = bool(parent_id and subtask.get('id') and not busy)
                    table.cellWidget(row, 2).setEnabled(enabled)
                    table.cellWidget(row, 3).setEnabled(enabled)
                table.setEnabled(not busy)
                update_kris_selection()
                if kris_create is not None:
                    kris_create.setEnabled(not busy and bool(card_redmine_url))
                if kris_manual is not None:
                    kris_manual.setEnabled(not busy and bool(card_redmine_url))
                if kris_plan is not None:
                    kris_plan.setEnabled(not busy and bool(card_redmine_url))

            def update_kris_selection():
                kris_save.setEnabled(table.isEnabled() and bool(drafts or (checked and shared)))
                if delegated_status is not None:
                    ready = bool(parent_id and checked and table.isEnabled() and card_redmine_url)
                    delegated_status.setEnabled(ready and any(
                        subtask.get('id') in checked and redmine.status_key(subtask['status']) != redmine.KRIS_CODING_STATUS
                        for subtask in subtasks))
                    delegated_assignee.setEnabled(ready)
                if not checked:
                    selection_info.setText('Отметьте нужные строки и измените статус или срок в одной из них.')
                    return
                hidden = sum(table.isRowHidden(row) for row, subtask in enumerate(subtasks)
                             if subtask.get('id') in checked)
                parts = [f'Выбрано: {len(checked)}']
                if hidden:
                    parts.append(f'Скрыто фильтром: {hidden}')
                if 'status' in shared:
                    _, (_, name) = shared['status']
                    parts.append(f'Статус: {name}')
                if 'due' in shared:
                    _, (due,) = shared['due']
                    parts.append(f'Срок: {date_text(due) if due else "без срока"}')
                selection_info.setText(' · '.join(parts))

            def check_subtask(item):
                if item.column() != 0 or not item.flags() & Qt.ItemIsUserCheckable:
                    return
                issue_id = subtasks[item.row()]['id']
                if item.checkState() == Qt.Checked:
                    checked.add(issue_id)
                else:
                    checked.discard(issue_id)
                    if not checked:
                        shared.clear()
                update_kris_selection()

            def stage(subtask_id, field, value):
                draft = drafts.setdefault(subtask_id, {})
                if value is None:
                    draft.pop(field, None)
                else:
                    draft[field] = value
                if not draft:
                    drafts.pop(subtask_id)
                finished('')

            def stage_change(subtask_id, field, value):
                if subtask_id not in checked:
                    stage(subtask_id, field, value)
                    return
                if value is None:
                    shared.pop(field, None)
                else:
                    key = 'status' if field == 'status' else 'due_date'
                    baselines = {subtask.get('id'): subtask.get(key) for subtask in subtasks}
                    baselines[subtask_id] = value[0]
                    shared[field] = (baselines, value[1:])
                finished('')

            def save_ti_status():
                target = status_combo.currentData()
                if not status_save.isEnabled():
                    return
                column = status_combo.currentText()
                set_busy(True)
                message.setText('Сохранение статуса ТИ…')

                def saved(result, error):
                    if not dialog_open or self.access_restricted:
                        return
                    if result is not None:
                        status, revision = result
                        current.update(status=status, column_id=target, revision=revision)
                        bug_deadline_badge.setProperty('tone', redmine.ti_bug_deadline_tone(current['bug_deadline'], column))
                        bug_deadline_badge.style().unpolish(bug_deadline_badge)
                        bug_deadline_badge.style().polish(bug_deadline_badge)
                        status_combo.setToolTip(status)
                        update_ti_actions()
                    else:
                        status_combo.setCurrentIndex(status_combo.findData(current['column_id']))
                    set_busy(False)
                    message.setText(error or 'Статус ТИ обновлён.')

                if not self.save_ti_status(dialog, current, target, column, saved):
                    saved(None, self.status.text())

            def approve_cz():
                set_busy(True)
                message.setText('Сохранение согласования ЦЗ…')

                def saved(result, error):
                    if not dialog_open or self.access_restricted:
                        return
                    if result is not None:
                        approvals, revision = result
                        current.update(approvals=approvals, revision=revision)
                        render_approvals()
                    set_busy(False)
                    message.setText(error or 'Согласование ЦЗ сохранено.')

                if not self.save_ti_approval(dialog, current, saved):
                    saved(None, self.status.text())

            def send_to_coding():
                column = coding_column()
                set_busy(True)
                message.setText('Подготовка перевода в кодирование…')

                def sent(result, error):
                    if not dialog_open or self.access_restricted:
                        return
                    set_busy(False)
                    if result is None:
                        message.setText(error)
                        return
                    count, request_id, due = result
                    text = f'Багов обработано: {count}. Заявка #{request_id} отправлена менеджеру КРИС ТИ. Срок: {date_text(due)}.'
                    message.setText('\n'.join(filter(None, (text, error))))
                    self.poll_kris_queue()

                if not self.send_ti_to_coding(dialog, current, column, sent):
                    set_busy(False)
                    message.setText(self.status.text())

            def link_bugs():
                numbers = tuple(current.get('unlinked_bugs', ()))
                if not numbers:
                    return
                set_busy(True)
                message.setText('Привязка багов в Redmine…')

                def saved(result, error):
                    if not dialog_open or self.access_restricted:
                        return
                    if result is not None:
                        updated, count = result
                        current['unlinked_bugs'] = updated.get('unlinked_bugs', [])
                        current['mismatched_bugs'] = updated.get('mismatched_bugs', {})
                        current.update(issue_references=updated['issue_references'], revision=updated['revision'],
                                       bug_deadline=updated['bug_deadline'], bug_deadline_tone=updated['bug_deadline_tone'])
                        bug_deadline_badge.setText(bug_deadline_text(current))
                        bug_deadline_badge.setProperty('tone', current['bug_deadline_tone'])
                        bug_deadline_badge.style().unpolish(bug_deadline_badge)
                        bug_deadline_badge.style().polish(bug_deadline_badge)
                        render_bug_links()
                        error = error or (f'Привязано багов: {count}.' if count else
                                          'Список обновлён. Выбранные баги уже не требуют привязки.')
                    finished(error)

                if not self.link_ti_bugs(dialog, current, numbers, saved):
                    saved(None, self.status.text())

            if status_combo is not None:
                status_combo.currentIndexChanged.connect(update_status_button)
                status_save.clicked.connect(save_ti_status)

            def apply_active_filter():
                for row, subtask in enumerate(subtasks):
                    done = 'выполнено' in redmine.status_key(subtask['status'])
                    table.setRowHidden(row, active_only.isChecked() and done)
                table.fit_height()
                tabs.setTabText(1, f'Подзадачи ({len(subtasks)})')
                update_kris_selection()

            def render_subtasks():
                has_rows = bool(subtasks)
                table.setVisible(has_rows)
                active_only.setVisible(has_rows)
                selection_info.setVisible(has_rows)
                kris_save.setVisible(has_rows and tabs.currentIndex() == 1)
                empty_notice.setText('Обновите ТИ, чтобы загрузить подзадачи.' if progress and 'subtasks' not in progress
                                     else 'Нет подзадач')
                empty_notice.setVisible(not has_rows)
                root_name = (progress or {}).get('subject')
                root_label.setText(f'#{parent_id} · {root_name}' if root_name else f'КРИС_ТИ #{parent_id}')
                root_label.setVisible(bool(parent_id))
                root_link.setVisible(bool(parent_id and card_redmine_url))
                if kris_create is not None:
                    kris_create.setText('Добавить подзадачу' if parent_id else 'Создать КРИС_ТИ')
                with QSignalBlocker(table):
                    table.setRowCount(len(subtasks))
                    for row, subtask in enumerate(subtasks):
                        values = (subtask['title'] or '—', subtask['assignee'] or 'Не назначена', subtask['status'] or '—')
                        for column, value in enumerate(values[:2]):
                            item = QTableWidgetItem(value)
                            item.setToolTip(value)
                            if column == 0:
                                font = table.font()
                                font.setWeight(font.DemiBold)
                                item.setFont(font)
                                if parent_id and subtask.get('id'):
                                    item.setCheckState(Qt.Checked if subtask['id'] in checked else Qt.Unchecked)
                                else:
                                    item.setFlags(item.flags() & ~Qt.ItemIsUserCheckable)
                            table.setItem(row, column, item)
                        status_item = QTableWidgetItem()
                        status_item.setData(Qt.AccessibleTextRole, values[2])
                        table.setItem(row, 2, status_item)
                        combo = KrisStatusCombo()
                        combo.setObjectName('KrisApprovalStatus')
                        status = values[2]
                        key = redmine.status_key(status)
                        if key.startswith('выполнено'):
                            combo.setProperty('tone', 'green')
                        elif key == 'кодирование':
                            combo.setProperty('tone', 'yellow')
                        combo.addItem(status)
                        draft = drafts.get(subtask.get('id'), {})
                        if 'status' in draft:
                            _, status_id, name = draft['status']
                            combo.addItem(name, status_id)
                            combo.setCurrentIndex(1)
                        combo.setToolTip(combo.currentText())
                        combo.setAccessibleName('Статус: {}'.format(subtask['title'] or subtask.get('id') or '—'))
                        combo.options_requested.connect(lambda widget=combo, entry=subtask: load_options(widget, entry))
                        combo.activated[int].connect(lambda index, widget=combo, entry=subtask: stage_status(widget, entry, index))
                        table.setCellWidget(row, 2, combo)
                        due = draft['due'][1] if 'due' in draft else subtask.get('due_date')
                        due = date_text(due) if due else '—'
                        deadline_item = QTableWidgetItem()
                        deadline_item.setData(Qt.AccessibleTextRole, due)
                        table.setItem(row, 3, deadline_item)
                        deadline = QPushButton(due)
                        deadline.setObjectName('KrisDueDate')
                        deadline.setAutoDefault(False)
                        deadline.setToolTip('Срок завершения · нажмите для изменения')
                        deadline.setAccessibleName(f'Срок завершения: {values[0]} · {due}')
                        deadline.clicked.connect(lambda _, entry=subtask, widget=deadline: edit_kris_due_date(entry, widget))
                        table.setCellWidget(row, 3, deadline)
                apply_active_filter()
                set_busy(False)

            def finished(error):
                if not dialog_open or self.access_restricted:
                    return
                set_busy(False)
                message.setText(error or ('Есть несохранённые изменения подзадач.' if drafts or shared else ''))

            def load_options(combo, subtask):
                url = self.redmine_url
                set_busy(True)
                message.setText('Загрузка доступных статусов…')

                def loaded(result, error):
                    if not dialog_open or self.access_restricted:
                        return
                    if error:
                        finished(error)
                        return
                    expected, options, from_catalog = result
                    pending = combo.currentData()
                    combo.clear_transitions()
                    if not options:
                        if pending is not None:
                            stage(subtask['id'], 'status', None)
                        combo.setToolTip(combo.currentText())
                        finished('Нет статусов, совпадающих с kris_statuses.json.' if from_catalog
                                 else 'Для этой подзадачи нет доступных переходов.')
                        return
                    combo.transition_context = (url, expected)
                    hint = ('Статусы отфильтрованы по kris_statuses.json. Redmine проверит переход при сохранении.'
                            if from_catalog else 'Доступные статусы загружены. Выберите статус в списке.')
                    combo.set_transitions(options)
                    if pending is not None:
                        selection = combo.findData(pending)
                        if selection >= 0:
                            combo.setCurrentIndex(selection)
                        else:
                            stage(subtask['id'], 'status', None)
                            hint = 'Выбранный статус больше недоступен. Выберите другой из списка.'
                    combo.setToolTip(combo.currentText())
                    finished(hint)
                    QTimer.singleShot(0, combo.open_transitions)

                if not self.load_kris_status_options(dialog, current, parent_id, subtask['id'], loaded):
                    finished(self.status.text())

            def stage_status(combo, subtask, index):
                subtask_id = subtask['id']
                status_id = combo.itemData(index)
                name = combo.itemText(index)
                if subtask_id in checked:
                    previous = drafts.get(subtask_id, {}).get('status')
                    combo.setCurrentIndex(max(0, combo.findData(previous[1])) if previous else 0)
                combo.setToolTip(combo.currentText())
                if status_id is None:
                    stage_change(subtask_id, 'status', None)
                    return
                url, expected = combo.transition_context
                if self.redmine_url != url:
                    combo.clear_transitions()
                    combo.transition_context = None
                    stage(subtask['id'], 'status', None)
                    finished('Адрес Redmine изменился. Откройте список статусов заново.')
                    return
                stage_change(subtask_id, 'status', (expected, status_id, name))

            def edit_kris_due_date(subtask, deadline):
                subtask_id = subtask['id']
                url = self.redmine_url
                set_busy(True)
                message.setText('Загрузка срока завершения…')

                def read_due_date(client, _rid, _statuses):
                    role, _ = store.kris_status_context(current['board_id'], current['issue_id'], subtask_id, parent_id)
                    return redmine.kris_due_date(client, subtask_id, parent_id, role), []

                def loaded(expected, error):
                    if not dialog_open or self.access_restricted:
                        return
                    if error:
                        finished(error)
                        return
                    menu = QMenu(deadline)
                    menu.setAccessibleName(deadline.accessibleName())
                    calendar = DeadlineCalendar()
                    calendar.setAccessibleName('Календарь срока завершения')
                    pending = drafts.get(subtask_id, {}).get('due')
                    value = pending[1] if pending else expected
                    if subtask_id in checked and 'due' in shared:
                        _, (value,) = shared['due']
                    date = QDate.fromString(value or '', Qt.ISODate)
                    calendar.setSelectedDate(date if date.isValid() else QDate.currentDate())
                    calendar_action = QWidgetAction(menu)
                    calendar_action.setDefaultWidget(calendar)
                    menu.addAction(calendar_action)

                    def choose(due_date):
                        menu.close()
                        if self.store is not store or self.redmine_url != url:
                            finished('Подключение к Redmine изменилось. Откройте карточку ТИ заново.')
                            return
                        if subtask_id in checked:
                            stage_change(subtask_id, 'due', (expected, due_date))
                            return
                        text = date_text(due_date) if due_date else '—'
                        deadline.setText(text)
                        deadline.setAccessibleName(f'Срок завершения: {subtask["title"]} · {text}')
                        stage(subtask_id, 'due', (expected, due_date) if due_date != expected else None)

                    def select_date(date):
                        choose(date.toString(Qt.ISODate))

                    calendar.clicked.connect(select_date)
                    calendar.activated.connect(select_date)
                    menu.addAction('Без срока', lambda: choose(None))
                    menu.aboutToHide.connect(menu.deleteLater)
                    finished('')
                    menu.popup(deadline.mapToGlobal(deadline.rect().bottomLeft()))
                    calendar.setFocus()

                if not self.redmine_operation(read_due_date, 'Срок КРИС_ТИ загружен', completed=loaded,
                                              owner=dialog, refresh_board=False, busy_message='Загрузка срока…'):
                    finished(self.status.text())

            def save_subtasks():
                if not kris_save.isEnabled():
                    return
                if self.store is not store or self.redmine_url != card_redmine_url:
                    finished('Подключение к Redmine изменилось. Откройте карточку ТИ заново.')
                    return
                pending = {issue_id: dict(fields) for issue_id, fields in drafts.items()}
                for subtask in subtasks:
                    issue_id = subtask.get('id')
                    if issue_id not in checked:
                        continue
                    for field, (baselines, value) in shared.items():
                        key = 'status' if field == 'status' else 'due_date'
                        expected = baselines.get(issue_id, subtask.get(key))
                        pending.setdefault(issue_id, {})[field] = (expected, *value)
                set_busy(True)
                message.setText('Сохранение изменений подзадач…')

                def saved(result, error):
                    nonlocal progress, subtasks
                    if not dialog_open or self.access_restricted:
                        return
                    if result is not None:
                        progress, saved_ids = result
                        for issue_id in saved_ids:
                            drafts.pop(issue_id, None)
                        checked.difference_update(saved_ids)
                        subtasks = progress['subtasks']
                        checked.intersection_update(subtask.get('id') for subtask in subtasks)
                        if not checked:
                            shared.clear()
                        overview.set_progress(progress)
                        render_subtasks()
                    elif error:
                        for row, subtask in enumerate(subtasks):
                            if subtask.get('id') in pending:
                                table.cellWidget(row, 2).transition_context = None
                    finished(error or ('Изменения подзадач сохранены.' if result is not None else ''))

                if not self.save_kris_changes(dialog, current, parent_id, pending, saved):
                    finished(self.status.text())

            def create_kris():
                prompt = QDialog(dialog)
                prompt.setWindowModality(Qt.WindowModal)
                prompt.setWindowTitle(kris_create.text())
                prompt.setMinimumWidth(390)
                fields = QVBoxLayout(prompt)
                form = QFormLayout()
                title_input = QLineEdit()
                title_input.setAccessibleName('Название')
                form.addRow('Название', title_input)
                fields.addLayout(form)
                hint = QuietStatus()
                fields.addWidget(hint)
                actions = QHBoxLayout()
                actions.addStretch()
                submit = button('Создать', prompt.accept, actions, 'primary')
                button('Отмена', prompt.reject, actions)
                fields.addLayout(actions)

                def validate_title(text):
                    length = len(text.strip())
                    submit.setEnabled(1 <= length <= redmine.KRIS_TITLE_LIMIT)
                    hint.setText(f'Не более {redmine.KRIS_TITLE_LIMIT} символов.' if length > redmine.KRIS_TITLE_LIMIT else '')

                title_input.textChanged.connect(validate_title)
                title_input.returnPressed.connect(submit.click)
                validate_title('')
                title_input.setFocus()
                accepted = prompt.exec_() == QDialog.Accepted
                title = title_input.text().strip()
                prompt.deleteLater()
                if not accepted:
                    return
                if self.store is not store or self.redmine_url != card_redmine_url:
                    finished('Подключение к Redmine изменилось. Откройте карточку ТИ заново.')
                    return
                set_busy(True)
                def queued(request_id, error):
                    if dialog_open and not self.access_restricted:
                        finished(error or f'Заявка #{request_id} отправлена выбранному менеджеру.')

                self.enqueue_ti_kris(dialog, current, queued, manual=dict(title=title, parent_id=parent_id))

            def preview_kris(append_component=None):
                append_parent = parent_id if append_component else None
                def ready():
                    return (dialog_open and not self.access_restricted
                            and self.store is store and self.redmine_url == card_redmine_url)

                def context():
                    if append_component:
                        return KrisQueue(store).append_context(current['board_id'], current['issue_id'], append_parent)
                    return store.kris_creation_context(current['board_id'], current['issue_id'])

                def submit_plan(owner, rows, points, reviewed, completed):
                    if not ready():
                        completed('Подключение или доступ изменились. Откройте карточку ТИ заново.')
                        return
                    set_busy(True)

                    def queued(request_id, error):
                        if dialog_open and not self.access_restricted:
                            finished(error or f'Заявка #{request_id} отправлена выбранному менеджеру.')
                        completed(error)

                    self.enqueue_ti_kris(owner, current, queued, rows=rows, points=points,
                                         append_parent=append_parent)

                set_busy(True)
                self.open_kris_plan(dialog, current['issue_id'], context, ready, finished, submit_plan,
                                    append_component=append_component)

            def add_kris_group():
                component, accepted = QInputDialog.getItem(dialog, 'Добавить подзадачу', 'Что добавить',
                                                           ['Приложение', 'БД ПИВ'], 0, False)
                if accepted:
                    preview_kris(append_component=component)

            def request_manager_edit(action):
                ids = tuple(sorted(checked))
                if not ids or not parent_id:
                    return
                statuses = [entry['status'] for entry in subtasks if entry.get('id') in ids]
                url = self.redmine_url
                board, ti = current['board_id'], current['issue_id']
                set_busy(True)

                def read(client, _rid, _statuses):
                    _, _, project = store.kris_edit_context(board, ti, ids, parent_id, include_project=True)
                    if action == 'status':
                        return redmine.kris_delegated_status_choices(client, statuses), []
                    members, _ = kris_creation.project_members(client, self.redmine_project_id(project))
                    return {uid: person.get('name') or f'#{uid}' for uid, person in members.items()}, []

                def loaded(result, error):
                    if not dialog_open:
                        return
                    if error or not result:
                        finished(error or 'Redmine не вернул доступных вариантов.')
                        return
                    options = {f'{name} (#{uid})': uid for uid, name in result.items()}
                    label = 'Новый статус' if action == 'status' else 'Новый исполнитель'
                    value, accepted = QInputDialog.getItem(dialog, label, f'{label} · подзадач выбрано {len(ids)}',
                                                          sorted(options, key=str.casefold), 0, False)
                    if not accepted:
                        finished('')
                        return
                    target_id = options[value]
                    name = result[target_id]
                    deadline = None
                    if action == 'status' and redmine.status_key(name) == redmine.KRIS_CODING_STATUS:
                        deadline = self.choose_kris_coding_due(dialog)
                        if not deadline:
                            finished('')
                            return

                    def queued(request_id, failure):
                        if dialog_open:
                            finished(error_text(failure) if failure else f'Заявка #{request_id} отправлена менеджеру КРИС ТИ.')
                            if failure is None:
                                self.poll_kris_queue()

                    self.work_with_loading(
                        lambda: KrisQueue(store).enqueue_manager_edit(board, ti, parent_id, ids, url, action, target_id,
                                                                     target_name=name, due_date=deadline),
                        queued, 'Отправка заявки…', owner=dialog)

                if not self.redmine_operation(read, 'Варианты загружены', completed=loaded, owner=dialog,
                                              refresh_board=False, busy_message='Загрузка вариантов из Redmine…'):
                    finished(self.status.text())

            subtask_page = QWidget()
            subtask_layout = QVBoxLayout(subtask_page)
            subtask_layout.setContentsMargins(2, 12, 2, 12)
            subtask_layout.setAlignment(Qt.AlignTop)
            subtask_scroll = ti_page(tabs, 'Подзадачи', subtask_page)
            subtask_panel = ti_panel(subtask_layout, 'Подзадачи КРИС_ТИ')
            subtask_panel.setContentsMargins(10, 12, 10, 12)
            card_redmine_url = self.redmine_url
            root_label = ti_text('', 'Muted')
            root_row = QHBoxLayout()
            root_row.addWidget(root_label, 1)
            root_link = button('Открыть КРИС_ТИ в Redmine',
                               lambda: open_redmine(QUrl(f'{card_redmine_url.rstrip("/")}/issues/{parent_id}')),
                               root_row, 'chip')
            root_link.setObjectName('KrisParentLink')
            subtask_panel.addLayout(root_row)
            toolbar = QHBoxLayout()
            active_only = QCheckBox('Только активные')
            toolbar.addWidget(active_only)
            toolbar.addStretch()
            can_create_from_card = card_permissions['sync_integrations']
            can_append_kris = bool(parent_id and card_permissions['kris_delegated'])
            if not current['archived'] and (can_create_from_card or can_append_kris):
                kris_create = button('Создать КРИС_ТИ', lambda: add_kris_group() if parent_id else preview_kris(),
                                     toolbar, 'primary')
                if not card_redmine_url:
                    kris_create.setToolTip('Адрес Redmine не настроен')
            subtask_panel.addLayout(toolbar)
            if not current['archived'] and (self.permissions.get('sync_integrations') or
                                            self.permissions.get('kris_delegated')):
                delegated_actions = QHBoxLayout()
                delegated_status = button('Статус через менеджера…', lambda: request_manager_edit('status'), delegated_actions, 'chip')
                delegated_assignee = button('Исполнитель через менеджера…', lambda: request_manager_edit('assign'),
                                            delegated_actions, 'chip')
                delegated_actions.addStretch()
                subtask_panel.addLayout(delegated_actions)
            empty_notice = ti_text('', 'Muted')
            subtask_panel.addWidget(empty_notice)
            kris_save = QPushButton('Сохранить изменения')
            kris_save.setAutoDefault(False)
            kris_save.clicked.connect(save_subtasks)
            table = KrisApprovalTable(len(subtasks))
            table.setMaximumWidth(680)
            selection_info = ti_text('', 'Muted')
            subtask_panel.addWidget(selection_info)
            centered = QHBoxLayout()
            centered.addStretch()
            centered.addWidget(table, 1)
            centered.addStretch()
            subtask_panel.addLayout(centered)

            def scroll_to_subtask(item, _previous):
                if item is not None:
                    rect = table.visualItemRect(item)
                    y = table.viewport().mapTo(subtask_page, rect.center()).y()
                    subtask_scroll.ensureVisible(subtask_scroll.horizontalScrollBar().value(), y, 0, rect.height() // 2)

            table.currentItemChanged.connect(scroll_to_subtask)
            table.itemChanged.connect(check_subtask)
            active_only.toggled.connect(apply_active_filter)
            if subtasks and not parent_id:
                message.setText('Обновите карточку ТИ, чтобы получить идентификаторы подзадач.')
            render_subtasks()
            if references.get('children'):
                children_panel = ti_panel(subtask_layout, 'Подзадачи Redmine')
                for child in references['children']:
                    children_panel.addWidget(ti_text('#{} {} · {}'.format(child['id'], child['title'], child['status'] or '—')))

            uot_page = QWidget()
            uot_layout = QVBoxLayout(uot_page)
            uot_layout.setAlignment(Qt.AlignTop)
            ti_page(tabs, 'УОТ', uot_page)
            for entry in current.get('uot_tasks', ()):
                panel = ti_panel(uot_layout, entry['title'])
                panel.addWidget(ti_text(f'Срок · {date_text(entry["due_date"])}'))
            if not current.get('uot_tasks'):
                uot_layout.addWidget(ti_text('Нет доступных связанных задач УОТ.', 'Muted'))

            discussion_page = TiDiscussion(self, current['board_id'], current['issue_id'], comment_id=task.get('comment_id'))
            tabs.addTab(discussion_page, 'Обсуждение')

            def open_discussion(comment_id):
                discussion_page.comment_id = comment_id
                tabs.setCurrentWidget(discussion_page)
                discussion_page.poll()

            dialog.open_discussion = open_discussion
            if task.get('discussion'):
                tabs.setCurrentWidget(discussion_page)

            approval_panel = ti_panel(overview.work, 'Согласования по отделам')
            approval_grid = QGridLayout()
            approval_grid.setSpacing(8)
            approval_grid.setColumnStretch(0, 1)
            approval_panel.addLayout(approval_grid)

            def render_approvals():
                while approval_grid.count():
                    widget = approval_grid.takeAt(0).widget()
                    widget.hide()
                    widget.deleteLater()
                for row, approval in enumerate(current['approvals']):
                    name, status = approval['department'], approval['status']
                    approval_grid.addWidget(ti_text(name), row, 0)
                    badge = ti_text(status, 'FactChip')
                    badge.setAccessibleName(f'{name} · {status}')
                    badge.setProperty('tone', redmine.APPROVAL_COLORS.get(redmine.status_key(status)))
                    approval_grid.addWidget(badge, row, 1, Qt.AlignRight | Qt.AlignVCenter)
                if not current['approvals']:
                    approval_grid.addWidget(ti_text('Нет согласований', 'Muted'), 0, 0)

            render_approvals()

            actions = QPushButton('Действия')
            actions.setAutoDefault(False)
            menu = QMenu(actions)
            remove = menu.addAction(
                'Убрать с доски', lambda: self.unlink_redmine_task(current, dialog, permissions=card_permissions))
            archive = menu.addAction(
                'Восстановить' if current['archived'] else 'Архивировать',
                lambda: self.archive_ti(current, dialog, columns=columns, permissions=card_permissions))
            if can_create_from_card and kris_create is not None:
                kris_manual = menu.addAction('Создать КРИС_ТИ вручную…', create_kris)
                kris_manual.setEnabled(bool(card_redmine_url))
                kris_plan = menu.addAction('План подзадач КРИС_ТИ…', preview_kris)
                kris_plan.setEnabled(bool(card_redmine_url))
            actions.setMenu(menu)
            window_bar.insertWidget(1, actions)

            def update_ti_actions():
                remove.setVisible(self.can_unlink_redmine_task(current, permissions=card_permissions))
                archive.setVisible(self.can_archive_ti(current, columns=columns, permissions=card_permissions))
                if kris_manual is not None:
                    kris_manual.setVisible(not parent_id)
                actions.setVisible(remove.isVisible() or archive.isVisible() or kris_plan is not None)

            update_ti_actions()
            footer = QHBoxLayout()
            footer.setSpacing(8)
            footer.addWidget(message, 1)
            footer.addStretch(1)
            update_coding_button()
            footer.addWidget(kris_save)
            tabs.currentChanged.connect(lambda index: kris_save.setVisible(index == 1 and bool(subtasks)))
            kris_save.setVisible(tabs.currentIndex() == 1 and bool(subtasks))
            if status_save is not None:
                footer.addWidget(status_save)
            button('Закрыть', dialog.accept, footer)
            layout.addLayout(footer)
            dialog.resize(width, height)

            def closed():
                nonlocal dialog_open
                discussion_page.stop()
                dialog_open = False

            dialog.finished.connect(closed)
            self.show_detail_window(key, dialog)

        self.work(load, done)

    def save_ti_status(self, dialog, task, target, column, completed):
        board_id, issue_id = task['board_id'], task['issue_id']
        expected = task['status'], task['column_id']
        store, url = self.store, self.redmine_url

        def apply(client, rid, statuses):
            store.require_ti_status_target(board_id, issue_id, expected, target, column)
            columns = [entry['name'] for entry in store.columns(board_id)]
            result = redmine.change_ti_status(client, issue_id, expected[0], column, statuses, columns=columns)
            try:
                revision = store.save_ti_status(board_id, issue_id, expected, target, column, result, url, rid)
            except (ValueError, OSError, sqlite3.Error, Busy):
                return None, ['Статус изменён в Redmine. Не удалось обновить доску. Обновите карточку по #ID.']
            return (result[0], revision), []

        return self.redmine_operation(apply, 'Статус ТИ обновлён', completed=completed,
                                      busy_message='Сохранение статуса ТИ…', owner=dialog)

    def save_ti_approval(self, dialog, task, completed):
        board_id, issue_id = task['board_id'], task['issue_id']
        store, url = self.store, self.redmine_url

        def apply(client, rid, _statuses):
            revision = store.ti_approval_context(board_id, issue_id)
            redmine.approve_ti_cz(client, issue_id)
            try:
                result = store.save_ti_approval(board_id, issue_id, revision, url, rid)
            except (ValueError, OSError, sqlite3.Error, Busy):
                return None, ['ЦЗ согласовано в Redmine. Не удалось обновить доску. Обновите карточку по #ID.']
            return result, []

        return self.redmine_operation(apply, 'Согласование ЦЗ сохранено', completed=completed,
                                      busy_message='Сохранение согласования ЦЗ…', owner=dialog)

    def link_ti_bugs(self, dialog, task, numbers, completed):
        board_id, issue_id = task['board_id'], task['issue_id']
        store, url = self.store, self.redmine_url

        def apply(client, rid, _statuses):
            store.require_ti_bug_link(board_id, issue_id)
            with store.reserve_redmine_write(f'ti_bug_links:{issue_id}', 'Другой участник уже привязывает баги к этой ТИ.'):
                current, = store.redmine_tasks(board_id, issue_id=issue_id, include_bug_deadline=True)
                available = set(current.get('unlinked_bugs', ()))
                pending = [number for number in numbers if number in available]
                if not pending:
                    return (current, 0), []
                bugs = redmine.append_ti_bugs(client, issue_id, pending)
                try:
                    store.save_ti_bug_links(board_id, issue_id, current['revision'], bugs, url, rid)
                    updated, = store.redmine_tasks(board_id, issue_id=issue_id, include_bug_deadline=True)
                except (ValueError, OSError, sqlite3.Error, Busy):
                    return None, ['Баги привязаны в Redmine. Не удалось обновить доску. Обновите карточку по #ID.']
                return (updated, len(pending)), []

        return self.redmine_operation(apply, 'Баги привязаны', completed=completed,
                                      busy_message='Привязка багов в Redmine…', owner=dialog)

    def send_ti_to_coding(self, dialog, task, column, completed):
        store, redmine_url = self.store, self.redmine_url
        if not (task.get('kris_progress') or {}).get('parent_id'):
            self.status.setText('Сначала привяжите КРИС_ТИ к карточке.')
            return False
        config = self.bugzilla_config.copy()
        login = password = None
        remember = False
        scope = config['url'], self.bugzilla_login_for(config)
        epoch = self.password_epochs['bugzilla']
        if task['issue_references'].get('bugs'):
            if not all(config.values()):
                self.status.setText('Укажите адрес и домен Bugzilla в настройках подключения.')
                return False
            credentials = self.prompt_bugzilla_export(scope[1], self.bugzilla_password(scope), 'comment', owner=dialog)
            if credentials is None or self.store is not store or self.access_restricted:
                return False
            _, password, remember = credentials
            login = scope[1]
        base = self.redmine_config_base()
        rejected = False

        def send(client, rid, _statuses):
            nonlocal rejected
            try:
                return ti_coding.send(store, client, base, task, column, redmine_url, config,
                                      {'login': login, 'password': password}, self.bugzilla_deadline_zone(store),
                                      rid, self.redmine_progress.emit)
            except bugzilla.BugzillaAuthError:
                rejected = True
                raise

        def done(result, error):
            if self.store is store and self.bugzilla_config == config and not self.access_restricted:
                if rejected:
                    self.reject_bugzilla_password(scope, password)
                elif result is not None and login:
                    self.bugzilla_session = (*scope, password)
                    if remember:
                        error += self.remember_password('bugzilla', epoch, *scope, password)
            completed(result, error)

        return self.redmine_operation(send, 'Заявка на кодирование отправлена', completed=done, owner=dialog,
                                      busy_message='Перевод ТИ в кодирование…')

    def choose_kris_coding_due(self, parent):
        dialog = QDialog(parent)
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setWindowTitle('Срок завершения для кодирования')
        layout = QVBoxLayout(dialog)
        deadline = DateField(empty_text='Выберите дату')
        layout.addWidget(deadline)
        actions = QHBoxLayout()
        actions.addStretch()
        confirm = button('Продолжить', dialog.accept, actions, 'primary')
        confirm.setEnabled(False)
        deadline.changed.connect(lambda: confirm.setEnabled(bool(deadline.value())))
        button('Отмена', dialog.reject, actions)
        layout.addLayout(actions)
        value = deadline.value() if dialog.exec_() == QDialog.Accepted else None
        dialog.deleteLater()
        return value

    def poll_kris_queue(self):
        store, url = self.store, self.redmine_url
        permissions = getattr(self, 'permissions', {})
        if (store is None or not url or self.access_restricted or self.kris_queue_running
                or not permissions.get('sync_integrations') or permissions.get('admin')):
            return
        self.kris_queue_running = True
        base = self.redmine_config_base()
        if self.kris_worker is None or self.kris_worker.store is not store:
            self.kris_worker = KrisQueue(store)
        queue = self.kris_worker

        def run():
            if not queue.worker_enabled():
                return
            credentials = self.saved_passwords.load('kris-redmine', url)
            if credentials is None:
                credentials = self.saved_passwords.load('redmine', url, store.login)
            queue.process_one(url, credentials, base)

        def done(_, error):
            self.kris_queue_running = False
            if error and self.store is store and not isinstance(error, (Busy, AccessDenied, AccessRestricted)):
                self.status.setText('Очередь КРИС ТИ недоступна. ' + error_text(error))

        self.work(run, done, background=True)

    def edit_kris_queue_login(self):
        store, url = self.store, self.redmine_url
        if store is None or not url:
            self.status.setText('Сначала настройте адрес Redmine.')
            return
        if not self.saved_passwords.available:
            self.status.setText('Локальное сохранение пароля доступно в Windows.')
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Вход Redmine для очереди КРИС ТИ')
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        login = QLineEdit(self.redmine_login or store.login)
        password = QLineEdit()
        password.setEchoMode(QLineEdit.Password)
        form.addRow('Логин Redmine', login)
        form.addRow('Пароль Redmine', password)
        layout.addLayout(form)
        notice = ti_text('Вход сохраняется в вашем профиле Windows и используется для очереди.', 'Muted')
        layout.addWidget(notice)
        actions = QHBoxLayout()
        actions.addStretch()
        save = button('Проверить и сохранить', lambda: submit(), actions, 'primary')
        button('Закрыть', dialog.reject, actions)
        layout.addLayout(actions)
        opened = True

        def submit():
            name, secret = login.text().strip(), password.text()
            if not name or not secret:
                notice.setText('Введите логин и пароль Redmine.')
                return
            password.clear()

            def verify():
                if self.store is not store or not KrisQueue(store).worker_enabled():
                    raise AccessDenied('Эти настройки доступны менеджеру, выполняющему заявки КРИС ТИ.')
                redmine.connect(url, name, secret)
                self.saved_passwords.save('kris-redmine', url, name, secret)

            def saved(_, error):
                if not opened:
                    return
                if error:
                    notice.setText(error_text(error))
                else:
                    dialog.accept()
                    self.poll_kris_queue()

            self.work_with_loading(verify, saved, 'Проверка входа в Redmine…', owner=dialog)

        password.returnPressed.connect(save.click)
        dialog.exec_()
        opened = False
        password.clear()
        dialog.deleteLater()

    def edit_kris_delegation(self):
        if self.store is None or self.access_restricted or not self.permissions.get('sync_integrations'):
            return
        queue = KrisQueue(self.store)
        dialog = QDialog(self)
        dialog.setWindowTitle('Делегирование создания КРИС ТИ')
        dialog.resize(510, 460)
        layout = QVBoxLayout(dialog)
        manager = None
        if self.permissions.get('admin'):
            form = QFormLayout()
            manager = QComboBox()
            manager.addItem('Не выбран', None)
            form.addRow('Менеджер, выполняющий заявки', manager)
            layout.addLayout(form)
        layout.addWidget(ti_text('Разрешить отправку заявок', 'SectionTitle'))
        people = QListWidget()
        layout.addWidget(people, 1)
        notice = ti_text('', 'Muted')
        layout.addWidget(notice)
        actions = QHBoxLayout()
        actions.addStretch()
        save = button('Сохранить', lambda: submit(), actions, 'primary')
        save.setEnabled(False)
        button('Закрыть', dialog.reject, actions)
        layout.addLayout(actions)
        opened = True
        initial = {}
        initial_manager = None

        def loaded(result, error):
            nonlocal initial_manager
            if not opened:
                return
            if error:
                notice.setText(error_text(error))
                return
            chosen, users = result
            initial_manager = chosen
            for user in users:
                uid = user['id']
                caption = f'{user["display_name"]} ({user["login"]})'
                if manager is not None and user['role'] == 'manager':
                    manager.addItem(caption, uid)
                item = QListWidgetItem(caption, people)
                item.setData(Qt.UserRole, uid)
                item.setCheckState(Qt.Checked if user['allowed'] else Qt.Unchecked)
                initial[uid] = bool(user['allowed'])
            if manager is not None:
                manager.setCurrentIndex(max(0, manager.findData(chosen)))
            save.setEnabled(True)

        def submit():
            grants = {item.data(Qt.UserRole): item.checkState() == Qt.Checked
                      for item in (people.item(i) for i in range(people.count()))}
            if manager is None:
                changes = {uid: allowed for uid, allowed in grants.items() if allowed != initial[uid]}
                apply = partial(queue.set_employee_permissions, changes)
            else:
                allowed = [uid for uid, enabled in grants.items() if enabled]
                expected = initial_manager, [uid for uid, enabled in initial.items() if enabled]
                apply = partial(queue.configure, manager.currentData(), allowed, expected=expected)

            def saved(_, error):
                if not opened:
                    return
                if error:
                    notice.setText(error_text(error))
                else:
                    dialog.accept()
                    self.refresh()

            self.work_with_loading(apply, saved, 'Сохранение разрешений…', owner=dialog)

        self.work(queue.settings, loaded)
        dialog.exec_()
        opened = False
        dialog.deleteLater()

    def open_kris_request_history(self):
        if self.store is None or self.access_restricted:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Мои заявки КРИС ТИ')
        screen = self.screen().availableGeometry()
        dialog.resize(min(1080, screen.width() - 32), min(610, screen.height() - 40))
        layout = QVBoxLayout(dialog)
        panel, load = self.kris_history_panel(own=True)
        layout.addWidget(panel, 1)
        close = QHBoxLayout()
        close.addStretch()
        button('Закрыть', dialog.reject, close)
        layout.addLayout(close)
        load()
        dialog.exec_()
        dialog.deleteLater()

    def kris_history_panel(self, *, own=False):
        queue = KrisQueue(self.store)
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        table = QTableWidget(0, 7)
        table.setAccessibleName('История создания КРИС ТИ')
        table.setHorizontalHeaderLabels(['Заявка', 'Создана', 'Сотрудник', 'Выполняет', 'Проект', 'ТИ', 'Статус'])
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setSelectionMode(QTableWidget.SingleSelection)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(table, 1)
        details = QPlainTextEdit()
        details.setReadOnly(True)
        details.setMaximumHeight(120)
        layout.addWidget(details)
        if own:
            feedback = QLabel()
            feedback.setTextFormat(Qt.PlainText)
            feedback.setWordWrap(True)
            feedback.hide()
            layout.addWidget(feedback)
        actions = QHBoxLayout()
        refresh = button('Обновить', lambda: load(), actions)
        cancel = button('Отменить заявку', lambda: cancel_request(), actions, 'danger') if own else None
        redmine_link = button('Открыть КРИС ТИ в Redmine', lambda: open_link(), actions)
        actions.addStretch()
        layout.addLayout(actions)
        entries = []

        def selected():
            row = table.currentRow()
            return entries[row] if 0 <= row < len(entries) else None

        def show_details():
            entry = selected()
            redmine_link.setEnabled(bool(entry and entry['root_id']))
            if cancel is not None:
                cancel.setEnabled(bool(refresh.isEnabled() and entry and entry['state'] == 'queued'))
            if entry is None:
                details.clear()
                return
            lines = []
            edit = entry['edit']
            if edit:
                scope = 'Смена исполнителя' if edit['action'] == 'assign' else 'Смена статуса'
                lines.append(f'{scope} · {edit.get("target_name") or "#" + str(edit["target_id"])}')
                lines.append('Подзадачи · ' + ', '.join(f'#{uid}' for uid in edit['issue_ids']))
                if edit.get('due_date'):
                    lines.append('Срок завершения · ' + date_text(edit['due_date']))
            if entry['finished_at']:
                label = 'Отменено' if entry['state'] == 'cancelled' else 'Завершено'
                lines.append(f'{label} · ' + date_text(entry['finished_at'], True, self.timezone))
            if entry['started_at']:
                lines.append('Последняя попытка · ' + date_text(entry['started_at'], True, self.timezone))
            if entry['state'] == 'queued':
                if entry['manager_changed']:
                    lines.append('Назначенный менеджер больше не выполняет заявки КРИС ТИ.')
                elif entry['retry_at']:
                    retry = dt.datetime.fromtimestamp(entry['retry_at'], dt.timezone.utc).isoformat()
                    lines.append('Следующая попытка возможна после · ' + date_text(retry, True, self.timezone))
                elif entry['queue_busy']:
                    other = f" #{entry['blocking_id']}" if entry['blocking_id'] else ''
                    lines.append(f'Менеджер обрабатывает другую заявку{other}.')
                elif not entry['started_at']:
                    lines.append('TeamSync менеджера ещё не зафиксировал начало обработки.')
            if entry['root_id']:
                label = 'обработано подзадач' if edit else 'новых подзадач'
                lines.append(f'КРИС_ТИ #{entry["root_id"]} · {label}: {entry["child_count"] or 0}')
            details.setPlainText('\n'.join(filter(None, (*lines, entry['message']))))

        def open_link():
            entry = selected()
            if entry and entry['root_id']:
                QDesktopServices.openUrl(QUrl(f'{entry["redmine_url"].rstrip("/")}/issues/{entry["root_id"]}'))

        def load():
            if not refresh.isEnabled():
                return
            entry = selected()
            selected_id = entry['id'] if entry else None
            refresh.setEnabled(False)
            if cancel is not None:
                cancel.setEnabled(False)

            def loaded(result, error):
                if sip.isdeleted(panel):
                    return
                refresh.setEnabled(True)
                if error:
                    details.setPlainText(error_text(error))
                    return
                entries[:] = result
                table.setRowCount(len(entries))
                selected_row = 0
                for row, entry in enumerate(entries):
                    if entry['id'] == selected_id:
                        selected_row = row
                    state = KRIS_REQUEST_STATES[entry['state']]
                    values = (f'#{entry["id"]}', date_text(entry['created_at'], True, self.timezone),
                              entry['requester'], entry['manager'], entry['project'], f'#{entry["issue_id"]}',
                              state)
                    for column, value in enumerate(values):
                        table.setItem(row, column, QTableWidgetItem(value))
                if entries:
                    table.selectRow(selected_row)
                    show_details()
                else:
                    details.setPlainText('Пока нет записей.')

            self.work(lambda: queue.history(own=own), loaded)

        def cancel_request():
            entry = selected()
            if cancel is None or not cancel.isEnabled() or entry is None:
                return
            request_id = entry['id']
            prompt = f'Отменить заявку КРИС ТИ #{request_id}?'
            if entry['started_at']:
                prompt += '\nУже выполненные в Redmine изменения сохранятся.'
            if QMessageBox.question(panel, 'Отмена заявки', prompt, QMessageBox.Yes | QMessageBox.No,
                                    QMessageBox.No) != QMessageBox.Yes:
                return
            refresh.setEnabled(False)
            cancel.setEnabled(False)
            feedback.setText('Отмена заявки…')
            feedback.show()

            def cancelled(result, error):
                if sip.isdeleted(panel):
                    return
                refresh.setEnabled(True)
                if error:
                    feedback.setText(error_text(error))
                elif result:
                    feedback.setText(f'Заявка #{request_id} отменена.')
                else:
                    feedback.setText(f'Статус заявки #{request_id} изменился. Отмена недоступна.')
                load()

            self.work(lambda: queue.cancel(request_id), cancelled)

        table.itemSelectionChanged.connect(show_details)
        redmine_link.setEnabled(False)
        if cancel is not None:
            cancel.setEnabled(False)
        return panel, load

    def open_project_kris_creation(self):
        store, url = self.store, self.redmine_url
        direct = self.permissions.get('sync_integrations', False)
        can_delegate = self.permissions.get('kris_delegated', False)
        if store is None or self.access_restricted or not (direct or can_delegate):
            return
        names = self.kris_projects
        if not names:
            return

        dialog = QDialog(self)
        dialog.setWindowTitle('Создать КРИС ТИ')
        dialog.setMinimumWidth(420)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        project = QComboBox()
        project.addItems(names)
        node = self.board_items.get(self.project_sections_board)
        if node is not None:
            project.setCurrentText(node.parent().text(0))
        issue = QLineEdit()
        form.addRow('Проект TeamSync', project)
        form.addRow('ID ТИ или редакции в Redmine', issue)
        layout.addLayout(form)
        notice = ti_text('', 'Muted')
        layout.addWidget(notice)
        actions = QHBoxLayout()
        button('Мои заявки', self.open_kris_request_history, actions)
        actions.addStretch()
        load = button('Загрузить ТИ', lambda: start(), actions, 'primary')
        button('Закрыть', dialog.reject, actions)
        layout.addLayout(actions)
        opened = True

        def ready():
            return (opened and not self.access_restricted and self.store is store and self.redmine_url == url)

        def start():
            if not ready():
                notice.setText('Подключение или доступ изменились. Откройте форму заново.')
                return
            value = issue.text().strip().lstrip('#').strip()
            if not value.isascii() or not value.isdecimal() or len(value) > 19 or not 0 < int(value) <= 2**63 - 1:
                notice.setText('Введите положительный ID ТИ или редакции из Redmine.')
                return
            issue_id, name = int(value), project.currentText()
            load.setEnabled(False)

            def context():
                return KrisQueue(store).creation_context(name)

            def analysed(error):
                notice.setText(error)
                load.setEnabled(True)

            def submit_plan(owner, rows, points, reviewed, completed):
                if not ready():
                    completed('Подключение или доступ изменились. Откройте форму заново.')
                    return

                def queued(request_id, error):
                    if error is not None:
                        completed(error_text(error))
                        return
                    if ready():
                        notice.setText(f'Заявка #{request_id} отправлена. Результат появится в «Моих заявках».')
                    completed('')

                self.work_with_loading(lambda: KrisQueue(store).enqueue(name, issue_id, url, rows, points),
                                       queued, 'Отправка заявки…', owner=owner)

            self.open_kris_plan(dialog, issue_id, context, ready, analysed, submit_plan)

        issue.returnPressed.connect(load.click)
        issue.setFocus()
        dialog.exec_()
        opened = False
        dialog.deleteLater()

    def open_kris_plan(self, parent, issue_id, read_context, ready, analysed, submit_plan, *, append_component=None):
        access_error = 'Подключение или доступ изменились. Откройте форму заново.'
        if not ready():
            analysed(access_error)
            return
        base = self.redmine_config_base()

        def read(client, _rid, _statuses):
            context = read_context()
            project = context['project']
            result = redmine.read_kris_creation_preview(client, issue_id)
            project_id = self.redmine_project_id(project)
            membership = kris_creation.project_members(client, project_id)
            members, _ = membership
            if not members:
                raise redmine.RedmineError('Redmine не вернул пользователей проекта КРИС_ТИ.')
            people = [{'display_name': user.get('name') or f'#{uid}', 'login': f'#{uid}'}
                      for uid, user in sorted(members.items(), key=lambda entry: (entry[1].get('name') or '').casefold())]
            result.update(project=project, people=people, assignees={}, assignee_notes=[])
            if append_component:
                components = {append_component}
            else:
                components = {point['component'] for point in result['points'] if point['component']}
                if result['fpo']:
                    components.add('Приложение')
                else:
                    components.discard('Приложение')
            defaults = {}
            if components:
                try:
                    systems = installation.load_kris_assignee_project(base, project)
                except ValueError as error:
                    result['assignee_notes'].append(str(error))
                else:
                    for component in installation.KRIS_COMPONENT_TASKS:
                        if component in components:
                            try:
                                    defaults[component] = installation.kris_assignees_for(
                                    systems, project, result['fpo'], component)
                            except ValueError as error:
                                result['assignee_notes'].append(str(error))
            names = list(dict.fromkeys((name, name) for values in defaults.values() for name in values))
            mapped = kris_creation.assignee_ids(client, project_id, names, membership=membership, skip_unknown=True)
            for component, values in defaults.items():
                result['assignees'][component] = [
                    f'#{mapped[name, name]}' if (name, name) in mapped else '' for name in values]
                if any((name, name) not in mapped for name in values):
                    result['assignee_notes'].append(f'«{component}». Выберите исполнителей из участников проекта Redmine.')
            return result, []

        def loaded(result, error):
            if not ready():
                return
            analysed(error)
            if result is not None:
                self.show_kris_creation_preview(parent, issue_id, result, load_plan, submit_plan,
                                                load_memberships=load_memberships if self.permissions.get('sync_integrations') else None,
                                                delegated=True, append_component=append_component)

        def load_memberships(owner, completed):
            if not ready():
                completed(None, access_error)
                return

            def read(client, _rid, _statuses):
                project_id = self.redmine_project_id(read_context()['project'])
                try:
                    people, groups = kris_creation.project_members(client, project_id)
                except kris_creation.AssigneeMatchError as error:
                    return error.report, []
                return kris_creation.membership_report(project_id, people, groups), []

            if not self.redmine_operation(read, 'Список участников получен', completed=completed, owner=owner,
                                          refresh_board=False, busy_message='Загрузка участников Redmine…'):
                completed(None, self.status.text())

        def load_plan(owner, rows, points, completed):
            if not ready():
                completed(None, access_error)
                return

            details = '\n'.join(
                f'{append_component or ("Пункт " + str(row["point"]))} · {row["tracker"]} · {row["name"]}'
                for row in rows)
            completed(details, '')

        if not self.redmine_operation(read, 'Анализ ТИ выполнен', completed=loaded, owner=parent,
                                      refresh_board=False, busy_message='Анализ ТИ…'):
            analysed(self.status.text() or 'Загрузка ТИ отменена.')

    def show_kris_creation_preview(self, parent, issue_id, result, load_plan, submit_plan, *, load_memberships=None,
                                   delegated=False, append_component=None):
        dialog = QDialog(parent)
        title = {'Приложение': 'Добавить приложение', 'БД ПИВ': 'Добавить БД ПИВ'}.get(append_component)
        dialog.setWindowTitle(title or f'Анализ ТИ #{issue_id}')
        screen = parent.screen().availableGeometry()
        dialog.resize(min(820, screen.width() - 24), min(560, screen.height() - 48))
        layout = QVBoxLayout(dialog)
        layout.addWidget(ti_text(result['title'] or f'ТИ #{issue_id}', 'Heading'))
        points = result['points']
        attachments = sum(point['attachment'] for point in points)
        databases = sum(point['bd_piv'] for point in points)
        table_points = [] if append_component else [point for point in points if point['component']]
        table = KrisPlanTable(table_points, result['assignees'], result['people'])
        if append_component:
            table.add_point(append_component, component=append_component)
            table.item(0, 0).setText(append_component)
            table.item(0, 0).setToolTip(append_component)
        lines = [f'Проект TeamSync: {result["project"]}',
                 f'ФПО: {result["fpo"] or "не найдено"}']
        if not append_component:
            lines.extend((f'Пунктов в содержании изменения: {len(points)}',
                          f'Пунктов с приложениями: {attachments}',
                          f'Пунктов с БД ПИВ: {databases}'))
        notes = []
        if result['assignee_notes']:
            notes.extend(('', *result['assignee_notes']))
        if not append_component and not result['has_content']:
            notes.extend(('', 'Поле «Содержание изменения» пустое или недоступно.'))
        analysis = ti_text('')
        layout.addWidget(analysis)
        editor_actions = QWidget()
        edit_buttons = QHBoxLayout(editor_actions)
        edit_buttons.setContentsMargins(0, 0, 0, 0)
        add_point = button('Добавить пункт…', lambda: prompt_point(), edit_buttons)
        add_point.setToolTip('Добавить четыре подзадачи КРИС_ТИ')
        remove_task = button('Убрать подзадачу', lambda: table.remove_selected(), edit_buttons)
        remove_point = button('Убрать весь пункт', lambda: table.remove_selected(entire_point=True), edit_buttons)
        edit_buttons.addStretch()
        layout.addWidget(editor_actions)
        editor_actions.setVisible(not append_component)
        layout.addWidget(table, 1)
        details = QPlainTextEdit()
        details.setReadOnly(True)
        details.setAccessibleName('Задачи, запланированные к созданию в Redmine')
        details.hide()
        layout.addWidget(details, 1)
        notice = ti_text('', 'Muted')
        layout.addWidget(notice)
        actions = QHBoxLayout()
        diagnostics = button('Участники Redmine…', lambda: show_memberships(), actions) if load_memberships else None
        actions.addStretch()
        submit = button('Проверить задачи', lambda: advance(), actions, 'primary')
        back = button('К исполнителям', lambda: edit_assignments(), actions)
        back.hide()
        close = button('Закрыть', dialog.reject, actions)
        layout.addLayout(actions)
        opened = True
        reviewed = None
        reviewed_rows = []

        def prompt_point():
            description, accepted = QInputDialog.getText(dialog, 'Добавить пункт КРИС_ТИ', 'Описание работ')
            if not accepted:
                return
            if description := description.strip():
                table.add_point(description)
                notice.clear()
            else:
                notice.setText('Введите описание работ для нового пункта.')

        def show_report(report):
            report_dialog = QDialog(dialog)
            report_dialog.setWindowTitle('Диагностика исполнителей КРИС_ТИ')
            report_dialog.resize(min(680, screen.width() - 24), min(520, screen.height() - 48))
            report_layout = QVBoxLayout(report_dialog)
            output = QPlainTextEdit(report)
            output.setReadOnly(True)
            output.setAccessibleName('Ответ Redmine со списком участников')
            report_layout.addWidget(output)
            button('Закрыть', report_dialog.accept, report_layout)
            report_dialog.exec_()
            report_dialog.deleteLater()

        def show_memberships():
            set_waiting(True, 'Загрузка участников Redmine…')

            def loaded_memberships(report, error):
                if not opened:
                    return
                set_waiting(False, error)
                update_submit()
                if report:
                    show_report(report)

            load_memberships(dialog, loaded_memberships)

        def update_submit():
            ready = bool(table.selected_plan())
            submit.setEnabled(ready)
            submit.setToolTip('' if ready else 'Выберите исполнителей для всех подзадач.' if table.rowCount()
                              else 'Добавьте пункт КРИС_ТИ.')
            analysis.setText('\n'.join([*lines, f'Расчётное количество подзадач КРИС_ТИ: {table.rowCount()}', *notes]))

        def update_removals():
            selected = table.currentRow() >= 0
            remove_task.setEnabled(selected)
            remove_point.setEnabled(selected)

        def set_waiting(waiting, text):
            submit.setEnabled(not waiting)
            back.setEnabled(not waiting)
            close.setEnabled(not waiting)
            table.setEnabled(not waiting)
            editor_actions.setEnabled(not waiting)
            if diagnostics is not None:
                diagnostics.setEnabled(not waiting)
            notice.setText(text)

        def edit_assignments(error=''):
            nonlocal reviewed
            reviewed = None
            details.hide()
            back.hide()
            analysis.show()
            table.show()
            editor_actions.setVisible(not append_component)
            if diagnostics is not None:
                diagnostics.show()
            submit.setText('Проверить задачи')
            set_waiting(False, error)
            update_submit()

        def loaded(plan, error):
            nonlocal reviewed
            if not opened:
                return
            if error or plan is None:
                edit_assignments(error)
                if plan and plan.get('membership_report'):
                    show_report(plan['membership_report'])
                return
            reviewed = plan
            table.hide()
            analysis.hide()
            editor_actions.hide()
            details.setPlainText(plan if delegated else kris_plan_text(plan))
            details.show()
            back.show()
            if diagnostics is not None:
                diagnostics.hide()
            submit.setText('Отправить заявку' if delegated else 'Подтвердить создание')
            set_waiting(False, 'Менеджер обработает заявку через TeamSync.' if delegated
                        else 'Проверьте список задач перед отправкой в Redmine.')

        def completed(error):
            if opened:
                if error:
                    edit_assignments(error)
                else:
                    dialog.accept()

        def advance():
            nonlocal reviewed_rows
            if reviewed is not None:
                set_waiting(True, 'Отправка заявки…' if delegated else 'Сохранение плана в Redmine…')
                submit_plan(dialog, reviewed_rows, points, reviewed, completed)
                return
            reviewed_rows = table.selected_plan()
            if reviewed_rows:
                set_waiting(True, 'Подготовка списка задач…')
                load_plan(dialog, reviewed_rows, points, loaded)

        table.assignments_changed.connect(update_submit)
        table.currentCellChanged.connect(update_removals)
        update_removals()
        update_submit()
        dialog.exec_()
        opened = False
        dialog.deleteLater()

    def enqueue_ti_kris(self, dialog, task, completed, *, rows=(), points=(), manual=None, append_parent=None):
        store, url = self.store, self.redmine_url

        def enqueue():
            return KrisQueue(store).enqueue(None, task['issue_id'], url, rows, points,
                                            board_id=task['board_id'], manual=manual, append_parent=append_parent)

        self.work_with_loading(enqueue, lambda request_id, error: completed(
            request_id, error_text(error) if error else ''), 'Отправка заявки…', owner=dialog)

    def load_kris_status_options(self, dialog, task, parent_id, subtask_id, completed):
        board_id, ti_id = task['board_id'], task['issue_id']
        store = self.store
        base = self.redmine_config_base()

        def read_options(client, rid, statuses):
            role, _ = store.kris_status_context(board_id, ti_id, subtask_id, parent_id)
            keywords = installation.load_kris_status_keywords(base)
            return redmine.kris_status_options(client, subtask_id, parent_id, role, keywords=keywords,
                                               personal_only=KrisQueue(store).can_request_edits()), []

        return self.redmine_operation(read_options, 'Доступные статусы КРИС_ТИ загружены', completed=completed,
                                      busy_message='Загрузка доступных статусов…', owner=dialog, refresh_board=False)

    def save_kris_changes(self, dialog, task, parent_id, drafts, completed):
        board_id, ti_id = task['board_id'], task['issue_id']
        store, base = self.store, self.redmine_config_base()
        changes = {issue_id: dict(fields) for issue_id, fields in drafts.items()}

        def apply(client, rid, _statuses):
            role, revision = store.kris_edit_context(board_id, ti_id, changes, parent_id)
            keywords = (installation.load_kris_status_keywords(base)
                        if any('status' in fields for fields in changes.values()) else None)
            personal_only = KrisQueue(store).can_request_edits()
            saved, errors = [], []
            for issue_id, fields in changes.items():
                status = fields.get('status')
                try:
                    redmine.change_kris_fields(client, ti_id, issue_id, parent_id, role,
                                               status=status[:2] if status else None, due=fields.get('due'),
                                               keywords=keywords, personal_only=personal_only)
                except redmine.RedmineAuthError:
                    detail = (' Уже подтверждены: ' + ', '.join(f'#{number}' for number in saved) + '.') if saved else ''
                    raise redmine.RedmineAuthError('Сеанс Redmine недействителен. Войдите заново и проверьте изменения.'
                                                  + detail) from None
                except redmine.RedmineError as error:
                    errors.append(f'#{issue_id} · {error}')
                else:
                    saved.append(issue_id)
            if not saved:
                return None, errors
            try:
                progress = redmine.read_kris_children(client, parent_id, {})
            except Exception:
                errors.append('Не удалось перечитать подзадачи из Redmine. Обновите карточку ТИ.')
                errors.insert(0, 'Сохранены подзадачи: ' + ', '.join(f'#{number}' for number in saved) + '.')
                return None, errors
            try:
                if not store.save_kris_progress(board_id, ti_id, revision, progress, rid):
                    errors.append('Данные на доске изменились. Обновите карточку ТИ.')
            except (ValueError, OSError, sqlite3.Error, Busy):
                errors.append('Не удалось обновить данные на доске. Обновите карточку ТИ.')
            if errors:
                errors.insert(0, 'Сохранены подзадачи: ' + ', '.join(f'#{number}' for number in saved) + '.')
            return (progress, saved), errors

        return self.redmine_operation(apply, 'Изменения подзадач сохранены', completed=completed, owner=dialog,
                                      busy_message='Сохранение изменений подзадач…')

    def can_unlink_redmine_task(self, task, *, permissions=None):
        permissions = self.permissions if permissions is None else permissions
        return (not self.access_restricted and task['board_id'] in self.board_items
                and not task.get('archived') and permissions.get('archive', False)
                and task.get('source') in ('manual', 'legacy'))

    def can_archive_ti(self, task, *, columns=None, permissions=None):
        columns = self.columns_data if columns is None else columns
        permissions = self.permissions if permissions is None else permissions
        return (not self.access_restricted and task['board_id'] in self.board_items
                and permissions.get('archive', False)
                and (task.get('archived') or any(column['id'] == task['column_id']
                    and redmine.status_key(column['name']) == 'ти открыто' for column in columns)))

    def archive_ti(self, task, dialog=None, *, columns=None, permissions=None):
        if not self.can_archive_ti(task, columns=columns, permissions=permissions) or self.mutating or self.pending_action:
            return
        archived = not task['archived']
        if dialog is not None:
            dialog.accept()
        self.mutate(lambda rid: self.store.set_ti_archived(task['board_id'], task['issue_id'],
                                                           task['revision'], archived, rid),
                    'ТИ перенесена в архив' if archived else 'ТИ восстановлена из архива')

    def unlink_redmine_task(self, task, dialog=None, *, permissions=None):
        if not self.can_unlink_redmine_task(task, permissions=permissions):
            return
        if self.mutating or self.pending_action:
            self.status.setText('Дождитесь завершения текущей операции')
            return
        board_id, issue_id = task['board_id'], task['issue_id']
        board = self.board_items[board_id].text(0)
        confirmation = QMessageBox.question(
            dialog or self, 'Убрать ТИ с доски?',
            'Убрать карточку #{} с доски «{}»? Задача останется в Redmine.'.format(issue_id, board),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if confirmation != QMessageBox.Yes:
            return
        if dialog is not None:
            dialog.accept()
        self.mutate(lambda rid: self.store.unlink_redmine_issue(board_id, issue_id, task['revision'], rid),
                    'Карточка ТИ убрана с доски')

    def redmine_operation(self, operation, success, *, busy_message='Сохранение…', completed=None, owner=None,
                          refresh_board=True):
        if completed is not None:
            self.status.clear()
        if self.access_restricted or self.mutating or self.pending_action:
            self.status.setText('Дождитесь завершения текущей операции')
            return
        if self.auto_refresh_redmine:
            if completed is not None:
                completed(None, self.auto_refresh_label.text())
                return True
            return
        if not self.redmine_url:
            self.status.setText('Администратору нужно указать адрес Redmine в «Настройки → Интеграции → Подключение…».')
            return
        client = self.redmine_client
        login_name = self.redmine_login or self.store.login
        url = self.redmine_url
        statuses = self.redmine_statuses
        epoch = self.password_epochs['redmine']
        credentials = None
        remember = False
        if client is None:
            credentials = self.saved_passwords.load('redmine', url, self.redmine_login)
        if client is None and credentials is None:
            dialog = QDialog(owner or self)
            if owner is not None:
                dialog.setWindowModality(Qt.WindowModal)
            dialog.setWindowTitle('Вход в Redmine')
            layout = QVBoxLayout(dialog)
            form = QFormLayout()
            login = QLineEdit(login_name)
            password = QLineEdit()
            password.setEchoMode(QLineEdit.Password)
            form.addRow('Логин Redmine', login)
            form.addRow('Пароль Redmine', password)
            checkbox = self.remember_password_checkbox(form)
            layout.addLayout(form)
            server = QLabel(url)
            server.setTextFormat(Qt.PlainText)
            server.setWordWrap(True)
            layout.insertWidget(0, server)
            layout.addWidget(QLabel('Вход сохраняется до выхода из TeamSync.'))
            actions = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
            actions.button(QDialogButtonBox.Ok).setText('Войти')
            actions.button(QDialogButtonBox.Cancel).setText('Отмена')
            actions.accepted.connect(dialog.accept)
            actions.rejected.connect(dialog.reject)
            layout.addWidget(actions)
            password.setFocus()
            if dialog.exec_() == QDialog.Accepted:
                credentials = login.text().strip(), password.text()
                remember = bool(checkbox and checkbox.isChecked())
            password.clear()
            dialog.deleteLater()
            if credentials is None:
                return
            if not all(credentials):
                self.status.setText('Введите логин и пароль Redmine')
                return
        if credentials:
            login_name = credentials[0]

        def apply(rid):
            nonlocal client, credentials
            current = self.store.redmine_settings()
            if current is not None and (current['url'] != url or current['statuses'] != statuses):
                credentials = None
                raise redmine.RedmineError('Настройки Redmine изменились. Повторите операцию после обновления доски.')
            saved = None
            if client is None:
                login, password = credentials
                try:
                    self.redmine_progress.emit('Подключение к Redmine…')
                    client = redmine.connect(url, login, password)
                    if remember:
                        saved = epoch, url, login, password
                except redmine.RedmineAuthError:
                    self.forget_rejected_password('redmine', url, login, password)
                    raise
                finally:
                    credentials = None
                self.redmine_progress.emit(busy_message)
            data = None
            try:
                outcome = operation(client, rid, statuses)
                if completed is None:
                    errors = outcome
                else:
                    data, errors = outcome
            except redmine.RedmineAuthError:
                raise
            except ValueError as error:
                errors = [str(error)]
            return {'redmine_client': client, 'redmine_login': login_name, 'redmine_errors': errors,
                    'remember_redmine': saved, 'redmine_data': data}

        def done(result, error):
            if error:
                completed(None, error_text(error))
            else:
                completed(result['redmine_data'], '\n'.join(result['redmine_errors']))

        self.mutate(apply, success, busy_message=busy_message, completed=done if completed is not None else None,
                    refresh_board=refresh_board, show_loading=True, loading_owner=owner,
                    loading_progress=self.redmine_progress)
        return True

    def redmine_project_id(self, project):
        return installation.load_redmine_project_id(self.redmine_config_base(), project)

    def redmine_config_base(self):
        return self.installation_base or Path(__file__).resolve().parent.parent

    def render_uot(self, snapshot):
        self.uot_snapshot = snapshot
        self.uot_project = snapshot['project']
        visible_ids = {task['id'] for task in snapshot['tasks']}
        for (kind, _, issue_id), dialog in list(self.detail_windows.items()):
            if kind == 'uot' and issue_id not in visible_ids:
                dialog.close()
        self.render_uot_tasks()

    def render_uot_tasks(self):
        if self.uot_snapshot is None:
            return
        project, updated, all_tasks = (self.uot_snapshot[key] for key in ('project', 'updated', 'tasks'))
        sector_head = self.uot_snapshot['sector_head']
        self.uot_search.setPlaceholderText('Номер, название или исполнитель' if sector_head else 'Номер или название')
        query = self.uot_search.text().strip().lstrip('#').casefold()
        kind = self.uot_kind.currentText() if self.uot_kind.currentIndex() else ''
        overdue = self.uot_overdue.isChecked()
        today = dt.date.today()
        tasks = [task for task in all_tasks
                 if all(term in f"{task['id']} {task['title']} {task['assignee'] if sector_head else ''}".casefold()
                        for term in query.split())
                 and (not kind or uot_kind(task) == kind)
                 and (not overdue or uot_overdue(task, today))]
        if not project:
            info = 'Администратор ещё не настроил проект УОТ.'
        elif not updated:
            info = 'Администратор ещё не выгружал задачи из проекта «{}».'.format(project['name'])
        elif not all_tasks:
            info = ('В проекте «{}» нет загруженных задач.' if sector_head else
                    'В проекте «{}» нет задач, назначенных вам.').format(project['name'])
        elif not tasks:
            info = 'Задачи по выбранным фильтрам не найдены.'
        elif len(tasks) != len(all_tasks):
            info = 'Проект «{}» · Показано: {} из {}'.format(project['name'], len(tasks), len(all_tasks))
        else:
            info = 'Проект «{}» · Задач: {}'.format(project['name'], len(tasks))
        if sector_head:
            info += ' · Все сотрудники'
        if updated:
            info += '\nОбновлено: ' + date_text(updated, True, self.timezone)
        self.uot_info.setText(info)
        project_name = project['name'] if project else ''
        self.uot_board.set_tasks(tasks, self.redmine_statuses, project_name, show_assignee=sector_head)
        self.uot_timeline.set_tasks(tasks, project_name, self.redmine_statuses, self.timezone, show_assignee=sector_head)
        self.uot_list.set_entries((task['id'], (f"#{task['id']}", task['title'], task['status'] or '—',
                                              date_text(task['due_date']) if task['due_date'] else '—',
                                              task['assignee'], task.get('priority') or '—'))
                                  for task in tasks)

    def open_uot_task(self, issue_id):
        store = self.store
        key = ('uot', None, issue_id)
        if not store or self.access_restricted or self.activate_detail_window(key) is not None:
            return

        def done(result, error):
            if self.store is not store or self.access_restricted or self.activate_detail_window(key) is not None:
                return
            if isinstance(error, AccessRestricted):
                self.set_access_restricted(True, error.screen_message)
                return
            if error:
                self.status.setText(error_text(error))
                return
            task, url = result
            if self.uot_snapshot is not None and all(card['id'] != issue_id for card in self.uot_snapshot['tasks']):
                return
            source = None
            if url:
                source = lambda: QDesktopServices.openUrl(QUrl(f'{url.rstrip("/")}/issues/{task["id"]}'))
            dialog = UotTaskDialog(task, self.timezone, source, self)
            self.show_detail_window(key, dialog)

        self.work(lambda: store.uot_task_context(issue_id), done)

    def edit_uot_project(self):
        store = self.store
        if not store or self.access_restricted or not self.permissions.get('admin'):
            return

        def done(config, error):
            if error:
                self.status.setText(error_text(error))
                return
            project, _ = config
            value, accepted = QInputDialog.getText(
                self, 'Проект УОТ', 'ID проекта Redmine или название из all_project.json (пусто — отключить)',
                text=project['name'] if project else '')
            if not accepted or self.store is not store:
                return
            value = value.strip()

            def save(rid):
                selected = None
                if value:
                    project_id = int(value) if value.isascii() and value.isdecimal() else self.redmine_project_id(value)
                    selected = {'id': project_id, 'name': value}
                return store.set_uot_project(selected, rid)

            self.mutate(save, 'Проект УОТ сохранён')

        self.work(store.uot_refresh_config, done)

    def edit_uot_exclusions(self):
        store = self.store
        if not store or self.access_restricted or not self.permissions.get('admin'):
            return

        def done(config, error):
            if error:
                self.status.setText(error_text(error))
                return
            if self.store is not store or self.access_restricted:
                return
            users, excluded = config
            dialog = QDialog(self)
            dialog.setWindowTitle('Исключения выгрузки УОТ')
            dialog.resize(470, 440)
            layout = QVBoxLayout(dialog)
            hint = QLabel('Отметьте сотрудников, чьи задачи нужно пропускать при обновлении УОТ.')
            hint.setWordWrap(True)
            layout.addWidget(hint)
            checklist = QListWidget(dialog)
            checklist.setAccessibleName('Сотрудники, исключённые из выгрузки УОТ')
            layout.addWidget(checklist)
            for user in users:
                item = QListWidgetItem(f"{user['display_name']} ({user['login']})", checklist)
                item.setData(Qt.UserRole, user['id'])
                item.setCheckState(Qt.Checked if user['id'] in excluded else Qt.Unchecked)
            buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
            buttons.button(QDialogButtonBox.Save).setText('Сохранить')
            buttons.button(QDialogButtonBox.Cancel).setText('Отмена')
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            accepted = dialog.exec_()
            selected = [checklist.item(i).data(Qt.UserRole) for i in range(checklist.count())
                        if checklist.item(i).checkState() == Qt.Checked]
            dialog.deleteLater()
            if accepted and self.store is store and not self.access_restricted:
                self.mutate(lambda rid: store.set_uot_excluded_users(selected, rid), 'Исключения выгрузки УОТ сохранены')

        self.work(store.uot_exclusion_settings, done)

    def refresh_uot(self):
        store = self.store
        if not store or self.access_restricted or not self.permissions.get('sync_integrations'):
            return

        def done(config, error):
            if error:
                self.status.setText(error_text(error))
                return
            if self.store is not store or self.access_restricted:
                return
            project, updated = config
            if not project:
                self.status.setText('Укажите проект УОТ в настройках.')
                return
            url = self.redmine_url
            tasks = None

            def update(client, rid, _statuses):
                nonlocal tasks
                if tasks is None:
                    self.redmine_progress.emit(f'Загрузка задач УОТ · {project["name"]}')
                    tasks = redmine.read_uot_issues(client, project['id'])
                self.redmine_progress.emit(f'Сохранение задач УОТ · Получено: {len(tasks)}')
                skipped = store.save_uot_tasks(project, updated, url, tasks, rid)
                return [f'Задачи УОТ обновлены. Пропущено без однозначного исполнителя: {skipped}.'] if skipped else []

            self.redmine_operation(update, 'Задачи УОТ обновлены', busy_message='Загрузка задач УОТ из Redmine…')

        self.work(store.uot_refresh_config, done)

    def edit_basis_project(self):
        board_id = self.board_id
        if not self.store:
            return
        self.edit_redmine_project('Проект поиска оснований', lambda: self.store.redmine_basis_project(board_id),
                                  lambda value, rid: self.store.set_redmine_basis_project(board_id, value, rid))

    def edit_sppi_project(self):
        board_id = self.board_id
        if not self.store:
            return
        self.edit_redmine_project('Проект СППИ', lambda: self.store.redmine_sppi_project(board_id),
                                  lambda value, rid: self.store.set_redmine_sppi_project(board_id, value, rid))

    def edit_redmine_project(self, title, load, persist):
        board_id = self.board_id
        if not self.store or board_id is None or self.project_sections_board != board_id or not self.permissions.get('admin'):
            return

        def done(project, error):
            if error:
                self.status.setText(error_text(error))
                return
            if self.board_id != board_id:
                return
            value, accepted = QInputDialog.getText(
                self, title, 'Название проекта из all_project.json (пусто — отключить)', text=project)
            if not accepted or value.strip() == project:
                return
            value = value.strip()

            def save(rid):
                if value:
                    self.redmine_project_id(value)
                return persist(value, rid)

            self.mutate(save, 'Настройка сохранена')

        self.work(load, done)

    def read_project_kris_progress(self, client, issue_ids, project, **options):
        try:
            project_id = self.redmine_project_id(project)
        except ValueError as error:
            return {}, [str(error)]
        return redmine.read_kris_progress(client, issue_ids, project_id, **options)

    def read_project_basis_statuses(self, client, board_id, issues, *, store=None, **options):
        numbers = {number for issue in issues for number in issue['issue_references'].get('basis', [])
                   if redmine.basis_number(number)}
        if not numbers:
            return '', {}, []
        project = (store or self.store).redmine_basis_project(board_id)
        if not project:
            return '', {}, []
        try:
            return project, redmine.read_basis_statuses(client, self.redmine_project_id(project), numbers, **options), []
        except redmine.RedmineAuthError:
            raise
        except ValueError as error:
            return project, {}, [str(error)]

    def refresh_identification(self):
        board_id = self.board_id
        if not self.store or board_id is None or self.project_sections_board != board_id:
            return

        def update(client, rid, statuses):
            project = self.store.redmine_basis_project(board_id)
            if not project:
                raise ValueError('Укажите проект поиска оснований в настройках доски.')
            self.redmine_progress.emit(f'Загрузка ИД из Redmine · {project}')
            cards = redmine.read_identification_cards(client, self.redmine_project_id(project))
            self.redmine_progress.emit(f'Сохранение карточек ИД · Получено: {len(cards)}')
            self.store.save_identification_cards(board_id, project, cards, rid)
            return []

        self.redmine_operation(update, 'Карточки ИД обновлены', busy_message='Загрузка карточек ИД…')

    def refresh_identification_card(self, previous):
        board_id = self.board_id
        if not self.store or board_id is None or self.project_sections_board != board_id:
            return
        project = self.identification_page.snapshot[1]
        if not project:
            return
        result = None

        def update(client, rid, statuses):
            nonlocal result
            if self.store.redmine_basis_project(board_id) != project:
                raise ValueError('Проект поиска оснований изменился. Обновите ИД.')
            if result is None:
                result = (redmine.read_identification_card(client, self.redmine_project_id(project), previous),)
            self.store.update_identification_card(board_id, project, previous, result[0], rid)
            return []

        self.redmine_operation(update, 'Карточка ИД обновлена', busy_message='Обновление карточки ИД…')

    def show_sppi_progress(self, board_id, message):
        if message:
            if self.access_restricted or board_id != self.board_id:
                return
            lines = [line.full_text for line in self.sppi_log_lines
                     if self.sppi_log_board == board_id and getattr(line, 'full_text', '')]
            self.sppi_log_board = board_id
            lines = [*lines, message][-len(self.sppi_log_lines):]
        else:
            if self.sppi_log_board != board_id:
                return
            self.sppi_log_board = None
            lines = []
        for index, line in enumerate(self.sppi_log_lines):
            line.setText(lines[index] if index < len(lines) else '')
            line.setVisible(index < len(lines))
        self.sppi_log.setVisible(bool(lines))

    def export_sppi_log(self):
        if self.access_restricted or self.sppi_log_board != self.board_id:
            return
        rows = [line.full_text for line in self.sppi_log_lines if getattr(line, 'full_text', '')]
        if not rows:
            return
        path, _ = QFileDialog.getSaveFileName(self, 'Скачать данные выгрузки', 'TeamSync-ТИ.csv', 'CSV (*.csv)')
        if not path:
            return
        output = StringIO(newline='')
        writer = csv.writer(output, delimiter=';')
        writer.writerow(('Номер ТИ', 'Ответственный', 'Версия'))
        for row in rows:
            issue, _, details = row.partition(' · Ответственный: ')
            person, _, version = details.partition(' · Версия: ')
            writer.writerow(["'" + value if value.startswith(('=', '+', '-', '@', '\t', '\r')) else value
                             for value in (issue, person, version)])
        payload = output.getvalue().encode('utf-8-sig')
        file = QSaveFile(path)
        if not file.open(QIODevice.WriteOnly) or file.write(payload) != len(payload) or not file.commit():
            self.status.setText('Не удалось сохранить CSV.')
        else:
            self.status.setText('CSV сохранён.')

    def edit_auto_refresh(self):
        if not self.store or self.access_restricted or not self.permissions.get('admin'):
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Автообновление досок')
        layout = QVBoxLayout(dialog)
        hint = QLabel('TeamSync обновляет ТИ, ИД, баги и УОТ в фоне, пока открыт клиент администратора '
                      'или менеджера с подключением к нужному сервису.')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = QFormLayout()
        interval = QSpinBox()
        interval.setRange(0, 10080)
        interval.setSuffix(' мин')
        interval.setSpecialValueText('Выключено')
        interval.setValue(self.auto_refresh_minutes)
        form.addRow('Интервал', interval)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText('Сохранить')
        buttons.button(QDialogButtonBox.Cancel).setText('Отмена')
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        accepted = dialog.exec_()
        minutes = interval.value()
        dialog.deleteLater()
        if accepted:
            store = self.store
            self.mutate(lambda rid: store.set_auto_refresh_minutes(minutes, rid), 'Интервал автообновления сохранён')

    def show_auto_refresh_indicator(self):
        if self.auto_refresh_running and not self.access_restricted:
            self.auto_refresh_indicator.show()

    def poll_auto_refresh(self):
        store = self.store
        if (not store or not self.auto_refresh_minutes or self.auto_refresh_running or self.access_restricted
                or not self.permissions.get('sync_integrations') or self.mutating or self.pending_action
                or self.bugzilla_loading):
            return
        url, statuses, client = self.redmine_url, self.redmine_statuses, self.redmine_client
        redmine_auth = self.saved_passwords.load('redmine', url, self.redmine_login) if url and client is None else None
        config = self.bugzilla_config.copy()
        login = self.bugzilla_login_for(config)
        password = self.bugzilla_password((config['url'], login)) if config['url'] and login else None
        sources = {}
        if url and (client is not None or redmine_auth):
            sources['redmine'] = lambda boards: self.auto_refresh_redmine_boards(
                store, boards, client if client is not None else redmine.connect(url, *redmine_auth), url, statuses)
        if config['url'] and config['domain'] and password:
            sources['bugzilla'] = lambda boards: self.auto_refresh_bugzilla_boards(store, boards, config, login, password)
        if not sources:
            return
        token = uuid.uuid4().hex

        def run():
            completed, rejected, warnings = [], [], []
            for service, sync in sources.items():
                if not store.claim_auto_refresh(service, token):
                    continue
                self.auto_refresh_started.emit()
                try:
                    boards = [board for board in store.boards() if store.project_board(board)]
                    warnings.extend(store.write_priority.run(lambda: sync(boards)))
                    completed.append(service)
                except (redmine.RedmineAuthError, bugzilla.BugzillaAuthError) as error:
                    rejected.append(service)
                    warnings.append(error_text(error))
                except AccessRestricted:
                    raise
                except (ValueError, Busy, sqlite3.Error, OSError) as error:
                    warnings.append(error_text(error))
                finally:
                    store.finish_auto_refresh(service, token)
            return completed, rejected, warnings

        def done(result, error):
            self.auto_refresh_running = self.auto_refresh_redmine = False
            self.auto_refresh_indicator.hide()
            if self.store is not store or self.access_restricted:
                return
            if isinstance(error, AccessRestricted):
                self.set_access_restricted(True, error.screen_message)
                return
            if error:
                self.status.setText('Автообновление: ' + error_text(error))
                return
            completed, rejected, warnings = result
            if 'redmine' in rejected and self.redmine_url == url:
                if self.redmine_client is client:
                    self.redmine_client = None
                if redmine_auth:
                    self.forget_rejected_password('redmine', url, *redmine_auth)
            if 'bugzilla' in rejected and self.bugzilla_config == config:
                self.reject_bugzilla_password((config['url'], login), password)
            if completed:
                self.refresh()
                if self.summary_visible():
                    self.load_project_summary()
            if warnings:
                message = '\n'.join(warnings[:3])
                if len(warnings) > 3:
                    message += f'\nДругих сообщений: {len(warnings) - 3}'
                self.redmine_refresh_message = 'Автообновление: ' + message
                self.status.setText(self.redmine_refresh_message)

        self.auto_refresh_running = True
        self.auto_refresh_redmine = 'redmine' in sources
        self.work(run, done)

    def auto_refresh_redmine_boards(self, store, boards, client, url, statuses):
        expected = {'url': url, 'statuses': statuses}
        warnings = []

        def sync(label, fn):
            if store.redmine_settings() != expected:
                raise ValueError('Настройки Redmine изменились.')
            try:
                warnings.extend(f'{label}: {error}' for error in (fn() or ()))
            except (redmine.RedmineAuthError, AccessRestricted):
                raise
            except (ValueError, Busy, sqlite3.Error, OSError) as error:
                warnings.append(f'{label}: {error_text(error)}')

        for board in boards:
            board_id = board['id']
            project, _, name = board['name'].partition(' / ')

            def sync_ti():
                if store.redmine_sppi_project(board_id):
                    return self.stream_sppi_tasks(client, board_id, name, project, statuses, url,
                                                  store=store, publish=False)
                updates, errors = self.read_linked_ti_updates(store, client, board_id, project, statuses)
                return errors + (store.update_redmine_tasks(board_id, updates) if updates else [])

            def sync_identification():
                basis = store.redmine_basis_project(board_id)
                if basis:
                    cards = redmine.read_identification_cards(client, self.redmine_project_id(basis))
                    store.save_identification_cards(board_id, basis, cards)

            sync(board['name'], sync_ti)
            sync(board['name'] + ' · ИД', sync_identification)

        def sync_uot():
            project, updated = store.uot_refresh_config()
            if project:
                tasks = redmine.read_uot_issues(client, project['id'])
                skipped = store.save_uot_tasks(project, updated, url, tasks)
                if skipped:
                    return [f'Пропущено без однозначного исполнителя: {skipped}.']

        sync('УОТ', sync_uot)
        return warnings

    def auto_refresh_bugzilla_boards(self, store, boards, config, login, password):
        warnings = []
        for board in boards:
            if store.bugzilla_settings() != config:
                raise ValueError('Настройки Bugzilla изменились.')
            project, _, name = board['name'].partition(' / ')
            try:
                warning = self.sync_board_bugs(store, board['id'], project, name, config, login, password)
                if warning:
                    warnings.append(f"{board['name']} · Баги: {warning}")
            except (bugzilla.BugzillaAuthError, AccessRestricted):
                raise
            except (ValueError, Busy, sqlite3.Error, OSError) as error:
                warnings.append(f"{board['name']} · Баги: {error_text(error)}")
        return warnings

    def refresh_visible_section(self):
        if self.summary_visible() and self.board_content.currentWidget() is self.pages:
            self.load_project_summary(foreground=True)
        else:
            self.refresh(foreground=True)

    def refresh_workspace(self):
        if self.board_content.currentWidget() is self.board_loading_page:
            self.refresh(foreground=True)
            return
        if self.summary_visible():
            self.refresh_visible_section()
            return
        if self.pages.currentWidget() is self.uot_page:
            self.refresh(foreground=True)
            return
        if self.pages.currentIndex() == 0 and self.project_sections.currentWidget() is self.bugzilla_page:
            self.refresh(foreground=True)
            return
        if self.pages.currentIndex() == 0 and self.project_sections.currentWidget() is self.identification_page:
            self.refresh_identification()
            return
        if not self.store or self.project_sections_board is None or self.project_sections_board != self.board_id:
            self.refresh(foreground=True)
            return
        self.sync_project_ti()

    def import_sppi_ti(self):
        if not self.store or self.board_id is None or self.project_sections_board != self.board_id:
            return
        if not self.permissions.get('sync_integrations'):
            self.status.setText('Выгружать ТИ из СППИ могут менеджер и администратор')
            return
        board_id = self.board_id
        project = self.board_items[board_id].parent().text(0)
        board_name = self.board_items[board_id].text(0)
        redmine_url = self.redmine_url

        def update(client, rid, statuses):
            try:
                return self.stream_sppi_tasks(client, board_id, board_name, project, statuses, redmine_url)
            finally:
                self.sppi_progress.emit(board_id, '')

        self.redmine_operation(update, 'Выгрузка из Redmine завершена', busy_message='Выгрузка задач из Redmine…')

    def refresh_sppi_board(self, board_id):
        if self.mutating and not self.access_restricted:
            self.sppi_view_board = board_id
            self.sppi_view_dirty = True
            if self.board_id == board_id and not self.loading and not self.debounce.isActive():
                self.debounce.start(300)

    def stream_sppi_tasks(self, client, board_id, board_name, project, statuses, redmine_url, *, store=None, publish=True):
        store = store or self.store
        sppi_project = store.redmine_sppi_project(board_id)
        if not sppi_project:
            raise ValueError('Укажите проект СППИ в настройках.')
        if publish:
            self.redmine_progress.emit(f'Поиск задач СППИ · {sppi_project}')
        employees = installation.load_redmine_employees(self.redmine_config_base())
        source_id = self.redmine_project_id(sppi_project)
        linked = {task['issue_id']: task for task in store.redmine_tasks(board_id, include_archived=True)}
        columns = {column['id']: column['name'] for column in store.columns(board_id)}
        errors = []
        attempted = set()
        kris_cache, basis_cache = {}, {}
        responsible_cache = {}

        def save(issue_id, parent_status=None, **options):
            attempted.add(issue_id)
            if linked.get(issue_id, {}).get('archived'):
                return
            try:
                issue = redmine.read_issue(client, issue_id, skip_closed=True, responsible_cache=responsible_cache, **options)
            except redmine.RedmineAuthError:
                raise
            except redmine.RedmineError as error:
                errors.append(str(error))
                return
            if issue is None:
                return
            if publish:
                self.redmine_progress.emit(f'Обработка ТИ #{issue_id} · Проверено: {len(attempted)}')
            updates, warnings = self.prepare_ti_updates(
                client, board_id, project, statuses, linked, [(issue_id, issue)],
                columns=columns, parent_status=parent_status, kris_options={'cache': kris_cache},
                basis_options={'cache': basis_cache}, store=store)
            errors.extend(warnings)
            failures = store.update_redmine_tasks(board_id, updates, sppi_project=sppi_project)
            errors.extend(failures)
            if publish and not failures:
                self.sppi_card_saved.emit(board_id)

        summary = {}
        linked_ids = tuple(issue_id for issue_id, task in linked.items()
                           if not task['archived'] and not redmine.ti_is_closed(task['status']))
        candidates = redmine.iter_sppi_issues(
            client, source_id, board_name, employees, summary=summary,
            on_issue=(lambda message: self.sppi_progress.emit(board_id, message)) if publish else None,
            on_fallback=errors.append, linked_ids=linked_ids)
        try:
            for issue_id, data, parent_status in candidates:
                save(issue_id, parent_status, data=data)
        except redmine.RedmineAuthError:
            raise
        except redmine.RedmineError as error:
            errors.append(str(error))
        else:
            if publish:
                self.redmine_progress.emit(f'Сохранение сводки СППИ · Проверено: {len(attempted)}')
            store.save_redmine_summary(board_id, f'{project} / {board_name}', sppi_project, summary,
                                       expected_url=redmine_url)
        for issue_id, task in linked.items():
            if issue_id not in attempted and not redmine.ti_is_closed(task['status']):
                save(issue_id)
        return list(dict.fromkeys(errors))

    def prepare_ti_updates(self, client, board_id, project, statuses, linked, issues, *, columns,
                           parent_status=None, kris_options=None, basis_options=None, store=None):
        known_parents = {}
        for issue_id, _ in issues:
            saved_parent = (linked.get(issue_id, {}).get('kris_progress') or {}).get('parent_id')
            if saved_parent:
                known_parents[issue_id] = saved_parent
        options = dict(kris_options or {})
        if known_parents:
            options['known_parents'] = known_parents
        progress, warnings = self.read_project_kris_progress(
            client, (issue_id for issue_id, _ in issues), project, **options)
        basis_project, basis_statuses, basis_warnings = self.read_project_basis_statuses(
            client, board_id, (issue for _, issue in issues), store=store, **(basis_options or {}))
        updates = []
        column_names = {redmine.status_key(name) for name in columns.values()}
        for issue_id, issue in issues:
            task = linked.get(issue_id, {})
            target = redmine.ti_column_name(issue['status'], statuses, columns.values())
            references = redmine.with_basis_statuses(issue['issue_references'], basis_project, basis_statuses)
            if redmine.status_key(target) not in column_names:
                fallback = redmine.ti_column_name(parent_status, statuses, columns.values()) if parent_status else ''
                if fallback and redmine.status_key(fallback) in column_names:
                    target = fallback
                elif task.get('source') == 'sppi' and references.get('parent_id'):
                    target = columns.get(task['column_id'], target)
                elif parent := linked.get(references.get('parent_id')):
                    target = columns.get(parent['column_id'], target)
            updates.append((issue_id, task.get('revision'), issue['title'], issue['status'], target,
                            issue['tracker_name'], issue['approvals'], references,
                            progress.get(issue_id, task.get('kris_progress'))))
        return updates, warnings + basis_warnings

    def refresh_ti_card(self, task):
        if not task.get('archived') and task['board_id'] == self.board_id == self.project_sections_board:
            self.sync_project_ti(task['redmine_id'])

    def read_linked_ti_updates(self, store, client, board_id, project, statuses, issue_id=None, *, progress=None):
        issues, errors = [], []
        linked = {task['issue_id']: task for task in store.redmine_tasks(board_id, issue_id=issue_id)}
        if issue_id is not None and not linked:
            return [], ['Карточка ТИ уже убрана с доски.']
        responsible_cache = {}
        for index, linked_id in enumerate(linked, 1):
            if progress is not None:
                progress(f'Загрузка ТИ #{linked_id} из Redmine · {index} из {len(linked)}')
            try:
                issue = redmine.read_issue(client, linked_id, responsible_cache=responsible_cache)
            except redmine.RedmineAuthError:
                raise
            except redmine.RedmineError as error:
                errors.append(str(error))
                continue
            issues.append((linked_id, issue))
        if not issues:
            return [], errors
        if progress is not None:
            progress(f'Загрузка КРИС ТИ и оснований · Карточек ТИ: {len(issues)}')
        columns = {column['id']: column['name'] for column in store.columns(board_id)}
        updates, warnings = self.prepare_ti_updates(client, board_id, project, statuses, linked, issues,
                                                    columns=columns, store=store)
        return updates, errors + warnings

    def sync_project_ti(self, issue_id=None):
        board_id = self.board_id
        if not self.redmine_url:
            self.refresh(foreground=True)
            return
        project = self.board_items[board_id].parent().text(0)
        snapshot = None

        def update(client, rid, statuses):
            nonlocal snapshot
            if snapshot is None:
                self.sppi_progress.emit(board_id, '')
                snapshot = self.read_linked_ti_updates(self.store, client, board_id, project, statuses, issue_id,
                                                       progress=self.redmine_progress.emit)
            updates, errors = snapshot
            if updates:
                self.redmine_progress.emit(f'Сохранение на доске · Карточек ТИ: {len(updates)}')
                return errors + self.store.update_redmine_tasks(board_id, updates, request_id=rid)
            return errors

        success = 'Добавленные ТИ обновлены' if issue_id is None else f'Карточка ТИ #{issue_id} обновлена'
        self.redmine_operation(update, success, busy_message='Обновление ТИ по #ID…')

    def add_redmine_task(self):
        if not self.redmine_url:
            self.status.setText('Администратору нужно указать адрес Redmine в «Настройки → Интеграции → Подключение…».')
            return
        board_id = self.board_id
        project = self.board_items[board_id].parent().text(0)
        value, accepted = QInputDialog.getText(self, 'Добавить задачу Redmine', 'Номер задачи в Redmine')
        if not accepted:
            return
        value = value.strip()
        if not value.isascii() or not value.isdecimal() or len(value) > 19 or not 0 < int(value) <= 2**63 - 1:
            self.status.setText('Введите положительный номер задачи Redmine')
            return
        issue_id = int(value)

        snapshot = None

        def add(client, rid, statuses):
            nonlocal snapshot
            if snapshot is None:
                self.redmine_progress.emit(f'Загрузка ТИ #{issue_id} из Redmine')
                issue = redmine.read_issue(client, issue_id)
                self.redmine_progress.emit(f'Загрузка КРИС ТИ и оснований · ТИ #{issue_id}')
                progress, warnings = self.read_project_kris_progress(client, [issue_id], project)
                basis_project, basis_statuses, basis_warnings = self.read_project_basis_statuses(client, board_id, [issue])
                references = redmine.with_basis_statuses(issue['issue_references'], basis_project, basis_statuses)
                snapshot = issue, progress.get(issue_id), references, warnings + basis_warnings
            issue, progress, references, warnings = snapshot
            columns = [entry['name'] for entry in self.store.columns(board_id)]
            target = redmine.ti_column_name(issue['status'], statuses, columns)
            self.redmine_progress.emit(f'Добавление ТИ #{issue_id} на доску')
            self.store.link_redmine_issue(board_id, issue_id, issue['title'], issue['status'], target, rid,
                                          tracker_name=issue['tracker_name'], approvals=issue['approvals'],
                                          issue_references=references, kris_progress=progress)
            return warnings

        self.redmine_operation(add, 'Задача Redmine добавлена')

    def new_task(self):
        project = self.project_sections_board == self.board_id
        if not getattr(self, 'permissions', {}).get('sync_integrations' if project else 'create', False):
            self.status.setText('Нет права создавать задачи на этой доске')
            return
        if not self.board_id or not self.columns_data:
            self.status.setText('Сначала создайте или выберите доску')
            return
        if project:
            if self.pages.currentIndex() == 0 and self.project_sections.currentIndex() == 0:
                self.add_redmine_task()
            return
        self.open_task({'board_id': self.board_id, 'column_id': self.columns_data[0]['id']})

    def mutate(self, fn, success='Сохранено', retry=False, *, busy_message='Сохранение…', completed=None,
               refresh_board=True, show_loading=False, loading_owner=None, loading_progress=None):
        if self.pending_action and not retry:
            self.status.setText('Результат прошлой записи неизвестен. Нажмите «Повторить запись»; новая операция пока недоступна.')
            return
        if self.mutating:
            self.status.setText('Дождитесь текущей операции')
            return
        if not retry:
            self.pending_action = (fn, success, uuid.uuid4().hex, completed, refresh_board, show_loading, busy_message,
                                   loading_progress)
        rid = self.pending_action[2]
        self.generation += 1
        self.mutating = True
        self.update_board_controls()
        self.status.setText(busy_message)
        store = self.store

        def run():
            return store.write_priority.run(lambda: fn(rid))

        def done(result, error):
            self.mutating = False
            live_sppi = self.sppi_view_board is not None
            self.sppi_view_board = None
            self.sppi_view_dirty = False
            self.retry_button.setVisible(bool(error) and not isinstance(error, (Conflict, ValueError)))
            if error:
                if isinstance(error, redmine.RedmineAuthError):
                    self.redmine_client = None
                self.status.setText(error_text(error) if isinstance(error, ValueError) else
                                    error_text(error) + '. При сетевой ошибке нажмите «Повторить запись».')
                if isinstance(error, (Conflict, ValueError)):
                    self.pending_action = None
                if isinstance(error, Conflict):
                    self.open_task(error.current)
                if live_sppi and not self.pending_action:
                    self.refresh()
            else:
                self.pending_action = None
                if isinstance(result, dict) and 'select_board' in result:
                    self.board_id = result['select_board']
                    self.pages.setCurrentIndex(0)
                if isinstance(result, dict) and 'redmine_client' in result:
                    warning = ''
                    if not self.access_restricted:
                        self.redmine_client = result['redmine_client']
                        login_changed = (self.redmine_login or self.store.login) != result['redmine_login']
                        if login_changed:
                            self.reset_bugzilla_session()
                        self.redmine_login = result['redmine_login']
                        if login_changed or refresh_board:
                            self.render_bugzilla_cards()
                        saved = result.get('remember_redmine')
                        if saved and saved[1] == self.redmine_url:
                            warning = self.remember_password('redmine', *saved)
                    success_message = ('\n'.join(result['redmine_errors']) or success) + warning
                    if refresh_board:
                        self.redmine_refresh_message = success_message
                else:
                    success_message = success
                self.status.setText(success_message)
            if completed is not None:
                completed(result, error)
            if not error and refresh_board:
                if show_loading and loading_owner is None:
                    self.refresh(foreground=True)
                else:
                    self.refresh()
                if self.summary_visible():
                    self.load_project_summary()
            self.update_board_controls()
        if show_loading:
            self.work_with_loading(run, done, busy_message, owner=loading_owner, progress=loading_progress)
        else:
            self.work(run, done)

    def retry_mutation(self):
        if self.pending_action:
            fn, success, _, completed, refresh_board, show_loading, busy_message, progress = self.pending_action
            self.mutate(fn, success, retry=True, completed=completed, refresh_board=refresh_board,
                        show_loading=show_loading, busy_message=busy_message, loading_progress=progress)
        else:
            self.status.setText('Нет незавершённой записи')

    def restore_personal_board(self):
        if not self.store:
            return
        def done(boards, error):
            if error:
                self.status.setText(error_text(error))
                return
            if not boards:
                self.status.setText('В архиве нет личных досок')
                return
            choices = ['{} · №{}'.format(b['name'], b['id']) for b in boards]
            choice, ok = QInputDialog.getItem(self, 'Архив личных досок', 'Восстановить доску:', choices, 0, False)
            if ok:
                bid = boards[choices.index(choice)]['id']
                self.mutate(lambda rid: {'select_board': self.store.restore_personal_board(bid, rid)}, 'Личная доска восстановлена')
        self.work(self.store.archived_personal_boards, done)

    def create_board(self, folder='work'):
        if not self.store or not getattr(self, 'permissions', None):
            self.status.setText('Сначала подключитесь к общей папке')
            return
        can_create_shared = self.permissions.get('create_board', False)
        if folder == 'projects' and not can_create_shared:
            self.status.setText('Создавать доски в проектах могут менеджер и администратор')
            return
        projects = set()
        current_project = ''
        for board_id, name, personal in self.tree_structure:
            project, separator, _ = name.partition(' / ')
            if not personal and separator:
                projects.add(project)
                if board_id == self.board_id:
                    current_project = project
        dialog = BoardCreateDialog(can_create_shared, folder, sorted(projects, key=str.casefold),
                                   current_project, self)
        if dialog.exec_() == QDialog.Accepted:
            name, personal = dialog.values()
            if dialog.folder.currentData() == 'projects':
                columns = [
                    'Проект ТИ',
                    'ТИ согласовано внутри отдела',
                    'ТИ согласовано со смежными отделами',
                    'ТИ согласовано с РП',
                    'ТИ открыто',
                ]
            else:
                columns = ['Бэклог', 'В работе', 'На проверке', 'Готово']
            self.mutate(lambda rid: {'select_board': self.store.board_action(
                name, request_id=rid, column_names=columns, personal=personal)}, 'Доска создана')

    def board_action(self, action):
        if not self.store:
            self.status.setText('Сначала подключитесь к общей папке')
            return
        item = self.boards_list.currentItem()
        if not item:
            return
        bid = item.data(Qt.UserRole)
        if action == 'archive':
            self.archive_board(bid, item.text(), personal=self.permissions.get('personal', False))
        else:
            name, ok = QInputDialog.getText(self, 'Доска', 'Название (можно Проект / Доска):', text=item.text())
            if ok:
                self.mutate(lambda rid: self.store.board_action(name, bid, request_id=rid))

    def archive_board(self, board_id, name, *, personal=False):
        store = self.store
        if store is None or self.access_restricted:
            return
        notice = ('Её можно будет восстановить из архива личных досок.' if personal
                  else 'Доска будет скрыта у всех сотрудников.')
        if QMessageBox.question(self, 'Архивирование доски', f'Архивировать «{name}»? {notice}',
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        if self.store is not store or self.access_restricted:
            return

        def archived(_result, error):
            if error is None and self.board_id == board_id:
                self.project_sections.setCurrentIndex(0)

        self.mutate(lambda rid: store.board_action(name, board_id, archive=True, request_id=rid),
                    'Доска архивирована', completed=archived)

    def delete_project_board(self, board_id, name):
        store = self.store
        if store is None or self.access_restricted or board_id not in self.manageable_project_boards:
            return
        notice = (f'Удалить «{name}» без возможности восстановления? '
                  'Будут удалены задачи и чат этой доски в TeamSync. Задачи в Redmine и Bugzilla сохранятся.')
        if QMessageBox.warning(self, 'Удаление доски', notice, QMessageBox.Yes | QMessageBox.No,
                               QMessageBox.No) != QMessageBox.Yes:
            return
        if self.store is not store or self.access_restricted:
            return

        def deleted(remaining, error):
            if error is not None:
                self.status.setText('Не удалось удалить доску. ' + self.status.text())
                if self.board_id == board_id:
                    self.show_board_loading('Не удалось удалить доску. Подробности в строке состояния.')
                return
            if self.board_id == board_id:
                self.project_sections.setCurrentIndex(0)
            if remaining:
                self.redmine_refresh_message = f'Доска удалена. Осталось файлов в общей папке: {remaining}.'
                self.status.setText(self.redmine_refresh_message)

        self.mutate(lambda rid: store.delete_project_board(board_id, name, request_id=rid),
                    'Доска удалена', busy_message='Удаление доски…', completed=deleted, show_loading=True)

    def edit_columns(self):
        if not self.board_id:
            return
        d = ColumnsDialog(self.columns_data, self, project=self.project_sections_board == self.board_id)
        if d.exec_() == QDialog.Accepted:
            try:
                values = d.values()
            except ValueError as e:
                self.status.setText(str(e))
                return
            bid = self.board_id
            self.mutate(lambda rid: self.store.save_columns(bid, values, rid, removed=d.removed))

    def ti_column_menu(self, column_id):
        if not self.permissions.get('manage') or self.board_id != self.project_sections_board:
            return
        columns = self.columns_data
        column = next((column for column in columns if column['id'] == column_id), None)
        if column is None:
            return
        bid = self.board_id
        menu = QMenu(self)
        details = menu.addAction('Отображать подробную информацию')
        details.setCheckable(True)
        details.setChecked(column.get('show_ti_details', True))

        def change(checked):
            self.mutate(lambda rid: self.store.set_ti_column_details(bid, column_id, checked, rid))

        details.triggered.connect(change)
        menu.addAction('Настроить колонки…', self.edit_columns)
        menu.exec_(self.cursor().pos())

    def move_task(self, task_id, column_id, before_id=None):
        if not self.permissions.get('edit', False):
            return
        task = next((cards.item(i).data(Qt.UserRole) for cards in self.card_lists for i in range(cards.count()) if cards.item(i).data(Qt.UserRole)['id'] == task_id), None)
        if not task or task.get('redmine_id'):
            return
        task = copy.deepcopy(task)
        displayed = sorted([cards.item(i).data(Qt.UserRole) for cards in self.card_lists for i in range(cards.count()) if cards.item(i).data(Qt.UserRole)['column_id'] == column_id and cards.item(i).data(Qt.UserRole)['id'] != task_id], key=lambda t: (t['position'], t['id']))
        if before_id == task_id:
            return
        index = next((i for i, x in enumerate(displayed) if x['id'] == before_id), len(displayed))
        low = displayed[index - 1]['position'] if index else 0
        high = displayed[index]['position'] if index < len(displayed) else low + 2048
        task['position'] = (low + high) / 2
        task['column_id'] = column_id
        self.mutate_task_card(task)

    def card_menu(self, cards, point):
        item = cards.itemAt(point)
        if not item:
            return
        cards.setCurrentItem(item)
        menu = QMenu(self)
        task = item.data(Qt.UserRole)
        if task.get('redmine_id'):
            menu.addAction('Открыть карточку', self.open_selected)
            if self.can_archive_ti(task):
                menu.addAction('Восстановить' if task['archived'] else 'Архивировать', lambda: self.archive_ti(task))
            if self.can_unlink_redmine_task(task):
                menu.addAction('Убрать с доски', lambda: self.unlink_redmine_task(task))
            menu.exec_(cards.viewport().mapToGlobal(point))
            return
        menu.addAction('Переместить в…', self.move_selected).setEnabled(self.permissions.get('edit', False))
        menu.addAction('Восстановить' if task['archived'] else 'Архивировать', self.archive_selected).setEnabled(self.permissions.get('archive', False))
        self.drag_state_changed(True)
        try:
            menu.exec_(cards.viewport().mapToGlobal(point))
        finally:
            self.drag_state_changed(False)

    def move_selected(self):
        if not self.permissions.get('edit', False):
            return
        task = self.selected_task()
        if task and task.get('redmine_id'):
            return
        if not task:
            self.status.setText('Выберите задачу')
            return
        names = [c['name'] for c in self.columns_data]
        name, ok = QInputDialog.getItem(self, 'Переместить в…', 'Колонка:', names, 0, False)
        if ok:
            self.move_task(task['id'], self.columns_data[names.index(name)]['id'])

    def copy_selected(self):
        task = self.selected_task()
        if self.project_sections_board is not None and self.project_sections_board == self.board_id:
            return
        if not task:
            self.status.setText('Выберите задачу')
            return
        def done(detail, error):
            if error:
                self.status.setText(error_text(error))
                return
            source, columns = detail
            fields = ('board_id', 'column_id', 'title', 'description', 'priority', 'due_date',
                      'assignees', 'assignee_names', 'labels', 'checklist')
            data = {field: source[field] for field in fields}
            data['title'] += ' (копия)'
            self.show_task_dialog(data, columns)
        self.work(lambda: self.store.task_context(task['id']), done)

    def archive_selected(self):
        if not self.permissions.get('archive', False):
            return
        task = self.selected_task()
        if task and task.get('redmine_id'):
            return
        if not task:
            self.status.setText('Выберите задачу')
            return
        data = copy.deepcopy(task)
        data['archived'] = not data['archived']
        verb = 'Восстановить' if not data['archived'] else 'Архивировать'
        if QMessageBox.question(self, verb, verb + ' задачу №' + str(data['number']) + '?', QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
            self.mutate_task_card(data)

    def mutate_task_card(self, task):
        self.mutate(lambda rid: self.store.update_card(task, rid))

    def backup(self):
        if not self.store:
            return
        folder = QFileDialog.getExistingDirectory(self, 'Каталог резервных копий (вне рабочей папки данных)')
        if folder:
            self.mutate(lambda rid: self.store.backup(folder), 'Проверенная резервная копия создана')

    def request_workspace_restart(self):
        store = self.store
        if not store or self.access_restricted or not self.permissions.get('admin', False):
            return
        if QMessageBox.question(
                self, 'Перезапустить у всех',
                'Файлы новой версии уже скопированы? Запущенные клиенты перезапустятся через 60 секунд.',
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        self.mutate(store.request_client_restart, 'Команда перезапуска отправлена', refresh_board=False)

    def exit_for_restart(self):
        self.restart_requested = True
        self.stop_for_exit()
        for dialog in self.findChildren(QDialog):
            dialog.hide()
        self.hide()
        QApplication.instance().exit()

    def closeEvent(self, event):
        if self.notifications.background() and not self.notifications.exiting:
            self.hide()
            event.ignore()
            return
        if self.jobs or self.mutating or any(d.pending for d in self.dialogs):
            self.status.setText('Дождитесь завершения операций перед выходом')
            event.ignore()
            return
        if self.pending_action and QMessageBox.question(self, 'Незавершённая запись', 'Результат записи неизвестен. Перед выходом рекомендуется повторить запись. Всё равно выйти?', QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            event.ignore()
            return
        if any(chat.input.toPlainText().strip() or chat.retry or chat.sticker or chat.sticker_retry for chat in self.board_chats.values()) and QMessageBox.question(self, 'Неотправленное сообщение', 'Закрыть TeamSync без отправки сообщения общего чата?', QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            event.ignore()
            return
        for dialog in list(self.dialogs):
            if not dialog.close():
                event.ignore()
                return
        for dialog in list(self.detail_windows.values()):
            dialog.reject()
            if dialog.isVisible():
                event.ignore()
                return
        self.stop_for_exit()
        event.accept()

    def stop_for_exit(self):
        if self.restart_monitor is not None:
            self.restart_monitor.stop()
        QApplication.instance().removeEventFilter(self)
        self.debounce.stop()
        self.timer.stop()
        self.auto_refresh_timer.stop()
        self.kris_queue_timer.stop()
        for chat in self.board_chats.values():
            chat.timer.stop()
        self.notifications.shutdown()
        self.private_chats.stop()
        self.redmine_client = None
        self.redmine_login = None
        self.bugzilla_session = None
        self.bugzilla_cards.clear()
