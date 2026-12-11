from datetime import date, timedelta
import re
import sqlite3

from . import bugzilla, installation, redmine
from .kris_queue import KrisQueue
from .store import AccessDenied, Busy


def deadline_for_coding(dates, today):
    latest = max((value for value in dates if value), default='')
    return latest if latest >= today.isoformat() else (today + timedelta(days=1)).isoformat()


def read_kris_coding_tasks(client, parent_id, ti_id, project_id):
    parent = client.issue.get(parent_id, include='children').raw()
    if str(ti_id) not in redmine.kris_ti_ids(parent) or (parent.get('project') or {}).get('id') != project_id:
        raise ValueError('Связь КРИС_ТИ с этой ТИ или проектом изменилась.')
    result = []
    for child in parent.get('children') or ():
        if not all(key in child for key in ('tracker', 'status', 'custom_fields', 'assigned_to')):
            child = {**child, **client.issue.get(child['id']).raw()}
        tracker = (child.get('tracker') or {}).get('name') or ''
        if redmine.status_key(tracker) == redmine.status_key(redmine.KRIS_CODING_TRACKER):
            result.append(child)
    return parent.get('subject') or '', result


def point_one_assignee(parent_title, tasks):
    def is_first(task):
        field_points = set(redmine.resource_ids(redmine.custom_field_values(task).get('приложение')))
        if field_points:
            return field_points == {1}
        subject = task.get('subject') or ''
        if parent_title and subject.startswith(parent_title):
            subject = subject[len(parent_title):]
        points = re.findall(r'(?<!\w)п\.\s*(\d+)(?=\s|$)', subject, re.IGNORECASE)
        return points == ['1']

    matches = [task for task in tasks if is_first(task)]
    if len(matches) != 1:
        raise ValueError('В КРИС_ТИ не удалось однозначно определить подзадачу «КРИС_КОД_Р» пункта 1.')
    assignee = matches[0].get('assigned_to') or {}
    if not assignee.get('id'):
        raise ValueError('У подзадачи «КРИС_КОД_Р» пункта 1 не назначен исполнитель.')
    return assignee


def resolve_bug_assignee(client, assignee, config, auth):
    from redminelib.exceptions import ForbiddenError, ResourceNotFoundError

    try:
        user = client.user.get(assignee['id']).raw()
    except (ForbiddenError, ResourceNotFoundError):
        user = {}
    name = ' '.join(filter(None, (user.get('firstname'), user.get('lastname')))) or assignee.get('name') or ''
    login = user.get('login') or assignee.get('login') or ''
    accounts = {value.casefold() for value in (
        user.get('mail') or '', login,
        f'{login}@{config["domain"]}' if login and '@' not in login else '') if value}
    return bugzilla.find_assignee(config['url'], accounts, name, **auth)


