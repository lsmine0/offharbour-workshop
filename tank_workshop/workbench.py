"""Top-level workbench shell for the Workshop GUI.

The legacy editor remains the implementation layer; this module owns the
three vehicle workbenches, model-source selection, and shared editing steps.
"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QToolBar,
    QVBoxLayout, QWidget,
)

from .i18n import get_language, native_name, trs


PROJECT_EDIT_STEPS = ('模型编辑', '炮塔与火炮', '机动数据', '装甲与碰撞', '内部模块', '车辆数据', '检查与导出')
FIXED_WING_EDIT_STEPS = ('机体模型', '起落架收放', '横滚原点与预览')
FIXED_WING_WORKBENCH = {'title': '固定翼工坊', 'steps': FIXED_WING_EDIT_STEPS, 'source': 'obj'}

SHIP_EDIT_STEPS = ('船体与挂点', '航行与浮力', '船舶武器', '装甲与碰撞', '船员与模块', '检查与导出')

HELICOPTER_EDIT_STEPS = ('机体与挂点', '主旋翼与尾桨', '飞行控制', '下洗气流', '机载武器', '装甲与碰撞', '检查与导出')

WORKBENCHES = {
    'tank': {
        'title': '坦克工坊',
        'subtitle': '先选择游戏内组件装配或外部模型导入，然后使用相同的火炮、机动、装甲与车辆设置。',
        'steps': PROJECT_EDIT_STEPS,
    },
    'helicopter_external': {
        'title': '飞机工坊',
        'subtitle': '选择直升机或固定翼，导入外部模型并进入相应机型的工坊。',
        'steps': HELICOPTER_EDIT_STEPS,
        'source': 'obj',
    },
    'ship_external': {
        'title': '船舶工坊',
        'subtitle': '导入船体，配置挂点、航行与浮力，并复用武器、装甲与内部模块编辑流程。',
        'steps': SHIP_EDIT_STEPS,
        'source': 'obj',
    },
}

TANK_MODEL_SOURCES = {
    'combine': {'title': '游戏内组件装配', 'button': '开始装配模型',
                'subtitle': '从客户端选择底盘、车体、炮塔与火炮，完成模型装配。',
                'steps': ('选择组件', '装配模型', '进入共享编辑流程')},
    'obj': {'title': '外部模型导入', 'button': '开始导入模型',
            'subtitle': '导入 OBJ 或 ZIP 模型，完成部件绑定与转轴编辑。',
            'steps': ('导入模型', '编辑部件', '进入共享编辑流程')},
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
        title = QLabel(trs(spec['title']))
        title.setObjectName('workbench_card_title')
        subtitle = QLabel(trs(spec['subtitle']))
        subtitle.setWordWrap(True)
        subtitle.setObjectName('workbench_card_subtitle')
        steps = QLabel('  →  '.join(trs(step) for step in spec['steps']))
        steps.setWordWrap(True)
        steps.setObjectName('workbench_card_steps')
        button = QPushButton(trs(spec.get('button', '进入工作台')))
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
        heading = QLabel(trs('WoT 载具工坊'))
        heading.setObjectName('workbench_heading')
        intro = QLabel(trs('选择载具类型；模型来源在工坊内选择。'))
        intro.setObjectName('workbench_intro')
        root.addWidget(heading)
        root.addWidget(intro)
        open_row = QHBoxLayout()
        open_button = QPushButton(trs('打开已有工程'))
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
        note = QLabel(trs('工程文件仍使用 .wotproj；已有工程可从文件菜单或编辑器入口继续。'))
        note.setObjectName('workbench_note')
        root.addWidget(note)

    def _refresh_language_button(self):
        self.language_button.setText('%s: %s' % (trs('语言'), native_name(get_language())))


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
        back = QPushButton(trs('返回工坊首页'))
        back.clicked.connect(self.home_requested)
        row.addWidget(back); row.addStretch()
        self.resume_button = QPushButton(trs('继续当前坦克工程'))
        self.resume_button.clicked.connect(self.resume_requested)
        row.addWidget(self.resume_button)
        root.addLayout(row)
        title = QLabel(trs('坦克工坊 · 选择模型来源'))
        title.setObjectName('workbench_heading'); root.addWidget(title)
        intro = QLabel(trs('只在模型获取方式上分开；模型完成后，两种来源共用全部编辑步骤。'))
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
        reserved_row.addWidget(QLabel(trs('扩展载具类型'), self))
        self.multiturret_button = QPushButton(trs('多炮塔坦克（预留）'), self)
        self.multiturret_button.setObjectName('tank_multiturret_reserved')
        self.multiturret_button.setToolTip(trs('预留多炮塔独立控制与武器配置入口，后续接入。'))
        self.multiturret_button.setEnabled(False)
        self.multiturret_button.setMinimumHeight(42)
        reserved_row.addWidget(self.multiturret_button, 1)
        root.addLayout(reserved_row)
        common = QLabel(trs('共同流程：') + '  →  '.join(trs(step) for step in PROJECT_EDIT_STEPS))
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
        back = QPushButton(trs('返回工坊首页'), self)
        back.clicked.connect(self.home_requested)
        root.addWidget(back, alignment=Qt.AlignmentFlag.AlignLeft)
        title = QLabel(trs('飞机工坊 · 选择机型'), self)
        title.setObjectName('workbench_heading'); root.addWidget(title)
        intro = QLabel(trs('直升机使用旋翼与飞行控制流程；固定翼当前开放外部模型导入与模型工程保存。'), self)
        intro.setWordWrap(True); root.addWidget(intro)
        specs = {
            'helicopter': {'title': '直升机', 'button': '进入直升机工坊',
                'subtitle': '导入机体，绑定主旋翼与尾桨，配置飞行、武器与下洗气流。',
                'steps': HELICOPTER_EDIT_STEPS},
            'fixed_wing': {'title': '固定翼飞机', 'button': '导入固定翼模型',
                'subtitle': '导入 OBJ / ZIP 机体模型，保留部件与材质，保存固定翼模型工程。',
                'steps': ('外部模型导入', '机体模型'), 'enabled': True},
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
        super().__init__(trs('工程编辑' if editing else '构建工作台'), parent)
        key = normalize_workbench(key)
        self.editing = editing
        self.key = key
        self.setObjectName('workbench_bar')
        self.setMovable(False)
        self._step_actions = []
        spec = workbench_spec(key)
        home = QPushButton(trs('工作台首页'))
        home.clicked.connect(self.home_requested)
        self.addWidget(home)
        self.addSeparator()
        self.title_label = QLabel('  ' + trs(spec['title']) + (' · ' + trs('Helicopter') if key == 'helicopter_external' else '') + '  ')
        self.addWidget(self.title_label)
        self.addSeparator()
        labels = [trs(label) for label in spec['steps']]
        for index, label in enumerate(labels):
            button = QPushButton(label if editing else '%d  %s' % (index + 1, label))
            button.setObjectName('project_edit_step_%d' % index if editing else 'workbench_step_%d' % index)
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, i=index: self.step_selected.emit(i))
            self.addWidget(button)
            self._step_actions.append(button)
        self.addSeparator()
        self.next_button = QPushButton(trs('下一步'))
        self.next_button.setVisible(not editing)
        self.next_button.clicked.connect(self.next_requested)
        self.addWidget(self.next_button)
        self.addSeparator()
        self.undo_button = QPushButton(trs('撤销'))
        self.undo_button.setToolTip(trs('撤销上一步（Ctrl+Z）'))
        self.addWidget(self.undo_button)
        self.redo_button = QPushButton(trs('重做'))
        self.redo_button.setToolTip(trs('重做（Ctrl+Y / Ctrl+Shift+Z）'))
        self.addWidget(self.redo_button)
        self.addSeparator()
        self.save_button = QPushButton(trs('保存'))
        self.addWidget(self.save_button)
        self.export_button = QPushButton(trs('检查 / 导出'))
        self.addWidget(self.export_button)

    def set_step(self, index):
        for i, button in enumerate(self._step_actions):
            button.setChecked(i == index)
        self.next_button.setText(trs('完成' if index >= len(self._step_actions) - 1 else '下一步'))

    def bind_save(self, callback):
        self.save_button.clicked.connect(callback)

    def bind_export(self, callback):
        self.export_button.clicked.connect(callback)

    @property
    def step_count(self):
        return len(self._step_actions)
