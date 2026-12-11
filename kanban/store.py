import contextlib
import datetime as dt
import getpass
import hashlib
import json
import logging
import os
import re
from pathlib import Path
import shutil
import socket
import sqlite3
import time
import uuid

from . import bugzilla
from .redmine import (TI_NUMBER, basis_number, bug_reference_values, issue_label, status_key, ti_bug_deadline_tone, ti_column_name, ti_numbers,
                      ti_sort_key, uot_cancelled, uot_name_key, validate_url)
from .write_priority import WritePriority


SCHEMA_VERSION = 20
ACTIVITY_INTERVAL_SECONDS = 60
CHAT_TYPING_SECONDS = 7
BOARD_TASK_EDITOR = 'task_editor'
RESTRICTED_SCREEN_TEXT = 'Доступ в TeamSync ограничен администратором'
RESTART_DELAY_SECONDS = 60


TASK_NOTICE_UNREAD = " AND NOT EXISTS (SELECT 1 FROM settings WHERE key='notice_read:task:' || :uid || ':' || n.id)"
CHAT_NOTICE_UNREAD = " AND NOT EXISTS (SELECT 1 FROM settings WHERE key='notice_read:chat:' || :uid || ':' || m.id)"
AVATAR_IMAGES = ("SELECT u.login,s.value FROM users u JOIN settings s ON s.key='avatar:' || u.id "
                 "WHERE typeof(s.value)='blob' AND u.id IN ")


def mention_logins(text):
    return {quoted or simple for quoted, simple in
            re.findall(r'(?<![\w@])@(?:\[([^\]\r\n]+)\]|([\w-]+(?:[.\\][\w-]+)*))', text)}


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


class DatabaseTooNew(RuntimeError):
    def __init__(self, version):
        super().__init__(
            'Версия схемы базы — v{}, этот клиент поддерживает до v{}. '
            'Обновите файлы TeamSync и запустите приложение из обновлённой папки.'.format(version, SCHEMA_VERSION)
        )


class Conflict(Exception):
    def __init__(self, current):
        super().__init__('Задача изменена другим сотрудником. Ваши изменения сохранены в форме.')
        self.current = current


class AccessDenied(ValueError):
    pass


class AccessRestricted(AccessDenied):
    def __init__(self, message=''):
        self.screen_message = message or RESTRICTED_SCREEN_TEXT
        super().__init__(message or 'Доступ к TeamSync ограничен администратором.')

class StickerRestricted(AccessDenied):
    def __init__(self):
        super().__init__('Администратор ограничил доступ к стикерам.')


class Busy(Exception):
    pass


SCHEMA = '''
CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, login TEXT NOT NULL UNIQUE, display_name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS boards(id INTEGER PRIMARY KEY, name TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS board_members(board_id INTEGER REFERENCES boards(id), user_id INTEGER REFERENCES users(id), role TEXT NOT NULL DEFAULT 'editor', PRIMARY KEY(board_id,user_id));
CREATE TABLE IF NOT EXISTS columns(id INTEGER PRIMARY KEY, board_id INTEGER NOT NULL REFERENCES boards(id), name TEXT NOT NULL, position INTEGER NOT NULL, is_done INTEGER NOT NULL DEFAULT 0, wip_limit INTEGER CHECK(wip_limit IS NULL OR wip_limit>0), UNIQUE(id,board_id));
CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, board_id INTEGER NOT NULL REFERENCES boards(id), column_id INTEGER NOT NULL, number INTEGER NOT NULL, title TEXT NOT NULL CHECK(length(trim(title))>0), description TEXT NOT NULL DEFAULT '', priority TEXT NOT NULL DEFAULT 'Обычный', due_date TEXT, position INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, completed_at TEXT, archived INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1, FOREIGN KEY(column_id,board_id) REFERENCES columns(id,board_id), UNIQUE(board_id,number));
CREATE TABLE IF NOT EXISTS task_assignees(task_id INTEGER REFERENCES tasks(id), user_id INTEGER REFERENCES users(id), PRIMARY KEY(task_id,user_id));
CREATE TABLE IF NOT EXISTS labels(id INTEGER PRIMARY KEY, board_id INTEGER REFERENCES boards(id), name TEXT NOT NULL, UNIQUE(board_id,name));
CREATE TABLE IF NOT EXISTS task_labels(task_id INTEGER REFERENCES tasks(id), label_id INTEGER REFERENCES labels(id), PRIMARY KEY(task_id,label_id));
CREATE TABLE IF NOT EXISTS checklist_items(id INTEGER PRIMARY KEY, task_id INTEGER REFERENCES tasks(id), text TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, position INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS comments(id INTEGER PRIMARY KEY, task_id INTEGER REFERENCES tasks(id), user_id INTEGER REFERENCES users(id), body TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attachments(id INTEGER PRIMARY KEY, task_id INTEGER REFERENCES tasks(id), user_id INTEGER REFERENCES users(id), original_name TEXT NOT NULL, stored_name TEXT NOT NULL UNIQUE, size INTEGER NOT NULL, sha256 TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS task_history(id INTEGER PRIMARY KEY, task_id INTEGER REFERENCES tasks(id), user_id INTEGER REFERENCES users(id), created_at TEXT NOT NULL, operation TEXT NOT NULL, changes TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS request_deduplication(id TEXT PRIMARY KEY, operation TEXT NOT NULL, fingerprint TEXT NOT NULL, result TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kris_requests(
    id INTEGER PRIMARY KEY AUTOINCREMENT, requester_id INTEGER NOT NULL REFERENCES users(id),
    manager_id INTEGER NOT NULL REFERENCES users(id), project TEXT NOT NULL, issue_id INTEGER NOT NULL,
    redmine_url TEXT NOT NULL, plan TEXT, state TEXT NOT NULL,
    created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
    lease_until REAL NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
    root_id INTEGER, child_count INTEGER, message TEXT NOT NULL DEFAULT '',
    operation TEXT NOT NULL DEFAULT 'create', edit_next_attempt REAL);
CREATE INDEX IF NOT EXISTS kris_requests_queue ON kris_requests(manager_id,state,id);
CREATE TABLE IF NOT EXISTS ti_open_notifications(
    id INTEGER PRIMARY KEY AUTOINCREMENT, board_id INTEGER NOT NULL, issue_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id), label TEXT NOT NULL, created_at TEXT NOT NULL,
    FOREIGN KEY(board_id,issue_id) REFERENCES redmine_links(board_id,issue_id) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS ti_open_notifications_user ON ti_open_notifications(user_id,id);
CREATE TABLE IF NOT EXISTS ti_comments(
    id INTEGER PRIMARY KEY, board_id INTEGER NOT NULL REFERENCES boards(id), issue_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id), body TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ti_comments_thread ON ti_comments(board_id,issue_id,id);
CREATE TABLE IF NOT EXISTS ti_mention_notifications(
    id INTEGER PRIMARY KEY AUTOINCREMENT, comment_id INTEGER NOT NULL REFERENCES ti_comments(id),
    user_id INTEGER NOT NULL REFERENCES users(id), UNIQUE(comment_id,user_id));
CREATE INDEX IF NOT EXISTS ti_mention_notifications_user ON ti_mention_notifications(user_id,id);
CREATE TABLE IF NOT EXISTS ti_comment_reads(
    comment_id INTEGER NOT NULL REFERENCES ti_comments(id),
    user_id INTEGER NOT NULL REFERENCES users(id), PRIMARY KEY(comment_id,user_id));
CREATE INDEX IF NOT EXISTS task_board_column ON tasks(board_id,archived,column_id,position);
CREATE INDEX IF NOT EXISTS task_due ON tasks(due_date);
CREATE INDEX IF NOT EXISTS history_task ON task_history(task_id,id);
CREATE INDEX IF NOT EXISTS comments_task ON comments(task_id,id);
CREATE INDEX IF NOT EXISTS attachments_task ON attachments(task_id);
CREATE INDEX IF NOT EXISTS assignees_user ON task_assignees(user_id,task_id);
CREATE INDEX IF NOT EXISTS task_labels_label ON task_labels(label_id,task_id);
CREATE TRIGGER IF NOT EXISTS immutable_history_update BEFORE UPDATE ON task_history BEGIN SELECT RAISE(ABORT,'history is immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_history_delete BEFORE DELETE ON task_history BEGIN SELECT RAISE(ABORT,'history is immutable'); END;
'''


