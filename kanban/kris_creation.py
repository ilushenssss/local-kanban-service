"""Prepare and create a reviewed KRIS TI plan through the Redmine session."""
from collections import defaultdict
from datetime import date
import re

from . import redmine


ROOT_TRACKER = 'КРИС_ТИ'
TITLE_ENDINGS = {'КРИС_ДОК_Р': 'Док', 'КРИС_ДОК_В': 'Док Вер',
                 'КРИС_КОД_Р': 'Код', 'КРИС_КОД_В': 'Код Вер'}
APPROVAL_TRACKERS = {'КРИС_ДОК_В', 'КРИС_КОД_Р'}
APPROVAL_STATUS = 'Согласование'
DEPENDENCIES = (('КРИС_ДОК_В', 'КРИС_ДОК_Р'), ('КРИС_КОД_Р', 'КРИС_ДОК_Р'),
                ('КРИС_КОД_В', 'КРИС_КОД_Р'))
ROOT_FIELDS = ('СП-основания', 'Автор ТИ', 'ТИ-', 'Заголовок', 'Расположение ТИ')
CHILD_FIELDS = ('Приложение', 'Редакция ТИ')


def version_key(name):
    match = re.search(r'\d+\.\d+-?[^()]*', name)
    return redmine.status_key(re.sub(r'И[-‐‑–—](?=\d)', 'И', match[0] if match else name, flags=re.IGNORECASE))


def target_version(client, project_id, priority, board_name):
    def contains(short, long):
        return bool(short and re.search(r'(?<!\d)' + re.escape(short) + r'(?!\d)', long))

    sources = {version_key(client.version.get(version_id).name) for version_id in redmine.resource_ids(priority)}
    versions = {version.id: version.name for version in client.version.filter(project_id=project_id)}
    keys = {version_id: version_key(name) for version_id, name in versions.items()}
    matches = {version_id: key for version_id, key in keys.items()
               if key and any(contains(source, key) or contains(key, source) for source in sources)}
    board_key = version_key(board_name)
    matches = {version_id: key for version_id, key in matches.items() if contains(board_key, key)} or matches
    exact = [version_id for version_id, key in matches.items() if key in sources]
    candidates = exact or list(matches)
    if len(candidates) != 1:
        raise redmine.RedmineError('Не найдена однозначная версия КРИС_ТИ для приоритета реализации этой ТИ.')
    return candidates[0], versions[candidates[0]]


def field_ids(client, project_id, names, project_fields, samples):
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError

    def collect(fields):
        found = defaultdict(set)
        for field in fields:
            found[redmine.status_key(field.get('name') or '')].update(redmine.resource_ids(field.get('id')))
        return found

    catalog = collect(project_fields)
    samples = collect(samples)
    if any(not (catalog.get(redmine.status_key(name)) or samples.get(redmine.status_key(name))) for name in names):
        try:
            extra = collect(field for issue in client.issue.filter(project_id=project_id, status_id='*', limit=30)
                            for field in issue.raw().get('custom_fields') or ())
        except (ForbiddenError, ResourceNotFoundError):
            extra = {}
        for key, ids in extra.items():
            samples[key].update(ids)
    result = {}
    for name in names:
        key = redmine.status_key(name)
        candidates = catalog.get(key) or samples.get(key) or set()
        if len(candidates) != 1:
            raise redmine.RedmineError(f'Redmine не вернул однозначный ID поля «{name}» проекта КРИС_ТИ.')
        result[name] = next(iter(candidates))
    return result


class AssigneeMatchError(redmine.RedmineError):
    def __init__(self, message, report):
        super().__init__(message)
        self.report = report


def project_members(client, project_id):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError

    members, groups = {}, {}
    try:
        for entry in client.project_membership.filter(project_id=project_id):
            data = entry.raw()
            for key, records in (('user', members), ('group', groups)):
                if (record := data.get(key)) and record.get('id'):
                    records[record['id']] = record
    except AuthError:
        raise redmine.RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except (ForbiddenError, ResourceNotFoundError) as error:
        status = '403' if isinstance(error, ForbiddenError) else '404'
        message = f'Redmine не предоставил список участников проекта #{project_id} ({status}).'
        raise AssigneeMatchError(message, f'GET /projects/{project_id}/memberships.json\n{message}') from None
    except Exception:
        raise redmine.RedmineError(f'Не удалось получить участников проекта #{project_id}.') from None
    return members, groups


