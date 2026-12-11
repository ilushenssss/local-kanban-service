from concurrent.futures import ThreadPoolExecutor, TimeoutError
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event
import time
import unittest
from support import add_active_user
from kanban.store import Store, SCHEMA, SCHEMA_VERSION, AccessDenied, AccessRestricted


class PermissionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.admin = Store(self.root / 'data', 'admin')
        self.admin.initialize_admin('admin')
        self.mid = add_active_user(self.admin, 'manager', 'Менеджер')
        self.eid = add_active_user(self.admin, 'employee', 'Сотрудник')
        self.admin.set_role(self.mid, 'manager')
        self.manager = Store(self.admin.folder, 'manager')
        self.employee = Store(self.admin.folder, 'employee')
        self.bid = self.manager.board_action('Доска менеджера')
        self.manager.set_board_access(self.bid, [self.eid], self.mid)
        self.task = self.manager.save_task({'board_id': self.bid, 'column_id': self.manager.columns(self.bid)[0]['id'], 'title': 'Задача'})

    def test_kris_creation_requires_management_role_and_serializes_initial_creation(self):
        board = self.manager.board_action('Проект / Версия', column_names=['Проект ТИ'])
        self.admin.set_board_access(board, [self.eid], self.mid, task_editors=[self.eid])
        self.admin.link_redmine_issue(board, 42, 'ТИ', 'Проект ТИ', 'Проект ТИ')
        with self.assertRaises(AccessDenied):
            self.employee.kris_creation_context(board, 42)
        expected = {'project': 'Проект', 'revision': 1, 'parent_id': None}
        self.assertEqual(self.manager.kris_creation_context(board, 42), expected)
        self.assertEqual(self.admin.kris_creation_context(board, 42), expected)
        plan = self.manager.kris_creation_context(board, 42, include_people=True)
        self.assertIn({'id': self.eid, 'login': 'employee', 'display_name': 'Сотрудник'}, plan['people'])
        self.admin.set_user_restricted(self.eid, True)
        plan = self.manager.kris_creation_context(board, 42, include_people=True)
        self.assertNotIn(self.eid, {person['id'] for person in plan['people']})
        with self.manager.reserve_kris_parent(49, 42):
            with self.assertRaisesRegex(ValueError, 'уже создаёт'):
                with self.admin.reserve_kris_parent(49, 42):
                    self.fail('Duplicate KRIS TI creation was allowed')
        with self.admin.reserve_kris_parent(49, 42):
            self.assertEqual(self.admin.kris_creation_context(board, 42), expected)

    def test_admin_refresh_takes_priority_over_manager_and_pending_personal_task(self):
        private_board = self.employee.board_action('Личная очередь', personal=True)
        column = self.employee.columns(private_board)[0]['id']
        manager_column = self.manager.columns(self.bid)[0]['id']
        project = self.admin.board_action('Проект / Версия', column_names=['ТИ открыто'])
        first_write = Event()
        finish_first = Event()
        manager_started = Event()
        manager_saved = Event()
        finish_manager = Event()
        admin_started = Event()
        admin_saved = Event()
        finish_admin = Event()
        employee_waiting = Event()
        notices = []
        order = []

        def notify_wait(waiting):
            notices.append(waiting)
            if waiting:
                employee_waiting.set()

        self.employee.write_priority.on_wait = notify_wait
        self.employee.timeout = 0.1

        def save_task(title):
            return self.employee.save_task({'board_id': private_board, 'column_id': column, 'title': title})

        def employee():
            def running_write(c, uid):
                first_write.set()
                self.assertTrue(finish_first.wait(5))
                order.append('employee-first-save')
            self.employee.write('test_running_write', [], running_write)
            save_task('Следующая задача')
            order.append('employee-resumed')

        def manager():
            with self.manager.write_priority.operation():
                manager_started.set()
                self.manager.save_task(dict(board_id=self.bid, column_id=manager_column, title='Задача менеджера'))
                order.append('manager')
                manager_saved.set()
                self.assertTrue(finish_manager.wait(5))

        def admin():
            with self.admin.write_priority.operation():
                admin_started.set()
                self.admin.link_redmine_issue(project, 42, 'ТИ', 'ТИ открыто', 'ТИ открыто')
                order.append('admin')
                admin_saved.set()
                self.assertTrue(finish_admin.wait(5))

        with ThreadPoolExecutor(max_workers=3) as executor:
            worker = executor.submit(employee)
            try:
                self.assertTrue(first_write.wait(5))
                manager_action = executor.submit(manager)
                self.assertTrue(manager_started.wait(5))
                admin_action = executor.submit(admin)
                self.assertTrue(admin_started.wait(5))
                self.assertFalse(admin_saved.is_set())
                finish_first.set()
                self.assertTrue(admin_saved.wait(5))
                self.assertTrue(employee_waiting.wait(5))
                self.assertFalse(manager_saved.is_set())
                with self.assertRaises(TimeoutError):
                    worker.result(timeout=0.2)
                finish_admin.set()
                self.assertTrue(manager_saved.wait(5))
                self.assertFalse(worker.done())
            finally:
                finish_first.set()
                finish_admin.set()
                finish_manager.set()
            for action in (worker, manager_action, admin_action):
                action.result(timeout=5)

        self.assertEqual(order, ['employee-first-save', 'admin', 'manager', 'employee-resumed'])
        self.assertEqual(notices, [True, False])

    def test_expired_priority_is_ignored_and_failed_action_releases_its_lease(self):
        folder = self.admin.write_priority.folder
        folder.mkdir(exist_ok=True)
        expired = folder / '2-interrupted'
        expired.touch()
        past = time.time() - 3600
        os.utime(expired, (past, past))
        with self.employee.exclusive():
            self.assertTrue(self.employee.lock.exists())
        with self.assertRaisesRegex(ValueError, 'Ошибка обновления'):
            with self.admin.write_priority.operation():
                raise ValueError('Ошибка обновления')
        self.assertEqual(list(folder.iterdir()), [expired])

    def test_archiving_project_boards_uses_target_board_management_permissions(self):
        own = self.manager.board_action('Проект / Доска менеджера')
        other = self.admin.board_action('Проект / Доска администратора')
        _, _, _, _, _, catalogs, _ = self.manager.board_snapshot(other, {}, 'board')
        self.assertEqual(catalogs['manageable_project_boards'], [own])
        with self.assertRaises(AccessDenied):
            self.manager.board_action('', other, archive=True)
        self.manager.board_action('Устаревшее название', own, archive=True)
        with self.admin.connection() as c:
            archived = c.execute('SELECT name,archived FROM boards WHERE id=?', (own,)).fetchone()
        self.assertEqual(tuple(archived), ('Проект / Доска менеджера', 1))

    def test_project_board_deletion_can_be_retried_by_its_manager(self):
        name = 'Проект / Версия'
        own = self.manager.board_action(name)
        other = self.admin.board_action('Проект / Чужая доска')
        with self.assertRaises(AccessDenied):
            self.manager.delete_project_board(other, 'Проект / Чужая доска')
        self.assertEqual(self.manager.delete_project_board(own, name, 'delete-board'), 0)
        self.assertEqual(self.manager.delete_project_board(own, name, 'delete-board'), 0)

    def test_kris_project_settings_require_management_and_an_active_project(self):
        project = 'Разработка'
        self.manager.board_action(f'{project} / Версия')
        self.admin.require_kris_project_settings(project)
        self.manager.require_kris_project_settings(project)
        with self.assertRaises(AccessDenied):
            self.employee.require_kris_project_settings(project)
        with self.assertRaises(AccessDenied):
            self.admin.require_kris_project_settings('Доска менеджера')

    def test_ti_approval_requires_external_edit_rights_and_an_active_card(self):
        board = self.manager.board_action('Проект / Версия', column_names=['ТИ открыто'])
        self.admin.set_board_access(board, [self.eid], self.mid, task_editors=[self.eid])
        self.manager.link_redmine_issue(board, 42, 'ТИ', 'ТИ открыто', 'ТИ открыто')
        revision = self.manager.ti_approval_context(board, 42)
        with self.assertRaises(AccessDenied):
            self.employee.ti_approval_context(board, 42)
        with self.assertRaises(AccessDenied):
            self.employee.save_ti_approval(board, 42, revision, '', 'forbidden')
        self.manager.save_ti_approval(board, 42, revision, '', 'approved')
        with self.assertRaisesRegex(ValueError, 'Карточка ТИ изменилась'):
            self.manager.save_ti_approval(board, 42, revision, '', 'outdated')
        self.manager.set_ti_archived(board, 42, revision + 1, True)
        with self.assertRaisesRegex(ValueError, 'вне архива'):
            self.manager.ti_approval_context(board, 42)

    def test_ti_bug_links_require_board_access_and_an_active_card(self):
        board = self.manager.board_action('Проект / Версия', column_names=['ТИ открыто'])
        self.admin.set_board_access(board, [self.eid], self.mid)
        self.manager.link_redmine_issue(board, 42, 'ТИ', 'ТИ открыто', 'ТИ открыто')
        current, = self.employee.redmine_tasks(board, issue_id=42)
        with self.assertRaises(AccessDenied):
            self.employee.redmine_tasks(board, issue_id=42, editable=True)
        self.employee.save_ti_bug_links(board, 42, current['revision'], ['7'], '', 'linked')
        linked, = self.manager.redmine_tasks(board, issue_id=42)
        self.assertEqual(linked['issue_references']['bugs'], ['7'])
        self.manager.set_ti_archived(board, 42, linked['revision'], True)
        with self.assertRaisesRegex(ValueError, 'вне архива'):
            self.employee.save_ti_bug_links(board, 42, linked['revision'], ['8'], '', 'archived')
        self.admin.set_board_access(board, [], self.mid)
        with self.assertRaises(AccessDenied):
            self.employee.save_ti_bug_links(board, 42, linked['revision'], ['8'], '', 'forbidden')

    def test_restart_request_is_admin_only_and_repeated_click_keeps_the_countdown(self):
        self.assertIsNone(Store.read_client_restart(self.admin.folder))
        for client in (self.manager, self.employee):
            with self.assertRaises(AccessDenied):
                client.request_client_restart()
        issued = self.admin.request_client_restart('restart')
        self.assertEqual(self.admin.request_client_restart('restart'), issued)
        self.assertEqual(self.admin.request_client_restart(), issued)
        self.admin.set_user_restricted(self.eid, True)
        self.assertEqual(Store.read_client_restart(self.employee.folder), issued)
        with self.admin.connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM access_history WHERE operation='client_restart'").fetchone()[0], 1)

    def test_restrict_and_restore_app_access(self):
        tid = self.task['id']
        admin_id = self.admin.profile()['id']
        for client in (self.employee, self.manager):
            with self.assertRaises(AccessDenied):
                client.set_user_restricted(self.eid, True, message='Текст блокировки')
        with self.assertRaises(ValueError):
            self.admin.set_user_restricted(admin_id, True)
        note = 'Свяжитесь с администратором.\nДоступ восстанавливается по заявке.'
        self.assertTrue(self.admin.set_user_restricted(self.eid, True, 'restrict', message=note))
        self.assertTrue(self.admin.set_user_restricted(self.eid, True, 'restrict', message=note))
        with self.assertRaises(AccessRestricted) as startup:
            Store(self.admin.folder, 'employee')
        self.assertEqual(startup.exception.screen_message, note)
        for action in (self.employee.boards, lambda: self.employee.detail(tid),
                       lambda: self.employee.notification_snapshot(0), self.employee.timezone,
                       lambda: self.employee.comment(tid, 'Запись после блокировки')):
            with self.assertRaises(AccessRestricted) as current:
                action()
            self.assertEqual(current.exception.screen_message, note)
        with self.assertRaises(ValueError):
            self.admin.set_role(self.eid, 'admin')
        self.assertFalse(self.admin.set_user_restricted(self.eid, False))
        self.assertEqual(self.employee.profile()['role'], 'employee')
        self.assertEqual(self.employee.detail(tid)['title'], 'Задача')
        self.assertEqual(Store(self.admin.folder, 'employee').boards()[0]['id'], self.bid)
        with self.admin.connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM access_history WHERE operation='user_restricted' "
                                       "AND payload IN (?,?)", (f'[{self.eid}, true]', f'[{self.eid}, false]')).fetchone()[0], 3)
        self.admin.set_user_restricted(self.eid, True)
        with self.assertRaises(AccessRestricted) as default:
            self.employee.boards()
        self.assertEqual(default.exception.screen_message, 'Доступ в TeamSync ограничен администратором')

    def test_employee_task_rights_are_admin_only_and_board_scoped(self):
        task = self.employee.detail(self.task['id'])
        task['title'] = 'Правка сотрудника'
        new = {'board_id': self.bid, 'column_id': task['column_id'], 'title': 'Новая'}
        second = self.manager.board_action('Другая доска')
        self.manager.set_board_access(second, [self.eid], self.mid)
        other = self.manager.save_task({'board_id': second, 'column_id': self.manager.columns(second)[0]['id'],
                                        'title': 'Другая задача'})
        with self.assertRaises(AccessDenied):
            self.employee.save_task(task)
        with self.assertRaises(AccessDenied):
            self.employee.save_task(new)
        with self.assertRaises(AccessDenied):
            self.manager.set_board_access(self.bid, [self.eid], self.mid, task_editors=[self.eid])
        self.admin.set_board_access(self.bid, [self.eid], self.mid, task_editors=[self.eid])
        self.manager.set_board_access(self.bid, [self.eid], self.mid)
        self.assertTrue(self.employee.catalogs(self.bid)['permissions']['create'])
        self.assertFalse(self.employee.catalogs(second)['permissions']['edit'])
        self.employee.save_task(new, 'create-on-granted-board')
        self.employee.save_task(task)
        with self.assertRaises(AccessDenied):
            self.employee.save_task(self.employee.detail(other['id']))
        with self.assertRaises(AccessDenied):
            self.employee.save_task({'board_id': second, 'column_id': self.manager.columns(second)[0]['id'],
                                     'title': 'Нельзя'})
        for operation in (lambda: self.employee.board_action('Новая'),
                          lambda: self.employee.set_board_access(self.bid, [], self.mid),
                          lambda: self.employee.add_label(self.bid, 'Новая'),
                          lambda: self.employee.save_user('other', 'Другой'),
                          lambda: self.employee.backup(self.root / 'backups')):
            with self.assertRaises(AccessDenied):
                operation()
        task = self.employee.detail(self.task['id'])
        task['archived'] = True
        with self.assertRaises(AccessDenied):
            self.employee.save_task(task)
        task['archived'] = False
        task['labels'] = ['Новая']
        with self.assertRaises(AccessDenied):
            self.employee.save_task(task)
        self.admin.set_board_access(self.bid, [self.eid], self.mid, task_editors=[])
        with self.assertRaises(AccessDenied):
            self.employee.save_task(new, 'create-on-granted-board')
        with self.assertRaises(AccessDenied):
            self.employee.save_task(self.employee.detail(self.task['id']))
        self.employee.comment(self.task['id'], 'Можно обсуждать задачи')
        self.admin.set_board_access(self.bid, [self.eid], self.mid, task_editors=[self.eid])
        self.manager.set_board_access(self.bid, [], self.mid)
        self.manager.set_board_access(self.bid, [self.eid], self.mid)
        self.assertFalse(self.employee.catalogs(self.bid)['permissions']['create'])

    def test_revoke_covers_read_write_attachment_and_retries(self):
        source = self.root / 'source.txt'
        source.write_text('secret')
        aid = self.manager.attach(self.task['id'], source)
        stale = self.employee.detail(self.task['id'])
        self.employee.comment(self.task['id'], 'Сообщение', 'same-request')
        self.manager.set_board_access(self.bid, [], self.mid)
        self.assertEqual(self.employee.boards(), [])
        for operation in (lambda: self.employee.detail(self.task['id']),
                          lambda: self.employee.tasks(self.bid),
                          lambda: self.employee.columns(self.bid),
                          lambda: self.employee.catalogs(self.bid),
                          lambda: self.employee.download(aid, self.root / 'leak'),
                          lambda: self.employee.save_task(stale),
                          lambda: self.employee.comment(self.task['id'], 'Сообщение', 'same-request')):
            with self.assertRaises(AccessDenied):
                operation()
        self.assertFalse((self.root / 'leak').exists())

    def test_manager_only_owns_own_boards_and_cannot_promote(self):
        other = self.admin.board_action('Административная')
        with self.assertRaises(AccessDenied):
            self.manager.board_access(other)
        self.admin.set_board_access(other, [self.mid], self.admin.profile()['id'])
        self.manager.save_task({'board_id': other, 'column_id': self.admin.columns(other)[0]['id'], 'title': 'Доступная'})
        with self.assertRaises(AccessDenied):
            self.manager.board_action('Чужая', other)
        with self.assertRaises(AccessDenied):
            self.manager.set_role(self.eid, 'manager')
        with self.assertRaises(AccessDenied):
            self.manager.set_board_access(self.bid, [], self.admin.profile()['id'])

    def test_manager_can_sync_unassigned_shared_boards(self):
        work = self.admin.board_action('Рабочая')
        project = self.admin.board_action('Проект / Релиз')
        private = self.admin.board_action('Личная', personal=True)
        self.assertEqual({board['id'] for board in self.manager.boards()}, {work, project, self.bid})
        self.assertEqual(self.manager.board_cards(work), [])
        with self.assertRaises(AccessDenied):
            self.manager.board_cards(private)
        column = self.manager.columns(project)[0]
        permissions = self.manager.catalogs(project)['permissions']
        self.assertTrue(permissions['sync_integrations'])
        for action in ('create', 'edit', 'archive', 'edit_external', 'manage'):
            self.assertFalse(permissions[action])
        with self.assertRaises(AccessDenied):
            self.manager.save_task({'board_id': project, 'column_id': column['id'], 'title': 'Задача'})
        with self.assertRaises(AccessDenied):
            self.manager.set_redmine_sppi_project(project, 'Другой проект')

        self.admin.set_redmine_sppi_project(project, 'СППИ')
        self.admin.set_redmine_basis_project(project, 'Основания')
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.admin.set_connection_settings(bugzilla_config=config)
        self.manager.link_redmine_issue(project, 101, 'Из Redmine', column['name'], column['name'])
        update = (102, None, 'Из СППИ', column['name'], column['name'], 'ТИ', [], {}, None)
        self.assertEqual(self.manager.update_redmine_tasks(project, [update], sppi_project='СППИ'), [])
        self.assertEqual({task['issue_id'] for task in self.admin.redmine_tasks(project)}, {101, 102})
        self.manager.save_redmine_summary(project, 'Проект / Релиз', 'СППИ', [])
        self.manager.save_identification_cards(project, 'Основания', [])
        self.manager.save_bugzilla_cards(project, config, {'42': {'id': 42, 'summary': 'Баг'}}, replace=True)
        self.assertEqual(self.admin.bugzilla_board_snapshot(project)['cards']['42']['summary'], 'Баг')
        with self.assertRaises(AccessDenied):
            self.employee.save_bugzilla_cards(project, config, {})
        with self.assertRaises(ValueError):
            self.manager.save_bugzilla_cards(work, config, {})

    def test_single_admin_transfer_and_no_reinitialization(self):
        with self.assertRaises(ValueError):
            self.admin.initialize_admin('employee')
        with self.assertRaises(ValueError):
            self.admin.set_role(self.admin.profile()['id'], 'employee')
        self.admin.set_role(self.eid, 'admin')
        self.assertEqual(self.admin.profile()['role'], 'manager')
        self.assertEqual(self.employee.profile()['role'], 'admin')
        with self.assertRaises(AccessDenied):
            self.admin.set_role(self.mid, 'employee')
        with self.employee.connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0], 1)
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("UPDATE users SET role='admin' WHERE id=?", (self.mid,))

    def test_requests_are_bound_to_actor(self):
        self.manager.comment(self.task['id'], 'Текст', 'request')
        with self.assertRaises(ValueError):
            self.employee.comment(self.task['id'], 'Текст', 'request')

    def test_bootstrap_cli_keeps_existing_data_and_refuses_second_admin(self):
        script = Path(__file__).resolve().parent.parent / 'tools/init_admin.py'
        missing = subprocess.run([sys.executable, str(script), '--data', str(self.root / 'missing'), '--account', 'someone'], capture_output=True)
        self.assertNotEqual(missing.returncode, 0)
        self.assertFalse((self.root / 'missing').exists())
        folder = self.root / 'fresh'
        Store(folder, 'old-user')
        result = subprocess.run([sys.executable, str(script), '--data', str(folder), '--account', 'old-user'], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = subprocess.run([sys.executable, str(script), '--data', str(folder), '--account', 'intruder'], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(Store(folder, 'old-user').profile()['role'], 'admin')

    def test_v2_migration_preserves_data_and_requires_explicit_admin(self):
        folder = self.root / 'legacy'
        folder.mkdir()
        with sqlite3.connect(folder / 'kanban.db') as c:
            c.executescript(SCHEMA)
            c.execute("INSERT INTO users VALUES(7,'legacy','Прежний сотрудник')")
            c.execute("INSERT INTO boards VALUES(9,'Старая доска',0,'2026-01-01')")
            c.execute('CREATE TABLE team_messages(id INTEGER PRIMARY KEY,user_id INTEGER,body TEXT,created_at TEXT)')
            c.execute("INSERT INTO team_messages VALUES(1,7,'Переписка','2026-01-01')")
            c.execute('PRAGMA user_version=2')
        migrated = Store(folder, 'legacy')
        with self.assertRaises(AccessDenied):
            migrated.boards()
        migrated.initialize_admin('legacy')
        self.assertEqual(migrated.profile()['id'], 7)
        self.assertEqual(migrated.boards()[0]['id'], 9)
        self.assertEqual(migrated.team_chat(board_id=next(b['id'] for b in migrated.boards() if b['name'] == 'С-А'))['messages'][0]['body'], 'Переписка')
        with migrated.connection() as c:
            self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
            self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())
