"""Optional command-line entry point for the standalone HTML export."""

import argparse
import getpass
from pathlib import Path
import sqlite3
import sys

PROTOTYPE = Path(__file__).resolve().parent
ROOT = PROTOTYPE.parent
sys.path.insert(0, str(ROOT))

from kanban.html_export import export_work_boards, shared_html_path
from kanban.installation import load_folder


def main():
    parser = argparse.ArgumentParser(description='Выгрузка рабочих досок TeamSync в автономный HTML')
    parser.add_argument('--db', type=Path, help='Путь к kanban.db или к папке с базой')
    parser.add_argument('--output', type=Path, help='Путь к готовому HTML. По умолчанию сохраняется рядом с базой.')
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
        database = database.resolve(strict=True)
        login = getpass.getuser()
        output = args.output.resolve() if args.output else shared_html_path(database, login)
        if output.suffix.lower() != '.html' or output == (PROTOTYPE / 'index.html').resolve():
            raise ValueError('Выберите отдельный HTML-файл для результата, например boards.html.')
        count = export_work_boards(database, login, output)
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f'{error}\n')
    print(f'Рабочих досок: {count}\nФайл: {output}')


if __name__ == '__main__':
    main()
