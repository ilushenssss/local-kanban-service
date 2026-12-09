"""Store and execute delegated KRIS TI creation requests."""
import json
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
                WHERE state='queued' AND (manager_id IS NOT ? OR NOT EXISTS(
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
            if board_id is not None:
                context = self.store.kris_creation_context_in(c, board_id, issue_id)
                target = context['project']
                if append_parent is not None and context['parent_id'] != append_parent:
                    raise ValueError('Связь с КРИС_ТИ изменилась. Откройте карточку заново.')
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
            actor = self.store.actor(c)
            manager = self.manager_in(c)
            return manager is not None and manager['id'] == actor['id']

    def claim(self, url):
        with self.store.connection() as c:
            c.execute('BEGIN')
            actor = self.store.actor(c)
            manager = self.manager_in(c)
            if manager is None or actor['id'] != manager['id'] or not c.execute("""SELECT 1 FROM kris_requests
                WHERE plan IS NOT NULL AND manager_id=? AND (state='queued' AND next_attempt<=?
                    OR state='running' AND lease_until<=?) LIMIT 1""", (actor['id'], time.time(), time.time())).fetchone():
                return None

        def apply(c, uid):
            manager = self.manager_in(c)
            if manager is None or uid != manager['id'] or (self.store.redmine_settings_in(c) or {}).get('url') != url:
                return None
            timestamp = time.time()
            c.execute("""UPDATE kris_requests SET state='interrupted',finished_at=?,message=?
                WHERE plan IS NOT NULL AND state='running' AND lease_until<=? AND manager_id=?""",
                      (now(), 'Проверьте Redmine перед повторной отправкой.', timestamp, uid))
            c.execute("""UPDATE kris_requests SET state='cancelled',finished_at=?,message=?
                WHERE state='queued' AND manager_id=? AND (redmine_url<>? OR NOT EXISTS(
                    SELECT 1 FROM users u WHERE u.id=requester_id AND u.restricted=0 AND
                    (u.role IN ('admin','manager') OR EXISTS(
                        SELECT 1 FROM settings s WHERE s.key='kris_allowed:' || u.id))))""",
                      (now(), 'Адрес Redmine изменился или отозвано разрешение.', uid, url))
            if c.execute("SELECT 1 FROM kris_requests WHERE manager_id=? AND state='running' AND plan IS NOT NULL",
                         (uid,)).fetchone():
                return None
            request = c.execute("""SELECT * FROM kris_requests
                WHERE manager_id=? AND state='queued' AND next_attempt<=? ORDER BY id LIMIT 1""",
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
            result = apply(c, self.store.actor(c)['id'])
            c.commit()
            return result

    def validate(self, request, board_id=None):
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
            if board_id is None:
                return {'board_name': '', 'people': self.store.kris_people_in(c)}
            requester = c.execute('SELECT role FROM users WHERE id=?', (request['requester_id'],)).fetchone()
            if requester['role'] not in ('admin', 'manager'):
                raise AccessDenied('У отправителя больше нет прав на создание КРИС_ТИ из карточки.')
            context = self.store.kris_creation_context_in(c, board_id, request['issue_id'], include_people=True)
            if context['project'] != request['project']:
                raise ValueError('Проект доски изменился. Отправьте заявку заново.')
            return context

    def finish(self, request, state, message='', root_id=None, count=None):
        def apply(c, uid):
            c.execute("""UPDATE kris_requests SET state=?,finished_at=?,next_attempt=?,message=?,root_id=?,child_count=?
                WHERE id=? AND manager_id=? AND state='running' AND lease_until=?""",
                      (state, None if state == 'queued' else now(), time.time() + 60 if state == 'queued' else 0,
                       message, root_id, count, request['id'], uid, request['lease_until']))

        self.store.write('kris_queue_result', [request['id'], state, root_id, count], apply)

    def history(self, *, own=False):
        with self.store.connection() as c:
            c.execute('BEGIN')
            actor = self.store.actor(c) if own else self.store.require(c, 'sync_integrations')
            return [dict(row) for row in c.execute("""SELECT r.id,r.project,r.issue_id,r.redmine_url,
                CASE WHEN r.state='running' AND r.lease_until<=? THEN 'interrupted' ELSE r.state END AS state,
                r.created_at,r.started_at,r.finished_at,r.root_id,r.child_count,r.message,
                a.display_name AS requester,b.display_name AS manager
                FROM kris_requests r JOIN users a ON a.id=r.requester_id JOIN users b ON b.id=r.manager_id
                WHERE ? IS NULL OR r.requester_id=? ORDER BY r.id DESC""",
                (time.time(), actor['id'] if own else None, actor['id']))]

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
        try:
            plan = json.loads(request['plan'])
            if isinstance(plan, list):
                plan = dict(zip(('rows', 'points'), plan))
            board_id = plan.get('board_id')
            context = self.validate(request, board_id)
            rows, points, manual = plan['rows'], plan['points'], plan.get('manual')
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
                    append_parent = plan.get('append_parent')
                    options = {}
                    if append_parent is not None:
                        if context['parent_id'] != append_parent:
                            raise ValueError('Связь с КРИС_ТИ изменилась. Откройте карточку заново.')
                        options['append_parent'] = append_parent
                        rows = [dict(row, description=f'{row["component"]}\n\nЗаявка TeamSync #{request["id"]}.')
                                for row in rows]
                    args = (client, project_id, context['board_name'], request['issue_id'], url, rows, points)
                    reviewed = kris_creation.review_plan(*args, **options)
                    self.validate(request, board_id)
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
