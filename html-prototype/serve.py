"""Run the TeamSync HTML prototype on the local computer."""

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

PROTOTYPE = Path(__file__).resolve().parent
sys.path.insert(0, str(PROTOTYPE.parent))

from kanban import redmine


def demo_card(params):
    try:
        total, done, coding = (int(params.get(key, [default])[0]) for key, default in
                               (('total', '6'), ('done', '2'), ('coding', '1')))
    except ValueError:
        raise ValueError('Укажите целое число в каждом поле.') from None
    if not (0 <= total <= 100 and done >= 0 and coding >= 0 and done + coding <= total):
        raise ValueError('Всего должно быть от 0 до 100. Выполненные и задачи в кодировании входят в общее количество.')

    progress = {'total': total, 'done': done, 'subtasks': [{'status': 'Кодирование'}] * coding}
    approvals = redmine.department_approvals([
        {'name': 'ТИ согласовано с отд. 55', 'value': 'Да'},
        {'name': 'ТИ согласовано с отд. ОСП', 'value': 'Есть замечания'},
        {'name': 'ТИ согласовано с отд. ЦЗ', 'value': 'На согласовании'},
    ])
    return {
        'number': redmine.issue_label('ТИ-1156-26 р.6', 1156, progress),
        'title': 'Обновление модуля диагностики контроллера',
        'column': redmine.column_name('На внутреннем согласовании',
                                      {'на внутреннем согласовании': 'ТИ согласовано внутри отдела'}),
        'progress': redmine.kris_progress_text(progress),
        'total': total,
        'done': done,
        'coding': redmine.kris_coding_count(progress),
        'approvals': [dict(item, tone=redmine.APPROVAL_COLORS[redmine.status_key(item['status'])]) for item in approvals],
    }


class PrototypeHandler(BaseHTTPRequestHandler):
    def send_content(self, status, content_type, data):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        target = urlsplit(self.path)
        if target.path in ('/', '/index.html'):
            self.send_content(HTTPStatus.OK, 'text/html; charset=utf-8', (PROTOTYPE / 'index.html').read_bytes())
        elif target.path == '/api/ti':
            try:
                payload = demo_card(parse_qs(target.query, keep_blank_values=True, max_num_fields=3))
            except ValueError as error:
                status, payload = HTTPStatus.BAD_REQUEST, {'error': str(error)}
            else:
                status = HTTPStatus.OK
            self.send_content(status, 'application/json; charset=utf-8',
                              json.dumps(payload, ensure_ascii=False).encode('utf-8'))
        else:
            self.send_error(HTTPStatus.NOT_FOUND)


def main():
    parser = argparse.ArgumentParser(description='Локальный HTML-прототип TeamSync')
    parser.add_argument('--port', type=int, default=8765, help='Локальный порт (по умолчанию 8765)')
    args = parser.parse_args()
    with ThreadingHTTPServer(('127.0.0.1', args.port), PrototypeHandler) as server:
        print(f'Откройте http://127.0.0.1:{server.server_port}/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
