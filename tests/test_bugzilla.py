from datetime import date, datetime
from gzip import compress
from io import BytesIO
import json
from socket import timeout as SocketTimeout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
from xmlrpc import client

from kanban import bugzilla
from kanban.installation import load_bugzilla_employees


class BugzillaTest(unittest.TestCase):
    @patch('kanban.bugzilla.xml_request')
    def test_assignment_only_employees_are_excluded_from_import_but_can_be_assigned(self, request):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            (path / 'employees_bugs.json').write_text(
                '["anna", {"login": "anna.transfer@example.test", "assign_only": true}]', encoding='utf-8')
            roster = load_bugzilla_employees(path)
        url = 'https://bugs.example.test'
        auth = {'login': 'user', 'password': 'sample'}
        regular = {'id': 42, 'assigned_to': 'anna.team@example.test', 'product': 'Проект', 'version': '2.0'}
        assigned_only = dict(regular, id=43, assigned_to='Anna.Transfer@example.test')
        request.side_effect = [
            {'ids': [1]},
            {'products': [{'name': 'Проект', 'versions': [{'name': '2.0'}]}]},
            {'bugs': [regular, assigned_only]},
            {'bugs': []},
            {'fields': [{'name': 'cf_event_1', 'values': []}]},
            {'users': [{'name': 'anna.team@example.test'}, {'name': 'anna.transfer@example.test'}]},
            {'bugs': [regular, assigned_only]},
        ]
        summary = {}
        self.assertEqual(set(bugzilla.search_board_bugs(url, 'Проект', '2.0', roster, summary=summary, **auth)), {'42'})
        self.assertEqual(set(summary), {'42'})
        self.assertIsNone(bugzilla.board_card(json.dumps({'bugs': [assigned_only]}), '43', roster))
        _, assignees, _ = bugzilla.bug_edit_choices(url, regular, roster, **auth)
        self.assertEqual(set(assignees), {'anna.team@example.test', 'anna.transfer@example.test'})
        self.assertEqual(set(bugzilla.refresh_board_bugs(url, ['42', '43'], roster, **auth)), {'42'})
        all_excluded = bugzilla.BugzillaEmployees((), ('anna.transfer',))
        self.assertEqual(bugzilla.search_board_bugs(url, 'Проект', '2.0', all_excluded, **auth), {})
        self.assertEqual(request.call_count, 7)

    @patch('kanban.bugzilla.HTTPSConnection')
    def test_response_limit_is_twelve_mib_for_plain_and_gzip_responses(self, connection):
        response = connection.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        parts = bugzilla.parse_url('https://bugs.test')
        maximum = b'x' * (12 * 1024 * 1024)
        for method, encoding in (('GET', ''), ('POST', 'gzip')):
            with self.subTest(encoding=encoding):
                response.getheader.return_value = encoding
                response.read.side_effect = BytesIO(compress(maximum) if encoding else maximum).read
                self.assertEqual(bugzilla.request(parts, method, '/api', {}), maximum)
                oversized = maximum + b'x'
                response.read.side_effect = BytesIO(compress(oversized) if encoding else oversized).read
                with self.assertRaisesRegex(bugzilla.BugzillaError, 'превышает 12 МБ'):
                    bugzilla.request(parts, method, '/api', {})

    @patch('kanban.bugzilla.xml_request')
    def test_reads_only_dates_for_linked_bugs_and_skips_closed_or_invalid(self, request):
        from PyQt5.QtCore import QTimeZone

        request.return_value = {'bugs': [
            {'id': 42, 'status': 'Открыто', 'cf_time_limit': client.DateTime('20261203T21:00:00'), 'cf_cr_num': 'ТИ-42'},
            {'id': 43, 'status': 'Закрыто', 'cf_time_limit': '2027-01-15', 'cf_cr_num': 'ТИ-43'},
            {'id': 44, 'cf_time_limit': '0000-00-00'},
            {'id': 45, 'cf_time_limit': '2026-12-03T20:59:59Z'},
            {'id': 99, 'cf_time_limit': '2027-01-16'},
        ]}
        url = 'https://bugs.example.test'
        zone = QTimeZone(b'Europe/Moscow')
        references = {}
        self.assertEqual(bugzilla.read_linked_deadlines(
            url, {'42', '43', '44', '45'}, login='user', password='sample', deadline_zone=zone, ti_references=references),
            {'42': '2026-12-04', '45': '2026-12-03'})
        self.assertEqual(references, {'42': 'ТИ-42'})
        request.assert_called_once_with(bugzilla.parse_url(url), 'Bug.get', {
            'ids': ['42', '43', '44', '45'], 'permissive': True,
            'include_fields': ['id', 'status', 'cf_time_limit', 'cf_cr_num'],
        }, 'user', 'sample')

    @patch('kanban.bugzilla.xml_request')
    def test_department_report_uses_comment_author_and_inclusive_team_dates(self, request):
        from PyQt5.QtCore import QTimeZone
        from kanban.project_summary import creation_day

        def comment(number, author, stamp, count=1):
            return {'id': number, 'creator': author, 'creation_time': stamp, 'count': count, 'text': 'Текст'}

        request.side_effect = [
            {'users': [{'name': 'ivan@example.test', 'real_name': 'Иван Петров'}]},
            {'ids': [1, 2]},
            {'products': [{'name': 'Система'}, {'name': 'Другой продукт'}]},
            {'bugs': [{'id': 17, 'product': 'Система', 'status': 'CLOSED', 'summary': 'Старый баг',
                       'assigned_to': 'outside@example.test'}]},
            {'bugs': []},
            {'bugs': {'17': {'comments': [
                comment(1, 'ann@example.test', '2026-01-31T20:59:59Z'),
                comment(2, 'ANN@example.test', '2026-01-31T21:00:00Z', 2),
                comment(3, 'ivan@example.test', '2026-02-28T20:59:59Z', 3),
                comment(4, 'ann@example.test', '2026-02-28T21:00:00Z'),
                comment(5, 'ann@other.test', '2026-02-14T12:00:00Z'),
                comment(6, 'ann@example.test', '2026-02-14T12:00:00Z', 0),
                comment(7, 'transfer@example.test', '2026-02-14T12:00:00Z', 7),
            ]}}},
        ]
        zone = QTimeZone(b'Europe/Moscow')
        roster = bugzilla.BugzillaEmployees(('ann', 'Петров Иван', 'transfer'), ('transfer@example.test',))
        rows = bugzilla.department_comments('https://bugs.test', 'Система', roster, 'example.test',
                                           date(2026, 2, 1), date(2026, 2, 28),
                                           lambda value: creation_day(value, zone), login='user', password='secret')
        self.assertEqual([(row['bug'], row['id']) for row in rows], [('17', 2), ('17', 3)])
        self.assertTrue(rows[1]['url'].endswith('id=17#c3'))
        self.assertNotIn('status', request.call_args_list[3].args[2])
        self.assertEqual(request.call_args_list[4].args[2]['offset'], 1)

    @patch('kanban.bugzilla.request')
    def test_deadline_update_reports_bugzilla_permission_error(self, request):
        request.return_value = client.dumps(client.Fault(115, 'private server message')).encode()
        with self.assertRaisesRegex(bugzilla.BugzillaError, 'cf_time_limit.*115') as error:
            bugzilla.update_bug_fields('https://bugs.test', 42, {'cf_time_limit': '2026-12-30'},
                                       login='user', password='secret')
        self.assertNotIn('private server message', str(error.exception))
        params, method = client.loads(request.call_args.args[4])
        self.assertEqual(method, 'Bug.update')
        self.assertEqual(params[0]['cf_time_limit'], '2026-12-30')

    def test_deadline_requires_confirmation_from_upstream(self):
        from PyQt5.QtCore import QTimeZone

        self.assertEqual(bugzilla.deadline_value(None), bugzilla.deadline_value(''))
        date = '2026-12-30'
        response = {'changes': {'cf_time_limit': {'added': date}}}
        bugzilla.require_deadline_confirmation(date, response, {})
        bugzilla.require_deadline_confirmation(date, response, {'deadline': '2030-01-01'})
        bugzilla.require_deadline_confirmation(date, {}, {'cf_time_limit': date})
        bugzilla.require_deadline_confirmation(date, {}, {'cf_time_limit': client.DateTime('20261230T14:25:00')})
        moscow = QTimeZone(b'Europe/Moscow')
        utc = QTimeZone.utc()
        midnight = {'cf_time_limit': '2026-12-03T21:00:00Z'}
        bugzilla.require_deadline_confirmation('2026-12-04', {}, midnight, deadline_zone=moscow)
        bugzilla.require_deadline_confirmation('2026-12-03', {}, midnight, deadline_zone=utc)
        bugzilla.require_deadline_confirmation('2026-12-04', {}, {'cf_time_limit': '2026-12-04'}, deadline_zone=moscow)
        bugzilla.require_deadline_confirmation('', {}, {'cf_time_limit': '0000-00-00 00:00:00'})
        with self.assertRaisesRegex(bugzilla.BugzillaError, 'не подтвердила'):
            bugzilla.require_deadline_confirmation(date, {}, {})
        with self.assertRaisesRegex(bugzilla.BugzillaError, 'вернула другой срок'):
            bugzilla.require_deadline_confirmation(date, response, {'cf_time_limit': ''})

    @patch('kanban.bugzilla.xml_request')
    def test_details_request_the_custom_deadline_explicitly_if_missing(self, request):
        url = 'https://bugs.test'
        bug = {'id': 42, 'summary': 'Баг', 'deadline': '2027-01-01'}
        request.side_effect = [
            {'bugs': [bug]},
            {'bugs': [{'id': 12, 'cf_time_limit': '2026-12-01'}, {'id': 42, 'cf_time_limit': '2026-12-30'}]},
            {'bugs': [dict(bug, cf_time_limit='')]},
        ]
        self.assertEqual(bugzilla.read_bug_details(url, 42, login='user', password='sample'),
                         dict(bug, cf_time_limit='2026-12-30'))
        self.assertEqual(request.call_args.args[2], {'ids': ['42'], 'include_fields': ['id', 'cf_time_limit']})
        self.assertEqual(bugzilla.read_bug_details(url, 42, login='user', password='sample')['cf_time_limit'], '')
        self.assertEqual(request.call_count, 3)

    @patch('kanban.bugzilla.request')
    def test_custom_deadline_is_written_and_cleared_in_xml_rpc(self, request):
        request.return_value = client.dumps(({'bugs': [{'id': 42}]},), methodresponse=True).encode()
        for value in ('2026-12-30', ''):
            with self.subTest(value=value):
                bugzilla.update_bug_fields('https://bugs.test', 42, {'cf_time_limit': value},
                                           login='user', password='sample')
                (params,), method = client.loads(request.call_args.args[4])
                self.assertEqual(method, 'Bug.update')
                self.assertEqual(params['cf_time_limit'], value)
                self.assertNotIn('deadline', params)
        self.assertNotIn('cf_time_limit', bugzilla.card_fields({'id': 42, 'cf_time_limit': ''}))

    @patch('kanban.bugzilla.xml_request')
    def test_read_comments_targets_requested_bug(self, request):
        url = 'https://bugs.test'
        entries = [{'id': 12, 'count': 0, 'text': 'Описание'}, {'id': 13, 'count': 1, 'text': 'Обсуждение'}]
        request.return_value = {'bugs': {'42': {'comments': entries}}}
        self.assertEqual(bugzilla.read_bug_comments(url, '0042', login='user', password='sample'), entries)
        request.assert_called_once_with(bugzilla.parse_url(url), 'Bug.comments', {'ids': [42]}, 'user', 'sample', '42')

    @patch('kanban.bugzilla.request')
    def test_update_code_115_explains_combined_field_permissions(self, request):
        request.return_value = client.dumps(client.Fault(115, 'private detail')).encode()
        auth = {'login': 'user', 'password': 'secret'}
        fields = {'cf_time_limit': '2026-12-30', 'cf_cr_num': 'ТИ-42'}
        with self.assertRaisesRegex(bugzilla.BugzillaFieldPermissionError, 'одного из полей.*cf_time_limit.*115'):
            bugzilla.update_bug_fields('https://bugs.test', 42, fields, **auth)
        request.assert_called_once()
        with self.assertRaisesRegex(bugzilla.BugzillaFieldPermissionError, 'одно из выбранных полей.*115'):
            bugzilla.update_bug_fields('https://bugs.test', 42, {'assigned_to': 'anna@example.test'}, **auth)

    @patch('kanban.bugzilla.xml_request')
    def test_bug_edit_fields_are_scoped_and_choices_follow_bugzilla(self, request):
        url = 'https://bugs.example.test/bugzilla'
        auth = {'login': 'user', 'password': 'sample'}
        request.side_effect = [
            {'fields': [{'name': 'cf_event_1', 'value_field': 'product', 'values': [
                {'name': 'Проверить'},
                {'name': 'Передать', 'visibility_values': ['Другой проект']},
                {'name': 'Устарело', 'is_active': False},
            ]}]},
            {'users': [{'name': 'anna@example.test', 'real_name': 'Анна'}, {'name': 'outside@example.test'}]},
            {'bugs': [{'id': 42}]},
        ]
        self.assertEqual(bugzilla.bug_edit_choices(url, {'product': 'Проект'}, ['anna'], **auth),
                         (['Проверить'], {'anna@example.test': 'Анна · anna@example.test'}, []))
        fields = {'cf_event_1': 'Проверить', 'cf_time_limit': '2026-12-25',
                  'cf_cr_num': 'ТИ-23', 'assigned_to': 'anna@example.test'}
        bugzilla.update_bug_fields(url, 42, fields, **auth)
        request.assert_called_with(bugzilla.parse_url(url), 'Bug.update', dict(fields, ids=[42]),
                                   'user', 'sample', '42')
        with self.assertRaises(bugzilla.BugzillaError):
            bugzilla.update_bug_fields(url, 42, {'priority': 'P1'}, **auth)
        self.assertEqual(request.call_count, 3)

    @patch('kanban.bugzilla.xml_request')
    def test_batch_statuses_share_transitions_and_resolution_requirements(self, request):
        closed = {'name': 'Закрыто', 'is_open': False}
        request.return_value = {'fields': [
            {'name': 'bug_status', 'values': [
                {'name': 'Открыто', 'is_open': True, 'can_change_to': [
                    {'name': 'Закрыто', 'comment_required': True}, {'name': 'Назначено'}]},
                {'name': 'Проверено', 'is_open': True, 'can_change_to': [{'name': 'Закрыто'}]},
                {'name': 'Назначено', 'is_open': True}, closed,
            ]},
            {'name': 'resolution', 'values': [{'name': 'FIXED'}, {'name': 'DUPLICATE'}]},
        ]}
        options = bugzilla.common_bug_statuses('https://bugs.example.test',
                                               [{'status': 'Открыто'}, {'status': 'Проверено'}],
                                               login='user', password='sample')
        self.assertEqual(options, {'Закрыто': {'resolutions': ['FIXED'], 'comment_required': True}})

    @patch('kanban.bugzilla.xml_request')
    def test_batch_options_are_common_and_comment_is_sent_with_fields(self, request):
        url = 'https://bugs.example.test'
        auth = {'login': 'user', 'password': 'sample'}
        request.side_effect = [
            {'fields': [{'name': 'cf_event_1', 'value_field': 'product', 'values': [
                {'name': 'Кодирование'}, {'name': 'Действие проекта', 'visibility_values': ['А']},
            ]}]},
            {'users': [{'name': 'anna@example.test'}]},
            {'bugs': [{'id': 42}]},
        ]
        choices = bugzilla.bug_edit_choices(url, {'product': 'А'}, ['anna'], related=[{'product': 'Б'}], **auth)
        self.assertEqual(choices, (['Кодирование'], {'anna@example.test': 'anna@example.test'}, []))
        fields = {'cf_event_1': 'Кодирование', 'assigned_to': 'anna@example.test', 'status': 'Закрыто',
                  'resolution': 'FIXED', 'cf_time_limit': '2026-12-29'}
        bugzilla.update_bug_fields(url, 42, fields, comment='  Начинаем работу  ', **auth)
        request.assert_called_with(bugzilla.parse_url(url), 'Bug.update',
                                   dict(fields, ids=[42], comment={'body': 'Начинаем работу'}), 'user', 'sample', '42')

    @patch('kanban.bugzilla.xml_request', return_value={'id': 9})
    def test_comment_targets_only_the_requested_bug(self, request):
        url = 'https://bugs.example.test/bugzilla/'
        self.assertEqual(bugzilla.bug_page_url(url, '0042'), url + 'show_bug.cgi?id=42')
        self.assertEqual(bugzilla.add_bug_comment(url, '0042', '  Текст  ', login='user', password='sample'), 9)
        request.assert_called_once_with(bugzilla.parse_url(url), 'Bug.add_comment',
                                        {'id': 42, 'comment': 'Текст'}, 'user', 'sample', '42')
        with self.assertRaises(bugzilla.BugzillaError):
            bugzilla.add_bug_comment(url, '42', ' ', login='user', password='sample')
        request.assert_called_once()

    @patch('kanban.bugzilla.xml_request')
    def test_refresh_requests_only_saved_ids_and_filters_response(self, request):
        request.return_value = {'bugs': [
            {'id': 42, 'summary': 'Обновлённый заголовок', 'assigned_to': 'Anna@example.test'},
            {'id': 7, 'assigned_to': 'other@example.test'},
            {'id': 142, 'assigned_to': 'anna@example.test'},
            {'id': 8, 'assigned_to': 'anna@example.test', 'status': 'Закрыто'},
        ], 'faults': [{'id': '9', 'faultCode': 102}]}
        cards = bugzilla.refresh_board_bugs('https://bugs.example.test', ['42', '7', '8', '9'], ['anna'],
                                           login='user@example.test', password='sample')
        self.assertEqual(cards, {'42': {'id': 42, 'summary': 'Обновлённый заголовок',
                                        'cf_event_1': None, 'cf_cr_num': None, 'assigned_to': 'Anna@example.test'}})
        args = request.call_args.args
        self.assertEqual(args[1], 'Bug.get')
        self.assertEqual(args[2]['ids'], ['42', '7', '8', '9'])
        self.assertIn('status', args[2]['include_fields'])
        self.assertTrue(args[2]['permissive'])
        old_card = {'id': 9, 'summary': 'Доступен коллеге'}
        shared = bugzilla.refresh_board_bugs('https://bugs.example.test', ['42', '7', '9'], ['anna'],
                                            login='user@example.test', password='sample', keep_unavailable={'9': old_card})
        self.assertEqual(shared, dict(cards, **{'9': old_card}))

    def test_board_card_matches_employee_substring_and_keeps_only_selected_fields(self):
        raw = json.dumps({'bugs': [
            {'id': 41, 'assigned_to': 'anna@example.test'},
            {'id': 42, 'assigned_to': 'ANNA.IVANOVA@example.test', 'cf_event_1': ['A', 'B'],
             'cf_cr_num': 0, 'summary': 'Проверка', 'assigned_to_detail': {'real_name': 'Анна Иванова'}},
            {'id': 43, 'assigned_to': 'other@example.test'},
            {'id': 44, 'assigned_to': None},
            {'id': 45, 'assigned_to': 'anna@example.test', 'status': ' ЗАКРЫТО '},
        ]})
        self.assertEqual(bugzilla.board_card(raw, '42', [' anna.ivanova ']), {
            'id': 42, 'cf_event_1': ['A', 'B'], 'cf_cr_num': 0, 'summary': 'Проверка',
            'assigned_to': 'ANNA.IVANOVA@example.test', 'assigned_to_name': 'Анна Иванова',
        })
        for number in ('43', '44', '45', '142'):
            self.assertIsNone(bugzilla.board_card(raw, number, ['anna']))
        self.assertIsNone(bugzilla.board_card(raw, '42', []))
        login = bugzilla.bugzilla_login('WORK\\Anna.Ivanova', 'example.test')
        self.assertTrue(bugzilla.is_assigned_to({'assigned_to': 'anna.ivanova'}, login))
        self.assertTrue(bugzilla.is_assigned_to({'assigned_to': 'ANNA.IVANOVA@example.test'}, login))
        self.assertFalse(bugzilla.is_assigned_to({'assigned_to': 'anna.ivanova@other.test'}, login))
        self.assertFalse(bugzilla.is_assigned_to({'assigned_to': 'new.anna.ivanova@example.test'}, login))
        self.assertEqual(bugzilla.assignee_initials({'assigned_to': login}), 'AI')

    @patch('kanban.bugzilla.HTTPSConnection')
    def test_bulk_search_resolves_exact_products_and_versions_and_verifies_all_substrings(self, connect):
        from PyQt5.QtCore import QTimeZone

        response = connect.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.getheader.return_value = ''
        bug = {'id': 42, 'product': 'Система ПРОЕКТ', 'version': '2.0-218 И-01',
               'assigned_to': 'ANNA@example.test', 'summary': 'Подходящий', 'cf_event_1': 'Проверить',
               'cf_cr_num': 7, 'cf_time_limit': '2026-12-27T21:00:00Z'}
        replies = [
            {'ids': [1, 2]},
            {'products': [{'name': 'Система ПРОЕКТ', 'versions': [{'name': '2.0-218 И-01'}, {'name': '2.0-219'},
                                                                {'name': '2.0-218 И-02'}]},
                          {'name': 'Другая система', 'versions': [{'name': '2.0-218 И-01'}]}]},
            {'bugs': [bug, dict(bug, id=43, product='Другая система'), dict(bug, id=44, version='2.0-219'),
                      dict(bug, id=45, assigned_to=''),
                      dict(bug, id=47, status='закрыто', creation_time='2026-01-31T21:00:00Z')]},
            {'bugs': []},
            {'bugs': [dict(bug, id=46, version='2.0-218 И-02', assigned_to='bob@example.test',
                           cf_time_limit='2026-12-27T20:59:59Z')]},
            {'bugs': []},
        ]
        response.read.side_effect = [client.dumps((reply,), methodresponse=True, encoding='utf-8').encode()
                                     for reply in replies]
        summary = {}
        cards = bugzilla.search_board_bugs('https://bugs.example.test/bugzilla', 'Проект', '2.0-218', ['anna', 'BOB'],
                                          login='user@example.test', password='sample', summary=summary,
                                          deadline_zone=QTimeZone(b'Europe/Moscow'))
        self.assertEqual(set(cards), {'42', '46'})
        self.assertEqual(set(summary), {'42', '45', '46', '47'})
        self.assertIsNone(summary['45']['assignee'])
        self.assertEqual(summary['47']['status'], 'закрыто')
        self.assertEqual(summary['47']['created_at'], '2026-01-31T21:00:00Z')
        self.assertEqual(cards['42'], {'id': 42, 'summary': 'Подходящий', 'cf_event_1': 'Проверить', 'cf_cr_num': 7,
                                       'assigned_to': 'ANNA@example.test', 'cf_time_limit': '2026-12-28'})
        self.assertEqual(cards['46']['cf_time_limit'], '2026-12-27')
        calls = []
        for request in connect.return_value.request.call_args_list:
            self.assertEqual(request.args, ('POST', '/bugzilla/xmlrpc.cgi'))
            (params,), method = client.loads(request.kwargs['body'])
            calls.append((method, params))
        self.assertEqual([method for method, _ in calls],
                         ['Product.get_accessible_products', 'Product.get'] + ['Bug.search'] * 4)
        self.assertEqual(calls[1][1]['ids'], [1, 2])
        versions = []
        for _, params in calls[2:]:
            self.assertEqual(params['product'], 'Система ПРОЕКТ')
            self.assertEqual(params['limit'], bugzilla.BOARD_PAGE_SIZE)
            self.assertIn('cf_cr_num', params['include_fields'])
            self.assertIn('status', params['include_fields'])
            self.assertIn('creation_time', params['include_fields'])
            self.assertIn('assigned_to.real_name', params['include_fields'])
            self.assertIn('cf_time_limit', params['include_fields'])
            versions.append(params['version'])
        self.assertEqual(versions, ['2.0-218 И-01'] * 2 + ['2.0-218 И-02'] * 2)
        self.assertEqual([params['offset'] for _, params in calls[2:]], [0, 5, 0, 1])
        self.assertEqual(connect.return_value.connect.call_count, len(replies))
        self.assertEqual([call.args for call in connect.return_value.sock.settimeout.call_args_list],
                         [(60,)] * 2 + [(bugzilla.BOARD_PAGE_TIMEOUT,)] * 4)

    @patch('kanban.bugzilla.xml_request')
    def test_bulk_search_reads_short_server_pages_to_completion_and_detects_repeats(self, request):
        project, version = 'Проект', '2.0'
        rows = [{'id': i, 'product': project, 'version': version,
                 'assigned_to': 'anna@example.test' if i != 30 else 'outside@example.test',
                 'status': 'Закрыто' if i == 31 else 'Открыто', 'cf_cr_num': 'ТИ-5'}
                for i in range(1, 84)]
        offsets = []
        repeat = False

        def respond(_parts, method, params, *_args, **_kwargs):
            if method == 'Product.get_accessible_products':
                return {'ids': [1]}
            if method == 'Product.get':
                return {'products': [{'name': project, 'versions': [{'name': version}]}]}
            self.assertEqual(method, 'Bug.search')
            self.assertEqual(params['limit'], bugzilla.BOARD_PAGE_SIZE)
            offsets.append(params['offset'])
            start = 0 if repeat else params['offset']
            return {'bugs': rows[start:start + 17]}

        request.side_effect = respond
        args = ('https://bugs.example.test', project, version, ['anna'])
        auth = {'login': 'user', 'password': 'sample'}
        updates, summary, linked = [], {}, {'30': None, '31': None, '90': None}
        cards = bugzilla.search_board_bugs(*args, **auth, summary=summary, linked_details=linked,
                                           progress=lambda *pair: updates.append(pair))
        self.assertEqual(offsets, [0, 17, 34, 51, 68, 83])
        self.assertEqual(updates[-1], (83, 81))
        self.assertEqual(set(cards), {str(i) for i in range(1, 84)} - {'30', '31'})
        self.assertEqual(len(summary), 83)
        self.assertEqual(linked, {'30': rows[29], '31': rows[30], '90': None})
        repeat = True
        with self.assertRaisesRegex(bugzilla.BugzillaError, 'повторила страницу'):
            bugzilla.search_board_bugs(*args, **auth)

    @patch('kanban.bugzilla.xml_request')
    def test_board_search_retries_a_slow_page_at_the_same_offset_with_fewer_bugs(self, request):
        project, version = 'Проект', '2.0'
        rows = [{'id': i, 'product': project, 'version': version, 'assigned_to': 'anna@example.test'}
                for i in range(1, 49)]
        pages = []
        slow_offset = bugzilla.BOARD_PAGE_SIZE
        fail_retry = False

        def respond(_parts, method, params, *_args, response_timeout):
            if method == 'Product.get_accessible_products':
                return {'ids': [1]}
            if method == 'Product.get':
                return {'products': [{'name': project, 'versions': [{'name': version}]}]}
            offset, limit = params['offset'], params['limit']
            self.assertEqual(response_timeout, bugzilla.BOARD_PAGE_TIMEOUT)
            pages.append((offset, limit))
            if offset == slow_offset and (limit == bugzilla.BOARD_PAGE_SIZE or fail_retry):
                raise bugzilla.BugzillaTimeout(response_timeout, method, 'ожидание ответа')
            return {'bugs': rows[offset:offset + limit]}

        request.side_effect = respond
        cards = bugzilla.search_board_bugs('https://bugs.example.test', project, version, ['anna'],
                                           login='user', password='sample')
        self.assertEqual(pages, [(0, 25), (25, 25), (25, 10), (35, 10), (45, 10), (48, 10)])
        self.assertEqual(list(cards), [str(i) for i in range(1, 49)])
        fail_retry = True
        pages.clear()
        with self.assertRaises(bugzilla.BugzillaTimeout):
            bugzilla.search_board_bugs('https://bugs.example.test', project, version, ['anna'],
                                       login='user', password='sample')
        self.assertEqual(pages, [(0, 25), (25, 25), (25, 10)])

    @patch('kanban.bugzilla.HTTPSConnection')
    def test_bulk_timeout_reports_request_and_phase(self, connect):
        connection = connect.return_value
        args = ('https://bugs.example.test', 'Проект', 'Версия', ['anna'])
        credentials = {'login': 'user@example.test', 'password': 'sample'}
        connection.connect.side_effect = SocketTimeout('timed out')
        with self.assertRaisesRegex(bugzilla.BugzillaError, r'10 с.*Product\.get_accessible_products.*подключение'):
            bugzilla.search_board_bugs(*args, **credentials)
        connection.sock.settimeout.assert_not_called()

        connection.connect.side_effect = None
        connection.getresponse.side_effect = SocketTimeout('timed out')
        with self.assertRaisesRegex(bugzilla.BugzillaError, r'60 с.*Product\.get_accessible_products.*ожидание ответа'):
            bugzilla.search_board_bugs(*args, **credentials)
        connection.sock.settimeout.assert_called_once_with(60)

    @patch('kanban.bugzilla.HTTPSConnection')
    def test_read_bug_requests_specific_id_and_preserves_raw_json(self, connect):
        response = connect.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        raw = '{ "bugs": [{"id": 42, "summary": "Тест", "custom": [1, 2]}] }\n'
        response.read.return_value = raw.encode('utf-8')

        self.assertEqual(bugzilla.read_bug('https://bugs.example.test:8443/bugzilla/', ' 0042 '), raw)
        connect.assert_called_once_with('bugs.example.test', 8443, timeout=10)
        connect.return_value.request.assert_called_once_with('GET', '/bugzilla/rest/bug/42',
                                                            body=None, headers={'Accept': 'application/json'})
        connect.return_value.close.assert_called_once_with()

    @patch('kanban.bugzilla.HTTPSConnection')
    def test_authenticated_read_uses_xmlrpc_and_preserves_bug_fields(self, connect):
        response = connect.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.getheader.return_value = 'gzip'
        payload = {'bugs': [{'id': 42, 'summary': 'Тест\x1b', 'created': datetime(2026, 1, 2, 3, 4),
                             'custom': [1, 2], 'binary': b'abc'}]}
        raw = client.dumps((payload,), methodresponse=True, encoding='utf-8').encode('utf-8')
        response.read.side_effect = BytesIO(compress(raw)).read
        url = 'https://bugs.example.test/bugzilla/'
        result = bugzilla.read_bug(url, 42, login='user@example.test', password='sample&password')
        self.assertEqual(json.loads(result), {'bugs': [{'id': 42, 'summary': 'Тест', 'created': '2026-01-02T03:04:00',
                                                       'custom': [1, 2], 'binary': 'YWJj'}]})

        request = connect.return_value.request.call_args
        self.assertEqual(request.args, ('POST', '/bugzilla/xmlrpc.cgi'))
        self.assertEqual(request.kwargs['headers']['Content-Type'], 'text/xml')
        self.assertEqual(client.loads(request.kwargs['body']),
                         (({'ids': ['42'], 'login': 'user@example.test', 'password': 'sample&password'},), 'Bug.get'))

        response.getheader.return_value = ''
        response.read.side_effect = None
        response.read.return_value = client.dumps(client.Fault(300, 'server error detail')).encode('utf-8')
        with self.assertRaisesRegex(bugzilla.BugzillaError, 'не приняла логин или пароль') as error:
            bugzilla.read_bug(url, 42, login='user@example.test', password='sample&password')
        self.assertNotIn('server error detail', str(error.exception))
        response.read.return_value = b'<html>Login</html>'
        with self.assertRaisesRegex(bugzilla.BugzillaError, 'некорректный ответ XML-RPC'):
            bugzilla.read_bug(url, 42, login='user@example.test', password='sample&password')

    @patch('kanban.bugzilla.HTTPConnection')
    def test_read_bug_reports_http_and_data_errors(self, connect):
        response = MagicMock()
        connect.return_value.getresponse.return_value.__enter__.return_value = response
        for status, body, message in [
            (403, b'', 'авторизацию'), (404, b'', 'не найден'), (302, b'', 'HTTP 302'),
            (200, b'<html>Login</html>', 'некорректный JSON'), (200, b'{"bugs": []}', 'не вернула данные'),
        ]:
            with self.subTest(status=status, body=body):
                response.status, response.read.return_value = status, body
                with self.assertRaisesRegex(bugzilla.BugzillaError, message):
                    bugzilla.read_bug('http://bugs.example.test', 42)
        with self.assertRaisesRegex(bugzilla.BugzillaError, 'числовой ID'):
            bugzilla.read_bug('http://bugs.example.test', '42?x=1')
        with self.assertRaisesRegex(bugzilla.BugzillaError, 'Администратор'):
            bugzilla.read_bug('', 42)
