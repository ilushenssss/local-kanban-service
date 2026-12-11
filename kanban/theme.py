"""Offline application palette: shared by native controls and painted cards."""
import hashlib
import logging
from functools import lru_cache
from pathlib import Path
from PyQt5.QtCore import QPointF, QRect, QRectF, QSettings, Qt
from PyQt5.QtGui import QColor, QPalette, QFontDatabase, QIcon, QPainter, QPen, QPixmap

LIGHT = dict(background='#FFFFFF', canvas='#F0F3F5', sidebar='#14272E',
             text='#17262D', secondary='#344C57', muted='#536670',
             border='#DCE4E8', field_border='#D2DEE3', accent='#006E66',
             hover='#F6F8FA', selection='#DDF2ED', selected_text='#075F56',
             danger='#9A3C3E', danger_border='#E9BFC1', success='#206046', warning='#7D5012',
             scroll='#A8BCC5', accent_hover='#005B55', accent_pressed='#004B46',
             column='#E7EDF0', properties='#F6F8FA', on_accent='#FFFFFF',
             progress_done='#3B9F84', progress_coding='#E6AB4E')
DARK = dict(background='#203138', canvas='#18272D', sidebar='#14272E',
            text='#EBF3F5', secondary='#C7D8DF', muted='#AAC0C9',
            border='#3A505A', field_border='#4C6570', accent='#087A70',
            hover='#24363E', selection='#23483F', selected_text='#81E1CC',
            danger='#FFB8BA', danger_border='#925C64', success='#A2DFB6', warning='#FFD791',
            scroll='#58737E', accent_hover='#096B64', accent_pressed='#075951',
            column='#1B2C33', properties='#24363E', on_accent='#FFFFFF',
            progress_done='#3B9F84', progress_coding='#E6AB4E')
NAVIGATION = dict(nav_text='#AFC1C9', nav_title='#93AAB4', nav_strong='#F1F7F9', nav_hover='#203842',
                  nav_selected='#224B4C', nav_accent='#7CE0CA', nav_line='#2B414A')
STAGE_COLORS = ('#879BA6', '#5B92C1', '#C39552', '#8B76B2', '#41977E')
STATUS_COLORS = (
    (('#9A3C3E', '#FBE7E8'), ('#244F7A', '#E6F0FC'), ('#206046', '#E4F3EA'),
     ('#7D5012', '#FFF1D8'), ('#674C8B', '#F0EAFA')),
    (('#FFB8BA', '#51363D'), ('#B9D9FC', '#2A4055'), ('#A2DFB6', '#2A493C'),
     ('#FFD791', '#514329'), ('#DCC8FE', '#413952')),
)
STICKERS = list(STATUS_COLORS[0])
AVATAR_COLORS = ('#24645A', '#244F7A', '#674C8B')
_fonts_loaded = False


def load_fonts():
    """Load the reference's licensed Inter fonts without network access."""
    global _fonts_loaded
    if not _fonts_loaded:
        for path in sorted((Path(__file__).parent / 'assets' / 'fonts').glob('*.ttf')):
            if path.name.startswith('._'):
                continue
            if QFontDatabase.addApplicationFont(str(path)) < 0:
                logging.warning('Could not load bundled font %s', path.name)
        _fonts_loaded = True

TOKENS = dict(LIGHT)
PRIORITIES = {
    'Низкий': ('#4A5264', '#F0F2F6'), 'Обычный': STICKERS[1],
    'Высокий': STICKERS[3], 'Срочный': STICKERS[0],
}


def label_colors(name):
    key = int(hashlib.sha256(name.encode('utf-8')).hexdigest(), 16)
    return STICKERS[key % len(STICKERS)]


def avatar_color(name):
    key = int(hashlib.sha256(name.encode('utf-8')).hexdigest(), 16)
    return AVATAR_COLORS[key % len(AVATAR_COLORS)]


def card_refresh_rect(rect, offset=0):
    return QRect(rect.right() - 37 - offset, rect.top() + 4, 26, 26)


def paint_card_refresh(painter, rect):
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(TOKENS['hover']))
    painter.drawRoundedRect(rect, 5, 5)
    paint_refresh_glyph(painter, QRectF(rect).center())
    painter.restore()


