"""Read one Bugzilla bug and return its data as JSON."""
from base64 import b64encode
from contextlib import closing
from datetime import date, datetime, timezone
from gzip import GzipFile
from html import unescape
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import re
from socket import timeout as SocketTimeout
from typing import NamedTuple, Tuple
from urllib.parse import parse_qs, quote, urlsplit
from xml.parsers.expat import ExpatError
from xmlrpc import client
import zlib


class BugzillaError(ValueError):
    pass


class BugzillaAuthError(BugzillaError):
    pass


class BugzillaTimeout(BugzillaError):
    def __init__(self, timeout, operation, phase):
        self.phase = phase
        super().__init__(f'Превышено время ожидания Bugzilla ({timeout} с). Запрос {operation}, этап «{phase}».')


class BugzillaFieldPermissionError(BugzillaError):
    pass


class BugzillaFault(BugzillaError):
    def __init__(self, code):
        self.code = code
        super().__init__(f'Bugzilla отклонила запрос XML-RPC (код {code}).')


CONNECT_TIMEOUT = 10
BULK_RESPONSE_TIMEOUT = 60
RESPONSE_LIMIT_MIB = 12
BOARD_PAGE_SIZE = 25
BOARD_RETRY_PAGE_SIZE = 10
BOARD_PAGE_TIMEOUT = 20
DEADLINE_FIELD = 'cf_time_limit'


class BugzillaEmployees(NamedTuple):
    imported: Tuple[str, ...]
    assign_only: Tuple[str, ...]


def connection_settings(url, domain):
    url = url.strip().rstrip('/')
    if url:
        parse_url(url)
    domain = domain.strip().lower()
    if domain.startswith('@'):
        domain = domain[1:]
    if domain and (len(domain) > 253 or any(
            not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part) for part in domain.split('.'))):
        raise BugzillaError('Укажите почтовый домен Bugzilla, например example.org.')
    return {'url': url, 'domain': domain}


def parse_url(url):
    try:
        parts = urlsplit(url)
        if (parts.scheme in ('http', 'https') and parts.hostname and '@' not in parts.netloc
                and parts.port != 0 and not parts.query and not parts.fragment
                and not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url)):
            return parts
    except ValueError:
        pass
    raise BugzillaError('Укажите базовый адрес Bugzilla с http:// или https:// без учётных данных.')


def bug_number(value):
    number = str(value).strip().lstrip('0')
    if not number.isascii() or not number.isdecimal():
        raise BugzillaError('Введите положительный числовой ID бага Bugzilla.')
    return number


BUG_REFERENCE_TOKEN = re.compile(r'https?://[^\s,，、;"<>]+|[0-9]+', re.IGNORECASE)


def reference_numbers(value):
    numbers = []
    for token in BUG_REFERENCE_TOKEN.findall(unescape(value)):
        if token.isdecimal():
            candidates = [token]
        else:
            try:
                url = urlsplit(token.rstrip(')]}.'))
            except ValueError:
                continue
            if url.path.rstrip('/').endswith('/show_bug.cgi'):
                candidates = parse_qs(url.query).get('id', [])
            else:
                match = re.search(r'/rest/bug/([0-9]+)/?$', url.path)
                candidates = [match[1]] if match else []
        numbers.extend(number.lstrip('0') for number in candidates
                       if number.isascii() and number.isdecimal() and number.lstrip('0'))
    return tuple(dict.fromkeys(numbers))


def reference_ids(value):
    return set(reference_numbers(value))


def is_closed(bug):
    return str(bug.get('status') or '').strip().casefold() in {'закрыто', 'closed'}


def release_ti_keys(bug):
    action = bug.get('cf_event_1')
    actions = action if isinstance(action, list) else [action]
    if not any(' '.join(str(value).casefold().split()) in {'выпуск ти', 'выпуск редакции ти'}
               for value in actions):
        return set()
    return ti_reference_keys(bug.get('cf_cr_num'))


def ti_reference_keys(value):
    values = value if isinstance(value, list) else [value]
    return {key for raw in values for part in re.split(r'[,;\n]+', str(raw or '')) for key in ti_keys_in(part)}


TI_PREFIX = r'\bти\s*(?:\((?P<designation>[^()\r\n]+)\)\s*)?'
TI_DASH = r'[-‑–—−]'
TI_NUMBER_SUFFIX = (TI_DASH + r'\s*(?P<number>[0-9]+)(?:' + TI_DASH
                    + r'[0-9]{2}(?![0-9]))?(?:\s*[рp]\.?\s*(?P<revision>[0-9]+))?')
