"""Inspect installed Workshop combinations and rebuild selected vehicle packages."""
from pathlib import Path
import tempfile
from PySide6.QtCore import Qt
from .i18n import tr
from PySide6.QtWidgets import (QApplication,QComboBox,QDialog,QHBoxLayout,QLabel,
    QListWidget,QListWidgetItem,QPlainTextEdit,QPushButton,QVBoxLayout,QMessageBox)
from . import mod_manager


class ModManagerDialog(QDialog):
    def __init__(self,mods_dir,parent=None):
        super().__init__(parent)
        self.mods_dir=Path(mods_dir).resolve()
        self.changed=False;self.plan=None;self.rows=[];self._temporary=[]
        self.setWindowTitle(tr('MANAGE_INSTALLED_MODS_SPLIT_COMBINATION_UNLOAD_VEHICLE_PACKA_3'))
        self.resize(780,600)
        layout=QVBoxLayout(self)
        layout.addWidget(QLabel('Mod directory: '+str(self.mods_dir)))
        layout.addWidget(QLabel(tr('SELECT_A_COMBINATION_PACKAGE_TICK_THE_VEHICLE_PACKAGES_TO_KE_2')))
        self.packages=QComboBox();self.packages.setObjectName('managed_package_selector');layout.addWidget(self.packages)
        self.status=QLabel();self.status.setWordWrap(True);layout.addWidget(self.status)
        self.components=QListWidget();self.components.setObjectName('retained_mod_components');layout.addWidget(self.components)
        self.output=QPlainTextEdit();self.output.setReadOnly(True);layout.addWidget(self.output)
        actions=QHBoxLayout();layout.addLayout(actions)
        self.refresh_button=QPushButton(tr('REFRESH_DIRECTORY'));actions.addWidget(self.refresh_button)
        self.preview_button=QPushButton(tr('PREVIEW_REBUILD'));actions.addWidget(self.preview_button)
        self.apply_button=QPushButton(tr('APPLY_UNLOAD_AND_BACK_UP_ORIGINAL_PACKAGE_2'));self.apply_button.setEnabled(False);actions.addWidget(self.apply_button)
        close=QPushButton(tr('CLOSE'));actions.addWidget(close)
        close.clicked.connect(self.accept)
        self.refresh_button.clicked.connect(self.refresh)
        self.packages.currentIndexChanged.connect(self.select_package)
        self.components.itemChanged.connect(self.invalidate)
        self.preview_button.clicked.connect(self.preview)
        self.apply_button.clicked.connect(self.apply)
        self.refresh()

    def invalidate(self,*args):
        self.plan=None;self.apply_button.setEnabled(False)

    def refresh(self):
        self.invalidate()
        self.packages.blockSignals(True);self.packages.clear()
        try:
            self.rows=mod_manager.list_managed_packages(self.mods_dir)
            for row in self.rows:self.packages.addItem(Path(row['path']).name)
        except Exception as error:
            self.rows=[];self.output.setPlainText(str(error))
        self.packages.blockSignals(False)
        self.select_package(self.packages.currentIndex())

    def select_package(self,index):
        self.invalidate();self.components.clear()
        if index<0 or index>=len(self.rows):
            self.status.setText(tr('NO_IDENTIFIABLE_WORKSHOP_WATERMARK_PACKAGES_IN_THE_DIRECTORY'));self.preview_button.setEnabled(False);return
        row=self.rows[index]
        manageable=row.get('manageable',False)
        self.preview_button.setEnabled(manageable)
        self.status.setText('Untick the vehicle packages to unload; TAP and shared dependencies are kept by the rebuilder.' if manageable else str(row.get('reason') or 'Split sources missing, please add source records first.'))
        self.components.blockSignals(True)
        for name in row.get('components',[]):
            if isinstance(name,dict):name=name.get('name',str(name))
            item=QListWidgetItem(str(name));item.setFlags(item.flags()|Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked);self.components.addItem(item)
        self.components.blockSignals(False)

    def preview(self):
        self.invalidate()
        index=self.packages.currentIndex()
        if index<0:return
        keep=[self.components.item(i).text() for i in range(self.components.count())
              if self.components.item(i).checkState()==Qt.CheckState.Checked]
        if len(keep)==self.components.count():
            self.output.setPlainText('Untick at least one vehicle package to unload first.');return
        if not keep:
            self.output.setPlainText('Keep at least one vehicle package. To fully deactivate a combination package, use the client mod directory management.');return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            temporary=tempfile.TemporaryDirectory(prefix='tw_mod_removal_');self._temporary.append(temporary)
            self.plan=mod_manager.prepare_removal(self.rows[index]['path'],keep,Path(temporary.name))
            output=self.plan.get('output') or self.plan.get('path')
            affected=self.plan.get('affected_packages') or self.plan.get('superseded_packages') or []
            affected_text='\nWill back up and disable:\n'+'\n'.join(str(item) for item in affected) if affected else ''
            self.output.setPlainText('Keep: '+'、'.join(keep)+'\nUnload: '+'、'.join(self.plan.get('removed',[]))+
                '\nPreview file: '+str(output)+affected_text+'\nClick apply to back up the original package and install the rebuilt combination.'+
                '\n'+'\n'.join(self.plan.get('warnings',[])))
            self.apply_button.setEnabled(True)
        except Exception as error:
            self.output.setPlainText('Rebuild not complete: '+str(error));self.plan=None
        finally:QApplication.restoreOverrideCursor()

    def apply(self):
        if not self.plan:return
        confirmation=QMessageBox.question(self,tr('CONFIRM_PARTIAL_UNLOAD'),
            'Keep: '+'、'.join(self.plan.get('kept',[]))+'\nUnload: '+'、'.join(self.plan.get('removed',[]))+
            '\nThe original package will be backed up first. Confirm the client is closed before applying?',
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
        if confirmation!=QMessageBox.StandardButton.Yes:return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            result=mod_manager.apply_removal(self.plan,self.mods_dir)
            self.changed=True
            if isinstance(result,dict):
                message='Partial unload applied.\n'+'\n'.join(str(key)+'：'+str(value) for key,value in result.items())
            else:message='Partial unload applied.\n'+str(result)
            self.output.setPlainText(message)
            self.refresh()
        except Exception as error:
            QMessageBox.critical(self,tr('PARTIAL_UNLOAD_NOT_COMPLETE'),str(error))
        finally:QApplication.restoreOverrideCursor()

    def done(self,result):
        for temporary in self._temporary:temporary.cleanup()
        super().done(result)
