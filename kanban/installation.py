"""Configuration files stored next to the TeamSync launcher."""
import configparser
import json
import os
from pathlib import Path
import tempfile
from .bugzilla import BugzillaEmployees


KRIS_ASSIGNEE_FILE = 'kris_assignees.json'
KRIS_TASK_TYPES = ('КРИС_ДОК_Р', 'КРИС_ДОК_В', 'КРИС_КОД_Р', 'КРИС_КОД_В')
KRIS_COMPONENT_TASKS = {'Приложение': KRIS_TASK_TYPES, 'БД ПИВ': KRIS_TASK_TYPES[2:], 'СОК': KRIS_TASK_TYPES}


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


def _read_kris_assignee_projects(base, *, allow_missing=False):
    try:
        projects = json.loads((base / KRIS_ASSIGNEE_FILE).read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        if allow_missing:
            return {}
        raise ValueError(f'Положите {KRIS_ASSIGNEE_FILE} рядом с main.pyw.') from None
    except (OSError, ValueError):
        raise ValueError(f'Не удалось прочитать {KRIS_ASSIGNEE_FILE}. Проверьте файл и его формат.') from None
    if not isinstance(projects, dict):
        raise ValueError(f'В {KRIS_ASSIGNEE_FILE} ожидается словарь проектов TeamSync.')
    return projects


def load_kris_assignee_project(base, project, *, allow_missing=False):
    projects = _read_kris_assignee_projects(base, allow_missing=allow_missing)
    if project not in projects:
        if allow_missing:
            return None
        raise ValueError(f'В {KRIS_ASSIGNEE_FILE} нет проекта «{project}».')
    systems = projects[project]
    if not isinstance(systems, dict):
        raise ValueError(f'Для проекта «{project}» укажите словарь исполнителей.')
    return systems


def save_kris_assignee_project(base, project, before, systems):
    projects = _read_kris_assignee_projects(base, allow_missing=True)
    if projects.get(project) != before or (before is None and project in projects):
        raise ValueError(f'Настройки проекта «{project}» изменились. Откройте таблицу ФПО заново.')
    projects[project] = systems
    try:
        _write_json(base, KRIS_ASSIGNEE_FILE, projects)
    except OSError:
        raise ValueError(f'Не удалось сохранить {KRIS_ASSIGNEE_FILE}. Проверьте права на запись в папку TeamSync.') from None


def kris_assignee_key(name):
    normalized = ' '.join(name.casefold().split())
    return normalized[4:] if normalized.startswith('фпо ') else normalized


def kris_assignees_for(systems, project, fpo, component):
    ordinary = component == 'Приложение'
    name = fpo if ordinary else component
    label = f'ФПО «{name}»' if ordinary else f'«{name}»'
    matches = [assignees for entry, assignees in systems.items() if kris_assignee_key(entry) == kris_assignee_key(name)]
    if not matches:
        raise ValueError(f'Для {label} проекта «{project}» исполнители не настроены.')
    if len(matches) > 1:
        raise ValueError(f'В проекте «{project}» несколько записей для {label}.')
    assignees = matches[0]
    kinds = KRIS_COMPONENT_TASKS[component]
    if not ordinary and isinstance(assignees, str) and assignees.strip():
        return (assignees.strip(),) * len(kinds)
    if component == 'СОК':
        raise ValueError(f'Для {label} проекта «{project}» укажите одно имя или логин строкой.')
    if (not isinstance(assignees, list) or len(assignees) != len(kinds)
            or any(not isinstance(person, str) or not person.strip() for person in assignees)):
        count = 'четырёх' if ordinary else 'двух'
        raise ValueError(f'Для {label} проекта «{project}» нужен список из {count} имён или логинов.')
    return tuple(person.strip() for person in assignees)


def save_folder(base, folder):
    _write_json(base, 'teamsync-settings.json', {'folder': str(folder)})


def _write_json(base, filename, data):
    path = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=base, delete=False) as file:
            path = Path(file.name)
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write('\n')
        os.replace(str(path), str(base / filename))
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