TI_REFERENCE = re.compile(r'(?:' + TI_PREFIX + r'|(?<!\w))' + TI_NUMBER_SUFFIX + r'(?!\w)', re.IGNORECASE)


def ti_keys_in(value):
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return {(int(value), None)} if int(value) else set()
    return {(int(match['number']), int(match['revision']) if match['revision'] else None)
            for match in TI_REFERENCE.finditer(value) if int(match['number'])}


def mismatched_ti_bugs(references, snapshot, number, revision):
    snapshot = snapshot or {}
    cards = snapshot.get('cards', {})
    linked_ti = snapshot.get('linked_ti_refs', {})
    mismatches = {}
    for bug_id in {bug_id for value in references.get('bugs', ()) for bug_id in reference_ids(value)}:
        value = cards.get(bug_id, {}).get('cf_cr_num')
        value = linked_ti.get(bug_id) if value is None else value
        keys = ti_reference_keys(value)
        if keys and not any(base == number and (not revision or not rev or revision == rev) for base, rev in keys):
            mismatches[bug_id] = ', '.join(map(str, value)) if isinstance(value, list) else str(value)
    return mismatches


def employee_names(employees):
    return tuple(name.strip().casefold() for name in employees if name.strip())


def employee_scope(employees):
    if isinstance(employees, BugzillaEmployees):
        return employee_names(employees.imported), employee_names(employees.assign_only)
    return employee_names(employees), ()


def excluded_assignee(assignee, excluded, domain=''):
    if not excluded or not assignee:
        return False
    domain = domain or assignee.partition('@')[2]
    identity = employee_identity(assignee, domain)
    return any(identity == employee_identity(entry, domain) for entry in excluded)


def matches_employee(bug, names, excluded=()):
    assignee = bug.get('assigned_to')
    assignee = assignee.casefold() if isinstance(assignee, str) else ''
    return any(name in assignee for name in names) and not excluded_assignee(assignee, excluded)


def bugzilla_login(login, domain):
    username = login.strip().rsplit('\\', 1)[-1].partition('@')[0]
    return f'{username}@{domain}' if username and domain else username


def employee_identity(login, domain):
    login = login.strip()
    return (login if '@' in login else bugzilla_login(login, domain)).casefold()


def summary_employee_bugs(bugs, employees, domain):
    entries, excluded = employee_scope(employees)
    logins = {employee_identity(entry, domain) for entry in entries if len(entry.split()) == 1}
    names = {tuple(sorted(entry.split())) for entry in entries if len(entry.split()) > 1}
    for bug in bugs:
        login = employee_identity(bug.get('assignee_id') or '', domain)
        name = tuple(sorted((bug.get('assignee') or '').casefold().split()))
        if (login in logins or name in names) and not excluded_assignee(login, excluded, domain):
            yield bug


def is_assigned_to(bug, login):
    assignee = str(bug.get('assigned_to') or '').strip().casefold()
    login = login.strip().casefold()
    if not assignee or not login:
        return False
    if '@' not in assignee:
        assignee = bugzilla_login(assignee, login.partition('@')[2])
    return assignee == login


def assignee_initials(bug):
    name = bug.get('assigned_to_name') or ''
    if not name:
        name = bugzilla_login(bug.get('assigned_to') or '', '')
    return ''.join(part[0].upper() for part in re.findall(r'[^\W\d_]+', name)[:2])


def card_fields(bug, *, deadline_zone=None):
    card = {key: bug.get(key) for key in ('id', 'summary', 'cf_event_1', 'cf_cr_num')}
    detail = bug.get('assigned_to_detail')
    if not isinstance(detail, dict):
        detail = {}
    assignee = bug.get('assigned_to') or detail.get('name')
    name = detail.get('real_name') or bug.get('assigned_to_name')
    if isinstance(assignee, str) and assignee.strip():
        card['assigned_to'] = assignee.strip()
    if isinstance(name, str) and name.strip():
        card['assigned_to_name'] = name.strip()
    deadline = deadline_value(bug.get(DEADLINE_FIELD), deadline_zone)
    if deadline:
        card[DEADLINE_FIELD] = deadline
    for key in ('status', 'creation_time', 'last_change_time'):
        if bug.get(key):
            card[key] = bug[key]
    return card


def summary_fields(bug):
    card = card_fields(bug)
    return {'created_at': card.get('creation_time'), 'updated_at': card.get('last_change_time'),
            'assignee_id': card.get('assigned_to'), 'assignee': card.get('assigned_to_name') or card.get('assigned_to'),
            'status': card.get('status')}


