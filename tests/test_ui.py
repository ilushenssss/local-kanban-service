import copy
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import ANY, patch
from PyQt5 import sip
from PyQt5.QtCore import Qt, QDate, QPoint, QSettings, QThreadPool
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QInputDialog, QLabel,
                             QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QTableWidget, QTabWidget, QTextEdit)
from support import add_active_user
from kanban.store import SCHEMA_VERSION, Store
from kanban.cards import TASK_NOTICE_ROLE
from kanban.theme import stylesheet
from kanban.ui import BoardCreateDialog, MainWindow, TaskDialog, CatalogDialog
from kanban.theme import PRIORITIES
from kanban.presentation import history_text, history_html

SETTINGS_DIR = tempfile.TemporaryDirectory()
QSettings.setPath(QSettings.NativeFormat, QSettings.UserScope, SETTINGS_DIR.name)

APP = QApplication.instance() or QApplication([])
APP.setStyle('Fusion')
APP.setStyleSheet(stylesheet())


def wait_for(predicate, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        APP.processEvents()
        if predicate():
            return
        QTest.qWait(10)
    raise AssertionError('UI operation timed out')


def choose_option(combo, value, mouse=False):
    ancestor = combo.parentWidget()
    while ancestor is not None:
        if isinstance(ancestor, QScrollArea):
            ancestor.ensureWidgetVisible(combo)
        ancestor = ancestor.parentWidget()
    APP.processEvents()
    QTest.mouseMove(combo, combo.rect().center())
    QTest.mouseClick(combo, Qt.LeftButton, pos=combo.rect().center())
    QTest.qWait(30)
    wait_for(lambda: combo.view().isVisible())
    index = combo.findData(value)
    if index < 0:
        raise AssertionError('Value not offered by native combo: ' + str(value))
    if mouse:
        model_index = combo.model().index(index, 0)
        combo.view().scrollTo(model_index)
        point = combo.view().visualRect(model_index).center()
        QTest.mouseMove(combo.view().viewport(), point)
        QTest.qWait(30)
        QTest.mouseClick(combo.view().viewport(), Qt.LeftButton, pos=point)
    else:
        QTest.keyClick(combo.view(), Qt.Key_Home)
        for _ in range(index):
            QTest.keyClick(combo.view(), Qt.Key_Down)
        QTest.keyClick(combo.view(), Qt.Key_Return)
    wait_for(lambda: not combo.view().isVisible())


def set_kris_members(client, names):
    from types import SimpleNamespace
    client.project_membership.filter.return_value = [
        SimpleNamespace(raw=lambda name=name, uid=uid: {'user': {'id': uid, 'name': name, 'login': name}})
        for uid, name in enumerate(names, 100)
    ]


def inspect_detail_window(window, key, dialog, show=MainWindow.show_detail_window):
    show(window, key, dialog)
    result = dialog.exec_()
    if window.detail_windows.get(key) is dialog:
        dialog.done(result)


class UITest(unittest.TestCase):
    def test_ti_cards_keep_their_board_and_can_stay_open_with_chats(self):
        from PyQt5.QtCore import QPropertyAnimation
        from PyQt5.QtWidgets import QComboBox

        first = self.store.board_action('Проект 1 / Доска', column_names=['Проект ТИ', 'ТИ открыто'])
        second = self.store.board_action('Проект 2 / Доска', column_names=['Проект ТИ', 'Согласование'])
        for board, issue in ((first, 101), (second, 102)):
            self.store.link_redmine_issue(board, issue, f'Задача {issue}', 'Проект ТИ', 'Проект ТИ')
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and second in window.board_items)

        window.select_tree_board(window.board_items[first], 0)
        wait_for(lambda: window.project_sections_board == first and not window.loading)
        first_task = {'board_id': first, 'redmine_id': 101}
        first_key, second_key = ('ti', first, 101), ('ti', second, 102)
        window.show_redmine_task(first_task)
        wait_for(lambda: first_key in window.detail_windows)
        card = window.detail_windows[first_key]
        self.assertEqual(card.windowModality(), Qt.NonModal)
        self.assertIsNone(APP.activeModalWidget())
        opening = card.findChild(QPropertyAnimation, 'CardOpeningAnimation')
        self.assertIsNotNone(opening)
        self.assertLess(opening.startValue(), opening.endValue())
        wait_for(lambda: card.windowOpacity() == 1.0)

        node = window.board_items[second]
        window.board_tree.scrollToItem(node)
        QTest.mouseClick(window.board_tree.viewport(), Qt.LeftButton,
                         pos=window.board_tree.visualItemRect(node).center())
        wait_for(lambda: window.project_sections_board == second and not window.loading)
        window.open_task(window.card_lists[0].item(0).data(Qt.UserRole))
        wait_for(lambda: second_key in window.detail_windows)
        other_card = window.detail_windows[second_key]
        window.open_private_chat(Store(self.store.folder, 'colleague').profile()['id'], 'Коллега')
        self.assertTrue(window.private_chats.dialog.isVisible())
        self.assertTrue(card.isVisible())
        self.assertTrue(other_card.isVisible())
        self.assertIsNone(APP.activeModalWidget())

        for dialog, status in ((card, 'ТИ открыто'), (other_card, 'Согласование')):
            combo = next(c for c in dialog.findChildren(QComboBox) if c.accessibleName() == 'Статус задачи ТИ')
            self.assertEqual([combo.itemText(i) for i in range(combo.count())], ['Проект ТИ', status])

        number = 'ТИ(200)-1234-26'
        window.open_identification_card({'number': number, 'status': 'ТИ утверждено', 'approval': 'Да',
                                         'link_targets': [{'board_id': first, 'issue_id': 101, 'label': 'ТИ-101'}]})
        basis = window.detail_windows[('identification', second, number)]
        next(b for b in basis.findChildren(QPushButton) if b.text() == 'ТИ-101').click()
        self.assertTrue(basis.isVisible())
        self.assertIs(window.detail_windows[first_key], card)
        card.close()
        self.assertNotIn(first_key, window.detail_windows)
        self.assertTrue(other_card.isVisible())
        self.assertTrue(window.private_chats.dialog.isVisible())

    def test_auto_refresh_runs_all_projects_and_uot_without_changing_the_open_board(self):
        from threading import Event
        from PyQt5.QtWidgets import QSpinBox

        url = 'https://redmine.example.test'
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.store.set_redmine_settings(url, {})
        self.store.set_connection_settings(bugzilla_config=config)
        self.store.set_uot_project({'id': 42, 'name': 'УОТ'})
        self.store.save_user('tester', 'Анна Соколова', self.store.profile()['id'])
        columns = ['Проект ТИ', 'ТИ открыто']
        boards = [self.store.board_action(f'Проект {number} / Релиз', column_names=columns)
                  for number in (1, 2)]
        for number, board in enumerate(boards, 21):
            self.store.link_redmine_issue(board, number, 'Старый заголовок', columns[0], columns[0])
            self.store.set_redmine_basis_project(board, 'Основания')

        with patch('kanban.ui.Store', return_value=self.store):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.show()
            wait_for(lambda: not w.loading and w.board_id == self.bid)
        w.auto_refresh_timer.stop()

        def choose_interval(dialog):
            dialog.findChild(QSpinBox).setValue(5)
            return QDialog.Accepted

        with patch.object(QDialog, 'exec_', new=choose_interval):
            w.edit_auto_refresh()
            wait_for(lambda: w.auto_refresh_minutes == 5 and not w.loading)
        w.poll_auto_refresh()
        self.assertFalse(w.auto_refresh_running)
        w.redmine_client = object()
        w.bugzilla_session = (config['url'], 'tester@example.test', 'sample')
        changed = {'title': 'Актуальный заголовок', 'status': columns[1], 'tracker_name': '', 'approvals': [],
                   'issue_references': {}}
        uot = {'id': 50, 'title': 'Задача УОТ', 'name': 'Соколова Анна', 'assignee_id': 1,
               'status': 'В работе', 'due_date': ''}
        release = Event()

        def read_issue(*args, **kwargs):
            if not release.wait(5):
                raise TimeoutError('Redmine test request was not released')
            return changed

        with patch.object(w, 'redmine_project_id', return_value=43), \
             patch('kanban.redmine.read_issue', side_effect=read_issue) as read, \
             patch('kanban.redmine.read_kris_progress', return_value=({}, [])), \
             patch('kanban.redmine.read_identification_cards', return_value=[]) as identification, \
             patch('kanban.redmine.read_uot_issues', return_value=[uot]) as read_uot, \
             patch('kanban.installation.load_bugzilla_employees', return_value=['tester']), \
             patch('kanban.bugzilla.search_board_bugs', return_value={'60': {'id': 60, 'summary': 'Баг'}}) as bugs:
            w.poll_auto_refresh()
            try:
                wait_for(w.auto_refresh_indicator.isVisible)
                self.assertEqual(w.auto_refresh_label.text(), 'Идет фоновое обновление')
                self.assertTrue(w.auto_refresh_running)
                self.assertFalse(w.loading_overlay.isVisible())
                sphere = w.auto_refresh_sphere
                self.assertTrue(sphere.timer.isActive())
                first_frame = sphere.grab().toImage()
                QTest.qWait(120)
                self.assertNotEqual(first_frame, sphere.grab().toImage())
                w.redmine_operation(lambda *_: self.fail('Should wait for background Redmine'), 'Обновлено')
                self.assertNotIn('Дождитесь фонового', w.status.text())
            finally:
                release.set()
            wait_for(lambda: not w.auto_refresh_running and not w.loading)
            self.assertFalse(w.auto_refresh_indicator.isVisible())
            self.assertFalse(sphere.timer.isActive())
            w.poll_auto_refresh()
            wait_for(lambda: not w.auto_refresh_running)
            self.assertFalse(w.auto_refresh_indicator.isVisible())
            self.assertEqual([call.args[1] for call in read.call_args_list], [21, 22])
            self.assertEqual(identification.call_count, 2)
            read_uot.assert_called_once_with(w.redmine_client, 42)
            self.assertEqual([call.args[1] for call in bugs.call_args_list], ['Проект 1', 'Проект 2'])
        self.assertEqual(w.board_id, self.bid)
        for board in boards:
            self.assertEqual(self.store.redmine_tasks(board)[0]['status'], columns[1])
            self.assertEqual(set(self.store.bugzilla_board_snapshot(board)['cards']), {'60'})
        self.assertEqual(self.store.board_snapshot(None, {}, 'uot')[-1]['tasks'][0]['id'], 50)

    def test_pending_employee_save_shows_priority_wait_and_resumes(self):
        employee = Store(self.store.folder, 'colleague')
        self.store.set_role(employee.profile()['id'], 'employee')
        board = employee.board_action('Личная доска', personal=True)
        column = employee.columns(board)[0]['id']
        with patch('kanban.ui.Store', return_value=employee):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.timer.stop()
        with self.store.write_priority.operation():
            window.mutate(lambda rid: employee.save_task(
                dict(board_id=board, column_id=column, title='Сохранить после обновления'), rid),
                show_loading=True, refresh_board=False)
            wait_for(window.write_wait_label.isVisible)
            self.assertIn('приоритетом', window.loading_overlay.accessibleName())
            self.assertTrue(window.mutating)
        wait_for(lambda: not window.mutating and window.write_wait_label.isHidden())
        self.assertEqual(window.status.text(), 'Сохранено')

    def test_foreground_refresh_blocks_controls_and_releases_them_on_error(self):
        from threading import Event

        with patch('kanban.ui.Store', return_value=self.store):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.show()
            self.assertTrue(w.loading_overlay.isVisible())
            wait_for(lambda: not w.loading and not w.loading_overlay.isVisible())
        w.timer.stop()
        release = Event()
        snapshot = self.store.board_snapshot

        def delayed(*args):
            if not release.wait(5):
                raise TimeoutError('snapshot not released')
            return snapshot(*args)

        with patch.object(self.store, 'board_snapshot', side_effect=delayed):
            w.refresh_workspace()
            try:
                self.assertTrue(w.loading_overlay.isVisible())
                self.assertFalse(w.settings_button.isEnabled())
                self.assertTrue(w.loading_overlay.timer.isActive())
                first = w.loading_overlay.grab().toImage()
                QTest.qWait(120)
                self.assertNotEqual(first, w.loading_overlay.grab().toImage())
            finally:
                release.set()
            wait_for(lambda: not w.loading_overlay.isVisible() and not w.loading)
        with patch.object(self.store, 'board_snapshot', side_effect=OSError('SMB')):
            w.refresh_workspace()
            wait_for(lambda: not w.loading_overlay.isVisible() and not w.loading)
        self.assertIn('Обновление не выполнено', w.status.text())
        self.assertTrue(w.settings_button.isEnabled())
        self.assertFalse(w.loading_overlay.timer.isActive())

    def test_startup_and_template_icons_without_qtsvg(self):
        import subprocess
        import sys

        startup = """
import sys
from importlib.abc import MetaPathFinder
from runpy import run_path

class MissingQtSvg(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'PyQt5.QtSvg':
            raise ModuleNotFoundError(fullname)

sys.meta_path.insert(0, MissingQtSvg())
from pathlib import Path
from unittest.mock import patch
from kanban import __main__ as startup_module
from kanban.__main__ import QApplication, MainWindow, apply_theme
from kanban.theme import symbol_icon
from PyQt5.QtCore import QThreadPool

app = QApplication([])
windows = []

def create_window(*args, **kwargs):
    window = MainWindow('')
    windows.append(window)
    return window

with patch.object(startup_module, 'QApplication', return_value=app), patch.object(
        startup_module, 'MainWindow', side_effect=create_window), patch.object(QApplication, 'exec_', return_value=0), patch.object(
        startup_module.QStandardPaths, 'writableLocation', return_value=sys.argv[1]):
    try:
        run_path('main.pyw', run_name='__main__')
    except SystemExit as result:
        assert result.code == 0
window, = windows
icons = list(Path('kanban/assets/controls/template').glob('*.png'))
assert {'menu', 'bell', 'refresh', 'settings'} <= {path.stem for path in icons}
for dark in (False, True):
    apply_theme(app, dark)
    for path in icons:
        image = symbol_icon(path.stem).pixmap(24, 24).toImage()
        assert not image.isNull(), path
        assert any(image.pixelColor(x, y).alpha() for x in range(image.width()) for y in range(image.height())), path
window.show()
app.processEvents()
assert window.isVisible()
assert QThreadPool.globalInstance().waitForDone(5000)
app.processEvents()
"""
        root = Path(__file__).resolve().parent.parent
        result = subprocess.run([sys.executable, '-c', startup, self.tmp.name], cwd=root, capture_output=True,
                                text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_restart_countdown_closes_the_client_and_ignores_commands_older_than_startup(self):
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder), restart_started_at=time.time() - 10)
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and window.permissions.get('admin', False))

        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            window.request_workspace_restart()
        wait_for(lambda: not window.mutating)
        issued = self.store.read_client_restart(self.store.folder)
        with patch('kanban.ui.Store', return_value=self.store):
            newer = MainWindow(str(self.store.folder), restart_started_at=issued + 0.1)
            self.windows.append(newer)
            newer.show()
            wait_for(lambda: not newer.loading)
        newer.restart_monitor.poll()
        wait_for(lambda: not newer.restart_monitor.reading)
        self.assertIsNone(newer.restart_monitor.notice)

        monitor = window.restart_monitor
        monitor.poll()
        wait_for(lambda: monitor.notice is not None and monitor.notice.isVisible())
        self.assertIn('TeamSync перезапустится через', monitor.remaining.text())
        remaining = monitor.deadline - time.monotonic()
        self.assertGreater(remaining, 0)
        self.assertLessEqual(remaining, 60)
        with patch.object(QApplication, 'exit') as exit_app:
            monitor.deadline = time.monotonic() - 1
            monitor.tick()
        exit_app.assert_called_once_with()
        self.assertTrue(window.restart_requested)
        self.assertFalse(window.isVisible())
        self.assertIsNone(monitor.notice)
        self.assertFalse(monitor.countdown.isActive())

    def test_second_launch_warns_and_relaunch_works_after_a_crash(self):
        import subprocess
        import sys

        startup = """
from pathlib import Path
from runpy import run_path
import sys
from unittest.mock import patch
from kanban import __main__ as startup

folder = Path(sys.argv[1])

def event_loop():
    (folder / 'ready').touch()
    print('window opened')
    if sys.argv[2] == 'hold':
        sys.stdin.read()
    return 0

def start_detached(program, args, working_dir):
    assert not (folder / 'instance.lock').exists()
    assert program == sys.executable
    assert args == [str(Path(working_dir) / 'main.pyw')]
    print('new version launched')
    return True, 123

with patch.object(startup.QStandardPaths, 'writableLocation', return_value=str(folder)), patch.object(
        startup, 'MainWindow') as window, patch.object(startup.QApplication, 'exec_', side_effect=event_loop), patch.object(
        startup.QProcess, 'startDetached', side_effect=start_detached), patch.object(
        startup.QMessageBox, 'information', side_effect=lambda _, title, message: print(message)):
    window.return_value.restart_requested = sys.argv[2] == 'restart'
    run_path('main.pyw', run_name='__main__')
"""
        folder = Path(self.tmp.name) / 'local-app-data'
        lock = folder / 'instance.lock'
        root = Path(__file__).resolve().parent.parent
        command = [sys.executable, '-X', 'utf8', '-c', startup, str(folder)]
        first = subprocess.Popen([*command, 'hold'], cwd=root, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            wait_for(lambda: (folder / 'ready').exists() or first.poll() is not None, timeout=15)
            self.assertIsNone(first.poll())
            self.assertTrue(lock.exists())
            second = subprocess.run([*command, 'exit'], cwd=root, capture_output=True, encoding='utf-8', timeout=20)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(second.stdout.strip(), 'TeamSync уже запущен.')
        finally:
            first.kill()
            first.communicate(timeout=10)
        self.assertTrue(lock.exists())
        restarted = subprocess.run([*command, 'exit'], cwd=root, capture_output=True, encoding='utf-8', timeout=20)
        self.assertEqual(restarted.returncode, 0, restarted.stderr)
        self.assertEqual(restarted.stdout.strip(), 'window opened')
        self.assertFalse(lock.exists())
        automatic = subprocess.run([*command, 'restart'], cwd=root, capture_output=True, encoding='utf-8', timeout=20)
        self.assertEqual(automatic.returncode, 0, automatic.stderr)
        self.assertEqual(automatic.stdout.splitlines(), ['window opened', 'new version launched'])
        self.assertFalse(lock.exists())

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'data', 'tester')
        self.store.initialize_admin('tester')
        self.bid = self.store.board_action('Проектный отдел')
        self.columns = self.store.columns(self.bid)
        import getpass
        for login in dict.fromkeys(['colleague', 'designer', 'another', getpass.getuser()]):
            if login != 'tester':
                uid = add_active_user(self.store, login, login)
                self.store.set_role(uid, 'manager')
        self.grant_all(self.bid)
        self.result = self.store.save_task({'board_id': self.bid, 'column_id': self.columns[0]['id'], 'title': 'Подготовить договор', 'description': 'Согласовать условия', 'due_date': '2020-01-01', 'priority': 'Высокий', 'assignees': ['tester'], 'labels': ['Документы'], 'checklist': [{'text': 'Проверить реквизиты', 'done': 1}, {'text': 'Подписать', 'done': 0}]})
        self.windows = []
    def grant_all(self, board_id):
        users = self.store.access_users()
        self.store.set_board_access(board_id, [u['id'] for u in users], self.store.profile()['id'])

    def test_employee_changes_own_avatar_on_existing_tasks_and_messages(self):
        from PyQt5.QtCore import QUrl
        from PyQt5.QtGui import QColor, QImage, QTextDocument
        from PyQt5.QtWidgets import QLabel

        employee = Store(self.store.folder, 'colleague')
        self.store.set_role(employee.profile()['id'], 'employee')
        task = self.store.detail(self.result['id'])
        self.store.save_task(dict(task, assignees=['colleague']))
        employee.comment(task['id'], 'Обсуждение задачи')
        employee.team_send('Сообщение доски', board_id=self.bid)
        source = QImage(240, 180, QImage.Format_RGB32)
        source.fill(QColor('#367bd1'))
        picture = str(Path(self.tmp.name) / 'avatar.png')
        self.assertTrue(source.save(picture))
        with patch('kanban.ui.Store', return_value=employee):
            owner = MainWindow(str(self.store.folder))
            self.windows.append(owner)
            owner.show()
            wait_for(lambda: not owner.loading and owner.board_id == self.bid)
        with patch('kanban.ui.Store', return_value=self.store):
            observer = MainWindow(str(self.store.folder))
            self.windows.append(observer)
            observer.show()
            wait_for(lambda: not observer.loading and observer.board_id == self.bid)

        def settings(action):
            def interact(dialog):
                buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
                wait_for(buttons['Выбрать фото…'].isEnabled)
                self.assertEqual(buttons['Удалить аватар'].isEnabled(), action == 'Удалить аватар')
                buttons[action].click()
                wait_for(buttons['Выбрать фото…'].isEnabled)
                self.assertEqual(buttons['Удалить аватар'].isEnabled(), action == 'Выбрать фото…')
                return QDialog.Accepted

            with patch.object(QDialog, 'exec_', new=interact), \
                 patch.object(QFileDialog, 'getOpenFileName', return_value=(picture, '')):
                owner.profile_button.click()

        settings('Выбрать фото…')
        self.assertFalse(owner.profile_button.icon().isNull())
        image = Store(self.store.folder, 'colleague').own_avatar()
        self.assertIsNone(self.store.own_avatar())
        self.assertEqual(QImage.fromData(image).pixelColor(48, 48).name(), '#367bd1')
        self.assertEqual(QImage.fromData(image).pixelColor(0, 0).alpha(), 0)
        observer.refresh()
        item = observer.card_lists[0].item(0)
        wait_for(lambda: item.data(Qt.UserRole).get('avatars') == {'colleague': image})
        observer.open_personal_task(task)
        wait_for(lambda: bool(observer.dialogs))
        dialog = next(iter(observer.dialogs))
        wait_for(lambda: dialog.assignees.list.count() > 0)
        self.assertFalse(dialog.assignees.list.item(0).icon().isNull())
        self.assertIn('src="avatar:', dialog.comments_markup)
        observer.messenger.poll()
        wait_for(lambda: 'src="avatar:' in (observer.messenger.markup or ''))
        import re
        url = re.search(r'src="(avatar:[^"]+)', observer.messenger.markup)[1]
        self.assertFalse(observer.messenger.timeline.document().resource(QTextDocument.ImageResource, QUrl(url)).isNull())
        profile_link = QUrl('employee:{}'.format(employee.profile()['id']))
        profiles = []

        def profile(card):
            self.assertEqual(card.windowTitle(), 'Профиль сотрудника')
            self.assertIn('colleague', [label.text() for label in card.findChildren(QLabel)])
            self.assertTrue(any(label.accessibleName() == 'Фото профиля' and not label.pixmap().isNull()
                                for label in card.findChildren(QLabel)))
            profiles.append(card.parentWidget())
            return QDialog.Accepted

        observer.messenger.open_chat()
        with patch.object(QDialog, 'exec_', new=profile):
            observer.messenger.timeline.anchorClicked.emit(profile_link)
            wait_for(lambda: len(profiles) == 1)
            dialog.comments.anchorClicked.emit(profile_link)
            wait_for(lambda: len(profiles) == 2)
        self.assertEqual(profiles, [observer.messenger, dialog])

        settings('Удалить аватар')
        self.assertFalse(owner.profile_button.icon().isNull())
        observer.refresh()
        observer.messenger.poll()
        dialog.refresh_extras()
        wait_for(lambda: 'avatars' not in item.data(Qt.UserRole) and 'src="avatar:' not in observer.messenger.markup
                 and 'src="avatar:' not in dialog.comments_markup and dialog.assignees.list.item(0).icon().isNull())
        self.assertIsNone(Store(self.store.folder, 'colleague').own_avatar())
        self.assertIn('Сообщение доски', observer.messenger.markup)
        dialog.refresh_timer.stop()
        wait_for(lambda: not dialog.jobs)
        self.assertTrue(dialog.close())

    def test_directory_read_only_and_manager_can_see_blocked_employee(self):
        from kanban.store import AccessDenied
        member = Store(self.store.folder, 'colleague')
        self.store.set_role(member.profile()['id'], 'employee')
        blocked = Store(self.store.folder, 'another').profile()['id']
        self.store.set_user_restricted(blocked, True)
        manager = Store(self.store.folder, 'designer')
        self.store.set_timezone('Europe/Moscow')
        with patch('kanban.store.now', return_value='2026-11-29T12:34:00Z'):
            member.record_activity()
        for store, privileged in ((member, False), (manager, True), (self.store, True)):
            dialog = CatalogDialog(store, self.bid, 'users')
            self.windows.append(dialog)
            dialog.show()
            wait_for(lambda: not dialog.jobs)
            rows = {item.data(0, Qt.UserRole)['display_name']: item
                    for item in (dialog.list.topLevelItem(i) for i in range(dialog.list.topLevelItemCount()))}
            self.assertEqual('another' in rows, privileged)
            self.assertEqual(dialog.list.isColumnHidden(1), not privileged)
            if privileged:
                self.assertIn('29.11.2026 в 15:34', rows['colleague'].text(1))
                self.assertEqual(rows['another'].text(1), 'Нет данных')
            else:
                self.assertEqual(rows['colleague'].text(1), '')
                self.assertNotIn('last_active_at', rows['colleague'].data(0, Qt.UserRole))
            if store is not self.store:
                self.assertFalse(any(item.flags() & Qt.ItemIsUserCheckable for item in rows.values()))
                self.assertFalse(dialog.save_button.isVisible())
                self.assertFalse(dialog.edit_button.isVisible())
                with self.assertRaises(AccessDenied):
                    store.set_user_restricted(blocked, False)
        with self.assertRaises(AccessDenied):
            member.employee_profile(blocked)
        self.assertEqual(manager.employee_profile(blocked)['display_name'], 'another')

    def test_employee_directory_launches_avatar_dance_with_visible_employees(self):
        from PyQt5.QtGui import QColor, QImage
        from kanban.dance import DanceDialog

        employee = Store(self.store.folder, 'colleague')
        self.store.set_role(employee.profile()['id'], 'employee')
        blocked = Store(self.store.folder, 'another')
        path = Path(self.tmp.name) / 'dance-avatar.png'
        for user, color in ((self.store, '#389ed8'), (employee, '#dd954e'), (blocked, '#9558ce')):
            avatar = QImage(96, 96, QImage.Format_RGB32)
            avatar.fill(QColor(color))
            self.assertTrue(avatar.save(str(path)))
            user.set_avatar(path.read_bytes())
        self.store.set_user_restricted(blocked.profile()['id'], True)
        directory = CatalogDialog(employee, self.bid, 'users')
        self.windows.append(directory)
        directory.show()
        wait_for(lambda: not directory.jobs)
        button = directory.dance_button
        self.assertEqual(button.text(), 'Кайфонизатор')
        self.assertGreater(button.geometry().top(), directory.list.geometry().bottom())
        opened = []

        def inspect(scene):
            scene.show()
            APP.processEvents()
            self.assertEqual(scene.size(), directory.size())
            self.assertTrue(scene.testAttribute(Qt.WA_TranslucentBackground))
            self.assertCountEqual([image.pixelColor(48, 48).name() for image in scene.stage.avatars],
                                  ['#389ed8', '#dd954e'])
            self.assertTrue(scene.stage.timer.isActive())
            before = scene.stage.grab().toImage()
            QTest.qWait(120)
            self.assertNotEqual(before, scene.stage.grab().toImage())
            QTest.keyClick(scene, Qt.Key_Escape)
            self.assertFalse(scene.isVisible())
            self.assertFalse(scene.stage.timer.isActive())
            opened.append(True)
            return scene.result()

        with patch.object(DanceDialog, 'exec_', new=inspect):
            button.click()
        self.assertEqual(opened, [True])
        self.assertTrue(directory.isVisible())
        employee.set_avatar(None)
        self.store.set_avatar(None)
        directory.load()
        wait_for(lambda: not directory.jobs)
        with patch.object(DanceDialog, 'exec_') as scene:
            button.click()
        scene.assert_not_called()
        self.assertIn('пока нет аватарок', directory.status.text())

    def test_last_activity_updates_on_start_and_input_but_not_background_refresh(self):
        def saved_activity():
            users = self.store.employee_directory()['users']
            return next(user['last_active_at'] for user in users if user['login'] == self.store.login)

        with patch('kanban.ui.Store', return_value=self.store), \
                patch('kanban.store.now', return_value='2026-11-29T12:34:00Z'):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and saved_activity() == '2026-11-29T12:34:00Z')
        with patch('kanban.store.now', return_value='2026-11-29T12:36:00Z'):
            window.activity_timer.invalidate()
            window.refresh()
            wait_for(lambda: not window.loading)
            self.assertEqual(saved_activity(), '2026-11-29T12:34:00Z')
            QTest.keyClicks(window.search, 'test')
            wait_for(lambda: saved_activity() == '2026-11-29T12:36:00Z')
        with patch.object(self.store, 'record_activity') as record:
            QTest.keyClicks(window.search, ' more')
            self.assertFalse(record.called)

    def test_private_messages_wrap_between_words_in_a_narrow_chat(self):
        from kanban.private_chat import PrivateConversation

        chat = PrivateConversation('Сотрудник', lambda _: None, None)
        self.windows.append(chat)
        chat.resize(325, 360)
        chat.show()
        ordinary = 'Перенос целых слов в узком окне личной переписки'
        long_word = 'длинноеслово' * 6
        long_message = f'{long_word}\nСледующая строка'
        chat.timeline.append_message(ordinary, outgoing=True)
        chat.timeline.append_message(long_message, outgoing=False)
        chat.input.setPlainText(long_message)
        (ordinary_bubble, ordinary_body), (long_bubble, long_body) = chat.timeline.bubbles
        wait_for(lambda: ordinary_body.document().begin().layout().lineCount() > 1)

        layout = ordinary_body.document().begin().layout()
        lines = [layout.lineAt(i) for i in range(layout.lineCount())]
        words = [ordinary[line.textStart():line.textStart() + line.textLength()].strip() for line in lines]
        self.assertEqual(' '.join(words), ordinary)
        self.assertFalse(ordinary_body.horizontalScrollBar().isVisible())
        for field in (long_body, chat.input):
            block = field.document().begin()
            self.assertEqual(block.layout().lineCount(), 1)
            self.assertEqual(block.layout().lineAt(0).textLength(), len(long_word))
            self.assertEqual(block.next().text(), 'Следующая строка')
        self.assertTrue(chat.input.horizontalScrollBar().isVisible())
        self.assertFalse(long_body.horizontalScrollBar().isVisible())
        self.assertEqual(long_body.horizontalScrollBar().maximum(), 0)
        self.assertGreaterEqual(long_body.viewport().height(), long_body.document().size().height())
        timeline = chat.timeline
        scroll = timeline.horizontalScrollBar()
        wait_for(lambda: scroll.isVisible() and scroll.maximum() > 0)
        self.assertEqual(long_bubble.x(), 0)
        self.assertEqual(ordinary_bubble.geometry().right(), ordinary_bubble.parentWidget().width() - 1)
        scroll.setValue(scroll.maximum())
        right_edge = long_body.mapTo(timeline.viewport(), QPoint(long_body.width() - 1, 0)).x()
        self.assertIn(right_edge, range(timeline.viewport().width()))
        chat.resize(900, 360)
        wait_for(lambda: not scroll.isVisible())
        chat.resize(325, 360)
        wait_for(scroll.isVisible)

        available = chat.timeline.viewport().width() - 32
        wide_word = 'М' * (int(available * 0.85) // ordinary_body.fontMetrics().horizontalAdvance('М'))
        chat.timeline.append_message(wide_word, outgoing=True)
        wide_bubble, wide_body = chat.timeline.bubbles[-1]
        wait_for(lambda: int(available * 0.75) < wide_bubble.width() <= available
                 and wide_body.horizontalScrollBar().maximum() == 0)
        self.assertEqual(wide_body.document().begin().layout().lineCount(), 1)

        chat.input.clear()
        wait_for(lambda: chat.input.horizontalScrollBar().maximum() == 0)
        empty_height = chat.input.height()
        chat.input.setPlainText('Первая строка\nВторая строка\nТретья строка\nЧетвёртая строка\nПятая строка')
        wait_for(lambda: chat.input.height() > empty_height and chat.input.verticalScrollBar().maximum() == 0)
        chat.input.clear()
        wait_for(lambda: chat.input.height() == empty_height)

    def test_employee_directory_opens_profile_and_sends_ephemeral_message(self):
        from PyQt5.QtCore import QMimeData
        from PyQt5.QtGui import QImage
        from kanban.private_chat import MessageSticker
        from kanban.sticker_pack import StickerPackDialog
        from test_stickers import image_bytes

        colleague = Store(self.store.folder, 'colleague')
        colleague.set_avatar(image_bytes())
        windows = []
        for store in (self.store, colleague):
            with patch('kanban.ui.Store', return_value=store):
                window = MainWindow(str(store.folder))
                self.windows.append(window)
                windows.append(window)
                window.show()
                wait_for(lambda: window.private_chats.ready and not window.jobs)
        sender, receiver = windows
        receiver.private_chat_button.click()
        self.assertTrue(receiver.private_chats.dialog.isVisible())
        self.assertFalse(receiver.private_chats.dialog.conversations)
        receiver.private_chats.dialog.close()
        roster = CatalogDialog(self.store, self.bid, 'users', sender)
        self.windows.append(roster)
        roster.show()
        wait_for(lambda: not roster.jobs)
        screen = roster.screen().availableGeometry()
        self.assertEqual((roster.width(), roster.height()), (min(940, screen.width() - 24), min(700, screen.height() - 40)))
        roster.employee_search.setText('COLLEAGUE')
        self.assertEqual(roster.employee_count.text(), f'1 из {roster.list.topLevelItemCount()}')
        roster.employee_search.setText('Нет такого сотрудника')
        self.assertEqual(roster.status.text(), 'Сотрудники не найдены.')
        roster.employee_search.clear()
        item = next(item for item in (roster.list.topLevelItem(i) for i in range(roster.list.topLevelItemCount()))
                    if item.data(0, Qt.UserRole)['login'] == 'colleague')

        def profile(dialog):
            self.assertEqual(dialog.windowTitle(), 'Профиль сотрудника')
            message = next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Написать сообщение')
            message.click()
            return dialog.result()

        with patch.object(QDialog, 'exec_', new=profile):
            roster.list.scrollToItem(item)
            name_cell = roster.list.visualRect(roster.list.indexFromItem(item, 0))
            QTest.mouseClick(roster.list.viewport(), Qt.LeftButton, pos=name_cell.center())
            wait_for(lambda: sender.private_chats.dialog is not None)
        dialog = sender.private_chats.dialog
        colleague_id = colleague.profile()['id']
        chat = dialog.conversations[colleague_id]
        wait_for(lambda: chat.avatar.pixmap() is not None and not chat.avatar.pixmap().isNull())
        self.assertEqual(chat.avatar.accessibleName(), 'Аватар собеседника')
        body = 'Личное сообщение, которое не осталось в базе'
        notifications = receiver.notifications
        with patch.object(notifications, 'available', True), patch.object(notifications.tray, 'showMessage') as toast:
            chat.input.setPlainText(body)
            QTest.keyClick(chat.input, Qt.Key_Return)
            wait_for(lambda: receiver.private_chat_button.unread == 1 and bool(chat.timeline.bubbles))
            wait_for(lambda: toast.called)
            toast.assert_called_once()
            self.assertEqual(toast.call_args.args[1], 'Новое сообщение')
            self.assertNotIn(body, str(toast.call_args))
        sender_id = self.store.profile()['id']
        stamp = next(iter(chat.outgoing_stamps.values()))
        self.assertEqual(stamp.toolTip(), 'Доставлено')
        self.assertEqual(stamp.receipt.state, 'delivered')
        inbox_dialog = receiver.private_chats.dialog
        self.assertFalse(inbox_dialog.isVisible())
        self.assertIn('Непрочитанных сообщений: 1', receiver.private_chat_button.accessibleName())
        notifications.tray.messageClicked.emit()
        inbox = inbox_dialog.conversations[sender_id]
        self.assertTrue(inbox_dialog.isVisible())
        self.assertIs(inbox_dialog.stack.currentWidget(), inbox)
        self.assertEqual(inbox.avatar.accessibleName(), 'Инициалы собеседника')
        wait_for(lambda: receiver.private_chat_button.unread == 0 and stamp.toolTip() == 'Прочитано')
        self.assertEqual(stamp.receipt.state, 'read')
        self.assertRegex(stamp.time.text(), r'^\d\d:\d\d$')
        outgoing, out_body = chat.timeline.bubbles[0]
        incoming, in_body = inbox.timeline.bubbles[0]
        self.assertEqual((out_body.toPlainText(), in_body.toPlainText()), (body, body))
        wait_for(lambda: outgoing.x() > 0)
        self.assertEqual(outgoing.geometry().right(), outgoing.parentWidget().width() - 1)
        self.assertEqual(incoming.x(), 0)
        self.assertNotIn(body.encode(), self.store.db.read_bytes())
        chat.input.setPlainText('Проверка индикатора')
        wait_for(lambda: inbox.typing.text().endswith('печатает…'))
        self.assertEqual(receiver.private_chat_button.unread, 0)
        chat.input.clear()
        wait_for(lambda: not inbox.typing.text().endswith('печатает…'))
        chat.input.setPlainText('Черновик для коллеги')
        other_id = Store(self.store.folder, 'designer').profile()['id']
        sender.open_private_chat(other_id, 'designer')
        self.assertIs(sender.private_chats.dialog, dialog)
        self.assertIs(dialog.stack.currentWidget(), dialog.conversations[other_id])
        answer = 'Ответ в другой переписке'
        inbox.input.setPlainText(answer)
        inbox.send_button.click()
        wait_for(lambda: sender.private_chat_button.unread == 1 and not receiver.jobs)
        self.assertEqual(dialog.unread.get(colleague_id), 1)
        self.assertIs(dialog.stack.currentWidget(), dialog.conversations[other_id])
        sender.private_chat_button.click()
        self.assertIs(dialog.stack.currentWidget(), chat)
        self.assertNotIn(colleague_id, dialog.unread)
        self.assertEqual(sender.private_chat_button.unread, 0)
        self.assertEqual(chat.input.toPlainText(), 'Черновик для коллеги')
        self.assertEqual(chat.timeline.bubbles[-1][1].toPlainText(), answer)

        self.store.add_standard_sticker('Привет', image_bytes(160, 100))
        inbox_dialog.close()

        def choose_sticker(picker):
            wait_for(lambda: not picker.pending and picker.list.count() == 1)
            picker.list.setCurrentRow(0)
            picker.primary.click()
            return picker.result()

        with patch.object(StickerPackDialog, 'exec_', new=choose_sticker):
            chat.sticker_button.click()
        wait_for(chat.preview.isVisible)
        self.assertEqual(chat.send_button.text(), 'Отправить')
        chat.send_button.click()
        wait_for(lambda: receiver.private_chat_button.unread == 1 and not chat.preview.isVisible())
        sticker_stamp = list(chat.outgoing_stamps.values())[-1]
        self.assertEqual(sticker_stamp.toolTip(), 'Доставлено')
        self.assertIsInstance(inbox.timeline.bubbles[-1][1], MessageSticker)
        self.assertEqual(inbox.timeline.bubbles[-1][1].image.width(), 160)
        sticker_body = chat.timeline.bubbles[-1][1]
        wait_for(lambda: sticker_body.geometry().bottom() < sticker_stamp.geometry().top())
        receiver.private_chat_button.click()
        wait_for(lambda: sticker_stamp.toolTip() == 'Прочитано')
        self.assertEqual(chat.input.toPlainText(), 'Черновик для коллеги')

        mime = QMimeData()
        mime.setImageData(QImage.fromData(image_bytes(100, 70), 'PNG'))
        APP.clipboard().setMimeData(mime)
        QTest.keyClick(chat.input, Qt.Key_V, Qt.ControlModifier)
        APP.clipboard().clear()
        wait_for(chat.preview.isVisible)
        chat.send_button.click()
        wait_for(lambda: not chat.preview.isVisible() and inbox.timeline.bubbles[-1][1].image.width() == 100)
        self.assertEqual(chat.input.toPlainText(), 'Черновик для коллеги')
        wait_for(lambda: not sender.jobs and not receiver.jobs)
        self.assertTrue(sender.close())
        self.assertTrue(receiver.close())
        self.assertIsNone(sender.private_chats.dialog)
        self.assertIsNone(receiver.private_chats.dialog)

    def test_private_group_can_be_created_from_launcher_and_marks_reads(self):
        from PyQt5.QtCore import QTimer
        from PyQt5.QtWidgets import QInputDialog, QLineEdit, QListWidget
        from kanban.private_chat import MessageSticker
        from test_stickers import image_bytes

        stores = (self.store, Store(self.store.folder, 'colleague'), Store(self.store.folder, 'designer'))
        ids = [store.profile()['id'] for store in stores]
        offline = Store(self.store.folder, 'another')
        offline_id = offline.profile()['id']
        members = tuple(sorted(ids))
        windows = []
        for store in stores:
            with patch('kanban.ui.Store', return_value=store):
                window = MainWindow(str(store.folder))
                self.windows.append(window)
                windows.append(window)
                window.show()
                wait_for(lambda: window.private_chats.ready and not window.loading)
        sender, *receivers = windows
        sender.private_chat_button.click()
        dialog = sender.private_chats.dialog

        def select_members(picker):
            listing = picker.findChild(QListWidget)
            items = {listing.item(row).data(Qt.UserRole): listing.item(row) for row in range(listing.count())}
            for user_id in ids[1:]:
                self.assertFalse(items[user_id].icon().isNull())
                self.assertEqual(items[user_id].toolTip(), 'TeamSync запущен')
                items[user_id].setCheckState(Qt.Checked)
            self.assertTrue(items[offline_id].icon().isNull())
            presence = picker.findChild(QTimer, 'PrivateChatPresenceTimer')
            offline.publish_private_chat({'session': 'started'})
            presence.timeout.emit()
            wait_for(lambda: not items[offline_id].icon().isNull())
            offline.clear_private_chat('started')
            presence.timeout.emit()
            wait_for(lambda: items[offline_id].icon().isNull())
            self.assertTrue(all(items[user_id].checkState() == Qt.Checked for user_id in ids[1:]))
            actions = picker.findChild(QDialogButtonBox)
            picker.findChild(QLineEdit).setText('План выпуска')
            self.assertTrue(actions.button(QDialogButtonBox.Ok).isEnabled())
            actions.button(QDialogButtonBox.Ok).click()
            return picker.result()

        with patch.object(QDialog, 'exec_', new=select_members):
            next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Новая переписка…').click()
            wait_for(lambda: members in dialog.conversations)
        chat = dialog.conversations[members]
        self.assertEqual(chat.title.text(), 'План выпуска')
        body = 'Проверка общей беседы'
        chat.input.setPlainText(body)
        QTest.keyClick(chat.input, Qt.Key_Return)
        wait_for(lambda: chat.retry is None and all(w.private_chat_button.unread == 1 for w in receivers))
        for window in receivers:
            group = window.private_chats.dialog.conversations[members]
            self.assertEqual(group.title.text(), 'План выпуска')
            self.assertEqual(group.timeline.bubbles[-1][1].toPlainText(), body)
            self.assertIn(self.store.profile()['display_name'],
                          [label.text() for label in group.timeline.bubbles[-1][0].findChildren(QLabel)])
            window.private_chat_button.click()
            self.assertIs(window.private_chats.dialog.stack.currentWidget(), group)
        stamp = next(iter(chat.outgoing_stamps.values()))
        wait_for(lambda: stamp.toolTip() == 'Прочитано')
        with patch.object(QInputDialog, 'getText', return_value=('Полная готовность', True)):
            chat.rename.click()
        wait_for(lambda: all(w.private_chats.dialog.conversations[members].title.text() == 'Полная готовность'
                             for w in receivers))
        self.assertEqual(dialog.items[members].text(), 'Полная готовность')
        self.assertTrue(all(w.private_chat_button.unread == 0 for w in receivers))

        sender.private_chats.prepare_chat_sticker(chat, image_bytes(96, 64))
        wait_for(chat.preview.isVisible)
        self.assertEqual(chat.send_button.text(), 'Отправить')
        chat.send_button.click()
        wait_for(lambda: chat.retry is None and all(
            isinstance(w.private_chats.dialog.conversations[members].timeline.bubbles[-1][1], MessageSticker)
            for w in receivers))
        self.assertNotIn(body.encode(), self.store.db.read_bytes())
        wait_for(lambda: not receivers[0].jobs)
        self.assertTrue(receivers[0].close())
        wait_for(lambda: ids[1] not in self.store.private_chat_candidates()[1])

    def test_newer_database_reports_required_client_update(self):
        newer = SCHEMA_VERSION + 1
        with self.store.connection() as connection:
            connection.execute('PRAGMA user_version={}'.format(newer))
        original = self.store.db.read_bytes()
        window = MainWindow(str(self.store.folder))
        self.windows.append(window)
        window.show()
        wait_for(lambda: not window.loading and not window.jobs)
        self.assertIsNone(window.store)
        self.assertIn('схемы базы — v{}'.format(newer), window.status.text())
        self.assertIn('поддерживает до v{}'.format(SCHEMA_VERSION), window.status.text())
        self.assertIn('Обновите файлы TeamSync', window.status.text())
        self.assertEqual(self.store.db.read_bytes(), original)

    def test_sidebar_badges_show_source_and_clear_only_read_events(self):
        add_active_user(self.store, 'badge-user', 'Получатель')
        self.grant_all(self.bid)
        second = self.store.board_action('Другая доска')
        self.grant_all(second)
        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'badge-user')):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.show()
            wait_for(lambda: not w.loading and not w.jobs)
        current = self.store.detail(self.result['id'])
        current['assignees'] = sorted(set(current['assignees'] + [w.store.login]))
        self.store.save_task(current)
        self.store.team_send('Сообщение первой доски', board_id=self.bid)
        self.store.team_send('Сообщение второй доски', board_id=second)
        w.notifications.poll()
        def node(bid):
            return next(w.board_tree.topLevelItem(i).child(j) for i in range(w.board_tree.topLevelItemCount()) for j in range(w.board_tree.topLevelItem(i).childCount()) if w.board_tree.topLevelItem(i).child(j).data(0, Qt.UserRole) == bid)
        wait_for(lambda: node(self.bid).text(1) == '2' and node(second).text(1) == '1')
        self.assertEqual(node(self.bid).text(0), 'Проектный отдел')
        self.assertIn('Чат: 1 · Задачи: 1', node(self.bid).toolTip(0))
        self.assertEqual(node(self.bid).parent().text(1), '3')
        board_widget = w.card_lists[0]
        self.assertEqual(board_widget.item(0).data(TASK_NOTICE_ROLE), 1)
        self.assertEqual(w.notification_button.text(), '3')

        def inbox_items(expected, activate_task=False):
            captured = []

            def inspect(dialog):
                inbox = w.notifications.inbox
                wait_for(lambda: inbox.count() == expected)
                items = [inbox.item(i) for i in range(expected)]
                captured.extend(item.text() for item in items)
                if activate_task:
                    task_item = next(item for item in items if item.data(Qt.UserRole)[0] is not None)
                    inbox.itemActivated.emit(task_item)
                return dialog.result()

            with patch.object(QDialog, 'exec_', new=inspect):
                w.open_notifications()
            return captured

        entries = '\n'.join(inbox_items(3))
        self.assertIn('Подготовить договор', entries)
        self.assertIn('Сообщение первой доски', entries)
        self.assertIn('Сообщение второй доски', entries)
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        evidence.mkdir(parents=True, exist_ok=True)
        w.grab().save(str(evidence / 'sidebar-board-badges-linux.png'))
        w.update_board_badges({self.bid: {'chat': 120, 'tasks': 0, 'total': 120}, second: {'chat': 1, 'tasks': 0, 'total': 1}})
        self.assertEqual(node(self.bid).text(1), '99+')
        self.assertIn('120', node(self.bid).toolTip(1))
        self.assertIs(w.card_lists[0], board_widget)
        w.notifications.poll()
        wait_for(lambda: not w.notifications.loading and not w.jobs)
        w.messenger.open_chat()
        wait_for(lambda: node(self.bid).text(1) == '1')
        self.assertEqual(node(second).text(1), '1')
        inbox_items(2, activate_task=True)
        wait_for(lambda: node(self.bid).text(1) == '' and not w.jobs)
        self.assertEqual(node(second).text(1), '1')
        self.assertEqual(w.store.board_badges()[self.bid]['total'], 0)
        self.assertEqual(w.card_lists[0].item(0).data(TASK_NOTICE_ROLE), 0)
        remaining = inbox_items(1)
        self.assertIn('Сообщение второй доски', remaining[0])

    def test_admin_can_approve_new_user_from_access_request(self):
        with patch('kanban.ui.Store', return_value=self.store):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.show()
            wait_for(lambda: not w.loading and not w.notifications.loading and w.notifications.join_cursor == 0)
        uid = self.store.save_user('new-user', 'Новый сотрудник')
        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'new-user')):
            with patch.object(w.notifications, 'available', True), patch.object(w.notifications.tray, 'showMessage') as toast:
                employee = MainWindow(str(self.store.folder))
                self.windows.append(employee)
                employee.show()
                wait_for(lambda: employee.restricted_page.isVisible())
                self.assertEqual(employee.restricted_page.text(), 'Доступ в TeamSync ограничен администратором')
                w.notifications.poll()
                wait_for(lambda: toast.called and w.notification_button.text() == '1')
                self.assertIn('Запрос на доступ', toast.call_args.args[0])

            w.notifications.tray.messageClicked.emit()
            catalog = w.detail_windows[('catalog', None, 'users')]
            wait_for(lambda: not catalog.jobs and catalog.list.currentItem() is not None)
            item = catalog.list.currentItem()
            self.assertEqual(item.data(0, Qt.UserRole)['id'], uid)
            self.assertEqual(item.checkState(0), Qt.Checked)
            item.setCheckState(0, Qt.Unchecked)
            wait_for(lambda: not catalog.jobs)
            catalog.close()
            employee.refresh()
            wait_for(lambda: employee.workspace_page.isVisible() and employee.store is not None)

        def inspect(dialog):
            inbox = w.notifications.inbox
            wait_for(lambda: inbox.count() == 1)
            self.assertIn('Новый сотрудник (new-user) запросил доступ к TeamSync', inbox.item(0).text())
            w.notifications.read_button.click()
            wait_for(lambda: inbox.count() == 0 and not w.notification_button.text())
            return dialog.result()

        with patch.object(QDialog, 'exec_', new=inspect):
            w.notifications.open_inbox()
        self.assertEqual(self.store.notification_snapshot(0)['joins'], [])

    def test_manual_read_in_inbox_retries_and_clears_badges(self):
        add_active_user(self.store, 'badge-user', 'Получатель')
        self.grant_all(self.bid)
        task = self.store.detail(self.result['id'])
        task['assignees'].append('badge-user')
        self.store.save_task(task)
        self.store.team_send('Сообщение', board_id=self.bid)
        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'badge-user')):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.show()
            wait_for(lambda: not w.loading and not w.jobs)

        def inspect(dialog):
            inbox = w.notifications.inbox
            mark = w.notifications.read_button
            wait_for(lambda: inbox.count() == 2)
            row = next(i for i in range(inbox.count()) if inbox.item(i).data(Qt.UserRole + 1)[0] == 'chat')
            inbox.setCurrentRow(row)
            with patch.object(w.store, 'mark_notification_read', side_effect=OSError('SMB unavailable')):
                mark.click()
                wait_for(mark.isEnabled)
            self.assertIn('Не удалось', w.notifications.inbox_status.text())
            self.assertEqual(inbox.count(), 2)
            mark.click()
            wait_for(lambda: inbox.count() == 1 and w.notification_button.text() == '1')
            self.assertEqual(w.messenger.unread, 0)
            mark.click()
            wait_for(lambda: inbox.count() == 0 and not w.notification_button.text())
            self.assertFalse(mark.isEnabled())
            self.assertEqual(w.card_lists[0].item(0).data(TASK_NOTICE_ROLE), 0)
            self.assertEqual(w.board_counts[self.bid]['total'], 0)
            self.assertFalse(w.messenger.isVisible())
            self.assertFalse(w.dialogs)
            return QDialog.Rejected

        with patch.object(QDialog, 'exec_', new=inspect):
            w.open_notifications()

    def test_read_all_in_inbox_clears_displayed_notifications_and_keeps_new_ones(self):
        add_active_user(self.store, 'bulk-reader', 'Получатель')
        self.grant_all(self.bid)
        project = self.store.board_action('Разработка / Релиз', column_names=['Проект ТИ'])
        self.grant_all(project)
        self.store.link_redmine_issue(project, 42, 'Документ', 'Проект ТИ', 'Проект ТИ')
        comment_id = self.store.add_ti_comment(project, 42, '@bulk-reader Обсуждение')
        task = self.store.detail(self.result['id'])
        task['assignees'].append('bulk-reader')
        self.store.save_task(task)
        self.store.team_send('Старое сообщение', board_id=self.bid)
        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'bulk-reader')):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and not window.jobs)

        def inspect(dialog):
            notices = window.notifications
            inbox, mark = notices.inbox, notices.read_all_button
            wait_for(lambda: inbox.count() == 3 and mark.isEnabled())
            with patch.object(window.store, 'mark_notifications_read', side_effect=OSError('SMB unavailable')):
                mark.click()
                wait_for(mark.isEnabled)
            self.assertIn('Не удалось', notices.inbox_status.text())
            self.assertEqual(inbox.count(), 3)
            self.store.team_send('Новое сообщение', board_id=self.bid)
            mark.click()
            wait_for(lambda: inbox.count() == 1 and window.notification_button.text() == '1')
            self.assertIn('Новое сообщение', inbox.item(0).text())
            mark.click()
            wait_for(lambda: not inbox.count() and not window.notification_button.text())
            self.assertFalse(mark.isEnabled())
            self.assertFalse(notices.read_button.isEnabled())
            self.assertEqual(window.board_counts[self.bid]['total'], 0)
            self.assertEqual(window.board_counts[project]['total'], 0)
            self.assertEqual(self.store.ti_comment_readers(project, 42, comment_id), [])
            return QDialog.Rejected

        with patch.object(QDialog, 'exec_', new=inspect):
            window.open_notifications()

    def test_ti_open_notification_in_bell_links_to_the_project_card(self):
        employee = Store(self.store.folder, 'colleague')
        self.store.set_role(employee.profile()['id'], 'employee')
        board = self.store.board_action('Разработка / Релиз', column_names=['ТИ открыто'])
        self.grant_all(board)
        self.store.link_redmine_issue(board, 42, 'Документ', 'ТИ открыто', 'ТИ открыто',
                                      tracker_name='ТИ-42', issue_references={
                                          'ti_responsible': [{'login': 'colleague', 'name': 'Коллега', 'initials': 'К'}]})
        with patch('kanban.ui.Store', return_value=employee):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.show()
            wait_for(lambda: not w.loading and board in w.board_items)
        notifications = w.notifications
        notifications.poll()
        wait_for(lambda: w.notification_button.text() == '1')

        def inspect(dialog):
            dialog.show()
            wait_for(lambda: notifications.inbox.count() == 1)
            self.assertIn('Переведи баги по ТИ-42 в кодирование', notifications.inbox.item(0).text())
            self.assertTrue(notifications.open_ti_button.isVisible())
            notifications.open_ti_button.click()
            return dialog.result()

        with patch.object(QDialog, 'exec_', new=inspect), patch.object(w, 'show_redmine_task') as opened:
            w.open_notifications()
            opened.assert_called_once_with({'board_id': board, 'redmine_id': 42})
        self.assertEqual(w.board_id, board)
        self.assertEqual(len(employee.notification_snapshot(0)['ti']), 1)

    def test_ti_mention_opens_at_message_marks_visible_read_and_shows_readers(self):
        from PyQt5.QtWidgets import QListWidget, QMenu
        from kanban.ti_details import TiDiscussion

        colleague = Store(self.store.folder, 'colleague')
        board = self.store.board_action('Разработка / Релиз', column_names=['Проект ТИ'])
        self.grant_all(board)
        self.store.link_redmine_issue(board, 42, 'Документ', 'Проект ТИ', 'Проект ТИ')
        first = self.store.add_ti_comment(board, 42, '@colleague проверьте срок')
        for index in range(12):
            self.store.add_ti_comment(board, 42, f'Промежуточное сообщение {index}')
        last = self.store.add_ti_comment(board, 42, '@colleague проверьте другой срок')
        with patch('kanban.ui.Store', return_value=colleague):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        notices = window.notifications
        checked = []

        def inspect(dialog):
            dialog.show()
            dialog.activateWindow()
            if dialog.windowTitle() == 'Прочитали сообщение':
                readers = dialog.findChild(QListWidget)
                self.assertEqual([readers.item(index).text() for index in range(readers.count())],
                                 [colleague.profile()['display_name']])
                checked.append(True)
            elif dialog.findChild(TiDiscussion) is not None:
                page = dialog.findChild(TiDiscussion)
                self.assertIs(dialog.findChild(QTabWidget, 'TiDetailTabs').currentWidget(), page)
                wait_for(lambda: window.notification_button.text() == '1')
                self.assertEqual([event['comment_id'] for event in colleague.notification_snapshot(0)['ti']], [last])
                cursor = page.timeline.document().find('проверьте срок')
                position = page.timeline.cursorRect(cursor).center()

                def menu_exec(menu, _position):
                    next(action for action in menu.actions() if action.text() == 'Кто прочитал…').trigger()

                with patch.object(QMenu, 'exec_', new=menu_exec):
                    page.timeline.customContextMenuRequested.emit(position)
                    wait_for(lambda: bool(checked))
            else:
                wait_for(lambda: notices.inbox.count() == 2)
                item = next(notices.inbox.item(index) for index in range(notices.inbox.count())
                            if notices.inbox.item(index).data(Qt.UserRole)[2] == first)
                self.assertIn('упомянул(а) вас', item.text())
                notices.inbox.setCurrentItem(item)
                self.assertEqual(notices.open_ti_button.text(), 'Открыть обсуждение')
                notices.open_ti_button.click()
            return dialog.result()

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=inspect):
            window.open_notifications()
            wait_for(lambda: bool(checked) and not window.jobs)
        self.assertEqual([event['comment_id'] for event in colleague.notification_snapshot(0)['ti']], [last])

    def test_task_notification_opens_card_and_keeps_existing_draft(self):
        employee = Store(self.store.folder, 'colleague')
        self.store.set_role(employee.profile()['id'], 'employee')
        with patch('kanban.ui.Store', return_value=employee):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.show()
            wait_for(lambda: not w.loading and not w.jobs)
        w.show_task_notification(self.result['id'])
        wait_for(lambda: bool(w.dialogs) and not w.jobs and not any(d.jobs for d in w.dialogs))
        dialog = next(iter(w.dialogs))
        self.windows.append(dialog)
        dialog.title.setText('Несохранённый черновик')
        w.show_task_notification(self.result['id'])
        wait_for(lambda: not w.jobs)
        self.assertEqual(len(w.dialogs), 1)
        self.assertEqual(dialog.title.text(), 'Несохранённый черновик')
        self.store.set_board_access(self.bid, [], self.store.profile()['id'])
        w.show_task_notification(self.result['id'])
        wait_for(lambda: 'Не удалось открыть задачу' in w.status.text())
        self.assertEqual(dialog.title.text(), 'Несохранённый черновик')

    def test_personal_section_employee_creation_management_and_restore(self):
        from PyQt5.QtWidgets import QInputDialog, QMenu
        add_active_user(self.store, 'private-user', 'Личный пользователь')
        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'private-user')):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.show()
            wait_for(lambda: not w.loading and not w.jobs)
        root = next(w.board_tree.topLevelItem(i) for i in range(w.board_tree.topLevelItemCount()) if w.board_tree.topLevelItem(i).text(0) == 'Личное')
        self.assertTrue(w.create_board_button.isEnabled())
        self.assertTrue(w.create_project_item.isDisabled())
        self.assertTrue(w.create_kris_item.isHidden())
        self.assertEqual(root.child(1).text(0), 'УОТ')
        self.assertEqual(root.child(2).data(0, Qt.UserRole + 1), 'create_personal')

        def fill(dialog):
            self.assertEqual(dialog.folder.count(), 1)
            self.assertEqual(dialog.folder.currentData(), 'personal')
            self.assertTrue(dialog.project.isHidden())
            dialog.name.setText('Планы на неделю')
            dialog.create.click()
            return dialog.result()

        with patch.object(BoardCreateDialog, 'exec_', new=fill):
            w.create_board_button.click()
            wait_for(lambda: not w.mutating and not w.loading and not w.jobs)
        private = w.board_id
        self.assertIsNotNone(private)
        self.assertTrue(w.permissions['personal'])
        self.assertTrue(w.new_task_button.isEnabled())
        self.assertTrue(w.create_board_button.isEnabled())
        self.assertFalse(any(b['id'] == private for b in self.store.boards()))
        menu = QMenu(w)
        share = menu.addAction('Участники доски')
        settings = menu.addAction('Колонки доски')
        w.apply_menu_permissions(menu)
        self.assertFalse(share.isEnabled())
        self.assertTrue(settings.isEnabled())
        w.new_task_button.click()
        wait_for(lambda: bool(w.dialogs) and not any(d.jobs for d in w.dialogs))
        dialog = next(iter(w.dialogs))
        self.windows.append(dialog)
        dialog.title.setText('Запланировать личные дела')
        dialog.save_button.click()
        wait_for(lambda: not dialog.pending and not w.jobs and not w.loading)
        self.assertEqual(w.store.tasks(private)[0]['title'], 'Запланировать личные дела')
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        evidence.mkdir(parents=True, exist_ok=True)
        w.grab().save(str(evidence / 'personal-boards-linux.png'))
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            w.board_action('archive')
            wait_for(lambda: not w.mutating and not w.loading and not w.jobs)
        self.assertEqual(w.store.archived_personal_boards()[0]['id'], private)
        with patch.object(QInputDialog, 'getItem', side_effect=lambda *args: (args[3][0], True)):
            w.restore_personal_board()
            wait_for(lambda: not w.mutating and not w.loading and not w.jobs)
        self.assertEqual(w.board_id, private)
        self.assertEqual(len(w.store.tasks(private)), 1)

    def test_board_chat_switch_keeps_drafts_and_late_results_separate(self):
        second = self.store.board_action('Вторая переписка')
        self.grant_all(second)
        self.store.team_send('Сообщение A', board_id=self.bid)
        self.store.team_send('Сообщение B', board_id=second)
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and not w.jobs)
        a = w.messenger
        a.open_chat()
        wait_for(lambda: not w.jobs)
        with patch.object(a, 'render', wraps=a.render) as render:
            a.poll()
            wait_for(lambda: not a.loading)
            render.assert_not_called()
        from PyQt5.QtCore import QUrl
        task_number = self.store.detail(self.result['id'])['number']
        with patch.object(w, 'open_personal_task') as opened:
            a.timeline.anchorClicked.emit(QUrl(f'board-task:{task_number}'))
            wait_for(lambda: opened.called)
            opened.assert_called_once_with({'id': self.result['id']})
        a.input.setPlainText('Черновик A')
        self.store.team_send('Запоздалое A', board_id=self.bid)
        pending = []
        work = w.work

        def delay_poll(fn, callback, *, background=False):
            if background:
                work(fn, callback, background=True)
            else:
                pending.append((fn, callback))

        with patch.object(w, 'work', side_effect=delay_poll):
            a.poll()
            w.activate_board_chat(second, 'Вторая переписка')
            b = w.messenger
            b.input.setPlainText('Черновик B')
            old_fn, old_done = pending.pop(0)
            new_fn, new_done = pending.pop(0)
            new_done(new_fn(), None)
            old_done(old_fn(), None)
            self.assertEqual([m['body'] for m in b.messages], ['Сообщение B'])
            self.assertEqual(b.input.toPlainText(), 'Черновик B')
            self.assertFalse(a.isVisible())
            while pending:
                fn, cb = pending.pop(0)
                cb(fn(), None)
        w.activate_board_chat(self.bid, 'Проектный отдел')
        wait_for(lambda: not w.jobs)
        self.assertIs(w.messenger, a)
        self.assertEqual(a.input.toPlainText(), 'Черновик A')
        self.assertEqual([m['body'] for m in a.messages], ['Сообщение A', 'Запоздалое A'])
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        evidence.mkdir(parents=True, exist_ok=True)
        w.grab().save(str(evidence / 'board-chat-linux.png'))

    def test_label_dialog_renames_and_deletes_assigned_label(self):
        d = CatalogDialog(self.store, self.bid, 'labels')
        self.windows.append(d)
        d.show()
        wait_for(lambda: not d.jobs)
        d.list.setCurrentRow(0)
        d.edit_entry()
        d.name.setText('Договоры')
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        evidence.mkdir(parents=True, exist_ok=True)
        d.grab().save(str(evidence / 'labels-edit-linux.png'))
        d.save_entry()
        wait_for(lambda: not d.jobs)
        self.assertEqual(self.store.detail(self.result['id'])['labels'], ['Договоры'])
        d.list.setCurrentRow(0)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            d.delete_entry()
            wait_for(lambda: not d.jobs)
        self.assertEqual(self.store.detail(self.result['id'])['labels'], [])
        self.assertEqual(d.list.count(), 0)

    def test_close_to_tray_keeps_polling_and_explicit_exit_stops(self):
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and not w.jobs)
        w.notifications.available = True
        settings = QSettings(str(Path(self.tmp.name) / 'desktop.ini'), QSettings.IniFormat)
        settings.setValue('notifications/close_to_tray', True)
        w.notifications.settings = settings
        self.assertFalse(w.close())
        self.assertFalse(w.isVisible())
        self.assertTrue(w.messenger.timer.isActive())
        w.notifications.open_chat()
        self.assertTrue(w.isVisible())
        wait_for(lambda: not w.jobs)
        w.notifications.exit_app()
        self.assertFalse(w.messenger.timer.isActive())
        self.assertFalse(w.timer.isActive())

    def test_sticker_preview_retry_and_inline_image(self):
        from test_stickers import image_bytes
        from PyQt5.QtCore import QUrl, QTimer, QMimeData
        from PyQt5.QtGui import QImage, QTextDocument, QPainter, QColor
        from PyQt5.QtWidgets import QDialog
        from unittest.mock import patch
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.resize(1000, 800)
        w.show()
        wait_for(lambda: w.store is not None and not w.loading and not w.jobs)
        m = w.messenger
        m.open_chat()
        wait_for(lambda: not m.loading and not w.jobs)
        self.store.add_standard_sticker('Привет', image_bytes())

        def select_standard(dialog):
            wait_for(lambda: not dialog.pending and dialog.list.count() == 1)
            self.assertFalse(dialog.manage)
            dialog.list.setCurrentRow(0)
            dialog.primary.click()
            return dialog.result()

        with patch.object(QDialog, 'exec_', new=select_standard):
            self.assertEqual(m.image_button.text(), 'Стикеры')
            m.image_button.click()
        self.assertTrue(m.preview.isVisible())
        m.remove_sticker()
        m.input.setPlainText('Текстовый черновик')
        mime = QMimeData()
        sample = QImage(400, 400, QImage.Format_ARGB32)
        sample.fill(Qt.transparent)
        painter = QPainter(sample)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QColor('#0F766E'))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(10, 10, 380, 380)
        painter.setPen(Qt.white)
        font = painter.font()
        font.setPixelSize(50)
        painter.setFont(font)
        painter.drawText(sample.rect(), Qt.AlignCenter, 'Привет!')
        painter.end()
        mime.setImageData(sample)
        APP.clipboard().setMimeData(mime)
        QTest.keyClick(m.input, Qt.Key_V, Qt.ControlModifier)
        APP.clipboard().clear()
        wait_for(lambda: not m.preparing and not w.jobs)
        self.assertTrue(m.preview.isVisible())
        self.assertEqual(m.input.toPlainText(), 'Текстовый черновик')
        original = w.store.team_send_sticker
        def uncertain(data, rid, board_id=None):
            original(data, rid, board_id=board_id)
            raise OSError('Connection lost after commit')
        with patch.object(w.store, 'team_send_sticker', side_effect=uncertain):
            QTest.keyClick(m.input, Qt.Key_Return)
            wait_for(lambda: not m.sending and not w.jobs)
        self.assertIsNotNone(m.sticker_retry)
        self.assertFalse(m.remove_button.isEnabled())
        m.send_button.click()
        wait_for(lambda: not m.sending and not m.loading and not w.jobs)
        m.poll()
        wait_for(lambda: not m.loading and not w.jobs)
        self.assertIsNone(m.sticker_retry)
        self.assertEqual(len(m.messages), 1)
        self.assertEqual(m.input.toPlainText(), 'Текстовый черновик')
        self.assertIn('sticker:', m.markup)
        self.assertFalse(m.timeline.document().resource(QTextDocument.ImageResource, QUrl('sticker:1')).isNull())
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        evidence.mkdir(parents=True, exist_ok=True)
        w.grab().save(str(evidence / 'chat-sticker-linux.png'))
        def close_viewer():
            for dialog in m.findChildren(QDialog):
                if dialog.windowTitle() == 'Фотостикер':
                    dialog.accept()
        QTimer.singleShot(20, close_viewer)
        m.view_sticker(QUrl('sticker:1'))

    def test_missing_sticker_does_not_block_reading_and_can_be_reloaded(self):
        from test_stickers import add_legacy_sticker

        member = Store(self.store.folder, 'colleague')
        sticker_id, path, data = add_legacy_sticker(self.store, self.bid)
        latest = self.store.team_send('Сообщение после стикера', board_id=self.bid)
        path.unlink()
        self.assertEqual(member.team_chat(board_id=self.bid)['unread'], 2)

        with patch('kanban.ui.Store', return_value=member):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: window.board_id == self.bid and not window.loading)
        chat = window.messenger
        wait_for(lambda: 'Файл стикера отсутствует' in (chat.markup or ''))
        self.assertEqual(member.team_chat(board_id=self.bid)['unread'], 2)
        window.activateWindow()
        chat.open_chat()
        wait_for(lambda: chat.read_cursor == latest and chat.unread == 0)
        self.assertEqual(member.team_chat(board_id=self.bid)['unread'], 0)
        self.assertIn('Сообщение после стикера', chat.markup)

        wait_for(lambda: not chat.loading)
        path.write_bytes(data)
        chat.hide()
        chat.open_chat()
        wait_for(lambda: sticker_id in chat.stickers)
        self.assertNotIn('Файл стикера отсутствует', chat.markup)

    def test_employee_catalog_restricts_open_app_and_restores_access(self):
        from test_stickers import image_bytes

        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'colleague')):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.show()
            wait_for(lambda: bool(w.card_lists) and not w.jobs)
        w.open_task(w.card_lists[0].item(0).data(Qt.UserRole))
        wait_for(lambda: bool(w.dialogs) and not w.jobs)
        task_dialog = next(iter(w.dialogs))
        wait_for(lambda: not task_dialog.jobs)
        w.messenger.open_chat()
        self.assertTrue(w.messenger.isVisible())

        dialog = CatalogDialog(self.store, self.bid, 'users')
        self.windows.append(dialog)
        dialog.show()
        wait_for(lambda: not dialog.jobs)
        users = {item.data(0, Qt.UserRole)['login']: item
                 for item in (dialog.list.topLevelItem(n) for n in range(dialog.list.topLevelItemCount()))}
        self.assertIsNone(users['tester'].data(0, Qt.CheckStateRole))
        item = users['colleague']
        self.assertFalse(dialog.list.isColumnHidden(2))
        self.assertEqual(item.checkState(2), Qt.Unchecked)
        w.messenger.paste_sticker(image_bytes())
        wait_for(lambda: w.messenger.sticker is not None)
        item.setCheckState(2, Qt.Checked)
        wait_for(lambda: not dialog.jobs)
        w.messenger.send_sticker()
        wait_for(lambda: not w.messenger.sending and w.messenger.sticker is None)
        self.assertIsNone(w.messenger.sticker_retry)
        self.assertIn('ограничил доступ к стикерам', w.messenger.status.text())
        self.assertEqual(item.checkState(0), Qt.Unchecked)
        self.assertFalse(w.access_restricted)
        item.setCheckState(2, Qt.Unchecked)
        wait_for(lambda: not dialog.jobs)
        w.messenger.paste_sticker(image_bytes())
        wait_for(lambda: w.messenger.sticker is not None)
        w.messenger.remove_sticker()
        dialog.list.setCurrentItem(item)
        with patch.object(QInputDialog, 'getMultiLineText', return_value=('Черновик', False)):
            QTest.keyClick(dialog.list, Qt.Key_Space)
        self.assertEqual(item.checkState(0), Qt.Unchecked)
        message = 'Свяжитесь с администратором.\nНомер обращения <123>.'
        with patch.object(QInputDialog, 'getMultiLineText', return_value=(message, True)):
            QTest.keyClick(dialog.list, Qt.Key_Space)
            wait_for(lambda: not dialog.jobs)
        self.assertEqual(item.checkState(0), Qt.Checked)
        w.notifications.poll()
        wait_for(lambda: w.access_restricted)
        self.assertFalse(w.workspace_page.isVisible())
        self.assertTrue(w.restricted_page.isVisible())
        self.assertEqual(w.restricted_page.text(), message)
        self.assertEqual(w.restricted_page.textFormat(), Qt.PlainText)
        self.assertEqual(w.restricted_page.alignment(), Qt.AlignCenter)
        self.assertEqual(w.restricted_page.grab().toImage().pixelColor(4, 4).name(), '#ffffff')
        self.assertFalse(task_dialog.isVisible())
        self.assertFalse(w.messenger.isVisible())
        self.assertFalse(w.private_chat_button.isVisible())
        QTest.keyClick(dialog.list, Qt.Key_Space)
        wait_for(lambda: not dialog.jobs)
        self.assertEqual(item.checkState(0), Qt.Unchecked)
        w.notifications.poll()
        wait_for(lambda: not w.access_restricted and not w.loading)
        self.assertTrue(w.workspace_page.isVisible())
        self.assertFalse(w.restricted_page.isVisible())
        self.assertTrue(task_dialog.isVisible())

    def test_settings_tabs_group_actions_and_hide_admin_controls_from_employees(self):
        from PyQt5.QtGui import QFont
        from PyQt5.QtWidgets import QCheckBox, QToolButton, QWidget
        from kanban.theme import apply_theme, theme_settings

        project = self.store.board_action('Проект / Версия')
        self.grant_all(project)
        employee = Store(self.store.folder, 'colleague')
        self.store.set_role(employee.profile()['id'], 'employee')

        def open_workspace(store):
            with patch('kanban.ui.Store', return_value=store):
                window = MainWindow(str(self.store.folder))
                self.windows.append(window)
                window.show()
                wait_for(lambda: not window.loading and project in window.board_items)
            window.select_tree_board(window.board_items[project], 0)
            wait_for(lambda: not window.loading and window.project_sections_board == project)
            return window

        admin = open_workspace(self.store)
        viewer = open_workspace(employee)

        def inspect(dialog):
            tabs = dialog.findChild(QTabWidget)
            names = [tabs.tabText(index) for index in range(tabs.count())]
            controls = {name: {widget.text() for widget in tabs.widget(index).findChildren(QWidget)
                               if isinstance(widget, (QPushButton, QCheckBox))}
                        for index, name in enumerate(names)}
            expected = ['Общие', 'Уведомления', 'Доска', 'Интеграции']
            if dialog.parent() is admin:
                expected.extend(('Администрирование', 'История создания КРИС ТИ'))
                self.assertIn('Роли сотрудников', controls['Администрирование'])
                self.assertIn('Перезапустить у всех', controls['Администрирование'])
                self.assertIn('Колонки доски', controls['Доска'])
                self.assertIn('Проект СППИ…', controls['Интеграции'])
            else:
                self.assertNotIn('Колонки доски', controls['Доска'])
                self.assertEqual(controls['Интеграции'], {'Выгрузить баг из Bugzilla…'})
            self.assertEqual(names, expected)
            self.assertIn('Проверять орфографию', controls['Общие'])
            self.assertIn('Уведомления личных переписок', controls['Уведомления'])
            self.assertIn('Открыть рабочие доски в HTML', controls['Доска'])

            dialog.resize(430, 390)
            dialog.show()
            bar = tabs.tabBar()
            if dialog.parent() is admin:
                self.assertEqual(tabs.tabText(tabs.currentIndex()), getattr(admin, 'last_settings_tab', 'Общие'))
            for dark in (False, True):
                apply_theme(APP, dark)
                for width in (430, 1200):
                    dialog.resize(width, 390)
                    APP.processEvents()
                    self.assertGreaterEqual(bar.font().weight(), QFont.DemiBold)
                    for index, name in enumerate(names):
                        tabs.setCurrentIndex(index)
                        rect = bar.tabRect(index)
                        available = min((button.x() for button in bar.findChildren(QToolButton) if button.isVisible()),
                                        default=bar.width())
                        self.assertGreaterEqual(rect.width(), bar.fontMetrics().horizontalAdvance(name) + 24)
                        self.assertGreaterEqual(rect.left(), 0)
                        self.assertLess(rect.right(), available)
                        if index:
                            self.assertLess(bar.tabRect(index - 1).right(), rect.left())
                    self.assertFalse(dialog.grab().isNull())
            bar.setFocus()
            tabs.setCurrentIndex(0)
            QTest.keyClick(bar, Qt.Key_Right)
            self.assertEqual(tabs.currentIndex(), 1)
            tabs.setCurrentIndex(tabs.count() - 1)
            return QDialog.Rejected

        try:
            with patch.object(QDialog, 'exec_', new=inspect):
                admin.workspace_menu()
                viewer.workspace_menu()
                admin.workspace_menu()
        finally:
            apply_theme(APP, theme_settings().value('dark', False, type=bool))

    def test_settings_opens_fresh_shared_html_for_an_employee(self):
        from kanban.html_export import shared_html_path

        employee = Store(self.store.folder, 'colleague')
        self.store.set_role(employee.profile()['id'], 'employee')
        self.grant_all(self.bid)
        output = shared_html_path(employee.db, employee.login)
        with patch('kanban.ui.Store', return_value=employee):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and self.bid in window.board_items)

        def choose(dialog):
            tabs = dialog.findChild(QTabWidget)
            tabs.setCurrentIndex(next(index for index in range(tabs.count()) if tabs.tabText(index) == 'Доска'))
            action = next(button for button in dialog.findChildren(QPushButton)
                          if button.text() == 'Открыть рабочие доски в HTML')
            action.click()
            return dialog.result()

        with patch('kanban.ui.QDesktopServices.openUrl', return_value=True) as open_url, \
             patch.object(QDialog, 'exec_', new=choose):
            window.workspace_menu()
            wait_for(lambda: not window.html_exporting and open_url.call_count == 1)
            self.assertTrue(output.exists())
            self.assertEqual(output.parent.parent, employee.db.parent / 'html')
            self.assertEqual(open_url.call_args.args[0].toLocalFile(), str(output))
            self.store.save_task({'board_id': self.bid, 'column_id': self.columns[0]['id'],
                                  'title': 'Задача после первой выгрузки'})
            window.workspace_menu()
            wait_for(lambda: not window.html_exporting and open_url.call_count == 2)
            self.assertIn('Задача после первой выгрузки', output.read_text(encoding='utf-8'))

    def test_role_and_board_access_dialogs(self):
        from kanban.ui import AccessDialog
        from unittest.mock import patch
        from PyQt5.QtWidgets import QMessageBox
        dialog = AccessDialog(self.store, self.bid)
        self.windows.append(dialog)
        dialog.show()
        wait_for(lambda: not dialog.jobs)
        self.assertGreater(dialog.list.count(), 1)
        self.assertTrue(dialog.choice.isEnabled())
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        evidence.mkdir(parents=True, exist_ok=True)
        dialog.grab().save(str(evidence / 'access-board-linux.png'))
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            dialog.save()
            wait_for(lambda: not dialog.jobs)
        roles = AccessDialog(self.store)
        self.windows.append(roles)
        roles.show()
        wait_for(lambda: not roles.jobs)
        colleague = next(i for i in range(roles.list.count()) if roles.list.item(i).data(Qt.UserRole)['login'] == 'colleague')
        roles.list.setCurrentRow(colleague)
        roles.choice.setCurrentIndex(roles.choice.findData('employee'))
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            roles.save()
            wait_for(lambda: not roles.jobs)
        self.assertEqual(Store(self.store.folder, 'colleague').profile()['role'], 'employee')
        employee_dialog = AccessDialog(Store(self.store.folder, 'colleague'), self.bid)
        self.windows.append(employee_dialog)
        employee_dialog.show()
        wait_for(lambda: not employee_dialog.jobs)
        self.assertFalse(employee_dialog.save_button.isEnabled())
        self.assertIn('Недостаточно прав', employee_dialog.status.text())

    def test_admin_grants_board_task_rights_and_employee_form_updates(self):
        from kanban.ui import AccessDialog

        employee = Store(self.store.folder, 'colleague')
        employee_id = employee.profile()['id']
        self.store.set_role(employee_id, 'employee')
        self.store.set_board_access(self.bid, [employee_id], self.store.profile()['id'])
        task = self.store.save_task({'board_id': self.bid, 'column_id': self.store.columns(self.bid)[0]['id'],
                                     'title': 'Проверка прав на доске'})
        detail, columns = employee.task_context(task['id'])
        task_dialog = TaskDialog(employee, columns, detail)
        access = AccessDialog(self.store, self.bid)
        self.windows.extend((task_dialog, access))
        task_dialog.show()
        access.show()
        wait_for(lambda: task_dialog.catalog_ready and not access.jobs)
        self.assertTrue(task_dialog.title.isReadOnly())
        self.assertFalse(task_dialog.save_button.isEnabled())

        with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            for granted in (True, False):
                row = next(i for i in range(access.list.count())
                           if access.list.item(i).data(Qt.UserRole)['id'] == employee_id)
                access.list.setCurrentRow(row)
                self.assertTrue(access.task_right.isEnabled())
                self.assertNotEqual(access.task_right.isChecked(), granted)
                access.task_right.click()
                access.save()
                wait_for(lambda: not access.jobs)
                task_dialog.load_catalogs()
                wait_for(lambda: not task_dialog.catalog_pending)
                self.assertEqual(task_dialog.save_button.isEnabled(), granted)
                self.assertEqual(task_dialog.title.isReadOnly(), not granted)
                self.assertFalse(task_dialog.archived.isEnabled())
                self.assertEqual(task_dialog.due.isEnabled(), granted)

    def tearDown(self):
        for w in list(self.windows):
            if sip.isdeleted(w):
                continue
            if hasattr(w, 'timer'):
                w.timer.stop()
            if hasattr(w, 'refresh_timer'):
                w.refresh_timer.stop()
            wait_for(lambda: not getattr(w, 'jobs', ()))
            if not sip.isdeleted(w):
                with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
                    w.close()
        self.assertTrue(QThreadPool.globalInstance().waitForDone(8000))
        APP.processEvents()
        self.tmp.cleanup()
    def dialog(self):
        d = TaskDialog(self.store, self.columns, self.store.detail(self.result['id']))
        self.windows.append(d)
        d.destroyed.connect(lambda: self.windows.remove(d) if d in self.windows else None)
        d.show()
        wait_for(lambda: not d.jobs)
        return d
    def test_chat_opens_at_end_and_same_board_returns_from_my_tasks(self):
        from PyQt5.QtWidgets import QScrollArea, QPushButton
        colleague = Store(self.store.folder, 'colleague')
        for i in range(35):
            colleague.comment(self.result['id'], 'Длинная переписка номер {}'.format(i))
        d = self.dialog()
        wait_for(lambda: d.comments.verticalScrollBar().maximum() > 0)
        wait_for(lambda: d.comments.verticalScrollBar().value() == d.comments.verticalScrollBar().maximum())
        self.assertFalse(d.task_page.findChildren(QScrollArea))
        self.assertIsInstance(d.tabs.widget(0), type(d.task_page))
        d.comments.verticalScrollBar().setValue(0)
        colleague.comment(self.result['id'], 'Новое сообщение после открытия')
        d.refresh_extras()
        wait_for(lambda: not d.jobs)
        self.assertEqual(d.comments.verticalScrollBar().value(), 0)
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and w.board_id is not None)
        current = w.board_tree.topLevelItem(0).child(0)
        personal = w.board_tree.topLevelItem(2)
        my_tasks = personal.child(0)
        self.assertEqual(my_tasks.text(0), 'Мои задачи')
        self.assertFalse(any(button.text() == 'Мои задачи' for button in w.sidebar.findChildren(QPushButton)))
        w.board_tree.setCurrentItem(my_tasks)
        QTest.keyClick(w.board_tree, Qt.Key_Return)
        self.assertIs(w.pages.currentWidget(), w.my_tasks)
        wait_for(lambda: not w.loading)
        self.assertIs(w.board_tree.currentItem(), my_tasks)
        w.select_tree_board(current, 0)
        self.assertEqual(w.pages.currentIndex(), 0)
        w.collapse_sidebar()
        visible = [b for b in w.sidebar.findChildren(QPushButton) if b.isVisible()]
        self.assertIn(w.collapse_button, visible)
        self.assertIn(w.private_chat_button, visible)
        self.assertTrue(any(button.accessibleName() == 'Доски и проекты' for button in visible))
        self.assertEqual(w.collapse_button.text(), '')
        self.assertFalse(w.collapse_button.icon().isNull())
        APP.processEvents()
        self.assertTrue(w.sidebar.rect().contains(w.collapse_button.geometry().center()))
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        w.grab().save(str(evidence / 'collapsed-menu-linux.png'))
        w.collapse_sidebar()
        self.assertTrue(w.board_tree.isVisible())

    def test_enter_sends_in_both_chats_and_shift_enter_adds_line(self):
        d = self.dialog()
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: w.store is not None and not w.loading and not w.jobs)
        m = w.messenger
        m.open_chat()
        wait_for(lambda: not w.jobs)
        colleague = Store(self.store.folder, 'colleague')
        session = '1' * 32
        colleague.set_chat_typing('board', self.bid, session, True)
        colleague.set_chat_typing('task', self.result['id'], session, True)
        m.poll()
        d.refresh_extras()
        wait_for(lambda: m.typing.isVisible() and d.comment_typing.isVisible())
        self.assertIn('печатает…', m.typing.text())
        self.assertEqual(m.typing.text(), d.comment_typing.text())
        colleague.set_chat_typing('board', self.bid, session, False)
        colleague.set_chat_typing('task', self.result['id'], session, False)
        m.poll()
        d.refresh_extras()
        wait_for(lambda: not m.typing.isVisible() and not d.comment_typing.isVisible())
        for editor, send_button, pending, records in (
            (d.comment_text, d.comment_button, lambda: d.pending or bool(d.jobs),
             lambda: self.store.detail(self.result['id'])['comments']),
            (m.input, m.send_button, lambda: m.sending or bool(w.jobs),
             lambda: w.store.team_chat()['messages']),
        ):
            count = len(records())
            editor.setFocus()
            editor.setPlainText('Первая строка')
            editor.moveCursor(editor.textCursor().End)
            QTest.keyClick(editor, Qt.Key_Return, Qt.ShiftModifier)
            self.assertEqual(editor.toPlainText(), 'Первая строка\n')
            self.assertEqual(len(records()), count)
            editor.insertPlainText('Вторая строка')
            send_button.setEnabled(False)
            QTest.keyClick(editor, Qt.Key_Return)
            self.assertEqual(len(records()), count)
            self.assertEqual(editor.toPlainText(), 'Первая строка\nВторая строка')
            send_button.setEnabled(True)
            QTest.keyClick(editor, Qt.Key_Return)
            QTest.keyClick(editor, Qt.Key_Return)
            wait_for(lambda: not pending())
            self.assertEqual(len(records()), count + 1)
            self.assertEqual(records()[-1]['body'], 'Первая строка\nВторая строка')
            self.assertEqual(editor.toPlainText(), '')
            QTest.keyClick(editor, Qt.Key_Enter)
            self.assertEqual(len(records()), count + 1)
        self.assertTrue(d.isVisible())

    def test_team_messenger_badge_and_retry_preserves_draft(self):
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: w.store is not None and not w.loading and not w.jobs)
        colleague = Store(self.store.folder, 'colleague')
        colleague.team_send('Общее сообщение')
        colleague.team_send('Ещё одно')
        m = w.messenger
        m.poll()
        wait_for(lambda: not m.loading and m.unread == 2)
        self.assertIs(w.board_chat_button.parentWidget(), w.workspace_footer)
        self.assertEqual(w.findChildren(QPushButton, 'ChatLauncher'), [w.board_chat_button])
        self.assertTrue(w.board_chat_button.isVisible())
        self.assertEqual(w.board_chat_button.text(), '2')
        self.assertEqual(w.private_chat_button.unread, 0)
        self.assertGreater(w.board_chat_button.mapTo(w, QPoint()).x(), w.width() // 2)
        self.assertFalse(m.isVisible())
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        w.grab().save(str(evidence / 'messenger-badge-linux.png'))
        w.board_chat_button.click()
        wait_for(lambda: not w.jobs and m.unread == 0)
        self.assertTrue(m.isVisible())
        self.assertFalse(w.board_chat_button.isVisible())
        self.assertTrue(w.private_chat_button.isVisible())
        m.input.setPlainText('Моё сообщение')
        original = w.store.team_send
        def uncertain(text, rid=None, board_id=None):
            original(text, rid, board_id=board_id)
            raise OSError('Connection lost after commit')
        with patch.object(w.store, 'team_send', side_effect=uncertain):
            m.send()
            wait_for(lambda: not m.sending)
        self.assertEqual(m.input.toPlainText(), 'Моё сообщение')
        m.input.setPlainText('Новый черновик')
        m.send()
        wait_for(lambda: not m.sending and not w.jobs)
        self.assertEqual(m.input.toPlainText(), 'Новый черновик')
        self.assertEqual(len(w.store.team_chat()['messages']), 3)
        w.grab().save(str(evidence / 'messenger-open-linux.png'))
        m.hide()
        self.assertTrue(w.board_chat_button.isVisible())
        self.assertEqual(m.input.toPlainText(), 'Новый черновик')

    def test_create_board_from_projects_and_choose_folder(self):
        existing = self.store.board_action('Разработка / Релиз')
        self.grant_all(existing)
        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'tester')):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.show()
            wait_for(lambda: not w.loading and w.create_project_item is not None)
        self.assertFalse(w.create_project_item.isDisabled())
        tabs = w.project_sections
        self.assertFalse(tabs.tabBar().isVisible())

        def fill(dialog):
            self.assertEqual([dialog.folder.itemText(i) for i in range(dialog.folder.count())],
                             ['Рабочие доски', 'Проекты', 'Личное'])
            self.assertEqual(dialog.folder.currentData(), 'projects')
            self.assertEqual(dialog.project.itemText(0), 'Разработка')
            dialog.name.setText('Спринт')
            self.assertFalse(dialog.create.isEnabled())
            dialog.project.setCurrentIndex(0)
            dialog.project.setEditText('Разработка')
            dialog.create.click()
            return dialog.result()

        w.board_tree.setCurrentItem(w.create_project_item)
        with patch.object(BoardCreateDialog, 'exec_', new=fill):
            QTest.keyClick(w.board_tree, Qt.Key_Return)
            wait_for(lambda: not w.mutating and not w.loading and w.board_id in w.board_items)
        created = w.board_items[w.board_id]
        self.assertEqual(created.text(0), 'Спринт')
        self.assertEqual(created.parent().text(0), 'Разработка')
        self.assertEqual(created.parent().parent().text(0), 'Проекты')
        self.assertIs(w.board_tree.currentItem(), created)
        self.assertIn('Разработка / Спринт', [b['name'] for b in self.store.boards()])
        expected_columns = [
            'Проект ТИ',
            'ТИ согласовано внутри отдела',
            'ТИ согласовано со смежными отделами',
            'ТИ согласовано с РП',
            'ТИ открыто',
        ]
        self.assertEqual([column['name'] for column in self.store.columns(w.board_id)], expected_columns)
        self.assertEqual([column['name'] for column in w.columns_data], expected_columns)
        self.assertTrue(tabs.tabBar().isVisible())
        self.assertEqual([tabs.tabText(i) for i in range(tabs.count())],
                         ['Текущие работы · 0', 'ИД', 'Баги', 'Сводка'])
        self.assertEqual(tabs.currentIndex(), 0)
        canvas = w.scroll.widget()
        for index in (1, 2):
            QTest.mouseClick(tabs.tabBar(), Qt.LeftButton, pos=tabs.tabBar().tabRect(index).center())
            self.assertEqual(tabs.currentIndex(), index)
            if index == 1:
                self.assertIs(tabs.currentWidget(), w.identification_page)
            else:
                self.assertIs(tabs.currentWidget(), w.bugzilla_page)
            self.assertFalse(w.scroll.isVisible())
            self.assertFalse(w.new_task_button.isEnabled())
        tabs.setCurrentIndex(0)
        self.assertIs(w.scroll.widget(), canvas)
        self.assertTrue(w.scroll.isVisible())
        self.assertTrue(w.new_task_button.isEnabled())
        tabs.setCurrentIndex(2)

        def fill_new_project(dialog):
            self.assertEqual(dialog.folder.currentData(), 'work')
            dialog.folder.setCurrentIndex(dialog.folder.findData('projects'))
            dialog.project.setEditText('Новый проект')
            dialog.name.setText('Планирование')
            dialog.create.click()
            return dialog.result()

        with patch.object(BoardCreateDialog, 'exec_', new=fill_new_project):
            w.create_board_button.click()
            wait_for(lambda: not w.mutating and not w.loading and w.board_id in w.board_items)
        created = w.board_items[w.board_id]
        self.assertEqual(created.text(0), 'Планирование')
        self.assertEqual(created.parent().text(0), 'Новый проект')
        self.assertEqual([column['name'] for column in w.columns_data], expected_columns)
        self.assertEqual(tabs.currentIndex(), 0)
        self.assertEqual(created.parent().parent().text(0), 'Проекты')

        w.select_tree_board(w.board_items[self.bid], 0)
        wait_for(lambda: not w.loading and w.board_id == self.bid)
        self.assertFalse(tabs.tabBar().isVisible())
        self.assertTrue(w.scroll.isVisible())

    def test_admin_configures_installation_and_redmine_without_ini(self):
        from PyQt5.QtWidgets import QLineEdit, QPushButton, QTextEdit
        from kanban import installation

        base = Path(self.tmp.name) / 'installation'
        base.mkdir()
        legacy = base / 'kanban.ini'
        legacy.write_text('[storage]\nfolder = {}\n[redmine]\nurl = https://redmine.example.test\n'
                          '[redmine.status]\nНовый = Проект ТИ\n'.format(self.store.folder), encoding='utf-8')
        window = MainWindow(None, installation_base=base)
        self.windows.append(window)
        self.assertIsNone(window.store)

        def save(dialog):
            folder = next(field for field in dialog.findChildren(QLineEdit)
                          if field.accessibleName() == 'Папка базы')
            self.assertEqual(folder.text(), str(self.store.folder))
            submit = next(b for b in dialog.findChildren(QPushButton) if b.text() == 'Сохранить')
            submit.click()
            wait_for(lambda: not window.jobs)
            return dialog.result()

        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'tester')), \
             patch.object(QDialog, 'exec_', new=save):
            window.open_connection_settings()
            wait_for(lambda: not window.loading and bool(window.card_lists))
        self.assertEqual(installation.load_folder(base), str(self.store.folder))
        self.assertEqual(window.redmine_url, 'https://redmine.example.test')
        self.assertEqual(window.redmine_statuses, {'новый': 'Проект ТИ'})
        legacy.unlink()
        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'colleague')):
            colleague = MainWindow(None, installation_base=base)
            self.windows.append(colleague)
            wait_for(lambda: not colleague.loading and bool(colleague.card_lists))
        self.assertEqual(colleague.redmine_url, 'https://redmine.example.test')
        with patch.object(QDialog, 'exec_') as exec_dialog:
            colleague.open_connection_settings()
            exec_dialog.assert_not_called()

        window.redmine_client = object()
        def edit(dialog):
            url = next(field for field in dialog.findChildren(QLineEdit)
                       if field.placeholderText() == 'https://redmine.example.org')
            url.setText('http://new-redmine.example.test')
            dialog.findChild(QTextEdit).setPlainText('Открыт = ТИ открыто')
            next(b for b in dialog.findChildren(QPushButton) if b.text() == 'Сохранить').click()
            wait_for(lambda: not window.jobs)
            return dialog.result()

        with patch.object(QDialog, 'exec_', new=edit):
            window.open_connection_settings()
            wait_for(lambda: not window.loading)
        self.assertIsNone(window.redmine_client)
        colleague.refresh()
        wait_for(lambda: not colleague.loading)
        self.assertEqual(colleague.redmine_url, 'http://new-redmine.example.test')
        self.assertEqual(colleague.redmine_statuses, {'открыт': 'ТИ открыто'})

    def test_ti_bulk_bug_edit_reports_partial_success_and_updates_cached_cards(self):
        from unittest.mock import call
        from kanban.bugzilla import BugzillaFieldPermissionError
        from kanban.bugzilla_page import TiBugBatchDialog

        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.store.set_connection_settings(bugzilla_config=config)
        board = self.store.board_action('Проект / Релиз', column_names=['ТИ открыто'])
        self.store.link_redmine_issue(board, 49, 'Документ', 'ТИ открыто', 'ТИ открыто',
                                      tracker_name='ТИ-49', issue_references={'bugs': ['42, 43, 44', '#0042']})
        bugs = {number: {'id': int(number), 'summary': f'Баг {number}', 'cf_event_1': 'Проверить',
                         'assigned_to': 'old@example.test', 'status': 'Закрыто' if number == '44' else 'Открыто',
                         'cf_time_limit': '2026-12-20'}
                for number in ('42', '43', '44', '99')}
        self.store.save_bugzilla_cards(board, config, {'42': bugs['42'], '99': bugs['99']})
        self.grant_all(board)
        employee = Store(self.store.folder, 'colleague')
        with patch('kanban.ui.Store', return_value=employee):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board)

        def batch(dialog):
            wait_for(lambda: dialog.ready)
            self.assertEqual(dialog.bugs.count(), 3)
            self.assertIn('Закрыт', dialog.bugs.item(2).text())
            dialog.action.setCurrentIndex(1)
            dialog.assignee.setCurrentIndex(1)
            dialog.status_choice.setCurrentIndex(1)
            self.assertFalse(dialog.submit.isEnabled())
            dialog.resolution.setCurrentIndex(1)
            self.assertFalse(dialog.submit.isEnabled())
            dialog.change_deadline.setChecked(True)
            self.assertTrue(dialog.deadline.isEnabled())
            dialog.deadline.set_value('2026-12-29')
            dialog.comment.setPlainText('Передано в кодирование')
            dialog.submit.click()
            wait_for(lambda: not dialog.pending)
            self.assertIn('Обработано: 1 из 2', dialog.status.text())
            self.assertIn('#42 · Отправлено', dialog.bugs.item(0).text())
            self.assertIn('Код Bugzilla 115', dialog.bugs.item(1).text())
            self.assertFalse(dialog.submit.isEnabled())
            return QDialog.Accepted

        def open_ti(dialog):
            control = next(button for button in dialog.findChildren(QPushButton)
                           if button.text() == 'Изменить все баги ТИ…')
            control.click()
            return QDialog.Accepted

        def update(url, number, fields, **auth):
            if number == '43':
                raise BugzillaFieldPermissionError('Код Bugzilla 115.')
            bugs[number].update(fields)
            return {}

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=open_ti), patch.object(TiBugBatchDialog, 'exec_', new=batch), \
             patch.object(window, 'prompt_bugzilla_export', return_value=(None, 'sample', False)), \
             patch('kanban.bugzilla.read_bug_details', side_effect=lambda url, number, **auth: bugs[number]) as read, \
             patch('kanban.bugzilla.bug_edit_choices', return_value=(['Кодирование'], {'anna@example.test': 'Анна'}, [])), \
             patch('kanban.bugzilla.common_bug_statuses', return_value={
                 'Закрыто': {'resolutions': ['FIXED'], 'comment_required': True}}), \
             patch('kanban.bugzilla.update_bug_fields', side_effect=update) as send, \
             patch('kanban.bugzilla.add_bug_comment') as add_comment:
            window.show_redmine_task({'board_id': board, 'redmine_id': 49})
            wait_for(lambda: send.call_count == 2 and not window.jobs)
        fields = {'cf_event_1': 'Кодирование', 'assigned_to': 'anna@example.test', 'status': 'Закрыто',
                  'resolution': 'FIXED', 'cf_time_limit': '2026-12-29'}
        self.assertEqual(send.call_args_list, [
            call(config['url'], number, fields, comment='Передано в кодирование', login='colleague@example.test', password='sample')
            for number in ('42', '43')])
        add_comment.assert_not_called()
        self.assertEqual([request.args[1] for request in read.call_args_list], ['42', '43', '44', '42', '42', '43'])
        cards = self.store.bugzilla_board_snapshot(board)['cards']
        self.assertNotIn('42', cards)
        self.assertEqual(cards['99']['assigned_to'], 'old@example.test')

    def test_bugzilla_tab_count_refreshes_without_opening_the_bug_list(self):
        board = self.store.board_action('Проект / Версия 1')
        other = self.store.board_action('Проект / Версия 2')
        self.grant_all(board)
        self.grant_all(other)
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.store.set_connection_settings(bugzilla_config=config)
        self.store.save_bugzilla_cards(board, config, {'42': {'id': 42, 'status': 'Открыто'}})
        self.store.save_bugzilla_cards(other, config, {'99': {'id': 99, 'status': 'Открыто'}})
        viewer = Store(self.store.folder, 'colleague')
        with patch('kanban.ui.Store', return_value=viewer):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        sections = window.project_sections
        bugs = sections.indexOf(window.bugzilla_page)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and sections.tabText(bugs) == 'Баги · 1')
        self.assertEqual(sections.currentIndex(), 0)

        self.store.save_bugzilla_cards(board, config, {'43': {'id': 43, 'status': 'Открыто'}})
        window.refresh()
        wait_for(lambda: not window.loading and sections.tabText(bugs) == 'Баги · 2')
        self.assertEqual(sections.currentIndex(), 0)

        sections.setCurrentWidget(window.identification_page)
        wait_for(lambda: not window.loading and window.last_snapshot[0] == 'identification')
        self.store.save_bugzilla_cards(board, config, {'42': {'id': 42, 'status': 'Закрыто'}, '43': None})
        window.refresh()
        wait_for(lambda: not window.loading and sections.tabText(bugs) == 'Баги')
        self.assertIs(sections.currentWidget(), window.identification_page)
        sections.setCurrentWidget(window.bugzilla_page)
        wait_for(lambda: not window.loading and window.last_snapshot[0] == 'bugs')
        self.assertEqual(window.bugzilla_page.snapshot, ())
        self.assertEqual(sections.tabText(bugs), 'Баги')

        window.select_tree_board(window.board_items[other], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == other
                 and sections.tabText(bugs) == 'Баги · 1')

    def test_font_loading_skips_mac_metadata_and_recovers_from_a_bad_font(self):
        from PyQt5.QtGui import QFontDatabase
        from kanban import theme

        paths = [Path('._Inter-Bold.ttf'), Path('Inter-Bold.ttf'), Path('Inter-Regular.ttf')]
        with patch.object(theme, '_fonts_loaded', False), patch.object(Path, 'glob', return_value=paths), \
                patch.object(QFontDatabase, 'addApplicationFont', side_effect=[-1, 0]) as load, \
                self.assertLogs(level='WARNING') as log:
            theme.load_fonts()
        self.assertEqual([entry.args[0] for entry in load.call_args_list], ['Inter-Bold.ttf', 'Inter-Regular.ttf'])
        self.assertIn('Inter-Bold.ttf', log.output[0])

    def test_bugzilla_bulk_pages_keep_the_overlay_animated_and_save_only_complete_exports(self):
        from threading import Event
        from kanban import bugzilla

        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.store.set_connection_settings(bugzilla_config=config)
        board = self.store.board_action('Проект / Версия', column_names=['Проект ТИ'])
        self.store.link_redmine_issue(board, 7, 'ТИ', 'Проект ТИ', 'Проект ТИ',
                                      issue_references={'bugs': ['101, 190']})
        self.store.save_bugzilla_cards(board, config, {'99': {'id': 99, 'summary': 'Прежняя выгрузка'}})
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: window.project_sections_board == board and not window.loading)
        window.project_sections.setCurrentWidget(window.bugzilla_page)
        wait_for(lambda: len(window.bugzilla_page.snapshot) == 1)
        other_window = QDialog(window)
        other_edit = QLineEdit(other_window)
        other_window.show()

        records = [{'id': number, 'product': 'Проект', 'version': 'Версия', 'assigned_to': 'anna@example.test',
                    'summary': f'Баг {number}', 'cf_cr_num': 'ТИ-7', 'cf_time_limit': '2026-12-15'}
                   for number in range(101, 173)]
        waiting, release = Event(), Event()
        extra_ids = []
        fail = False

        def respond(_parts, method, params, *_args, **_kwargs):
            if method == 'Product.get_accessible_products':
                return {'ids': [1]}
            if method == 'Product.get':
                return {'products': [{'name': 'Проект', 'versions': [{'name': 'Версия'}]}]}
            if method == 'Bug.get':
                extra_ids.extend(params['ids'])
                return {'bugs': [{'id': 190, 'cf_time_limit': '2026-12-18'}]}
            self.assertEqual(method, 'Bug.search')
            start = params['offset']
            if start == bugzilla.BOARD_PAGE_SIZE:
                if fail:
                    raise bugzilla.BugzillaError('Тестовый сбой второй страницы')
                waiting.set()
                if not release.wait(5):
                    raise TimeoutError('Bugzilla test request was not released')
            return {'bugs': records[start:start + params['limit']]}

        with patch.object(window, 'prompt_bugzilla_export', return_value=(None, 'sample', False)), \
                patch('kanban.installation.load_bugzilla_employees', return_value=['anna']), \
                patch('kanban.bugzilla.xml_request', side_effect=respond):
            window.bugzilla_page.refresh_button.click()
            try:
                wait_for(waiting.is_set)
                wait_for(lambda: 'Проверено в Bugzilla: 25' in window.loading_overlay.accessibleName())
                self.assertTrue(window.loading_overlay.isVisible())
                self.assertTrue(window.loading_overlay.timer.isActive())
                self.assertFalse(window.workspace_page.isEnabled())
                QTest.keyClicks(window.search, '101')
                QTest.keyClicks(other_edit, '101')
                self.assertEqual(window.search.text(), '')
                self.assertEqual(other_edit.text(), '')
                self.assertEqual(set(self.store.bugzilla_board_snapshot(board)['cards']), {'99'})
            finally:
                release.set()
            wait_for(lambda: not window.bugzilla_loading)
            self.assertFalse(window.loading_overlay.isVisible())
            self.assertFalse(window.loading_overlay.timer.isActive())
            self.assertTrue(window.workspace_page.isEnabled())
            complete = self.store.bugzilla_board_snapshot(board)
            self.assertEqual(len(window.bugzilla_page.snapshot), 72)
            self.assertEqual(len(complete['cards']), 72)
            self.assertEqual(extra_ids, ['190'])
            self.assertEqual(complete['linked_deadlines'], {'190': '2026-12-18'})

            fail = True
            window.bugzilla_page.refresh_button.click()
            wait_for(lambda: not window.bugzilla_loading)
            self.assertFalse(window.loading_overlay.isVisible())
            self.assertTrue(window.workspace_page.isEnabled())
            self.assertEqual(self.store.bugzilla_board_snapshot(board), complete)
            self.assertIn('Тестовый сбой второй страницы', window.status.text())
        other_window.close()

    def test_bugzilla_empty_json_is_reported_without_opening_a_save_dialog(self):
        from types import SimpleNamespace

        owner = SimpleNamespace(status=QLineEdit())
        with patch('kanban.ui.QDialog') as dialog:
            MainWindow.show_bugzilla_json(owner, '42', None)
            dialog.assert_not_called()
        self.assertIn('Bugzilla не вернула JSON для бага #42', owner.status.text())

    def test_bugzilla_export_saves_the_json_response(self):
        from datetime import date, timedelta
        from PyQt5.QtCore import QTimeZone
        from kanban.bugzilla import BugzillaAuthError, BugzillaEmployees
        from kanban.cards import BUG_CHIPS_PER_ROW, CHIP_GAP
        from kanban.installation import save_folder

        base = Path(self.tmp.name)
        locations = patch('kanban.ui.QStandardPaths.writableLocation', return_value=str(base))
        locations.start()
        self.addCleanup(locations.stop)
        save_folder(base, self.store.folder)
        (base / 'employees_bugs.json').write_text(
            '["anna", {"login": "other@example.test", "assign_only": true}]', encoding='utf-8')
        roster = BugzillaEmployees(('anna',), ('other@example.test',))
        self.store.set_timezone('Europe/Moscow')
        deadline_zone = QTimeZone(b'Europe/Moscow')
        board = self.store.board_action('Разработка / Версия 1')
        other = self.store.board_action('Разработка / Версия 2')
        self.grant_all(board)

        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'tester')):
            window = MainWindow(None, installation_base=base)
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and window.store is not None)
        url = 'https://bugs.example.test/bugzilla'
        domain = 'example.test'

        def save_connection(dialog):
            fields = {field.accessibleName(): field for field in dialog.findChildren(QLineEdit)}
            fields['Адрес Bugzilla'].setText(url)
            fields['Почтовый домен Bugzilla'].setText('@' + domain)
            next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Сохранить').click()
            wait_for(lambda: not window.jobs)
            return dialog.result()

        with patch.object(QDialog, 'exec_', new=save_connection):
            window.open_connection_settings()
            wait_for(lambda: not window.loading)
        self.assertEqual(self.store.bugzilla_settings(), {'url': url, 'domain': domain})
        manager = add_active_user(self.store, 'bugzilla-manager', 'Менеджер Bugzilla')
        self.store.set_role(manager, 'manager')
        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'bugzilla-manager')):
            window = MainWindow(None, installation_base=base)
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.redmine_login = 'redmine-user@old.example.test'
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board)
        window.project_sections.setCurrentWidget(window.bugzilla_page)

        raw = ('{ "bugs": [{"id": 42, "assigned_to": "ANNA@example.test", "summary": "Задача", '
               '"cf_event_1": "Событие", "cf_cr_num": "КР-1"}] }\n')
        unmatched = raw.replace('ANNA@example.test', 'other@example.test')
        target = Path(self.tmp.name) / 'bugzilla-42.json'
        previews = []
        password_modes = []

        def run_dialog(dialog):
            preview = dialog.findChild(QPlainTextEdit)
            if preview is None:
                bug_id, *fields = dialog.findChildren(QLineEdit)
                bug_id.setText('42')
                password_modes.append([field.echoMode() for field in fields])
                if fields:
                    fields[0].setText('пример-пароля')
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
                return dialog.result()
            previews.append((preview.isReadOnly(), preview.toPlainText()))
            next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Сохранить JSON…').click()
            return QDialog.Accepted

        with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(target), 'JSON (*.json)')), \
             patch.object(QDialog, 'exec_', new=run_dialog), \
             patch('kanban.bugzilla.read_bug', side_effect=[raw, raw, unmatched, BugzillaAuthError('Вход отклонён'), raw]) as fetch:
            card_counts = []
            for _ in range(5):
                window.export_bugzilla_bug()
                wait_for(lambda: not window.bugzilla_loading)
                card_counts.append(len(window.bugzilla_page.snapshot))
        self.assertEqual(card_counts, [1, 1, 0, 0, 1])
        self.assertEqual(fetch.call_count, 5)
        for request in fetch.call_args_list:
            self.assertEqual(request.args, (url, '42'))
            self.assertEqual(request.kwargs, {'login': 'redmine-user@example.test', 'password': 'пример-пароля'})
        self.assertEqual(password_modes, [[QLineEdit.Password], [], [], [], [QLineEdit.Password]])
        self.assertEqual(previews, [(True, raw), (True, raw), (True, unmatched), (True, raw)])
        self.assertEqual(target.read_bytes(), raw.encode('utf-8'))
        self.assertNotIn('пример-пароля'.encode(), self.store.db.read_bytes())
        self.assertIn('Событие'.encode(), self.store.db.read_bytes())
        self.assertEqual(window.bugzilla_page.snapshot, ({'id': 42, 'summary': 'Задача',
                                                        'cf_event_1': 'Событие', 'cf_cr_num': 'КР-1',
                                                        'assigned_to': 'ANNA@example.test'},))
        column = self.store.columns(board)[0]['name']
        self.store.link_redmine_issue(board, 27001, 'ТИ со ссылкой', column, column,
                                      tracker_name='ТИ-1', issue_references={
                                          'bugs': ['https://bugs.example.test:8443/show_bug.cgi?id=142#c9; BZ #00042']})
        bulk = {'42': window.bugzilla_page.snapshot[0], '4': {
            'id': 4, 'summary': 'Свободный баг', 'cf_event_1': 'Проверить', 'cf_cr_num': 'ТИ-2',
        }}
        future = date.today() + timedelta(days=2)
        expected_deadline = f'Срок по багам: {future:%d.%m.%Y}'

        def linked_facts(*args, ti_references, **kwargs):
            ti_references['142'] = 'ТИ-9'
            return {'142': future.isoformat()}

        with patch('kanban.bugzilla.search_board_bugs', return_value=bulk) as search, \
             patch('kanban.bugzilla.read_linked_deadlines', side_effect=linked_facts) as deadlines, \
             patch.object(QDialog, 'exec_') as prompt:
            window.bugzilla_page.refresh_button.click()
            wait_for(lambda: not window.bugzilla_loading)
            prompt.assert_not_called()
        search.assert_called_once_with(url, 'Разработка', 'Версия 1', roster,
                                       login='redmine-user@example.test', password='пример-пароля', summary={},
                                       deadline_zone=deadline_zone, linked_details={'42': None, '142': None},
                                       progress=ANY)
        deadlines.assert_called_once_with(url, {'42', '142'}, login='redmine-user@example.test', password='пример-пароля',
                                          deadline_zone=deadline_zone, ti_references={'142': 'ТИ-9'})
        window.refresh()
        wait_for(lambda: '42' in window.bugzilla_page.linked)

        def column_labels(name):
            column = next(column for column in window.bugzilla_page.columns if column.accessibleName() == name)
            return '\n'.join(column.item(i).data(Qt.AccessibleTextRole) for i in range(column.count())).splitlines()

        self.assertEqual(column_labels('Не привязаны'), ['4', 'Свободный баг', 'ТИ-2', 'Проверить'])
        self.assertEqual(column_labels('Привязаны'), ['42', 'Задача', 'КР-1', 'Событие'])
        self.store.link_redmine_issue(board, 27002, 'ТИ с другим багом', column, column,
                                      issue_references={'bugs': ['4']})
        window.refresh()
        wait_for(lambda: '4' in window.bugzilla_page.linked)
        self.assertIn('4', column_labels('Привязаны'))
        window.project_sections.setCurrentIndex(0)
        wait_for(lambda: not window.loading and window.last_snapshot[0] == 'board')
        items = [cards.item(i) for cards in window.card_lists for i in range(cards.count())]
        self.assertEqual({item.data(Qt.UserRole)['redmine_id']: item.data(Qt.UserRole)['linked_bugs']
                          for item in items}, {27001: ['42'], 27002: ['4']})
        linked_ti = next(item for item in items if item.data(Qt.UserRole)['redmine_id'] == 27001)
        task = linked_ti.data(Qt.UserRole)
        self.assertEqual(task['issue_references']['bugs'], ['142', '42'])
        self.assertIn(expected_deadline, linked_ti.toolTip())
        self.assertEqual(linked_ti.data(Qt.UserRole)['bug_deadline_tone'], 'green')
        self.assertEqual(linked_ti.data(Qt.UserRole)['mismatched_bugs'], {'142': 'ТИ-9'})
        column_cards = linked_ti.listWidget()
        option = column_cards.viewOptions()
        option.rect = column_cards.visualItemRect(linked_ti)
        span = (option.rect.width() - 28 - CHIP_GAP * (BUG_CHIPS_PER_ROW - 1)) // BUG_CHIPS_PER_ROW
        delegate = column_cards.itemDelegate()
        for index, number in enumerate(('142', '42')):
            x = option.rect.left() + 16 + index * (span + CHIP_GAP)
            self.assertTrue(any(delegate.linked_fact(task, option, QPoint(x, y)) == ('bug', number)
                                for y in range(option.rect.top(), option.rect.bottom(), 4)))
        self.assertTrue(column_cards.bug_alert_timer.isActive())
        phase = column_cards.bug_alert_phase
        wait_for(lambda: column_cards.bug_alert_phase != phase)
        opened = []

        def inspect_ti(dialog):
            dialog.show()
            badge = next(label for label in dialog.findChildren(QLabel, 'FactChip') if label.text() == expected_deadline)
            self.assertEqual(badge.property('tone'), 'green')
            link = next(button for button in dialog.findChildren(QPushButton) if button.text() == '#142')
            self.assertIn('ТИ-9', link.toolTip())
            self.assertTrue(link.property('bugAlert'))
            wait_for(lambda: not link.property('bugAlert'))
            opened.append(True)
            return QDialog.Accepted

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=inspect_ti):
            window.show_redmine_task(linked_ti.data(Qt.UserRole))
            wait_for(lambda: bool(opened))
        window.select_tree_board(window.board_items[other], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == other)
        window.project_sections.setCurrentWidget(window.bugzilla_page)
        self.assertEqual(window.bugzilla_page.snapshot, ())
        self.assertTrue(window.bugzilla_page.refresh_button.isEnabled())
        self.assertIs(window.bugzilla_page.refresh_button.parentWidget(), window.board_sync_actions)
        self.assertEqual(set(window.bugzilla_page.findChildren(QPushButton)),
                         set(window.bugzilla_page.views.view_controls))
        self.assertFalse(window.bugzilla_cache_path(board).exists())
        window.close()

        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'colleague')):
            reopened = MainWindow(None, installation_base=base)
            self.windows.append(reopened)
            reopened.show()
            wait_for(lambda: not reopened.loading and board in reopened.board_items)
        reopened.select_tree_board(reopened.board_items[board], 0)
        wait_for(lambda: not reopened.loading and reopened.project_sections_board == board)
        reopened.project_sections.setCurrentWidget(reopened.bugzilla_page)
        wait_for(lambda: reopened.bugzilla_page.snapshot == tuple(bulk.values()))
        self.assertIsNone(reopened.bugzilla_session)

        updated = {'42': dict(bulk['42'], summary='Обновлённый заголовок')}
        with patch.object(reopened, 'prompt_bugzilla_export', return_value=(None, 'пример-пароля', False)) as prompt, \
             patch('kanban.bugzilla.search_board_bugs', return_value=updated) as refresh, \
             patch('kanban.bugzilla.read_linked_deadlines', return_value={}):
            reopened.bugzilla_page.refresh_button.click()
            wait_for(lambda: not reopened.bugzilla_loading)
        prompt.assert_called_once_with('colleague@example.test', None, 'bulk')
        refresh.assert_called_once_with(url, 'Разработка', 'Версия 1', roster,
                                        login='colleague@example.test', password='пример-пароля', summary={},
                                        deadline_zone=deadline_zone, linked_details={'4': None, '42': None, '142': None},
                                        progress=ANY)
        self.assertEqual(reopened.bugzilla_page.snapshot, tuple(updated.values()))
        self.assertEqual(reopened.bugzilla_page.mine.topLevelItemCount(), 0)
        from PyQt5.QtGui import QDesktopServices
        bug = dict(updated['42'], assigned_to='anna@example.test', status='Открыто', cf_time_limit='2027-01-03')
        edited = {'cf_event_1': 'Выпуск ТИ', 'cf_time_limit': '2026-12-31',
                  'cf_cr_num': 'ТИ-123', 'assigned_to': 'COLLEAGUE@example.test'}
        without_deadline = {field: value for field, value in edited.items() if field != 'cf_time_limit'}
        from kanban.bugzilla import BugzillaFieldPermissionError
        choices = (['Событие', 'Выпуск ТИ'], {'COLLEAGUE@example.test': 'Борис Петров'}, [])

        def edit(dialog):
            wait_for(lambda: not dialog.pending)
            self.assertEqual(dialog.deadline.text(), '2027-01-03')
            self.assertFalse(dialog.save_button.isEnabled())
            self.assertFalse(dialog.comment_section.isHidden())
            self.assertFalse(dialog.send_button.isEnabled())
            wait_for(dialog.read_comments_button.isEnabled)
            self.assertIn('Не удалось загрузить комментарии', dialog.discussion_state.text())
            dialog.read_comments_button.click()
            wait_for(lambda: dialog.comments_loaded and dialog.read_comments_button.isHidden())
            self.assertIn('Описание из Bugzilla', dialog.description.text())
            self.assertNotIn('Первая запись', dialog.comment_history.toPlainText())
            dialog.older_comments.click()
            self.assertIn('Первая запись', dialog.comment_history.toPlainText())
            dialog.action.setCurrentIndex(dialog.action.findData('Выпуск ТИ'))
            dialog.deadline.set_value('2026-12-31')
            dialog.ti.setText('ТИ-123')
            dialog.assignee.setCurrentIndex(dialog.assignee.findData('COLLEAGUE@example.test'))
            next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Открыть в Bugzilla').click()
            draft = '  Описание исправления  '
            dialog.comment.setPlainText(draft)
            dialog.save_button.click()
            wait_for(lambda: not dialog.undo_deadline_button.isHidden())
            self.assertEqual(dialog.changes(), edited)
            dialog.undo_deadline_button.click()
            self.assertEqual(dialog.changes(), without_deadline)
            self.assertTrue(dialog.undo_deadline_button.isHidden())
            dialog.save_button.click()
            wait_for(lambda: not dialog.pending)
            self.assertEqual(dialog.comment.toPlainText(), draft)
            self.assertFalse(dialog.save_button.isEnabled())
            dialog.send_button.click()
            wait_for(lambda: not dialog.pending and 'Текст сохранён' in dialog.comment_status.text())
            self.assertEqual(dialog.comment.toPlainText(), draft)
            dialog.send_button.click()
            wait_for(lambda: dialog.comment_status.text() == 'Комментарий отправлен.')
            self.assertEqual(dialog.comment.toPlainText(), '')
            self.assertEqual(dialog.result(), QDialog.Rejected)
            dialog.accept()
            return dialog.result()

        card_list = next(cards for cards in reopened.bugzilla_page.columns if cards.count())
        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=edit), \
             patch.object(QDesktopServices, 'openUrl', return_value=True) as open_url, \
             patch('kanban.bugzilla.read_bug_details', side_effect=[
                 bug, bug, bug,
                 dict(bug, **without_deadline, assigned_to_detail={'real_name': 'Борис Петров'})]), \
             patch('kanban.bugzilla.bug_edit_choices', return_value=choices), \
             patch('kanban.bugzilla.read_bug_comments', side_effect=[OSError('Таймаут'), [
                 {'id': 2, 'count': 0, 'text': 'Описание из Bugzilla'},
                 {'id': 3, 'count': 1, 'text': 'Первая запись'},
                 {'id': 4, 'count': 2, 'text': 'Повторное испытание'},
                 {'id': 5, 'count': 3, 'text': 'Исправление'},
                 {'id': 6, 'count': 4, 'text': 'Проверка'}]]), \
             patch('kanban.bugzilla.add_bug_comment', side_effect=[OSError('Таймаут'), 7]) as send, \
             patch('kanban.bugzilla.update_bug_fields', side_effect=[BugzillaFieldPermissionError('Код Bugzilla 115.'), {}]) as save:
            card_list.itemClicked.emit(card_list.item(0))
            self.assertEqual(open_url.call_args.args[0].toString(), url + '/show_bug.cgi?id=42')
        self.assertEqual([entry.args[2] for entry in save.call_args_list], [edited, without_deadline])
        save.assert_called_with(url, '42', without_deadline, login='colleague@example.test', password='пример-пароля')
        shared = self.store.bugzilla_board_snapshot(board)['cards']['42']
        self.assertEqual((shared['cf_event_1'], shared['cf_cr_num']), ('Выпуск ТИ', 'ТИ-123'))
        group = reopened.bugzilla_page.mine.topLevelItem(0)
        self.assertEqual(group.text(0), 'Выпуск ТИ')
        mine = group.child(0)
        data = mine.data(0, Qt.UserRole)
        self.assertEqual((data[0], *data[2:]), ('42', True, 'БП', '2027-01-03'))
        self.assertIn('Борис Петров', mine.toolTip(0))
        self.assertFalse(reopened.bugzilla_page.columns[1].count())
        self.assertEqual(send.call_count, 2)
        send.assert_called_with(url, '42', 'Описание исправления',
                                login='colleague@example.test', password='пример-пароля')
        with patch.object(reopened, 'open_bugzilla_card') as open_card:
            reopened.comment_bugzilla_bug('42')
        open_card.assert_called_once_with('42', focus_comment=True)

        self.store.set_role(reopened.store.profile()['id'], 'employee')
        reopened.refresh()
        wait_for(lambda: not reopened.loading and not reopened.permissions['edit_external'])

        def edit_as_employee(dialog):
            wait_for(lambda: not dialog.pending)
            self.assertTrue(dialog.can_comment)
            dialog.comment.setPlainText('Комментарий сотрудника')
            dialog.send_button.click()
            wait_for(lambda: dialog.comment_status.text() == 'Комментарий отправлен.')
            self.assertTrue(dialog.ti.isEnabled())
            dialog.ti.setText('ТИ-124')
            dialog.save_button.click()
            wait_for(lambda: not dialog.pending)
            self.assertIn('сохранён', dialog.status.text())
            return dialog.result()

        employee_bug = dict(bug, **edited)
        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=edit_as_employee), \
             patch('kanban.bugzilla.read_bug_details', side_effect=[
                 employee_bug, employee_bug, dict(employee_bug, cf_cr_num='ТИ-124')]), \
             patch('kanban.bugzilla.bug_edit_choices', return_value=choices), \
             patch('kanban.bugzilla.add_bug_comment', return_value=8) as send, \
             patch('kanban.bugzilla.update_bug_fields', return_value={}) as save:
            reopened.open_bugzilla_card('42')
        send.assert_called_once_with(url, '42', 'Комментарий сотрудника',
                                     login='colleague@example.test', password='пример-пароля')
        save.assert_called_once_with(url, '42', {'cf_cr_num': 'ТИ-124'},
                                     login='colleague@example.test', password='пример-пароля')
        self.assertEqual(self.store.bugzilla_board_snapshot(board)['cards']['42']['cf_cr_num'], 'ТИ-124')

    def test_remembered_integration_passwords_survive_restart_and_can_be_forgotten(self):
        from PyQt5.QtWidgets import QCheckBox
        from kanban.credentials import PasswordStore
        from kanban.redmine import RedmineAuthError

        redmine_url, bugzilla_url = 'https://redmine.test', 'https://bugs.test'
        self.store.set_redmine_settings(redmine_url, {})
        self.store.set_connection_settings(bugzilla_config={'url': bugzilla_url, 'domain': 'work.test'})
        folder = Path(self.tmp.name) / 'local-credentials'

        def create_window():
            vault = PasswordStore()
            vault.folder = folder
            with patch('kanban.ui.Store', return_value=self.store), patch('kanban.ui.PasswordStore', return_value=vault):
                window = MainWindow(str(self.store.folder))
                self.windows.append(window)
                window.show()
                wait_for(lambda: not window.jobs and window.redmine_url == redmine_url
                         and window.bugzilla_config['url'] == bugzilla_url)
            return window

        def sign_in(dialog):
            fields = dialog.findChildren(QLineEdit)
            remember = dialog.findChild(QCheckBox)
            self.assertFalse(remember.isChecked())
            remember.setChecked(True)
            if dialog.windowTitle() == 'Вход в Redmine':
                fields[0].setText('custom-login')
                fields[1].setText('пароль redmine')
            else:
                fields[0].setText('42')
                fields[1].setText('пароль bugzilla')
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
            return dialog.result()

        with patch('kanban.credentials.dpapi', side_effect=lambda data, **kwargs: bytes(value ^ 193 for value in data)):
            first = create_window()
            with patch.object(QDialog, 'exec_', new=sign_in), patch('kanban.redmine.connect') as connect:
                first.redmine_operation(lambda *args: [], 'Готово')
                wait_for(lambda: not first.mutating and first.redmine_client is not None)
                connect.assert_called_once_with(redmine_url, 'custom-login', 'пароль redmine')
            with patch.object(QDialog, 'exec_', new=sign_in), patch('kanban.bugzilla.read_bug', return_value='{}') as read, \
                 patch.object(first, 'show_bugzilla_json'):
                first.export_bugzilla_bug()
                wait_for(lambda: not first.bugzilla_loading and first.bugzilla_session is not None)
                read.assert_called_once_with(bugzilla_url, '42', login='custom-login@work.test', password='пароль bugzilla')
            wait_for(lambda: not first.jobs)
            self.assertTrue(first.close())

            reopened = create_window()
            with patch.object(QDialog, 'exec_') as prompt, patch('kanban.redmine.connect', side_effect=RedmineAuthError('Вход отклонён')) as connect:
                reopened.redmine_operation(lambda *args: [], 'Готово')
                wait_for(lambda: not reopened.mutating)
                prompt.assert_not_called()
                connect.assert_called_once_with(redmine_url, 'custom-login', 'пароль redmine')
            self.assertIsNone(reopened.saved_passwords.load('redmine', redmine_url))
            self.assertEqual(reopened.bugzilla_password((bugzilla_url, 'custom-login@work.test')), 'пароль bugzilla')

            def forget(dialog):
                next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Забыть пароль Bugzilla').click()
                return QDialog.Rejected

            with patch.object(QDialog, 'exec_', new=forget):
                reopened.profile_button.click()
            self.assertIsNone(reopened.saved_passwords.load('bugzilla', bugzilla_url))
            self.assertEqual(reopened.bugzilla_login_for(reopened.bugzilla_config), 'tester@work.test')

    def test_bugzilla_deadline_calendar_opens_without_deadline_in_response(self):
        from kanban.bugzilla_page import BugEditDialog

        saved = []
        for editable in (True, False):
            dialog = BugEditDialog('42', lambda: None, lambda form: saved.append(form.changes()),
                                   lambda _: None, None)
            self.windows.append(dialog)
            dialog.load({'id': 42, 'summary': 'Баг без срока в ответе', 'deadline': '2027-01-01'}, ([], {}, []), editable)
            dialog.show()
            editor = dialog.deadline.editor
            self.assertEqual(editor.isEnabled(), editable)
            self.assertEqual(dialog.deadline.text(), '')
            if not editable:
                continue
            self.assertFalse(dialog.save_button.isEnabled())
            QTest.mouseClick(editor, Qt.LeftButton, pos=editor.rect().center())
            wait_for(editor.calendarWidget().isVisible)
            QTest.keyClick(editor.calendarWidget(), Qt.Key_Escape)
            dialog.deadline.set_value('2026-12-31')
            dialog.save_button.click()
        self.assertEqual(saved, [{'cf_time_limit': '2026-12-31'}])
        empty = BugEditDialog('42', lambda: None, lambda _: None, lambda _: None, None)
        self.windows.append(empty)
        empty.load({'id': 42, 'cf_time_limit': ''}, ([], {}, []), True, cached_deadline='2026-12-31')
        self.assertEqual(empty.deadline.text(), '')
        self.assertEqual(empty.status.text(), '')

    def test_bugzilla_discussion_shows_metadata_and_navigates_long_comments(self):
        from kanban.bugzilla_page import BugEditDialog

        sent = []
        dialog = BugEditDialog('42', lambda: None, lambda _: None, lambda form: sent.append(form.comment.toPlainText()),
                               None, comment_login='anna@example.test')
        self.windows.append(dialog)
        dialog.resize(490, 660)
        dialog.load({'id': 42, 'summary': 'Сбой при открытии базы'}, ([], {}, []), False, can_comment=True)
        dialog.show()
        long_line = 'A' * 300
        entries = [
            {'id': index, 'count': index, 'creator': 'anna@example.test' if index == 4 else 'Борис',
             'time': '2026-11-30T09:30:00Z',
             'text': ('Текст {}\n    <log>\n'.format(index) + long_line + '\n') * 5}
            for index in range(1, 5)
        ]
        dialog.show_comment_history([{'id': 0, 'count': '0', 'text': 'Исходное описание бага'}, *entries])
        APP.processEvents()
        timeline = dialog.comment_history
        bar = timeline.verticalScrollBar()
        self.assertEqual(dialog.comment_count.text(), '4')
        self.assertEqual(dialog.description.text(), 'Исходное описание бага')
        self.assertFalse(dialog.description.isVisible())
        dialog.description_toggle.click()
        self.assertTrue(dialog.description.isVisible())
        dialog.description_toggle.click()
        self.assertIn('Вы', timeline.toPlainText())
        self.assertIn('30.11.2026 в 09:30', timeline.toPlainText())
        self.assertIn('    <log>', timeline.toPlainText())
        self.assertNotIn('Текст 1', timeline.toPlainText())
        self.assertEqual(timeline.horizontalScrollBar().maximum(), 0)
        self.assertGreater(bar.maximum(), 0)
        dialog.older_comments.click()
        self.assertIn('Текст 1', timeline.toPlainText())
        self.assertEqual(bar.value(), bar.minimum())
        dialog.show_comment_history([dict(entries[0], id='1')])
        self.assertEqual(dialog.comment_count.text(), '4')
        self.assertEqual(bar.value(), bar.minimum())
        dialog.older_comments.click()
        self.assertEqual(bar.value(), bar.maximum())
        dialog.comment.setFocus()
        QTest.keyClicks(dialog.comment, 'check')
        QTest.keyClick(dialog.comment, Qt.Key_Return)
        self.assertEqual(dialog.comment.toPlainText(), 'check\n')
        self.assertFalse(sent)
        QTest.keyClick(dialog.comment, Qt.Key_Return, Qt.ControlModifier)
        self.assertEqual(sent, ['check\n'])

    def test_bugzilla_detail_loading_overlay_covers_initial_load_comments_and_retry(self):
        from threading import Event

        board = self.store.board_action('Разработка / Версия')
        config = {'url': 'https://bugs.test', 'domain': 'example.test'}
        self.store.set_connection_settings(bugzilla_config=config)
        bug = {'id': 42, 'summary': 'Пример бага', 'status': 'NEW'}
        self.store.save_bugzilla_cards(board, config, {'42': bug})
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board)
        window.bugzilla_session = config['url'], 'tester@example.test', 'sample'
        release_bug, release_comments, comments_requested = Event(), Event(), Event()
        attempts = []

        def read_bug(*args, **kwargs):
            release_bug.wait(5)
            return bug

        def read_comments(*args, **kwargs):
            attempts.append(True)
            if len(attempts) == 1:
                comments_requested.set()
                release_comments.wait(5)
                raise TimeoutError('Таймаут')
            return [{'id': 1, 'count': 1, 'text': 'Загруженное обсуждение'}]

        def inspect(dialog):
            dialog.show()
            try:
                overlay = dialog.loading_overlay
                self.assertIs(overlay.parentWidget(), dialog)
                self.assertTrue(overlay.isVisible())
                self.assertIn('Загрузка бага #42', overlay.accessibleName())
                dialog.resize(780, 600)
                APP.processEvents()
                self.assertEqual(overlay.geometry(), dialog.rect())
                self.assertFalse(window.loading_overlay.isVisible())
                release_bug.set()
                wait_for(comments_requested.is_set)
                self.assertTrue(overlay.isVisible())
                self.assertTrue(overlay.timer.isActive())
                self.assertIn('Загрузка комментариев', overlay.accessibleName())
                QTest.keyClick(dialog, Qt.Key_Escape)
                self.assertTrue(dialog.isVisible())
                release_comments.set()
                wait_for(lambda: dialog.read_comments_button.isVisible() and not overlay.isVisible())
                self.assertFalse(overlay.timer.isActive())
                dialog.read_comments_button.click()
                self.assertTrue(overlay.isVisible())
                wait_for(lambda: 'Загруженное обсуждение' in dialog.comment_history.toPlainText())
                self.assertFalse(overlay.isVisible())
            finally:
                release_bug.set()
                release_comments.set()
            return QDialog.Accepted

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=inspect), \
             patch('kanban.bugzilla.read_bug_details', side_effect=read_bug), \
             patch('kanban.bugzilla.bug_edit_choices', return_value=([], {}, [])), \
             patch('kanban.bugzilla.read_bug_comments', side_effect=read_comments):
            window.open_bugzilla_card('42')
        self.assertEqual(len(attempts), 2)

    def test_bugzilla_custom_deadline_updates_and_clears_the_shared_card(self):
        board = self.store.board_action('Разработка / Версия')
        config = {'url': 'https://bugs.test', 'domain': 'example.test'}
        self.store.set_connection_settings(bugzilla_config=config)
        live = {'id': 42, 'summary': 'Баг', 'cf_time_limit': '2026-12-01T15:00:00Z', 'deadline': '2027-01-01'}
        self.store.save_bugzilla_cards(board, config, {'42': live})
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board)
        window.bugzilla_session = config['url'], 'tester@example.test', 'sample'
        checked = [('2026-12-01', '2026-12-30'), ('2026-12-30', '')]
        updates = []
        def read(*_args, **_kwargs):
            result = dict(live)
            if len(updates) < 2:
                result.pop('cf_time_limit')
            return result

        def update(_parts, method, params, *_args):
            self.assertEqual(method, 'Bug.update')
            self.assertEqual(set(params), {'ids', 'cf_time_limit'})
            value = live['cf_time_limit'] = params['cf_time_limit']
            updates.append(value)
            return {'bugs': [{'id': 42, 'changes': {'cf_time_limit': {'added': value}}}]}

        def edit(dialog):
            wait_for(lambda: not dialog.pending)
            old, new = checked[len(updates)]
            self.assertEqual(dialog.deadline.text(), old)
            self.assertIn('Последний срок', dialog.deadline.toolTip())
            self.assertNotIn('Текущий срок недоступен', dialog.status.text())
            dialog.deadline.set_value(new)
            dialog.save_button.click()
            wait_for(lambda: not dialog.pending)
            self.assertEqual(dialog.result(), QDialog.Accepted)
            cached = self.store.bugzilla_board_snapshot(board)['cards']['42']
            self.assertEqual(cached.get('cf_time_limit', ''), new)
            return dialog.result()

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=edit), \
             patch('kanban.bugzilla.read_bug_details', side_effect=read), \
             patch('kanban.bugzilla.bug_edit_choices', return_value=([], {}, [])), \
             patch('kanban.bugzilla.xml_request', side_effect=update):
            for _ in checked:
                window.open_bugzilla_card('42')
        self.assertEqual(updates, ['2026-12-30', ''])

    def test_ti_card_changes_status_using_the_board_columns(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        url = 'http://redmine.example.test/redmine/'
        self.store.set_redmine_settings(url, {'Утверждено': 'ТИ открыто'})
        names = ['Проект ТИ', 'ТИ открыто', 'Нет перехода']
        board = self.store.board_action('Разработка / ТИ', column_names=names)
        other = self.store.board_action('Другой проект / ТИ', column_names=['Проект ТИ', 'Другая колонка'])
        self.store.link_redmine_issue(board, 42, 'Карточка ТИ', names[0], names[0],
                                      approvals=[{'department': 'ЦЗ', 'status': 'Нет'}, {'department': '55', 'status': 'Нет'}],
                                      issue_references={'check_sheet': 'Да', 'summary': {'created_at': '2026-11-01'}})
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.board_id == board and bool(window.card_lists))
        client = window.redmine_client = Mock()
        approved = {'id': 2, 'name': 'Утверждено'}
        cz = {'id': 17, 'name': 'ТИ согласовано с отд.ЦЗ', 'value': 'Нет'}
        issue = {'status': {'id': 1, 'name': names[0]}, 'allowed_statuses': [approved], 'custom_fields': [cz]}
        client.issue.get.return_value = SimpleNamespace(raw=lambda: issue)

        def update(issue_id, **fields):
            if 'custom_fields' in fields:
                cz['value'] = fields['custom_fields'][0]['value']
            else:
                issue.update(status=approved, updated_on='2026-11-30T10:00:00Z')
            return True

        client.issue.update.side_effect = update
        opened = []

        def inspect(dialog):
            dialog.show()
            window.select_tree_board(window.board_items[other], 0)
            wait_for(lambda: window.project_sections_board == other and not window.loading)
            combo = next(widget for widget in dialog.findChildren(QComboBox)
                         if widget.accessibleName() == 'Статус задачи ТИ')
            self.assertEqual(combo.parentWidget().objectName(), 'TiIdentity')
            source = next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Redmine')
            with patch('kanban.ui.QDesktopServices.openUrl', return_value=True) as open_url:
                source.click()
                open_url.assert_called_once()
                self.assertEqual(open_url.call_args.args[0].toString(), url + 'issues/42')
            save = next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Сохранить статус')
            coding = next(button for button in dialog.findChildren(QPushButton) if button.text() == 'В кодирование')
            self.assertEqual([combo.itemText(i) for i in range(combo.count())], names)
            self.assertEqual(combo.currentText(), names[0])
            self.assertFalse(save.isEnabled())
            self.assertFalse(coding.isEnabled())
            combo.setCurrentIndex(2)
            save.click()
            wait_for(lambda: combo.isEnabled() and combo.currentIndex() == 0)
            client.issue.update.assert_not_called()
            self.assertTrue(any('не разрешает переход' in label.text() for label in dialog.findChildren(QLabel)))
            approve = next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Согласовать')
            self.assertIs(approve.parentWidget(), combo.parentWidget())
            approve.click()
            wait_for(lambda: approve.isEnabled() and not window.loading)
            client.issue.update.assert_called_once_with(42, custom_fields=[{'id': 17, 'value': 'Да'}])
            self.assertTrue(any(label.accessibleName() == 'ЦЗ · Да' and label.property('tone') == 'green'
                                for label in dialog.findChildren(QLabel, 'FactChip')))
            self.assertEqual(combo.currentText(), names[0])
            client.issue.update.reset_mock()
            combo.setCurrentIndex(1)
            save.click()
            wait_for(lambda: combo.isEnabled() and not save.isEnabled())
            self.assertEqual(combo.toolTip(), 'Утверждено')
            self.assertTrue(coding.isEnabled())
            with patch.object(window, 'send_ti_to_coding', return_value=False) as send:
                coding.click()
                self.assertEqual(send.call_args.args[2], 'ТИ открыто')
            opened.append(True)
            dialog.hide()
            return QDialog.Accepted

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=inspect):
            window.open_task(window.card_lists[0].item(0).data(Qt.UserRole))
            wait_for(lambda: opened and not window.loading and not window.mutating)
        client.issue.update.assert_called_once_with(42, status_id=2)
        self.assertEqual(window.board_id, other)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: window.project_sections_board == board and not window.loading)
        self.assertEqual(window.card_lists[1].item(0).data(Qt.UserRole)['redmine_id'], 42)
        saved = self.store.redmine_tasks(board)[0]
        self.assertEqual(saved['status'], 'Утверждено')
        self.assertEqual(saved['approvals'], [{'department': 'ЦЗ', 'status': 'Да'}, {'department': '55', 'status': 'Нет'}])
        self.assertEqual(saved['issue_references']['check_sheet'], 'Да')
        self.assertEqual(saved['issue_references']['summary']['updated_at'], '2026-11-30T10:00:00Z')

    def test_manager_previews_and_creates_kris_parent(self):
        from importlib.util import find_spec
        from types import SimpleNamespace
        from unittest.mock import Mock, call
        from PyQt5.QtWidgets import QLabel
        from kanban.kris_queue import KrisQueue

        if not find_spec('redminelib'):
            self.skipTest('python-redmine is optional')
        board = self.store.board_action('Разработка / ТИ', column_names=['Проект ТИ'])
        self.grant_all(board)
        self.store.set_redmine_settings('https://redmine.example.test', {})
        self.store.link_redmine_issue(board, 42, 'Новая ТИ', 'Проект ТИ', 'Проект ТИ')
        manager = Store(self.store.folder, 'colleague')
        self.store.set_role(manager.profile()['id'], 'manager')
        queue = KrisQueue(manager)
        KrisQueue(self.store).configure(manager.profile()['id'], [])
        designer = Store(self.store.folder, 'designer')
        self.store.save_user('designer', 'Документов Иван', designer.profile()['id'])

        def open_workspace(store):
            with patch('kanban.ui.Store', return_value=store):
                window = MainWindow(str(self.store.folder))
                self.windows.append(window)
                window.show()
                wait_for(lambda: not window.loading and board in window.board_items)
            window.select_tree_board(window.board_items[board], 0)
            wait_for(lambda: not window.loading and window.project_sections_board == board)
            return window

        window = open_workspace(manager)
        client = window.redmine_client = Mock()
        set_kris_members(client, ['Документов Иван', 'test-doc', 'developer', 'reviewer', 'database',
                                  'sok-owner', 'another', 'colleague'])
        records = {}
        client.issue.filter.return_value = []
        client.project.get.return_value.raw.return_value = {'issue_custom_fields': [{'id': 12, 'name': 'Расположение ТИ'}]}
        source = {'subject': 'Корректировка ФПО КС РСО РЕЗ в части настройки',
                  'custom_fields': [{'name': 'Содержание изменения',
                                     'value': '1. Обновить прил. 1.\n2. Заменить приложение для БД ПИВ.\n'
                                              '3. Уточнить приложение для сок.\n4. Обновить БД ПИВ.\n'
                                              '5. Уточнить приложение для СОКЕТ.\n6. Дополнить приложение СОК и БД ПИВ.\n'
                                              '7. Проверить СОК.'}]}
        client.issue.get.side_effect = lambda number, **_: SimpleNamespace(raw=lambda: source if number == 42 else records[number])

        def add_issue(**fields):
            number = 72 + len(records)
            issue = {'id': number, 'subject': fields['subject'], 'project': {'id': fields['project_id']},
                     'status': {'name': 'Новая'}, 'due_date': None, 'assigned_to': None}
            if parent := fields.get('parent_issue_id'):
                issue['parent'] = {'id': parent}
                records[parent]['children'].append(issue)
            else:
                issue['children'] = []
                issue['custom_fields'] = [dict(fields['custom_fields'][0], name='Расположение ТИ')]
            records[number] = issue
            return SimpleNamespace(id=number)

        client.issue.create.side_effect = add_issue
        inspected = []
        previews = []
        base = Path(self.tmp.name)
        config = base / 'kris_assignees.json'
        title = 'Карточка согласования'
        requested = iter([None, title])

        def inspect(dialog):
            if dialog.windowTitle() == 'Анализ ТИ #42':
                table = dialog.findChild(QTableWidget, 'KrisPlanTable')
                self.assertEqual(table.rowCount(), 18)
                text = '\n'.join(label.text() for label in dialog.findChildren(QLabel))
                self.assertIn('Проект TeamSync: Разработка', text)
                self.assertIn('ФПО: КС РСО РЕЗ', text)
                self.assertIn('Пунктов с приложениями: 5', text)
                self.assertIn('Пунктов с БД ПИВ: 3', text)
                self.assertIn('Расчётное количество подзадач КРИС_ТИ: 18', text)
                self.assertIn('2. Заменить приложение для БД ПИВ.', table.item(4, 0).text())
                combos = [table.cellWidget(row, 2) for row in range(table.rowCount())]
                if previews:
                    for start, roles, names in (
                        (0, ['ДОК_Р', 'ДОК_В', 'КОД_Р', 'КОД_В'],
                         ['Документов Иван', 'test-doc', 'developer', 'reviewer']),
                        (4, ['КОД_Р', 'КОД_В'], ['database'] * 2),
                        (6, ['ДОК_Р', 'ДОК_В', 'КОД_Р', 'КОД_В'], ['sok-owner'] * 4),
                    ):
                        self.assertEqual([table.item(start + offset, 1).text() for offset in range(len(roles))],
                                         ['КРИС_' + role for role in roles])
                        self.assertEqual([combo.currentText() for combo in combos[start:start + len(names)]], names)
                    self.assertEqual(combos[0].currentData(Qt.UserRole + 1), ('Документов Иван', '#100'))
                    employee_option = combos[0].findText('another')
                    self.assertGreater(employee_option, 0)
                    combos[0].setCurrentIndex(employee_option)
                    self.assertEqual(combos[12].currentIndex(), employee_option)
                    self.assertFalse(any(combo.property('duplicate') for combo in combos))
                    combos[1].setCurrentIndex(employee_option)
                    self.assertEqual([row for row, combo in enumerate(combos) if combo.property('duplicate')],
                                     [0, 1, 12, 13])
                    combos[13].setCurrentIndex(0)
                    self.assertEqual(combos[1].currentIndex(), 0)
                    self.assertFalse(any(combo.property('duplicate') for combo in combos))
                    combos[7].setCurrentIndex(combos[7].findText('colleague'))
                    self.assertTrue(all(combo.currentText() == 'colleague' for combo in combos[6:10]))
                    self.assertFalse(any(combo.property('duplicate') for combo in combos))
                    combos[16].setCurrentIndex(employee_option)
                    self.assertEqual([row for row, combo in enumerate(combos) if combo.property('duplicate')],
                                     [0, 4, 10, 12, 16])
                    self.assertEqual(combos[5].currentText(), 'database')
                else:
                    self.assertIn('Положите kris_assignees.json рядом с main.pyw.', text)
                    self.assertTrue(all(combo.currentIndex() == 0 for combo in combos))
                client.issue.create.assert_not_called()
                self.assertIsNone(self.store.redmine_tasks(board)[0]['kris_progress'])
                previews.append(True)
                return QDialog.Accepted
            if dialog.windowTitle() in ('Создать КРИС_ТИ', 'Добавить подзадачу'):
                name = dialog.findChild(QLineEdit)
                submit = next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Создать')
                self.assertEqual(name.text(), '')
                self.assertFalse(submit.isEnabled())
                name.setText('А' * 256)
                self.assertFalse(submit.isEnabled())
                value = next(requested)
                if value is None:
                    next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Отмена').click()
                else:
                    name.setText(value)
                    self.assertTrue(submit.isEnabled())
                    submit.click()
                return dialog.result()
            dialog.show()
            tabs = dialog.findChild(QTabWidget, 'TiDetailTabs')
            tabs.setCurrentIndex(1)
            page = tabs.widget(1)
            table = page.findChild(QTableWidget, 'KrisApprovalTable')
            self.assertTrue(table.isHidden())
            create = next(button for button in page.findChildren(QPushButton) if button.text() == 'Создать КРИС_ТИ')
            create.click()
            wait_for(lambda: previews)
            config.write_text('''{"Разработка": {
                "КС РСО": ["a", "b", "c", "d"],
                "КС РСО РЕЗ": ["Документов Иван", "test-doc", "developer", "reviewer"],
                "БД ПИВ": "database", "СОК": "sok-owner"}}''', encoding='utf-8')
            create.click()
            wait_for(lambda: len(previews) == 2)
            manual = next(action for button in dialog.findChildren(QPushButton) if button.menu()
                          for action in button.menu().actions() if action.text() == 'Создать КРИС_ТИ вручную…')
            manual.trigger()
            client.issue.create.assert_not_called()
            manual.trigger()
            wait_for(lambda: any('отправлена выбранному менеджеру' in label.text() for label in dialog.findChildren(QLabel)))
            inspected.append(True)
            return QDialog.Accepted

        task = {'board_id': board, 'redmine_id': 42}
        with patch('kanban.installation.load_redmine_project_id', return_value=49) as project_id, \
                patch('kanban.kris_queue.redmine.connect', return_value=client), \
                patch.object(window, 'redmine_config_base', return_value=base), patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
                patch.object(QDialog, 'exec_', new=inspect):
            window.show_redmine_task(task)
            wait_for(lambda: inspected and not window.loading and not window.mutating)
            client.issue.create.assert_not_called()
            queue.process_one(window.redmine_url, ('rm-manager', 'local'), base)
        self.assertEqual(project_id.call_args_list, [call(base, 'Разработка')] * 3)
        client.issue.create.assert_called_once_with(
            project_id=49, subject=title, custom_fields=[{'id': 12, 'value': '42'}])
        self.assertEqual(self.store.redmine_tasks(board)[0]['kris_progress']['parent_id'], 72)

        employee_store = Store(self.store.folder, 'designer')
        self.store.set_role(employee_store.profile()['id'], 'employee')
        employee = open_workspace(employee_store)

        def inspect_employee(dialog):
            page = dialog.findChild(QTabWidget, 'TiDetailTabs').widget(1)
            self.assertFalse(any(button.text() in ('Создать КРИС_ТИ', 'Добавить подзадачу')
                                 for button in page.findChildren(QPushButton)))
            inspected.append(True)
            return QDialog.Accepted

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=inspect_employee):
            employee.show_redmine_task(task)
            wait_for(lambda: len(inspected) == 2)

    def test_add_kris_subtasks_offers_two_complete_groups_with_redmine_assignees(self):
        import json
        from types import SimpleNamespace
        from unittest.mock import Mock
        from PyQt5.QtWidgets import QInputDialog
        from kanban.kris_queue import KrisQueue

        board = self.store.board_action('Проект / Версия', column_names=['Проект ТИ'])
        self.store.set_redmine_settings('https://redmine.example.test', {})
        manager = Store(self.store.folder, 'colleague')
        employee_id = add_active_user(self.store, 'kris-append', 'Сотрудник КРИС ТИ')
        employee = Store(self.store.folder, 'kris-append')
        self.store.set_board_access(board, [employee_id], self.store.profile()['id'])
        KrisQueue(self.store).configure(manager.profile()['id'], [employee_id])
        groups = [(42, 72, 'Приложение', ['КРИС_ДОК_Р', 'КРИС_ДОК_В', 'КРИС_КОД_Р', 'КРИС_КОД_В']),
                  (43, 73, 'БД ПИВ', ['КРИС_КОД_Р', 'КРИС_КОД_В'])]
        for issue, parent_id, _, _ in groups:
            self.store.link_redmine_issue(board, issue, 'ТИ', 'Проект ТИ', 'Проект ТИ')
            self.store.save_kris_progress(board, issue, 1, {
                'parent_id': parent_id, 'subtasks': [], 'done': 0, 'total': 0})

        with patch('kanban.ui.Store', return_value=employee):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        client = window.redmine_client = Mock()
        client.issue.get.return_value = SimpleNamespace(raw=lambda: {'subject': 'ТИ', 'custom_fields': []})
        set_kris_members(client, ['Исполнитель из Redmine'])
        finished = []

        for issue, parent_id, component, trackers in groups:
            def inspect(dialog):
                if dialog.windowTitle().startswith('Добавить '):
                    table = dialog.findChild(QTableWidget, 'KrisPlanTable')
                    self.assertEqual([table.item(row, 1).text() for row in range(table.rowCount())], trackers)
                    for row in range(table.rowCount()):
                        combo = table.cellWidget(row, 2)
                        self.assertEqual(combo.count(), 2)
                        self.assertEqual(combo.itemText(1), 'Исполнитель из Redmine')
                        combo.setCurrentIndex(1)
                    submit = next(b for b in dialog.findChildren(QPushButton) if b.text() == 'Проверить задачи')
                    submit.click()
                    self.assertEqual(submit.text(), 'Отправить заявку')
                    submit.click()
                    wait_for(lambda: dialog.result() == QDialog.Accepted)
                else:
                    dialog.show()
                    tabs = dialog.findChild(QTabWidget, 'TiDetailTabs')
                    tabs.setCurrentIndex(1)
                    next(b for b in tabs.widget(1).findChildren(QPushButton) if b.text() == 'Добавить подзадачу').click()
                    wait_for(lambda: any('отправлена выбранному менеджеру' in label.text()
                                         for label in dialog.findChildren(QLabel)))
                    finished.append(issue)
                return QDialog.Accepted

            with patch.object(window, 'redmine_project_id', return_value=49), \
                    patch.object(QInputDialog, 'getItem', return_value=(component, True)) as choose, \
                    patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
                    patch.object(QDialog, 'exec_', new=inspect):
                window.show_redmine_task({'board_id': board, 'redmine_id': issue})
                wait_for(lambda: issue in finished and not window.jobs)
            self.assertEqual(choose.call_args.args[3], ['Приложение', 'БД ПИВ'])
            with self.store.connection() as c:
                data = c.execute('SELECT requester_id,plan FROM kris_requests WHERE issue_id=?', (issue,)).fetchone()
            self.assertEqual(data['requester_id'], employee_id)
            plan = json.loads(data['plan'])
            self.assertEqual(plan['append_parent'], parent_id)
            self.assertEqual([row['login'] for row in plan['rows']], ['#100'] * len(trackers))
        client.issue.create.assert_not_called()

    def test_kris_plan_submits_the_selected_employees_and_keeps_choices_on_error(self):
        from PyQt5.QtWidgets import QLabel, QWidget

        selected = []
        result = {'title': 'Корректировка ФПО', 'project': 'Разработка', 'fpo': 'ФПО',
                  'points': [{'component': 'БД ПИВ', 'text': '1. БД ПИВ', 'attachment': False, 'bd_piv': True}],
                  'assignees': {}, 'assignee_notes': [], 'has_content': True,
                  'people': [{'id': 42, 'login': 'petrov', 'display_name': 'Пётр Петров'},
                             {'id': 43, 'login': 'orlova', 'display_name': 'Анна Орлова'}]}

        def load_plan(owner, rows, points, completed):
            tasks = [dict(tracker=row['tracker'], assignee=row['name'], existing_id=None,
                          payload={'subject': 'ТИ-0028 п.1 Код', 'assigned_to_id': 421}) for row in rows]
            completed(dict(project_name='Разработка', version_id=87, version_name='2.0-218',
                           root_id=None, root_subject='ТИ-0028', parent={'assigned_to_id': 21}, tasks=tasks), '')

        def submit_plan(owner, rows, points, reviewed, completed):
            self.assertIsInstance(owner, QDialog)
            self.assertEqual(points, result['points'])
            self.assertEqual(len(reviewed['tasks']), len(rows))
            selected.append(rows)
            completed('Redmine не подтвердил запрос.' if len(selected) == 1 else '')

        def inspect(dialog):
            table = dialog.findChild(QTableWidget, 'KrisPlanTable')
            submit = next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Проверить задачи')
            self.assertFalse(submit.isEnabled())
            combo = table.cellWidget(0, 2)
            combo.setCurrentIndex(combo.findText('Пётр Петров'))
            self.assertFalse(submit.isEnabled())
            verifier = table.cellWidget(1, 2)
            verifier.setCurrentIndex(verifier.findText('Анна Орлова'))
            self.assertTrue(submit.isEnabled())
            submit.click()
            self.assertEqual(submit.text(), 'Подтвердить создание')
            details = dialog.findChild(QPlainTextEdit)
            self.assertTrue(details.isReadOnly())
            self.assertIn('ТИ-0028 п.1 Код', details.toPlainText())
            self.assertIn('Пётр Петров (#421)', details.toPlainText())
            self.assertEqual(selected, [])
            next(button for button in dialog.findChildren(QPushButton) if button.text() == 'К исполнителям').click()
            self.assertEqual(submit.text(), 'Проверить задачи')
            self.assertEqual(selected, [])
            submit.click()
            submit.click()
            self.assertTrue(submit.isEnabled())
            self.assertIn('Redmine не подтвердил запрос.', [label.text() for label in dialog.findChildren(QLabel)])
            submit.click()
            submit.click()
            return dialog.result()

        parent = QWidget()
        with patch.object(QDialog, 'exec_', new=inspect):
            MainWindow.show_kris_creation_preview(None, parent, 85, result, load_plan, submit_plan)
        self.assertEqual(selected[0], selected[1])
        self.assertEqual([(row['tracker'], row['employee_id'], row['login']) for row in selected[1]],
                         [('КРИС_КОД_Р', 42, 'petrov'), ('КРИС_КОД_В', 43, 'orlova')])

    def test_kris_plan_adds_four_tasks_and_removes_selected_work_before_review(self):
        from PyQt5.QtWidgets import QWidget
        from kanban.installation import KRIS_TASK_TYPES

        source = [{'component': 'Приложение', 'text': '1. Приложение', 'attachment': True, 'bd_piv': False},
                  {'component': 'БД ПИВ', 'text': '2. БД ПИВ', 'attachment': False, 'bd_piv': True}]
        result = {'title': 'Корректировка ФПО', 'project': 'Разработка', 'fpo': 'ФПО',
                  'points': source, 'assignees': {}, 'assignee_notes': [], 'has_content': True,
                  'people': [{'id': 42, 'login': 'petrov', 'display_name': 'Пётр Петров'}]}
        submissions = []

        def load_plan(owner, rows, points, completed):
            self.assertEqual(points, source)
            tasks = [dict(tracker=row['tracker'], assignee=row['name'], existing_id=None,
                          payload={'subject': f'п.{row["point"]}', 'assigned_to_id': 421,
                                   'description': row.get('description')}) for row in rows]
            completed(dict(project_name='Разработка', version_id=87, version_name='2.0-218',
                           root_id=72, root_subject='ТИ-0028', tasks=tasks), '')

        def submit(owner, rows, points, reviewed, completed):
            submissions.extend(rows)
            completed('')

        def inspect(dialog):
            table = dialog.findChild(QTableWidget, 'KrisPlanTable')
            buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
            self.assertEqual(table.rowCount(), 6)
            for row in (0, 2, 3):
                table.cellWidget(row, 2).setCurrentIndex(1)
            table.setCurrentCell(5, 1)
            buttons['Убрать весь пункт'].click()
            self.assertEqual(table.rowCount(), 4)
            table.setCurrentCell(1, 1)
            buttons['Убрать подзадачу'].click()
            self.assertEqual(table.rowCount(), 3)
            with patch.object(QInputDialog, 'getText', return_value=('Проверить интеграцию', True)):
                buttons['Добавить пункт…'].click()
            self.assertEqual(table.rowCount(), 7)
            self.assertEqual([table.item(row, 1).text() for row in range(3, 7)], list(KRIS_TASK_TYPES))
            self.assertEqual(table.cellWidget(3, 2).currentData(), 42)
            self.assertFalse(buttons['Проверить задачи'].isEnabled())
            table.cellWidget(4, 2).setCurrentIndex(1)
            confirm = buttons['Проверить задачи']
            self.assertTrue(confirm.isEnabled())
            confirm.click()
            self.assertIn('Проверить интеграцию', dialog.findChild(QPlainTextEdit).toPlainText())
            self.assertEqual(submissions, [])
            confirm.click()
            return dialog.result()

        with patch.object(QDialog, 'exec_', new=inspect):
            MainWindow.show_kris_creation_preview(None, QWidget(), 85, result, load_plan, submit)
        self.assertEqual([(row['point'], row['tracker']) for row in submissions],
                         [(1, tracker) for tracker in (KRIS_TASK_TYPES[0], *KRIS_TASK_TYPES[2:])]
                         + [(3, tracker) for tracker in KRIS_TASK_TYPES])
        self.assertTrue(all(row['description'] == 'Проверить интеграцию' for row in submissions[3:]))

    def test_project_board_context_menu_archives_the_right_clicked_board(self):
        from PyQt5.QtWidgets import QMenu

        board = self.store.board_action('Разработка / Версия', column_names=['Проект ТИ'])
        self.store.link_redmine_issue(board, 42, 'ТИ', 'Проект ТИ', 'Проект ТИ')
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.resize(1100, 700)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        self.assertEqual(window.board_id, self.bid)
        self.assertIn(board, window.manageable_project_boards)

        def menu_opened(menu, _position):
            action, delete = menu.actions()
            self.assertEqual(action.text(), 'Архивировать доску…')
            self.assertEqual(delete.text(), 'Удалить доску…')
            self.assertTrue(action.isEnabled())
            action.trigger()

        tree = window.board_tree
        node = window.board_items[board]
        tree.scrollToItem(node)
        point = tree.visualRect(tree.indexFromItem(node, 0)).center()
        self.assertIs(tree.itemAt(point), node)
        with patch.object(QMenu, 'exec_', new=menu_opened), \
                patch.object(QMessageBox, 'question', side_effect=[QMessageBox.No, QMessageBox.Yes]) as confirm:
            tree.customContextMenuRequested.emit(point)
            self.assertEqual(confirm.call_count, 1)
            self.assertIn(board, window.board_items)
            tree.customContextMenuRequested.emit(point)
            self.assertEqual(confirm.call_count, 2)
            wait_for(lambda: not window.loading and not window.mutating and board not in window.board_items)
        self.assertIn('Разработка / Версия', confirm.call_args.args[2])
        self.assertEqual(window.board_id, self.bid)
        with self.store.connection() as c:
            self.assertEqual(c.execute('SELECT archived FROM boards WHERE id=?', (board,)).fetchone()[0], 1)
            self.assertEqual(c.execute('SELECT issue_id FROM redmine_links WHERE board_id=?', (board,)).fetchone()[0], 42)

    def test_project_board_context_menu_confirms_deletion_of_the_target_board(self):
        from threading import Event
        from PyQt5.QtWidgets import QMenu

        board = self.store.board_action('Разработка / Версия', column_names=['Проект ТИ'])
        self.store.link_redmine_issue(board, 42, 'ТИ', 'Проект ТИ', 'Проект ТИ')
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.resize(1100, 700)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        tree = window.board_tree
        node = window.board_items[board]
        tree.scrollToItem(node)
        point = tree.visualRect(tree.indexFromItem(node, 0)).center()

        def delete(menu, _position):
            action = next(action for action in menu.actions() if action.text() == 'Удалить доску…')
            action.trigger()

        release = Event()
        remove_board = self.store.delete_project_board

        def delayed(*args, **kwargs):
            if not release.wait(5):
                raise TimeoutError('deletion not released')
            return remove_board(*args, **kwargs)

        with patch.object(QMenu, 'exec_', new=delete), \
                patch.object(QMessageBox, 'warning', side_effect=[QMessageBox.No, QMessageBox.Yes]) as confirm, \
                patch.object(self.store, 'delete_project_board', side_effect=[OSError('SMB')]):
            tree.customContextMenuRequested.emit(point)
            self.assertIn(board, window.board_items)
            self.assertFalse(window.loading_overlay.isVisible())
            tree.customContextMenuRequested.emit(point)
            self.assertTrue(window.loading_overlay.isVisible())
            wait_for(lambda: not window.mutating)
            self.assertFalse(window.loading_overlay.isVisible())
            self.assertIn(board, window.board_items)
        with patch.object(self.store, 'delete_project_board', side_effect=delayed):
            window.retry_button.click()
            try:
                self.assertTrue(window.loading_overlay.isVisible())
                self.assertTrue(window.loading_overlay.timer.isActive())
                self.assertEqual(window.loading_overlay.accessibleName(), 'Удаление доски…')
                self.assertFalse(window.settings_button.isEnabled())
            finally:
                release.set()
            wait_for(lambda: not window.loading_overlay.isVisible() and board not in window.board_items)
        self.assertTrue(window.settings_button.isEnabled())
        self.assertIn('Разработка / Версия', confirm.call_args.args[2])
        self.assertEqual(window.board_id, self.bid)
        with self.store.connection() as c:
            self.assertIsNone(c.execute('SELECT id FROM boards WHERE id=?', (board,)).fetchone())
            self.assertIsNone(c.execute('SELECT issue_id FROM redmine_links WHERE board_id=?', (board,)).fetchone())

    def test_deleting_selected_board_with_invalid_settings_restores_previous_board(self):
        board = self.store.board_action('Разработка / Повреждённая доска', column_names=['Проект ТИ'])
        with self.store.connection() as c:
            c.execute('INSERT INTO settings VALUES(?,?)', (f'ti_hidden_details:{board}', '{'))
            label = c.execute('INSERT INTO labels(board_id,name) VALUES(?,?)', (board, 'Старая метка')).lastrowid
            c.execute('INSERT INTO task_labels(task_id,label_id) VALUES(?,?)', (self.result['id'], label))
            c.commit()
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: window.displayed_boards.get(0) == self.bid and board in window.board_items)
        window.timer.stop()
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and 'Не удалось загрузить' in window.board_loading_message.text())
        self.assertIs(window.board_content.currentWidget(), window.board_loading_page)

        with patch.object(QMessageBox, 'warning', return_value=QMessageBox.Yes):
            window.delete_project_board(board, 'Разработка / Повреждённая доска')
        wait_for(lambda: not window.jobs and not window.loading)

        with self.store.connection() as c:
            self.assertIsNone(c.execute('SELECT id FROM boards WHERE id=?', (board,)).fetchone())
        self.assertEqual(window.board_id, self.bid)
        self.assertNotIn(board, window.board_items)
        self.assertIs(window.board_content.currentWidget(), window.pages)
        self.assertEqual(self.store.detail(self.result['id'])['labels'], ['Документы'])

    def test_failed_board_deletion_stops_the_board_loading_indicator(self):
        import sqlite3

        board = self.store.board_action('Разработка / Доска')
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: window.displayed_boards.get(0) == self.bid and board in window.board_items)
        window.timer.stop()
        with patch.object(self.store, 'board_snapshot', side_effect=ValueError('Ошибка в данных доски')):
            window.select_tree_board(window.board_items[board], 0)
            wait_for(lambda: not window.loading and 'Не удалось загрузить' in window.board_loading_message.text())

        with patch.object(QMessageBox, 'warning', return_value=QMessageBox.Yes), \
                patch.object(self.store, 'delete_project_board', side_effect=sqlite3.DatabaseError('Ошибка SQLite')):
            window.delete_project_board(board, 'Разработка / Доска')
            wait_for(lambda: not window.mutating)
        window.refresh()
        self.assertIn('Не удалось удалить доску', window.status.text())
        self.assertIn('Ошибка SQLite', window.status.text())
        self.assertFalse(window.board_loading_sphere.isVisible())
        self.assertTrue(window.retry_button.isEnabled())
        self.assertIn(board, window.board_items)

    def test_project_context_menu_edits_fpo_using_the_projects_redmine_members(self):
        from importlib.util import find_spec
        import json
        from types import SimpleNamespace
        from unittest.mock import Mock
        from PyQt5.QtWidgets import QMenu
        from kanban.kris_assignees_dialog import KrisAssigneesDialog

        if not find_spec('redminelib'):
            self.skipTest('python-redmine is optional')
        base = Path(self.tmp.name)
        path = base / 'kris_assignees.json'
        (base / 'all_project.json').write_text('{"Разработка": 73}', encoding='utf-8')
        before = {'Разработка': {'КС РСО': ['Иван Петров', 'legacy', 'Иван Петров', 'legacy'], 'СОК': 'legacy'},
                  'Другой проект': {'БД ПИВ': 'оставить'}}
        path.write_text(json.dumps(before, ensure_ascii=False), encoding='utf-8')
        board = self.store.board_action('Разработка / Версия')
        self.store.set_redmine_settings('https://redmine.example.test', {})
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
        self.windows.append(window)
        window.show()
        wait_for(lambda: not window.loading and board in window.board_items)
        client = window.redmine_client = Mock()
        client.project_membership.filter.return_value = [
            SimpleNamespace(raw=lambda: {'user': {'id': 42, 'name': 'Петров Иван'}}),
            SimpleNamespace(raw=lambda: {'user': {'id': 43, 'name': 'Анна Орлова'}}),
            SimpleNamespace(raw=lambda: {'group': {'id': 44, 'name': 'Группа'}})]
        finished = []

        def menu_opened(menu, _position):
            action, = menu.actions()
            self.assertEqual(action.text(), 'ФПО')
            action.trigger()

        def edit(dialog):
            table = dialog.table
            rows = {table.item(row, 0).text(): row for row in range(table.rowCount())}
            self.assertEqual(set(rows), {'КС РСО', 'БД ПИВ', 'СОК'})
            self.assertEqual(table.cellWidget(rows['КС РСО'], 1).currentData(), 'Петров Иван (#42)')
            self.assertEqual(table.cellWidget(rows['КС РСО'], 2).currentData(), 'legacy')
            self.assertIsNone(table.cellWidget(rows['БД ПИВ'], 1))
            code, verifier = (table.cellWidget(rows['БД ПИВ'], col) for col in (3, 4))
            code.setCurrentIndex(code.findData('Петров Иван (#42)'))
            verifier.setCurrentIndex(verifier.findData('Анна Орлова (#43)'))
            self.assertEqual(table.columnSpan(rows['СОК'], 1), 4)
            with patch.object(QInputDialog, 'getText', return_value=('ФПО  КС РСО', True)):
                dialog.add_fpo.click()
            self.assertEqual(table.rowCount(), 3)
            with patch.object(QInputDialog, 'getText', return_value=('Навигация', True)):
                dialog.add_fpo.click()
            self.assertEqual(table.rowCount(), 4)
            for column in range(1, 5):
                combo = table.cellWidget(3, column)
                self.assertEqual(combo.count(), 3)
                combo.setCurrentIndex(combo.findData('Анна Орлова (#43)'))
            dialog.save_button.click()
            wait_for(lambda: dialog.result() == QDialog.Accepted)
            finished.append(True)
            return dialog.result()

        node = window.board_items[board].parent()
        point = window.board_tree.visualItemRect(node).center()
        with patch.object(window, 'redmine_config_base', return_value=base), \
                patch.object(QMenu, 'exec_', new=menu_opened), patch.object(KrisAssigneesDialog, 'exec_', new=edit):
            window.board_tree.customContextMenuRequested.emit(point)
            wait_for(lambda: bool(finished))
        client.project_membership.filter.assert_called_once_with(project_id=73)
        stored = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(stored['Другой проект'], before['Другой проект'])
        self.assertEqual(stored['Разработка'], dict(before['Разработка'], **{
            'БД ПИВ': ['Петров Иван (#42)', 'Анна Орлова (#43)'], 'Навигация': ['Анна Орлова (#43)'] * 4}))

    def test_project_kris_creation_loads_a_revision_without_adding_it_to_a_board(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from kanban.kris_queue import KrisQueue

        board = self.store.board_action('Разработка / Доска')
        self.store.set_redmine_settings('https://redmine.example.test', {})
        manager = Store(self.store.folder, 'colleague')
        KrisQueue(self.store).configure(manager.profile()['id'], [])
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        client = window.redmine_client = Mock()
        set_kris_members(client, ['colleague', 'designer', 'another', 'tester', 'Только Redmine'])
        source = {'subject': 'Редакция. Корректировка ФПО КС РСО в части настроек', 'custom_fields': [
            {'name': 'Содержание изменения', 'value': '1. Изменить прил. 1.\n2. Обновить БД ПИВ.'}]}
        client.issue.get.return_value = SimpleNamespace(raw=lambda: source)
        defaults = {'КС РСО': ['colleague', 'designer', 'another', 'tester'], 'БД ПИВ': 'colleague'}
        reviewed = {'project_name': 'Разработка', 'version_id': 87, 'version_name': '2.0-218',
                    'root_id': 72, 'root_subject': 'ТИ-0028р4', 'tasks': []}

        def find_button(dialog, text):
            return next(button for button in dialog.findChildren(QPushButton) if button.text() == text)

        def inspect(dialog):
            dialog.show()
            if dialog.windowTitle() == 'Анализ ТИ #725648':
                table = dialog.findChild(QTableWidget, 'KrisPlanTable')
                self.assertEqual(table.rowCount(), 6)
                self.assertEqual(table.cellWidget(0, 2).currentText(), 'colleague')
                combo = table.cellWidget(4, 2)
                self.assertGreater(combo.findText('Только Redmine'), 0)
                combo.setCurrentIndex(combo.findText('Только Redmine'))
                submit = find_button(dialog, 'Проверить задачи')
                submit.click()
                wait_for(lambda: submit.text() == 'Отправить заявку')
                create.assert_not_called()
                submit.click()
                wait_for(lambda: dialog.result() == QDialog.Accepted)
                return dialog.result()
            self.assertEqual(dialog.windowTitle(), 'Создать КРИС ТИ')
            self.assertEqual(dialog.findChild(QComboBox).currentText(), 'Разработка')
            load = find_button(dialog, 'Загрузить ТИ')
            load.click()
            client.issue.get.assert_not_called()
            dialog.findChild(QLineEdit).setText('#725648')
            load.click()
            wait_for(lambda: any('отправлена' in label.text() for label in dialog.findChildren(QLabel)))
            return QDialog.Accepted

        with patch.object(window, 'redmine_project_id', return_value=49), \
                patch('kanban.installation.load_kris_assignee_project', return_value=defaults), \
                patch('kanban.kris_creation.create_plan', return_value=(72, 6, '')) as create, \
                patch.object(QDialog, 'exec_', new=inspect):
            self.assertFalse(window.create_kris_item.isHidden())
            window.board_tree.itemActivated.emit(window.create_kris_item, 0)
            client.issue.get.assert_called_once_with(725648)
            create.assert_not_called()
        queue = KrisQueue(manager)
        with patch('kanban.kris_queue.redmine.connect') as connect, \
                patch('kanban.installation.load_redmine_project_id', return_value=49), \
                patch('kanban.kris_creation.review_plan', return_value=reviewed) as review, \
                patch('kanban.kris_creation.create_plan', return_value=(72, 6, '')) as create:
            queue.process_one(window.redmine_url, ('rm-manager', 'local'), '.')
        self.assertIs(create.call_args.args[0], connect.return_value)
        client.issue.create.assert_not_called()
        self.assertEqual(review.call_args.args[1:4], (49, '', 725648))
        self.assertEqual(create.call_args.args[1:4], (49, '', 725648))
        self.assertEqual(create.call_args.args[5][4]['login'], '#104')
        self.assertEqual(window.board_id, self.bid)
        self.assertEqual(self.store.redmine_tasks(board), [])

    def test_manager_can_check_an_employee_in_kris_delegation(self):
        from PyQt5.QtWidgets import QListWidget
        from kanban.kris_queue import KrisQueue

        manager = Store(self.store.folder, 'colleague')
        employee = add_active_user(self.store, 'requester', 'Сотрудник')
        KrisQueue(self.store).configure(manager.profile()['id'], [])
        with patch('kanban.ui.Store', return_value=manager):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and window.permissions.get('sync_integrations'))

        def inspect(dialog):
            dialog.show()
            if dialog.windowTitle() == 'Настройки':
                tabs = dialog.findChild(QTabWidget)
                tabs.setCurrentIndex(tabs.count() - 1)
                next(button for button in tabs.currentWidget().findChildren(QPushButton)
                     if button.text() == 'Делегирование создания КРИС ТИ…').click()
                return dialog.result()
            self.assertIsNone(dialog.findChild(QComboBox))
            people = dialog.findChild(QListWidget)
            wait_for(lambda: people.count() == 1)
            self.assertEqual(people.item(0).data(Qt.UserRole), employee)
            people.item(0).setCheckState(Qt.Checked)
            next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Сохранить').click()
            wait_for(lambda: dialog.result() == QDialog.Accepted)
            return dialog.result()

        with patch.object(QDialog, 'exec_', new=inspect):
            window.workspace_menu()
        selected, users = KrisQueue(self.store).settings()
        self.assertEqual(selected, manager.profile()['id'])
        self.assertTrue(next(user for user in users if user['id'] == employee)['allowed'])

    def test_employee_cancels_their_waiting_kris_request_from_history(self):
        from kanban.kris_queue import KrisQueue

        url = 'https://redmine.example.test'
        self.store.board_action('Разработка / Доска')
        self.store.set_redmine_settings(url, {})
        worker = add_active_user(self.store, 'queue-manager', 'Менеджер очереди')
        self.store.set_role(worker, 'manager')
        employee = add_active_user(self.store, 'queue-employee', 'Сотрудник очереди')
        KrisQueue(self.store).configure(worker, [employee])
        employee_store = Store(self.store.folder, 'queue-employee')
        queue = KrisQueue(employee_store)
        rows = [{'point': 1, 'tracker': 'КРИС_КОД_Р', 'component': 'БД ПИВ'}]
        running = queue.enqueue('Разработка', 41, url, rows, [])
        manager_queue = KrisQueue(Store(self.store.folder, 'queue-manager'))
        self.assertEqual(manager_queue.claim(url)['id'], running)
        waiting = queue.enqueue('Разработка', 42, url, rows, [])

        with patch('kanban.ui.Store', return_value=employee_store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: window.store is employee_store and not window.loading)

        def inspect(dialog):
            table = dialog.findChild(QTableWidget)
            cancel = next(b for b in dialog.findChildren(QPushButton) if b.text() == 'Отменить заявку')
            wait_for(lambda: table.rowCount() == 2 and cancel.isEnabled())
            self.assertEqual(table.item(0, 0).text(), f'#{waiting}')
            table.selectRow(1)
            self.assertFalse(cancel.isEnabled())
            table.selectRow(0)
            with patch.object(QMessageBox, 'question', side_effect=[QMessageBox.No, QMessageBox.Yes]):
                cancel.click()
                self.assertEqual(table.item(0, 6).text(), 'Ожидает менеджера')
                cancel.click()
                wait_for(lambda: table.item(0, 6).text() == 'Отменено')
            self.assertFalse(cancel.isEnabled())
            details = dialog.findChild(QPlainTextEdit)
            self.assertIn('Заявка отменена отправителем.', details.toPlainText())
            return QDialog.Accepted

        with patch.object(QDialog, 'exec_', new=inspect):
            window.open_kris_request_history()
        self.assertEqual([(entry['id'], entry['state']) for entry in queue.history(own=True)],
                         [(waiting, 'cancelled'), (running, 'running')])

    def test_employee_sends_kris_plan_to_the_selected_manager_queue(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from kanban.kris_queue import KrisQueue

        self.store.board_action('Разработка / Доска')
        self.store.set_redmine_settings('https://redmine.example.test', {})
        worker = add_active_user(self.store, 'queue-manager', 'Менеджер очереди')
        self.store.set_role(worker, 'manager')
        employee = add_active_user(self.store, 'queue-employee', 'Сотрудник очереди')
        KrisQueue(self.store).configure(worker, [employee])
        employee_store = Store(self.store.folder, 'queue-employee')
        with patch('kanban.ui.Store', return_value=employee_store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and window.kris_projects == ['Разработка'])
        client = window.redmine_client = Mock()
        set_kris_members(client, ['queue-employee'])
        client.issue.get.return_value = SimpleNamespace(raw=lambda: {'subject': 'Редакция к ТИ',
            'custom_fields': [{'name': 'Содержание изменения', 'value': '1. Обновить БД ПИВ.'}]})

        def find_button(dialog, text):
            return next(button for button in dialog.findChildren(QPushButton) if button.text() == text)

        def inspect(dialog):
            dialog.show()
            if dialog.windowTitle() == 'Анализ ТИ #42':
                find_button(dialog, 'Проверить задачи').click()
                find_button(dialog, 'Отправить заявку').click()
                wait_for(lambda: dialog.result() == QDialog.Accepted)
                return dialog.result()
            if dialog.windowTitle() == 'Мои заявки КРИС ТИ':
                table = dialog.findChild(QTableWidget)
                wait_for(lambda: table.rowCount() == 1)
                self.assertEqual(table.item(0, 6).text(), 'Ожидает менеджера')
                return QDialog.Accepted
            dialog.findChild(QLineEdit).setText('42')
            find_button(dialog, 'Загрузить ТИ').click()
            wait_for(lambda: any('отправлена' in label.text() for label in dialog.findChildren(QLabel)))
            find_button(dialog, 'Мои заявки').click()
            return QDialog.Accepted

        with patch.object(window, 'redmine_project_id', return_value=49), \
                patch('kanban.installation.load_kris_assignee_project', return_value={'БД ПИВ': 'queue-employee'}), \
                patch('kanban.kris_creation.create_plan') as create, patch.object(QDialog, 'exec_', new=inspect):
            self.assertFalse(window.create_kris_item.isHidden())
            window.board_tree.itemActivated.emit(window.create_kris_item, 0)
            create.assert_not_called()
        client.issue.get.assert_called_once_with(42)
        client.issue.create.assert_not_called()
        entry, = KrisQueue(self.store).history()
        self.assertEqual((entry['requester'], entry['manager'], entry['issue_id'], entry['state']),
                         ('Сотрудник очереди', 'Менеджер очереди', 42, 'queued'))
        manager_store = Store(self.store.folder, 'queue-manager')
        with patch('kanban.ui.Store', return_value=manager_store):
            manager = MainWindow(str(self.store.folder))
            self.windows.append(manager)
            manager.show()
            wait_for(lambda: not manager.loading and manager.permissions.get('sync_integrations'))
        manager.kris_queue_timer.stop()
        ordinary_session = manager.redmine_client = Mock()
        with patch.object(manager.saved_passwords, 'load', return_value=('rm-manager', 'local-secret')) as local, \
                patch('kanban.kris_queue.redmine.connect') as connect, \
                patch('kanban.installation.load_redmine_project_id', return_value=49), \
                patch('kanban.kris_creation.review_plan', return_value={}), \
                patch('kanban.kris_creation.create_plan', return_value=(72, 2, '')) as create:
            manager.poll_kris_queue()
            wait_for(lambda: not manager.kris_queue_running)
        local.assert_called_once_with('kris-redmine', 'https://redmine.example.test')
        connect.assert_called_once_with('https://redmine.example.test', 'rm-manager', 'local-secret')
        self.assertIs(create.call_args.args[0], connect.return_value)
        self.assertIs(manager.redmine_client, ordinary_session)
        self.assertEqual(KrisQueue(employee_store).history(own=True)[0]['state'], 'done')

    def test_submitted_kris_plan_updates_the_ti_card(self):
        from importlib.util import find_spec
        from types import SimpleNamespace
        from unittest.mock import Mock
        from kanban.kris_queue import KrisQueue

        if not find_spec('redminelib'):
            self.skipTest('python-redmine is optional')
        board = self.store.board_action('Разработка / 2.0-218', column_names=['Проект ТИ'])
        self.store.set_redmine_settings('https://redmine.example.test', {})
        manager = Store(self.store.folder, 'colleague')
        KrisQueue(self.store).configure(manager.profile()['id'], [])
        self.store.link_redmine_issue(board, 42, 'Новая ТИ', 'Проект ТИ', 'Проект ТИ')
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board)
        client = window.redmine_client = Mock()
        source = {'subject': 'Корректировка ФПО КС РСО в части настроек', 'custom_fields': [
            {'name': 'Содержание изменения', 'value': '1. Обновить БД ПИВ.'}]}
        parent = {'subject': 'ТИ-0028', 'custom_fields': [{'name': 'Расположение ТИ', 'value': '#42'}],
                  'children': [{'id': 73, 'subject': 'ТИ-0028 п.1 Код', 'status': {'name': 'Новая'},
                                'assigned_to': None, 'due_date': None}]}
        client.issue.get.side_effect = lambda number, **_: SimpleNamespace(raw=lambda: source if number == 42 else parent)
        shown = []
        reports = []
        client.project_membership.filter.return_value = [
            SimpleNamespace(raw=lambda: {'user': {'id': 37, 'name': 'Иван Петров'}}),
            SimpleNamespace(raw=lambda: {'group': {'id': 45, 'name': 'Разработка'}}),
            SimpleNamespace(raw=lambda: {'user': {'id': 101, 'name': 'designer'}}),
            SimpleNamespace(raw=lambda: {'user': {'id': 102, 'name': 'colleague'}}),
        ]
        reviewed = {'project_name': 'Разработка', 'version_id': 87, 'version_name': '2.0-218',
                    'root_id': 72, 'root_subject': 'ТИ-0028', 'tasks': []}

        def inspect(dialog):
            if dialog.windowTitle() == 'Диагностика исполнителей КРИС_ТИ':
                reports.append(dialog.findChild(QPlainTextEdit).toPlainText())
                return QDialog.Accepted
            if dialog.windowTitle() == 'Анализ ТИ #42':
                plan = dialog.findChild(QTableWidget, 'KrisPlanTable')
                combo = plan.cellWidget(0, 2)
                combo.setCurrentIndex(combo.findText('designer'))
                verifier = plan.cellWidget(1, 2)
                verifier.setCurrentIndex(verifier.findText('colleague'))
                next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Участники Redmine…').click()
                wait_for(lambda: len(reports) == 1)
                self.assertIn('GET /projects/49/memberships.json', reports[0])
                self.assertIn("#37 · 'Иван Петров'", reports[0])
                self.assertIn("#45 · 'Разработка'", reports[0])
                create_plan.assert_not_called()
                submit = next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Проверить задачи')
                submit.click()
                self.assertEqual(submit.text(), 'Отправить заявку')
                create_plan.assert_not_called()
                submit.click()
                wait_for(lambda: dialog.result() == QDialog.Accepted)
                return dialog.result()
            dialog.show()
            tabs = dialog.findChild(QTabWidget, 'TiDetailTabs')
            tabs.setCurrentIndex(1)
            next(button for button in tabs.widget(1).findChildren(QPushButton)
                 if button.text() == 'Создать КРИС_ТИ').click()
            wait_for(lambda: any('отправлена выбранному менеджеру' in label.text()
                                 for label in dialog.findChildren(QLabel)))
            shown.append(True)
            return QDialog.Accepted

        with patch.object(window, 'redmine_project_id', return_value=49), \
                patch('kanban.kris_creation.create_plan') as create_plan, patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
                patch.object(QDialog, 'exec_', new=inspect):
            window.show_redmine_task({'board_id': board, 'redmine_id': 42})
            wait_for(lambda: shown and not window.loading and not window.mutating)
            create_plan.assert_not_called()
        client.issue.create.assert_not_called()
        with patch('kanban.kris_queue.redmine.connect', return_value=client), \
                patch('kanban.installation.load_redmine_project_id', return_value=49), \
                patch('kanban.kris_creation.review_plan', return_value=reviewed), \
                patch('kanban.kris_creation.create_plan', return_value=(72, 1, '')) as create_plan:
            KrisQueue(manager).process_one(window.redmine_url, ('rm-manager', 'local'), '.')
        self.assertEqual(create_plan.call_args.args[1:4], (49, '2.0-218', 42))
        self.assertEqual(create_plan.call_args.kwargs['reviewed'], reviewed)
        rows = create_plan.call_args.args[5]
        self.assertEqual([(row['tracker'], row['login']) for row in rows],
                         [('КРИС_КОД_Р', '#101'), ('КРИС_КОД_В', '#102')])
        self.assertEqual(self.store.redmine_tasks(board)[0]['kris_progress']['parent_id'], 72)

    def test_checked_kris_subtasks_receive_shared_status_and_date(self):
        from importlib.util import find_spec
        from types import SimpleNamespace
        from unittest.mock import Mock, call
        from PyQt5.QtWidgets import QCalendarWidget, QMenu

        if not find_spec('redminelib'):
            self.skipTest('python-redmine is optional')
        board = self.store.board_action('Разработка / ТИ', column_names=['Проект ТИ'])
        url = 'https://redmine.example.test'
        self.store.set_redmine_settings(url, {})
        member = Store(self.store.folder, 'colleague')
        self.store.set_role(member.profile()['id'], 'employee')
        self.grant_all(board)
        target = {'id': 3, 'name': 'Выполнено'}
        records = {number: {'id': number, 'subject': f'Приложение {number}', 'parent': {'id': 72},
                            'status': {'id': status_id, 'name': status_name}, 'due_date': due,
                            'assigned_to': {'id': assignee, 'name': 'Петров Иван'}, 'allowed_statuses': [target]}
                   for number, status_id, status_name, due, assignee in (
                       (101, 1, 'Кодирование', None, 9), (102, 2, 'Проверка', '2026-12-10', 9),
                       (103, 1, 'Кодирование', None, 10), (104, 1, 'Кодирование', None, 9))}
        parent = {'children': list(records.values()), 'custom_fields': [{'name': 'Расположение ТИ', 'value': '#42'}]}
        subtasks = [dict(id=entry['id'], title=entry['subject'], status=entry['status']['name'],
                         assignee=entry['assigned_to']['name'], due_date=entry['due_date']) for entry in records.values()]
        self.store.link_redmine_issue(board, 42, 'Карточка ТИ', 'Проект ТИ', 'Проект ТИ',
                                      kris_progress={'parent_id': 72, 'done': 0, 'total': 4, 'subtasks': subtasks})
        with patch('kanban.ui.Store', return_value=member):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.board_id == board)
        client = window.redmine_client = Mock()
        client.user.get.return_value.id = 9
        client.user.get.return_value.raw.return_value = {'lastname': 'Петров', 'firstname': 'Иван'}
        client.issue.get.side_effect = lambda number, **_: SimpleNamespace(raw=lambda: parent if number == 72 else records[number])

        def update(number, *, status_id, due_date):
            records[number].update(status=target, due_date=due_date)
            self.assertEqual(status_id, target['id'])
            return True

        client.issue.update.side_effect = update
        inspected = []

        def inspect(dialog):
            dialog.show()
            dialog.findChild(QTabWidget, 'TiDetailTabs').setCurrentIndex(1)
            table = dialog.findChild(QTableWidget, 'KrisApprovalTable')
            save = next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Сохранить изменения')
            table.setCurrentCell(0, 0)
            QTest.keyClick(table, Qt.Key_Space)
            self.assertEqual(table.item(0, 0).checkState(), Qt.Checked)
            for row in (1, 2, 3):
                table.item(row, 0).setCheckState(Qt.Checked)
            self.assertFalse(save.isEnabled())
            combo = table.cellWidget(0, 2)
            with patch.object(type(combo), 'open_transitions'):
                combo.showPopup()
                wait_for(lambda: combo.count() == 2 and combo.isEnabled())
            choose_option(combo, 3)
            table.cellWidget(0, 3).click()
            wait_for(lambda: isinstance(APP.activePopupWidget(), QMenu))
            calendar = APP.activePopupWidget().findChild(QCalendarWidget)
            calendar.setSelectedDate(QDate(2026, 12, 20))
            QTest.keyClick(calendar.focusWidget(), Qt.Key_Return)
            table.item(3, 0).setCheckState(Qt.Unchecked)
            self.assertTrue(any(label.text() == 'Выбрано: 3 · Статус: Выполнено · Срок: 20.12.2026'
                                for label in dialog.findChildren(QLabel)))
            client.issue.update.assert_not_called()
            save.click()
            wait_for(lambda: any('#103' in label.text() and 'назначенный исполнитель' in label.text()
                                 for label in dialog.findChildren(QLabel)))
            self.assertEqual(client.issue.update.call_args_list, [call(101, status_id=3, due_date='2026-12-20'),
                                                                  call(102, status_id=3, due_date='2026-12-20')])
            self.assertEqual(records[103]['status']['id'], 1)
            self.assertIsNone(records[104]['due_date'])
            self.assertTrue(save.isEnabled())
            self.assertEqual([table.item(row, 0).checkState() for row in range(4)],
                             [Qt.Unchecked, Qt.Unchecked, Qt.Checked, Qt.Unchecked])
            table.item(2, 0).setCheckState(Qt.Unchecked)
            self.assertFalse(save.isEnabled())
            inspected.append(True)
            return QDialog.Accepted

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=inspect):
            window.show_redmine_task({'board_id': board, 'redmine_id': 42})
            wait_for(lambda: inspected and not window.loading and not window.mutating)

    def test_employee_queues_manager_status_and_assignee_changes_from_the_table(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from PyQt5.QtWidgets import QInputDialog
        import json
        from kanban.kris_queue import KrisQueue
        from kanban.widgets import DateField

        board = self.store.board_action('Проект / ТИ', column_names=['Проект ТИ'])
        self.store.set_redmine_settings('https://redmine.example.test', {})
        self.store.link_redmine_issue(board, 42, 'ТИ', 'Проект ТИ', 'Проект ТИ')
        self.store.save_kris_progress(board, 42, 1, {
            'parent_id': 72, 'done': 0, 'total': 1, 'subtasks': [
                {'id': 81, 'title': 'Док', 'status': 'Новая задача', 'assignee': '', 'due_date': None}]})
        employee_id = add_active_user(self.store, 'granted-worker', 'Сотрудник')
        self.store.set_board_access(board, [employee_id], self.store.profile()['id'])
        manager_id = add_active_user(self.store, 'queue-manager', 'Менеджер очереди')
        self.store.set_role(manager_id, 'manager')
        KrisQueue(self.store).configure(manager_id, [employee_id])
        employee = Store(self.store.folder, 'granted-worker')
        with patch('kanban.ui.Store', return_value=employee):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and window.permissions.get('kris_delegated'))
        client = window.redmine_client = Mock()
        client.issue_status.all.return_value = [SimpleNamespace(id=1, name='Новая задача'),
                                                SimpleNamespace(id=3, name='Согласование'),
                                                SimpleNamespace(id=4, name='Кодирование')]
        set_kris_members(client, ['Исполнитель проекта'])
        sent, dates = [], []

        def inspect(dialog):
            if dialog.windowTitle() == 'Срок завершения для кодирования':
                deadline = dialog.findChild(DateField)
                confirm = next(b for b in dialog.findChildren(QPushButton) if b.text() == 'Продолжить')
                self.assertIsNone(deadline.value())
                self.assertFalse(confirm.isEnabled())
                deadline.set_value('2026-12-20')
                self.assertTrue(confirm.isEnabled())
                dates.append(deadline.value())
                return QDialog.Accepted
            dialog.show()
            page = dialog.findChild(QTabWidget, 'TiDetailTabs')
            page.setCurrentIndex(1)
            table = dialog.findChild(QTableWidget, 'KrisApprovalTable')
            status = next(b for b in dialog.findChildren(QPushButton) if b.text() == 'Статус через менеджера…')
            assign = next(b for b in dialog.findChildren(QPushButton) if b.text() == 'Исполнитель через менеджера…')
            self.assertFalse(status.isEnabled())
            table.item(0, 0).setCheckState(Qt.Checked)
            for control, value in ((status, 'Согласование (#3)'), (status, 'Кодирование (#4)'),
                                   (assign, 'Исполнитель проекта (#100)')):
                with patch.object(QInputDialog, 'getItem', return_value=(value, True)) as selector:
                    control.click()
                    wait_for(lambda: selector.called and not window.jobs and not window.mutating)
                    self.assertIn(value, selector.call_args.args[3])
            sent.append(True)
            return QDialog.Accepted

        with patch.object(window, 'redmine_project_id', return_value=49), \
                patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
                patch.object(QDialog, 'exec_', new=inspect):
            window.show_redmine_task({'board_id': board, 'redmine_id': 42})
            wait_for(lambda: sent)
        self.assertEqual(dates, ['2026-12-20'])
        client.issue.update.assert_not_called()
        with self.store.connection() as c:
            requests = [json.loads(row[0]) for row in c.execute(
                "SELECT plan FROM kris_requests WHERE operation='manager_edit' ORDER BY id")]
        self.assertEqual([(entry['action'], entry['target_id'], entry['issue_ids'], entry['due_date'])
                          for entry in requests],
                         [('status', 3, [81], None), ('status', 4, [81], '2026-12-20'),
                          ('assign', 100, [81], None)])

    def test_assigned_employee_changes_kris_status_and_due_date_from_table(self):
        from importlib.util import find_spec
        from threading import Event
        from types import SimpleNamespace
        from unittest.mock import Mock
        from PyQt5.QtWidgets import QCalendarWidget, QLabel, QMenu, QTableView

        if not find_spec('redminelib'):
            self.skipTest('python-redmine is optional')
        board = self.store.board_action('Разработка / ТИ', column_names=['Проект ТИ'])
        member = Store(self.store.folder, 'colleague')
        self.store.set_role(member.profile()['id'], 'employee')
        self.grant_all(board)
        self.store.link_redmine_issue(board, 42, 'Карточка ТИ', 'Проект ТИ', 'Проект ТИ', kris_progress={
            'parent_id': 72, 'done': 0, 'total': 2,
            'subtasks': [{'id': 101, 'title': 'Приложение 1', 'assignee': 'Петров Иван', 'status': 'Кодирование'},
                         {'id': 102, 'title': 'Приложение 2', 'assignee': 'Сидоров Иван', 'status': 'Кодирование'}],
        })
        with patch('kanban.ui.Store', return_value=member):
            window = MainWindow(str(self.store.folder), 'https://redmine.example.test')
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.board_id == board)
        window.redmine_url = 'https://redmine.example.test'
        client = window.redmine_client = Mock()
        client.user.get.return_value.id = 9
        base = Path(self.tmp.name)
        (base / 'kris_statuses.json').write_text('{"вЫполн": true}', encoding='utf-8')
        statuses = [{'id': 1, 'name': 'Кодирование'}, {'id': 2, 'name': 'Выполнено'},
                    {'id': 3, 'name': 'Чужой статус'}]
        client.issue_status.all.return_value = [SimpleNamespace(raw=lambda data=status: data) for status in statuses]
        child = {'id': 101, 'parent': {'id': 72}, 'status': statuses[0],
                 'subject': 'Приложение 1', 'assigned_to': {'id': 9, 'name': 'Петров Иван'}, 'due_date': None}
        other = dict(child, id=102, subject='Приложение 2', assigned_to={'id': 10, 'name': 'Сидоров Иван'})
        parent = {'children': [child, other], 'custom_fields': [{'name': 'Расположение ТИ', 'value': '#42'}]}
        release_status = Event()

        def get_issue(issue_id, **options):
            if issue_id == 102 and options.get('include') == 'allowed_statuses':
                release_status.wait(5)
            return SimpleNamespace(raw=lambda: {101: child, 102: other, 72: parent}[issue_id])

        client.issue.get.side_effect = get_issue
        client.user.get.return_value.raw.return_value = {'lastname': 'Петров', 'firstname': 'Иван'}

        def update(issue_id, **fields):
            if issue_id == 102 and not other.get('allow_update'):
                return False
            data = child if issue_id == 101 else other
            if 'status_id' in fields:
                data['status'] = statuses[fields['status_id'] - 1]
            if 'due_date' in fields:
                data['due_date'] = fields['due_date']
            return True

        client.issue.update.side_effect = update
        observed = []

        def open_calendar(deadline):
            deadline.click()
            wait_for(lambda: isinstance(APP.activePopupWidget(), QMenu))
            popup = APP.activePopupWidget()
            self.assertIs(popup.parentWidget(), deadline)
            calendar = popup.findChild(QCalendarWidget)
            self.assertTrue(calendar.isVisible())
            return popup, calendar

        def select_date(calendar, day, *, mouse=False):
            calendar.setSelectedDate(QDate(2026, 12, day))
            if mouse:
                dates = calendar.findChild(QTableView)
                QTest.mouseClick(dates.viewport(), Qt.LeftButton, pos=dates.visualRect(dates.currentIndex()).center())
            else:
                QTest.keyClick(calendar.focusWidget(), Qt.Key_Return)
            wait_for(lambda: APP.activePopupWidget() is None)

        def dialog_exec(dialog):
            dialog.show()
            dialog.findChild(QTabWidget, "TiDetailTabs").setCurrentIndex(1)
            table = dialog.findChild(QTableWidget)
            save = next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Сохранить изменения')
            self.assertFalse(save.isEnabled())
            other_combo = table.cellWidget(1, 2)
            QTest.mouseClick(other_combo, Qt.LeftButton)
            try:
                overlay = dialog.loading_overlay
                self.assertTrue(overlay.isVisible())
                self.assertIn('Загрузка доступных статусов', overlay.accessibleName())
                self.assertFalse(window.loading_overlay.isVisible())
            finally:
                release_status.set()
            wait_for(lambda: any('назначенный исполнитель' in field.text() for field in dialog.findChildren(QLabel)))
            self.assertFalse(overlay.isVisible())
            self.assertFalse(other_combo.view().isVisible())
            client.issue.update.assert_not_called()
            combo = table.cellWidget(0, 2)
            self.assertEqual(combo.currentText(), 'Кодирование')
            combo.setFocus()
            with patch.object(type(combo), 'open_transitions') as auto_open:
                QTest.keyClick(combo, Qt.Key_Space)
                wait_for(lambda: combo.count() == 2 and combo.isEnabled() and auto_open.called)
            self.assertFalse(combo.view().isVisible())
            QTest.keyClick(combo, Qt.Key_Space)
            wait_for(combo.view().isVisible)
            self.assertTrue(any('отфильтрованы по kris_statuses.json' in label.text()
                                for label in dialog.findChildren(QLabel)))
            QTest.keyClick(combo.view(), Qt.Key_Escape)
            wait_for(lambda: not combo.view().isVisible())
            client.issue_status.all.assert_called_once()
            client.issue.update.assert_not_called()
            choose_option(combo, 2)
            wait_for(lambda: table.cellWidget(0, 2).currentText() == 'Выполнено')
            deadline = table.cellWidget(0, 3)
            popup, calendar = open_calendar(deadline)
            self.assertEqual(calendar.selectedDate(), QDate.currentDate())
            QTest.keyClick(popup, Qt.Key_Escape)
            wait_for(lambda: APP.activePopupWidget() is None)
            self.assertEqual(deadline.text(), '—')
            _, calendar = open_calendar(deadline)
            select_date(calendar, 18)
            self.assertEqual(deadline.text(), '18.12.2026')
            popup, calendar = open_calendar(deadline)
            self.assertEqual(calendar.selectedDate(), QDate(2026, 12, 18))
            next(action for action in popup.actions() if action.text() == 'Без срока').trigger()
            self.assertEqual(deadline.text(), '—')
            _, calendar = open_calendar(deadline)
            select_date(calendar, 18)
            other['assigned_to']['id'] = 9
            _, calendar = open_calendar(table.cellWidget(1, 3))
            select_date(calendar, 19, mouse=True)
            self.assertEqual(table.cellWidget(1, 3).text(), '19.12.2026')
            client.issue.update.assert_not_called()
            self.assertEqual(self.store.redmine_tasks(board)[0]['kris_progress']['done'], 0)
            save.click()
            wait_for(lambda: save.isEnabled() and any('#102' in label.text() for label in dialog.findChildren(QLabel)))
            self.assertIsNone(other['due_date'])
            self.assertEqual(table.cellWidget(1, 3).text(), '19.12.2026')
            self.assertEqual(len(client.issue.update.call_args_list), 2)
            self.assertEqual(child['due_date'], '2026-12-18')
            other['allow_update'] = True
            save.click()
            wait_for(lambda: other['due_date'] == '2026-12-19' and not window.mutating)
            self.assertFalse(save.isEnabled())
            observed.append(any(label.text().startswith('50% (1/2)') for label in dialog.findChildren(QLabel)))
            self.assertFalse(overlay.isVisible())
            dialog.hide()
            return QDialog.Accepted

        with patch.object(window, 'redmine_config_base', return_value=base), patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
        patch.object(QDialog, 'exec_', new=dialog_exec):
            window.open_task(window.card_lists[0].item(0).data(Qt.UserRole))
            wait_for(lambda: observed and not window.loading and not window.mutating)
        self.assertEqual(observed, [True])
        from unittest.mock import call
        self.assertEqual(client.issue.update.call_args_list, [call(101, status_id=2, due_date='2026-12-18'),
                                                              call(102, due_date='2026-12-19'),
                                                              call(102, due_date='2026-12-19')])
        current = self.store.redmine_tasks(board)[0]
        self.assertEqual(current['kris_progress']['done'], 1)
        self.assertEqual(current['kris_progress']['subtasks'][0]['due_date'], '2026-12-18')
        self.assertEqual(current['status'], 'Проект ТИ')
        self.assertIn('50% (1/2)', window.card_lists[0].item(0).toolTip())

    def test_redmine_import_and_shared_refresh(self):
        from PyQt5.QtWidgets import QInputDialog, QLineEdit, QMenu
        from kanban.installation import save_folder
        from kanban.cards import CardDelegate
        from kanban.redmine import RedmineAuthError
        base = Path(self.tmp.name)
        save_folder(base, self.store.folder)
        projects = base / 'all_project.json'
        projects.write_text('{"Разработка": 49, "Внедрение": 88}', encoding='utf-8')
        board = self.store.board_action('Разработка / ТИ', column_names=['Проект ТИ', 'ТИ открыто'])
        self.grant_all(board)
        colleague_id = next(u['id'] for u in self.store.access_users() if u['login'] == 'colleague')
        self.store.set_role(colleague_id, 'employee')

        def window_for(login):
            with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, login)):
                window = MainWindow(None, 'https://redmine.example.test', installation_base=base)
                self.windows.append(window)
                window.show()
                wait_for(lambda: not window.loading and board in window.board_items)
            window.select_tree_board(window.board_items[board], 0)
            wait_for(lambda: not window.loading and window.board_id == board)
            return window

        admin = window_for('tester')
        member = window_for('colleague')
        self.assertTrue(admin.new_task_button.isEnabled())
        self.assertFalse(member.new_task_button.isEnabled())
        self.assertTrue(member.refresh_ti_button.isEnabled())
        self.assertFalse(member.import_sppi_button.isEnabled())
        self.assertTrue(all(cards.add_task.isHidden() for cards in admin.card_lists))
        with patch.object(QInputDialog, 'getText', return_value=('Внедрение', True)):
            admin.edit_basis_project()
            wait_for(lambda: not admin.jobs and not admin.mutating and not admin.loading)
        self.assertEqual(self.store.redmine_basis_project(board), 'Внедрение')

        def password_dialog(dialog):
            login = next(field for field in dialog.findChildren(QLineEdit) if field.echoMode() == QLineEdit.Normal)
            login.setText('tester-redmine')
            password = next(field for field in dialog.findChildren(QLineEdit) if field.echoMode() == QLineEdit.Password)
            password.setText('пример-пароля')
            return QDialog.Accepted

        with patch.object(QInputDialog, 'getText', return_value=('23018', True)), \
             patch.object(QDialog, 'exec_', new=password_dialog), \
             patch('kanban.redmine.connect', side_effect=[RedmineAuthError('Неверный пароль'), object()]) as auth, \
             patch('kanban.redmine.read_basis_statuses', return_value={'ТИ(200)-0123-04': 'ТИ утверждено'}) as basis, \
             patch('kanban.redmine.read_kris_progress', return_value=({23018: {
                 'done': 2, 'total': 3, 'coding': [{'subject': 'Сервис', 'due_date': '2027-02-03'}],
             }}, [])) as kris, \
             patch('kanban.redmine.read_issue', return_value={'title': 'Заголовок из Redmine', 'status': 'Проект ТИ', 'tracker_name': 'ТИ-1157',
                                                           'approvals': [{'department': 'ОСП', 'status': 'Нет'}],
                                                           'issue_references': {'basis': ['СП-23578', 'ТИ(200)-0123-04'],
                                                                                'bugs': ['48316', '70245'],
                                                                                'check_sheet': 'Нет'}}):
            admin.new_task_button.click()
            wait_for(lambda: not admin.mutating)
            self.assertIsNone(admin.redmine_client)
            self.assertEqual(self.store.redmine_tasks(board), [])
            admin.new_task_button.click()
            wait_for(lambda: not admin.mutating and not admin.loading and admin.card_lists[0].count() == 1)
            self.assertEqual(auth.call_count, 2)
            self.assertRegex(admin.project_sync_status.text(), r'ТИ: \d{2}\.\d{2}\.\d{4}')
            self.assertEqual(admin.redmine_login, 'tester-redmine')
            kris.assert_called_once_with(admin.redmine_client, [23018], 49)
            basis.assert_called_once_with(admin.redmine_client, 88, {'ТИ(200)-0123-04'})
        member.refresh()
        wait_for(lambda: not member.loading and member.card_lists[0].count() == 1)
        self.assertIsNone(member.redmine_client)
        self.assertIn('Основание: СП-23578', member.card_lists[0].item(0).toolTip())
        self.assertIn('ТИ(200)-0123-04: ТИ утверждено', member.card_lists[0].item(0).toolTip())
        self.assertIn('Баги: 48316, 70245', member.card_lists[0].item(0).text())
        self.assertIn('Лист проверки оформлен? Нет', member.card_lists[0].item(0).toolTip())
        self.assertIn('КРИС ТИ: 67% (2/3)', member.card_lists[0].item(0).toolTip())
        self.assertIn('Кодирование до 03.02', member.card_lists[0].item(0).toolTip())
        self.assertTrue(member.card_lists[0].item(0).text().startswith('ТИ-1157 #23018'))
        self.assertIn('ОСП: Нет', member.card_lists[0].item(0).text())
        self.assertFalse(member.card_lists[0].redmine_can_collapse(member.card_lists[0].item(0).data(Qt.UserRole)))

        projects.write_text('{"Разработка": 73, "Внедрение": 88}', encoding='utf-8')
        subtasks = [{'title': 'Интерфейс', 'assignee': 'Петров Иван', 'status': 'Кодирование'},
                    {'title': 'Развёрнутое название подзадачи для проверки переноса строк в узком окне',
                     'assignee': '', 'status': 'Выполнено'}]
        subtasks.extend({'title': f'Приложение {i}', 'assignee': 'Петров Иван', 'status': 'Выполнено'}
                        for i in range(1, 9))
        with patch('kanban.redmine.connect') as auth, patch(
                'kanban.redmine.read_kris_progress', return_value=({23018: {
                    'done': 3, 'total': 3, 'subject': 'ТИ-1157р4 из КРИС',
                    'coding': [{'subject': 'Интерфейс', 'due_date': '2027-02-04'}],
                    'subtasks': subtasks,
                }}, [])) as kris, patch(
                'kanban.redmine.read_issue', return_value={'title': 'Открытая ТИ', 'status': 'ТИ открыто', 'tracker_name': 'Редакция к ТИ-1157р4',
                                                        'approvals': [{'department': 'ОСЗ', 'status': 'Да'}],
                                                        'issue_references': {'bugs': ['61428'], 'check_sheet': 'Да'}}):
            admin.refresh_workspace()
            wait_for(lambda: not admin.mutating and not admin.loading and admin.card_lists[1].count() == 1)
            auth.assert_not_called()
            self.assertEqual(kris.call_args.args[2], 73)
        member.refresh()
        wait_for(lambda: not member.loading and member.card_lists[1].count() == 1)
        self.assertEqual(member.card_lists[0].count(), 0)
        item = member.card_lists[1].item(0)
        cards = member.card_lists[1]
        self.assertTrue(cards.redmine_is_compact(item.data(Qt.UserRole)))
        compact_height = cards.visualItemRect(item).height()
        cards.toggle_details(item)
        self.assertTrue(cards.animated_card.isValid())
        wait_for(lambda: not cards.animated_card.isValid())
        expanded_height = cards.visualItemRect(item).height()
        self.assertGreater(expanded_height, compact_height)
        cards.toggle_details(item)
        wait_for(lambda: compact_height < cards.visualItemRect(item).height() < expanded_height)
        wait_for(lambda: not cards.animated_card.isValid())
        self.assertEqual(cards.visualItemRect(item).height(), compact_height)
        cards.toggle_details(item)
        wait_for(lambda: not cards.animated_card.isValid())
        self.assertIn('Открытая ТИ', item.text())
        self.assertIn('Основание —', item.text())
        self.assertIn('Баги: 61428', item.toolTip())
        self.assertIn('Лист проверки оформлен? Да', item.data(Qt.AccessibleTextRole))
        self.assertIn('КРИС ТИ: 100% (3/3)', item.toolTip())
        self.assertNotIn('Кодирование до 03.02', item.toolTip())
        self.assertNotIn('48316', item.text())
        self.assertIn('ОСЗ: Да', item.text())
        self.assertNotIn('ОСП', item.text())
        self.assertTrue(item.text().startswith('ТИ-1157р4 из КРИС #23018'))
        self.assertEqual(item.data(Qt.UserRole)['status'], 'ТИ открыто')
        self.assertFalse(member.card_lists[1].grab().isNull())
        self.assertNotIn('пример-пароля'.encode(), self.store.db.read_bytes())

        dialog_tables = []
        dialog_sizes = []
        scroll_geometry = []
        table_geometry = []

        def read_dialog(dialog):
            dialog_sizes.append(dialog.size())
            table = dialog.findChild(QTableWidget)
            dialog_tables.append(table and (
                [table.horizontalHeaderItem(i).text() for i in range(table.columnCount())],
                [[table.item(r, 0).text(), table.item(r, 1).text(), table.cellWidget(r, 2).currentText()]
                 for r in range(table.rowCount())],
                table.editTriggers(),
            ))
            if table:
                dialog.resize(1050, 500)
                dialog.show()
                APP.processEvents()
                tabs = dialog.findChild(QTabWidget, "TiDetailTabs")
                tabs.setCurrentIndex(1)
                APP.processEvents()
                scroll = tabs.widget(1)
                left = table.mapTo(scroll.viewport(), QPoint()).x()
                right = scroll.viewport().width() - (left + table.width())
                table_geometry.append((table.width(), left, right))
                dialog.resize(430, 330)
                APP.processEvents()
                table_geometry.append((table.width(), scroll.horizontalScrollBar().maximum()))
                last = table.visualItemRect(table.item(table.rowCount() - 1, 0))
                table.setCurrentCell(0, 0)
                QTest.keyClick(table, Qt.Key_End, Qt.ControlModifier)
                scroll_geometry.append((table.verticalScrollBarPolicy(), table.verticalScrollBar().maximum(),
                                        scroll.verticalScrollBar().value(), last.bottom(), table.viewport().height(),
                                        table.currentRow()))
                dialog.hide()
            return QDialog.Accepted

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
                patch.object(QDialog, 'exec_', new=read_dialog):
            member.open_task(item.data(Qt.UserRole))
            wait_for(lambda: bool(dialog_tables))
        expected_rows = [[row['title'], row['assignee'] or 'Не назначена', row['status']] for row in subtasks]
        self.assertEqual(dialog_tables, [(['Название', 'Назначена', 'Статус', 'Срок'], expected_rows,
                                          QTableWidget.NoEditTriggers)])
        policy, table_scroll, dialog_scroll, last_row_bottom, viewport_height, current_row = scroll_geometry[0]
        self.assertEqual(policy, Qt.ScrollBarAlwaysOff)
        self.assertEqual(table_scroll, 0)
        self.assertGreater(dialog_scroll, 0)
        self.assertLess(last_row_bottom, viewport_height)
        self.assertEqual(current_row, len(subtasks) - 1)
        width, left, right = table_geometry[0]
        self.assertEqual(width, 680)
        self.assertLessEqual(abs(left - right), 5)
        self.assertLess(table_geometry[1][0], width)
        self.assertEqual(table_geometry[1][1], 0)
        size = dialog_sizes[0]
        available = member.screen().availableGeometry()
        self.assertEqual(size.width(), min(1040, available.width() - 24))
        self.assertGreater(size.width(), size.height())
        self.assertLess(size.height(), available.height())

        cards = member.card_lists[1]
        cards.setCurrentItem(item)
        full_height = cards.visualItemRect(item).height()
        from kanban.theme import card_refresh_rect
        with patch.object(member, 'show_redmine_task') as open_task:
            button = CardDelegate.ti_disclosure_rect(cards.visualItemRect(item)).center()
            QTest.mouseClick(cards.viewport(), Qt.LeftButton, pos=button)
            open_task.assert_not_called()
            wait_for(lambda: not cards.animated_card.isValid())
            self.assertLess(cards.visualItemRect(item).height(), full_height)
            self.assertIn('Кодирование до 04.02', item.toolTip())
            self.assertIn('Лист проверки оформлен? Да', item.toolTip())
            self.assertNotIn('Баги', item.toolTip())
            with patch.object(member, 'sync_project_ti') as refresh_card:
                QTest.mouseClick(cards.viewport(), Qt.LeftButton,
                                 pos=card_refresh_rect(cards.visualItemRect(item), 28).center())
                QTest.keyClick(cards, Qt.Key_R, Qt.ControlModifier)
                self.assertEqual([call.args for call in refresh_card.call_args_list], [(23018,), (23018,)])
            open_task.assert_not_called()
            member.refresh()
            wait_for(lambda: not member.loading)
            self.assertIs(cards.item(0), item)
            self.assertLess(cards.visualItemRect(item).height(), full_height)
            QTest.keyClick(cards, Qt.Key_Return)
            open_task.assert_called_once()
            QTest.keyClick(cards, Qt.Key_Space)
            wait_for(lambda: not cards.animated_card.isValid())
            self.assertEqual(cards.visualItemRect(item).height(), full_height)
            self.assertIn('Баги', item.toolTip())

        cards = admin.card_lists[1]
        point = cards.visualItemRect(cards.item(0)).center()

        def choose_remove(menu, *_):
            action = next(action for action in menu.actions() if action.text() == 'Убрать с доски')
            action.trigger()

        with patch.object(QMenu, 'exec_', new=choose_remove), \
             patch.object(QMessageBox, 'question', side_effect=[QMessageBox.No, QMessageBox.Yes]) as confirm:
            admin.card_menu(cards, point)
            self.assertEqual(cards.count(), 1)
            admin.card_menu(cards, point)
            wait_for(lambda: not admin.mutating and cards.count() == 0)
            self.assertIn('#23018', confirm.call_args.args[2])
        self.assertEqual(self.store.redmine_tasks(board), [])

    def test_board_refresh_actions_share_the_header_position_across_sections(self):
        project = self.store.board_action('Проект / Версия', column_names=['Проект ТИ'])
        self.store.set_uot_project({'id': 42, 'name': 'УОТ'})
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and project in window.board_items)
        project_buttons = (window.refresh_ti_button, window.identification_page.refresh_button,
                           window.bugzilla_page.refresh_button, window.board_refresh_button)
        refresh_buttons = (*project_buttons, window.uot_refresh_button)

        def verify_position(expected, importing=False):
            APP.processEvents()
            self.assertEqual([control for control in refresh_buttons if control.isVisible()], [expected])
            self.assertEqual(window.import_sppi_button.isVisible(), importing)
            anchor = window.settings_button.mapTo(window, window.settings_button.rect().center())
            center = expected.mapTo(window, expected.rect().center())
            self.assertEqual(center.y(), anchor.y())
            if importing:
                self.assertLess(window.import_sppi_button.mapTo(window, window.import_sppi_button.rect().center()).x(),
                                center.x())
            return anchor.x() - center.x()

        for width in (900, 1320):
            window.resize(width, 700)
            window.select_tree_board(window.board_items[project], 0)
            wait_for(lambda: not window.loading and window.project_sections_board == project)
            gaps = []
            for index, control in enumerate(project_buttons):
                window.project_sections.setCurrentIndex(index)
                gaps.append(verify_position(control, importing=index == 0))
            window.select_tree_board(window.uot_item, 0)
            wait_for(lambda: not window.loading and window.pages.currentWidget() is window.uot_page)
            gaps.append(verify_position(window.uot_refresh_button))
            window.select_tree_board(window.board_items[self.bid], 0)
            wait_for(lambda: not window.loading and window.project_sections_board is None)
            gaps.append(verify_position(window.board_refresh_button))
            window.select_tree_board(window.my_tasks_item, 0)
            wait_for(lambda: not window.loading and window.pages.currentWidget() is window.my_tasks)
            gaps.append(verify_position(window.board_refresh_button))
            self.assertTrue(all(gap > 0 for gap in gaps))
            self.assertLessEqual(max(gaps) - min(gaps), 2)

    def test_sppi_import_finds_revisions_by_parent_when_the_children_field_is_missing(self):
        from importlib.util import find_spec
        from types import SimpleNamespace
        from unittest.mock import Mock, call

        if not find_spec('redminelib'):
            self.skipTest('python-redmine is optional')
        url = 'https://redmine.example.test'
        self.store.set_redmine_settings(url, {})
        board = self.store.board_action('Проект / 2.0-218', column_names=['Проект ТИ'])
        self.store.set_redmine_sppi_project(board, 'СППИ')
        self.store.link_redmine_issue(board, 701, 'ТИ-1156', 'Проект ТИ', 'Проект ТИ')
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board)
        client = window.redmine_client = Mock()
        field = {'id': 42, 'name': 'Приоритет реализации'}
        client.project.get.return_value.raw.return_value = {'issue_custom_fields': [field]}
        client.version.filter.return_value = [SimpleNamespace(id=20, name='2.0-218'), SimpleNamespace(id=21, name='2.0-219')]
        children = [dict(id=number, subject=f'Редакция к ТИ-1156р{number - 701}', status={'name': status},
                         project={'id': project_id}, parent={'id': 701}, tracker={'name': 'Редакция к ТИ'})
                    for number, status, project_id in ((702, 'Новая', 88), (703, 'Новая', 88),
                                                        (704, 'ТИ закрыто', 88), (705, 'Новая', 99), (706, 'Новая', 88))]
        children[-1]['parent'] = {'id': 800}
        records = {task['id']: task for task in children}
        records[701] = {'id': 701, 'subject': 'ТИ-1156', 'project': {'id': 88}, 'status': {'name': 'Согласование ТИ'},
                        'custom_fields': [dict(field, value='21')]}
        client.issue.filter.side_effect = [[], [SimpleNamespace(id=task['id'], raw=lambda task=task: task) for task in children]]
        client.issue.get.side_effect = lambda number, **_: SimpleNamespace(raw=lambda: records[number])

        with patch.object(window, 'redmine_project_id', return_value=88), \
             patch('kanban.installation.load_redmine_employees', return_value=['Иванова Анна']), \
             patch.object(window, 'read_project_kris_progress', return_value=({}, [])):
            window.import_sppi_button.click()
            wait_for(lambda: not window.loading and not window.mutating and window.card_lists[0].count() == 3)
        self.assertEqual(client.issue.filter.call_args_list, [
            call(project_id=88, status_id='*', subproject_id='!*', cf_42='20'),
            call(project_id=88, parent_id=701, status_id='*', subproject_id='!*'),
        ])
        cards = {entry['issue_id']: entry for entry in self.store.redmine_tasks(board)}
        self.assertEqual(set(cards), {701, 702, 703})
        for number in (702, 703):
            self.assertEqual(cards[number]['issue_references']['parent_id'], 701)
            self.assertEqual(cards[number]['status'], 'Новая')
            self.assertEqual(cards[number]['column_id'], cards[701]['column_id'])

    def test_current_work_refreshes_linked_ti_and_imports_sppi_with_separate_buttons(self):
        from threading import Event
        from PyQt5.QtWidgets import QInputDialog
        from kanban.installation import save_folder
        base = Path(self.tmp.name)
        save_folder(base, self.store.folder)
        (base / 'all_project.json').write_text('{"Проект": 49, "СППИ": 88, "Другой СППИ": 99}', encoding='utf-8')
        (base / 'employees.json').write_text('["Иванова Анна"]', encoding='utf-8')
        self.store.set_redmine_settings('https://redmine.example.test', {})
        board = self.store.board_action('Проект / 2.0-218', column_names=['Проект ТИ'])
        other = self.store.board_action('Проект / 2.0-219', column_names=['Проект ТИ'])
        self.store.set_redmine_sppi_project(other, 'Другой СППИ')
        self.store.link_redmine_issue(board, 118, 'Старые данные', 'Проект ТИ', 'Проект ТИ')
        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'tester')):
            window = MainWindow(None, installation_base=base)
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board and window.card_lists[0].count() == 1)
        with patch.object(QInputDialog, 'getText', return_value=('СППИ', True)):
            window.edit_sppi_project()
            wait_for(lambda: not window.jobs and not window.mutating and not window.loading)
        self.assertEqual(self.store.redmine_sppi_project(board), 'СППИ')
        self.assertEqual(self.store.redmine_sppi_project(other), 'Другой СППИ')
        manager = add_active_user(self.store, 'sppi-manager', 'Менеджер СППИ')
        self.store.set_role(manager, 'manager')
        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'sppi-manager')):
            window = MainWindow(None, installation_base=base)
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board and window.card_lists[0].count() == 1)
        window.redmine_client = object()
        subtasks = [{'id': 120, 'title': 'Подзадача', 'status': 'В работе'}]
        issue = {'title': 'ТИ из СППИ', 'status': 'Проект ТИ', 'tracker_name': 'ТИ-119',
                 'approvals': [{'department': 'ОСП', 'status': 'Да'}],
                 'issue_references': {'basis': ['СП-12'], 'bugs': ['42'], 'children': subtasks}}
        child = {'title': 'Подзадача', 'status': 'В работе', 'tracker_name': 'Подзадача',
                 'approvals': [{'department': 'ОСЗ', 'status': 'Да'}],
                 'issue_references': {'basis': ['СП-120'], 'bugs': ['120'], 'parent_id': 119}}
        release_scan = Event()
        scan_lines = ['#{} · Ответственный: Анна Иванова · Версия: 2.0-218 И-01'.format(issue_id)
                      for issue_id in range(115, 120)]

        def scan(client, project_id, board_name, employees, *, on_issue, summary, on_fallback, linked_ids):
            for line in scan_lines:
                on_issue(line)
            yield 119, {'subject': 'ТИ из СППИ'}, None
            release_scan.wait(8)
            yield 120, {'subject': 'Подзадача'}, 'Проект ТИ'

        with patch('kanban.redmine.iter_sppi_issues', side_effect=scan) as discover, \
             patch('kanban.redmine.read_issue', side_effect=lambda client, issue_id, **opts:
                   child if issue_id == 120 else issue) as fetch, \
             patch('kanban.redmine.read_kris_progress', return_value=({
                 119: None, 120: {'done': 1, 'total': 2, 'subject': 'КРИС подзадачи'},
             }, [])):
            self.assertTrue(window.refresh_ti_button.isVisible())
            self.assertTrue(window.import_sppi_button.isVisible())
            window.refresh_ti_button.click()
            wait_for(lambda: not window.mutating and not window.loading)
            discover.assert_not_called()
            self.assertEqual(fetch.call_args.args, (window.redmine_client, 118))
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(window.card_lists[0].count(), 1)
            self.assertIn('ТИ из СППИ', window.card_lists[0].item(0).toolTip())
            fetch.reset_mock()

            window.import_sppi_button.click()
            try:
                self.assertEqual(window.status.text(), 'Выгрузка задач из Redmine…')
                wait_for(lambda: getattr(window.sppi_log_lines[-1], 'full_text', '') == scan_lines[-1])
                wait_for(lambda: window.card_lists[0].count() == 2)
                self.assertTrue(window.mutating)
                self.assertIn('Обработка ТИ #119', window.loading_overlay.accessibleName())
                self.assertTrue(window.loading_overlay.timer.isActive())
                self.assertTrue(window.sppi_log.isVisible())
                self.assertEqual([line.full_text for line in window.sppi_log_lines], scan_lines[-4:])
                self.assertIn('Ответственный', window.sppi_log_lines[-1].text())
                target = Path(self.tmp.name) / 'log.csv'
                with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(target), 'CSV')):
                    window.export_sppi_log()
                self.assertEqual(len(target.read_text(encoding='utf-8-sig').splitlines()), 5)
            finally:
                release_scan.set()
            wait_for(lambda: not window.mutating and not window.loading and window.card_lists[0].count() == 3)
            self.assertEqual(discover.call_args.args, (window.redmine_client, 88, '2.0-218', ['Иванова Анна']))
            self.assertEqual([(args[1], kwargs['skip_closed']) for args, kwargs in fetch.call_args_list],
                             [(119, True), (120, True), (118, True)])
        self.assertFalse(window.sppi_log.isVisible())
        self.assertTrue(all(not line.full_text for line in window.sppi_log_lines))
        item = window.card_lists[0].item(1)
        self.assertIn('Основание: СП-12', item.toolTip())
        self.assertIn('ОСП: Да', item.toolTip())
        self.assertEqual(self.store.redmine_tasks(board)[1]['issue_references']['children'], subtasks)
        child_card = window.card_lists[0].item(2).toolTip()
        for entry in ('КРИС подзадачи #120', 'КРИС ТИ: 50% (1/2)', 'Основание: СП-120', 'Баги: 120', 'ОСЗ: Да'):
            self.assertIn(entry, child_card)

    def test_ti_card_and_details_show_matching_unlinked_release_bugs(self):
        board = self.store.board_action('Т-5 / Релиз', column_names=['Проект ТИ'])
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.store.set_connection_settings(bugzilla_config=config)
        self.store.link_redmine_issue(board, 101, 'ТИ(Т-5)-0056 р.9', 'Проект ТИ', 'Проект ТИ')
        self.store.save_bugzilla_cards(board, config, {'42': {
            'id': 42, 'cf_cr_num': '-0056р9', 'cf_event_1': 'Выпуск редакции ТИ', 'status': 'Открыто',
        }})
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board)
        item = window.card_lists[0].item(0)
        self.assertIn('Непривязанные баги: 42', item.toolTip())
        opened = []

        def inspect(dialog):
            chip = next(button for button in dialog.findChildren(QPushButton) if button.text() == '#42')
            self.assertTrue(chip.property('bugAlert'))
            self.assertIsNotNone(next(label for label in chip.parentWidget().findChildren(QLabel)
                                      if label.text() == 'Непривязанные баги'))
            self.assertFalse(any(button.text() == 'Изменить все баги ТИ…'
                                 for button in dialog.findChildren(QPushButton)))
            with patch.object(window, 'follow_ti_relation') as follow:
                chip.click()
                self.assertEqual(follow.call_args.args[:2], ('bug', '42'))
            opened.append(True)
            return dialog.result()

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=inspect):
            window.open_task(item.data(Qt.UserRole))
            wait_for(lambda: opened)

    def test_ti_card_can_link_only_its_unlinked_bugs_and_updates_the_board(self):
        from unittest.mock import Mock

        board = self.store.board_action('Проект / Версия', column_names=['Проект ТИ'])
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.store.set_connection_settings(bugzilla_config=config,
                                           redmine={'url': 'https://redmine.example.test', 'statuses': {}})
        self.store.link_redmine_issue(board, 101, 'ТИ-0056р9', 'Проект ТИ', 'Проект ТИ',
                                      issue_references={'bugs': ['7'], 'basis': ['СП-27']})
        self.store.link_redmine_issue(board, 102, 'ТИ-0057', 'Проект ТИ', 'Проект ТИ',
                                      issue_references={'bugs': ['44']})
        self.store.save_bugzilla_cards(board, config, {str(number): {
            'id': number, 'cf_cr_num': '-0056р9', 'cf_event_1': 'Выпуск редакции ТИ', 'status': 'Открыто',
        } for number in (42, 43, 44)})
        self.grant_all(board)
        employee = Store(self.store.folder, 'colleague')
        self.store.set_role(employee.profile()['id'], 'employee')
        with patch('kanban.ui.Store', return_value=employee):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board)
        client = window.redmine_client = Mock()
        field = {'id': 5, 'name': '№ bz', 'value': '7, 99'}
        client.issue.get.return_value.raw.return_value = {'custom_fields': [field]}

        def update(issue_id, *, custom_fields):
            field['value'] = custom_fields[0]['value']
            return True

        client.issue.update.side_effect = update
        opened = []

        def inspect(dialog):
            dialog.show()
            link = next(button for button in dialog.findChildren(QPushButton) if button.text() == 'Привязать баги')
            self.assertFalse(any(button.text() == 'В кодирование' for button in dialog.findChildren(QPushButton)))
            self.assertTrue(link.isVisible())
            link.click()
            wait_for(lambda: not window.mutating and not link.isVisible())
            APP.processEvents()
            chips = [button.text() for button in dialog.findChildren(QPushButton) if button.isVisible()]
            opened.append(chips)
            return QDialog.Accepted

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=inspect):
            window.show_redmine_task({'board_id': board, 'redmine_id': 101})
            wait_for(lambda: opened and not window.loading and not window.mutating)
        self.assertTrue({'#7', '#99', '#42', '#43'} <= set(opened[0]), opened[0])
        self.assertNotIn('#44', opened[0])
        client.issue.update.assert_called_once_with(101, custom_fields=[{'id': 5, 'value': '7, 99, 42, 43'}])
        first, second = self.store.redmine_tasks(board, include_bug_deadline=True)
        self.assertEqual(first['issue_references']['bugs'], ['7', '99', '42', '43'])
        self.assertEqual(first['issue_references']['basis'], ['СП-27'])
        self.assertFalse(first.get('unlinked_bugs'))
        self.assertEqual(second['issue_references']['bugs'], ['44'])

    def test_project_column_details_and_ti_archive(self):
        from kanban.ui import ColumnsDialog
        board = self.store.board_action('Проект / ТИ', column_names=['Проект ТИ', 'ТИ открыто'])
        self.store.link_redmine_issue(board, 101, 'Черновик', 'Проект ТИ', 'Проект ТИ')
        self.store.link_redmine_issue(board, 102, 'Открытое ТИ', 'ТИ открыто', 'ТИ открыто',
                                      issue_references={'bugs': ['42']},
                                      approvals=[{'department': 'ОСП', 'status': 'Да'}])
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board)

        def configure(dialog):
            self.assertIsInstance(dialog, ColumnsDialog)
            self.assertEqual(dialog.table.item(1, 3).checkState(), Qt.Checked)
            dialog.table.item(1, 3).setCheckState(Qt.Unchecked)
            return QDialog.Accepted

        with patch.object(QDialog, 'exec_', new=configure):
            window.edit_columns()
        wait_for(lambda: not window.loading and not window.mutating
                 and window.columns_data[1].get('show_ti_details') is False)
        item = window.card_lists[1].item(0)
        self.assertNotIn('Баги', item.toolTip())
        self.assertNotIn('ОСП', item.toolTip())
        task = item.data(Qt.UserRole)
        self.assertTrue(window.can_archive_ti(task))
        self.assertFalse(window.can_archive_ti(window.card_lists[0].item(0).data(Qt.UserRole)))
        window.archive_ti(task)
        wait_for(lambda: not window.loading and not window.mutating and window.card_lists[1].count() == 0)
        self.assertEqual([task['issue_id'] for task in self.store.redmine_tasks(board)], [101])
        window.archive_filter.setChecked(True)
        wait_for(lambda: not window.loading and window.card_lists[1].count() == 1)
        archived = window.card_lists[1].item(0).data(Qt.UserRole)
        self.assertTrue(archived['archived'])
        window.archive_ti(archived)
        wait_for(lambda: not window.loading and not window.mutating and window.card_lists[1].count() == 0)
        window.archive_filter.setChecked(False)
        wait_for(lambda: not window.loading and window.card_lists[1].count() == 1)

    def test_refresh_moves_ti_from_adjacent_departments_to_project_manager(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, call

        adjacent = 'ТИ согласовано со смежными отделами'
        manager = 'ТИ согласовано с РП'
        variant = 'Согласовано с РП'
        self.store.set_redmine_settings('https://redmine.example.test', {manager: adjacent})
        board = self.store.board_action('Разработка / Релиз', column_names=[adjacent, manager])
        for number in (701, 702):
            self.store.link_redmine_issue(board, number, f'Задача #{number}', adjacent, adjacent)
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board and window.card_lists[0].count() == 2)

        client = window.redmine_client = Mock()
        statuses = {701: manager, 702: variant}
        client.issue.get.side_effect = lambda number, **kwargs: SimpleNamespace(
            raw=lambda: {'subject': f'Задача #{number}', 'status': {'id': 5, 'name': statuses[number]}, 'children': []})
        with patch.object(window, 'read_project_kris_progress', return_value=({}, [])):
            window.refresh_ti_button.click()
            wait_for(lambda: not window.loading and not window.mutating and window.card_lists[1].count() == 2)

        self.assertEqual(client.issue.get.call_args_list, [call(701, include='children'), call(702, include='children')])
        client.issue.update.assert_not_called()
        self.assertEqual(window.card_lists[0].count(), 0)
        target = self.store.columns(board)[1]['id']
        self.assertEqual({task['issue_id']: (task['status'], task['column_id']) for task in self.store.redmine_tasks(board)},
                         {number: (status, target) for number, status in statuses.items()})

    def test_ti_card_refresh_requests_only_the_selected_issue(self):
        from importlib.util import find_spec
        from unittest.mock import Mock, call
        from kanban.installation import save_folder
        from kanban.theme import card_refresh_rect

        if not find_spec('redminelib'):
            self.skipTest('python-redmine is optional')
        base = Path(self.tmp.name)
        save_folder(base, self.store.folder)
        (base / 'all_project.json').write_text('{"Разработка": 49}', encoding='utf-8')
        self.store.set_redmine_settings('https://redmine.example.test', {})
        board = self.store.board_action('Разработка / 2.0-218', column_names=['Проект ТИ'])
        for number in (701, 702):
            self.store.link_redmine_issue(board, number, f'Задача #{number}', 'Проект ТИ', 'Проект ТИ')
        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'tester')):
            window = MainWindow(None, installation_base=base)
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board and window.card_lists[0].count() == 2)
        window.redmine_client = Mock()
        cards = window.card_lists[0]
        target = next(cards.item(i) for i in range(cards.count()) if cards.item(i).data(Qt.UserRole)['redmine_id'] == 701)
        sibling = next(cards.item(i) for i in range(cards.count()) if cards.item(i).data(Qt.UserRole)['redmine_id'] == 702)
        issue = {'subject': 'Обновлённая ТИ', 'status': {'name': 'Проект ТИ'}, 'parent': {'id': 700},
                 'custom_fields': [{'name': 'Номер редакции', 'value': '4'}]}
        parent = {'custom_fields': [{'name': 'Рег. номер', 'value': 'ТИ-1228'}]}
        fetch = window.redmine_client.issue.get
        fetch.side_effect = lambda issue_id, **_: Mock(**{'raw.return_value': {700: parent, 701: issue}[issue_id]})
        progress = {'subject': 'ТИ-1228-26 р.4', 'total': 0, 'done': 0}
        with patch('kanban.redmine.read_kris_progress', return_value=({701: progress}, [])), \
                patch.object(window, 'open_task') as opened:
            QTest.mouseClick(cards.viewport(), Qt.LeftButton, pos=card_refresh_rect(cards.visualItemRect(target)).center())
            wait_for(lambda: target.data(Qt.UserRole)['title'] == issue['subject'])
            self.assertEqual(fetch.call_args_list, [call(701, include='children'), call(700)])
            self.assertTrue(target.text().startswith('ТИ-1228р4 #701'))
            self.assertEqual(self.store.redmine_tasks(board, issue_id=701)[0]['issue_references']['ti_number'], 'ТИ-1228р4')
            opened.assert_not_called()
        self.assertIs(window.card_lists[0], cards)
        self.assertGreaterEqual(cards.row(sibling), 0)
        self.assertEqual(sibling.data(Qt.UserRole)['title'], 'Задача #702')

    def test_identification_tab_loads_basis_project_and_shows_linked_ti(self):
        from kanban.installation import save_folder
        from kanban.theme import card_refresh_rect
        base = Path(self.tmp.name)
        save_folder(base, self.store.folder)
        (base / 'all_project.json').write_text('{"Основания": 88}', encoding='utf-8')
        self.store.set_redmine_settings('https://redmine.example.test', {})
        board = self.store.board_action('Разработка / 2.0-218')
        self.grant_all(board)
        self.store.set_redmine_basis_project(board, 'Основания')
        number = 'ТИ(200)-1234-01'
        column = self.store.columns(board)[0]['name']
        title = 'Согласовать изменения в комплекте документации'
        self.store.link_redmine_issue(board, 701, title, column, column,
                                      tracker_name='Редакция к ТИ-701р4',
                                      issue_references={'basis': [number, 'ТИ(200)-1234-04']})
        with patch('kanban.ui.Store', side_effect=lambda folder: Store(folder, 'tester')):
            window = MainWindow(None, installation_base=base)
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board)
        window.project_sections.setCurrentIndex(1)
        page = window.identification_page
        wait_for(lambda: page.refresh_button.isEnabled())
        window.redmine_client = object()
        with patch('kanban.redmine.read_identification_cards', return_value=[
                {'issue_id': 710, 'number': number, 'subject': 'Согласовать спецификацию', 'approval': 'Да', 'status': 'ТИ утверждено',
                 'versions': ['2.0-218 И-01']},
                {'number': 'ТИ(200)-1234-02', 'approval': 'Нет', 'status': 'В работе', 'versions': ['2.0-218 И-02']},
                {'number': 'ТИ(200)-1234-03', 'approval': 'Нет', 'status': 'В работе', 'versions': ['2.0-219 И-01']},
                {'number': 'ТИ(200)-1234-04', 'approval': 'Нет', 'status': 'В работе', 'versions': ['2.0-218 И-01']},
                {'number': 'ТИ(200)-1234-05', 'approval': 'Да', 'status': 'ТИ утверждено', 'versions': ['2.0-218 И-01']},
        ]) as fetch:
            page.refresh_button.click()
            wait_for(lambda: not window.mutating and sum(column.count() for column in page.columns) == 4)
            fetch.assert_called_once_with(window.redmine_client, 88)
        self.assertEqual([column.count() for column in page.columns], [1, 1, 1, 1])
        items = [column.item(0) for column in page.columns]
        self.assertEqual([item.data(Qt.UserRole)['number'] for item in items],
                         ['ТИ(200)-1234-02', 'ТИ(200)-1234-04', 'ТИ(200)-1234-05', number])
        self.assertEqual(items[3].data(Qt.UserRole)['links'], ['ТИ-701р4'])
        self.assertIn('ТИ-701р4', items[3].toolTip())
        self.assertNotIn(title, items[3].toolTip())
        self.assertIn(number + '\nСогласовать спецификацию', items[3].toolTip())
        self.assertIn('Не привязано', items[0].toolTip())
        self.assertFalse(page.grab().isNull())
        next(control for control in page.views.view_controls if control.text() == 'Список').click()
        self.assertIs(page.views.currentWidget(), page.listing)
        window.search.setText('Согласовать спецификацию')
        wait_for(lambda: page.listing.rowCount() == 1)
        self.assertEqual(page.listing.item(0, 0).text(), number)
        window.search.clear()
        wait_for(lambda: page.listing.rowCount() == 4)
        next(control for control in page.views.view_controls if control.text() == 'Доска').click()
        items = [column.item(0) for column in page.columns]
        target_column = page.columns[3]
        page.scroll.ensureWidgetVisible(target_column)
        APP.processEvents()
        previous = items[3].data(Qt.UserRole)
        updated = dict(previous, subject='Проверить спецификацию')
        updated.pop('links')
        updated.pop('link_targets')
        with patch('kanban.redmine.read_identification_card', return_value=updated) as fetch, \
             patch('kanban.redmine.read_identification_cards') as bulk:
            QTest.mouseClick(target_column.viewport(), Qt.LeftButton,
                             pos=card_refresh_rect(target_column.visualItemRect(items[3])).center())
            wait_for(lambda: target_column.item(0).data(Qt.UserRole)['subject'] == updated['subject'])
            fetch.assert_called_once_with(window.redmine_client, 88, previous)
            bulk.assert_not_called()
        self.assertIs(page.columns[0].item(0), items[0])
        self.assertIs(target_column.item(0), items[3])
        with patch.object(window, 'show_redmine_task') as open_ti:
            rect = target_column.visualItemRect(items[3])
            QTest.mouseClick(target_column.viewport(), Qt.LeftButton, pos=rect.topLeft() + QPoint(22, 96))
            self.assertEqual(open_ti.call_args.args[0]['redmine_id'], previous['link_targets'][0]['issue_id'])

    def test_redesigned_workspace_groups_and_message_badges(self):
        names = ['Бэклог', 'В работе', 'На проверке', 'Готово']
        board = self.store.board_action('Разработка / Релиз платформы', column_names=names)
        self.grant_all(board)
        cols = self.store.columns(board)
        labels = ['Frontend', 'Спринт 4']
        titles = ['Обновить форму регистрации пользователей', 'Добавить поиск по проектам',
                  'Проверить адаптивную вёрстку отчётов', 'Подготовить документацию API']
        tasks = []
        for i, title in enumerate(titles):
            tasks.append(self.store.save_task(dict(board_id=board, column_id=cols[i]['id'], title=title,
                priority='Срочный' if i == 0 else 'Обычный', labels=labels,
                assignees=[self.store.login], due_date='2026-12-20',
                checklist=[dict(text='Проверка', done=1), dict(text='Согласование', done=0)])))
        colleague = Store(self.store.folder, 'designer')
        for i in range(4):
            colleague.comment(tasks[0]['id'], 'Обсуждение макета {}'.format(i+1))
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and w.board_tabs.count() == 2)
        w.board_tabs.setCurrentIndex(1)
        wait_for(lambda: not w.loading and len(w.card_lists) == 4)
        roots = [w.board_tree.topLevelItem(i) for i in range(w.board_tree.topLevelItemCount())]
        self.assertEqual([root.text(0) for root in roots], ['Рабочие доски', 'Проекты', 'Личное'])
        projects = roots[1]
        group = projects.child(0)
        self.assertEqual(group.text(0), 'Разработка')
        self.assertEqual(group.child(0).text(0), 'Релиз платформы')
        self.assertIs(w.board_tree.currentItem(), group.child(0))
        w.update_board_badges({board: {'chat': 2, 'tasks': 1, 'total': 3}})
        self.assertEqual([node.text(1) for node in (projects, group, group.child(0))], ['3', '3', '3'])
        self.assertTrue(w.card_lists[0].item(0).data(Qt.UserRole)['unread_count'] >= 4)
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        w.grab().save(str(evidence / 'teamsync-new-workspace.png'))

    def test_desktop_sidebar_views_and_split_chat(self):
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and bool(w.card_lists))
        self.assertEqual(w.sidebar.width(), 240)
        self.assertFalse(w.board_tabs.isVisible())
        self.assertFalse(w.pages.tabBar().isVisible())
        w.view_switch.setCurrentIndex(w.pages.indexOf(w.list_view))
        wait_for(lambda: w.list_view.isVisible() and not w.loading and w.list_view.table.rowCount() == 1)
        w.pages.setCurrentWidget(w.gantt_view)
        wait_for(lambda: not w.loading and w.gantt_view.table.rowCount() == 1)
        w.view_switch.setCurrentIndex(0)
        w.collapse_button.click()
        self.assertEqual(w.sidebar.width(), 64)
        w.collapse_button.click()
        self.assertEqual(w.sidebar.width(), 240)
        self.assertEqual(w.board_tree.topLevelItem(0).childCount(), 1)
        self.assertEqual(w.list_view.table.rowCount(), 1)
        self.assertEqual(w.gantt_view.table.rowCount(), 1)
        colleague = Store(self.store.folder, 'colleague')
        colleague.comment(self.result['id'], 'Непрочитанное сообщение')
        d = self.dialog()
        self.assertTrue(d.chat_page.isVisible())
        self.assertTrue(d.tabs.isVisible())
        wait_for(lambda: self.store.detail(self.result['id'])['unread_count'] == 0)
        self.assertNotIn('Создание', d.comments.toPlainText())
        self.assertIn('Создание', d.history.toPlainText())
        self.assertIn('Непрочитанное сообщение', d.comments.toPlainText())
        d.title.setText('Черновик')
        d.comment_text.setPlainText('Неотправленное')
        d.refresh_extras()
        wait_for(lambda: not d.jobs)
        self.assertEqual(d.title.text(), 'Черновик')
        self.assertEqual(d.comment_text.toPlainText(), 'Неотправленное')
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        d.tabs.setCurrentIndex(0)
        d.grab().save(str(evidence / 'desktop-split-chat-linux.png'))
        d.resize(900, 750)
        APP.processEvents()
        self.assertEqual(d.task_splitter.orientation(), Qt.Vertical)
        d.grab().save(str(evidence / 'desktop-chat-narrow-linux.png'))
        w.pages.setCurrentWidget(w.gantt_view)
        w.grab().save(str(evidence / 'desktop-gantt-linux.png'))
        boundary = self.store.tasks(self.bid)
        boundary[0]['due_date'] = '9999-12-31'
        w.gantt_view.update_data(boundary, self.columns)
        self.assertEqual(w.gantt_view.table.rowCount(), 1)

    def test_top_board_tabs_and_personal_tasks_across_boards(self):
        import getpass
        login = getpass.getuser()
        second = self.store.board_action('Вторая доска')
        self.grant_all(second)
        second_columns = self.store.columns(second)
        own = self.store.save_task(dict(board_id=second, column_id=second_columns[0]['id'], title='Личная задача', assignees=[login]))
        self.store.save_task(dict(board_id=second, column_id=second_columns[0]['id'], title='Чужая задача', assignees=['another']))
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and w.board_tabs.count() == 2)
        self.assertFalse(w.boards_list.isVisible())
        self.assertEqual(w.my_tasks.tasks, [])
        w.pages.setCurrentWidget(w.my_tasks)
        self.assertTrue(w.my_tasks.isVisible())
        wait_for(lambda: not w.loading and len(w.my_tasks.tasks) == 1)
        self.assertEqual(w.my_tasks.tasks[0]['id'], own['id'])
        w.my_tasks.search.setText('Чужая')
        self.assertEqual(w.my_tasks.table.rowCount(), 0)
        w.my_tasks.search.clear()
        next(control for control in w.my_tasks.views.view_controls if control.text() == 'Доска').click()
        cards = w.my_tasks.card_lists[second_columns[0]['name']]
        self.assertEqual(cards.count(), 1)
        self.assertIn('Вторая доска', cards.item(0).text())
        self.assertFalse(cards.dragEnabled())
        w.my_tasks.search.setText('Чужая')
        self.assertFalse(w.my_tasks.card_lists)
        w.my_tasks.search.clear()
        cards = w.my_tasks.card_lists[second_columns[0]['name']]
        cards.setCurrentRow(0)
        QTest.keyClick(cards, Qt.Key_Return)
        wait_for(lambda: bool(w.dialogs) and not w.jobs)
        dialog = next(iter(w.dialogs))
        wait_for(lambda: not dialog.jobs)
        self.assertEqual(dialog.data['board_id'], second)
        self.assertEqual(dialog.columns[0]['id'], second_columns[0]['id'])
        dialog.close()
        w.board_tabs.setCurrentIndex(1)
        wait_for(lambda: not w.loading and w.columns_data[0]['board_id'] == second)
        self.assertEqual(w.board_id, second)
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        w.pages.setCurrentWidget(w.my_tasks)
        w.grab().save(str(evidence / 'my-tasks-linux.png'))

    def test_refined_task_history_and_chat(self):
        from kanban.presentation import comments_html, history_html
        from PyQt5.QtWidgets import QLabel
        self.store.comment(self.result['id'], '<b>Первое</b>')
        colleague = Store(self.store.folder, 'colleague')
        colleague.comment(self.result['id'], 'Ответ коллеги')
        d = self.dialog()
        self.assertTrue(d.column.isVisible())
        self.assertNotIn('Переместить в…', [label.text() for label in d.findChildren(QLabel)])
        comments = self.store.detail(self.result['id'])['comments']
        markup = comments_html(comments, 'tester')
        self.assertIn('Вы', markup)
        self.assertIn('&lt;b&gt;Первое&lt;/b&gt;', markup)
        self.assertLess(markup.index('Первое'), markup.index('Ответ коллеги'))
        entries = [dict(id=2, created_at='2026-01-02T12:00:00Z', author='Второй', operation='Комментарий', changes='{}'),
                   dict(id=1, created_at='2026-01-01T12:00:00Z', author='Первый', operation='Комментарий', changes='{}')]
        history = history_html(entries)
        self.assertLess(history.index('Первый'), history.index('Второй'))
        d.tabs.setCurrentIndex(0)
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        d.grab().save(str(evidence / 'chat-linux.png'))

    def test_statistics_charts_segments_empty_and_themes(self):
        from kanban.statistics import StatisticsPage
        from kanban.theme import apply_theme
        page = StatisticsPage()
        self.windows.append(page)
        page.resize(980, 900)
        tasks = []
        for index in range(12):
            tasks.append(dict(column_id=self.columns[index % 5]['id'],
                completed_at='2026-01-01' if index < 4 else None,
                due_date='2000-01-01' if index < 7 else None,
                assignees=['ivanov'] if index % 2 else ['petrov'],
                assignee_names=['Иванов Иван' if index % 2 else 'Петров Пётр']))
        page.update_data(tasks, self.columns)
        segments = page.completion_chart.rows
        self.assertEqual([row[1][0][0] for row in segments], [4, 5, 3])
        self.assertEqual(page.completion_chart.center, '33%')
        self.assertEqual(sum(row[1][0][0] for row in page.column_chart.rows), 12)
        for row in page.member_chart.rows:
            self.assertTrue(all(v >= 0 for v, color in row[1]))
            self.assertEqual(sum(v for v, color in row[1]), 6)
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        evidence.mkdir(parents=True, exist_ok=True)
        page.show()
        try:
            for dark in (False, True):
                apply_theme(APP, dark)
                APP.processEvents()
                page.grab().save(str(evidence / ('charts-dark-linux.png' if dark else 'charts-light-linux.png')))
                self.assertTrue(page.member_chart.grab().save(str(evidence / ('load-dark-linux.png' if dark else 'load-light-linux.png'))))
            page.update_data([], self.columns)
            self.assertEqual(page.completion_chart.center, '0%')
            self.assertFalse(page.member_chart.rows)
            page.resize(650, 650)
            APP.processEvents()
            page.grab().save(str(evidence / 'charts-empty-linux.png'))
        finally:
            apply_theme(APP, False)

    def test_refresh_during_drag_and_inflight_response(self):
        from kanban.ui import QDrag
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and len(w.card_lists) == 5)
        w.timer.stop()
        source = w.card_lists[0]
        source.setCurrentRow(0)
        old_board = w.scroll.widget()
        pending = []
        with patch.object(w, 'work', side_effect=lambda read, done: pending.append((read, done))):
            w.refresh()
        read, done = pending[0]
        stale = read()
        def drag_loop(*args):
            self.assertTrue(w.drag_active)
            w.refresh()
            done(stale, None)
            APP.processEvents()
            self.assertIs(w.scroll.widget(), old_board)
            self.assertFalse(sip.isdeleted(source))
            w.move_task(self.result['id'], self.columns[1]['id'])
            wait_for(lambda: not w.mutating)
            self.assertIs(w.scroll.widget(), old_board)
            self.assertEqual(source.count(), 1)
            return Qt.MoveAction
        with patch.object(QDrag, 'exec_', side_effect=drag_loop):
            source.startDrag(Qt.MoveAction)
        wait_for(lambda: not w.loading and not w.debounce.isActive() and w.card_lists[1].count() == 1)
        self.assertFalse(w.drag_active)
        self.assertEqual(self.store.detail(self.result['id'])['column_id'], self.columns[1]['id'])

    def test_board_switch_hides_the_old_board_until_the_selected_board_loads(self):
        other = self.store.board_action('Проект / Версия', column_names=['Проект ТИ'])
        self.grant_all(other)
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
        self.windows.append(window)
        window.show()
        wait_for(lambda: not window.loading and window.board_id == self.bid)
        window.timer.stop()
        old_column = window.card_lists[0]
        pending = []
        work = window.work

        def capture_board(read, done, **options):
            if read.__qualname__ == 'MainWindow.refresh.<locals>.read':
                pending.append((read, done))
            else:
                work(read, done, **options)

        with patch.object(window, 'work', side_effect=capture_board):
            window.refresh()
            old_read, old_done = pending.pop()
            window.select_tree_board(window.board_items[other], 0)
            self.assertTrue(window.board_loading_sphere.isVisible())
            self.assertFalse(old_column.isVisible())
            old_done(old_read(), None)
            self.assertTrue(window.board_loading_sphere.isVisible())
            wait_for(lambda: len(pending) == 1)
            _, failed = pending.pop()
            failed(None, OSError('Тестовая ошибка'))
            self.assertFalse(window.board_loading_sphere.isVisible())
            self.assertFalse(old_column.isVisible())
            self.assertIn('Не удалось загрузить', window.board_loading_message.text())
            window.refresh()
            self.assertTrue(window.board_loading_sphere.isVisible())
            read, done = pending.pop()
            done(read(), None)
        self.assertEqual(window.board_id, other)
        self.assertIs(window.board_content.currentWidget(), window.pages)
        self.assertFalse(window.board_loading_sphere.isVisible())
        self.assertEqual(len(window.card_lists), 1)

    def test_sppi_saves_share_one_pending_board_refresh(self):
        window = MainWindow(str(self.store.folder))
        self.windows.append(window)
        wait_for(lambda: not window.loading and window.board_id == self.bid)
        window.timer.stop()
        window.debounce.stop()
        window.mutating = True
        try:
            with patch.object(window.debounce, 'start', wraps=window.debounce.start) as schedule:
                for _ in range(20):
                    window.refresh_sppi_board(self.bid)
                self.assertEqual(schedule.call_count, 1)
                self.assertTrue(window.sppi_view_dirty)
                self.assertTrue(window.debounce.isActive())
        finally:
            window.mutating = False
            window.debounce.stop()

    def test_unchanged_refresh_preserves_widgets_and_cancelled_drag(self):
        from kanban.ui import QDrag
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and len(w.card_lists) == 5)
        source = w.card_lists[0]
        source.setCurrentRow(0)
        board = w.scroll.widget()
        w.refresh()
        wait_for(lambda: not w.loading)
        self.assertIs(w.scroll.widget(), board)
        with patch.object(QDrag, 'exec_', side_effect=lambda *args: (w.refresh(), Qt.IgnoreAction)[1]):
            source.startDrag(Qt.MoveAction)
        wait_for(lambda: not w.loading and not w.debounce.isActive())
        self.assertIs(w.scroll.widget(), board)
        self.assertEqual(source.count(), 1)
        self.assertFalse(w.drag_active)

    def test_notification_poll_on_every_page(self):
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and bool(w.card_lists))
        colleague = Store(self.store.folder, 'colleague')
        for page in range(w.pages.count()):
            w.pages.setCurrentIndex(page)
            wait_for(lambda: not w.loading and not w.notifications.loading)
            colleague.team_send('Сообщение {}'.format(page), board_id=self.bid)
            w.notifications.poll()
            wait_for(lambda: not w.notifications.loading)
            self.assertEqual(w.notification_button.text(), str(page + 1))

    def test_project_alignment_and_board_chat_readers_inside_window(self):
        from PyQt5.QtWidgets import QListWidget, QMenu

        project = self.store.board_action('Разработка / ' + 'Очень длинное название доски ' * 10)
        self.grant_all(project)
        message = self.store.team_send('Контекст сообщения', board_id=project)
        colleague = Store(self.store.folder, 'colleague')
        colleague.team_mark_read(message, project)
        with patch('kanban.ui.Store', return_value=self.store):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.resize(900, 600)
            w.show()
            wait_for(lambda: not w.loading and project in w.board_items)
        w.select_tree_board(w.board_items[project], 0)
        wait_for(lambda: not w.loading and w.project_sections_board == project)
        bar = w.project_sections.tabBar()
        left = bar.mapTo(w, bar.tabRect(0).topLeft()).x()
        self.assertEqual(left, w.assignee_filter.mapTo(w, QPoint()).x())
        self.assertEqual(left, w.card_lists[0].parentWidget().mapTo(w, QPoint()).x())
        chat = w.messenger
        chat.open_chat()
        wait_for(lambda: message in chat.message_tables.values())
        APP.processEvents()
        self.assertTrue(w.centralWidget().geometry().contains(chat.geometry()))
        self.assertLess(chat.geometry().bottom(), w.workspace_footer.mapTo(w, QPoint()).y())
        self.assertTrue(chat.title_label.text().endswith('…'))

        def context(menu, _position):
            action = next(action for action in menu.actions() if action.text() == 'Кто прочитал…')
            action.trigger()

        opened = []

        def readers(dialog):
            listing = dialog.findChild(QListWidget)
            opened.extend(listing.item(i).text() for i in range(listing.count()))
            return QDialog.Rejected

        cursor = chat.timeline.textCursor()
        cursor.setPosition(next(key for key, value in chat.message_tables.items() if value == message))
        with patch.object(QMenu, 'exec_', new=context), patch.object(QDialog, 'exec_', new=readers):
            chat.message_menu(chat.timeline.cursorRect(cursor).center())
            wait_for(lambda: not w.jobs)
        self.assertEqual(opened, ['colleague'])

    def test_bug_analysis_report_manually_marks_comments_and_exports_one_row_per_bug(self):
        import csv
        from datetime import date
        from kanban.bug_report import BugAnalysisReport

        dialog = BugAnalysisReport()
        self.windows.append(dialog)
        dialog.show()
        self.assertFalse(dialog.export.isEnabled())
        base = {'bug': '17', 'title': 'Задача', 'product': 'Проект', 'author': 'colleague',
                'stamp': '2026-10-10T11:10:00Z', 'text': 'Проверил сценарий', 'url': 'https://bugs.test/show_bug.cgi?id=17#c1'}
        long_comment = 'Повторная проверка\n' + 'log' * 300
        dialog.set_results([dict(base, id=1), dict(base, id=2, text=long_comment, url=base['url'][:-1] + '2'),
                            dict(base, id=3, bug='21')], date(2026, 10, 1), date(2026, 10, 31), 'UTC')
        self.assertEqual(dialog.table.rowCount(), 2)
        self.assertEqual(dialog.table.item(0, 2).text(), '2')

        def details():
            content = dialog.comments.widget()
            return [label.text() for label in content.findChildren(QLabel)] + [
                body.toPlainText() for body in content.findChildren(QTextEdit)]

        def mark(comment, value):
            combo = dialog.comments.widget().findChildren(QComboBox)[comment]
            combo.setCurrentIndex(value)
            combo.activated.emit(value)

        self.assertIn('Проверил сценарий', details())
        self.assertIn(long_comment, details())
        self.assertTrue(any('colleague · 10.10.2026 в 11:10' in label for label in details()))
        APP.processEvents()
        long_body = dialog.comments.widget().findChildren(QTextEdit)[1]
        self.assertGreater(long_body.height(), long_body.fontMetrics().height() * 3)
        self.assertEqual(long_body.horizontalScrollBar().maximum(), 0)
        self.assertEqual(long_body.verticalScrollBar().maximum(), 0)
        mark(0, 1)
        mark(1, 1)
        self.assertEqual(dialog.table.item(0, 3).text(), '2')
        dialog.table.setFocus()
        QTest.keyClick(dialog.table, Qt.Key_Down)
        self.assertEqual(dialog.comments_title.text(), 'Комментарии к багу #21')
        self.assertNotIn(long_comment, details())
        mark(0, 2)
        QTest.keyClick(dialog.table, Qt.Key_Up)
        self.assertEqual([combo.currentIndex() for combo in dialog.comments.widget().findChildren(QComboBox)], [1, 1])
        path = Path(self.tmp.name) / 'analysis.csv'
        with patch.object(QFileDialog, 'getSaveFileName', return_value=(str(path), 'CSV')):
            dialog.export.click()
        with path.open(encoding='utf-8-sig', newline='') as source:
            rows = list(csv.reader(source, delimiter=';'))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][0], '17')
        self.assertIn('#c1', rows[1][5])
        self.assertIn('#c2', rows[1][5])

    def test_project_bug_report_fetches_from_summary_with_existing_session(self):
        from datetime import date
        from kanban.bug_report import BugAnalysisReport
        from kanban.bugzilla import BugzillaEmployees

        project = self.store.board_action('Разработка / 2.0')
        config = {'url': 'https://bugs.test', 'domain': 'example.test'}
        self.store.set_connection_settings(bugzilla_config=config)
        with patch('kanban.ui.Store', return_value=self.store):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.show()
            wait_for(lambda: not w.loading and project in w.board_items)
        w.installation_base = Path(self.tmp.name)
        (w.installation_base / 'employees.json').write_text('["redmine_user"]', encoding='utf-8')
        (w.installation_base / 'employees_bugs.json').write_text(
            '["colleague", {"login": "designer", "assign_only": true}]', encoding='utf-8')
        w.select_tree_board(w.board_items[project], 0)
        wait_for(lambda: not w.loading and w.project_sections_board == project)
        w.project_sections.setCurrentWidget(w.project_summary)
        wait_for(lambda: not w.loading and not w.jobs)
        w.bugzilla_session = (config['url'], 'tester@example.test', 'test-password')
        rows = [{'bug': '17', 'id': 47, 'title': 'Баг в отчёте', 'product': 'Разработка', 'author': 'colleague',
                 'stamp': '2026-10-05T12:00:00Z', 'text': 'Результат проверки', 'url': 'https://bugs.test/show_bug.cgi?id=17'}]

        def review(dialog):
            dialog.show()
            dialog.start.set_value('2026-10-01')
            dialog.end.set_value('2026-10-31')
            dialog.fetch.click()
            wait_for(lambda: dialog.rows == rows)
            self.assertEqual(dialog.comments.widget().findChild(QTextEdit).toPlainText(), 'Результат проверки')
            return QDialog.Rejected

        with patch.object(BugAnalysisReport, 'exec_', new=review), \
                patch('kanban.bugzilla.department_comments', return_value=rows) as load:
            report = next(button for button in w.project_summary.findChildren(QPushButton)
                          if button.text() == 'Отчёт по анализу багов')
            report.click()
            self.assertEqual(load.call_args.args[:6],
                             (config['url'], 'Разработка', BugzillaEmployees(('colleague',), ('designer',)), config['domain'],
                              date(2026, 10, 1), date(2026, 10, 31)))
            self.assertEqual(load.call_args.kwargs['login'], 'tester@example.test')

    def test_project_summary_filters_only_summary_and_shows_errors_and_status_details(self):
        board = self.store.board_action('Разработка / 2.0-218')
        column = self.store.columns(board)[0]['name']
        self.store.link_redmine_issue(board, 101, 'Открытое ТИ', 'ТИ открыто', column,
                                      issue_references={'summary': {'created_at': '2026-02-01', 'assignee': 'Анна'}})
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.store.set_connection_settings(bugzilla_config=config)
        self.store.save_bugzilla_cards(board, config, {
            '10': {'id': 10, 'creation_time': '2026-04-30', 'status': 'NEW', 'assigned_to': 'colleague@example.test'},
            '11': {'id': 11, 'creation_time': '2026-04-30', 'status': 'CLOSED', 'assigned_to': 'colleague@example.test'},
            '12': {'id': 12, 'creation_time': '2026-03-01', 'status': 'REOPENED', 'assigned_to': 'other@example.test'},
            '13': {'id': 13, 'status': 'NEW'},
        })
        with patch('kanban.ui.Store', return_value=self.store):
            w = MainWindow(str(self.store.folder))
            self.windows.append(w)
            w.resize(900, 620)
            w.show()
            wait_for(lambda: board in w.board_items and not w.loading)
        w.installation_base = Path(self.tmp.name)
        employees = w.installation_base / 'employees_bugs.json'
        employees.write_text('["colleague", "other", {"login": "other", "assign_only": true}]', encoding='utf-8')
        w.timer.stop()
        w.select_tree_board(w.board_items[board], 0)
        wait_for(lambda: not w.loading and w.project_sections_board == board)
        page = w.project_summary
        w.project_sections.setCurrentWidget(page)
        wait_for(lambda: page.scroll.isVisible() and not w.loading and not w.debounce.isActive())
        self.assertEqual(page.period, (None, None))
        self.assertEqual([row[2] for row in page.bug_months.rows], ['0', '0', '1'])
        self.assertTrue(page.undated.isVisible())
        page.details_button.click()
        self.assertEqual([page.details.horizontalHeaderItem(i).text() for i in range(page.details.columnCount())],
                         ['Исполнитель', 'Всего', 'NEW'])
        self.assertEqual([page.details.item(0, i).text() for i in range(3)], ['colleague@example.test', '1', '1'])
        self.assertIn('Без даты создания · ТИ: 0 · Баги: 0', page.undated.text())
        with patch.object(self.store, 'board_snapshot', wraps=self.store.board_snapshot) as board_read:
            page.start.set_value('2026-04-30')
            page.end.set_value('2026-04-30')
            page.apply_button.click()
            wait_for(lambda: not w.jobs)
            self.assertIn('ТИ: 0 · Баги: 1', page.hint.text())
            self.assertEqual([row[2] for row in page.bug_months.rows], ['1'])
            page.end.set_value('2026-04-29')
            page.apply_button.click()
            self.assertTrue(page.period_error.isVisible())
            self.assertEqual(page.period, ('2026-04-30', '2026-04-30'))
            self.assertEqual([row[2] for row in page.bug_months.rows], ['1'])
            page.reset_button.click()
            wait_for(lambda: not w.jobs)
            self.assertIn('Весь период · ТИ: 1 · Баги: 1', page.hint.text())
            self.assertFalse(page.period_error.isVisible())
            self.assertEqual(page.period, (None, None))
            board_read.assert_not_called()
        with patch.object(self.store, 'project_summary_data', side_effect=OSError('Общая папка недоступна')):
            page.apply_button.click()
            self.assertIn('Загрузка', page.hint.text())
            wait_for(lambda: 'Не удалось загрузить сводку' in page.hint.text())
            self.assertFalse(page.scroll.isVisible())
        page.apply_button.click()
        wait_for(page.scroll.isVisible)
        employees.write_text('["other"]', encoding='utf-8')
        page.apply_button.click()
        wait_for(lambda: 'ТИ: 1 · Баги: 1' in page.hint.text())
        self.assertEqual(page.bug_people.rows[0][0], 'other@example.test')
        employees.unlink()
        page.apply_button.click()
        wait_for(lambda: 'employees_bugs.json' in page.hint.text())
        self.assertIn('ТИ: 1 · Баги: 0', page.hint.text())

    def test_uot_exclusion_settings_save_and_restore_checkboxes(self):
        from PyQt5.QtWidgets import QListWidget

        person = Store(self.store.folder, 'colleague').profile()
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and window.permissions.get('admin'))

        def select(dialog, save, expected):
            checklist = dialog.findChild(QListWidget)
            colleague = next(checklist.item(i) for i in range(checklist.count())
                             if checklist.item(i).data(Qt.UserRole) == person['id'])
            self.assertIn(person['login'], colleague.text())
            self.assertEqual(colleague.checkState(), expected)
            colleague.setCheckState(Qt.Checked if save else Qt.Unchecked)
            return QDialog.Accepted if save else QDialog.Rejected

        with patch.object(QDialog, 'exec_', new=lambda dialog: select(dialog, True, Qt.Unchecked)):
            window.edit_uot_exclusions()
            wait_for(lambda: not window.jobs and not window.loading and not window.mutating)
        self.assertEqual(self.store.uot_exclusion_settings()[1], {person['id']})
        with patch.object(QDialog, 'exec_', new=lambda dialog: select(dialog, False, Qt.Checked)):
            window.edit_uot_exclusions()
            wait_for(lambda: not window.jobs)
        self.assertEqual(self.store.uot_exclusion_settings()[1], {person['id']})

    def test_uot_admin_and_manager_import_and_employee_read_only_view(self):
        from importlib.util import find_spec
        from types import SimpleNamespace
        from unittest.mock import Mock
        from kanban.uot import UotCard, UotTaskDialog, uot_kind

        if not find_spec('redminelib'):
            self.skipTest('python-redmine is optional')
        from redminelib.exceptions import ForbiddenError, ResourceNotFoundError

        url = 'https://redmine.example.test'
        self.store.set_redmine_settings(url, {})
        employee = Store(self.store.folder, 'colleague')
        self.store.set_role(employee.profile()['id'], 'employee')
        self.store.save_user('colleague', 'Петров Иван', employee.profile()['id'])
        self.store.save_user('tester', 'Анна Соколова', self.store.profile()['id'])

        def open_uot(store):
            with patch('kanban.ui.Store', return_value=store):
                window = MainWindow(str(store.folder))
                self.windows.append(window)
                window.resize(900, 620)
                window.show()
                wait_for(lambda: not window.loading and window.uot_item is not None)
            self.assertEqual(window.uot_item.parent().text(0), 'Личное')
            window.select_tree_board(window.uot_item, 0)
            wait_for(lambda: not window.loading and window.pages.currentWidget() is window.uot_page)
            self.assertEqual(window.board_title.text(), 'УОТ')
            self.assertFalse(window.new_task_button.isVisible())
            return window

        admin = open_uot(self.store)
        self.assertFalse(admin.uot_refresh_button.isEnabled())
        with patch('kanban.ui.QInputDialog.getText', return_value=('42', True)):
            admin.edit_uot_project()
            wait_for(admin.uot_refresh_button.isEnabled)
        client = admin.redmine_client = Mock()
        def user(uid):
            if uid == 3:
                raise ResourceNotFoundError()
            if uid == 4:
                raise ForbiddenError()
            data = ({'login': 'different', 'firstname': 'Анна', 'lastname': 'Соколова'} if uid == 1
                    else {'login': 'tester', 'firstname': 'Иван', 'lastname': 'Петров'})
            return SimpleNamespace(raw=lambda: data)

        client.user.get.side_effect = user
        issues = [
            {'id': 101, 'project': {'id': 42}, 'assigned_to': {'id': 1}, 'subject': 'Задача администратора',
             'start_date': '2026-12-15', 'due_date': '2026-12-16'},
            {'id': 102, 'project': {'id': 42}, 'assigned_to': {'id': 2}, 'subject': 'Задача сотрудника',
             'status': {'name': 'В работе'}, 'due_date': '2026-12-10', 'priority': {'name': 'Высокий'},
             'start_date': '2026-12-10', 'created_on': '2026-11-25T10:00:00Z',
             'tracker': {'name': 'Проверка'},
             'description': 'Подробное описание из Redmine\n## Цель: проверить выгрузку\nШаги\nОткрыть задачу',
             'done_ratio': 35},
            {'id': 103, 'project': {'id': 88}, 'assigned_to': {'id': 2}, 'subject': 'Чужой проект'},
            {'id': 104, 'project': {'id': 42}, 'assigned_to': {'id': 3}, 'subject': 'Задача группы'},
            {'id': 105, 'project': {'id': 42}, 'subject': 'Задача без исполнителя'},
            {'id': 106, 'project': {'id': 42}, 'assigned_to': {'id': 4}, 'subject': 'Исполнитель недоступен'},
            {'id': 107, 'project': {'id': 42}, 'assigned_to': {'id': 5}, 'subject': 'Аннулированная задача',
             'status': {'name': '  АННУЛИРОВАНО  '}},
            {'id': 100, 'project': {'id': 42}, 'assigned_to': {'id': 2}, 'subject': 'Длинный заголовок ' * 15,
             'status': {'name': 'На проверке'}, 'due_date': '2026-12-20'},
        ]
        client.issue.filter.return_value = [SimpleNamespace(raw=lambda row=row: row) for row in issues]
        QTest.mouseClick(admin.uot_refresh_button, Qt.LeftButton)
        wait_for(lambda: not admin.loading and 'без статуса' in admin.uot_board.columns)
        self.assertIn('Пропущено без однозначного исполнителя: 2', admin.status.text())
        client.issue.filter.assert_called_once_with(project_id=42, status_id='*', include='relations')
        client.group.get.assert_not_called()
        self.assertEqual([call.args for call in client.user.get.call_args_list], [(1,), (2,), (3,), (4,)])
        self.assertIs(admin.uot_views.currentWidget(), admin.uot_board)
        self.assertIn('#101', admin.uot_board.columns['без статуса'][1].item(0).text())
        next(button for button in admin.uot_views.view_controls if button.text() == 'Список').click()
        self.assertEqual(admin.uot_list.item(0, 0).text(), '#101')
        reader = open_uot(employee)
        self.assertFalse(reader.uot_refresh_button.isVisible())
        cards = reader.uot_board.columns['в работе'][1]
        self.assertEqual(cards.count(), 1)
        self.assertEqual(cards.item(0).data(Qt.UserRole)['id'], 102)
        self.assertIsInstance(cards.itemDelegate(), UotCard)
        self.assertEqual(uot_kind(cards.item(0).data(Qt.UserRole)), 'Проверить')
        self.assertIn('Начало: 10.12.2026', cards.item(0).toolTip())
        self.assertIn('Иван Петров', cards.item(0).text())
        self.assertIn('Высокий', cards.item(0).text())
        self.assertEqual(cards.counter.text(), '1')
        self.assertFalse(cards.dragEnabled())
        review_card = reader.uot_board.columns['на проверке'][1].item(0)
        self.assertIn(issues[-1]['subject'], review_card.toolTip())
        self.assertIn('20.12.2026', review_card.toolTip())
        QTest.mouseClick(cards.viewport(), Qt.LeftButton, pos=cards.visualItemRect(cards.item(0)).center())
        wait_for(lambda: isinstance(reader.detail_windows.get(('uot', None, 102)), UotTaskDialog))
        detail = reader.detail_windows.get(('uot', None, 102))
        body = next(field for field in detail.findChildren(QPlainTextEdit) if field.accessibleName() == 'Описание')
        self.assertTrue(body.isReadOnly())
        self.assertFalse(body.isVisible())
        self.assertIn('проверить выгрузку', [label.text() for label in detail.findChildren(QLabel)])
        next(button for button in detail.findChildren(QPushButton) if button.text() == 'Исходный текст Redmine').click()
        self.assertTrue(body.isVisible())
        self.assertEqual(body.toPlainText(), issues[1]['description'])
        next(button for button in detail.findChildren(QPushButton) if button.text() == 'Копировать описание').click()
        self.assertEqual(APP.clipboard().text(), issues[1]['description'])
        self.assertIn('35%', [label.text() for label in detail.findChildren(QLabel)])
        with patch('kanban.ui.QDesktopServices.openUrl', return_value=True) as open_url:
            next(button for button in detail.findChildren(QPushButton) if button.text() == 'Открыть в Redmine').click()
            self.assertEqual(open_url.call_args.args[0].toString(), url + '/issues/102')
        reader.open_uot_task(review_card.data(Qt.UserRole)['id'])
        second_uot = ('uot', None, review_card.data(Qt.UserRole)['id'])
        wait_for(lambda: second_uot in reader.detail_windows)
        self.assertTrue(detail.isVisible())
        self.assertIsNone(APP.activeModalWidget())
        reader.detail_windows[second_uot].close()
        self.assertTrue(detail.isVisible())
        detail.close()
        next(button for button in reader.uot_views.view_controls if button.text() == 'Список').click()
        self.assertEqual(reader.uot_list.rowCount(), 2)
        self.assertEqual([reader.uot_list.item(0, col).text() for col in range(4)],
                         ['#102', 'Задача сотрудника', 'В работе', '10.12.2026'])
        self.assertEqual(reader.uot_list.editTriggers(), QTableWidget.NoEditTriggers)
        reader.uot_list.setCurrentCell(0, 0)
        QTest.keyClick(reader.uot_list, Qt.Key_Return)
        wait_for(lambda: isinstance(reader.detail_windows.get(('uot', None, 102)), UotTaskDialog))
        reader.detail_windows.get(('uot', None, 102)).close()
        next(button for button in reader.uot_views.view_controls if button.text() == 'Диаграмма Ганта').click()
        chart = reader.uot_timeline
        chart.date.editor.setDate(QDate(2026, 12, 10))
        self.assertEqual(chart.first, QDate(2026, 12, 7))
        self.assertEqual(chart.grid.days, 28)
        self.assertEqual(chart.grid.step, 1)
        self.assertEqual([bar[:2] for bar in chart.grid.bars], [(3, 4), (13, 14)])
        self.assertIn('10.12.2026', chart.grid.bars[0][-1].toolTip())
        self.assertTrue(chart.grid.bars[0][-1].toolTip().endswith('В работе'))
        self.assertIsNone(chart.unscheduled)
        APP.processEvents()
        titles = [button for button in chart.findChildren(QPushButton) if button.objectName() == 'UotTimelineTask']
        for title, (*_, bar) in zip(titles, chart.grid.bars):
            title_middle = title.mapToGlobal(title.rect().center()).y()
            bar_middle = bar.mapToGlobal(bar.rect().center()).y()
            self.assertLessEqual(abs(title_middle - bar_middle), 1)
        next(button for button in chart.findChildren(QPushButton) if button.text() == '12 недель').click()
        self.assertEqual(chart.grid.step, 7)
        self.assertEqual(chart.grid.days, 84)
        next(button for button in chart.findChildren(QPushButton)
             if button.accessibleName() == 'Следующий период').click()
        self.assertEqual(chart.first, QDate(2027, 3, 1))
        self.assertIsNone(chart.grid)
        self.assertIn('Задач за пределами периода: 2', [label.text() for label in chart.findChildren(QLabel)])
        chart.date.editor.setDate(QDate(2026, 12, 10))
        reader.uot_search.setText('#100')
        self.assertEqual(len(chart.grid.bars), 1)
        self.assertTrue(chart.grid.bars[0][-1].accessibleName().startswith('#100'))
        reader.uot_kind.setCurrentText('Проверить')
        self.assertIsNone(chart.grid)
        reader.uot_search.clear()
        self.assertEqual(len(chart.grid.bars), 1)
        self.assertTrue(chart.grid.bars[0][-1].accessibleName().startswith('#102'))
        reader.uot_kind.setCurrentIndex(0)
        QTest.keyClick(chart.grid.bars[0][-1], Qt.Key_Space)
        wait_for(lambda: isinstance(reader.detail_windows.get(('uot', None, 102)), UotTaskDialog))
        reader.detail_windows.get(('uot', None, 102)).close()
        self.store.set_redmine_settings(url, {'Завершено в Redmine': 'Готово'})
        issues[1]['status']['name'] = 'Завершено в Redmine'
        issues[1]['due_date'] = '2026-12-31'
        admin.refresh()
        wait_for(lambda: not admin.loading and admin.redmine_statuses == {'завершено в redmine': 'Готово'})
        manager_id = add_active_user(self.store, 'uot-manager', 'Менеджер УОТ')
        self.store.set_role(manager_id, 'manager')
        manager = open_uot(Store(self.store.folder, 'uot-manager'))
        manager.redmine_client = client
        self.assertTrue(manager.uot_refresh_button.isVisible())
        self.assertTrue(manager.uot_refresh_button.isEnabled())
        manager.uot_refresh_button.click()
        wait_for(lambda: client.issue.filter.call_count == 2 and not manager.mutating and not manager.loading)
        reader.refresh()
        wait_for(lambda: 'готово' in reader.uot_board.columns)
        self.assertNotIn('в работе', reader.uot_board.columns)
        self.assertIn('на проверке', reader.uot_board.columns)
        self.assertEqual(reader.uot_board.columns['готово'][1].item(0).data(Qt.UserRole)['id'], 102)
        task_bar = next(button for *_, button in chart.grid.bars if button.accessibleName().startswith('#102 '))
        self.assertEqual(task_bar.text(), 'Завершено в Redmine')
        self.assertEqual(task_bar.property('tone'), 'green')
        directory = CatalogDialog(self.store, self.bid, 'users')
        self.windows.append(directory)
        directory.show()
        wait_for(lambda: not directory.jobs)
        self.assertEqual(directory.list.headerItem().text(3), 'Начальник сектора')
        colleague = next(item for item in (directory.list.topLevelItem(i) for i in range(directory.list.topLevelItemCount()))
                         if item.data(0, Qt.UserRole)['login'] == 'colleague')
        colleague.setCheckState(3, Qt.Checked)
        wait_for(lambda: not directory.jobs)
        reader.refresh()
        wait_for(lambda: 'Все сотрудники' in reader.uot_info.text())
        self.assertIn('без статуса', reader.uot_board.columns)
        self.assertEqual({issue_id for issue_id, _ in reader.uot_list.entries}, {100, 101, 102})
        self.assertFalse(reader.uot_refresh_button.isVisible())
        names = [label for label in chart.findChildren(QLabel) if label.objectName() == 'UotAssigneeHeading']
        self.assertEqual([label.text() for label in names], ['Анна Соколова', 'Иван Петров'])
        self.assertEqual([bar[-1].accessibleName().split()[0] for bar in chart.grid.bars], ['#101', '#102', '#100'])
        APP.processEvents()
        self.assertEqual([label.mapToGlobal(QPoint()).y() for label in names],
                         [chart.grid.mapToGlobal(QPoint(0, y)).y() for y in chart.grid.group_tops])
        reader.uot_search.setText('Соколова')
        self.assertEqual(len(chart.grid.bars), 1)
        chart.grid.bars[0][-1].click()
        wait_for(lambda: isinstance(reader.detail_windows.get(('uot', None, 101)), UotTaskDialog))
        self.assertEqual(reader.detail_windows.get(('uot', None, 101)).issue_id, 101)
        colleague.setCheckState(3, Qt.Unchecked)
        wait_for(lambda: not directory.jobs)
        reader.refresh()
        wait_for(lambda: reader.detail_windows.get(('uot', None, 101)) is None)
        self.assertNotIn('без статуса', reader.uot_board.columns)
        reader.uot_search.clear()
        client.issue.filter.side_effect = OSError('timed out')
        admin.uot_refresh_button.click()
        wait_for(lambda: 'Не удалось загрузить задачи УОТ' in admin.status.text())
        self.assertEqual(admin.uot_list.item(0, 0).text(), '#101')

    def test_ti_details_department_chips_fit_and_show_status_in_both_themes(self):
        from PyQt5.QtWidgets import QLabel
        from kanban.theme import apply_theme

        board = self.store.board_action('Разработка / Версия', column_names=['Проект ТИ'])
        approvals = [
            {'department': 'ОСП', 'status': 'Да'},
            {'department': 'ЦЗ', 'status': 'На согласовании'},
            {'department': '55', 'status': 'Есть замечания'},
            {'department': '8 КБ', 'status': 'Нет'},
            {'department': 'Длинное название отдела согласования', 'status': 'Да'},
        ]
        self.store.link_redmine_issue(board, 42, 'ТИ-0028-26 р.4', 'Проект ТИ', 'Проект ТИ', approvals=approvals)
        url = 'https://redmine.example.test'
        project = {'id': 17, 'name': 'УОТ'}
        self.store.set_redmine_settings(url, {})
        self.store.set_uot_project(project)
        self.store.save_user('tester', 'Анна Соколова', self.store.profile()['id'])
        self.store.save_uot_tasks(project, None, url, [
            {'id': 101, 'title': 'Разработать проект ТИ-0028р4', 'name': 'Анна Соколова', 'assignee_id': 1,
             'status': 'В работе', 'due_date': '2026-12-10', 'details': {'description': 'Текст поручения УОТ'}},
        ])
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.board_id == board and window.card_lists[0].count() == 1)
        tooltip = window.card_lists[0].item(0).toolTip()
        self.assertIn('УОТ • 10.12.2026', tooltip.splitlines())
        self.assertNotIn('Разработать проект ТИ-0028р4', tooltip)
        self.assertFalse(window.card_lists[0].grab().isNull())
        opened = []

        def inspect(dialog):
            dialog.resize(430, 460)
            dialog.show()
            APP.processEvents()
            tabs = dialog.findChild(QTabWidget, 'TiDetailTabs')
            self.assertEqual(tabs.currentIndex(), 0)
            self.assertEqual([tabs.tabText(index).partition(' (')[0] for index in range(tabs.count())],
                             ['Обзор', 'Подзадачи', 'УОТ', 'Обсуждение'])
            bar = tabs.tabBar()
            rects = [bar.tabRect(index) for index in range(bar.count())]
            for index, rect in enumerate(rects):
                self.assertGreaterEqual(rect.width(), bar.fontMetrics().horizontalAdvance(bar.tabText(index)) + 16)
                self.assertGreaterEqual(rect.height(), bar.fontMetrics().lineSpacing())
            self.assertTrue(all(left.right() < right.left() for left, right in zip(rects, rects[1:])))
            page = tabs.widget(0)
            panels = {label.text(): label.parentWidget() for label in page.findChildren(QLabel, 'SectionTitle')}
            deadline_panel = panels['Ближайшие сроки']
            approval_panel = panels['Согласования по отделам']
            self.assertIs(approval_panel.parentWidget(), deadline_panel.parentWidget())
            self.assertGreater(approval_panel.y(), deadline_panel.geometry().bottom())
            chips = approval_panel.findChildren(QLabel, 'FactChip')
            self.assertEqual([chip.text() for chip in chips], [item['status'] for item in approvals])
            self.assertEqual([chip.property('tone') for chip in chips], ['green', 'red', 'yellow', 'red', 'green'])
            self.assertIn(approvals[-1]['department'], chips[-1].accessibleName())
            self.assertIn(approvals[-1]['department'], [label.text() for label in page.findChildren(QLabel)])
            self.assertGreater(chips[-1].y(), chips[0].y() + chips[0].height())
            for chip in chips:
                self.assertLessEqual(chip.fontMetrics().horizontalAdvance(chip.text()), chip.contentsRect().width())
            tabs.setCurrentIndex(2)
            page = tabs.currentWidget()
            self.assertEqual([label.text() for label in page.findChildren(QLabel)],
                             ['Разработать проект ТИ-0028р4', 'Срок · 10.12.2026'])
            self.assertFalse(page.findChildren(QPushButton))
            opened.append(True)
            return QDialog.Accepted

        try:
            for dark in (False, True):
                apply_theme(APP, dark)
                with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
                     patch.object(QDialog, 'exec_', new=inspect):
                    window.show_redmine_task({'board_id': board, 'redmine_id': 42})
                    wait_for(lambda: not window.jobs)
        finally:
            apply_theme(APP, False)
        self.assertEqual(len(opened), 2)

    def test_ti_discussion_sends_and_refreshes_in_details(self):
        from kanban.ti_details import TiDiscussion

        column = 'Проект ТИ'
        board = self.store.board_action('Разработка / Версия', column_names=[column])
        self.store.link_redmine_issue(board, 42, 'ТИ-0028', column, column)
        colleague = Store(self.store.folder, 'colleague')
        colleague_id = colleague.profile()['id']
        self.store.save_user('colleague', 'Коллега', colleague_id)
        self.store.set_board_access(board, [colleague_id], self.store.profile()['id'])
        colleague.add_ti_comment(board, 42, 'Первые замечания')
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading)

        checked = []

        def inspect(dialog):
            dialog.show()
            tabs = dialog.findChild(QTabWidget, 'TiDetailTabs')
            discussion = dialog.findChild(TiDiscussion)
            tabs.setCurrentWidget(discussion)
            wait_for(lambda: not discussion.loading and discussion.ready)
            self.assertIn('Коллега', discussion.timeline.toPlainText())
            self.assertIn('Первые замечания', discussion.timeline.toPlainText())
            self.assertEqual(discussion.editor.mention_options['@colleague · Коллега'], 'colleague')
            discussion.editor.setFocus()
            discussion.editor.insertPlainText('@col')
            wait_for(lambda: discussion.editor.mention_popup.popup().isVisible())
            QTest.keyClick(discussion.editor, Qt.Key_Return)
            self.assertEqual(discussion.editor.toPlainText(), '@colleague ')
            discussion.editor.insertPlainText('Отвечаю <текстом>')
            QTest.keyClick(discussion.editor, Qt.Key_Return)
            wait_for(lambda: 'Отвечаю <текстом>' in discussion.timeline.toPlainText())
            colleague.add_ti_comment(board, 42, 'Новый комментарий')
            discussion.timer.setInterval(30)
            wait_for(lambda: 'Новый комментарий' in discussion.timeline.toPlainText())
            self.assertFalse(discussion.editor.toPlainText())
            checked.append(True)
            return QDialog.Accepted

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=inspect):
            window.show_redmine_task({'board_id': board, 'redmine_id': 42})
            wait_for(lambda: not window.jobs and bool(checked))
        self.assertEqual([entry['body'] for entry in colleague.ti_discussion(board, 42)[0]],
                         ['Первые замечания', '@colleague Отвечаю <текстом>', 'Новый комментарий'])

    def test_kris_approval_table_wraps_long_text_and_fits_inside_ti_details(self):
        from PyQt5.QtWidgets import QCheckBox, QTableWidget

        board = self.store.board_action('Разработка / Версия', column_names=['Проект ТИ'])
        title = 'Протокол испытаний программного обеспечения испытательного стенда'
        assignee = 'Александрова-Васильева Александра'
        statuses = ['Кодирование', 'Выполнено', 'На дополнительном согласовании']
        subtasks = [
            {'id': 100 + index, 'title': title if index == 0 else 'Приложение {}'.format(index + 1),
             'assignee': assignee if index == 0 else '', 'status': status}
            for index, status in enumerate(statuses)
        ]
        self.store.link_redmine_issue(board, 42, 'Карточка ТИ', 'Проект ТИ', 'Проект ТИ',
                                      kris_progress={'parent_id': 23, 'done': 1, 'total': 3, 'subtasks': subtasks})
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        opened = []

        def inspect(dialog):
            dialog.resize(460, 480)
            dialog.show()
            APP.processEvents()
            tabs = dialog.findChild(QTabWidget, 'TiDetailTabs')
            tabs.setCurrentIndex(1)
            APP.processEvents()
            table = dialog.findChild(QTableWidget, 'KrisApprovalTable')
            self.assertFalse(table.showGrid())
            self.assertEqual(table.verticalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
            self.assertEqual(table.horizontalScrollBar().maximum(), 0)
            self.assertLessEqual(table.verticalHeader().length(), table.viewport().height())
            self.assertGreater(table.rowHeight(0), 48)
            self.assertEqual(table.item(0, 0).toolTip(), title)
            self.assertEqual(table.item(0, 1).toolTip(), assignee)
            self.assertEqual(table.item(1, 1).text(), 'Не назначена')
            self.assertEqual([table.cellWidget(row, 2).property('tone') for row in range(3)], ['yellow', 'green', None])
            combo = table.cellWidget(2, 2)
            option, field = combo.label_option()
            self.assertEqual(table.item(2, 2).text(), '')
            self.assertEqual(table.item(2, 2).data(Qt.AccessibleTextRole), statuses[2])
            self.assertEqual(table.cellWidget(0, 2).label_option()[0].currentText, 'Кодирование')
            self.assertEqual(combo.toolTip(), statuses[2])
            self.assertLessEqual(option.fontMetrics.horizontalAdvance(option.currentText), field.width())
            self.assertGreaterEqual(table.columnWidth(0), 70)
            self.assertGreater(table.columnWidth(1), table.columnWidth(0))
            self.assertEqual(table.cellWidget(0, 3).text(), '—')
            active = next(control for control in tabs.widget(1).findChildren(QCheckBox) if control.text() == 'Только активные')
            active.click()
            self.assertTrue(table.isRowHidden(1))
            self.assertFalse(table.isRowHidden(0))
            active.click()
            self.assertFalse(table.isRowHidden(1))
            dialog.resize(950, 570)
            APP.processEvents()
            self.assertGreater(table.columnWidth(1), table.columnWidth(0))
            self.assertEqual(table.horizontalScrollBar().maximum(), 0)
            opened.append(True)
            return QDialog.Accepted

        with patch.object(MainWindow, 'show_detail_window', new=inspect_detail_window), \
             patch.object(QDialog, 'exec_', new=inspect):
            window.show_redmine_task({'board_id': board, 'redmine_id': 42})
            wait_for(lambda: not window.jobs)
        self.assertEqual(opened, [True])

    def test_ti_colors_existing_uot_deadline_chips_by_status_and_date(self):
        from datetime import date, timedelta
        from unittest.mock import Mock
        from PyQt5.QtGui import QImage, QPainter
        from PyQt5.QtWidgets import QListWidgetItem
        from kanban.cards import Cards, set_card_data
        from kanban.theme import STICKERS, TOKENS

        today = date.today()
        cases = [('Выполнено', today - timedelta(days=2), STICKERS[2][1]),
                 ('В работе', today - timedelta(days=1), STICKERS[0][1]),
                 ('В работе', today, STICKERS[3][1]),
                 ('В работе', today + timedelta(days=1), TOKENS['hover']),
                 ('В работе', None, TOKENS['hover'])]
        cards = Cards(1)
        self.addCleanup(cards.close)
        item = QListWidgetItem(cards)
        set_card_data(item, {'redmine_id': 42, 'tracker_name': 'ТИ', 'title': 'Задача ТИ', 'status': 'Проект ТИ',
                             'issue_references': {}, 'approvals': [], 'uot_tasks': [
                                 {'status': status, 'due_date': due.isoformat() if due else ''}
                                 for status, due, _ in cases]}, 0)
        cards.show()
        APP.processEvents()
        option = cards.viewOptions()
        option.rect = cards.visualItemRect(item)
        image = QImage(option.rect.right() + 1, option.rect.bottom() + 1, QImage.Format_ARGB32)
        painter = QPainter(image)
        try:
            traced = Mock(wraps=painter, Antialiasing=QPainter.Antialiasing)
            cards.itemDelegate().paint(traced, option, cards.indexFromItem(item))
        finally:
            painter.end()
        chips = [(rect, text) for rect, _, text in (call.args for call in traced.drawText.call_args_list)
                 if text.startswith('УОТ • ')]
        self.assertEqual(len(chips), len(cases))
        for (rect, text), (_, due, color) in zip(chips, cases):
            self.assertEqual(text, 'УОТ • ' + (due.strftime('%d.%m.%Y') if due else '—'))
            self.assertEqual(image.pixelColor(rect.right() + 1, rect.center().y()).name().casefold(), color.casefold())

    def test_redmine_basis_chips_are_single_line_at_the_shared_chip_height(self):
        from unittest.mock import Mock
        from PyQt5.QtGui import QImage, QPainter
        from PyQt5.QtWidgets import QListWidgetItem
        from kanban.cards import Cards, set_card_data

        cards = Cards(1)
        cards.resize(220, cards.height())
        values = ['СП-23578', 'СП ' + '1234567890 ' * 6 + '98765']
        item = QListWidgetItem(cards)
        set_card_data(item, {'redmine_id': 42, 'title': 'Задача', 'tracker_name': 'ТИ',
                             'status': 'Проект ТИ', 'approvals': [{'department': 'ОСП', 'status': 'Да'}],
                             'issue_references': {'basis': values, 'bugs': ['48316'],
                                                  'check_sheet': 'Да',
                                                  'ti_responsible': [{'name': 'Иван Петров', 'initials': 'ИП'}]},
                             'kris_progress': {
                                 'subject': 'ТИ-1157 КРИС', 'done': 1, 'total': 4,
                                 'subtasks': [{'status': status} for status in
                                              ('Выполнено', 'Кодирование', 'Кодирование', 'Новое')],
                                 'coding': [{'subject': 'Сервис', 'due_date': '2027-02-03'}],
                             }}, 0)
        cards.show()
        self.addCleanup(cards.close)
        APP.processEvents()
        option = cards.viewOptions()
        option.rect = cards.visualItemRect(item)
        image = QImage(cards.width(), cards.height(), QImage.Format_ARGB32)
        painter = QPainter(image)
        try:
            traced = Mock(wraps=painter, Antialiasing=QPainter.Antialiasing)
            cards.itemDelegate().paint(traced, option, cards.indexFromItem(item))
        finally:
            painter.end()
        labels = {call.args[2]: call.args[:2] for call in traced.drawText.call_args_list}
        self.assertIn('Основание', labels)
        self.assertIn('ТИ-1157 КРИС', labels)
        traced.drawEllipse.assert_called_once()
        self.assertLess(traced.drawEllipse.call_args.args[0].right(), labels['ТИ-1157 КРИС'][0].left())
        self.assertIn('ИП', labels)
        self.assertNotIn('Redmine', labels)
        self.assertNotIn('Согласование отделов', labels)
        self.assertIn('В кодировании: 2/4', item.toolTip())
        self.assertEqual(labels['Кодирование до 03.02'][0].height(), labels['ОСП'][0].height())
        from kanban.theme import TOKENS
        completed, coding = [call.args for call in traced.fillRect.call_args_list]
        self.assertAlmostEqual(completed[0].right(), coding[0].left())
        self.assertAlmostEqual(coding[0].width(), 2 * completed[0].width())
        self.assertEqual(coding[1].name().upper(), TOKENS['progress_coding'].upper())
        self.assertIn('Ответственный за выпуск ТИ: Иван Петров', item.toolTip())
        self.assertNotIn('ТИ', labels)
        for value in values:
            rect, flags = labels[value]
            self.assertTrue(flags & Qt.TextSingleLine)
            self.assertEqual(rect.height(), labels['48316'][0].height())
            self.assertEqual(rect.height(), labels['ОСП'][0].height())
        traced.scale.assert_called_once()

    def test_ti_details_basis_chips_use_the_board_colors_in_both_themes(self):
        from PyQt5.QtGui import QColor
        from kanban.cards import DEPARTMENT_PALETTE
        from kanban.theme import DARK, STICKERS, TOKENS, apply_theme

        self.addCleanup(apply_theme, APP, TOKENS['background'] == DARK['background'])
        board = self.store.board_action('Проект / Версия', column_names=['Проект ТИ'])
        self.store.set_redmine_basis_project(board, 'Основания')
        approved, pending, missing = ('ТИ(200)-1234-01', 'ТИ(200)-1234-02', 'ТИ(200)-1234-03')
        self.store.link_redmine_issue(board, 42, 'Задача ТИ', 'Проект ТИ', 'Проект ТИ', issue_references={
            'basis': [approved, pending, missing, 'СП-27'], 'basis_project': 'Основания',
            'basis_statuses': {approved: 'ТИ утверждено', pending: 'На согласовании'},
        })
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.show()
            wait_for(lambda: not window.loading and board in window.board_items)
        key = ('ti', board, 42)
        window.show_redmine_task({'board_id': board, 'redmine_id': 42})
        wait_for(lambda: key in window.detail_windows and window.detail_windows[key].isVisible())
        dialog = window.detail_windows[key]
        chips = {chip.text(): chip for chip in dialog.findChildren(QPushButton, 'TiBasisChip')}
        self.assertEqual(set(chips), {approved, pending, missing})
        text_only = next(label for label in dialog.findChildren(QLabel, 'FactChip') if label.text() == 'СП-27')

        for dark in (False, True):
            apply_theme(APP, dark)
            APP.processEvents()
            for chip, background in ((chips[approved], STICKERS[DEPARTMENT_PALETTE['green']][1]),
                                     (chips[pending], STICKERS[DEPARTMENT_PALETTE['red']][1]),
                                     (chips[missing], TOKENS['hover']), (text_only, TOKENS['hover'])):
                ratio = chip.devicePixelRatioF()
                rendered = chip.grab().toImage()
                self.assertEqual(rendered.pixelColor(round(5 * ratio), round(chip.height() * ratio / 2)),
                                 QColor(background))

    def test_two_line_card_title_leaves_space_for_badges(self):
        from PyQt5.QtCore import QRect
        from PyQt5.QtGui import QPainter, QPixmap
        from kanban.cards import Cards, set_card_data
        from PyQt5.QtWidgets import QListWidgetItem
        cards = Cards(self.columns[0]['id'])
        task = self.store.board_cards(self.bid)[0]
        task['title'] = 'Длинный заголовок карточки с важным контекстом для исполнителя'
        item = QListWidgetItem()
        set_card_data(item, task, 2)
        cards.addItem(item)
        option = cards.viewOptions()
        index = cards.model().index(0, 0)
        delegate = cards.itemDelegate()
        option.rect = QRect(0, 0, 220, delegate.sizeHint(option, index).height())
        pixmap = QPixmap(option.rect.size())
        painter = QPainter(pixmap)
        try:
            with patch.object(painter, 'drawText', wraps=painter.drawText) as draw_text:
                delegate.paint(painter, option, index)
            first, second, notice, due = (call.args for call in draw_text.call_args_list[:4])
            number = next(call.args for call in draw_text.call_args_list if call.args[2] == '#{}'.format(task['number']))
            self.assertTrue(task['title'].startswith(first[2]))
            self.assertTrue(second[2])
            self.assertEqual(notice[2], '2')
            self.assertGreater(number[0].top(), second[0].bottom())
            self.assertGreater(due[0].top(), number[0].bottom())
        finally:
            painter.end()

    def test_combo_caption_fits_beside_arrow(self):
        from PyQt5.QtWidgets import QStyle
        from kanban.widgets import FitComboBox

        combo = FitComboBox()
        combo.setObjectName('ViewSwitch')
        combo.addItems(['Мои задачи', 'Очень длинное название проектной доски с версией 2.0-218'])
        self.windows.append(combo)
        combo.resize(131, 37)
        combo.show()
        APP.processEvents()
        option, field = combo.label_option()
        arrow = combo.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxArrow, combo)
        self.assertEqual(option.currentText, 'Мои задачи')
        self.assertFalse(field.intersects(arrow))
        combo.setCurrentIndex(1)
        option, field = combo.label_option()
        self.assertTrue(option.currentText.endswith('…'))
        self.assertLessEqual(option.fontMetrics.horizontalAdvance(option.currentText), field.width())
        self.assertEqual(combo.currentText(), combo.itemText(1))

    def test_board_switch_keeps_room_for_the_same_label_in_both_states(self):
        from PyQt5.QtWidgets import QStyle, QStyleOptionButton

        board = self.store.board_action('Разработка / Версия', column_names=['Проект ТИ'])
        self.grant_all(board)
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
        self.windows.append(window)
        window.resize(900, 620)
        window.show()
        wait_for(lambda: not window.loading and board in window.board_items)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: not window.loading and window.project_sections_board == board)
        for tab, pages in enumerate((window.project_work_views, window.identification_page.views,
                                     window.bugzilla_page.views)):
            window.project_sections.setCurrentIndex(tab)
            wait_for(lambda: not window.loading and not window.debounce.isActive())
            for index, control in enumerate(pages.view_controls):
                font_weight, size = control.font().weight(), control.sizeHint()
                QTest.mouseClick(control, Qt.LeftButton)
                self.assertEqual(pages.currentIndex(), index)
                self.assertEqual((control.font().weight(), control.sizeHint()), (font_weight, size))
                self.assertTrue(window.rect().contains(control.mapTo(window, control.rect().bottomRight())))
                option = QStyleOptionButton()
                option.initFrom(control)
                contents = control.style().subElementRect(QStyle.SE_PushButtonContents, option, control)
                self.assertGreaterEqual(contents.width(), control.fontMetrics().boundingRect(control.text()).width())
                self.assertGreaterEqual(contents.height(), control.fontMetrics().height())

    def test_card_column_wheel_scrolls_by_pixels_and_keeps_offset_on_update(self):
        from PyQt5.QtCore import QPointF
        from PyQt5.QtGui import QWheelEvent
        from kanban.cards import Cards, update_cards

        original = self.store.board_cards(self.bid)[0]
        cards = Cards(original['column_id'])
        self.windows.append(cards)
        tasks = [dict(original, id=i, title=f'Задача {i}') for i in range(1, 13)]
        columns = {cards.column_id: cards}
        update_cards(columns, {cards.column_id: tasks}, {}, set())
        cards.show()
        APP.processEvents()
        bar = cards.verticalScrollBar()
        pos = cards.viewport().rect().center()
        step = QWheelEvent(QPointF(pos), QPointF(cards.viewport().mapToGlobal(pos)), QPoint(), QPoint(0, -120),
                           Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
        old_lines = APP.wheelScrollLines()
        try:
            APP.setWheelScrollLines(3)
            APP.sendEvent(cards.viewport(), step)
        finally:
            APP.setWheelScrollLines(old_lines)
        offset = bar.value()
        self.assertEqual(cards.verticalScrollMode(), cards.ScrollPerPixel)
        self.assertLess(0, offset)
        self.assertLess(offset, cards.visualItemRect(cards.item(0)).height())
        tasks[-1] = dict(tasks[-1], title='Обновлённая задача')
        update_cards(columns, {cards.column_id: tasks}, {}, set())
        self.assertEqual(bar.value(), offset)

    def test_card_reconciliation_and_narrow_themes(self):
        from kanban.cards import EXPANDED_ROLE, DETAILS_ROLE
        from kanban.theme import apply_theme, theme_settings
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.resize(900, 600)
        w.show()
        wait_for(lambda: not w.loading and bool(w.card_lists))
        self.assertTrue(w.narrow_search_row.isVisible())
        self.assertGreater(w.search.width(), 240)
        self.assertLess(w.new_task_button.geometry().right(), w.settings_button.geometry().left())
        self.assertIs(w.private_chat_button.parentWidget(), w.sidebar_footer)
        canvas, source, target = w.scroll.widget(), *w.card_lists[:2]
        item = source.item(0)
        source.setCurrentItem(item)
        source.setFocus()
        QTest.keyClick(source, Qt.Key_Space)
        wait_for(lambda: bool(item.data(DETAILS_ROLE)))
        current = self.store.detail(self.result['id'])
        title = 'Очень длинный заголовок ' * 20
        current.update(title=title.strip(), labels=['Длинная метка ' * 15])
        self.store.save_task(current)
        w.refresh()
        wait_for(lambda: not w.loading and title.strip() in item.text())
        self.assertIs(w.scroll.widget(), canvas)
        self.assertIs(source.item(0), item)
        self.assertTrue(source.hasFocus())
        self.assertTrue(item.isSelected())
        self.assertTrue(item.data(EXPANDED_ROLE))
        w.notifications.poll_timer.stop()
        wait_for(lambda: not w.notifications.loading)
        w.update_unread_notifications([{'task_id': self.result['id']}], [], 'UTC')
        initial_theme = theme_settings().value('dark', False, type=bool)
        try:
            for dark in (False, True):
                apply_theme(APP, dark)
                APP.processEvents()
                self.assertFalse(source.grab().isNull())
                self.assertEqual(item.data(TASK_NOTICE_ROLE), 1)
        finally:
            apply_theme(APP, initial_theme)
        w.move_task(self.result['id'], target.column_id)
        wait_for(lambda: not w.loading and not w.mutating and target.count() == 1)
        self.assertIs(target.item(0), item)
        self.assertIs(w.card_lists[0], source)
        self.assertTrue(item.isSelected())
        self.assertTrue(target.hasFocus())
        self.assertTrue(item.data(EXPANDED_ROLE))
        self.assertEqual(self.store.detail(self.result['id'])['description'], current['description'])
        current = self.store.detail(self.result['id'])
        current['archived'] = True
        self.store.save_task(current)
        w.refresh()
        wait_for(lambda: not w.loading and target.count() == 0)
        self.assertIs(w.scroll.widget(), canvas)

    def test_saved_filters_restored_and_missing_label(self):
        from kanban.theme import theme_settings
        first = MainWindow(str(self.store.folder))
        self.windows.append(first)
        wait_for(lambda: not first.loading and bool(first.card_lists))
        self.addCleanup(lambda: theme_settings().remove(first.saved_filter_key()))
        first.search.setText('договор')
        first.label_filter.setCurrentIndex(first.label_filter.findData('Документы'))
        first.assignee_filter.setCurrentIndex(first.assignee_filter.findData('tester'))
        first.due_to.set_value('2020-01-01')
        with patch('kanban.ui.QInputDialog.getText', return_value=('Рабочие', True)):
            first.name_saved_filter()
        first.close()
        wait_for(lambda: not first.jobs)
        second = MainWindow(str(self.store.folder))
        self.windows.append(second)
        second.show()
        wait_for(lambda: not second.loading and bool(second.card_lists))
        with patch.object(second.store, 'login', 'other-user'):
            self.assertEqual(second.saved_filters(), {})
        second.apply_saved_filter(second.saved_filters()['Рабочие'])
        wait_for(lambda: not second.debounce.isActive() and not second.loading)
        self.assertEqual(second.search.text(), 'договор')
        self.assertEqual(second.label_filter.currentData(), 'Документы')
        self.assertEqual(second.assignee_filter.currentData(), 'tester')
        self.assertEqual(second.due_to.value(), '2020-01-01')
        self.assertEqual(sum(c.count() for c in second.card_lists), 1)
        with patch('kanban.ui.QInputDialog.getText', return_value=('Срок', True)):
            second.name_saved_filter('Рабочие')
        values = second.saved_filters()['Срок']
        values['label'] = 'Устаревшая'
        values['assignee'] = 'Неизвестный'
        second.apply_saved_filter(values)
        self.assertEqual(second.label_filter.currentIndex(), 0)
        self.assertEqual(second.assignee_filter.currentIndex(), 0)
        self.assertIn('Устаревшая', second.filter_message.text())
        self.assertIn('Неизвестный', second.filter_message.text())
        with patch('kanban.ui.QMessageBox.question', return_value=QMessageBox.Yes):
            second.delete_saved_filter('Срок')
        self.assertEqual(second.saved_filters(), {})

    def test_discussion_mention_completion_and_subscription(self):
        d = self.dialog()
        d.show()
        d.comment_text.setFocus()
        QTest.keyClicks(d.comment_text, '@coll')
        wait_for(lambda: d.comment_text.mention_popup.popup().isVisible())
        QTest.keyClick(d.comment_text, Qt.Key_Return)
        wait_for(lambda: d.comment_text.toPlainText() == '@colleague ')
        self.assertFalse(self.store.detail(self.result['id'])['comments'])
        QTest.keyClick(d.comment_text, Qt.Key_Return)
        wait_for(lambda: not d.pending and bool(self.store.detail(self.result['id'])['comments']))
        colleague = Store(self.store.folder, 'colleague')
        self.assertIn('Комментарий', [event['operation'] for event in colleague.task_updates(0)['events']])
        self.assertEqual(d.subscribe_button.text(), 'Подписаться')
        d.subscribe_button.click()
        wait_for(lambda: not d.pending and d.subscribe_button.text() == 'Отписаться')
        self.assertTrue(self.store.detail(self.result['id'])['subscribed'])
        d.subscribe_button.click()
        wait_for(lambda: not d.pending and d.subscribe_button.text() == 'Подписаться')
        self.assertFalse(self.store.detail(self.result['id'])['subscribed'])

    def test_statistics_theme_and_labels(self):
        from kanban.statistics import summarize
        from kanban.theme import apply_theme, label_colors, theme_settings, TOKENS
        initial_theme = theme_settings().value('dark', False, type=bool)
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and len(w.card_lists) == 5)
        w.search.setText('нет совпадений')
        wait_for(lambda: not w.loading and not w.debounce.isActive() and not any(c.count() for c in w.card_lists))
        self.assertIn('Выберите доску', w.statistics.summary.text())
        w.pages.setCurrentWidget(w.statistics)
        wait_for(lambda: w.statistics.isVisible() and not w.loading and 'Всего: 1' in w.statistics.summary.text())
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        evidence.mkdir(parents=True, exist_ok=True)
        w.grab().save(str(evidence / 'statistics-light-linux.png'))
        try:
            w.theme_button.setChecked(False)
            QTest.mouseClick(w.theme_icon, Qt.LeftButton, pos=w.theme_icon.rect().center())
            self.assertTrue(theme_settings().value('dark', False, type=bool))
            self.assertEqual(TOKENS['canvas'], '#18272D')
            w.grab().save(str(evidence / 'statistics-dark-linux.png'))
            w.pages.setCurrentIndex(0)
            w.reset_filters()
            wait_for(lambda: not w.loading and not w.debounce.isActive() and any(c.count() for c in w.card_lists))
            w.grab().save(str(evidence / 'board-dark-linux.png'))
            d = self.dialog()
            d.grab().save(str(evidence / 'task-dark-linux.png'))
            d.due.editor.setFocus()
            QTest.mouseClick(d.due.editor, Qt.LeftButton, pos=QPoint(d.due.editor.width() - 12, d.due.editor.height() // 2))
            QTest.qWait(30)
            calendar = d.due.editor.calendarWidget()
            self.assertTrue(calendar.isVisible())
            calendar.window().grab().save(str(evidence / 'calendar-dark-linux.png'))
            QTest.keyClick(calendar.focusWidget(), Qt.Key_Escape)
            self.assertEqual(d.due.value(), '2020-01-01')
            self.assertTrue(d.labels.list.item(0).icon().isNull())
            self.assertNotEqual(label_colors('Документы'), label_colors('Договоры'))
            current = self.store.tasks(self.bid)
            stats = summarize(current, self.columns, '2026-01-01')
            self.assertEqual((stats['total'], stats['overdue'], stats['completed']), (1, 1, 0))
            self.assertEqual(summarize([], self.columns)['total'], 0)
        finally:
            theme_settings().setValue('dark', initial_theme)
            apply_theme(APP, False)

    def test_columns_delete_dialog_and_new_in_column(self):
        from kanban.ui import ColumnsDialog
        from PyQt5.QtWidgets import QInputDialog
        d = ColumnsDialog(self.columns)
        d.show()
        d.table.setCurrentCell(0, 0)
        name = '{} · №{}'.format(self.columns[1]['name'], self.columns[1]['id'])
        with patch.object(QInputDialog, 'getItem', return_value=(name, True)), patch.object(QMessageBox, 'question', return_value=QMessageBox.No):
            d.remove_column()
        self.assertEqual(d.table.rowCount(), 5)
        with patch.object(QInputDialog, 'getItem', return_value=(name, True)), patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes):
            d.remove_column()
        self.assertEqual(d.table.rowCount(), 4)
        self.assertEqual(d.removed, {self.columns[0]['id']: self.columns[1]['id']})
        self.store.save_columns(self.bid, d.values(), removed=d.removed)
        d.close()
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and len(w.card_lists) == 4)
        w.new_task_in_column(self.columns[2]['id'])
        dialog = next(iter(w.dialogs))
        wait_for(lambda: not dialog.jobs)
        self.assertEqual(dialog.payload()['column_id'], self.columns[2]['id'])
        dialog.title.setText('Из колонки')
        dialog.save()
        wait_for(lambda: sip.isdeleted(dialog) or not dialog.isVisible())
        self.assertEqual(self.store.tasks(self.bid, {'query': 'Из колонки'})[0]['column_id'], self.columns[2]['id'])

    def test_create_save_comment_and_keyboard(self):
        d = self.dialog()
        d.title.setText('Новая редакция')
        d.save_button.setFocus()
        QTest.keyClick(d.save_button, Qt.Key_Space)
        wait_for(lambda: not d.pending and not d.jobs)
        self.assertEqual(self.store.detail(self.result['id'])['title'], 'Новая редакция')
        self.assertTrue(sip.isdeleted(d) or not d.isVisible())
        d = self.dialog()
        d.tabs.setCurrentIndex(0)
        d.comment_text.setPlainText('Проверено')
        QTest.mouseClick(d.comment_button, Qt.LeftButton)
        wait_for(lambda: not d.pending and not d.jobs)
        self.assertEqual(len(self.store.detail(self.result['id'])['comments']), 1)
        self.assertEqual(d.comment_text.toPlainText(), '')
    def test_conflict_preserves_text(self):
        d = self.dialog()
        other = self.store.detail(self.result['id'])
        other['title'] = 'Изменение коллеги'
        self.store.save_task(other)
        d.description.setPlainText('Мой несохранённый текст')
        d.save()
        wait_for(lambda: not d.pending and not d.jobs)
        self.assertIsNotNone(d.conflict_current)
        self.assertEqual(d.description.toPlainText(), 'Мой несохранённый текст')
        self.assertTrue(d.compare_button.isVisible())
    def test_offline_retry_no_duplicate(self):
        d = self.dialog()
        real = self.store.comment
        state = {'first': True}
        def uncertain(*args):
            result = real(*args)
            if state['first']:
                state['first'] = False
                raise OSError('Соединение потеряно после записи')
            return result
        d.comment_text.setPlainText('Не дублировать')
        with patch.object(self.store, 'comment', side_effect=uncertain):
            d.add_comment()
            wait_for(lambda: not d.pending and not d.jobs)
            self.assertEqual(d.comment_text.toPlainText(), 'Не дублировать')
            d.add_comment()
            wait_for(lambda: not d.pending and not d.jobs)
        self.assertEqual(len(self.store.detail(self.result['id'])['comments']), 1)
    def test_uncertain_save_preserves_newer_edits(self):
        d = self.dialog()
        real = self.store.save_task
        state = {'first': True}
        def uncertain(*args):
            result = real(*args)
            if state['first']:
                state['first'] = False
                raise OSError('Ответ потерян')
            return result
        with patch.object(self.store, 'save_task', side_effect=uncertain):
            d.title.setText('Первая запись')
            d.save()
            wait_for(lambda: not d.pending and not d.jobs)
            d.title.setText('Новый текст после ошибки')
            d.save()
            wait_for(lambda: not d.pending and not d.jobs)
            self.assertEqual(self.store.detail(self.result['id'])['title'], 'Первая запись')
            self.assertEqual(d.title.text(), 'Новый текст после ошибки')
            self.assertNotEqual(d.initial, d.payload())
            d.save()
            wait_for(lambda: not d.pending and not d.jobs)
        self.assertEqual(self.store.detail(self.result['id'])['title'], 'Новый текст после ошибки')

    def test_escape_unsaved_guard(self):
        d = self.dialog()
        d.title.setText('Не терять')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.No):
            QTest.keyClick(d, Qt.Key_Escape)
        self.assertTrue(d.isVisible())
        self.assertEqual(d.title.text(), 'Не терять')
    def test_board_search_move_and_screenshots(self):
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        w.timer.stop()
        wait_for(lambda: bool(w.card_lists) and not w.loading)
        self.assertEqual(sum(x.count() for x in w.card_lists), 1)
        self.assertIn('Просрочено', w.card_lists[0].item(0).text())
        evidence = Path(__file__).resolve().parent.parent / 'docs' / 'screenshots'
        evidence.mkdir(parents=True, exist_ok=True)
        self.assertTrue(w.grab().save(str(evidence / 'board-linux.png')))
        w.search.setText('Несуществующий текст')
        wait_for(lambda: not w.loading and sum(x.count() for x in w.card_lists) == 0)
        w.search.clear()
        wait_for(lambda: not w.loading and sum(x.count() for x in w.card_lists) == 1)
        w.move_task(self.result['id'], self.columns[-1]['id'])
        wait_for(lambda: not w.mutating and not w.loading)
        self.assertIsNotNone(self.store.detail(self.result['id'])['completed_at'])
        w.resize(900, 600)
        APP.processEvents()
        self.assertTrue(w.grab().save(str(evidence / 'board-narrow-linux.png')))
        d = self.dialog()
        self.assertTrue(d.grab().save(str(evidence / 'task-linux.png')))
    def test_new_task_catalog_selection_calendar_and_close(self):
        add_active_user(self.store, 'ivanov', 'Иванов Иван')
        self.grant_all(self.bid)
        self.store.add_label(self.bid, 'На проверку')
        d = TaskDialog(self.store, self.columns, {'board_id': self.bid, 'column_id': self.columns[0]['id']})
        self.windows.append(d)
        d.show()
        wait_for(lambda: not d.jobs)
        self.assertFalse(d.column.isVisible())
        d.title.setText('Новая задача из формы')
        self.assertTrue(any('Иванов Иван' in d.assignees.combo.itemText(i) for i in range(d.assignees.combo.count())))
        choose_option(d.assignees.combo, 'ivanov')
        self.assertEqual(d.assignees.values(), ['ivanov'])
        self.assertIn('Иванов Иван', d.assignees.list.item(0).text())
        choose_option(d.assignees.combo, 'tester', mouse=True)
        self.assertEqual(d.assignees.values(), ['ivanov', 'tester'])
        self.assertEqual(d.assignees.combo.findData('tester'), -1)
        row = next(i for i in range(d.assignees.list.count()) if d.assignees.list.item(i).data(Qt.UserRole) == 'tester')
        d.assignees.list.setCurrentRow(row)
        QTest.mouseClick(d.assignees.remove_button, Qt.LeftButton)
        self.assertEqual(d.assignees.values(), ['ivanov'])
        self.assertGreaterEqual(d.assignees.combo.findData('tester'), 0)
        choose_option(d.labels.combo, 'На проверку', mouse=True)
        self.assertEqual(d.labels.values(), ['На проверку'])
        self.assertIsNone(d.due.value())
        self.assertTrue(d.due.editor.isEnabled())
        QTest.mouseClick(d.due.editor, Qt.LeftButton, pos=QPoint(d.due.editor.width() - 10, d.due.editor.height() // 2))
        wait_for(lambda: d.due.editor.calendarWidget().isVisible())
        self.assertEqual(d.due.editor.calendarWidget().yearShown(), QDate.currentDate().year())
        self.assertEqual(d.due.editor.calendarWidget().monthShown(), QDate.currentDate().month())
        self.assertEqual(d.due.editor.calendarWidget().selectedDate(), QDate.currentDate())
        QTest.keyClick(d.due.editor.calendarWidget(), Qt.Key_Escape)
        self.assertIsNone(d.due.value())
        d.due.editor.setDate(QDate(2027, 3, 18))
        self.assertEqual(d.due.value(), '2027-03-18')
        QTest.mouseClick(d.due.clear_button, Qt.LeftButton)
        self.assertIsNone(d.due.value())
        d.due.editor.setDate(QDate(2027, 3, 18))
        QTest.mouseClick(d.due.editor, Qt.LeftButton, pos=QPoint(d.due.editor.width() - 12, d.due.editor.height() // 2))
        wait_for(lambda: d.due.editor.calendarWidget().isVisible())
        self.assertEqual(d.due.editor.calendarWidget().locale().name(), 'ru_RU')
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        evidence.mkdir(parents=True, exist_ok=True)
        d.due.editor.calendarWidget().window().grab().save(str(evidence / 'calendar-linux.png'))
        QTest.keyClick(d.due.editor.calendarWidget(), Qt.Key_Escape)
        d.checklist.entry.setText('Первый пункт')
        QTest.keyClick(d.checklist.entry, Qt.Key_Return)
        self.assertEqual(d.checklist.list.count(), 1)
        self.assertTrue(d.isVisible())
        d.checklist.list.item(0).setCheckState(Qt.Checked)
        d.checklist.entry.setText('Второй пункт')
        d.priority.setCurrentText('Срочный')
        APP.processEvents()
        d.grab().save(str(evidence / 'task-create-linux.png'))
        QTest.mouseClick(d.save_button, Qt.LeftButton)
        wait_for(lambda: not d.pending and not d.jobs)
        self.assertTrue(sip.isdeleted(d) or not d.isVisible())
        task = self.store.tasks(self.bid)[-1]
        self.assertEqual(task['title'], 'Новая задача из формы')
        self.assertEqual(task['assignees'], ['ivanov'])
        self.assertEqual(task['labels'], ['На проверку'])
        self.assertEqual(task['due_date'], '2027-03-18')
        self.assertEqual(task['column_id'], self.columns[0]['id'])
        self.assertEqual(task['checklist'], [{'text': 'Первый пункт', 'done': 1}, {'text': 'Второй пункт', 'done': 0}])

    def test_card_disclosure_preserves_data_and_survives_refresh(self):
        from kanban.cards import CardDelegate, DETAILS_ROLE, EXPANDED_ROLE
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and bool(w.card_lists))
        cards = next(c for c in w.card_lists if c.count())
        item = cards.item(0)
        task = item.data(Qt.UserRole)
        original = self.store.detail(task['id'])
        height = cards.height()
        rect = cards.visualItemRect(item)
        arrow = CardDelegate.disclosure_rect(rect, rect.height())
        QTest.mouseClick(cards.viewport(), Qt.LeftButton, pos=arrow.center())
        self.assertTrue(item.data(EXPANDED_ROLE))
        wait_for(lambda: bool(item.data(DETAILS_ROLE)) and not cards.animated_card.isValid())
        self.assertGreater(cards.height(), height)
        self.assertFalse(w.dialogs)
        cards.grab().save(str(Path(__file__).resolve().parent.parent / 'docs/screenshots/card-expanded.png'))
        self.assertEqual(self.store.detail(task['id']), original)
        self.store.comment(task['id'], 'Обновление обсуждения')
        w.refresh()
        wait_for(lambda: not w.loading and not w.jobs)
        cards = next(c for c in w.card_lists if c.count())
        item = cards.item(0)
        self.assertTrue(item.data(EXPANDED_ROLE))
        cards.setCurrentItem(item)
        QTest.keyClick(cards, Qt.Key_Space)
        self.assertFalse(item.data(EXPANDED_ROLE))
        self.assertTrue(cards.animated_card.isValid())
        wait_for(lambda: not cards.animated_card.isValid())
        self.assertEqual(cards.height(), height)
        self.assertFalse(w.dialogs)

    def test_raster_controls_and_tab_labels_fit(self):
        from PyQt5.QtGui import QFontMetrics, QImageReader
        from kanban.theme import symbol_icon, apply_theme
        self.assertIn(b'png', [bytes(x) for x in QImageReader.supportedImageFormats()])
        for dark in (False, True):
            apply_theme(APP, dark)
            for name in ('menu', 'chat', 'calendar-prev', 'calendar-next'):
                self.assertFalse(symbol_icon(name).pixmap(24, 24).isNull(), name)
        apply_theme(APP, False)
        d = self.dialog()
        bar = d.tabs.tabBar()
        for selected in range(bar.count()):
            d.tabs.setCurrentIndex(selected)
            APP.processEvents()
            for i in range(bar.count()):
                text_width = QFontMetrics(bar.font()).horizontalAdvance(bar.tabText(i))
                self.assertGreaterEqual(bar.tabRect(i).width(), text_width + 24)

    def test_project_tab_labels_keep_geometry_and_text_on_focus_in_both_themes(self):
        from kanban.theme import apply_theme

        board = self.store.board_action('Разработка / Версия')
        with patch('kanban.ui.Store', return_value=self.store):
            window = MainWindow(str(self.store.folder))
            self.windows.append(window)
            window.resize(900, 620)
            window.show()
            wait_for(lambda: board in window.board_items and not window.loading)
        window.select_tree_board(window.board_items[board], 0)
        wait_for(lambda: window.project_sections_board == board and not window.loading)
        bar = window.project_sections.tabBar()
        last = bar.count() - 1
        try:
            for dark in (False, True):
                apply_theme(APP, dark)
                window.project_sections.setCurrentIndex(0)
                APP.processEvents()
                rects = [bar.tabRect(index) for index in range(bar.count())]
                window.project_sections.setCurrentWidget(window.project_summary)
                wait_for(lambda: not window.jobs and not window.loading)
                self.assertEqual(rects, [bar.tabRect(index) for index in range(bar.count())])
                rect = bar.tabRect(last)
                self.assertTrue(bar.rect().contains(rect))
                self.assertGreaterEqual(rect.width(), bar.fontMetrics().horizontalAdvance('Сводка') + 30)
                text_rect = rect.adjusted(7, 7, -7, -7)
                window.project_summary.apply_button.setFocus()
                unselected_focus = bar.grab(text_rect).toImage()
                bar.setFocus()
                APP.processEvents()
                self.assertTrue(bar.hasFocus())
                self.assertEqual(bar.grab(text_rect).toImage(), unselected_focus)
                QTest.keyClick(bar, Qt.Key_Left)
                self.assertEqual(bar.currentIndex(), last - 1)
        finally:
            apply_theme(APP, False)

    def test_date_field_opens_from_text_and_keeps_date_on_cancel(self):
        d = self.dialog()
        editor = d.due.editor
        calendar = editor.calendarWidget()
        for value in ('2027-03-18', None):
            d.due.set_value(value)
            for target, point in ((editor, QPoint(8, editor.height() // 2)),
                                  (editor.lineEdit(), editor.lineEdit().rect().center())):
                QTest.mouseClick(target, Qt.LeftButton, pos=point)
                wait_for(calendar.isVisible)
                if value is None:
                    self.assertEqual(calendar.yearShown(), QDate.currentDate().year())
                QTest.keyClick(calendar, Qt.Key_Escape)
                wait_for(lambda: not calendar.isVisible())
                self.assertEqual(d.due.value(), value)
        for name, radio in d.priority.buttons.items():
            QTest.mouseClick(radio, Qt.LeftButton)
            self.assertEqual(d.priority.currentText(), name)
            self.assertEqual(sum(b.isChecked() for b in d.priority.buttons.values()), 1)

    def test_calendar_selects_date_with_keyboard(self):
        d = self.dialog()
        d.due.editor.setDate(QDate(2027, 3, 18))
        QTest.mouseClick(d.due.editor, Qt.LeftButton, pos=QPoint(d.due.editor.width() - 10, d.due.editor.height() // 2))
        calendar = d.due.editor.calendarWidget()
        wait_for(calendar.isVisible)
        target = calendar.focusWidget()
        self.assertIsNotNone(target)
        QTest.keyClick(target, Qt.Key_Right)
        QTest.keyClick(target, Qt.Key_Return)
        wait_for(lambda: not calendar.isVisible())
        self.assertEqual(d.due.value(), '2027-03-19')
        QTest.mouseClick(d.due.clear_button, Qt.LeftButton)
        self.assertIsNone(d.due.value())
        self.assertTrue(d.due.editor.isEnabled())
        QTest.mouseClick(d.due.editor, Qt.LeftButton, pos=QPoint(d.due.editor.width() - 10, d.due.editor.height() // 2))
        wait_for(calendar.isVisible)
        self.assertIsNone(d.due.value())
        QTest.keyClick(calendar.focusWidget(), Qt.Key_Return)
        wait_for(lambda: not calendar.isVisible())
        self.assertEqual(d.due.value(), QDate.currentDate().toString(Qt.ISODate))

    def test_column_add_button_and_long_assignee_layout(self):
        from PyQt5.QtWidgets import QPushButton
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.show()
        wait_for(lambda: not w.loading and bool(w.card_lists))
        for cards in w.card_lists:
            panel = cards.parentWidget()
            add = panel.findChild(QPushButton, 'AddColumnTask')
            self.assertIsNotNone(add)
        self.assertGreater(add.geometry().top(), cards.geometry().bottom())
        long_name = 'Иванов Иван Иванович — ведущий специалист проектного отдела'
        add_active_user(self.store, 'ivanov', long_name)
        self.grant_all(self.bid)
        d = self.dialog()
        choose_option(d.assignees.combo, 'ivanov')
        APP.processEvents()
        field = d.assignees
        self.assertFalse(field.list.horizontalScrollBar().isVisible())
        self.assertGreaterEqual(field.selected_row.height(), field.list.height())
        page = d.task_page
        from PyQt5.QtWidgets import QLabel
        labels_caption = next(l for l in page.findChildren(QLabel) if l.text() == 'Метки')
        self.assertLess(field.geometry().bottom(), labels_caption.geometry().top())
        item = next(field.list.item(i) for i in range(field.list.count())
                    if field.list.item(i).data(Qt.UserRole) == 'ivanov')
        self.assertIn(long_name, item.toolTip())
        self.assertGreaterEqual(field.list.visualItemRect(item).height(), field.list.fontMetrics().height() + 8)
        self.assertGreaterEqual(field.list.viewport().height(), field.list.visualItemRect(item).bottom() + 1)
        self.assertLessEqual(field.list.geometry().right(), field.remove_button.geometry().left())
        d.grab().save(str(Path(__file__).resolve().parent.parent / 'docs/screenshots/long-assignee-layout.png'))

    def test_selected_users_and_labels_reopen_and_remove(self):
        d = self.dialog()
        self.assertEqual(d.assignees.values(), ['tester'])
        self.assertEqual(d.labels.values(), ['Документы'])
        self.assertIn('tester', d.assignees.list.item(0).text())
        self.assertEqual(d.labels.list.item(0).text(), 'Документы')
        for field in [d.assignees, d.labels]:
            field.list.setCurrentRow(0)
            QTest.mouseClick(field.remove_button, Qt.LeftButton)
            self.assertEqual(field.values(), [])
        QTest.mouseClick(d.save_button, Qt.LeftButton)
        wait_for(lambda: not d.pending and not d.jobs)
        saved = self.store.detail(self.result['id'])
        self.assertEqual(saved['assignees'], [])
        self.assertEqual(saved['labels'], [])
        reopened = self.dialog()
        choose_option(reopened.assignees.combo, 'tester', mouse=True)
        choose_option(reopened.labels.combo, 'Документы')
        QTest.mouseClick(reopened.save_button, Qt.LeftButton)
        wait_for(lambda: not reopened.pending and not reopened.jobs)
        saved = self.store.detail(self.result['id'])
        self.assertEqual(saved['assignees'], ['tester'])
        self.assertEqual(saved['labels'], ['Документы'])

    def test_catalog_dialog_add_and_refresh(self):
        d = CatalogDialog(self.store, self.bid, 'users')
        self.windows.append(d)
        d.show()
        wait_for(lambda: not d.jobs)
        d.login.setText('petrov')
        d.name.setText('Петров Пётр')
        QTest.mouseClick(d.save_button, Qt.LeftButton)
        wait_for(lambda: not d.jobs)
        self.assertTrue(any('Петров Пётр' in d.list.topLevelItem(i).text(0) for i in range(d.list.topLevelItemCount())))
        self.grant_all(self.bid)
        task = self.dialog()
        self.assertTrue(any(task.assignees.combo.itemData(i) == 'petrov' for i in range(task.assignees.combo.count())))
        label = CatalogDialog(self.store, self.bid, 'labels')
        self.windows.append(label)
        label.show()
        wait_for(lambda: not label.jobs)
        label.name.setText('Согласование')
        QTest.mouseClick(label.save_button, Qt.LeftButton)
        wait_for(lambda: not label.jobs)
        task.load_catalogs()
        wait_for(lambda: not task.jobs)
        self.assertGreaterEqual(task.labels.combo.findData('Согласование'), 0)

    def test_create_task_has_dropdowns_without_catalog_navigation(self):
        from PyQt5.QtWidgets import QPushButton
        d = TaskDialog(self.store, self.columns,
                       {'board_id': self.bid, 'column_id': self.columns[0]['id']})
        self.windows.append(d)
        d.show()
        wait_for(lambda: not d.jobs)
        self.assertGreater(d.assignees.combo.count(), 1)
        self.assertGreater(d.labels.combo.count(), 1)
        for b in d.findChildren(QPushButton):
            self.assertNotIn('справочник', (b.toolTip() + b.accessibleName()).lower())
            self.assertNotEqual(b.text(), '+')
        choose_option(d.assignees.combo, 'tester')
        self.assertIn('tester', d.assignees.values())

    def test_readable_history_and_all_priorities(self):
        self.store.save_user('tester', 'Тестировщик', self.store.profile()['id'])
        data = self.store.detail(self.result['id'])
        data['due_date'] = '2027-04-01'
        data['column_id'] = self.columns[2]['id']
        data['priority'] = 'Срочный'
        data['description'] = '<b>Обычный текст, не разметка</b>'
        self.store.save_task(data)
        d = self.dialog()
        text = d.history.toPlainText()
        self.assertEqual(d.description.toPlainText(), data['description'])
        self.assertIn('Приоритет: Высокий → Срочный', text)
        self.assertIn('Колонка: Входящие → В работе', text)
        self.assertIn('Срок: 01.01.2020 → 01.04.2027', text)
        self.assertIn('Тестировщик', text)
        self.assertNotIn('"column_id"', text)
        self.assertNotIn('"assignees"', text)
        self.assertIn('&lt;b&gt;', history_html(self.store.detail(self.result['id'])['history'], self.columns))
        self.assertEqual(d.comments.toPlainText().strip(), 'Пока нет комментариев.')
        self.store.comment(self.result['id'], 'Проверил изменения')
        d.render_extras(self.store.detail(self.result['id']))
        self.assertIn('Проверил изменения', d.comments.toPlainText())
        self.assertNotIn('Приоритет: Высокий → Срочный', d.comments.toPlainText())
        self.assertIn('Приоритет: Высокий → Срочный', d.history.toPlainText())
        self.assertEqual(len(d.priority.buttons), 4)
        self.assertEqual(sum(b.isChecked() for b in d.priority.buttons.values()), 1)
        self.assertEqual(len({v[0] for v in PRIORITIES.values()}), 4)
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        evidence.mkdir(parents=True, exist_ok=True)
        d.tabs.setCurrentIndex(2)
        APP.processEvents()
        d.grab().save(str(evidence / 'history-linux.png'))
        d.tabs.setCurrentIndex(0)
        d.assignees.combo.showPopup()
        APP.processEvents()
        d.assignees.combo.view().window().grab().save(str(evidence / 'assignees-popup-linux.png'))
        d.assignees.combo.hidePopup()

    def test_priorities_board_and_narrow_layout(self):
        titles = ['Проверить реквизиты договора', 'Подготовить письмо партнёрам', 'Согласовать проект документа', 'Отправить итоговый комплект']
        for i, priority in enumerate(PRIORITIES):
            self.store.save_task({'board_id': self.bid, 'column_id': self.columns[i]['id'], 'title': titles[i], 'priority': priority, 'assignees': ['tester'], 'due_date': '2027-04-01', 'labels': ['Документы']})
        w = MainWindow(str(self.store.folder))
        self.windows.append(w)
        w.resize(1640, 900)
        w.show()
        w.timer.stop()
        wait_for(lambda: bool(w.card_lists) and not w.loading)
        QTest.qWait(100)
        evidence = Path(__file__).resolve().parent.parent / 'docs/screenshots'
        evidence.mkdir(parents=True, exist_ok=True)
        w.grab().save(str(evidence / 'priorities-linux.png'))
        w.resize(1000, 650)
        QTest.qWait(100)
        self.assertGreater(w.scroll.horizontalScrollBar().maximum(), 0)
        w.grab().save(str(evidence / 'board-narrow-linux.png'))

    def test_background_refresh_does_not_replace_form(self):
        d = self.dialog()
        d.description.setPlainText('Мой текст')
        selected = d.assignees.values()
        self.store.save_user('new-colleague', 'Новый сотрудник')
        self.grant_all(self.bid)
        self.store.add_label(self.bid, 'Новая метка коллеги')
        other = self.store.detail(self.result['id'])
        other['description'] = 'Текст коллеги'
        self.store.save_task(other)
        d.refresh_extras()
        wait_for(lambda: not d.jobs)
        self.assertEqual(d.description.toPlainText(), 'Мой текст')
        self.assertIn('изменения коллег', d.status.text())
        self.assertGreaterEqual(d.assignees.combo.findData('new-colleague'), 0)
        self.assertGreaterEqual(d.labels.combo.findData('Новая метка коллеги'), 0)
        self.assertEqual(d.assignees.values(), selected)


if __name__ == '__main__':
    unittest.main()
