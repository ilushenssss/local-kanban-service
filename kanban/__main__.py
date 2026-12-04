import logging
import os
from pathlib import Path
import sys
import tempfile
from PyQt5.QtWidgets import QApplication
from PyQt5.QtCore import QIODevice, QLibraryInfo, QLocale, QSaveFile, QTranslator
from PyQt5.QtGui import QIcon
from .ui import MainWindow
from .theme import apply_theme, theme_settings


def configure_windows_taskbar():
    if sys.platform != 'win32':
        return
    import ctypes

    try:
        set_app_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        set_app_id.argtypes = [ctypes.c_wchar_p]
        set_app_id.restype = ctypes.c_long
        result = set_app_id('TeamSync.Desktop')
        if result:
            logging.error('Could not set TeamSync taskbar identity: HRESULT 0x%08X', result & 0xFFFFFFFF)
    except (AttributeError, OSError):
        logging.exception('Could not set TeamSync taskbar identity')


def application_icon(assets):
    source = assets / 'teamsync.ico'
    icon_path = source
    if sys.platform == 'win32' and (app_data := os.environ.get('LOCALAPPDATA')):
        local = Path(app_data) / 'TeamSync' / source.name
        try:
            data = source.read_bytes()
            if not local.is_file() or local.read_bytes() != data:
                local.parent.mkdir(exist_ok=True)
                output = QSaveFile(str(local))
                if not output.open(QIODevice.WriteOnly) or output.write(data) != len(data) or not output.commit():
                    raise OSError(output.errorString())
            icon_path = local
        except OSError:
            logging.exception('Could not prepare the local TeamSync icon')
    icon = QIcon(str(icon_path))
    return QIcon(str(assets / 'teamsync-logo.png')) if icon.pixmap(32, 32).isNull() else icon


def main():
    logging.basicConfig(filename=str(Path(tempfile.gettempdir()) / 'kanban-errors.log'), level=logging.ERROR)
    configure_windows_taskbar()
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
    icon = application_icon(base / 'kanban' / 'assets')
    app.setWindowIcon(icon)
    app.setStyle('Fusion')
    apply_theme(app, theme_settings().value('dark', False, type=bool))
    window = MainWindow(None, installation_base=base)
    window.setWindowIcon(icon)
    window.showMaximized()
    return app.exec_()


if __name__ == '__main__':
    sys.exit(main())