def paint_refresh_glyph(painter, center):
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(QColor(TOKENS['secondary']), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    x, y = center.x(), center.y()
    circle = QRectF(x - 6, y - 6, 12, 12)
    painter.drawArc(circle, 30 * 16, 120 * 16)
    painter.drawArc(circle, 210 * 16, 120 * 16)
    for side in (-1, 1):
        painter.drawPolyline(QPointF(x + side * 5.2, y - side * 7),
                             QPointF(x + side * 5.2, y - side * 3),
                             QPointF(x + side * 1.2, y - side * 3))


def symbol_icon(name, *, color=None):
    return _symbol_icon(name, color or TOKENS['muted'], TOKENS['background'] == DARK['background'])


@lru_cache(maxsize=100)
def _symbol_icon(name, color, dark):
    controls = Path(__file__).parent / 'assets' / 'controls'
    pixmap = QPixmap(str(controls / 'template' / (name + '.png')))
    if not pixmap.isNull():
        painter = QPainter(pixmap)
        painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
        painter.fillRect(pixmap.rect(), QColor(color))
        painter.end()
        pixmap.setDevicePixelRatio(2)
        return QIcon(pixmap)
    theme = 'dark' if dark else 'light'
    return QIcon(str(controls / (name + '-' + theme + '.png')))


def set_symbol(control, name, color=None):
    control.setProperty('symbol', name)
    control.setProperty('symbolColor', color)
    control.setIcon(symbol_icon(name, color=color))


def stylesheet():
    load_fonts()
    t = dict(TOKENS, **NAVIGATION)
    families = QFontDatabase().families()
    t['font'] = next((name for name in ('Segoe UI', 'Inter') if name in families),
                     QFontDatabase.systemFont(QFontDatabase.GeneralFont).family())
    for tone, index in (('red', 0), ('blue', 1), ('green', 2), ('yellow', 3)):
        t[tone + '_text'], t[tone + '_surface'] = STICKERS[index]
    arrow_theme = 'dark' if TOKENS['background'] == DARK['background'] else 'light'
    controls = Path(__file__).resolve().parent / 'assets' / 'controls'
    for state, suffix in [('arrow', ''), ('arrow_active', '-active'), ('arrow_disabled', '-disabled')]:
        t[state] = (controls / ('chevron-' + arrow_theme + suffix + '.png')).as_posix()
    return '''
QWidget#BoardCanvas { background: %(canvas)s; }
QWidget { color: %(text)s; font-family: "%(font)s", "Arial", sans-serif; font-size: 14px; }
QMainWindow, QWidget#content { background: %(canvas)s; }
QDialog, QWidget#scrollBody { background: %(background)s; }
QWidget#side { background: %(sidebar)s; }
QWidget#side QLabel { color: %(nav_title)s; }
QLabel#SystemLogo { background: #FFFFFF; border-radius: 6px; }
QLabel#appName { color: %(text)s; font-size: 22px; font-weight: 600; }
QLabel#Heading, QLabel#title { font-size: 23px; font-weight: 600; }
QLabel#SectionTitle, QLabel#ColumnTitle { font-size: 14px; font-weight: 600; }
QLabel#Muted, QLabel#muted, QLabel#Status, QLabel#hint { color: %(muted)s; }
QLabel#fieldLabel { font-weight: 600; }
QWidget#TiIdentity { background: %(properties)s; border-left: 3px solid %(accent)s; border-radius: 6px; }
QWidget[tiPage="true"] { background: %(canvas)s; }
QWidget#TiPanel { background: %(background)s; border: 1px solid %(border)s; border-radius: 8px; }
QLabel#TiReference, QLabel#TiProgressScore { font-weight: 600; color: %(secondary)s; }
QLabel#TiProgressScore { font-size: 18px; }
QLabel#TiPersonInitials { background: %(selection)s; color: %(selected_text)s; border-radius: 17px; font-weight: 600; }
QTabBar#TiDetailTabBar, QTabBar#WorkspaceSettingsTabs { font-weight: 600; }
QTabBar#TiDetailTabBar::tab { padding: 8px 12px; min-width: 32px; min-height: 22px; }
QTabBar#WorkspaceSettingsTabs::tab { padding: 8px 14px; min-width: 20px; min-height: 22px; }
QWidget#ColumnPanel { background: %(column)s; border: 1px solid %(border)s; border-radius: 9px; }
QWidget#ColumnPanel QLabel { background: transparent; border: none; }
QLabel#ColumnTitle { padding: 4px 3px; border-radius: 5px; color: %(text)s; font-size: 13px; }
QPushButton { background: %(background)s; border: 1px solid %(field_border)s; border-radius: 6px; padding: 6px 10px; min-height: 20px; }
QPushButton:hover { border-color: %(accent)s; background: %(hover)s; }
QPushButton:pressed { background: %(selection)s; border-color: %(accent)s; }
QPushButton:focus { border-color: %(accent)s; outline: none; }
QPushButton:disabled { color: %(muted)s; background: %(canvas)s; border-color: %(border)s; }
QPushButton#primary, QPushButton[variant="primary"] { background: %(accent)s; border-color: %(accent)s; color: %(on_accent)s; font-weight: 600; }
QPushButton#primary:hover, QPushButton[variant="primary"]:hover { background: %(accent_hover)s; border-color: %(accent_hover)s; }
QPushButton#primary:pressed, QPushButton[variant="primary"]:pressed { background: %(accent_pressed)s; }
QPushButton#primary:focus, QPushButton[variant="primary"]:focus { border-color: %(text)s; }
QPushButton#primary:disabled, QPushButton[variant="primary"]:disabled { background: %(hover)s; color: %(muted)s; border-color: %(border)s; }
QPushButton#danger, QPushButton[variant="danger"] { color: %(danger)s; border-color: %(danger_border)s; }
QPushButton#danger:hover, QPushButton[variant="danger"]:hover { background: %(hover)s; border-color: %(danger)s; }
QPushButton[variant="danger"]:disabled, QPushButton#danger:disabled { color: %(muted)s; border-color: %(border)s; background: %(canvas)s; }
QLabel#SummaryError { color: %(danger)s; }
QRadioButton { spacing: 10px; padding: 5px 0; min-height: 22px; }
QRadioButton::indicator { width: 16px; height: 16px; border: 1px solid %(field_border)s; border-radius: 9px; background: %(background)s; }
QRadioButton::indicator:checked { border: 5px solid %(accent)s; width: 8px; height: 8px; border-radius: 9px; }
QRadioButton:focus { color: %(accent)s; }
QPushButton#NotificationLauncher { padding: 7px 4px; color: %(danger)s; font-weight: 600; }
QPushButton#AddColumnTask { text-align: left; background: transparent; color: %(accent)s; border: 1px solid transparent; border-radius: 6px; padding: 3px 8px; font-size: 12px; min-height: 20px; }
QPushButton#AddColumnTask:hover { background: %(selection)s; color: %(selected_text)s; }
QPushButton#AddColumnTask:focus { border-color: %(accent)s; }
QPushButton#AddColumnTask:pressed { background: %(selection)s; }
QPushButton#link { background: transparent; border: none; color: %(accent)s; padding: 0; text-decoration: underline; }
QWidget#side QPushButton { color: %(nav_text)s; background: transparent; border: 1px solid transparent; }
QWidget#side QPushButton[variant="quiet"] { text-align: left; padding: 6px 9px; }
QWidget#side QPushButton:hover { background: %(nav_hover)s; color: %(nav_strong)s; }
QWidget#side QPushButton:checked { color: %(nav_strong)s; background: %(nav_selected)s; }
QWidget#side QPushButton:focus { border-color: %(nav_accent)s; }
QTreeWidget#WorkspaceTree { background: transparent; color: %(nav_text)s; padding: 0; }
QTreeWidget#WorkspaceTree::item:hover { background: %(nav_hover)s; color: %(nav_strong)s; }
QTreeWidget#WorkspaceTree::item:selected, QTreeWidget#WorkspaceTree::branch:selected {
 background: %(nav_selected)s; color: %(nav_strong)s; }
QWidget#SidebarFooter { border-top: 1px solid %(nav_line)s; }
QWidget#WorkspaceToolbar { background: %(properties)s; }
QWidget#WorkspaceFooter { background: %(background)s; border-top: 1px solid %(border)s; }
QPushButton#ChatLauncher { background: %(accent)s; color: %(on_accent)s; border: 1px solid %(accent)s; border-radius: 16px; padding: 3px 7px; }
QPushButton#ChatLauncher:hover { background: %(accent_hover)s; }
QPushButton#ChatLauncher:pressed { background: %(accent_pressed)s; }
QPushButton#ChatLauncher:focus { border: 2px solid %(text)s; }
QLabel#Breadcrumb, QLabel#WorkspaceContext { color: %(muted)s; font-size: 12px; }
QLabel#WorkspaceFooterStatus { color: %(muted)s; font-size: 12px; }
QPushButton[variant="icon"] { padding: 1px; min-height: 28px; min-width: 29px; background: transparent; border-color: transparent; }
QPushButton[variant="icon"]:hover { background: %(hover)s; border-color: %(border)s; }
QPushButton[variant="icon"]:checked { color: %(selected_text)s; background: %(selection)s; }
QPushButton[variant="icon"]:focus { border-color: %(accent)s; }
QPushButton[variant="segment"] { min-width: 44px; min-height: 18px; color: %(muted)s; background: %(column)s; padding: 6px 11px; font-weight: 500; }
QPushButton[variant="segment"]:checked { color: %(selected_text)s; background: %(background)s; border-color: %(accent)s; }
QPushButton[variant="chip"], QLabel#FactChip { background: %(selection)s; color: %(selected_text)s; border-radius: 4px; padding: 4px 7px; font-size: 12px; }
QPushButton[variant="chip"]:hover, QPushButton[variant="chip"]:focus { border-color: %(accent)s; }
QPushButton[variant="chip"][bugAlert="true"] { color: %(red_text)s; background: %(red_surface)s; }
QPushButton[variant="settings"] { text-align: left; padding: 8px 10px; }
QMenu { background: %(background)s; border: 1px solid %(border)s; padding: 4px; }
QMenu::item { padding: 6px 18px; }
QMenu::item:selected { background: %(selection)s; color: %(selected_text)s; }
QLabel#FactChip[tone="green"], QPushButton#TiBasisChip[tone="green"] { color: %(green_text)s; background: %(green_surface)s; }
QLabel#FactChip[tone="yellow"] { color: %(yellow_text)s; background: %(yellow_surface)s; }
QLabel#FactChip[tone="red"], QPushButton#TiBasisChip[tone="red"] { color: %(red_text)s; background: %(red_surface)s; }
QLabel#FactChip[tone="neutral"], QPushButton#TiBasisChip[tone="neutral"] { color: %(secondary)s; background: %(hover)s; }
QPlainTextEdit#UotDescription { background: %(background)s; border-color: transparent; padding: 2px; }
QPlainTextEdit#UotDescription:focus { border-color: %(accent)s; }
QLabel#UotTimelineHeader { background: %(column)s; color: %(muted)s; padding-left: 9px; font-weight: 600; }
QLabel#UotAssigneeHeading { background: %(selection)s; color: %(selected_text)s; padding: 2px 9px;
 border-top: 1px solid %(border)s; font-size: 16px; font-weight: 700; }
QPushButton#UotTimelineTask { text-align: left; padding: 3px 8px; border-radius: 0; border-color: %(border)s; }
QPushButton#UotTimelineTask:hover, QPushButton#UotTimelineTask:focus { border-color: %(accent)s; }
QPushButton#UotBar { padding: 0 2px; min-height: 0; border-radius: 5px; font-size: 11px; font-weight: 600;
 color: %(secondary)s; background: %(column)s; border-color: %(muted)s; }
QPushButton#UotBar[tone="red"] { color: %(red_text)s; background: %(red_surface)s; border-color: %(red_text)s; }
QPushButton#UotBar[tone="blue"] { color: %(blue_text)s; background: %(blue_surface)s; border-color: %(blue_text)s; }
QPushButton#UotBar[tone="green"] { color: %(green_text)s; background: %(green_surface)s; border-color: %(green_text)s; }
QPushButton#UotBar[tone="yellow"] { color: %(yellow_text)s; background: %(yellow_surface)s; border-color: %(yellow_text)s; }
QPushButton#UotBar:hover, QPushButton#UotBar:focus { border: 2px solid %(accent)s; }
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QDateEdit, QSpinBox, QListWidget {
 background: %(background)s; border: 1px solid %(field_border)s; border-radius: 8px; padding: 7px 10px;
 selection-background-color: %(selection)s; selection-color: %(selected_text)s; }
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus, QDateEdit:focus, QListWidget:focus { border-color: %(accent)s; }
QComboBox { padding-right: 4px; }
QDateEdit { padding-right: 36px; }
QComboBox::drop-down, QDateEdit::drop-down {
 subcontrol-origin: border; subcontrol-position: top right; width: 32px;
 border: none; border-top-right-radius: 8px; border-bottom-right-radius: 8px;
 background: transparent; }
QComboBox::drop-down:hover, QDateEdit::drop-down:hover { background: %(hover)s; }
QComboBox::drop-down:pressed, QDateEdit::drop-down:pressed { background: %(selection)s; }
QComboBox::down-arrow, QDateEdit::down-arrow {
 image: url("%(arrow)s"); width: 12px; height: 8px; }
QComboBox::down-arrow:on, QComboBox::down-arrow:hover, QDateEdit::down-arrow:hover {
 image: url("%(arrow_active)s"); }
QComboBox::down-arrow:disabled, QDateEdit::down-arrow:disabled {
 image: url("%(arrow_disabled)s"); }
QComboBox QAbstractItemView { background: %(background)s; color: %(text)s; selection-background-color: %(selection)s; selection-color: %(selected_text)s; }
QListWidget#Boards { background: transparent; color: %(text)s; border: none; padding: 0; }
QListWidget#Boards::item { padding: 11px 12px; border-radius: 8px; margin: 3px 0; }
QListWidget#Boards::item:hover { background: %(hover)s; }
QListWidget#Boards::item:selected { background: %(selection)s; color: %(accent)s; font-weight: 600; }
QListWidget#Cards { background: transparent; border: none; padding: 0; }
QListWidget#Checklist::item { padding: 6px; }
QTableWidget { background: %(background)s; alternate-background-color: %(hover)s; border: 1px solid %(border)s; border-radius: 8px; gridline-color: %(border)s; selection-background-color: %(selection)s; selection-color: %(selected_text)s; }
QHeaderView::section { background: %(hover)s; color: %(text)s; padding: 9px; border: none; border-bottom: 1px solid %(border)s; font-weight: 600; }
QTableWidget#KrisApprovalTable::item { padding: 4px 9px; border-bottom: 1px solid %(border)s; }
QTableWidget#KrisApprovalTable QHeaderView::section { padding: 8px 6px; font-size: 12px; }
QComboBox#KrisApprovalStatus { margin: 4px 2px; padding: 4px 3px; font-size: 12px; }
QComboBox#KrisApprovalStatus::drop-down { width: 21px; }
QComboBox#KrisApprovalStatus[tone="green"]:enabled { color: %(green_text)s; background: %(green_surface)s; }
QComboBox#KrisApprovalStatus[tone="yellow"]:enabled { color: %(yellow_text)s; background: %(yellow_surface)s; }
QComboBox#KrisApprovalStatus:focus { border-color: %(accent)s; }
QComboBox#KrisPlanAssignee[duplicate="true"] { color: %(red_text)s; background: %(red_surface)s; border-color: %(red_text)s; }
QPushButton#KrisDueDate { margin: 4px 2px; padding: 4px 3px; font-size: 12px; }
QTabWidget::pane { border: none; }
QTabBar::tab { padding: 10px 16px; min-width: 76px; min-height: 22px; font-weight: 600; color: %(muted)s; border-bottom: 2px solid transparent; }
QTabBar::tab:selected { color: %(selected_text)s; border-bottom: 2px solid %(accent)s; }
QTabWidget#ProjectSections::tab-bar { left: 20px; }
QTabBar#ProjectSectionTabs { font-weight: 600; outline: none; }
QTabBar#ProjectSectionTabs::tab { padding: 8px 15px; min-width: 32px; min-height: 22px; background: %(hover)s; border: 1px solid %(border)s; border-top-width: 2px; border-bottom-width: 2px; border-top-left-radius: 8px; border-top-right-radius: 8px; margin-right: 4px; }
QTabBar#ProjectSectionTabs::tab:selected { background: %(background)s; color: %(text)s; border-top-color: %(accent)s; }
QTabBar#ProjectSectionTabs::tab:focus { border-bottom-color: %(accent)s; }
QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { background: %(canvas)s; width: 14px; }
QScrollBar:horizontal { background: %(canvas)s; height: 14px; }
QScrollBar::handle { background: %(scroll)s; border-radius: 5px; min-height: 24px; min-width: 24px; }
QScrollBar::handle:pressed { background: %(selected_text)s; }
QScrollBar::handle:hover { background: %(accent)s; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QProgressBar { background: %(hover)s; border: 1px solid %(border)s; border-radius: 5px; text-align: center; }
QProgressBar::chunk { background: %(accent)s; border-radius: 2px; }
QTreeWidget { background: %(background)s; color: %(text)s; border: none; padding: 4px; }
QTreeWidget::branch:selected { background: %(selection)s; }
QTreeWidget::item { padding: 7px 4px; border-radius: 4px; }
QTreeWidget::item:selected { background: %(selection)s; color: %(accent)s; }
QTreeWidget#EmployeeDirectory {
  border: 1px solid %(border)s; border-radius: 9px; padding: 2px;
  background: %(background)s; alternate-background-color: %(properties)s;
}
QTreeWidget#EmployeeDirectory::item { padding: 5px 7px; }
QTreeWidget#EmployeeDirectory::item:selected { background: %(selection)s; color: %(selected_text)s; }
QTreeWidget#EmployeeDirectory QHeaderView::section {
  padding: 7px 8px; color: %(secondary)s; background: %(properties)s;
  border: none; border-bottom: 1px solid %(border)s;
}
QFrame#EmployeeEditor { background: %(properties)s; border: 1px solid %(border)s; border-radius: 9px; }
QTreeWidget#BugzillaGroups { background: transparent; padding: 0; }
QWidget#Header { background: %(background)s; border-bottom: 1px solid %(border)s; }
QSplitter::handle { background: %(border)s; }
QLabel#ChatHeading { font-size: 14px; font-weight: 600; padding: 8px 12px; border-bottom: 1px solid %(border)s; }
QWidget#BugDiscussion { background: %(properties)s; border: 1px solid %(border)s; border-radius: 10px; }
QTextBrowser#BugCommentTimeline { background: %(canvas)s; border: 1px solid %(border)s; border-radius: 8px; padding: 0; }
QWidget#side QLabel#appName { color: %(nav_strong)s; }
QLabel#BoardName { font-size: 28px; font-weight: 700; }
QLabel#Eyebrow { font-size: 11px; color: %(muted)s; letter-spacing: 1px; }
QPushButton#Profile { text-align: left; font-size: 12px; padding: 7px 8px; }
QPushButton#PrivateChatLauncher { padding: 0; }
QLabel#CountBadge { background: %(background)s; color: %(muted)s; border-radius: 6px; padding: 2px 6px; font-size: 11px; }
QComboBox#ViewSwitch { background: %(hover)s; border: none; padding: 7px 4px 7px 10px; }
QTextEdit#ChatTimeline { border: none; background: %(background)s; padding: 12px; }
QFrame#PrivateChatSidebar { background: %(properties)s; border-right: 1px solid %(border)s; }
QFrame#PrivateChatHeader { background: %(background)s; border-bottom: 1px solid %(border)s; }
QFrame#PrivateChatComposer { background: %(background)s; border-top: 1px solid %(border)s; }
QWidget#PrivateChatCanvas { background: %(canvas)s; }
QListWidget#PrivateChatPeers { border: 1px solid transparent; border-radius: 7px; padding: 0; background: transparent; }
QListWidget#PrivateChatPeers:focus { border-color: %(accent)s; }
QListWidget#PrivateChatPeers::item { margin: 2px 0; padding: 11px 10px; border-radius: 7px; }
QListWidget#PrivateChatPeers::item:hover { background: %(hover)s; }
QListWidget#PrivateChatPeers::item:selected { color: %(selected_text)s; background: %(selection)s; }
QFrame#PrivateChatBubble { background: %(background)s; border: 1px solid %(border)s; border-radius: 10px; }
QFrame#PrivateChatBubble[outgoing="true"] { background: %(selection)s; border-color: %(selection)s; border-bottom-right-radius: 3px; }
QFrame#PrivateChatBubble[outgoing="false"] { border-bottom-left-radius: 3px; }
QTextEdit#PrivateChatText { background: transparent; border: none; padding: 0; }
QToolButton#PrivateChatSticker { background: transparent; border: 1px solid transparent; border-radius: 5px; }
QToolButton#PrivateChatSticker:focus { border-color: %(accent)s; }
QTextEdit#BugReportComment { background: transparent; border: none; padding: 0; }
QFrame#BugReportSeparator { background: %(border)s; }
QLabel#PrivateChatTime { color: %(muted)s; font-size: 10px; }
QWidget#side { border-right: 1px solid %(nav_line)s; }
QWidget#Messenger { background: %(background)s; border: 1px solid %(border)s; border-radius: 12px; }
QCalendarWidget#DeadlineCalendar { background: %(background)s; border: 1px solid %(field_border)s; border-radius: 12px; padding: 8px; }
QCalendarWidget QWidget#qt_calendar_navigationbar { background: %(background)s; padding: 4px; }
QCalendarWidget QToolButton { color: %(text)s; background: transparent; border: none; border-radius: 8px; padding: 6px; min-height: 24px; font-weight: 600; }
QCalendarWidget QToolButton:hover { background: %(hover)s; }
QCalendarWidget QToolButton:pressed { background: %(selection)s; }
QCalendarWidget QToolButton:focus { background: %(selection)s; color: %(selected_text)s; }
QCalendarWidget QToolButton::menu-indicator { image: none; width: 0; }
QCalendarWidget QAbstractItemView { background: %(background)s; color: %(text)s; selection-background-color: %(accent)s; selection-color: %(on_accent)s; border: none; outline: none; font-size: 13px; }
QCalendarWidget QSpinBox { background: %(background)s; color: %(text)s; border: 1px solid %(accent)s; padding: 2px 4px; }
QCalendarWidget QMenu { background: %(background)s; color: %(text)s; border: 1px solid %(field_border)s; padding: 4px; }
QCalendarWidget QMenu::item { padding: 6px 12px; }
QCalendarWidget QMenu::item:selected { background: %(selection)s; color: %(selected_text)s; }
QToolTip { color: %(text)s; background: %(background)s; border: 1px solid %(border)s; padding: 6px; }
''' % t


def apply_theme(app, dark=False):
    TOKENS.update(DARK if dark else LIGHT)
    STICKERS[:] = STATUS_COLORS[dark]
    PRIORITIES.update(Низкий=(TOKENS['muted'], TOKENS['column']), Обычный=STICKERS[1],
                      Высокий=STICKERS[3], Срочный=STICKERS[0])
    palette = QPalette()
    roles = {'Window': 'canvas', 'WindowText': 'text', 'Base': 'background',
             'AlternateBase': 'hover', 'Text': 'text', 'Button': 'background',
             'ButtonText': 'text', 'Highlight': 'selection', 'HighlightedText': 'text',
             'ToolTipBase': 'background', 'ToolTipText': 'text', 'Link': 'accent'}
    for role, token in roles.items():
        palette.setColor(getattr(QPalette, role), QColor(TOKENS[token]))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor(TOKENS['muted']))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(TOKENS['muted']))
    app.setPalette(palette)
    app.setStyleSheet(stylesheet())
    for widget in app.topLevelWidgets():
        widget.update()
        from PyQt5.QtWidgets import QPushButton, QCalendarWidget
        for calendar in widget.findChildren(QCalendarWidget):
            if hasattr(calendar, 'refresh_palette'):
                calendar.refresh_palette()
        for control in widget.findChildren(QPushButton):
            if control.property('symbol'):
                control.setIcon(symbol_icon(control.property('symbol'), color=control.property('symbolColor')))
        if hasattr(widget, 'messenger'):
            widget.messenger.markup = None
            widget.messenger.render()
        if hasattr(widget, 'render_history'):
            widget.render_history()
            widget.render_comments()


def theme_settings():
    return QSettings('LocalKanban', 'Kanban')
