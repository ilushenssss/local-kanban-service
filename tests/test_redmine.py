import unittest
from datetime import date
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call

from kanban.installation import kris_assignees_for, load_kris_assignee_project, load_kris_status_keywords, load_redmine_project_id
from kanban import redmine
from kanban.redmine import (APPROVAL_COLORS, department_approvals, issue_references, kris_coding_count, kris_coding_deadline, kris_coding_lines,
                            kris_progress_text, read_basis_statuses, read_identification_card, read_identification_cards, read_issue,
                            iter_sppi_issues, read_kris_progress, status_key)


class RedmineTest(unittest.TestCase):
    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_append_ti_bugs_keeps_existing_references_and_is_safe_to_repeat(self):
        for value, expected in (('https://bugs.test/show_bug.cgi?id=7\n19',
                                 'https://bugs.test/show_bug.cgi?id=7\n19, 42'),
                                (['7', '19'], ['7', '19', '42'])):
            with self.subTest(value=value):
                client = Mock()
                field = {'id': 5, 'name': '№ bz', 'value': value}
                client.issue.get.return_value.raw.return_value = {'custom_fields': [field]}

                def save(issue_id, *, custom_fields):
                    field['value'] = custom_fields[0]['value']
                    return True

                client.issue.update.side_effect = save
                self.assertIn('42', redmine.append_ti_bugs(client, 101, ('7', '42', '42')))
                client.issue.update.assert_called_once_with(101, custom_fields=[{'id': 5, 'value': expected}])
                redmine.append_ti_bugs(client, 101, ('42',))
                self.assertEqual(client.issue.update.call_count, 1)

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_append_ti_bugs_detects_when_redmine_ignores_the_update(self):
        client = Mock()
        client.issue.get.return_value.raw.return_value = {'custom_fields': [{'id': 5, 'name': '№ bz', 'value': '7'}]}
        with self.assertRaisesRegex(redmine.RedmineError, 'не подтвердил полный список'):
            redmine.append_ti_bugs(client, 101, ('42',))

    def test_save_kris_assignees_merges_unrelated_projects_and_rejects_stale_edits(self):
        from kanban.installation import save_kris_assignee_project

        with TemporaryDirectory() as folder:
            base = Path(folder)
            self.assertIsNone(load_kris_assignee_project(base, 'Разработка', allow_missing=True))
            before = {'КС РСО': ['a', 'b', 'c', 'd']}
            save_kris_assignee_project(base, 'Разработка', None, before)
            other = {'СОК': 'Иван (#78)'}
            save_kris_assignee_project(base, 'Другой проект', None, other)
            revised = {'КС РСО': ['Анна (#49)', 'b', 'c', 'd']}
            save_kris_assignee_project(base, 'Разработка', before, revised)
            self.assertEqual(load_kris_assignee_project(base, 'Разработка'), revised)
            self.assertEqual(load_kris_assignee_project(base, 'Другой проект'), other)
            with self.assertRaisesRegex(ValueError, 'изменились'):
                save_kris_assignee_project(base, 'Разработка', before, {})
            path = base / 'kris_assignees.json'
            path.write_text('{broken', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'формат'):
                save_kris_assignee_project(base, 'Разработка', None, {})
            self.assertEqual(path.read_text(encoding='utf-8'), '{broken')

    def test_kris_assignees_use_project_and_full_fpo_and_validate_the_list(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            path = base / 'kris_assignees.json'
            with self.assertRaisesRegex(ValueError, 'рядом с main.pyw'):
                load_kris_assignee_project(base, 'Разработка')
            path.write_text('''{"Разработка": {
                "кс рсо": ["a", "b", "c", "d"],
                "ФПО КС РСО РЕЗ": ["e", "f", "g", "h"],
                "КС ТЕСТ": ["i"],
                "бд  пив": "database",
                "СОК": ["invalid"]
            }, "Внедрение": {"КС РСО": ["w", "x", "y", "z"]}}''', encoding='utf-8-sig')
            development = load_kris_assignee_project(base, 'Разработка')
            delivery = load_kris_assignee_project(base, 'Внедрение')
            self.assertEqual(kris_assignees_for(development, 'Разработка', 'КС РСО', 'Приложение'), ('a', 'b', 'c', 'd'))
            self.assertEqual(kris_assignees_for(development, 'Разработка', 'кс  рсо рез', 'Приложение'), ('e', 'f', 'g', 'h'))
            self.assertEqual(kris_assignees_for(delivery, 'Внедрение', 'КС РСО', 'Приложение'), ('w', 'x', 'y', 'z'))
            self.assertEqual(kris_assignees_for(development, 'Разработка', '', 'БД ПИВ'), ('database', 'database'))
            separate = {'БД ПИВ': ['developer', 'reviewer']}
            self.assertEqual(kris_assignees_for(separate, 'Разработка', '', 'БД ПИВ'), ('developer', 'reviewer'))
            with self.assertRaisesRegex(ValueError, 'двух имён или логинов'):
                kris_assignees_for({'БД ПИВ': ['developer']}, 'Разработка', '', 'БД ПИВ')
            with self.assertRaisesRegex(ValueError, 'исполнители не настроены'):
                kris_assignees_for(delivery, 'Внедрение', 'КС РСО РЕЗ', 'Приложение')
            with self.assertRaisesRegex(ValueError, 'четырёх имён или логинов'):
                kris_assignees_for(development, 'Разработка', 'КС ТЕСТ', 'Приложение')
            with self.assertRaisesRegex(ValueError, 'одно имя или логин строкой'):
                kris_assignees_for(development, 'Разработка', '', 'СОК')

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_uot_follows_relations_to_unnumbered_steps_and_keeps_revisions_separate(self):
        client = Mock()
        client.user.get.return_value.raw.return_value = {'firstname': 'Анна', 'lastname': 'Соколова'}

        def relation(first, second):
            return {'issue_id': first, 'issue_to_id': second}

        subjects = {1: 'Разработать проект ТИ-0028р4', 2: 'Скорректировать по замечаниям',
                    3: 'Согласовать', 4: 'Согласовать ТИ-0028р5', 5: 'Общая задача для двух редакций',
                    6: 'Т-5 система. Согласовать с … ТИ(Т-5)-0056р9 по …', 7: 'Скорректировать',
                    8: 'Разработать ТИ(Т-6)-0056р9'}
        rows = {issue_id: {'id': issue_id, 'project': {'id': 42}, 'subject': title, 'assigned_to': {'id': 8}}
                for issue_id, title in subjects.items()}
        rows[1]['relations'] = [relation(1, 2), relation(1, 5), relation(1, 99)]
        rows[2]['relations'] = [relation(2, 1), relation(3, 2)]
        rows[4]['relations'] = [relation(5, 4)]
        rows[5]['relations'] = []
        rows[6]['relations'] = [relation(6, 7)]
        rows[7]['relations'] = [relation(7, 6)]
        rows[8]['relations'] = []
        client.issue.filter.return_value = [SimpleNamespace(raw=lambda row=row: row) for row in rows.values()]
        client.issue.get.return_value.raw.return_value = {'relations': [relation(3, 2)]}

        tasks = {task['id']: task.get('ti_keys', []) for task in redmine.read_uot_issues(client, 42)}
        self.assertEqual(tasks, {1: [(28, 4)], 2: [(28, 4)], 3: [(28, 4)], 4: [(28, 5)], 5: [],
                                 6: [(56, 9, 'т-5')], 7: [(56, 9, 'т-5')], 8: [(56, 9, 'т-6')]})
        client.issue.get.assert_called_once_with(3, include='relations')

    def test_ti_bug_deadline_colors_follow_the_board_column(self):
        today = date(2026, 12, 3)
        draft = 'ТИ согласовано со смежными отделами'
        for column in (draft, 'ТИ согласовано с РП', 'Согласовано с РП', 'ТИ открыто'):
            with self.subTest(column=column):
                final = column != draft
                self.assertEqual(redmine.ti_bug_deadline_tone('2026-12-04', column, today), 'green')
                self.assertEqual(redmine.ti_bug_deadline_tone('2026-12-03', column, today),
                                 'neutral' if final else 'yellow')
                self.assertEqual(redmine.ti_bug_deadline_tone('2026-12-02', column, today),
                                 'neutral' if final else 'red')
                self.assertEqual(redmine.ti_bug_deadline_tone('', column, today), 'neutral')

    def test_ti_project_manager_approval_prefers_the_matching_board_column(self):
        manager = 'ТИ согласовано с РП'
        adjacent = 'ТИ согласовано со смежными отделами'
        mapping = {status_key(manager): adjacent, 'готово': 'ТИ открыто'}
        columns = [adjacent, manager, 'ТИ открыто']
        for status in (manager, 'Согласовано с РП', 'ТИ согласовано с Р. П.', 'Согласовано руководителем проекта'):
            with self.subTest(status=status):
                self.assertEqual(redmine.ti_column_name(status, mapping, columns), manager)
        self.assertEqual(redmine.ti_column_name(adjacent, mapping, columns), adjacent)
        self.assertEqual(redmine.ti_column_name('Готово', mapping, columns), 'ТИ открыто')
        self.assertEqual(redmine.ti_column_name(manager, mapping, [adjacent]), adjacent)

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_ti_status_uses_the_board_mapping_and_verifies_redmine(self):
        client = Mock()
        initial = {'id': 1, 'name': 'Проект ТИ'}
        target = {'id': 2, 'name': 'Утверждено'}
        issue = {'status': initial, 'allowed_statuses': [initial]}
        client.issue.get.return_value.raw.return_value = issue
        mapping = {'утверждено': 'ТИ открыто'}

        with self.assertRaisesRegex(redmine.RedmineError, 'не разрешает'):
            redmine.change_ti_status(client, 42, 'Проект ТИ', 'ТИ открыто', mapping)
        client.issue.update.assert_not_called()
        issue.pop('allowed_statuses')
        client.issue_status.all.return_value = [SimpleNamespace(raw=lambda: target)]
        with self.assertRaisesRegex(redmine.RedmineError, 'не подтвердил выбранный статус'):
            redmine.change_ti_status(client, 42, 'Проект ТИ', 'ТИ открыто', mapping)
        client.issue.update.assert_called_once_with(42, status_id=2)
        client.issue.get.assert_called_with(42)

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_sppi_sends_release_ids_and_preserves_revision_selection(self):
        client = Mock()
        field = {'id': 78, 'name': 'Приоритет реализации'}
        client.project.get.return_value.raw.return_value = {'issue_custom_fields': [field]}
        client.version.filter.return_value = [SimpleNamespace(id=number, name=name) for number, name in (
            (1342, '2.0-218 И-01'), (1344, '2.0-218 И-02'), (1420, '2.0-219 И-01'),
        )]
        client.user.get.return_value.raw.return_value = {'login': 'employee'}

        def make_issue(issue_id, version, *, parent=None, children=(), status='Проект ТИ'):
            fields = [dict(field, value=version), {'name': 'Ответственный за выпуск ТИ', 'value': 42}]
            row = {'id': issue_id, 'project': {'id': 88}, 'custom_fields': fields, 'status': {'name': status},
                   'children': [{'id': child} for child in children]}
            if parent:
                row['parent'] = {'id': parent}
            return SimpleNamespace(id=issue_id, raw=lambda: row)

        issues = {item.id: item for item in (
            make_issue(1, 1342, children=[2]), make_issue(2, [], parent=1),
            make_issue(3, 1420, children=[4]), make_issue(4, [1344], parent=3),
            make_issue(5, 1420), make_issue(6, 1344, status='ТИ закрыто'),
        )}
        client.issue.filter.return_value = [issues[1], issues[4], issues[6]]
        client.issue.get.side_effect = lambda number, **kwargs: issues[number]
        summary, warnings = {}, []
        rows = list(iter_sppi_issues(client, 88, '2.0-218', ['employee'], summary=summary,
                                    on_fallback=warnings.append))
        self.assertEqual([(number, parent) for number, _, parent in rows],
                         [(1, None), (2, 'Проект ТИ'), (4, None)])
        self.assertEqual(set(summary), {'1', '2', '4', '6'})
        self.assertFalse(warnings)
        client.issue.filter.assert_called_once_with(project_id=88, status_id='*', subproject_id='!*', cf_78='1342|1344')
        self.assertCountEqual([request.args[0] for request in client.issue.get.call_args_list], (1, 2, 3, 4, 6))
        client.version.get.assert_not_called()

        client.issue.filter.reset_mock()
        client.issue.filter.side_effect = [[issues[5]], [issues[1], issues[3], issues[5], issues[6]]]
        fallback = list(iter_sppi_issues(client, 88, '2.0-218', ['employee'], on_fallback=warnings.append))
        self.assertEqual([number for number, _, _ in fallback], [1, 2, 4])
        self.assertIn('Redmine не применил фильтр', warnings[0])
        self.assertEqual(client.issue.filter.call_args_list, [
            call(project_id=88, status_id='*', subproject_id='!*', cf_78='1342|1344'),
            call(project_id=88, status_id='*', parent_id='!*'),
        ])

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_sppi_keeps_filtered_revisions_and_queries_the_project_of_a_linked_parent(self):
        client = Mock()
        field = {'id': 78, 'name': 'Приоритет реализации'}
        client.project.get.return_value.raw.return_value = {'issue_custom_fields': [field]}
        client.version.filter.return_value = [SimpleNamespace(id=1342, name='2.0-218')]
        client.user.get.return_value.raw.return_value = {'firstname': 'Анна', 'lastname': 'Иванова'}
        issues = {
            1: {'project': {'id': 88}, 'status': {'name': 'Проект ТИ'}, 'children': []},
            2: {'project': {'id': 88}, 'parent': {'id': 1}, 'status': {'name': 'Новая'},
                'custom_fields': [dict(field, value=1342), {'name': 'Ответственный за выпуск ТИ', 'value': '42'}]},
            3: {'project': {'id': 99}, 'status': {'name': 'Проект ТИ'}},
            4: {'project': {'id': 99}, 'parent': {'id': 3}, 'status': {'name': 'Новая'}},
        }
        resources = {number: SimpleNamespace(id=number, raw=lambda data=data: data) for number, data in issues.items()}
        client.issue.get.side_effect = lambda number, **_: resources[number]
        client.issue.filter.side_effect = [[resources[2]], [resources[4]]]
        rows = list(iter_sppi_issues(client, 88, '2.0-218', ['Анна Иванова'], linked_ids=(3,)))
        self.assertEqual([(number, status) for number, _, status in rows], [(2, None), (3, None), (4, 'Проект ТИ')])
        self.assertEqual(client.issue.filter.call_args_list, [
            call(project_id=88, status_id='*', subproject_id='!*', cf_78='1342'),
            call(project_id=99, parent_id=3, status_id='*', subproject_id='!*'),
        ])

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_summary_receives_closed_and_unassigned_ti_for_the_release(self):
        client = Mock()
        client.version.get.return_value.name = '2.0-218 И-01'
        fields = [{'name': 'Приоритет реализации', 'value': '42'}]
        closed = {'id': 1, 'project': {'id': 88}, 'status': {'name': 'ТИ закрыто'},
                  'created_on': '2026-11-01T21:00:00Z', 'assigned_to': {'id': 7, 'name': 'Анна'},
                  'custom_fields': fields, 'children': [{'id': 2}]}
        child = {'id': 2, 'project': {'id': 88}, 'status': {'name': 'ТИ открыто'}}
        other = {'id': 3, 'project': {'id': 99}, 'custom_fields': fields}
        resources = {data['id']: SimpleNamespace(id=data['id'], raw=lambda data=data: data)
                     for data in (closed, child, other)}
        client.issue.filter.return_value = [resources[1], resources[3]]
        client.issue.get.side_effect = lambda issue_id, **_kwargs: resources[issue_id]
        summary = {}
        self.assertFalse(list(iter_sppi_issues(client, 88, '2.0-218', ['Анна'], summary=summary)))
        self.assertEqual(set(summary), {'1', '2'})
        self.assertEqual(summary['1']['created_at'], closed['created_on'])
        self.assertEqual(summary['1']['assignee'], 'Анна')
        self.assertIsNone(summary['2']['assignee'])

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_ti_responsible_uses_initials_from_immediate_parent(self):
        client = Mock()
        fields = {'subject': 'Тема', 'status': {'name': 'Проект ТИ'}}
        responsible = 'Ответственный за выпуск ТИ'
        client.issue.get.return_value.raw.return_value = dict(
            fields, custom_fields=[{'name': responsible, 'value': ['42']}])
        client.user.get.return_value.raw.return_value = {'firstname': 'Иван', 'lastname': 'Петров', 'login': 'ipetrov'}
        child = dict(fields, parent={'id': 9}, custom_fields=[{'name': responsible, 'value': '43'}])
        cache = {}
        expected = [{'name': 'Иван Петров', 'initials': 'ИП', 'login': 'ipetrov'}]
        self.assertEqual(read_issue(client, 10, data=child, responsible_cache=cache)['issue_references']['ti_responsible'],
                         expected)
        self.assertEqual(read_issue(client, 11, data=child, responsible_cache=cache)['issue_references']['ti_responsible'],
                         expected)
        client.issue.get.assert_called_once_with(9)
        client.user.get.assert_called_once_with(42)
        self.assertEqual(read_issue(client, 9)['issue_references']['ti_responsible'], expected)

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_ti_registration_uses_parent_registration_and_child_edition(self):
        client = Mock()
        common = {'subject': 'Согласовать изменение', 'status': {'name': 'Проект ТИ'},
                  'tracker': {'name': 'Редакция к ТИ'}}
        parent = dict(common, custom_fields=[{'name': 'Рег. номер', 'value': 'ТИ-1228'}])
        revision = dict(common, parent={'id': 42}, custom_fields=[
            {'name': 'Рег. номер', 'value': 'ТИ-9999'}, {'id': 200, 'name': 'Номер редакции', 'value': '4'},
            {'id': 172, 'name': 'Старое поле редакции', 'value': '2'}])
        client.issue.get.return_value.raw.return_value = parent
        cache = {}
        self.assertEqual(read_issue(client, 43, data=revision, responsible_cache=cache)['issue_references']['ti_number'],
                         'ТИ-1228р4')
        older_revision = dict(revision, custom_fields=[{'id': 172, 'value': ['10']}])
        self.assertEqual(read_issue(client, 44, data=older_revision, responsible_cache=cache)['issue_references']['ti_number'],
                         'ТИ-1228р10')
        client.issue.get.assert_called_once_with(42)
        self.assertEqual(read_issue(client, 42, data=parent)['issue_references']['ti_number'], 'ТИ-1228')
        self.assertEqual(redmine.ti_registration_label({'рег. номер': 'ТИ(Т-5)-0056'}, '9'), 'ТИ(Т-5)-0056р9')

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_sppi_filters_resolved_users_and_versions_and_reads_nested_subtasks(self):
        client = Mock()

        def candidate(issue_id, responsible, version, status='Проект ТИ'):
            issue = Mock()
            issue.id = issue_id
            issue.raw.return_value = {'subject': 'Задача {}'.format(issue_id), 'status': {'name': status}, 'custom_fields': [
                {'name': 'Ответственный за выпуск ТИ', 'value': responsible},
                {'name': 'Приоритет реализации', 'value': version},
            ]}
            return issue

        client.issue.filter.return_value = [
            candidate(1, ['42'], ['1342']), candidate(2, '43', ['1342']),
            candidate(3, '42', ['1343']), candidate(4, '42', '1342'),
            candidate(5, '99', '9999', 'ТИ закрыто'),
            candidate(6, None, None),
        ]
        root_details = {task.id: task.raw.return_value for task in client.issue.filter.return_value}
        revision = candidate(7, '42', '1342')
        revision_data = dict(revision.raw.return_value, parent={'id': 1}, tracker={'name': 'Редакция к ТИ'})
        root_details[1]['children'] = [
            {'id': 7, 'tracker': {'name': 'Редакция к ТИ'}},
            {'id': 8, 'tracker': {'name': 'Разработка'}},
        ]
        root_details[7] = revision_data
        root_details[8] = dict(candidate(8, None, None).raw.return_value, parent={'id': 1},
                               tracker={'name': 'Разработка'}, children=[{'id': 9}])
        root_details[9] = dict(candidate(9, None, None).raw.return_value, parent={'id': 8})
        revision.raw.return_value = revision_data
        client.issue.filter.return_value.append(revision)
        client.issue.get.side_effect = lambda issue_id, **params: Mock(**{'raw.return_value': root_details[issue_id]})
        client.version.get.side_effect = lambda version: SimpleNamespace(
            name={1342: '2.0-218 И-01', 1343: '2.0-219 И-01'}[version])
        client.user.get.side_effect = lambda user_id: Mock(**{'raw.return_value': {
            'firstname': 'Анна', 'lastname': 'Иванова' if user_id == 42 else 'Смирнова'}})
        progress = []
        accepted = iter_sppi_issues(client, 88, '2.0-218', ['Иванова Анна'], on_issue=progress.append)
        self.assertEqual([(issue_id, parent_status) for issue_id, _, parent_status in accepted],
                         [(1, None), (7, 'Проект ТИ'), (8, 'Проект ТИ'), (9, 'Проект ТИ'), (4, None)])
        self.assertEqual(progress, [
            '#1 · Ответственный: Анна Иванова · Версия: 2.0-218 И-01',
            '#7 · Ответственный: Анна Иванова · Версия: 2.0-218 И-01',
            '#8 · Ответственный: — · Версия: —',
            '#9 · Ответственный: — · Версия: —',
            '#2 · Ответственный: Анна Смирнова · Версия: 2.0-218 И-01',
            '#3 · Ответственный: Анна Иванова · Версия: 2.0-219 И-01',
            '#4 · Ответственный: Анна Иванова · Версия: 2.0-218 И-01',
            '#6 · Ответственный: — · Версия: —',
        ])
        self.assertEqual(client.issue.filter.call_args_list, [
            call(project_id=88, status_id='*', limit=10),
            call(project_id=88, status_id='*', parent_id='!*'),
            call(project_id=88, parent_id=4, status_id='*', subproject_id='!*'),
        ])
        self.assertEqual(client.user.get.call_args_list, [call(42), call(43)])
        self.assertEqual(client.version.get.call_args_list, [call(1342), call(1343)])
        self.assertIn(call(8, include='children'), client.issue.get.call_args_list)
        self.assertIn(call(9, include='children'), client.issue.get.call_args_list)
        client.issue.get.reset_mock()

        issues = {
            1: {'subject': 'Задача', 'status': {'name': 'Проект ТИ'},
                'custom_fields': [{'name': 'Основание для открытия ТИ', 'value': 'СП-123'}],
                'children': [{'id': 2, 'subject': 'Подзадача'}]},
            2: {'status': {'name': 'В работе'},
                'children': [{'id': 3, 'subject': 'Вложенная', 'status': {'name': 'Готово'}}]},
            4: {'status': {'name': 'ТИ закрыто'}, 'children': [{'id': 99}]},
        }
        client.issue.get.side_effect = lambda issue_id, **params: Mock(**{'raw.return_value': issues[issue_id]})
        self.assertEqual(read_issue(client, 1)['issue_references'], {
            'basis': ['СП-123'], 'children': [
                {'id': 2, 'title': 'Подзадача', 'status': 'В работе'},
                {'id': 3, 'title': 'Вложенная', 'status': 'Готово'},
            ],
        })
        self.assertIsNone(read_issue(client, 4, skip_closed=True))
        self.assertEqual(client.issue.get.call_args_list,
                         [call(1, include='children'), call(2, include='children'), call(4, include='children')])

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_identification_keeps_all_values_except_not_required(self):
        from redminelib.exceptions import ResourceNotFoundError

        client = Mock()
        versions = {1342: SimpleNamespace(name='2.0-218 И-01'), 1343: SimpleNamespace(name='2.0-219')}

        def get_version(version_id):
            if version_id not in versions:
                raise ResourceNotFoundError()
            return versions[version_id]

        client.version.get.side_effect = get_version
        for_filter = []
        for suffix, field, approval, status in (
            ('01', 'ТИ согласовано с отд.ЦЗ', 'Да', 'ТИ утверждено'),
            ('02', 'ТИ согласовано с отд. ЦЗ', 'Нет', 'В работе'),
            ('03', 'ТИ согласовано с отд.ЦЗ', 'На согласовании', 'В работе'),
            ('04', 'ТИ согласовано с отд.ЦЗ', ' Не требуется ', 'ТИ утверждено'),
            ('05', 'Другое поле', 'Да', 'ТИ утверждено'),
        ):
            data = {'id': int(suffix), 'subject': 'Проверка ' + suffix, 'status': {'name': status}, 'custom_fields': [
                {'name': field, 'value': approval},
                {'name': 'Регистрационный номер_ЛПИВ', 'value': 'ТИ(200)-1234-' + suffix + ' описание'},
                {'name': 'Приоритет реализации_ЛПИВ',
                 'value': ['1342'] if suffix == '01' else '1343' if suffix == '02' else ['1342', '9999']},
            ]}
            for_filter.append(Mock(**{'raw.return_value': data}))
        for_filter.append(Mock(**{'raw.return_value': {'id': 99, 'subject': 'Задача без номера', 'custom_fields': [
            {'name': 'ТИ согласовано с отд.ЦЗ', 'value': 'Да'},
        ]}}))
        client.issue.filter.return_value = for_filter
        cards = read_identification_cards(client, 88)
        self.assertEqual(cards, [
            {'issue_id': 1, 'number': 'ТИ(200)-1234-01', 'subject': 'Проверка 01', 'approval': 'Да',
             'status': 'ТИ утверждено', 'versions': ['2.0-218 И-01']},
            {'issue_id': 2, 'number': 'ТИ(200)-1234-02', 'subject': 'Проверка 02', 'approval': 'Нет',
             'status': 'В работе', 'versions': ['2.0-219']},
            {'issue_id': 3, 'number': 'ТИ(200)-1234-03', 'subject': 'Проверка 03', 'approval': 'На согласовании',
             'status': 'В работе', 'versions': ['2.0-218 И-01']},
        ])
        client.issue.filter.assert_called_once_with(project_id=88, status_id='*')
        self.assertEqual(client.version.get.call_args_list, [call(1342), call(1343), call(9999)])
        client.issue.get.return_value = for_filter[0]
        self.assertEqual(read_identification_card(client, 88, cards[0]), cards[0])
        client.issue.get.assert_called_once_with(1)
        self.assertEqual(client.issue.filter.call_count, 1)
        legacy = {key: value for key, value in cards[0].items() if key != 'issue_id'}
        self.assertEqual(read_identification_card(client, 88, legacy), cards[0])
        self.assertEqual(client.issue.get.call_args_list, [call(1), call(1)])

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_basis_lookup_uses_fixed_number_and_registration_field(self):
        approved, red, missing = 'ТИ(200)-0123-04', 'ТИ(200)-0123-05', 'ТИ(200)-0123-06'
        raw = [{'name': 'Основание для открытия ТИ', 'value': approved + 'доп. текст, СП-220\n' + red}]
        self.assertEqual(issue_references(raw)['basis'], [approved, 'СП-220', red])

        def issue(field_name, value, status):
            return Mock(**{'raw.return_value': {'custom_fields': [{'name': field_name, 'value': value}],
                                                'status': {'name': status}}})

        client = Mock()
        client.issue.filter.return_value = [
            issue('Другое поле', missing, 'ТИ утверждено'),
            issue('Регистрационный номер_ЛПИВ', 'Номер ' + approved, 'ТИ утверждено'),
            issue('Регистрационный номер_ЛПИВ', [red], 'В работе'),
        ]
        self.assertEqual(read_basis_statuses(client, 88, {approved, red, missing}),
                         {approved: 'ТИ утверждено', red: 'В работе', missing: None})
        client.issue.filter.assert_called_once_with(project_id=88, status_id='*')

    def test_kris_project_id_uses_exact_project_name(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            path = base / 'all_project.json'
            with self.assertRaisesRegex(ValueError, 'all_project.json'):
                load_redmine_project_id(base, 'Разработка')
            path.write_text('{"Разработка": 49, "Внедрение": 73, "Некорректный": true}', encoding='utf-8-sig')
            self.assertEqual(load_redmine_project_id(base, 'Разработка'), 49)
            self.assertEqual(load_redmine_project_id(base, 'Внедрение'), 73)
            with self.assertRaisesRegex(ValueError, 'нет проекта'):
                load_redmine_project_id(base, 'разработка')
            with self.assertRaisesRegex(ValueError, 'числовой ID'):
                load_redmine_project_id(base, 'Некорректный')

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_kris_progress_reads_exact_ti_links_and_direct_children(self):
        def resource(data):
            issue = Mock()
            issue.id = data['id']
            issue.raw.return_value = data
            return issue

        def kris(issue_id, location):
            return resource({'id': issue_id, 'custom_fields': [{'name': 'Расположение ТИ', 'value': location}]})

        client = Mock()
        client.issue.filter.return_value = [kris(71, '#142'), kris(72, 'https://example.test/issues/42'),
                                            kris(73, 'ТИ #43'), kris(74, '44')]
        issues = {
            72: resource({'id': 72, 'subject': '  ТИ-1157 · КРИС  ', 'children': [
                {'id': 101, 'subject': 'ТИ-1157 · КРИС — Схема', 'status': {'name': 'Выполнено (проверено)'},
                 'assigned_to': {'id': 9, 'name': 'Иван Петров'}, 'due_date': '2027-01-20', 'children': [{'id': 999}]},
                {'id': 102}, {'id': 103, 'status': {'name': 'Кодирование'}, 'subject': 'Сервис'},
                {'id': 104, 'status': {'name': 'Действие не требуется'}},
            ]}),
            102: resource({'id': 102, 'subject': 'Комплект', 'status': {'name': 'ВЫПОЛНЕНО'},
                           'assigned_to': {'id': 9, 'name': 'Иван Петров'}}),
            103: resource({'id': 103, 'due_date': '2027-02-03', 'assigned_to': None}),
            73: resource({'id': 73, 'status': {'name': 'Кодирование'}, 'due_date': '2027-02-07',
                          'children': [{'id': 105}]}),
            105: resource({'id': 105, 'status': {'name': ' ДЕЙСТВИЕ  НЕ ТРЕБУЕТСЯ '}}),
        }
        def issue_get(issue_id, **kwargs):
            return issues[issue_id]
        client.issue.get.side_effect = issue_get
        client.user.get.return_value.raw.return_value = {'firstname': 'Иван', 'lastname': 'Петров'}
        progress, errors = read_kris_progress(client, iter([42, 43, 44, 45]), 73)
        self.assertEqual(progress, {
            42: {'parent_id': 72, 'done': 2, 'total': 3, 'subject': 'ТИ-1157 · КРИС',
                 'subtasks': [{'id': 101, 'title': 'Схема', 'assignee': 'Петров Иван', 'status': 'Выполнено (проверено)',
                               'due_date': '2027-01-20'},
                              {'id': 102, 'title': 'Комплект', 'assignee': 'Петров Иван', 'status': 'ВЫПОЛНЕНО',
                               'due_date': None},
                              {'id': 103, 'title': 'Сервис', 'assignee': '', 'status': 'Кодирование',
                               'due_date': '2027-02-03'}],
                 'coding': [{'subject': 'Сервис', 'due_date': '2027-02-03'}]},
            43: {'parent_id': 73, 'parent_status': 'Кодирование', 'done': 0, 'total': 0, 'subtasks': [],
                 'coding': [{'subject': '#73', 'due_date': '2027-02-07'}]},
            45: None,
        })
        self.assertEqual(errors, ['Не удалось прочитать подзадачи КРИС_ТИ #74.'])
        self.assertEqual(kris_progress_text(progress[42]), '67% (2/3)')
        self.assertEqual(kris_progress_text(progress[43]), 'Подзадач нет')
        self.assertEqual(kris_progress_text(progress[45]), '—')
        self.assertEqual([kris_coding_count(progress[issue_id]) for issue_id in (42, 43, 45)], [1, 0, 0])
        client.issue.filter.assert_called_once_with(project_id=73, status_id='open', parent_id='!*')
        client.user.get.assert_called_once_with(9)
        self.assertEqual(client.issue.get.call_args_list,
                         [call(72, include='children'), call(102), call(103), call(73, include='children'), call(105),
                          call(74, include='children')])

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_kris_progress_retains_previously_linked_closed_parent(self):
        client = Mock()
        client.issue.filter.return_value = []
        client.issue.get.return_value.raw.return_value = {
            'project': {'id': 73}, 'status': {'name': 'Закрыта'},
            'custom_fields': [{'name': 'Расположение ТИ', 'value': '#42'}],
        }
        progress, errors = read_kris_progress(client, [42, 43], 73, known_parents={42: 72, 43: 72})
        self.assertEqual(errors, [])
        self.assertEqual(progress[42]['parent_status'], 'Закрыта')
        self.assertIsNone(progress[43])

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_kris_preview_counts_points_once_and_extracts_the_full_fpo_name(self):
        client = Mock()
        client.issue.get.return_value.raw.return_value = {
            'subject': 'корректировка ФПО КС РСО РЕЗ в части настройки',
            'description': 'Приложение вне поля',
            'custom_fields': [{'name': 'Содержание изменения', 'value': (
                '1. Заменить прил. 1 и приложение 2.\n'
                '   Дополнить тем же приложением инструкцию для БД ПИВ.\n'
                '2) Исправить приложение 3.\n'
                '3. Обновить БД\u00a0ПИВ.\n'
                '4. Проверить переприложение файла.')}]}
        result = redmine.read_kris_creation_preview(client, 42)
        self.assertEqual(result['fpo'], 'КС РСО РЕЗ')
        self.assertEqual([(point['attachment'], point['bd_piv']) for point in result['points']],
                         [(True, True), (True, False), (False, True), (False, False)])
        self.assertIn('Дополнить тем же приложением', result['points'][0]['text'])
        client.issue.get.assert_called_once_with(42)
        client.issue.create.assert_not_called()

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_kris_preview_reads_only_the_named_section_and_handles_empty_fields(self):
        client = Mock()
        issue = {'subject': 'Корректировка ФПО КС РСО в части настройки',
                 'description': 'h2. Содержание изменения\n'
                                '<ol><li>Заменить <b>приложение</b>&nbsp;1</li><li>Обновить БД ПИВ</li></ol>\n'
                                'h2. Причина изменения\n1. Заменить прил. 2'}
        client.issue.get.return_value.raw.return_value = issue
        result = redmine.read_kris_creation_preview(client, 42)
        self.assertEqual(result['fpo'], 'КС РСО')
        self.assertEqual([(point['attachment'], point['bd_piv']) for point in result['points']],
                         [(True, False), (False, True)])
        issue.update(subject='Уточнить настройки', description='Причина изменения: заменить прил. 2')
        result = redmine.read_kris_creation_preview(client, 42)
        self.assertFalse(result['has_content'])
        self.assertEqual(result['fpo'], '')
        self.assertEqual(result['points'], [])

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_kris_creation_reuses_existing_root_and_validates_parents(self):
        client = Mock()
        root = {'project': {'id': 49}, 'status': {'name': 'Закрыто'},
                'custom_fields': [{'id': 12, 'name': 'Расположение ТИ', 'value': 'https://redmine.test/issues/42'}]}
        client.issue.filter.return_value = [Mock(id=72, raw=Mock(return_value=root))]
        self.assertEqual(redmine.create_kris_issue(client, 49, 42, 'ТИ'), (72, None))
        client.issue.filter.assert_called_once_with(project_id=49, status_id='*', parent_id='!*', subproject_id='!*')
        client.issue.create.assert_not_called()
        client.issue.get.return_value.raw.return_value = root
        with self.assertRaisesRegex(redmine.RedmineError, 'больше не связана'):
            redmine.create_kris_issue(client, 50, 42, 'ТИ', parent_id=72, add_child=True)
        client.issue.create.assert_not_called()

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_kris_status_checks_live_assignee_and_workflow_before_writing(self):
        client = Mock()
        issue = {'parent': {'id': 72}, 'assigned_to': {'id': 9}, 'status': {'id': 1},
                 'allowed_statuses': [{'id': 1, 'name': 'Кодирование'}, {'id': 2, 'name': 'Выполнено'}]}
        parent = {'custom_fields': [{'name': 'Расположение ТИ', 'value': 'ТИ #42'}]}
        client.issue.get.side_effect = lambda issue_id, **_: Mock(raw=Mock(return_value={101: issue, 72: parent}[issue_id]))
        client.user.get.return_value.id = 9
        self.assertEqual(redmine.kris_status_options(client, 101, 72, 'employee'), (1, {2: 'Выполнено'}, False))
        issue['assigned_to']['id'] = 10
        with self.assertRaisesRegex(redmine.RedmineError, 'назначенный исполнитель'):
            redmine.change_kris_status(client, 42, 101, 72, 'employee', 1, 2)
        with self.assertRaisesRegex(redmine.RedmineError, 'допустимые переходы'):
            redmine.change_kris_status(client, 42, 101, 72, 'manager', 1, 3)
        with self.assertRaisesRegex(redmine.RedmineError, 'Связь КРИС_ТИ'):
            redmine.change_kris_status(client, 420, 101, 72, 'manager', 1, 2)
        with self.assertRaisesRegex(redmine.RedmineError, 'не относится'):
            redmine.change_kris_status(client, 42, 72, 72, 'admin', 1, 2)
        client.issue.update.assert_not_called()
        client.issue.update.side_effect = lambda _issue_id, status_id: issue['status'].update(id=status_id) or True
        for role in ('admin', 'manager'):
            with self.subTest(role=role):
                issue['status']['id'] = 1
                client.issue.update.reset_mock()
                redmine.change_kris_status(client, 42, 101, 72, role, 1, 2)
                client.issue.update.assert_called_once_with(101, status_id=2)

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_kris_due_date_checks_access_conflicts_and_redmine_confirmation(self):
        client = Mock()
        child = {'parent': {'id': 72}, 'assigned_to': {'id': 9}, 'due_date': '2026-12-10'}
        parent = {'custom_fields': [{'name': 'Расположение ТИ', 'value': '#42'}]}
        client.issue.get.side_effect = lambda issue_id: SimpleNamespace(raw=lambda: {101: child, 72: parent}[issue_id])
        client.user.get.return_value.id = 10
        old, new = '2026-12-10', '2026-12-11'
        with self.assertRaisesRegex(redmine.RedmineError, 'назначенный исполнитель'):
            redmine.change_kris_due_date(client, 42, 101, 72, 'employee', old, new)
        with self.assertRaisesRegex(redmine.RedmineError, 'Срок изменился'):
            redmine.change_kris_due_date(client, 42, 101, 72, 'admin', None, new)
        with self.assertRaisesRegex(redmine.RedmineError, 'Связь КРИС_ТИ'):
            redmine.change_kris_due_date(client, 43, 101, 72, 'manager', old, new)
        client.issue.update.assert_not_called()
        with self.assertRaisesRegex(redmine.RedmineError, 'не применил'):
            redmine.change_kris_due_date(client, 42, 101, 72, 'admin', old, new)
        client.issue.update.reset_mock()
        client.user.get.return_value.id = 9

        def update(issue_id, due_date):
            child['due_date'] = due_date or None
            return True

        client.issue.update.side_effect = update
        redmine.change_kris_due_date(client, 42, 101, 72, 'employee', old, new)
        redmine.change_kris_due_date(client, 42, 101, 72, 'manager', new, None)
        self.assertEqual(client.issue.update.call_args_list, [call(101, due_date=new), call(101, due_date='')])
        self.assertIsNone(child['due_date'])

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_manager_kris_transitions_allow_either_named_endpoint_and_assignment_only(self):
        client = Mock()
        parent = {'project': {'id': 49}, 'custom_fields': [{'name': 'Расположение ТИ', 'value': '#42'}]}
        statuses = [{'id': 1, 'name': 'Новая задача'}, {'id': 2, 'name': 'Кодирование'},
                    {'id': 3, 'name': 'Согласование'}, {'id': 4, 'name': 'На проверке'}]
        issue = {'parent': {'id': 80}, 'project': {'id': 49}, 'status': statuses[0], 'allowed_statuses': statuses}
        client.issue.get.side_effect = lambda uid, **_: SimpleNamespace(raw=lambda: parent if uid == 80 else issue)
        client.issue_status.all.return_value = [SimpleNamespace(**entry) for entry in statuses]

        def update(_uid, **fields):
            if 'status_id' in fields:
                issue['status'] = statuses[fields['status_id'] - 1]
            if 'due_date' in fields:
                issue['due_date'] = fields['due_date']
            if 'assigned_to_id' in fields:
                issue['assigned_to'] = {'id': fields['assigned_to_id']}
            return True

        client.issue.update.side_effect = update
        self.assertEqual(redmine.kris_delegated_status_choices(client, ['Новая задача']),
                         {2: 'Кодирование', 3: 'Согласование', 4: 'На проверке'})
        self.assertEqual(redmine.kris_delegated_status_choices(client, ['Согласование']), {2: 'Кодирование'})
        args = (client, 42, 81, 80, 49)
        redmine.change_kris_as_manager(*args, 'status', 3)
        with self.assertRaisesRegex(redmine.RedmineError, 'разрешены только'):
            redmine.change_kris_as_manager(*args, 'status', 4)
        issue['allowed_statuses'] = []
        with self.assertRaisesRegex(redmine.RedmineError, 'не разрешает'):
            redmine.change_kris_as_manager(*args, 'status', 2)
        issue['allowed_statuses'] = statuses
        with self.assertRaisesRegex(redmine.RedmineError, 'Укажите срок'):
            redmine.change_kris_as_manager(*args, 'status', 2)
        redmine.change_kris_as_manager(*args, 'status', 2, due_date='2026-12-20')
        redmine.change_kris_as_manager(*args, 'status', 2, due_date='2026-12-20')
        with self.assertRaisesRegex(redmine.RedmineError, 'уже'):
            redmine.change_kris_as_manager(*args, 'status', 2, due_date='2026-12-21')
        issue['tracker'] = {'name': 'КРИС_КОД_В'}
        with self.assertRaisesRegex(redmine.RedmineError, 'трекеру КРИС_КОД_Р'):
            redmine.change_kris_as_manager(*args, 'status', 2, due_date='2026-12-21', ti_coding=True)
        issue['tracker'] = {'name': 'КРИС_КОД_Р'}
        redmine.change_kris_as_manager(*args, 'status', 2, due_date='2026-12-21', ti_coding=True)
        redmine.change_kris_as_manager(*args, 'assign', 17)
        with self.assertRaisesRegex(redmine.RedmineError, 'Недопустимое'):
            redmine.change_kris_as_manager(*args, 'due', 17)
        self.assertEqual(client.issue.update.call_args_list, [
            call(81, status_id=3), call(81, status_id=2, due_date='2026-12-20'),
            call(81, due_date='2026-12-21'), call(81, assigned_to_id=17)])

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_kris_combined_edit_does_not_change_status_if_due_date_conflicts(self):
        client = Mock()
        child = {'parent': {'id': 72}, 'assigned_to': {'id': 9}, 'due_date': '2026-12-10',
                 'status': {'id': 1}, 'allowed_statuses': [{'id': 2, 'name': 'Выполнено'}]}
        parent = {'custom_fields': [{'name': 'Расположение ТИ', 'value': '#42'}]}
        client.issue.get.side_effect = lambda issue_id, **_: Mock(raw=Mock(return_value={101: child, 72: parent}[issue_id]))
        with self.assertRaisesRegex(redmine.RedmineError, 'Срок изменился'):
            redmine.change_kris_fields(client, 42, 101, 72, 'manager', status=(1, 2), due=('2026-12-09', None))
        client.issue.update.assert_not_called()

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_kris_status_uses_catalog_and_verifies_legacy_server_writes(self):
        client = Mock()
        statuses = [{'id': 1, 'name': 'Кодирование'}, {'id': 2, 'name': 'Проверка выполнена'},
                    {'id': 3, 'name': 'Чужой статус'}]
        keywords = ('ВЫПОЛН',)
        issue = {'parent': {'id': 72}, 'status': statuses[0], 'allowed_statuses': []}
        parent = {'custom_fields': [{'name': 'Расположение ТИ', 'value': '#42'}]}
        client.issue.get.side_effect = lambda issue_id, **_: Mock(raw=Mock(return_value={101: issue, 72: parent}[issue_id]))
        client.issue_status.all.return_value = [Mock(raw=Mock(return_value=status)) for status in statuses]
        self.assertEqual(redmine.kris_status_options(client, 101, 72, 'manager'), (1, {}, False))
        client.issue_status.all.assert_not_called()
        issue['allowed_statuses'] = statuses
        self.assertEqual(redmine.kris_status_options(client, 101, 72, 'manager', keywords=keywords),
                         (1, {2: 'Проверка выполнена'}, False))
        client.issue_status.all.assert_not_called()
        del issue['allowed_statuses']
        with self.assertRaisesRegex(redmine.RedmineError, 'kris_statuses.json'):
            redmine.kris_status_options(client, 101, 72, 'manager')
        client.issue_status.all.assert_not_called()
        self.assertEqual(redmine.kris_status_options(client, 101, 72, 'manager', keywords=keywords),
                         (1, {2: 'Проверка выполнена'}, True))
        issue['allowed_statuses'] = None
        with self.assertRaisesRegex(redmine.RedmineError, 'допустимые переходы'):
            redmine.change_kris_status(client, 42, 101, 72, 'manager', 1, 3, keywords=keywords)
        client.issue.update.assert_not_called()
        with self.assertRaisesRegex(redmine.RedmineError, 'не применил выбранный статус'):
            redmine.change_kris_status(client, 42, 101, 72, 'manager', 1, 2, keywords=keywords)
        client.issue.update.assert_called_once_with(101, status_id=2)

        def update(issue_id, status_id):
            issue['status'] = statuses[status_id - 1]
            return True

        client.issue.update.side_effect = update
        redmine.change_kris_status(client, 42, 101, 72, 'manager', 1, 2, keywords=keywords)
        client.issue.get.assert_called_with(101)
        self.assertEqual(issue['status']['id'], 2)

    def test_kris_status_keywords_read_dictionary_keys(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            path = base / 'kris_statuses.json'
            self.assertIsNone(load_kris_status_keywords(base))
            path.write_text('{"кодирован": true, "выполн": 2}', encoding='utf-8-sig')
            self.assertEqual(load_kris_status_keywords(base), ('кодирован', 'выполн'))
            for content in ('{}', '[]', '{" ": true}', '{'):
                path.write_text(content, encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'kris_statuses.json'):
                    load_kris_status_keywords(base)

    def test_kris_coding_lines_group_equal_dates_and_list_different_dates(self):
        coding = [{'subject': 'Сервис', 'due_date': '2027-02-03'},
                  {'subject': 'Интерфейс', 'due_date': '2027-02-03'}]
        self.assertEqual(kris_coding_lines({'coding': coding}), ['Кодирование до 03.02'])
        self.assertEqual(kris_coding_deadline({'coding': coding}), 'до 03.02')
        coding[1]['due_date'] = '2027-02-04'
        self.assertEqual(kris_coding_lines({'coding': coding}), ['Сервис: 03.02', 'Интерфейс: 04.02'])
        self.assertEqual(kris_coding_deadline({'coding': coding}), '03.02–04.02')
        coding[1]['due_date'] = None
        self.assertEqual(kris_coding_lines({'coding': coding}), ['Сервис: 03.02', 'Интерфейс: срок не указан'])
        self.assertEqual(kris_coding_lines({'done': 2, 'total': 3}), [])
        self.assertEqual(kris_coding_deadline({'done': 2, 'total': 3}), '')

    def test_issue_references_from_custom_fields(self):
        fields = [
            {'name': 'Основание для открытия ТИ', 'value': ' СП-23578,СП-71042  СП-65243\r\nСП-49618, '},
            {'name': '№ bz', 'value': ', 48316, 70245\n61428\t89537'},
            {'name': 'Другое основание', 'value': 'СП-1'},
        ]
        self.assertEqual(issue_references(fields), {
            'basis': ['СП-23578', 'СП-71042  СП-65243', 'СП-49618'],
            'bugs': ['48316', '70245', '61428', '89537'],
        })
        self.assertEqual(issue_references([{'name': '№ bz', 'value': ' ,\n '}]), {'bugs': []})
        self.assertEqual(issue_references([
            {'name': '№ BZ', 'value': ['42，43, 44', '45\u202846', '47 48', 49]},
        ]), {'bugs': ['42', '43', '44', '45', '46', '47', '48', '49']})
        self.assertEqual(issue_references([{
            'name': '№ bz',
            'value': '51&#44; 52; (https://bug2.example.test:8443/show_bug.cgi?id=053#c9) / BZ #54, 054',
        }]), {'bugs': ['51', '52', '53', '54']})
        for value, expected in [(1, 'Да'), ('1', 'Да'), (0, 'Нет'), ('0', 'Нет'),
                                (' Да ', 'Да'), ('НЕТ', 'Нет'), ('', None), (None, None), (2, None)]:
            with self.subTest(value=value):
                self.assertEqual(issue_references([{'name': 'Лист проверки оформлен?', 'value': value}]),
                                 {'check_sheet': expected} if expected else {})

    def test_department_approvals_from_custom_fields(self):
        fields = [
            {'name': 'ТИ согласовано с ОСП', 'value': 'Нет'},
            {'name': 'ТИ согласовано с отд. 201', 'value': 'На согласовании'},
            {'name': 'Редакция: ТИ согласовано со смежным отделом', 'value': 'Есть замечания'},
            {'name': 'ТИ согласовано с ОТД.55', 'value': 'Да'},
            {'name': 'ТИ согласовано с ОСЗ', 'value': 'Не требуется'},
            {'name': 'Согласовано с ОСП', 'value': 'Да'},
            {'name': 'ТИ согласовано с', 'value': 'Да'},
            {'name': 'ТИ согласовано с отд.', 'value': 'Да'},
            {'name': 'ТИ согласовано с ОК', 'value': ''},
        ]
        approvals = department_approvals(fields)
        self.assertEqual(
            [(item['department'], item['status'], APPROVAL_COLORS[status_key(item['status'])])
             for item in approvals],
            [('ОСП', 'Нет', 'red'), ('201', 'На согласовании', 'red'),
             ('смежным отделом', 'Есть замечания', 'yellow'), ('55', 'Да', 'green')],
        )

    @unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
    def test_cz_approval_checks_the_field_and_confirms_the_saved_value(self):
        client = Mock()
        other = {'id': 9, 'name': 'ТИ согласовано с отд.55', 'value': 'Нет'}
        cz = {'id': 12, 'name': 'ТИ согласовано с отд. ЦЗ', 'value': 'Нет'}
        raw = client.issue.get.return_value.raw
        raw.return_value = {'custom_fields': [other]}
        with self.assertRaisesRegex(redmine.RedmineError, 'не вернул однозначное поле'):
            redmine.approve_ti_cz(client, 42)
        client.issue.update.assert_not_called()

        raw.return_value = {'custom_fields': [other, cz]}
        with self.assertRaisesRegex(redmine.RedmineError, 'не применил согласование'):
            redmine.approve_ti_cz(client, 42)
        client.issue.update.assert_called_once_with(42, custom_fields=[{'id': 12, 'value': 'Да'}])

        cz['value'] = 'Да'
        client.issue.update.reset_mock()
        redmine.approve_ti_cz(client, 42)
        client.issue.update.assert_not_called()
