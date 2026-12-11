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

"""A reminder of the main shortcuts, shown when the app starts."""

import logging
import re
import sys

from PyQt6 import QtWidgets
from PyQt6.QtCore import Qt

from beeref import constants
from beeref.actions.actions import actions
from beeref.config import BeeSettings


logger = logging.getLogger(__name__)


class ShortcutsHint(QtWidgets.QWidget):
    """A small card in the corner listing what the shortcuts do."""

    SETTINGS_KEY = 'View/show_shortcuts_hint'
    MARGIN = 20

    # What the card lists. The keys of a command are looked up each time
    # the card is shown, so that a shortcut changed in the settings is
    # the one it gives; those that go with the mouse cannot be changed,
    # and are written here.
    SHORTCUTS = (
        (('show_layers',), 'Show or hide the layers panel'),
        (('show_legend',), 'Show or hide the legend'),
        (('show_spotify',), 'Show or hide the Spotify player'),
        (('fast_reading',), 'Bold the start of every word, or stop'),
        (('insert_text',), 'Add a text note, ready to type'),
        (('insert_tasks',), 'Add a task list'),
        (('insert_table',), 'Add a table'),
        (('new_sheet',), 'Add a page'),
        (('next_sheet', 'previous_sheet'),
         'Go to the next page, or the one before'),
        (('pin_note',), 'Pin a note to the window, or unpin it'),
        (('fold_pinned_notes',),
         'Fold the tab of pinned notes away, or back'),
        (('group_items',), 'Group the selected items'),
        (('ungroup_items',), 'Ungroup'),
        (('find_text', 'find_next'), 'Find text, and jump to the next match'),
        (('crop',), 'Crop the selected image'),
        ('Alt + drag', 'Take an item out of its group'),
        ('Shift + drag', 'Snap against whatever is near'),
        (('snap_to_grid',), 'Snap to the grid, or stop'),
        ('Ctrl + click', 'Open a link in a text note'),
    )

    def __init__(self, parent):
        super().__init__(parent)
        self.settings = BeeSettings()
        self.setObjectName('ShortcutsHint')
        # A plain widget draws no background of its own, whatever its
        # style sheet says, unless asked to: without this the card was
        # words straight over the board, hard to read over pictures
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        color = constants.COLORS['Active:Window']
        self.setStyleSheet(
            f'#ShortcutsHint {{ background-color: rgba('
            f'{color[0]}, {color[1]}, {color[2]}, 0.95);'
            'border-radius: 8px; }')

        layout = QtWidgets.QGridLayout()
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setHorizontalSpacing(14)

        title = QtWidgets.QLabel(
            f'<b>{constants.APPNAME} {constants.VERSION}</b> shortcuts')
        layout.addWidget(title, 0, 0, 1, 2)

        close = QtWidgets.QToolButton(self)
        close.setAutoRaise(True)
        close.setText('✕')
        close.setToolTip('Close')
        close.clicked.connect(self.on_close_clicked)
        layout.addWidget(close, 0, 2, Qt.AlignmentFlag.AlignRight)

        self.lines_shown = []
        for row, (keys, what) in enumerate(self.SHORTCUTS, start=1):
            keys_label = QtWidgets.QLabel(self)
            what_label = QtWidgets.QLabel(what, self)
            layout.addWidget(keys_label, row, 0)
            layout.addWidget(what_label, row, 1, 1, 2)
            self.lines_shown.append((keys, keys_label, what_label))

        self.hide_box = QtWidgets.QCheckBox("Don't show this again", self)
        # Set the state before connecting, so restoring what was chosen
        # last time does not count as choosing it again
        self.hide_box.setChecked(not self.wanted_on_startup())
        self.hide_box.stateChanged.connect(self.on_hide_changed)
        layout.addWidget(self.hide_box, len(self.SHORTCUTS) + 1, 0, 1, 3)

        self.setLayout(layout)
        self.show_current_keys()

    # What a Mac's keyboard calls them. Qt hands every shortcut written
    # with Ctrl to the Command key there, clicks included.
    MAC_KEYS = (('Ctrl', 'Cmd'), ('Alt', 'Option'))

    def keys_on_this_computer(self, keys):
        """The keys of a shortcut, by the names on this keyboard."""

        if sys.platform == 'darwin':
            for windows, mac in self.MAC_KEYS:
                keys = keys.replace(windows, mac)
        return keys

    def keys_of(self, keys):
        """How the keys of a line of the card read: the shortcuts its
        commands have now, by the names on this keyboard. None if they
        have none."""

        if isinstance(keys, str):
            return self.keys_on_this_computer(keys)
        said = []
        before = None
        for action_id in keys:
            shortcuts = actions[action_id].get_shortcuts()
            if not shortcuts:
                continue
            # The first, as the menu gives it. Split at each + with
            # something after it, so that Ctrl++ keeps its plus
            parts = re.split(r'\+(?=.)', shortcuts[0])
            if before and len(parts) > 1 and parts[:-1] == before[:-1]:
                # Ctrl + PgDown  /  PgUp: what the two share, said once
                said.append(parts[-1])
            else:
                said.append(' + '.join(parts))
            before = parts
        if not said:
            return None
        return self.keys_on_this_computer('  /  '.join(said))

    def show_current_keys(self):
        """Write in the keys as they are now. A command whose shortcut
        was taken away in the settings is left off the card."""

        for keys, keys_label, what_label in self.lines_shown:
            said = self.keys_of(keys)
            keys_label.setText(f'<b>{said}</b>' if said else '')
            keys_label.setVisible(bool(said))
            what_label.setVisible(bool(said))
        self.adjustSize()

    def lines(self):
        """What the card says, a line at a time: the keys, and what
        they do."""

        return [(self.keys_of(keys), what_label.text())
                for keys, keys_label, what_label in self.lines_shown
                if keys_label.isVisibleTo(self)]

    def on_close_clicked(self):
        logger.debug('Closing the shortcuts hint')
        self.hide()

    def on_hide_changed(self, state):
        wanted = state != Qt.CheckState.Checked.value
        logger.debug(f'Show shortcuts on startup: {wanted}')
        self.settings.setValue(self.SETTINGS_KEY, wanted)

    def wanted_on_startup(self):
        return self.settings.value(
            self.SETTINGS_KEY, True, type=bool)

    def reposition(self):
        """Sit in the bottom left corner of the view."""

        parent = self.parentWidget()
        self.move(self.MARGIN,
                  parent.height() - self.height() - self.MARGIN)

    def show_if_wanted(self):
        if not self.wanted_on_startup():
            logger.debug('Shortcuts hint switched off')
            return
        self.show_again()

    def show_again(self):
        """Bring the card back, whatever was chosen for startup.

        Asking for help is asking for this, so it overrides the
        checkbox: that only governs whether the card greets you.
        """

        self.show_current_keys()
        self.reposition()
        self.show()
        self.raise_()