def membership_report(project_id, members, groups):
    lines = [f'Проект КРИС_ТИ #{project_id}', f'GET /projects/{project_id}/memberships.json', '']
    for caption, records in (('Пользователи', members), ('Группы', groups)):
        lines.append(f'{caption} ({len(records)})')
        lines.extend(f'#{uid} · {record.get("name", "")!r}' for uid, record in
                     sorted(records.items(), key=lambda entry: (entry[1].get('name') or '').casefold()))
        if not records:
            lines.append('Нет записей в ответе Redmine.')
        lines.append('')
    if groups:
        lines.append('Redmine возвращает группы отдельными записями. TeamSync сопоставляет исполнителей по записям пользователей.')
    return '\n'.join(lines).rstrip()


def assignee_reference_id(value):
    match = re.fullmatch(r'#([0-9]+)|.+ \(#([0-9]+)\)', value.strip())
    return int(match[1] or match[2]) if match else None


def assignee_ids(client, project_id, people, *, membership=None, skip_unknown=False):
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError

    members, groups = membership if membership is not None else project_members(client, project_id)

    def names(value):
        return {key for key in (redmine.status_key(value), redmine.uot_name_key(value)) if key}

    member_names = {uid: names(member.get('name') or '') for uid, member in members.items()}
    logins = {uid: redmine.status_key(member.get('login') or '') for uid, member in members.items()}
    loaded_logins = False
    result = {}
    for name, original_login in people:
        reference = assignee_reference_id(original_login) or assignee_reference_id(name)
        if reference in members:
            result[name, original_login] = reference
            continue
        by_name = {uid for uid, keys in member_names.items() if keys & names(name)}
        login = redmine.status_key(original_login)
        if not reference and login and len(by_name) != 1 and not loaded_logins:
            for uid in members:
                if logins[uid]:
                    continue
                try:
                    logins[uid] = redmine.status_key(client.user.get(uid).raw().get('login') or '')
                except (ForbiddenError, ResourceNotFoundError):
                    pass
            loaded_logins = True
        by_login = {uid for uid, value in logins.items() if login and value == login}
        match = set() if reference else by_login or by_name
        if len(match) != 1:
            if skip_unknown:
                continue
            def describe(ids):
                return ', '.join(f'#{uid} {members[uid].get("name", "")!r}' for uid in sorted(ids)) or 'нет'

            report = (f'Выбранный исполнитель: {name!r}\nЛогин для сравнения: {original_login!r}\n'
                      f'Совпадения по имени: {describe(by_name)}\nСовпадения по логину: {describe(by_login)}\n\n'
                      + membership_report(project_id, members, groups))
            if reference:
                report = f'Redmine не вернул участника #{reference}.\n\n' + report
            raise AssigneeMatchError(
                f'В проекте КРИС_ТИ не удалось однозначно определить исполнителя «{name or login}».', report)
        result[name, original_login] = next(iter(match))
    return result


def source_edition(issue):
    edition_value = redmine.ti_edition_value(issue)
    if edition_value in ('0', 0):
        edition_value = None
    edition = next(redmine.resource_ids(edition_value), None) if edition_value else None
    if edition_value and edition is None:
        raise redmine.RedmineError('Номер редакции ТИ должен быть положительным целым числом.')
    return edition


