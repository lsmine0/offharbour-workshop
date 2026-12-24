"""Top-level workbench shell for the Workshop GUI.

The legacy editor remains the implementation layer; this module owns the
three vehicle workbenches, model-source selection, and shared editing steps.
"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QToolBar,
    QVBoxLayout, QWidget,
)

from .i18n import get_language, native_name, tr


PROJECT_EDIT_STEPS = ('MODEL', 'TURRET_GUN', 'MOBILITY', 'ARMOR_COLLISION', 'INTERNAL_MODULES', 'VEHICLE_DATA', 'REVIEW_EXPORT_2')
FIXED_WING_EDIT_STEPS = ('AIRFRAME_MODEL', 'LANDING_GEAR', 'ROLL_ORIGIN_PREVIEW')
FIXED_WING_WORKBENCH = {'title': 'FIXED_WING_WORKSHOP', 'steps': FIXED_WING_EDIT_STEPS, 'source': 'obj'}

SHIP_EDIT_STEPS = ('HULL_MOUNTS', 'SAILING_BUOYANCY', 'SHIP_WEAPONS_2', 'ARMOR_COLLISION', 'CREW_MODULES_2', 'REVIEW_EXPORT_2')

HELICOPTER_EDIT_STEPS = ('AIRFRAME_MOUNTS', 'MAIN_ROTOR_TAIL_ROTOR', 'FLIGHT_CONTROL', 'DOWNWASH_2', 'AIRBORNE_WEAPONS', 'ARMOR_COLLISION', 'REVIEW_EXPORT_2')

WORKBENCHES = {
    'tank': {
        'title': 'TANK_WORKSHOP',
        'subtitle': 'FIRST_CHOOSE_IN_GAME_COMPONENT_ASSEMBLY_OR_EXTERNAL_MODEL_IM',
        'steps': PROJECT_EDIT_STEPS,
    },
    'helicopter_external': {
        'title': 'AIRCRAFT_WORKSHOP',
        'subtitle': 'CHOOSE_A_HELICOPTER_OR_FIXED_WING_IMPORT_AN_EXTERNAL_MODEL_A',
        'steps': HELICOPTER_EDIT_STEPS,
        'source': 'obj',
    },
    'ship_external': {
        'title': 'SHIP_WORKSHOP',
        'subtitle': 'IMPORT_A_HULL_CONFIGURE_MOUNTS_SAILING_AND_BUOYANCY_AND_REUS_2',
        'steps': SHIP_EDIT_STEPS,
        'source': 'obj',
    },
}

TANK_MODEL_SOURCES = {
    'combine': {'title': 'IN_GAME_COMPONENT_ASSEMBLY_2', 'button': 'START_ASSEMBLING_MODEL',
                'subtitle': 'SELECT_CHASSIS_HULL_TURRET_AND_GUN_FROM_THE_CLIENT_TO_COMPLE',
                'steps': ('SELECT_COMPONENTS', 'ASSEMBLE_MODEL', 'ENTER_SHARED_EDITING_FLOW')},
    'obj': {'title': 'EXTERNAL_MODEL_IMPORT', 'button': 'START_IMPORTING',
            'subtitle': 'IMPORT_AN_OBJ_OR_ZIP_MODEL_COMPLETE_PART_BINDING_AND_PIVOT_E',
            'steps': ('IMPORT_MODEL', 'EDIT_PARTS', 'ENTER_SHARED_EDITING_FLOW')},
}


def workbench_spec(key):
    return FIXED_WING_WORKBENCH if key == 'fixed_wing_external' else WORKBENCHES[key]


def normalize_workbench(key):
    return 'tank' if key in ('tank_component', 'tank_external') else key



class WorkbenchCard(QFrame):
    clicked = Signal(str)

    def __init__(self, key, spec, parent=None):
        super().__init__(parent)
        self.key = key
        self.setObjectName('workbench_card')
        self.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(self)
        title = QLabel(tr(spec['title']))
        title.setObjectName('workbench_card_title')
        subtitle = QLabel(tr(spec['subtitle']))
        subtitle.setWordWrap(True)
        subtitle.setObjectName('workbench_card_subtitle')
        steps = QLabel('  →  '.join(tr(step) for step in spec['steps']))
        steps.setWordWrap(True)
        steps.setObjectName('workbench_card_steps')
        button = QPushButton(tr(spec.get('button', 'ENTER_WORKSHOP')))
        self.button = button
        button.setEnabled(spec.get('enabled', True))
        button.setMinimumHeight(42)
        button.clicked.connect(lambda: self.clicked.emit(self.key))
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addWidget(steps)
        layout.addStretch()
        layout.addWidget(button)


class WorkbenchHome(QWidget):
    workbench_selected = Signal(str)
    open_project_requested = Signal()
    language_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('workbench_home')
        root = QVBoxLayout(self)
        root.setContentsMargins(44, 36, 44, 36)
        heading = QLabel(tr('WOT_VEHICLE_WORKSHOP'))
        heading.setObjectName('workbench_heading')
        intro = QLabel(tr('CHOOSE_A_VEHICLE_TYPE_THE_MODEL_SOURCE_IS_CHOSEN_INSIDE_THE'))
        intro.setObjectName('workbench_intro')
        root.addWidget(heading)
        root.addWidget(intro)
        open_row = QHBoxLayout()
        open_button = QPushButton(tr('OPEN_EXISTING_PROJECT'))
        open_button.clicked.connect(self.open_project_requested)
        open_row.addWidget(open_button)
        open_row.addStretch()
        self.language_button = QPushButton()
        self.language_button.setObjectName('workbench_language')
        self.language_button.clicked.connect(self.language_requested)
        self._refresh_language_button()
        open_row.addWidget(self.language_button)
        root.addLayout(open_row)
        root.addSpacing(18)
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(18)
        for index, (key, spec) in enumerate(WORKBENCHES.items()):
            card = WorkbenchCard(key, spec, self)
            card.clicked.connect(self.workbench_selected)
            grid.addWidget(card, index // 3, index % 3)
        root.addLayout(grid)
        root.addStretch()
        note = QLabel(tr('PROJECT_FILES_STILL_USE_WOTPROJ_EXISTING_PROJECTS_CAN_BE_CON'))
        note.setObjectName('workbench_note')
        root.addWidget(note)

    def _refresh_language_button(self):
        self.language_button.setText('%s: %s' % (tr('LANGUAGE_2'), native_name(get_language())))


class TankModelSourcePage(QWidget):
    source_selected = Signal(str)
    home_requested = Signal()
    resume_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('tank_model_source_page')
        root = QVBoxLayout(self)
        root.setContentsMargins(44, 36, 44, 36)
        row = QHBoxLayout()
        back = QPushButton(tr('BACK_TO_WORKSHOP_HOME'))
        back.clicked.connect(self.home_requested)
        row.addWidget(back); row.addStretch()
        self.resume_button = QPushButton(tr('CONTINUE_CURRENT_TANK_PROJECT'))
        self.resume_button.clicked.connect(self.resume_requested)
        row.addWidget(self.resume_button)
        root.addLayout(row)
        title = QLabel(tr('TANK_WORKSHOP_CHOOSE_MODEL_SOURCE'))
        title.setObjectName('workbench_heading'); root.addWidget(title)
        intro = QLabel(tr('ONLY_THE_MODEL_ACQUISITION_METHOD_DIFFERS_ONCE_THE_MODEL_IS'))
        intro.setWordWrap(True); root.addWidget(intro)
        grid = QGridLayout()
        self.cards = {}
        for index, (source, spec) in enumerate(TANK_MODEL_SOURCES.items()):
            card = WorkbenchCard(source, spec, self)
            card.clicked.connect(self.source_selected)
            self.cards[source] = card
            grid.addWidget(card, 0, index)
        root.addLayout(grid)
        reserved_row = QHBoxLayout()
        reserved_row.addWidget(QLabel(tr('EXTENDED_VEHICLE_TYPES'), self))
        self.multiturret_button = QPushButton(tr('MULTI_TURRET_TANK_RESERVED'), self)
        self.multiturret_button.setObjectName('tank_multiturret_reserved')
        self.multiturret_button.setToolTip(tr('RESERVED_ENTRY_FOR_INDEPENDENT_MULTI_TURRET_CONTROL_AND_WEAP'))
        self.multiturret_button.setEnabled(False)
        self.multiturret_button.setMinimumHeight(42)
        reserved_row.addWidget(self.multiturret_button, 1)
        root.addLayout(reserved_row)
        common = QLabel(tr('COMMON_WORKFLOW') + '  →  '.join(tr(step) for step in PROJECT_EDIT_STEPS))
        common.setWordWrap(True); root.addWidget(common)
        root.addStretch()


class AircraftTypePage(QWidget):
    aircraft_selected = Signal(str)
    home_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('aircraft_type_page')
        root = QVBoxLayout(self)
        root.setContentsMargins(44, 36, 44, 36)
        back = QPushButton(tr('BACK_TO_WORKSHOP_HOME'), self)
        back.clicked.connect(self.home_requested)
        root.addWidget(back, alignment=Qt.AlignmentFlag.AlignLeft)
        title = QLabel(tr('AIRCRAFT_WORKSHOP_CHOOSE_AIRCRAFT_TYPE'), self)
        title.setObjectName('workbench_heading'); root.addWidget(title)
        intro = QLabel(tr('HELICOPTERS_USE_THE_ROTOR_AND_FLIGHT_CONTROL_WORKFLOW_FIXED'), self)
        intro.setWordWrap(True); root.addWidget(intro)
        specs = {
            'helicopter': {'title': 'HELICOPTER', 'button': 'ENTER_HELICOPTER_WORKSHOP',
                'subtitle': 'IMPORT_AN_AIRFRAME_BIND_THE_MAIN_AND_TAIL_ROTORS_CONFIGURE_F',
                'steps': HELICOPTER_EDIT_STEPS},
            'fixed_wing': {'title': 'FIXED_WING_AIRCRAFT', 'button': 'IMPORT_FIXED_WING_MODEL',
                'subtitle': 'IMPORT_AN_OBJ_ZIP_AIRFRAME_MODEL_KEEP_PARTS_AND_MATERIALS_SA',
                'steps': ('EXTERNAL_MODEL_IMPORT', 'AIRFRAME_MODEL'), 'enabled': True},
        }
        grid = QGridLayout(); self.cards = {}
        for index, (key, spec) in enumerate(specs.items()):
            card = WorkbenchCard(key, spec, self)
            card.clicked.connect(self.aircraft_selected)
            self.cards[key] = card
            grid.addWidget(card, 0, index)
        root.addLayout(grid); root.addStretch()


class WorkbenchBar(QToolBar):
    step_selected = Signal(int)
    next_requested = Signal()
    home_requested = Signal()

    def __init__(self, key, parent=None, *, editing=False):
        super().__init__(tr('PROJECT_EDITING' if editing else 'BUILD_WORKBENCH'), parent)
        key = normalize_workbench(key)
        self.editing = editing
        self.key = key
        self.setObjectName('workbench_bar')
        self.setMovable(False)
        self._step_actions = []
        spec = workbench_spec(key)
        home = QPushButton(tr('WORKBENCH_HOME'))
        home.clicked.connect(self.home_requested)
        self.addWidget(home)
        self.addSeparator()
        self.title_label = QLabel('  ' + tr(spec['title']) + (' · ' + tr('HELICOPTER') if key == 'helicopter_external' else '') + '  ')
        self.addWidget(self.title_label)
        self.addSeparator()
        labels = [tr(label) for label in spec['steps']]
        for index, label in enumerate(labels):
            button = QPushButton(label if editing else '%d  %s' % (index + 1, label))
            button.setObjectName('project_edit_step_%d' % index if editing else 'workbench_step_%d' % index)
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, i=index: self.step_selected.emit(i))
            self.addWidget(button)
            self._step_actions.append(button)
        self.addSeparator()
        self.next_button = QPushButton(tr('NEXT'))
        self.next_button.setVisible(not editing)
        self.next_button.clicked.connect(self.next_requested)
        self.addWidget(self.next_button)
        self.addSeparator()
        self.undo_button = QPushButton(tr('UNDO'))
        self.undo_button.setToolTip(tr('UNDO_CTRL_Z'))
        self.addWidget(self.undo_button)
        self.redo_button = QPushButton(tr('REDO'))
        self.redo_button.setToolTip(tr('REDO_CTRL_Y_CTRL_SHIFT_Z'))
        self.addWidget(self.redo_button)
        self.addSeparator()
        self.save_button = QPushButton(tr('SAVE'))
        self.addWidget(self.save_button)
        self.export_button = QPushButton(tr('REVIEW_EXPORT_3'))
        self.addWidget(self.export_button)

    def set_step(self, index):
        for i, button in enumerate(self._step_actions):
            button.setChecked(i == index)
        self.next_button.setText(tr('FINISH' if index >= len(self._step_actions) - 1 else 'NEXT'))

    def bind_save(self, callback):
        self.save_button.clicked.connect(callback)

    def bind_export(self, callback):
        self.export_button.clicked.connect(callback)

    @property
    def step_count(self):
        return len(self._step_actions)
