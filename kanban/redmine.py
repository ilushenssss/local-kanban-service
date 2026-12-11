"""Redmine access through the current TeamSync session."""
from datetime import date
from html import unescape
from itertools import chain
import re
from urllib.parse import urlsplit

from .bugzilla import TI_NUMBER_SUFFIX, TI_PREFIX, reference_numbers


class RedmineError(ValueError):
    pass


class RedmineAuthError(RedmineError):
    pass


def validate_url(url):
    try:
        parts = urlsplit(url)
        valid = (parts.scheme in ('http', 'https') and parts.hostname and '@' not in parts.netloc
                 and not parts.query and not parts.fragment and not any(ch.isspace() for ch in url)
                 and parts.port != 0)
    except ValueError:
        valid = False
    if not valid:
        raise RedmineError('Укажите адрес Redmine с http:// или https:// без учётных данных.')


def connect(url, login, password):
    validate_url(url)
    try:
        from redminelib import Redmine
        from redminelib.engines import SyncEngine
        from redminelib.exceptions import AuthError
    except ImportError:
        raise RedmineError('Установите компоненты из requirements/redmine.txt.') from None

    class RequestEngine(SyncEngine):
        @staticmethod
        def construct_request_kwargs(method, headers, params, data):
            options = SyncEngine.construct_request_kwargs(method, headers, params, data)
            return dict(options, timeout=(5, 10), allow_redirects=False)

    try:
        client = Redmine(url.rstrip('/'), username=login, password=password,
                         engine=RequestEngine)
        client.auth()
    except AuthError:
        raise RedmineAuthError('Redmine не принял логин или пароль.') from None
    except Exception:
        raise RedmineError('Не удалось подключиться к Redmine. Проверьте адрес, соединение и доступ к API.') from None
    return client


APPROVAL_COLORS = {
    'нет': 'red',
    'на согласовании': 'red',
    'есть замечания': 'yellow',
    'да': 'green',
}
DEPARTMENT_PREFIX = re.compile(r'\bТИ\s+согласовано\s+со?(?=\s|[:–—-]|$)(?:\s+отд\.)?', re.IGNORECASE)
CZ_APPROVAL_FIELD = 'ТИ согласовано с отд.ЦЗ'


def department_approvals(fields):
    approvals = []
    for field in fields:
        if not isinstance(field, dict):
            continue
        name, value = field.get('name'), field.get('value')
        if not isinstance(name, str) or not isinstance(value, str):
            continue
        match = DEPARTMENT_PREFIX.search(name)
        if match and status_key(value) in APPROVAL_COLORS:
            department = name[match.end():].strip().lstrip(':–—-').strip()
            if department:
                approvals.append({'department': department, 'status': value.strip()})
    return approvals


BASIS_NUMBER = re.compile(r'ТИ\(200\)-[0-9]{4}-[0-9]{2}', re.IGNORECASE)


def basis_number(value):
    match = BASIS_NUMBER.match(value)
    return match.group().upper() if match else None


def basis_tone(status):
    if not status:
        return 'neutral'
    return 'green' if status_key(status) == 'ти утверждено' else 'red'


CHECK_SHEET_FIELD = 'Лист проверки оформлен?'
BUG_REFERENCE_SEPARATOR = re.compile(r'[,，﹐、､،\r\n\x85\u2028\u2029]+')
SINGLE_BUG_REFERENCE = re.compile(r'(?:(?:bz|bug|баг)\s*)?\s*[#№]?\s*[0-9]+', re.IGNORECASE)


def bug_reference_values(value):
    values = value if isinstance(value, list) else [value]
    parts = (part.strip() for entry in values if isinstance(entry, str) or type(entry) is int
             for part in BUG_REFERENCE_SEPARATOR.split(unescape(str(entry))) if part.strip())
    references, seen = [], set()
    for part in parts:
        numbers = reference_numbers(part)
        if not numbers:
            references.append(part)
        elif len(numbers) == 1 and SINGLE_BUG_REFERENCE.fullmatch(part):
            if numbers[0] not in seen:
                references.append(part)
        else:
            references.extend(number for number in numbers if number not in seen)
        seen.update(numbers)
    return references


TI_BUG_FIELD = '№ bz'


def issue_references(fields):
    names = {'основание для открытия ти': 'basis', status_key(TI_BUG_FIELD): 'bugs'}
    references = {}
    for field in fields:
        if not isinstance(field, dict):
            continue
        name, value = field.get('name'), field.get('value')
        if not isinstance(name, str):
            continue
        name = status_key(name)
        if name == CHECK_SHEET_FIELD.casefold():
            answer = {'1': 'Да', '0': 'Нет', 'да': 'Да', 'нет': 'Нет'}.get(status_key(str(value)))
            if answer:
                references['check_sheet'] = answer
            continue
        key = names.get(name)
        if key == 'bugs':
            references[key] = bug_reference_values(value)
        elif key == 'basis' and isinstance(value, str):
            parts = re.split(r'[,\r\n]+', value)
            references[key] = [basis_number(part) or part for raw in parts if (part := raw.strip())]
    return references


def read_basis_statuses(client, project_id, numbers, *, cache=None):
    from redminelib.exceptions import AuthError

    statuses = dict.fromkeys(numbers)
    pending = set(statuses)
    try:
        candidates = project_issues(client, project_id, cache, status_id='*')
        for issue in candidates:
            fields = issue.raw()
            for field in fields.get('custom_fields') or []:
                if status_key(field.get('name') or '') != 'регистрационный номер_лпив':
                    continue
                linked = pending.intersection(number.upper() for number in BASIS_NUMBER.findall(str(field.get('value') or '')))
                if linked:
                    status = (fields.get('status') or {}).get('name')
                    if not status:
                        raise RedmineError('Redmine не вернул статус задачи.')
                    statuses.update(dict.fromkeys(linked, status))
                    pending.difference_update(linked)
            if not pending:
                break
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except Exception:
        raise RedmineError('Не удалось проверить основания в проекте Redmine #{}.'.format(project_id)) from None
    return statuses


def with_basis_statuses(references, project, statuses):
    matches = {number: statuses[number] for number in references.get('basis', []) if number in statuses}
    return dict(references, basis_project=project, basis_statuses=matches) if matches else references


def custom_field_values(data):
    return {status_key(field['name']): field.get('value')
            for field in data.get('custom_fields') or [] if field.get('name')}


SPPI_RELEASE_FIELD = 'приоритет реализации'


def resource_ids(value):
    values = value if isinstance(value, list) else [value]
    for raw in values:
        key = str(raw).strip()
        if key.isascii() and key.isdecimal() and int(key) > 0:
            yield int(key)


def version_names_for(client, value, cache):
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError

    for version_id in resource_ids(value):
        if version_id not in cache:
            try:
                cache[version_id] = client.version.get(version_id).name
            except (ForbiddenError, ResourceNotFoundError):
                cache[version_id] = None
        if cache[version_id]:
            yield cache[version_id]


def ti_is_closed(status):
    return status_key(status or '') == 'ти закрыто'


def project_issues(client, project_id, cache, **filters):
    if cache is None:
        return client.issue.filter(project_id=project_id, **filters)
    if project_id not in cache:
        cache[project_id] = list(client.issue.filter(project_id=project_id, **filters))
    return cache[project_id]


