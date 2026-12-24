"""Read-only vehicle parts browser and bounded static resource import.

The dialog only returns descriptions.  Import is an explicit caller operation;
BPVTxyznuvtb local/static geometry is the native reader's supported subset.
No vehicle assembly offsets, attachment points, animation or skinning are inferred.
"""
from pathlib import Path, PurePosixPath
from contextlib import nullcontext as _nullcontext
import json
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET

from .core import Scene
from .native import import_static_model, parse_xml
from .vehicles import ClientSources, NATIONS
from .i18n import tr

ROLES = ('chassis', 'hull', 'turret', 'gun')
ROLE_LABELS = {'chassis': 'Tracks / chassis', 'hull': 'Hull', 'turret': 'Turret', 'gun': 'Gun barrel'}
NATION_LABELS = {'ussr': 'USSR', 'germany': 'Germany', 'usa': 'USA', 'china': 'China',
                 'france': 'France', 'uk': 'UK', 'japan': 'Japan', 'czech': 'Czechoslovakia',
                 'sweden': 'Sweden', 'poland': 'Poland', 'italy': 'Italy'}
STATIC_LIMITATION = ('Only static local BPVTxyznuvtb meshes are supported; skinning, animation and other vertex formats show import errors.'
                     'Keep model-local geometry; do not auto-set hull coordinates, turret mounts, or assembly relations.')


def _resource_path(value):
    """Reject Windows and archive escapes before consulting any source layer."""
    if not isinstance(value, str):
        raise ValueError('Resource path must be a string.')
    value = value.strip().replace('\\', '/')
    pieces = value.split('/')
    if (not value or value.startswith('/') or any(p in ('', '.', '..') for p in pieces)
            or any(c in value for c in ':\x00<>"|?*')
            or any(ord(c) < 32 for c in value)
            or any(p.endswith((' ', '.')) for p in pieces)):
        raise ValueError('Resource path must be a package-relative path: ' + repr(value))
    reserved = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)),
                *(f'LPT{i}' for i in range(1, 10))}
    if any(p.split('.')[0].upper() in reserved for p in pieces):
        raise ValueError('Resource path contains a reserved device name.')
    return str(PurePosixPath(value))


def _vehicle_identity(nation, vehicle):
    if nation not in NATIONS:
        raise ValueError('Unknown nation.')
    if not isinstance(vehicle, str) or not re.fullmatch(r'[A-Za-z0-9_\-]+', vehicle):
        raise ValueError('Vehicle internal name invalid.')
    return f'scripts/item_defs/vehicles/{nation}/'


def _shared_guns(sources, nation):
    """The nation's shared-gun registry, parsed once per source object.

    Reading it per vehicle re-parsed a multi-megabyte tree hundreds of times,
    which is what made each wizard step take tens of seconds.
    """
    cache = getattr(sources, '_shared_gun_cache', None)
    if cache is None:
        cache = sources._shared_gun_cache = {}
    if nation in cache:
        return cache[nation]
    try:
        registry = sources.xml('scripts/item_defs/vehicles/%s/components/guns.xml' % nation, True)
    except (FileNotFoundError, OSError, ValueError):
        registry = None
    shared = registry.find('shared') if registry is not None else None
    cache[nation] = shared
    return shared


def parts_index(sources, nation, lister=None):
    """Every role's parts in one catalog pass, memoized per source object.

    Building all four roles together costs one scan instead of one per step, so
    moving through the wizard stops re-scanning the whole nation every time.
    ``lister`` lets a caller keep its own (test-injectable) listing function.
    """
    lister = lister or list_vehicle_parts
    cache = getattr(sources, '_parts_index', None)
    if cache is None:
        cache = sources._parts_index = {}
    if nation in cache:
        return cache[nation]
    from . import package_cache
    saved = package_cache.load_parts(sources, nation)
    if saved is not None:
        cache[nation] = saved
        sources._parts_cache_status = 'disk_cache'
        return saved
    grouped = {}
    batch = getattr(sources, 'batch', None)
    scope = batch() if batch is not None else _nullcontext()
    with scope:
        for vehicle in _catalog_names(sources, nation):
            try:
                parts = lister(sources, nation, vehicle)
            except Exception:
                continue
            for part in parts:
                grouped.setdefault(part['role'], []).append(part)
    for items in grouped.values():
        items.sort(key=lambda p: (str(p.get('vehicle', '')).casefold(),
                                  str(p.get('label', '')).casefold()))
    cache[nation] = grouped
    sources._parts_cache_status = 'unpacked_now'
    sources._parts_cache_path = str(package_cache.store_parts(sources, nation, grouped) or '')
    return grouped