def source_fields(client, issue, current_user, url):
    fields = redmine.custom_field_values(issue)
    edition = source_edition(issue)
    base = fields
    if edition:
        parent_id = (issue.get('parent') or {}).get('id')
        if not parent_id:
            raise redmine.RedmineError('Redmine не вернул родительскую ТИ для редакции.')
        base = redmine.custom_field_values(client.issue.get(parent_id).raw())
    reg = str(base.get('рег. номер') or '').strip()
    number = re.fullmatch(r'ТИ(?:\([^()]+\))?-(\d+)', reg, flags=re.IGNORECASE)
    if not number:
        raise redmine.RedmineError('Проверьте поле «Рег. номер» у основной ТИ.')
    for key, label, values in ((redmine.SPPI_RELEASE_FIELD, 'Приоритет реализации', fields),
                               ('основание для открытия ти', 'Основание для открытия ТИ', fields),
                               ('объект', 'Объект', fields),
                               ('ответственный за выпуск ти', 'Ответственный за выпуск ТИ', base)):
        if key not in values:
            raise redmine.RedmineError(f'Redmine не вернул поле «{label}» исходной ТИ.')
    today = date.today()
    subject = f'{reg}-{today.year % 100:02d}'
    if edition:
        subject += f' р.{edition}'
    digits = number[1]
    start = int(digits) // 100 * 100
    end = start + (100 if start % 1000 == 900 else 99)
    folder = f'{max(start, 1):04d} по {end:04d}'
    department = next((field.get('value') for field in issue.get('custom_fields') or [] if field.get('id') == 162), '')
    author = (current_user if 'Отдел КБ' in str(department)
              else next(redmine.resource_ids(base['ответственный за выпуск ти']), ''))
    values = {'СП-основания': fields['основание для открытия ти'] or '', 'Автор ТИ': author,
              'ТИ-': digits, 'Заголовок': issue.get('subject') or '',
              'Расположение ТИ': f'RM - {url.rstrip("/")}/issues/{issue["id"]}\nSVN - /ТИ/ТИ с {folder}/{reg}/'}
    return subject, edition or 1, today.isoformat(), fields[redmine.SPPI_RELEASE_FIELD], values


def confirm_custom_fields(client, issue_id, data, expected, *, existing=False):
    def normalized(value):
        if isinstance(value, list):
            return tuple(str(part) for part in value)
        return (str(value).replace('\r\n', '\n'),) if value not in (None, '') else ()

    def differences(issue):
        current = {field['id']: normalized(field.get('value')) for field in issue.get('custom_fields') or []
                   if 'id' in field}
        return [field for field in expected if current.get(field['id'], ()) != normalized(field['value'])]

    pending = differences(data)
    if not pending:
        return data
    data = client.issue.get(issue_id).raw()
    pending = differences(data)
    if pending and existing:
        current = {field['id'] for field in data.get('custom_fields') or []
                   if 'id' in field and normalized(field.get('value'))}
        if any(field['id'] in current for field in pending):
            raise redmine.RedmineError(f'В задаче #{issue_id} уже указаны другие значения полей. Проверьте её в Redmine.')
    if pending:
        client.issue.update(issue_id, custom_fields=pending)
        data = client.issue.get(issue_id).raw()
        if differences(data):
            raise redmine.RedmineError(f'Redmine не подтвердил значения пользовательских полей задачи #{issue_id}.')
    return data


def manual_point_numbers(rows, children, subject, *, after=None, request_id=None):
    if after is None:
        manual = {row['point']: row['description'] for row in rows if row.get('description')}
    else:
        # Match descriptions written by older clients when recovering an existing request.
        manual = {row['point']: f'{row["component"]}\n\nЗаявка TeamSync #{request_id}.'
                  if request_id is not None else None for row in rows}
    if not manual:
        return {}
    pattern = re.compile(re.escape(subject) + r' п\.([0-9]+) (?:Док|Код)(?: Вер)?$')
    occupied = defaultdict(set)
    for child in children:
        if match := pattern.fullmatch(child.get('subject') or ''):
            occupied[int(match[1])].add((child.get('description') or '').strip())
    floor = max(after, max(occupied, default=0)) if after is not None else 0
    used = {row['point'] for row in rows if row['point'] not in manual}
    last = max(used | occupied.keys() | manual.keys() | {floor})
    resolved = {}
    for point, description in manual.items():
        matching = [number for number, descriptions in occupied.items()
                    if descriptions == {description} and number not in used]
        if point in matching:
            number = point
        elif matching:
            number = min(matching)
        elif point > floor and point not in occupied and point not in used:
            number = point
        else:
            last += 1
            number = last
        resolved[point] = number
        used.add(number)
    return resolved