def sppi_family(client, root, prefetched, children_by_parent, missing_children):
    """Yield full Redmine tasks and their parent IDs, starting at the root."""
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError

    linked_root = isinstance(root, int)
    root_id = root if linked_root else root.id
    try:
        full_root = prefetched.get(root_id) or client.issue.get(root_id, include='children')
        data = full_root.raw() if linked_root else dict(root.raw(), **full_root.raw())
    except (ForbiddenError, ResourceNotFoundError):
        return
    yield root_id, data, None
    seen = {root_id}

    def children_of(parent_id, parent, *, check_missing=False):
        inline = parent.get('children') or ()
        children = {child['id']: child for child in inline}
        children.update(children_by_parent.get(parent_id, {}))
        if check_missing and not inline:
            children.update(missing_children(parent_id, parent))
        return [(parent_id, child) for child in reversed(tuple(children.values()))]

    pending = children_of(root_id, data, check_missing=True)
    while pending:
        parent_id, child = pending.pop()
        child_id = child['id']
        if child_id in seen:
            continue
        seen.add(child_id)
        try:
            full_child = prefetched.get(child_id) or client.issue.get(child_id, include='children')
            child = dict(child, **full_child.raw())
        except (ForbiddenError, ResourceNotFoundError):
            pending.extend(children_of(child_id, child))
            continue
        actual_parent = (child.get('parent') or {}).get('id')
        if actual_parent not in (None, parent_id):
            continue
        if actual_parent is None:
            child['parent'] = {'id': parent_id}
        yield child_id, child, parent_id
        pending.extend(children_of(child_id, child))


def sppi_release_filter(client, project_id, board_key, versions):
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError, ValidationError

    def field_ids(fields):
        return {field_id for field in fields if status_key(field.get('name') or '') == SPPI_RELEASE_FIELD
                for field_id in resource_ids(field.get('id'))}

    try:
        project = client.project.get(project_id, include='issue_custom_fields').raw()
        fields = project.get('issue_custom_fields')
    except (ForbiddenError, ResourceNotFoundError, ValidationError):
        fields = None
    ids = field_ids(fields) if isinstance(fields, list) else set()
    if not ids:
        sample = client.issue.filter(project_id=project_id, status_id='*', limit=10)
        ids = field_ids(field for issue in sample for field in issue.raw().get('custom_fields') or ())
    if len(ids) != 1:
        return None, 'Redmine не вернул однозначный ID поля «Приоритет реализации».'

    try:
        versions.update((version.id, version.name) for version in client.version.filter(project_id=project_id))
    except (ForbiddenError, ResourceNotFoundError):
        return None, 'Redmine не предоставил версии проекта СППИ.'
    matching = {number for number, name in versions.items() if board_key in status_key(name)}
    if not matching:
        return None, 'В списке версий СППИ не найдена версия для этой доски.'
    return (ids.pop(), matching), ''


def sppi_filtered_roots(client, project_id, release_filter, prefetched, children_by_parent):
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError, ValidationError

    field_id, versions = release_filter
    query = {f'cf_{field_id}': '|'.join(map(str, sorted(versions)))}
    candidates = {}
    try:
        for issue in client.issue.filter(project_id=project_id, status_id='*', subproject_id='!*', **query):
            data = issue.raw()
            if (data.get('project') or {}).get('id', project_id) != project_id:
                continue
            release = custom_field_values(data).get(SPPI_RELEASE_FIELD)
            if versions.isdisjoint(resource_ids(release)):
                return None
            candidates[issue.id] = issue
    except (ForbiddenError, ResourceNotFoundError, ValidationError):
        return None

    for issue_id, issue in candidates.items():
        data = issue.raw()
        parent_id = (data.get('parent') or {}).get('id')
        if parent_id:
            children_by_parent.setdefault(parent_id, {})[issue_id] = dict(data, id=issue_id)

    roots, root_by_issue = {}, {}
    for issue in candidates.values():
        path = set()
        while issue.id not in root_by_issue and issue.id not in path:
            path.add(issue.id)
            parent_id = (issue.raw().get('parent') or {}).get('id')
            if not parent_id:
                break
            parent = candidates.get(parent_id) or prefetched.get(parent_id)
            if parent is None:
                try:
                    parent = client.issue.get(parent_id, include='children')
                except (ForbiddenError, ResourceNotFoundError):
                    break
                prefetched[parent_id] = parent
            if (parent.raw().get('project') or {}).get('id', project_id) != project_id:
                break
            issue = parent
        root = root_by_issue.get(issue.id, issue)
        root_by_issue.update(dict.fromkeys(path, root))
        roots[root.id] = root
    return roots.values()


def sppi_children_by_parent(client, project_id, parent_id):
    children = {}
    for issue in client.issue.filter(project_id=project_id, parent_id=parent_id, status_id='*', subproject_id='!*'):
        data = issue.raw()
        if ((data.get('parent') or {}).get('id') == parent_id
                and (data.get('project') or {}).get('id', project_id) == project_id):
            children[issue.id] = dict(data, id=issue.id)
    return children


def summary_fields(data):
    assignee = data.get('assigned_to') or {}
    return {'created_at': data.get('created_on'), 'updated_at': data.get('updated_on'),
            'assignee_id': assignee.get('id'), 'assignee': assignee.get('name')}


def read_person(client, user_id):
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError

    try:
        return client.user.get(user_id).raw()
    except (ForbiddenError, ResourceNotFoundError):
        return {}


def iter_sppi_issues(client, project_id, board, employees, *, on_issue=None, summary=None, on_fallback=None,
                    linked_ids=()):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError, ValidationError

    board_key = status_key(board)
    employee_keys = {status_key(name) for name in employees}
    people, versions = {}, {}
    if not board_key or (not employee_keys and summary is None and not linked_ids):
        return
    try:
        prefetched, children_by_parent = {}, {}
        release_filter, fallback = sppi_release_filter(client, project_id, board_key, versions)
        roots = sppi_filtered_roots(client, project_id, release_filter, prefetched, children_by_parent) if release_filter else None
        unfiltered = roots is None
        if unfiltered:
            if on_fallback:
                reason = fallback or 'Redmine не применил фильтр «Приоритет реализации».'
                on_fallback(reason + ' Выполнен поиск по всему проекту СППИ.')
            roots = client.issue.filter(project_id=project_id, status_id='*', parent_id='!*')
        matching = set()

        def missing_children(parent_id, data):
            if parent_id not in matching:
                return {}
            source = (data.get('project') or {}).get('id') or project_id
            try:
                return sppi_children_by_parent(client, source, parent_id)
            except (ForbiddenError, ResourceNotFoundError, ValidationError):
                if on_fallback:
                    on_fallback(f'Redmine не разрешил поиск редакций по родителю #{parent_id}.')
                return {}

        for issue in chain(roots, linked_ids):
            linked_root = isinstance(issue, int)
            if linked_root and issue in matching:
                continue
            if not linked_root and unfiltered and issue.raw().get('parent'):
                continue
            family_statuses = {}
            summary_family = set()
            family_project = project_id
            for issue_id, data, parent_id in sppi_family(client, issue, prefetched, children_by_parent, missing_children):
                status = (data.get('status') or {}).get('name') or ''
                source = (data.get('project') or {}).get('id')
                if linked_root and parent_id is None:
                    family_project = source or project_id
                if source is not None and source != family_project:
                    continue
                parent_status = family_statuses.get(parent_id)
                if parent_status is not None:
                    family_statuses[issue_id] = parent_status
                closed = ti_is_closed(status)
                if issue_id in matching:
                    family_statuses[issue_id] = parent_status if parent_status is not None else status
                    continue
                if closed and summary is None:
                    continue
                fields = custom_field_values(data)
                responsible = list(resource_ids(fields.get('ответственный за выпуск ти')))
                version_labels = list(dict.fromkeys(
                    version_names_for(client, fields.get(SPPI_RELEASE_FIELD), versions)))
                release_matches = any(board_key in status_key(name) for name in version_labels)
                if summary is not None and family_project == project_id and (release_matches or parent_id in summary_family):
                    summary_family.add(issue_id)
                    summary[str(issue_id)] = dict(summary_fields(data), status=status)
                if closed:
                    continue
                for user_id in responsible:
                    if user_id in people:
                        continue
                    person = read_person(client, user_id)
                    first, last = person.get('firstname') or '', person.get('lastname') or ''
                    names = (person.get('login') or '', person.get('name') or '', f'{first} {last}', f'{last} {first}')
                    label = names[2].strip() or names[1] or names[0] or '#{} (имя недоступно)'.format(user_id)
                    people[user_id] = label, any(status_key(name) in employee_keys for name in names)
                if on_issue is not None:
                    owners = ', '.join(dict.fromkeys(people[user_id][0] for user_id in responsible)) or '—'
                    names = ', '.join(version_labels) or '—'
                    on_issue('#{} · Ответственный: {} · Версия: {}'.format(issue_id, owners, names))
                own_match = release_matches and any(people[user_id][1] for user_id in responsible)
                if parent_status is not None or own_match or (linked_root and parent_id is None):
                    matching.add(issue_id)
                    family_statuses[issue_id] = status if parent_status is None else parent_status
                    yield issue_id, data, parent_status
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except Exception:
        raise RedmineError('Не удалось прочитать задачи СППИ в проекте Redmine #{}.'.format(project_id)) from None


