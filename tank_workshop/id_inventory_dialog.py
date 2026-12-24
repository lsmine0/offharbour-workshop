"""Read-only installed ID inventory and independent package-path GUI."""
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
import json
from pathlib import Path
import zipfile

from PySide6.QtCore import Qt
from .i18n import tr
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout)


def scan_installed_ids(sources, nations=None):
    """Import lazily so an injected report does not require the scanner."""
    from .id_inventory import scan_installed_ids as scan
    return scan(sources, nations)


def _get(value, key, default=None):
    getter = getattr(value, 'get', None)
    return getter(key, default) if callable(getter) else getattr(value, key, default)


def _json_value(value):
    if is_dataclass(value) and not isinstance(value, type):
        return _json_value(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        return [_json_value(item) for item in sorted(value, key=str)]
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, '__dict__'):
        return _json_value(vars(value))
    return str(value)


def _text(value):
    if value is None:
        return ''
    if isinstance(value, (list, tuple, set, frozenset)):
        return '; '.join(_text(item) for item in value)
    if isinstance(value, Mapping) or is_dataclass(value):
        return json.dumps(_json_value(value), ensure_ascii=False, sort_keys=True)
    return str(value)


def scan_package_paths(sources):
    """Read ZIP names only. Resource collisions across packages are not ID conflicts.

    Compare names case-insensitively for Windows; ignore directories, meta.xml
    and non-res/ members. Broken archives are errors, not clean scan results.
    """
    members, errors, seen_packages = {}, [], set()
    scanned = 0
    for raw_path in _get(sources, 'mods', ()) or ():
        path = Path(raw_path)
        origin = str(path)
        identity = str(path.resolve()).casefold()
        if identity in seen_packages:
            continue
        seen_packages.add(identity)
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
            scanned += 1
            for name in names:
                name = name.replace('\\', '/').lstrip('./')
                if name.endswith('/') or name.casefold() == 'meta.xml':
                    continue
                if not name.casefold().startswith('res/'):
                    continue
                entry = members.setdefault(name.casefold(), {'path': name, 'origins': []})
                if origin not in entry['origins']:
                    entry['origins'].append(origin)
        except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
            errors.append({'origin': origin, 'error': str(exc)})
    conflicts = [dict(type='package_path', severity='error', **entry)
                 for _, entry in sorted(members.items()) if len(entry['origins']) > 1]
    return {'conflicts': conflicts, 'errors': errors,
            'counts': {'packages': scanned, 'members': len(members), 'conflicts': len(conflicts)}}


