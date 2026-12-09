import contextlib
import copy
import json
import multiprocessing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from support import add_active_user
from kanban.store import SCHEMA_VERSION, Store, Conflict, Busy, AccessDenied
from unittest.mock import patch
from tools.restore import restore


def create_concurrent(folder, title):
    s = Store(folder, title)
    s.save_task({'board_id': 1, 'column_id': 1, 'title': title})


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.s = Store(self.root / 'data', 'alice')
        self.s.initialize_admin('alice')
        self.bid = self.s.board_action('Отдел')
        bob = add_active_user(self.s, 'bob', 'bob')
        self.s.set_board_access(self.bid, [bob], self.s.profile()['id'])
        self.cols = self.s.columns(self.bid)
        self.base = {'board_id': self.bid, 'column_id': self.cols[0]['id'], 'title': 'Проверить договор', 'description': 'Описание', 'assignees': ['alice', 'bob'], 'labels': ['Документы'], 'checklist': [{'text': 'Подписать', 'done': 0}]}
    def tearDown(self):
        self.temp.cleanup()

    def test_new_users_request_access_once_and_only_admin_can_approve(self):
        from kanban.store import AccessRestricted

        manual_id = self.s.save_user('manual', 'Новый сотрудник')
        self.assertEqual(self.s.notification_snapshot(0)['joins'], [])
        for login in ('manual', 'automatic', 'manual'):
            with self.assertRaises(AccessRestricted):
                Store(self.s.folder, login)
        joins = self.s.notification_snapshot(0)['joins']
        self.assertEqual([(row['joined_user_id'], row['login']) for row in joins],
                         [(manual_id, 'manual'), (joins[1]['joined_user_id'], 'automatic')])
        self.assertTrue(all(row['access_requested'] for row in joins))
        automatic_id = joins[1]['joined_user_id']
        self.s.set_user_restricted(manual_id, False)
        manual = Store(self.s.folder, 'manual')
        for role in ('employee', 'manager'):
            self.s.set_role(manual_id, role)
            self.assertEqual(manual.notification_snapshot(0)['joins'], [])
            with self.assertRaises(AccessDenied):
                manual.mark_notification_read('join', joins[1]['id'])
            with self.assertRaises(AccessDenied):
                manual.set_user_restricted(automatic_id, False)
        manual.record_activity()
        self.assertEqual(self.s.notification_snapshot(0)['joins'], joins)
        self.s.mark_notification_read('join', joins[0]['id'])
        self.assertEqual(self.s.notification_snapshot(0)['joins'], joins[1:])

    def test_legacy_user_insert_starts_restricted(self):
        with sqlite3.connect(self.s.db) as connection:
            connection.execute("INSERT INTO users(login,display_name) VALUES('legacy-client','Legacy')")
        with self.assertRaisesRegex(ValueError, 'ограничен администратором'):
            Store(self.s.folder, 'legacy-client')
        (request,) = self.s.notification_snapshot(0)['joins']
        self.assertEqual(request['login'], 'legacy-client')
        self.assertTrue(request['access_requested'])
    def create(self):
        r = self.s.save_task(self.base)
        return self.s.detail(r['id'])

    def test_team_message_reader_list_respects_board_and_excludes_sender(self):
        bob = Store(self.s.folder, 'bob')
        third = add_active_user(self.s, 'third', 'Третий сотрудник')
        outsider = Store(self.s.folder, 'third')
        self.s.set_board_access(self.bid, [bob.profile()['id'], third], self.s.profile()['id'])
        first = self.s.team_send('Первое', board_id=self.bid)
        second = self.s.team_send('Второе', board_id=self.bid)
        self.s.team_mark_read(second, self.bid)
        bob.team_mark_read(first, self.bid)
        outsider.team_mark_read(second, self.bid)
        self.assertEqual(self.s.team_message_readers(self.bid, first), ['bob', 'Третий сотрудник'])
        self.assertEqual(self.s.team_message_readers(self.bid, second), ['Третий сотрудник'])
        self.s.set_board_access(self.bid, [bob.profile()['id']], self.s.profile()['id'])
        self.assertEqual(self.s.team_message_readers(self.bid, second), [])
        with self.assertRaises(AccessDenied):
            outsider.team_message_readers(self.bid, first)

    def test_activity_is_owner_scoped_throttled_and_hidden_from_employees(self):
        bob = Store(self.s.folder, 'bob')
        second_session = Store(self.s.folder, 'bob')

        def active_time():
            return next(row['last_active_at'] for row in self.s.employee_directory()['users'] if row['login'] == 'bob')

        self.assertIsNone(active_time())
        with patch('kanban.store.now', return_value='2026-11-29T12:34:00Z'):
            bob.record_activity()
        with patch('kanban.store.now', return_value='2026-11-29T12:34:59Z'):
            second_session.record_activity()
        self.assertEqual(active_time(), '2026-11-29T12:34:00Z')
        with patch('kanban.store.now', return_value='2026-11-29T12:35:00Z'):
            second_session.record_activity()
        self.assertEqual(active_time(), '2026-11-29T12:35:00Z')
        self.assertTrue(all('last_active_at' not in row for row in bob.employee_directory()['users']))
        self.assertIsNone(next(row['last_active_at'] for row in self.s.employee_directory()['users'] if row['login'] == 'alice'))
        self.s.set_user_restricted(bob.profile()['id'], True)
        with self.assertRaises(AccessDenied):
            bob.record_activity()
        self.assertEqual(active_time(), '2026-11-29T12:35:00Z')

    def test_only_admin_can_change_shared_redmine_settings(self):
        member = Store(self.s.folder, 'bob')
        self.assertIsNone(member.redmine_settings())
        with self.assertRaises(AccessDenied):
            member.set_redmine_settings('https://redmine.example.test', {})
        with self.assertRaises(ValueError):
            self.s.set_redmine_settings('https://login:secret@redmine.example.test', {})
        settings = self.s.set_redmine_settings('https://redmine.example.test/', {' Новый ': 'Проект ТИ'})
        self.assertEqual(settings, {'url': 'https://redmine.example.test', 'statuses': {'новый': 'Проект ТИ'}})
        self.assertEqual(member.redmine_settings(), settings)

    def test_only_admin_can_change_shared_bugzilla_settings(self):
        member = Store(self.s.folder, 'bob')
        self.assertEqual(member.bugzilla_settings(), {'url': '', 'domain': ''})
        with self.s.connection() as c:
            c.execute("INSERT INTO settings VALUES('bugzilla_url','https://legacy.example.test')")
            c.commit()
        self.assertEqual(member.bugzilla_settings(), {'url': 'https://legacy.example.test', 'domain': ''})
        config = {'url': ' https://bugs.example.test/bugzilla/ ', 'domain': '@Example.Test'}
        with self.assertRaises(AccessDenied):
            member.set_connection_settings(bugzilla_config=config)
        with self.assertRaises(ValueError):
            self.s.set_connection_settings(bugzilla_config=dict(config, url='https://login:secret@bugs.example.test'))
        with self.assertRaises(ValueError):
            self.s.set_connection_settings(redmine={'url': 'https://redmine.example.test', 'statuses': {}},
                                           bugzilla_config=dict(config, domain='someone@example.test'))
        self.assertIsNone(member.redmine_settings())
        self.s.set_connection_settings(bugzilla_config=config)
        self.assertEqual(member.bugzilla_settings(), {'url': 'https://bugs.example.test/bugzilla', 'domain': 'example.test'})

    def test_uot_exclusions_apply_to_manager_refresh_and_can_be_removed(self):
        url = 'https://redmine.example.test'
        project = {'id': 42, 'name': 'УОТ'}
        self.s.set_redmine_settings(url, {})
        self.s.set_uot_project(project)
        bob = Store(self.s.folder, 'bob')
        bob_id = bob.profile()['id']
        self.s.save_user('bob', 'Боб Петров', bob_id)
        self.s.set_role(bob_id, 'manager')
        self.s.save_user('alice', 'Анна Соколова', self.s.profile()['id'])
        self.s.set_uot_sector_head(self.s.profile()['id'], True)
        common = {'title': 'Задача УОТ', 'status': 'Новая', 'due_date': '', 'details': {'description': 'Детали'}}
        tasks = [dict(common, id=1, name='Анна Соколова', assignee_id=2),
                 dict(common, id=2, name='Петров Боб', assignee_id=3)]

        def refresh():
            source, updated = bob.uot_refresh_config()
            return bob.save_uot_tasks(source, updated, url, tasks)

        def visible(store):
            return {task['id'] for task in store.board_snapshot(None, {}, 'uot')[-1]['tasks']}

        self.assertEqual(self.s.uot_exclusion_settings()[1], set())
        self.assertEqual(refresh(), 0)
        self.assertEqual(visible(bob), {2})
        with self.assertRaises(AccessDenied):
            bob.uot_exclusion_settings()
        with self.assertRaises(AccessDenied):
            bob.set_uot_excluded_users([bob_id])
        self.s.set_uot_excluded_users([bob_id])
        reopened = Store(self.s.folder, 'alice')
        self.assertEqual(reopened.uot_exclusion_settings()[1], {bob_id})
        self.assertEqual(refresh(), 0)
        self.assertEqual(visible(bob), set())
        self.assertEqual(visible(reopened), {1})
        with self.assertRaises(AccessDenied):
            reopened.uot_task_context(2)
        reopened.set_uot_excluded_users([])
        self.assertEqual(refresh(), 0)
        self.assertEqual(visible(bob), {2})
        self.assertEqual(visible(reopened), {1, 2})

    def test_uot_snapshot_is_personal_and_managers_can_refresh_it(self):
        url = 'https://redmine.example.test'
        self.s.set_redmine_settings(url, {})
        project = {'id': 42, 'name': 'УОТ'}
        self.s.set_uot_project(project)
        bob = Store(self.s.folder, 'bob')
        bob_id = bob.profile()['id']
        self.s.save_user('bob', 'Боб Петров', bob_id)
        self.s.save_user('alice', 'Анна Соколова', self.s.profile()['id'])
        task = {'id': 101, 'name': 'Боб Петров', 'assignee_id': 3,
                'title': 'Назначено Бобу', 'status': 'Новая', 'due_date': '',
                'priority': 'Высокий', 'details': {'description': 'Детали Боба', 'progress': 0,
                                                  'start_date': '2026-12-01'}}
        for role in ('employee', 'manager'):
            self.s.set_role(bob_id, role)
            with self.assertRaises(AccessDenied):
                bob.set_uot_project(project)
            with self.assertRaises(AccessDenied):
                bob.set_uot_sector_head(bob_id, True)
            if role == 'employee':
                with self.assertRaises(AccessDenied):
                    bob.uot_refresh_config()
                with self.assertRaises(AccessDenied):
                    bob.save_uot_tasks(project, None, url, [task])
        self.assertEqual(bob.uot_refresh_config(), (project, None))
        bob.save_uot_tasks(project, None, url, [task])
        bob = Store(self.s.folder, 'bob')
        with sqlite3.connect(self.s.db) as connection:
            row = connection.execute("SELECT value FROM settings WHERE key='uot_tasks:bob'").fetchone()
            legacy = json.loads(row[0])[0]
            self.assertEqual(legacy.pop('start_date'), '2026-12-01')
            connection.execute("UPDATE settings SET value=? WHERE key='uot_tasks:bob'",
                               (json.dumps([legacy, dict(legacy, id=102, status='Аннулирована')]),))
        personal = bob.board_snapshot(None, {}, 'uot')[-1]
        self.assertEqual([row['id'] for row in personal['tasks']], [101])
        self.assertEqual(personal['tasks'][0]['start_date'], '2026-12-01')
        self.assertNotIn('description', personal['tasks'][0])
        with self.assertRaises(AccessDenied):
            bob.uot_task_context(102)
        detail, redmine_url = bob.uot_task_context(101)
        self.assertEqual((detail['description'], detail['progress'], detail['priority'], redmine_url),
                         ('Детали Боба', 0, 'Высокий', url))
        self.assertEqual(detail['assignee'], 'Боб Петров')
        with self.assertRaises(AccessDenied):
            self.s.uot_task_context(101)
        self.assertEqual(self.s.board_snapshot(None, {}, 'uot')[-1]['tasks'], [])
        self.s.set_uot_sector_head(self.s.profile()['id'], True)
        sector = self.s.board_snapshot(None, {}, 'uot')[-1]
        self.assertTrue(sector['sector_head'])
        self.assertEqual(sector['tasks'], personal['tasks'])
        self.assertEqual(self.s.uot_task_context(101), (detail, redmine_url))
        with self.assertRaises(AccessDenied):
            self.s.uot_task_context(102)
        self.s.set_user_restricted(bob_id, True)
        self.assertEqual(self.s.board_snapshot(None, {}, 'uot')[-1]['tasks'], [])
        with self.assertRaises(AccessDenied):
            self.s.uot_task_context(101)
        self.s.set_user_restricted(bob_id, False)
        self.s.set_uot_sector_head(self.s.profile()['id'], False)
        with self.assertRaises(ValueError):
            self.s.save_uot_tasks(project, None, url, [])
        self.assertEqual(bob.board_snapshot(None, {}, 'uot')[-1], personal)
        self.s.save_uot_tasks(project, personal['updated'], url, [dict(task, login='bob', name='Анна Соколова')])
        self.assertEqual(bob.board_snapshot(None, {}, 'uot')[-1]['tasks'], [])
        with self.assertRaises(AccessDenied):
            bob.uot_task_context(101)
        self.assertEqual([row['id'] for row in self.s.board_snapshot(None, {}, 'uot')[-1]['tasks']], [101])
        self.s.set_redmine_settings('https://other.example.test', {})
        self.assertEqual(self.s.board_snapshot(None, {}, 'uot')[-1],
                         {'project': project, 'updated': None, 'sector_head': False, 'tasks': []})

    def test_uot_matches_russian_names_and_ignores_logins(self):
        url = 'https://redmine.example.test'
        project = {'id': 42, 'name': 'УОТ'}
        self.s.set_redmine_settings(url, {})
        self.s.set_uot_project(project)
        bob = Store(self.s.folder, 'bob')
        self.s.save_user('bob', 'Семён Петров', bob.profile()['id'])
        task = {'id': 101, 'login': 'someone-else', 'name': 'ПЕТРОВ  Семен', 'assignee_id': 12, 'title': 'Задача',
                'status': 'Новая', 'due_date': ''}

        def refresh(*tasks):
            _, updated = self.s.uot_refresh_config()
            return self.s.save_uot_tasks(project, updated, url, list(tasks))

        self.assertEqual(refresh(task), 0)
        self.assertEqual([row['id'] for row in bob.board_snapshot(None, {}, 'uot')[-1]['tasks']], [101])
        self.assertEqual(refresh(task, dict(task, id=102, assignee_id=13)), 2)
        self.assertEqual(bob.board_snapshot(None, {}, 'uot')[-1]['tasks'], [])
        for name in ('', 'Семён', 'Semen Petrov', 'Иван Петров'):
            self.assertEqual(refresh(dict(task, name=name, login='BOB')), 1)
            self.assertEqual(bob.board_snapshot(None, {}, 'uot')[-1]['tasks'], [])
        add_active_user(self.s, 'other', 'Петров Семен')
        self.assertEqual(refresh(task), 1)
        self.assertEqual(bob.board_snapshot(None, {}, 'uot')[-1]['tasks'], [])
        self.assertEqual(refresh(dict(task, login='BOB')), 1)
        self.assertEqual(bob.board_snapshot(None, {}, 'uot')[-1]['tasks'], [])

    def test_ti_uot_deadlines_and_details_respect_revision_and_uot_access(self):
        url = 'https://redmine.example.test'
        project = {'id': 42, 'name': 'УОТ'}
        self.s.set_redmine_settings(url, {})
        self.s.set_uot_project(project)
        self.s.save_user('alice', 'Анна Соколова', self.s.profile()['id'])
        bob = Store(self.s.folder, 'bob')
        bob_id = bob.profile()['id']
        self.s.save_user('bob', 'Иван Петров', bob_id)
        column = 'Проект ТИ'
        board = self.s.board_action('Проект / Версия', column_names=[column])
        self.s.set_board_access(board, [bob_id], self.s.profile()['id'])
        for revision in (4, 5):
            self.s.link_redmine_issue(board, revision, f'ТИ-0028-26 р.{revision}', column, column)
        common = {'status': 'В работе', 'due_date': '2026-12-10', 'details': {'description': 'Полное описание'}}
        tasks = [dict(common, id=100, title='Разработать проект ТИ-0028р4', name='Анна Соколова', assignee_id=1),
                 dict(common, id=101, title='Согласовать', ti_keys=[(28, 4)], name='Иван Петров', assignee_id=2)]
        self.s.save_uot_tasks(project, None, url, tasks)

        def card_links(store):
            cards = store.board_snapshot(board, {}, 'board')[3]
            return {card['redmine_id']: [task['id'] for task in card.get('uot_tasks', [])] for card in cards}

        self.assertEqual(card_links(self.s), {4: [100], 5: []})
        self.assertEqual(card_links(bob), {4: [101], 5: []})
        self.s.set_uot_sector_head(self.s.profile()['id'], True)
        self.assertEqual(card_links(self.s), {4: [100, 101], 5: []})
        detail = bob.redmine_tasks(board, issue_id=4, include_uot=True)[0]['uot_tasks']
        self.assertEqual(detail, [{'id': 101, 'title': 'Согласовать', 'due_date': '2026-12-10', 'status': 'В работе'}])
        self.s.set_board_access(board, [], self.s.profile()['id'])
        with self.assertRaises(AccessDenied):
            bob.redmine_tasks(board, issue_id=4, include_uot=True)

    def test_ti_discussion_on_existing_database_and_board_access(self):
        column = 'Проект ТИ'
        board = self.s.board_action('Проект / Версия', column_names=[column])
        other = self.s.board_action('Проект / Другая версия', column_names=[column])
        for board_id, issue_id in ((board, 10), (board, 11), (other, 10)):
            self.s.link_redmine_issue(board_id, issue_id, 'ТИ', column, column)
        bob = Store(self.s.folder, 'bob')
        self.s.set_board_access(board, [bob.profile()['id']], self.s.profile()['id'])
        self.s.save_task(self.base)
        folder = self.root / 'old-copy'
        folder.mkdir()
        with contextlib.closing(sqlite3.connect(folder / 'kanban.db')) as saved, self.s.connection() as live:
            live.backup(saved)
            saved.execute('DROP TABLE ti_comments')
            self.assertEqual(saved.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)

        admin, employee = Store(folder, 'alice'), Store(folder, 'bob')
        with admin.connection() as connection:
            self.assertEqual(connection.execute('SELECT title FROM tasks').fetchone()[0], self.base['title'])
            self.assertEqual(connection.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
        message = employee.add_ti_comment(board, 10, '  Уточнить срок  ', 'retry-ti-message')
        self.assertEqual(employee.add_ti_comment(board, 10, 'Уточнить срок', 'retry-ti-message'), message)
        comments, _ = admin.ti_discussion(board, 10)
        self.assertEqual([(entry['id'], entry['login'], entry['body']) for entry in comments],
                         [(message, 'bob', 'Уточнить срок')])
        self.assertEqual(admin.ti_discussion(board, 10, after=message), ([], {}))
        self.assertEqual(admin.ti_discussion(board, 11), ([], {}))
        self.assertEqual(admin.ti_discussion(other, 10), ([], {}))
        admin.set_board_access(board, [], admin.profile()['id'])
        with self.assertRaises(AccessDenied):
            employee.ti_discussion(board, 10)
        with self.assertRaises(AccessDenied):
            employee.add_ti_comment(board, 10, 'Уточнить срок', 'retry-ti-message')
        revision = admin.redmine_tasks(board, issue_id=10)[0]['revision']
        admin.unlink_redmine_issue(board, 10, revision)
        with self.assertRaises(AccessDenied):
            admin.ti_discussion(board, 10)
        admin.link_redmine_issue(board, 10, 'ТИ', column, column)
        self.assertEqual(admin.ti_discussion(board, 10)[0][0]['body'], 'Уточнить срок')

    def test_ti_uot_matches_system_designation_on_existing_and_refreshed_snapshots(self):
        project = {'id': 42, 'name': 'УОТ'}
        url = 'https://redmine.example.test'
        self.s.set_redmine_settings(url, {})
        self.s.set_uot_project(project)
        self.s.save_user('alice', 'Анна Соколова', self.s.profile()['id'])
        column = 'Проект ТИ'
        board = self.s.board_action('Проект / Версия', column_names=[column])
        for issue_id, title in enumerate(('ТИ(Т-5)-0056 р.9', 'ТИ(Т-6)-0056 р.9',
                                          'ТИ(Т-5)-0056 р.8', 'ТИ-0056 р.9'), 1):
            self.s.link_redmine_issue(board, issue_id, title, column, column)
        task = {'id': 100, 'title': 'Т-5 система. Согласовать с … ТИ(Т-5)-0056р9 по …',
                'name': 'Анна Соколова', 'assignee_id': 1, 'status': 'В работе', 'due_date': '2026-12-10',
                'details': {'description': 'Полное описание'}}
        self.s.save_uot_tasks(project, None, url, [dict(task, ti_keys=[])])

        def verify_links():
            cards = self.s.board_snapshot(board, {}, 'board')[3]
            self.assertEqual({card['redmine_id']: [entry['id'] for entry in card.get('uot_tasks', [])]
                              for card in cards}, {1: [100], 2: [], 3: [], 4: []})
            detail = self.s.redmine_tasks(board, issue_id=1, include_uot=True)[0]['uot_tasks']
            self.assertEqual(detail, [{'id': 100, 'title': task['title'], 'due_date': '2026-12-10', 'status': 'В работе'}])

        verify_links()
        _, updated = self.s.uot_refresh_config()
        task['title'] = 'ТИ (т – 5) — 56-26 Р. 9'
        self.s.save_uot_tasks(project, updated, url, [task])
        verify_links()

    def test_project_update_times_are_shared_and_scoped_by_source_and_board(self):
        project = self.s.board_action('Проект / Версия', column_names=['Проект ТИ'])
        other = self.s.board_action('Проект / Другая')
        bob = Store(self.s.folder, 'bob')
        self.s.set_board_access(project, [bob.profile()['id']], self.s.profile()['id'])
        self.s.set_redmine_basis_project(project, 'Основания')
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.s.set_connection_settings(bugzilla_config=config)
        with patch('kanban.store.now', return_value='2026-12-01T10:00:00Z'):
            self.s.link_redmine_issue(project, 1, 'ТИ', 'Проект ТИ', 'Проект ТИ')
        with patch('kanban.store.now', return_value='2026-12-01T11:00:00Z'):
            self.s.save_identification_cards(project, 'Основания', [])
        with patch('kanban.store.now', return_value='2026-12-01T12:00:00Z'):
            self.s.save_bugzilla_cards(project, config, {})
        self.assertEqual(bob.board_snapshot(project, {}, 'board')[-2]['project_sync'], {
            'ti': '2026-12-01T10:00:00Z', 'id': '2026-12-01T11:00:00Z', 'bugs': '2026-12-01T12:00:00Z',
        })
        self.assertEqual(self.s.board_snapshot(other, {}, 'board')[-2]['project_sync'], {})
        with self.assertRaises(ValueError):
            self.s.save_identification_cards(project, 'Чужой проект', [])
        self.assertEqual(bob.board_snapshot(project, {}, 'board')[-2]['project_sync']['id'], '2026-12-01T11:00:00Z')
        self.s.set_redmine_basis_project(project, 'Новые основания')
        self.assertNotIn('id', bob.board_snapshot(project, {}, 'board')[-2]['project_sync'])

    def test_bugzilla_cards_are_shared_with_board_members_and_managers(self):
        board = self.s.board_action('Проект / Релиз')
        member = Store(self.s.folder, 'bob')
        add_active_user(self.s, 'outsider', 'outsider')
        outsider = Store(self.s.folder, 'outsider')
        self.s.set_board_access(board, [member.profile()['id']], self.s.profile()['id'])
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.s.set_connection_settings(bugzilla_config=config)
        self.assertIsNone(member.bugzilla_board_snapshot(board))
        self.s.save_bugzilla_cards(board, config, {'42': {'id': 42, 'summary': 'Баг', 'assigned_to': 'private'}})
        snapshot = member.bugzilla_board_snapshot(board)
        self.assertEqual(snapshot['cards'], {'42': {'id': 42, 'summary': 'Баг', 'cf_event_1': None,
                                                   'cf_cr_num': None, 'assigned_to': 'private'}})
        self.assertEqual(member.board_snapshot(board, {}, 'bugs')[3], snapshot)
        self.s.require_bugzilla_comment(board, config, '42')
        member.require_bugzilla_comment(board, config, '42')
        with self.assertRaises(AccessDenied):
            member.require_bugzilla_card(board, config, '42', edit=True)
        with self.assertRaises(AccessDenied):
            outsider.require_bugzilla_comment(board, config, '42')
        self.s.set_role(member.profile()['id'], 'manager')
        member.require_bugzilla_comment(board, config, '42')
        with self.assertRaises(AccessDenied):
            member.require_bugzilla_comment(board, config, '99')
        with self.assertRaises(AccessDenied):
            outsider.bugzilla_board_snapshot(board)
        with self.assertRaises(AccessDenied):
            outsider.save_bugzilla_cards(board, config, {'42': None})
        member.save_bugzilla_cards(board, config, {'43': {'id': 43, 'summary': 'От коллеги'}})
        with self.assertRaisesRegex(ValueError, 'Другой участник'):
            self.s.save_bugzilla_cards(board, config, {}, replace=True, revision=snapshot['revision'])
        self.assertEqual(set(member.bugzilla_board_snapshot(board)['cards']), {'42', '43'})
        self.s.set_board_access(board, [], self.s.profile()['id'])
        self.assertEqual(set(member.bugzilla_board_snapshot(board)['cards']), {'42', '43'})
        with self.assertRaises(AccessDenied):
            member.require_bugzilla_card(board, config, '42', edit=True)
        self.s.set_role(member.profile()['id'], 'employee')
        with self.assertRaises(AccessDenied):
            member.bugzilla_board_snapshot(board)

    def test_ti_normalizes_bug_references_from_saved_cards(self):
        board = self.s.board_action('Проект / Релиз', column_names=['Проект ТИ'])
        for issue_id, bugs in ((49, ['BZ #0041, 42', '43，44', '45 46']), (50, '51, 52')):
            self.s.link_redmine_issue(board, issue_id, 'Документ', 'Проект ТИ', 'Проект ТИ',
                                      issue_references={'bugs': bugs})
        expected = {49: ['BZ #0041', '42', '43', '44', '45', '46'], 50: ['51', '52']}
        cards = self.s.board_snapshot(board, {}, 'board')[3]
        self.assertEqual({card['issue_id']: card['issue_references']['bugs'] for card in cards}, expected)
        self.assertEqual({task['issue_id']: task['issue_references']['bugs'] for task in self.s.redmine_tasks(board)},
                         expected)
        self.assertEqual(self.s.board_linked_bug_ids(board), {'41', '42', '43', '44', '45', '46', '51', '52'})

    def test_ti_flags_only_linked_bugs_that_name_a_different_ti_or_revision(self):
        board = self.s.board_action('Проект / Релиз', column_names=['Проект ТИ'])
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.s.set_connection_settings(bugzilla_config=config)
        self.s.link_redmine_issue(board, 49, 'Документ', 'Проект ТИ', 'Проект ТИ',
                                  tracker_name='ТИ-1156-26 р.6',
                                  issue_references={'bugs': ['BZ #0041', '42, 43', '44', '45', '46', '47']})
        bugs = {number: {'id': int(number), 'cf_cr_num': value}
                for number, value in {'41': 'ТИ-1156р6', '42': '-1156', '43': 'ТИ-1156р7', '44': '',
                                      '45': '-1156р6; ТИ-1220', '47': 'уточняется', '99': 'ТИ-1234'}.items()}
        self.s.save_bugzilla_cards(board, config, bugs, linked_ti_refs={'46': 'ТИ-1157'})
        expected = {'43': 'ТИ-1156р7', '46': 'ТИ-1157'}
        detail = self.s.redmine_tasks(board, issue_id=49, include_bug_deadline=True)[0]
        self.assertEqual(detail['mismatched_bugs'], expected)
        self.assertEqual(self.s.board_snapshot(board, {}, 'board')[3][0]['mismatched_bugs'], expected)
        self.s.save_bugzilla_cards(board, config, {'43': dict(bugs['43'], cf_cr_num='ТИ-1156-26 р.6')})
        self.assertEqual(self.s.board_snapshot(board, {}, 'board')[3][0]['mismatched_bugs'], {'46': 'ТИ-1157'})

    def test_ti_bug_deadline_is_the_latest_valid_linked_deadline(self):
        board = self.s.board_action('Проект / Релиз', column_names=['Проект ТИ'])
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.s.set_connection_settings(bugzilla_config=config)
        self.s.link_redmine_issue(board, 49, 'Документ', 'Проект ТИ', 'Проект ТИ',
                                  issue_references={'bugs': ['BZ #0042', '43, 44', '45', '46', '47']})
        self.s.save_bugzilla_cards(board, config, {
            '42': {'id': 42, 'cf_time_limit': '2026-12-20'},
            '43': {'id': 43, 'cf_time_limit': '20261219'},
            '44': {'id': 44, 'cf_time_limit': '9999-99-99'},
            '45': {'id': 45, 'status': 'Закрыто', 'cf_time_limit': '2027-01-01'},
            '46': {'id': 46},
            '99': {'id': 99, 'cf_time_limit': '2027-02-01'},
        }, replace=True, linked_deadlines={'46': '2026-12-21', '47': '2026-12-23'})
        detail = self.s.redmine_tasks(board, issue_id=49, include_bug_deadline=True)[0]
        self.assertEqual(detail['bug_deadline'], '2026-12-23')
        self.assertEqual(self.s.board_snapshot(board, {}, 'board')[3][0]['bug_deadline'], '2026-12-23')
        snapshot = self.s.bugzilla_board_snapshot(board)
        self.assertNotIn('47', snapshot['cards'])
        self.s.save_bugzilla_cards(board, config, {'47': None, '46': {'id': 46, 'cf_time_limit': ''}},
                                   revision=snapshot['revision'])
        self.assertEqual(self.s.board_snapshot(board, {}, 'board')[3][0]['bug_deadline'], '2026-12-20')

    def test_unlinked_release_bugs_match_ti_revision_outside_open_column(self):
        board = self.s.board_action('Проект / Релиз', column_names=['Проект ТИ', 'ТИ открыто'])
        draft, opened = (column['name'] for column in self.s.columns(board))
        for issue, tracker, column, references in (
            (601, 'ТИ-1156-26 р.6', draft, []), (602, 'ТИ-1156-26 р.7', draft, []),
            (603, 'ТИ-1156-26 р.6', opened, []), (604, 'ТИ-11560', draft, ['BZ #00045']),
        ):
            self.s.link_redmine_issue(board, issue, tracker, column, column, tracker_name=tracker,
                                      issue_references={'bugs': references})
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.s.set_connection_settings(bugzilla_config=config)
        bugs = {
            str(number): {'id': number, 'cf_cr_num': ti, 'cf_event_1': action, 'status': status}
            for number, ti, action, status in (
                (41, 'ТИ-1156р6', 'Выпуск редакции ТИ', 'Открыто'),
                (42, '-1156р6', 'Выпуск ТИ', 'Открыто'),
                (43, '-1156', 'Выпуск ТИ', 'Открыто'),
                (44, '-1156р6', 'Проверить', 'Открыто'),
                (45, '-1156р6', 'Выпуск ТИ', 'Открыто'),
                (46, '-1156р6', 'Выпуск ТИ', 'Закрыто'),
            )
        }
        self.s.save_bugzilla_cards(board, config, bugs)
        saved = self.s.bugzilla_board_snapshot(board)
        self.assertNotIn('46', saved['cards'])
        self.assertEqual(self.s.board_snapshot(board, {}, 'bugs')[5]['linked_bug_ids'], {'45'})
        cards = self.s.board_snapshot(board, {'query': '1156-26'}, 'board')[3]
        self.assertEqual({card['issue_id']: card.get('unlinked_bugs', []) for card in cards},
                         {601: ['41', '42', '43'], 602: ['43'], 603: []})
        self.assertEqual(self.s.redmine_tasks(board, issue_id=601, include_bug_deadline=True)[0]['unlinked_bugs'],
                         ['41', '42', '43'])
        self.s.save_bugzilla_cards(board, config, {'41': dict(bugs['41'], status=' Закрыто ')})
        self.assertNotIn('41', self.s.bugzilla_board_snapshot(board)['cards'])

    def test_unlinked_release_bugs_match_ti_with_a_system_designation_on_the_current_board(self):
        board = self.s.board_action('Проект Т-5 / Релиз', column_names=['Проект ТИ'])
        other = self.s.board_action('Другой проект / Релиз', column_names=['Проект ТИ'])
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.s.set_connection_settings(bugzilla_config=config)
        for issue, title in ((601, 'ТИ(Т-5)-0056-26 р.9'), (602, 'ТИ(Т-5)-0056-26 р.8'), (603, 'ТИ-5')):
            self.s.link_redmine_issue(board, issue, title, 'Проект ТИ', 'Проект ТИ')
        self.s.link_redmine_issue(other, 604, 'ТИ-0056р9', 'Проект ТИ', 'Проект ТИ')
        for target, items in (
            (board, {41: '-0056р9', 42: 'ТИ(Т-5)-0056р9', 43: 'ТИ-0056р7'}),
            (other, {44: '-0056р9'}),
        ):
            self.s.save_bugzilla_cards(target, config, {
                str(number): {'id': number, 'cf_cr_num': value, 'cf_event_1': 'Выпуск редакции ТИ', 'status': 'Открыто'}
                for number, value in items.items()
            })
        cards = self.s.board_snapshot(board, {}, 'board')[3]
        self.assertEqual({card['issue_id']: card.get('unlinked_bugs', []) for card in cards},
                         {601: ['41', '42'], 602: [], 603: []})
        self.assertEqual(self.s.board_snapshot(other, {}, 'board')[3][0]['unlinked_bugs'], ['44'])

    def test_shared_redmine_cards_and_status_updates(self):
        board = self.s.board_action('Проект / ТИ', column_names=['Проект ТИ', 'ТИ открыто'])
        member = Store(self.s.folder, 'bob')
        self.s.set_board_access(board, [member.profile()['id']], self.s.profile()['id'])
        with self.assertRaises(AccessDenied):
            member.link_redmine_issue(board, 23, 'ТИ', 'Проект ТИ', 'Проект ТИ')
        with self.assertRaises(ValueError):
            self.s.link_redmine_issue(board, 23, 'ТИ', 'Неизвестный', 'Неизвестный')
        self.s.link_redmine_issue(board, 23, 'ТИ', 'Проект ТИ', 'Проект ТИ')
        with self.assertRaises(ValueError):
            self.s.link_redmine_issue(board, 23, 'ТИ', 'Проект ТИ', 'Проект ТИ')
        add_active_user(self.s, 'outsider', 'outsider')
        outsider = Store(self.s.folder, 'outsider')
        with self.assertRaises(AccessDenied):
            outsider.redmine_tasks(board)
        with self.assertRaises(AccessDenied):
            outsider.update_redmine_tasks(board, [(23, 1, 'ТИ', 'ТИ открыто', 'ТИ открыто', 'Редакция к ТИ-1157р4', [], {}, None)])
        progress = {'done': 0, 'total': 0, 'subject': 'Основная задача КРИС'}
        self.assertEqual(member.update_redmine_tasks(
            board, [(23, 1, 'Открытая ТИ', 'ТИ открыто', 'ТИ открыто', 'Редакция к ТИ-1157р4', [], {}, progress)]), [])
        self.assertTrue(self.s.update_redmine_tasks(board, [(23, 1, 'Устаревшие данные', 'Старый статус', 'Проект ТИ', '', [], {}, None)]))
        failures = self.s.update_redmine_tasks(
            board, [(23, 2, 'Неизвестная ТИ', 'Неизвестный', 'Несуществующая колонка', '', [], {}, None)])
        self.assertIn('#23 (статус Redmine «Неизвестный»)', failures[0])
        self.assertIn('Несуществующая колонка', failures[0])
        _, _, columns, tasks, totals, _, _ = member.board_snapshot(board, {'query': 'ТИ-1157р4'}, 'board')
        self.assertEqual([(t['redmine_id'], t['title'], t['status'], t['column_id']) for t in tasks],
                         [(23, 'Открытая ТИ', 'ТИ открыто', columns[1]['id'])])
        self.assertEqual(totals, {columns[1]['id']: 1})
        self.assertEqual(member.board_snapshot(board, {'query': 'Основная задача КРИС'}, 'board')[3], tasks)

    def test_project_snapshot_releases_database_before_building_ti_cards(self):
        board = self.s.board_action('Проект / ТИ', column_names=['Проект ТИ'])
        self.s.link_redmine_issue(board, 23, 'Исходная ТИ', 'Проект ТИ', 'Проект ТИ')
        original = self.s.redmine_entry
        self.s.timeout = 0.1

        def build_card(entry, basis_project):
            errors = self.s.update_redmine_tasks(
                board, [(23, 1, 'Обновлённая ТИ', 'Проект ТИ', 'Проект ТИ', '', [], {}, None)])
            self.assertEqual(errors, [])
            return original(entry, basis_project)

        with patch.object(self.s, 'redmine_entry', side_effect=build_card):
            snapshot = self.s.board_snapshot(board, {}, 'board')
        self.assertEqual(snapshot[3][0]['title'], 'Исходная ТИ')
        self.assertEqual(self.s.board_snapshot(board, {}, 'board')[3][0]['title'], 'Обновлённая ТИ')

    def test_auto_refresh_claims_are_shared_and_follow_the_admin_interval(self):
        manager = Store(self.s.folder, 'bob')
        with self.assertRaises(AccessDenied):
            manager.claim_auto_refresh('redmine', 'employee')
        self.s.set_role(manager.profile()['id'], 'manager')
        with self.assertRaises(AccessDenied):
            manager.set_auto_refresh_minutes(5)
        with patch('kanban.store.time.time', return_value=20000) as clock:
            self.assertFalse(manager.claim_auto_refresh('redmine', 'disabled'))
            self.s.set_auto_refresh_minutes(5)
            self.assertTrue(manager.claim_auto_refresh('redmine', 'manager'))
            self.assertFalse(self.s.claim_auto_refresh('redmine', 'admin'))
            self.assertTrue(self.s.claim_auto_refresh('bugzilla', 'admin'))
            self.s.finish_auto_refresh('redmine', 'wrong-lease')
            self.assertFalse(self.s.claim_auto_refresh('redmine', 'admin'))
            manager.finish_auto_refresh('redmine', 'manager')
            clock.return_value += 299
            self.assertFalse(self.s.claim_auto_refresh('redmine', 'admin'))
            clock.return_value += 1
            self.assertTrue(Store(self.s.folder, 'alice').claim_auto_refresh('redmine', 'admin'))

    def test_ti_bug_targets_use_live_links_and_respect_board_permissions(self):
        board = self.s.board_action('Проект / Релиз', column_names=['ТИ открыто'])
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        self.s.set_connection_settings(bugzilla_config=config)
        self.s.link_redmine_issue(board, 49, 'Документ', 'ТИ открыто', 'ТИ открыто',
                                  issue_references={'bugs': ['#42', 'BZ #00042', '43']})
        bob = Store(self.s.folder, 'bob')
        with self.assertRaises(AccessDenied):
            bob.ti_bug_targets(board, 49, config)
        self.s.set_board_access(board, [bob.profile()['id']], self.s.profile()['id'])
        self.assertEqual(bob.ti_bug_targets(board, 49, config), {'42', '43'})
        with self.assertRaises(AccessDenied):
            bob.ti_bug_targets(board, 49, config, edit=True)
        self.assertEqual(self.s.ti_bug_targets(board, 49, config, edit=True), {'42', '43'})
        with self.assertRaises(AccessDenied):
            self.s.ti_bug_targets(board, 50, config, edit=True)

    def test_ti_open_notification_targets_responsible_people_and_only_fires_on_entry(self):
        project, opened = 'Проект ТИ', 'ТИ открыто'
        board = self.s.board_action('Проект / Релиз', column_names=[project, opened])
        bob = Store(self.s.folder, 'bob')
        bob_id = bob.profile()['id']
        self.s.save_user('bob', 'Боб Петров', bob_id)
        outsider_id = add_active_user(self.s, 'outsider-ti', 'Посторонний')
        outsider = Store(self.s.folder, 'outsider-ti')
        self.s.set_board_access(board, [bob_id], self.s.profile()['id'])
        refs = {'ti_responsible': [{'login': 'BOB', 'name': 'Петров Боб'},
                                   {'name': 'Петров Боб'}, {'login': 'outsider-ti', 'name': 'Посторонний'}]}
        self.s.link_redmine_issue(board, 42, 'Документ', project, project,
                                  tracker_name='ТИ-42', issue_references=refs)
        self.assertEqual(bob.notification_snapshot(0)['ti'], [])
        update = (42, 1, 'Документ', opened, opened, '', [], refs, None)
        self.assertEqual(self.s.update_redmine_tasks(board, [update], request_id='ti-opened'), [])
        self.assertEqual(self.s.update_redmine_tasks(board, [update], request_id='ti-opened'), [])
        self.assertEqual(self.s.update_redmine_tasks(board, [(42, 2, *update[2:])]), [])
        snapshot = bob.notification_snapshot(0)
        notice, = snapshot['ti']
        self.assertEqual((notice['ti_issue_id'], notice['label']), (42, 'ТИ-42'))
        self.assertEqual(snapshot['badges'][board]['tasks'], 1)
        self.assertEqual(outsider.notification_snapshot(0)['ti'], [])
        with self.assertRaises(ValueError):
            outsider.mark_notification_read('ti', notice['id'])
        self.s.set_board_access(board, [], self.s.profile()['id'])
        self.assertEqual(bob.notification_snapshot(0)['ti'], [])
        with self.assertRaises(AccessDenied):
            bob.mark_notification_read('ti', notice['id'])
        self.s.set_board_access(board, [bob_id, outsider_id], self.s.profile()['id'])
        self.assertEqual(outsider.notification_snapshot(0)['ti'], [])
        bob.mark_notification_read('ti', notice['id'])
        self.assertEqual(Store(self.s.folder, 'bob').notification_snapshot(0)['ti'], [])
        columns = self.s.columns(board)
        expected = opened, columns[1]['id']
        self.s.save_ti_status(board, 42, expected, columns[0]['id'], project, (project, None), '', 'ti-left')
        self.s.save_ti_status(board, 42, (project, columns[0]['id']), columns[1]['id'],
                              opened, (opened, None), '', 'ti-reopened')
        self.assertEqual(len(bob.notification_snapshot(0)['ti']), 1)

    def test_ti_mentions_notify_only_eligible_users_once_and_require_live_access(self):
        board = self.s.board_action('Проект / Релиз', column_names=['Проект ТИ'])
        self.s.link_redmine_issue(board, 42, 'Документ', 'Проект ТИ', 'Проект ТИ')
        bob = Store(self.s.folder, 'bob')
        outsider_id = add_active_user(self.s, 'outsider-ti', 'Посторонний')
        outsider = Store(self.s.folder, 'outsider-ti')
        blocked_id = add_active_user(self.s, 'blocked-ti', 'Заблокирован')
        self.s.set_board_access(board, [bob.profile()['id'], blocked_id], self.s.profile()['id'])
        self.s.set_user_restricted(blocked_id, True)
        _, _, users = self.s.ti_discussion(board, 42, include_mentions=True)
        self.assertEqual([user['login'] for user in users], ['bob'])
        body = '@bob @bob @[bob] @alice @outsider-ti @blocked-ti'
        first = self.s.add_ti_comment(board, 42, body, 'mention-retry')
        self.assertEqual(self.s.add_ti_comment(board, 42, body, 'mention-retry'), first)
        self.assertEqual(self.s.notification_snapshot(0)['ti'], [])
        self.assertEqual(outsider.notification_snapshot(0)['ti'], [])
        self.assertEqual(len(bob.ti_discussion(board, 42)[0]), 1)
        self.s.set_board_access(board, [bob.profile()['id'], outsider_id, blocked_id], self.s.profile()['id'])
        self.s.set_user_restricted(blocked_id, False)
        self.assertEqual(Store(self.s.folder, 'blocked-ti').notification_snapshot(0)['ti'], [])
        self.assertEqual(outsider.notification_snapshot(0)['ti'], [])
        snapshot = bob.notification_snapshot(0)
        event, = snapshot['ti']
        self.assertEqual((event['source'], event['ti_issue_id']), ('ti_mention', 42))
        self.assertEqual(snapshot['badges'][board]['total'], 1)
        with self.assertRaises(ValueError):
            outsider.mark_notification_read('ti_mention', event['id'])
        self.s.set_board_access(board, [], self.s.profile()['id'])
        self.assertEqual(bob.notification_snapshot(0)['ti'], [])
        with self.assertRaises(AccessDenied):
            bob.mark_notification_read('ti_mention', event['id'])
        self.s.set_board_access(board, [bob.profile()['id']], self.s.profile()['id'])
        bob.mark_notification_read('ti_mention', event['id'])
        self.assertEqual(bob.notification_snapshot(0)['ti'], [])

    def test_ti_comment_read_marks_only_seen_mentions_and_lists_allowed_readers(self):
        board = self.s.board_action('Проект / Релиз', column_names=['Проект ТИ'])
        for issue in (42, 43):
            self.s.link_redmine_issue(board, issue, 'Документ', 'Проект ТИ', 'Проект ТИ')
        bob = Store(self.s.folder, 'bob')
        colleague_id = add_active_user(self.s, 'reader', 'Коллега')
        colleague = Store(self.s.folder, 'reader')
        self.s.set_board_access(board, [bob.profile()['id'], colleague_id], self.s.profile()['id'])
        first = self.s.add_ti_comment(board, 42, '@bob Первый')
        second = self.s.add_ti_comment(board, 42, '@bob Второй')
        other = self.s.add_ti_comment(board, 43, '@bob Другой')
        bob.mark_ti_comments_read(board, 42, [first, other])
        bob.mark_ti_comments_read(board, 42, [first])
        self.s.mark_ti_comments_read(board, 42, [first])
        colleague.mark_ti_comments_read(board, 42, [first])
        self.assertEqual([entry['comment_id'] for entry in bob.notification_snapshot(0)['ti']], [second, other])
        self.assertEqual([entry['seen'] for entry in bob.ti_discussion(board, 42)[0]], [1, 0])
        self.assertCountEqual(self.s.ti_comment_readers(board, 42, first), ['bob', 'Коллега'])
        self.assertEqual(self.s.ti_comment_readers(board, 42, second), [])
        with self.assertRaises(AccessDenied):
            bob.ti_comment_readers(board, 43, first)
        self.s.set_board_access(board, [bob.profile()['id']], self.s.profile()['id'])
        self.assertEqual(bob.ti_comment_readers(board, 42, first), ['bob'])
        with self.assertRaises(AccessDenied):
            colleague.mark_ti_comments_read(board, 42, [second])
        with self.assertRaises(AccessDenied):
            colleague.ti_comment_readers(board, 42, first)

    def test_bulk_notification_read_respects_board_access_and_is_idempotent(self):
        bob = Store(self.s.folder, 'bob')
        hidden_board = self.s.board_action('Другая доска')
        hidden_id = self.s.team_send('Недоступная доска', board_id=hidden_board)
        visible_id = self.s.team_send('Доступная доска', board_id=self.bid)
        keys = [('chat', hidden_id), ('chat', visible_id), ('chat', visible_id)]
        self.assertEqual(bob.mark_notifications_read(keys), 1)
        self.assertEqual(bob.mark_notifications_read(keys), 0)
        self.s.set_board_access(hidden_board, [bob.profile()['id']], self.s.profile()['id'])
        self.assertEqual([entry['id'] for entry in bob.notification_snapshot(0)['unread_chat']], [hidden_id])

    def test_ti_status_write_checks_board_rights_and_rejects_a_stale_status(self):
        url = 'https://redmine.example.test'
        self.s.set_redmine_settings(url, {'Утверждено': 'ТИ открыто'})
        board = self.s.board_action('Разработка / Версия', column_names=['Проект ТИ', 'ТИ открыто'])
        member = Store(self.s.folder, 'bob')
        self.s.set_board_access(board, [member.profile()['id']], self.s.profile()['id'])
        self.s.link_redmine_issue(board, 42, 'Задача', 'Проект ТИ', 'Проект ТИ')
        first, second = self.s.columns(board)
        args = (board, 42, ('Проект ТИ', first['id']), second['id'], 'ТИ открыто')
        result = ('Утверждено', '2026-11-30T10:00:00Z')
        with self.assertRaises(AccessDenied):
            member.require_ti_status_target(*args)
        with self.assertRaises(AccessDenied):
            member.save_ti_status(*args, result, url, 'unauthorized')
        self.s.require_ti_status_target(*args)
        self.s.save_ti_status(*args, result, url, 'changed')
        with self.assertRaisesRegex(ValueError, 'изменилась'):
            self.s.require_ti_status_target(*args)

    def test_kris_status_progress_respects_board_access_and_revision(self):
        board = self.s.board_action('Проект / ТИ', column_names=['Проект ТИ'])
        member = Store(self.s.folder, 'bob')
        self.s.set_board_access(board, [member.profile()['id']], self.s.profile()['id'])
        progress = {'parent_id': 72, 'done': 0, 'total': 1, 'subtasks': [{'id': 101}]}
        self.s.link_redmine_issue(board, 42, 'ТИ', 'Проект ТИ', 'Проект ТИ', kris_progress=progress)
        role, revision = member.kris_status_context(board, 42, 101, 72)
        self.assertEqual(role, member.profile()['role'])
        with self.assertRaises(ValueError):
            member.kris_status_context(board, 42, 102, 72)
        updated = dict(progress, done=1)
        self.assertTrue(member.save_kris_progress(board, 42, revision, updated))
        self.assertFalse(member.save_kris_progress(board, 42, revision, progress))
        self.assertEqual(self.s.redmine_tasks(board)[0]['kris_progress'], updated)
        self.s.set_board_access(board, [], self.s.profile()['id'])
        with self.assertRaises(AccessDenied):
            member.kris_status_context(board, 42, 101, 72)
        with self.assertRaises(AccessDenied):
            member.save_kris_progress(board, 42, revision + 1, progress)

    def test_redmine_cards_sort_by_ti_number_and_numeric_revision_in_each_column(self):
        board = self.s.board_action('Проект / ТИ', column_names=['Проект ТИ', 'ТИ открыто'])
        for issue_id, tracker, subject in (
            (1, 'ТИ-1156р2', ''), (2, 'Редакция к ТИ-9999р10', 'ТИ-9999-26 р.10'),
            (3, 'ТИ-1156', ''), (4, 'ТИ-1148р2', 'ТИ-1148'), (5, 'ТИ-1148', ''),
        ):
            for index, column in enumerate(('Проект ТИ', 'ТИ открыто')):
                self.s.link_redmine_issue(board, issue_id + 10 * index, 'Заголовок', column, column, tracker_name=tracker,
                                          issue_references={'ti_number': 'ТИ-1148р10'} if issue_id == 2 else None,
                                          kris_progress={'subject': subject})
        _, _, columns, cards, _, _, _ = self.s.board_snapshot(board, {}, 'board')
        for index, column in enumerate(columns):
            self.assertEqual([card['redmine_id'] for card in cards if card['column_id'] == column['id']],
                             [issue_id + 10 * index for issue_id in (5, 4, 2, 3, 1)])
        _, _, _, matches, _, _, _ = self.s.board_snapshot(board, {'query': 'ти-1148р10'}, 'board')
        self.assertEqual({card['redmine_id'] for card in matches}, {2, 12})

    def test_basis_project_is_admin_only_and_scoped_to_the_project_board(self):
        board = self.s.board_action('Проект / ТИ')
        other = self.s.board_action('Проект / Другая доска')
        member = Store(self.s.folder, 'bob')
        self.s.set_board_access(board, [member.profile()['id']], self.s.profile()['id'])
        with self.assertRaises(AccessDenied):
            member.set_redmine_basis_project(board, 'Внедрение')
        with self.assertRaises(ValueError):
            self.s.set_redmine_basis_project(self.bid, 'Внедрение')
        self.s.set_redmine_basis_project(board, 'Внедрение')
        self.assertEqual(member.redmine_basis_project(board), 'Внедрение')
        self.assertEqual(self.s.redmine_basis_project(other), '')

    def test_sppi_batch_requires_creation_rights_and_does_not_duplicate_cards(self):
        board = self.s.board_action('Проект / 2.0-218', column_names=['Проект ТИ'])
        other = self.s.board_action('Проект / 2.0-219', column_names=['Проект ТИ'])
        member = Store(self.s.folder, 'bob')
        self.s.set_board_access(board, [member.profile()['id']], self.s.profile()['id'])
        with self.s.connection() as c:
            c.execute("INSERT INTO settings VALUES('redmine_sppi_project','Общий СППИ')")
            c.commit()
        self.assertEqual(member.redmine_sppi_project(board), 'Общий СППИ')
        with self.assertRaises(AccessDenied):
            member.set_redmine_sppi_project(board, 'СППИ')
        with self.assertRaises(AccessDenied):
            member.redmine_sppi_project(other)
        self.s.set_redmine_sppi_project(board, 'СППИ')
        self.assertEqual(member.redmine_sppi_project(board), 'СППИ')
        self.assertEqual(self.s.redmine_sppi_project(other), 'Общий СППИ')
        self.s.set_redmine_sppi_project(other, '')
        self.assertEqual(self.s.redmine_sppi_project(other), '')
        updates = [(40, None, 'Импорт', 'Проект ТИ', 'Проект ТИ', 'ТИ-40', [], {}, None)]
        with self.assertRaises(AccessDenied):
            member.update_redmine_tasks(board, updates, sppi_project='СППИ')
        with self.assertRaisesRegex(ValueError, 'изменился'):
            self.s.update_redmine_tasks(board, updates, sppi_project='Другой проект')
        self.assertEqual(self.s.update_redmine_tasks(board, updates, sppi_project='СППИ'), [])
        self.assertEqual(self.s.update_redmine_tasks(board, updates, sppi_project='СППИ'), [])
        self.assertEqual([task['issue_id'] for task in member.redmine_tasks(board)], [40])
        self.s.set_redmine_sppi_project(board, 'Новый проект')
        stale = [(40, 1, 'Старое обновление', 'Проект ТИ', 'Проект ТИ', 'ТИ-40', [], {}, None)]
        with self.assertRaisesRegex(ValueError, 'изменился'):
            self.s.update_redmine_tasks(board, stale, sppi_project='СППИ')

    def test_remove_manual_redmine_card_from_one_board_only(self):
        board = self.s.board_action('Проект / ТИ', column_names=['Проект ТИ'])
        other = self.s.board_action('Проект / Другая доска', column_names=['Проект ТИ'])
        member = Store(self.s.folder, 'bob')
        self.s.set_board_access(board, [member.profile()['id']], self.s.profile()['id'])
        for target in (board, other):
            self.s.link_redmine_issue(target, 40, 'Ручная карточка', 'Проект ТИ', 'Проект ТИ')
        self.s.set_redmine_sppi_project(board, 'СППИ')
        self.s.update_redmine_tasks(board, [(41, None, 'СППИ', 'Проект ТИ', 'Проект ТИ', '', [], {}, None)],
                                    sppi_project='СППИ')
        with self.assertRaises(AccessDenied):
            member.unlink_redmine_issue(board, 40, 1)
        with self.assertRaisesRegex(ValueError, 'СППИ'):
            self.s.unlink_redmine_issue(board, 41, 1)
        with self.assertRaisesRegex(ValueError, 'изменились'):
            self.s.unlink_redmine_issue(board, 40, 2)
        self.s.set_role(member.profile()['id'], 'manager')
        self.assertTrue(member.unlink_redmine_issue(board, 40, 1, 'remove-40'))
        self.assertTrue(member.unlink_redmine_issue(board, 40, 1, 'remove-40'))
        self.assertEqual([task['issue_id'] for task in member.redmine_tasks(board)], [41])
        self.assertEqual([task['issue_id'] for task in self.s.redmine_tasks(other)], [40])

    def test_identification_links_only_to_visible_active_boards(self):
        board = self.s.board_action('Проект / 2.0-218')
        private = self.s.board_action('Проект / Другая доска')
        member = Store(self.s.folder, 'bob')
        self.s.set_board_access(board, [member.profile()['id']], self.s.profile()['id'])
        first, second = 'ТИ(200)-1234-01', 'ТИ(200)-1234-02'
        for bid, number, ti in ((board, first, 'ТИ-701'), (private, second, 'ТИ-702')):
            column = self.s.columns(bid)[0]['name']
            self.s.link_redmine_issue(bid, int(ti[3:]), 'Заголовок', column, column,
                                     tracker_name=ti, issue_references={'basis': [number + ' описание']})
        column = self.s.columns(board)[0]['name']
        self.s.link_redmine_issue(board, 703, 'Уточнить сроки поставки', column, column, tracker_name='Редакция к ТИ',
                                 issue_references={'basis': [first]},
                                 kris_progress={'done': 0, 'total': 0, 'subject': 'Редакция к ТИ — 1157p4'})
        self.s.link_redmine_issue(board, 704, 'Проверить комплект', column, column,
                                 tracker_name='Редакция к ТИ-1157р5', issue_references={'basis': [first]},
                                 kris_progress={'done': 0, 'total': 0, 'subject': 'Работы по ТИ-1157'})
        column = self.s.columns(private)[0]['name']
        self.s.link_redmine_issue(private, 703, 'Заголовок', column, column, tracker_name='Редакция к ТИ',
                                 issue_references={'basis': [first]})
        self.s.set_redmine_basis_project(board, 'Проверка')
        cards = [{'number': number, 'approval': 'Да', 'status': 'ТИ утверждено'} for number in (first, second)]
        with self.assertRaises(AccessDenied):
            member.save_identification_cards(private, 'Проверка', cards)
        self.s.save_identification_cards(board, 'Проверка', cards)
        self.assertIsNone(member.board_snapshot(board, {}, 'identification')[3])
        updated = [dict(card, versions=['2.0-218 И-01']) for card in cards]
        updated.append(dict(cards[0], number='ТИ(200)-1234-03', versions=['2.0-219']))
        self.s.save_identification_cards(board, 'Проверка', updated)
        self.assertEqual([card['links'] for card in member.board_snapshot(board, {}, 'identification')[3]],
                         [['ТИ-701', 'ТИ — 1157p4', 'ТИ-1157р5'], []])
        self.assertEqual([card['links'] for card in self.s.board_snapshot(board, {}, 'identification')[3]],
                         [['ТИ-701', 'ТИ — 1157p4', 'ТИ-1157р5'], ['ТИ-702']])
        self.s.set_redmine_basis_project(board, 'Другой проект')
        self.assertIsNone(member.board_snapshot(board, {}, 'identification')[3])
        with self.assertRaisesRegex(ValueError, 'изменился'):
            member.save_identification_cards(board, 'Проверка', cards)

    def test_board_cards_batch_filters_counts_and_access(self):
        original = self.create()
        bob = Store(self.s.folder, 'bob')
        cid = bob.comment(original['id'], 'Обсуждение')
        self.s.save_task(dict(self.base, checklist=[{'text': 'Готово', 'done': True}]))
        trace = []
        connection = self.s.connection

        @contextlib.contextmanager
        def traced():
            with connection() as c:
                c.set_trace_callback(trace.append)
                yield c

        with patch.object(self.s, 'connection', traced):
            filters = {'query': 'ОПИСАНИЕ', 'assignee': 'bob', 'label': 'Документы'}
            cards = self.s.board_cards(self.bid, filters)
            small = len(trace)
            self.assertEqual(len(cards), 2)
            for _ in range(12):
                self.s.save_task(self.base)
            trace.clear()
            self.assertEqual(len(self.s.board_cards(self.bid, filters)), 14)
            self.assertEqual(len(trace), small)
        self.assertFalse({'description', 'history', 'comments', 'attachments', 'checklist'} & cards[0].keys())
        self.assertEqual((cards[0]['check_total'], cards[1]['check_done'], cards[0]['unread_count']), (1, 1, 1))
        self.s.mark_read(original['id'], cid)
        self.assertEqual(self.s.board_cards(self.bid)[0]['unread_count'], 0)
        self.assertEqual(self.s.card_details(original['id'])['description'], 'Описание')
        self.s.set_board_access(self.bid, [], self.s.profile()['id'])
        with self.assertRaises(AccessDenied):
            bob.board_cards(self.bid)
        self.assertFalse(bob.board_snapshot(self.bid, {}, 'personal')[-1])

    def test_delete_column_moves_active_and_archived_with_history_and_retry(self):
        original = self.create()
        archived = self.create()
        archived['archived'] = True
        self.s.save_task(archived)
        remaining = self.cols[1:]
        removed = {self.cols[0]['id']: self.cols[-1]['id']}
        self.s.save_columns(self.bid, remaining, 'delete-columns', removed)
        self.s.save_columns(self.bid, remaining, 'delete-columns', removed)
        self.assertEqual(len(self.s.columns(self.bid)), 4)
        for task in (original, archived):
            current = self.s.detail(task['id'])
            self.assertEqual(current['column_id'], self.cols[-1]['id'])
            self.assertIsNotNone(current['completed_at'])
            events = [h for h in current['history'] if h['operation'] == 'Удаление колонки и перенос задач']
            self.assertEqual(len(events), 1)
            self.assertIn('Входящие', events[0]['changes'])
        self.assertTrue(self.s.detail(archived['id'])['archived'])
        with self.assertRaises(Conflict):
            self.s.save_task(original)
        with self.s.connection() as c:
            self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())

    def test_delete_done_column_reopens_tasks_and_rejects_invalid_plan(self):
        task = self.create()
        task['column_id'] = self.cols[-1]['id']
        self.s.save_task(task)
        self.s.save_columns(self.bid, self.cols[:-1], removed={self.cols[-1]['id']: self.cols[0]['id']})
        self.assertIsNone(self.s.detail(task['id'])['completed_at'])
        before = self.s.columns(self.bid)
        with self.assertRaises(ValueError):
            self.s.save_columns(self.bid, before[1:], removed={before[0]['id']: 99999})
        self.assertEqual(before, self.s.columns(self.bid))
        with self.assertRaises(ValueError):
            self.s.save_columns(self.bid, [])
        with self.assertRaises(ValueError):
            self.s.save_columns(self.bid, self.cols)

    def test_deleted_column_ids_are_not_reused_and_failed_delete_rolls_back(self):
        self.create()
        remaining = copy.deepcopy(self.cols[1:])
        remaining[0]['wip_limit'] = -1
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.save_columns(self.bid, remaining, removed={self.cols[0]['id']: remaining[0]['id']})
        self.assertEqual(self.s.columns(self.bid), self.cols)
        self.assertEqual(self.s.tasks(self.bid)[0]['column_id'], self.cols[0]['id'])
        self.s.save_columns(self.bid, self.cols[:-1], removed={self.cols[-1]['id']: self.cols[0]['id']})
        updated = self.s.columns(self.bid) + [{'name': 'Новая', 'is_done': False, 'wip_limit': None}]
        self.s.save_columns(self.bid, updated)
        self.assertGreater(self.s.columns(self.bid)[-1]['id'], self.cols[-1]['id'])

    def test_unread_comments_are_per_user_and_read_cursor_is_monotonic(self):
        names = ['Бэклог', 'В работе', 'На проверке', 'Готово']
        board = self.s.board_action('Новый шаблон', column_names=names)
        self.assertEqual([c['name'] for c in self.s.columns(board)], names)
        self.assertTrue(self.s.columns(board)[-1]['is_done'])
        task = self.create()
        own = self.s.comment(task['id'], 'Свое сообщение')
        bob = Store(self.s.folder, 'bob')
        foreign = bob.comment(task['id'], 'Сообщение коллеги')
        self.assertEqual(self.s.detail(task['id'])['unread_count'], 1)
        self.assertEqual(bob.detail(task['id'])['unread_count'], 1)
        self.s.mark_read(task['id'], foreign)
        self.s.mark_read(task['id'], own)
        self.assertEqual(Store(self.s.folder, 'alice').detail(task['id'])['unread_count'], 0)
        self.assertEqual(bob.detail(task['id'])['unread_count'], 1)
        bob.comment(task['id'], 'Новое сообщение')
        self.assertEqual(self.s.detail(task['id'])['unread_count'], 1)
        another = self.create()
        with self.assertRaises(ValueError):
            self.s.mark_read(another['id'], foreign)
        self.assertEqual(self.s.detail(task['id'])['version'], task['version'])

    def test_team_chat_retry_read_cursor_and_backup(self):
        first = self.s.team_send('Первое', 'same-message')
        self.assertEqual(first, self.s.team_send('Первое', 'same-message'))
        bob = Store(self.s.folder, 'bob')
        second = bob.team_send('Ответ')
        self.assertEqual(self.s.team_chat()['unread'], 1)
        self.assertEqual(bob.team_chat()['unread'], 1)
        self.s.team_mark_read(second)
        self.s.team_mark_read(first)
        self.assertEqual(self.s.team_chat()['unread'], 0)
        self.assertEqual(len(self.s.team_chat(first)['messages']), 1)
        with self.assertRaises(ValueError):
            self.s.team_send('Другой текст', 'same-message')
        self.assertEqual(len(self.s.team_chat()['messages']), 2)
        backup = self.s.backup(self.root / 'chat-backups')
        restore(backup, self.root / 'chat-restored')
        restored = Store(self.root / 'chat-restored', 'alice')
        self.assertEqual(len(restored.team_chat()['messages']), 2)
        self.assertEqual(restored.team_chat()['unread'], 0)

    def test_schema_one_migrates_without_losing_existing_tasks(self):
        task = self.create()
        with self.s.connection() as c:
            c.execute('DROP TABLE team_messages')
            c.execute('DELETE FROM schema_migrations WHERE version=2')
            c.execute('PRAGMA user_version=1')
            c.commit()
        upgraded = Store(self.s.folder, 'alice')
        self.assertEqual(upgraded.detail(task['id'])['title'], task['title'])
        upgraded.team_send('После обновления')
        with upgraded.connection() as c:
            self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)
            self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())

    def test_create_and_history(self):
        d = self.create()
        self.assertEqual(d['number'], 1)
        self.assertEqual(d['assignees'], ['alice', 'bob'])
        self.assertEqual(d['history'][0]['author'], 'alice')
        self.assertEqual(len(d['checklist']), 1)
    def test_conflict_does_not_overwrite(self):
        original = self.create()
        other = copy.deepcopy(original)
        other['title'] = 'Правка коллеги'
        self.s.save_task(other)
        original['description'] = 'Мой текст'
        with self.assertRaises(Conflict) as error:
            self.s.save_task(original)
        self.assertEqual(error.exception.current['title'], 'Правка коллеги')
        self.assertEqual(original['description'], 'Мой текст')
        self.assertEqual(len(self.s.detail(original['id'])['history']), 2)
    def test_completion_reopen(self):
        d = self.create()
        d['column_id'] = self.cols[-1]['id']
        self.s.save_task(d)
        d = self.s.detail(d['id'])
        self.assertIsNotNone(d['completed_at'])
        d['column_id'] = self.cols[0]['id']
        self.s.save_task(d)
        self.assertIsNone(self.s.detail(d['id'])['completed_at'])
    def test_retry_task_and_comment(self):
        a = self.s.save_task(self.base, 'task-operation')
        self.assertEqual(a, self.s.save_task(self.base, 'task-operation'))
        cid = self.s.comment(a['id'], 'Текст', 'comment-operation')
        self.assertEqual(cid, self.s.comment(a['id'], 'Текст', 'comment-operation'))
        self.assertEqual(len(self.s.tasks(self.bid)), 1)
        self.assertEqual(len(self.s.detail(a['id'])['comments']), 1)
        with self.assertRaises(ValueError):
            self.s.comment(a['id'], 'Другой текст', 'comment-operation')
    def test_filters_entire_dataset_and_russian(self):
        a = self.create()
        self.assertEqual(len(self.s.tasks(self.bid, {'query': 'ДОГОВОР'})), 1)
        self.assertEqual(len(self.s.tasks(self.bid, {'assignee': 'bob', 'label': 'Документы'})), 1)
        self.assertEqual(len(self.s.tasks(self.bid, {'unassigned': True})), 0)
        a.update(due_date='2000-01-01', priority='Срочный')
        self.s.save_task(a)
        self.assertEqual(len(self.s.tasks(self.bid, {'overdue': True, 'priority': 'Срочный', 'due_to': '2001-01-01'})), 1)
        self.assertEqual(len(self.s.tasks(self.bid, {'query': 'нет'})), 0)
    def test_archive_restore(self):
        d = self.create()
        d['archived'] = True
        self.s.save_task(d)
        self.assertFalse(self.s.tasks(self.bid))
        d = self.s.tasks(self.bid, {'archived': True})[0]
        d['archived'] = False
        self.s.save_task(d)
        self.assertEqual(len(self.s.tasks(self.bid)), 1)
    def test_columns_order_and_completion(self):
        d = self.create()
        columns = self.cols[::-1]
        for c in columns:
            c['is_done'] = c['id'] == d['column_id']
        columns[0]['wip_limit'] = 2
        self.s.save_columns(self.bid, columns)
        self.assertEqual(self.s.columns(self.bid)[0]['id'], columns[0]['id'])
        self.assertIsNotNone(self.s.detail(d['id'])['completed_at'])
    def test_foreign_board_rejected(self):
        bid = self.s.board_action('Другая')
        payload = dict(self.base, column_id=self.s.columns(bid)[0]['id'])
        with self.assertRaises(ValueError):
            self.s.save_task(payload)
        self.assertFalse(self.s.tasks(self.bid))
    def test_history_immutable_and_transaction_rollback(self):
        d = self.create()
        with self.s.connection() as c:
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute('DELETE FROM task_history')
        d['assignees'] = ['']
        with self.assertRaises(ValueError):
            self.s.save_task(d)
        self.assertEqual(self.s.detail(d['id'])['version'], 1)
        self.assertEqual(len(self.s.detail(d['id'])['history']), 1)
    def test_delete_project_board_removes_its_data_and_preserves_ids_and_other_boards(self):
        kept = self.create()
        bob = Store(self.s.folder, 'bob')
        board = self.s.board_action('Проект / Версия', column_names=['Проект ТИ'])
        self.s.set_board_access(board, [bob.profile()['id']], self.s.profile()['id'])
        task = self.s.save_task(dict(self.base, board_id=board, column_id=self.s.columns(board)[0]['id']))
        tid = task['id']
        self.s.comment(tid, 'Комментарий')
        self.s.subscribe(tid, True)
        path = self.root / 'file.txt'
        path.write_text('Данные', encoding='utf-8')
        self.s.attach(tid, path)
        file = self.s.folder / 'attachments' / self.s.detail(tid)['attachments'][0]['stored_name']
        message = self.s.team_send('Обсуждение', board_id=board)
        self.s.team_mark_read(message, board_id=board)
        self.s.link_redmine_issue(board, 42, 'ТИ', 'Проект ТИ', 'Проект ТИ')
        self.s.add_ti_comment(board, 42, '@bob Проверьте')
        self.s.set_redmine_sppi_project(board, 'СППИ')
        with self.assertRaises(AccessDenied):
            bob.delete_project_board(board, 'Проект / Версия')
        self.assertEqual(self.s.delete_project_board(board, 'Проект / Версия', 'delete-version'), 0)
        self.assertEqual(self.s.delete_project_board(board, 'Проект / Версия', 'delete-version'), 0)
        self.assertFalse(file.exists())
        with self.s.connection() as c:
            self.assertEqual(c.execute('PRAGMA foreign_key_check').fetchall(), [])
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'history is immutable'):
                c.execute('DELETE FROM task_history WHERE task_id=?', (kept['id'],))
            for table, field in (('boards', 'id'), ('redmine_links', 'board_id'), ('ti_comments', 'board_id'),
                                 ('team_messages', 'board_id'), ('tasks', 'board_id')):
                self.assertIsNone(c.execute(f'SELECT 1 FROM {table} WHERE {field}=?', (board,)).fetchone())
            self.assertIsNone(c.execute('SELECT 1 FROM settings WHERE key IN (?,?)',
                                       (f'redmine_sppi_project:{board}', 'board_read:' + json.dumps(['alice', board]))).fetchone())
        self.assertEqual(self.s.detail(kept['id'])['title'], self.base['title'])
        self.assertGreater(self.s.board_action('Проект / Другая версия'), board)
        self.assertGreater(self.create()['id'], tid)
        self.assertGreater(self.s.team_send('Новая запись', board_id=self.bid), message)

    def test_attachment_unique_retry_and_no_overwrite(self):
        d = self.create()
        path = self.root / 'договор.txt'
        path.write_text('Один', encoding='utf-8')
        aid = self.s.attach(d['id'], path, 'upload1')
        self.assertEqual(aid, self.s.attach(d['id'], path, 'upload1'))
        path.write_text('Два', encoding='utf-8')
        self.s.attach(d['id'], path, 'upload2')
        attachments = self.s.detail(d['id'])['attachments']
        self.assertEqual(len(attachments), 2)
        self.assertNotEqual(attachments[0]['stored_name'], attachments[1]['stored_name'])
        dest = self.root / 'download.txt'
        self.s.download(aid, dest)
        self.assertEqual(dest.read_text(encoding='utf-8'), 'Один')
        with self.assertRaises(FileExistsError):
            self.s.download(aid, dest)
    def test_missing_and_corrupted_attachment(self):
        d = self.create()
        source = self.root / 'file.txt'
        source.write_text('text')
        aid = self.s.attach(d['id'], source)
        attachment = self.s.detail(d['id'])['attachments'][0]
        physical = self.s.folder / 'attachments' / attachment['stored_name']
        physical.write_text('corrupt')
        with self.assertRaises(IOError):
            self.s.download(aid, self.root / 'out.txt')
        self.assertFalse((self.root / 'out.txt').exists())
        physical.unlink()
        with self.assertRaises(FileNotFoundError):
            self.s.download(aid, self.root / 'out.txt')
    def test_backup_restore_and_repeated_backup(self):
        d = self.create()
        path = self.root / 'a.txt'
        path.write_text('attachment')
        self.s.attach(d['id'], path)
        backup = self.s.backup(self.root / 'backups')
        self.assertNotEqual(backup, self.s.backup(self.root / 'backups'))
        restored = self.root / 'restored'
        restore(backup, restored)
        self.assertEqual(Store(restored, 'alice').detail(d['id'])['title'], d['title'])
        with self.assertRaises(ValueError):
            restore(backup, restored)
    def test_stale_lock_not_automatically_removed(self):
        self.s.lock.write_text('{}')
        self.s.timeout = .1
        with self.assertRaises(Busy):
            self.s.save_task(self.base)
        self.assertTrue(self.s.lock.exists())
    def test_archived_board_blocks_write(self):
        self.s.board_action('Отдел', self.bid, True)
        with self.assertRaises(ValueError):
            self.s.save_task(self.base)
    def test_catalogs_preserve_existing_users_and_labels(self):
        d = self.create()
        uid = self.s.save_user('ivanov', 'Иванов Иван', request_id='add-user')
        self.assertEqual(uid, self.s.save_user('ivanov', 'Иванов Иван', request_id='add-user'))
        with self.assertRaises(ValueError):
            self.s.save_user('ivanov', 'Другой сотрудник')
        self.s.save_user('ivanov', 'Иванов И. И.', uid)
        with self.assertRaises(ValueError):
            self.s.save_user('new-login', 'Иванов', uid)
        members = [r['id'] for r in self.s.board_access(self.bid)['users'] if r['member']]
        self.s.set_board_access(self.bid, members + [uid], self.s.profile()['id'])
        d['assignees'] = ['ivanov']
        self.s.save_task(d)
        reopened = Store(self.s.folder, 'alice')
        self.assertEqual(reopened.detail(d['id'])['assignee_names'], ['Иванов И. И.'])
        catalog = reopened.catalogs(self.bid)
        self.assertTrue(any(u['login'] == 'bob' for u in catalog['users']))
        self.assertTrue(any(l['name'] == 'Документы' for l in catalog['labels']))
        self.assertEqual(len(reopened.detail(d['id'])['history']), 2)

    def test_labels_are_persistent_and_scoped_to_board(self):
        lid = self.s.add_label(self.bid, 'На согласование', 'label-id')
        self.assertEqual(lid, self.s.add_label(self.bid, 'На согласование', 'label-id'))
        self.assertEqual(lid, self.s.add_label(self.bid, 'На согласование'))
        second = self.s.board_action('Другая доска')
        self.assertEqual(self.s.catalogs(second)['labels'], [])
        with self.assertRaises(ValueError):
            self.s.add_label(self.bid, '   ')
        with self.assertRaises(ValueError):
            self.s.save_user('', 'Имя')
        d = self.create()
        d['labels'] = ['На согласование']
        self.s.save_task(d)
        self.assertEqual(self.s.tasks(self.bid, {'label': 'На согласование'})[0]['id'], d['id'])

    def test_concurrent_processes(self):
        members = []
        for i in range(4):
            uid = add_active_user(self.s, 'user' + str(i), 'User ' + str(i))
            self.s.set_role(uid, 'manager')
            members.append(uid)
        self.s.set_board_access(self.bid, members, self.s.profile()['id'])
        ctx = multiprocessing.get_context('spawn')
        processes = [ctx.Process(target=create_concurrent, args=(str(self.s.folder), 'user' + str(i))) for i in range(4)]
        for p in processes:
            p.start()
        for p in processes:
            p.join(20)
            self.assertEqual(p.exitcode, 0)
        self.assertEqual(sorted(t['number'] for t in self.s.tasks(self.bid)), [1, 2, 3, 4])


if __name__ == '__main__':
    unittest.main()
