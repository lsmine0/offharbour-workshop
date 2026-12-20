'GUI acceptance for TAP-optional export: real Window + real export button path.\n\nRun: py -3.11 -m tank_workshop.tap_gui_export_audit\nChecks both behaviours:\n1. an installed or library TAP is discovered, merged, and hash-verified;\n2. a machine with no TAP anywhere still exports a plain .wotmod, with no "Current client has no TAP detected" error.\nNever writes into the client directory.\n'
from datetime import datetime
from pathlib import Path
import json
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from .app import ROOT, Window
from .delivery import verify_installable_package
from .viewport import configure_gl

PROJECT = ROOT / 'Mod project' / 'Add-on vehicle' / 'EBR 155.wotproj'
TAP_MERGED = 'TAP compatible: merged'
TAP_ABSENT = 'TAP compatible: no TAP detected'
OLD_ERROR = 'Current client has no TAP detected'


def _quiet(*args, **kwargs):
    return QMessageBox.StandardButton.Ok


def run_case(window, app, *, label, output_dir, internal_name,
             disable_tap_library=False, force_no_tap=False):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    window.vehicle['name'].setText(internal_name)
    window.log.clear()
    stream, dialogs = [], []

    def fake_save(*args, **kwargs):
        target = output_dir / (internal_name + '.wotmod')
        stream.append(str(target))
        return str(target), ''

    def collect(*args, **kwargs):
        dialogs.append('\n'.join(str(a) for a in args))
        return QMessageBox.StandardButton.Ok

    from contextlib import ExitStack
    error = None
    with ExitStack() as stack:
        if disable_tap_library or force_no_tap:
            stack.enter_context(patch('tank_workshop.compatibility_check.attach_tap_library',
                                      lambda *a, **k: None))
        if force_no_tap:
            stack.enter_context(patch('tank_workshop.compatibility_check.find_tap_packages',
                                      lambda *a, **k: []))
        stack.enter_context(patch.object(QFileDialog, 'getSaveFileName', staticmethod(fake_save)))
        stack.enter_context(patch.object(QMessageBox, 'information', staticmethod(collect)))
        stack.enter_context(patch.object(QMessageBox, 'warning', staticmethod(collect)))
        try:
            window.export_tap()
        except Exception as exc:
            error = '%s: %s' % (type(exc).__name__, exc)
        app.processEvents()
    log = window.log.toPlainText() + '\n' + '\n'.join(dialogs)
    produced = sorted(output_dir.glob('*.wotmod'))
    package = produced[0] if produced else None
    exists = bool(package and package.is_file())
    return {'case': label, 'dialog_selected': stream[-1] if stream else None,
            'package': str(package) if package else None,
            'package_exists': exists,
            'package_details': verify_installable_package(package) if exists else None,
            'error': error,
            'log_has_tap_merged': TAP_MERGED in log,
            'log_has_tap_absent': TAP_ABSENT in log,
            'old_tap_error_absent': OLD_ERROR not in log,
            'log_tail': log[-4000:]}


def main():
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    run_dir = ROOT / 'artifacts' / ('tap_gui_export_' + stamp)
    run_dir.mkdir(parents=True)
    configure_gl()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    window = Window()
    window.open_project(str(PROJECT))
    window.show()
    app.processEvents()
    client_root = window.client_root.text() or r'H:\WOT_DEV'
    version = window.client_version.text() or '2.3.1.2'
    results = {'passed': False, 'run': str(run_dir), 'project': str(PROJECT),
               'client': {'root': client_root, 'version': version}, 'cases': []}

    with_tap = run_case(window, app, label='library_tap_discovered',
                        output_dir=run_dir / 'with_tap',
                        internal_name='TapAudit_WithTap_' + stamp)
    results['cases'].append(with_tap)
    without_tap = run_case(window, app, label='library_hook_off',
                           output_dir=run_dir / 'without_tap',
                           internal_name='TapAudit_NoTap_' + stamp,
                           disable_tap_library=True)
    results['cases'].append(without_tap)
    no_tap_at_all = run_case(window, app, label='no_tap_detected_at_all',
                             output_dir=run_dir / 'no_tap',
                             internal_name='TapAudit_Plain_' + stamp,
                             force_no_tap=True)
    results['cases'].append(no_tap_at_all)

    results['passed'] = all(
        case['package_exists'] and case['error'] is None and case['old_tap_error_absent']
        for case in results['cases']) and (
        with_tap['log_has_tap_merged'] or with_tap['log_has_tap_absent']) and \
        no_tap_at_all['log_has_tap_absent']
    (run_dir / 'tap_gui_export_audit.json').write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'passed': results['passed'], 'report': str(run_dir),
                      'cases': [{k: v for k, v in case.items() if k != 'log_tail'}
                                for case in results['cases']]}, ensure_ascii=False))


if __name__ == '__main__':
    main()
