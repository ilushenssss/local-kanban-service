import logging
from pathlib import Path
import sys
import tempfile
from PyQt5.QtWidgets import QApplication
from PyQt5.QtCore import QLocale, QTranslator, QLibraryInfo
from PyQt5.QtGui import QIcon
from .ui import MainWindow
from .theme import apply_theme, theme_settings


def main():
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
    assets = base / 'kanban' / 'assets'
    icon_path = assets / 'teamsync.ico'
    app.setWindowIcon(QIcon(str(icon_path if icon_path.is_file() else assets / 'teamsync-logo.png')))
    app.setStyle('Fusion')
    apply_theme(app, theme_settings().value('dark', False, type=bool))
    window = MainWindow(None, installation_base=base)
    window.showMaximized()
    return app.exec_()


if __name__ == '__main__':
    sys.exit(main())