def _prepare_plan(client, project_id, board_name, issue_id, url, rows, points, *,
                  append_parent=None, request_id=None, point_numbers=None):
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError, ValidationError

    if not rows:
        raise redmine.RedmineError('В плане нет подзадач с выбранными исполнителями.')
    source = client.issue.get(issue_id).raw()
    if redmine.kris_change_points(redmine.kris_change_content(source)) != points:
        raise redmine.RedmineError('Содержание изменения в Redmine обновилось. Откройте план заново.')

    root = None
    if append_parent is not None:
        root = client.issue.get(append_parent).raw()
        if (root.get('id') != append_parent or root.get('parent')
                or (root.get('project') or {}).get('id') != project_id
                or str(issue_id) not in redmine.kris_ti_ids(root) or not root.get('subject')):
            raise redmine.RedmineError('Родительская КРИС_ТИ больше не связана с этой ТИ. Откройте карточку заново.')
        subject, edition, today = root['subject'], source_edition(source) or 1, date.today().isoformat()
        version = root.get('fixed_version') or {}
        if version.get('id'):
            version_id, version_name = version['id'], version.get('name') or ''
        else:
            priority = redmine.custom_field_values(source).get(redmine.SPPI_RELEASE_FIELD)
            version_id, version_name = target_version(client, project_id, priority, board_name)
    else:
        current_user = client.user.get('current').id
        subject, edition, today, priority, root_values = source_fields(client, source, current_user, url)
        version_id, version_name = target_version(client, project_id, priority, board_name)
    trackers = defaultdict(set)
    for tracker in client.tracker.all():
        trackers[tracker.name].add(tracker.id)
    required = {row['tracker'] for row in rows}
    if not root:
        required.add(ROOT_TRACKER)
    missing = sorted(name for name in required if len(trackers[name]) != 1)
    if missing:
        raise redmine.RedmineError('Redmine не вернул однозначные трекеры: ' + ', '.join(missing) + '.')
    tracker_ids = {name: next(iter(trackers[name])) for name in required}
    people = list(dict.fromkeys((row['name'], row['login']) for row in rows))
    assignees = assignee_ids(client, project_id, people)

    samples = list(root.get('custom_fields') or ()) if root else []
    if root is None:
        candidates = []
        namesakes = False
        for resource in client.issue.filter(project_id=project_id, status_id='*', parent_id='!*', subproject_id='!*'):
            issue = resource.raw()
            if issue.get('parent') or (issue.get('project') or {}).get('id', project_id) != project_id:
                continue
            samples.extend(issue.get('custom_fields') or ())
            links = redmine.kris_ti_ids(issue)
            if str(issue_id) in links:
                candidates.append(issue)
            elif (not links and issue.get('subject') == subject
                  and (issue.get('fixed_version') or {}).get('id') == version_id
                  and (issue.get('tracker') or {}).get('id') == tracker_ids[ROOT_TRACKER]):
                namesakes = True
        matching = [issue for issue in candidates if (issue.get('fixed_version') or {}).get('id') == version_id
                    and (issue.get('tracker') or {}).get('id') == tracker_ids[ROOT_TRACKER]]
        if len(matching) > 1 or (not matching and candidates):
            raise redmine.RedmineError('Для этой ТИ уже есть КРИС_ТИ. Проверьте её версию, трекер и связь в Redmine.')
        if not matching and namesakes:
            raise redmine.RedmineError('Найдена КРИС_ТИ с тем же названием. Проверьте поле «Расположение ТИ».')
        root = matching[0] if matching else None
    root_id = root['id'] if root else None
    if root:
        subject = root.get('subject') or subject

    try:
        project = client.project.get(project_id, include='issue_custom_fields,trackers').raw()
    except (ForbiddenError, ResourceNotFoundError, ValidationError):
        project = {}
    if project.get('trackers'):
        available = {tracker.get('id') for tracker in project['trackers']}
        unavailable = sorted(name for name, uid in tracker_ids.items() if uid not in available)
        if unavailable:
            raise redmine.RedmineError('В проекте КРИС_ТИ недоступны трекеры: ' + ', '.join(unavailable) + '.')
    special = any(row['component'] != 'Приложение' for row in rows)
    names = CHILD_FIELDS if root else ROOT_FIELDS + CHILD_FIELDS
    if special:
        names += ('Компонент ТИ',)
    ids = field_ids(client, project_id, names, project.get('issue_custom_fields') or (), samples)
    children = []
    existing = defaultdict(list)
    if root:
        for resource in client.issue.filter(project_id=project_id, parent_id=root_id, status_id='*'):
            data = resource.raw()
            if (data.get('parent') or {}).get('id') == root_id:
                children.append(data)
                existing[(data.get('subject'), (data.get('tracker') or {}).get('id'))].append(data['id'])
    after = sum(bool(point['component']) for point in points) if append_parent is not None else None
    if point_numbers is None:
        point_numbers = manual_point_numbers(rows, children, subject, after=after, request_id=request_id)
    tasks = []
    for row in rows:
        tracker, point = row['tracker'], row['point']
        point = point_numbers.get(point, point)
        title = f'{subject} п.{point} {TITLE_ENDINGS[tracker]}'
        values = {'Приложение': point, 'Редакция ТИ': edition}
        if row['component'] != 'Приложение':
            values['Компонент ТИ'] = row['component']
        if len(title) > redmine.KRIS_TITLE_LIMIT:
            raise redmine.RedmineError('Название подзадачи КРИС_ТИ превышает 255 символов.')
        payload = dict(project_id=project_id, subject=title, tracker_id=tracker_ids[tracker],
                       fixed_version_id=version_id, assigned_to_id=assignees[row['name'], row['login']],
                       due_date=today if tracker == 'КРИС_ДОК_Р' else None,
                       custom_fields=[{'id': ids[name], 'value': value} for name, value in values.items()])
        tasks.append((point, tracker, payload))

    parent = None
    if not root:
        fields = [{'id': ids[name], 'value': value} for name, value in root_values.items()]
        fields.append({'id': 43, 'value': '+'})
        parent = dict(project_id=project_id, subject=subject, tracker_id=tracker_ids[ROOT_TRACKER],
                      assigned_to_id=current_user, fixed_version_id=version_id, custom_fields=fields)

    planned = []
    for (point, tracker, payload), row in zip(tasks, rows):
        matches = existing[payload['subject'], payload['tracker_id']]
        if len(matches) > 1:
            raise redmine.RedmineError(f'Найдено несколько подзадач «{payload["subject"]}».')
        planned.append(dict(point=point, tracker=tracker, payload=payload, assignee=row['name'],
                            existing_id=matches[0] if matches else None))
    approvals = [task for task in planned if not task['existing_id'] and task['tracker'] in APPROVAL_TRACKERS]
    if approvals:
        status_ids = {entry['id'] for status in client.issue_status.all() if (entry := status.raw()).get('id')
                      and redmine.status_key(entry.get('name') or '') == redmine.status_key(APPROVAL_STATUS)}
        if len(status_ids) != 1:
            raise redmine.RedmineError(f'Redmine не вернул однозначный статус «{APPROVAL_STATUS}».')
        status_id = status_ids.pop()
        for task in approvals:
            task['payload']['status_id'] = status_id
            task['status_name'] = APPROVAL_STATUS
    return dict(project_id=project_id, project_name=project.get('name') or '', version_id=version_id, version_name=version_name,
                root_id=root_id, root_subject=subject, parent=parent, tasks=planned, point_numbers=point_numbers)


