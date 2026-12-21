# This file is part of BeeRef.
#
# BeeRef is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# BeeRef is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with BeeRef.  If not, see <https://www.gnu.org/licenses/>.

import logging

from PyQt6 import QtCore, QtGui
from PyQt6.QtCore import Qt

from beeref import widgets
from beeref.items import BeePixmapItem, without_pointless_alpha
from beeref import fileio
from beeref import mail_drop


logger = logging.getLogger(__name__)


class MainControlsMixin:
    """Basic controls shared by the main view and the welcome overlay:

    * Right-click menu
    * Dropping files
    * Moving the window without title bar
    """

    def init_main_controls(self, main_window):
        self.main_window = main_window
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(
            self.control_target.on_context_menu)
        self.setAcceptDrops(True)
        self.movewin_active = False

    def on_action_movewin_mode(self):
        if self.movewin_active:
            # Pressing the same shortcut again should end the action
            self.exit_movewin_mode()
        else:
            self.enter_movewin_mode()

    @property
    def viewport_or_self(self):
        if hasattr(self, 'viewport'):
            return self.viewport()
        return self

    def enter_movewin_mode(self):
        logger.debug('Entering movewin mode')
        self.setMouseTracking(True)
        self.movewin_active = True
        self.viewport_or_self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.event_start = QtCore.QPointF(self.cursor().pos())
        if hasattr(self, 'disable_mouse_events'):
            self.disable_mouse_events()

    def exit_movewin_mode(self):
        logger.debug('Exiting movewin mode')
        self.setMouseTracking(False)
        self.movewin_active = False
        self.viewport_or_self.unsetCursor()
        if hasattr(self, 'enable_mouse_events'):
            self.enable_mouse_events()

    def dragEnterEvent(self, event):
        mimedata = event.mimeData()
        logger.debug(f'Drag enter event: {mimedata.formats()}')
        if mimedata.hasFormat(mail_drop.OUTLOOK_FORMAT):
            event.acceptProposedAction()
        elif mimedata.hasUrls():
            event.acceptProposedAction()
        elif mimedata.hasImage():
            event.acceptProposedAction()
        else:
            msg = 'Attempted drop not an image or image too big'
            logger.info(msg)
            widgets.BeeNotification(self.control_target, msg)

    def dragMoveEvent(self, event):
        event.acceptProposedAction()

    def dropEvent(self, event):
        mimedata = event.mimeData()
        logger.debug(f'Handling file drop: {mimedata.formats()}')
        pos = QtCore.QPoint(round(event.position().x()),
                            round(event.position().y()))
        # Checked before anything else: the new Outlook also offers an
        # empty list of files
        mails = mail_drop.outlook_mails(mimedata)
        if mails:
            self.drop_mails(
                [{'title': subject, 'text': 'Email in Outlook',
                  'mail': {'link': link}} for subject, link in mails],
                pos)
            return
        if mimedata.hasUrls():
            urls = mimedata.urls()
            logger.debug(f'Found dropped urls: {urls}')
            files = [url for url in urls if url.isLocalFile()
                     and mail_drop.is_mail_file(url.toLocalFile())]
            if files:
                self.drop_mail_files(files, pos)
                urls = [url for url in urls if url not in files]
                if not urls:
                    return
            if (not self.control_target.scene.items()
                    and len(self.control_target.sheets) == 1):
                # Check if we have a bee file we can open directly
                path = urls[0]
                if (path.isLocalFile()
                        and fileio.is_bee_file(path.toLocalFile())):
                    self.control_target.open_from_file(path.toLocalFile())
                    return
            # Held open from here on: the file may not outlast the drop
            held = fileio.held_open(urls)
            if (len(urls) == 1 and urls[0].isLocalFile()
                    and held == urls and mimedata.hasImage()):
                # It names a file that is not there, and carries the
                # picture itself as well
                self.drop_picture(mimedata, pos)
                return
            self.control_target.do_insert_images(held, pos)
        elif mimedata.hasImage():
            self.drop_picture(mimedata, pos)
        else:
            logger.info('Drop not an image')

    def drop_mail_files(self, urls, pos):
        """Put emails saved as files on the board, each as a note."""

        notes = []
        for url in urls:
            path = url.toLocalFile()
            try:
                data, mail = mail_drop.mail_from_file(path)
                read = mail_drop.read_mail(data)
            except Exception as e:
                logger.warning(f'Could not read email {path}: {e}')
                widgets.BeeNotification(
                    self.control_target,
                    f'Could not read the email {url.fileName()}')
                continue
            notes.append({'title': read['subject'],
                          'text': mail_drop.note_text(read),
                          'mail': mail})
        if notes:
            self.drop_mails(notes, pos)

    # How wide a note made of an email is, in pixels on the screen
    MAIL_NOTE_WIDTH = 380

    def drop_mails(self, notes, pos):
        """Put a note for each email where they were dropped.

        Stacked one under the other, a little apart, as the emails
        stood in their list.
        """

        from beeref.items import BeeTextItem

        view = self.control_target
        scale = 1 / view.get_scale()
        items = []
        top = 0
        for note in notes:
            item = BeeTextItem(note['text'], title=note['title'],
                               mail=note['mail'])
            item.setScale(scale)
            item.set_wrap_width(self.MAIL_NOTE_WIDTH)
            item.setPos(0, top)
            top += item.sceneBoundingRect().height() + 10 * scale
            items.append(item)
        view.insert_at(items, view.mapToScene(pos), 'Drop email')

    def drop_picture(self, mimedata, pos):
        """Put the picture a drop carries on the board, where it fell."""

        img = QtGui.QImage(mimedata.imageData())
        item = BeePixmapItem(without_pointless_alpha(img))
        pos = self.control_target.mapToScene(pos)
        # Dropped on a group, it goes into the group
        self.control_target.insert_at([item], pos, 'Drop image')

    def mousePressEventMainControls(self, event):
        if self.movewin_active:
            self.exit_movewin_mode()
            event.accept()
            return True

        action, inverted =\
            self.control_target.keyboard_settings.mouse_action_for_event(event)
        if action == 'movewindow':
            self.enter_movewin_mode()
            event.accept()
            return True

    def mouseMoveEventMainControls(self, event):
        if self.movewin_active:
            pos = self.mapToGlobal(event.position())
            delta = pos - self.event_start
            self.event_start = pos
            self.main_window.move(self.main_window.x() + int(delta.x()),
                                  self.main_window.y() + int(delta.y()))
            event.accept()
            return True

    def mouseReleaseEventMainControls(self, event):
        if self.movewin_active:
            self.exit_movewin_mode()
            event.accept()
            return True

    def keyPressEventMainControls(self, event):
        if self.movewin_active:
            self.exit_movewin_mode()
            event.accept()
            return True
