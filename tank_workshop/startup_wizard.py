"""Linear, configuration-only startup flow; file dialogs and the editor belong to the caller.

``prepare_base(values) -> dict`` is optional and synchronous. It runs when a
valid new identity advances, once per distinct identity. Without that callback,
``prepared_base`` stays None: this dialog does not claim to validate a baseline.
No project, model, client, or editor is opened here, including on acceptance.
"""
from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QRadioButton, QStackedWidget, QVBoxLayout, QWidget,
)

from .i18n import tr
from .vehicle_setup import (
    CLASS_OPTIONS, NATION_OPTIONS, CodeComboBox, LevelSpinBox,
    default_vehicle_settings, validate_vehicle_settings, resource_name_from_display,
)


class _ChoiceButton(QRadioButton):
    """Let the entire large choice row respond to mouse clicks."""

    def hitButton(self, position):
        return self.rect().contains(position)


class StartupWizard(QDialog):
    """Collect startup choices; consume :meth:`result_payload` only after Accepted.

    New: start -> identity -> model source -> turret mode -> Accepted.
    A preset ``source`` ('combine' or 'obj') skips the model-source page in both
    directions; identity preparation and turret selection are unchanged.
    Project: start -> edit origin -> Accepted (caller opens the saved project).
    Game vehicle: start -> edit origin -> turret mode -> Accepted (combine source).
    ``mode`` is None initially, 'edit' before its origin is chosen, and otherwise
    'new', 'edit_project', or 'edit_vehicle'. Editing never prepares a new vehicle.
    """

    def __init__(self, parent=None, prepare_base=None, source=None):
        super().__init__(parent)
        if source not in (None, 'combine', 'obj'):
            raise ValueError(tr('SOURCE_MUST_BE_COMBINE_OBJ_OR_NONE_2'))
        self._preset_source = source
        if prepare_base is not None and not callable(prepare_base):
            raise TypeError(tr('PREPARE_BASE_MUST_BE_A_CALLABLE_OR_NONE_2'))
        self.setObjectName('startup_wizard')
        self.setWindowTitle(tr('TANK_WORKSHOP'))
        self.setMinimumWidth(480)
        self.mode = None
        self.prepared_base = None
        self._prepare_base = prepare_base
        self._defaults = default_vehicle_settings()
        self._prepared_cache = {}
        self._prepared_identity = None
        self._preparing = False

        layout = QVBoxLayout(self)
        self.stack = QStackedWidget(self)
        self.stack.setObjectName('startup_stack')
        layout.addWidget(self.stack)
        self._build_start_page()
        self._build_identity_page()
        self._build_edit_page()
        self._build_source_page()
        if source is not None:
            {'combine': self.source_combine_button, 'obj': self.source_obj_button}[source].setChecked(True)
        self._build_turret_page()

        self.error_label = QLabel(self)
        self.error_label.setObjectName('startup_error')
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet('color: #b3261e;')
        layout.addWidget(self.error_label)

        self.navigation = QWidget(self)
        self.navigation.setObjectName('startup_navigation')
        navigation = QHBoxLayout(self.navigation)
        navigation.setContentsMargins(0, 0, 0, 0)
        self.back_button = self._button(tr('PREVIOUS'), 'startup_back')
        self.next_button = self._button(tr('NEXT'), 'startup_next')
        self.cancel_button = self._button(tr('CANCEL'), 'startup_cancel')
        navigation.addWidget(self.back_button)
        navigation.addStretch()
        navigation.addWidget(self.next_button)
        navigation.addWidget(self.cancel_button)
        layout.addWidget(self.navigation)
        self.back_button.clicked.connect(self.go_back)
        self.next_button.clicked.connect(self.go_next)
        self.cancel_button.clicked.connect(self.reject)
        self._show_page(self.start_page)

    def _button(self, text, name):
        button = QPushButton(text, self)
        button.setObjectName(name)
        button.setAutoDefault(False)
        return button

    def _page(self, name, title=None):
        page = QWidget(self.stack)
        page.setObjectName(name)
        layout = QVBoxLayout(page)
        if title:
            heading = QLabel(title, page)
            heading.setWordWrap(True)
            layout.addWidget(heading)
        self.stack.addWidget(page)
        return page, layout

    def _choice(self, text, name, layout, group, value):
        button = _ChoiceButton(text, group.parent())
        button.setObjectName(name)
        button.setMinimumHeight(64)
        button.setProperty('choice', value)
        group.addButton(button)
        layout.addWidget(button)
        return button

    def _build_start_page(self):
        self.start_page, layout = self._page('startup_page_start')
        self.new_button = self._button(tr('START_BUILDING_A_NEW_TANK'), 'startup_new')
        self.edit_button = self._button(tr('MODIFY_AN_EXISTING_TANK'), 'startup_edit')
        for button in (self.new_button, self.edit_button):
            button.setMinimumHeight(96)
            layout.addWidget(button)
        self.new_button.clicked.connect(lambda: self._start('new'))
        self.edit_button.clicked.connect(lambda: self._start('edit'))

    def _build_identity_page(self):
        self.identity_page, layout = self._page('startup_page_identity', tr('FIRST_GET_TO_KNOW_YOUR_TANK'))
        self.display_name_edit = QLineEdit(self._defaults['display_name'], self.identity_page)
        self.display_name_edit.setObjectName('startup_display_name')
        self.display_name_edit.setPlaceholderText(tr('NAME_YOUR_TANK_2'))
        self.level_spin = LevelSpinBox(self.identity_page)
        self.level_spin.setObjectName('startup_level')
        self.nation_combo = CodeComboBox(NATION_OPTIONS, self.identity_page)
        self.nation_combo.setObjectName('startup_nation')
        self.nation_combo.setText(self._defaults['nation'])
        self.class_combo = CodeComboBox(CLASS_OPTIONS, self.identity_page)
        self.class_combo.setObjectName('startup_class')
        self.class_combo.setText(self._defaults['class'])
        self.fields = {
            'display_name': self.display_name_edit, 'level': self.level_spin,
            'nation': self.nation_combo, 'class': self.class_combo,
        }
        form = QFormLayout()
        for label, key in (
            (tr('NAME_YOUR_TANK'), 'display_name'), (tr('WHAT_TIER_SHOULD_IT_BE'), 'level'),
            (tr('SELECT_NATION'), 'nation'), (tr('SELECT_TANK_TYPE'), 'class'),
        ):
            form.addRow(label, self.fields[key])
        layout.addLayout(form)
        layout.addStretch()
        self.display_name_edit.textChanged.connect(self._identity_changed)
        self.level_spin.valueChanged.connect(self._identity_changed)
        self.nation_combo.currentIndexChanged.connect(self._identity_changed)
        self.class_combo.currentIndexChanged.connect(self._identity_changed)

    def _build_edit_page(self):
        self.edit_page, layout = self._page('startup_page_edit', tr('WHERE_TO_START_MODIFYING'))
        self.edit_group = QButtonGroup(self.edit_page)
        self.edit_project_button = self._choice(
            tr('OPEN_EXISTING_WORKSHOP_PROJECT_WOTPROJ'), 'startup_edit_project', layout,
            self.edit_group, 'edit_project',
        )
        self.edit_vehicle_button = self._choice(
            tr('START_FROM_AN_EXISTING_GAME_TANK_2'), 'startup_edit_vehicle', layout,
            self.edit_group, 'edit_vehicle',
        )
        self.edit_group.buttonClicked.connect(self._edit_choice_changed)
        layout.addStretch()

    def _build_source_page(self):
        self.source_page, layout = self._page('startup_page_source', tr('WHERE_DOES_THE_TANK_MODEL_COME_FROM'))
        self.source_group = QButtonGroup(self.source_page)
        self.source_obj_button = self._choice(
            tr('IMPORT_YOUR_OWN_MODEL_OBJ'), 'startup_source_obj', layout,
            self.source_group, 'obj',
        )
        self.source_combine_button = self._choice(
            tr('ASSEMBLE_GAME_TANK_PARTS'), 'startup_source_combine', layout,
            self.source_group, 'combine',
        )
        layout.addStretch()

    def _build_turret_page(self):
        self.turret_page, layout = self._page('startup_page_turret', tr('HOW_MANY_TURRETS_DOES_IT_HAVE'))
        self.turret_group = QButtonGroup(self.turret_page)
        self.turret_single_button = self._choice(
            tr('SINGLE_TURRET'), 'startup_turret_single', layout, self.turret_group, 'single',
        )
        self.turret_multi_button = self._choice(
            tr('MULTI_TURRET'), 'startup_turret_multi', layout, self.turret_group, 'multi',
        )
        layout.addStretch()

    @staticmethod
    def _selected(group):
        button = group.checkedButton()
        return button.property('choice') if button is not None else None

    def values(self):
        """Return new-vehicle settings, with generated hidden resource defaults."""
        values = dict(self._defaults)
        values.update({key: widget.text() for key, widget in self.fields.items()})
        values['display_name'] = values['display_name'].strip()
        values['name'] = resource_name_from_display(values['display_name'])
        return values

    def _identity_key(self):
        return tuple(sorted(self.values().items()))

    def _identity_changed(self, *_args):
        if self._prepared_identity != self._identity_key():
            self.prepared_base = None
            self._prepared_identity = None

    def _edit_choice_changed(self, button):
        self.mode = button.property('choice')

    def _show_error(self, message):
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))

    def _show_page(self, page):
        self.stack.setCurrentWidget(page)
        self.navigation.setVisible(page is not self.start_page)
        self.next_button.setText(tr('ENTER_EDITOR') if page is self.turret_page else tr('NEXT'))
        self._show_error('')
        if page is self.identity_page:
            self.display_name_edit.setFocus()

    def _start(self, mode):
        self.mode = mode if mode == 'new' else (self._selected(self.edit_group) or 'edit')
        self._show_page(self.identity_page if mode == 'new' else self.edit_page)

    def _prepare_identity(self):
        self.level_spin.interpretText()
        values = self.values()
        errors = validate_vehicle_settings(values)
        if errors:
            self._show_error('\n'.join(tr(error) for error in errors))
            return False
        key = tuple(sorted(values.items()))
        if self._prepare_base is None:
            self.prepared_base = None
            self._prepared_identity = None
            return True
        if key in self._prepared_cache:
            self.prepared_base = self._prepared_cache[key]
            self._prepared_identity = key
            return True
        self._preparing = True
        self.navigation.setEnabled(False)
        try:
            prepared = self._prepare_base(dict(values))
            if not isinstance(prepared, dict):
                raise TypeError(tr('BASE_PREPARATION_FUNCTION_MUST_RETURN_A_DICT_2'))
        except Exception as exc:
            self.prepared_base = None
            self._prepared_identity = None
            self._show_error(tr('FAILED_TO_PREPARE_BASE_TANK') + str(exc))
            return False
        finally:
            self._preparing = False
            self.navigation.setEnabled(True)
        self._prepared_cache[key] = prepared
        self.prepared_base = prepared
        self._prepared_identity = key
        return True

    def go_next(self):
        """Advance exactly one visible step; errors stay on the current page."""
        if self._preparing:
            return
        page = self.stack.currentWidget()
        if page is self.identity_page:
            if self._prepare_identity():
                self._show_page(self.turret_page if self._preset_source is not None else self.source_page)
        elif page is self.edit_page:
            choice = self._selected(self.edit_group)
            if choice is None:
                self._show_error(tr('PLEASE_SELECT_THE_TANK_SOURCE_TO_MODIFY'))
                return
            self.mode = choice
            if choice == 'edit_project':
                self.accept()
            else:
                self._show_page(self.turret_page)
        elif page is self.source_page:
            if self._selected(self.source_group) is None:
                self._show_error(tr('PLEASE_SELECT_THE_MODEL_SOURCE'))
                return
            self._show_page(self.turret_page)
        elif page is self.turret_page:
            self.accept()

    def go_back(self):
        """Return one step, retaining all entered values and choices."""
        if self._preparing:
            return
        page = self.stack.currentWidget()
        if page in (self.identity_page, self.edit_page):
            self._show_page(self.start_page)
        elif page is self.source_page:
            self._show_page(self.identity_page if self.mode == 'new' else self.edit_page)
        elif page is self.turret_page:
            if self.mode == 'edit_vehicle':
                self._show_page(self.edit_page)
            else:
                self._show_page(self.identity_page if self._preset_source is not None else self.source_page)

    def accept(self):
        """Accept a saved project directly, or a completed turret choice."""
        if self._preparing:
            return
        page = self.stack.currentWidget()
        if page is self.edit_page and self._selected(self.edit_group) == 'edit_project':
            self.mode = 'edit_project'
            super().accept()
            return
        if page is not self.turret_page:
            return
        if self._selected(self.turret_group) is None:
            self._show_error(tr('PLEASE_SELECT_SINGLE_TURRET_OR_MULTI_TURRET'))
            return
        super().accept()

    def result_payload(self):
        """Return choices, not file paths; edit payloads have no new vehicle data.

        Call after Accepted. With no preparation callback, prepared_base is None.
        This method is side-effect free and never creates a project.
        """
        return {
            'mode': self.mode,
            'vehicle': self.values() if self.mode == 'new' else None,
            'source': ('combine' if self.mode == 'edit_vehicle' else
                       None if self.mode == 'edit_project' else self._selected(self.source_group)),
            'turret_mode': None if self.mode == 'edit_project' else self._selected(self.turret_group),
            'prepared_base': self.prepared_base if self.mode == 'new' else None,
        }