def identification_number(fields, subject):
    number = BASIS_NUMBER.search(str(fields.get('регистрационный номер_лпив') or '')) or BASIS_NUMBER.search(subject)
    return number.group().upper() if number else None


def identification_card(client, data, version_names):
    fields = custom_field_values(data)
    approval = fields.get('ти согласовано с отд.цз', fields.get('ти согласовано с отд. цз', 'Не требуется'))
    approval = str(approval or '').strip()
    subject = data.get('subject') or ''
    number = identification_number(fields, subject)
    if not number or status_key(approval) == 'не требуется':
        return None
    versions = list(dict.fromkeys(version_names_for(client, fields.get('приоритет реализации_лпив'), version_names)))
    status = (data.get('status') or {}).get('name') or ''
    return {'issue_id': data['id'], 'number': number, 'subject': subject if subject != number else '',
            'approval': approval, 'status': status, 'versions': versions}


def read_identification_card(client, project_id, previous):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError

    try:
        issue_id = previous.get('issue_id')
        if issue_id is None:
            matches = []
            for issue in client.issue.filter(project_id=project_id, status_id='*'):
                data = issue.raw()
                subject = data.get('subject') or ''
                if identification_number(custom_field_values(data), subject) == previous['number']:
                    matches.append(data)
            exact = [data for data in matches if data.get('subject') == (previous.get('subject') or previous['number'])]
            candidates = exact or matches
            if len(candidates) != 1:
                raise RedmineError('Не удалось однозначно определить задачу ИД. Обновите вкладку «ИД» целиком.')
            issue_id = candidates[0]['id']
        data = client.issue.get(issue_id).raw()
        if (data.get('project') or {}).get('id', project_id) != project_id:
            return None
        return identification_card(client, data, {})
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except (ForbiddenError, ResourceNotFoundError):
        raise RedmineError('Задача ИД не найдена или недоступна в Redmine.') from None
    except RedmineError:
        raise
    except Exception:
        raise RedmineError('Не удалось обновить карточку ИД из Redmine.') from None


def read_identification_cards(client, project_id):
    from redminelib.exceptions import AuthError

    cards = []
    version_names = {}
    try:
        for issue in client.issue.filter(project_id=project_id, status_id='*'):
            card = identification_card(client, issue.raw(), version_names)
            if card is not None:
                cards.append(card)
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except Exception:
        raise RedmineError('Не удалось загрузить ИД из проекта Redmine #{}.'.format(project_id)) from None
    return cards


def uot_name_key(value):
    words = re.sub(r'[‑–—]', '-', status_key(value or '').replace('ё', 'е')).split()
    if len(words) >= 2 and all(re.fullmatch(r'[а-я]+(?:-[а-я]+)*', word) for word in words):
        return tuple(sorted(words))
    return ()


def read_uot_issues(client, project_id):
    from redminelib.exceptions import AuthError

    tasks = {}
    relations = {}
    people = {}
    try:
        for issue in client.issue.filter(project_id=project_id, status_id='*', include='relations'):
            data = issue.raw()
            if (data.get('project') or {}).get('id') != project_id:
                continue
            status = (data.get('status') or {}).get('name') or ''
            if uot_cancelled(status):
                continue
            assignee = data.get('assigned_to') or {}
            assignee_id = assignee.get('id')
            if not assignee_id:
                continue
            if assignee_id not in people:
                people[assignee_id] = read_person(client, assignee_id)
            person = people[assignee_id]
            first, last = person.get('firstname') or '', person.get('lastname') or ''
            name = f'{first} {last}'.strip() if first and last else person.get('name') or ''
            assignee_label = assignee.get('name') or ''
            if person and not uot_name_key(name) and uot_name_key(assignee_label):
                name = assignee_label
            tasks[data['id']] = {
                'id': data['id'], 'assignee_id': assignee_id, 'name': name, 'assignee_label': assignee_label,
                'title': data.get('subject') or '', 'status': status,
                'due_date': data.get('due_date') or '',
                'priority': (data.get('priority') or {}).get('name') or '',
                'closed_at': data.get('closed_on') or '',
                'details': {
                    'description': data.get('description') or '',
                    'project': data['project'].get('name') or '',
                    'tracker': (data.get('tracker') or {}).get('name') or '',
                    'author': (data.get('author') or {}).get('name') or '',
                    'start_date': data.get('start_date') or '',
                    'created_at': data.get('created_on') or '',
                    'updated_at': data.get('updated_on') or '',
                    'progress': data.get('done_ratio'),
                },
            }
            if 'relations' in data:
                relations[data['id']] = data['relations'] or []
        link_uot_issues(client, tasks, relations)
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except RedmineError:
        raise
    except Exception:
        raise RedmineError('Не удалось загрузить задачи УОТ. Проверьте подключение и доступ к проекту Redmine.') from None
    return sorted(tasks.values(), key=lambda task: task['id'], reverse=True)


TI_LOCATION_FIELD = 'расположение ти'
KRIS_TITLE_LIMIT = 255
KRIS_CHANGE_FIELD = 'содержание изменения'
KRIS_CHANGE_POINT = re.compile(r'^\s*(?:(?:п\.\s*)?(?:\(\d+(?:\.\d+)*\)|\d+(?:\.\d+)*[.)]|\d+(?:\.\d+)+)'
                               r'|[-–—•]|[#*]+)(?=\s|$)', re.IGNORECASE)