def board_card(raw, number, employees, *, deadline_zone=None):
    names, excluded = employee_scope(employees)
    for bug in json.loads(raw)['bugs']:
        if (isinstance(bug, dict) and str(bug.get('id')) == number
                and not is_closed(bug) and matches_employee(bug, names, excluded)):
            return card_fields(bug, deadline_zone=deadline_zone)
    return None


def load_board_cache(path):
    try:
        cards = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(cards, dict):
        return {}
    return {number: card_fields(card) for number, card in cards.items()
            if number.isascii() and number.isdecimal() and isinstance(card, dict)
            and str(card.get('id')).lstrip('0') == number and not is_closed(card)}


def xml_value_to_json(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, bytes):
        return b64encode(value).decode('ascii')
    raise TypeError('Unsupported XML-RPC value')


def read_xml_response(raw, number):
    try:
        (payload,), _ = client.loads(raw.replace(b'\x1b', b''), use_builtin_types=True)
    except client.Fault as error:
        if error.faultCode in (300, 301, 410):
            raise BugzillaAuthError('Bugzilla не приняла логин или пароль. Проверьте учётные данные и доступ к API.') from None
        if number is not None and error.faultCode in (101, 102):
            raise BugzillaError(f'Баг #{number} не найден или недоступен в Bugzilla.') from None
        raise BugzillaFault(error.faultCode) from None
    except (client.ResponseError, ExpatError, ValueError, TypeError, LookupError):
        raise BugzillaError('Bugzilla вернула некорректный ответ XML-RPC. Проверьте базовый адрес сервера.') from None
    if not isinstance(payload, dict):
        raise BugzillaError('Bugzilla вернула некорректный ответ XML-RPC.')
    return payload


def request(parts, method, suffix, headers, body=None, *, operation=None, response_timeout=CONNECT_TIMEOUT):
    path = quote(parts.path.rstrip('/'), safe='/%') + suffix
    connection_type = HTTPSConnection if parts.scheme == 'https' else HTTPConnection
    limit = RESPONSE_LIMIT_MIB * 1024 * 1024
    phase = 'подключение'
    timeout = CONNECT_TIMEOUT
    try:
        with closing(connection_type(parts.hostname, parts.port, timeout=CONNECT_TIMEOUT)) as connection:
            connection.connect()
            phase = 'отправка запроса'
            connection.request(method, path, body=body, headers=headers)
            phase = 'ожидание ответа'
            timeout = response_timeout
            if timeout != CONNECT_TIMEOUT:
                connection.sock.settimeout(timeout)
            with connection.getresponse() as response:
                if response.status == 401:
                    raise BugzillaAuthError('Bugzilla не приняла логин или пароль.')
                if response.status == 403:
                    raise BugzillaError('Bugzilla требует авторизацию или ограничивает доступ к данным.')
                if response.status == 404:
                    raise BugzillaError('Запрошенный баг или API не найден в Bugzilla.')
                if response.status != 200:
                    raise BugzillaError(f'Bugzilla вернула HTTP {response.status}. Проверьте базовый адрес сервера.')
                if method == 'POST' and response.getheader('Content-Encoding', '').lower() == 'gzip':
                    with GzipFile(fileobj=response) as stream:
                        raw = stream.read(limit + 1)
                else:
                    raw = response.read(limit + 1)
    except (TimeoutError, SocketTimeout):
        name = operation or f'{method} {suffix}'
        raise BugzillaTimeout(timeout, name, phase) from None
    except (OSError, HTTPException, EOFError, zlib.error):
        raise BugzillaError('Не удалось получить ответ от Bugzilla. Проверьте соединение и адрес сервера.') from None
    if len(raw) > limit:
        raise BugzillaError(f'Ответ Bugzilla превышает {RESPONSE_LIMIT_MIB} МБ.')
    return raw


def xml_request(parts, method, params, login, password, number=None, *, response_timeout=CONNECT_TIMEOUT):
    if not login or not password:
        raise BugzillaError('Введите логин и пароль Bugzilla.')
    headers = {'Accept': 'text/xml', 'Content-Type': 'text/xml', 'Accept-Encoding': 'gzip'}
    body = client.dumps((dict(params, login=login, password=password),), methodname=method, encoding='utf-8')
    raw = request(parts, 'POST', '/xmlrpc.cgi', headers, body.encode('utf-8'), operation=method,
                  response_timeout=response_timeout)
    return read_xml_response(raw, number)


