from datetime import date
from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from kanban import kris_creation, redmine


@unittest.skipUnless(find_spec('redminelib'), 'python-redmine is optional')
class KrisCreationTest(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.records = {}
        self.relations = []
        self.source = {'id': 42, 'subject': 'Корректировка ФПО КС РСО в части настроек', 'parent': {'id': 41},
                       'custom_fields': [{'id': 172, 'name': 'Редакция', 'value': '4'},
                                         {'name': 'Основание для открытия ТИ', 'value': 'СП-27'},
                                         {'name': 'Приоритет реализации', 'value': ['1342']},
                                         {'name': 'Объект', 'value': 'РСО'},
                                         {'name': 'Содержание изменения', 'value': '1. Новое прил.\n2. Обновить БД ПИВ.'}]}
        self.records.update({42: self.source, 41: {'custom_fields': [
            {'name': 'Рег. номер', 'value': 'ТИ-0028'}, {'name': 'Ответственный за выпуск ТИ', 'value': '78'}]}})
        self.points = redmine.kris_change_points(redmine.kris_change_content(self.source))
        self.rows = [dict(point=number, tracker=tracker, name='Иван Петров', login='petrov', component=component)
                     for number, component, trackers in ((1, 'Приложение', list(kris_creation.TITLE_ENDINGS)),
                                                         (2, 'БД ПИВ', ('КРИС_КОД_Р', 'КРИС_КОД_В')))
                     for tracker in trackers]
        self.fields = {name: index for index, name in enumerate(
            (*kris_creation.ROOT_FIELDS, *kris_creation.CHILD_FIELDS, 'Компонент ТИ'), 100)}
        trackers = [kris_creation.ROOT_TRACKER, *kris_creation.TITLE_ENDINGS]
        self.trackers = {name: index for index, name in enumerate(trackers, 10)}
        self.client.tracker.all.return_value = [SimpleNamespace(id=uid, name=name) for name, uid in self.trackers.items()]
        self.client.issue_status.all.return_value = [self.resource({'id': 51, 'name': 'Согласование'})]
        self.client.version.get.return_value.name = '2.0-218 И-01 (СППИ)'
        self.client.version.filter.return_value = [SimpleNamespace(id=87, name='2.0-218 И01'),
                                                   SimpleNamespace(id=88, name='2.0-2180 И01')]
        self.client.user.get.side_effect = lambda uid: (
            SimpleNamespace(id=19) if uid == 'current' else self.resource({'login': 'petrov'}))
        self.client.project.get.return_value.raw.return_value = {
            'issue_custom_fields': [dict(id=uid, name=name) for name, uid in self.fields.items()]}
        self.client.project_membership.filter.return_value = [
            self.resource({'user': {'id': 78, 'name': 'Петров Иван'}}),
            self.resource({'user': {'id': 82, 'name': 'Орлова Анна'}})]
        self.client.issue.get.side_effect = lambda issue_id: self.resource(self.records[issue_id])
        self.client.issue.filter.side_effect = self.find_issues
        self.client.issue.create.side_effect = self.add_issue
        self.client.issue_relation.create.side_effect = lambda **fields: self.relations.append(fields)
        self.client.issue_relation.filter.side_effect = lambda issue_id: [
            self.resource(relation) for relation in self.relations if relation['issue_id'] == issue_id]

    @staticmethod
    def resource(data):
        return SimpleNamespace(raw=lambda: data)

    def find_issues(self, **filters):
        parent = filters.get('parent_id', '!*')
        return [self.resource(data) for data in self.records.values() if data.get('project', {}).get('id') == 49
                and data.get('parent', {}).get('id', '!*') == parent]

    def add_issue(self, **fields):
        issue_id = 1000 + len(self.records)
        by_id = {uid: name for name, uid in self.fields.items()}
        data = dict(id=issue_id, project={'id': fields['project_id']}, tracker={'id': fields['tracker_id']},
                    fixed_version={'id': fields['fixed_version_id']}, subject=fields['subject'],
                    assigned_to={'id': fields['assigned_to_id']},
                    status={'id': fields.get('status_id', 1)},
                    description=fields.get('description'),
                    custom_fields=[dict(field, name=by_id.get(field['id'], 'Флаг'))
                                   for field in fields['custom_fields']])
        if parent := fields.get('parent_issue_id'):
            data['parent'] = {'id': parent}
        self.records[issue_id] = data
        return SimpleNamespace(id=issue_id, raw=lambda: data)

    def review(self, **options):
        return kris_creation.review_plan(self.client, 49, '2.0-218', 42, 'https://redmine.test/redmine',
                                         self.rows, self.points, **options)

    def create(self, **options):
        if 'reviewed' not in options:
            options['reviewed'] = self.review(**options)
        return kris_creation.create_plan(self.client, 49, '2.0-218', 42, 'https://redmine.test/redmine',
                                         self.rows, self.points, **options)

    def test_requires_confirmation_and_rejects_a_changed_plan_before_writing(self):
        reviewed = self.review()
        self.assertEqual(len(reviewed['tasks']), 6)
        self.assertEqual(reviewed['version_name'], '2.0-218 И01')
        self.assertIsNone(reviewed['root_id'])
        self.assertIn('подтвердите', self.create(reviewed=None)[2])
        self.client.user.get.side_effect = lambda _: SimpleNamespace(id=29)
        self.assertIn('План изменился', self.create(reviewed=reviewed)[2])
        self.client.issue.create.assert_not_called()
        self.client.issue.update.assert_not_called()

    def test_selects_target_version_from_source_priority_without_a_board(self):
        reviewed = kris_creation.review_plan(self.client, 49, '', 42, 'https://redmine.test/redmine',
                                             self.rows, self.points)
        self.assertEqual(reviewed['version_id'], 87)
        self.assertEqual(len(reviewed['tasks']), 6)
        self.client.issue_relation.create.assert_not_called()

    def test_sets_approval_on_new_tasks_and_preserves_existing_status(self):
        reviewed = self.review()
        self.assertEqual([task['payload'].get('status_id') for task in reviewed['tasks']],
                         [None, 51, 51, None, 51, None])
        self.assertIsNone(reviewed['parent'].get('status_id'))

        def create_with_default_status(**fields):
            fields.pop('status_id', None)
            return self.add_issue(**fields)

        def update(issue_id, *, status_id):
            self.records[issue_id]['status'] = {'id': status_id}

        self.client.issue.create.side_effect = create_with_default_status
        self.client.issue.update.side_effect = update
        root, count, error = self.create(reviewed=reviewed)
        self.assertEqual((count, error), (6, ''))
        self.assertEqual(self.client.issue.update.call_count, 3)
        self.assertEqual([self.records[uid]['status']['id'] for uid in range(root + 1, root + 7)],
                         [1, 51, 51, 1, 51, 1])
        self.records[root + 2]['status'] = {'id': 90}
        self.assertEqual(self.create(), (root, 0, ''))
        self.assertEqual(self.records[root + 2]['status']['id'], 90)
        self.assertEqual(self.client.issue.update.call_count, 3)

    def test_requires_an_unambiguous_approval_status_before_creating_tasks(self):
        self.client.issue_status.all.return_value = []
        with self.assertRaisesRegex(redmine.RedmineError, 'статус «Согласование»'):
            self.review()
        self.client.issue.create.assert_not_called()

    def test_creates_only_selected_tasks_and_numbers_new_manual_points_after_existing_ones(self):
        manual = [dict(row, point=3, description='Проверить интеграцию') for row in self.rows[:4]]
        self.rows = self.rows[:3] + manual
        reviewed = self.review()
        self.assertEqual([task['point'] for task in reviewed['tasks']], [1] * 3 + [3] * 4)
        root, count, error = self.create(reviewed=reviewed)
        self.assertEqual((count, error), (7, ''))
        self.assertTrue(all('description' not in call.kwargs for call in self.client.issue.create.call_args_list))
        self.assertEqual(self.create(point_numbers=reviewed['point_numbers']), (root, 0, ''))
        self.rows = [dict(row, description='Проверить совместимость') for row in manual]
        reviewed = self.review()
        self.assertEqual([task['point'] for task in reviewed['tasks']], [4] * 4)
        self.assertEqual(self.create(reviewed=reviewed), (root, 4, ''))
        self.assertEqual(self.create(point_numbers=reviewed['point_numbers']), (root, 0, ''))

    def test_appends_complete_groups_to_existing_parent_with_distinct_point_numbers(self):
        root, _, _ = self.create()
        self.records[root]['subject'] = 'Родитель с ручным названием'
        for child in self.records.values():
            if child.get('parent', {}).get('id') == root:
                child['subject'] = self.records[root]['subject'] + ' п.' + child['subject'].split(' п.', 1)[1]
        for request_id, template, point in ((7, self.rows[:4], 3), (8, self.rows[4:], 4), (9, self.rows[4:], 5)):
            rows = [dict(row, point=1, login='#82') for row in template]
            args = (self.client, 49, '2.0-218', 42, 'https://redmine.test', rows, self.points)
            options = dict(append_parent=root, request_id=request_id)
            plan = kris_creation.review_plan(*args, **options)
            self.assertIsNone(plan['parent'])
            self.assertEqual([task['point'] for task in plan['tasks']], [point] * len(rows))
            self.assertTrue(all(task['payload']['assigned_to_id'] == 82 for task in plan['tasks']))
            self.assertEqual(kris_creation.create_plan(*args, reviewed=plan, **options), (root, len(rows), ''))
            if request_id == 7:
                children = [record for record in self.records.values() if ' п.3 ' in record.get('subject', '')]
                for child in children:
                    child['description'] = f'{rows[0]["component"]}\n\nЗаявка TeamSync #{request_id}.'
                legacy = kris_creation.review_plan(*args, **options)
                self.assertEqual(legacy['point_numbers'], plan['point_numbers'])
                self.assertTrue(all(task['existing_id'] for task in legacy['tasks']))
            options['point_numbers'] = plan['point_numbers']
            retry = kris_creation.review_plan(*args, **options)
            self.assertEqual(kris_creation.create_plan(*args, reviewed=retry, **options), (root, 0, ''))
        self.assertTrue(all('description' not in call.kwargs for call in self.client.issue.create.call_args_list))

    def test_creates_revision_then_its_children_with_project_assignees_and_dependencies(self):
        self.rows[1] = dict(self.rows[1], name='Анна Орлова', login='orlova')
        self.rows[5] = dict(self.rows[5], name='Анна Орлова', login='orlova')
        root, count, error = self.create()
        self.assertEqual((root, count, error), (1002, 6, ''))
        writes = [entry.kwargs for entry in self.client.issue.create.call_args_list]
        parent, first, *rest = writes
        title = f'ТИ-0028-{date.today().year % 100:02d} р.4'
        self.assertEqual(parent['subject'], title)
        self.assertEqual(parent['assigned_to_id'], 19)
        self.assertEqual(parent['fixed_version_id'], 87)
        self.assertEqual(parent['tracker_id'], self.trackers['КРИС_ТИ'])
        fields = redmine.custom_field_values(self.records[root])
        self.assertEqual(fields['автор ти'], 78)
        self.assertEqual(fields['сп-основания'], 'СП-27')
        self.assertEqual(fields['ти-'], '0028')
        self.assertEqual(fields['заголовок'], self.source['subject'])
        self.assertEqual(fields['расположение ти'], 'RM - https://redmine.test/redmine/issues/42\n'
                                                   'SVN - /ТИ/ТИ с 0001 по 0099/ТИ-0028/')
        self.assertEqual(redmine.kris_ti_ids(self.records[root]), {'42'})
        self.assertIn({'id': 43, 'value': '+'}, parent['custom_fields'])
        self.assertEqual(first['subject'], f'{title} п.1 Док')
        self.assertEqual(first['due_date'], date.today().isoformat())
        self.assertEqual([task['tracker_id'] for task in [first, *rest]],
                         [self.trackers[row['tracker']] for row in self.rows])
        children = [first, *rest]
        self.assertEqual([task['assigned_to_id'] for task in children], [78, 82, 78, 78, 78, 82])
        for task in children:
            self.assertEqual((task['parent_issue_id'], task['fixed_version_id']), (root, 87))
        self.assertEqual(rest[-1]['custom_fields'], [{'id': self.fields['Приложение'], 'value': 2},
                                                    {'id': self.fields['Редакция ТИ'], 'value': 4},
                                                    {'id': self.fields['Компонент ТИ'], 'value': 'БД ПИВ'}])
        self.assertEqual(len(self.relations), 4)
        repeated = self.review()
        self.assertEqual(repeated['root_id'], root)
        self.assertTrue(all(task['existing_id'] for task in repeated['tasks']))
        self.assertEqual(self.create(reviewed=repeated), (root, 0, ''))
        self.assertEqual(self.client.issue.create.call_count, 7)
        self.assertEqual(len(self.relations), 4)

    def test_retry_resumes_after_redmine_rejects_a_child(self):
        from redminelib.exceptions import ValidationError

        def partial(**fields):
            if fields.get('parent_issue_id') and fields['tracker_id'] == self.trackers['КРИС_КОД_Р']:
                raise ValidationError('Нет прав на поля подзадачи')
            return self.add_issue(**fields)

        self.client.issue.create.side_effect = partial
        root, count, error = self.create()
        self.assertEqual((root, count), (1002, 2))
        self.assertIn('пункт 1, трекер КРИС_КОД_Р', error)
        self.client.issue.create.side_effect = self.add_issue
        self.assertEqual(self.create(), (root, 4, ''))
        self.assertEqual(len(self.records), 9)

    def test_preflight_leaves_redmine_unchanged_when_assignee_is_unknown(self):
        self.rows[0] = dict(self.rows[0], name='Неизвестный сотрудник', login='unknown')
        self.client.project_membership.filter.return_value.append(
            self.resource({'group': {'id': 112, 'name': 'Разработка'}}))
        with self.assertRaisesRegex(kris_creation.AssigneeMatchError, 'не удалось однозначно определить исполнителя') as caught:
            self.review()
        report = caught.exception.report
        self.assertIn('GET /projects/49/memberships.json', report)
        self.assertIn('Совпадения по имени: нет', report)
        self.assertIn("Логин для сравнения: 'unknown'", report)
        self.assertIn("#78 · 'Петров Иван'", report)
        self.assertIn("#112 · 'Разработка'", report)
        self.client.issue.create.assert_not_called()

    def test_membership_access_error_reports_project_and_http_status(self):
        from redminelib.exceptions import ForbiddenError

        self.client.project_membership.filter.side_effect = ForbiddenError()
        with self.assertRaises(kris_creation.AssigneeMatchError) as caught:
            kris_creation.project_members(self.client, 49)
        self.assertIn('GET /projects/49/memberships.json', caught.exception.report)
        self.assertIn('403', caught.exception.report)

    def test_explicit_redmine_id_selects_the_right_member_even_when_names_match(self):
        self.client.project_membership.filter.return_value = [
            self.resource({'user': {'id': uid, 'name': 'Пётр Иванов'}}) for uid in (82, 91)]
        person = 'Пётр Иванов (#91)', 'Пётр Иванов (#91)'
        self.assertEqual(kris_creation.assignee_ids(self.client, 49, [person]), {person: 91})
        with self.assertRaises(kris_creation.AssigneeMatchError) as caught:
            kris_creation.assignee_ids(self.client, 49, [('Пётр Иванов (#92)', 'Пётр Иванов (#92)')])
        self.assertIn('Redmine не вернул участника #92', caught.exception.report)

    def test_saves_fields_after_creation_when_redmine_ignores_them_in_post(self):
        def create_without_fields(**fields):
            return self.add_issue(**dict(fields, custom_fields=[]))

        def update(issue_id, *, custom_fields):
            by_id = {uid: name for name, uid in self.fields.items()}
            self.records[issue_id]['custom_fields'] = [dict(field, name=by_id[field['id']]) for field in custom_fields]

        self.client.issue.create.side_effect = create_without_fields
        self.client.issue.update.side_effect = update
        self.assertEqual(self.create(), (1002, 6, ''))
        self.assertEqual(self.client.issue.update.call_count, 7)
        self.assertEqual(redmine.kris_ti_ids(self.records[1002]), {'42'})
