"""First-run and on-demand interface language chooser."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QRadioButton,
    QVBoxLayout,
)

from .i18n import DEFAULT_LANGUAGE, LANGUAGES, text_for

HEADING = 'Language'
INTRO = 'Please select the interface language. You can change it later on the workshop home page.'


class LanguageDialog(QDialog):
    """Four-way language chooser that previews the selected language."""

    def __init__(self, parent=None, *, current=DEFAULT_LANGUAGE, first_run=False):
        super().__init__(parent)
        self.setObjectName('language_dialog')
        self.setModal(True)
        self.setMinimumWidth(470)
        self.setWindowTitle(HEADING)
        layout = QVBoxLayout(self)
        self.heading = QLabel(HEADING, self)
        self.heading.setObjectName('language_dialog_heading')
        layout.addWidget(self.heading)
        self.intro = QLabel(self)
        self.intro.setWordWrap(True)
        layout.addWidget(self.intro)
        self.group = QButtonGroup(self)
        self.radios = {}
        for index, (code, native, english) in enumerate(LANGUAGES):
            label = native if native == english else '%s  (%s)' % (native, english)
            radio = QRadioButton(label, self)
            radio.setObjectName('language_option_' + code)
            self.group.addButton(radio, index)
            self.radios[code] = radio
            layout.addWidget(radio)
            radio.toggled.connect(self._refresh)
        if current not in self.radios:
            current = DEFAULT_LANGUAGE
        self.radios[current].setChecked(True)
        self.buttons = QDialogButtonBox(self)
        self.ok_button = self.buttons.addButton('', QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel_button = None
        if not first_run:
            self.cancel_button = self.buttons.addButton('', QDialogButtonBox.ButtonRole.RejectRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(self.buttons)
        layout.addLayout(row)
        self._refresh()

    def selected_language(self):
        for code, radio in self.radios.items():
            if radio.isChecked():
                return code
        return None

    def select(self, code):
        if code in self.radios:
            self.radios[code].setChecked(True)
        return self.selected_language()

    def _refresh(self):
        if not hasattr(self, 'ok_button'):
            return
        code = self.selected_language() or DEFAULT_LANGUAGE
        self.intro.setText(text_for(code, 'LANGUAGE_DIALOG_INTRO'))
        self.ok_button.setText(text_for(code, 'BUTTON_START'))
        if self.cancel_button is not None:
            self.cancel_button.setText(text_for(code, 'BUTTON_CANCEL'))


def choose_language(parent=None, *, current=DEFAULT_LANGUAGE, first_run=False):
    """Show the chooser; return the chosen code, or None when cancelled."""
    dialog = LanguageDialog(parent, current=current, first_run=first_run)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.selected_language()