def response_list(payload, key):
    values = payload.get(key)
    if not isinstance(values, list):
        raise BugzillaError(f'В ответе Bugzilla отсутствует список «{key}».')
    return values


def bug_page_url(url, bug_id):
    parts = parse_url(url)
    number = bug_number(bug_id)
    return parts._replace(path=parts.path.rstrip('/') + '/show_bug.cgi', query='id=' + number).geturl()


def add_bug_comment(url, bug_id, comment, *, login, password):
    number = bug_number(bug_id)
    comment = comment.strip()
    if not comment:
        raise BugzillaError('Введите комментарий.')
    result = xml_request(parse_url(url), 'Bug.add_comment', {'id': int(number), 'comment': comment},
                         login, password, number)
    if not result.get('id'):
        raise BugzillaError('Bugzilla не подтвердила отправку. Проверьте комментарии на странице бага.')
    return result['id']


EDITABLE_FIELDS = ('cf_event_1', DEADLINE_FIELD, 'cf_cr_num', 'assigned_to', 'status', 'resolution')


def read_bug_details(url, bug_id, *, login, password, deadline_zone=None):
    number = bug_number(bug_id)
    parts = parse_url(url)
    params = {'ids': [number]}
    result = xml_request(parts, 'Bug.get', params, login, password, number)
    for bug in response_list(result, 'bugs'):
        if str(bug.get('id')) == number:
            if DEADLINE_FIELD not in bug:
                try:
                    extra = xml_request(parts, 'Bug.get', dict(params, include_fields=['id', DEADLINE_FIELD]),
                                        login, password, number)
                    for row in response_list(extra, 'bugs'):
                        if str(row.get('id')) == number and DEADLINE_FIELD in row:
                            bug = {**bug, DEADLINE_FIELD: row[DEADLINE_FIELD]}
                            break
                except BugzillaAuthError:
                    raise
                except BugzillaError:
                    pass
            if deadline_zone is not None and DEADLINE_FIELD in bug:
                bug = {**bug, DEADLINE_FIELD: deadline_value(bug[DEADLINE_FIELD], deadline_zone)}
            return bug
    raise BugzillaError(f'Bugzilla не вернула данные бага #{number}.')


def read_bug_comments(url, bug_id, *, login, password):
    number = bug_number(bug_id)
    result = xml_request(parse_url(url), 'Bug.comments', {'ids': [int(number)]}, login, password, number)
    bugs = result.get('bugs')
    bug = bugs.get(number) if isinstance(bugs, dict) else None
    if not isinstance(bug, dict):
        raise BugzillaError('Bugzilla не вернула комментарии к этому багу.')
    return response_list(bug, 'comments')


def has_comment(url, bug_id, text, *, login, password):
    comments = read_bug_comments(url, bug_id, login=login, password=password)
    return any((comment.get('creator') or comment.get('author') or '').casefold() == login.casefold()
               and (comment.get('text') or '').strip() == text for comment in comments)


def find_assignee(url, accounts, full_name, *, login, password):
    def name_key(value):
        return sorted(re.findall(r'[^\W\d_]+', value.casefold().replace('ё', 'е')))

    words = full_name.split()
    queries = sorted(accounts | ({full_name, ' '.join(reversed(words))} if words else set()))
    if not queries:
        raise BugzillaError('Redmine не вернул имя или логин исполнителя КРИС_КОД_Р.')
    result = xml_request(parse_url(url), 'User.get', {'match': queries,
                         'include_fields': ['name', 'email', 'real_name', 'can_login']}, login, password)
    exact, names = set(), set()
    for user in response_list(result, 'users'):
        account = user.get('name') or user.get('email')
        if not account or not user.get('can_login', True):
            continue
        if {account.casefold(), (user.get('email') or '').casefold()} & accounts:
            exact.add(account)
        if words and name_key(user.get('real_name') or '') == name_key(full_name):
            names.add(account)
    matched = exact or names
    if len(matched) != 1:
        raise BugzillaError(f'В Bugzilla не удалось однозначно определить исполнителя КРИС_КОД_Р «{full_name or queries[0]}».')
    return matched.pop()


