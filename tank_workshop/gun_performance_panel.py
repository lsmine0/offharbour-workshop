"""Standalone, JSON-backed gun editor; native-format conversion belongs to the backend."""
from copy import deepcopy
from math import isfinite
import re

from PySide6.QtCore import QSignalBlocker, Signal, QThread, Qt, QUrl
from .i18n import tr
from PySide6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QLabel, QScrollArea,
    QSizePolicy, QSpinBox, QTabWidget, QVBoxLayout, QWidget, QPushButton, QHBoxLayout, QCompleter,
)


MODES = ('single', 'clip', 'autoreload')
SHELL_TYPES = ('AP', 'HE', 'APCR', 'HEAT')
SOUND_PROFILES = ('source', 'auto', '150_plus', '128_149', '105_120')
SOUND_PROFILE_LABELS = (
    ('Use selected gun sound and effects', 'source'), ('By caliber', 'auto'), ('150+', '150_plus'),
    ('128-149', '128_149'), ('105-120', '105_120'),
)
DEFAULTS = {
    'version': 1, 'mode': 'single', 'sound_profile': 'source', 'reload_time': 8.0, 'clip_size': 3,
    'max_ammo': 40,
    'burst_interval': 2.0, 'reload_times': [8.0, 8.0, 8.0],
    'shells': [dict(type=kind, damage=240.0, penetration=175.0, penetration_500m=175.0,
                    velocity=800.0, module_damage=100.0, price=255,
                    explosion_radius=3.0) for kind in ('AP', 'HE', 'APCR')],
}
# Bounds are shared by input validation and widgets. Zero price/radius is valid.
BOUNDS = {
    'max_ammo': (1, 100000),
    'reload_time': (0.001, 3600.0), 'burst_interval': (0.001, 3600.0),
    'damage': (0.001, 1000000.0), 'penetration': (0.001, 100000.0),
    'penetration_500m': (0.001, 100000.0),
    'velocity': (0.001, 100000.0), 'module_damage': (0.001, 1000000.0),
    'price': (0, 1000000000), 'explosion_radius': (0, 1000.0),
}


def _number(value, key, bounds, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{key}: requires a number')
    if not bounds[0] <= value <= bounds[1] or not isfinite(value):
        raise ValueError(f'{key}: range {bounds[0]} to {bounds[1]}')
    if integer and int(value) != value:
        raise ValueError(f'{key}: requires an integer')


def _validate(data):
    if not isinstance(data, dict):
        raise ValueError('Gun performance requires a dict')
    if type(data.get('version')) is not int or data['version'] != 1:
        raise ValueError('version: requires version 1')
    if data.get('mode') not in MODES:
        raise ValueError('mode: requires single / clip / autoreload')
    profile = data.get('sound_profile', 'source')
    if profile not in SOUND_PROFILES and not (
            isinstance(profile, str) and re.fullmatch(r'effect:[A-Za-z_][A-Za-z0-9_.-]*', profile)):
        raise ValueError('sound_profile: unknown sound tier')
    for key in ('reload_time', 'burst_interval'):
        _number(data.get(key), key, BOUNDS[key])
    minimum = 1 if data['mode'] == 'single' else 2
    _number(data.get('clip_size'), 'clip_size', (minimum, 100), integer=True)
    _number(data.get('max_ammo', DEFAULTS['max_ammo']), 'max_ammo', BOUNDS['max_ammo'], integer=True)
    times = data.get('reload_times')
    if not isinstance(times, list) or len(times) != data['clip_size']:
        raise ValueError('reload_times: length must equal clip_size')
    for index, value in enumerate(times):
        _number(value, f'reload_times[{index}]', BOUNDS['reload_time'])
    shells = data.get('shells')
    if not isinstance(shells, list) or len(shells) != 3:
        raise ValueError('shells: requires three independent slots')
    for index, shell in enumerate(shells):
        if not isinstance(shell, dict) or shell.get('type') not in SHELL_TYPES:
            raise ValueError(f'shells[{index}].type: requires AP / HE / APCR / HEAT')
        for key in ('damage', 'penetration', 'velocity', 'module_damage', 'price'):
            _number(shell.get(key), f'shells[{index}].{key}', BOUNDS[key], key == 'price')
        if 'penetration_500m' in shell:
            _number(shell['penetration_500m'], f'shells[{index}].penetration_500m', BOUNDS['penetration_500m'])
        if 'explosion_radius' in shell:
            _number(shell['explosion_radius'], f'shells[{index}].explosion_radius', BOUNDS['explosion_radius'])
    validated = deepcopy(data)
    validated.setdefault('sound_profile', 'source')
    validated.setdefault('max_ammo', DEFAULTS['max_ammo'])
    return validated


_ACTIVE_SOUND_WORKERS = set()


class _SoundWorker(QThread):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, operation, sources, key=None):
        super().__init__()
        self.operation, self.sources, self.key = operation, sources, key

    def run(self):
        try:
            from . import gun_sound_catalog as catalog
            if self.operation == 'scan':
                result = catalog.scan_gun_sounds(self.sources)
            elif self.operation == 'preview':
                result = catalog.preview_sound(self.sources, self.key)
            else:
                result = catalog.export_all_previews(self.sources)
            self.succeeded.emit(result)
        except Exception as error:
            self.failed.emit(str(error))


