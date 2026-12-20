"""Desktop scene editor for WoT assembly projects."""
import copy,json,os,re,sys,traceback
from pathlib import Path
import numpy as np
from PySide6.QtCore import Qt,QTimer
from PySide6.QtGui import QAction,QKeySequence
from PySide6.QtWidgets import (QApplication,QMainWindow,QWidget,QVBoxLayout,QFormLayout,QHBoxLayout,QTreeWidget,QTreeWidgetItem,QDockWidget,QDoubleSpinBox,QLineEdit,QComboBox,QCheckBox,QPushButton,QFileDialog,QMessageBox,QInputDialog,QPlainTextEdit,QLabel,QTabWidget,QSpinBox,QMenu,QDialog,QStackedWidget)
from .viewport import Viewport,configure_gl
from .core import Scene
from .i18n import trs, initialize_language, get_language, set_language, save_language
from .prerequisites import PREREQUISITES, check_and_install
from .app_settings import detect_client_version, load_client_settings, save_client_settings

ROOT=(Path(sys.executable).resolve().parent if getattr(sys,'frozen',False)
      else Path(__file__).resolve().parent.parent)
def _find_sample():
    """Locate the bundled Mark_V sample ZIP from any checkout location.

    Checks WOT_WORKSHOP_SAMPLE first, then package-relative locations, and
    only falls back to the legacy absolute Windows path (which is useless
    on Linux/macOS) when nothing else exists."""
    candidates = []
    if os.environ.get('WOT_WORKSHOP_SAMPLE'):
        candidates.append(Path(os.environ['WOT_WORKSHOP_SAMPLE']))
    candidates.extend((ROOT / 'samples' / 'Mark_V.zip', ROOT / 'Mark_V.zip',
                       ROOT / 'artifacts' / 'Mark_V.zip'))
    candidates.append(Path(r'G:\Builders Workshop\Blender Source File\02_通用三维文件\Tanks\Mark_V.zip'))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[-1]


SAMPLE = _find_sample()
ROLES=['mesh','hull','chassis','turret','gun','muzzle','attachment','track_left','track_right','wheel','collision','physics','trigger','empty']


def instance_world_position(instance):
    """Absolute placement recorded by the part wizard for one instance.

    The wizard keeps the delta the user dragged (position) next to the
    world_position it drew; older callers only carry a delta, so fall through.
    """
    for key in ('world_position','position'):
        value=instance.get(key)
        if value:return [float(v) for v in value]
    return [0.0,0.0,0.0]


def instance_transform(instance):
    """(world position, rotation degrees, scale) of one assembly instance."""
    return (instance_world_position(instance),
            [float(v) for v in instance.get('rotation_deg') or (0.0,0.0,0.0)],
            [float(v) for v in instance.get('scale') or (1.0,1.0,1.0)])


def role_instance_position(instances,role):
    """World position of the first instance of a role, or None."""
    for instance in instances or []:
        if instance.get('role')==role:return instance_world_position(instance)
    return None


def import_assembly_instances(scene,sources,instances,cache_root):
    """Import every wizard instance as its own nodes, keeping its transform.

    Duplicates are real copies: each instance gets its own nodes tagged with
    instance_id, placed at the world transform the wizard preview showed.
    """
    from .component_library import import_part
    imported=[]
    for index,instance in enumerate(instances or []):
        part=instance.get('part')
        if not part:continue
        position,rotation_deg,scale=instance_transform(instance)
        tag='%02d_%s' % (index,instance.get('instance_id') or 'part')
        nodes=import_part(scene,sources,part,Path(cache_root)/re.sub(r'[^A-Za-z0-9_.-]+','-',str(tag)))
        for node in nodes:
            node.position=list(position)
            node.rotation=list(rotation_deg)
            node.scale=list(scale)
            node.settings.update(instance_id=str(instance.get('instance_id') or ''),
                                 assembly_role=str(instance.get('role') or ''))
        imported.extend(nodes)
    return imported

