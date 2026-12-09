from collections import defaultdict

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (QDialog, QHeaderView, QHBoxLayout, QInputDialog, QPushButton, QTableWidget,
                             QTableWidgetItem, QVBoxLayout)

from . import installation, kris_creation, redmine
from .ti_details import KrisPlanAssignee, ti_text


SPECIAL_COMPONENTS = ('БД ПИВ', 'СОК')
SPECIAL_KEYS = {installation.kris_assignee_key(name): name for name in SPECIAL_COMPONENTS}


class KrisAssigneesDialog(QDialog):
    def __init__(self, project, project_id, systems, members, save, parent):
        super().__init__(parent)
        self.systems = systems or {}
        self.save_assignments = save
        self.rows = {}
        self.members = {}
        self.member_keys = defaultdict(set)
        for uid, person in members.items():
            name, login = person.get('name') or '', person.get('login') or ''
            self.members[uid] = f'{name} (#{uid})' if name else f'#{uid}'
            for key in (redmine.status_key(name), redmine.status_key(login), redmine.uot_name_key(name)):
                if key:
                    self.member_keys[key].add(uid)
        self.options = sorted(self.members.items(), key=lambda entry: (entry[1].casefold(), entry[0]))

        self.setWindowTitle(f'ФПО · {project}')
        screen = parent.screen().availableGeometry()
        self.resize(min(1040, screen.width() - 24), min(490, screen.height() - 48))
        layout = QVBoxLayout(self)
        layout.addWidget(ti_text(f'Проект КРИС_ТИ #{project_id}', 'Heading'))
        self.table = QTableWidget(0, 5)
        self.table.setObjectName('KrisAssigneesTable')
        self.table.setAccessibleName('Исполнители по ФПО')
        self.table.setHorizontalHeaderLabels(['ФПО / компонент', *installation.KRIS_TASK_TYPES])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setEditTriggers(self.table.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table, 1)

        missing_special = dict(SPECIAL_KEYS)
        for name in sorted(self.systems, key=str.casefold):
            key = installation.kris_assignee_key(name)
            self.add_row(name, self.systems[name], SPECIAL_KEYS.get(key))
            missing_special.pop(key, None)
        for name in missing_special.values():
            self.add_row(name, None, name)

        self.status = ti_text('Список исполнителей пуст.' if not self.members else '', 'Muted')
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.add_fpo = QPushButton('Добавить ФПО…')
        self.add_fpo.clicked.connect(self.prompt_fpo)
        actions.addWidget(self.add_fpo)
        actions.addStretch()
        self.save_button = QPushButton('Сохранить')
        self.save_button.setProperty('variant', 'primary')
        self.save_button.setAutoDefault(False)
        self.save_button.clicked.connect(self.save)
        actions.addWidget(self.save_button)
        self.close_button = QPushButton('Закрыть')
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.close_button)
        layout.addLayout(actions)

    def add_row(self, name, values, component=None):
        row = self.table.rowCount()
        self.table.insertRow(row)
        item = QTableWidgetItem(component or name)
        item.setToolTip(component or name)
        self.table.setItem(row, 0, item)
        if component == 'СОК':
            tasks = 'Один исполнитель для ' + ', '.join(installation.KRIS_COMPONENT_TASKS[component])
            item.setToolTip(tasks)
            self.table.setSpan(row, 1, 1, 4)
            entries = [(1, tasks, values)]
        else:
            kinds = installation.KRIS_COMPONENT_TASKS[component or 'Приложение']
            previous = values if isinstance(values, list) else ()
            if component == 'БД ПИВ' and isinstance(values, str):
                previous = (values, values)
            entries = [(installation.KRIS_TASK_TYPES.index(tracker) + 1, tracker,
                        previous[index] if index < len(previous) else None)
                       for index, tracker in enumerate(kinds)]
        fields = []
        for column, task, value in entries:
            combo = KrisPlanAssignee()
            combo.setAccessibleName(f'{name} · {task}')
            combo.setSizeAdjustPolicy(combo.AdjustToMinimumContentsLengthWithIcon)
            combo.addItem('Не указан')
            for _, reference in self.options:
                combo.addItem(reference, reference)
            original = value if isinstance(value, str) and value.strip() else None
            if original:
                uid = kris_creation.assignee_reference_id(original)
                if uid is None:
                    matches = (self.member_keys.get(redmine.status_key(original))
                               or self.member_keys.get(redmine.uot_name_key(original)))
                    if matches and len(matches) == 1:
                        uid = next(iter(matches))
                reference = self.members.get(uid)
                if reference is None:
                    combo.addItem(f'{original} (из файла)', original)
                    reference = original
                combo.setCurrentIndex(combo.findData(reference))
            self.table.setCellWidget(row, column, combo)
            fields.append((combo, combo.currentIndex(), original))
        self.rows[name] = component, fields

    def prompt_fpo(self):
        text, accepted = QInputDialog.getText(self, 'Добавить ФПО', 'Название ФПО')
        if not accepted:
            return
        name = ' '.join(text.split())
        key = installation.kris_assignee_key(name)
        if not key or key == 'фпо':
            self.status.setText('Введите название ФПО.')
            return
        if any(installation.kris_assignee_key(existing) == key for existing in self.rows):
            self.status.setText('Такое ФПО или компонент уже есть в таблице.')
            return
        self.add_row(name, None)
        row = self.table.rowCount() - 1
        self.table.scrollToItem(self.table.item(row, 0))
        self.table.cellWidget(row, 1).setFocus()
        self.status.clear()

    def save(self):
        revised = self.systems.copy()
        for name, (component, fields) in self.rows.items():
            if not any(combo.currentIndex() != initial for combo, initial, _ in fields):
                if component or name in self.systems:
                    continue
            values = [original if combo.currentIndex() == initial else combo.currentData()
                      for combo, initial, original in fields]
            if component and not any(values):
                revised.pop(name, None)
            elif component == 'СОК':
                revised[name] = values[0]
            elif all(values):
                revised[name] = values
            else:
                self.status.setText(f'Выберите исполнителей для всех задач строки «{name}».')
                return
        if revised == self.systems:
            self.accept()
            return
        self.setEnabled(False)

        def done(error):
            self.setEnabled(True)
            if error:
                self.status.setText(error)
            else:
                self.accept()

        self.save_assignments(revised, done)
