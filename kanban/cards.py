"""Compact task cards with semantic badges and optional inline details."""
import datetime as dt
from PyQt5.QtCore import (QEasingCurve, QPersistentModelIndex, QPointF, QRect, QRectF, QSize, Qt, QTimer,
                          QVariantAnimation, pyqtSignal)
from PyQt5.QtGui import QColor, QFont, QFontMetrics, QPainterPath, QPen, QTextDocument, QDrag
from PyQt5.QtWidgets import QStyledItemDelegate, QStyle, QApplication, QListWidget, QListWidgetItem
from .avatars import avatar_image
from .redmine import (APPROVAL_COLORS, CHECK_SHEET_FIELD, basis_number, issue_label, kris_coding_count, kris_coding_deadline,
                      kris_coding_lines, kris_progress_text, status_key)
from .theme import TOKENS, STICKERS, avatar_color, card_refresh_rect, paint_card_refresh, symbol_icon
from .bugzilla import reference_ids
from .presentation import date_text
from .widgets import configure_card_scrolling

EXPANDED_ROLE = Qt.UserRole + 1
TASK_NOTICE_ROLE = Qt.UserRole + 2
DETAILS_ROLE = Qt.UserRole + 3


DEPARTMENT_CHIPS_PER_ROW = 4
DEPARTMENT_PALETTE = {'red': 0, 'yellow': 3, 'green': 2}
BUG_CHIPS_PER_ROW = 4
CHIP_HEIGHT = 19
CHIP_GAP = 4
CHIP_PITCH = CHIP_HEIGHT + CHIP_GAP
CHIP_TEXT_INSET = 3
REFERENCE_LABEL_HEIGHT = 22
COMPACT_TI_HEIGHT = 38
TASK_NUMBER_HEIGHT = 18
BUG_ALERT_INTERVAL_MS = 650
CARD_TRANSITION_MS = 180


def bug_deadline_text(task):
    deadline = task.get('bug_deadline')
    return 'Срок по багам: ' + (date_text(deadline) if deadline else '—')


def uot_deadline_text(entry):
    deadline = entry.get('due_date')
    return 'УОТ • ' + (date_text(deadline) if deadline else '—')


def uot_deadline_tone(entry, today):
    if status_key(entry.get('status') or '') == 'выполнено':
        return 'green'
    try:
        deadline = dt.date.fromisoformat(entry.get('due_date') or '')
    except ValueError:
        return None
    if deadline < today:
        return 'red'
    if deadline == today:
        return 'yellow'
    return None


def bug_mismatch_text(number, value):
    return f'Баг #{number} привязан в Bugzilla к другому ТИ: {value}'


def chip_rows(values, per_row):
    return (len(values) + per_row - 1) // per_row


def chip_font(base_font):
    font = QFont(base_font)
    font.setPixelSize(11)
    return font


def basis_chip_layout(values, width, font):
    metrics = QFontMetrics(font)
    chips = []
    x = y = 0
    for value in values:
        text_width = metrics.horizontalAdvance(value) + 1
        span = min(width, text_width + 2 * CHIP_TEXT_INSET)
        if x and x + span > width:
            x = 0
            y += CHIP_PITCH
        chips.append((value, QRect(x, y, span, CHIP_HEIGHT), text_width))
        x += span + CHIP_GAP
    return chips, y + CHIP_PITCH if chips else 0


def redmine_title_font(base_font):
    font = QFont(base_font)
    font.setPixelSize(13)
    return font


def title_font(base_font):
    font = QFont(base_font)
    font.setPixelSize(15)
    font.setBold(True)
    return font


def title_extra_height(metrics):
    return max(0, metrics.height() + metrics.lineSpacing() + 6 - 38)


def card_height(task, metrics):
    return (124 + title_extra_height(metrics) + TASK_NUMBER_HEIGHT
            + (24 if task.get('labels') else 0) + (18 if task.get('board_name') else 0))


def details_document(task, width):
    document = QTextDocument()
    font = QFont(QApplication.font())
    font.setPixelSize(12)
    document.setDefaultFont(font)
    document.setDocumentMargin(0)
    document.setTextWidth(max(100, width))
    lines = [task.get('description') or 'Описание не добавлено']
    names = task.get('assignee_names') or task.get('assignees', [])
    lines.append('Участники: ' + (', '.join(names) or 'не назначены'))
    checks = task.get('checklist', [])
    if checks:
        lines.append('Чек-лист:')
        lines.extend(('Готово: ' if c['done'] else 'Осталось: ') + c['text'] for c in checks)
    document.setPlainText('\n\n'.join(lines))
    return document


