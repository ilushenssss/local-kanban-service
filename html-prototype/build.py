"""Export the current user's working boards to a standalone HTML file."""

import argparse
import base64
from contextlib import closing
from datetime import datetime
import getpass
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

PROTOTYPE = Path(__file__).resolve().parent
ROOT = PROTOTYPE.parent
sys.path.insert(0, str(ROOT))

from kanban.installation import load_folder
from kanban.store import SCHEMA_VERSION, Store


CARD_FIELDS = ('number', 'title', 'due_date', 'priority', 'completed_at', 'assignee_names',
               'labels', 'check_total', 'check_done', 'comment_count', 'attachment_count')


class ReadonlyBoards(Store):
    def __init__(self, path):
        self.db = path
        self.login = getpass.getuser()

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
            if version != SCHEMA_VERSION:
                raise ValueError(f'Версия базы v{version}. Для выгрузки нужна база TeamSync v{SCHEMA_VERSION}.')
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


def build(path, output):
    name, boards = ReadonlyBoards(path).read()
    logo = base64.b64encode((ROOT / 'kanban/assets/teamsync-logo.png').read_bytes()).decode('ascii')
    data = {'name': name, 'generated': datetime.now().astimezone().isoformat(timespec='seconds'),
            'logo': logo, 'boards': boards}
    template = (PROTOTYPE / 'index.html').read_text(encoding='utf-8')
    marker = '<script id="board-data" type="application/json">'
    start, body = template.split(marker, 1)
    _, end = body.split('</script>', 1)
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')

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


def main():
    parser = argparse.ArgumentParser(description='Выгрузка рабочих досок TeamSync в автономный HTML')
    parser.add_argument('--db', type=Path, help='Путь к kanban.db или к папке с базой')
    parser.add_argument('--output', type=Path, default=PROTOTYPE / 'boards.html', help='Путь к готовому HTML')
    args = parser.parse_args()
    try:
        database = args.db
        if database is None:
            folder = load_folder(ROOT)
            if not folder:
                raise ValueError('Укажите путь к базе через --db.')
            database = Path(folder)
        if database.is_dir():
            database /= 'kanban.db'
        output = args.output.resolve()
        if output.suffix.lower() != '.html' or output == (PROTOTYPE / 'index.html').resolve():
            raise ValueError('Выберите отдельный HTML-файл для результата, например boards.html.')
        count = build(database.resolve(strict=True), output)
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f'{error}\n')
    print(f'Рабочих досок: {count}\nФайл: {output}')


if __name__ == '__main__':
    main()