def department_comments(url, project, employees, domain, start, end, calendar_day, *, login, password):
    """Return individual comments posted by department members, including on closed bugs."""
    from datetime import timedelta

    parts = parse_url(url)
    configured, excluded = employee_scope(employees)
    if not configured:
        if excluded:
            return []
        raise BugzillaError('Добавьте логины сотрудников отдела в employees_bugs.json.')
    # Widen the server-side lower bound to cover all team time zones.
    lower = max(date.min + timedelta(days=2), start) - timedelta(days=2)
    since = client.DateTime(datetime.combine(lower, datetime.min.time()))

    def query(method, params):
        return xml_request(parts, method, params, login, password, response_timeout=BULK_RESPONSE_TIMEOUT)

    authors = set()
    for entry in dict.fromkeys(configured):
        if len(entry.split()) == 1:
            authors.add(employee_identity(entry, domain))
            continue
        matches = response_list(query('User.get', {'match': [entry], 'include_fields': ['name', 'real_name']}), 'users')
        wanted = sorted(entry.split())
        exact = {person['name'] for person in matches if person.get('name')
                 and sorted((person.get('real_name') or '').casefold().split()) == wanted}
        if len(exact) != 1:
            raise BugzillaError(f'Не удалось однозначно найти сотрудника «{entry}». Укажите его логин в employees_bugs.json.')
        authors.add(employee_identity(exact.pop(), domain))
    authors.difference_update(employee_identity(entry, domain) for entry in excluded)
    if not authors:
        return []

    ids = response_list(query('Product.get_accessible_products', {}), 'ids')
    if not ids:
        return []
    catalog = response_list(query('Product.get', {'ids': ids, 'include_fields': ['name']}), 'products')
    records = {}
    for product in dict.fromkeys(item['name'] for item in catalog if project.casefold() in item['name'].casefold()):
        offset = 0
        seen = set()
        while True:
            batch = response_list(query('Bug.search', {
                'product': product, 'last_change_time': since, 'limit': 100, 'offset': offset,
                'include_fields': ['id', 'summary', 'product'],
            }), 'bugs')
            if not batch:
                break
            numbers = {bug_number(bug['id']) for bug in batch}
            if not numbers - seen:
                raise BugzillaError('Bugzilla повторила страницу поиска. Отчёт не сформирован.')
            seen.update(numbers)
            records.update((bug_number(bug['id']), bug) for bug in batch if bug.get('product') == product)
            offset += len(batch)
    rows = []
    numbers = sorted(records, key=int)
    for offset in range(0, len(numbers), 25):
        batch = numbers[offset:offset + 25]
        result = query('Bug.comments', {'ids': [int(number) for number in batch], 'new_since': since})
        for number in batch:
            comments = result.get('bugs', {}).get(number)
            if not isinstance(comments, dict):
                raise BugzillaError(f'Bugzilla не вернула комментарии к багу #{number}.')
            for comment in response_list(comments, 'comments'):
                author = (comment.get('creator') or '').strip()
                if employee_identity(author, domain) not in authors or comment.get('count') in (0, '0'):
                    continue
                stamp = comment.get('creation_time') or comment.get('time')
                if isinstance(stamp, datetime):
                    stamp = stamp.isoformat()
                day = calendar_day(stamp)
                if day is None:
                    raise BugzillaError(f'Некорректная дата комментария к багу #{number}.')
                if start <= day <= end:
                    link = bug_page_url(url, number)
                    if str(comment.get('count')).isdigit():
                        link += '#c' + str(comment['count'])
                    rows.append({'bug': number, 'title': records[number].get('summary') or '',
                                 'product': records[number]['product'], 'id': comment['id'], 'author': author,
                                 'stamp': stamp, 'text': comment.get('text') or '', 'url': link})
    return sorted(rows, key=lambda row: (int(row['bug']), row['id']))


def bug_edit_choices(url, bug, employees, *, login, password, related=()):
    parts = parse_url(url)
    warnings, actions, assignees = [], None, None
    try:
        result = xml_request(parts, 'Bug.fields', {'names': ['cf_event_1']}, login, password)
        fields = response_list(result, 'fields')
        field = next((item for item in fields if item.get('name') == 'cf_event_1'), None)
        if field is None or not isinstance(field.get('values'), list):
            raise BugzillaError('Список значений не найден.')
        controller_field = field.get('value_field') or field.get('visibility_field')
        controllers = [value if isinstance(value, list) else [value]
                       for value in (item.get(controller_field) for item in (bug, *related))]
        actions = [item['name'] for item in field['values'] if item.get('name') and item.get('is_active', True)
                   and (not item.get('visibility_values') or all(
                       any(value in item['visibility_values'] for value in values) for values in controllers))]
    except BugzillaAuthError:
        raise
    except BugzillaError:
        warnings.append('Bugzilla не вернула варианты дальнейшего действия.')
    try:
        imported, excluded = employee_scope(employees)
        names = tuple(dict.fromkeys((*imported, *excluded)))
        if not names:
            raise BugzillaError('Список сотрудников пуст.')
        result = xml_request(parts, 'User.get', {'match': list(names),
                                                'include_fields': ['name', 'email', 'real_name', 'can_login']},
                             login, password)
        assignees = {}
        for user in response_list(result, 'users'):
            account = user.get('name') or user.get('email')
            full_name = user.get('real_name') or ''
            if account and user.get('can_login', True) and any(
                    match in value.casefold() for match in names for value in (account, full_name)):
                assignees[account] = f'{full_name} · {account}' if full_name else account
    except BugzillaAuthError:
        raise
    except BugzillaError:
        warnings.append('Не удалось загрузить исполнителей из Bugzilla по списку employees_bugs.json.')
    return actions, assignees, warnings


