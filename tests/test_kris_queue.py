from datetime import date
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from support import add_active_user
from kanban.kris_queue import KrisQueue
from kanban import bugzilla, redmine, ti_coding
from kanban.store import AccessDenied, Busy, SCHEMA_VERSION, Store


class KrisQueueTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        admin = Store(temp.name, 'admin')
        admin.initialize_admin('admin')
        self.url = 'https://redmine.example.test'
        admin.set_redmine_settings(self.url, {})
        admin.board_action('Проект / Версия')
        self.manager_id = add_active_user(admin, 'manager', 'Менеджер')
        admin.set_role(self.manager_id, 'manager')
        self.employee_id = add_active_user(admin, 'employee', 'Сотрудник')
        self.admin = KrisQueue(admin)
        self.manager = KrisQueue(Store(temp.name, 'manager'))
        self.employee = KrisQueue(Store(temp.name, 'employee'))
        self.rows = [{'point': 1, 'tracker': 'КРИС_КОД_Р', 'component': 'БД ПИВ',
                      'employee_id': self.employee_id, 'login': 'employee', 'name': 'Сотрудник'}]
        self.points = [{'component': 'БД ПИВ', 'text': 'БД ПИВ'}]

    def enqueue(self):
        return self.employee.enqueue('Проект', 42, self.url, self.rows, self.points)

    def test_only_requester_can_cancel_before_claim_and_submit_again(self):
        self.admin.configure(self.manager_id, [self.employee_id])
        request_id = self.enqueue()
        for other in (self.manager, self.admin):
            with self.assertRaises(AccessDenied):
                other.cancel(request_id)
        self.assertTrue(self.employee.cancel(request_id))
        self.assertFalse(self.employee.cancel(request_id))
        self.assertIsNone(self.manager.claim(self.url))
        cancelled, = self.employee.history(own=True)
        self.assertEqual(cancelled['state'], 'cancelled')
        self.assertTrue(cancelled['finished_at'])
        self.assertEqual(cancelled['message'], 'Заявка отменена отправителем.')

        replacement = self.enqueue()
        request = self.manager.claim(self.url)
        self.assertEqual(request['id'], replacement)
        self.assertFalse(self.employee.cancel(replacement))
        self.manager.finish(request, 'queued', 'Повтор после ошибки')
        self.assertTrue(self.employee.cancel(replacement))
        self.assertIn('Повтор после ошибки', self.employee.history(own=True)[0]['message'])
        self.assertIsNone(self.manager.claim(self.url))

    def test_waiting_history_reports_queue_blocker_and_retry_time(self):
        self.admin.configure(self.manager_id, [self.employee_id])
        first_id = self.admin.enqueue('Проект', 41, self.url, self.rows, self.points)
        waiting_id = self.enqueue()
        request = self.manager.claim(self.url)
        self.assertEqual(request['id'], first_id)

        waiting = self.manager.history()[0]
        self.assertEqual((waiting['id'], waiting['state'], waiting['blocking_id']),
                         (waiting_id, 'queued', first_id))
        own, = self.employee.history(own=True)
        self.assertTrue(own['queue_busy'])
        self.assertIsNone(own['blocking_id'])
        self.assertIsNone(own['started_at'])

        self.manager.finish(request, 'queued', 'Повтор после ошибки')
        waiting, retrying = self.manager.history()
        self.assertFalse(waiting['queue_busy'])
        self.assertGreater(retrying['retry_at'], 0)
        self.assertIsNotNone(retrying['started_at'])
        self.assertEqual(retrying['message'], 'Повтор после ошибки')

    def test_staff_permissions_manager_selection_and_history(self):
        with self.assertRaisesRegex(ValueError, 'выбрать менеджера'):
            self.enqueue()
        with self.assertRaises(AccessDenied):
            self.employee.configure(self.manager_id, [self.employee_id])
        with self.assertRaises(ValueError):
            self.admin.configure(self.employee_id, [self.employee_id])
        self.admin.configure(self.manager_id, [self.employee_id])
        request_id = self.enqueue()
        self.assertIsNone(self.admin.claim(self.url))
        self.assertIsNone(self.employee.claim(self.url))
        with self.assertRaises(AccessDenied):
            self.employee.history()
        with self.assertRaisesRegex(ValueError, 'активная заявка'):
            self.enqueue()
        request = self.manager.claim(self.url)
        self.assertEqual(request['id'], request_id)
        self.assertIsNone(self.manager.claim(self.url))
        self.manager.finish(request, 'partial', 'Ошибка подзадачи', 72, 1)
        result = self.admin.history()[0]
        self.assertEqual(result, self.manager.history()[0])
        self.assertEqual(result, self.employee.history(own=True)[0])
        self.assertEqual((result['state'], result['root_id'], result['child_count']), ('partial', 72, 1))

    def test_revoking_permission_cancels_waiting_request_and_rechecks_running_request(self):
        self.admin.configure(self.manager_id, [self.employee_id])
        self.enqueue()
        running = self.manager.claim(self.url)
        self.employee.enqueue('Проект', 43, self.url, self.rows, self.points)
        self.admin.configure(self.manager_id, [])
        self.assertEqual(self.admin.history()[0]['state'], 'cancelled')
        with self.assertRaises(AccessDenied):
            self.manager.validate(running)

    def test_manager_can_change_employee_grants_without_changing_the_executor(self):
        supervisor_id = add_active_user(self.admin.store, 'supervisor', 'Другой менеджер')
        self.admin.store.set_role(supervisor_id, 'manager')
        supervisor = KrisQueue(Store(self.admin.store.folder, 'supervisor'))
        self.admin.configure(self.manager_id, [])
        chosen, employees = supervisor.settings()
        self.assertEqual(chosen, self.manager_id)
        self.assertEqual([entry['id'] for entry in employees], [self.employee_id])
        with self.assertRaises(AccessDenied):
            self.employee.set_employee_permissions({self.employee_id: True})
        with self.assertRaises(AccessDenied):
            supervisor.configure(supervisor_id, [])
        with self.assertRaises(ValueError):
            supervisor.set_employee_permissions({self.employee_id: True, supervisor_id: True})
        with self.assertRaises(AccessDenied):
            self.enqueue()
        supervisor.set_employee_permissions({self.employee_id: True})
        with self.assertRaisesRegex(ValueError, 'Разрешения КРИС_ТИ изменились'):
            self.admin.configure(self.manager_id, [], expected=(self.manager_id, []))
        request = self.enqueue()
        self.assertIsNone(supervisor.claim(self.url))
        supervisor.set_employee_permissions({self.employee_id: False})
        self.assertEqual(self.admin.settings()[0], self.manager_id)
        self.assertEqual((self.admin.history()[0]['id'], self.admin.history()[0]['state']), (request, 'cancelled'))
        with self.assertRaises(AccessDenied):
            self.enqueue()

    def test_worker_connects_locally_and_review_precedes_creation(self):
        self.admin.configure(self.manager_id, [self.employee_id])
        self.enqueue()
        with patch('kanban.kris_queue.redmine.connect', side_effect=redmine.RedmineAuthError('bad password')):
            self.manager.process_one(self.url, ('manager', 'local-secret'), '.')
        self.assertEqual(self.admin.history()[0]['state'], 'queued')
        with self.manager.store.connection() as c:
            self.assertNotIn('local-secret', ''.join(c.iterdump()))
            c.execute('UPDATE kris_requests SET next_attempt=0,plan=?', (json.dumps([self.rows, self.points]),))
            c.commit()
        reviewed = {'version_id': 87}
        with patch('kanban.kris_queue.redmine.connect') as connect, \
                patch('kanban.kris_queue.installation.load_redmine_project_id', return_value=49), \
                patch('kanban.kris_queue.kris_creation.review_plan', return_value=reviewed) as review, \
                patch('kanban.kris_queue.kris_creation.create_plan', return_value=(72, 1, '')) as create:
            self.manager.process_one(self.url, ('manager', 'local-secret'), '.')
        connect.assert_called_once_with(self.url, 'manager', 'local-secret')
        review.assert_called_once_with(connect.return_value, 49, '', 42, self.url, self.rows, self.points)
        create.assert_called_once_with(*review.call_args.args, reviewed=reviewed)
        self.assertEqual(self.admin.history()[0]['state'], 'done')

    def test_admin_uses_selected_manager_without_a_personal_grant(self):
        with self.assertRaisesRegex(ValueError, 'выбрать менеджера'):
            self.admin.enqueue('Проект', 42, self.url, self.rows, self.points)
        self.admin.configure(self.manager_id, [])
        request_id = self.admin.enqueue('Проект', 42, self.url, self.rows, self.points)
        self.assertIsNone(self.admin.claim(self.url))
        request = self.manager.claim(self.url)
        self.assertEqual(request['id'], request_id)
        self.assertEqual(self.manager.validate(request)['board_name'], '')
        self.assertEqual(self.admin.history()[0]['manager'], 'Менеджер')

    def test_waiting_request_survives_restart_and_abandoned_claim_is_not_replayed(self):
        self.admin.configure(self.manager_id, [self.employee_id])
        request_id = self.enqueue()
        restarted = KrisQueue(Store(self.manager.store.folder, 'manager'))
        request = restarted.claim(self.url)
        self.assertEqual(request['id'], request_id)
        with restarted.store.connection() as c:
            c.execute('UPDATE kris_requests SET lease_until=0 WHERE id=?', (request_id,))
            c.commit()
        self.assertIsNone(restarted.claim(self.url))
        self.assertEqual(restarted.history()[0]['state'], 'interrupted')

    def test_only_selected_manager_processes_granted_employee_edits_and_rechecks_project_members(self):
        board = self.admin.store.board_action('Проект / ТИ', column_names=['Проект ТИ'])
        self.admin.store.link_redmine_issue(board, 42, 'ТИ', 'Проект ТИ', 'Проект ТИ')
        progress = {'parent_id': 72, 'subtasks': [{'id': 81}], 'done': 0, 'total': 1}
        self.admin.store.save_kris_progress(board, 42, 1, progress)
        args = (board, 42, 72, (81,), self.url)
        with self.assertRaises(AccessDenied):
            self.employee.enqueue_manager_edit(*args, 'assign', 29)
        self.admin.configure(self.manager_id, [self.employee_id])
        with self.assertRaises(AccessDenied):
            self.employee.enqueue_manager_edit(*args, 'assign', 29)
        self.admin.store.set_board_access(board, [self.employee_id], self.admin.store.profile()['id'])
        with self.assertRaises(ValueError):
            self.employee.enqueue_manager_edit(board, 42, 72, (999,), self.url, 'status', 3)
        with self.assertRaises(ValueError):
            self.employee.enqueue_manager_edit(*args, 'due', 29)
        with self.assertRaisesRegex(ValueError, 'Укажите срок'):
            self.employee.enqueue_manager_edit(*args, 'status', 2, target_name='Кодирование')
        request = self.employee.enqueue_manager_edit(*args, 'assign', 29, target_name='Участник')
        self.admin.configure(self.manager_id, [self.employee_id])
        self.assertIsNone(self.admin.claim(self.url))
        with patch('kanban.kris_queue.redmine.connect') as connect, \
                patch('kanban.kris_queue.installation.load_redmine_project_id', return_value=49), \
                patch('kanban.kris_queue.kris_creation.project_members', side_effect=[({}, {}), ({29: {}}, {})]), \
                patch('kanban.kris_queue.redmine.change_kris_as_manager') as change, \
                patch('kanban.kris_queue.redmine.read_kris_children', return_value=progress):
            client = connect.return_value
            self.manager.process_one(self.url, ('manager-rm', 'local'), '.')
            self.assertEqual(self.admin.history()[0]['state'], 'failed')
            change.assert_not_called()
            self.assertEqual(self.admin.history()[0]['id'], request)
            self.employee.enqueue_manager_edit(*args, 'assign', 29, target_name='Участник')
            self.manager.process_one(self.url, ('manager-rm', 'local'), '.')
            change.assert_called_once_with(client, 42, 81, 72, 49, 'assign', 29, due_date=None)
        entry = self.employee.history(own=True)[0]
        self.assertEqual((entry['operation'], entry['state'], entry['child_count']), ('manager_edit', 'done', 1))
        self.assertEqual(entry['edit']['target_name'], 'Участник')
        self.assertIn('manager-rm', entry['message'])
        self.assertEqual(entry['manager'], 'Менеджер')

    def test_coding_updates_all_linked_bugs_then_queues_only_coding_trackers(self):
        from PyQt5.QtCore import QTimeZone

        store = self.admin.store
        board = store.board_action('Проект / ТИ', column_names=['Согласовано с РП', 'ТИ открыто'])
        column = 'Согласовано с РП'
        config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
        references = {'ti_number': 'ТИ-0028р4', 'bugs': ['12, 14', '#12']}
        store.set_connection_settings(bugzilla_config=config)
        store.link_redmine_issue(board, 42, 'Редакция документации', column, column,
                                 issue_references=references)
        progress = {'parent_id': 72, 'subtasks': [{'id': uid} for uid in (81, 82, 83)], 'done': 0, 'total': 3}
        store.save_kris_progress(board, 42, 1, progress)
        store.set_board_access(board, [self.employee_id], store.profile()['id'])
        task, = store.redmine_tasks(board, issue_id=42)
        base = store.folder
        (base / 'all_project.json').write_text(json.dumps({'Проект': 49}), encoding='utf-8')
        redmine_client = Mock()
        redmine_client.issue.get.return_value.raw.return_value = {
            'project': {'id': 49}, 'custom_fields': [{'name': 'Расположение ТИ', 'value': '#42'}],
            'children': [{'id': uid, 'tracker': {'name': tracker}, 'status': {'name': 'Новая задача'},
                          'custom_fields': [{'name': 'Приложение', 'value': point}],
                          'assigned_to': {'id': assignee}}
                         for uid, tracker, point, assignee in (
                             (83, 'КРИС_КОД_Р', '10', 31), (82, 'КРИС_КОД_В', 1, 25), (81, 'КРИС_КОД_Р', '1', 29))]}
        redmine_client.issue_status.all.return_value = [SimpleNamespace(id=7, name='Кодирование')]
        redmine_client.user.get.return_value.raw.return_value = {
            'firstname': 'Анна', 'lastname': 'Смирнова', 'login': 'smirnova'}
        bugs = {number: {'id': int(number), 'status': 'Открыто', 'assigned_to': 'old@example.test',
                         'cf_time_limit': due}
                for number, due in (('12', '2099-12-19'), ('14', '2099-12-20'))}
        auth = {'login': 'employee@example.test', 'password': 'local'}
        comments = {}

        def update_bug(url, number, fields, *, comment, **_):
            bugs[number].update(fields)
            comments[number] = [{'creator': auth['login'], 'text': comment}]
            return {}

        def send(column_name, request_id):
            employee_store = self.employee.store
            with employee_store.write_priority.operation():
                return ti_coding.send(employee_store, redmine_client, base, task, column_name, self.url, config, auth,
                                      QTimeZone.utc(), request_id, lambda _: None)

        with patch('kanban.redmine.read_issue', return_value={'title': task['title'], 'issue_references': references}), \
                patch('kanban.bugzilla.xml_request', return_value={'users': [
                    {'name': 'smirnova@example.test', 'real_name': 'Смирнова Анна'}]}) as users, \
                patch('kanban.bugzilla.read_bug_details', side_effect=lambda url, number, **_: dict(bugs[number])), \
                patch('kanban.bugzilla.read_bug_comments', side_effect=lambda url, number, **_: comments.get(number, [])), \
                patch('kanban.bugzilla.add_bug_comment') as add_comment, \
                patch('kanban.bugzilla.common_bug_statuses', return_value={'Кодирование': {'resolutions': ()}}), \
                patch('kanban.bugzilla.update_bug_fields') as update:
            with self.assertRaises(AccessDenied):
                send(column, 'denied')
            self.admin.configure(self.manager_id, [self.employee_id])
            with self.assertRaisesRegex(ValueError, 'доступен в колонках'):
                send('ТИ открыто', 'wrong-column')
            update.assert_not_called()
            def partial(url, number, fields, **options):
                if number == '14':
                    raise bugzilla.BugzillaError('Ошибка перехода')
                return update_bug(url, number, fields, **options)

            update.side_effect = partial
            result, errors = send(column, 'partial')
            self.assertIsNone(result)
            self.assertIn('Обработано багов: 1 из 2', errors[-1])
            self.assertEqual(self.employee.history(own=True), [])
            update.side_effect = update_bug
            result, errors = send(column, 'complete')
            self.assertEqual(errors, [])
            processed, request, due = result
            self.assertEqual((processed, due), (2, '2099-12-20'))
            for entry in users.call_args_list:
                self.assertIn('smirnova@example.test', entry.args[2]['match'])
            self.assertEqual(update.call_args_list, [
                call(config['url'], number, {'status': 'Кодирование', 'assigned_to': 'smirnova@example.test'},
                     comment='ТИ-0028р4 Согласовано с РП', **auth) for number in ('12', '14', '14')])
            self.assertEqual(send(column, 'repeated'), (result, []))
            self.assertEqual(update.call_count, 3)
            add_comment.assert_not_called()
            self.assertTrue(redmine_client.user.get.call_args_list)
            self.assertTrue(all(entry == call(29) for entry in redmine_client.user.get.call_args_list))
        entry, = self.employee.history(own=True)
        self.assertEqual((entry['id'], entry['edit']['issue_ids'], entry['edit']['due_date']),
                         (request, [81, 83], '2099-12-20'))
        self.assertIsNone(self.admin.claim(self.url))
        with patch('kanban.kris_queue.redmine.connect', return_value=redmine_client), \
                patch('kanban.kris_queue.redmine.change_kris_as_manager') as change, \
                patch('kanban.kris_queue.redmine.read_kris_children', return_value=progress):
            self.manager.process_one(self.url, ('manager-rm', 'local'), base)
            self.assertEqual(change.call_args_list, [
                call(redmine_client, 42, uid, 72, 49, 'status', 7, due_date=due, ti_coding=True) for uid in (81, 83)])
        self.assertEqual(self.employee.history(own=True)[0]['state'], 'done')
        today = date(2026, 12, 31)
        self.assertEqual(ti_coding.deadline_for_coding(['2026-12-30'], today), '2027-01-01')
        self.assertEqual(ti_coding.deadline_for_coding(['2026-12-31'], today), '2026-12-31')
        self.assertEqual(ti_coding.deadline_for_coding([], today), '2027-01-01')

    def test_coding_assignee_uses_exact_point_and_requires_a_unique_assigned_task(self):
        parent = 'Документ п.1 Описание'
        first = {'subject': f'{parent} п. 1 Код', 'assigned_to': {'id': 29}}
        tenth = {'subject': f'{parent} п.10 Код', 'assigned_to': {'id': 31}}
        self.assertEqual(ti_coding.point_one_assignee(parent, [tenth, first]), {'id': 29})
        with self.assertRaisesRegex(ValueError, 'однозначно'):
            ti_coding.point_one_assignee(parent, [first, first])
        with self.assertRaisesRegex(ValueError, 'однозначно'):
            ti_coding.point_one_assignee(parent, [tenth])
        with self.assertRaisesRegex(ValueError, 'не назначен'):
            ti_coding.point_one_assignee(parent, [dict(first, assigned_to=None)])

    def test_legacy_manager_cannot_claim_edits_after_migration_or_retry(self):
        board = self.admin.store.board_action('Проект / ТИ', column_names=['Проект ТИ'])
        self.admin.store.link_redmine_issue(board, 42, 'ТИ', 'Проект ТИ', 'Проект ТИ')
        self.admin.store.save_kris_progress(board, 42, 1, {
            'parent_id': 72, 'subtasks': [{'id': 81}], 'done': 0, 'total': 1})
        self.admin.configure(self.manager_id, [self.employee_id])
        self.admin.store.set_board_access(board, [self.employee_id], self.admin.store.profile()['id'])
        request_id = self.employee.enqueue_manager_edit(board, 42, 72, [81], self.url, 'status', 3,
                                                        target_name='Кодирование', due_date='2026-12-20')

        def legacy_candidate(c):
            return c.execute("""SELECT id FROM kris_requests
                WHERE manager_id=? AND state='queued' AND next_attempt<=?
                ORDER BY id LIMIT 1""", (self.manager_id, 2_000_000_000)).fetchone()

        with self.admin.store.connection() as c:
            self.assertIsNone(legacy_candidate(c))
            c.execute('UPDATE kris_requests SET next_attempt=0,edit_next_attempt=NULL WHERE id=?', (request_id,))
            c.execute('PRAGMA user_version=19')
            c.commit()
            self.assertEqual(legacy_candidate(c)[0], request_id)
        manager = KrisQueue(Store(self.admin.store.folder, 'manager'))
        with manager.store.connection() as c:
            self.assertIsNone(legacy_candidate(c))
        request = manager.claim(self.url)
        self.assertEqual(request['id'], request_id)
        manager.finish(request, 'queued', 'Повторить позже.')
        self.assertIsNone(manager.claim(self.url))
        with manager.store.connection() as c:
            self.assertIsNone(legacy_candidate(c))
            c.execute('UPDATE kris_requests SET edit_next_attempt=0 WHERE id=?', (request_id,))
            c.commit()
        self.assertEqual(manager.claim(self.url)['id'], request_id)

    def test_delegated_employee_appends_only_to_the_existing_parent_on_an_accessible_board(self):
        board = self.admin.store.board_action('Проект / Интеграция', column_names=['Проект ТИ'])
        self.admin.store.link_redmine_issue(board, 42, 'ТИ', 'Проект ТИ', 'Проект ТИ')
        self.admin.store.save_kris_progress(board, 42, 1, {
            'parent_id': 72, 'subtasks': [], 'done': 0, 'total': 0})
        self.admin.configure(self.manager_id, [])
        rows = [dict(self.rows[0], login='#82', employee_id=None, tracker=tracker)
                for tracker in ('КРИС_КОД_Р', 'КРИС_КОД_В')]
        with self.assertRaises(AccessDenied):
            self.employee.append_context(board, 42, 72)
        self.admin.configure(self.manager_id, [self.employee_id])
        args = (None, 42, self.url, rows, self.points)
        with self.assertRaises(AccessDenied):
            self.employee.enqueue(*args, board_id=board, append_parent=72)
        owner = self.admin.store.profile()['id']
        self.admin.store.set_board_access(board, [self.employee_id], owner)
        self.assertEqual(self.employee.append_context(board, 42, 72)['project'], 'Проект')
        with self.assertRaisesRegex(ValueError, 'Связь с КРИС_ТИ изменилась'):
            self.employee.enqueue(*args, board_id=board, append_parent=73)
        with self.assertRaises(AccessDenied):
            self.employee.enqueue(*args, board_id=board)
        self.employee.enqueue(*args, board_id=board, append_parent=72)
        self.admin.store.set_board_access(board, [], owner)
        with patch('kanban.kris_queue.redmine.connect'), patch('kanban.kris_queue.kris_creation.create_plan') as create:
            self.manager.process_one(self.url, ('manager', 'local-secret'), '.')
            create.assert_not_called()
        self.assertIn('этой доске', self.employee.history(own=True)[0]['message'])
        self.admin.store.set_board_access(board, [self.employee_id], owner)
        request = self.employee.enqueue(*args, board_id=board, append_parent=72)
        progress = {'parent_id': 72, 'subtasks': [], 'done': 0, 'total': 2}
        with patch('kanban.kris_queue.redmine.connect') as connect, \
                patch('kanban.kris_queue.installation.load_redmine_project_id', return_value=49), \
                patch('kanban.kris_queue.kris_creation.review_plan', return_value={'point_numbers': {1: 3}}) as review, \
                patch('kanban.kris_queue.kris_creation.create_plan', side_effect=[Busy('База занята'), (72, 2, '')]) as create, \
                patch('kanban.kris_queue.redmine.read_kris_children', return_value=progress):
            parent = {'custom_fields': [{'name': 'Расположение ТИ', 'value': '#42'}]}
            connect.return_value.issue.get.return_value = SimpleNamespace(raw=lambda: parent)
            self.manager.process_one(self.url, ('manager', 'local-secret'), '.')
            self.assertEqual(review.call_args.kwargs, {'append_parent': 72, 'request_id': request})
            with self.admin.store.connection() as c:
                c.execute('UPDATE kris_requests SET next_attempt=0 WHERE id=?', (request,))
                c.commit()
            self.manager.process_one(self.url, ('manager', 'local-secret'), '.')
        self.assertEqual(review.call_args.kwargs, {'append_parent': 72, 'request_id': request, 'point_numbers': {1: 3}})
        self.assertEqual(create.call_args.kwargs['point_numbers'], {1: 3})
        self.assertTrue(all('description' not in row for row in create.call_args.args[5]))
        saved = self.admin.store.redmine_tasks(board)[0]['kris_progress']
        self.assertEqual(saved['total'], 2)
        self.assertEqual(self.employee.history(own=True)[0]['state'], 'done')

    def test_migrates_a_version_sixteen_database(self):
        with self.admin.store.connection() as c:
            c.execute('DROP TABLE kris_requests')
            c.execute('DELETE FROM schema_migrations WHERE version=17')
            c.execute('PRAGMA user_version=16')
            c.commit()
        migrated = Store(self.admin.store.folder, 'admin')
        self.assertEqual(KrisQueue(migrated).history(), [])
        with migrated.connection() as c:
            self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)

    def test_migration_from_v17_keeps_creation_requests(self):
        login = self.admin.store.login
        uid = self.admin.store.profile()['id']
        with self.admin.store.connection() as c:
            schema = c.execute("SELECT sql FROM sqlite_master WHERE name='kris_requests'").fetchone()[0]
            c.execute('DROP TABLE kris_requests')
            c.execute(schema.rsplit(',', 2)[0] + ')')
            c.execute("""INSERT INTO kris_requests(requester_id,manager_id,project,issue_id,
                       redmine_url,plan,state,created_at) VALUES(?,?,'Проект',42,?,'[]','queued','2026-12-10')""",
                      (uid, self.manager_id, self.url))
            c.execute('PRAGMA user_version=17')
            c.commit()
        queue = KrisQueue(Store(self.admin.store.folder, login))
        entry, = queue.history()
        self.assertEqual((entry['operation'], entry['state'], entry['issue_id']), ('create', 'queued', 42))

    def test_migration_cancels_pending_admin_edits_and_preserves_history(self):
        uid = self.admin.store.profile()['id']
        plan = json.dumps({'action': 'status', 'target_id': 2, 'issue_ids': [81]})
        with self.admin.store.connection() as c:
            c.executemany("""INSERT INTO kris_requests(requester_id,manager_id,project,issue_id,
                         redmine_url,plan,state,created_at,operation)
                         VALUES(?,?,'Проект',42,?,?,?,'2026-12-10',?)""",
                          ((uid, uid, self.url, plan, 'queued', 'admin_edit'),
                           (uid, uid, self.url, plan, 'done', 'admin_edit'),
                           (uid, self.manager_id, self.url, '[]', 'queued', 'create')))
            c.execute('PRAGMA user_version=18')
            c.commit()
        queue = KrisQueue(Store(self.admin.store.folder, self.admin.store.login))
        creation, completed, cancelled = queue.history()
        self.assertEqual((creation['state'], completed['state'], cancelled['state']),
                         ('queued', 'done', 'cancelled'))
        self.assertEqual(completed['edit'], json.loads(plan))
        self.assertIn('Отправьте заявку менеджеру заново', cancelled['message'])

    def test_retries_saving_the_result_without_resending_to_redmine(self):
        self.admin.configure(self.manager_id, [self.employee_id])
        self.enqueue()
        with patch('kanban.kris_queue.redmine.connect') as connect, \
                patch('kanban.kris_queue.installation.load_redmine_project_id', return_value=49), \
                patch('kanban.kris_queue.kris_creation.review_plan', return_value={}), \
                patch('kanban.kris_queue.kris_creation.create_plan', return_value=(72, 1, '')) as create:
            with patch.object(self.manager, 'finish', side_effect=Busy('База занята')):
                with self.assertRaises(Busy):
                    self.manager.process_one(self.url, ('manager', 'local-secret'), '.')
            self.manager.process_one(self.url, None, '.')
        connect.assert_called_once()
        create.assert_called_once()
        self.assertEqual(self.admin.history()[0]['state'], 'done')
