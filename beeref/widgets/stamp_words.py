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

"""The words of text stamps: the ones a board keeps, to pick again from
a menu, and the dialog asking for new ones."""

from PyQt6 import QtWidgets

from beeref.items import BeeStampItem


# What each entry of the menu does, kept in its data with the words
USE = 'use'
NEW = 'new'
REMOVE = 'remove'


def stamp_words_menu(parent, words, current):
    """The board's kept words, the ones in hand ticked; then new words,
    and a way to take one off the list."""

    menu = QtWidgets.QMenu(parent)
    for word in words:
        action = menu.addAction(word)
        # Only that one ticked: an empty box beside each of the others
        # made the list look like a form to fill in
        action.setCheckable(word == current)
        action.setChecked(word == current)
        action.setData((USE, word))
    menu.addSeparator()
    new = menu.addAction('New Word Stamp...')
    new.setData((NEW, ''))
    remove = menu.addMenu('Remove Saved Stamp')
    for word in words:
        action = remove.addAction(word)
        action.setData((REMOVE, word))
    return menu


class StampWordsDialog(QtWidgets.QDialog):
    """Asks for the words of a text stamp, and whether the board keeps
    them to offer again -- yes, unless told otherwise."""

    def __init__(self, parent, text=''):
        super().__init__(parent)
        self.setWindowTitle('Text Stamp')
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(QtWidgets.QLabel(
            f'Up to {BeeStampItem.MAX_TEXT} letters, put on whatever '
            'is clicked:'))
        self.line = QtWidgets.QLineEdit(text)
        self.line.setMaxLength(BeeStampItem.MAX_TEXT)
        layout.addWidget(self.line)
        self.keep = QtWidgets.QCheckBox(
            'Save in this board, to pick again from the Aa stamp')
        self.keep.setChecked(True)
        layout.addWidget(self.keep)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok
            | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.line.selectAll()

    def words(self):
        return self.line.text().strip()[:BeeStampItem.MAX_TEXT]