def common_bug_statuses(url, bugs, *, login, password):
    parts = parse_url(url)
    result = xml_request(parts, 'Bug.fields', {'names': ['bug_status', 'resolution']}, login, password)
    catalog = {field['name']: response_list(field, 'values') for field in response_list(result, 'fields')
               if field.get('name') in ('bug_status', 'resolution')}
    statuses = {value['name']: value for value in catalog.get('bug_status', ()) if value.get('name')}
    if not statuses:
        raise BugzillaError('Bugzilla не вернула список состояний.')
    resolutions = [value['name'] for value in catalog.get('resolution', ())
                   if value.get('name') and value.get('is_active', True)
                   and value['name'].upper() not in ('DUPLICATE', 'MOVED')]
    current = {bug.get('status') for bug in bugs}
    choices = {}
    for name, value in statuses.items():
        if not value.get('is_active', True) or current == {name}:
            continue
        is_open = value.get('is_open', not is_closed({'status': name}))
        if not is_open and not resolutions:
            continue
        requires_comment = False
        for existing in current - {name}:
            transitions = statuses.get(existing, {}).get('can_change_to')
            if transitions is None:
                continue
            transition = next((entry for entry in transitions if entry.get('name') == name), None)
            if transition is None:
                break
            requires_comment |= bool(transition.get('comment_required'))
        else:
            choices[name] = {'resolutions': resolutions if not is_open else (),
                             'comment_required': requires_comment}
    return choices


def update_bug_fields(url, bug_id, fields, *, login, password, comment=''):
    number = bug_number(bug_id)
    if not fields or fields.keys() - set(EDITABLE_FIELDS) or ('resolution' in fields and 'status' not in fields):
        raise BugzillaError('Выберите поля для изменения.')
    if DEADLINE_FIELD in fields:
        try:
            value = fields[DEADLINE_FIELD]
            fields = {**fields, DEADLINE_FIELD: '' if value in (None, '') else date.fromisoformat(value).isoformat()}
        except (TypeError, ValueError):
            raise BugzillaError('Укажите срок в формате ГГГГ-ММ-ДД.') from None
    params = dict(fields, ids=[int(number)])
    if comment.strip():
        params['comment'] = {'body': comment.strip()}
    try:
        result = xml_request(parse_url(url), 'Bug.update', params, login, password, number)
    except BugzillaFault as error:
        if error.code == 115:
            if fields.keys() == {DEADLINE_FIELD}:
                reason = f'Bugzilla запретила изменение поля срока ({DEADLINE_FIELD}). Проверьте права на это поле.'
            elif DEADLINE_FIELD in fields:
                reason = f'Bugzilla запретила изменение одного из полей. Проверьте права на поле срока ({DEADLINE_FIELD}).'
            else:
                reason = 'У этой учётной записи нет права менять одно из выбранных полей в Bugzilla.'
            raise BugzillaFieldPermissionError(f'{reason} Код Bugzilla 115.') from None
        if fields.keys() == {DEADLINE_FIELD}:
            reason = {
                50: 'Поле срока нельзя оставить пустым.',
                56: 'Сервер отклонил дату в поле срока.',
                104: f'Сервер не принимает поле {DEADLINE_FIELD}.',
                108: f'Сервер не распознал поле {DEADLINE_FIELD}.',
                109: 'У этой учётной записи нет права редактировать баг.',
            }.get(error.code)
            if reason:
                raise BugzillaError(f'{reason} Код Bugzilla {error.code}.') from None
        raise
    for bug in response_list(result, 'bugs'):
        if str(bug.get('id')) == number:
            return bug
    raise BugzillaError('Bugzilla не подтвердила сохранение бага.')


