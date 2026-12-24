"""Per-instance settings for a single turret with multiple barrels."""
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                               QSpinBox, QTabWidget, QVBoxLayout, QWidget)

from .i18n import tr


class BarrelSettingsDialog(QDialog):
    def __init__(self, parent, guns, defaults):
        super().__init__(parent)
        self.setWindowTitle(tr('SINGLE_TURRET_MULTI_BARREL_SETTINGS'))
        self.resize(460, 260)
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        self.fields = {}
        for index, gun in enumerate(guns):
            values = defaults(gun, index)
            page = QWidget()
            form = QFormLayout(page)
            up, down, damage = QDoubleSpinBox(), QDoubleSpinBox(), QSpinBox()
            for box, cap in ((up, 90), (down, 30)):
                box.setDecimals(1)
                box.setRange(0, cap)
                box.setSuffix('°')
            up.setValue(values['max_pitch'])
            down.setValue(-values['min_pitch'])
            damage.setRange(0, 1000000)
            damage.setValue(round(values['damage']))
            form.addRow('Elevation limit', up)
            form.addRow('Depression limit', down)
            form.addRow('Single-shot damage', damage)
            self.fields[gun['instance_id']] = up, down, damage
            tabs.addTab(page, 'Main barrel' if index == 0 else f'Barrel {index + 1}')
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self):
        return {uid: {'min_pitch': -down.value(), 'max_pitch': up.value(), 'damage': damage.value()}
                for uid, (up, down, damage) in self.fields.items()}