class IDInventoryDialog(QDialog):
    """Synchronous GUI-thread scanner with an optional deterministic report."""

    def __init__(self, parent, sources, nation=None, report=None):
        super().__init__(parent)
        self.sources, self.nation = sources, nation
        self.report = self.package_report = None
        self.setObjectName('id_inventory_dialog')
        self.setWindowTitle(tr('INSTALLED_ID_INVENTORY'))
        self.setModal(True)
        self.resize(1100, 700)
        layout = QVBoxLayout(self)
        self.counts_label = QLabel(self)
        self.counts_label.setObjectName('inventory_counts')
        self.counts_label.setWordWrap(True)
        layout.addWidget(self.counts_label)
        explanation = QLabel(
            tr('ID_PRESERVES_LOW_LEVEL_SHADOW_ALL_OCCUPANCY_RECORDS_COVERED_2'), self)
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        self.filter_edit = QLineEdit(self)
        self.filter_edit.setObjectName('inventory_filter')
        self.filter_edit.setPlaceholderText(tr('FILTER_NATION_KIND_ID_NAME_ORIGIN_SPACE_SEPARATED_2'))
        self.filter_edit.textChanged.connect(self.apply_filter)
        layout.addWidget(self.filter_edit)
        self.tabs = QTabWidget(self)
        layout.addWidget(self.tabs)
        self.records_tree = self._tree('inventory_records',
            ['nation', 'kind', 'id', 'name', 'origin', 'shadow / details'], 'ID records')
        self.conflicts_tree = self._tree('inventory_conflicts',
            ['type', 'severity', 'nation', 'kind', 'names / id', 'Source / details'], 'ID conflicts')
        self.paths_tree = self._tree('inventory_package_paths',
            ['res/ members', 'Package source', 'severity'], 'Package path conflicts')
        self.errors_tree = self._tree('inventory_errors', ['Check', 'Error / details'], 'Scan errors')
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.rescan_button = self._button(buttons, 'Rescan', 'inventory_rescan', self.rescan)
        self.copy_button = self._button(buttons, 'Copy JSON', 'inventory_copy', self.copy_json)
        self.save_button = self._button(buttons, 'Save JSON', 'inventory_save', self.save_json)
        buttons.addStretch()
        self._button(buttons, 'Close', 'inventory_close', self.accept)
        self._scan(report)

    def _tree(self, name, headers, title):
        tree = QTreeWidget(self)
        tree.setObjectName(name)
        tree.setHeaderLabels(headers)
        tree.setRootIsDecorated(False)
        tree.setAlternatingRowColors(True)
        tree.setSortingEnabled(True)
        self.tabs.addTab(tree, title)
        return tree

    def _button(self, layout, label, name, callback):
        button = QPushButton(label, self)
        button.setObjectName(name)
        button.setAutoDefault(False)
        button.clicked.connect(callback)
        layout.addWidget(button)
        return button

    def rescan(self):
        self._scan()

    def _scan(self, supplied_report=None):
        self.rescan_button.setEnabled(False)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            try:
                report = supplied_report if supplied_report is not None else scan_installed_ids(
                    self.sources, [self.nation] if self.nation else None)
            except Exception as exc:
                report = {'records': [], 'occupied': {}, 'conflicts': [],
                          'counts': {}, 'errors': [str(exc)]}
            self.report = report
            self.package_report = scan_package_paths(self.sources)
            self._render()
        finally:
            QApplication.restoreOverrideCursor()
            self.rescan_button.setEnabled(True)

    def _render(self):
        for tree in (self.records_tree, self.conflicts_tree, self.paths_tree, self.errors_tree):
            tree.clear()
        records = _get(self.report, 'records', ()) or ()
        for record in records:
            origin = _get(record, 'origin', _get(record, 'source', ''))
            cells = [_text(_get(record, key, '')) for key in ('nation', 'kind', 'id', 'name')]
            self._add_row(self.records_tree, cells + [_text(origin), _text(record)])
        for conflict in _get(self.report, 'conflicts', ()) or ():
            cells = [_text(_get(conflict, key, '')) for key in ('type', 'severity', 'nation', 'kind')]
            names = _get(conflict, 'names', _get(conflict, 'name', ''))
            self._add_row(self.conflicts_tree, cells + [
                _text(names) + ' / ' + _text(_get(conflict, 'id', _get(conflict, 'ids', ''))), _text(conflict)])
        for conflict in self.package_report['conflicts']:
            self._add_row(self.paths_tree, [conflict['path'], '\n'.join(conflict['origins']), conflict['severity']])
        for check, errors in (('ID', _get(self.report, 'errors', ()) or ()),
                              ('Package path', self.package_report['errors'])):
            for error in errors:
                self._add_row(self.errors_tree, [check, _text(error)])
        counts = _get(self.report, 'counts', {}) or {}
        def count(*keys):
            for key in keys:
                value = _get(counts, key)
                if value is not None:
                    return _text(value)
            source_types = {'base': 'base', 'packages': 'base', 'wotmods': 'mod',
                            'loose': 'loose', 'extensions': 'extension'}
            source_type = source_types.get(keys[0])
            return str(sum(_get(record, 'source_type') == source_type for record in records))
        self.counts_label.setText(
            'Scan original package: ' + count('packages', 'base', 'base_packages', 'original') +
            '   wotmod: ' + count('wotmods', 'wotmod', 'mods') +
            '   Loose: ' + count('loose', 'loose_files') +
            '   extension: ' + count('extensions', 'extension', 'extension_files') +
            '   ID record count: ' + str(len(records)) + '\ncounts: ' + _text(counts))
        self.status_label.setText(
            f'ID conflicts: {self.conflicts_tree.topLevelItemCount()}；'
            f'Package path conflicts: {self.paths_tree.topLevelItemCount()}；'
            f'Scan errors: {self.errors_tree.topLevelItemCount()}. Synchronous scan complete.')
        self.apply_filter()

    @staticmethod
    def _add_row(tree, cells):
        item = QTreeWidgetItem(cells)
        tree.addTopLevelItem(item)
        for column, value in enumerate(cells):
            item.setToolTip(column, value)

    def apply_filter(self):
        terms = self.filter_edit.text().casefold().split()
        for tree in (self.records_tree, self.conflicts_tree, self.paths_tree, self.errors_tree):
            for index in range(tree.topLevelItemCount()):
                item = tree.topLevelItem(index)
                text = ' '.join(item.text(column) for column in range(tree.columnCount())).casefold()
                item.setHidden(not all(term in text for term in terms))

    def json_text(self):
        payload = {key: _get(self.report, key, {} if key in ('counts', 'occupied') else [])
                   for key in ('records', 'occupied', 'conflicts', 'errors', 'counts')}
        payload['package_paths'] = self.package_report
        return json.dumps(_json_value(payload), ensure_ascii=False, indent=2)

    def copy_json(self):
        QApplication.clipboard().setText(self.json_text())
        self.status_label.setText(tr('COMPLETE_JSON_COPIED_INCLUDES_FILTER_HIDDEN_RECORDS_AND_PACK_2'))

    def save_json(self):
        path, _ = QFileDialog.getSaveFileName(self, tr('SAVE_ID_INVENTORY_JSON'),
                                             'id_inventory.json', 'JSON (*.json)')
        if not path:
            return
        try:
            Path(path).write_text(self.json_text(), encoding='utf-8')
        except OSError as exc:
            self.status_label.setText('Save failed: ' + str(exc))
            return
        self.status_label.setText('JSON saved: ' + path)


def show_id_inventory(parent, sources, nation=None):
    return IDInventoryDialog(parent, sources, nation).exec()