def list_vehicle_parts(sources, nation, vehicle):
    """List only each component's direct models/undamaged entries, never wrecks.

    Names intentionally use internal catalog/component identifiers, since client
    userString values commonly contain unresolved #localization references.
    Shared component guns are looked up lazily; unresolved references are omitted.
    """
    prefix = _vehicle_identity(nation, vehicle)
    vehicle_path = prefix + vehicle + '.xml'
    root = sources.xml(vehicle_path)
    result = []
    seen = set()
    shared_guns = None
    shared_loaded = False

    def add(element, role, origin, component=None):
        if element is None:
            return False
        found = False
        for entry in element.findall('models/undamaged'):
            if not (entry.text or '').strip():
                continue
            model = _resource_path(entry.text)
            if not model.lower().endswith('.model'):
                continue
            found = True
            key = (role, component or element.tag, model)
            if key in seen:
                continue
            seen.add(key)
            result.append({'nation': nation, 'vehicle': vehicle, 'role': role,
                           'label': component or element.tag, 'model': model,
                           'origin': origin})
        return found

    chassis = root.find('chassis')
    if chassis is not None:
        for component in chassis:
            add(component, 'chassis', vehicle_path)
    add(root.find('hull'), 'hull', vehicle_path, 'Hull')
    turrets = root.find('turrets0')
    if turrets is not None:
        for turret in turrets:
            add(turret, 'turret', vehicle_path)
            guns = turret.find('guns')
            if guns is None:
                continue
            for gun in guns:
                if add(gun, 'gun', vehicle_path):
                    continue
                if not shared_loaded:
                    shared_loaded = True
                    shared_guns = _shared_guns(sources, nation)
                if shared_guns is not None:
                    match = next((item for item in shared_guns if item.tag == gun.tag), None)
                    add(match, 'gun', prefix + 'components/guns.xml', gun.tag)
    # Some definitions place their guns directly under the vehicle root.
    guns = root.find('guns')
    if guns is not None:
        for gun in guns:
            if add(gun, 'gun', vehicle_path):
                continue
            if not shared_loaded:
                shared_loaded = True
                shared_guns = _shared_guns(sources, nation)
            if shared_guns is not None:
                match = next((item for item in shared_guns if item.tag == gun.tag), None)
                add(match, 'gun', prefix + 'components/guns.xml', gun.tag)
    return result


def _read_reference(sources, reference, near, suffix=''):
    reference = _resource_path(reference)
    if suffix and not reference.lower().endswith(suffix):
        if suffix == '.visual_processed' and reference.lower().endswith('.visual'):
            reference = reference[:-len('.visual')]
        reference += suffix
    choices = [reference, str(PurePosixPath(near).parent / reference)]
    for candidate in dict.fromkeys(choices):
        candidate = _resource_path(candidate)
        try:
            raw, _origin = sources.read(candidate)
        except FileNotFoundError:
            continue
        return candidate, raw
    raise FileNotFoundError('Missing associated resource: ' + reference)


def _cache_parent(sources, output_root):
    parent = Path(output_root).expanduser().resolve()
    client_root = getattr(sources, 'root', None)
    if client_root is not None:
        client_root = Path(client_root).resolve()
        if parent == client_root or parent.is_relative_to(client_root):
            raise ValueError('Cache directory must be outside the client directory.')
    if parent.exists() and not parent.is_dir():
        raise ValueError('Cache root path should be a directory.')
    return parent