class GunPerformancePanel(QWidget):
    """Three independent shell slots, with retained values across mode switches.

    load_values accepts partial dictionaries and fills absent fields with defaults.
    All supplied fields (including unknown backend metadata) survive round trips.
    validate accepts a complete dictionary, or validates the current state, and
    returns its deep copy. Invalid input raises ValueError before any mutation.
    """
    changed = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._loading = True
        self._state = deepcopy(DEFAULTS)
        self._reload_cache = list(self._state['reload_times'])
        self._sound_sources = None
        self._sound_workers = set()
        self._sound_generation = 0
        self._preview_generation = 0
        self._sound_entries = {}
        self._player = None
        self._audio_output = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll_area = QScrollArea(self)
        self.scroll_area.setObjectName('gun_performance_scroll')
        self.scroll_area.setWidgetResizable(True)
        outer.addWidget(self.scroll_area)
        body = QWidget()
        body.setMinimumWidth(0)
        self.scroll_area.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(QLabel(tr('GUN_PERFORMANCE')))
        self.source_note = QLabel()
        self.source_note.setObjectName('gun_performance_source_note')
        self.source_note.setWordWrap(True)
        layout.addWidget(self.source_note)
        self.sound_group = QGroupBox(tr('GUN_SOUND'))
        sound_form = self._form(self.sound_group)
        self.sound_profile_combo = QComboBox()
        self.sound_profile_combo.setObjectName('gun_sound_profile')
        self.sound_profile_combo.setEditable(True)
        self.sound_profile_combo.setInsertPolicy(QComboBox.NoInsert)
        self.sound_profile_combo.completer().setCaseSensitivity(Qt.CaseInsensitive)
        self.sound_profile_combo.completer().setCompletionMode(QCompleter.PopupCompletion)
        self.sound_profile_combo.completer().setFilterMode(Qt.MatchContains)
        for label, profile in SOUND_PROFILE_LABELS:
            self.sound_profile_combo.addItem(label, profile)
        sound_form.addRow('Sound tier', self.sound_profile_combo)
        sound_buttons = QHBoxLayout()
        for attr, label, callback in (
                ('sound_refresh_button', 'Refresh', self.refresh_sounds),
                ('sound_preview_button', 'Preview', self.preview_selected_sound),
                ('sound_stop_button', 'Stop', self.stop_sound),
                ('sound_convert_button', 'Convert all to MP3', self.convert_all_sounds)):
            button = QPushButton(label)
            button.setObjectName(attr)
            button.clicked.connect(callback)
            setattr(self, attr, button)
            sound_buttons.addWidget(button)
        sound_form.addRow(sound_buttons)
        self.sound_status = QLabel()
        self.sound_status.setObjectName('gun_sound_status')
        self.sound_status.setWordWrap(True)
        sound_form.addRow(self.sound_status)
        layout.addWidget(self.sound_group)
        mode_form = self._form()
        self.modeCombo = QComboBox()
        self.modeCombo.setObjectName('gun_performance_mode')
        for label, mode in zip(('Single', 'Clip', 'Drum (per-round load)'), MODES):
            self.modeCombo.addItem(label, mode)
        mode_form.addRow('Load mode', self.modeCombo)
        layout.addLayout(mode_form)
        ammo_form = self._form()
        self.max_ammo_spin = QSpinBox()
        self.max_ammo_spin.setObjectName('max_ammo')
        self.max_ammo_spin.setRange(*BOUNDS['max_ammo'])
        self.max_ammo_spin.setKeyboardTracking(False)
        ammo_form.addRow('Total ammo capacity (rounds)', self.max_ammo_spin)
        layout.addLayout(ammo_form)
        self.max_ammo_spin.valueChanged.connect(lambda value: self._edit('max_ammo', value))
        self.reload_group = QGroupBox(tr('GUN_LOAD_TIME_2'))
        reload_form = self._form(self.reload_group)
        self.reload_time_spin = self._double('reload_time', 'reload_time', ' seconds')
        reload_form.addRow('Load time', self.reload_time_spin)
        layout.addWidget(self.reload_group)
        self.magazine_group = QGroupBox(tr('CLIP_DRUM_2'))
        magazine_form = self._form(self.magazine_group)
        self.clip_size_spin = QSpinBox()
        self.clip_size_spin.setObjectName('clip_size')
        self.clip_size_spin.setRange(1, 100)
        self.clip_size_spin.setKeyboardTracking(False)
        magazine_form.addRow('Capacity (rounds)', self.clip_size_spin)
        self.burst_interval_spin = self._double('burst_interval', 'burst_interval', ' seconds')
        magazine_form.addRow('Short load / fire interval', self.burst_interval_spin)
        layout.addWidget(self.magazine_group)
        self.autoreload_group = QGroupBox(tr('PER_ROUND_LOAD_TIME_2'))
        self.autoreload_form = self._form(self.autoreload_group)
        order_note = QLabel(tr('IN_NATIVE_LOAD_STAGE_ORDER_THE_FIRST_EMPTY_ROUND_USES_THE_LA_2'))
        order_note.setWordWrap(True)
        self.autoreload_form.addRow(order_note)
        self.reload_time_spins = []
        layout.addWidget(self.autoreload_group)
        self.shell_tabs = QTabWidget()
        self.shell_tabs.setObjectName('gun_performance_shells')
        self.shell_controls = []
        self._radius_labels = []
        for index in range(3):
            tab = QWidget()
            form = self._form(tab)
            controls = {}
            combo = QComboBox()
            combo.setObjectName(f'shell_{index}_type')
            combo.addItems(SHELL_TYPES)
            controls['type'] = combo
            form.addRow('Shell type', combo)
            for key, label, suffix in (
                ('damage', 'Damage', ''), ('penetration', '50m penetration', ' mm'),
                ('penetration_500m', '500m penetration', ' mm'),
                ('velocity', 'Muzzle velocity', ' m/s'), ('module_damage', 'Module damage', ''),
                ('price', 'Price', ''), ('explosion_radius', 'Blast radius', ' m'),
            ):
                if key == 'price':
                    spin = QSpinBox()
                    spin.setObjectName(f'shell_{index}_{key}')
                    spin.setRange(*BOUNDS[key])
                    spin.setKeyboardTracking(False)
                else:
                    spin = self._double(f'shell_{index}_{key}', key, suffix)
                controls[key] = spin
                form.addRow(label, spin)
                spin.valueChanged.connect(lambda value, i=index, k=key: self._shell_edit(i, k, value))
            combo.currentTextChanged.connect(lambda value, i=index: self._shell_edit(i, 'type', value))
            self._radius_labels.append(form.labelForField(controls['explosion_radius']))
            self.shell_controls.append(controls)
            self.shell_tabs.addTab(tab, f'Shell {index + 1}')
        layout.addWidget(self.shell_tabs)
        layout.addStretch(1)
        self.modeCombo.currentIndexChanged.connect(self._mode_edit)
        self.sound_profile_combo.currentIndexChanged.connect(self._sound_edit)
        self.reload_time_spin.valueChanged.connect(lambda value: self._edit('reload_time', value))
        self.burst_interval_spin.valueChanged.connect(lambda value: self._edit('burst_interval', value))
        self.clip_size_spin.valueChanged.connect(self._count_edit)
        self.load_values(DEFAULTS)

    @staticmethod
    def _form(parent=None):
        form = QFormLayout(parent)
        form.setRowWrapPolicy(QFormLayout.WrapAllRows)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        return form

    @staticmethod
    def _double(name, key, suffix):
        spin = QDoubleSpinBox()
        spin.setObjectName(name)
        spin.setDecimals(3)
        spin.setRange(*BOUNDS[key])
        spin.setSingleStep(0.1)
        spin.setSuffix(suffix)
        spin.setKeyboardTracking(False)
        spin.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        spin.setMinimumWidth(0)
        return spin

    def values(self):
        return self.validate()

    def validate(self, values=None):
        return _validate(self._state if values is None else values)

    def set_source_note(self, text):
        self.source_note.setText(str(text))

    def load_values(self, values):
        if not isinstance(values, dict):
            raise ValueError('Gun performance requires a dict')
        merged = deepcopy(DEFAULTS)
        merged.update(deepcopy(values))
        if 'shells' in values:
            if not isinstance(values['shells'], list) or len(values['shells']) != 3:
                raise ValueError('shells: requires three independent slots')
            merged['shells'] = []
            for default, shell in zip(DEFAULTS['shells'], values['shells']):
                if not isinstance(shell, dict):
                    raise ValueError('Shell slot requires a dict')
                merged_shell = dict(deepcopy(default), **deepcopy(shell))
                if 'penetration_500m' not in shell:
                    merged_shell['penetration_500m'] = merged_shell['penetration']
                merged['shells'].append(merged_shell)
        if 'reload_times' not in values:
            count = merged['clip_size']
            _number(count, 'clip_size', (1, 100), integer=True)
            merged['reload_times'] = [8.0] * int(count)
        validated = self.validate(merged)
        self._loading = True
        widgets = [self.modeCombo, self.sound_profile_combo, self.reload_time_spin, self.clip_size_spin,
                   self.max_ammo_spin, self.burst_interval_spin]
        widgets.extend(control for shell in self.shell_controls for control in shell.values())
        blockers = [QSignalBlocker(widget) for widget in widgets]
        try:
            self._state = validated
            self._reload_cache = list(validated['reload_times'])
            self.modeCombo.setCurrentIndex(MODES.index(validated['mode']))
            profile = validated.get('sound_profile', 'source')
            if self.sound_profile_combo.findData(profile) < 0:
                self.sound_profile_combo.addItem(profile[7:] + '(pending scan)', profile)
            self.sound_profile_combo.setCurrentIndex(self.sound_profile_combo.findData(profile))
            self.reload_time_spin.setValue(validated['reload_time'])
            self.clip_size_spin.setMinimum(1 if validated['mode'] == 'single' else 2)
            self.clip_size_spin.setValue(int(validated['clip_size']))
            self.max_ammo_spin.setValue(int(validated['max_ammo']))
            self.burst_interval_spin.setValue(validated['burst_interval'])
            for controls, shell in zip(self.shell_controls, validated['shells']):
                controls['type'].setCurrentText(shell['type'])
                for key, spin in controls.items():
                    if key != 'type':
                        spin.setValue(shell[key])
            self._rebuild_reload_rows()
            self._visibility()
        finally:
            del blockers
            self._loading = False

    def _rebuild_reload_rows(self):
        while self.autoreload_form.rowCount() > 1:
            self.autoreload_form.removeRow(1)
        self.reload_time_spins = []
        for index, value in enumerate(self._state['reload_times']):
            spin = self._double(f'autoreload_time_{index}', 'reload_time', ' seconds')
            spin.setValue(value)
            spin.valueChanged.connect(lambda number, i=index: self._reload_edit(i, number))
            self.autoreload_form.addRow(f'Stage {index + 1} load time', spin)
            self.reload_time_spins.append(spin)

    def _visibility(self):
        mode = self._state['mode']
        self.clip_size_spin.setMinimum(1 if mode == 'single' else 2)
        self.reload_group.setVisible(mode != 'autoreload')
        self.reload_group.setTitle('Gun load time' if mode == 'single' else 'Long load')
        self.magazine_group.setVisible(mode != 'single')
        self.autoreload_group.setVisible(mode == 'autoreload')
        for controls, label, shell in zip(self.shell_controls, self._radius_labels, self._state['shells']):
            visible = shell['type'] == 'HE'
            controls['explosion_radius'].setVisible(visible)
            label.setVisible(visible)

    def _emit(self):
        self.changed.emit(self.values())

    def _edit(self, key, value):
        if self._loading or self._state[key] == value:
            return
        self._state[key] = value
        self._emit()

    def _sound_edit(self, index):
        if self._loading:
            return
        profile = self.sound_profile_combo.itemData(index)
        if not isinstance(profile, str) or self.sound_profile_combo.currentText() != self.sound_profile_combo.itemText(index):
            return
        if self._state.get('sound_profile', 'source') == profile:
            return
        self.stop_sound()
        self._state['sound_profile'] = profile
        self._emit()

    def set_sound_sources(self, sources):
        """Scan once per source object; refresh remains explicitly available."""
        if sources is self._sound_sources:
            return
        self.stop_sound()
        self._sound_sources = sources
        self._sound_generation += 1
        self._sound_entries = {}
        self._populate_sounds([])
        if sources is not None:
            self.refresh_sounds()

    def _run_sound_task(self, operation, callback, key=None, finished=None):
        if self._sound_sources is None:
            self.sound_status.setText(tr('CLIENT_SOUND_SOURCE_NOT_SET_YET_2'))
            return
        generation = self._sound_generation
        worker = _SoundWorker(operation, self._sound_sources, key)
        self._sound_workers.add(worker)
        _ACTIVE_SOUND_WORKERS.add(worker)

        def alive():
            from shiboken6 import isValid
            return isValid(self) and generation == self._sound_generation

        def success(result):
            if alive():
                callback(result)

        def failure(message):
            if alive():
                self.sound_status.setText('Sound processing failed: ' + message)

        worker.succeeded.connect(success)
        worker.failed.connect(failure)
        worker.finished.connect(lambda: self._sound_workers.discard(worker))
        worker.finished.connect(lambda: _ACTIVE_SOUND_WORKERS.discard(worker))
        worker.finished.connect(worker.deleteLater)
        if finished is not None:
            worker.finished.connect(finished)
        worker.start()
        return worker

    def refresh_sounds(self):
        self._sound_generation += 1
        self.sound_status.setText(tr('SCANNING_GUN_SOUND_DIRECTORY'))
        self._run_sound_task('scan', self._populate_sounds)

    def _populate_sounds(self, entries):
        selected = self._state.get('sound_profile', 'source')
        blocker = QSignalBlocker(self.sound_profile_combo)
        self.sound_profile_combo.clear()
        for label, profile in SOUND_PROFILE_LABELS:
            self.sound_profile_combo.addItem(label, profile)
        self._sound_entries = {}
        for entry in entries:
            key = entry.get('key', '')
            if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*', key):
                continue
            if key in self._sound_entries:
                continue
            self._sound_entries[key] = entry
            label = entry.get('label') or key
            self.sound_profile_combo.addItem(f'{label} [{key}]', 'effect:' + key)
        if self.sound_profile_combo.findData(selected) < 0:
            self.sound_profile_combo.addItem(selected[7:] + '(pending scan / not found in current directory)', selected)
        self.sound_profile_combo.setCurrentIndex(self.sound_profile_combo.findData(selected))
        del blocker
        self.sound_status.setText('Gun sound directory: %d items' % len(self._sound_entries))

    def _selected_sound_key(self):
        profile = self._state.get('sound_profile', 'source')
        if profile.startswith('effect:'):
            return profile[7:]
        return {'150_plus': 'shot_huge', '128_149': 'shot_large', '105_120': 'shot_main'}.get(profile)

    def preview_selected_sound(self):
        key = self._selected_sound_key()
        if key is None:
            self.sound_status.setText(tr('PLEASE_SELECT_A_GUN_SOUND_OR_FIXED_CALIBER_TIER_IN_THE_DIREC_2'))
            return
        self.stop_sound()
        preview_generation = self._preview_generation
        self.sound_status.setText(tr('PREPARING_PREVIEW_MP3_2'))

        def ready(path):
            if preview_generation != self._preview_generation:
                return
            try:
                if self._player is None:
                    from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
                    self._audio_output = QAudioOutput(self)
                    self._player = QMediaPlayer(self)
                    self._player.setAudioOutput(self._audio_output)
                    self._player.errorOccurred.connect(
                        lambda _code, message: self.sound_status.setText('Playback failed: ' + message))
                self._player.setSource(QUrl.fromLocalFile(str(path)))
                self._player.play()
                self.sound_status.setText('Previewing: ' + key)
            except Exception as error:
                self.sound_status.setText('Playback failed: ' + str(error))

        self._run_sound_task('preview', ready, key)

    def stop_sound(self):
        self._preview_generation += 1
        if self._player is not None:
            self._player.stop()

    def convert_all_sounds(self):
        if getattr(self, '_sound_batch_running', False):
            return
        self._sound_batch_running = True
        self.sound_convert_button.setEnabled(False)
        self.sound_status.setText(tr('CONVERTING_ALL_GUN_SOUND_MP3S_IN_THE_BACKGROUND_2'))

        def completed(report):
            failures=report.get('errors') or []
            self.sound_status.setText('Batch conversion: %s effects, %s events, %s MP3s; %s failures.\n%s' % (
                report.get('effect_count',0),report.get('event_count',0),len(report.get('files',[])),len(failures),report.get('output_dir','')))
            if failures:self.sound_status.setToolTip(str(failures))

        # Cleanup is independent of source-generation changes and conversion errors.
        worker = self._run_sound_task('export', completed, finished=self._batch_finished)
        if worker is None:
            self._batch_finished()

    def _batch_finished(self):
        self._sound_batch_running = False
        self.sound_convert_button.setEnabled(True)

    def closeEvent(self, event):
        self.stop_sound()
        super().closeEvent(event)

    def _mode_edit(self, index):
        if self._loading:
            return
        self._state['mode'] = self.modeCombo.itemData(index)
        if self._state['mode'] != 'single' and self._state['clip_size'] < 2:
            self._reload_cache.extend([8.0] * max(0, 2 - len(self._reload_cache)))
            self._state['clip_size'] = 2
            self._state['reload_times'] = self._reload_cache[:2]
            blocker = QSignalBlocker(self.clip_size_spin)
            self.clip_size_spin.setValue(2)
            del blocker
            self._rebuild_reload_rows()
        self._visibility()
        self._emit()

    def _shell_edit(self, index, key, value):
        if self._loading or self._state['shells'][index][key] == value:
            return
        self._state['shells'][index][key] = value
        if key == 'type':
            self._visibility()
        self._emit()

    def _reload_edit(self, index, value):
        if self._loading or self._state['reload_times'][index] == value:
            return
        self._state['reload_times'][index] = value
        self._reload_cache[index] = value
        self._emit()

    def _count_edit(self, count):
        if self._loading:
            return
        current = self._state['reload_times']
        self._reload_cache[:len(current)] = current
        self._reload_cache.extend([8.0] * max(0, count - len(self._reload_cache)))
        self._state['clip_size'] = count
        self._state['reload_times'] = self._reload_cache[:count]
        self._rebuild_reload_rows()
        self._emit()
