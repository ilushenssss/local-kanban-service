import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from kanban.store import AccessRestricted, Store


class HtmlExportTest(unittest.TestCase):
    def test_exports_only_visible_work_boards_without_writing_to_sqlite(self):
        script = Path(__file__).resolve().parents[1] / 'html-prototype/build.py'
        with patch('sys.path', list(sys.path)):
            build = runpy.run_path(str(script))['build']
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            admin = Store(folder, 'admin')
            admin.initialize_admin('admin')
            user_id = admin.save_user('employee', 'Сотрудник')
            user = Store(folder, 'employee')
            board = admin.board_action('Рабочая', column_names=['В работе', 'Готово'])
            user.board_action('Личная', personal=True)
            project = admin.board_action('Проект / Версия')
            admin.board_action('Чужая')
            for shared in (board, project):
                admin.set_board_access(shared, [user_id], admin.profile()['id'])
            title = 'Задача </script>'
            admin.save_task({'board_id': board, 'column_id': admin.columns(board)[0]['id'], 'title': title})
            admin.save_task({'board_id': board, 'column_id': admin.columns(board)[0]['id'],
                             'title': 'Архивная задача', 'archived': True})
            before = admin.db.read_bytes()
            output = folder / 'boards.html'
            with patch('getpass.getuser', return_value='employee'):
                self.assertEqual(build(admin.db, output), 1)
                html = output.read_text(encoding='utf-8')
                self.assertNotIn(title, html)
                raw = html.split('<script id="board-data" type="application/json">', 1)[1].split('</script>', 1)[0]
                snapshot = json.loads(raw)
                self.assertEqual([item['name'] for item in snapshot['boards']], ['Рабочая'])
                column = snapshot['boards'][0]['columns'][0]
                self.assertEqual(column['name'], 'В работе')
                self.assertEqual([card['title'] for card in column['cards']], [title])
                self.assertEqual(admin.db.read_bytes(), before)
                self.assertFalse(admin.lock.exists())
                admin.set_user_restricted(user_id, True)
                with self.assertRaises(AccessRestricted):
                    build(admin.db, output)
                self.assertEqual(output.read_text(encoding='utf-8'), html)
