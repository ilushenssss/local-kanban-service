"""Refresh the data embedded in the standalone TeamSync prototype."""

import json
from pathlib import Path
import sys

PROTOTYPE = Path(__file__).resolve().parent
sys.path.insert(0, str(PROTOTYPE.parent))

from kanban import redmine


def demo_data():
    approvals = redmine.department_approvals([
        {'name': 'ТИ согласовано с отд. 55', 'value': 'Да'},
        {'name': 'ТИ согласовано с отд. ОСП', 'value': 'Есть замечания'},
        {'name': 'ТИ согласовано с отд. ЦЗ', 'value': 'На согласовании'},
    ])
    return {
        'number': redmine.issue_label('ТИ-1156-26 р.6', 1156),
        'title': 'Обновление модуля диагностики контроллера',
        'column': redmine.column_name('На внутреннем согласовании',
                                      {'на внутреннем согласовании': 'ТИ согласовано внутри отдела'}),
        'approvals': [dict(item, tone=redmine.APPROVAL_COLORS[redmine.status_key(item['status'])]) for item in approvals],
        'progress': [
            [redmine.kris_progress_text({'total': total, 'done': done}) for done in range(total + 1)]
            for total in range(101)
        ],
    }


def main():
    path = PROTOTYPE / 'index.html'
    marker = '<script id="prototype-data" type="application/json">'
    start, body = path.read_text(encoding='utf-8').split(marker, 1)
    _, end = body.split('</script>', 1)
    data = demo_data()
    progress = data.pop('progress')
    fields = [f'  {json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}' for key, value in data.items()]
    rows = ',\n'.join('    ' + json.dumps(row, ensure_ascii=False, separators=(',', ':')) for row in progress)
    fields.append('  "progress": [\n' + rows + '\n  ]')
    payload = ('{\n' + ',\n'.join(fields) + '\n}').replace('<', '\\u003c')
    path.write_text(start + marker + '\n' + payload + '\n  </script>' + end, encoding='utf-8')


if __name__ == '__main__':
    main()