def deadline_value(value, zone=None):
    if isinstance(value, client.DateTime):
        value = value.value
    stamp = str(value or '').strip()
    day, *time = re.split(r'[T ]', stamp, maxsplit=1)
    if day in ('', '0000-00-00', '00000000'):
        return ''
    if len(day) == 8 and day.isascii() and day.isdecimal():
        day = f'{day[:4]}-{day[4:6]}-{day[6:]}'
    try:
        day = date.fromisoformat(day).isoformat()
    except ValueError:
        return day
    if zone is None or not time:
        return day
    from PyQt5.QtCore import QDateTime
    try:
        value = datetime.fromisoformat(day + 'T' + time[0].replace('Z', '+00:00'))
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        converted = QDateTime.fromSecsSinceEpoch(int(value.timestamp()), zone)
        return converted.date().toString('yyyy-MM-dd') if converted.isValid() else day
    except (ValueError, OverflowError, OSError):
        return day


def valid_deadline(value, zone=None):
    try:
        return date.fromisoformat(deadline_value(value, zone)).isoformat()
    except ValueError:
        return ''


def read_linked_deadlines(url, numbers, *, login, password, deadline_zone=None, ti_references=None):
    parts = parse_url(url)
    numbers = sorted({bug_number(number) for number in numbers}, key=int)
    deadlines = {}
    for offset in range(0, len(numbers), BOARD_PAGE_SIZE):
        batch = numbers[offset:offset + BOARD_PAGE_SIZE]
        requested = set(batch)
        fields = ['id', 'status', DEADLINE_FIELD]
        if ti_references is not None:
            fields.append('cf_cr_num')
        params = {'ids': batch, 'permissive': True, 'include_fields': fields}
        result = xml_request(parts, 'Bug.get', params, login, password)
        if any(fault.get('faultCode') not in (100, 101, 102) for fault in result.get('faults', [])):
            raise BugzillaError('Bugzilla не смогла прочитать сроки части связанных багов.')
        for bug in response_list(result, 'bugs'):
            number = bug_number(bug['id'])
            if number in requested and not is_closed(bug):
                reference = bug.get('cf_cr_num')
                if ti_references is not None and ti_reference_keys(reference):
                    ti_references[number] = reference
                if deadline := valid_deadline(bug.get(DEADLINE_FIELD), deadline_zone):
                    deadlines[number] = deadline
    return deadlines


def latest_linked_deadline(references, snapshot):
    snapshot = snapshot or {}
    cards = snapshot.get('cards', {})
    extra = snapshot.get('linked_deadlines', {})
    numbers = {number for value in references.get('bugs', ()) for number in reference_ids(value)}
    return max((valid_deadline(cards.get(number, {}).get(DEADLINE_FIELD)) or valid_deadline(extra.get(number))
                for number in numbers), default='')


def require_deadline_confirmation(expected, response, current, *, deadline_zone=None):
    if DEADLINE_FIELD in current:
        if deadline_value(current[DEADLINE_FIELD], deadline_zone) == expected:
            return
        raise BugzillaError('Bugzilla вернула другой срок после сохранения. Проверьте поле «Срок» на странице бага.')
    change = (response.get('changes') or {}).get(DEADLINE_FIELD) or {}
    if 'added' not in change or deadline_value(change['added'], deadline_zone) != expected:
        raise BugzillaError('Bugzilla не подтвердила новый срок. Проверьте дату на странице бага перед повтором.')


