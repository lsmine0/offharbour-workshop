"""New vehicle settings, reusable validation, and standalone Qt input widgets.

Level 11 is deliberately accepted for authoring. Older clients do not guarantee
support for level 11; export adapters must check their selected client separately.
"""
import hashlib
import re
from collections.abc import Mapping

from .i18n import tr
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
    QSpinBox, QVBoxLayout,
)

NATION_OPTIONS = (
    ('ussr', 'USSR'), ('germany', 'GERMANY'), ('usa', 'USA'), ('china', 'CHINA'),
    ('france', 'FRANCE'), ('uk', 'UK'), ('japan', 'JAPAN'), ('czech', 'CZECH'),
    ('sweden', 'SWEDEN'), ('poland', 'POLAND'), ('italy', 'ITALY'),
)
CLASS_OPTIONS = (
    ('lightTank', 'LIGHT_TANK'), ('mediumTank', 'MEDIUM_TANK'),
    ('heavyTank', 'HEAVY_TANK'), ('AT-SPG', 'TANK_DESTROYER'), ('SPG', 'SELF_PROPELLED_GUN'),
)
NATIONS = tuple(code for code, _ in NATION_OPTIONS)
CLASSES = tuple(code for code, _ in CLASS_OPTIONS)
INTERNAL_NAME_PATTERN = r'[A-Za-z][A-Za-z0-9_]{0,63}'
LEVEL_COMPATIBILITY_NOTE = 'SUPPORTS_BUILDING_TIER_1_11_VEHICLES_OLDER_CLIENTS_DO_NOT_GU'
FIELD_LABELS = {
    'display_name': 'TANK_NAME', 'name': 'INTERNAL_RESOURCE_NAME_ASCII', 'nation': 'NATION',
    'class': 'CLASS', 'level': 'TIER', 'price': 'PRICE', 'health': 'HIT_POINTS',
}


def resource_name_from_display(display_name):
    """Create a stable WoT resource identifier from the user's tank name."""
    display = str(display_name).strip()
    slug = re.sub(r'[^A-Za-z0-9_]', '', display, flags=re.ASCII)
    if not slug:
        slug = 'Tank_' + hashlib.sha256(display.encode('utf-8')).hexdigest()[:8]
    if not slug[0].isalpha():
        slug = 'Tank_' + slug
    return slug[:64]


def filename_stem_from_display(display_name):
    """Return a Windows-safe filename stem that keeps the user's visible name."""
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', str(display_name).strip()).rstrip(' .')
    if not stem:
        raise ValueError(tr('TANK_NAME_CANNOT_BE_AN_EMPTY_FILENAME_2'))
    if stem.upper() in {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}:
        stem += '_'
    return stem[:120]


def default_vehicle_settings(display_name=None, *, now=None):
    """Return a fresh app-compatible string dictionary using the tank name as ID."""
    del now
    if display_name is None:
        display_name = tr('NEW_TANK')
    return {
        'name': resource_name_from_display(display_name), 'display_name': str(display_name),
        'nation': 'ussr', 'class': 'heavyTank', 'level': '1',
        'price': '1000', 'health': '1000',
    }


def validate_vehicle_settings(settings: Mapping):
    """Return Chinese error messages, or [] when valid; never create Qt objects.

    Explicitly allows level 11 for authoring even though older clients do not
    guarantee support. Enum values must be exact resource codes, not UI labels.
    """
    errors = []
    display_name = str(settings.get('display_name', '')).strip()
    name = str(settings.get('name', ''))
    if not display_name:
        errors.append('TANK_NAME_CANNOT_BE_EMPTY')
    if not re.fullmatch(INTERNAL_NAME_PATTERN, name, flags=re.ASCII):
        errors.append('INTERNAL_RESOURCE_NAME_MUST_BE_1_64_ASCII_CHARACTERS_STARTIN_2')
    if settings.get('nation') not in NATIONS:
        errors.append('PLEASE_SELECT_A_VALID_NATION_USE_NATION_CODE_2')
    if settings.get('class') not in CLASSES:
        errors.append('PLEASE_SELECT_A_VALID_VEHICLE_CLASS_USE_CLASS_CODE_2')
    for key, minimum, maximum, message in (
        ('level', 1, 11, 'TIER_MUST_BE_AN_INTEGER_1_11_2'),
        ('price', 0, None, 'PRICE_MUST_BE_A_NON_NEGATIVE_INTEGER_2'),
        ('health', 1, None, 'HIT_POINTS_MUST_BE_A_POSITIVE_INTEGER_2'),
    ):
        raw = str(settings.get(key, ''))
        if not re.fullmatch(r'[0-9]+', raw, flags=re.ASCII):
            errors.append(message)
            continue
        number = int(raw)
        if number < minimum or (maximum is not None and number > maximum):
            errors.append(message)
    return errors


