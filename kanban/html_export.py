"""Export the current user's working boards to a standalone HTML file."""

import base64
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile

from .store import SCHEMA_VERSION, Store

ROOT = Path(__file__).resolve().parent.parent
PROTOTYPE = ROOT / 'html-prototype'


CARD_FIELDS = ('number', 'title', 'due_date', 'priority', 'completed_at', 'assignee_names',
               'labels', 'check_total', 'check_done', 'comment_count', 'attachment_count')


def shared_html_path(database, login):
    account = hashlib.sha256(login.encode('utf-8')).hexdigest()[:24]
    return database.parent / 'html' / account / 'boards.html'


class ReadonlyBoards(Store):
    def __init__(self, path, login):
        self.db = path
        self.login = login

    def connection(self):
        uri = self.db.as_uri()
        if not uri.startswith('file:///'):
            uri = 'file:////' + uri.removeprefix('file://')
        connection = sqlite3.connect(uri + '?mode=ro', uri=True)
        connection.row_factory = sqlite3.Row
        return closing(connection)

    def read(self):
        with self.connection() as connection:
            connection.execute('BEGIN')
            version = connection.execute('PRAGMA user_version').fetchone()[0]
            if not 15 <= version <= SCHEMA_VERSION:
                raise ValueError(f'Версия базы v{version}. Для выгрузки нужна база TeamSync v15–v{SCHEMA_VERSION}.')
            actor = self.actor(connection)
            boards = []
            for board in self.visible_boards(connection, actor):
                if board['personal'] or self.project_board(board):
                    continue
                columns = self.columns_in(connection, board['id'])
                by_column = {column['id']: [] for column in columns}
                for task in self.cards_in(connection, board['id'], {}):
                    by_column[task['column_id']].append({key: task[key] for key in CARD_FIELDS})
                boards.append({
                    'name': board['name'],
                    'columns': [{'name': column['name'], 'limit': column['wip_limit'], 'cards': by_column[column['id']]}
                                for column in columns],
                })
            return actor['display_name'], boards


def export_work_boards(database, login, output):
    name, boards = ReadonlyBoards(database, login).read()
    logo = base64.b64encode((ROOT / 'kanban/assets/teamsync-logo.png').read_bytes()).decode('ascii')
    data = {'name': name, 'generated': datetime.now().astimezone().isoformat(timespec='seconds'),
            'logo': logo, 'boards': boards}
    template = (PROTOTYPE / 'index.html').read_text(encoding='utf-8')
    start, body = template.split('<!-- sqlite-embedded:start -->', 1)
    _, end = body.split('<!-- sqlite-embedded:end -->', 1)
    template = start + end
    marker = '<script id="board-data" type="application/json">'
    start, body = template.split(marker, 1)
    _, end = body.split('</script>', 1)
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')

    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=output.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(start + marker + payload + '</script>' + end)
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return len(boards)