def extract_static_part(sources, model, output_root):
    """Copy a model, its processed visual/primitives and textures to a NEW cache.

    Resource hierarchy is retained below ``part_*/res``. Packed XML is decoded
    through the existing parser into cache-only XML; source bytes stay read-only.
    The returned Path is the cached .model accepted by import_static_model.
    Extraction is not a declaration of static compatibility: the native parser
    validates vertex layouts and skinning during import_part.
    """
    model = _resource_path(model)
    if not model.lower().endswith('.model'):
        raise ValueError('Part source should be a .model resource.')
    parent = _cache_parent(sources, output_root)
    from . import package_cache
    reused = package_cache.can_reuse_extraction(sources, parent, model)
    if reused is not None and (reused / 'res' / model).is_file():
        sources._extraction_cache_status = 'disk_cache'
        return reused / 'res' / model
    sources._extraction_cache_status = 'unpacked_now'
    raw, _origin = sources.read(model)
    model_xml = parse_xml(raw)
    reference = model_xml.find('nodefullVisual')
    if reference is None or not (reference.text or '').strip():
        if reference is not None:
            reference.text = ''
        reference = model_xml.find('nodelessVisual')
    if reference is None or not (reference.text or '').strip():
        raise ValueError('model has no visual reference.')
    visual_path, visual_raw = _read_reference(sources, reference.text, model, '.visual_processed')
    visual_xml = parse_xml(visual_raw)
    primitives_path = str(PurePosixPath(visual_path).with_suffix('.primitives_processed'))
    primitives_raw, _origin = sources.read(primitives_path)
    files = {primitives_path: primitives_raw}
    # Canonical references make both root-relative and model-relative resources
    # resolvable by the unmodified native reader using the preserved res root.
    reference.text = visual_path
    for texture in visual_xml.iter('Texture'):
        if not (texture.text or '').strip():
            continue
        texture_path, texture_raw = _read_reference(sources, texture.text, visual_path)
        previous = files.get(texture_path)
        if previous is not None and previous != texture_raw:
            raise ValueError('Associated resource content conflict: ' + texture_path)
        files[texture_path] = texture_raw
        texture.text = texture_path
    xml_files = {model: ET.tostring(model_xml, encoding='utf-8', xml_declaration=True),
                 visual_path: ET.tostring(visual_xml, encoding='utf-8', xml_declaration=True)}
    if set(files).intersection(xml_files):
        raise ValueError('Model and associated resource path conflict.')
    files.update(xml_files)
    # A stable, model-keyed directory lets the next launch skip unpacking entirely;
    # the marker records which package set produced it.
    parent.mkdir(parents=True, exist_ok=True)
    cache = package_cache.extraction_marker(parent, model)
    if cache.exists():
        # Leftover from an older package set or a half-written extract.
        shutil.rmtree(cache, ignore_errors=True)
    cache.mkdir(parents=True)
    try:
        resources = cache / 'res'
        for relative, content in files.items():
            dest = resources / _resource_path(relative)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open('xb') as stream:
                stream.write(content)
        package_cache.mark_extraction(sources, parent, model)
    except Exception:
        shutil.rmtree(cache, ignore_errors=True)
        raise
    return resources / model


def import_part(scene, sources, part, cache_root):
    """Validate/import into a temporary Scene, then merge the complete result.

    Errors leave the caller's scene untouched. The independent local cache stays
    available for material texture paths and for inspecting failed imports.
    """
    role = part['role']
    if role not in ROLES:
        raise ValueError('Part role invalid.')
    nation, vehicle = part['nation'], part['vehicle']
    _vehicle_identity(nation, vehicle)
    model = _resource_path(part['model'])
    batch = getattr(sources, 'batch', None)
    scope = batch() if batch is not None else _nullcontext()
    with scope:
        path = extract_static_part(sources, model, cache_root)
    # extract_static_part always preserves <fresh cache>/res/<model>.
    resource_root = path.parents[len(PurePosixPath(model).parts) - 1]
    pending = Scene()
    nodes = import_static_model(pending, path, resource_root=resource_root)
    source_part = dict(part, nation=nation, vehicle=vehicle, role=role, model=model)
    label = str(part.get('label') or PurePosixPath(model).stem)
    for index, node in enumerate(nodes, 1):
        node.role = role
        node.name = f'{nation} / {vehicle} / {label} [{index}]'
        node.settings.update(source_nation=nation, source_vehicle=vehicle,
                             source_role=role, source_resource_model=model,
                             source_part=source_part.copy(), preserve_native_normals=True)
    for source, target in ((pending.nodes, scene.nodes), (pending.meshes, scene.meshes),
                           (pending.materials, scene.materials)):
        if set(source).intersection(target):
            raise ValueError('Imported object identifier conflicts with the current project.')
    scene.materials.update(pending.materials)
    scene.meshes.update(pending.meshes)
    scene.nodes.update(pending.nodes)
    return nodes


def _catalog_names(sources, nation):
    catalog = sources.catalog(nation)
    if isinstance(catalog, str):
        catalog = json.loads(catalog)
    names = []
    for item in catalog:
        name = item.get('name') if isinstance(item, dict) else item
        if isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_\-]+', name):
            names.append(name)
    return sorted(set(names), key=str.casefold)