def review_plan(client, project_id, board_name, issue_id, url, rows, points, *,
                append_parent=None, request_id=None, point_numbers=None):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError, ValidationError

    try:
        return _prepare_plan(client, project_id, board_name, issue_id, url, rows, points,
                             append_parent=append_parent, request_id=request_id, point_numbers=point_numbers)
    except AuthError:
        raise redmine.RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except redmine.RedmineError:
        raise
    except ValidationError as error:
        raise redmine.RedmineError(str(error)) from None
    except (ForbiddenError, ResourceNotFoundError):
        raise redmine.RedmineError('Redmine не предоставил данные проекта для предварительной проверки.') from None
    except Exception:
        raise redmine.RedmineError('Не удалось получить план задач из Redmine.') from None


def create_plan(client, project_id, board_name, issue_id, url, rows, points, *, reviewed, **options):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError, ValidationError

    root_id = None
    created = 0
    stage = 'подготовка плана'
    try:
        if reviewed is None:
            raise redmine.RedmineError('Сначала подтвердите список задач.')
        current = review_plan(client, project_id, board_name, issue_id, url, rows, points, **options)
        if current != reviewed:
            raise redmine.RedmineError('План изменился в Redmine. Проверьте обновлённый список и подтвердите его заново.')
        root_id = current['root_id']
        existing_root = bool(root_id)
        version_id = current['version_id']
        if payload := current['parent']:
            stage = 'создание родительской задачи'
            parent = client.issue.create(**payload)
            root_id = parent.id
            stage = 'проверка родительской задачи'
            confirmed = confirm_custom_fields(client, root_id, parent.raw(), payload['custom_fields'][:-1])
            if not confirmed.get('tracker') or not confirmed.get('fixed_version'):
                confirmed = client.issue.get(root_id).raw()
            if ((confirmed.get('tracker') or {}).get('id') != payload['tracker_id']
                    or (confirmed.get('fixed_version') or {}).get('id') != version_id
                    or str(issue_id) not in redmine.kris_ti_ids(confirmed)):
                raise redmine.RedmineError('Redmine не подтвердил трекер, версию или поле «Расположение ТИ».')

        children = defaultdict(dict)
        for task in current['tasks']:
            point, tracker, payload = task['point'], task['tracker'], task['payload']
            stage = f'пункт {point}, трекер {tracker}'
            existing_id = task['existing_id']
            if existing_id:
                child_id = existing_id
                child = client.issue.get(child_id).raw()
            else:
                resource = client.issue.create(parent_issue_id=root_id, **payload)
                child_id, child = resource.id, resource.raw()
                created += 1
            confirmed = confirm_custom_fields(client, child_id, child, payload['custom_fields'], existing=bool(existing_id))
            if status_id := payload.get('status_id'):
                if (confirmed.get('status') or {}).get('id') != status_id:
                    confirmed = client.issue.get(child_id).raw()
                if (confirmed.get('status') or {}).get('id') != status_id:
                    stage = f'подзадача #{child_id}, статус «{APPROVAL_STATUS}»'
                    client.issue.update(child_id, status_id=status_id)
                    confirmed = client.issue.get(child_id).raw()
                    if (confirmed.get('status') or {}).get('id') != status_id:
                        raise redmine.RedmineError(f'Redmine не применил статус «{APPROVAL_STATUS}».')
            if ((confirmed.get('assigned_to') or {}).get('id') != payload['assigned_to_id']
                    or (confirmed.get('fixed_version') or {}).get('id') != version_id):
                confirmed = client.issue.get(child_id).raw()
                if (confirmed.get('fixed_version') or {}).get('id') != version_id:
                    raise redmine.RedmineError(f'В подзадаче #{child_id} указана другая версия.')
                if (confirmed.get('assigned_to') or {}).get('id') != payload['assigned_to_id']:
                    raise redmine.RedmineError(f'В подзадаче #{child_id} назначен другой исполнитель '
                                               'или поле «Назначена» пустое. Проверьте задачу в Redmine.')
            children[point][tracker] = child_id

        stage = 'создание зависимостей между подзадачами'
        for group in children.values():
            for follower, predecessor in DEPENDENCIES:
                if follower not in group or predecessor not in group:
                    continue
                after, before = group[follower], group[predecessor]
                if existing_root:
                    relations = (relation.raw() for relation in client.issue_relation.filter(issue_id=after))
                    if any((entry.get('issue_id'), entry.get('issue_to_id'), entry.get('relation_type')) in
                           ((after, before, 'follows'), (before, after, 'precedes')) for entry in relations):
                        continue
                client.issue_relation.create(issue_id=after, issue_to_id=before, relation_type='follows')
        return root_id, created, ''
    except AuthError:
        raise redmine.RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except (ValidationError, redmine.RedmineError) as error:
        reason = str(error)
    except (ForbiddenError, ResourceNotFoundError):
        reason = 'Проверьте права Redmine и доступность проекта, его участников и полей.'
    except Exception:
        reason = 'Redmine не подтвердил запрос. Повторите отправку, чтобы проверить уже созданные задачи.'
    if root_id:
        return root_id, created, f'КРИС_ТИ #{root_id}, новых подзадач: {created} · {stage}. {reason}'
    return root_id, created, f'КРИС_ТИ · {stage}. {reason}'
