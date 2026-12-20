"""New vehicle settings, reusable validation, and standalone Qt input widgets.

Level 11 is deliberately accepted for authoring. Older clients do not guarantee
support for level 11; export adapters must check their selected client separately.
"""
import hashlib
import re
from collections.abc import Mapping

from .i18n import trs
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
    QSpinBox, QVBoxLayout,
)

NATION_OPTIONS = (
    ('ussr', '苏联'), ('germany', '德国'), ('usa', '美国'), ('china', '中国'),
    ('france', '法国'), ('uk', '英国'), ('japan', '日本'), ('czech', '捷克'),
    ('sweden', '瑞典'), ('poland', '波兰'), ('italy', '意大利'),
)
CLASS_OPTIONS = (
    ('lightTank', '轻型坦克'), ('mediumTank', '中型坦克'),
    ('heavyTank', '重型坦克'), ('AT-SPG', '坦克歼击车'), ('SPG', '自行火炮'),
)
NATIONS = tuple(code for code, _ in NATION_OPTIONS)
CLASSES = tuple(code for code, _ in CLASS_OPTIONS)
INTERNAL_NAME_PATTERN = r'[A-Za-z][A-Za-z0-9_]{0,63}'
LEVEL_COMPATIBILITY_NOTE = '支持制作 1–11 级车辆；老客户端不保证支持 11 级，请按目标客户端验证导出结果。'
FIELD_LABELS = {
    'display_name': '坦克名称', 'name': '内部资源名（ASCII）', 'nation': '国家',
    'class': '类别', 'level': '等级', 'price': '价格', 'health': '生命值',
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
        raise ValueError(trs('坦克名称不能是空文件名。'))
    if stem.upper() in {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}:
        stem += '_'
    return stem[:120]


def default_vehicle_settings(display_name=None, *, now=None):
    """Return a fresh app-compatible string dictionary using the tank name as ID."""
    del now
    if display_name is None:
        display_name = trs('新坦克')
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
        errors.append('坦克名称不能为空。')
    if not re.fullmatch(INTERNAL_NAME_PATTERN, name, flags=re.ASCII):
        errors.append('内部资源名必须是 1–64 个 ASCII 字符，以字母开头，仅含字母、数字和下划线。')
    if settings.get('nation') not in NATIONS:
        errors.append('请选择有效的国家（使用国家代码）。')
    if settings.get('class') not in CLASSES:
        errors.append('请选择有效的车辆类别（使用类别代码）。')
    for key, minimum, maximum, message in (
        ('level', 1, 11, '等级必须是 1–11 的整数。'),
        ('price', 0, None, '价格必须是非负整数。'),
        ('health', 1, None, '生命值必须是正整数。'),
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
            self.addItem(trs(label), code)

    def text(self):
        return self.currentData() or ''

    def setText(self, value):
        index = self.findData(str(value))
        if index < 0:
            raise ValueError(trs('未知枚举代码：') + str(value))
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
            raise ValueError(trs('等级必须是 1–11 的整数。'))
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
        self.setWindowTitle(trs('新建坦克工程'))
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
            form.addRow(trs(label), self.fields[key])
        layout.addLayout(form)
        self.compatibility_label = QLabel(trs(LEVEL_COMPATIBILITY_NOTE), self)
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
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(trs('创建工程'))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName('vehicle_create')
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(trs('取消'))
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
        self.error_label.setText('\n'.join(trs(error) for error in errors))
        if errors:
            return
        super().accept()