def send(store, client, base, task, column, redmine_url, config, auth, deadline_zone, request_id, progress):
    from PyQt5.QtCore import QDateTime
    from redminelib.exceptions import AuthError, ForbiddenError, ResourceNotFoundError

    queue = KrisQueue(store)
    board_id, ti_id = task['board_id'], task['issue_id']
    parent_id = (task.get('kris_progress') or {}).get('parent_id')
    if not parent_id:
        raise ValueError('Сначала привяжите КРИС_ТИ к карточке.')

    def context(ids):
        return queue.coding_context(board_id, ti_id, parent_id, ids, redmine_url, column, config)

    project, numbers = context(())
    project_id = installation.load_redmine_project_id(base, project)
    progress('Проверка ТИ и подзадач КРИС_КОД_Р…')
    try:
        issue = redmine.read_issue(client, ti_id)
        references = issue['issue_references']
        number = references.get('ti_number')
        if not number:
            match = redmine.TI_NUMBER.search(issue['title'])
            if match and (not references.get('parent_id') or match['revision']):
                number = match[0]
        if not number:
            raise ValueError('Не удалось определить регистрационный номер ТИ.')
        live_numbers = {value for raw in references.get('bugs', ()) for value in bugzilla.reference_ids(raw)}
        if live_numbers != numbers:
            raise ValueError('Список багов изменился в Redmine. Обновите карточку ТИ.')
        parent_title, coding_tasks = read_kris_coding_tasks(client, parent_id, ti_id, project_id)
        targets = sorted({entry['id'] for entry in coding_tasks
                          if redmine.status_key((entry.get('status') or {}).get('name') or '') != 'действие не требуется'})
        if not targets:
            raise ValueError('В КРИС_ТИ нет подзадач трекера КРИС_КОД_Р для перехода в кодирование.')
        options = redmine.kris_delegated_status_choices(client, ())
        statuses = [(uid, name) for uid, name in options.items()
                    if redmine.status_key(name) == redmine.KRIS_CODING_STATUS]
        if len(statuses) != 1:
            raise ValueError('Redmine не вернул однозначный статус «Кодирование».')
        target_id, status_name = statuses[0]
        if numbers:
            assignee = resolve_bug_assignee(client, point_one_assignee(parent_title, coding_tasks), config, auth)
    except AuthError:
        raise redmine.RedmineAuthError('Сеанс Redmine недействителен. Войдите заново.') from None
    except (ForbiddenError, ResourceNotFoundError):
        raise ValueError('Redmine не предоставил данные подзадач или исполнителя.') from None

    def recheck():
        if context(targets) != (project, numbers):
            raise ValueError('Список связанных багов или проект изменился. Откройте карточку ТИ заново.')

    processed, errors, updated = 0, [], {}
    comment = f'{number} {column}'
    with store.reserve_redmine_write(f'ti_coding:{ti_id}', 'Эту ТИ уже переводит в кодирование другой пользователь.'):
        recheck()
        url = config['url']
        snapshot = store.bugzilla_board_snapshot(board_id)
        cached = (snapshot or {}).get('cards', {})
        progress('Получение статусов и сроков багов…')
        bugs = {value: bugzilla.read_bug_details(url, value, deadline_zone=deadline_zone, **auth)
                for value in sorted(numbers, key=int)}
        if bugs:
            current = {bug.get('status') for bug in bugs.values()}
            if len(current) == 1 and redmine.status_key(next(iter(current)) or '') == redmine.KRIS_CODING_STATUS:
                status, = current
            else:
                choices = bugzilla.common_bug_statuses(url, bugs.values(), **auth)
                allowed = [name for name, options in choices.items()
                           if redmine.status_key(name) == redmine.KRIS_CODING_STATUS and not options['resolutions']]
                if len(allowed) != 1:
                    raise ValueError('Bugzilla не разрешает перевод всех связанных багов в «Кодирование».')
                status, = allowed
        today = QDateTime.currentDateTimeUtc().toTimeZone(deadline_zone).date()
        dates = [bugzilla.valid_deadline(bug[bugzilla.DEADLINE_FIELD]) if bugzilla.DEADLINE_FIELD in bug
                 else bugzilla.latest_linked_deadline({'bugs': [value]}, snapshot) for value, bug in bugs.items()]
        due = deadline_for_coding(dates, date(today.year(), today.month(), today.day()))
        for value, bug in bugs.items():
            try:
                store.write_priority.wait()
                recheck()
                progress(f'Перевод бага #{value} в кодирование…')
                changes = {}
                if bug.get('status') != status:
                    changes['status'] = status
                    if bug.get('resolution'):
                        changes['resolution'] = ''
                if (bug.get('assigned_to') or '').casefold() != assignee.casefold():
                    changes['assigned_to'] = assignee
                if changes:
                    bugzilla.update_bug_fields(url, value, changes, comment=comment, **auth)
                elif not bugzilla.has_comment(url, value, comment, **auth):
                    bugzilla.add_bug_comment(url, value, comment, **auth)
                processed += 1
                if value in cached:
                    if 'assigned_to' in changes:
                        bug = {**bug, 'assigned_to_detail': {}}
                    updated[value] = {**bug, **changes}
            except (ValueError, OSError, Busy, sqlite3.Error) as error:
                if isinstance(error, bugzilla.BugzillaAuthError):
                    raise bugzilla.BugzillaAuthError(
                        f'Обработано багов: {processed} из {len(bugs)}. {error}') from None
                errors.append(f'Баг #{value} · {error}')
                if isinstance(error, (AccessDenied, Busy, sqlite3.Error)):
                    break
        if updated:
            try:
                store.save_bugzilla_cards(board_id, config, updated, revision=snapshot['revision'])
            except (ValueError, OSError, Busy, sqlite3.Error):
                errors.append('Обновите вкладку «Баги», чтобы увидеть изменения.')
        if processed != len(bugs):
            errors.append(f'Обработано багов: {processed} из {len(bugs)}. Заявка КРИС ТИ не отправлена.')
            return None, errors
        try:
            recheck()
            progress('Отправка заявки КРИС ТИ менеджеру…')
            request = queue.enqueue_manager_edit(board_id, ti_id, parent_id, targets, redmine_url, 'status', target_id,
                                                 target_name=status_name, due_date=due, coding_column=column,
                                                 request_id=request_id)
        except (ValueError, OSError, Busy, sqlite3.Error) as error:
            errors.append(f'Багов обработано: {processed}. Проверьте отправку заявки КРИС ТИ. {error}')
            return None, errors
    return (processed, request, due), errors