KRIS_ATTACHMENT = re.compile(r'\bприл\.|\bприложен[а-яё]*\b', re.IGNORECASE)
KRIS_BD_PIV = re.compile(r'\bБД\s+ПИВ\b', re.IGNORECASE)
KRIS_SOK = re.compile(r'\bСОК\b', re.IGNORECASE)
KRIS_FPO = re.compile(r'\bФПО\s+(.+?)(?=\s+в\s+части\b|[,:;]|$)', re.IGNORECASE)


def kris_change_content(issue):
    value = custom_field_values(issue).get(KRIS_CHANGE_FIELD)
    if isinstance(value, str) and value.strip():
        return value
    description = issue.get('description') or ''
    heading = re.search(r'^\s*(?:h[1-6]\.\s+|#{1,6}\s+)?\*{0,2}Содержание изменения\*{0,2}[ \t]*[:.]?[ \t]*',
                        description, re.IGNORECASE | re.MULTILINE)
    if heading is None:
        return ''
    return re.split(r'^\s*(?:h[1-6]\.\s+|#{2,6}\s+\S|\*{0,2}(?:Основание(?: для открытия ТИ)?|'
                    r'Причина изменения|Примечание)\*{0,2}[ \t]*:)', description[heading.end():],
                    maxsplit=1, flags=re.IGNORECASE | re.MULTILINE)[0]