class CodeComboBox(QComboBox):
    """Chinese labels with QLineEdit-compatible code-valued text()/setText()."""
    def __init__(self, options, parent=None):
        super().__init__(parent)
        for code, label in options:
            self.addItem(tr(label), code)

    def text(self):
        return self.currentData() or ''

    def setText(self, value):
        index = self.findData(str(value))
        if index < 0:
            raise ValueError(tr('UNKNOWN_ENUM_CODE') + str(value))
        self.setCurrentIndex(index)


class LevelSpinBox(QSpinBox):
    """A bounded level editor supporting the app's setText() convention."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(1, 11)
        self.setKeyboardTracking(False)

    def text(self):
        return str(self.value())

    def setText(self, value):
        raw = str(value)
        if not re.fullmatch(r'[0-9]+', raw, flags=re.ASCII) or not 1 <= int(raw) <= 11:
            raise ValueError(tr('TIER_MUST_BE_AN_INTEGER_1_11_2'))
        self.setValue(int(raw))


def make_vehicle_fields(settings=None, parent=None):
    """Build {app field key: widget}; all expose text()/setText(str).

    ``settings`` may override any default. Widgets have vehicle_<key> objectNames.
    No QApplication is created here: the embedding application owns its lifecycle.
    """
    values = default_vehicle_settings()
    if settings is not None:
        values.update(settings)
    fields = {}
    for key in FIELD_LABELS:
        if key == 'nation':
            widget = CodeComboBox(NATION_OPTIONS, parent)
        elif key == 'class':
            widget = CodeComboBox(CLASS_OPTIONS, parent)
        elif key == 'level':
            widget = LevelSpinBox(parent)
        else:
            widget = QLineEdit(parent)
        widget.setObjectName('vehicle_' + key)
        widget.setText(str(values[key]))
        fields[key] = widget
    return fields


class NewVehicleDialog(QDialog):
    """Collect a complete new-project vehicle definition without mutating a scene."""
    def __init__(self, parent=None, settings=None):
        super().__init__(parent)
        self.setObjectName('new_vehicle_dialog')
        self.setWindowTitle(tr('NEW_TANK_PROJECT'))
        self.setMinimumWidth(440)
        self.fields = make_vehicle_fields(settings, self)
        self.vehicle = self.fields
        self.name_edit = self.fields['name']
        self.display_name_edit = self.fields['display_name']
        self.nation_combo = self.fields['nation']
        self.class_combo = self.fields['class']
        self.level_spin = self.fields['level']
        layout = QVBoxLayout(self)
        form = QFormLayout()
        for key, label in FIELD_LABELS.items():
            form.addRow(tr(label), self.fields[key])
        layout.addLayout(form)
        self.compatibility_label = QLabel(tr(LEVEL_COMPATIBILITY_NOTE), self)
        self.compatibility_label.setObjectName('vehicle_level_note')
        self.compatibility_label.setWordWrap(True)
        layout.addWidget(self.compatibility_label)
        self.error_label = QLabel('', self)
        self.error_label.setObjectName('vehicle_error')
        self.error_label.setStyleSheet('color: #b3261e;')
        self.error_label.setWordWrap(True)
        layout.addWidget(self.error_label)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        self.buttons.setObjectName('vehicle_buttons')
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr('CREATE_PROJECT'))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName('vehicle_create')
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr('CANCEL'))
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setObjectName('vehicle_cancel')
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.display_name_edit.setFocus()
        self.display_name_edit.selectAll()

    def values(self):
        """Return exactly name/display_name/nation/class/level/price/health strings."""
        return {key: widget.text() for key, widget in self.fields.items()}

    def accept(self):
        # Commit pending keyboard edits before inspecting the spin box value.
        self.level_spin.interpretText()
        errors = validate_vehicle_settings(self.values())
        self.error_label.setText('\n'.join(tr(error) for error in errors))
        if errors:
            return
        super().accept()