def search_board_bugs(url, project, board, employees, *, login, password, summary=None, deadline_zone=None,
                      linked_details=None, progress=None):
    names, excluded = employee_scope(employees)
    if not names:
        if excluded:
            return {}
        raise BugzillaError('В employees_bugs.json нет сотрудников для выгрузки багов.')
    parts = parse_url(url)
    project_key, board_key = project.casefold(), board.casefold()
    accessible = xml_request(parts, 'Product.get_accessible_products', {}, login, password,
                             response_timeout=BULK_RESPONSE_TIMEOUT)
    ids = response_list(accessible, 'ids')
    if not ids:
        return {}
    catalog = xml_request(parts, 'Product.get', {'ids': ids, 'include_fields': ['name', 'versions.name']}, login, password,
                          response_timeout=BULK_RESPONSE_TIMEOUT)
    cards = {}
    checked = 0
    page_size = BOARD_PAGE_SIZE
    for item in response_list(catalog, 'products'):
        if project_key not in item['name'].casefold():
            continue
        for version in dict.fromkeys(release['name'] for release in response_list(item, 'versions')):
            if board_key not in version.casefold():
                continue
            params = {'product': item['name'], 'version': version,
                      'include_fields': ['id', 'product', 'version', 'assigned_to', 'assigned_to.real_name', 'status',
                                         'creation_time', 'last_change_time', 'assigned_to_detail',
                                         'summary', 'cf_event_1', 'cf_cr_num', DEADLINE_FIELD]}
            offset, seen = 0, set()
            while True:
                try:
                    result = xml_request(parts, 'Bug.search', dict(params, offset=offset, limit=page_size),
                                         login, password, response_timeout=BOARD_PAGE_TIMEOUT)
                except BugzillaTimeout as error:
                    if error.phase != 'ожидание ответа' or page_size == BOARD_RETRY_PAGE_SIZE:
                        raise
                    page_size = BOARD_RETRY_PAGE_SIZE
                    continue
                page = [(bug_number(bug['id']), bug) for bug in response_list(result, 'bugs')]
                if not page:
                    break
                numbers = {number for number, _ in page}
                new_numbers = numbers - seen
                if not new_numbers:
                    raise BugzillaError('Bugzilla повторила страницу поиска. Сохранённые баги не изменены.')
                checked += len(new_numbers)
                seen.update(numbers)
                for number, bug in page:
                    if (project_key not in str(bug.get('product') or '').casefold()
                            or board_key not in str(bug.get('version') or '').casefold()):
                        continue
                    if linked_details is not None and number in linked_details:
                        linked_details[number] = bug
                    if excluded_assignee(str(bug.get('assigned_to') or ''), excluded):
                        continue
                    if summary is not None:
                        summary[number] = summary_fields(bug)
                    if not is_closed(bug) and matches_employee(bug, names):
                        cards[number] = card_fields(bug, deadline_zone=deadline_zone)
                if progress is not None:
                    progress(checked, len(cards))
                offset += len(page)
    return dict(sorted(cards.items(), key=lambda item: (len(item[0]), item[0])))


def refresh_board_bugs(url, numbers, employees, *, login, password, keep_unavailable=None, deadline_zone=None):
    parts = parse_url(url)
    names, excluded = employee_scope(employees)
    if not names and excluded:
        return {}
    numbers = list(dict.fromkeys(bug_number(number) for number in numbers))
    cards = {}
    for offset in range(0, len(numbers), 100):
        batch = numbers[offset:offset + 100]
        params = {'ids': batch, 'permissive': True,
                  'include_fields': ['id', 'assigned_to', 'assigned_to.real_name', 'status',
                                     'creation_time', 'last_change_time', 'assigned_to_detail',
                                     'summary', 'cf_event_1', 'cf_cr_num', DEADLINE_FIELD]}
        response = xml_request(parts, 'Bug.get', params, login, password)
        for fault in response.get('faults', []):
            code = fault.get('faultCode')
            if code not in (100, 101, 102):
                raise BugzillaError('Bugzilla не смогла обновить часть сохранённых багов.')
            number = str(fault.get('id'))
            if code == 102 and keep_unavailable and number in keep_unavailable:
                saved = keep_unavailable[number]
                if not is_closed(saved) and not excluded_assignee(str(saved.get('assigned_to') or ''), excluded):
                    cards[number] = saved
        requested = set(batch)
        for bug in response_list(response, 'bugs'):
            number = bug_number(bug['id'])
            if number in requested and not is_closed(bug) and matches_employee(bug, names, excluded):
                cards[number] = card_fields(bug, deadline_zone=deadline_zone)
    return cards


def read_bug(url, bug_id, *, login=None, password=None):
    if not url:
        raise BugzillaError('Администратор ещё не указал адрес Bugzilla.')
    parts = parse_url(url)
    number = bug_number(bug_id)
    if login is not None or password is not None:
        payload = xml_request(parts, 'Bug.get', {'ids': [number]}, login, password, number)
        if not response_list(payload, 'bugs'):
            raise BugzillaError(f'Bugzilla не вернула данные бага #{number}.')
        return json.dumps(payload, ensure_ascii=False, indent=2, default=xml_value_to_json)
    raw = request(parts, 'GET', f'/rest/bug/{number}', {'Accept': 'application/json'})
    try:
        payload = json.loads(raw)
        text = raw.decode('utf-8')
    except (ValueError, RecursionError):
        raise BugzillaError('Bugzilla вернула некорректный JSON. Проверьте базовый адрес сервера.') from None
    bugs = payload.get('bugs') if isinstance(payload, dict) and not payload.get('error') else None
    if not isinstance(bugs, list) or not bugs:
        raise BugzillaError(f'Bugzilla не вернула данные бага #{number}.')
    return text