class CardDelegate(QStyledItemDelegate):
    def basis_layout(self, task, option):
        cards = self.parent()
        width = (cards.maximumViewportSize().width() - cards.verticalScrollBar().sizeHint().width()
                 - 2 * cards.spacing() - 28)
        values = task['issue_references'].get('basis', [])
        return basis_chip_layout(values, max(2 * CHIP_TEXT_INSET + 1, width), chip_font(option.font))

    def linked_fact(self, task, option, point):
        card = option.rect.adjusted(2, 2, -2, -5)
        x, width = card.left()+12, card.width()-24
        title_height = 2*QFontMetrics(redmine_title_font(option.font)).lineSpacing()+2
        y = card.top()+9+23+title_height-1+6
        basis, height = self.basis_layout(task, option)
        if basis:
            y += REFERENCE_LABEL_HEIGHT
            for value, rect, _ in basis:
                if basis_number(value) and rect.translated(x, y).contains(point):
                    return 'basis', basis_number(value)
        values = task['issue_references'].get('bugs', []) + task.get('unlinked_bugs', [])
        if task.get('show_ti_details', True) and values:
            y += height + REFERENCE_LABEL_HEIGHT
            span = (width - CHIP_GAP*(BUG_CHIPS_PER_ROW-1))//BUG_CHIPS_PER_ROW
            for index, value in enumerate(values):
                row, column = divmod(index, BUG_CHIPS_PER_ROW)
                rect = QRect(x+column*(span+CHIP_GAP), y+row*CHIP_PITCH, span, CHIP_HEIGHT)
                numbers = reference_ids(value)
                if len(numbers) == 1 and rect.contains(point):
                    return 'bug', next(iter(numbers))
        return None

    def sizeHint(self, option, index):
        cards = self.parent()
        if cards.is_animating_card(index):
            return QSize(cards.animated_card_width, cards.animated_card_height)
        return self.natural_size(option, index)

    def natural_size(self, option, index):
        task = index.data(Qt.UserRole) or {}
        if task.get('redmine_id'):
            if self.parent().redmine_is_compact(task):
                return QSize(292, COMPACT_TI_HEIGHT)
            detailed = task.get('show_ti_details', True)
            rows = chip_rows(task['approvals'], DEPARTMENT_CHIPS_PER_ROW) if detailed else 0
            approval_height = rows * CHIP_PITCH
            _, basis_height = self.basis_layout(task, option)
            reference_height = REFERENCE_LABEL_HEIGHT + basis_height if basis_height else 0
            if detailed:
                bugs = task['issue_references'].get('bugs', []) + task.get('unlinked_bugs', [])
                if bugs:
                    reference_height += REFERENCE_LABEL_HEIGHT + chip_rows(bugs, BUG_CHIPS_PER_ROW) * CHIP_PITCH
            title_height = 2 * QFontMetrics(redmine_title_font(option.font)).lineSpacing()
            coding_height = len(kris_coding_lines(task.get('kris_progress'))) * CHIP_PITCH
            deadline_height = (1 + len(task.get('uot_tasks', ()))) * CHIP_PITCH
            return QSize(222, 76 + title_height + reference_height + approval_height + coding_height + deadline_height)
        height = card_height(task, QFontMetrics(title_font(option.font)))
        if index.data(EXPANDED_ROLE):
            width = max(220, self.parent().viewport().width() - 32)
            height += min(260, int(details_document(index.data(DETAILS_ROLE) or task, width).size().height()) + 24)
        return QSize(292, height)

    @staticmethod
    def disclosure_rect(rect, height):
        return QRect(rect.right()-30, rect.y()+height-32, 26, 26)

    @staticmethod
    def ti_disclosure_rect(rect):
        return QRect(rect.right()-37, rect.top()+4, 26, 26)

    def paint(self, p, option, index):
        t = index.data(Qt.UserRole)
        if not t:
            return super().paint(p, option, index)
        if t.get('redmine_id'):
            self.paint_redmine(p, option, t, collapsing=self.parent().is_collapsing_card(index))
            return
        p.save()
        p.setRenderHint(p.Antialiasing)
        box = option.rect.adjusted(2, 2, -2, -5)
        selected = bool(option.state & QStyle.State_Selected)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(20, 25, 40, 16))
        p.drawRoundedRect(box.translated(0, 1), 8, 8)
        notices = index.data(TASK_NOTICE_ROLE) or 0
        border = 'accent' if selected or option.state & QStyle.State_HasFocus else 'border'
        p.setPen(QPen(QColor(TOKENS[border]), 2 if notices else 1))
        p.setBrush(QColor(TOKENS['background']))
        p.drawRoundedRect(box, 8, 8)
        p.setClipRect(box)
        x, y, w = box.x()+10, box.y()+8, box.width()-20

        def font(px=12, bold=False):
            f = QFont(option.font)
            f.setPixelSize(px)
            f.setBold(bold)
            p.setFont(f)

        done = bool(t.get('completed_at'))
        read_only = t.get('read_only', False)
        heading = title_font(option.font)
        heading.setStrikeOut(done)
        p.setFont(heading)
        metrics = p.fontMetrics()
        height = card_height(t, metrics)
        p.setPen(QPen(QColor(TOKENS['muted']), 1))
        p.setBrush(Qt.NoBrush)
        if not read_only:
            p.drawEllipse(QRectF(x, y+3, 12, 12))
            if done:
                p.drawPolyline(QPointF(x+3, y+9), QPointF(x+5, y+11), QPointF(x+10, y+6))
        p.setPen(QColor(TOKENS['muted'] if done else TOKENS['text']))
        inset = 0 if read_only else 20
        title_width = w - inset - 4 - (34 if notices else 0)
        words = t['title'].split(); lines = []
        while words and len(lines) < 2:
            line = words.pop(0)
            if len(lines) == 1:
                line = ' '.join([line]+words); words = []
            else:
                while words and metrics.horizontalAdvance(line+' '+words[0]) < title_width:
                    line += ' '+words.pop(0)
            lines.append(metrics.elidedText(line, Qt.ElideRight, title_width))
        for i, line in enumerate(lines):
            p.drawText(QRect(x+inset, y+i*metrics.lineSpacing(), title_width, metrics.height()), Qt.AlignTop, line)
        if notices:
            badge_rect = QRect(x+w-30, y, 30, 18)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(TOKENS['accent']))
            p.drawRoundedRect(badge_rect, 9, 9)
            p.setPen(QColor(TOKENS['on_accent']))
            font(10, True)
            p.drawText(badge_rect, Qt.AlignCenter, '99+' if notices > 99 else str(notices))
        number_top = y + metrics.lineSpacing() + metrics.height() + 3
        y += title_extra_height(metrics) + TASK_NUMBER_HEIGHT
        font(11)
        cursor = x+inset
        names = t.get('assignee_names') or t.get('assignees', [])
        badge_right = x+w

        def badge(text, fg, bg, kind=None):
            nonlocal cursor
            icon_width = 15 if kind else 0
            width = min(p.fontMetrics().horizontalAdvance(text)+12+icon_width, badge_right-cursor)
            if width < 34:
                return
            r = QRect(cursor, y+38, width, 20)
            p.setPen(Qt.NoPen); p.setBrush(QColor(bg)); p.drawRoundedRect(r, 4, 4)
            if kind:
                p.setPen(QPen(QColor(fg), 1)); p.setBrush(QColor(fg))
                if kind == 'priority':
                    for i in range(3):
                        p.drawRoundedRect(QRectF(cursor+5+i*3, y+51-i*3, 2, 4+i*3), 1, 1)
                else:
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(QRectF(cursor+5, y+43, 9, 9), 2, 2)
                    p.drawLine(cursor+5, y+46, cursor+14, y+46)
            p.setPen(QColor(fg))
            p.drawText(r.adjusted(6+icon_width, 0, -5, 0), Qt.AlignVCenter,
                       p.fontMetrics().elidedText(text, Qt.ElideRight, width-11-icon_width))
            cursor += width+5

        priority = t.get('priority', 'Обычный')
        fg, bg = {'Низкий': STICKERS[2], 'Высокий': STICKERS[3], 'Срочный': STICKERS[0]}.get(
            priority, (TOKENS['secondary'], TOKENS['hover']))
        due = t.get('due_date')
        if due:
            date = dt.date.fromisoformat(due)
            month = ('янв','фев','мар','апр','май','июн','июл','авг','сен','окт','ноя','дек')[date.month-1]
            late = due < dt.date.today().isoformat() and not done
            badge('{} {}'.format(date.day,month), *(STICKERS[0] if late else (TOKENS['secondary'],TOKENS['hover'])), kind='date')
        else:
            badge('Без срока', TOKENS['secondary'], TOKENS['hover'], kind='date')
        if priority:
            badge(priority, fg, bg, 'priority')
        p.setPen(QColor(TOKENS['muted']))
        p.drawText(QRect(x+inset, number_top, w-inset, TASK_NUMBER_HEIGHT), Qt.AlignVCenter,
                   '#{}'.format(t.get('number', '')))
        avatars = t.get('avatars', {})
        logins = t.get('assignees', [])
        for i,name in enumerate(names[:2]):
            r = QRect(x+inset+i*22, y+61, 18, 18)
            overflow = i == 1 and len(names) > 2
            data = avatars.get(logins[i]) if not overflow and i < len(logins) else None
            if data:
                image = avatar_image(data)
                if not image.isNull():
                    p.drawImage(r, image)
                    continue
            p.setPen(Qt.NoPen);p.setBrush(QColor(avatar_color(name)));p.drawEllipse(r)
            p.setPen(Qt.white);font(9,True)
            initials = ('+' + str(len(names)-1)) if overflow else ''.join(part[0] for part in name.split()[:2]).upper()
            p.drawText(r,Qt.AlignCenter,initials)
        font(11)
        name_x = x+inset+min(2, len(names))*22
        name_width = x+w-name_x
        p.setPen(QColor(TOKENS['secondary']))
        p.drawText(QRect(name_x, y+61, name_width, 18), Qt.AlignVCenter,
                   p.fontMetrics().elidedText(', '.join(names) or 'Без исполнителя', Qt.ElideRight, name_width))
        font(10)
        if t.get('labels'):
            cursor=x+20
            for label in t['labels']:
                width=min(110,p.fontMetrics().horizontalAdvance(label)+16,x+w-cursor)
                if width<24:break
                r=QRect(cursor,y+83,width,18)
                p.setPen(Qt.NoPen);p.setBrush(QColor(TOKENS['hover']));p.drawRoundedRect(r,4,4)
                p.setPen(QColor(TOKENS['secondary']))
                p.drawText(r.adjusted(6,0,-6,0),Qt.AlignVCenter,p.fontMetrics().elidedText(label,Qt.ElideRight,width-12))
                cursor+=width+4
        if t.get('board_name'):
            p.setPen(QColor(TOKENS['secondary']))
            board_y = y + (105 if t.get('labels') else 81)
            p.drawText(QRect(x+20, board_y, w-20, 17), Qt.AlignVCenter,
                       p.fontMetrics().elidedText(t['board_name'], Qt.ElideRight, w-20))
        footer=option.rect.y()+height-25
        total, checked = t.get('check_total', 0), t.get('check_done', 0)
        unread = t.get('unread_count', 0)
        p.setPen(QColor(TOKENS['border']))
        p.drawLine(x, footer-2, x+w, footer-2)
        font(10)
        p.setPen(QColor(TOKENS['muted']))
        if read_only:
            status = p.fontMetrics().elidedText(t['status'] or 'Без статуса', Qt.ElideRight, w)
            p.drawText(QRect(x, footer, w, 20), Qt.AlignVCenter, status)
            p.restore()
            return
        cursor = x
        arrow = self.disclosure_rect(option.rect, height)
        for name, value in (('chat', t.get('comment_count', 0)), ('clip', t.get('attachment_count', 0)),
                            ('task', '{}/{}'.format(checked, total))):
            value = str(value)
            span = min(p.fontMetrics().horizontalAdvance(value) + 2, arrow.left() - cursor - 19)
            if span <= 0:
                break
            symbol_icon(name).paint(p, QRect(cursor, footer+4, 13, 13))
            value = p.fontMetrics().elidedText(value, Qt.ElideRight, span)
            p.drawText(QRect(cursor+15, footer, span, 20), Qt.AlignVCenter, value)
            cursor += span+22
        if unread and x+w-cursor >= 76:
            p.setPen(QColor(TOKENS['selected_text']))
            p.drawText(QRect(cursor, footer, 52, 20), Qt.AlignVCenter, 'Новые')
        expanded=bool(index.data(EXPANDED_ROLE))
        p.setPen(QPen(QColor(TOKENS['muted']),1.5));p.setBrush(Qt.NoBrush)
        cx,cy=arrow.center().x(),arrow.center().y()
        p.drawPolyline(QPointF(cx-4,cy+(2 if expanded else -2)),QPointF(cx,cy+(-2 if expanded else 2)),QPointF(cx+4,cy+(2 if expanded else -2)))
        top = option.rect.y() + height
        if (expanded or self.parent().is_collapsing_card(index)) and box.bottom() > top + 8:
            p.setPen(QPen(QColor(TOKENS['border']),1));p.drawLine(x,top-4,x+w,top-4)
            details = index.data(DETAILS_ROLE)
            doc = details_document(details or dict(t, description='Загрузка подробностей…'), w)
            doc.setDefaultStyleSheet('body { color: '+TOKENS['text']+'; }')
            p.translate(x,top+4)
            context=doc.documentLayout().PaintContext();context.palette.setColor(context.palette.Text,QColor(TOKENS['text']))
            p.setClipRect(QRectF(0,0,w,box.bottom()-top-8), Qt.IntersectClip);doc.documentLayout().draw(p,context)
        p.restore()


    def paint_redmine(self, painter, option, task, *, collapsing=False):
        painter.save()
        painter.setRenderHint(painter.Antialiasing)
        card = option.rect.adjusted(2, 2, -2, -5)
        active = option.state & (QStyle.State_Selected | QStyle.State_HasFocus)
        painter.setPen(QColor(TOKENS['accent' if active else 'border']))
        painter.setBrush(QColor(TOKENS['background']))
        painter.drawRoundedRect(card, 9, 9)
        painter.setClipRect(card)
        x, y, width = card.left()+12, card.top()+9, card.width()-24

        def text(caption, left, top, span, height=19, bold=False, color='muted', align=Qt.AlignLeft):
            font = QFont(option.font)
            font.setPixelSize(12 if not bold else 13)
            font.setBold(bold)
            painter.setFont(font)
            painter.setPen(QColor(TOKENS[color]))
            painter.drawText(QRect(left, top, span, height), align | Qt.AlignVCenter,
                             painter.fontMetrics().elidedText(caption, Qt.ElideRight, span))

        def chip(caption, rect, palette=None, text_width=None, elide=Qt.ElideRight):
            foreground, background = palette or (TOKENS['secondary'], TOKENS['hover'])
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(background))
            painter.drawRoundedRect(rect, 4, 4)
            painter.setFont(chip_font(option.font))
            painter.setPen(QColor(foreground))
            inset = CHIP_TEXT_INSET
            label_rect = rect.adjusted(inset, 0, -inset, 0)
            if text_width is None:
                caption = painter.fontMetrics().elidedText(caption, elide, label_rect.width())
            elif text_width > label_rect.width():
                painter.save()
                painter.translate(label_rect.topLeft())
                painter.scale(label_rect.width() / text_width, 1)
                painter.drawText(QRect(0, 0, text_width, label_rect.height()), Qt.AlignCenter | Qt.TextSingleLine, caption)
                painter.restore()
                return
            painter.drawText(label_rect, Qt.AlignCenter | Qt.TextSingleLine, caption)

        progress = task.get('kris_progress')
        coding_metrics = QFontMetrics(chip_font(option.font))

        def coding_width(caption, available):
            return min(available, coding_metrics.horizontalAdvance(caption) + 2 * CHIP_TEXT_INSET + 4)

        label = issue_label(task['tracker_name'], task['redmine_id'], progress, references=task['issue_references'])
        answer = task['issue_references'].get('check_sheet')
        dot_color = {'Да': 'success', 'Нет': 'danger'}.get(answer)

        def heading(top, span):
            diameter, gap = 8, 6
            offset = diameter + gap if dot_color else 0
            if dot_color:
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(TOKENS[dot_color]))
                painter.drawEllipse(QRect(x, top + (19 - diameter) // 2, diameter, diameter))
            text(label, x + offset, top, max(0, span - offset), bold=True, color='text')

        collapsible = self.parent().redmine_can_collapse(task)
        compact = self.parent().redmine_is_compact(task)
        collapse_width = 28 if collapsible else 0
        control_width = collapse_width + 28
        if not task.get('archived'):
            paint_card_refresh(painter, card_refresh_rect(option.rect, collapse_width))
        else:
            control_width = collapse_width
        if collapsible:
            control = self.ti_disclosure_rect(option.rect)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(TOKENS['hover']))
            painter.drawRoundedRect(control, 5, 5)
            painter.setPen(QPen(QColor(TOKENS['secondary']), 1.5))
            cx, cy = control.center().x(), control.center().y()
            direction = 1 if compact else -1
            painter.drawPolyline(QPointF(cx-4, cy-2*direction), QPointF(cx, cy+2*direction),
                                 QPointF(cx+4, cy-2*direction))
        if compact and not collapsing:
            deadline = kris_coding_deadline(progress)
            deadline_width = coding_width(deadline, max(0, width-control_width)//2) if deadline else 0
            text(task['title'], x, y-2, width-control_width-deadline_width-(4 if deadline_width else 0),
                 bold=True, color='text')
            if deadline:
                chip(deadline, QRect(x+width-control_width-deadline_width, y-2, deadline_width, CHIP_HEIGHT),
                     palette=STICKERS[DEPARTMENT_PALETTE['yellow']])
            painter.restore()
            return
        responsible = task['issue_references'].get('ti_responsible', [])
        initials = ', '.join(person['initials'] for person in responsible) or '—'
        badge_width = max(26, min(62, 12 + QFontMetrics(chip_font(option.font)).horizontalAdvance(initials)))
        heading(y, width-badge_width-8-control_width)
        chip(initials, QRect(x+width-badge_width-control_width, y, badge_width, CHIP_HEIGHT))
        painter.setFont(redmine_title_font(option.font))
        painter.setPen(QColor(TOKENS['text']))
        title_rect = QRect(x, y+23, width, 2*painter.fontMetrics().lineSpacing()+2)
        painter.drawText(title_rect, Qt.AlignTop | Qt.TextWordWrap, ' '.join(task['title'].split()))
        y = title_rect.bottom()+6
        basis_chips, basis_height = self.basis_layout(task, option)
        statuses = task['issue_references'].get('basis_statuses', {})
        if basis_chips:
            text('Основание', x, y, width)
            y += REFERENCE_LABEL_HEIGHT
        for value, rect, text_width in basis_chips:
            status = statuses.get(value)
            palette = STICKERS[DEPARTMENT_PALETTE['green' if status_key(status) == 'ти утверждено' else 'red']] if status else None
            chip(value, rect.translated(x, y), palette=palette, text_width=text_width)
        y += basis_height
        if task.get('show_ti_details', True):
            unlinked_bugs = task.get('unlinked_bugs', [])
            bugs = task['issue_references'].get('bugs', []) + unlinked_bugs
            if bugs:
                text('Баги', x, y, width)
                y += REFERENCE_LABEL_HEIGHT
            span = (width - CHIP_GAP * (BUG_CHIPS_PER_ROW - 1)) // BUG_CHIPS_PER_ROW
            palettes = dict.fromkeys(task.get('linked_bugs', ()), STICKERS[2])
            palettes.update(dict.fromkeys(unlinked_bugs, STICKERS[0]))
            mismatches = task.get('mismatched_bugs', {})
            for index, value in enumerate(bugs):
                row, column = divmod(index, BUG_CHIPS_PER_ROW)
                palette = palettes.get(value)
                if mismatches and reference_ids(value) & mismatches.keys():
                    palette = STICKERS[0] if self.parent().bug_alert_phase else None
                chip(value, QRect(x+column*(span+CHIP_GAP), y+row*CHIP_PITCH, span, CHIP_HEIGHT),
                     palette=palette)
            y += chip_rows(bugs, BUG_CHIPS_PER_ROW) * CHIP_PITCH
            if task['approvals']:
                span = (width - 4*(DEPARTMENT_CHIPS_PER_ROW-1)) // DEPARTMENT_CHIPS_PER_ROW
                for index, approval in enumerate(task['approvals']):
                    row, column = divmod(index, DEPARTMENT_CHIPS_PER_ROW)
                    palette = STICKERS[DEPARTMENT_PALETTE[APPROVAL_COLORS[status_key(approval['status'])]]]
                    chip(approval['department'], QRect(x+column*(span+4), y+row*CHIP_PITCH, span, CHIP_HEIGHT),
                         palette=palette)
                y += chip_rows(task['approvals'], DEPARTMENT_CHIPS_PER_ROW)*CHIP_PITCH
        deadline = bug_deadline_text(task)
        tone = task.get('bug_deadline_tone')
        palette = STICKERS[DEPARTMENT_PALETTE[tone]] if tone in DEPARTMENT_PALETTE else None
        chip(deadline, QRect(x, y, coding_width(deadline, width), CHIP_HEIGHT), palette=palette)
        y += CHIP_PITCH
        today = dt.date.today()
        for entry in task.get('uot_tasks', ()):
            line = uot_deadline_text(entry)
            tone = uot_deadline_tone(entry, today)
            palette = STICKERS[DEPARTMENT_PALETTE[tone]] if tone else None
            chip(line, QRect(x, y, coding_width(line, width), CHIP_HEIGHT), palette=palette)
            y += CHIP_PITCH
        text('КРИС ТИ', x, y, width-106)
        text(kris_progress_text(progress), x+width-100, y, 100, align=Qt.AlignRight)
        track = QRectF(x, y+19, width, 5)
        outline = QPainterPath()
        outline.addRoundedRect(track, 2.5, 2.5)
        painter.fillPath(outline, QColor(TOKENS['column']))
        if progress and progress['total']:
            unit = width / progress['total']
            completed = unit * progress['done']
            coding = unit * kris_coding_count(progress)
            painter.save()
            painter.setClipPath(outline, Qt.IntersectClip)
            painter.fillRect(QRectF(x, track.y(), completed, track.height()), QColor(TOKENS['progress_done']))
            painter.fillRect(QRectF(x+completed, track.y(), coding, track.height()), QColor(TOKENS['progress_coding']))
            painter.restore()
        footer = y+28
        for line in kris_coding_lines(progress):
            chip(line, QRect(x, footer, coding_width(line, width), CHIP_HEIGHT),
                 palette=STICKERS[3], elide=Qt.ElideMiddle)
            footer += CHIP_PITCH
        painter.restore()


class Cards(QListWidget):
    moved = pyqtSignal(int, int, object)
    dragging = pyqtSignal(bool)
    details_requested = pyqtSignal(object)
    redmine_refresh_requested = pyqtSignal(object)
    redmine_relation_requested = pyqtSignal(str, str, object)
    def __init__(self, column_id, expanded_ids=None, *, expanded_ti_ids=None):
        super().__init__()
        self.column_id = column_id
        self.expanded_ids = expanded_ids if expanded_ids is not None else set()
        self.expanded_ti_ids = expanded_ti_ids
        self.animated_card = QPersistentModelIndex()
        self.animated_card_width = 0
        self.animated_card_height = 0
        self.collapsing_card = False
        self.card_stack_without_animation = 0
        self.card_transition = QVariantAnimation(self)
        self.card_transition.setDuration(CARD_TRANSITION_MS)
        self.card_transition.setEasingCurve(QEasingCurve.InOutCubic)
        self.card_transition.valueChanged.connect(self.resize_animated_card)
        self.card_transition.finished.connect(self.finish_card_transition)
        self.bug_alert_phase = True
        self.bug_alert_timer = QTimer(self)
        self.bug_alert_timer.setInterval(BUG_ALERT_INTERVAL_MS)
        self.bug_alert_timer.timeout.connect(self.blink_bug_alerts)
        self.setObjectName('Cards')
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setItemDelegate(CardDelegate(self))
        self.setResizeMode(QListWidget.Adjust)
        configure_card_scrolling(self)
        self.setMouseTracking(True)
        self.setDragDropMode(QListWidget.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setSelectionMode(QListWidget.SingleSelection)
        self.setSpacing(4)
        self.setWordWrap(True)
        self.setMinimumWidth(220)
        self.setAccessibleName('Задачи колонки')
        self.setFixedHeight(40)
    def card_stack_height(self):
        option = self.viewOptions()
        return sum(self.itemDelegate().sizeHint(option, self.model().index(i, 0)).height() + self.spacing()*2
                   for i in range(self.count())) + 8

    def update_card_height(self):
        height = self.card_stack_height()
        if self.animated_card.isValid():
            self.card_stack_without_animation = height - self.animated_card_height
        self.setFixedHeight(min(650, max(40, height)))

    def is_animating_card(self, index):
        return self.animated_card.isValid() and self.animated_card == index

    def is_collapsing_card(self, index):
        return self.collapsing_card and self.is_animating_card(index)

    def stop_card_transition(self):
        self.card_transition.stop()
        self.animated_card = QPersistentModelIndex()
        self.collapsing_card = False

    def finish_card_transition(self):
        self.stop_card_transition()
        self.relayout_card_transition(self.card_stack_height())

    def relayout_card_transition(self, height):
        bar = self.verticalScrollBar()
        position = bar.value()
        self.setFixedHeight(min(650, max(40, height)))
        self.doItemsLayout()
        bar.setValue(position)
        self.viewport().update()

    def resize_animated_card(self, height):
        if not self.animated_card.isValid():
            return
        self.animated_card_height = int(height)
        self.relayout_card_transition(self.card_stack_without_animation + self.animated_card_height)

    def animate_card_height(self, item, start):
        self.stop_card_transition()
        index = self.indexFromItem(item)
        target = self.itemDelegate().natural_size(self.viewOptions(), index)
        end = target.height()
        if not self.isVisible() or start <= 0 or start == end:
            self.finish_card_transition()
            return
        self.card_stack_without_animation = self.card_stack_height() - end
        self.card_transition.setStartValue(start)
        self.card_transition.setEndValue(end)
        self.animated_card_width = target.width()
        self.animated_card = QPersistentModelIndex(index)
        self.collapsing_card = start > end
        self.resize_animated_card(start)
        self.card_transition.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.count() and event.size().width() != event.oldSize().width():
            self.stop_card_transition()
            self.doItemsLayout()
            self.update_card_height()

    def showEvent(self, event):
        super().showEvent(event)
        self.update_bug_alerts()

    def hideEvent(self, event):
        self.bug_alert_timer.stop()
        self.bug_alert_phase = True
        if self.animated_card.isValid():
            self.finish_card_transition()
        super().hideEvent(event)

    def update_bug_alerts(self):
        for row in range(self.count()) if self.isVisible() else ():
            task = self.item(row).data(Qt.UserRole)
            if task.get('mismatched_bugs') and task.get('show_ti_details', True) and not self.redmine_is_compact(task):
                if not self.bug_alert_timer.isActive():
                    self.bug_alert_timer.start()
                return
        self.bug_alert_timer.stop()
        self.bug_alert_phase = True

    def blink_bug_alerts(self):
        self.bug_alert_phase = not self.bug_alert_phase
        self.viewport().update()

    def redmine_can_collapse(self, task):
        return self.expanded_ti_ids is not None and bool(task.get('redmine_id'))

    def redmine_is_compact(self, task):
        return self.redmine_can_collapse(task) and (task['board_id'], task['redmine_id']) not in self.expanded_ti_ids

    def toggle_details(self, item):
        task = item.data(Qt.UserRole)
        start = self.visualItemRect(item).height()
        if task.get('redmine_id'):
            if not self.redmine_can_collapse(task):
                self.itemClicked.emit(item)
                return
            key = task['board_id'], task['redmine_id']
            if key in self.expanded_ti_ids:
                self.expanded_ti_ids.remove(key)
            else:
                self.expanded_ti_ids.add(key)
            set_card_notice(item, item.data(TASK_NOTICE_ROLE) or 0)
            self.animate_card_height(item, start)
            self.update_bug_alerts()
            self.viewport().update()
            return
        expanded = not item.data(EXPANDED_ROLE)
        item.setData(EXPANDED_ROLE, expanded)
        item.setData(Qt.AccessibleDescriptionRole, 'Подробности раскрыты. Пробел — свернуть.' if expanded else 'Пробел — раскрыть подробности.')
        tid = item.data(Qt.UserRole)['id']
        if expanded:
            self.expanded_ids.add(tid)
            if item.data(DETAILS_ROLE) is None:
                self.details_requested.emit(item)
        else:
            self.expanded_ids.discard(tid)
            details = item.data(DETAILS_ROLE)
            if details and details.get('details_error'):
                item.setData(DETAILS_ROLE, None)
        self.animate_card_height(item, start)

    def mouseReleaseEvent(self, event):
        item = self.itemAt(event.pos())
        if item and event.button() == Qt.LeftButton:
            task = item.data(Qt.UserRole)
            offset = 28 if self.redmine_can_collapse(task) else 0
            if (task.get('redmine_id') and not task.get('archived')
                    and card_refresh_rect(self.visualItemRect(item), offset).contains(event.pos())):
                self.redmine_refresh_requested.emit(task)
                event.accept()
                return
            if self.redmine_can_collapse(task) and CardDelegate.ti_disclosure_rect(self.visualItemRect(item)).contains(event.pos()):
                self.toggle_details(item)
                event.accept()
                return
            if task.get('redmine_id') and not self.redmine_is_compact(task):
                option = self.viewOptions()
                option.rect = self.visualItemRect(item)
                relation = self.itemDelegate().linked_fact(task, option, event.pos())
                if relation:
                    self.redmine_relation_requested.emit(*relation, task)
                    event.accept()
                    return
            metrics = QFontMetrics(title_font(self.viewOptions().font))
            if not task.get('redmine_id') and CardDelegate.disclosure_rect(self.visualItemRect(item), card_height(task, metrics)).contains(event.pos()):
                self.toggle_details(item)
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        item = self.currentItem()
        if item and event.key() == Qt.Key_R and event.modifiers() == Qt.ControlModifier:
            task = item.data(Qt.UserRole)
            if task.get('redmine_id') and not task.get('archived'):
                self.redmine_refresh_requested.emit(task)
                event.accept()
                return
        if self.currentItem() and event.key() == Qt.Key_Space:
            self.toggle_details(self.currentItem())
            event.accept()
            return
        if self.currentItem() and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.itemClicked.emit(self.currentItem())
            event.accept()
            return
        super().keyPressEvent(event)

    def startDrag(self, supported_actions):
        if not self.selectedIndexes() or self.currentItem().data(Qt.UserRole).get('redmine_id'):
            return
        self.dragging.emit(True)
        try:
            drag = QDrag(self)
            drag.setMimeData(self.model().mimeData(self.selectedIndexes()))
            drag.exec_(Qt.MoveAction, Qt.MoveAction)
        finally:
            self.dragging.emit(False)

    def dropEvent(self, event):
        source = event.source()
        if not isinstance(source, Cards) or not source.currentItem():
            event.ignore()
            return
        task = source.currentItem().data(Qt.UserRole)
        index = self.indexAt(event.pos()).row()
        before_id = self.item(index).data(Qt.UserRole)['id'] if index >= 0 else None
        self.moved.emit(task['id'], self.column_id, before_id)
        event.acceptProposedAction()




def set_card_notice(item, count):
    item.setData(TASK_NOTICE_ROLE, count)
    summary = item.text()
    if count:
        summary += '\nНепрочитанных уведомлений: {}'.format(count)
    hint = 'Пробел — подробности, Enter — открыть задачу'
    task = item.data(Qt.UserRole)
    if task.get('read_only'):
        hint = 'Enter — открыть задачу'
        item.setData(Qt.AccessibleDescriptionRole, hint)
    cards = item.listWidget()
    if task.get('redmine_id') and isinstance(cards, Cards):
        if cards.redmine_is_compact(task):
            progress = task.get('kris_progress')
            label = issue_label(task['tracker_name'], task['redmine_id'], progress, references=task['issue_references'])
            summary = '\n'.join([label, task['title'], *kris_coding_lines(progress)])
            hint = 'Пробел — развернуть карточку, Enter — открыть задачу'
        elif cards.redmine_can_collapse(task):
            hint = 'Пробел — свернуть карточку, Enter — открыть задачу'
        if not task.get('archived'):
            hint += ', Ctrl+R — обновить карточку'
        item.setData(Qt.AccessibleDescriptionRole, hint)
    if task.get('redmine_id'):
        answer = task['issue_references'].get('check_sheet')
        if answer:
            summary += f'\n{CHECK_SHEET_FIELD} {answer}'
    item.setData(Qt.AccessibleTextRole, summary)
    item.setToolTip(summary + '\n' + hint)


def set_card_data(item, task, count):
    item.setData(Qt.UserRole, task)
    if task.get('redmine_id'):
        progress = task.get('kris_progress')
        summary = '{} #{} · Redmine\n{}\n{}'.format(
            issue_label(task['tracker_name'], task['redmine_id'], progress, references=task['issue_references']),
            task['redmine_id'], task['title'], task['status'])
        responsible = task['issue_references'].get('ti_responsible', [])
        if responsible:
            summary += '\nОтветственный за выпуск ТИ: ' + ', '.join(person['name'] for person in responsible)
        for label, key in (('Основание', 'basis'), ('Баги', 'bugs')):
            if key == 'bugs' and not task.get('show_ti_details', True):
                continue
            values = task['issue_references'].get(key, [])
            summary += '\n{}: {}'.format(label, ', '.join(values)) if values else '\n' + label + ' —'
        if task.get('show_ti_details', True) and task.get('unlinked_bugs'):
            summary += '\nНепривязанные баги: ' + ', '.join(task['unlinked_bugs'])
        for number, status in task['issue_references'].get('basis_statuses', {}).items():
            summary += '\n{}: {}'.format(number, status or 'Задача не найдена')
        summary += '\n' + bug_deadline_text(task)
        for entry in task.get('uot_tasks', ()):
            summary += '\n' + uot_deadline_text(entry)
        if task.get('show_ti_details', True):
            for number, value in sorted(task.get('mismatched_bugs', {}).items(), key=lambda entry: int(entry[0])):
                summary += '\n' + bug_mismatch_text(number, value)
        summary += '\nКРИС ТИ: {}'.format(kris_progress_text(progress))
        coding = kris_coding_count(progress)
        if coding:
            summary += '\nВ кодировании: {}/{}'.format(coding, progress['total'])
        summary += '\n'
        summary += '\n'.join([*kris_coding_lines(progress), 'Приложения —'])
        if task.get('show_ti_details', True) and task['approvals']:
            summary += '\n' + ', '.join(
                '{}: {}'.format(entry['department'], entry['status']) for entry in task['approvals'])
        item.setText(summary)
        set_card_notice(item, count)
        return
    names = ', '.join(task['assignee_names']) or 'Без исполнителя'
    due = task['due_date']
    overdue = due and due < dt.date.today().isoformat() and not task['completed_at']
    read_only = task.get('read_only')
    if read_only and due:
        due = dt.date.fromisoformat(due).strftime('%d.%m.%Y')
    summary = '{}{} {}\n{}\n{}: {}'.format(
        '#' if read_only else '№', task['number'], task['title'], names,
        'Просрочено' if overdue else 'Срок', due or 'не задан')
    if task['priority']:
        summary += ' · ' + task['priority']
    if read_only:
        summary += '\n' + (task['status'] or 'Без статуса')
        if kind := task.get('kind'):
            summary += '\n' + kind
        if start := task.get('start_date'):
            summary += '\nНачало: ' + dt.date.fromisoformat(start).strftime('%d.%m.%Y')
    if task['labels']:
        summary += '\n' + ', '.join(task['labels'])
    if task.get('board_name'):
        summary += '\n' + task['board_name']
    item.setText(summary)
    set_card_notice(item, count)


def update_cards(lists, tasks_by_column, counts, expanded_ids):
    """Reconcile rows by task ID, reusing the same item even when it moves."""
    wanted = {task['id']: key for key, tasks in tasks_by_column.items() for task in tasks}
    items, positions = {}, {}
    dirty = set()
    selected = focused = None
    for key, cards in lists.items():
        positions[key] = cards.verticalScrollBar().value()
        current = cards.currentItem()
        if current and current.isSelected():
            selected = current.data(Qt.UserRole)['id']
            if cards.hasFocus():
                focused = selected
        cards.blockSignals(True)
        for row in reversed(range(cards.count())):
            item = cards.item(row)
            tid = item.data(Qt.UserRole)['id']
            if wanted.get(tid) != key:
                item = cards.takeItem(row)
                dirty.add(key)
            if tid in wanted:
                items[tid] = item

    for key, cards in lists.items():
        for row, task in enumerate(tasks_by_column.get(key, ())):
            tid = task['id']
            item = items.get(tid)
            if item is None:
                item = QListWidgetItem()
                item.setData(EXPANDED_ROLE, tid in expanded_ids)
                item.setData(Qt.AccessibleDescriptionRole, 'Пробел — подробности, Enter — открыть задачу')
            old = item.data(Qt.UserRole)
            if old != task:
                dirty.add(key)
                if old and old['version'] != task['version']:
                    item.setData(DETAILS_ROLE, None)
                set_card_data(item, task, counts.get(tid, 0))
            if cards.row(item) != row:
                dirty.add(key)
                if item.listWidget() is cards:
                    cards.takeItem(cards.row(item))
                cards.insertItem(row, item)
                if task.get('redmine_id'):
                    set_card_notice(item, counts.get(tid, 0))
            if item.data(EXPANDED_ROLE) and item.data(DETAILS_ROLE) is None:
                cards.blockSignals(False)
                cards.details_requested.emit(item)
                cards.blockSignals(True)
            if tid == selected and not item.isSelected():
                cards.setCurrentItem(item)
                if tid == focused:
                    cards.setFocus()
        if selected is not None and wanted.get(selected) != key:
            cards.clearSelection()
        cards.blockSignals(False)
        if key in dirty:
            cards.stop_card_transition()
            cards.doItemsLayout()
            cards.update_card_height()
            cards.update_bug_alerts()
            cards.verticalScrollBar().setValue(positions[key])
