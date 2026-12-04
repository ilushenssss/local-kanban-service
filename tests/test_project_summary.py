import tempfile
import unittest

from support import add_active_user
from kanban.project_summary import summarize_project
from kanban.store import AccessDenied, Store


class ProjectSummaryTest(unittest.TestCase):
    def test_project_visibility_boundaries_months_and_current_statuses(self):
        with tempfile.TemporaryDirectory() as folder:
            admin = Store(folder, 'admin')
            admin.initialize_admin('admin')
            owner = admin.profile()['id']
            employee = add_active_user(admin, 'employee', 'Сотрудник')
            selected = admin.board_action('Продукт / 1.0')
            sibling = admin.board_action('Продукт / 2.0')
            hidden = admin.board_action('Продукт / 3.0')
            other = admin.board_action('Другой проект / 1.0')
            for board in (selected, sibling, other):
                admin.set_board_access(board, [employee], owner)
            admin.set_timezone('Europe/Moscow')
            config = {'url': 'https://bugs.example.test', 'domain': 'example.test'}
            admin.set_connection_settings(bugzilla_config=config)
            admin.set_redmine_sppi_project(selected, 'СППИ')

            def link(board, number, status, date=None, assignee=None):
                return admin.link_redmine_issue(
                    board, number, str(number), status, admin.columns(board)[0]['name'],
                    issue_references={'summary': {'created_at': date, 'assignee': assignee}} if date else {})

            february = '2026-01-31T21:00:00Z'
            april = '2026-04-30T20:59:59Z'
            link(selected, 1, 'ТИ открыто', february, 'Анна')
            link(sibling, 1, 'ТИ открыто', february, 'Анна')
            link(sibling, 2, 'ТИ открыто', april)
            link(selected, 3, 'ТИ открыто', '2026-04-30T21:00:00Z', 'Вне периода')
            link(selected, 4, 'ТИ открыто')
            link(hidden, 9, 'ТИ открыто', february, 'Скрытая версия')
            link(other, 10, 'ТИ открыто', february, 'Другой проект')
            admin.save_redmine_summary(selected, 'Продукт / 1.0', 'СППИ', {
                '5': {'created_at': february, 'status': 'ТИ закрыто'},
            })
            admin.save_bugzilla_cards(selected, config, {
                '1': {'id': 1, 'creation_time': february, 'status': 'NEW',
                      'assigned_to': 'anna@example.test', 'assigned_to_name': 'Анна', 'cf_event_1': 'Выпуск ТИ'},
                '2': {'id': 2, 'creation_time': april, 'status': 'NEW',
                      'assigned_to': 'anna@example.test', 'assigned_to_name': 'Анна'},
                '3': {'id': 3, 'assigned_to': 'anna', 'cf_event_1': 'Дальнейшее действие'},
            }, summary={
                '2': {'created_at': april, 'status': 'CLOSED', 'assignee': 'Анна', 'assignee_id': 'anna@example.test'},
                '4': {'created_at': april, 'status': 'NEW'},
                '6': {'created_at': april, 'status': 'NEW', 'assignee_id': 'joanna@example.test'},
                '7': {'status': 'NEW', 'assignee_id': 'anna@other.test'},
                '8': {'status': ' Закрыто ', 'assignee_id': 'anna@example.test'},
            })
            admin.save_bugzilla_cards(sibling, config, {
                '1': {'id': 1, 'creation_time': february, 'status': 'NEW',
                      'assigned_to': 'anna@example.test', 'assigned_to_name': 'Анна'},
                '5': {'id': 5, 'creation_time': april, 'cf_event_1': 'Проверить',
                      'assigned_to': 'petr@example.test', 'assigned_to_name': 'Пётр Петров'},
            })
            for board, number in ((hidden, '9'), (other, '10')):
                admin.save_bugzilla_cards(board, config, {number: {'id': int(number), 'creation_time': february,
                                                                 'assigned_to': 'anna@example.test'}})
            self.assertEqual(set(admin.bugzilla_board_snapshot(selected)['cards']), {'1', '2', '3'})
            reader = Store(folder, 'employee')
            employees = [' ANNA ', 'Петров Пётр']
            with self.assertRaises(AccessDenied):
                reader.project_summary_data(hidden, employees)
            source = reader.project_summary_data(selected, employees)
            summary = summarize_project(*source, ('2026-02-01', '2026-04-30'))
            self.assertEqual(summary['months'], [('02.2026', 2, 1), ('03.2026', 0, 0), ('04.2026', 1, 1)])
            self.assertEqual(summary['totals'], [3, 2])
            self.assertEqual(summary['undated'], [1, 1])
            self.assertEqual(dict(summary['people'][0]), {'Анна': {'ТИ открыто': 1}, 'Без исполнителя': {'ТИ открыто': 1}})
            self.assertEqual(dict(summary['people'][1]), {'Анна': {'NEW': 1},
                                                         'Пётр Петров': {'Неизвестный статус': 1}})
            self.assertEqual(summarize_project(*source, (None, None))['totals'], [4, 2])
            self.assertEqual(summarize_project(*source, ('2026-05-01', None))['totals'], [1, 0])
            self.assertEqual(summarize_project(*source, (None, '2026-02-01'))['totals'], [2, 1])
            self.assertEqual(summarize_project(*reader.project_summary_data(other, employees), (None, None))['totals'], [1, 1])
            self.assertEqual(summarize_project(*reader.project_summary_data(selected, []), (None, None))['totals'], [4, 0])

    def test_empty_range_keeps_each_selected_month(self):
        results = summarize_project('UTC', [], [], ('2026-01-31', '2026-03-01'))
        self.assertEqual(results['months'], [('01.2026', 0, 0), ('02.2026', 0, 0), ('03.2026', 0, 0)])
        self.assertEqual(results['totals'], [0, 0])
