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

"""Word starts in bold: the first letters of every word drawn bold, for
reading faster.

Nothing in a note is formatted for it. The note's words are drawn in a
font that does it by itself: Blackboard Reading, which is Blackboard
Sans -- as wide as Segoe UI, letter for letter -- with a bold twin of
every letter and a rule that puts the twins in at the start of each word
(see tools/make_reading_font.py). The lines break in the same places
with it as without.

A note names the fonts its words are written in, piece by piece, as a
list: the first one the computer has is the one they are drawn in. So
turning it on puts the reading font at the front of the list of every
piece drawn in the note font, and turning it off takes it away again.
Everything that leaves a note -- what is saved, what undo keeps, what is
copied -- has it taken out, so a board saved with word starts in bold
is the same file as one saved without.
"""

import re

from PyQt6 import QtGui

from beeref.assets import BeeAssets


NOTE_FONT = BeeAssets.NOTE_FONT
READING_FONT = BeeAssets.READING_FONT
# What words in the note font are drawn in: on a Mac, which has no
# Segoe UI, its stand-in
NOTE_FONTS = (NOTE_FONT, BeeAssets.STAND_IN_FONT)

# On or off for the whole application; the View menu keeps it in the
# settings and sets it here when the window opens
_on = False


def is_on():
    return _on


def set_on(on):
    global _on
    _on = bool(on)


def shown_families(family):
    """The fonts to name for words written in this one."""

    if _on and family in NOTE_FONTS:
        return [READING_FONT, family]
    return [family]


# Where a page names its fonts -- and only there, so that words of the
# note which happen to say the same thing are left alone
_FAMILIES = re.compile(r'font-family:[^;"]*')
_ADDED = re.compile(f"'{READING_FONT}',?")


def stored_html(html):
    """A note's page as it is kept: without the reading font."""

    def without(match):
        return '' if match.group().endswith(',') else f"'{NOTE_FONT}'"

    return _FAMILIES.sub(
        lambda match: _ADDED.sub(without, match.group()), html)


def follow(document, editing=False):
    """Have a note's words drawn as word starts in bold are set: in the
    reading font where they are drawn in the note font, or not.

    Says whether anything changed. While a note is being written the
    change is part of the step before it -- the paste that brought the
    words in -- so undoing that step takes both back. Otherwise it is
    no step of its own: undoing while writing never swaps the font.
    """

    drawn_in = {}

    def changed(families):
        """The families a piece should name, or None if as they are."""

        families = list(families or [])
        if not families:
            # Takes the note's own font, which is seen to below
            return None
        if families[0] == READING_FONT:
            return None if _on else (families[1:] or [NOTE_FONT])
        if not _on:
            return None
        key = tuple(families)
        if key not in drawn_in:
            font = QtGui.QFont()
            font.setFamilies(families)
            drawn_in[key] = QtGui.QFontInfo(font).family() in NOTE_FONTS
        return [READING_FONT] + families if drawn_in[key] else None

    pieces = []
    lines = []
    block = document.begin()
    while block.isValid():
        # A line keeps a format of its own as well as its letters':
        # it is all an empty line has, and what is typed into it takes
        families = changed(block.charFormat().fontFamilies())
        if families:
            lines.append((block.position(), families))
        it = block.begin()
        while not it.atEnd():
            piece = it.fragment()
            families = changed(piece.charFormat().fontFamilies())
            if families:
                pieces.append((piece.position(), piece.length(), families))
            it += 1
        block = block.next()
    default = document.defaultFont()
    default_families = changed(default.families() or [default.family()])
    if not pieces and not lines and not default_families:
        return False

    undoable = document.isUndoRedoEnabled()
    if not editing:
        document.setUndoRedoEnabled(False)
    cursor = QtGui.QTextCursor(document)
    if editing:
        cursor.joinPreviousEditBlock()
    else:
        cursor.beginEditBlock()
    for position, length, families in pieces:
        charformat = QtGui.QTextCharFormat()
        charformat.setFontFamilies(families)
        cursor.setPosition(position)
        cursor.setPosition(position + length,
                           QtGui.QTextCursor.MoveMode.KeepAnchor)
        cursor.mergeCharFormat(charformat)
    for position, families in lines:
        charformat = QtGui.QTextCharFormat()
        charformat.setFontFamilies(families)
        cursor.setPosition(position)
        cursor.mergeBlockCharFormat(charformat)
    cursor.endEditBlock()
    if default_families:
        default.setFamilies(default_families)
        document.setDefaultFont(default)
    if not editing:
        document.setUndoRedoEnabled(undoable)
    return True