class Store:
    def __init__(self, folder, login=None, timeout=10):
        self.folder = Path(folder).absolute()
        self.login = login or getpass.getuser()
        self.timeout = timeout
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / 'attachments').mkdir(exist_ok=True)
        self.db = self.folder / 'kanban.db'
        self.lock = self.folder / 'kanban.lock'
        self.write_priority = WritePriority(self.folder / 'write-priority', self.write_role)
        with self._exclusive():
            with self.connection() as c:
                version = c.execute('PRAGMA user_version').fetchone()[0]
                if version > SCHEMA_VERSION:
                    raise DatabaseTooNew(version)
                c.executescript(SCHEMA)
                c.execute('BEGIN IMMEDIATE')
                c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(1,?)', (now(),))
                if version < 2:
                    c.execute('CREATE TABLE IF NOT EXISTS team_messages(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), body TEXT NOT NULL, created_at TEXT NOT NULL)')
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(2,?)', (now(),))
                    c.execute('PRAGMA user_version=2')
                if version < 3 and 'role' not in {r[1] for r in c.execute('PRAGMA table_info(users)')}:
                    c.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'employee' CHECK(role IN ('admin','manager','employee'))")
                    c.execute('ALTER TABLE boards ADD COLUMN owner_id INTEGER REFERENCES users(id)')
                    c.execute("CREATE UNIQUE INDEX one_admin ON users(role) WHERE role='admin'")
                    c.execute('CREATE TABLE access_history(id INTEGER PRIMARY KEY, actor TEXT NOT NULL, created_at TEXT NOT NULL, operation TEXT NOT NULL, payload TEXT NOT NULL)')
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(3,?)', (now(),))
                    c.execute('PRAGMA user_version=3')
                if 'kind' not in {r[1] for r in c.execute('PRAGMA table_info(team_messages)')}:
                    c.execute("ALTER TABLE team_messages ADD COLUMN kind TEXT NOT NULL DEFAULT 'text' CHECK(kind IN ('text','sticker'))")
                c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(4,?)', (now(),))
                if 'board_id' not in {r[1] for r in c.execute('PRAGMA table_info(team_messages)')}:
                    c.execute('ALTER TABLE team_messages ADD COLUMN board_id INTEGER REFERENCES boards(id)')
                    if c.execute('SELECT 1 FROM team_messages LIMIT 1').fetchone():
                        matches = c.execute('SELECT id FROM boards WHERE name=? AND archived=0', ('С-А',)).fetchall()
                        if len(matches) > 1:
                            raise ValueError('Несколько досок «С-А»: оставьте это название только у одной перед обновлением')
                        if matches:
                            target = matches[0][0]
                        else:
                            admin = c.execute("SELECT id FROM users WHERE role='admin'").fetchone()
                            target = c.execute('INSERT INTO boards(name,created_at,owner_id) VALUES(?,?,?)', ('С-А', now(), admin[0] if admin else None)).lastrowid
                            for position, title in enumerate(['Бэклог', 'В работе', 'На проверке', 'Готово']):
                                c.execute('INSERT INTO columns(id,board_id,name,position,is_done) VALUES(?,?,?,?,?)', (self.next_column_id(c), target, title, position, int(position == 3)))
                        c.execute('UPDATE team_messages SET board_id=?', (target,))
                        for setting in c.execute("SELECT key,value FROM settings WHERE key LIKE 'team_read:%'").fetchall():
                            key = 'board_read:' + json.dumps([setting['key'][len('team_read:'):], target])
                            c.execute('INSERT OR IGNORE INTO settings VALUES(?,?)', (key, setting['value']))
                c.execute('CREATE INDEX IF NOT EXISTS team_messages_board ON team_messages(board_id,id)')
                c.execute('CREATE TABLE IF NOT EXISTS retired_labels(board_id INTEGER NOT NULL REFERENCES boards(id),name TEXT NOT NULL,PRIMARY KEY(board_id,name))')
                c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(5,?)', (now(),))
                if 'personal' not in {r[1] for r in c.execute('PRAGMA table_info(boards)')}:
                    c.execute('ALTER TABLE boards ADD COLUMN personal INTEGER NOT NULL DEFAULT 0 CHECK(personal IN (0,1))')
                c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(6,?)', (now(),))
                c.execute('CREATE TABLE IF NOT EXISTS task_notifications(id INTEGER PRIMARY KEY,history_id INTEGER NOT NULL REFERENCES task_history(id),user_id INTEGER NOT NULL REFERENCES users(id),UNIQUE(history_id,user_id))')
                c.execute('CREATE INDEX IF NOT EXISTS task_notifications_user ON task_notifications(user_id,id)')
                c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(7,?)', (now(),))
                if version < 8:
                    c.execute('CREATE TABLE IF NOT EXISTS task_subscriptions(task_id INTEGER REFERENCES tasks(id),user_id INTEGER REFERENCES users(id),PRIMARY KEY(task_id,user_id))')
                    c.execute('CREATE INDEX IF NOT EXISTS checklist_task ON checklist_items(task_id)')
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(8,?)', (now(),))
                if version < 9:
                    if 'restricted' not in {r[1] for r in c.execute('PRAGMA table_info(users)')}:
                        c.execute('ALTER TABLE users ADD COLUMN restricted INTEGER NOT NULL DEFAULT 0 CHECK(restricted IN (0,1))')
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(9,?)', (now(),))
                    c.execute('PRAGMA user_version=9')
                if version < 10:
                    c.execute('''CREATE TABLE IF NOT EXISTS redmine_links(
                        board_id INTEGER NOT NULL REFERENCES boards(id),
                        issue_id INTEGER NOT NULL CHECK(issue_id>0),
                        title TEXT NOT NULL,
                        status TEXT NOT NULL,
                        column_id INTEGER NOT NULL,
                        revision INTEGER NOT NULL DEFAULT 1,
                        PRIMARY KEY(board_id,issue_id),
                        FOREIGN KEY(column_id,board_id) REFERENCES columns(id,board_id))''')
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(10,?)', (now(),))
                    c.execute('PRAGMA user_version=10')
                if version < 11:
                    if 'tracker_name' not in {row[1] for row in c.execute('PRAGMA table_info(redmine_links)')}:
                        c.execute("ALTER TABLE redmine_links ADD COLUMN tracker_name TEXT NOT NULL DEFAULT ''")
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(11,?)', (now(),))
                    c.execute('PRAGMA user_version=11')
                if version < 12:
                    if 'approvals' not in {row[1] for row in c.execute('PRAGMA table_info(redmine_links)')}:
                        c.execute("ALTER TABLE redmine_links ADD COLUMN approvals TEXT NOT NULL DEFAULT '[]'")
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(12,?)', (now(),))
                    c.execute('PRAGMA user_version=12')
                if version < 13:
                    if 'issue_references' not in {row[1] for row in c.execute('PRAGMA table_info(redmine_links)')}:
                        c.execute("ALTER TABLE redmine_links ADD COLUMN issue_references TEXT NOT NULL DEFAULT '{}'")
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(13,?)', (now(),))
                    c.execute('PRAGMA user_version=13')
                if version < 14:
                    if 'kris_progress' not in {row[1] for row in c.execute('PRAGMA table_info(redmine_links)')}:
                        c.execute("ALTER TABLE redmine_links ADD COLUMN kris_progress TEXT NOT NULL DEFAULT 'null'")
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(14,?)', (now(),))
                    c.execute('PRAGMA user_version=14')
                if version < 15:
                    if 'source' not in {row[1] for row in c.execute('PRAGMA table_info(redmine_links)')}:
                        c.execute("ALTER TABLE redmine_links ADD COLUMN source TEXT NOT NULL DEFAULT 'legacy'")
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(15,?)', (now(),))
                    c.execute('PRAGMA user_version=15')
                if version < 16:
                    c.execute('''CREATE TABLE IF NOT EXISTS team_stickers(
                        message_id INTEGER PRIMARY KEY REFERENCES team_messages(id),
                        stored_name TEXT NOT NULL UNIQUE, sha256 TEXT NOT NULL, size INTEGER NOT NULL,
                        width INTEGER NOT NULL, height INTEGER NOT NULL, image_png BLOB)''')
                    if 'image_png' not in {row[1] for row in c.execute('PRAGMA table_info(team_stickers)')}:
                        c.execute('ALTER TABLE team_stickers ADD COLUMN image_png BLOB')
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(16,?)', (now(),))
                    c.execute('PRAGMA user_version=16')
                if version < 17:
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(17,?)', (now(),))
                    c.execute('PRAGMA user_version=17')
                if version < 18:
                    if 'operation' not in {row[1] for row in c.execute('PRAGMA table_info(kris_requests)')}:
                        c.execute("ALTER TABLE kris_requests ADD COLUMN operation TEXT NOT NULL DEFAULT 'create'")
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(18,?)', (now(),))
                    c.execute('PRAGMA user_version=18')
                if version < 19:
                    c.execute("""UPDATE kris_requests SET state='cancelled',finished_at=?,message=?
                                 WHERE operation='admin_edit' AND state='queued'""",
                              (now(), 'Изменился порядок обработки. Отправьте заявку менеджеру заново.'))
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(19,?)', (now(),))
                    c.execute('PRAGMA user_version=19')
                if version < 20:
                    if 'edit_next_attempt' not in {row[1] for row in c.execute('PRAGMA table_info(kris_requests)')}:
                        c.execute('ALTER TABLE kris_requests ADD COLUMN edit_next_attempt REAL')
                    # Older clients already running still use next_attempt alone to claim requests.
                    c.execute("""UPDATE kris_requests SET edit_next_attempt=next_attempt,next_attempt=?
                                 WHERE operation='manager_edit' AND state='queued' AND edit_next_attempt IS NULL""",
                              (float('inf'),))
                    c.execute('INSERT OR IGNORE INTO schema_migrations VALUES(20,?)', (now(),))
                    c.execute('PRAGMA user_version=20')
                c.execute("""CREATE TRIGGER IF NOT EXISTS restrict_new_users
                    AFTER INSERT ON users
                    WHEN NEW.restricted=0 AND NEW.role<>'admin' AND EXISTS(SELECT 1 FROM users WHERE role='admin')
                    BEGIN
                        UPDATE users SET restricted=1 WHERE id=NEW.id;
                        INSERT INTO settings VALUES('employee_awaiting_join:' || NEW.id, '1');
                    END""")
                uid = self.user(c, self.login, joining=True)
                restricted = c.execute('SELECT restricted FROM users WHERE id=?', (uid,)).fetchone()[0]
                has_admin = c.execute("SELECT 1 FROM users WHERE role='admin'").fetchone() is not None
                if restricted and has_admin:
                    self.record_join_in(c, uid, 'user_access_requested')
                c.commit()
                if restricted and has_admin:
                    raise self.access_restriction_in(c, uid)

    @staticmethod
    def access_restriction_in(c, user_id):
        row = c.execute('SELECT value FROM settings WHERE key=?', (f'access_restriction_message:{user_id}',)).fetchone()
        return AccessRestricted(row[0] if row else '')

    def actor(self, c):
        if not c.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
            raise AccessDenied('Администратор не назначен. Выполните tools/init_admin.py на сервере.')
        row = c.execute('SELECT * FROM users WHERE login=?', (self.login,)).fetchone()
        if not row:
            raise AccessDenied('Пользователь не зарегистрирован')
        if row['restricted']:
            raise self.access_restriction_in(c, row['id'])
        return row

    def visible_boards(self, c, actor=None):
        actor = actor if actor is not None else self.actor(c)
        return [dict(r) for r in c.execute('SELECT b.* FROM boards b WHERE b.archived=0 AND (' + self.board_visibility() + ') ORDER BY b.id', {'uid': actor['id'], 'role': actor['role']})]

    @staticmethod
    def board_visibility(uid=':uid', role=':role'):
        return (f'(b.personal=1 AND b.owner_id={uid}) OR (b.personal=0 AND '
                f'({role} IN ("admin","manager") OR b.owner_id={uid} OR EXISTS(SELECT 1 FROM board_members m '
                f'WHERE m.board_id=b.id AND m.user_id={uid})))')

    def require(self, c, action='read', board_id=None):
        actor = self.actor(c)
        board = None
        if board_id is not None:
            board = c.execute('SELECT * FROM boards WHERE id=?', (board_id,)).fetchone()
            if board and board['personal']:
                if board['owner_id'] != actor['id'] or action not in (
                        'read', 'edit', 'manage', 'create_task', 'create_local_task', 'archive_task'):
                    raise AccessDenied('Личная доска доступна только владельцу')
                return actor
        if action == 'create_personal_board':
            return actor
        if actor['role'] == 'admin':
            return actor
        allowed = action == 'read' and board_id is None
        if board_id is not None:
            manager = actor['role'] == 'manager'
            active_shared = bool(board and not board['archived'])
            if action == 'sync_integrations':
                allowed = manager and active_shared
            elif manager and active_shared and action == 'read':
                allowed = True
            else:
                member = self.board_member(c, board_id, actor['id'])
                owner = board and board['owner_id'] == actor['id']
                allowed = bool(board and (member or owner))
                if action == 'manage':
                    allowed = self.can_manage_board(actor, board)
                elif action in ('create_task', 'archive_task'):
                    allowed = allowed and manager
                elif action in ('create_local_task', 'edit'):
                    allowed = allowed and (manager or bool(member and member['role'] == BOARD_TASK_EDITOR))
        elif action in ('create_board', 'sync_integrations'):
            allowed = actor['role'] == 'manager'
        if not allowed:
            raise AccessDenied('Недостаточно прав или доступ к доске отозван')
        return actor

    @staticmethod
    def can_manage_board(actor, board):
        if not board:
            return False
        if board['personal']:
            return board['owner_id'] == actor['id']
        return actor['role'] == 'admin' or (actor['role'] == 'manager' and board['owner_id'] == actor['id'])

    @staticmethod
    def board_member(c, board_id, user_id):
        return c.execute('SELECT role FROM board_members WHERE board_id=? AND user_id=?', (board_id, user_id)).fetchone()

    def profile(self):
        with self.connection() as c:
            return dict(self.actor(c))

    def own_avatar(self):
        with self.connection() as c:
            uid = self.actor(c)['id']
            return dict(c.execute(AVATAR_IMAGES + '(?)', (uid,))).get(self.login)

    def set_avatar(self, source):
        from .avatars import prepare_avatar
        image = prepare_avatar(source) if source is not None else None

        def apply(c, uid):
            key = f'avatar:{uid}'
            if image is None:
                c.execute('DELETE FROM settings WHERE key=?', (key,))
            else:
                c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, image))
            return True

        self.write('avatar', [hashlib.sha256(image).hexdigest() if image is not None else None], apply)
        return image

    def audit_access(self, c, operation, payload):
        c.execute('INSERT INTO access_history(actor,created_at,operation,payload) VALUES(?,?,?,?)',
                  (self.login, now(), operation, json.dumps(payload, ensure_ascii=False)))

    def initialize_admin(self, login):
        """Offline bootstrap only. Existing administrator cannot be replaced here."""
        with self.exclusive(), self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
                raise ValueError('Администратор уже назначен. Передайте права из приложения.')
            uid = self.user(c, login)
            c.execute("UPDATE users SET role='admin',restricted=0 WHERE id=?", (uid,))
            c.execute('DELETE FROM settings WHERE key=?', (f'employee_awaiting_join:{uid}',))
            c.execute('UPDATE boards SET owner_id=? WHERE owner_id IS NULL', (uid,))
            self.audit_access(c, 'initialize_admin', {'login': login})
            c.commit()
        return uid

    def access_users(self):
        with self.connection() as c:
            self.require(c, 'admin')
            return [dict(r) for r in c.execute('SELECT * FROM users ORDER BY display_name')]

    def employee_directory(self):
        with self.connection() as c:
            c.execute('BEGIN')
            role = self.actor(c)['role']
            admin = role == 'admin'
            fields = ("u.*,EXISTS(SELECT 1 FROM settings WHERE key='stickers_restricted:' || u.id) AS stickers_restricted,"
                      "EXISTS(SELECT 1 FROM settings WHERE key='uot_sector_head:' || u.id) AS uot_sector_head"
                      if admin else 'u.id,u.display_name,u.restricted')
            show_activity = role in ('admin', 'manager')
            activity_field = ',a.value AS last_active_at' if show_activity else ''
            activity_join = "LEFT JOIN settings a ON a.key='employee_activity:' || u.id " if show_activity else ''
            users = [dict(row) for row in c.execute(
                "SELECT " + fields + ",s.value AS avatar" + activity_field + " FROM users u "
                "LEFT JOIN settings s ON s.key='avatar:' || u.id "
                + activity_join + "WHERE u.restricted=0 OR ? ORDER BY u.display_name,u.id", (role != 'employee',))]
            result = {'users': users, 'permissions': {'manage': admin, 'view_activity': show_activity}}
            if show_activity:
                timezone = c.execute("SELECT value FROM settings WHERE key='timezone'").fetchone()
                result['timezone'] = timezone[0] if timezone else 'UTC'
            return result

    def record_activity(self):
        stamp = now()
        cutoff = (dt.datetime.fromisoformat(stamp.replace('Z', '+00:00'))
                  - dt.timedelta(seconds=ACTIVITY_INTERVAL_SECONDS)).isoformat().replace('+00:00', 'Z')
        with self._exclusive(), self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            actor = self.actor(c)
            uid = actor['id']
            if actor['role'] != 'admin':
                self.record_join_in(c, uid, 'user_joined')
            key = f'employee_activity:{uid}'
            c.execute('''INSERT OR REPLACE INTO settings(key,value) SELECT :key,:stamp
                WHERE NOT EXISTS(SELECT 1 FROM settings WHERE key=:key AND value>:cutoff)''',
                      {'key': key, 'stamp': stamp, 'cutoff': cutoff})
            c.commit()

    def record_join_in(self, c, user_id, operation):
        if c.execute('DELETE FROM settings WHERE key=?', (f'employee_awaiting_join:{user_id}',)).rowcount:
            self.audit_access(c, operation, user_id)

    def employee_profile(self, user_id):
        with self.connection() as c:
            c.execute('BEGIN')
            actor = self.actor(c)
            row = c.execute('''SELECT u.display_name,s.value AS avatar, u.id<>? AND u.restricted=0 AS can_message FROM users u
                LEFT JOIN settings s ON s.key='avatar:' || u.id
                WHERE u.id=? AND (u.restricted=0 OR ?)''', (actor['id'], user_id, actor['role'] != 'employee')).fetchone()
            if row is None:
                raise AccessDenied('Профиль сотрудника недоступен')
            return dict(row)

    def publish_private_chat(self, endpoint, *, renew=False):
        # Presence must stay current while another user runs a long refresh.
        with self._exclusive(), self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            user_id = self.actor(c)['id']
            key = f'private_chat:{user_id}'
            row = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            if renew and (row is None or json.loads(row[0])['session'] != endpoint['session']):
                return None
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',
                      (key, json.dumps(dict(endpoint, expires=time.time() + 180))))
            c.commit()
            return user_id

    def private_chat_peer(self, user_id, *, sticker_sender=False):
        with self.connection() as c:
            c.execute('BEGIN')
            self.actor(c)
            row = c.execute('''SELECT u.display_name, s.value FROM users u
                JOIN settings s ON s.key='private_chat:' || u.id
                WHERE u.id=? AND u.restricted=0''', (user_id,)).fetchone()
            if row:
                endpoint = json.loads(row['value'])
                if endpoint['expires'] > time.time():
                    if sticker_sender:
                        self.require_stickers(c, user_id)
                    return endpoint, row['display_name']
            raise ValueError('Сотрудник сейчас недоступен для личной переписки.')

    def clear_private_chat(self, session):
        with self._exclusive(), self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute("SELECT s.key,s.value FROM settings s JOIN users u ON s.key='private_chat:' || u.id "
                            'WHERE u.login=?', (self.login,)).fetchone()
            if row and json.loads(row['value']).get('session') == session:
                c.execute('DELETE FROM settings WHERE key=?', (row['key'],))
            c.commit()

    def private_chat_candidates(self):
        with self.connection() as c:
            c.execute('BEGIN')
            self.actor(c)
            rows = c.execute("""SELECT u.id,u.display_name,s.value FROM users u
                                LEFT JOIN settings s ON s.key='private_chat:' || u.id
                                WHERE u.restricted=0 ORDER BY u.display_name,u.id""")
            people, online = {}, set()
            now = time.time()
            for user_id, name, presence in rows:
                people[user_id] = name
                if presence and json.loads(presence).get('expires', 0) > now:
                    online.add(user_id)
            return people, online

    def private_chat_people(self, members=None):
        with self.connection() as c:
            c.execute('BEGIN')
            self.actor(c)
            sql = 'SELECT id,display_name FROM users WHERE restricted=0'
            if members is not None:
                sql += ' AND id IN (' + ','.join('?' for _ in members) + ')'
            return dict(c.execute(sql + ' ORDER BY display_name,id', members or ()))

    def set_role(self, user_id, role, request_id=None):
        if role not in ('admin', 'manager', 'employee'):
            raise ValueError('Неизвестная роль')
        def apply(c, uid):
            target = c.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()
            if not target:
                raise ValueError('Сотрудник не найден')
            if target['role'] == 'admin' and role != 'admin':
                raise ValueError('Передайте роль администратора другому сотруднику')
            if role == 'employee' and c.execute('SELECT 1 FROM boards WHERE owner_id=? AND archived=0 AND personal=0', (user_id,)).fetchone():
                raise ValueError('Сначала передайте доски другому менеджеру')
            if role == 'admin' and target['restricted']:
                raise ValueError('Сначала восстановите сотруднику доступ к TeamSync')
            if role == 'admin' and target['role'] != 'admin':
                c.execute("UPDATE users SET role='manager' WHERE role='admin'")
            c.execute('UPDATE users SET role=? WHERE id=?', (role, user_id))
            self.audit_access(c, 'role', [user_id, role])
            return True
        return self.write('role', [user_id, role], apply, request_id)

    def set_user_restricted(self, user_id, restricted, request_id=None, *, message=None):
        restricted = bool(restricted)
        if message is not None:
            message = message.strip()

        def apply(c, uid):
            target = c.execute('SELECT role,restricted FROM users WHERE id=?', (user_id,)).fetchone()
            if not target:
                raise ValueError('Сотрудник не найден')
            if target['role'] == 'admin':
                raise ValueError('Нельзя ограничить доступ действующему администратору')
            changed = bool(target['restricted']) != restricted
            if changed:
                c.execute('UPDATE users SET restricted=? WHERE id=?', (restricted, user_id))
            key = f'access_restriction_message:{user_id}'
            if restricted and message:
                updated = c.execute('''INSERT OR REPLACE INTO settings(key,value) SELECT :key,:message
                    WHERE NOT EXISTS(SELECT 1 FROM settings WHERE key=:key AND value=:message)''',
                                    {'key': key, 'message': message}).rowcount
            elif not restricted or message == '':
                updated = c.execute('DELETE FROM settings WHERE key=?', (key,)).rowcount
            else:
                updated = 0
            if changed or updated:
                self.audit_access(c, 'user_restricted', [user_id, restricted])
            return restricted

        payload = [user_id, restricted] if message is None else [user_id, restricted, message]
        return self.write('user_restricted', payload, apply, request_id)

    def set_stickers_restricted(self, user_id, restricted, request_id=None):
        restricted = bool(restricted)

        def apply(c, uid):
            target = c.execute('SELECT role FROM users WHERE id=?', (user_id,)).fetchone()
            if not target:
                raise ValueError('Сотрудник не найден')
            if target['role'] == 'admin':
                raise ValueError('Нельзя ограничить стикеры действующему администратору')
            key = f'stickers_restricted:{user_id}'
            if restricted:
                changed = c.execute('INSERT OR IGNORE INTO settings VALUES(?,?)', (key, '1')).rowcount
            else:
                changed = c.execute('DELETE FROM settings WHERE key=?', (key,)).rowcount
            if changed:
                self.audit_access(c, 'stickers_restricted', [user_id, restricted])
            return restricted

        return self.write('stickers_restricted', [user_id, restricted], apply, request_id)

    @staticmethod
    def require_stickers(c, user_id):
        if c.execute("SELECT 1 FROM users u JOIN settings s ON s.key='stickers_restricted:' || u.id "
                     "WHERE u.id=? AND u.role<>'admin'", (user_id,)).fetchone():
            raise StickerRestricted()

    def check_sticker_access(self):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require_stickers(c, self.actor(c)['id'])

    def board_access(self, board_id):
        with self.connection() as c:
            self.require(c, 'manage', board_id)
            board = c.execute('SELECT owner_id,personal FROM boards WHERE id=?', (board_id,)).fetchone()
            if board['personal']:
                raise AccessDenied('У личной доски нельзя менять владельца или участников')
            owner = board['owner_id']
            rows = c.execute('''SELECT u.*, m.user_id IS NOT NULL AS member, COALESCE(m.role=?,0) AS task_editor
                               FROM users u LEFT JOIN board_members m ON m.board_id=? AND m.user_id=u.id
                               ORDER BY u.display_name''', (BOARD_TASK_EDITOR, board_id))
            return {'owner_id': owner, 'can_transfer': self.actor(c)['role'] == 'admin', 'users': [dict(r) for r in rows]}

    def set_board_access(self, board_id, members, owner_id, request_id=None, *, task_editors=None):
        members = sorted(set(members))
        task_editors = sorted(set(task_editors)) if task_editors is not None else None
        payload = [board_id, members, owner_id]
        if task_editors is not None:
            payload.append(task_editors)

        def apply(c, uid):
            self.require(c, 'manage', board_id)
            board = c.execute('SELECT * FROM boards WHERE id=?', (board_id,)).fetchone()
            if board['personal']:
                raise AccessDenied('У личной доски нельзя менять владельца или участников')
            if owner_id != board['owner_id']:
                self.require(c, 'admin')
            owner = c.execute('SELECT role FROM users WHERE id=?', (owner_id,)).fetchone()
            if not owner or owner['role'] not in ('admin', 'manager'):
                raise ValueError('Владелец должен быть менеджером или администратором')
            if task_editors is not None and not set(task_editors).issubset(members):
                raise ValueError('Право на задачи можно выдать только участнику доски')
            old_roles = dict(c.execute('SELECT user_id,role FROM board_members WHERE board_id=?', (board_id,)))
            roles = []
            for member in members:
                person = c.execute('SELECT role FROM users WHERE id=?', (member,)).fetchone()
                if not person:
                    raise ValueError('Сотрудник не найден')
                role = old_roles.get(member, 'editor')
                if task_editors is not None:
                    if member in task_editors and person['role'] != 'employee':
                        raise ValueError('Дополнительное право предназначено для сотрудников')
                    role = BOARD_TASK_EDITOR if member in task_editors else 'editor'
                roles.append((board_id, member, role))
            c.execute('UPDATE boards SET owner_id=? WHERE id=?', (owner_id, board_id))
            c.execute('DELETE FROM board_members WHERE board_id=?', (board_id,))
            c.executemany('INSERT INTO board_members(board_id,user_id,role) VALUES(?,?,?)', roles)
            self.audit_access(c, 'board_access', payload)
            return True
        return self.write('access', payload, apply, request_id)

    def authorize_write(self, c, operation, payload):
        self.actor(c)
        if operation in ('role', 'user', 'timezone', 'user_restricted', 'redmine_settings', 'redmine_basis_project',
                         'redmine_sppi_project', 'connection_settings', 'standard_sticker', 'stickers_restricted',
                         'uot_project', 'uot_excluded_users', 'uot_sector_head', 'auto_refresh', 'client_restart'):
            self.require(c, 'admin')
        elif operation == 'uot_refresh':
            self.require(c, 'sync_integrations')
        elif operation == 'board':
            self.require(c, ('create_personal_board' if payload[4] else 'create_board') if payload[1] is None else 'manage', payload[1])
        elif operation in ('columns', 'label', 'label_change', 'access'):
            self.require(c, 'manage', payload[0])
            if operation == 'access' and len(payload) > 3:
                self.require(c, 'admin')
        elif operation == 'personal_restore':
            self.require(c, 'manage', payload)
        elif operation in ('team_message', 'team_sticker', 'team_read'):
            self.chat_board(c, payload[0])
            if operation == 'team_sticker':
                self.require_stickers(c, self.actor(c)['id'])
        elif operation == 'ti_comment':
            self.require_ti_discussion(c, *payload[:2])
        elif operation in ('redmine_link', 'redmine_unlink', 'redmine_archive', 'redmine_refresh', 'redmine_identification', 'redmine_ti_status',
                           'redmine_ti_approval', 'redmine_ti_bug_links', 'redmine_kris_progress', 'bugzilla_cards',
                           'redmine_summary'):
            permission = {'redmine_link': 'sync_integrations', 'redmine_unlink': 'archive_task',
                          'redmine_ti_status': 'create_task', 'redmine_ti_approval': 'create_task',
                          'redmine_archive': 'archive_task',
                          'redmine_summary': 'sync_integrations'}.get(operation, 'read')
            self.require(c, permission, payload[0])
            board = c.execute('SELECT name,personal,archived FROM boards WHERE id=?', (payload[0],)).fetchone()
            if not board or not self.project_board(board):
                service = 'Карточки Bugzilla' if operation == 'bugzilla_cards' else 'Задачи Redmine'
                raise ValueError(f'{service} доступны только на активной проектной доске')
        elif operation in ('task', 'card_task'):
            old = self.task_row(c, payload['id']) if payload.get('id') else None
            self.require(c, 'edit' if old else 'create_local_task', payload['board_id'])
            if old and old['board_id'] != payload['board_id']:
                raise AccessDenied('Перенос между досками не поддерживается')
            if bool(old and old['archived']) != bool(payload.get('archived', False)):
                self.require(c, 'archive_task', payload['board_id'])
        elif operation in ('comment', 'attachment', 'read', 'task_notice_read', 'subscribe'):
            task = self.task_row(c, payload[0])
            if operation in ('task_notice_read', 'subscribe'):
                self.active_board(c, task['board_id'])

    @staticmethod
    def redmine_settings_in(c):
        row = c.execute("SELECT value FROM settings WHERE key='redmine'").fetchone()
        return json.loads(row[0]) if row else None

    def redmine_settings(self):
        with self.connection() as c:
            self.actor(c)
            return self.redmine_settings_in(c)

    def set_redmine_settings(self, url, mapping):
        return self.set_connection_settings(redmine={'url': url, 'statuses': mapping})['redmine']

    @staticmethod
    def bugzilla_settings_in(c):
        values = dict(c.execute("SELECT key,value FROM settings WHERE key IN ('bugzilla_url','bugzilla_domain')"))
        return {'url': values.get('bugzilla_url', ''), 'domain': values.get('bugzilla_domain', '')}

    def bugzilla_settings(self):
        with self.connection() as c:
            self.actor(c)
            return self.bugzilla_settings_in(c)

    @staticmethod
    def bugzilla_cards_in(c, board_id, config, *, include_summary=False):
        key = f'bugzilla_cards:{board_id}'
        row = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        snapshot = json.loads(row[0]) if row else None
        if not snapshot or snapshot['config'] != config:
            return None
        snapshot['cards'] = {number: card for number, card in snapshot['cards'].items()
                             if not bugzilla.is_closed(card)}
        if not include_summary:
            snapshot.pop('summary', None)
            snapshot.pop('board_name', None)
        return snapshot

    def bugzilla_board_snapshot(self, board_id):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'read', board_id)
            board = c.execute('SELECT name,personal,archived FROM boards WHERE id=?', (board_id,)).fetchone()
            if not board or not self.project_board(board):
                raise ValueError('Баги доступны только на активной проектной доске.')
            snapshot = self.bugzilla_cards_in(c, board_id, self.bugzilla_settings_in(c))
            if snapshot is not None:
                stamp = c.execute('SELECT value FROM settings WHERE key=?', (f'project_sync:bugs:{board_id}',)).fetchone()
                snapshot['updated'] = stamp[0] if stamp else None
            return snapshot

    def require_bugzilla_comment(self, board_id, config, number):
        self.require_bugzilla_card(board_id, config, number)

    def ti_bug_targets(self, board_id, issue_id, config):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'read', board_id)
            board = c.execute('SELECT name,personal,archived FROM boards WHERE id=?', (board_id,)).fetchone()
            if not board or not self.project_board(board) or self.bugzilla_settings_in(c) != config:
                raise AccessDenied('Проверьте проектную доску и настройки Bugzilla.')
            row = c.execute('SELECT issue_references FROM redmine_links WHERE board_id=? AND issue_id=?',
                            (board_id, issue_id)).fetchone()
            if not row or issue_id in self.archived_ti_in(c, board_id):
                raise AccessDenied('Карточка ТИ недоступна или архивирована.')
            return self.linked_bug_ids([row]) - {''}

    def require_bugzilla_card(self, board_id, config, number, *, include_card=False):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'read', board_id)
            self.active_board(c, board_id)
            board = c.execute('SELECT name,personal,archived FROM boards WHERE id=?', (board_id,)).fetchone()
            if not self.project_board(board) or self.bugzilla_settings_in(c) != config:
                raise AccessDenied('Проверьте проектную доску и настройки Bugzilla.')
            snapshot = self.bugzilla_cards_in(c, board_id, config)
            if not snapshot or number not in snapshot['cards']:
                raise AccessDenied('Баг больше не доступен на этой доске.')
            if include_card:
                return snapshot['revision'], snapshot['cards'][number]
            return snapshot['revision']

    def save_bugzilla_cards(self, board_id, config, cards, *, replace=False, revision=None, board_name=None,
                           summary=None, linked_deadlines=None, linked_ti_refs=None):
        observed = {number: bugzilla.summary_fields(card) for number, card in cards.items() if card is not None}
        observed.update(summary or {})
        observed = json.loads(json.dumps(observed, ensure_ascii=False, default=bugzilla.xml_value_to_json))
        deadlines_changed = {number for number, card in cards.items()
                             if card is None or bugzilla.DEADLINE_FIELD in card}
        cards = {number: bugzilla.card_fields(card) if card is not None and not bugzilla.is_closed(card) else None
                 for number, card in cards.items()}
        cards = json.loads(json.dumps(cards, ensure_ascii=False, default=bugzilla.xml_value_to_json))

        def apply(c, uid):
            if self.bugzilla_settings_in(c) != config:
                raise ValueError('Настройки Bugzilla изменились. Повторите выгрузку.')
            name = c.execute('SELECT name FROM boards WHERE id=?', (board_id,)).fetchone()[0]
            if board_name is not None and name != board_name:
                raise ValueError('Название доски изменилось. Повторите выгрузку.')
            current = self.bugzilla_cards_in(c, board_id, config, include_summary=True)
            if (replace or revision is not None) and (current['revision'] if current else None) != revision:
                raise ValueError('Другой участник уже обновил баги доски. Повторите выгрузку.')
            updated = {} if replace or current is None else current['cards']
            for number, card in cards.items():
                if card is None:
                    updated.pop(number, None)
                else:
                    updated[number] = card
            previous_history = (current.get('summary', {}) if current and current.get('board_name', name) == name else {})
            history = {} if replace else dict(previous_history)
            for number, record in observed.items():
                date = record.get('created_at') or previous_history.get(number, {}).get('created_at')
                history[number] = dict(record, created_at=date)
            snapshot = {'config': config, 'revision': uuid.uuid4().hex, 'cards': updated,
                        'summary': history, 'board_name': name}
            deadlines = dict(linked_deadlines if linked_deadlines is not None else
                             current.get('linked_deadlines', {}) if current else {})
            for number, card in cards.items():
                if (card is None or bugzilla.valid_deadline(card.get(bugzilla.DEADLINE_FIELD))
                        or (not replace and number in deadlines_changed)):
                    deadlines.pop(number, None)
            for number in tuple(deadlines):
                if bugzilla.is_closed(observed.get(number, {})):
                    deadlines.pop(number)
            if deadlines:
                snapshot['linked_deadlines'] = deadlines
            ti_refs = dict(linked_ti_refs if linked_ti_refs is not None else
                           current.get('linked_ti_refs', {}) if current else {})
            for number, card in cards.items():
                if card is None or card.get('cf_cr_num') is not None:
                    ti_refs.pop(number, None)
            for number in tuple(ti_refs):
                if bugzilla.is_closed(observed.get(number, {})):
                    ti_refs.pop(number)
            if ti_refs:
                snapshot['linked_ti_refs'] = ti_refs
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',
                      (f'bugzilla_cards:{board_id}', json.dumps(snapshot, ensure_ascii=False)))
            self.record_project_sync(c, board_id, 'bugs')
            return True

        return self.write('bugzilla_cards', [board_id, config, cards, replace, revision, board_name, observed,
                                              linked_deadlines, linked_ti_refs], apply)

    def set_connection_settings(self, *, redmine=None, bugzilla_config=None):
        if redmine is not None:
            url = redmine['url'].strip().rstrip('/')
            if url:
                validate_url(url)
            redmine = {'url': url, 'statuses': {status_key(k): v.strip() for k, v in redmine['statuses'].items()}}
        if bugzilla_config is not None:
            bugzilla_config = bugzilla.connection_settings(**bugzilla_config)

        def apply(c, uid):
            if redmine is not None:
                previous = self.redmine_settings_in(c) or {}
                if previous.get('url', '') != redmine['url']:
                    self.clear_uot_snapshot(c)
                    c.execute("DELETE FROM settings WHERE key GLOB 'project_sync:ti:*' OR key GLOB 'project_sync:id:*'")
                c.execute("INSERT OR REPLACE INTO settings VALUES('redmine',?)",
                          (json.dumps(redmine, ensure_ascii=False),))
            if bugzilla_config is not None:
                if self.bugzilla_settings_in(c) != bugzilla_config:
                    c.execute("DELETE FROM settings WHERE key GLOB 'project_sync:bugs:*'")
                c.executemany('INSERT OR REPLACE INTO settings VALUES(?,?)',
                              [('bugzilla_' + key, value) for key, value in bugzilla_config.items()])
            return {'redmine': self.redmine_settings_in(c), 'bugzilla': self.bugzilla_settings_in(c)}

        return self.write('connection_settings', [redmine, bugzilla_config], apply)

    @staticmethod
    def clear_uot_snapshot(c):
        c.execute("DELETE FROM settings WHERE key='uot_updated' OR key GLOB 'uot_tasks:*' OR key GLOB 'uot_details:*'")

    @staticmethod
    def uot_config_in(c):
        values = dict(c.execute("SELECT key,value FROM settings WHERE key IN ('uot_project','uot_updated')"))
        return json.loads(values.get('uot_project', 'null')), values.get('uot_updated')

    def uot_refresh_config(self):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'sync_integrations')
            return self.uot_config_in(c)

    def set_uot_project(self, project, request_id=None):
        if project is not None and (type(project['id']) is not int or project['id'] <= 0 or not project['name']):
            raise ValueError('Укажите проект УОТ.')

        def apply(c, uid):
            if self.uot_config_in(c)[0] != project:
                self.clear_uot_snapshot(c)
                c.execute("INSERT OR REPLACE INTO settings VALUES('uot_project',?)",
                          (json.dumps(project, ensure_ascii=False),))
            return True

        return self.write('uot_project', project, apply, request_id)

    @staticmethod
    def uot_excluded_user_ids(c):
        row = c.execute("SELECT value FROM settings WHERE key='uot_excluded_users'").fetchone()
        return set(json.loads(row[0])) if row else set()

    def uot_exclusion_settings(self):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'admin')
            users = [dict(row) for row in c.execute('SELECT id,login,display_name FROM users ORDER BY display_name,login')]
            return users, self.uot_excluded_user_ids(c)

    def set_uot_excluded_users(self, user_ids, request_id=None):
        user_ids = sorted(set(user_ids))

        def apply(c, uid):
            if not set(user_ids).issubset({row[0] for row in c.execute('SELECT id FROM users')}):
                raise ValueError('Один из выбранных сотрудников больше не найден.')
            c.execute("INSERT OR REPLACE INTO settings VALUES('uot_excluded_users',?)", (json.dumps(user_ids),))
            return True

        return self.write('uot_excluded_users', user_ids, apply, request_id)

    def save_uot_tasks(self, project, previous_update, url, tasks, request_id=None):
        tasks = [task for task in tasks if not uot_cancelled(task['status'])]

        def apply(c, uid):
            current = self.redmine_settings_in(c) or {}
            if self.uot_config_in(c) != (project, previous_update) or current.get('url') != url:
                raise ValueError('Проект или данные УОТ уже изменились. Запустите обновление повторно.')
            names, restricted, excluded = {}, set(), set()
            excluded_ids = self.uot_excluded_user_ids(c)
            for user_id, login, display_name, blocked in c.execute('SELECT id,login,display_name,restricted FROM users'):
                if key := uot_name_key(display_name):
                    names.setdefault(key, []).append(login)
                if blocked:
                    restricted.add(login)
                if user_id in excluded_ids:
                    excluded.add(login)
            source_names = {}
            for task in tasks:
                assignee_id = task.get('assignee_id')
                for name in (task.get('name', ''), task.get('assignee_label', '')):
                    if key := uot_name_key(name):
                        source_names.setdefault(key, set()).add(assignee_id)
            by_login, details_by_login = {}, {}
            skipped = 0
            for task in tasks:
                key = uot_name_key(task.get('name', ''))
                matches = names.get(key, ()) if key and len(source_names[key]) == 1 else ()
                if len(matches) == 1 and matches[0] in excluded:
                    continue
                if len(matches) == 1 and matches[0] not in restricted:
                    login = matches[0]
                    card = {key: task[key] for key in ('id', 'title', 'status', 'due_date')}
                    details = task.get('details') or {}
                    card.update(start_date=details.get('start_date', ''), tracker=details.get('tracker', ''),
                                assignee=task.get('assignee_label') or task.get('name') or '',
                                priority=task.get('priority', ''), closed_at=task.get('closed_at', ''),
                                ti_keys=task.get('ti_keys', sorted(ti_numbers(task['title']))))
                    by_login.setdefault(login, []).append(card)
                    if details:
                        details_by_login.setdefault(login, {})[str(task['id'])] = details
                else:
                    skipped += 1
            self.clear_uot_snapshot(c)
            c.executemany('INSERT INTO settings VALUES(?,?)',
                          [('uot_tasks:' + login, json.dumps(rows, ensure_ascii=False)) for login, rows in by_login.items()])
            c.executemany('INSERT INTO settings VALUES(?,?)',
                          [('uot_details:' + login, json.dumps(rows, ensure_ascii=False))
                           for login, rows in details_by_login.items()])
            c.execute("INSERT INTO settings VALUES('uot_updated',?)",
                      (dt.datetime.now(dt.timezone.utc).isoformat(timespec='microseconds'),))
            return skipped

        return self.write('uot_refresh', [project, previous_update, url, tasks], apply, request_id)

    def set_uot_sector_head(self, user_id, enabled, request_id=None):
        enabled = bool(enabled)

        def apply(c, uid):
            if not c.execute('SELECT 1 FROM users WHERE id=?', (user_id,)).fetchone():
                raise ValueError('Сотрудник не найден')
            key = f'uot_sector_head:{user_id}'
            if enabled:
                changed = c.execute('INSERT OR IGNORE INTO settings VALUES(?,?)', (key, '1')).rowcount
            else:
                changed = c.execute('DELETE FROM settings WHERE key=?', (key,)).rowcount
            if changed:
                self.audit_access(c, 'uot_sector_head', [user_id, enabled])
            return enabled

        return self.write('uot_sector_head', [user_id, enabled], apply, request_id)

    @staticmethod
    def uot_sector_head_in(c, actor):
        return bool(c.execute('SELECT 1 FROM settings WHERE key=?', (f"uot_sector_head:{actor['id']}",)).fetchone())

    @staticmethod
    def uot_task_groups(c, actor, sector_head):
        sql = ("SELECT u.id,u.login,u.display_name,s.value FROM users u "
               "JOIN settings s ON s.key='uot_tasks:' || u.login WHERE u.restricted=0")
        for row in c.execute(sql if sector_head else sql + ' AND u.id=?', () if sector_head else (actor['id'],)):
            yield row, [card for card in json.loads(row['value']) if not uot_cancelled(card['status'])]

    def ti_uot_index(self, c, actor, *, key=None):
        index = {}
        for _, cards in self.uot_task_groups(c, actor, self.uot_sector_head_in(c, actor)):
            for card in cards:
                keys = ti_numbers(card['title']) or {tuple(entry) for entry in card.get('ti_keys', ())}
                if key is not None:
                    keys.intersection_update((key,))
                if not keys:
                    continue
                entry = {field: card[field] for field in ('id', 'title', 'due_date', 'status')}
                for pair in keys:
                    index.setdefault(pair, []).append(entry)
        for tasks in index.values():
            tasks.sort(key=lambda task: (not task['due_date'], task['due_date'], task['id']))
        return index

    @staticmethod
    def ti_uot_key(task):
        if number := (task.get('issue_references') or {}).get('ti_number'):
            return next(iter(ti_numbers(number)), None)
        labels = (task['title'], (task['kris_progress'] or {}).get('subject'), task['tracker_name'])
        candidates = [next(iter(keys)) for label in labels if len(keys := ti_numbers(label)) == 1]
        if candidates:
            number, revision, *designation = candidates[0]
            if not revision:
                revision = next((rev for base, rev, *system in candidates
                                 if base == number and system == designation and rev), 0)
            return (number, revision, *designation)

    def uot_cards_in(self, c, actor, sector_head):
        groups = list(self.uot_task_groups(c, actor, sector_head))
        fields = ('start_date', 'tracker')
        legacy_keys = ['uot_details:' + owner['login'] for owner, cards in groups
                       if any(any(field not in card for field in fields) for card in cards)]
        details = {}
        if legacy_keys:
            placeholders = ','.join('?' for _ in legacy_keys)
            details = {row['key']: json.loads(row['value']) for row in c.execute(
                f'SELECT key,value FROM settings WHERE key IN ({placeholders})', legacy_keys)}
        cards = []
        for owner, entries in groups:
            legacy = details.get('uot_details:' + owner['login'], {})
            for card in entries:
                card['assignee'] = card.get('assignee') or owner['display_name']
                card['assignee_id'] = owner['id']
                issue = legacy.get(str(card['id']), {})
                for field in fields:
                    card.setdefault(field, issue.get(field, ''))
                cards.append(card)
        if sector_head:
            cards.sort(key=lambda card: card['id'], reverse=True)
        return cards

    def uot_task_context(self, issue_id):
        with self.connection() as c:
            c.execute('BEGIN')
            actor = self.actor(c)
            project, _ = self.uot_config_in(c)
            if project:
                sector_head = self.uot_sector_head_in(c, actor)
                for owner, cards in self.uot_task_groups(c, actor, sector_head):
                    task = next((card for card in cards if card['id'] == issue_id), None)
                    if task is None:
                        continue
                    row = c.execute('SELECT value FROM settings WHERE key=?', ('uot_details:' + owner['login'],)).fetchone()
                    details = json.loads(row[0]).get(str(issue_id), {}) if row else {}
                    task['assignee'] = task.get('assignee') or owner['display_name']
                    task.setdefault('start_date', '')
                    task.setdefault('tracker', '')
                    url = (self.redmine_settings_in(c) or {}).get('url') or ''
                    return {**task, **details, 'project': details.get('project') or project['name']}, url
            raise AccessDenied('Задача УОТ недоступна в вашем списке.')

    @staticmethod
    def redmine_basis_project_in(c, board_id):
        row = c.execute('SELECT value FROM settings WHERE key=?', ('redmine_basis_project:{}'.format(board_id),)).fetchone()
        return row[0] if row else ''

    @staticmethod
    def redmine_sppi_project_in(c, board_id):
        return c.execute('''SELECT COALESCE((SELECT value FROM settings WHERE key=?),
                            (SELECT value FROM settings WHERE key='redmine_sppi_project'), '')''',
                         ('redmine_sppi_project:{}'.format(board_id),)).fetchone()[0]

    def redmine_sppi_project(self, board_id):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'read', board_id)
            self.active_board(c, board_id)
            return self.redmine_sppi_project_in(c, board_id)

    def set_redmine_sppi_project(self, board_id, project, request_id=None):
        project = project.strip()

        def apply(c, uid):
            board = c.execute('SELECT name,personal,archived FROM boards WHERE id=?', (board_id,)).fetchone()
            if not board or not self.project_board(board):
                raise ValueError('Проект СППИ можно настроить только для активной проектной доски.')
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',
                      ('redmine_sppi_project:{}'.format(board_id), project))
            return True

        return self.write('redmine_sppi_project', [board_id, project], apply, request_id)

    def redmine_basis_project(self, board_id):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'read', board_id)
            self.active_board(c, board_id)
            return self.redmine_basis_project_in(c, board_id)

    def set_redmine_basis_project(self, board_id, project, request_id=None):
        project = project.strip()

        def apply(c, uid):
            board = c.execute('SELECT name,personal,archived FROM boards WHERE id=?', (board_id,)).fetchone()
            if not board or not self.project_board(board):
                raise ValueError('Поиск оснований доступен только на активной проектной доске')
            if self.redmine_basis_project_in(c, board_id) != project:
                c.execute('DELETE FROM settings WHERE key IN (?,?)',
                          (f'redmine_identification:{board_id}', f'project_sync:id:{board_id}'))
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',
                      ('redmine_basis_project:{}'.format(board_id), project))
            return True

        return self.write('redmine_basis_project', [board_id, project], apply, request_id)

    def save_identification_cards(self, board_id, project, cards, request_id=None):
        def apply(c, uid):
            if self.redmine_basis_project_in(c, board_id) != project:
                raise ValueError('Проект поиска оснований изменился. Обновите ИД.')
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',
                      ('redmine_identification:{}'.format(board_id), json.dumps(cards, ensure_ascii=False)))
            self.record_project_sync(c, board_id, 'id')
            return True

        return self.write('redmine_identification', [board_id, project, cards], apply, request_id)

    def update_identification_card(self, board_id, project, previous, card, request_id=None):
        previous = {key: value for key, value in previous.items() if key not in ('links', 'link_targets')}
        key = f'redmine_identification:{board_id}'

        def apply(c, uid):
            if self.redmine_basis_project_in(c, board_id) != project:
                raise ValueError('Проект поиска оснований изменился. Обновите ИД.')
            row = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            cards = json.loads(row[0]) if row else []
            matching = [index for index, stored in enumerate(cards) if stored == previous]
            if len(matching) != 1:
                raise ValueError('Карточка ИД изменилась. Откройте её актуальную версию и повторите обновление.')
            index = matching[0]
            cards[index:index + 1] = [card] if card is not None else []
            c.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(cards, ensure_ascii=False), key))
            self.record_project_sync(c, board_id, 'id')
            return True

        return self.write('redmine_identification', [board_id, project, previous, card], apply, request_id)

    def identification_in(self, c, board, actor):
        key = 'redmine_identification:{}'.format(board['id'])
        row = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        if row is None:
            return None
        cards = json.loads(row[0])
        if any('versions' not in card for card in cards):
            return None
        name = status_key(board['name'].partition(' / ')[2])
        cards = [card for card in cards if any(name in status_key(version) for version in card['versions'])]
        if not cards:
            return cards
        links = {card['number']: {} for card in cards}
        targets = {number: {} for number in links}
        for entry in c.execute('''SELECT issue_id, board_id, tracker_name, kris_progress, issue_references FROM redmine_links
                                  JOIN boards b ON b.id=board_id
                                  WHERE b.archived=0 AND b.personal=0 AND instr(b.name,' / ')>0 AND ('''
                               + self.board_visibility() + ') ORDER BY issue_id, board_id=:board_id, board_id',
                               {'uid': actor['id'], 'role': actor['role'], 'board_id': board['id']}):
            references = json.loads(entry['issue_references'])
            matching_bases = links.keys() & (basis_number(value) for value in references.get('basis', []))
            if not matching_bases:
                continue
            issue_id = entry['issue_id']
            progress = json.loads(entry['kris_progress']) or {}
            kris_number = TI_NUMBER.search(progress.get('subject') or '')
            tracker_number = TI_NUMBER.search(entry['tracker_name'])
            ti = kris_number or tracker_number
            if (kris_number and tracker_number and kris_number['number'] == tracker_number['number']
                    and not kris_number['revision'] and tracker_number['revision']):
                ti = tracker_number
            label = references.get('ti_number') or (ti.group() if ti else '')
            for number in matching_bases:
                targets[number][issue_id] = entry['board_id']
                if label:
                    links[number][issue_id] = label
                else:
                    links[number].setdefault(issue_id, f'ТИ-{issue_id}')
        return [dict(card, links=list(links[card['number']].values()), link_targets=[
            {'label': label, 'issue_id': issue_id, 'board_id': targets[card['number']][issue_id]}
            for issue_id, label in links[card['number']].items()]) for card in cards]

    @staticmethod
    def auto_refresh_minutes_in(c):
        row = c.execute("SELECT value FROM settings WHERE key='auto_refresh_minutes'").fetchone()
        return int(row[0]) if row else 0

    def set_auto_refresh_minutes(self, minutes, request_id=None):
        if type(minutes) is not int or not 0 <= minutes <= 10080:
            raise ValueError('Укажите интервал от 0 до 10 080 минут.')

        def apply(c, uid):
            c.execute("INSERT OR REPLACE INTO settings VALUES('auto_refresh_minutes',?)", (str(minutes),))
            return True

        return self.write('auto_refresh', minutes, apply, request_id)

    @staticmethod
    def auto_refresh_state(c, service):
        row = c.execute('SELECT value FROM settings WHERE key=?', (f'auto_refresh_run:{service}',)).fetchone()
        return json.loads(row[0]) if row else {}

    def claim_auto_refresh(self, service, token):
        def due(c, timestamp):
            self.require(c, 'sync_integrations')
            minutes = self.auto_refresh_minutes_in(c)
            state = self.auto_refresh_state(c, service)
            return (minutes and timestamp >= state.get('lease_until', 0)
                    and timestamp >= state.get('finished', 0) + minutes * 60)

        with self.connection() as c:
            if not due(c, time.time()):
                return False
        with self.exclusive(), self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            timestamp = time.time()
            if not due(c, timestamp):
                return False
            state = {'token': token, 'lease_until': timestamp + 7200}
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',
                      (f'auto_refresh_run:{service}', json.dumps(state)))
            c.commit()
        return True

    def finish_auto_refresh(self, service, token):
        with self.exclusive(), self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if self.auto_refresh_state(c, service).get('token') != token:
                return
            c.execute('UPDATE settings SET value=? WHERE key=?',
                      (json.dumps({'finished': time.time()}), f'auto_refresh_run:{service}'))
            c.commit()

    def timezone(self, *, default='UTC'):
        with self.connection() as c:
            self.actor(c)
            row = c.execute("SELECT value FROM settings WHERE key='timezone'").fetchone()
            return row[0] if row else default

    def set_timezone(self, name):
        from PyQt5.QtCore import QTimeZone
        if not QTimeZone.isTimeZoneIdAvailable(name.encode('utf-8')):
            raise ValueError('Выберите часовой пояс из списка')
        def apply(c, uid):
            c.execute("INSERT OR REPLACE INTO settings VALUES('timezone',?)", (name,))
            self.audit_access(c, 'timezone', name)
            return name
        return self.write('timezone', name, apply)

    def request_client_restart(self, request_id=None):
        def apply(c, _uid):
            requested_at = time.time()
            previous = c.execute("SELECT value FROM settings WHERE key='client_restart'").fetchone()
            if previous and float(previous[0]) + RESTART_DELAY_SECONDS > requested_at:
                return float(previous[0])
            c.execute("INSERT OR REPLACE INTO settings VALUES('client_restart',?)", (str(requested_at),))
            self.audit_access(c, 'client_restart', requested_at)
            return requested_at

        return self.write('client_restart', [], apply, request_id)

    @staticmethod
    def read_client_restart(folder):
        database = Path(folder) / 'kanban.db'
        if not database.is_file():
            return None
        # A running session can receive the restart even while its access is restricted.
        with contextlib.closing(sqlite3.connect(str(database), timeout=1)) as c:
            c.execute('PRAGMA query_only=ON')
            row = c.execute("SELECT value FROM settings WHERE key='client_restart'").fetchone()
            return float(row[0]) if row else None

    def connection(self):
        c = sqlite3.connect(str(self.db), timeout=self.timeout)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('PRAGMA journal_mode=DELETE')
        c.execute('PRAGMA synchronous=FULL')
        return contextlib.closing(c)

    @contextlib.contextmanager
    def exclusive(self):
        with self.write_priority.operation(), self._exclusive(self.write_priority):
            yield

    def write_role(self):
        with self.connection() as c:
            row = c.execute('SELECT role FROM users WHERE login=? AND restricted=0', (self.login,)).fetchone()
            return row['role'] if row else 'employee'

    @contextlib.contextmanager
    def _exclusive(self, priority=None):
        started = time.monotonic()
        token = uuid.uuid4().hex
        while True:
            if priority is not None and priority.wait():
                started = time.monotonic()
            try:
                fd = os.open(str(self.lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    json.dump({'token': token, 'user': self.login, 'host': socket.gethostname(), 'pid': os.getpid(), 'time': now()}, f)
            except FileExistsError:
                if time.monotonic() - started >= self.timeout:
                    raise Busy('Общая база занята. Повторите позже. После аварии блокировку снимает администратор при закрытых клиентах.')
                time.sleep(.1)
                continue
            try:
                if priority is not None and priority.higher_pending():
                    continue
                yield
                return
            finally:
                if json.loads(self.lock.read_text(encoding='utf-8')).get('token') == token:
                    self.lock.unlink()

    def user(self, c, name, *, joining=False):
        name = name.strip()
        if not name:
            raise ValueError('Пустое имя исполнителя')
        inserted = c.execute('INSERT OR IGNORE INTO users(login,display_name,restricted) VALUES(?,?,?)',
                             (name, name, int(joining))).rowcount
        uid = c.execute('SELECT id FROM users WHERE login=?', (name,)).fetchone()[0]
        if inserted and joining:
            c.execute('INSERT INTO settings VALUES(?,?)', (f'employee_awaiting_join:{uid}', '1'))
        return uid

    def write(self, operation, payload, fn, request_id=None):
        request_id = request_id or uuid.uuid4().hex
        fingerprint = hashlib.sha256(json.dumps([self.login, payload], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        with self.exclusive(), self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                self.authorize_write(c, operation, payload)
                old = c.execute('SELECT * FROM request_deduplication WHERE id=?', (request_id,)).fetchone()
                if old:
                    if old['operation'] != operation or old['fingerprint'] != fingerprint:
                        raise ValueError('Идентификатор повтора использован для другой операции')
                    return json.loads(old['result'])
                uid = self.user(c, self.login)
                result = fn(c, uid)
                c.execute('INSERT INTO request_deduplication VALUES(?,?,?,?)', (request_id, operation, fingerprint, json.dumps(result, ensure_ascii=False)))
                c.commit()
                return result
            except BaseException:
                c.rollback()
                raise

    def history(self, c, task_id, uid, op, changes):
        hid = self.next_row_id(c, 'task_history')
        c.execute('INSERT INTO task_history(id,task_id,user_id,created_at,operation,changes) VALUES(?,?,?,?,?,?)',
                  (hid, task_id, uid, now(), op, json.dumps(changes, ensure_ascii=False)))
        if not (set(changes) - {'position'}):
            return
        recipients = {r[0] for r in c.execute('SELECT user_id FROM task_assignees WHERE task_id=?', (task_id,))}
        creator = c.execute("SELECT user_id FROM task_history WHERE task_id=? AND operation='Создание' ORDER BY id LIMIT 1", (task_id,)).fetchone()
        if creator:
            recipients.add(creator[0])
        previous = changes.get('assignees', [None, None])[0] or []
        for login in previous:
            row = c.execute('SELECT id FROM users WHERE login=?', (login,)).fetchone()
            if row:
                recipients.add(row[0])
        recipients.update(r[0] for r in c.execute('SELECT user_id FROM task_subscriptions WHERE task_id=?', (task_id,)))
        mentions = mention_logins(changes['text']) if op == 'Комментарий' else set()
        eligible = c.execute('SELECT u.id,u.login FROM users u JOIN tasks t ON t.id=:tid'
                             ' JOIN boards b ON b.id=t.board_id WHERE b.archived=0 AND u.restricted=0 AND ('
                             + self.board_visibility('u.id', 'u.role') + ')', {'tid': task_id})
        notified = [r['id'] for r in eligible if r['id'] != uid and (r['id'] in recipients or r['login'] in mentions)]
        if notified:
            first = self.next_row_id(c, 'task_notifications')
            c.executemany('INSERT INTO task_notifications(id,history_id,user_id) VALUES(?,?,?)',
                          ((first + offset, hid, recipient) for offset, recipient in enumerate(notified)))

    def subscribe(self, task_id, enabled):
        def apply(c, uid):
            sql = ('INSERT OR IGNORE INTO task_subscriptions(task_id,user_id) VALUES(?,?)' if enabled
                   else 'DELETE FROM task_subscriptions WHERE task_id=? AND user_id=?')
            c.execute(sql, (task_id, uid))
            return enabled
        return self.write('subscribe', [task_id, enabled], apply)

    def task_updates(self, after=None):
        """Initial snapshot skips old events. Recipient and board access are both required."""
        with self.connection() as c:
            c.execute('BEGIN')
            return self.task_updates_in(c, self.actor(c), after)

    def task_updates_in(self, c, actor, after):
        cursor = c.execute('SELECT COALESCE(MAX(id),0) FROM task_notifications').fetchone()[0]
        if after is None:
            return {'cursor': cursor, 'events': []}
        sql = "SELECT n.id,h.id AS history_id,h.task_id,h.operation,h.changes,h.created_at,t.board_id,t.title,t.number,b.name AS board_name,u.login,u.display_name AS author FROM task_notifications n JOIN task_history h ON h.id=n.history_id JOIN tasks t ON t.id=h.task_id JOIN boards b ON b.id=t.board_id JOIN users u ON u.id=h.user_id LEFT JOIN settings reads ON reads.key='task_notice_read:' || n.user_id || ':' || t.id WHERE n.id>COALESCE(CAST(reads.value AS INTEGER),0) AND n.id>:after AND n.user_id=:uid AND h.user_id<>:uid AND b.archived=0 AND (" + self.board_visibility() + ')' + TASK_NOTICE_UNREAD + ' ORDER BY n.id'
        events = [dict(r) for r in c.execute(sql, {'after': after, 'uid': actor['id'], 'role': actor['role']})]
        changed_columns = [(event, json.loads(event['changes']).get('column_id')) for event in events]
        if any(change for _, change in changed_columns):
            columns = {(r['board_id'], r['id']): r['name'] for r in c.execute('SELECT id,board_id,name FROM columns')}
            for event, change in changed_columns:
                if change:
                    event['status_name'] = columns.get((event['board_id'], change[1]))
        return {'cursor': cursor, 'events': events}

    def notification_snapshot(self, after):
        with self.connection() as c:
            c.execute('BEGIN')
            return self.notification_snapshot_in(c, after)

    def notification_snapshot_in(self, c, after):
        actor = self.actor(c)
        tasks = self.task_updates_in(c, actor, 0)
        ti = [dict(row) for row in c.execute(
            'SELECT n.id,n.board_id,n.issue_id AS ti_issue_id,n.label,n.created_at,b.name AS board_name'
            ' FROM ti_open_notifications n JOIN boards b ON b.id=n.board_id'
            ' WHERE n.user_id=:uid AND b.archived=0 AND (' + self.board_visibility() + ')'
            " AND NOT EXISTS (SELECT 1 FROM settings WHERE key='notice_read:ti:' || :uid || ':' || n.id)"
            ' ORDER BY n.id', {'uid': actor['id'], 'role': actor['role']})]
        ti.extend(dict(row) for row in c.execute(
            """SELECT n.id,m.board_id,m.issue_id AS ti_issue_id,m.created_at,
                      b.name AS board_name,r.title AS label,u.display_name AS author,m.id AS comment_id,
                      'ti_mention' AS source
               FROM ti_mention_notifications n JOIN ti_comments m ON m.id=n.comment_id
               JOIN users u ON u.id=m.user_id JOIN boards b ON b.id=m.board_id
               JOIN redmine_links r ON r.board_id=m.board_id AND r.issue_id=m.issue_id
               WHERE n.user_id=:uid AND b.archived=0 AND (""" + self.board_visibility() + ')'
            ' AND NOT EXISTS (SELECT 1 FROM ti_comment_reads seen WHERE seen.comment_id=m.id AND seen.user_id=:uid)'
            " AND NOT EXISTS (SELECT 1 FROM settings WHERE key='notice_read:ti_mention:' || :uid || ':' || n.id)"
            ' ORDER BY n.id', {'uid': actor['id'], 'role': actor['role']}))
        unread = ("m.user_id<>:uid AND m.id>COALESCE((SELECT CAST(value AS INTEGER) "
                  "FROM settings WHERE key=:read_prefix || m.board_id || ']'),0)" + CHAT_NOTICE_UNREAD)
        sql = ('SELECT m.*,u.login,u.display_name AS author,b.name AS board_name,('
               + unread + ') AS unread FROM team_messages m JOIN users u ON u.id=m.user_id'
               ' JOIN boards b ON b.id=m.board_id WHERE b.archived=0 AND ('
               + self.board_visibility() + ') AND (m.id>:after OR unread) ORDER BY m.id')
        params = {'after': after, 'role': actor['role'], 'uid': actor['id'],
                  'read_prefix': 'board_read:' + json.dumps([self.login])[:-1] + ', '}
        chat, unread_chat = [], []
        for row in c.execute(sql, params):
            message = dict(row)
            if message.pop('unread'):
                unread_chat.append(message)
            if message['id'] > after:
                chat.append(message)
        badges = {b['id']: {'chat': 0, 'tasks': 0, 'total': 0} for b in self.visible_boards(c, actor)}
        for items, source in ((tasks['events'], 'tasks'), (ti, 'tasks'), (unread_chat, 'chat')):
            for item in items:
                count = badges[item['board_id']]
                count[source] += 1
                count['total'] += 1
        zone = c.execute("SELECT value FROM settings WHERE key='timezone'").fetchone()
        joins = []
        if actor['role'] == 'admin':
            joins = [dict(row) for row in c.execute('''
                SELECT h.id,h.created_at,u.id AS joined_user_id,u.login,u.display_name,
                       h.operation='user_access_requested' AS access_requested
                FROM access_history h JOIN users u ON u.id=CAST(h.payload AS INTEGER)
                WHERE h.operation IN ('user_joined','user_access_requested') AND u.id<>:uid AND NOT EXISTS (
                    SELECT 1 FROM settings WHERE key='notice_read:join:' || :uid || ':' || h.id)
                ORDER BY h.id''', {'uid': actor['id']})]
        return {'chat': chat, 'tasks': tasks, 'unread_chat': unread_chat,
                'joins': joins, 'ti': ti, 'badges': badges, 'timezone': zone[0] if zone else 'UTC'}

    def board_badges(self):
        return self.notification_snapshot(0)['badges']

    def mark_notification_read(self, source, notification_id):
        def apply(c, uid):
            if source == 'task':
                row = c.execute('SELECT t.board_id FROM task_notifications n JOIN task_history h ON h.id=n.history_id JOIN tasks t ON t.id=h.task_id WHERE n.id=? AND n.user_id=? AND h.user_id<>?', (notification_id, uid, uid)).fetchone()
            elif source == 'chat':
                row = c.execute('SELECT board_id FROM team_messages WHERE id=? AND user_id<>?', (notification_id, uid)).fetchone()
            elif source == 'ti':
                row = c.execute('SELECT board_id FROM ti_open_notifications WHERE id=? AND user_id=?',
                                (notification_id, uid)).fetchone()
            elif source == 'ti_mention':
                row = c.execute('''SELECT m.board_id,m.issue_id FROM ti_mention_notifications n
                                   JOIN ti_comments m ON m.id=n.comment_id WHERE n.id=? AND n.user_id=?''',
                                (notification_id, uid)).fetchone()
            elif source == 'join':
                self.require(c, 'admin')
                row = c.execute("SELECT 1 FROM access_history WHERE id=? AND operation IN "
                                "('user_joined','user_access_requested') AND actor<>?",
                                (notification_id, self.login)).fetchone()
            else:
                raise ValueError('Неизвестный тип уведомления')
            if not row or (source != 'join' and row['board_id'] is None):
                raise ValueError('Уведомление недоступно')
            if source == 'ti_mention':
                self.require_ti_discussion(c, row['board_id'], row['issue_id'])
            elif source != 'join':
                self.chat_board(c, row['board_id'])
            key = 'notice_read:{}:{}:{}'.format(source, uid, notification_id)
            c.execute('INSERT OR IGNORE INTO settings VALUES(?,?)', (key, '1'))
            return True
        return self.write('notice_read', [source, notification_id], apply)

    def mark_notifications_read(self, notifications):
        requested = {tuple(key) for key in notifications}

        def apply(c, uid):
            snapshot = self.notification_snapshot_in(c, 2**63 - 1)
            eligible = {('task', event['id']) for event in snapshot['tasks']['events']}
            eligible.update(('chat', event['id']) for event in snapshot['unread_chat'])
            eligible.update(('join', event['id']) for event in snapshot['joins'])
            eligible.update((event.get('source', 'ti'), event['id']) for event in snapshot['ti'])
            keys = requested & eligible
            c.executemany('INSERT OR IGNORE INTO settings VALUES(?,?)',
                          ((f'notice_read:{source}:{uid}:{notice_id}', '1') for source, notice_id in keys))
            return len(keys)

        return self.write('notice_read_all', sorted(requested), apply)

    def mark_task_notifications_read(self, task_id, notification_id):
        def apply(c, uid):
            if not c.execute('SELECT 1 FROM task_notifications n JOIN task_history h ON h.id=n.history_id WHERE n.id=? AND n.user_id=? AND h.task_id=?', (notification_id, uid, task_id)).fetchone():
                raise ValueError('Уведомление не принадлежит этой задаче или пользователю')
            key = 'task_notice_read:{}:{}'.format(uid, task_id)
            previous = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            value = max(notification_id, int(previous[0]) if previous else 0)
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, str(value)))
            return value
        return self.write('task_notice_read', [task_id, notification_id], apply)

    def catalogs(self, board_id):
        with self.connection() as c:
            c.execute('BEGIN')
            return self.catalogs_in(c, board_id)

    def catalogs_in(self, c, board_id, actor=None):
        if actor is None:
            actor = self.require(c, 'read', board_id)
        users = [dict(r) for r in c.execute('SELECT id,login,display_name FROM users WHERE ? IS NULL OR id IN (SELECT user_id FROM board_members WHERE board_id=?) OR id=(SELECT owner_id FROM boards WHERE id=?) OR role="admin" ORDER BY display_name COLLATE NOCASE,login', (board_id, board_id, board_id))]
        board = c.execute('SELECT personal,owner_id FROM boards WHERE id=?', (board_id,)).fetchone()
        is_personal = bool(board and board['personal'])
        if is_personal:
            users = [u for u in users if u['id'] == actor['id']]
        labels = [dict(r) for r in c.execute('SELECT l.id,l.name,COUNT(t.task_id) AS task_count FROM labels l LEFT JOIN task_labels t ON t.label_id=l.id WHERE l.board_id=? GROUP BY l.id ORDER BY l.name COLLATE NOCASE', (board_id,))]
        admin = actor['role'] == 'admin'
        manager = actor['role'] == 'manager'
        member = self.board_member(c, board_id, actor['id']) if board and not (admin or is_personal) else None
        owner = bool(board and board['owner_id'] == actor['id'])
        elevated = is_personal or admin or (manager and (owner or bool(member)))
        task_editor = elevated or bool(member and member['role'] == BOARD_TASK_EDITOR)
        permissions = {
            'admin': admin,
            'personal': is_personal,
            'share': not is_personal,
            'create_board': admin or manager,
            'create': task_editor,
            'edit': task_editor,
            'archive': elevated,
            'sync_integrations': admin or manager,
            'kris_delegated': bool(c.execute("SELECT 1 FROM settings WHERE key=?", (f'kris_allowed:{actor["id"]}',)).fetchone()),
            'edit_external': elevated,
            'manage': self.can_manage_board(actor, board) if board else admin,
        }
        return {'users': users, 'labels': labels, 'permissions': permissions}

    def save_user(self, login, display_name, user_id=None, request_id=None):
        login, display_name = login.strip(), display_name.strip()
        if not login or not display_name:
            raise ValueError('Укажите имя пользователя Windows и имя для отображения')
        def apply(c, uid):
            existing = c.execute('SELECT * FROM users WHERE login=?', (login,)).fetchone()
            if user_id is None:
                if existing:
                    raise ValueError('Пользователь с таким именем Windows уже есть в справочнике')
                uid = c.execute('INSERT INTO users(login,display_name,restricted) VALUES(?,?,1)', (login, display_name)).lastrowid
                c.execute('INSERT INTO settings VALUES(?,?)', (f'employee_awaiting_join:{uid}', '1'))
                return uid
            if not existing or existing['id'] != user_id:
                raise ValueError('Имя пользователя Windows нельзя менять; создайте отдельного пользователя')
            c.execute('UPDATE users SET display_name=? WHERE id=?', (display_name, user_id))
            return user_id
        return self.write('user', [login, display_name, user_id], apply, request_id)

    def next_label_id(self, c):
        maximum = c.execute('SELECT COALESCE(MAX(id),0) FROM labels').fetchone()[0]
        row = c.execute("SELECT value FROM settings WHERE key='label_sequence'").fetchone()
        value = max(maximum, int(row[0]) if row else 0) + 1
        c.execute("INSERT OR REPLACE INTO settings VALUES('label_sequence',?)", (str(value),))
        return value

    def add_label(self, board_id, name, request_id=None):
        name = name.strip()
        if not name:
            raise ValueError('Введите название метки')
        def apply(c, uid):
            self.active_board(c, board_id)
            existing = c.execute('SELECT id FROM labels WHERE board_id=? AND name=?', (board_id, name)).fetchone()
            if existing:
                return existing[0]
            c.execute('DELETE FROM retired_labels WHERE board_id=? AND name=?', (board_id, name))
            return c.execute('INSERT INTO labels(id,board_id,name) VALUES(?,?,?)', (self.next_label_id(c), board_id, name)).lastrowid
        return self.write('label', [board_id, name], apply, request_id)

    def edit_label(self, board_id, label_id, name, request_id=None, expected_name=None):
        """None deletes; renaming preserves ID. Invalidate all affected task forms."""
        if name is not None:
            name = name.strip()
            if not name:
                raise ValueError('Введите название метки')
        def apply(c, uid):
            self.active_board(c, board_id)
            old = c.execute('SELECT * FROM labels WHERE id=? AND board_id=?', (label_id, board_id)).fetchone()
            if not old:
                raise ValueError('Метка удалена. Обновите справочник.')
            if expected_name is not None and old['name'] != expected_name:
                raise ValueError('Метка уже переименована. Обновите справочник.')
            if name == old['name']:
                return label_id
            if name is not None and c.execute('SELECT 1 FROM labels WHERE board_id=? AND name=? AND id<>?', (board_id, name, label_id)).fetchone():
                raise ValueError('Метка с таким названием уже существует')
            affected = [self.detail_in(c, r[0]) for r in c.execute('SELECT task_id FROM task_labels WHERE label_id=?', (label_id,)).fetchall()]
            if name is None:
                self.next_label_id(c)
                c.execute('DELETE FROM task_labels WHERE label_id=?', (label_id,))
                c.execute('DELETE FROM labels WHERE id=?', (label_id,))
            else:
                c.execute('UPDATE labels SET name=? WHERE id=?', (name, label_id))
            c.execute('INSERT OR IGNORE INTO retired_labels VALUES(?,?)', (board_id, old['name']))
            for task in affected:
                current = self.detail_in(c, task['id'])
                c.execute('UPDATE tasks SET version=version+1,updated_at=? WHERE id=?', (now(), task['id']))
                self.history(c, task['id'], uid, 'Удаление метки' if name is None else 'Переименование метки', {'labels': [task['labels'], current['labels']]})
            return label_id
        return self.write('label_change', [board_id, label_id, name, expected_name], apply, request_id)

    def chat_board(self, c, board_id):
        if board_id is None:
            available = self.visible_boards(c)
            if len(available) != 1:
                raise ValueError('Выберите доску для чата')
            board_id = available[0]['id']
        self.require(c, 'read', board_id)
        self.active_board(c, board_id)
        return board_id

    def chat_updates(self, after=0, unread_only=False):
        with self.connection() as c:
            c.execute('BEGIN')
            actor = self.actor(c)
            sql = 'SELECT m.*,u.login,u.display_name AS author,b.name AS board_name FROM team_messages m JOIN users u ON u.id=m.user_id JOIN boards b ON b.id=m.board_id WHERE m.id>:after AND b.archived=0 AND (' + self.board_visibility() + ')'
            params = {'after': after, 'role': actor['role'], 'uid': actor['id']}
            if unread_only:
                params['read_prefix'] = 'board_read:' + json.dumps([self.login])[:-1] + ', '
                sql += " AND m.user_id<>:uid AND m.id>COALESCE((SELECT CAST(value AS INTEGER) FROM settings WHERE key=:read_prefix || m.board_id || ']'),0)" + CHAT_NOTICE_UNREAD
            return [dict(r) for r in c.execute(sql + ' ORDER BY m.id', params)]


    def set_chat_typing(self, scope, chat_id, session, active):
        if scope not in ('board', 'task') or not isinstance(chat_id, int) or not re.fullmatch(r'[0-9a-f]{32}', session):
            raise ValueError('Неизвестный чат.')
        prefix = f'chat_typing:{scope}:{chat_id}:'
        with self._exclusive(), self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            board = self.chat_board(c, chat_id) if scope == 'board' else self.task_row(c, chat_id)['board_id']
            if scope == 'task':
                self.active_board(c, board)
            uid = self.actor(c)['id']
            key = f'{prefix}{uid}:{session}'
            if active:
                stamp = time.time()
                c.execute("DELETE FROM settings WHERE key GLOB 'chat_typing:*' AND CAST(value AS REAL)<=?", (stamp,))
                c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, stamp + CHAT_TYPING_SECONDS))
            else:
                c.execute('DELETE FROM settings WHERE key=?', (key,))
            c.commit()

    def chat_typing_in(self, c, scope, chat_id, board_id, uid):
        prefix = f'chat_typing:{scope}:{chat_id}:'
        return [row['display_name'] for row in c.execute(
            '''SELECT DISTINCT u.id,u.display_name FROM settings s
               JOIN users u ON u.id=CAST(substr(s.key,?) AS INTEGER)
               JOIN boards b ON b.id=? AND b.archived=0
               WHERE s.key GLOB ? AND CAST(s.value AS REAL)>? AND u.restricted=0 AND u.id<>? AND ('''
            + self.board_visibility('u.id', 'u.role') + ') ORDER BY u.display_name,u.id',
            (len(prefix) + 1, board_id, prefix + '*', time.time(), uid))]

    def team_chat(self, after=0, board_id=None, *, include_typing=False):
        with self.connection() as c:
            c.execute('BEGIN')
            board_id = self.chat_board(c, board_id)
            key = 'board_read:' + json.dumps([self.login, board_id])
            row = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            last = int(row[0]) if row else 0
            uid = self.actor(c)['id']
            unread = c.execute('SELECT COUNT(*) FROM team_messages m WHERE m.board_id=:board AND m.id>:last AND m.user_id<>:uid' + CHAT_NOTICE_UNREAD, {'board': board_id, 'last': last, 'uid': uid}).fetchone()[0]
            messages = [dict(r) for r in c.execute('SELECT m.*,s.width,s.height,u.login,u.display_name AS author FROM team_messages m JOIN users u ON u.id=m.user_id LEFT JOIN team_stickers s ON s.message_id=m.id WHERE m.board_id=? AND m.id>? ORDER BY m.id', (board_id, after))]
            avatars = dict(c.execute(AVATAR_IMAGES + '(SELECT user_id FROM team_messages WHERE board_id=?)',
                                     (board_id,)))
            result = {'messages': messages, 'unread': unread, 'avatars': avatars}
            if include_typing:
                result['typing'] = self.chat_typing_in(c, 'board', board_id, board_id, uid)
            return result

    def team_message_readers(self, board_id, message_id):
        with self.connection() as c:
            c.execute('BEGIN')
            board_id = self.chat_board(c, board_id)
            message = c.execute('SELECT user_id FROM team_messages WHERE board_id=? AND id=?',
                                (board_id, message_id)).fetchone()
            if message is None:
                raise AccessDenied('Сообщение недоступно в этом чате.')
            prefix = 'board_read:'
            read_logins = {json.loads(row['key'][len(prefix):])[0] for row in c.execute(
                "SELECT key FROM settings WHERE key LIKE ? AND CAST(value AS INTEGER)>=?",
                (prefix + f'%, {board_id}]', message_id))}
            eligible = c.execute('SELECT u.login,u.display_name FROM users u JOIN boards b ON b.id=? '
                                 'WHERE u.restricted=0 AND u.id<>? AND (' + self.board_visibility('u.id', 'u.role')
                                 + ') ORDER BY u.display_name,u.id', (board_id, message['user_id']))
            return [row['display_name'] for row in eligible if row['login'] in read_logins]

    def team_send(self, text, request_id=None, board_id=None):
        if not text.strip():
            raise ValueError('Введите сообщение')
        with self.connection() as c:
            board_id = self.chat_board(c, board_id)
        def apply(c, uid):
            mid = self.next_row_id(c, 'team_messages')
            c.execute('INSERT INTO team_messages(id,user_id,body,created_at,board_id) VALUES(?,?,?,?,?)',
                      (mid, uid, text.strip(), now(), board_id))
            return mid
        return self.write('team_message', [board_id, text], apply, request_id)

    def team_send_sticker(self, png, request_id=None, board_id=None):
        from .stickers import prepare_sticker
        with self.connection() as c:
            board_id = self.chat_board(c, board_id)
        png, width, height = prepare_sticker(png)
        digest = hashlib.sha256(png).hexdigest()
        def apply(c, uid):
            mid = self.next_row_id(c, 'team_messages')
            c.execute("INSERT INTO team_messages(id,user_id,body,created_at,kind,board_id) "
                      "VALUES(?,?,'',?,'sticker',?)", (mid, uid, now(), board_id))
            c.execute('INSERT INTO team_stickers(message_id,stored_name,sha256,size,width,height,image_png) '
                      'VALUES(?,?,?,?,?,?,?)', (mid, f'inline:{mid}', digest, len(png), width, height, png))
            return mid
        return self.write('team_sticker', [board_id, digest], apply, request_id)

    def standard_stickers(self):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require_stickers(c, self.actor(c)['id'])
            return [(key, key.split(':', 2)[2], image) for key, image in c.execute(
                "SELECT key,value FROM settings WHERE key GLOB 'standard_sticker:*:*' "
                "AND typeof(value)='blob' ORDER BY key")]

    def add_standard_sticker(self, name, source):
        from .stickers import prepare_sticker
        with self.connection() as c:
            self.require(c, 'admin')
        image, _, _ = prepare_sticker(source)
        digest = hashlib.sha256(image).hexdigest()
        name = name.strip()[:100] or 'Стикер'
        key = f'standard_sticker:{digest}:{name}'

        def apply(c, uid):
            c.execute('INSERT OR IGNORE INTO settings VALUES(?,?)', (key, image))
            return key

        return self.write('standard_sticker', [key], apply)

    def remove_standard_sticker(self, key):
        if not key.startswith('standard_sticker:'):
            raise ValueError('Неизвестный стикер')

        def apply(c, uid):
            c.execute("DELETE FROM settings WHERE key=? AND key GLOB 'standard_sticker:*:*'", (key,))
            return True

        return self.write('standard_sticker', [key], apply)

    def team_sticker(self, message_id):
        with self.connection() as c:
            c.execute('BEGIN')
            row = c.execute('SELECT s.*,m.board_id FROM team_stickers s JOIN team_messages m ON m.id=s.message_id WHERE message_id=?', (message_id,)).fetchone()
            if not row:
                raise ValueError('Стикер не найден')
            self.chat_board(c, row['board_id'])
            data = row['image_png']
            if data is None:
                path = self.folder / 'attachments' / row['stored_name']
                with path.open('rb') as src:
                    data = src.read(2 * 1024 * 1024 + 1)
            return self.checked_sticker(data, row['size'], row['sha256'])

    @staticmethod
    def checked_sticker(data, size, digest):
        if not isinstance(data, bytes) or len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise IOError('Контрольная сумма стикера не совпадает')
        return data

    def team_mark_read(self, message_id, board_id=None):
        with self.connection() as c:
            board_id = self.chat_board(c, board_id)
        def apply(c, uid):
            if not c.execute('SELECT 1 FROM team_messages WHERE id=? AND board_id=?', (message_id, board_id)).fetchone():
                raise ValueError('Сообщение не принадлежит доске')
            key = 'board_read:' + json.dumps([self.login, board_id])
            old = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            value = max(message_id, int(old[0]) if old else 0)
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, str(value)))
            return value
        return self.write('team_read', [board_id, message_id], apply)

    def boards(self):
        with self.connection() as c:
            return self.visible_boards(c)

    def archived_personal_boards(self):
        with self.connection() as c:
            actor = self.actor(c)
            return [dict(r) for r in c.execute('SELECT * FROM boards WHERE personal=1 AND owner_id=? AND archived=1 ORDER BY id', (actor['id'],))]

    def restore_personal_board(self, board_id, request_id=None):
        def apply(c, uid):
            board = c.execute('SELECT * FROM boards WHERE id=?', (board_id,)).fetchone()
            if not board or not board['personal']:
                raise ValueError('Личная доска не найдена')
            c.execute('UPDATE boards SET archived=0 WHERE id=?', (board_id,))
            return board_id
        return self.write('personal_restore', board_id, apply, request_id)

    def next_column_id(self, c):
        maximum = c.execute('SELECT COALESCE(MAX(id),0) FROM columns').fetchone()[0]
        saved = c.execute("SELECT value FROM settings WHERE key='column_sequence'").fetchone()
        value = max(maximum, int(saved[0]) if saved else 0) + 1
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('column_sequence',?)", (str(value),))
        return value

    @staticmethod
    def next_row_id(c, table):
        return c.execute(f'''SELECT MAX(COALESCE((SELECT MAX(id) FROM {table}),0),
                                  COALESCE((SELECT CAST(value AS INTEGER) FROM settings WHERE key=?),0))+1''',
                         (f'deleted_id_floor:{table}',)).fetchone()[0]

    def board_action(self, name, board_id=None, archive=False, request_id=None, column_names=None, personal=False):
        if not name.strip() and not archive:
            raise ValueError('Введите название доски')
        if column_names is not None and (not column_names or any(not x.strip() for x in column_names)):
            raise ValueError('Укажите названия колонок')
        def apply(c, uid):
            if board_id is None:
                bid = self.next_row_id(c, 'boards')
                c.execute('INSERT INTO boards(id,name,created_at) VALUES(?,?,?)', (bid, name.strip(), now()))
                c.execute('UPDATE boards SET owner_id=?,personal=? WHERE id=?', (uid, int(personal), bid))
                names = column_names if column_names is not None else ['Входящие', 'Запланировано', 'В работе', 'На проверке', 'Завершено']
                for i, title in enumerate(names):
                    c.execute('INSERT INTO columns(id,board_id,name,position,is_done) VALUES(?,?,?,?,?)', (self.next_column_id(c), bid, title, i, int(i == len(names)-1)))
                return bid
            if not c.execute('SELECT id FROM boards WHERE id=? AND archived=0', (board_id,)).fetchone():
                raise ValueError('Доска недоступна')
            if archive:
                c.execute('UPDATE boards SET archived=1 WHERE id=?', (board_id,))
            else:
                c.execute('UPDATE boards SET name=? WHERE id=?', (name.strip(), board_id))
            return board_id
        return self.write('board', [name, board_id, archive, column_names, bool(personal)], apply, request_id)

    def delete_project_board(self, board_id, expected_name, request_id=None):
        def apply(c, uid):
            self.require(c, 'manage', board_id)
            board = c.execute('SELECT * FROM boards WHERE id=?', (board_id,)).fetchone()
            if not board or not self.project_board(board) or board['name'] != expected_name:
                raise ValueError('Доска проекта изменилась или недоступна. Обновите список досок.')

            tasks = 'SELECT id FROM tasks WHERE board_id=?'
            histories = f'SELECT id FROM task_history WHERE task_id IN ({tasks})'
            messages = 'SELECT id FROM team_messages WHERE board_id=?'
            ti_comments = 'SELECT id FROM ti_comments WHERE board_id=?'
            files = [row[0] for row in c.execute(
                f'SELECT stored_name FROM attachments WHERE task_id IN ({tasks}) UNION '
                f'SELECT stored_name FROM team_stickers WHERE image_png IS NULL AND message_id IN ({messages})',
                (board_id, board_id))]
            for table in ('boards', 'tasks', 'task_history', 'task_notifications', 'team_messages', 'ti_comments',
                          'attachments', 'comments', 'checklist_items'):
                floor = self.next_row_id(c, table) - 1
                c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (f'deleted_id_floor:{table}', str(floor)))

            notification_queries = {
                'task_notice_read': tasks,
                'notice_read:task': f'SELECT id FROM task_notifications WHERE history_id IN ({histories})',
                'notice_read:chat': messages,
                'notice_read:ti': 'SELECT id FROM ti_open_notifications WHERE board_id=?',
                'notice_read:ti_mention': f'SELECT id FROM ti_mention_notifications WHERE comment_id IN ({ti_comments})',
            }
            for prefix, rows in notification_queries.items():
                ids = {str(row[0]) for row in c.execute(rows, (board_id,))}
                keys = c.execute('SELECT key FROM settings WHERE key GLOB ?', (f'{prefix}:*',)).fetchall()
                c.executemany('DELETE FROM settings WHERE key=?',
                              ((key,) for key, in keys if key.rsplit(':', 1)[-1] in ids))
            c.execute('DELETE FROM settings WHERE key GLOB ? OR key GLOB ?',
                      (f'board_read:*[,][ ]{board_id}]', f'chat_typing:board:{board_id}:*'))
            c.executemany('DELETE FROM settings WHERE key GLOB ?',
                          ((f'chat_typing:task:{tid}:*',) for tid, in c.execute(tasks, (board_id,)).fetchall()))
            sections = ('bugzilla_cards', 'redmine_basis_project', 'redmine_sppi_project', 'redmine_identification',
                        'redmine_summary', 'ti_archive', 'ti_hidden_details', 'project_sync:ti', 'project_sync:id',
                        'project_sync:bugs')
            c.executemany('DELETE FROM settings WHERE key=?', ((f'{section}:{board_id}',) for section in sections))
            references = [('task_notifications', 'history_id', histories),
                          ('team_stickers', 'message_id', messages),
                          ('ti_mention_notifications', 'comment_id', ti_comments),
                          ('ti_comment_reads', 'comment_id', ti_comments)]
            references.extend((table, 'task_id', tasks) for table in (
                'task_assignees', 'task_labels', 'checklist_items', 'comments', 'attachments',
                'task_subscriptions'))
            for table, field, rows in references:
                c.execute(f'DELETE FROM {table} WHERE {field} IN ({rows})', (board_id,))
            c.execute('DELETE FROM task_labels WHERE label_id IN (SELECT id FROM labels WHERE board_id=?)',
                      (board_id,))
            history_guard = c.execute("SELECT sql FROM sqlite_master WHERE type='trigger' "
                                      "AND name='immutable_history_delete'").fetchone()[0]
            c.execute('DROP TRIGGER immutable_history_delete')
            c.execute(f'DELETE FROM task_history WHERE task_id IN ({tasks})', (board_id,))
            c.execute(history_guard)
            for table in ('ti_comments', 'team_messages', 'redmine_links', 'tasks', 'retired_labels',
                          'labels', 'columns', 'board_members'):
                c.execute(f'DELETE FROM {table} WHERE board_id=?', (board_id,))
            c.execute('DELETE FROM boards WHERE id=?', (board_id,))
            self.audit_access(c, 'board_deleted', [board_id, expected_name])
            return files

        files = self.write('board_delete', [board_id, expected_name], apply, request_id)
        remaining = 0
        for name in files:
            if not name or Path(name).name != name or '\\' in name or ':' in name or name in ('.', '..'):
                remaining += 1
                continue
            try:
                (self.folder / 'attachments' / name).unlink(missing_ok=True)
            except OSError:
                remaining += 1
                logging.warning('Could not remove a file belonging to deleted board %s', board_id, exc_info=True)
        return remaining

    def columns(self, board_id):
        with self.connection() as c:
            self.require(c, 'read', board_id)
            return self.columns_in(c, board_id)

    @staticmethod
    def columns_in(c, board_id):
        rows = c.execute("""SELECT c.*, s.value AS hidden_details
            FROM columns c LEFT JOIN settings s ON s.key='ti_hidden_details:' || c.board_id
            WHERE c.board_id=? ORDER BY c.position,c.id""", (board_id,)).fetchall()
        hidden = set(json.loads(rows[0]['hidden_details'])) if rows and rows[0]['hidden_details'] else set()
        columns = []
        for row in rows:
            column = dict(row)
            del column['hidden_details']
            if column['id'] in hidden:
                column['show_ti_details'] = False
            columns.append(column)
        return columns

    def save_columns(self, board_id, columns, request_id=None, removed=None):
        removed = {int(k): int(v) for k, v in (removed or {}).items()}
        if not columns or any(not x['name'].strip() for x in columns):
            raise ValueError('Укажите названия колонок')
        if sum(bool(x['is_done']) for x in columns) > 1:
            raise ValueError('Выберите одну колонку завершения')
        def apply(c, uid):
            self.active_board(c, board_id)
            board = c.execute('SELECT name,personal,archived FROM boards WHERE id=?', (board_id,)).fetchone()
            project = self.project_board(board)
            write_details = project and any('show_ti_details' in column for column in columns)
            hidden_details = []
            existing = {r['id'] for r in c.execute('SELECT id FROM columns WHERE board_id=?', (board_id,))}
            supplied = [x['id'] for x in columns if x.get('id')]
            if (set(supplied) | set(removed)) != existing or len(supplied) != len(set(supplied)) or set(supplied) & set(removed):
                raise ValueError('Набор колонок изменился. Откройте настройки заново.')
            if any(target not in supplied for target in removed.values()):
                raise ValueError('Выберите оставшуюся колонку для переноса задач')
            if removed:
                self.next_column_id(c)
            for source, target in removed.items():
                if c.execute('SELECT 1 FROM redmine_links WHERE board_id=? AND column_id=?', (board_id, source)).fetchone():
                    raise ValueError('Колонка содержит задачи Redmine. Сначала обновите их размещение.')
                source_name = c.execute('SELECT name FROM columns WHERE id=?', (source,)).fetchone()[0]
                target_name = next(x['name'] for x in columns if x.get('id') == target)
                position = c.execute('SELECT COALESCE(MAX(position),0) FROM tasks WHERE column_id=?', (target,)).fetchone()[0]
                for row in c.execute('SELECT id FROM tasks WHERE column_id=? ORDER BY position,id', (source,)).fetchall():
                    position += 1
                    c.execute('UPDATE tasks SET column_id=?,position=?,updated_at=?,version=version+1 WHERE id=?', (target, position, now(), row['id']))
                    self.history(c, row['id'], uid, 'Удаление колонки и перенос задач', {'column_name': [source_name, target_name]})
                c.execute('DELETE FROM columns WHERE id=?', (source,))
            for i, x in enumerate(columns):
                column_id = x.get('id') or self.next_column_id(c)
                if x.get('id'):
                    c.execute('UPDATE columns SET name=?,position=?,is_done=?,wip_limit=? WHERE id=?', (x['name'].strip(), i, int(x['is_done']), x.get('wip_limit'), column_id))
                else:
                    c.execute('INSERT INTO columns(id,board_id,name,position,is_done,wip_limit) VALUES(?,?,?,?,?,?)', (column_id, board_id, x['name'].strip(), i, int(x['is_done']), x.get('wip_limit')))
                if write_details and not x.get('show_ti_details', True):
                    hidden_details.append(column_id)
            if write_details:
                c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',
                          (f'ti_hidden_details:{board_id}', json.dumps(hidden_details)))
            for row in c.execute('SELECT t.*, col.is_done FROM tasks t JOIN columns col ON col.id=t.column_id WHERE t.board_id=?', (board_id,)).fetchall():
                completed = row['completed_at'] or now() if row['is_done'] else None
                if completed != row['completed_at']:
                    c.execute('UPDATE tasks SET completed_at=?,updated_at=?,version=version+1 WHERE id=?', (completed, now(), row['id']))
                    self.history(c, row['id'], uid, 'Изменение колонки завершения', {'completed_at': [row['completed_at'], completed]})
            return True
        return self.write('columns', [board_id, columns, removed], apply, request_id)

    def active_board(self, c, board_id):
        if not c.execute('SELECT 1 FROM boards WHERE id=? AND archived=0', (board_id,)).fetchone():
            raise ValueError('Доска архивирована или отсутствует')

    def task_row(self, c, task_id):
        row = c.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
        if not row:
            raise ValueError('Задача не найдена')
        self.require(c, 'read', row['board_id'])
        return row

    def detail_in(self, c, task_id):
        row = self.task_row(c, task_id)
        actor = self.actor(c)
        d = dict(row)
        d['subscribed'] = bool(c.execute('SELECT 1 FROM task_subscriptions WHERE task_id=? AND user_id=?',
                                         (task_id, actor['id'])).fetchone())
        d['notification_cursor'] = c.execute('SELECT COALESCE(MAX(n.id),0) FROM task_notifications n JOIN task_history h ON h.id=n.history_id WHERE n.user_id=? AND h.task_id=?', (actor['id'], task_id)).fetchone()[0]
        marker = c.execute('SELECT value FROM settings WHERE key=?', ('task_notice_read:{}:{}'.format(actor['id'], task_id),)).fetchone()
        d['notification_read'] = int(marker[0]) if marker else 0
        d['assignees'] = [r[0] for r in c.execute('SELECT u.login FROM task_assignees a JOIN users u ON u.id=a.user_id WHERE a.task_id=? ORDER BY u.login', (task_id,))]
        d['assignee_names'] = [r[0] for r in c.execute('SELECT u.display_name FROM task_assignees a JOIN users u ON u.id=a.user_id WHERE a.task_id=? ORDER BY u.login', (task_id,))]
        d['labels'] = [r[0] for r in c.execute('SELECT l.name FROM task_labels a JOIN labels l ON l.id=a.label_id WHERE a.task_id=? ORDER BY l.name', (task_id,))]
        d['checklist'] = [dict(r) for r in c.execute('SELECT text,done FROM checklist_items WHERE task_id=? ORDER BY position', (task_id,))]
        for key, query in [('comments', 'SELECT x.*,u.login AS login,u.display_name AS author FROM comments x JOIN users u ON u.id=x.user_id WHERE task_id=? ORDER BY x.id'), ('history', 'SELECT x.*,u.display_name AS author FROM task_history x JOIN users u ON u.id=x.user_id WHERE task_id=? ORDER BY x.id DESC'), ('attachments', 'SELECT * FROM attachments WHERE task_id=? ORDER BY id')]:
            d[key] = [dict(r) for r in c.execute(query, (task_id,))]
        d['avatars'] = dict(c.execute(AVATAR_IMAGES + '''(SELECT user_id FROM task_assignees WHERE task_id=?1
                                      UNION SELECT user_id FROM comments WHERE task_id=?1)''', (task_id,)))
        key = 'read:' + json.dumps([self.login, task_id], ensure_ascii=False)
        cursor = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        last = int(cursor[0]) if cursor else 0
        d['unread_count'] = sum(x['id'] > last and x['login'] != self.login for x in d['comments'])
        return d

    def mark_read(self, task_id, comment_id):
        def apply(c, uid):
            if not c.execute('SELECT 1 FROM comments WHERE task_id=? AND id=?', (task_id, comment_id)).fetchone():
                raise ValueError('Сообщение не принадлежит задаче')
            key = 'read:' + json.dumps([self.login, task_id], ensure_ascii=False)
            old = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            value = max(int(old[0]) if old else 0, comment_id)
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, str(value)))
            return value
        return self.write('read', [task_id, comment_id], apply)

    def detail(self, task_id, *, include_typing=False):
        with self.connection() as c:
            c.execute('BEGIN')
            detail = self.detail_in(c, task_id)
            if include_typing:
                detail['typing'] = self.chat_typing_in(c, 'task', task_id, detail['board_id'], self.actor(c)['id'])
            return detail

    def tasks(self, board_id, filters=None):
        where, args = self.task_filter(filters or {})
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'read', board_id)
            c.create_function('lower', 1, lambda s: s.casefold() if s else '')
            return [self.detail_in(c, r[0]) for r in c.execute(
                'SELECT t.id FROM tasks t WHERE t.board_id=? AND ' + where + ' ORDER BY t.position,t.id',
                [board_id] + args).fetchall()]

    @staticmethod
    def task_filter(f):
        where = ['t.archived=?']
        args = [int(f.get('archived', False))]
        if f.get('query'):
            where.append('(instr(lower(t.title),lower(?))>0 OR instr(lower(t.description),lower(?))>0)')
            args += [f['query'], f['query']]
        if f.get('assignee'):
            where.append('EXISTS(SELECT 1 FROM task_assignees a JOIN users u ON u.id=a.user_id WHERE a.task_id=t.id AND u.login=?)')
            args.append(f['assignee'])
        if f.get('label'):
            where.append('EXISTS(SELECT 1 FROM task_labels a JOIN labels l ON l.id=a.label_id WHERE a.task_id=t.id AND l.name=?)')
            args.append(f['label'])
        if f.get('priority'):
            where.append('t.priority=?')
            args.append(f['priority'])
        if f.get('unassigned'):
            where.append('NOT EXISTS(SELECT 1 FROM task_assignees a WHERE a.task_id=t.id)')
        if f.get('overdue'):
            where.append('t.due_date < ? AND t.completed_at IS NULL')
            args.append(dt.date.today().isoformat())
        for key, operator in [('due_from', '>='), ('due_to', '<=')]:
            if f.get(key):
                where.append('t.due_date ' + operator + ' ?')
                args.append(f[key])
        return ' AND '.join(where), args

    def board_cards(self, board_id, filters=None):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'read', board_id)
            return self.cards_in(c, board_id, filters or {})

    def cards_in(self, c, board_id, filters, actor=None):
        where, args = self.task_filter(filters)
        c.create_function('lower', 1, lambda s: s.casefold() if s else '')
        c.create_function('comment_read_key', 1, lambda tid: 'read:' + json.dumps([self.login, tid], ensure_ascii=False))
        if actor is None:
            scope, params = 't.board_id=?', [board_id]
        else:
            scope = ('t.board_id IN (SELECT b.id FROM boards b WHERE b.archived=0 AND ('
                     + self.board_visibility('?1', '?2') + '))')
            params = [actor['id'], actor['role']]
        cte = 'WITH chosen AS (SELECT t.id FROM tasks t WHERE ' + scope + ' AND ' + where + ') '
        params += args

        def rows(sql, extra=()):
            return c.execute(cte + sql, params + list(extra))

        fields = 't.id,t.number,t.title,t.board_id,t.column_id,t.due_date,t.priority,t.position,t.version,t.archived,t.created_at,t.completed_at'
        if actor is not None:
            fields += ',t.description,b.name AS board_name,col.name AS column_name,col.position AS column_position'
        tasks = {r['id']: dict(r, assignees=[], assignee_names=[], labels=[],
                              check_total=0, check_done=0, unread_count=0, comment_count=0, attachment_count=0)
                 for r in rows('SELECT ' + fields + ''' FROM chosen x JOIN tasks t ON t.id=x.id
                    JOIN boards b ON b.id=t.board_id JOIN columns col ON col.id=t.column_id
                    ORDER BY t.position,t.id''')}
        for r in rows('''SELECT a.task_id,u.login,u.display_name FROM chosen x
                JOIN task_assignees a ON a.task_id=x.id JOIN users u ON u.id=a.user_id ORDER BY u.login'''):
            tasks[r['task_id']]['assignees'].append(r['login'])
            tasks[r['task_id']]['assignee_names'].append(r['display_name'])
        if any(task['assignees'] for task in tasks.values()):
            avatars = dict(rows(AVATAR_IMAGES + '(SELECT a.user_id FROM chosen x JOIN task_assignees a ON a.task_id=x.id)'))
            if avatars:
                for task in tasks.values():
                    images = {login: avatars[login] for login in task['assignees'] if login in avatars}
                    if images:
                        task['avatars'] = images
        for r in rows('''SELECT a.task_id,l.name FROM chosen x JOIN task_labels a ON a.task_id=x.id
                JOIN labels l ON l.id=a.label_id ORDER BY l.name'''):
            tasks[r['task_id']]['labels'].append(r['name'])
        for r in rows('''SELECT k.task_id,COUNT(*) AS total,SUM(k.done<>0) AS done
                FROM chosen x JOIN checklist_items k ON k.task_id=x.id GROUP BY k.task_id'''):
            tasks[r['task_id']].update(check_total=r['total'], check_done=r['done'])
        for r in rows('''SELECT m.task_id, COUNT(*) AS total,
                SUM(m.id>COALESCE(CAST(s.value AS INTEGER),0) AND u.login<>?) AS unread
                FROM chosen x
                JOIN comments m ON m.task_id=x.id JOIN users u ON u.id=m.user_id
                LEFT JOIN settings s ON s.key=comment_read_key(x.id)
                GROUP BY m.task_id UNION ALL
                SELECT a.task_id, COUNT(*), NULL FROM chosen x JOIN attachments a ON a.task_id=x.id GROUP BY a.task_id''',
                      (self.login,)):
            task = tasks[r['task_id']]
            if r['unread'] is None:
                task['attachment_count'] = r['total']
            else:
                task.update(comment_count=r['total'], unread_count=r['unread'])
        return list(tasks.values())

    @staticmethod
    def archived_ti_in(c, board_id):
        row = c.execute('SELECT value FROM settings WHERE key=?', (f'ti_archive:{board_id}',)).fetchone()
        return set(json.loads(row[0])) if row else set()

    def set_ti_column_details(self, board_id, column_id, show, request_id=None):
        def apply(c, uid):
            self.active_board(c, board_id)
            board = c.execute('SELECT name,personal,archived FROM boards WHERE id=?', (board_id,)).fetchone()
            columns = self.columns_in(c, board_id)
            if not self.project_board(board) or column_id not in {column['id'] for column in columns}:
                raise ValueError('Проектная колонка больше недоступна.')
            hidden = {column['id'] for column in columns if not column.get('show_ti_details', True)}
            if show:
                hidden.discard(column_id)
            else:
                hidden.add(column_id)
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',
                      (f'ti_hidden_details:{board_id}', json.dumps(sorted(hidden))))
            return bool(show)

        return self.write('columns', [board_id, column_id, bool(show)], apply, request_id)

    def set_ti_archived(self, board_id, issue_id, revision, archived, request_id=None):
        def apply(c, uid):
            self.active_board(c, board_id)
            row = c.execute('''SELECT r.revision,col.name FROM redmine_links r
                JOIN columns col ON col.id=r.column_id
                WHERE r.board_id=? AND r.issue_id=?''', (board_id, issue_id)).fetchone()
            if not row or row['revision'] != revision:
                raise ValueError('Карточка изменилась. Обновите доску.')
            issues = self.archived_ti_in(c, board_id)
            if archived:
                if status_key(row['name']) != 'ти открыто':
                    raise ValueError('Архивировать ТИ можно только в колонке «ТИ открыто».')
                issues.add(issue_id)
            else:
                issues.discard(issue_id)
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',
                      (f'ti_archive:{board_id}', json.dumps(sorted(issues))))
            c.execute('UPDATE redmine_links SET revision=revision+1 WHERE board_id=? AND issue_id=?',
                      (board_id, issue_id))
            return archived

        return self.write('redmine_archive', [board_id, issue_id, revision, archived], apply, request_id)

    def redmine_tasks(self, board_id, *, issue_id=None, include_archived=False, include_bug_deadline=False,
                      include_uot=False, editable=False):
        with self.connection() as c:
            c.execute('BEGIN')
            actor = self.require(c, 'create_task' if editable else 'read', board_id)
            self.active_board(c, board_id)
            if editable:
                self.ti_editable_link_in(c, board_id, issue_id)
            basis_project = self.redmine_basis_project_in(c, board_id)
            archived = self.archived_ti_in(c, board_id)
            query, args = 'SELECT * FROM redmine_links WHERE board_id=?', [board_id]
            if issue_id is not None:
                query += ' AND issue_id=?'
                args.append(issue_id)
            tasks = [dict(self.redmine_entry(row, basis_project), archived=row['issue_id'] in archived)
                     for row in c.execute(query + ' ORDER BY issue_id', args)
                     if include_archived or row['issue_id'] not in archived]
            if tasks and include_bug_deadline:
                snapshot = self.bugzilla_cards_in(c, board_id, self.bugzilla_settings_in(c))
                bugs = snapshot['cards'] if snapshot else {}
                unlinked = self.unlinked_ti_bug_index(bugs, c.execute(
                    'SELECT issue_references FROM redmine_links WHERE board_id=?', (board_id,))) if bugs else {}
                column_names = {column['id']: column['name'] for column in self.columns_in(c, board_id)}
                today = dt.date.today()
                for task in tasks:
                    self.ti_bug_info_in(task, snapshot, column_names, today, unlinked)
            if include_uot and issue_id is not None and tasks:
                if key := self.ti_uot_key(tasks[0]):
                    tasks[0]['uot_tasks'] = self.ti_uot_index(c, actor, key=key).get(key, [])
            return tasks

    def require_ti_discussion(self, c, board_id, issue_id):
        actor = self.require(c, 'read', board_id)
        if not c.execute('''SELECT 1 FROM redmine_links r JOIN boards b ON b.id=r.board_id
                            WHERE r.board_id=? AND r.issue_id=? AND b.archived=0''',
                         (board_id, issue_id)).fetchone():
            raise AccessDenied('Карточка ТИ недоступна на этой доске.')
        return actor

    def ti_discussion_users_in(self, c, board_id, author_id):
        return c.execute('''SELECT u.id,u.login,u.display_name FROM users u JOIN boards b ON b.id=?
                            WHERE u.id<>? AND u.restricted=0 AND (''' + self.board_visibility('u.id', 'u.role')
                         + ') ORDER BY u.display_name,u.login', (board_id, author_id))

    def ti_discussion(self, board_id, issue_id, after=0, *, include_mentions=False):
        with self.connection() as c:
            c.execute('BEGIN')
            actor = self.require_ti_discussion(c, board_id, issue_id)
            args = (board_id, issue_id, after)
            messages = [dict(row) for row in c.execute('''SELECT m.*,u.login,u.display_name AS author,
                EXISTS(SELECT 1 FROM ti_comment_reads seen WHERE seen.comment_id=m.id AND seen.user_id=?) AS seen
                FROM ti_comments m JOIN users u ON u.id=m.user_id
                WHERE m.board_id=? AND m.issue_id=? AND m.id>? ORDER BY m.id''', (actor['id'], *args))]
            avatars = dict(c.execute(AVATAR_IMAGES +
                                     '(SELECT user_id FROM ti_comments WHERE board_id=? AND issue_id=? AND id>?)',
                                     args)) if messages else {}
            if include_mentions:
                users = [dict(row) for row in self.ti_discussion_users_in(c, board_id, actor['id'])]
                return messages, avatars, users
            return messages, avatars

    def mark_ti_comments_read(self, board_id, issue_id, comment_ids):
        with self.exclusive(), self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            actor = self.require_ti_discussion(c, board_id, issue_id)
            uid = actor['id']
            c.executemany('''INSERT OR IGNORE INTO ti_comment_reads(comment_id,user_id)
                             SELECT id,? FROM ti_comments WHERE board_id=? AND issue_id=? AND id=? AND user_id<>?''',
                          ((uid, board_id, issue_id, comment_id, uid) for comment_id in comment_ids))
            c.commit()

    def ti_comment_readers(self, board_id, issue_id, comment_id):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require_ti_discussion(c, board_id, issue_id)
            if not c.execute('SELECT 1 FROM ti_comments WHERE board_id=? AND issue_id=? AND id=?',
                             (board_id, issue_id, comment_id)).fetchone():
                raise AccessDenied('Сообщение недоступно в этом обсуждении.')
            return [row['display_name'] for row in c.execute(
                '''SELECT u.display_name FROM ti_comment_reads seen JOIN users u ON u.id=seen.user_id
                   JOIN boards b ON b.id=? WHERE seen.comment_id=? AND u.restricted=0 AND ('''
                + self.board_visibility('u.id', 'u.role') + ') ORDER BY u.display_name,u.id', (board_id, comment_id))]

    def add_ti_comment(self, board_id, issue_id, text, request_id=None):
        text = text.strip()
        if not text:
            raise ValueError('Введите сообщение.')

        def apply(c, uid):
            comment_id = self.next_row_id(c, 'ti_comments')
            c.execute('INSERT INTO ti_comments(id,board_id,issue_id,user_id,body,created_at) VALUES(?,?,?,?,?,?)',
                      (comment_id, board_id, issue_id, uid, text, now()))
            if logins := mention_logins(text):
                c.executemany('INSERT INTO ti_mention_notifications(comment_id,user_id) VALUES(?,?)',
                              ((comment_id, user['id']) for user in self.ti_discussion_users_in(c, board_id, uid)
                               if user['login'] in logins))
            return comment_id

        return self.write('ti_comment', [board_id, issue_id, text], apply, request_id)

    @staticmethod
    def ti_bug_info_in(task, snapshot, column_names, today, unlinked):
        deadline = bugzilla.latest_linked_deadline(task['issue_references'], snapshot)
        column = column_names.get(task['column_id'], '')
        task['bug_deadline'] = deadline
        task['bug_deadline_tone'] = ti_bug_deadline_tone(deadline, column, today)
        has_linked_bugs = snapshot and task['issue_references'].get('bugs')
        show_unlinked = unlinked and status_key(column) != 'ти открыто'
        if has_linked_bugs or show_unlinked:
            missing, number, revision, *_ = ti_sort_key(task)
            if not missing and has_linked_bugs:
                task['mismatched_bugs'] = bugzilla.mismatched_ti_bugs(task['issue_references'], snapshot, number, revision)
            if not missing and show_unlinked:
                matches = unlinked.get((number, None), set()) | unlinked.get((number, revision), set())
                task['unlinked_bugs'] = sorted(matches, key=int)

    def kris_status_context(self, board_id, ti_id, kris_id, parent_id):
        return self.kris_edit_context(board_id, ti_id, (kris_id,), parent_id)

    def kris_edit_context(self, board_id, ti_id, kris_ids, parent_id, *, include_project=False):
        with self.connection() as c:
            c.execute('BEGIN')
            result = self.kris_edit_context_in(c, board_id, ti_id, kris_ids, parent_id)
            if include_project:
                board = c.execute('SELECT name FROM boards WHERE id=?', (board_id,)).fetchone()
                return (*result, board['name'].partition(' / ')[0])
            return result

    def kris_edit_context_in(self, c, board_id, ti_id, kris_ids, parent_id):
        actor = self.require(c, 'read', board_id)
        self.active_board(c, board_id)
        row = c.execute('SELECT revision,kris_progress FROM redmine_links WHERE board_id=? AND issue_id=?',
                        (board_id, ti_id)).fetchone()
        progress = (json.loads(row['kris_progress']) or {}) if row else {}
        belongs_to_ti = parent_id and progress.get('parent_id') == parent_id and set(kris_ids).issubset(
            task.get('id') for task in progress.get('subtasks', ()))
        if not belongs_to_ti:
            raise ValueError('Связь с КРИС_ТИ изменилась. Откройте карточку ТИ заново.')
        return actor['role'], row['revision']

    def ti_editable_link_in(self, c, board_id, issue_id):
        board = c.execute('SELECT name,personal,archived FROM boards WHERE id=?', (board_id,)).fetchone()
        if not board or not self.project_board(board) or issue_id in self.archived_ti_in(c, board_id):
            raise ValueError('Изменение ТИ доступно на активной доске вне архива.')
        row = c.execute('''SELECT status,column_id,revision,issue_references,approvals,kris_progress FROM redmine_links
                           WHERE board_id=? AND issue_id=?''', (board_id, issue_id)).fetchone()
        if not row:
            raise ValueError('Карточка ТИ изменилась. Откройте её заново.')
        return row

    @staticmethod
    def kris_people_in(c):
        return [dict(user) for user in c.execute('''SELECT id,login,display_name FROM users
            WHERE restricted=0 ORDER BY display_name COLLATE NOCASE,login''')]

    @staticmethod
    def kris_projects_in(c):
        return [row[0] for row in c.execute("""SELECT DISTINCT substr(name, 1, instr(name, ' / ')-1) AS project
            FROM boards WHERE archived=0 AND personal=0 AND instr(name, ' / ')>1 ORDER BY project""")]

    def require_kris_project_settings(self, project, *, include_people=False):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'sync_integrations')
            if not c.execute("""SELECT 1 FROM boards WHERE archived=0 AND personal=0 AND instr(name, ' / ')>1
                                AND substr(name, 1, instr(name, ' / ')-1)=? LIMIT 1""", (project,)).fetchone():
                raise AccessDenied('Проект TeamSync больше недоступен.')
            if include_people:
                return {'project': project, 'board_name': '', 'people': self.kris_people_in(c)}

    def kris_creation_context(self, board_id, issue_id, *, include_people=False):
        with self.connection() as c:
            c.execute('BEGIN')
            return self.kris_creation_context_in(c, board_id, issue_id, include_people=include_people)

    def kris_creation_context_in(self, c, board_id, issue_id, *, include_people=False):
        self.require(c, 'sync_integrations', board_id)
        return self.kris_card_context_in(c, board_id, issue_id, include_people=include_people)

    def kris_card_context_in(self, c, board_id, issue_id, *, include_people=False):
        row = self.ti_editable_link_in(c, board_id, issue_id)
        name = c.execute('SELECT name FROM boards WHERE id=?', (board_id,)).fetchone()[0]
        parent_id = (json.loads(row['kris_progress']) or {}).get('parent_id')
        result = {'project': name.partition(' / ')[0], 'revision': row['revision'], 'parent_id': parent_id}
        if include_people:
            result['board_name'] = name.partition(' / ')[2]
            result['people'] = self.kris_people_in(c)
        return result

    def reserve_kris_parent(self, project_id, issue_id):
        return self.reserve_redmine_write(f'kris_parent_create:{project_id}:{issue_id}',
                                          'Другой участник уже создаёт КРИС_ТИ для этой задачи.')

    @contextlib.contextmanager
    def reserve_redmine_write(self, key, busy_message):
        token = uuid.uuid4().hex
        with self.exclusive(), self.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            if row and json.loads(row[0])['until'] > time.time():
                raise ValueError(busy_message)
            value = json.dumps({'token': token, 'until': time.time() + 600})
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, value))
            c.commit()
        try:
            yield
        finally:
            try:
                with self._exclusive(), self.connection() as c:
                    c.execute('DELETE FROM settings WHERE key=? AND value=?', (key, value))
                    c.commit()
            except (OSError, sqlite3.Error, Busy):
                logging.exception('Could not release the Redmine write reservation')

    def ti_status_target_in(self, c, board_id, issue_id, expected, column_id, column):
        row = self.ti_editable_link_in(c, board_id, issue_id)
        if (row['status'], row['column_id']) != expected:
            raise ValueError('Карточка ТИ изменилась. Откройте её заново.')
        if self.redmine_column(c, board_id, column) != column_id:
            raise ValueError('Колонки доски изменились. Откройте карточку заново.')
        return row

    def require_ti_status_target(self, board_id, issue_id, expected, column_id, column):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'create_task', board_id)
            self.ti_status_target_in(c, board_id, issue_id, expected, column_id, column)

    def save_ti_status(self, board_id, issue_id, expected, column_id, column, result, url, request_id):
        status, updated_at = result

        def apply(c, uid):
            row = self.ti_status_target_in(c, board_id, issue_id, expected, column_id, column)
            config = self.redmine_settings_in(c)
            columns = [entry['name'] for entry in self.columns_in(c, board_id)]
            if config is not None and (config['url'] != url or
                                       status_key(ti_column_name(status, config['statuses'], columns)) != status_key(column)):
                raise ValueError('Настройки Redmine изменились.')
            references = json.loads(row['issue_references'])
            if updated_at:
                references.setdefault('summary', {})['updated_at'] = updated_at
            c.execute('''UPDATE redmine_links SET status=?, column_id=?, issue_references=?, revision=revision+1
                         WHERE board_id=? AND issue_id=?''',
                      (status, column_id, json.dumps(references, ensure_ascii=False), board_id, issue_id))
            if row['column_id'] != column_id and status_key(column) == 'ти открыто':
                self.notify_ti_opened(c, board_id, issue_id)
            self.record_project_sync(c, board_id, 'ti')
            return row['revision'] + 1

        return self.write('redmine_ti_status', [board_id, issue_id, expected, column_id, column, result, url],
                          apply, request_id)

    def ti_approval_context(self, board_id, issue_id):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'create_task', board_id)
            return self.ti_editable_link_in(c, board_id, issue_id)['revision']

    def save_ti_approval(self, board_id, issue_id, revision, url, request_id):
        def apply(c, uid):
            row = self.ti_editable_link_in(c, board_id, issue_id)
            config = self.redmine_settings_in(c)
            if config is not None and config['url'] != url:
                raise ValueError('Настройки Redmine изменились.')
            if row['revision'] != revision:
                raise ValueError('Карточка ТИ изменилась. Откройте её заново.')
            approvals = json.loads(row['approvals'])
            for entry in approvals:
                if status_key(entry['department']) == 'цз':
                    entry['status'] = 'Да'
                    break
            else:
                approvals.append({'department': 'ЦЗ', 'status': 'Да'})
            c.execute('''UPDATE redmine_links SET approvals=?, revision=revision+1
                         WHERE board_id=? AND issue_id=?''',
                      (json.dumps(approvals, ensure_ascii=False), board_id, issue_id))
            self.record_project_sync(c, board_id, 'ti')
            return approvals, revision + 1

        return self.write('redmine_ti_approval', [board_id, issue_id, revision, url], apply, request_id)

    def require_ti_bug_link(self, board_id, issue_id):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'read', board_id)
            self.ti_editable_link_in(c, board_id, issue_id)

    def save_ti_bug_links(self, board_id, issue_id, revision, bugs, url, request_id):
        def apply(c, uid):
            row = self.ti_editable_link_in(c, board_id, issue_id)
            config = self.redmine_settings_in(c)
            if config is not None and config['url'] != url:
                raise ValueError('Настройки Redmine изменились.')
            if row['revision'] != revision:
                raise ValueError('Карточка ТИ изменилась. Откройте её заново.')
            references = json.loads(row['issue_references'])
            if references.get('bugs') != bugs:
                references['bugs'] = bugs
                c.execute('''UPDATE redmine_links SET issue_references=?,revision=revision+1
                             WHERE board_id=? AND issue_id=?''',
                          (json.dumps(references, ensure_ascii=False), board_id, issue_id))
                self.record_project_sync(c, board_id, 'ti')

        return self.write('redmine_ti_bug_links', [board_id, issue_id, revision, bugs, url], apply, request_id)

    def board_task_id(self, board_id, number):
        with self.connection() as c:
            self.require(c, 'read', board_id)
            self.active_board(c, board_id)
            row = c.execute('SELECT id FROM tasks WHERE board_id=? AND number=?', (board_id, number)).fetchone()
            if row is None:
                raise ValueError('На этой доске нет задачи с таким номером.')
            return row['id']

    def save_kris_progress(self, board_id, ti_id, revision, progress, request_id=None):
        def apply(c, uid):
            updated = bool(c.execute('''UPDATE redmine_links SET kris_progress=?, revision=revision+1
                                     WHERE board_id=? AND issue_id=? AND revision=?''',
                                  (json.dumps(progress), board_id, ti_id, revision)).rowcount)
            if updated:
                self.record_project_sync(c, board_id, 'ti')
            return updated

        return self.write('redmine_kris_progress', [board_id, ti_id, revision, progress], apply, request_id)

    @staticmethod
    def redmine_entry(row, basis_project):
        references = json.loads(row['issue_references'])
        if 'bugs' in references:
            references['bugs'] = bug_reference_values(references['bugs'])
        if references.get('basis_project') != basis_project:
            references.pop('basis_statuses', None)
        return dict(row, approvals=json.loads(row['approvals']), issue_references=references,
                    kris_progress=json.loads(row['kris_progress']))

    @staticmethod
    def redmine_column(c, board_id, name):
        matches = [column['id'] for column in Store.columns_in(c, board_id)
                   if status_key(column['name']) == status_key(name)]
        if len(matches) != 1:
            raise ValueError('На доске должна быть ровно одна колонка «{}» для этого статуса Redmine'.format(name))
        return matches[0]

    def notify_ti_opened(self, c, board_id, issue_id):
        row = c.execute('SELECT tracker_name,kris_progress,issue_references FROM redmine_links'
                        ' WHERE board_id=? AND issue_id=?', (board_id, issue_id)).fetchone()
        references = json.loads(row['issue_references'])
        people = references.get('ti_responsible') or []
        if not people:
            return
        users = c.execute('SELECT id,login,display_name,role,restricted FROM users').fetchall()
        recipients = set()
        for person in people:
            login = status_key(person.get('login') or '')
            matches = [user for user in users if login and status_key(user['login']) == login]
            if not matches:
                name = sorted(status_key(person.get('name') or '').split())
                if len(name) >= 2:
                    matches = [user for user in users if sorted(status_key(user['display_name']).split()) == name]
            if len(matches) == 1 and not matches[0]['restricted']:
                recipients.add(matches[0]['id'])
        label = issue_label(row['tracker_name'], issue_id, json.loads(row['kris_progress']), references=references)
        c.executemany('INSERT INTO ti_open_notifications(board_id,issue_id,user_id,label,created_at)'
                      ' SELECT :board,:issue,u.id,:label,:created FROM users u JOIN boards b ON b.id=:board'
                      ' WHERE u.id=:uid AND (' + self.board_visibility('u.id', 'u.role') + ')',
                      ({'board': board_id, 'issue': issue_id, 'label': label, 'created': now(), 'uid': uid}
                       for uid in recipients))

    @staticmethod
    def insert_redmine_link(c, board_id, issue_id, title, status, column_id, tracker_name, approvals, references, progress, source):
        return c.execute('''INSERT OR IGNORE INTO redmine_links
                            (board_id,issue_id,title,status,column_id,tracker_name,approvals,issue_references,kris_progress,source)
                            VALUES(?,?,?,?,?,?,?,?,?,?)''',
                         (board_id, issue_id, title, status, column_id, tracker_name,
                          json.dumps(approvals, ensure_ascii=False),
                          json.dumps(references, ensure_ascii=False), json.dumps(progress), source)).rowcount

    def link_redmine_issue(self, board_id, issue_id, title, status, target_column, request_id=None, *,
                           tracker_name='', approvals=(), issue_references=None, kris_progress=None):
        if type(issue_id) is not int or not 0 < issue_id <= 2**63 - 1:
            raise ValueError('Введите положительный номер задачи Redmine')

        def apply(c, uid):
            column_id = self.redmine_column(c, board_id, target_column)
            if not self.insert_redmine_link(c, board_id, issue_id, title, status, column_id, tracker_name, approvals,
                                            issue_references or {}, kris_progress, 'manual'):
                raise ValueError('Задача Redmine #{} уже добавлена на эту доску'.format(issue_id))
            if status_key(target_column) == 'ти открыто':
                self.notify_ti_opened(c, board_id, issue_id)
            self.record_project_sync(c, board_id, 'ti')
            return True

        return self.write('redmine_link',
                          [board_id, issue_id, title, status, target_column, tracker_name, approvals, issue_references, kris_progress],
                          apply, request_id)

    def unlink_redmine_issue(self, board_id, issue_id, revision, request_id=None):
        def apply(c, uid):
            if issue_id in self.archived_ti_in(c, board_id):
                raise ValueError('Сначала восстановите ТИ из архива.')
            row = c.execute('SELECT source, revision FROM redmine_links WHERE board_id=? AND issue_id=?',
                            (board_id, issue_id)).fetchone()
            if not row:
                return False
            if row['source'] == 'sppi':
                raise ValueError('Карточка добавлена выгрузкой из СППИ.')
            if row['revision'] != revision:
                raise ValueError('Данные карточки изменились. Обновите доску и повторите действие.')
            c.execute('DELETE FROM redmine_links WHERE board_id=? AND issue_id=?', (board_id, issue_id))
            return True

        return self.write('redmine_unlink', [board_id, issue_id, revision], apply, request_id)

    def update_redmine_tasks(self, board_id, updates, *, sppi_project=None, request_id=None):
        def apply(c, uid):
            if any(revision is None for _, revision, *_ in updates):
                self.require(c, 'sync_integrations', board_id)
                if not sppi_project:
                    raise ValueError('Проект СППИ изменился. Обновите доску повторно.')
            if sppi_project is not None and self.redmine_sppi_project_in(c, board_id) != sppi_project:
                raise ValueError('Проект СППИ изменился. Обновите доску повторно.')
            errors = []
            updated = False
            archived = self.archived_ti_in(c, board_id)
            for issue_id, revision, title, status, target_column, tracker_name, approvals, references, progress in updates:
                if issue_id in archived:
                    continue
                try:
                    column_id = self.redmine_column(c, board_id, target_column)
                except ValueError as error:
                    errors.append(f'#{issue_id} (статус Redmine «{status}»): {error}')
                    continue
                opened = status_key(target_column) == 'ти открыто'
                if revision is None:
                    inserted = self.insert_redmine_link(c, board_id, issue_id, title, status, column_id, tracker_name,
                                                        approvals, references, progress, 'sppi')
                    updated = bool(inserted) or updated
                    if inserted and opened:
                        self.notify_ti_opened(c, board_id, issue_id)
                    continue
                previous = c.execute('SELECT column_id FROM redmine_links WHERE board_id=? AND issue_id=?',
                                     (board_id, issue_id)).fetchone() if opened else None
                if not c.execute('''UPDATE redmine_links SET title=?, status=?, column_id=?, revision=revision+1,
                                     tracker_name=COALESCE(NULLIF(?,''), tracker_name), approvals=?, issue_references=?,
                                     kris_progress=?
                                     WHERE board_id=? AND issue_id=? AND revision=?''',
                                 (title, status, column_id, tracker_name, json.dumps(approvals, ensure_ascii=False),
                                  json.dumps(references, ensure_ascii=False), json.dumps(progress),
                                  board_id, issue_id, revision)).rowcount:
                    errors.append('#{}: карточка уже обновлена другим пользователем'.format(issue_id))
                else:
                    updated = True
                    if previous is not None and previous['column_id'] != column_id:
                        self.notify_ti_opened(c, board_id, issue_id)
            if updated:
                self.record_project_sync(c, board_id, 'ti')
            return errors

        return self.write('redmine_refresh', [board_id, updates, sppi_project], apply, request_id)

    @staticmethod
    def project_board(board):
        return not board['personal'] and not board['archived'] and ' / ' in board['name']

    @staticmethod
    def record_project_sync(c, board_id, source):
        c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (f'project_sync:{source}:{board_id}', now()))

    def save_redmine_summary(self, board_id, board_name, source, records, *, expected_url=None):
        def apply(c, uid):
            name = c.execute('SELECT name FROM boards WHERE id=?', (board_id,)).fetchone()[0]
            if name != board_name or self.redmine_sppi_project_in(c, board_id) != source:
                raise ValueError('Проект СППИ изменился. Повторите выгрузку.')
            redmine_url = (self.redmine_settings_in(c) or {}).get('url')
            if expected_url is not None and redmine_url is not None and expected_url != redmine_url:
                raise ValueError('Адрес Redmine изменился. Повторите выгрузку.')
            snapshot = {'board_name': name, 'source': source, 'url': redmine_url, 'records': records}
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',
                      (f'redmine_summary:{board_id}', json.dumps(snapshot, ensure_ascii=False)))
            return True

        return self.write('redmine_summary', [board_id, board_name, source, records, expected_url], apply)

    def project_summary_data(self, board_id, employees):
        def merge(records, key, candidate):
            previous = records.get(key)
            if previous is None or (candidate.get('updated_at') or '') >= (previous.get('updated_at') or ''):
                records[key] = dict(candidate, created_at=candidate.get('created_at') or (previous or {}).get('created_at'))
            elif not previous.get('created_at') and candidate.get('created_at'):
                previous['created_at'] = candidate['created_at']

        with self.connection() as c:
            c.execute('BEGIN')
            actor = self.require(c, 'read', board_id)
            board = c.execute('SELECT name,personal,archived FROM boards WHERE id=?', (board_id,)).fetchone()
            if not board or not self.project_board(board):
                raise AccessDenied('Сводка доступна только для активной проектной доски.')
            project = board['name'].partition(' / ')[0]
            boards = {row['id']: row['name'] for row in self.visible_boards(c, actor)
                      if self.project_board(row) and row['name'].partition(' / ')[0] == project}
            timezone = c.execute("SELECT value FROM settings WHERE key='timezone'").fetchone()
            timezone = timezone[0] if timezone else 'UTC'
            configuration = self.bugzilla_settings_in(c)
            redmine_url = (self.redmine_settings_in(c) or {}).get('url')
            keys = [f'{kind}:{bid}' for bid in boards for kind in ('redmine_summary', 'redmine_sppi_project', 'bugzilla_cards')]
            params = ','.join('?' for _ in keys)
            values = dict(c.execute('SELECT key,value FROM settings WHERE key IN (' + params + ')', keys))
            default = c.execute("SELECT value FROM settings WHERE key='redmine_sppi_project'").fetchone()
            ti, bugs = {}, {}
            for bid, name in boards.items():
                redmine_snapshot = json.loads(values.get(f'redmine_summary:{bid}', '{}'))
                source = values.get(f'redmine_sppi_project:{bid}', default[0] if default else '')
                if (redmine_snapshot.get('board_name'), redmine_snapshot.get('source'), redmine_snapshot.get('url')) == (name, source, redmine_url):
                    for key, record in redmine_snapshot['records'].items():
                        merge(ti, key, record)
                bug_snapshot = json.loads(values.get(f'bugzilla_cards:{bid}', '{}'))
                if bug_snapshot.get('config') == configuration and bug_snapshot.get('board_name', name) == name:
                    for key, card in bug_snapshot['cards'].items():
                        merge(bugs, key, bugzilla.summary_fields(card))
                    for key, record in bug_snapshot.get('summary', {}).items():
                        merge(bugs, key, record)
            params = ','.join('?' for _ in boards)
            links = c.execute('SELECT issue_id,status,issue_references FROM redmine_links WHERE board_id IN ('
                              + params + ') ORDER BY board_id,issue_id', tuple(boards))
            for link in links:
                metadata = json.loads(link['issue_references']).get('summary', {})
                merge(ti, str(link['issue_id']), dict(metadata, status=link['status']))
        return timezone, ti.values(), list(bugzilla.summary_employee_bugs(bugs.values(), employees, configuration['domain']))

    def bug_report_context(self, board_id, config):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'read', board_id)
            board = c.execute('SELECT name,personal,archived FROM boards WHERE id=?', (board_id,)).fetchone()
            if not board or not self.project_board(board) or self.bugzilla_settings_in(c) != config:
                raise AccessDenied('Проект или настройки Bugzilla изменились.')
            zone = c.execute("SELECT value FROM settings WHERE key='timezone'").fetchone()
            return board['name'].partition(' / ')[0], zone[0] if zone else 'UTC'

    @staticmethod
    def linked_bug_ids(entries):
        return {number for entry in entries
                for value in bug_reference_values(json.loads(entry['issue_references']).get('bugs'))
                for number in bugzilla.reference_ids(value)}

    def unlinked_ti_bug_index(self, bugs, entries):
        index = {}
        for number in bugs.keys() - self.linked_bug_ids(entries):
            for key in bugzilla.release_ti_keys(bugs[number]):
                index.setdefault(key, set()).add(number)
        return index

    def board_linked_bug_ids(self, board_id):
        with self.connection() as c:
            c.execute('BEGIN')
            self.require(c, 'read', board_id)
            self.active_board(c, board_id)
            return self.linked_bug_ids(c.execute('SELECT issue_references FROM redmine_links WHERE board_id=?',
                                                 (board_id,))) - {''}

    def board_snapshot(self, board_id, filters, view):
        with self.connection() as c:
            c.execute('BEGIN')
            actor = self.actor(c)
            boards = self.visible_boards(c, actor)
            ids = [b['id'] for b in boards]
            selected = board_id if board_id in ids else next(iter(ids), None)
            columns = self.columns_in(c, selected)
            catalogs = self.catalogs_in(c, selected, actor)
            catalogs['manageable_project_boards'] = [b['id'] for b in boards if self.project_board(b)
                                                     and self.can_manage_board(actor, b)]
            profile_avatar = dict(c.execute(AVATAR_IMAGES + '(?)', (actor['id'],))).get(self.login)
            catalogs['profile'] = actor['display_name'], profile_avatar
            catalogs['redmine'] = self.redmine_settings_in(c)
            catalogs['bugzilla'] = self.bugzilla_settings_in(c)
            catalogs['auto_refresh_minutes'] = self.auto_refresh_minutes_in(c)
            if catalogs['permissions']['sync_integrations'] or catalogs['permissions']['kris_delegated']:
                catalogs['kris_projects'] = self.kris_projects_in(c)
            board = next((b for b in boards if b['id'] == selected), None)
            if board and self.project_board(board) and view not in ('personal', 'uot'):
                catalogs['project_sync'] = {key.split(':')[1]: stamp for key, stamp in c.execute(
                    'SELECT key,value FROM settings WHERE key IN (?,?,?)',
                    tuple(f'project_sync:{source}:{selected}' for source in ('ti', 'id', 'bugs')))}
            bug_snapshot = None
            if board and self.project_board(board) and view in ('board', 'bugs', 'identification', 'project_summary'):
                bug_snapshot = self.bugzilla_cards_in(c, selected, catalogs['bugzilla'])
                catalogs['bugzilla_count'] = len(bug_snapshot['cards']) if bug_snapshot is not None else None
            tasks, totals, personal = [], {}, []
            if view == 'personal':
                personal = self.cards_in(c, None, {'assignee': self.login}, actor)
            elif view == 'uot':
                project, updated = self.uot_config_in(c)
                sector_head = self.uot_sector_head_in(c, actor)
                personal = {'project': project, 'updated': updated, 'sector_head': sector_head,
                            'tasks': self.uot_cards_in(c, actor, sector_head)}
            elif view == 'project_summary':
                pass
            elif view == 'identification' and selected is not None:
                board = next(b for b in boards if b['id'] == selected)
                if self.project_board(board):
                    catalogs['identification_project'] = self.redmine_basis_project_in(c, selected)
                    tasks = self.identification_in(c, board, actor)
            elif view == 'bugs' and selected is not None:
                tasks = bug_snapshot
                if tasks is not None:
                    tasks['updated'] = catalogs.get('project_sync', {}).get('bugs')
                catalogs['linked_bug_ids'] = self.linked_bug_ids(c.execute(
                    'SELECT issue_references FROM redmine_links WHERE board_id=?', (selected,)))
            elif selected is not None:
                board = next(b for b in boards if b['id'] == selected)
                tasks = self.cards_in(c, selected, {} if view == 'statistics' else filters)
                if view == 'board':
                    if any(filters.values()):
                        totals = dict(c.execute('''SELECT column_id,COUNT(*) FROM tasks
                            WHERE board_id=? AND archived=? GROUP BY column_id''',
                                                (selected, bool(filters.get('archived')))))
                    else:
                        for task in tasks:
                            key = task['column_id']
                            totals[key] = totals.get(key, 0) + 1
                if view in ('board', 'list') and self.project_board(board):
                    query = (filters.get('query') or '').casefold()
                    basis_project = self.redmine_basis_project_in(c, selected)
                    bugs = bug_snapshot['cards'] if bug_snapshot else {}
                    column_names = {column['id']: column['name'] for column in columns}
                    today = dt.date.today()
                    entries = c.execute('SELECT * FROM redmine_links WHERE board_id=? ORDER BY issue_id',
                                        (selected,)).fetchall()
                    archived_ti = self.archived_ti_in(c, selected)
                    uot_index = self.ti_uot_index(c, actor) if entries and view == 'board' else {}
                    c.rollback()
                    archive_view = bool(filters.get('archived'))
                    hidden_details = {column['id'] for column in columns if not column.get('show_ti_details', True)}
                    unlinked = self.unlinked_ti_bug_index(bugs, entries) if bugs else {}
                    redmine_cards = []
                    ti_people, ti_departments = set(), set()
                    for entry in entries:
                        if (entry['issue_id'] in archived_ti) != archive_view:
                            continue
                        col = entry['column_id']
                        totals[col] = totals.get(col, 0) + 1
                        card = self.redmine_entry(entry, basis_project)
                        people = {person['name'] for person in card['issue_references'].get('ti_responsible', [])}
                        departments = {approval['department'] for approval in card['approvals']}
                        ti_people.update(people)
                        ti_departments.update(departments)
                        assignee, label = filters.get('assignee'), filters.get('label')
                        if (assignee and assignee not in {'redmine:' + person for person in people}
                                or label and label not in {'redmine:' + department for department in departments}
                                or filters.get('priority') or filters.get('overdue') or filters.get('due_from')
                                or filters.get('due_to') or filters.get('unassigned') and people):
                            continue
                        if query:
                            tracker = issue_label(entry['tracker_name'], entry['issue_id'])
                            label = issue_label(entry['tracker_name'], entry['issue_id'], card['kris_progress'])
                            number = card['issue_references'].get('ti_number', '')
                            suffix = ' #{} {}'.format(entry['issue_id'], entry['title'])
                            if not any(query in (name + suffix).casefold() for name in (number, label, tracker)):
                                continue
                        card['linked_bugs'] = [value for value in card['issue_references'].get('bugs', [])
                                               if bugs and bugzilla.reference_ids(value) & bugs.keys()]
                        if view == 'board':
                            self.ti_bug_info_in(card, bug_snapshot, column_names, today, unlinked)
                            if uot_index:
                                card['uot_tasks'] = uot_index.get(self.ti_uot_key(card), [])
                        redmine_cards.append(dict(card, id=-entry['issue_id'], redmine_id=entry['issue_id'],
                                                  number=entry['issue_id'], version=entry['revision'], archived=archive_view,
                                                  show_ti_details=col not in hidden_details,
                                                  assignees=[], assignee_names=sorted(people), labels=sorted(departments), due_date=None,
                                                  completed_at=None, priority='Обычный', unread_count=0))
                    tasks.extend(sorted(redmine_cards, key=ti_sort_key))
                    catalogs['ti_filters'] = sorted(ti_people, key=str.casefold), sorted(ti_departments, key=str.casefold)
            return boards, selected, columns, tasks, totals, catalogs, personal

    def card_details(self, task_id):
        with self.connection() as c:
            c.execute('BEGIN')
            row = self.task_row(c, task_id)
            self.active_board(c, row['board_id'])
            return {'description': row['description'], 'version': row['version'],
                    'checklist': [dict(r) for r in c.execute(
                        'SELECT text,done FROM checklist_items WHERE task_id=? ORDER BY position', (task_id,))]}

    def task_context(self, task_id):
        with self.connection() as c:
            c.execute('BEGIN')
            task = self.detail_in(c, task_id)
            self.active_board(c, task['board_id'])
            return task, self.columns_in(c, task['board_id'])

    def update_card(self, task, request_id=None):
        fields = ('id', 'board_id', 'version', 'column_id', 'position', 'archived')
        return self.save_task({key: task[key] for key in fields}, request_id, card_only=True)

    def save_task(self, data, request_id=None, card_only=False):
        data = dict(data)
        data.pop('avatars', None)
        if not card_only and not data.get('title', '').strip():
            raise ValueError('Введите название задачи')
        if data.get('due_date'):
            dt.date.fromisoformat(data['due_date'])
        if data.get('priority', 'Обычный') not in ['Низкий', 'Обычный', 'Высокий', 'Срочный']:
            raise ValueError('Неизвестный приоритет')
        def apply(c, uid):
            changes_to_save = data
            bid = data['board_id']
            board = c.execute('SELECT personal,owner_id FROM boards WHERE id=?', (bid,)).fetchone()
            self.active_board(c, bid)
            old = self.detail_in(c, data['id']) if data.get('id') else None
            if old and (old['board_id'] != bid or old['version'] != data.get('version')):
                raise Conflict(old)
            if card_only:
                changes_to_save = dict(old, **data)
            col = c.execute('SELECT * FROM columns WHERE id=? AND board_id=?', (changes_to_save['column_id'], bid)).fetchone()
            if not col:
                raise ValueError('Колонка не принадлежит доске')
            position = changes_to_save.get('position')
            if position is None:
                position = old['position'] if old and old['column_id'] == col['id'] else c.execute('SELECT COALESCE(MAX(position),0)+1024 FROM tasks WHERE column_id=?', (col['id'],)).fetchone()[0]
            completed = (old['completed_at'] if old else None) or now() if col['is_done'] else None
            values = (changes_to_save['column_id'], changes_to_save['title'].strip(), changes_to_save.get('description', ''), changes_to_save.get('priority', 'Обычный'), changes_to_save.get('due_date') or None, position, now(), completed, int(changes_to_save.get('archived', False)))
            if old:
                tid = old['id']
                c.execute('UPDATE tasks SET column_id=?,title=?,description=?,priority=?,due_date=?,position=?,updated_at=?,completed_at=?,archived=?,version=version+1 WHERE id=?', values + (tid,))
            else:
                number = c.execute('SELECT COALESCE(MAX(number),0)+1 FROM tasks WHERE board_id=?', (bid,)).fetchone()[0]
                tid = self.next_row_id(c, 'tasks')
                c.execute('INSERT INTO tasks(id,column_id,title,description,priority,due_date,position,updated_at,completed_at,archived,board_id,number,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)', (tid,) + values + (bid, number, now()))
            if not card_only:
                c.execute('DELETE FROM task_assignees WHERE task_id=?', (tid,))
                for name in sorted(set(changes_to_save.get('assignees', []))):
                    person = c.execute('SELECT * FROM users WHERE login=?', (name,)).fetchone()
                    if not person:
                        raise ValueError('Сначала добавьте исполнителя в справочник сотрудников')
                    if board['personal'] and person['id'] != board['owner_id']:
                        raise AccessDenied('На личной доске исполнителем может быть только её владелец')
                    if person['role'] != 'admin' and not c.execute('SELECT 1 FROM board_members WHERE board_id=? AND user_id=?', (bid, person['id'])).fetchone() and c.execute('SELECT owner_id FROM boards WHERE id=?', (bid,)).fetchone()[0] != person['id']:
                        raise ValueError('Исполнителю необходимо выдать доступ к доске')
                    c.execute('INSERT INTO task_assignees VALUES(?,?)', (tid, person['id']))
                c.execute('DELETE FROM task_labels WHERE task_id=?', (tid,))
                for name in sorted(set(changes_to_save.get('labels', []))):
                    if name.strip():
                        if not c.execute('SELECT 1 FROM labels WHERE board_id=? AND name=?', (bid, name.strip())).fetchone():
                            if c.execute('SELECT 1 FROM retired_labels WHERE board_id=? AND name=?', (bid, name.strip())).fetchone():
                                raise ValueError('Метка удалена или переименована. Обновите форму задачи.')
                            self.require(c, 'manage', bid)
                        c.execute('INSERT OR IGNORE INTO labels(id,board_id,name) VALUES(?,?,?)', (self.next_label_id(c), bid, name.strip()))
                        lid = c.execute('SELECT id FROM labels WHERE board_id=? AND name=?', (bid, name.strip())).fetchone()[0]
                        c.execute('INSERT INTO task_labels VALUES(?,?)', (tid, lid))
                c.execute('DELETE FROM checklist_items WHERE task_id=?', (tid,))
                for i, item in enumerate(changes_to_save.get('checklist', [])):
                    if item['text'].strip():
                        c.execute('INSERT INTO checklist_items(id,task_id,text,done,position) VALUES(?,?,?,?,?)',
                                  (self.next_row_id(c, 'checklist_items'), tid, item['text'], int(item['done']), i))
            current = self.detail_in(c, tid)
            fields = ['title', 'description', 'column_id', 'position', 'priority', 'due_date', 'completed_at', 'archived', 'assignees', 'labels', 'checklist']
            changes = {k: [old[k] if old else None, current[k]] for k in fields if not old or old[k] != current[k]}
            self.history(c, tid, uid, 'Изменение' if old else 'Создание', changes)
            return {'id': tid, 'version': current['version']}
        return self.write('card_task' if card_only else 'task', data, apply, request_id)

    def comment(self, task_id, text, request_id=None):
        if not text.strip():
            raise ValueError('Введите комментарий')
        def apply(c, uid):
            d = self.detail_in(c, task_id)
            self.active_board(c, d['board_id'])
            cid = self.next_row_id(c, 'comments')
            c.execute('INSERT INTO comments(id,task_id,user_id,body,created_at) VALUES(?,?,?,?,?)',
                      (cid, task_id, uid, text.strip(), now()))
            self.history(c, task_id, uid, 'Комментарий', {'text': text.strip()})
            return cid
        return self.write('comment', [task_id, text], apply, request_id)

    def attach(self, task_id, source, request_id=None):
        source = Path(source)
        request_id = request_id or uuid.uuid4().hex
        internal = hashlib.sha256(request_id.encode()).hexdigest()
        def apply(c, uid):
            d = self.detail_in(c, task_id)
            self.active_board(c, d['board_id'])
            target = self.folder / 'attachments' / internal
            temp = target.with_suffix('.partial')
            try:
                digest = hashlib.sha256()
                size = 0
                with source.open('rb') as src, temp.open('xb') as dst:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        dst.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                    dst.flush()
                    os.fsync(dst.fileno())
                os.replace(str(temp), str(target))
                aid = self.next_row_id(c, 'attachments')
                c.execute('INSERT INTO attachments(id,task_id,user_id,original_name,stored_name,size,sha256,created_at) VALUES(?,?,?,?,?,?,?,?)',
                          (aid, task_id, uid, source.name, internal, size, digest.hexdigest(), now()))
                self.history(c, task_id, uid, 'Вложение', {'name': source.name, 'sha256': digest.hexdigest()})
                return aid
            finally:
                if temp.exists():
                    temp.unlink()
        return self.write('attachment', [task_id, str(source)], apply, request_id)

    def download(self, attachment_id, destination):
        with self.connection() as c:
            self.actor(c)
            r = c.execute('SELECT * FROM attachments WHERE id=?', (attachment_id,)).fetchone()
            if not r:
                raise FileNotFoundError('Вложение отсутствует в базе')
            self.detail_in(c, r['task_id'])
            source = self.folder / 'attachments' / r['stored_name']
            digest = hashlib.sha256()
            dest = Path(destination)
            created = False
            try:
                with source.open('rb') as src, dest.open('xb') as dst:
                    created = True
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        digest.update(chunk)
                        dst.write(chunk)
                if digest.hexdigest() != r['sha256']:
                    raise IOError('Контрольная сумма вложения не совпадает')
            except BaseException:
                if created:
                    dest.unlink(missing_ok=True)
                raise
        return str(dest)

    def backup(self, destination, retention=14):
        if retention < 1:
            raise ValueError('Срок хранения должен быть положительным')
        root = Path(destination).absolute()
        if root == self.folder or self.folder in root.parents:
            raise ValueError('Резервные копии должны находиться вне рабочей папки данных')
        root.mkdir(parents=True, exist_ok=True)
        target = root / ('kanban-' + dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8])
        with self.exclusive(), self.connection() as c:
            self.require(c, 'admin')
            target.mkdir()
            with sqlite3.connect(str(target / 'kanban.db')) as dest:
                c.backup(dest)
                if dest.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or dest.execute('PRAGMA foreign_key_check').fetchall():
                    raise IOError('Проверка резервной базы не пройдена')
                for data, size, digest in dest.execute(
                        'SELECT image_png,size,sha256 FROM team_stickers WHERE image_png IS NOT NULL'):
                    self.checked_sticker(data, size, digest)
            (target / 'attachments').mkdir()
            manifest = {}
            for r in c.execute('SELECT stored_name,sha256 FROM attachments UNION ALL '
                               'SELECT stored_name,sha256 FROM team_stickers WHERE image_png IS NULL'):
                name = r['stored_name']
                shutil.copyfile(str(self.folder / 'attachments' / name), str(target / 'attachments' / name))
                digest = hashlib.sha256((target / 'attachments' / name).read_bytes()).hexdigest()
                if digest != r['sha256']:
                    raise IOError('Повреждено вложение: ' + name)
                manifest[name] = digest
            (target / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
            (target / 'VERIFIED').write_text(now(), encoding='utf-8')
        cutoff = time.time() - retention * 86400
        for old in root.glob('kanban-*'):
            if old.is_dir() and (old / 'VERIFIED').is_file() and old.stat().st_mtime < cutoff:
                shutil.rmtree(str(old))
        return str(target)
