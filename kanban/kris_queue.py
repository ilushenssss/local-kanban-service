"""Store and execute delegated KRIS TI creation requests."""
import json
from datetime import date
import sqlite3
import time

from . import installation, kris_creation, redmine
from .store import AccessDenied, Busy, now


STATES = {
    'queued': 'Ожидает менеджера',
    'running': 'В работе',
    'done': 'Выполнено',
    'partial': 'Частично выполнено',
    'failed': 'Ошибка',
    'cancelled': 'Отменено',
    'interrupted': 'Результат не подтверждён',
}


class KrisQueue:
    def __init__(self, store):
        self.store = store
        self.pending_result = None

    @staticmethod
    def manager_in(c):
        return c.execute("""SELECT u.id,u.display_name FROM settings s JOIN users u ON u.id=s.value
            WHERE s.key='kris_manager' AND u.role='manager' AND u.restricted=0""").fetchone()

    @staticmethod
    def allowed_in(c, user_id):
        return c.execute("""SELECT 1 FROM users u WHERE u.id=? AND u.restricted=0 AND
            (u.role IN ('admin','manager') OR EXISTS(
                SELECT 1 FROM settings s WHERE s.key='kris_allowed:' || u.id))""", (user_id,)).fetchone() is not None

    def settings(self):
        with self.store.connection() as c:
            c.execute('BEGIN')
            actor = self.store.require(c, 'sync_integrations')
            manager = self.manager_in(c)
            people = [dict(row) for row in c.execute("""SELECT u.id,u.login,u.display_name,u.role,
                EXISTS(SELECT 1 FROM settings s WHERE s.key='kris_allowed:' || u.id) AS allowed
                FROM users u WHERE restricted=0 AND (? OR u.role='employee')
                ORDER BY display_name COLLATE NOCASE,login""", (actor['role'] == 'admin',))]
            return manager['id'] if manager else None, people

    def configure(self, manager_id, allowed, *, expected=None):
        allowed = sorted(set(allowed))

        def apply(c, _uid):
            self.store.require(c, 'admin')
            active = {row['id']: row['role'] for row in c.execute('SELECT id,role FROM users WHERE restricted=0')}
            if (manager_id is not None and active.get(manager_id) != 'manager') or not set(allowed) <= active.keys():
                raise ValueError('Список сотрудников или их роли изменились. Откройте настройки заново.')
            if expected is not None:
                manager = self.manager_in(c)
                granted = {uid for uid, in c.execute("""SELECT u.id FROM users u JOIN settings s
                    ON s.key='kris_allowed:' || u.id WHERE u.restricted=0""")}
                if (manager['id'] if manager else None) != expected[0] or granted != set(expected[1]):
                    raise ValueError('Разрешения КРИС_ТИ изменились. Откройте настройки заново.')
            c.execute("DELETE FROM settings WHERE key='kris_manager' OR key GLOB 'kris_allowed:*'")
            if manager_id is not None:
                c.execute("INSERT INTO settings VALUES('kris_manager',?)", (str(manager_id),))
            c.executemany("INSERT INTO settings VALUES(?,'1')", ((f'kris_allowed:{uid}',) for uid in allowed))
            c.execute("""UPDATE kris_requests SET state='cancelled',finished_at=?,message=?
                WHERE state='queued' AND ((operation IN ('create','manager_edit') AND manager_id IS NOT ?) OR NOT EXISTS(
                    SELECT 1 FROM users u WHERE u.id=requester_id AND u.restricted=0 AND
                    (u.role IN ('admin','manager') OR EXISTS(
                        SELECT 1 FROM settings s WHERE s.key='kris_allowed:' || u.id))))""",
                      (now(), 'Изменился менеджер или отозвано разрешение.', manager_id))
            self.store.audit_access(c, 'kris_queue_settings', {'manager_id': manager_id, 'allowed': allowed})

        self.store.write('kris_queue_settings', [manager_id, allowed, expected], apply)

    def set_employee_permissions(self, changes):
        changes = sorted(changes.items())

        def apply(c, _uid):
            self.store.require(c, 'sync_integrations')
            employees = {row[0] for row in c.execute("SELECT id FROM users WHERE role='employee' AND restricted=0")}
            if any(uid not in employees for uid, _ in changes):
                raise ValueError('Список сотрудников или их роли изменились. Откройте настройки заново.')
            for uid, allowed in changes:
                key = f'kris_allowed:{uid}'
                if allowed:
                    c.execute("INSERT OR IGNORE INTO settings VALUES(?,'1')", (key,))
                else:
                    c.execute('DELETE FROM settings WHERE key=?', (key,))
                    c.execute("""UPDATE kris_requests SET state='cancelled',finished_at=?,message=?
                        WHERE requester_id=? AND state='queued'""",
                              (now(), 'Отозвано разрешение на создание КРИС_ТИ.', uid))
            if changes:
                self.store.audit_access(c, 'kris_employee_permissions', changes)

        self.store.write('kris_employee_permissions', changes, apply)

    def creation_context(self, project):
        with self.store.connection() as c:
            c.execute('BEGIN')
            actor = self.store.actor(c)
            if self.manager_in(c) is None:
                raise ValueError('Администратору нужно выбрать менеджера для создания КРИС_ТИ.')
            if not self.allowed_in(c, actor['id']):
                raise AccessDenied('Делегированное создание КРИС_ТИ недоступно.')
            if project not in self.store.kris_projects_in(c):
                raise ValueError('Проект TeamSync больше недоступен.')
            return {'project': project}

    def append_context(self, board_id, issue_id, parent_id):
        with self.store.connection() as c:
            c.execute('BEGIN')
            requester = self.store.actor(c)
            if self.manager_in(c) is None:
                raise ValueError('Администратору нужно выбрать менеджера для выполнения заявок КРИС_ТИ.')
            return self.append_context_in(c, requester['id'], board_id, issue_id, parent_id)

    def require_requester_board_in(self, c, requester_id, board_id):
        requester = c.execute('SELECT role FROM users WHERE id=?', (requester_id,)).fetchone()
        if not self.allowed_in(c, requester_id) or not c.execute(
                'SELECT 1 FROM boards b WHERE b.id=:board AND b.archived=0 AND (' +
                self.store.board_visibility() + ')',
                {'board': board_id, 'uid': requester_id, 'role': requester['role']}).fetchone():
            raise AccessDenied('Нет разрешения на работу с подзадачами КРИС_ТИ на этой доске.')

    def append_context_in(self, c, requester_id, board_id, issue_id, parent_id, *, include_people=False):
        self.require_requester_board_in(c, requester_id, board_id)
        context = self.store.kris_card_context_in(c, board_id, issue_id, include_people=include_people)
        if type(parent_id) is not int or parent_id <= 0 or context['parent_id'] != parent_id:
            raise ValueError('Связь с КРИС_ТИ изменилась. Откройте карточку ТИ заново.')
        return context

    def enqueue(self, project, issue_id, url, rows, points, *, board_id=None, manual=None, append_parent=None):
        if type(issue_id) is not int or not 0 < issue_id <= 2**63 - 1 or (not rows and manual is None):
            raise ValueError('Укажите ID ТИ и заполните план подзадач.')
        if manual is not None and (board_id is None or not 1 <= len(manual['title'].strip()) <= redmine.KRIS_TITLE_LIMIT):
            raise ValueError('Укажите название КРИС_ТИ для карточки на доске.')
        plan = dict(rows=rows, points=points, board_id=board_id, manual=manual)
        if append_parent is not None:
            component = rows[0]['component'] if rows else None
            kinds = installation.KRIS_COMPONENT_TASKS.get(component, ())
            if (not board_id or manual is not None or component not in ('Приложение', 'БД ПИВ')
                    or len(rows) != len(kinds) or {row['tracker'] for row in rows} != set(kinds)
                    or any(row['point'] != 1 or row['component'] != component for row in rows)):
                raise ValueError('Выберите полный комплект подзадач для «Приложение» или «БД ПИВ».')
            plan['append_parent'] = append_parent

        def apply(c, uid):
            manager = self.manager_in(c)
            if manager is None:
                raise ValueError('Администратору нужно выбрать менеджера для создания КРИС_ТИ.')
            if not self.allowed_in(c, uid):
                raise AccessDenied('Делегированное создание КРИС_ТИ недоступно.')
            target = project
            if append_parent is not None:
                target = self.append_context_in(c, uid, board_id, issue_id, append_parent)['project']
            elif board_id is not None:
                context = self.store.kris_creation_context_in(c, board_id, issue_id)
                target = context['project']
            if target not in self.store.kris_projects_in(c):
                raise ValueError('Проект TeamSync больше недоступен.')
            if (self.store.redmine_settings_in(c) or {}).get('url') != url:
                raise ValueError('Адрес Redmine изменился. Откройте форму заново.')
            active = c.execute("""SELECT id FROM kris_requests WHERE plan IS NOT NULL AND redmine_url=?
                AND project=? AND issue_id=? AND state IN ('queued','running')""",
                               (url, target, issue_id)).fetchone()
            if active:
                raise ValueError(f'Для этой ТИ уже есть активная заявка #{active["id"]}.')
            return c.execute("""INSERT INTO kris_requests(requester_id,manager_id,project,issue_id,
                redmine_url,plan,state,created_at) VALUES(?,?,?,?,?,?,'queued',?)""",
                             (uid, manager['id'], target, issue_id, url,
                              json.dumps(plan, ensure_ascii=False), now())).lastrowid

        return self.store.write('kris_queue_enqueue', [project, issue_id, url, plan], apply)

    def worker_enabled(self):
        with self.store.connection() as c:
            c.execute('BEGIN')
            return self.worker_enabled_in(c, self.store.actor(c))

    def can_request_edits(self):
        with self.store.connection() as c:
            c.execute('BEGIN')
            return self.allowed_in(c, self.store.actor(c)['id'])

    def worker_enabled_in(self, c, actor):
        manager = self.manager_in(c)
        return manager is not None and manager['id'] == actor['id']

    def manager_edit_context_in(self, c, requester_id, board_id, ti_id, parent_id, issue_ids, url):
        self.require_requester_board_in(c, requester_id, board_id)
        self.store.ti_editable_link_in(c, board_id, ti_id)
        if (self.store.redmine_settings_in(c) or {}).get('url') != url:
            raise ValueError('Адрес Redmine изменился.')
        _, revision = self.store.kris_edit_context_in(c, board_id, ti_id, issue_ids, parent_id)
        name = c.execute('SELECT name FROM boards WHERE id=?', (board_id,)).fetchone()[0]
        return name.partition(' / ')[0], revision

    def enqueue_manager_edit(self, board_id, ti_id, parent_id, issue_ids, url, action, target_id, *,
                             target_name='', due_date=None, coding_column=None, request_id=None):
        issue_ids = list(dict.fromkeys(issue_ids))
        if (not issue_ids or action not in ('status', 'assign')
                or any(type(uid) is not int or uid <= 0 for uid in (parent_id, target_id, *issue_ids))):
            raise ValueError('Выберите подзадачи и целевое значение.')
        coding = action == 'status' and redmine.status_key(target_name) == redmine.KRIS_CODING_STATUS
        if coding and not due_date:
            raise ValueError('Укажите срок завершения для перехода в «Кодирование».')
        if due_date is not None:
            if not coding:
                raise ValueError('Срок можно задать только при переходе в «Кодирование».')
            due_date = date.fromisoformat(due_date).isoformat()
        plan = dict(board_id=board_id, parent_id=parent_id, issue_ids=issue_ids, action=action,
                    target_id=target_id, target_name=target_name, due_date=due_date)
        if coding_column is not None:
            if not coding:
                raise ValueError('Выберите статус «Кодирование».')
            plan['ti_coding'] = True

        def apply(c, uid):
            project, _ = self.manager_edit_context_in(c, uid, board_id, ti_id, parent_id, issue_ids, url)
            if coding_column is not None:
                self.require_coding_column_in(c, board_id, ti_id, coding_column)
            manager = self.manager_in(c)
            if manager is None:
                raise ValueError('Выберите менеджера для выполнения заявок КРИС_ТИ.')
            encoded = json.dumps(plan, ensure_ascii=False)
            if coding_column is not None:
                pending = c.execute("""SELECT id FROM kris_requests WHERE manager_id=? AND issue_id=?
                    AND requester_id=? AND redmine_url=? AND plan=? AND operation='manager_edit'
                    AND state IN ('queued','running') ORDER BY id LIMIT 1""",
                                    (manager['id'], ti_id, uid, url, encoded)).fetchone()
                if pending:
                    return pending['id']
            return c.execute("""INSERT INTO kris_requests(requester_id,manager_id,project,issue_id,
                redmine_url,plan,state,created_at,operation,next_attempt,edit_next_attempt)
                VALUES(?,?,?,?,?,?,'queued',?,'manager_edit',?,0)""",
                             (uid, manager['id'], project, ti_id, url, encoded, now(), float('inf'))).lastrowid

        return self.store.write('kris_manager_edit_enqueue', [ti_id, url, plan], apply, request_id)

    def require_coding_column_in(self, c, board_id, ti_id, expected):
        row = self.store.ti_editable_link_in(c, board_id, ti_id)
        column = c.execute('SELECT name FROM columns WHERE board_id=? AND id=?',
                           (board_id, row['column_id'])).fetchone()
        if not column or column['name'] != expected or redmine.status_key(expected) not in redmine.TI_CODING_COLUMNS:
            raise ValueError('Перевод в кодирование доступен в колонках «Согласовано с РП» и «ТИ открыто».')
        return row

    def coding_context(self, board_id, ti_id, parent_id, issue_ids, url, column, config):
        with self.store.connection() as c:
            c.execute('BEGIN')
            requester = self.store.actor(c)
            project, _ = self.manager_edit_context_in(c, requester['id'], board_id, ti_id, parent_id, issue_ids, url)
            row = self.require_coding_column_in(c, board_id, ti_id, column)
            if self.manager_in(c) is None:
                raise ValueError('Выберите менеджера для выполнения заявок КРИС_ТИ.')
            if self.store.bugzilla_settings_in(c) != config:
                raise ValueError('Настройки Bugzilla изменились.')
            return project, self.store.linked_bug_ids([row]) - {''}

    def claim(self, url):
        with self.store.connection() as c:
            c.execute('BEGIN')
            actor = self.store.actor(c)
            if (not self.worker_enabled_in(c, actor) or not c.execute("""SELECT 1 FROM kris_requests
                WHERE plan IS NOT NULL AND manager_id=? AND operation IN ('create','manager_edit') AND (state='queued' AND COALESCE(edit_next_attempt,next_attempt)<=?
                    OR state='running' AND lease_until<=?) LIMIT 1""",
                                     (actor['id'], time.time(), time.time())).fetchone()):
                return None

        def apply(c, actor):
            uid = actor['id']
            if (not self.worker_enabled_in(c, actor)
                    or (self.store.redmine_settings_in(c) or {}).get('url') != url):
                return None
            timestamp = time.time()
            c.execute("""UPDATE kris_requests SET state='interrupted',finished_at=?,message=?
                WHERE plan IS NOT NULL AND state='running' AND lease_until<=? AND manager_id=? AND operation IN ('create','manager_edit')""",
                      (now(), 'Проверьте Redmine перед повторной отправкой.', timestamp, uid))
            c.execute("""UPDATE kris_requests SET state='cancelled',finished_at=?,message=?
                WHERE state='queued' AND manager_id=? AND operation IN ('create','manager_edit') AND (redmine_url<>? OR NOT EXISTS(
                    SELECT 1 FROM users u WHERE u.id=requester_id AND u.restricted=0 AND
                    (u.role IN ('admin','manager') OR EXISTS(
                        SELECT 1 FROM settings s WHERE s.key='kris_allowed:' || u.id))))""",
                      (now(), 'Адрес Redmine изменился или отозвано разрешение.', uid, url))
            if c.execute("""SELECT 1 FROM kris_requests WHERE manager_id=? AND operation IN ('create','manager_edit')
                         AND state='running' AND plan IS NOT NULL""", (uid,)).fetchone():
                return None
            request = c.execute("""SELECT * FROM kris_requests
                WHERE manager_id=? AND operation IN ('create','manager_edit') AND state='queued' AND COALESCE(edit_next_attempt,next_attempt)<=? ORDER BY id LIMIT 1""",
                                (uid, timestamp)).fetchone()
            if request is None:
                return None
            lease = timestamp + 3600
            c.execute("UPDATE kris_requests SET state='running',started_at=?,lease_until=?,message='' WHERE id=?",
                      (now(), lease, request['id']))
            return dict(request, lease_until=lease)

        # Polling without work never takes the shared write lock.
        with self.store.exclusive(), self.store.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            result = apply(c, self.store.actor(c))
            c.commit()
            return result

    def validate(self, request, board_id=None, *, append_parent=None):
        with self.store.connection() as c:
            c.execute('BEGIN')
            actor = self.store.actor(c)
            manager = self.manager_in(c)
            active = c.execute("SELECT 1 FROM kris_requests WHERE id=? AND state='running' AND lease_until=?",
                               (request['id'], request['lease_until'])).fetchone()
            if (not active or manager is None or manager['id'] != actor['id']
                    or not self.allowed_in(c, request['requester_id'])):
                raise AccessDenied('Изменились права или выбранный менеджер.')
            if (self.store.redmine_settings_in(c) or {}).get('url') != request['redmine_url']:
                raise ValueError('Адрес Redmine изменился.')
            if request['project'] not in self.store.kris_projects_in(c):
                raise ValueError('Проект TeamSync больше недоступен.')
            if append_parent is not None:
                context = self.append_context_in(c, request['requester_id'], board_id, request['issue_id'],
                                                 append_parent, include_people=True)
            elif board_id is None:
                return {'board_name': '', 'people': self.store.kris_people_in(c)}
            else:
                requester = c.execute('SELECT role FROM users WHERE id=?', (request['requester_id'],)).fetchone()
                if requester['role'] not in ('admin', 'manager'):
                    raise AccessDenied('У отправителя больше нет прав на создание КРИС_ТИ из карточки.')
                context = self.store.kris_creation_context_in(c, board_id, request['issue_id'], include_people=True)
            if context['project'] != request['project']:
                raise ValueError('Проект доски изменился. Отправьте заявку заново.')
            return context

    def save_point_numbers(self, request, plan, point_numbers):
        stored_plan = json.dumps(dict(plan, point_numbers=point_numbers), ensure_ascii=False)

        def apply(c, uid):
            cursor = c.execute("""UPDATE kris_requests SET plan=?
                WHERE id=? AND manager_id=? AND state='running' AND lease_until=?""",
                               (stored_plan, request['id'], uid, request['lease_until']))
            if not cursor.rowcount:
                raise AccessDenied('Заявка больше не обрабатывается этим сеансом.')

        self.store.write('kris_queue_plan', [request['id'], point_numbers], apply)

    def finish(self, request, state, message='', root_id=None, count=None):
        def apply(c, uid):
            retry_at = time.time() + 60 if state == 'queued' else 0
            is_edit = request['operation'] == 'manager_edit'
            c.execute("""UPDATE kris_requests
                SET state=?,finished_at=?,next_attempt=?,edit_next_attempt=?,message=?,root_id=?,child_count=?
                WHERE id=? AND manager_id=? AND state='running' AND lease_until=?""",
                      (state, None if state == 'queued' else now(), float('inf') if is_edit else retry_at,
                       retry_at if is_edit else None, message, root_id, count, request['id'], uid,
                       request['lease_until']))

        self.store.write('kris_queue_result', [request['id'], state, root_id, count], apply)

    def cancel(self, request_id):
        def apply(c, uid):
            entry = c.execute('SELECT state, message FROM kris_requests WHERE id=? AND requester_id=?',
                              (request_id, uid)).fetchone()
            if entry is None:
                raise AccessDenied('Доступна отмена только своих заявок.')
            if entry['state'] != 'queued':
                return False
            message = 'Заявка отменена отправителем.'
            if entry['message']:
                message += '\nПредыдущая попытка · ' + entry['message']
            c.execute("""UPDATE kris_requests SET state='cancelled',finished_at=?,message=?
                         WHERE id=? AND requester_id=? AND state='queued'""",
                      (now(), message, request_id, uid))
            return True

        return self.store.write('kris_queue_cancel', [request_id], apply)

    def history(self, *, own=False):
        with self.store.connection() as c:
            c.execute('BEGIN')
            actor = self.store.actor(c) if own else self.store.require(c, 'sync_integrations')
            timestamp = time.time()
            manager = self.manager_in(c)
            entries = [dict(row) for row in c.execute("""SELECT r.id,r.project,r.issue_id,r.redmine_url,r.manager_id,
                CASE WHEN r.state='running' AND r.lease_until<=:now THEN 'interrupted' ELSE r.state END AS state,
                r.created_at,r.started_at,r.finished_at,r.root_id,r.child_count,r.message,r.operation,
                CASE WHEN r.operation IN ('manager_edit','admin_edit') THEN r.plan ELSE NULL END AS edit,
                CASE WHEN r.state='queued' THEN COALESCE(r.edit_next_attempt,r.next_attempt) END AS retry_at,
                CASE WHEN r.state='queued' AND r.manager_id=:manager THEN (
                    SELECT active.id FROM kris_requests active
                    WHERE active.manager_id=r.manager_id AND active.state='running' AND active.lease_until>:now
                        AND active.plan IS NOT NULL AND active.operation IN ('create','manager_edit')
                    ORDER BY active.id LIMIT 1
                ) END AS blocking_id,
                a.display_name AS requester,b.display_name AS manager
                FROM kris_requests r JOIN users a ON a.id=r.requester_id JOIN users b ON b.id=r.manager_id
                WHERE :requester IS NULL OR r.requester_id=:requester ORDER BY r.id DESC""",
                {'now': timestamp, 'requester': actor['id'] if own else None,
                 'manager': manager['id'] if manager else None})]
        for entry in entries:
            entry['edit'] = json.loads(entry['edit']) if entry['edit'] else None
            if entry['retry_at'] is not None and not timestamp < entry['retry_at'] < float('inf'):
                entry['retry_at'] = None
            entry['manager_changed'] = entry['state'] == 'queued' and (
                manager is None or entry['manager_id'] != manager['id'])
            del entry['manager_id']
            entry['queue_busy'] = entry['blocking_id'] is not None
            if own:
                # The employee may see that the queue is occupied, but not another employee's request ID.
                entry['blocking_id'] = None
        return entries

    def apply_manager_edit(self, client, request, plan, base):
        board_id, parent = plan['board_id'], plan['parent_id']
        ti_id, url = request['issue_id'], request['redmine_url']
        issues, action, target = plan['issue_ids'], plan['action'], plan['target_id']
        due_date = plan.get('due_date')

        def recheck(ids):
            with self.store.connection() as c:
                c.execute('BEGIN')
                actor = self.store.actor(c)
                if not self.worker_enabled_in(c, actor) or actor['id'] != request['manager_id']:
                    raise AccessDenied('Изменился менеджер КРИС_ТИ.')
                if not c.execute("""SELECT 1 FROM kris_requests WHERE id=? AND manager_id=?
                             AND state='running' AND operation='manager_edit' AND lease_until=?""",
                                 (request['id'], request['manager_id'], request['lease_until'])).fetchone():
                    raise AccessDenied('Заявка больше не выполняется.')
                return self.manager_edit_context_in(c, request['requester_id'], board_id, ti_id, parent, ids, url)

        project, revision = recheck(issues)
        if project != request['project']:
            raise ValueError('Проект доски изменился. Отправьте заявку заново.')
        project_id = installation.load_redmine_project_id(base, project)
        if action == 'assign':
            members, _ = kris_creation.project_members(client, project_id)
            if target not in members:
                raise ValueError('Исполнитель больше не входит в проект КРИС_ТИ.')
        saved, errors = [], []
        options = {'ti_coding': True} if plan.get('ti_coding') else {}
        for issue in issues:
            try:
                if recheck((issue,))[0] != project:
                    raise ValueError('Проект доски изменился.')
                redmine.change_kris_as_manager(client, ti_id, issue, parent, project_id, action, target,
                                               due_date=due_date, **options)
            except ValueError as error:
                errors.append(f'#{issue} · {error}')
                if isinstance(error, (AccessDenied, redmine.RedmineAuthError)):
                    break
            else:
                saved.append(issue)
        message = 'Обработаны подзадачи: ' + ', '.join(f'#{issue}' for issue in saved) + '.' if saved else ''
        if saved:
            try:
                progress = redmine.read_kris_children(client, parent, {})
                if not self.store.save_kris_progress(board_id, ti_id, revision, progress):
                    raise ValueError('Данные доски изменились.')
            except Exception:
                message += ' Обновите карточку ТИ на доске.'
        state = ('partial' if saved else 'failed') if errors else 'done'
        return state, '\n'.join(filter(None, (message, *errors))), parent, len(saved)

    def process_one(self, url, credentials, base):
        if self.pending_result is not None:
            self.finish(*self.pending_result)
            self.pending_result = None
        if credentials is None:
            return
        request = self.claim(url)
        if request is None:
            return

        def finish(state, message='', root_id=None, count=None):
            self.pending_result = (request, state, message, root_id, count)
            self.finish(*self.pending_result)
            self.pending_result = None

        try:
            client = redmine.connect(url, *credentials)
        except redmine.RedmineError:
            finish('queued', 'Менеджеру нужно проверить локальный вход в Redmine.')
            return
        if request['operation'] == 'manager_edit':
            try:
                result = self.apply_manager_edit(client, request, json.loads(request['plan']), base)
            except redmine.RedmineAuthError as error:
                result = 'interrupted', str(error)
            except (Busy, sqlite3.Error, OSError):
                result = 'queued', 'Общая база недоступна. Заявка будет обработана позднее.'
            except (ValueError, KeyError, TypeError) as error:
                result = 'failed', str(error)
            state, message, *summary = result
            finish(state, '\n'.join(filter(None, (f'Вход Redmine · {credentials[0]}', message))), *summary)
            return
        try:
            plan = json.loads(request['plan'])
            if isinstance(plan, list):
                plan = dict(zip(('rows', 'points'), plan))
            if not isinstance(plan, dict) or not all(isinstance(plan.get(key), list) for key in ('rows', 'points')):
                raise ValueError('В заявке на создание КРИС_ТИ отсутствует план подзадач. Отправьте её заново.')
            rows, points, manual = plan['rows'], plan['points'], plan.get('manual')
            board_id = plan.get('board_id')
            append_parent = plan.get('append_parent')
            if manual is not None and append_parent is not None:
                raise ValueError('Заявка на добавление должна содержать комплект подзадач.')
            context = self.validate(request, board_id, append_parent=append_parent)
            project_id = installation.load_redmine_project_id(base, request['project'])
            active = {person['id']: person for person in context['people']}
            created_issue = None
            for row in rows:
                employee_id = row['employee_id']
                if employee_id is not None:
                    person = active.get(employee_id)
                    if person is None or person['login'] != row['login']:
                        raise ValueError('Список исполнителей изменился. Отправьте новый план.')
                    row['name'] = person['display_name']
            with self.store.reserve_kris_parent(project_id, request['issue_id']):
                if manual is not None:
                    context = self.validate(request, board_id)
                    parent = manual['parent_id']
                    known = context['parent_id']
                    if parent and known not in (None, parent):
                        raise ValueError('Связь с КРИС_ТИ изменилась. Откройте карточку ТИ заново.')
                    root_id, created_issue = redmine.create_kris_issue(
                        client, project_id, request['issue_id'], manual['title'],
                        parent_id=parent or known, add_child=bool(parent))
                    count, error = int(bool(created_issue and created_issue != root_id)), ''
                else:
                    options = {}
                    if append_parent is not None:
                        options.update(append_parent=append_parent, request_id=request['id'])
                    saved_numbers = plan.get('point_numbers')
                    if saved_numbers is not None:
                        options['point_numbers'] = {int(point): number for point, number in saved_numbers.items()}
                    args = (client, project_id, context['board_name'], request['issue_id'], url, rows, points)
                    reviewed = kris_creation.review_plan(*args, **options)
                    self.validate(request, board_id, append_parent=append_parent)
                    if saved_numbers is None and reviewed.get('point_numbers'):
                        self.save_point_numbers(request, plan, reviewed['point_numbers'])
                    root_id, count, error = kris_creation.create_plan(*args, reviewed=reviewed, **options)
        except redmine.RedmineAuthError:
            finish('interrupted', 'Сеанс Redmine прерван. Проверьте уже созданные задачи.')
        except (Busy, sqlite3.Error, OSError):
            finish('queued', 'Общая база недоступна. Заявка будет обработана позднее.')
        except (ValueError, KeyError, TypeError) as error:
            finish('failed', str(error))
        else:
            message = f'Создана задача #{created_issue}.' if created_issue else error
            if root_id and board_id is not None:
                try:
                    parent = client.issue.get(root_id, include='children').raw()
                    if str(request['issue_id']) not in redmine.kris_ti_ids(parent):
                        raise ValueError('Redmine не подтвердил связь с ТИ.')
                    progress = redmine.read_kris_children(client, root_id, {}, parent=parent)
                    if not self.store.save_kris_progress(board_id, request['issue_id'], context['revision'], progress):
                        message = '\n'.join(filter(None, (message, 'Обновите карточку ТИ на доске.')))
                except Exception:
                    message = '\n'.join(filter(None, (message, 'Обновите карточку ТИ на доске.')))
            finish('partial' if root_id and error else 'failed' if error else 'done', message, root_id, count)
