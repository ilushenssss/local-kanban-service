"""Configuration files stored next to the TeamSync launcher."""
import configparser
import json
import os
from pathlib import Path
import tempfile
from .bugzilla import BugzillaEmployees


KRIS_ASSIGNEE_FILE = 'kris_assignees.json'
KRIS_TASK_TYPES = ('КРИС_ДОК_Р', 'КРИС_ДОК_В', 'КРИС_КОД_Р', 'КРИС_КОД_В')


def load_folder(base):
    path = base / 'teamsync-settings.json'
    if not path.exists():
        return None
    folder = json.loads(path.read_text(encoding='utf-8'))['folder']
    if not isinstance(folder, str) or not Path(folder).is_absolute():
        raise ValueError('Путь к базе должен быть абсолютным')
    return folder


def load_redmine_project_id(base, project):
    path = base / 'all_project.json'
    try:
        projects = json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        raise ValueError('Для поиска в Redmine положите all_project.json рядом с main.pyw.') from None
    except (OSError, ValueError):
        raise ValueError('Не удалось прочитать all_project.json. Проверьте файл и его формат.') from None
    if not isinstance(projects, dict):
        raise ValueError('В all_project.json ожидается словарь «название проекта: ID».')
    if project not in projects:
        raise ValueError('В all_project.json нет проекта «{}».'.format(project))
    project_id = projects[project]
    if type(project_id) is not int or project_id <= 0:
        raise ValueError('В all_project.json укажите положительный числовой ID для проекта «{}».'.format(project))
    return project_id


def load_redmine_employees(base):
    return load_employees(base, 'employees.json')


def load_bugzilla_employees(base):
    entries = read_employee_entries(base, 'employees_bugs.json')
    imported, assign_only = [], []
    for entry in entries:
        if isinstance(entry, str) and entry.strip():
            imported.append(entry)
            continue
        if isinstance(entry, dict) and set(entry) == {'login', 'assign_only'}:
            login, excluded = entry['login'], entry['assign_only']
            if isinstance(login, str) and len(login.split()) == 1 and isinstance(excluded, bool):
                (assign_only if excluded else imported).append(login)
                continue
        raise ValueError('В employees_bugs.json укажите имя, логин или запись с полями login и assign_only.')
    return BugzillaEmployees(tuple(imported), tuple(assign_only))


def load_employees(base, filename):
    employees = read_employee_entries(base, filename)
    if any(not isinstance(name, str) or not name.strip() for name in employees):
        raise ValueError(f'В {filename} ожидается список имён или логинов сотрудников.')
    return employees


def read_employee_entries(base, filename):
    try:
        employees = json.loads((base / filename).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        raise ValueError(f'Проверьте файл {filename} рядом с main.pyw.') from None
    if not isinstance(employees, list):
        raise ValueError(f'В {filename} ожидается список имён или логинов сотрудников.')
    return employees


def load_kris_status_keywords(base):
    try:
        entries = json.loads((base / 'kris_statuses.json').read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise ValueError('Не удалось прочитать kris_statuses.json. Проверьте файл и его формат.') from None
    if not isinstance(entries, dict) or not entries or any(not keyword.strip() for keyword in entries):
        raise ValueError('В kris_statuses.json нужен непустой словарь с фрагментами названий в ключах.')
    return tuple(entries)


def load_kris_assignees(base, project, fpo):
    def fpo_key(name):
        key = ' '.join(name.casefold().split())
        return key[4:] if key.startswith('фпо ') else key

    try:
        projects = json.loads((base / KRIS_ASSIGNEE_FILE).read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        raise ValueError(f'Положите {KRIS_ASSIGNEE_FILE} рядом с main.pyw.') from None
    except (OSError, ValueError):
        raise ValueError(f'Не удалось прочитать {KRIS_ASSIGNEE_FILE}. Проверьте файл и его формат.') from None
    if not isinstance(projects, dict):
        raise ValueError(f'В {KRIS_ASSIGNEE_FILE} ожидается словарь проектов TeamSync.')
    if project not in projects:
        raise ValueError(f'В {KRIS_ASSIGNEE_FILE} нет проекта «{project}».')
    systems = projects[project]
    if not isinstance(systems, dict):
        raise ValueError(f'Для проекта «{project}» укажите словарь ФПО и списков исполнителей.')
    key = fpo_key(fpo)
    matches = [assignees for name, assignees in systems.items() if fpo_key(name) == key]
    if not matches:
        raise ValueError(f'Для ФПО «{fpo}» проекта «{project}» исполнители не настроены.')
    if len(matches) > 1:
        raise ValueError(f'В проекте «{project}» несколько записей для ФПО «{fpo}».')
    assignees = matches[0]
    if (not isinstance(assignees, list) or len(assignees) != len(KRIS_TASK_TYPES)
            or any(not isinstance(person, str) or not person.strip() for person in assignees)):
        raise ValueError(f'Для ФПО «{fpo}» проекта «{project}» нужен список из четырёх имён или логинов.')
    return tuple(person.strip() for person in assignees)


def save_folder(base, folder):
    path = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=base, delete=False) as file:
            path = Path(file.name)
            json.dump({'folder': str(folder)}, file, ensure_ascii=False)
        os.replace(str(path), str(base / 'teamsync-settings.json'))
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


def legacy_settings(base):
    config = configparser.ConfigParser(interpolation=None)
    try:
        config.read(str(base / 'kanban.ini'), encoding='utf-8-sig')
    except configparser.Error as error:
        raise ValueError('Не удалось прочитать прежние настройки') from error
    folder = base / config.get('storage', 'folder', fallback='data')
    url = config.get('redmine', 'url', fallback='')
    mapping = dict(config.items('redmine.status')) if config.has_section('redmine.status') else {}
    return str(folder), url, mapping