class Window(QMainWindow):
    def __init__(self):
        super().__init__();self.setWindowTitle(trs('WoT 坦克工坊 · 开发版'));self.resize(1500,950)
        self.scene=Scene();self.project=None;self.history=[];self.future=[];self.loading=False;self.weapon_poses={};self.dirty=False;self._docks_fixed=False;self.compatibility_inventory=None;self.workbench_category=None;self.workbench_step=0
        self.scene.settings.update(export_normal_sign=-1,normal_conversion_rule='wot_N_only_v1')
        from .gui_presets import apply_gui_preset
        apply_gui_preset(self.scene)
        self.viewport=Viewport(self);self.viewport.allow_local_rotation=True;self.setCentralWidget(self.viewport);self.viewport.picked.connect(self.pick)
        self.viewport.setToolTip(self.viewport.toolTip()+'\nR → Z: world Z; R → Z → Z: local Z (same for X/Y); multi-select uses the local axis of the last-selected object')
        self.viewport.extended_picked.connect(lambda uid:self.pick(uid,extend=True))
        self.viewport.add_requested.connect(self.show_add_menu)
        self.pivot_drag=False
        self.viewport.drag_started.connect(lambda uid:self.snapshot())
        self.viewport.translated.connect(lambda uid,pos:self.guard(lambda:self.translate_from_view(uid,pos)))
        self.viewport.drag_finished.connect(lambda uid:self.selection())
        self.viewport.context_requested.connect(self.parent_menu_at)
        self.transform_session=None
        self.viewport.transform_requested.connect(lambda mode:self.guard(lambda:self.begin_keyboard_transform(mode)))
        self.viewport.transform_updated.connect(self.update_keyboard_transform)
        self.viewport.transform_finished.connect(self.finish_keyboard_transform)
        self.tree=QTreeWidget();self.tree.setHeaderLabels(['Component / Part','Type'])
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.tree.setColumnWidth(0,240);self.tree.header().setStretchLastSection(True)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.tree_menu);self.sel_order=[]
        self.tree.installEventFilter(self);self.tree.viewport().installEventFilter(self)
        self.tree.itemSelectionChanged.connect(self.selection);self.tree.itemClicked.connect(self.activate_tree_item);self.dock_left=self.dock('Scene & Parent/Child',self.tree,Qt.DockWidgetArea.LeftDockWidgetArea)
        self.viewport.selection_cleared.connect(self.tree.clearSelection)
        from .mirror_sidebar import MirrorSidebar
        self.mirror_sidebar = MirrorSidebar(self.viewport, lambda: self.scene, self.selected_ids,
            self.commit_mirror, active_getter=lambda: self.active_id())
        self.viewport.mirror_requested.connect(self.mirror_sidebar.open_for_selection)
        self.log=QPlainTextEdit();self.log.setReadOnly(True);self.log.setMaximumHeight(150);self.log.setMinimumHeight(110)
        self.dock_log=self.dock('Operation Log & Verification',self.log,Qt.DockWidgetArea.BottomDockWidgetArea)
        self.tabs=QTabWidget();self.dock_right=self.dock('Objects & Project Properties',self.tabs,Qt.DockWidgetArea.RightDockWidgetArea)
        self.build_properties();self.build_vehicle();self.build_menus()
        self.tabs.setMinimumWidth(300);self.dock_left.setMinimumWidth(240);self.dock_right.setMinimumWidth(340)
        self.viewport.setMinimumWidth(320)
        self.statusBar().showMessage(trs('X 左右 / Y 向上 / Z 前后 · 光照预设为近似，尚未完成 WoT shader 对照校准'))
        self.update_title()
        self._build_workbench_shell()
        self.prerequisite_status=QLabel('')
        self.prerequisite_status.setObjectName('prerequisite_status')
        self.statusBar().addPermanentWidget(self.prerequisite_status)
        self.prerequisite_report=None
        self.log.appendPlainText(trs('开发工作台：支持对象装配。完整游戏车辆导出与 Havok 编码逐项验收；候选资源不等于已验证成品车。'))
        QTimer.singleShot(0,self.refresh_client_inventory)
    def open_project_from_home(self):
        path, _ = QFileDialog.getOpenFileName(self, trs('打开已有工坊工程'), str(ROOT / 'projects'), trs('Workshop Project') + ' (*.wotproj *.json)')
        if not path:
            return False
        if self.dirty and QMessageBox.question(self, trs('打开工程'),
                trs('放弃当前未保存修改，打开所选工程？')) != QMessageBox.StandardButton.Yes:
            return False
        self.open_project(path)
        return True

    def _build_workbench_shell(self):
        from .workbench import WorkbenchBar, WorkbenchHome, TankModelSourcePage, AircraftTypePage
        current = self.takeCentralWidget()
        self._editor_view = current
        self._central_stack = QStackedWidget(self)
        self._home_page = WorkbenchHome(self)
        self._central_stack.addWidget(self._home_page)
        self._central_stack.addWidget(self._editor_view)
        self._tank_source_page = TankModelSourcePage(self)
        self._central_stack.addWidget(self._tank_source_page)
        self._tank_source_page.source_selected.connect(lambda source: self.guard(lambda: self.start_tank_project(source)))
        self._tank_source_page.home_requested.connect(self.enter_home)
        self._tank_source_page.resume_requested.connect(lambda: self.enter_workbench('tank', editing=True))
        self._aircraft_type_page = AircraftTypePage(self)
        self._central_stack.addWidget(self._aircraft_type_page)
        self._aircraft_type_page.home_requested.connect(self.enter_home)
        self._aircraft_type_page.aircraft_selected.connect(lambda kind: self.guard(lambda: self.choose_aircraft_type(kind)))
        self.setCentralWidget(self._central_stack)
        self._home_page.workbench_selected.connect(lambda key: self.guard(lambda: self.choose_workbench(key)))
        self._home_page.open_project_requested.connect(lambda: self.guard(self.open_project_from_home))
        self._home_page.language_requested.connect(self.change_language)
        self.workbench_bar = None
        self.menuBar().setVisible(False)
        self.legacy_toolbar.setVisible(False)
        for dock in (self.dock_left, self.dock_right, self.dock_log):
            dock.setVisible(False)
        self._central_stack.setCurrentWidget(self._home_page)
        self.setWindowTitle(trs('WoT 载具工坊'))

    def enter_home(self):
        self.workbench_category = None
        self.menuBar().setVisible(False)
        self.legacy_toolbar.setVisible(False)
        if self.workbench_bar:
            self.removeToolBar(self.workbench_bar)
            self.workbench_bar.deleteLater()
            self.workbench_bar = None
        for dock in (self.dock_left, self.dock_right, self.dock_log):
            dock.setVisible(False)
        self._central_stack.setCurrentWidget(self._home_page)
        self.setWindowTitle(trs('WoT 载具工坊'))

    def change_language(self):
        from .language_dialog import choose_language
        code = choose_language(self, current=get_language(), first_run=False)
        if not code:
            return False
        set_language(code)
        try:
            save_language(code)
        except OSError:
            QMessageBox.warning(self, trs('语言已保存'), trs('Failed to write the language setting; the selected language still applies for this session.'))
        else:
            QMessageBox.information(self, trs('语言已保存'), trs('The interface language takes effect on the next launch.'))
        return True

    def choose_workbench(self, key):
        if key == 'tank':
            return self.show_tank_sources()
        if key == 'ship_external':
            if self.scene.nodes and self.scene.settings.get('workbench_category') == 'ship_external':
                self.enter_workbench('ship_external', editing=True)
                return True
            if self.dirty and QMessageBox.question(self, trs('新建船舶工程'),
                    trs('放弃当前未保存修改，创建船舶工程？')) != QMessageBox.StandardButton.Yes:
                return False
            return self.start_ship_external()
        if key != 'helicopter_external':
            raise ValueError('Unknown workshop: ' + str(key))
        return self.show_aircraft_types()

    def show_aircraft_types(self):
        self.enter_home()
        self._central_stack.setCurrentWidget(self._aircraft_type_page)
        self.setWindowTitle(trs('WoT 飞机工坊 · 选择机型'))

    def choose_aircraft_type(self, kind):
        if kind == 'fixed_wing':
            if self.scene.nodes and self.scene.settings.get('workbench_category') == 'fixed_wing_external':
                return self.enter_workbench('fixed_wing_external', editing=True)
            if self.dirty and QMessageBox.question(self, trs('新建固定翼工程'),
                    trs('放弃当前未保存修改，创建固定翼模型工程？')) != QMessageBox.StandardButton.Yes:
                return False
            return self.start_fixed_wing_external()
        if kind != 'helicopter':
            return False
        key = 'helicopter_external'
        settings = self.scene.settings
        is_aircraft = (settings.get('workbench_category') == 'helicopter_external' or
                       'helicopter' in settings or 'z10me_ground' in settings)
        if self.scene.nodes and is_aircraft:
            return self.enter_workbench(key, editing=True)
        if self.dirty and QMessageBox.question(self, trs('新建飞机工程'),
                trs('放弃当前未保存修改，创建新飞机工程？')) != QMessageBox.StandardButton.Yes:
            return False
        if not self.start_helicopter_external():
            return False
        self.enter_workbench(key, editing=True)
        self.select_workbench_step(0)
        return True

    def show_tank_sources(self):
        self.enter_home()
        self._tank_source_page.resume_button.setVisible(bool(self.scene.nodes) and
            not any(key in self.scene.settings for key in ('helicopter', 'z10me_ground')) and
            self.scene.settings.get('workbench_category') not in ('helicopter_external', 'fixed_wing_external', 'ship_external'))
        self._central_stack.setCurrentWidget(self._tank_source_page)
        self.setWindowTitle(trs('WoT 坦克工坊 · 选择模型来源'))

    def start_tank_project(self, source):
        if source not in ('combine', 'obj'):
            raise ValueError('Unknown model source: ' + str(source))
        if self.dirty and QMessageBox.question(self, trs('新建坦克工程'),
                trs('放弃当前未保存修改，创建新坦克工程？')) != QMessageBox.StandardButton.Yes:
            return False
        if not self.start_linear_workflow(source=source, model_only=True):
            return False
        if self.project is not None:
            return True
        self.scene.settings['model_source'] = self.scene.settings.get('workflow', {}).get('source', source)
        self.enter_workbench('tank', editing=True)
        self.select_workbench_step(0)
        return True

    def enter_workbench(self, key, *, editing=None):
        from .workbench import WORKBENCHES, WorkbenchBar, normalize_workbench, workbench_spec
        key = normalize_workbench(key)
        if key not in WORKBENCHES and key != 'fixed_wing_external':
            raise ValueError('Unknown build workbench: ' + str(key))
        if editing is None:
            editing = self.project is not None
        if key == 'tank':
            if not editing and not self.scene.nodes:
                return self.show_tank_sources()
            editing = True
        self.mirror_sidebar.cancel()
        if self.workbench_bar:
            self.removeToolBar(self.workbench_bar)
            self.workbench_bar.deleteLater()
        self.workbench_category = key
        self.workbench_step = 0
        self.scene.settings['workbench_category'] = key
        self.workbench_bar = WorkbenchBar(key, self, editing=editing)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self.workbench_bar)
        self.workbench_bar.step_selected.connect(lambda index: self.guard(lambda: self.select_workbench_step(index)))
        self.workbench_bar.next_requested.connect(lambda: self.guard(self.next_workbench_step))
        self.workbench_bar.home_requested.connect(self.enter_home)
        self.workbench_bar.bind_save(lambda: self.guard(self.save))
        self.workbench_bar.undo_button.clicked.connect(lambda: self.guard(self.undo))
        self.workbench_bar.redo_button.clicked.connect(lambda: self.guard(self.redo))
        self.workbench_bar.bind_export(lambda: self.guard(self.review_current_workbench))
        if key == 'fixed_wing_external':
            self.workbench_bar.export_button.setText(trs('游戏导出（待接入）'))
            self.workbench_bar.export_button.setEnabled(False)
            self.workbench_bar.next_button.setVisible(False)
        self.workbench_bar.set_step(0)
        self.menuBar().setVisible(False)
        self.legacy_toolbar.setVisible(False)
        for dock in (self.dock_left, self.dock_right, self.dock_log):
            dock.setVisible(True)
        self._central_stack.setCurrentWidget(self._editor_view)
        for index in range(self.tabs.count()):
            self.tabs.setTabVisible(index, key != 'helicopter_external' or index not in (1, 2, 4))
        if key in ('fixed_wing_external', 'ship_external'):
            self.tabs.setCurrentIndex(0)
            self.dock_right.hide()
        elif key == 'helicopter_external':
            self.tabs.setCurrentIndex(0)
        self.update_title()
        self.log.appendPlainText('Entering workbench: ' + workbench_spec(key)['title'])
        if not editing and not self.scene.nodes:
            QTimer.singleShot(0, lambda: self.guard(lambda: self.start_category_project(key)))

    def select_workbench_step(self, index):
        if not self.workbench_bar:
            return
        self.workbench_step = max(0, min(index, self.workbench_bar.step_count - 1))
        self.workbench_bar.set_step(self.workbench_step)
        self.log.appendPlainText('Workbench step: %d' % (self.workbench_step + 1))
        if not self.scene.nodes:
            return
        if self.workbench_category == 'fixed_wing_external':
            if self.workbench_step == 1:
                return self.open_fixed_wing_gear_test()
            if self.workbench_step == 2:
                return self.open_fixed_wing_roll_test()
            self.viewport.frame_all()
            return
        if self.workbench_category == 'ship_external':
            return self.edit_ship_section(self.workbench_step)
        if self.workbench_category == 'helicopter_external':
            return self.edit_helicopter_section(self.workbench_step)
        return self.edit_existing_project_section(self.workbench_step)

    def open_fixed_wing_gear_test(self, *, auto_play=False):
        if self.workbench_category != 'fixed_wing_external':
            raise ValueError('Open a fixed-wing project first.')
        from .landing_gear_editor import run_landing_gear_test
        if self.workbench_bar:
            self.workbench_step = 1
            self.workbench_bar.set_step(1)
        return run_landing_gear_test(self, auto_play=auto_play)

    def open_fixed_wing_roll_test(self, *, auto_play=False):
        if self.workbench_category != 'fixed_wing_external':
            raise ValueError('Open a fixed-wing project first.')
        from .fixed_wing_roll_editor import run_roll_pivot_editor
        if self.workbench_bar:
            self.workbench_step = 2
            self.workbench_bar.set_step(2)
        return run_roll_pivot_editor(self, auto_play=auto_play)

    def open_sail_preview(self, *, auto_play=True):
        if not self.scene.nodes:
            raise ValueError('Open a ship project that has sail bindings first.')
        from .sail_preview_dialog import run_sail_preview
        return run_sail_preview(self, auto_play=auto_play)

    def edit_ship_section(self, index):
        if index == 3:
            from .design_workflow import run_armor_stage
            return run_armor_stage(self, show_intro=False, load_native=False)
        if index == 5:
            return self.review_ship()
        from .ship_editor import run_ship_editor
        section = {0:'model', 1:'water', 2:'weapons', 4:'modules'}[index]
        return run_ship_editor(self, section)

    def review_current_workbench(self):
        if self.workbench_category == 'ship_external':
            return self.review_ship()
        if self.workbench_category == 'helicopter_external':
            return self.review_helicopter()
        return self.review_design()

    def review_ship(self):
        from .ship_workflow import validate_ship
        report = validate_ship(self.scene)
        dialog = QDialog(self)
        dialog.setObjectName('ship_review_dialog')
        dialog.setWindowTitle(trs('船舶工坊 · 检查与导出'))
        dialog.resize(760, 560)
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit(dialog)
        text.setReadOnly(True)
        text.setPlainText(report['text'])
        layout.addWidget(text)
        row = QHBoxLayout()
        save = QPushButton(trs('保存船舶工程'), dialog)
        save.clicked.connect(lambda: self.guard(self.save))
        export = QPushButton(trs('导出船舶设计包'), dialog)
        export.setEnabled(report['ok'])
        exported = []
        def finish():
            result = self.export_ship_design()
            if result:
                exported.append(result)
                dialog.accept()
        export.clicked.connect(lambda: self.guard(finish))
        close = QPushButton(trs('返回编辑'), dialog)
        close.clicked.connect(dialog.reject)
        for button in (save, export, close):
            row.addWidget(button)
        layout.addLayout(row)
        try:
            dialog.exec()
            return bool(exported)
        finally:
            dialog.deleteLater()

    def export_ship_design(self, output_dir=None):
        from datetime import datetime
        from .ship_workflow import export_ship_project
        from .vehicle_setup import filename_stem_from_display
        if output_dir is None:
            parent = QFileDialog.getExistingDirectory(self, trs('选择船舶设计包输出父目录'), str(ROOT))
            if not parent:
                return False
            name = self.scene.settings.get('vehicle', {}).get('display_name', 'Ship')
            output_dir = Path(parent) / (filename_stem_from_display(name) + '_ship_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        result = export_ship_project(self.scene, output_dir)
        self.log.appendPlainText('Ship design package exported: ' + str(result))
        QMessageBox.information(self, trs('船舶设计包已导出'), str(result) + '\nContains the project, sailing config and check report.')
        return result

    def start_ship_external(self, path=None, display=None):
        from .ship_workflow import import_ship_model
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, trs('导入船舶外部模型'), str(ROOT / 'Model reference'), 'Model (*.obj *.zip)')
            if not path:
                return False
        if display is None:
            display, accepted = QInputDialog.getText(self, 'Ship project', 'Ship name', text=Path(path).stem)
            if not accepted or not display.strip():
                return False
        scene, report = import_ship_model(path, display)
        self.mirror_sidebar.cancel()
        self.scene = scene
        self.project = None
        self.history = []; self.future = []; self.sel_order = []
        self.weapon_poses = {}; self.rig_state = None
        for key, value in scene.settings.get('vehicle', {}).items():
            if key in self.vehicle:
                self.vehicle[key].setText(str(value))
        self.host_vehicle.clear()
        self.dirty = True
        self.refresh()
        self.enter_workbench('ship_external', editing=True)
        self.viewport.frame_all()
        self.log.appendPlainText('Ship model imported: ' + display + '; the six-step ship editing flow is ready.')
        return True

    def edit_helicopter_section(self, index):
        if index in (0, 1, 2, 3):
            from .helicopter_editor import run_helicopter_editor
            return run_helicopter_editor(self, ('model', 'rotors', 'flight', 'effects')[index])
        if index == 4:
            from .existing_project_editor import run_existing_project_editor
            return run_existing_project_editor(self, 'weapons')
        if index == 5:
            from .design_workflow import run_armor_stage
            return run_armor_stage(self, show_intro=False)
        if index == 6:
            return self.review_helicopter()

    def review_helicopter(self):
        from .helicopter_config import default_config, validate_config
        config = validate_config(default_config(self.scene), self.scene)
        missing = [label for key, label in (('main_rotor', 'Main rotor'), ('tail_rotor', 'Tail rotor'))
                   if not config[key].get('node_id')]
        if missing:
            raise ValueError('Bind these on the main and tail rotors first: ' + '、'.join(missing))
        from .helicopter_review import run_helicopter_review
        return run_helicopter_review(self)

    def edit_existing_project_section(self, index):
        if index in (0, 1, 2):
            from .existing_project_editor import run_existing_project_editor
            return run_existing_project_editor(self, ('model', 'weapons', 'mobility')[index])
        if index == 3:
            from .design_workflow import run_armor_stage
            return run_armor_stage(self, show_intro=False)
        if index == 4:
            from .internal_modules_dialog import run_internal_modules_stage
            return run_internal_modules_stage(self)
        if index == 5:
            self.tabs.setCurrentIndex(5)
            self.dock_right.show()
            return
        if index == 6:
            return self.review_design()

    def next_workbench_step(self):
        if self.workbench_category == 'fixed_wing_external':
            return
        if not self.scene.nodes:
            raise ValueError('Complete the model import or component assembly in the current workbench first.')
        if self.workbench_step >= self.workbench_bar.step_count - 1:
            return self.review_current_workbench()
        self.select_workbench_step(self.workbench_step + 1)

    def start_category_project(self, key):
        if key == 'ship_external':
            return self.start_ship_external()
        if key == 'fixed_wing_external':
            return self.start_fixed_wing_external()
        if key == 'tank_component':
            return self.start_tank_project('combine')
        if key == 'tank_external':
            return self.start_tank_project('obj')
        if key == 'tank':
            return self.show_tank_sources()
        return self.start_helicopter_external()

    def start_fixed_wing_external(self, path=None, display=None):
        from .fixed_wing import import_fixed_wing_model
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, trs('导入固定翼外部模型'),
                str(ROOT / 'Model reference'), 'Model (*.obj *.zip)')
            if not path:
                return False
        if display is None:
            display, accepted = QInputDialog.getText(self, 'Fixed-wing project', 'Aircraft name', text=Path(path).stem)
            if not accepted or not display.strip():
                return False
        scene = import_fixed_wing_model(path, display)
        self.mirror_sidebar.cancel()
        self.scene = scene
        self.project = None
        self.history = []; self.future = []; self.sel_order = []
        self.weapon_poses = {}; self.rig_state = None
        self.dirty = True
        self.refresh()
        self.enter_workbench('fixed_wing_external', editing=True)
        self.viewport.frame_all()
        self.log.appendPlainText('Fixed-wing model imported: %s; current stage: airframe model.' % display)
        return True

    def start_helicopter_external(self):
        from .vehicle_setup import default_vehicle_settings
        display, ok = QInputDialog.getText(self, 'Helicopter identity', 'Helicopter name', text='New helicopter')
        if not ok or not display.strip():
            return False
        path, _ = QFileDialog.getOpenFileName(self, trs('导入直升机外部模型'), '', 'Model (*.obj *.zip)')
        if not path:
            return False
        values = default_vehicle_settings(display.strip())
        values.update({'nation':'china','class':'lightTank','level':'10'})
        scene = Scene()
        scene.settings.update(vehicle=values, workbench_category='helicopter_external',
                              workflow={'mode':'new','source':'obj','step':'external_model'},
                              export_normal_sign=-1, normal_conversion_rule='wot_N_only_v1')
        imported = scene.import_zip(path) if path.lower().endswith('.zip') else scene.import_obj(path)
        for node in imported:
            node.settings['aircraft_role'] = 'airframe'
        self.scene = scene
        self.project = None
        self.history=[]; self.future=[]; self.dirty=True
        self.refresh(); self.viewport.frame_all(); self.update_title()
        self.log.appendPlainText('Helicopter external model imported: %s' % path)
        return True

    def dock(self,name,widget,area):
        dock=QDockWidget(name,self);dock.setWidget(widget);self.addDockWidget(area,dock);return dock
    def action(self,menu,title,fn,key=None):
        a=QAction(title,self);a.triggered.connect(lambda _=False:self.guard(fn))
        if key:a.setShortcut(QKeySequence(key))
        menu.addAction(a);return a
    def guard(self,fn):
        try:return fn()
        except Exception as e:
            detail=traceback.format_exc();self.log.appendPlainText(detail)
            print(detail,file=sys.stderr,flush=True)
            QMessageBox.critical(self,trs('操作未完成'),str(e))
    def build_menus(self):
        f=self.menuBar().addMenu('File')
        self.save_actions = []
        for title,fn,key in [('New',self.new,'Ctrl+N'),('Open Project',self.open_project,'Ctrl+O'),('Save Project',self.save,'Ctrl+S'),('Save Project As',lambda:self.save(True),'Ctrl+Shift+S'),('Import OBJ / ZIP / static WoT model',self.import_file,'Ctrl+I'),('Import Mark_V case',lambda:self.import_file(str(SAMPLE)),None),('Mark_V Quick Assembly (naming rules)',self.rig_mark_v,None),('Export assembly OBJ',self.export_obj,None)]:
            action = self.action(f,title,fn,key)
            if key in ('Ctrl+S', 'Ctrl+Shift+S'):
                action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
                self.addAction(action)
                self.save_actions.append(action)
        self.action(f,'Add parts from existing tank',self.import_component_library)
        self.action(f,'Refresh native part preview (keep coordinates)',self.refresh_native_preview)
        e=self.menuBar().addMenu('Edit')
        self.undo_action = self.action(e,'Undo',self.undo,'Ctrl+Z')
        self.redo_action = self.action(e,'Redo',self.redo,'Ctrl+Y')
        self.redo_action.setShortcuts([QKeySequence('Ctrl+Y'), QKeySequence('Ctrl+Shift+Z')])
        # Hidden menu actions have no active shortcut widget in the workbench shell.
        # Register the same actions on the window; native text editors retain their
        # ShortcutOverride handling, and modal dialogs keep their own undo stacks.
        for action in (self.undo_action, self.redo_action):
            action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            self.addAction(action)
        self.action(e,'Delete selected',self.delete,'Delete')
        a=self.menuBar().addMenu('Assembly & Mounts')
        for title,fn in [('Build component group from selection',self.group),('Create Empty',self.empty),('Parent to last-picked (Ctrl+P)',self.parent_to_active),('Clear parent (keep world position)',self.unparent),('Move pivot (keep child position)',self.pivot),('Source axis & unit conversion',self.convert_axes)]:self.action(a,title,fn,('Ctrl+P' if title.startswith('Last-picked') else None))
        self.action(a,'Add empty pivot (Shift+A)',self.show_add_menu)
        self.action(a,'Set pivot (last-selected empty)',self.set_rotation_pivot)
        self.action(a,'Check WoT pivot mapping',self.check_pivot_mapping)
        v=self.menuBar().addMenu('View')
        self.action(v,'Local preview: hangar lighting (approximate)',lambda:self.mode('hangar'));self.action(v,'Local preview: battle lighting (approximate)',lambda:self.mode('battle'))
        self.action(v,'Focus all',self.viewport.frame_all,'F');self.action(v,'Toggle wireframe',self.wire)
        self.action(v,'Perspective / Orthographic',self.ortho)
        self.action(v,'Move axis: world / local',self.toggle_gizmo_space)
        self.action(v,'Move axis: part / Empty pivot only',self.toggle_pivot_drag)
        for title,yaw,pitch in [('Front',0,0),('Back',180,0),('Left',-90,0),('Right',90,0),('Top',0,89)]:
            self.action(v,title,lambda y=yaw,p=pitch:self.angle(y,p))
        for title,index in [('Turret & Gun',1),('Tracks & Chassis',2),('Materials & Textures',3),('Havok & Armor',4),('Vehicle Data',5)]:
            m=self.menuBar().addMenu(title);self.action(m,'Open property panel',lambda i=index:self.tabs.setCurrentIndex(i))
        r=self.menuBar().addMenu('Original resources');self.action(r,'Browse PKG / wotmod contents',self.package_browser)
        self.action(r,'Game native view comparison: hangar',lambda:self.show_game_render('hangar'))
        self.action(r,'Game native view comparison: battle',lambda:self.show_game_render('battle'))
        self.action(r,'Battle mounts: battle positions of turret and gun…',self.edit_battle_mount)
        self.action(r,'Repair native preview texture binding (keep custom)',self.repair_native_materials)
        tools=self.menuBar().addMenu('Tools')
        self.action(tools,'Ship sail cloth and retraction preview',self.open_sail_preview)
        x=self.menuBar().addMenu('Review & Export');self.action(x,'Check current project',self.validate);self.action(x,'Model load diagnostics (crash troubleshooting)',self.show_load_diagnostics)
        self.action(x,'Manage installed mods: unload the combined vehicle package',self.manage_installed_mods)
        self.action(x,'Tank presentation & armor design',self.edit_armor_design)
        self.action(x,'Review & export steps',self.review_design)
        self.action(x,'Export static model resource candidate',self.export_candidate)
        self.action(x,'Package resource directory per TAP rules',self.package_staging)
        self.action(x,'Export compiled mechanic fragments to res_mods',self.export_scripts)
        self.action(x,'Capabilities & acceptance status',self.capabilities)
        bar=self.addToolBar('Legacy editing tools');bar.setMovable(False);self.legacy_toolbar=bar
        for text,fn in [('Import',self.import_file),('Group',self.group),('Empty',self.empty),('Add pivot',self.show_add_menu),('Set pivot',self.set_rotation_pivot),('Set parent',self.parent_to_active),('Hangar',lambda:self.mode('hangar')),('Battle',lambda:self.mode('battle')),('Focus',self.viewport.frame_all),('Save',self.save)]:
            a=QAction(text,self);a.triggered.connect(lambda checked=False,f=fn:self.guard(f));bar.addAction(a)
        bar.addSeparator();self.workflow_label=QLabel(trs('  外观装配 → 装甲设计 → 检查与导出  '));bar.addWidget(self.workflow_label)
        self.workflow_next=QPushButton(trs('下一步：设计外观 →'));self.workflow_next.setObjectName('workflow_next_button');self.workflow_next.clicked.connect(lambda:self.guard(self.next_design_step));bar.addWidget(self.workflow_next)
    def next_design_step(self):
        if not self.scene.nodes:raise ValueError('Import and assemble the tank appearance first.')
        from .design_workflow import run_armor_stage,run_review_stage
        if self.scene.settings.get('workflow_stage')=='armor_done':return run_review_stage(self)
        result=run_armor_stage(self)
        self.update_workflow_step()
        return result
    def show_game_render(self,mode='hangar'):
        from .game_render_view import GameRenderDialog
        root=self.client_root.text().strip()
        if not root:
            QMessageBox.information(self,trs('选择 WoT 客户端目录'),trs('Please select the WoT client directory on the "Vehicle" page first.'))
            return None
        return GameRenderDialog(self,client_root=root,mode=mode).exec()
    def update_battle_mount_state(self):
        if not hasattr(self,'battle_follow'):
            return
        follow=self.battle_follow.isChecked()
        for spins in self.battle_spins.values():
            for spin in spins:
                spin.setEnabled(not follow)
        self.battle_note.setText('Follow hangar by default: turret/gun battle positions are taken from the post-export hangar mounts.'
                                 if follow else
                                 'Set separately: the values below are written to the battle mounts, and on export private visual resources are generated for this independent new vehicle.')
    def read_battle_mount(self):
        from .battle_mount_dialog import BattleMountDialog
        from .vehicles import ClientSources
        source=ClientSources(self.client_root.text().strip(),self.client_version.text())
        host=self.host_vehicle.currentText().strip()
        if not host:raise ValueError('Select the original host vehicle first.')
        dialog=BattleMountDialog(self,self.scene,source,self.vehicle['nation'].text(),host)
        for key,spins in self.battle_spins.items():
            for spin,value in zip(spins,dialog.status_values.get(key,[])):
                spin.setValue(float(value))
        self.log.appendPlainText('Current battle mount values: '+dialog.status_label.text().replace('\n','；'))
    def save_battle_mount(self):
        if self.battle_follow.isChecked():
            self.scene.settings.pop('battle_mount',None)
            self.mark_dirty()
            self.log.appendPlainText(trs('战斗坐标：跟随车库（默认）；战斗与车库使用相同挂点。'))
            return None
        payload={'separate':True}
        for key,spins in self.battle_spins.items():
            payload[key]=[spin.value() for spin in spins]
        self.snapshot();self.scene.settings['battle_mount']=payload;self.mark_dirty()
        self.log.appendPlainText('Battle coordinates: set separately '+json.dumps({k:v for k,v in payload.items() if k!='separate'},ensure_ascii=False))
        return payload
    def edit_battle_mount(self):
        from .battle_mount_dialog import show_battle_mount
        self.snapshot()
        result=show_battle_mount(self)
        if result is None:
            return None
        self.mark_dirty()
        self.log.appendPlainText('Battle mounts: '+(json.dumps(result,ensure_ascii=False) if result else 'Not modified; using the original shared visual resources.'))
        return result
    def apply_validated_gui_preset(self):
        from .gui_presets import apply_gui_preset
        self.snapshot()
        report=apply_gui_preset(self.scene)
        self.mark_dirty();self.refresh()
        self.log.appendPlainText('Applied verified GUI preset: '+json.dumps(report,ensure_ascii=False))
        return report
    def apply_chassis_settings(self):
        from .chassis_settings import configure_physical_chassis
        enabled,offset=self.chassis_settings.values()
        self.snapshot()
        report=configure_physical_chassis(self.scene,enabled,offset)
        self.mark_dirty();self.refresh()
        self.log.appendPlainText('Physical chassis and superstructure height: '+json.dumps(report,ensure_ascii=False))
        return report
    def repair_native_materials(self):
        from .native import reload_native_material_maps
        self.snapshot()
        report=reload_native_material_maps(self.scene,list(self.scene.nodes))
        if report['updated']:self.mark_dirty();self.refresh_view();self.selection()
        self.log.appendPlainText('Native preview texture binding repair: '+json.dumps(report,ensure_ascii=False))
        return report
    def edit_armor_design(self):
        if not self.scene.nodes:raise ValueError('Import and assemble the tank appearance first.')
        from .design_workflow import run_armor_stage
        result=run_armor_stage(self);self.update_workflow_step();return result
    def review_design(self):
        if self.workbench_category == 'ship_external':
            return self.review_ship()
        from .design_workflow import run_review_stage
        return run_review_stage(self)
    def update_workflow_step(self):
        if hasattr(self,'workflow_next'):
            done=self.scene.settings.get('workflow_stage')=='armor_done'
            self.workflow_next.setText('Next: review & export →' if done else 'Next: design presentation →')
    def page(self,title):
        from PySide6.QtWidgets import QScrollArea
        w=QWidget();form=QFormLayout(w);form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        area=QScrollArea();area.setWidgetResizable(True);area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        area.setWidget(w);self.tabs.addTab(area,title);return form
    def spin(self,lo=-100000,hi=100000,value=0):
        s=QDoubleSpinBox();s.setRange(lo,hi);s.setDecimals(5);s.setSingleStep(.01);s.setValue(value);return s
    def build_properties(self):
        f=self.page('Transform');self.name=QLineEdit();f.addRow('Name',self.name)
        self.role=QComboBox();self.role.addItems(ROLES);f.addRow('Type',self.role)
        self.visible=QCheckBox(trs('可见'));self.visible.setChecked(True);f.addRow(self.visible)
        self.transforms={}
        for field,label in [('position','Position m'),('rotation','Rotation °'),('scale','Scale')]:
            sp=[]
            for axis in 'XYZ':
                s=self.spin(value=1 if field=='scale' else 0);s.setDecimals(4);s.setMinimumWidth(80)
                f.addRow(f'{label} {axis}',s);sp.append(s)
            self.transforms[field]=sp
        b=QPushButton(trs('应用对象属性'));b.clicked.connect(lambda:self.guard(self.apply));f.addRow(b)
        f.addRow(QLabel(trs('战斗坐标（车库修改后战斗不变：战斗读取部件视觉中的挂点）')))
        self.battle_follow=QCheckBox(trs('战斗坐标与车库一致（默认）'));self.battle_follow.setChecked(True)
        f.addRow(self.battle_follow)
        self.battle_spins={'turret_joint':[],'gun_joint':[]}
        for key,label in [('turret_joint','Battle turret'),('gun_joint','Battle gun')]:
            row=QWidget();layout=QHBoxLayout(row);layout.setContentsMargins(0,0,0,0)
            for axis in 'XYZ':
                s=self.spin();s.setDecimals(6);s.setMinimumWidth(72);layout.addWidget(s);self.battle_spins[key].append(s)
            f.addRow(label+' X/Y/Z',row)
        row=QWidget();layout=QHBoxLayout(row);layout.setContentsMargins(0,0,0,0)
        read=QPushButton(trs('读取当前战斗值'));read.clicked.connect(lambda:self.guard(self.read_battle_mount));layout.addWidget(read)
        save=QPushButton(trs('保存战斗坐标'));save.clicked.connect(lambda:self.guard(self.save_battle_mount));layout.addWidget(save)
        f.addRow(row)
        self.battle_follow.stateChanged.connect(lambda _s:self.update_battle_mount_state())
        self.battle_note=QLabel(trs('默认跟随车库：炮塔/火炮战斗位置取导出后车库挂点。取消勾选可单独设置。'))
        self.battle_note.setWordWrap(True);f.addRow(self.battle_note)
        self.update_battle_mount_state()
        self.world_label=QLabel(trs('选择对象后显示世界坐标'));self.world_label.setWordWrap(True);f.addRow(self.world_label)
        self.pivot_info=QLabel(trs('转轴：Shift+A 添加；先选模型，最后选空物体。'));self.pivot_info.setWordWrap(True);f.addRow(self.pivot_info)
        b=QPushButton(trs('设置转轴（最后选中的空物体）'));b.clicked.connect(lambda:self.guard(self.set_rotation_pivot));f.addRow(b)
        f.addRow(QLabel(trs('局部坐标相对于父级；转轴编辑使用单独的菜单操作。')))
        f=self.page('Weapons');self.weapon={}
        for key,label,default in [('yaw_min','Yaw min °',-180),('yaw_max','Yaw max °',180),
                                  ('pitch_min','Depression ° (downward, positive)',10),('pitch_max','Elevation ° (upward, positive)',20),
                                  ('rotation_speed','Traverse speed °/s',30),('reload','Reload s',8),('recoil','Recoil m',.2),('volley_delay','Volley interval s',.1)]:
            s=self.spin(0,90,default) if key in ('pitch_min','pitch_max') else self.spin(value=default)
            f.addRow(label,s);self.weapon[key]=s
        self.pitch_write_label=QLabel();self.pitch_write_label.setObjectName('pitch_write_label');self.pitch_write_label.setWordWrap(True)
        f.addRow('XML written value',self.pitch_write_label)
        self.weapon['pitch_min'].valueChanged.connect(self.update_pitch_write_label)
        self.weapon['pitch_max'].valueChanged.connect(self.update_pitch_write_label)
        note=QLabel(trs('俯角/仰角填正值；写入时按 WoT “向下为正”约定取负：minPitch = −仰角，maxPitch = −俯角。\n写入车辆 XML 的 guns 块；guns.xml 中的共享值被车辆值覆盖。'))
        note.setWordWrap(True);f.addRow(note)
        self.update_pitch_write_label()
        self.control=QComboBox();self.control.addItems(['main','independent','follow','fixed','ai']);f.addRow('Control mode',self.control)
        self.firegroup=QLineEdit('main');f.addRow('Fire group',self.firegroup)
        self.yaw_preview=self.spin(-180,180);self.pitch_preview=self.spin(-90,90)
        f.addRow('Preview yaw °',self.yaw_preview);f.addRow('Preview pitch °',self.pitch_preview)
        self.recoil_preview=self.spin(0,1,0);f.addRow('Recoil preview 0-1',self.recoil_preview)
        self.yaw_preview.valueChanged.connect(self.update_weapon_preview);self.pitch_preview.valueChanged.connect(self.update_weapon_preview);self.recoil_preview.valueChanged.connect(self.update_weapon_preview)
        b=QPushButton(trs('重置全部武器预览'));b.clicked.connect(self.reset_weapon_preview);f.addRow(b)
        b=QPushButton(trs('检查整车武器装配'));b.clicked.connect(lambda:self.guard(self.check_weapon_rig));f.addRow(b)
        b=QPushButton(trs('导出武器装配配置 JSON'));b.clicked.connect(lambda:self.guard(self.export_weapon_rig));f.addRow(b)
        b=QPushButton(trs('保存武器配置'));b.clicked.connect(lambda:self.guard(self.save_weapon));f.addRow(b)
        b=QPushButton(trs('检查成品俯仰（回读 wotmod）'));b.setObjectName('check_mod_pitch_button');b.clicked.connect(lambda:self.guard(self.check_mod_pitch));f.addRow(b)
        note=QLabel(trs('动画预览用于绑定检查；独立吊舱火炮运行脚本仍需对应的导出适配。'));note.setWordWrap(True);f.addRow(note)
        f=self.page('Tracks')
        from .chassis_settings import ChassisSettingsWidget
        self.chassis_settings=ChassisSettingsWidget(self)
        self.chassis_settings.apply_requested.connect(lambda:self.guard(self.apply_chassis_settings))
        f.addRow(self.chassis_settings)
        self.gui_preset_status=QLabel();self.gui_preset_status.setWordWrap(True);self.gui_preset_status.setObjectName('gui_preset_status');f.addRow(self.gui_preset_status)
        preset_button=QPushButton(trs('应用已验收预设（保留手动设置）'));preset_button.setObjectName('apply_validated_gui_preset');preset_button.clicked.connect(lambda:self.guard(self.apply_validated_gui_preset));f.addRow(preset_button)
        self.track_mode=QComboBox();self.track_mode.addItems(['static','uv_scroll','physical']);f.addRow('Track mode',self.track_mode)
        self.track_speed=self.spin(value=1);f.addRow('UV scroll speed',self.track_speed)
        self.wheel_radius=self.spin(.001,100,.4);f.addRow('Wheel radius m',self.wheel_radius)
        self.track_reverse=QCheckBox(trs('反转'));f.addRow(self.track_reverse)
        b=QPushButton(trs('保存履带配置'));b.clicked.connect(lambda:self.guard(self.save_track));f.addRow(b)
        b=QPushButton(trs('转换履带纹理（99A 通道）'));b.clicked.connect(lambda:self.guard(self.convert_track));f.addRow(b)
        b=QPushButton(trs('应用履带材质名'));b.clicked.connect(lambda:self.guard(self.apply_track_names));f.addRow(b)
        note=QLabel(trs('通道按已验收的 99A/UML 结论：ANM R=遮罩，G=255−源法线 G，B=0，A=源法线 R；此 Y 翻转遵循 WT 源约定。AO 写 G，GMM R=高光/G=金属度。输出带完整 mipmap 的 DXT5。'));note.setWordWrap(True);f.addRow(note)
        f=self.page('Materials');self.texture=QLineEdit();f.addRow('AM / Diffuse',self.texture)
        b=QPushButton(trs('选择 AM 纹理'));b.clicked.connect(self.choose_texture);f.addRow(b)
        self.material_maps={}
        for slot,label in [('normal','Normal ANM / RGB'),('gmm','GMM (R=specular/G=metallic/B=paint)'),('ao','AO'),('detail','Detail map (optional)')]:
            row=QWidget();layout=QHBoxLayout(row);layout.setContentsMargins(0,0,0,0);entry=QLineEdit();button=QPushButton(trs('选择'));layout.addWidget(entry);layout.addWidget(button)
            button.clicked.connect(lambda checked=False,e=entry:self.choose_map(e));self.material_maps[slot]=entry;f.addRow(label,row)
        self.normal_encoding=QComboBox();self.normal_encoding.addItems(['rgb','ga','anm']);f.addRow('Normal input: RGB / legacy GA / 99A ANM',self.normal_encoding)
        self.normal_flip=QCheckBox(trs('翻转法线 Y 通道'));f.addRow(self.normal_flip)
        self.ao_channel=QComboBox();self.ao_channel.addItems(['R','G']);f.addRow('AO source channel',self.ao_channel)
        self.roughness=self.spin(0,1,.55);self.metallic=self.spin(0,1,0);f.addRow('Roughness (when no GMM)',self.roughness);f.addRow('Metallic (when no GMM)',self.metallic)
        self.alpha_test=QCheckBox(trs('启用 alpha 截断'));f.addRow(self.alpha_test)
        self.alpha=self.spin(0,1,.1);f.addRow('Clip threshold',self.alpha)
        b=QPushButton(trs('应用所选对象材质'));b.clicked.connect(lambda:self.guard(self.save_material));f.addRow(b)
        b=QPushButton(trs('检查纹理通道'));b.clicked.connect(lambda:self.guard(self.inspect_material));f.addRow(b)
        b=QPushButton(trs('转换 GA/AO 并导出 DDS'));b.clicked.connect(lambda:self.guard(self.convert_material));f.addRow(b)
        self.diagnostic=QComboBox();self.diagnostic.addItems(['Full material','Normal direction','Roughness','AO']);self.diagnostic.currentIndexChanged.connect(self.material_diagnostic);f.addRow('Diagnostic view',self.diagnostic)
        note=QLabel(trs('ANM：A=X，G=Y；仅在勾选时按源约定翻转 Y。GMM：R=高光，G=金属度；无贴图时高光=1−粗糙度。输出带完整 mipmap 的 DXT1/5；BRDF 预览为近似。'));note.setWordWrap(True);f.addRow(note)
        f=self.page('Collision');self.armor=self.spin(0,10000,100);f.addRow('Armor thickness mm',self.armor)
        self.zone=QLineEdit('armor_1');f.addRow('Armor region',self.zone)
        b=QPushButton(trs('导入装甲 OBJ'));b.clicked.connect(lambda:self.guard(lambda:self.import_file(collision=True)));f.addRow(b)
        b=QPushButton(trs('保存装甲标注'));b.clicked.connect(lambda:self.guard(self.save_armor));f.addRow(b)
        b=QPushButton(trs('OBJ→Havok 状态'));b.clicked.connect(self.havok_status);f.addRow(b)
        b=QPushButton(trs('绑定完整三分支物理输入'));b.setObjectName('bind_collision_geometry_recipe');b.clicked.connect(lambda:self.guard(self.bind_collision_geometry_recipe));f.addRow(b)
        b=QPushButton(trs('导出碰撞补丁（合并进已有车辆包）'));b.setObjectName('export_complete_collision_package');b.clicked.connect(lambda:self.guard(self.export_collision_havok));f.addRow(b)
        b=QPushButton(trs('检查 Havok（只读）'));b.clicked.connect(lambda:self.guard(self.inspect_havok));f.addRow(b)
        note=QLabel(trs('完整碰撞构建：绑定四组件物理输入 → 共同重建碰撞/物理/触发器 → 清理并回读根图 → 合并进已有车辆单包。几何变化后重建输入；逐面保留厚度与模块语义。只读按钮单独检查容器结构。'));note.setWordWrap(True);f.addRow(note)
    def build_vehicle(self):
        f=self.page('Vehicle');self.vehicle={}
        self.client_root=QLineEdit('')
        f.addRow('WoT client directory',self.client_root)
        b=QPushButton(trs('选择客户端目录'));b.clicked.connect(self.choose_client);f.addRow(b)
        self.client_version=QLineEdit('2.3.1.2');f.addRow('Client version',self.client_version)
        saved_root,saved_version=load_client_settings()
        if saved_root:self.client_root.setText(saved_root)
        if saved_version:self.client_version.setText(saved_version)
        elif saved_root:
            detected=detect_client_version(saved_root)
            if detected:self.client_version.setText(detected)
        self.client_root.editingFinished.connect(lambda:self.guard(self.apply_client_root))
        self.client_version.editingFinished.connect(self.refresh_client_inventory)
        self.client_version.editingFinished.connect(lambda:self.guard(self.remember_client_settings))
        self.client_version.editingFinished.connect(lambda:self.guard(self.ensure_prerequisites))
        self.compatibility_inventory_label=QLabel(trs('模组目录：等待扫描'));self.compatibility_inventory_label.setWordWrap(True);self.compatibility_inventory_label.setObjectName('compatibility_inventory_status');f.addRow('Compatibility scan',self.compatibility_inventory_label)
        from .vehicle_setup import make_vehicle_fields,FIELD_LABELS
        self.vehicle=make_vehicle_fields()
        for key,label in FIELD_LABELS.items():f.addRow(trs(label),self.vehicle[key])
        b=QPushButton(trs('保存车辆参数'));b.clicked.connect(lambda:self.guard(self.save_vehicle));f.addRow(b)
        self.host_vehicle=QComboBox();self.host_vehicle.setEditable(True);f.addRow('Base physics template (read-only)',self.host_vehicle)
        b=QPushButton(trs('管理已装模组：拆分组合 / 卸载车包'));b.setObjectName('manage_installed_mods_button');b.clicked.connect(lambda:self.guard(self.manage_installed_mods));f.addRow(b)
        b=QPushButton(trs('检查并自动安装前置模组'));b.setObjectName('install_prerequisites_button');b.clicked.connect(lambda:self.guard(self.install_prerequisites));f.addRow(b)
        b=QPushButton(trs('检查已装模组：ID / 包路径冲突'));b.setObjectName('installed_id_inventory_button');b.clicked.connect(lambda:self.guard(self.show_id_inventory));f.addRow(b)
        b=QPushButton(trs('加载此国家车辆目录'));b.clicked.connect(lambda:self.guard(self.load_catalog));f.addRow(b)
        self.export_normal_rule=QComboBox();self.export_normal_rule.setObjectName('export_normal_rule')
        self.export_normal_rule.addItem(trs('WoT 光照转换：反转 N，保留 T/B（已实测）'),-1)
        self.export_normal_rule.addItem(trs('兼容旧工程：保持源 N'),1)
        self.export_normal_rule.currentIndexChanged.connect(self.save_export_normal_rule)
        f.addRow('Export normal rule',self.export_normal_rule)
        self.gun_export_normal_rule=QComboBox();self.gun_export_normal_rule.setObjectName('gun_export_normal_rule')
        for label,sign in [('Default: flip gun vertex normals',0),('Keep gun vertex normals',1)]:
            self.gun_export_normal_rule.addItem(label,sign)
        self.gun_export_normal_rule.setToolTip(trs('仅用于重建的火炮模型；调整顶点 N，保留贴图、切线、索引与碰撞。'))
        self.gun_export_normal_rule.currentIndexChanged.connect(self.save_gun_export_normal_rule)
        f.addRow('Gun lighting correction',self.gun_export_normal_rule)
        note=QLabel(trs('新工程默认采用已验收的 OBJ 法线转换；仅改变导出顶点 N，位置、UV、T/B、索引和贴图不变。部件库导入的原生网格保留游戏法线，避免重复反转。已有工程按保存设置加载，未记录规则的旧工程使用验收默认。'));note.setWordWrap(True);f.addRow(note)
        b=QPushButton(trs('检查四组件'));b.clicked.connect(lambda:self.guard(self.check_component_plan));f.addRow(b)
        b=QPushButton(trs('加载诊断：骨骼 / 材质 / 几何'));b.setObjectName('load_diagnostics_button');b.clicked.connect(lambda:self.guard(self.show_load_diagnostics));f.addRow(b)
        b=QPushButton(trs('导出单个 .wotmod（TAP 兼容）'));b.clicked.connect(lambda:self.guard(self.export_tap));f.addRow(b)
        note=QLabel(trs('导出位置只生成一个 .wotmod，不含工坊程序、脚本片段、安装器或构建目录。构建与诊断保留在内部缓存。若客户端或本地库检测到 TAP，则进行兼容性检查与必要整合；若两者都没有 TAP，则按普通包导出。已有 TAP 运行模块按来源与哈希原样保留，不生成新脚本。特殊武器或多炮塔仍需其额外脚本机制的运行适配。新车辆使用独立名称与注册 ID；隐藏的秘密注册使用已有 nosecrettanks 与 offline_limiter_remover 前置。'));note.setWordWrap(True);f.addRow(note)
        for entry in self.vehicle.values():
            signal=entry.currentIndexChanged if isinstance(entry,QComboBox) else entry.valueChanged if isinstance(entry,QSpinBox) else entry.textEdited
            signal.connect(lambda *args:self.mark_dirty() if not self.loading else None)
    def save_export_normal_rule(self,*args):
        if self.loading:return
        value=self.export_normal_rule.currentData()
        if self.scene.settings.get('export_normal_sign',1)==value:return
        self.snapshot();self.scene.settings['export_normal_sign']=value
        self.scene.settings['normal_conversion_rule']='wot_N_only_v1' if value==-1 else 'source_N_legacy'
        self.log.appendPlainText('Export normal rule: '+self.export_normal_rule.currentText()+'; applies only to the exported resources; the source mesh stays unchanged.')
    def save_gun_export_normal_rule(self,*args):
        if self.loading:return
        value=self.gun_export_normal_rule.currentData()
        if value==self.scene.settings.get('gun_export_normal_sign',0):return
        self.snapshot()
        if value:self.scene.settings['gun_export_normal_sign']=value
        else:self.scene.settings.pop('gun_export_normal_sign',None)

    def sync_export_normal_rule(self,default=-1):
        value=self.scene.settings.get('export_normal_sign',default)
        self.export_normal_rule.blockSignals(True);self.export_normal_rule.setCurrentIndex(self.export_normal_rule.findData(value));self.export_normal_rule.blockSignals(False)
        combo=self.gun_export_normal_rule
        combo.blockSignals(True)
        combo.setCurrentIndex(max(0,combo.findData(self.scene.settings.get('gun_export_normal_sign',0))))
        combo.blockSignals(False)
    def selected_ids(self):return [i.data(0,Qt.ItemDataRole.UserRole) for i in self.tree.selectedItems()]
    def current(self):
        ids=self.selected_ids()
        if not ids:raise ValueError('Select an object first.')
        return self.scene.nodes[self.active_id()]
    def snapshot(self):
        # Mesh arrays are immutable during assembly; preserve references instead of copying 25MB geometry per edit.
        self.history.append((copy.deepcopy(self.scene.nodes),copy.deepcopy(self.scene.materials),copy.deepcopy(getattr(self.scene,'settings',{}))))
        self.history=self.history[-60:];self.future.clear();self.mark_dirty()
    def undo(self):
        self.mirror_sidebar.cancel()
        if self.transform_session is not None:
            self.viewport.finish_transform(False)
            self.refresh()
            return
        if not self.history:return
        self.future.append((copy.deepcopy(self.scene.nodes),copy.deepcopy(self.scene.materials),copy.deepcopy(getattr(self.scene,'settings',{}))))
        self.scene.nodes,self.scene.materials,self.scene.settings=self.history.pop();self.mark_dirty();self.refresh()
    def redo(self):
        self.mirror_sidebar.cancel()
        if self.transform_session is not None:
            self.viewport.finish_transform(False)
            self.refresh()
            return
        if not self.future:return
        self.history.append((copy.deepcopy(self.scene.nodes),copy.deepcopy(self.scene.materials),copy.deepcopy(getattr(self.scene,'settings',{}))))
        self.scene.nodes,self.scene.materials,self.scene.settings=self.future.pop();self.mark_dirty();self.refresh()
    def refresh(self):
        ids=set(self.selected_ids());self.loading=True;self.tree.clear();items={}
        for uid,n in self.scene.nodes.items():
            label=n.name.split(' [')[0]
            i=QTreeWidgetItem([label,n.role]);i.setData(0,Qt.ItemDataRole.UserRole,uid);i.setToolTip(0,n.name);items[uid]=i
        for uid,n in self.scene.nodes.items():
            if n.parent in items:items[n.parent].addChild(items[uid])
            else:self.tree.addTopLevelItem(items[uid])
            if uid in ids:items[uid].setSelected(True)
        self.tree.expandToDepth(1);self.loading=False;self.refresh_view();self.selection();self.update_workflow_step()
        self.sync_export_normal_rule()
        if hasattr(self,'chassis_settings'):self.chassis_settings.load_scene(self.scene)
        if hasattr(self,'gui_preset_status'):
            from .gui_presets import preset_status
            self.gui_preset_status.setText(preset_status(self.scene))
    def refresh_view(self,*args):
        items=[];sel=set(self.selected_ids())
        from .weapons import preview_matrices
        matrices=preview_matrices(self.scene,self.weapon_poses)
        def world(uid):return matrices[uid]
        for uid,n in self.scene.nodes.items():
            visible=n.visible;p=n.parent
            while p:
                visible=visible and self.scene.nodes[p].visible;p=self.scene.nodes[p].parent
            item={'id':uid,'matrix':world(uid),'visible':visible,'empty':not n.mesh_id,'pivot_axes':n.settings.get('rotation_pivot',{}).get('axes',list('XYZ'))}
            if n.mesh_id:
                mesh=self.scene.meshes[n.mesh_id];mat=self.scene.materials.get(mesh.material)
                color=getattr(mat,'diffuse',(.65,.67,.59)) if mat else (.65,.67,.59)
                texture=n.settings.get('preview_texture') or (getattr(mat,'diffuse_map',None) if mat else None)
                if n.role in ('collision','physics','trigger'):color=(.25,.8,.55);texture=None
                item.update(positions=mesh.positions,normals=mesh.normals,uvs=mesh.uvs,indices=mesh.indices,color=color,texture=str(texture) if texture else None,alpha_cutoff=n.settings.get('alpha_cutoff',.1),material_maps=n.settings.get('material_maps',{}),material_settings=n.settings.get('material_settings',{}),source_model=n.settings.get('source_model',''),collision=n.role in ('collision','physics','trigger'))
            items.append(item)
        self.viewport.gizmo_enabled=not any(abs(float(value))>1e-8 for pose in self.weapon_poses.values() for value in pose.values())
        self.viewport.selected=sel;self.viewport.active=self.active_id() if sel else None;self.viewport.set_items(items)
    def selection(self):
        if self.loading:return
        ids=self.selected_ids()
        keep=[uid for uid in self.sel_order if uid in ids]
        self.sel_order=keep+[uid for uid in ids if uid not in keep]
        self.loading=True
        if ids:
            n=self.scene.nodes[self.active_id()];self.name.setText(n.name);self.role.setCurrentText(n.role);self.visible.setChecked(n.visible)
            for key,spins in self.transforms.items():
                for s,v in zip(spins,getattr(n,key)):s.setValue(float(v))
            self.world_label.setText('World position: '+', '.join(f'{v:.5f}' for v in self.scene.world_matrix(n.uuid)[:3,3]))
            pivot=n.settings.get('rotation_pivot')
            self.pivot_info.setText('Pivot: '+('/'.join(pivot['axes'])+'; use: '+{'gun':'Gun pitch X','turret':'Turret yaw Y','custom':'Custom (edit only)','unbound':'Not bound yet'}.get(pivot.get('purpose','unbound'),'Not bound yet') if pivot else 'Normal object; select the model first, the empty last.'))
            defaults={'yaw_min':-180,'yaw_max':180,'pitch_min':-10,'pitch_max':20,'rotation_speed':30,'reload':8,'recoil':.2,'volley_delay':.1}
            weapon=n.settings.get('weapon',{})
            for key,s in self.weapon.items():
                if key in ('pitch_min','pitch_max'):continue
                s.setValue(weapon.get(key,defaults[key]))
            self.set_pitch_values(weapon.get('pitch_min',defaults['pitch_min']),weapon.get('pitch_max',defaults['pitch_max']))
            self.update_pitch_write_label()
            self.control.setCurrentText(weapon.get('control','main'));self.firegroup.setText(weapon.get('fire_group','main'))
            from .weapons import ancestor
            turret=ancestor(self.scene,n.uuid,'turret');gun=ancestor(self.scene,n.uuid,'gun')
            self.yaw_preview.setValue(self.weapon_poses.get(turret,{}).get('yaw',0));self.pitch_preview.setValue(self.weapon_poses.get(gun,{}).get('pitch',0));self.recoil_preview.setValue(self.weapon_poses.get(gun,{}).get('recoil',0))
            track=n.settings.get('track',{});self.track_mode.setCurrentText(track.get('mode','static'));self.track_speed.setValue(track.get('uv_speed',1));self.wheel_radius.setValue(track.get('radius',.4));self.track_reverse.setChecked(track.get('reverse',False))
            armor=n.settings.get('armor',{});self.zone.setText(armor.get('zone','armor_1'));self.armor.setValue(armor.get('thickness',100))
            self.alpha.setValue(n.settings.get('alpha_cutoff',.1))
            material=self.scene.materials.get(self.scene.meshes[n.mesh_id].material) if n.mesh_id else None
            self.texture.setText(n.settings.get('preview_texture') or getattr(material,'diffuse_map',''))
            maps=n.settings.get('material_maps',{});cfg=n.settings.get('material_settings',{})
            for slot,entry in self.material_maps.items():entry.setText(maps.get(slot,''))
            self.normal_encoding.setCurrentText(cfg.get('normal_encoding','rgb'));self.normal_flip.setChecked(cfg.get('flip_normal_y',False))
            self.ao_channel.setCurrentText(cfg.get('ao_channel','R'));self.alpha_test.setChecked(cfg.get('alpha_test',False))
            self.roughness.setValue(cfg.get('roughness',.55));self.metallic.setValue(cfg.get('metallic',0))
        from PySide6.QtGui import QBrush,QColor
        from PySide6.QtWidgets import QTreeWidgetItemIterator
        active=self.active_id() if ids else None;iterator=QTreeWidgetItemIterator(self.tree)
        while iterator.value():
            item=iterator.value();uid=item.data(0,Qt.ItemDataRole.UserRole)
            item.setForeground(0,QBrush(QColor('#ffe19a' if uid==active else '#d17b32')) if uid in ids else QBrush())
            iterator+=1
        self.loading=False;self.refresh_view()
    def activate_tree_item(self,item,column=0):
        uid=item.data(0,Qt.ItemDataRole.UserRole)
        if item.isSelected():
            self.sel_order=[u for u in self.sel_order if u!=uid]+[uid];self.selection()
    def active_id(self):
        ids=self.selected_ids()
        if not ids:raise ValueError('Select an object first.')
        for uid in reversed(self.sel_order):
            if uid in ids:return uid
        return ids[-1]
    def parent_menu_at(self,global_pos):
        ids=self.selected_ids()
        if not ids:return
        menu=QMenu(self);menu.addAction('Mirror…').triggered.connect(lambda:self.guard(self.mirror_sidebar.open_for_selection));menu.addAction('Set pivot (active empty)').triggered.connect(lambda:self.guard(self.set_rotation_pivot));parent_menu=menu.addMenu('Parent')
        for uid in ids:
            node=self.scene.nodes[uid]
            act=parent_menu.addAction(f'{node.name.split(" [")[0]}  [{node.role}]');act.setData(uid)
        parent_menu.triggered.connect(lambda action:self.guard(lambda:self.parent_to(action.data())))
        menu.addSeparator();menu.addAction('Clear parent (keep world position)').triggered.connect(lambda:self.guard(self.unparent))
        if len(ids)>1:menu.addAction('Parent to last-picked (Ctrl+P)').triggered.connect(lambda:self.guard(self.parent_to_active))
        menu.exec(global_pos)
    def tree_menu(self,pos):
        item=self.tree.itemAt(pos)
        if item is not None and not item.isSelected():
            self.tree.clearSelection();item.setSelected(True)
        self.parent_menu_at(self.tree.viewport().mapToGlobal(pos))
    def commit_mirror(self, candidate):
        self.snapshot()
        self.scene.nodes = candidate.nodes
        self.scene.settings = candidate.settings
        self.refresh()
        self.log.appendPlainText(trs('镜像已应用；支持撤销。'))

    def parent_to(self,parent_uid):
        ids=[uid for uid in self.selected_ids() if uid!=parent_uid]
        if not ids:raise ValueError('Select at least one more child object.')
        parent=self.scene.nodes[parent_uid]
        if any(self.is_ancestor(uid,parent_uid) for uid in ids):raise ValueError('Cannot parent an object under its own child.')
        self.snapshot()
        for uid in ids:self.scene.reparent(uid,parent_uid,True)
        self.refresh();self.log.appendPlainText(trs('{0} 个对象 → 父级 {1}（保持世界位置）').format(len(ids), parent.name.split(" [")[0]))

    def is_ancestor(self,ancestor_uid,uid):
        parent=self.scene.nodes[uid].parent
        while parent:
            if parent==ancestor_uid:return True
            parent=self.scene.nodes[parent].parent
        return False
    def parent_to_active(self):
        self.parent_to(self.active_id())
    def pick(self,uid,extend=False):
        from PySide6.QtCore import QItemSelectionModel
        from PySide6.QtWidgets import QTreeWidgetItemIterator
        self.tree.blockSignals(True)
        if not extend:self.tree.clearSelection();self.sel_order=[]
        it=QTreeWidgetItemIterator(self.tree)
        while it.value():
            item=it.value()
            if item.data(0,Qt.ItemDataRole.UserRole)==uid:
                item.setSelected(not item.isSelected() if extend else True)
                if item.isSelected():
                    self.sel_order=[u for u in self.sel_order if u!=uid]+[uid]
                    self.tree.setCurrentItem(item,0,QItemSelectionModel.SelectionFlag.NoUpdate)
                self.tree.scrollToItem(item);break
            it+=1
        self.tree.blockSignals(False);self.selection()
    def eventFilter(self,obj,event):
        from PySide6.QtCore import QEvent
        if event.type()==QEvent.Type.MouseButtonPress and obj is self.tree.viewport() and event.button()==Qt.MouseButton.LeftButton and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            item=self.tree.itemAt(event.position().toPoint())
            if item:self.pick(item.data(0,Qt.ItemDataRole.UserRole),extend=True)
            return True
        if event.type()==QEvent.Type.KeyPress and obj in (self.tree,self.tree.viewport()):
            if event.key()==Qt.Key.Key_A and event.modifiers()==Qt.KeyboardModifier.ShiftModifier:
                self.show_add_menu();return True
            if event.key() in (Qt.Key.Key_G,Qt.Key.Key_R) and event.modifiers()==Qt.KeyboardModifier.NoModifier:
                self.viewport.keyPressEvent(event);return True
        return super().eventFilter(obj,event)
    def begin_keyboard_transform(self,mode):
        if self.transform_session is not None:return
        if self.weapon_poses and any(any(v for v in pose.values()) for pose in self.weapon_poses.values()):
            self.statusBar().showMessage(trs('请先重置武器预览，再变换对象。'));return
        ids=self.selected_ids()
        if not ids:
            self.statusBar().showMessage(trs('请先选择对象，然后按 G 或 R。'));return
        roots=[]
        for uid in ids:
            parent=self.scene.nodes[uid].parent
            while parent and parent not in ids:parent=self.scene.nodes[parent].parent
            if not parent:roots.append(uid)
        worlds={uid:self.scene.world_matrix(uid).copy() for uid in roots}
        pivot=np.mean([self.scene.world_matrix(uid)[:3,3] for uid in ids],axis=0)
        self.transform_session={'worlds':worlds,'pivot':pivot,'nodes':copy.deepcopy(self.scene.nodes),'materials':copy.deepcopy(self.scene.materials),'settings':copy.deepcopy(self.scene.settings),'dirty':self.dirty,'message':self.statusBar().currentMessage(),'changed':False}
        self.viewport.begin_transform(mode,pivot)
    def update_keyboard_transform(self,payload):
        if payload.get('mode')=='S':return
        from .core import decompose
        state=self.transform_session
        if state is None:return
        delta=np.eye(4)
        if payload['mode']=='G':delta[:3,3]=payload['translation']
        else:
            axis=np.asarray(payload['vector']);x,y,z=axis;cross=np.array([[0,-z,y],[z,0,-x],[-y,x,0]])
            angle=np.radians(payload['degrees']);rotation=np.eye(3)+np.sin(angle)*cross+(1-np.cos(angle))*(cross@cross)
            delta[:3,:3]=rotation;delta[:3,3]=state['pivot']-rotation@state['pivot']
        try:
            changes={}
            for uid,world in state['worlds'].items():
                node=self.scene.nodes[uid];target=delta@world
                if node.parent:target=np.linalg.inv(self.scene.world_matrix(node.parent))@target
                changes[uid]=decompose(target)
        except ValueError as error:
            self.statusBar().showMessage(str(error)+'; Esc to cancel.');return
        for uid,values in changes.items():
            node=self.scene.nodes[uid];node.position,node.rotation,node.scale=values
        state['changed']=not np.allclose(delta,np.eye(4),atol=1e-10)
        if state['changed']:self.mark_dirty()
        self.selection()
        axis=payload['axis'];label='View plane' if axis is None else ('Local ' if payload.get('space')=='local' else 'World ')+'XYZ'[axis]
        value=payload['text'] or (f"{payload['degrees']:.2f}°" if payload['mode']=='R' else f"{np.linalg.norm(payload['translation']):.4f} m")
        self.statusBar().showMessage(trs('{0} {1}  {2} ｜ X/Y/Z 锁轴，旋转时再按同轴切换世界/本地，数值输入，左键/Enter 确认，右键/Esc 取消').format(payload['mode'], label, value))

    def finish_keyboard_transform(self,confirm):
        state=self.transform_session
        if state is None:return
        self.transform_session=None
        if confirm and state['changed']:
            self.history.append((state['nodes'],state['materials'],state['settings']));self.history=self.history[-60:];self.future.clear();self.mark_dirty()
        else:
            self.scene.nodes=state['nodes'];self.dirty=state['dirty'];self.update_title()
        self.selection();self.statusBar().showMessage(state['message'])
    def toggle_gizmo_space(self):
        self.viewport.gizmo_local=not self.viewport.gizmo_local;self.viewport.update();self.log.appendPlainText('Move axis: '+('Local coordinates' if self.viewport.gizmo_local else 'World coordinates'))
    def toggle_pivot_drag(self):
        self.pivot_drag=not self.pivot_drag;self.log.appendPlainText('Move axis mode: '+('Empty pivot only, keep child world position' if self.pivot_drag else 'Move the whole part'))
    def translate_from_view(self,uid,world_position):
        node=self.scene.nodes[uid]
        try:
            if self.pivot_drag:self.scene.move_pivot(uid,world_position)
            else:
                world=np.array([*world_position,1.])
                local=np.linalg.inv(self.scene.world_matrix(node.parent))@world if node.parent else world
                node.position=local[:3].tolist()
            for spin,value in zip(self.transforms['position'],node.position):spin.setValue(float(value))
            self.refresh_view()
        except Exception:
            self.viewport.drag_axis=None;raise
    def apply(self):
        n=self.current();values={key:[s.value() for s in spins] for key,spins in self.transforms.items()}
        if any(abs(v)<1e-8 for v in values['scale']):raise ValueError('Scale value must be non-zero.')
        self.snapshot();n.name=self.name.text().strip() or n.name;n.role=self.role.currentText();n.visible=self.visible.isChecked()
        for key,vector in values.items():setattr(n,key,vector)
        self.refresh()
    def pitch_values(self):
        """Depression/elevation spins -> editor (pitch_min, pitch_max)."""
        return -self.weapon['pitch_min'].value(), self.weapon['pitch_max'].value()
    def set_pitch_values(self, pitch_min, pitch_max):
        self.weapon['pitch_min'].setValue(max(0.0, -float(pitch_min)))
        self.weapon['pitch_max'].setValue(max(0.0, float(pitch_max)))
    def update_pitch_write_label(self,*_):
        from .pitch_limits import to_wot
        pitch_min,pitch_max=self.pitch_values()
        wot_min,wot_max=to_wot((pitch_min,pitch_max))
        self.pitch_write_label.setText(
            trs('minPitch = {0:g}（仰角 {1:g}°）   maxPitch = {2:g}（俯角 {3:g}°）').format(wot_min, pitch_max, wot_max, -pitch_min))

    def update_weapon_preview(self,*args):
        if self.loading:return
        from .weapons import ancestor
        ids=self.selected_ids()
        if not ids:return
        turret=ancestor(self.scene,self.active_id(),'turret');gun=ancestor(self.scene,self.active_id(),'gun')
        if turret:self.weapon_poses.setdefault(turret,{})['yaw']=self.yaw_preview.value()
        if gun:self.weapon_poses.setdefault(gun,{}).update(pitch=self.pitch_preview.value(),recoil=self.recoil_preview.value())
        self.refresh_view()
    def reset_weapon_preview(self):
        self.weapon_poses.clear();self.loading=True
        self.yaw_preview.setValue(0);self.pitch_preview.setValue(0);self.recoil_preview.setValue(0)
        self.loading=False;self.refresh_view()
    def check_weapon_rig(self):
        from .weapons import inspect_rig
        report=inspect_rig(self.scene)
        self.log.appendPlainText(json.dumps(report,ensure_ascii=False,indent=2))
        if report['errors']:raise ValueError('\n'.join(report['errors']))
        QMessageBox.information(self,trs('装配检查通过'),trs('{0} 个偏航组件，{1} 个炮耳组件。\n父子级、炮口及参数检查通过；运行适配尚未完成。').format(len(report['turrets']), len(report['guns'])))

    def export_weapon_rig(self):
        from .weapons import export_rig
        path,_=QFileDialog.getSaveFileName(self,trs('导出武器装配配置'),'','Weapon config (*.json)')
        if path:
            report=export_rig(self.scene,path);self.log.appendPlainText(trs('已导出 {0} 组武器装配配置；runtime_adapter=pending。').format(len(report['turrets'])))

    def save_weapon(self):
        n=self.current();data={k:s.value() for k,s in self.weapon.items()}
        data['pitch_min'],data['pitch_max']=self.pitch_values()
        if data['yaw_min']>data['yaw_max']:raise ValueError('Yaw min is greater than max.')
        from .weapons import weapon_settings
        data.update(control=self.control.currentText(),fire_group=self.firegroup.text())
        candidate=copy.deepcopy(n);candidate.settings['weapon']=data;weapon_settings(candidate)
        self.snapshot();n.settings['weapon']=data
        if n.role=='gun' and data.get('control','main')=='main':
            # Keep both layers identical so a wizard value cannot shadow this edit.
            self.scene.settings['gun_pitch_limits']={'min_pitch':data['pitch_min'],'max_pitch':data['pitch_max']}
        if n.role=='turret' and data['control']=='main':
            limits=self.scene.settings.setdefault('turret_limits',{})
            low,high=data['yaw_min'],data['yaw_max']
            limits.update(yaw_min=low,yaw_max=high,full_rotation=(low,high)==(-180,180))
        self.refresh_view();self.log.appendPlainText(
            'Weapon config saved: '+n.name+trs('（俯角 {0}° / 仰角 {1}°）').format(-data['pitch_min'], data['pitch_max']))

    def resolve_region_conflicts(self, conflicts):
        """One native armor block = one thickness. Ask once, then retry export."""
        from PySide6.QtWidgets import QComboBox, QDialogButtonBox
        dialog=QDialog(self);dialog.setObjectName('armor_region_conflict_dialog')
        dialog.setWindowTitle(trs('原生装甲区域冲突'))
        outer=QVBoxLayout(dialog)
        hint=QLabel(trs('原生一块装甲（armor 键）在 Havok 里只有一个受击体，只能有一个厚度与类别。\n下面每个冲突区域各选一个统一值，之后整块按该值导出。'))
        hint.setWordWrap(True);outer.addWidget(hint)
        form=QFormLayout();boxes={}
        for conflict in conflicts:
            for row in conflict.as_dicts():
                key=row['role']+'/'+row['armor_key']
                if key in boxes:continue
                box=QComboBox(dialog);box.setObjectName('armor_region_choice_'+row['armor_key'])
                values=[r for r in conflict.as_dicts() if r['armor_key']==row['armor_key']]
                for value in values:
                    box.addItem(trs('{0:g} mm（{1}，{2} 面）').format(value['thickness'], value['category'], value['faces']),

                                float(value['thickness']))
                box.addItem(trs('最大值 {0:g} mm').format(max(v['thickness'] for v in values)),

                            max(v['thickness'] for v in values))
                box.addItem(trs('最小值 {0:g} mm').format(min(v['thickness'] for v in values)),

                            min(v['thickness'] for v in values))
                boxes[key]=box
                form.addRow(key+' Unify thickness',box)
        outer.addLayout(form)
        buttons=QDialogButtonBox(dialog)
        buttons.addButton('Unify and re-export',QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton('Cancel',QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(dialog.accept);buttons.rejected.connect(dialog.reject)
        outer.addWidget(buttons)
        try:
            if dialog.exec()!=QDialog.DialogCode.Accepted:return False
            chosen={key:box.currentData() for key,box in boxes.items()}
        finally:
            dialog.deleteLater()
        self.snapshot()
        uniform=dict(self.scene.settings.get('armor_native_region_uniform') or {})
        uniform.update(chosen);self.scene.settings['armor_native_region_uniform']=uniform
        self.mark_dirty()
        for key,value in chosen.items():
            self.log.appendPlainText(trs('原生装甲 {0} 统一为 {1:g} mm，重新导出。').format(key, value))

        return True
    def check_mod_pitch(self):
        from .pitch_limits import describe_mod_pitch
        path,_=QFileDialog.getOpenFileName(self,trs('选择要检查的 wotmod'),'','Mod (*.wotmod)')
        if not path:return
        report=describe_mod_pitch(path)
        for error in report['errors']:self.log.appendPlainText('Read failed: '+error['file']+' → '+error['error'])
        for vehicle in report['vehicles']:
            for gun in vehicle['guns']:
                limits=gun['limits']
                if limits is None:
                    self.log.appendPlainText(trs('{0} | {1}：缺少成对的 minPitch/maxPitch').format(vehicle['file'], gun['gun']))

                else:
                    self.log.appendPlainText(
                        trs('{0} | {1}：俯角 {2:g}° / 仰角 {3:g}°（XML minPitch {4:g} / maxPitch {5:g}，采样 {6}/{7}）').format(vehicle['file'], gun['gun'], -limits['min_pitch'], limits['max_pitch'], limits['wot_min_pitch'], limits['wot_max_pitch'], limits['min_samples'], limits['max_samples']))

        self.log.appendPlainText('Finished pitch read-back complete: %d vehicle definitions.' % len(report['vehicles']))
    def apply_track_names(self):
        from .tracks import assign_material_names
        self.snapshot();assigned=assign_material_names(self.scene);self.refresh_view()
        self.log.appendPlainText('Track material name: '+json.dumps(assigned,ensure_ascii=False))
    def convert_track(self):
        from .tracks import build_track_material
        picks={}
        for key,label in [('color','Track color _c'),('normal','Track normal _n_n'),('mask','Track mask _c_a'),('ao','Track AO _ao_ao')]:
            path,_=QFileDialog.getOpenFileName(self,'Select %s texture'%label,'','Image (*.png *.jpg *.tga *.dds)')
            if not path:return
            picks[key]=path
        base=QFileDialog.getExistingDirectory(self,trs('选择履带贴图输出父目录'))
        if not base:return
        report=build_track_material(picks,Path(base)/('track_textures_'+self.vehicle['name'].text().strip()))
        self.log.appendPlainText(json.dumps(report,ensure_ascii=False,indent=2))
        QMessageBox.information(self,trs('履带贴图已生成'),trs('AM/ANM/AO/GMM 已输出到\n{0}\nANM R=遮罩、G=255-法线G；GMM 为常量初值。').format(Path(base)))

    def save_track(self):
        n=self.current();self.snapshot();n.settings['track']={'mode':self.track_mode.currentText(),'uv_speed':self.track_speed.value(),'radius':self.wheel_radius.value(),'reverse':self.track_reverse.isChecked()}
    def save_armor(self):
        n=self.current();self.snapshot();n.settings['armor']={'zone':self.zone.text(),'thickness':self.armor.value()};n.role='collision';self.refresh()
    def material_values(self):
        maps={'am':self.texture.text().strip(),**{k:e.text().strip() for k,e in self.material_maps.items()}}
        for key,p in maps.items():
            if p and not Path(p).is_file():raise ValueError(key+'Texture file does not exist.')
        cfg={'normal_encoding':self.normal_encoding.currentText(),'flip_normal_y':self.normal_flip.isChecked(),'ao_channel':self.ao_channel.currentText(),'roughness':self.roughness.value(),'metallic':self.metallic.value(),'alpha_test':self.alpha_test.isChecked()}
        return maps,cfg
    def save_material(self):
        self.current();maps,cfg=self.material_values();self.snapshot()
        for uid in self.selected_ids():
            n=self.scene.nodes[uid];n.settings.update(preview_texture=maps['am'],alpha_cutoff=self.alpha.value(),material_maps=copy.deepcopy(maps),material_settings=copy.deepcopy(cfg))
        self.refresh_view()
    def choose_map(self,entry):
        p,_=QFileDialog.getOpenFileName(self,trs('选择贴图'),'','Texture (*.png *.jpg *.jpeg *.dds *.tga *.bmp)')
        if p:entry.setText(p)
    def inspect_material(self):
        from .materials import inspect_texture
        maps,cfg=self.material_values();report={k:inspect_texture(p) for k,p in maps.items() if p}
        self.log.appendPlainText(json.dumps(report,ensure_ascii=False,indent=2))
        QMessageBox.information(self,trs('贴图通道检查'),trs('各通道最小值、最大值、均值和标准差已输出到操作记录。'))
    def material_diagnostic(self,index):
        self.viewport.diagnostic=index;self.viewport.update()
    def convert_material(self):
        from .materials import convert_material
        self.current();maps,cfg=self.material_values()
        base=QFileDialog.getExistingDirectory(self,trs('选择材质输出父目录'))
        if not base:return
        import time
        out=Path(base)/('material_'+time.strftime('%Y%m%d_%H%M%S'))
        report=convert_material(maps,out,**cfg)
        self.snapshot()
        for uid in self.selected_ids():
            node=self.scene.nodes[uid];node.settings['material_maps']=copy.deepcopy(report['files']);node.settings['preview_texture']=report['files'].get('am','')
            node.settings['material_settings']={**cfg,'normal_encoding':'anm','flip_normal_y':False,'ao_channel':'G'};node.settings['alpha_cutoff']=self.alpha.value()
        self.refresh();self.log.appendPlainText('Convert material: '+str(out)+'; ANM A/G, GMM specular/metallic, DXT1/5 with full mipmap.')
    def choose_texture(self):
        p,_=QFileDialog.getOpenFileName(self,trs('选择贴图'),'','Texture (*.png *.jpg *.dds *.tga *.bmp)')
        if p:self.texture.setText(p)
    def choose_client(self):
        path=QFileDialog.getExistingDirectory(self,trs('选择 WoT 客户端目录'),self.client_root.text())
        if not path:return
        if not (Path(path)/'res'/'packages'/'scripts.pkg').is_file():
            QMessageBox.warning(self,trs('选择 WoT 客户端目录'),trs('The selected directory is not a valid WoT client (missing res/packages/scripts.pkg).'))
            return
        self.apply_client_root(path)

    def set_client_root(self,root,*,remember=True):
        root=str(root or '').strip()
        self.client_root.setText(root)
        if root:
            detected=detect_client_version(root)
            if detected:self.client_version.setText(detected)
        if remember:self.remember_client_settings()
        return root

    def remember_client_settings(self):
        return save_client_settings(self.client_root.text().strip(),self.client_version.text().strip())

    def apply_client_root(self,root=None):
        root=self.set_client_root(self.client_root.text() if root is None else root)
        self.refresh_client_inventory()
        self.ensure_prerequisites()
        return root
    def load_catalog(self):
        from .vehicles import ClientSources
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            sources=ClientSources(self.client_root.text(),self.client_version.text());nation=self.vehicle['nation'].text().strip();catalog=sources.catalog(nation)
            self.host_vehicle.clear()
            for entry in catalog:self.host_vehicle.addItem(entry['name'],entry)
            matching=[i for i,entry in enumerate(catalog) if entry['level']==self.vehicle['level'].text() and self.vehicle['class'].text() in entry.get('tags','').split() and 'secret' not in entry.get('tags','').split()]
            if matching:self.host_vehicle.setCurrentIndex(matching[0])
            self.log.appendPlainText(trs('{0}：已合并 {1} 个车辆条目；优先匹配同等级同类别的只读模板。').format(nation, len(catalog)))

        finally:QApplication.restoreOverrideCursor()
    def check_component_plan(self):
        from .assembly_export import component_plan
        plan=component_plan(self.scene)
        self.log.appendPlainText('Main component check passed: '+json.dumps({role:len(ids) for role,ids in plan['objects'].items()},ensure_ascii=False))
    def export_host_clone(self,bind_scene=False):
        from .vehicles import ClientSources,export_clone
        if bind_scene:
            from .assembly_export import component_plan,export_bound_vehicle
            component_plan(self.scene)
        values=self.vehicle_values()
        source=ClientSources(self.client_root.text(),self.client_version.text());host=self.host_vehicle.currentText().strip()
        if not host:raise ValueError('Select the original host vehicle.')
        base=QFileDialog.getExistingDirectory(self,trs('选择注册包输出父目录'))
        if not base:return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            options=dict(display_name=values['display_name'],level=int(values['level']),vehicle_class=values['class'],price=int(values['price']),health=int(values['health']))
            if bind_scene:report=export_bound_vehicle(self.scene,source,values['nation'],host,values['name'],Path(base)/values['name'],**options)
            else:
                if 'vehicle_health' in self.scene.settings:
                    options['vehicle_health']=self.scene.settings['vehicle_health']
                report=export_clone(source,values['nation'],host,values['name'],Path(base)/values['name'],**options)
            self.log.appendPlainText(json.dumps(report,ensure_ascii=False,indent=2))
            message='Generated the scene four components, muzzle and assembly mounts, vehicle definition and wotmod.\nCollision and physics still inherit the host, and the tracks are static visuals; game-load verification not yet done.' if bind_scene else 'Generated a host clone, independent component IDs, a merged manifest and a wotmod.\nModel and physics inherit the host; game-load verification not done.'
            QMessageBox.information(self,trs('车辆候选已生成'),message)
        finally:QApplication.restoreOverrideCursor()
    def refresh_client_inventory(self):
        root=self.client_root.text().strip();version=self.client_version.text().strip()
        if not root:
            self.compatibility_inventory=None
            self.compatibility_inventory_label.setText(trs('模组目录：未设置客户端路径'))
            return None
        try:
            from .vehicles import ClientSources
            from .compatibility_check import attach_tap_library,scan_client_inventory
            source=ClientSources(root,version)
            source.include_tap_library=True
            attach_tap_library(source)
            snapshot=scan_client_inventory(source)
            self.compatibility_inventory=snapshot
            counts=snapshot['id_inventory'].get('counts',{})
            pc=snapshot['path_inventory'].get('counts',{})
            tap_count=len(snapshot.get('tap',{}).get('packages') or [])
            watermark_count=len(snapshot.get('watermarked_packages') or [])
            self.compatibility_inventory_label.setText(
                trs('已扫描 {0} 包；资源路径冲突 {1}；ID 冲突 {2}；TAP {3}；工坊坦克标记 {4}；ID 记录 {5}').format(pc.get('packages',0), pc.get('conflicts',0), len(snapshot['id_inventory'].get('conflicts',[])), tap_count, watermark_count, counts.get('records',0)))

            return snapshot
        except Exception as exc:
            self.compatibility_inventory=None
            self.compatibility_inventory_label.setText('Mod scan failed: '+str(exc))
            return None
    def ensure_prerequisites(self, *, notify=False):
        root=self.client_root.text().strip()
        version=self.client_version.text().strip() or '2.3.1.2'
        try:
            report=check_and_install(root,version)
        except Exception as exc:
            report={'status':'error','client_root':root,'version':version,'mods_dir':'',
                    'present':[],'installed':[],'variants':{},'checked':[],'bundled_dir':'',
                    'errors':[{'name':'*','error':str(exc)}]}
        self.prerequisite_report=report
        self._render_prerequisite_status(report)
        self.log.appendPlainText('Prerequisite mod check: '+json.dumps(report,ensure_ascii=False))
        if notify:
            lines=['Status: '+str(report.get('status')),
                   'Target: '+str(report.get('mods_dir') or report.get('client_root') or 'Client not found'),
                   'Already exists: '+', '.join(report.get('present') or []) if report.get('present') else 'Already exists: none',
                   'This install: '+', '.join(report.get('installed') or []) if report.get('installed') else 'This install: none']
            if report.get('variants'):
                lines.append('Same-name variant: '+', '.join('%s → %s'%(k,v) for k,v in report['variants'].items()))
            if report.get('errors'):
                lines.append('Error: '+'; '.join('%s: %s'%(e.get('name'),e.get('error')) for e in report['errors']))
            QMessageBox.information(self,trs('前置模组'),'\n'.join(lines))
        return report

    def install_prerequisites(self):
        return self.ensure_prerequisites(notify=True)

    def _render_prerequisite_status(self,report):
        status=report.get('status');total=len(PREREQUISITES)
        ready=len(report.get('present') or [])+len(report.get('installed') or [])
        if status=='ok':
            base=trs('前置模组：已自动安装') if report.get('installed') else trs('Prerequisite mods: ready')
            text='%s (%d/%d)'%(base,ready,total)
        elif status=='no_client':text=trs('前置模组：未选择客户端')
        elif status=='invalid_client':text=trs('前置模组：客户端路径无效')
        else:text='%s (%d/%d)'%(trs('前置模组：检查失败'),ready,total)
        self.prerequisite_status.setText(text)
        self.prerequisite_status.setToolTip(json.dumps(report,ensure_ascii=False,indent=2))

    def bind_client_inventory(self,source):
        from .compatibility_check import attach_tap_library,_snapshot_matches,scan_client_inventory
        source.include_tap_library=True
        attach_tap_library(source)
        snapshot=self.compatibility_inventory
        if not _snapshot_matches(source,snapshot):
            snapshot=scan_client_inventory(source)
            self.compatibility_inventory=snapshot
        source.compatibility_inventory=snapshot
        counts=snapshot['path_inventory'].get('counts',{})
        watermark_count=len(snapshot.get('watermarked_packages') or [])
        self.log.appendPlainText(trs('兼容库存：复用启动扫描 {0} 包、{1} 条 ID、{2} 个工坊坦克标记包；包清单变化时已重扫。').format(counts.get('packages',0), len(snapshot['id_inventory'].get('records',[])), watermark_count))

        return snapshot
    def manage_installed_mods(self):
        from .mod_manager_dialog import ModManagerDialog
        mods=Path(self.client_root.text().strip())/'mods'/self.client_version.text().strip()
        if not mods.is_dir():raise ValueError('Mod directory does not exist: '+str(mods))
        dialog=ModManagerDialog(mods,self)
        dialog.exec()
        if dialog.changed:
            self.refresh_client_inventory()
            self.log.appendPlainText(trs('组合模组已更新；旧包备份与新组合路径记录在管理窗口。'))

    def show_id_inventory(self):
        from .vehicles import ClientSources
        from .id_inventory_dialog import show_id_inventory
        sources=ClientSources(self.client_root.text(),self.client_version.text())
        return show_id_inventory(self,sources,nation=self.vehicle['nation'].text())
    def show_load_diagnostics(self):
        from .load_diagnostics import show_diagnostics
        from .vehicles import ClientSources
        source=None
        if self.client_root.text().strip():source=ClientSources(self.client_root.text(),self.client_version.text())
        record=self.scene.settings.get('last_export',{})
        resource=record.get('resource')
        if resource and not Path(resource).is_dir():resource=None
        vehicle_rel=record.get('vehicle_rel') or ('scripts/item_defs/vehicles/'+self.vehicle['nation'].text()+'/'+self.host_vehicle.currentText().strip()+'.xml' if self.host_vehicle.currentText().strip() else None)
        return show_diagnostics(self,scene=self.scene,sources=source,resource=resource,vehicle_rel=vehicle_rel,runtime_feedback=self.scene.settings.get('runtime_feedback'))
    def export_tap(self):
        if self.workbench_category == 'ship_external':
            return self.export_ship_design()
        from .vehicles import ClientSources
        from .tap import export_tap
        values=self.vehicle_values()
        source=ClientSources(self.client_root.text(),self.client_version.text());host=self.host_vehicle.currentText().strip()
        if hasattr(self,'bind_client_inventory'):
            tap_library=self.bind_client_inventory(source).get('tap_library_package')
        else:
            from .compatibility_check import attach_tap_library
            tap_library=attach_tap_library(source)
        if tap_library:self.log.appendPlainText('TAP is not active in the current mods directory; the library TAP 1.7 will be used for compatibility integration: '+tap_library)
        if not host:raise ValueError('Select the original host vehicle.')
        from .vehicle_setup import filename_stem_from_display
        suggested_name=filename_stem_from_display(values['display_name'])+'.wotmod'
        mods_dir=Path(self.client_root.text())/'mods'/self.client_version.text()
        default_name=suggested_name;serial=2
        while (mods_dir/default_name).exists():
            default_name=Path(suggested_name).stem+'_new'+str(serial)+Path(suggested_name).suffix;serial+=1
        dialog_path=str(mods_dir/default_name) if mods_dir.is_dir() else suggested_name
        output_file,_=QFileDialog.getSaveFileName(self,trs('导出单个 TAP 兼容 wotmod'),dialog_path,'WoT mod (*.wotmod)')
        if not output_file:return
        output_parent=Path(output_file).parent
        while (output_parent/default_name).exists():
            default_name=Path(default_name).stem+'_new'+str(serial)+Path(default_name).suffix;serial+=1
        output_file=str(output_parent/default_name)
        from .delivery import new_export_build_dir,publish_wotmod_only
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.log.appendPlainText(trs('导出前兼容性检查：刷新本地模组，扫描 ID 与资源路径；如有冲突，先整合再复查拟安装方案。'))
            from .armor_native_export import NativeRegionConflict
            resolved = False
            while True:
                build_dir=new_export_build_dir()
                try:
                    report=export_tap(self.scene,source,values['nation'],host,values['name'],build_dir,version=self.client_version.text(),display_name=values['display_name'],level=int(values['level']),vehicle_class=values['class'],price=int(values['price']),health=int(values['health']))
                except NativeRegionConflict as conflict:
                    if resolved or not self.resolve_region_conflicts([conflict]):
                        raise
                    resolved = True
                    continue
                except ValueError as error:
                    if hasattr(error,'report'):
                        from .compatibility_check import summary_text
                        self.log.appendPlainText(summary_text(error.report))
                    raise
                break
            from .compatibility_check import summary_text
            self.log.appendPlainText('Pre-export scan:\n'+summary_text(report['compatibility_preflight']))
            self.log.appendPlainText('Compatibility re-check (per install plan):\n'+summary_text(report['compatibility_check']))
            from .load_diagnostics import diagnose_export,report_json
            delivery=report['delivery'];work=Path(delivery['work_dir']);debug=Path(delivery['debug_dir'])
            resource=work/'data'/'staging'/'res'
            vehicle_rel='scripts/item_defs/vehicles/'+values['nation']+'/'+values['name']+'.xml'
            self.scene.settings['last_export']={'resource':str(resource),'vehicle_rel':vehicle_rel,'wotmod':report['wotmod']['path'],'delivery':delivery['install']}
            if report.get('provider')=='native_source':
                from .native_assembly import diagnose_native_export
                findings=diagnose_native_export(report,source)
                self.scene.settings['last_export']['native_manifest']=str(work/'data'/'native_manifest.json')
            else:findings=diagnose_export(resource,vehicle_rel,sources=source,runtime_feedback=self.scene.settings.get('runtime_feedback'))
            gun_checks=[f for f in findings if f.code.startswith('gun.')]
            if gun_checks:
                self.log.appendPlainText('Gun/muzzle effect export check:\n'+'\n'.join(f'[{f.status}] {f.code}：{f.reason}' for f in gun_checks))
            diagnostic_path=debug/'load_diagnostics.json';diagnostic_path.write_text(report_json(findings),encoding='utf-8')
            failures=sum(f.status=='fail' for f in findings);warnings=sum(f.status=='warning' for f in findings)
            self.mark_dirty();self.log.appendPlainText(delivery['install_hint']);self.log.appendPlainText(trs('加载诊断：{0}项失败，{1}项提示；{2}').format(failures, warnings, diagnostic_path))

            if failures:raise ValueError(delivery['install_hint']+trs('\n候选已生成，但加载诊断发现{0}项失败。打开「加载诊断」查看具体路径和处理方法；此包尚不适合部署。中间产物：{1}；报告：{2}').format(failures, delivery["work_dir"], delivery["debug_dir"]))

            from .delivery import (installed_load_conflicts,supersede_contained_packages,
                                   update_delivery_package_path,apply_superset_load_order)
            candidate_path=Path(report['wotmod']['path'])
            combined_name=(report.get('compatibility') or {}).get('combined_filename')
            if combined_name:
                output_file=str(Path(output_file).with_name(combined_name))
            named_candidate=candidate_path.with_name(Path(output_file).name)
            if named_candidate!=candidate_path:
                if named_candidate.exists():raise ValueError('Internal build file name already exists, not overwritten: '+str(named_candidate))
                candidate_path.replace(named_candidate)
                update_delivery_package_path(report,named_candidate)
            mods_dir=Path(self.client_root.text())/'mods'/self.client_version.text()
            load=supersede_contained_packages(report['wotmod']['path'],mods_dir,
                                              reserved_dirs=[Path(output_file).parent]) if mods_dir.is_dir() else {'strategy':'no_conflict','contained':[],'unresolved':[],'package':report['wotmod']['path']}
            if load.get('unresolved'):
                names='；'.join(Path(item['package']).name for item in load['unresolved'])
                raise ValueError('Client conflicts that the final package cannot fully cover were detected and not written to mods: '+names)
            if load.get('package'):
                update_delivery_package_path(report,load['package'])
            apply_superset_load_order(report,load)
            output_file=str(Path(output_file).with_name(Path(report['wotmod']['path']).name))
            if Path(output_file).exists():raise ValueError('The final single-package file name already exists, original file not overwritten: '+output_file)
            report=publish_wotmod_only(report,output_file,require_tap=False)
            retirement={}
            if Path(output_file).resolve().parent==mods_dir.resolve():
                from .package_installation import retire_absorbed_packages
                from .gun_effect_installation import synchronize_loose_gun_effects
                from .vehicle_registry_installation import synchronize_vehicle_registries
                report['delivery']['vehicle_registry_installation']=synchronize_vehicle_registries(
                    output_file,ClientSources(self.client_root.text(),self.client_version.text()),
                    values['nation'],values['name'],Path(self.client_root.text())/'backups'/'workshop_absorbed')
                report['delivery']['gun_effect_installation']=synchronize_loose_gun_effects(
                    output_file,Path(self.client_root.text()),self.client_version.text(),
                    Path(self.client_root.text())/'backups'/'workshop_absorbed')
                retirement=retire_absorbed_packages(output_file,mods_dir,
                    Path(self.client_root.text())/'backups'/'workshop_absorbed')
                report['delivery']['retired_packages']=retirement
                report['delivery']['disable_before_install']=[]
            from .gun_export_checks import check_vehicle_guns, loose_registry_path
            import zipfile
            installed_source=ClientSources(self.client_root.text(),self.client_version.text())
            with zipfile.ZipFile(output_file) as exported_archive, installed_source.batch():
                exported_members=set(exported_archive.namelist())
                def read_gun_resource(rel):
                    member='res/'+rel
                    return exported_archive.read(member) if member in exported_members else installed_source.read(rel)
                gun_checks=check_vehicle_guns(read_gun_resource,vehicle_rel,
                           loose_registry=loose_registry_path(installed_source))
            findings=[f for f in findings if not f.code.startswith('gun.')]+gun_checks
            diagnostic_path.write_text(report_json(findings),encoding='utf-8')
            report['gun_effect_checks']=[f.to_dict() for f in gun_checks]
            if gun_checks:
                self.log.appendPlainText('Post-delivery gun effect re-check:\n'+'\n'.join(f'[{f.status}] {f.code}：{f.reason}' for f in gun_checks))
            if any(f.status=='fail' for f in gun_checks):
                raise ValueError('Post-delivery gun effect check failed, see load diagnostics: '+str(diagnostic_path))
            load_conflicts=installed_load_conflicts(report['wotmod']['path'],mods_dir) if mods_dir.is_dir() else []
            report['delivery']['installed_load_conflicts']=load_conflicts
            report['delivery']['load_order']=load
            delivery=report['delivery']
            self.scene.settings['last_export']['wotmod']=report['wotmod']['path']
            self.scene.settings['last_export']['delivery']=delivery['install']
            (debug/'tap_manifest.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            self.log.appendPlainText(json.dumps(report,ensure_ascii=False,indent=2))
            details='Delivers only one .wotmod; no workshop programs, script fragments or installer.'
            inherited=delivery.get('inherited_program_members',[])
            if inherited:details+=trs('\n包内原样保留 {0} 个既有依赖模块，来源及哈希已核验。').format(len(inherited))

            barrel_runtime=report.get('barrel_runtime') or {}
            if barrel_runtime.get('config'):
                details+=trs('\n多炮管：逐炮参数已打包；逐炮俯仰与直击伤害需另装 Offhangar2 {0} 多炮管运行时候选包，待实机验收。').format(barrel_runtime['required_offhangar_version'])

            if report.get('unsupported_mechanisms'):details+='\nScript mechanics not included in the vehicle package: '+'、'.join(report['unsupported_mechanisms'])
            checked=report['compatibility_check']
            tap=checked.get('tap') or {}
            superseded=load.get('strategy')=='superset_loads_first'
            lines=[delivery['install_hint'],
                   'Compatibility: passed; the integrated package auto-prerequisites and fully contains the conflicting package contents.' if superseded else ('Compatibility: passed the proposed-install re-check (the old packages below must be removed first, then install; they cannot be placed together with the old packages).' if delivery['disable_before_install'] else 'Compatibility: passed the local installed-mod re-check; no old packages need to be removed.')]
            if tap.get('detected'):
                if superseded:
                    lines.append(trs('TAP 兼容：已并入 {0} 个 TAP 包，校验 {1} 个注册表成员哈希；冲突旧包应备份移出 mods，单靠前置命名仍会产生拒载记录。').format(int(tap.get('merged') or 0), len(tap.get('verified_members') or [])))

                else:
                    lines.append(trs('TAP 兼容：已并入 {0} 个 TAP 包，校验 {1} 个注册表成员哈希一致；安装前移出 {2} 个旧包').format(int(tap.get('merged') or 0), len(tap.get('verified_members') or []), len(tap.get('disable_before_install') or [])))

            else:
                lines.append('TAP compatible: no TAP detected, exported as an ordinary package')
            if gun_checks:
                lines.append(trs('火炮/炮口特效检查：{0} 项通过，{1} 项提示（共享登记、炮声、粒子、炮口挂点）。').format(sum(f.status=='pass' for f in gun_checks), sum(f.status=='warning' for f in gun_checks)))

                lines.extend(f.reason for f in gun_checks if f.status=='warning')
            fx_install=delivery.get('gun_effect_installation') or {}
            if fx_install.get('updated'):
                lines.append('Backed up and synced the client high-priority muzzle effect table.')
            management=report.get('component_management') or {}
            if management:
                if management.get('manageable',True):
                    lines.append('Vehicle package management: split sources saved; you can choose to keep the vehicle in "Manage installed mods".')
                else:
                    lines.append('Vehicle package management: '+str(management.get('reason') or 'Split sources not yet verified'))
            if watermark_sources:=((report.get('compatibility') or {}).get('watermarked_packages') or []):
                lines.append(trs('赛博水印合并：已吸收 {0} 个历史工坊坦克包；成品保留该水印供后续合并识别。').format(len(watermark_sources)))

            lines.extend([
                   trs('已扫描模组：{0} 个；拟安装资源冲突：{1} 项').format(report['compatibility_preflight']['package_count'], checked['counts']['resource_conflicts']),

                   trs('安装位置：{0}').format(delivery['install_into']),trs('内部构建缓存（不随包交付）：{0}').format(delivery['work_dir']),trs('内部诊断缓存（不随包交付）：{0}').format(delivery['debug_dir'])])

            if load.get('strategy')=='superset_loads_first':
                lines.insert(0,trs('交付包完整包含 {0} 个冲突旧包；旧包须备份移出活动 mods，避免客户端拒载提示。').format(len(load['contained'])))

            if retirement.get('backups'):
                lines.insert(0,trs('已校验备份并停用 {0} 个旧包；活动包重叠为 0。备份：{1}').format(len(retirement['backups']), retirement['backup_dir']))

            elif load.get('unresolved'):
                lines.insert(0,'These installed packages overlap with and are not contained in the new package; the client will ignore one of them, so remove them first: ')
                lines.extend(trs('{0}（重叠 {1} 个 res/ 成员）').format(Path(item['package']).name, item['shared_paths']) for item in load['unresolved'])

            disabled=delivery['disable_before_install']
            if disabled and load.get('strategy')!='superset_loads_first':
                details+='\nCompatible integration package generated; back up and remove the following old packages before installing:\n'+'\n'.join(Path(p).name for p in disabled)
                lines.insert(0,'The client ignores the other package with overlapping member paths; the integration package has merged these old packages, remove them first: ')
                lines.extend(Path(p).name for p in disabled)
            QMessageBox.information(self,trs('TAP 导出完成'),'\n'.join(lines)+trs('\n\n{0}\n隐藏登记：secret\n前置：nosecrettanks.wotmod + offline_limiter_remover.wotmod\n未做游戏加载验收。').format(details))

            return True
        finally:QApplication.restoreOverrideCursor()
    def vehicle_values(self):
        from .vehicle_setup import validate_vehicle_settings
        values={key:entry.text().strip() for key,entry in self.vehicle.items()}
        errors=validate_vehicle_settings(values)
        if errors:raise ValueError('\n'.join(trs(error) for error in errors))
        return values
    def save_vehicle(self):
        values=self.vehicle_values();self.snapshot()
        self.scene.settings['vehicle']=values
        self.scene.settings['client']={'root':self.client_root.text(),'version':self.client_version.text(),'host':self.host_vehicle.currentText()}
        self.log.appendPlainText(trs('车辆参数与数据源已保存到工程。'))
    def group(self):
        ids=self.selected_ids()
        if not ids:raise ValueError('Select the parts that make up the component.')
        name,ok=QInputDialog.getText(self,'Build component','Component name',text='TurretGroup')
        if ok:self.snapshot();n=self.scene.group(ids,name);self.refresh();self.pick(n.uuid)
    def build_add_menu(self):
        menu=QMenu(trs('添加'),self);menu.setObjectName('add_object_menu')
        axes_menu=menu.addMenu('Empty pivot')
        for axes,label in [('X','X axis'),('Y','Y axis'),('Z','Z axis'),('XYZ','All axes XYZ')]:
            action=axes_menu.addAction(label);action.setData(axes)
            action.triggered.connect(lambda checked=False,a=axes:self.guard(lambda:self.add_axis_empty(a)))
        return menu
    def show_add_menu(self):
        from PySide6.QtGui import QCursor
        if self.transform_session is not None:return
        self._add_menu=self.build_add_menu();self._add_menu.popup(QCursor.pos())
    def add_axis_empty(self,axes):
        from .pivots import create_axis_empty
        self.snapshot();node=create_axis_empty(self.scene,axes);self.refresh();self.pick(node.uuid)
        self.log.appendPlainText('Added '+node.name+'; place with G/XYZ, select the model first then Shift-select this empty, click set pivot.')
        return node
    def set_rotation_pivot(self,purpose=None):
        from .pivots import bind_rotation_pivot
        uid=self.active_id();pivot=self.scene.nodes[uid]
        if pivot.mesh_id:raise ValueError('The last-selected active object should be the empty pivot.')
        if purpose is None:
            labels=['Gun pitch (WoT X axis)','Turret yaw (WoT Y axis)','Custom pivot (edit only; no game runtime mapping yet)']
            axes=pivot.settings.get('rotation_pivot',{}).get('axes',list('XYZ'))
            index=1 if axes==['Y'] else (2 if axes==['Z'] else 0)
            choice,ok=QInputDialog.getItem(self,'Set pivot','Select the corresponding game component',labels,index,False)
            if not ok:return
            purpose=('gun','turret','custom')[labels.index(choice)]
        dirty=self.dirty;history=list(self.history);future=list(self.future);self.snapshot()
        try:report=bind_rotation_pivot(self.scene,self.selected_ids(),uid,purpose)
        except Exception:
            self.history=history;self.future=future;self.dirty=dirty;self.update_title();self.refresh();raise
        self.weapon_poses.clear();self.refresh();self.pick(uid)
        self.log.appendPlainText('Pivot binding complete (model and muzzle world positions kept): '+json.dumps(report,ensure_ascii=False))
        return report
    def check_pivot_mapping(self):
        from .pivots import mapping_report
        report=mapping_report(self.scene)
        self.log.appendPlainText(json.dumps(report,ensure_ascii=False,indent=2))
        QMessageBox.information(self,trs('WoT 转轴映射检查'),'\n'.join(report['errors']+report['warnings']) if report['errors'] else 'Standard axis and position check passed; in-game load not yet verified.\n'+'\n'.join(report['warnings']))
    def empty(self):
        name,ok=QInputDialog.getText(self,'Create Empty','Mount name',text='TurretPivot')
        if ok:self.snapshot();n=self.scene.add_empty(name);self.refresh();self.pick(n.uuid)
    def reparent(self):
        ids=self.selected_ids()
        if not ids:raise ValueError('Select the child object first.')
        candidates=[n for n in self.scene.nodes.values() if n.uuid not in ids]
        labels=[n.name+' ['+n.uuid[:8]+']' for n in candidates]
        choice,ok=QInputDialog.getItem(self,'Set parent','Parent object',labels,0,False)
        if ok:
            self.snapshot();parent=candidates[labels.index(choice)].uuid
            try:
                for uid in ids:self.scene.reparent(uid,parent,True)
            except Exception:self.undo();raise
            self.refresh()
    def unparent(self):
        self.snapshot()
        for uid in self.selected_ids():self.scene.reparent(uid,None,True)
        self.refresh()
    def pivot(self):
        n=self.current();pos=self.scene.world_matrix(n.uuid)[:3,3]
        text,ok=QInputDialog.getText(self,'Edit pivot','New world coordinates X Y Z (meters), keep child position',text=' '.join(str(v) for v in pos))
        if ok:
            values=[float(v) for v in text.replace(',',' ').split()]
            if len(values)!=3:raise ValueError('Please enter three coordinates.')
            self.snapshot();self.scene.move_pivot(n.uuid,values);self.refresh()
    def convert_axes(self):
        ids=self.selected_ids() or [n.uuid for n in self.scene.nodes.values() if not n.parent]
        if not ids:raise ValueError('Import the model first.')
        options=['Keep current axis orientation (Y up, Z forward/back)','X is the commander, rotate +90 degrees about Y','X is the commander, rotate -90 degrees about Y','Z up, rotate -90 degrees about X']
        choice,ok=QInputDialog.getItem(self,'Source axis','Put the selected root object into the transform group, without changing the original mesh',options,0,False)
        if not ok:return
        factor,ok=QInputDialog.getDouble(self,'Source units','Scale factor to convert to meters',1,.000001,100000,6)
        if not ok:return
        self.snapshot();node=self.scene.group(ids,'SourceAxis_Conversion',center=False)
        node.rotation=[-90,0,0] if options.index(choice)==3 else [0,90 if options.index(choice)==1 else -90 if options.index(choice)==2 else 0,0]
        node.scale=[factor]*3;self.refresh();self.pick(node.uuid);self.viewport.frame_all()
    def delete(self):
        ids=set(self.selected_ids())
        if not ids:return
        if QMessageBox.question(self,trs('删除对象'),trs('删除所选对象及其子级？'))!=QMessageBox.StandardButton.Yes:return
        self.snapshot()
        while True:
            extra={n.uuid for n in self.scene.nodes.values() if n.parent in ids}
            if extra<=ids:break
            ids|=extra
        for uid in ids:self.scene.nodes.pop(uid,None)
        self.refresh()
    def mark_dirty(self):
        self.dirty=True
        if not getattr(self,'suppress_title',False):self.update_title()
    def update_title(self):
        vehicle=self.scene.settings.get('vehicle',{})
        name=self.project.name if self.project else (vehicle.get('display_name') or trs('未命名工程'))
        brand = trs('WoT Ship Workshop' if self.workbench_category == 'ship_external' else
                 'WoT Fixed-Wing Workshop' if self.workbench_category == 'fixed_wing_external' else
                 'WoT Aircraft Workshop' if self.workbench_category == 'helicopter_external' else 'WoT Tank Workshop')
        self.setWindowTitle(('* ' if self.dirty else '')+brand+' · '+name)
    def closeEvent(self,event):
        if not self.dirty or getattr(self,'force_close',False) or not self.scene.nodes:
            event.accept();return
        answer=QMessageBox.question(self,trs('退出'),trs('The project has unsaved changes; save and exit?'),QMessageBox.StandardButton.Save|QMessageBox.StandardButton.Discard|QMessageBox.StandardButton.Cancel)
        if answer==QMessageBox.StandardButton.Cancel:event.ignore();return
        if answer==QMessageBox.StandardButton.Save:
            self.save()
            if self.dirty:event.ignore();return
        event.accept()
    def wizard_sources(self):
        from .vehicles import ClientSources
        root=self.client_root.text().strip()
        if not root or not (Path(root)/'res/packages/scripts.pkg').is_file():
            root=QFileDialog.getExistingDirectory(self,trs('选择 WoT 客户端：用于只读准备车辆基底'))
            if not root:raise ValueError(trs('尚未选择客户端；工程未创建。'))
            self.set_client_root(root)
            self.ensure_prerequisites()
        source=ClientSources(root,self.client_version.text())
        from .compatibility_check import attach_tap_library
        tap_library=attach_tap_library(source)
        if tap_library:self.log.appendPlainText(trs('客户端未完全安装 TAP；已从本地库加载 TAP 1.7 进行兼容性检查：%s') % tap_library)
        return source
    def prepare_wizard_base(self,values):
        from .project_bootstrap import prepare_vehicle_base
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:return prepare_vehicle_base(self.wizard_sources(),values)
        finally:QApplication.restoreOverrideCursor()
    def new(self):
        self.show_tank_sources()
        return True
    def start_linear_workflow(self, *, source=None, model_only=False):
        from .startup_wizard import StartupWizard
        dialog=StartupWizard(self,prepare_base=self.prepare_wizard_base,source=source)
        if model_only:
            dialog.new_button.click()
        while dialog.exec()==QDialog.DialogCode.Accepted:
            payload=dialog.result_payload()
            if model_only:
                payload['model_only'] = True
            try:
                if self.apply_startup_payload(payload):return True
            except Exception as error:
                self.log.appendPlainText(traceback.format_exc());QMessageBox.critical(self,trs('工程准备未完成'),str(error))
        return False
    def apply_startup_payload(self,payload,obj_path=None,parts=None,instances=None,pivot_settings=None):
        pivot_settings=copy.deepcopy(pivot_settings or payload.get('pivot_settings') or {})
        pitch_limits={}
        turret_limits={}
        gun_performance=copy.deepcopy(payload.get('gun_performance') or {})
        chassis_performance=copy.deepcopy(payload.get('chassis_performance') or {})
        mobility_performance=copy.deepcopy(payload.get('mobility_performance') or {})
        armor_stage_requested=bool(payload.get('armor_stage_requested',False))
        if payload['mode']=='edit_project':
            path,_=QFileDialog.getOpenFileName(self,trs('选择要修改的坦克工程'),str(ROOT/'projects'),'Workshop project (*.wotproj *.json)')
            if not path:return False
            self.open_project(path);return True
        if payload['mode']=='new':
            values=payload['vehicle'];prepared=payload.get('prepared_base')
            if not prepared or prepared.get('status')!='prepared':raise ValueError('Complete the base preparation for the nation, tier and vehicle type first, then enter the editor.')
        else:
            values=None;prepared=None
        source=payload.get('source','combine')
        sources=None;native_source=bool(payload.get('native_source',False))
        if source=='combine' or payload['mode']=='edit_vehicle':
            sources=self.wizard_sources()
            if parts is None:
                from .part_wizard import PartAssemblyWizard
                wizard=PartAssemblyWizard(self,sources,nation=values['nation'] if values else 'uk',
                    model_only=bool(payload.get('model_only', False)))
                if wizard.exec()!=QDialog.DialogCode.Accepted:return False
                parts=wizard.selected_parts;sources=wizard.sources;native_source=wizard.native_source_checkbox.isChecked()
                hidden_turret=bool(wizard.skip_turret and any(p['role']=='gun' for p in parts))
                hidden_offsets=wizard._offsets if hidden_turret else None
                # Every placed instance, copies included, with its placement.
                instances=wizard.assembly_instances
                pivot_settings=copy.deepcopy(getattr(wizard,'pivot_settings',{}) or {})
                pitch_limits=dict(getattr(wizard,'pitch_limits',{}) or {})
                turret_limits=dict(getattr(wizard,'turret_limits',{}) or {})
                gun_performance=copy.deepcopy(getattr(wizard,'gun_performance',{}) or {})
                chassis_performance=copy.deepcopy(getattr(wizard,'chassis_performance',{}) or {})
                mobility_performance=copy.deepcopy(getattr(wizard,'mobility_performance',{}) or {})
                armor_stage_requested=bool(getattr(wizard,'armor_stage_requested',False))
                self.client_root.setText(str(sources.root));self.client_version.setText(sources.version)
                self.remember_client_settings();self.ensure_prerequisites()
                if values is not None:prepared=self.prepare_wizard_base(values)
            if not parts:raise ValueError('Select the vehicle part to import first.')
            if values is None:
                from .vehicle_setup import default_vehicle_settings
                first=parts[0];nation=first.get('source_nation',first.get('nation','uk'));vehicle=first.get('source_vehicle',first.get('vehicle',''))
                entry=next(v for v in sources.catalog(nation) if v['name']==vehicle)
                values=default_vehicle_settings(vehicle+' Edit copy');values.update(nation=nation,level=entry['level'],**{'class':next((c for c in ('lightTank','mediumTank','heavyTank','AT-SPG','SPG') if c in entry['tags'].split()),'mediumTank')})
                prepared=self.prepare_wizard_base(values)
        elif obj_path is None:
            obj_path,_=QFileDialog.getOpenFileName(self,trs('选择你的 OBJ 模型'),'','Model (*.obj *.zip)')
            if not obj_path:return False
        if native_source:
            if payload.get('turret_mode','single')!='single':raise ValueError('The native gun-swap path currently uses a single turret; for multi-turrets use an independent assembly project.')
            grouped={role:[p for p in parts if p['role']==role] for role in ('chassis','hull','turret','gun')}
            if any(len(p)!=1 for p in grouped.values()):raise ValueError('For a native gun swap, select one chassis, one hull, one turret and one main gun.')
            hull_part=grouped['hull'][0]
            if any(grouped[r][0]['vehicle']!=hull_part['vehicle'] or grouped[r][0]['nation']!=hull_part['nation'] for r in ('chassis','turret')):raise ValueError('The current native gun swap keeps the chassis, hull and turret of the same vehicle; only the main gun is swapped.')
            if values['nation']!=hull_part['nation'] or grouped['gun'][0]['nation']!=values['nation']:raise ValueError('The current native gun swap uses a same-nation vehicle and main gun.')
            from .project_bootstrap import prepare_vehicle_base
            prepared=prepare_vehicle_base(sources,values,preferred_host=hull_part['vehicle'])
            host_definition=sources.xml('scripts/item_defs/vehicles/'+values['nation']+'/'+hull_part['vehicle']+'.xml')
            values['health']=host_definition.findtext('hull/maxHealth',values['health'])
        if prepared.get('name'):
            values['name']=prepared['name']
        scene=Scene();scene.settings.update(vehicle=values,client={'root':self.client_root.text(),'version':self.client_version.text(),'host':prepared['host']},prepared_base=prepared,export_normal_sign=-1,normal_conversion_rule='wot_N_only_v1',workflow={'mode':payload['mode'],'source':source,'turret_mode':payload.get('turret_mode','single'),'step':'edit_and_bind'})
        if pitch_limits:scene.settings['gun_pitch_limits']=pitch_limits
        if turret_limits:scene.settings['turret_limits']=turret_limits
        if gun_performance:
            from .gun_performance import validate_performance
            scene.settings['gun_performance']=validate_performance(gun_performance)
        if chassis_performance:
            from .chassis_performance import validate_chassis_performance
            validate_chassis_performance(chassis_performance)
            scene.settings['chassis_performance']=chassis_performance
        if mobility_performance:
            from .mobility_performance import validate_mobility_performance
            scene.settings['mobility_performance']={'version':1,**validate_mobility_performance(mobility_performance)}
        if pivot_settings:scene.settings['wizard_pivots']=copy.deepcopy(pivot_settings)
        if source=='obj':
            imported=scene.import_zip(obj_path) if str(obj_path).lower().endswith('.zip') else scene.import_obj(obj_path)
        else:
            from datetime import datetime
            cache=ROOT/'artifacts'/'component_library'/datetime.now().strftime('%Y%m%d_%H%M%S_%f');imported=[]
            if native_source:
                from .native_preview import build_native_preview
                preview=build_native_preview(scene,sources,parts,cache);imported=preview['nodes']
                scene.settings.update(native_parts=copy.deepcopy(parts),native_pitch_policy='host',native_preview_notes=preview['preview_notes'],native_mounts=preview['mounts'])
            elif instances:
                imported=import_assembly_instances(scene,sources,instances,cache)
                scene.settings['assembly_instances']=copy.deepcopy(instances)
            else:
                from .component_library import import_part
                for index,part in enumerate(parts):imported.extend(import_part(scene,sources,part,cache/str(index)))
        if locals().get('hidden_turret') and not pivot_settings:
            from .hidden_turret import attach_hidden_turret
            gun_nodes=[n for n in imported if n.role=='gun']
            if gun_nodes:
                offsets=hidden_offsets or {}
                position=list(offsets.get('turret') or [0,0,0])
                if instances:
                    # Gun nodes already sit at the wizard's absolute placement; the
                    # wrapper becomes their parent, so re-express them locally first.
                    for node in gun_nodes:
                        node.position=[float(node.position[i])-float(position[i]) for i in range(3)]
                attach_hidden_turret(scene,gun_nodes,position)
                self.log.appendPlainText(trs('无炮塔坦克：已构建不可见挂点，主炮悬挂于该位置。'))
        self.create_workflow_structure(scene,payload.get('turret_mode','single'),imported)
        from .gui_presets import apply_gui_preset
        apply_gui_preset(scene)
        self.scene=scene;self.project=None;self.history=[];self.future=[];self.sel_order=[];self.weapon_poses={};self.rig_state=None
        for key,value in values.items():self.vehicle[key].setText(str(value))
        self.host_vehicle.clear();self.host_vehicle.setEditText(prepared['host']);self.sync_export_normal_rule(-1)
        self.dirty=True;self.refresh();self.update_title();self.viewport.frame_all();self.tabs.setCurrentIndex(1)
        self.log.appendPlainText('Base preparation complete: '+prepared['host']+'；'+prepared['note'])
        if native_source:
            self.log.appendPlainText(trs('原生换炮：游戏直接读取原始模型、骨骼、材质与碰撞；不导出预览网格。'))
            for note in scene.settings.get('native_preview_notes',[]):self.log.appendPlainText(note)
        self.log.appendPlainText(trs('下一步：将模型部件绑定到车体/底盘/炮塔/火炮分组，放置炮塔 Y 与火炮 X 转轴，然后检查四组件。'))
        if payload.get('turret_mode')=='multi':self.log.appendPlainText(trs('已构建两个独立的炮塔装配组；可继续添加。多炮塔运行尚未适配；普通单包导出不冒充多炮塔成品。'))
        if armor_stage_requested and not payload.get('model_only', False):
            from .design_workflow import run_armor_stage
            if run_armor_stage(self,show_intro=False):
                from .internal_modules_dialog import run_internal_modules_stage
                self.guard(lambda:run_internal_modules_stage(self))
                self.show_wizard_finish()
        return True
    def show_wizard_finish(self):
        dialog=QDialog(self)
        dialog.setObjectName('wizard_finish_dialog')
        dialog.setWindowTitle(trs('构建向导 · 装甲编辑完成'))
        layout=QHBoxLayout(dialog)
        save_export=QPushButton(trs('保存并导出'),dialog)
        save_export.setObjectName('wizard_save_export')
        save_export.setDefault(True)
        edit=QPushButton(trs('进入主编辑器'),dialog)
        edit.setObjectName('wizard_enter_editor')
        layout.addWidget(save_export);layout.addWidget(edit)

        def finish():
            if self.save() and self.export_tap():
                dialog.accept()

        save_export.clicked.connect(lambda:self.guard(finish))
        edit.clicked.connect(dialog.accept)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
    def create_workflow_structure(self,scene,turret_mode,imported):
        instances=scene.settings.get('assembly_instances') or []
        chassis=scene.add_empty('Chassis component');chassis.role='chassis'
        hull=scene.add_empty('Hull component');hull.role='hull'
        mounts=scene.settings.get('native_mounts',{})
        # Mounts describe the native preview's own layout. A wizard assembly already
        # carries the placement the user built, so mounts must not move it: the group
        # empties follow the instances instead, and every reparent keeps world pose.
        use_mounts=bool(mounts) and not instances
        if use_mounts:
            chassis.position=list(mounts.get('chassis',(0,0,0)));hull.position=list(mounts.get('hull',(0,0,0)))
        elif instances:
            position=role_instance_position(instances,'chassis')
            if position is not None:chassis.position=list(position)
            position=role_instance_position(instances,'hull')
            if position is not None:hull.position=list(position)
        groups={'chassis':chassis,'hull':hull}
        for number in range(2 if turret_mode=='multi' else 1):
            turret=scene.add_empty('Turret pivot '+str(number+1));turret.role='turret';turret.settings['rotation_pivot']={'axes':['Y'],'purpose':'turret'}
            gun=scene.add_empty('Gun pitch '+str(number+1));gun.role='gun';gun.settings['rotation_pivot']={'axes':['X'],'purpose':'gun'}
            turret.settings['weapon']={'control':'main' if number==0 else 'independent'};gun.settings['weapon']={'control':'main' if number==0 else 'independent'}
            muzzle=scene.add_empty('Muzzle marker '+str(number+1));muzzle.role='muzzle'
            if use_mounts:
                turret.position=list(mounts.get('turret',(0,0,0)));gun.position=list(mounts.get('gun',(0,0,0)));muzzle.position=list(mounts.get('muzzle',mounts.get('gun',(0,0,0))))
            elif instances:
                position=role_instance_position(instances,'turret')
                if position is not None:turret.position=list(position)
                position=role_instance_position(instances,'gun')
                if position is not None:
                    gun.position=list(position);muzzle.position=list(position)
            scene.reparent(turret.uuid,hull.uuid,True);scene.reparent(gun.uuid,turret.uuid,True);scene.reparent(muzzle.uuid,gun.uuid,True)
            if number==0:groups.update(turret=turret,gun=gun)
        gun_instances=[item for item in instances if item.get('role')=='gun']
        gun_groups={}
        if turret_mode=='single' and len(gun_instances)>1:
            from .multibarrel import create_barrel_groups
            gun_groups=create_barrel_groups(scene,groups,gun_instances,imported)
        for node in imported:
            role=node.settings.get('assembly_role') or node.role
            if role in groups:
                target=gun_groups.get(node.settings.get('instance_id'),groups[role])
                node.role='mesh';scene.reparent(node.uuid,target.uuid,True)
        if scene.settings.get('wizard_pivots'):
            from .workflow_pivots import apply_workflow_pivots
            scene.settings['wizard_pivot_application']=apply_workflow_pivots(scene,groups)
    def refresh_native_preview(self):
        from .refresh_native_preview import refresh_native_preview
        from datetime import datetime
        if not self.scene.settings.get('native_parts'):raise ValueError('The current project has no native part source.')
        self.snapshot();sources=self.wizard_sources()
        result=refresh_native_preview(self.scene,sources,ROOT/'artifacts'/'preview_refresh'/datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        self.mark_dirty();self.refresh();self.viewport.frame_all()
        self.log.appendPlainText('Native preview updated: '+json.dumps(result,ensure_ascii=False))
        return result
    def import_component_library(self):
        from .component_library import ComponentLibraryDialog,import_part
        from datetime import datetime
        sources=self.wizard_sources();dialog=ComponentLibraryDialog(self,sources,initial_nation=self.vehicle['nation'].text())
        if dialog.exec()!=QDialog.DialogCode.Accepted:return
        sources=dialog.sources
        self.snapshot();cache=ROOT/'artifacts'/'component_library'/datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        try:
            for index,part in enumerate(dialog.selected_parts):
                for node in import_part(self.scene,sources,part,cache/str(index)):node.role='mesh'
        except Exception:self.undo();raise
        self.refresh();self.viewport.frame_all()
    def import_file(self,path=None,collision=False):
        if not path:path,_=QFileDialog.getOpenFileName(self,trs('导入模型'),'','Model (*.obj *.zip *.model)')
        if not path:return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.snapshot()
            try:
                if str(path).lower().endswith('.model'):
                    from .native import import_static_model
                    nodes=import_static_model(self.scene,path)
                else:nodes=self.scene.import_zip(path) if str(path).lower().endswith('.zip') else self.scene.import_obj(path)
            except Exception:
                # Roll back a partial import so the scene never keeps half-loaded geometry.
                self.history and self.undo()
                raise
            if collision:
                for n in nodes:n.role='collision'
            self.mark_dirty();self.refresh();self.viewport.frame_all();self.log.appendPlainText(trs('导入 {0}：{1} 个对象。').format(path, len(nodes)))

        finally:QApplication.restoreOverrideCursor()
    def save(self,save_as=False):
        path=str(self.project) if self.project and not save_as else ''
        model_project = self.scene.settings.get('workbench_category') in ('fixed_wing_external', 'ship_external')
        values = dict(self.scene.settings.get('vehicle', {})) if model_project else self.vehicle_values()
        if not path:
            from .vehicle_setup import filename_stem_from_display
            stem=filename_stem_from_display(values['display_name'])
            path,_=QFileDialog.getSaveFileName(self,trs('保存工程'),str(ROOT/'projects'/(stem+'.wotproj')),'Workshop project (*.wotproj)')
            if path:
                selected=Path(path)
                target=selected.with_name(stem+'.wotproj')
                path=str(target)
        if path:
            target=Path(path)
            if target.exists() and (self.project is None or target.resolve()!=self.project.resolve()):
                QMessageBox.warning(self,trs('工程名已存在'),trs('不会覆盖已有工程：{0}。请使用另一个坦克名或选择新文件名。').format(target.name))

                return
            self.scene.settings['vehicle']=values
            if not model_project:
                self.scene.settings['client']={'root':self.client_root.text(),'version':self.client_version.text(),'host':self.host_vehicle.currentText()}
            self.scene.save(path);self.project=target;self.dirty=False;self.update_title();self.log.appendPlainText('Save project: '+path)
            return True
        return False
    def open_project(self,path=None):
        if not path:path,_=QFileDialog.getOpenFileName(self,trs('打开工程'),str(ROOT/'projects'),'Workshop project (*.wotproj *.json)')
        if path:
            self.scene=Scene.load(path);self.project=Path(path);self.history=[];self.future=[]
            values=self.scene.settings.get('vehicle',{})
            for key,entry in self.vehicle.items():
                if key in values:entry.setText(str(values[key]))
            client=self.scene.settings.get('client',{})
            if 'root' in client:self.client_root.setText(client['root'])
            if 'version' in client:self.client_version.setText(client['version'])
            self.host_vehicle.clear();self.host_vehicle.setEditText(client.get('host',''))
            self.sync_export_normal_rule(-1)
            self.dirty=False;self.refresh();self.update_title();self.viewport.frame_all()
            category = self.scene.settings.get('workbench_category')
            if 'ship' in self.scene.settings or category == 'ship_external':
                category = 'ship_external'
            elif 'fixed_wing' in self.scene.settings or self.scene.settings.get('workflow', {}).get('aircraft_type') == 'fixed_wing':
                category = 'fixed_wing_external'
            elif 'helicopter' in self.scene.settings or 'z10me_ground' in self.scene.settings:
                category = 'helicopter_external'
            from .workbench import normalize_workbench
            if category != 'helicopter_external':
                origin = {'tank_component': 'combine', 'tank_external': 'obj'}.get(category)
                if origin is None:
                    origin = self.scene.settings.get('workflow', {}).get('source')
                if origin is None and self.scene.settings.get('external_model_import'):
                    origin = 'obj'
                if origin:
                    self.scene.settings.setdefault('model_source', origin)
            category = normalize_workbench(category)
            if category not in ('tank', 'helicopter_external', 'fixed_wing_external', 'ship_external'):
                category = 'tank'
            self.enter_workbench(category, editing=True)
    def rig_mark_v(self):
        from .presets import rig
        self.snapshot();report=rig(self.scene);self.rig_state=report
        self.log.appendPlainText(json.dumps(report,ensure_ascii=False,indent=2))
        self.refresh();self.viewport.frame_all()
        self.tabs.setCurrentIndex(1)
        QMessageBox.information(self,trs('快速装配完成'),trs('{0} 个炮塔站：底盘{1}件、车体{2}件、机枪{3}件。\n炮塔/炮耳/炮口已建Empty，参数为缺省值，请用武器面板核对射界与炮口位置。').format(len(report['stations']), report['chassis_parts'], report['hull_parts'], report['mg_parts']))

    def export_obj(self):
        path,_=QFileDialog.getSaveFileName(self,trs('导出装配 OBJ'),'','OBJ (*.obj)')
        if path:self.scene.export_obj(path);self.log.appendPlainText('Export assembly OBJ: '+path)
    def mode(self,value):self.viewport.mode=value;self.viewport.update()
    def wire(self):self.viewport.wire=not self.viewport.wire;self.viewport.update()
    def ortho(self):self.viewport.ortho=not self.viewport.ortho;self.viewport.update()
    def angle(self,yaw,pitch):self.viewport.yaw=yaw;self.viewport.pitch=pitch;self.viewport.update()
    def validate(self):
        issues=[];tri=0
        for n in self.scene.nodes.values():
            try:
                m=self.scene.world_matrix(n.uuid)
                if not np.isfinite(m).all():issues.append(n.name+': non-finite transform')
            except Exception as e:issues.append(n.name+': '+str(e))
            if n.mesh_id:
                mesh=self.scene.meshes[n.mesh_id];tri+=len(mesh.indices)
                if mesh.indices.size and (mesh.indices.min()<0 or mesh.indices.max()>=len(mesh.positions)):issues.append(n.name+': index out of range')
                if not np.isfinite(mesh.positions).all():issues.append(n.name+': non-finite vertex')
        self.log.appendPlainText(trs('工程检查：{0} 对象，{1:,} 三角形，{2} 项问题。\n').format(len(self.scene.nodes), tri, len(issues))+'\n'.join(issues))

        QMessageBox.information(self,trs('工程结构检查'), '\n'.join(issues) if issues else trs('结构检查通过：{0:,} 三角形。\n此检查不代表游戏加载或渲染验收。').format(tri))

    def inspect_havok(self):
        from .havok import inspect
        path,_=QFileDialog.getOpenFileName(self,trs('选择 Havok 文件'),'','Havok (*.havok);;All files (*)')
        if not path:return
        report=inspect(path);self.log.appendPlainText(json.dumps(report,ensure_ascii=False,indent=2))
        types=len(report['type_histogram'])
        QMessageBox.information(self,trs('Havok 只读检查'),trs('SDK {0}\n段：{1}\nITEM 条目 {2}（非零 {3}），类型 {4} 种\nDATA {5} 字节\n\n只读：不解释碰撞几何，不生成 Havok。').format(report['sdk_version'], ', '.join(report['tag0_sections']), report['item_entries'], report['nonzero_entries'], types, report['data_bytes']))

    def havok_status(self):QMessageBox.information(self,trs('OBJ → Havok'),trs('SDK20200200 完整碰撞链已接通：逐面装甲与模块绑定 -> 四组件局部坐标 -> 碰撞 / 物理 / 触发 -> 根图压缩与独立回读 -> 合并进既有车辆单包。\n请先绑定完整三分支物理输入。输入清单绑定当前局部几何哈希；几何变化后必须重建凸分解。导出只写新文件；游戏内结果另行验收。'))
    def bind_collision_geometry_recipe(self):
        path,_=QFileDialog.getOpenFileName(self,trs('绑定完整四组件物理输入清单'),'','Physics input manifest (*.json)')
        if not path:return
        recipe=json.loads(Path(path).read_text(encoding='utf-8-sig'))
        if recipe.get('schema')!='workshop.complete_collision_geometry.v1' or set(recipe.get('components',{}))!={'hull','chassis','turret','gun'}:
            raise ValueError('Please select the complete three-branch physics input manifest containing the four main components.')
        self.snapshot();self.scene.settings['collision_geometry_recipe']=str(Path(path).resolve());self.mark_dirty()
        self.log.appendPlainText('Complete physics input bound: '+path+'; on export, check each local mesh against the Havok hash.')
    def export_collision_havok(self):
        from .collision_workflow import export_collision_package
        base,_=QFileDialog.getOpenFileName(self,trs('选择要修补的完整既有车辆包'),'','Vehicle package (*.wotmod)')
        if not base:return
        recipe=self.scene.settings.get('collision_geometry_recipe')
        if not recipe:
            recipe,_=QFileDialog.getOpenFileName(self,trs('选择完整四组件物理输入清单'),'','Physics input manifest (*.json)')
            if not recipe:return
        output,_=QFileDialog.getSaveFileName(self,trs('导出新的完整车辆单包（不写入客户端）'),Path(base).name,'Vehicle package (*.wotmod)')
        if not output:return
        if not output.lower().endswith('.wotmod'):output+='.wotmod'
        diagnostic=Path(output).with_suffix('.collision.json')
        if diagnostic.exists():raise ValueError('The diagnostic file already exists; please use a new output name.')
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            sources=self.wizard_sources()
            with sources.batch():report=export_collision_package(self.scene,sources,base,output,geometry_recipe=recipe)
            diagnostic.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        finally:QApplication.restoreOverrideCursor()
        self.log.appendPlainText(json.dumps(report,ensure_ascii=False,indent=2))
        ready=report.get('installation',{}).get('ready',False)
        QMessageBox.information(self,trs('碰撞单包已生成'),'Output: '+output+'\nThe four components three branches are verified; the original package, water scripts and current project are kept.'+('On install, use this file to replace the original same-vehicle package; back up the old package and remove it from mods first.' if ready else 'The compatibility report still has duplicate-named resources; complete the integration per the report before installing.')+'\nIn-game grounding, shove and hit results are recorded separately.')
    def capabilities(self):QMessageBox.information(self,trs('当前能力'),trs('已实现：OBJ/ZIP、静态 WoT 模型读取、对象层级、移动轴、Empty、动画预览、工程保存、OBJ 导出。\n材质支持 AM/法线/GMM/AO；视口 BRDF 光照尚未与 WoT 对照。\n可生成宿主克隆包与单主炮塔四组件场景绑定候选。\n碰撞 OBJ 可经完整物理输入重建三分支并合并进同车单包；任意 SDK 编码、动态履带及其他车型仍按各自状态在游戏内验收。'))
    def package_browser(self):
        from .packages import inspect_package,extract_package
        from PySide6.QtWidgets import QDialog
        path,_=QFileDialog.getOpenFileName(self,trs('读取游戏包'),'','Game package (*.pkg *.wotmod *.zip)')
        if not path:return
        entries=inspect_package(path)
        dialog=QDialog(self);dialog.setWindowTitle(trs('原包资源浏览'));dialog.resize(950,650)
        layout=QVBoxLayout(dialog);search=QLineEdit();search.setPlaceholderText(trs('按车辆名或资源路径过滤'));layout.addWidget(search)
        tree=QTreeWidget();tree.setHeaderLabels(['In-package path','bytes']);tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection);layout.addWidget(tree)
        for entry in entries:
            if not entry['directory']:tree.addTopLevelItem(QTreeWidgetItem([entry['name'],str(entry['size'])]))
        tree.setColumnWidth(0,720)
        def filter_items(text):
            for k in range(tree.topLevelItemCount()):
                item=tree.topLevelItem(k);item.setHidden(text.casefold() not in item.text(0).casefold())
        search.textChanged.connect(filter_items)
        button=QPushButton(trs('将所选资源导出到空目录'));layout.addWidget(button)
        def extract():
            names=[i.text(0) for i in tree.selectedItems()]
            if not names:raise ValueError('Select an in-package resource first.')
            out=QFileDialog.getExistingDirectory(dialog,trs('选择空输出目录'))
            if out:
                count=extract_package(path,out,names);self.log.appendPlainText(trs('解包 {0} 项到 {1}').format(count, out))

                QMessageBox.information(dialog,trs('解包完成'),trs('已导出 {0} 项。').format(count))

        button.clicked.connect(lambda:self.guard(extract));dialog.exec()
    def export_candidate(self):
        from .exporter import export_scene_candidate
        base=QFileDialog.getExistingDirectory(self,trs('选择导出父目录（将新建候选目录）'))
        if not base:return
        name,ok=QInputDialog.getText(self,'Static resource candidate','ASCII resource name',text='Mark_V_Candidate')
        if not ok:return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result=export_scene_candidate(self.scene,Path(base)/name,name)
            from .delivery import verify_installable_package
            checked=verify_installable_package(result['package']['path']) if result['package'] else None
            self.log.appendPlainText(json.dumps({**result['package'],'package_check':checked},ensure_ascii=False,indent=2))
            QMessageBox.information(self,trs('候选已导出'),trs('已导出 {0} 个静态部件。\n包：{1}\n中间物：{2}；清单：{3}\n成员全部位于res/，根上有meta.xml。\n无车辆注册、多武器运行控制与完整WoT材质，详见candidate_manifest.json。').format(len(result['objects']), result['package']['path'], Path(base)/name/'staging', Path(base)/name/'candidate_manifest.json'))

        finally:QApplication.restoreOverrideCursor()
    def export_scripts(self):
        from .exporter import export_sidecar
        source=QFileDialog.getExistingDirectory(self,trs('选择版本目录内容（例如 scripts 子目录的父目录）'))
        if not source:return
        output=QFileDialog.getExistingDirectory(self,trs('选择发布父目录'))
        if not output:return
        version,ok=QInputDialog.getText(self,'Target game version','res_mods version directory',text='2.3.1.2')
        if not ok:return
        result=export_sidecar(source,output,version);self.log.appendPlainText(json.dumps(result,ensure_ascii=False,indent=2))
        QMessageBox.information(self,trs('散件导出完成'),trs('已复制并校验 Python 2.7 字节码魔数。字节码魔数检查不等同于游戏运行验证。'))
    def package_staging(self):
        from .exporter import pack_wotmod
        from .delivery import INSTALL_HINT,verify_installable_package
        staging=QFileDialog.getExistingDirectory(self,trs('选择资源目录（res 目录或其父目录）'))
        if not staging:return
        path,_=QFileDialog.getSaveFileName(self,trs('保存 wotmod'),'','WoT mod (*.wotmod)')
        if not path:return
        result=pack_wotmod(staging,path);details=verify_installable_package(path)
        self.log.appendPlainText(json.dumps({**result,'package_check':details},ensure_ascii=False,indent=2))
        QMessageBox.information(self,trs('打包完成'),INSTALL_HINT+str(Path(path).resolve())+'\nThe ZIP_STORED package has been read back and CRC-verified; all members are under res/, with meta.xml at the root and no ZIP64 local header. The resource directory must itself contain complete vehicle registration data.')

def main():
    configure_gl();app=QApplication(sys.argv);app.setStyle('Fusion')
    app.setStyleSheet('''
QMainWindow,QWidget { background:#24282e; color:#dde2e9; }
QLineEdit,QDoubleSpinBox,QComboBox,QTreeWidget,QPlainTextEdit { background:#191d23; color:#e5e9ef; }
QPushButton { padding:6px; background:#39434f; border:1px solid #526171; border-radius:3px; }
QPushButton:hover { background:#456782; }
QPushButton:checked { background:#2878a5; border-color:#79c3e8; }
QToolBar#workbench_bar { spacing:4px; padding:5px; background:#1b2026; border-bottom:1px solid #526171; }
QLabel#workbench_heading { font-size:30px; font-weight:600; color:#f0f4f8; }
QLabel#workbench_intro { font-size:15px; color:#aebbc8; }
QFrame#workbench_card { background:#2d353e; border:1px solid #4d5b68; border-radius:5px; min-height:220px; }
QLabel#workbench_card_title { font-size:19px; font-weight:600; color:#f0f4f8; }
QLabel#workbench_card_subtitle { color:#c0cad4; }
QLabel#workbench_card_steps { color:#82c7e8; line-height:1.4; }
QLabel#workbench_note { color:#8d9aa7; }
QMenu::item:selected { background:#456782; }
QTreeWidget::item:selected { background:#365e81; }
''')
    initialize_language()
    w=Window()
    w.ensure_prerequisites()
    w.show()
    if '--project' not in sys.argv:
        w.enter_home()
    if '--sample' in sys.argv:QTimer.singleShot(250,lambda:w.guard(lambda:w.import_file(str(SAMPLE))))
    if '--project' in sys.argv:
        index=sys.argv.index('--project')
        project_path=sys.argv[index+1] if index+1<len(sys.argv) else ''
        # Bind the path now: later argument parsing reuses the ``index`` name.
        if project_path:QTimer.singleShot(250,lambda path=project_path:w.guard(lambda:w.open_project(path)))
    if '--tank-section' in sys.argv:
        index=sys.argv.index('--tank-section')
        section=sys.argv[index+1] if index+1<len(sys.argv) else 'internal'
        steps={'model':0,'weapons':1,'mobility':2,'armor':3,'internal':4,'vehicle':5,'review':6}
        target=int(section) if section.isdigit() else steps.get(section,4)
        def open_tank_section():
            if not w.scene.nodes:
                raise ValueError('Open a tank project first.')
            if w.workbench_category!='tank':w.enter_workbench('tank',editing=True)
            return w.select_workbench_step(target)
        QTimer.singleShot(1400,lambda:w.guard(open_tank_section))
    if '--sail-preview' in sys.argv:
        QTimer.singleShot(1600, lambda: w.guard(w.open_sail_preview))
    if '--ship-section' in sys.argv:
        ship_index = sys.argv.index('--ship-section')
        ship_section = sys.argv[ship_index+1] if ship_index+1 < len(sys.argv) else 'model'
        ship_steps = {'model':0, 'water':1, 'weapons':2, 'armor':3, 'modules':4, 'review':5}
        def open_ship_section():
            if w.workbench_category != 'ship_external':
                raise ValueError('Open a ship project first.')
            return w.select_workbench_step(ship_steps.get(ship_section, 0))
        QTimer.singleShot(1400, lambda: w.guard(open_ship_section))
    if '--helicopter-section' in sys.argv:
        section_index = sys.argv.index('--helicopter-section')
        section_name = sys.argv[section_index + 1] if section_index + 1 < len(sys.argv) else 'rotors'
        def open_helicopter_section():
            from .helicopter_editor import run_helicopter_editor
            if not w.scene.nodes:
                raise ValueError('Open a helicopter project first.')
            w.enter_workbench('helicopter_external', editing=True)
            return run_helicopter_editor(w, section_name)
        QTimer.singleShot(1200, lambda: w.guard(open_helicopter_section))
    if '--fixed-wing-gear-test' in sys.argv:
        QTimer.singleShot(1200, lambda: w.guard(lambda: w.open_fixed_wing_gear_test(auto_play='--gear-auto' in sys.argv)))
    if '--fixed-wing-roll-test' in sys.argv:
        QTimer.singleShot(1200, lambda: w.guard(lambda: w.open_fixed_wing_roll_test(auto_play='--roll-auto' in sys.argv)))
    if '--smoke' in sys.argv:
        def capture():
            out=ROOT/'artifacts';out.mkdir(exist_ok=True);w.grab().save(str(out/'workbench.png'));app.quit()
        QTimer.singleShot(10000,capture)
    return app.exec()

if __name__=='__main__':sys.exit(main())