def kris_change_points(text):
    text = re.sub(r'<li\b[^>]*>', '\n- ', text, flags=re.IGNORECASE)
    text = re.sub(r'<br\s*/?>|</li>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'</(?:p|div)>', '\n\n', text, flags=re.IGNORECASE)
    text = unescape(re.sub(r'</?(?:p|div|ul|ol|strong|em|span|b|i|a)\b[^>]*>', '', text, flags=re.IGNORECASE))
    lines = text.splitlines()
    groups = []
    if any(KRIS_CHANGE_POINT.match(line) for line in lines):
        for line in lines:
            if KRIS_CHANGE_POINT.match(line):
                groups.append([line])
            elif groups:
                groups[-1].append(line)
        points = (' '.join(' '.join(group).split()) for group in groups)
    else:
        points = (' '.join(paragraph.split()) for paragraph in re.split(r'\n[ \t]*\n', '\n'.join(lines)))
    result = []
    for point in points:
        if point:
            attachment = bool(KRIS_ATTACHMENT.search(point))
            bd_piv = bool(KRIS_BD_PIV.search(point))
            sok = attachment and bool(KRIS_SOK.search(point))
            component = 'БД ПИВ' if bd_piv else 'СОК' if sok else 'Приложение' if attachment else None
            result.append({'text': point, 'attachment': attachment, 'bd_piv': bd_piv, 'sok': sok, 'component': component})
    return result


def read_kris_creation_preview(client, issue_id):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError

    try:
        issue = client.issue.get(issue_id).raw()
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except (ForbiddenError, ResourceNotFoundError):
        raise RedmineError(f'ТИ #{issue_id} не найдена или недоступна в Redmine.') from None
    except Exception:
        raise RedmineError(f'Не удалось загрузить ТИ #{issue_id} из Redmine.') from None

    title = ' '.join((issue.get('subject') or '').split())
    match = KRIS_FPO.search(title)
    content = kris_change_content(issue)
    return {'title': title, 'fpo': match[1].strip() if match else '', 'has_content': bool(content.strip()),
            'points': kris_change_points(content)}


def kris_ti_ids(issue):
    numbers = set()
    for field in issue.get('custom_fields') or []:
        if status_key(field.get('name') or '') != TI_LOCATION_FIELD:
            continue
        value = re.split(r'^\s*SVN\s*-', str(field.get('value') or ''), flags=re.MULTILINE | re.IGNORECASE)[0]
        links = re.findall(r'(?:/issues/|#)\s*([0-9]+)\b', value)
        if not links:
            links = re.findall(r'[0-9]+', value)
        numbers.update(links)
    return numbers


def find_kris_issues(client, issue_ids, project_id, *, cache=None):
    pending = {str(issue_id) for issue_id in issue_ids}
    matches = {}
    if not pending:
        return matches
    candidates = project_issues(client, project_id, cache, status_id='open', parent_id='!*')
    for candidate in candidates:
        linked = pending.intersection(kris_ti_ids(candidate.raw()))
        for issue_id in linked:
            matches[int(issue_id)] = candidate.id
        pending.difference_update(linked)
        if not pending:
            break
    return matches


def create_kris_issue(client, project_id, ti_id, title, *, parent_id=None, add_child=False):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError, ValidationError

    title = title.strip()
    if not 1 <= len(title) <= KRIS_TITLE_LIMIT:
        raise RedmineError(f'Введите название задачи длиной до {KRIS_TITLE_LIMIT} символов.')

    def location_ids(fields):
        return {field_id for field in fields or () if status_key(field.get('name') or '') == TI_LOCATION_FIELD
                for field_id in resource_ids(field.get('id'))}

    try:
        if parent_id:
            parent = client.issue.get(parent_id).raw()
            if ((parent.get('project') or {}).get('id') != project_id or parent.get('parent')
                    or str(ti_id) not in kris_ti_ids(parent)):
                raise RedmineError('Родительская задача КРИС_ТИ больше не связана с этой ТИ. Обновите карточку.')
            if not add_child:
                return parent_id, None
            child = client.issue.create(project_id=project_id, parent_issue_id=parent_id, subject=title)
            return parent_id, child.id

        matches, sampled_fields = set(), set()
        for issue in client.issue.filter(project_id=project_id, status_id='*', parent_id='!*', subproject_id='!*'):
            data = issue.raw()
            if data.get('parent') or (data.get('project') or {}).get('id', project_id) != project_id:
                continue
            sampled_fields.update(location_ids(data.get('custom_fields')))
            if str(ti_id) in kris_ti_ids(data):
                matches.add(issue.id)
        if len(matches) > 1:
            raise RedmineError('В Redmine найдено несколько КРИС_ТИ для этой ТИ. Проверьте связи задач.')
        if matches:
            return matches.pop(), None

        try:
            project = client.project.get(project_id, include='issue_custom_fields').raw()
            fields = location_ids(project.get('issue_custom_fields')) or sampled_fields
        except (ForbiddenError, ResourceNotFoundError, ValidationError):
            fields = sampled_fields
        if len(fields) != 1:
            raise RedmineError('Redmine не вернул однозначный ID поля «Расположение ТИ» для проекта КРИС_ТИ.')
        parent = client.issue.create(project_id=project_id, subject=title,
                                     custom_fields=[{'id': fields.pop(), 'value': str(ti_id)}])
        return parent.id, parent.id
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except (ForbiddenError, ResourceNotFoundError):
        raise RedmineError('Redmine не разрешил создание КРИС_ТИ. Проверьте доступ к проекту.') from None
    except ValidationError as error:
        raise RedmineError(f'Redmine отклонил создание КРИС_ТИ. {error}') from None
    except RedmineError:
        raise
    except Exception:
        raise RedmineError('Не удалось подтвердить создание в Redmine. Проверьте задачи перед повтором.') from None


def coding_deadline(issue):
    try:
        due = date.fromisoformat(issue.get('due_date')).isoformat()
    except (TypeError, ValueError):
        due = None
    return {'subject': issue.get('subject') or '#{}'.format(issue['id']), 'due_date': due}


def kris_assignee_name(client, assignee, cache):
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError

    user_id = assignee.get('id')
    if user_id and user_id not in cache:
        try:
            user = client.user.get(user_id).raw()
        except (ForbiddenError, ResourceNotFoundError):
            user = {}
        cache[user_id] = ' '.join((user.get(key) or '').strip() for key in ('lastname', 'firstname')).strip()
    return cache.get(user_id) or assignee.get('name') or ''


def read_kris_children(client, parent_id, assignee_cache, *, parent=None):
    if parent is None:
        parent = client.issue.get(parent_id, include='children').raw()
    subject = (parent.get('subject') or '').strip()
    parent_title = ' '.join(subject.split())
    children = parent.get('children') or []
    done = total = 0
    coding = []
    subtasks = []
    for child in children:
        status = (child.get('status') or {}).get('name')
        if status_key(status or '') == 'действие не требуется':
            continue
        if not status or not child.get('subject') or 'assigned_to' not in child or 'due_date' not in child:
            child = dict(child, **client.issue.get(child['id']).raw())
            status = (child.get('status') or {}).get('name')
        if not status:
            raise RedmineError('Redmine не вернул статус подзадачи.')
        key = status_key(status)
        if key == 'действие не требуется':
            continue
        title = ' '.join((child.get('subject') or '').split())
        if parent_title and parent_title in title:
            title = title.replace(parent_title, '', 1).strip(' :–—·-')
        assignee = kris_assignee_name(client, child.get('assigned_to') or {}, assignee_cache)
        subtasks.append({'id': child['id'], 'title': title, 'assignee': assignee, 'status': status.strip(),
                         'due_date': child.get('due_date')})
        total += 1
        done += 'выполнено' in key
        if key == 'кодирование':
            coding.append(coding_deadline(child))
    parent_status = (parent.get('status') or {}).get('name') or ''
    if not coding and status_key(parent_status) == 'кодирование':
        coding.append(coding_deadline(parent))
    progress = {'parent_id': parent_id, 'done': done, 'total': total, 'subtasks': subtasks}
    if parent_status:
        progress['parent_status'] = parent_status
    if subject:
        progress['subject'] = subject
    if coding:
        progress['coding'] = coding
    return progress


def require_kris_subtask(client, data, issue_id, parent_id, role, field):
    if issue_id == parent_id or (data.get('parent') or {}).get('id') != parent_id:
        raise RedmineError('Подзадача больше не относится к этой КРИС_ТИ. Обновите карточку ТИ.')
    if role not in ('admin', 'manager'):
        assignee_id = (data.get('assigned_to') or {}).get('id')
        if not assignee_id or assignee_id != client.user.get('current').id:
            raise RedmineError(f'{field} может менять администратор, менеджер или назначенный исполнитель.')


def kris_due_date(client, issue_id, parent_id, role):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError

    try:
        data = client.issue.get(issue_id).raw()
        require_kris_subtask(client, data, issue_id, parent_id, role, 'Срок')
        return data.get('due_date') or None
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except (ForbiddenError, ResourceNotFoundError):
        raise RedmineError('Задача КРИС_ТИ не найдена или недоступна в Redmine.') from None
    except RedmineError:
        raise
    except Exception:
        raise RedmineError('Не удалось получить срок подзадачи КРИС_ТИ.') from None


def change_kris_due_date(client, ti_id, issue_id, parent_id, role, expected, due_date):
    change_kris_fields(client, ti_id, issue_id, parent_id, role, due=(expected, due_date))


def kris_transitions(client, data, keywords):
    current_id = (data.get('status') or {}).get('id')
    if not current_id:
        raise RedmineError('Redmine не вернул ID текущего статуса подзадачи КРИС_ТИ.')
    statuses = data.get('allowed_statuses')
    from_catalog = statuses is None
    if from_catalog:
        if keywords is None:
            raise RedmineError('Redmine не вернул разрешённые переходы. Добавьте kris_statuses.json рядом с main.pyw.')
        statuses = (status.raw() for status in client.issue_status.all())
    fragments = tuple(status_key(keyword) for keyword in keywords or ())
    options = {status['id']: status['name'] for status in statuses
               if status['id'] != current_id and (
                   not fragments or any(fragment in status_key(status['name']) for fragment in fragments))}
    return current_id, options, from_catalog


def kris_status_options(client, issue_id, parent_id, role, *, keywords=None, personal_only=False):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError

    try:
        data = client.issue.get(issue_id, include='allowed_statuses').raw()
        require_kris_subtask(client, data, issue_id, parent_id, role, 'Статус')
        current, options, from_catalog = kris_transitions(client, data, keywords)
        if personal_only:
            source = (data.get('status') or {}).get('name') or ''
            options = {uid: name for uid, name in options.items() if not is_manager_transition(source, name)}
        return current, options, from_catalog
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except (ForbiddenError, ResourceNotFoundError):
        raise RedmineError('Задача КРИС_ТИ не найдена или недоступна в Redmine.') from None
    except RedmineError:
        raise
    except Exception:
        raise RedmineError('Не удалось получить доступные статусы задачи КРИС_ТИ.') from None


def change_kris_status(client, ti_id, issue_id, parent_id, role, expected_status, status_id, *, keywords=None):
    change_kris_fields(client, ti_id, issue_id, parent_id, role, status=(expected_status, status_id), keywords=keywords)


def change_kris_fields(client, ti_id, issue_id, parent_id, role, *, status=None, due=None, keywords=None,
                       personal_only=False):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError, ValidationError

    try:
        issue = client.issue.get(issue_id, include='allowed_statuses') if status else client.issue.get(issue_id)
        data = issue.raw()
        require_kris_subtask(client, data, issue_id, parent_id, role, 'Статус и срок' if status else 'Срок')
        changes = {}
        if status:
            expected, desired_status = status
            if (data.get('status') or {}).get('id') != desired_status:
                current, options, _ = kris_transitions(client, data, keywords)
                actual = status_key(data['status'].get('name') or '') if isinstance(expected, str) else current
                baseline = status_key(expected) if isinstance(expected, str) else expected
                if actual != baseline or desired_status not in options:
                    raise RedmineError('Статус или допустимые переходы изменились. Выберите статус заново.')
                if personal_only and is_manager_transition(data['status'].get('name') or '', options[desired_status]):
                    raise RedmineError('Этот переход выполняется через менеджера КРИС_ТИ.')
                changes['status_id'] = desired_status
        if due:
            expected, desired_due = due
            desired_due = date.fromisoformat(desired_due).isoformat() if desired_due else None
            current = data.get('due_date') or None
            if current != desired_due:
                if current != expected:
                    raise RedmineError('Срок изменился в Redmine. Откройте календарь заново.')
                changes['due_date'] = desired_due or ''
        parent = client.issue.get(parent_id).raw()
        if str(ti_id) not in kris_ti_ids(parent):
            raise RedmineError('Связь КРИС_ТИ с этой ТИ изменилась. Обновите карточку ТИ.')
        if not changes:
            return
        if not client.issue.update(issue_id, **changes):
            raise RedmineError('Redmine не подтвердил изменение подзадачи.')
        saved = client.issue.get(issue_id).raw()
        if status and (saved.get('status') or {}).get('id') != desired_status:
            raise RedmineError('Redmine не применил выбранный статус.')
        if due and (saved.get('due_date') or None) != desired_due:
            raise RedmineError('Redmine не применил выбранный срок. Проверьте права на изменение поля.')
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново и проверьте изменения.') from None
    except (ForbiddenError, ResourceNotFoundError, ValidationError):
        raise RedmineError('Redmine отклонил изменения. Проверьте права и обязательные поля.') from None
    except RedmineError:
        raise
    except Exception:
        raise RedmineError('Redmine не подтвердил изменения. Проверьте подзадачу перед повтором.') from None


KRIS_NEW_STATUS = 'новая задача'
KRIS_CODING_STATUS = 'кодирование'
TI_CODING_COLUMNS = {'согласовано с рп', 'ти открыто'}
KRIS_CODING_TRACKER = 'КРИС_КОД_Р'


def is_manager_transition(source, target):
    return status_key(source) == KRIS_NEW_STATUS or status_key(target) == KRIS_CODING_STATUS


def kris_delegated_status_choices(client, statuses):
    from redminelib.exceptions import AuthError

    allow_all = all(status_key(status) == KRIS_NEW_STATUS for status in statuses)
    current = {status_key(status) for status in statuses}
    try:
        return {entry.id: entry.name for entry in client.issue_status.all()
                if (allow_all or status_key(entry.name) == KRIS_CODING_STATUS)
                and current != {status_key(entry.name)}}
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except Exception:
        raise RedmineError('Не удалось получить список статусов из Redmine.') from None


def change_kris_as_manager(client, ti_id, issue_id, parent_id, project_id, action, target_id, *,
                           due_date=None, ti_coding=False):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError, ValidationError

    try:
        parent = client.issue.get(parent_id).raw()
        if (parent.get('project') or {}).get('id') != project_id or str(ti_id) not in kris_ti_ids(parent):
            raise RedmineError('Связь КРИС_ТИ с этой ТИ или проектом изменилась.')
        issue = (client.issue.get(issue_id, include='allowed_statuses') if action == 'status'
                 else client.issue.get(issue_id)).raw()
        require_kris_subtask(client, issue, issue_id, parent_id, 'manager', 'Подзадачу')
        if (issue.get('project') or {}).get('id') != project_id:
            raise RedmineError('Подзадача больше не относится к проекту КРИС_ТИ.')
        if ti_coding and status_key((issue.get('tracker') or {}).get('name') or '') != status_key(KRIS_CODING_TRACKER):
            raise RedmineError('Подзадача больше не относится к трекеру КРИС_КОД_Р.')
        changes = {}
        if action == 'status':
            current = issue.get('status') or {}
            status = status_key(current.get('name') or '')
            target_status = status
            if current.get('id') != target_id:
                _, options, _ = kris_transitions(client, issue, ())
                if target_id not in options:
                    raise RedmineError('Redmine не разрешает переход в выбранный статус.')
                target_status = status_key(options[target_id])
                if status != KRIS_NEW_STATUS and target_status != KRIS_CODING_STATUS:
                    raise RedmineError('Через менеджера разрешены только переходы из «Новая задача» или в «Кодирование».')
                changes['status_id'] = target_id
            if ti_coding and target_status != KRIS_CODING_STATUS:
                raise RedmineError('Заявка на кодирование допускает только статус «Кодирование».')
            if target_status == KRIS_CODING_STATUS:
                if not due_date:
                    raise RedmineError('Укажите срок завершения для перехода в «Кодирование».')
                due_date = date.fromisoformat(due_date).isoformat()
                if 'status_id' in changes or ti_coding and issue.get('due_date') != due_date:
                    changes['due_date'] = due_date
                elif issue.get('due_date') != due_date:
                    raise RedmineError('Подзадача уже в «Кодировании». Срок можно изменить обычным способом.')
            elif due_date is not None:
                raise RedmineError('Срок доступен только при переходе в «Кодирование».')
            field = 'status'
        elif action == 'assign' and type(target_id) is int and target_id > 0 and due_date is None:
            field = 'assigned_to'
            if (issue.get(field) or {}).get('id') != target_id:
                changes['assigned_to_id'] = target_id
        else:
            raise RedmineError('Недопустимое изменение подзадачи КРИС_ТИ.')
        if not changes:
            return
        if not client.issue.update(issue_id, **changes):
            raise RedmineError('Redmine не подтвердил изменение подзадачи.')
        saved = client.issue.get(issue_id).raw()
        if (saved.get(field) or {}).get('id') != target_id or (
                due_date is not None and saved.get('due_date') != due_date):
            raise RedmineError('Redmine не подтвердил выбранное изменение подзадачи.')
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except (ForbiddenError, ResourceNotFoundError, ValidationError):
        raise RedmineError('Redmine отклонил изменение подзадачи. Проверьте права менеджера и настройки проекта.') from None
    except RedmineError:
        raise
    except Exception:
        raise RedmineError('Redmine не подтвердил изменение. Проверьте подзадачу перед повтором.') from None


def change_ti_status(client, issue_id, expected, column, mapping, *, columns=()):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError, ValidationError

    try:
        issue = client.issue.get(issue_id, include='allowed_statuses').raw()
        current = issue.get('status') or {}
        if not current.get('id') or status_key(current.get('name') or '') != status_key(expected):
            raise RedmineError('Статус ТИ в Redmine изменился. Обновите карточку и повторите действие.')
        target = status_key(column)
        if status_key(ti_column_name(current['name'], mapping, columns)) == target:
            return current['name'], issue.get('updated_on')
        allowed = issue.get('allowed_statuses')
        if allowed is None:
            allowed = (status.raw() for status in client.issue_status.all())
        options = {entry['id'] for entry in allowed if entry['id'] != current['id']
                   and status_key(ti_column_name(entry['name'], mapping, columns)) == target}
        if len(options) != 1:
            raise RedmineError(f'Redmine не разрешает переход в «{column}».' if not options else
                               f'Колонке «{column}» соответствует несколько доступных статусов Redmine.')
        status_id = options.pop()
        if not client.issue.update(issue_id, status_id=status_id):
            raise RedmineError('Redmine не подтвердил смену статуса ТИ. Обновите карточку перед повтором.')
        saved = client.issue.get(issue_id).raw()
        actual = saved.get('status') or {}
        if actual.get('id') != status_id or status_key(ti_column_name(actual.get('name') or '', mapping, columns)) != target:
            raise RedmineError('Redmine не подтвердил выбранный статус ТИ. Обновите карточку перед повтором.')
        return actual['name'], saved.get('updated_on')
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново и проверьте статус.') from None
    except (ForbiddenError, ResourceNotFoundError, ValidationError):
        raise RedmineError('Redmine отклонил смену статуса ТИ. Проверьте права и обязательные поля перехода.') from None
    except RedmineError:
        raise
    except Exception:
        raise RedmineError('Не удалось подтвердить статус ТИ. Обновите карточку перед повтором.') from None


def approve_ti_cz(client, issue_id):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError, ValidationError

    def approval_field(fields):
        candidates = [field for field in fields
                      if status_key(field.get('name') or '').replace('. ', '.') == CZ_APPROVAL_FIELD.casefold()]
        if len(candidates) != 1 or not candidates[0].get('id'):
            raise RedmineError(f'Redmine не вернул однозначное поле «{CZ_APPROVAL_FIELD}».')
        return candidates[0]

    try:
        fields = client.issue.get(issue_id).raw().get('custom_fields') or []
        field = approval_field(fields)
        if status_key(str(field.get('value') or '')) != 'да':
            if not client.issue.update(issue_id, custom_fields=[{'id': field['id'], 'value': 'Да'}]):
                raise RedmineError('Redmine не подтвердил согласование ТИ.')
            fields = client.issue.get(issue_id).raw().get('custom_fields') or []
            saved = approval_field(fields)
            if saved['id'] != field['id'] or status_key(str(saved.get('value') or '')) != 'да':
                raise RedmineError('Redmine не применил согласование ТИ. Проверьте права на изменение поля.')
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново и проверьте согласование.') from None
    except (ForbiddenError, ResourceNotFoundError, ValidationError):
        raise RedmineError('Redmine отклонил согласование ТИ. Проверьте доступ к задаче и права на изменение поля.') from None
    except RedmineError:
        raise
    except Exception:
        raise RedmineError('Не удалось подтвердить согласование ТИ. Обновите карточку перед повтором.') from None


def append_ti_bugs(client, issue_id, numbers):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError, ValidationError

    def field_in(issue):
        fields = [field for field in issue.get('custom_fields') or []
                  if status_key(field.get('name') or '') == status_key(TI_BUG_FIELD)]
        if len(fields) != 1 or not fields[0].get('id'):
            raise RedmineError(f'Redmine не вернул однозначное поле «{TI_BUG_FIELD}».')
        return fields[0]

    try:
        field = field_in(client.issue.get(issue_id).raw())
        value = field.get('value')
        references = bug_reference_values(value)
        original = {number for reference in references for number in reference_numbers(reference)}
        missing = [number for number in dict.fromkeys(numbers) if number not in original]
        if not missing:
            return references
        if isinstance(value, list) or value is None and field.get('multiple'):
            updated = [*(value or []), *missing]
        elif value is None or isinstance(value, (str, int)):
            updated = ', '.join(part for part in (str(value or ''), ', '.join(missing)) if part)
        else:
            raise RedmineError(f'Не удалось прочитать текущее значение поля «{TI_BUG_FIELD}».')
        if not client.issue.update(issue_id, custom_fields=[{'id': field['id'], 'value': updated}]):
            raise RedmineError('Redmine не подтвердил привязку багов.')
        saved = field_in(client.issue.get(issue_id).raw())
        references = bug_reference_values(saved.get('value'))
        confirmed = {number for reference in references for number in reference_numbers(reference)}
        if saved['id'] != field['id'] or not (original | set(missing)) <= confirmed:
            raise RedmineError('Redmine не подтвердил полный список багов. Проверьте поле в задаче.')
        return references
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново и проверьте список багов.') from None
    except (ForbiddenError, ResourceNotFoundError, ValidationError):
        raise RedmineError(f'Redmine отклонил изменение поля «{TI_BUG_FIELD}». Проверьте права на изменение задачи.') from None
    except RedmineError:
        raise
    except Exception:
        raise RedmineError('Не удалось подтвердить привязку багов. Проверьте список багов в Redmine.') from None


def read_kris_progress(client, issue_ids, project_id, *, cache=None, known_parents=None):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError

    progress = dict.fromkeys(issue_ids)
    try:
        matches = find_kris_issues(client, progress, project_id, cache=cache)
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except Exception:
        return {}, ['Не удалось найти задачи КРИС_ТИ в проекте #{}.'.format(project_id)]
    errors = []
    children = {}
    assignee_cache = cache.setdefault('kris_assignees', {}) if cache is not None else {}
    for issue_id, parent_id in matches.items():
        if parent_id not in children:
            try:
                children[parent_id] = read_kris_children(client, parent_id, assignee_cache)
            except AuthError:
                raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
            except Exception:
                children[parent_id] = None
                errors.append('Не удалось прочитать подзадачи КРИС_ТИ #{}.'.format(parent_id))
        if children[parent_id] is None:
            del progress[issue_id]
        else:
            progress[issue_id] = children[parent_id]
    for issue_id, parent_id in (known_parents or {}).items():
        if issue_id not in progress or issue_id in matches:
            continue
        try:
            parent = client.issue.get(parent_id, include='children').raw()
            if (parent.get('project') or {}).get('id') == project_id and str(issue_id) in kris_ti_ids(parent):
                progress[issue_id] = read_kris_children(client, parent_id, assignee_cache, parent=parent)
        except AuthError:
            raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
        except (ForbiddenError, ResourceNotFoundError):
            continue
        except Exception:
            del progress[issue_id]
            errors.append('Не удалось прочитать подзадачи КРИС_ТИ #{}.'.format(parent_id))
    return progress, errors


def kris_percent(progress):
    return round(100 * progress['done'] / progress['total']) if progress['total'] else 0


def kris_progress_text(progress):
    if progress is None:
        return '—'
    if not progress['total']:
        return 'Подзадач нет'
    return '{}% ({}/{})'.format(kris_percent(progress), progress['done'], progress['total'])


def kris_coding_count(progress):
    return sum(status_key(task['status']) == 'кодирование'
               for task in (progress or {}).get('subtasks', ()))


def kris_coding_lines(progress):
    coding = (progress or {}).get('coding', [])
    if not coding:
        return []
    dates = {issue['due_date'] for issue in coding}
    if len(dates) == 1:
        due = coding[0]['due_date']
        if due:
            return ['Кодирование до ' + date.fromisoformat(due).strftime('%d.%m')]
        return ['Кодирование: срок не указан']
    lines = []
    for issue in coding:
        due = issue['due_date']
        deadline = date.fromisoformat(due).strftime('%d.%m') if due else 'срок не указан'
        lines.append('{}: {}'.format(issue['subject'], deadline))
    return lines


def kris_coding_deadline(progress):
    coding = (progress or {}).get('coding', [])
    dates = sorted({issue['due_date'] for issue in coding if issue['due_date']})
    if not dates:
        return 'Срок не указан' if coding else ''
    first = date.fromisoformat(dates[0]).strftime('%d.%m')
    if len(dates) == 1:
        return 'до ' + first
    last = date.fromisoformat(dates[-1]).strftime('%d.%m')
    return first + '–' + last


def issue_subtasks(client, fields, issue_id):
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError

    subtasks = []
    seen = {issue_id}
    pending = list(reversed(fields.get('children') or []))
    while pending:
        child = pending.pop()
        child_id = child['id']
        if child_id in seen:
            continue
        seen.add(child_id)
        if not child.get('subject') or not child.get('status'):
            try:
                child = dict(child, **client.issue.get(child_id, include='children').raw())
            except (ForbiddenError, ResourceNotFoundError):
                pass
        subtasks.append({'id': child_id, 'title': child.get('subject') or '',
                         'status': (child.get('status') or {}).get('name') or ''})
        pending.extend(reversed(child.get('children') or []))
    return subtasks


def ti_base_fields(client, issue_id, data, cache):
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError

    parent_id = (data.get('parent') or {}).get('id')
    own_fields = cache['ti_fields', issue_id] = custom_field_values(data)
    if parent_id:
        key = ('ti_fields', parent_id)
        if key not in cache:
            try:
                cache[key] = custom_field_values(client.issue.get(parent_id).raw())
            except (ForbiddenError, ResourceNotFoundError):
                cache[key] = {}
        return cache[key]
    return own_fields


def ti_edition_value(data):
    fields = data.get('custom_fields') or []
    for field in fields:
        if status_key(field.get('name') or '') == 'номер редакции':
            return field.get('value')
    return next((field.get('value') for field in fields if field.get('id') == 172), None)


def ti_registration_label(base_fields, edition_value):
    match = TI_NUMBER.fullmatch(str(base_fields.get('рег. номер') or '').strip())
    if not match:
        return ''
    designation = f'({match["designation"].strip()})' if match['designation'] else ''
    edition = next(resource_ids(edition_value), None)
    suffix = f'р{edition}' if edition else ''
    return f'ТИ{designation}-{match["number"]}{suffix}'


def ti_responsible(client, base_fields, cache):
    result = []
    for user_id in dict.fromkeys(resource_ids(base_fields.get('ответственный за выпуск ти'))):
        user_key = ('responsible_user', user_id)
        if user_key not in cache:
            user = read_person(client, user_id)
            parts = [(user.get(field) or '').strip() for field in ('firstname', 'lastname')]
            login = (user.get('login') or '').strip()
            name = ' '.join(part for part in parts if part) or login
            initials = ''.join(part[0].upper() for part in parts if part) or login[:1].upper()
            person = {'name': name, 'initials': initials}
            if login:
                person['login'] = login
            cache[user_key] = person if name else None
        if cache[user_key]:
            result.append(cache[user_key])
    return result


def read_issue(client, issue_id, *, skip_closed=False, data=None, responsible_cache=None):
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError

    try:
        fields = client.issue.get(issue_id, include='children').raw() if data is None else data
        title = fields.get('subject')
        status = (fields.get('status') or {}).get('name')
        if skip_closed and ti_is_closed(status):
            return None
        tracker = fields.get('tracker')
        tracker_name = tracker.get('name') if isinstance(tracker, dict) else None
        custom_fields = fields.get('custom_fields') or []
        approvals = department_approvals(custom_fields)
        references = issue_references(custom_fields)
        metadata = summary_fields(fields)
        if any(metadata.values()):
            references['summary'] = metadata
        parent_id = (fields.get('parent') or {}).get('id')
        if parent_id:
            references['parent_id'] = parent_id
        cache = {} if responsible_cache is None else responsible_cache
        base_fields = ti_base_fields(client, issue_id, fields, cache)
        if number := ti_registration_label(base_fields, ti_edition_value(fields)):
            references['ti_number'] = number
        responsible = ti_responsible(client, base_fields, cache)
        if responsible:
            references['ti_responsible'] = responsible
        subtasks = issue_subtasks(client, fields, issue_id)
        if subtasks:
            references['children'] = subtasks
    except AuthError:
        raise RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except (ForbiddenError, ResourceNotFoundError):
        raise RedmineError('Задача #{} не найдена или недоступна в Redmine.'.format(issue_id)) from None
    except Exception:
        raise RedmineError('Не удалось прочитать задачу #{} из Redmine.'.format(issue_id)) from None
    if not isinstance(title, str) or not title.strip() or not isinstance(status, str) or not status.strip():
        raise RedmineError('Redmine не вернул заголовок или статус задачи #{}.'.format(issue_id))
    tracker_name = tracker_name.strip() if isinstance(tracker_name, str) else ''
    return {'title': title.strip(), 'status': status.strip(), 'tracker_name': tracker_name,
            'approvals': approvals, 'issue_references': references}


def issue_label(tracker_name, issue_id, kris_progress=None, *, references=None):
    return ((references or {}).get('ti_number') or (kris_progress or {}).get('subject')
            or tracker_name or 'ТИ-{}'.format(issue_id))


TI_NUMBER = re.compile(TI_PREFIX + TI_NUMBER_SUFFIX, re.IGNORECASE)


def ti_numbers(title):
    keys = set()
    for designation, number, revision in TI_NUMBER.findall(title or ''):
        key = int(number), int(revision or 0)
        if designation:
            designation = re.sub(r'\s+', '', designation.casefold()).translate(str.maketrans('‑–—', '---'))
            if designation:
                key += (designation,)
        keys.add(key)
    return keys


def link_uot_issues(client, tasks, relations):
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError

    named = {issue_id: keys for issue_id, task in tasks.items() if (keys := ti_numbers(task['title']))}
    neighbors = {}
    pending = list(named)
    visited = set(named)
    while pending:
        issue_id = pending.pop()
        if issue_id not in relations:
            try:
                relations[issue_id] = client.issue.get(issue_id, include='relations').raw().get('relations') or []
            except (ForbiddenError, ResourceNotFoundError):
                relations[issue_id] = []
        for relation in relations[issue_id]:
            first, second = relation.get('issue_id'), relation.get('issue_to_id')
            other = second if first == issue_id else first if second == issue_id else None
            if other not in tasks or other == issue_id:
                continue
            neighbors.setdefault(issue_id, set()).add(other)
            neighbors.setdefault(other, set()).add(issue_id)
            if other not in visited:
                visited.add(other)
                pending.append(other)

    for issue_id, keys in named.items():
        tasks[issue_id]['ti_keys'] = sorted(keys)
    remaining = visited - named.keys()
    while remaining:
        component = [remaining.pop()]
        keys = set()
        for issue_id in component:
            for other in neighbors[issue_id]:
                if other in named:
                    keys.update(named[other])
                elif other in remaining:
                    remaining.remove(other)
                    component.append(other)
        if len(keys) == 1:
            for issue_id in component:
                tasks[issue_id]['ti_keys'] = sorted(keys)


def ti_sort_key(task):
    tracker = task['tracker_name']
    progress = task['kris_progress'] or {}
    references = task.get('issue_references') or {}
    label = status_key(issue_label(tracker, task['issue_id'], progress, references=references))
    if match := TI_NUMBER.fullmatch(references.get('ti_number', '')):
        return 0, int(match['number']), int(match['revision'] or 0), label, task['issue_id']
    labels = (progress.get('subject') or '', tracker, task['title'])
    numbers = [(int(match['number']), int(match['revision'] or 0))
               for label in labels if (match := TI_NUMBER.search(label))]
    if numbers:
        number, revision = numbers[0]
        revision = revision or next((rev for base, rev in numbers if base == number and rev), 0)
        return 0, number, revision, label, task['issue_id']
    return 1, 0, 0, label, task['issue_id']


def status_key(value):
    return ' '.join(value.casefold().split())


def uot_cancelled(status):
    return status_key(status or '').startswith('аннулирован')


def column_name(status, mapping):
    return mapping.get(status_key(status), status)


TI_PROJECT_MANAGER_APPROVAL = re.compile(
    r'(?:ти )?согласовано (?:с )?(?:[рpr]\.?\s*[пp]|руководителем проекта)\.?'
)


def ti_column_name(status, mapping, columns):
    def project_manager_approval(name):
        return TI_PROJECT_MANAGER_APPROVAL.fullmatch(status_key(name))

    if project_manager_approval(status):
        matches = [name for name in columns if project_manager_approval(name)]
        if len(matches) == 1:
            return matches[0]
    return column_name(status, mapping)


def ti_bug_deadline_tone(deadline, column, today=None):
    if not deadline:
        return 'neutral'
    today = (today or date.today()).isoformat()
    if deadline > today:
        return 'green'
    key = status_key(column)
    if key == 'ти открыто' or TI_PROJECT_MANAGER_APPROVAL.fullmatch(key):
        return 'neutral'
    return 'yellow' if deadline == today else 'red'
