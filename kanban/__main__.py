import logging
from pathlib import Path
import sys
import tempfile
import time
from PyQt5.QtWidgets import QApplication, QMessageBox
from PyQt5.QtCore import QLocale, QTranslator, QLibraryInfo, QLockFile, QProcess, QStandardPaths, QThreadPool
from .ui import MainWindow
from .theme import apply_theme, theme_settings


def main():
    started_at = time.time()
    logging.basicConfig(filename=str(Path(tempfile.gettempdir()) / 'kanban-errors.log'), level=logging.ERROR)
    def exception_hook(kind, value, traceback):
        logging.error('Unhandled exception', exc_info=(kind, value, traceback))
        sys.__excepthook__(kind, value, traceback)
    sys.excepthook = exception_hook
    base = Path(__file__).resolve().parent.parent
    QLocale.setDefault(QLocale('ru_RU'))
    app = QApplication(sys.argv)
    translator = QTranslator(app)
    if translator.load('qtbase_ru', QLibraryInfo.location(QLibraryInfo.TranslationsPath)):
        app.installTranslator(translator)
    app.setApplicationName('TeamSync')
    app.setOrganizationName('TeamSync')
    local_data = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
    try:
        if not local_data:
            raise OSError('Qt did not return a local application data directory')
        folder = Path(local_data)
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        logging.exception('Could not access the local TeamSync data directory')
        QMessageBox.critical(None, 'TeamSync', 'Не удалось открыть локальную папку данных TeamSync.')
        return 1
    instance = QLockFile(str(folder / 'instance.lock'))
    instance.setStaleLockTime(0)
    if not instance.tryLock(0):
        if instance.error() == QLockFile.LockFailedError:
            QMessageBox.information(None, 'TeamSync', 'TeamSync уже запущен.')
            return 0
        logging.error('Could not lock the local TeamSync instance: %s', instance.error())
        QMessageBox.critical(None, 'TeamSync', 'Не удалось проверить, запущен ли TeamSync.')
        return 1
    try:
        app.setStyle('Fusion')
        apply_theme(app, theme_settings().value('dark', False, type=bool))
        window = MainWindow(None, installation_base=base, restart_started_at=started_at)
        window.showMaximized()
        result = app.exec_()
    finally:
        QThreadPool.globalInstance().waitForDone()
        instance.unlock()

    if window.restart_requested is True:
        started, _ = QProcess.startDetached(sys.executable, [str(base / 'main.pyw')], str(base))
        if not started:
            logging.error('Could not launch TeamSync after restart from %s', base)
            QMessageBox.critical(None, 'TeamSync', 'Не удалось снова запустить TeamSync. Откройте приложение вручную.')
            return 1
    return result


if __name__ == '__main__':
    sys.exit(main())