# The headless read/import API does not require Qt to be installed.
try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout,
                                   QWidget, QComboBox, QCompleter, QTreeWidget,
                                   QTreeWidgetItem, QLabel, QPushButton, QCheckBox,
                                   QLineEdit, QFileDialog)
except ImportError:
    QDialog = None


if QDialog is not None:
    class ComponentLibraryDialog(QDialog):
        """Read-only source picker with a cross-vehicle assembly basket.

        Acceptance returns descriptions only. The caller imports using the final
        ``sources`` attribute, which can change through the client directory picker.
        """
        def __init__(self, parent, sources, initial_nation='uk', initial_vehicle=None,
                     single_vehicle=False):
            super().__init__(parent)
            self.sources = sources
            self.single_vehicle = bool(single_vehicle)
            self.selected_parts = []
            self.staged_parts = []
            self._parts = []
            self.setWindowTitle('Modify existing tank · read-only source' if single_vehicle else 'Existing tank parts library · free assembly')
            self.resize(1250, 620)
            layout = QVBoxLayout(self)
            source_row = QHBoxLayout()
            source_row.addWidget(QLabel(tr('GAME_DIRECTORY')))
            self.client_root = QLineEdit(str(getattr(sources, 'root', '')))
            self.client_root.setReadOnly(True)
            self.choose_root_button = QPushButton(tr('SELECT_GAME_DIRECTORY'))
            source_row.addWidget(self.client_root, 1)
            source_row.addWidget(self.choose_root_button)
            layout.addLayout(source_row)
            message = STATIC_LIMITATION
            if single_vehicle:
                message += '\nTick the parts this vehicle needs and save as an independent project; the client original vehicle stays read-only.'
            else:
                message += '\nTick turret, gun barrel, tracks / chassis or hull, add to the assembly and keep switching nations and vehicles; enter 3D when the assembly is complete.'
            note = QLabel(message)
            note.setWordWrap(True)
            layout.addWidget(note)
            self.native_source=QCheckBox(tr('KEEP_ORIGINAL_VEHICLE_RESOURCES_SAME_VEHICLE_CHASSIS_HULL_TU_2'))
            self.native_source.setObjectName('native_source_combination');self.native_source.setChecked(True);layout.addWidget(self.native_source)
            columns = QHBoxLayout()
            layout.addLayout(columns, 1)
            sidebar = QWidget()
            form = QFormLayout(sidebar)
            self.nation_combo = QComboBox()
            for nation in NATIONS:
                self.nation_combo.addItem(NATION_LABELS[nation], nation)
            self.nation_combo.setCurrentIndex(self.nation_combo.findData(initial_nation if initial_nation in NATIONS else 'uk'))
            self.vehicle_combo = QComboBox()
            self.vehicle_combo.setEditable(True)
            self.vehicle_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            self.vehicle_combo.setMinimumWidth(210)
            form.addRow('Nation', self.nation_combo)
            form.addRow('Vehicle search (internal name)', self.vehicle_combo)
            self.select_all = QCheckBox(tr('SELECT_ALL_CURRENT_VEHICLE_PARTS'))
            form.addRow(self.select_all)
            self.add_button = QPushButton(tr('ADD_TO_ASSEMBLY_2'))
            self.add_button.setEnabled(False)
            self.add_button.setVisible(not single_vehicle)
            form.addRow(self.add_button)
            columns.addWidget(sidebar)
            self.tree = QTreeWidget()
            self.tree.setHeaderLabels(['Part / source name', 'Model resource'])
            self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
            self.tree.setColumnWidth(0, 220)
            columns.addWidget(self.tree, 1)
            basket_panel = QWidget()
            basket_layout = QVBoxLayout(basket_panel)
            basket_layout.addWidget(QLabel(tr('CROSS_VEHICLE_ASSEMBLY_TO_ENTER_3D_2')))
            self.basket_tree = QTreeWidget()
            self.basket_tree.setHeaderLabels(['Part', 'Nation / vehicle / source name'])
            self.basket_tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
            self.remove_button = QPushButton(tr('REMOVE_SELECTED'))
            self.remove_button.setEnabled(False)
            basket_layout.addWidget(self.basket_tree, 1)
            basket_layout.addWidget(self.remove_button)
            basket_panel.setVisible(not single_vehicle)
            columns.addWidget(basket_panel, 1)
            self.error_label = QLabel()
            self.error_label.setWordWrap(True)
            layout.addWidget(self.error_label)
            buttons = QHBoxLayout()
            buttons.addStretch()
            self.import_button = QPushButton(tr('USE_ASSEMBLY_AND_ENTER_3D_2'))
            self.import_button.setEnabled(False)
            self.cancel_button = QPushButton(tr('CANCEL'))
            buttons.addWidget(self.import_button)
            buttons.addWidget(self.cancel_button)
            layout.addLayout(buttons)
            self.choose_root_button.clicked.connect(self.choose_client_root)
            self.nation_combo.currentIndexChanged.connect(lambda _index: self._load_catalog())
            self.vehicle_combo.currentIndexChanged.connect(lambda _index: self._load_parts())
            self.vehicle_combo.lineEdit().editingFinished.connect(self._resolve_vehicle)
            self.select_all.toggled.connect(self._check_all)
            self.tree.itemChanged.connect(self._update_selection)
            self.add_button.clicked.connect(self.stage_checked_parts)
            self.remove_button.clicked.connect(self.remove_staged_parts)
            self.basket_tree.itemSelectionChanged.connect(
                lambda: self.remove_button.setEnabled(bool(self.basket_tree.selectedItems())))
            self.import_button.clicked.connect(self.accept)
            self.cancel_button.clicked.connect(self.reject)
            self._load_catalog(initial_vehicle)

        def _nation(self):
            return self.nation_combo.currentData()

        def choose_client_root(self):
            root = QFileDialog.getExistingDirectory(self, tr('SELECT_WORLD_OF_TANKS_GAME_DIRECTORY'), self.client_root.text())
            if root:
                self.set_client_root(root)

        def set_client_root(self, root):
            """Preflight the new source before replacing any old UI or basket."""
            try:
                candidate = ClientSources(root, getattr(self.sources, 'version', '2.3.1.2'))
                names = _catalog_names(candidate, self._nation())
                vehicle = self.vehicle_combo.currentText().strip()
                selected = vehicle if vehicle in names else (names[0] if names else None)
                if selected:
                    list_vehicle_parts(candidate, self._nation(), selected)
            except Exception as error:
                self.error_label.setText('Failed to switch game directory: ' + str(error))
                return False
            old_root = getattr(self.sources, 'root', None)
            changed = old_root is None or Path(old_root).resolve() != Path(candidate.root).resolve()
            self.sources = candidate
            self.client_root.setText(str(candidate.root))
            self.selected_parts = []
            if changed:
                self.staged_parts = []
                self._refresh_basket()
            self._set_catalog(names, selected)
            return True

        def _error(self, error):
            self.selected_parts = []
            self._parts = []
            self.tree.clear()
            self._update_selection()
            self.error_label.setText('Failed to read source: ' + str(error))

        def _set_catalog(self, names, initial_vehicle=None):
            self.vehicle_combo.blockSignals(True)
            try:
                self.vehicle_combo.clear()
                self.vehicle_combo.addItems(names)
                completer = QCompleter(names, self.vehicle_combo)
                completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
                completer.setFilterMode(Qt.MatchFlag.MatchContains)
                self.vehicle_combo.setCompleter(completer)
                if initial_vehicle in names:
                    self.vehicle_combo.setCurrentIndex(names.index(initial_vehicle))
            finally:
                self.vehicle_combo.blockSignals(False)
            self._load_parts()

        def _load_catalog(self, initial_vehicle=None):
            try:
                names = _catalog_names(self.sources, self._nation())
            except Exception as error:
                self.vehicle_combo.blockSignals(True)
                self.vehicle_combo.clear()
                self.vehicle_combo.blockSignals(False)
                self._error(error)
                return
            self._set_catalog(names, initial_vehicle)

        def _resolve_vehicle(self):
            text = self.vehicle_combo.currentText().strip()
            index = self.vehicle_combo.findText(text, Qt.MatchFlag.MatchFixedString)
            if index >= 0:
                self.vehicle_combo.setCurrentIndex(index)
                if not self._parts or self._parts[0]['vehicle'] != text:
                    self._load_parts()
                return True
            self._error(ValueError('Please select an internal name from the vehicle search results.'))
            return False

        def _load_parts(self):
            self.selected_parts = []
            self._parts = []
            self.tree.clear()
            self.error_label.clear()
            vehicle = self.vehicle_combo.currentText().strip()
            if not vehicle:
                self._update_selection()
                self.error_label.setText(tr('THIS_NATION_HAS_NO_READABLE_VEHICLE_ENTRIES_2'))
                return
            try:
                self._parts = list_vehicle_parts(self.sources, self._nation(), vehicle)
                for part in self._parts:
                    item = QTreeWidgetItem([ROLE_LABELS[part['role']] + ' / ' + part['label'], part['model']])
                    item.setData(0, Qt.ItemDataRole.UserRole, part)
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(0, Qt.CheckState.Checked if self.single_vehicle else Qt.CheckState.Unchecked)
                    item.setToolTip(0, part['nation'] + ' / ' + part['vehicle'] + '\n' + part['origin'])
                    self.tree.addTopLevelItem(item)
                if not self._parts:
                    self.error_label.setText(tr('NO_COMPLETE_MODELS_MODELS_UNDAMAGED_TO_LIST_UNPARSED_SHARED'))
                self._update_selection()
            except Exception as error:
                self._error(error)

        def _checked_parts(self):
            if self._parts and (self.vehicle_combo.currentText().strip() != self._parts[0]['vehicle']
                                or self._nation() != self._parts[0]['nation']):
                return []
            return [dict(self.tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole))
                    for i in range(self.tree.topLevelItemCount())
                    if self.tree.topLevelItem(i).checkState(0) == Qt.CheckState.Checked]

        @staticmethod
        def _dedupe(parts):
            seen = set()
            result = []
            for part in parts:
                key = tuple(part[field] for field in ('nation', 'vehicle', 'role', 'model', 'label'))
                if key not in seen:
                    seen.add(key)
                    result.append(dict(part))
            return result

        def stage_checked_parts(self):
            parts = self._checked_parts()
            if not parts:
                self.error_label.setText(tr('PLEASE_TICK_THE_CURRENT_VEHICLE_PARTS_FIRST_2'))
                return
            self.staged_parts = self._dedupe(self.staged_parts + parts)
            self._refresh_basket()
            self._check_all(False)
            self.error_label.clear()

        def _refresh_basket(self):
            self.basket_tree.clear()
            for index, part in enumerate(self.staged_parts):
                label = NATION_LABELS.get(part['nation'], part['nation']) + ' / ' + part['vehicle'] + ' / ' + part['label']
                item = QTreeWidgetItem([ROLE_LABELS[part['role']], label])
                item.setData(0, Qt.ItemDataRole.UserRole, index)
                item.setToolTip(0, part['model'])
                self.basket_tree.addTopLevelItem(item)
            self.remove_button.setEnabled(False)
            self._update_selection()

        def remove_staged_parts(self):
            removed = {item.data(0, Qt.ItemDataRole.UserRole) for item in self.basket_tree.selectedItems()}
            self.staged_parts = [part for index, part in enumerate(self.staged_parts) if index not in removed]
            self._refresh_basket()

        def _check_all(self, checked):
            state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            for index in range(self.tree.topLevelItemCount()):
                self.tree.topLevelItem(index).setCheckState(0, state)
            self._update_selection()

        def _update_selection(self, *_args):
            count = len(self._checked_parts())
            self.import_button.setEnabled(bool(count or self.staged_parts))
            self.add_button.setEnabled(count > 0)
            self.select_all.blockSignals(True)
            self.select_all.setChecked(count > 0 and count == self.tree.topLevelItemCount())
            self.select_all.blockSignals(False)

        def accept(self):
            if self._parts and (self.vehicle_combo.currentText().strip() != self._parts[0]['vehicle']
                                or self._nation() != self._parts[0]['nation']):
                self._resolve_vehicle()
                return
            parts = self._dedupe(self.staged_parts + self._checked_parts())
            if not parts:
                self.error_label.setText(tr('PLEASE_TICK_AT_LEAST_ONE_PART_OR_ADD_TO_THE_ASSEMBLY_2'))
                return
            self.selected_parts = parts
            super().accept()

        def reject(self):
            self.selected_parts = []
            super().reject()
else:
    class ComponentLibraryDialog:
        def __init__(self, parent, sources, initial_nation='uk', initial_vehicle=None,
                     single_vehicle=False):
            raise ImportError('The parts library UI requires an existing PySide6 environment; read-only resources and the static import API can be used independently.')
