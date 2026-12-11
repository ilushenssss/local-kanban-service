"""Native desktop notifications and optional background operation."""
from pathlib import Path
import sys

from PyQt5.QtCore import QObject, QTimer, Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QApplication, QSystemTrayIcon, QMenu, QDialog, QDialogButtonBox, QLabel, QListWidget, QListWidgetItem, QVBoxLayout
from .theme import theme_settings
from .spellcheck import spell_engine
from .store import AccessRestricted
from .presentation import date_text, task_notification_text


WINDOWS_TASKBAR = sys.platform == 'win32'


def joined_employee(event):
    name, login = event['display_name'], event['login']
    return name if name == login else f'{name} ({login})'


def ti_notification_message(event):
    if event.get('source') == 'ti_mention':
        return f"{event['author']} упомянул(а) вас в обсуждении ТИ #{event['ti_issue_id']} «{event['label']}»"
    return f"Переведи баги по {event['label']} в кодирование"


class Notifications(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.settings = theme_settings()
        self.initialized = False
        self.cursor = 0
        self.pending = []
        self.exiting = False
        self.loading = False
        self.last_board = None
        self.last_task = None
        self.last_ti = None
        self.ti_cursor = None
        self.last_private = None
        self.last_join = None
        self.join_cursor = None
        self.join_store = None
        self.private_pending = {}
        self.task_cursor = None
        self.task_pending = []
        self.inbox = None
        self.read_pending = False
        self.read_revision = 0
        self.available = QSystemTrayIcon.isSystemTrayAvailable()
        self.tray = QSystemTrayIcon(QIcon(str(Path(__file__).parent / 'assets/teamsync-logo.png')), window)
        self.tray.setToolTip('TeamSync — чаты досок')
        self.menu = QMenu(window)
        self.menu.addAction('Открыть TeamSync', self.open_chat)
        self.add_settings(self.menu)
        self.menu.addSeparator()
        self.menu.addAction('Выйти из TeamSync', self.exit_app)
        self.tray.setContextMenu(self.menu)
        self.tray.messageClicked.connect(self.open_notification)
        self.tray.activated.connect(self.activated)
        if self.available:
            self.tray.show()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(1200)
        self.timer.timeout.connect(self.flush)
        self.task_timer = QTimer(self)
        self.task_timer.setSingleShot(True)
        self.task_timer.setInterval(1200)
        self.task_timer.timeout.connect(self.flush_tasks)
        self.private_timer = QTimer(self)
        self.private_timer.setSingleShot(True)
        self.private_timer.setInterval(1200)
        self.private_timer.timeout.connect(self.flush_private)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(3000)
        self.poll_timer.timeout.connect(self.poll)
        self.poll_timer.start()

    def enabled(self):
        return self.settings.value('notifications/enabled', True, type=bool)

    def tasks_enabled(self):
        return self.settings.value('notifications/tasks', True, type=bool)

    def private_enabled(self):
        return self.settings.value('notifications/private_chats', True, type=bool)

    def can_flash_taskbar(self):
        return (WINDOWS_TASKBAR and self.window.isVisible()
                and QApplication.applicationState() != Qt.ApplicationActive)

    def desktop_available(self):
        return self.available or self.can_flash_taskbar()

    def show_desktop_notification(self, title, text):
        if self.can_flash_taskbar():
            QApplication.alert(self.window, 0)
        if self.available:
            self.tray.showMessage(title[:100], text[:240], QSystemTrayIcon.Information, 6000)

    def background(self):
        return self.available and self.settings.value('notifications/close_to_tray', True, type=bool)

    def add_settings(self, menu):
        action = menu.addAction('Уведомления чатов досок')
        action.setCheckable(True)
        action.setChecked(self.enabled())
        action.toggled.connect(lambda value: self.settings.setValue('notifications/enabled', value))
        private = menu.addAction('Уведомления личных переписок')
        private.setCheckable(True)
        private.setChecked(self.private_enabled())
        private.toggled.connect(lambda value: self.settings.setValue('notifications/private_chats', value))
        menu.aboutToShow.connect(lambda: private.setChecked(self.private_enabled()))
        tasks = menu.addAction('Уведомления об изменениях задач')
        tasks.setCheckable(True)
        tasks.setChecked(self.tasks_enabled())
        tasks.toggled.connect(lambda value: self.settings.setValue('notifications/tasks', value))
        menu.aboutToShow.connect(lambda: tasks.setChecked(self.tasks_enabled()))
        spelling = menu.addAction('Проверять орфографию')
        spelling.setCheckable(True)
        spelling.setChecked(spell_engine().enabled())
        spelling.toggled.connect(spell_engine().set_enabled)
        background = menu.addAction('Закрывать окно в трей')
        background.setCheckable(True)
        background.setChecked(self.background())
        background.setEnabled(self.available)
        background.toggled.connect(lambda value: self.settings.setValue('notifications/close_to_tray', value))
        menu.aboutToShow.connect(lambda: action.setChecked(self.enabled()))
        menu.aboutToShow.connect(lambda: background.setChecked(self.background()))
        menu.aboutToShow.connect(lambda: spelling.setChecked(spell_engine().enabled()))
        return (action, private, tasks), spelling, background

    def activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.open_chat()

    def restore_window(self):
        w = self.window
        if w.isMinimized():
            w.setWindowState(w.windowState() & ~Qt.WindowMinimized)
            w.show()
        else:
            w.show()
        w.raise_()
        w.activateWindow()
    def open_chat(self):
        if getattr(self.window, 'access_restricted', False):
            self.restore_window()
            return
        self.restore_window()
        self.window.messenger.open_chat()
        self.pending.clear()
        self.timer.stop()

    def open_notification(self):
        if getattr(self.window, 'access_restricted', False):
            self.restore_window()
            return
        if self.last_private is not None:
            self.restore_window()
            self.window.private_chats.open_notification(self.last_private)
            return
        if self.last_join is not None:
            self.restore_window()
            self.window.show_join_notification(self.last_join)
            return
        if self.last_task is not None:
            self.restore_window()
            self.window.show_task_notification(self.last_task)
            return
        if self.last_ti is not None:
            self.restore_window()
            self.window.open_board_ti(self.last_ti)
            return
        self.open_chat()
        if self.last_board is not None and hasattr(self.window, 'show_board_chat'):
            self.window.show_board_chat(self.last_board)

    def poll(self):
        store = getattr(self.window, 'store', None)
        if self.loading or store is None:
            return
        self.loading = True
        revision = self.read_revision
        def done(result, error):
            self.loading = False
            if self.window.store is not store:
                return
            if revision != self.read_revision:
                self.poll()
                return
            if isinstance(error, AccessRestricted):
                if self.inbox is not None:
                    self.inbox.window().reject()
                if hasattr(self.window, 'set_access_restricted'):
                    self.window.set_access_restricted(True, error.screen_message)
                self.pending.clear()
                self.task_pending.clear()
                return
            if error:
                if self.inbox is not None:
                    self.fill_inbox([], 'Не удалось обновить уведомления. Повторим автоматически.')
            else:
                if getattr(self.window, 'access_restricted', False):
                    self.window.refresh()
                    return
                self.observe(result['chat'], store.login)
                self.observe_tasks(result['tasks'])
                joins = result['joins']
                self.observe_joins(store, joins)
                ti = result['ti']
                self.observe_ti(ti)
                if hasattr(self.window, 'update_unread_notifications'):
                    self.window.update_unread_notifications(result['tasks']['events'], result['unread_chat'],
                                                            result['timezone'], joins, ti)
                    if self.inbox is not None:
                        self.fill_inbox(result['tasks']['events'] + result['unread_chat'] + joins + ti)
                if hasattr(self.window, 'update_board_badges'):
                    self.window.update_board_badges(result['badges'])
        cursor = self.cursor
        self.window.work(lambda: store.notification_snapshot(cursor), done)

    def open_inbox(self):
        if getattr(self.window, 'access_restricted', False):
            self.restore_window()
            return
        dialog = QDialog(self.window)
        dialog.setWindowTitle('Непрочитанные уведомления')
        dialog.resize(530, 420)
        self.read_error = ''
        layout = QVBoxLayout(dialog)
        self.inbox_status = QLabel(
            'Загрузка уведомлений…' if getattr(self.window, 'store', None)
            else 'Уведомления появятся после подключения к базе.')
        self.inbox_status.setWordWrap(True)
        layout.addWidget(self.inbox_status)
        self.inbox = QListWidget(dialog)
        self.inbox.setAccessibleName('Непрочитанные уведомления')
        self.inbox.setWordWrap(True)
        self.inbox.setSpacing(4)
        layout.addWidget(self.inbox, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close, parent=dialog)
        self.open_ti_button = buttons.addButton('Открыть карточку ТИ', QDialogButtonBox.ActionRole)
        self.open_ti_button.setVisible(False)
        self.open_ti_button.setAutoDefault(False)
        self.read_button = buttons.addButton('Отметить прочитанным', QDialogButtonBox.ActionRole)
        self.read_button.setObjectName('MarkNotificationRead')
        self.read_button.setAutoDefault(False)
        self.read_button.setEnabled(False)
        self.read_button.setCursor(Qt.PointingHandCursor)
        self.read_button.clicked.connect(self.mark_selected_read)
        self.read_all_button = buttons.addButton('Прочитать все', QDialogButtonBox.ActionRole)
        self.read_all_button.setObjectName('MarkAllNotificationsRead')
        self.read_all_button.setAutoDefault(False)
        self.read_all_button.setEnabled(False)
        self.read_all_button.setCursor(Qt.PointingHandCursor)
        self.read_all_button.clicked.connect(self.mark_all_read)
        self.inbox.currentItemChanged.connect(self.update_read_button)
        buttons.button(QDialogButtonBox.Close).setText('Закрыть')
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        selected = []
        def activate(item):
            selected.append((item.data(Qt.UserRole + 1)[0], item.data(Qt.UserRole)))
            dialog.accept()
        self.inbox.itemActivated.connect(activate)
        self.open_ti_button.clicked.connect(lambda: activate(self.inbox.currentItem()))
        self.inbox.setFocus()
        self.poll()
        dialog.exec_()
        self.inbox = None
        dialog.deleteLater()
        if selected:
            source, (task_id, target_id, *comment) = selected[0]
            if source == 'join':
                self.window.show_join_notification(target_id)
            elif source in ('ti', 'ti_mention'):
                target = {'issue_id': task_id, 'board_id': target_id}
                if source == 'ti_mention':
                    target['discussion'] = True
                    target['comment_id'] = comment[0]
                self.window.open_board_ti(target)
            elif task_id is not None:
                self.window.show_task_notification(task_id)
            else:
                self.window.show_board_chat(target_id)

    def update_read_button(self):
        if self.inbox is not None:
            item = self.inbox.currentItem()
            self.read_button.setEnabled(not self.read_pending and item is not None)
            self.read_all_button.setEnabled(not self.read_pending and self.inbox.count() > 0)
            source = item.data(Qt.UserRole + 1)[0] if item is not None else None
            self.open_ti_button.setVisible(source in ('ti', 'ti_mention'))
            self.open_ti_button.setText('Открыть обсуждение' if source == 'ti_mention' else 'Открыть карточку ТИ')

    def mark_selected_read(self):
        item = self.inbox.currentItem()
        if item is None:
            return
        source, notification_id = item.data(Qt.UserRole + 1)
        self.mark_read({(source, notification_id)}, lambda store: store.mark_notification_read(source, notification_id))

    def mark_all_read(self):
        keys = {self.inbox.item(row).data(Qt.UserRole + 1) for row in range(self.inbox.count())}
        self.mark_read(keys, lambda store: store.mark_notifications_read(keys))

    def mark_read(self, keys, apply):
        store, inbox = self.window.store, self.inbox
        if not keys or self.read_pending or store is None:
            return
        self.read_pending = True
        self.read_error = ''
        self.inbox_status.setText('Сохраняем отметку о прочтении…')
        self.update_read_button()

        def done(result, error):
            self.read_pending = False
            if self.window.store is not store:
                self.update_read_button()
                return
            if error:
                if self.inbox is inbox:
                    self.read_error = 'Не удалось отметить уведомления прочитанными. Повторите попытку.'
                    self.inbox_status.setText(self.read_error)
            else:
                if self.inbox is not None:
                    for row in reversed(range(self.inbox.count())):
                        if self.inbox.item(row).data(Qt.UserRole + 1) in keys:
                            self.inbox.takeItem(row)
                self.pending = [m for m in self.pending if ('chat', m['id']) not in keys]
                self.task_pending = [e for e in self.task_pending if ('task', e['id']) not in keys]
                self.refresh_after_read()
            if self.inbox is not None:
                self.update_read_button()

        self.window.work(lambda: apply(store), done)

    def refresh_after_read(self):
        self.read_revision += 1
        self.poll()

    def fill_inbox(self, events, error=None):
        rows = []
        for event in sorted(events, key=lambda e: (e['created_at'], e['id']), reverse=True):
            if 'joined_user_id' in event:
                stamp = date_text(event['created_at'], True, self.window.timezone)
                if event['access_requested']:
                    text = f"Запрос на доступ · {stamp}\n{joined_employee(event)} запросил доступ к TeamSync"
                else:
                    text = f"Новый пользователь · {stamp}\nК TeamSync присоединился: {joined_employee(event)}"
                rows.append((('join', event['id']), text, (None, event['joined_user_id'])))
                continue
            if 'ti_issue_id' in event:
                stamp = date_text(event['created_at'], True, self.window.timezone)
                text = f"{event['board_name']} · {stamp}\n{ti_notification_message(event)}"
                target = (event['ti_issue_id'], event['board_id'])
                if event.get('source') == 'ti_mention':
                    target += (event['comment_id'],)
                rows.append(((event.get('source', 'ti'), event['id']), text, target))
                continue
            if 'task_id' in event:
                summary = task_notification_text(event, self.window.store.login)
            else:
                body = 'Отправил фотостикер' if event.get('kind') == 'sticker' else ' '.join(event['body'].split())
                if len(body) > 180:
                    body = body[:179] + '…'
                summary = 'Чат · {}: {}'.format(event['author'], body)
            text = '{} · {}\n{}'.format(event['board_name'], date_text(event['created_at'], True, self.window.timezone), summary)
            key = ('task' if 'task_id' in event else 'chat', event['id'])
            rows.append((key, text, (event.get('task_id'), event['board_id'])))
        if not self.read_pending:
            self.inbox_status.setText(self.read_error or error or ('Непрочитанных: {}'.format(len(rows)) if rows else 'Нет непрочитанных уведомлений'))
        if rows == getattr(self.inbox, 'rows', None):
            return
        current = self.inbox.currentItem()
        selected = current.data(Qt.UserRole + 1) if current else None
        self.inbox.rows = rows
        self.inbox.clear()
        for key, text, target in rows:
            item = QListWidgetItem(text, self.inbox)
            item.setData(Qt.UserRole, target)
            item.setData(Qt.UserRole + 1, key)
            if key == selected:
                self.inbox.setCurrentItem(item)
        if rows and self.inbox.currentRow() == -1:
            self.inbox.setCurrentRow(0)
        self.update_read_button()

    def chat_active(self, board_id=None):
        w = self.window
        return w.isActiveWindow() and not w.isMinimized() and w.messenger.isVisible() and (board_id is None or getattr(w.messenger, "board_id", None) == board_id)

    def observe(self, messages, login):
        fresh = [m for m in messages if m['id'] > self.cursor]
        self.cursor = max([self.cursor] + [m['id'] for m in messages])
        if not self.initialized:
            self.initialized = True
            return
        if not self.enabled():
            return
        self.pending.extend(m for m in fresh if m['login'] != login and not self.chat_active(m.get('board_id')))
        if self.pending and not self.timer.isActive():
            self.timer.start()

    def flush(self):
        messages, self.pending = self.pending, []
        if not messages or not self.desktop_available() or not self.enabled():
            return
        messages = [m for m in messages if not self.chat_active(m.get('board_id'))]
        if not messages:
            return
        def show(allowed, error=None):
            if error or not self.enabled() or getattr(self.window, "access_restricted", False):
                return
            allowed = [m for m in allowed if not self.chat_active(m.get('board_id'))]
            if not allowed:
                return
            last = allowed[-1]
            text = 'Отправил фотостикер' if last.get('kind') == 'sticker' else ' '.join(last['body'].split())
            title = 'TeamSync · ' + last.get('board_name', last['author'])
            if last.get('board_name') or len(allowed) > 1:
                text = last['author'] + ': ' + text
            if len(allowed) > 1:
                title = 'TeamSync · новых сообщений: {}'.format(len(allowed))
            self.last_board = last.get('board_id')
            self.last_task = None
            self.last_ti = None
            self.last_private = None
            self.last_join = None
            self.show_desktop_notification(title, text)

        store = getattr(self.window, 'store', None)
        if store is None:
            show(messages)
            return
        def read():
            candidates = {m['id'] for m in messages}
            return [m for m in store.chat_updates(min(candidates) - 1, unread_only=True) if m['id'] in candidates]
        self.window.work(read, show)

    def observe_tasks(self, result):
        fresh = [e for e in result['events'] if self.task_cursor is not None and e['id'] > self.task_cursor]
        self.task_cursor = max(self.task_cursor or 0, result['cursor'])
        if not self.tasks_enabled():
            return
        self.task_pending.extend(fresh)
        if self.task_pending and not self.task_timer.isActive():
            self.task_timer.start(1200)

    def flush_tasks(self):
        events, self.task_pending = self.task_pending, []
        if not events or not self.desktop_available() or not self.tasks_enabled():
            return
        store = getattr(self.window, 'store', None)
        if store is None:
            return
        def read():
            candidates = {event['id'] for event in events}
            return [event for event in store.task_updates(min(candidates) - 1)['events'] if event['id'] in candidates]
        def show(allowed, error):
            if isinstance(error, AccessRestricted) or getattr(self.window, 'access_restricted', False):
                return
            if error:
                if self.tasks_enabled():
                    self.task_pending = events + self.task_pending
                    self.task_timer.start(3000)
                return
            if not allowed or not self.tasks_enabled():
                return
            last = allowed[-1]
            title = 'TeamSync · ' + last['board_name']
            text = task_notification_text(last, store.login)
            if len(allowed) > 1:
                tasks = len({event['task_id'] for event in allowed})
                title = 'TeamSync · изменений: {}, задач: {}'.format(len(allowed), tasks)
            self.last_task = last['task_id']
            self.last_ti = None
            self.last_board = last['board_id']
            self.last_private = None
            self.last_join = None
            self.show_desktop_notification(title, text)
        self.window.work(read, show)

    def observe_joins(self, store, joins):
        if self.join_store is not store:
            self.join_store = store
            self.join_cursor = None
            self.last_join = None
            self.ti_cursor = self.last_ti = None
        previous = self.join_cursor
        self.join_cursor = max([previous or 0, *(event['id'] for event in joins)])
        if previous is None or not self.desktop_available():
            return
        fresh = [event for event in joins if event['id'] > previous]
        if not fresh:
            return
        last = fresh[-1]
        self.last_join = last['joined_user_id']
        self.last_private = self.last_board = self.last_task = self.last_ti = None
        if len(fresh) > 1:
            title = f'TeamSync · Новых пользователей: {len(fresh)}'
        else:
            title = 'TeamSync · Запрос на доступ' if last['access_requested'] else 'TeamSync · Новый пользователь'
        self.show_desktop_notification(title, joined_employee(last))

    def observe_ti(self, events):
        previous = self.ti_cursor
        self.ti_cursor = dict(previous or {})
        for event in events:
            source = event.get('source', 'ti')
            self.ti_cursor[source] = max(self.ti_cursor.get(source, 0), event['id'])
        if previous is None or not self.desktop_available() or not self.tasks_enabled():
            return
        fresh = [event for event in events if event['id'] > previous.get(event.get('source', 'ti'), 0)]
        if not fresh:
            return
        last = max(fresh, key=lambda event: (event['created_at'], event['id']))
        self.last_ti = {'issue_id': last['ti_issue_id'], 'board_id': last['board_id']}
        if last.get('source') == 'ti_mention':
            self.last_ti['discussion'] = True
            self.last_ti['comment_id'] = last['comment_id']
        self.last_private = self.last_join = self.last_task = self.last_board = None
        self.show_desktop_notification(f"TeamSync · {last['board_name']}", ti_notification_message(last))

    def observe_private(self, user_id, name):
        if not self.desktop_available() or not self.private_enabled():
            return
        self.private_pending.pop(user_id, None)
        self.private_pending[user_id] = name
        if not self.private_timer.isActive():
            self.private_timer.start()

    def flush_private(self):
        pending, self.private_pending = self.private_pending, {}
        if not self.desktop_available() or not self.private_enabled() or getattr(self.window, 'access_restricted', False):
            return
        fresh = [(user_id, name, unread) for user_id, name in pending.items()
                 if (unread := self.window.private_chats.unread_count(user_id))]
        if not fresh:
            return
        self.last_private, name, unread = fresh[-1]
        self.last_join = None
        self.last_board = self.last_task = self.last_ti = None
        title = 'TeamSync · ' + ' '.join(name.split())
        text = 'Новое сообщение' if unread == 1 else f'Непрочитанных сообщений: {unread}'
        if len(fresh) > 1:
            title = 'TeamSync · Личные переписки'
            text = f'Непрочитанных: {sum(entry[2] for entry in fresh)} · Переписок: {len(fresh)}'
        self.show_desktop_notification(title, text)

    def clear_private(self):
        self.private_timer.stop()
        self.private_pending.clear()
        self.last_private = None

    def exit_app(self):
        self.exiting = True
        if self.window.close():
            self.tray.hide()
        else:
            self.exiting = False

    def shutdown(self):
        self.poll_timer.stop()
        self.timer.stop()
        self.pending.clear()
        self.task_timer.stop()
        self.task_pending.clear()
        self.clear_private()
        self.tray.hide()
