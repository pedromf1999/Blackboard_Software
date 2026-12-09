#!/usr/bin/env python3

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

from importlib.resources import files as rsc_files
import logging

from PyQt6 import QtCore, QtGui, QtSvg, QtWidgets


logger = logging.getLogger(__name__)


class BeeAssets:
    _instance = None
    PATH = rsc_files('beeref.assets')

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            cls._instance = super().__new__(cls, *args, **kwargs)
            cls._instance.on_new()
        return cls._instance

    PALETTE_FILE = 'jehkoba64.hex'

    def on_new(self):
        logger.debug(f'Assets path: {self.PATH}')

        self._tool_icons = {}
        self._wordmarks = {}
        self.palette = self.load_palette()
        self.font_family = self.load_fonts()
        self.logo = QtGui.QIcon(str(self.PATH.joinpath('logo.png')))
        assert self.logo.isNull() is False
        self.cursor_rotate = self.cursor_from_image(
            'cursor_rotate.png', (20, 20))
        self.cursor_flip_h = self.cursor_from_image(
            'cursor_flip_h.png', (20, 20))
        self.cursor_flip_v = self.cursor_from_image(
            'cursor_flip_v.png', (20, 20))

    def load_fonts(self):
        """Load the bundled fonts, so that they work without being
        installed on the system.

        Returns the font family to use, or ``None`` when the fonts
        can't be loaded, in which case the default font is kept.
        """

        families = set()
        fontdir = self.PATH.joinpath('fonts')
        for filename in sorted(fontdir.iterdir()):
            if filename.suffix.lower() not in ('.otf', '.ttf'):
                continue
            font_id = QtGui.QFontDatabase.addApplicationFont(str(filename))
            if font_id == -1:
                logger.warning(f'Could not load font: {filename.name}')
                continue
            families.update(
                QtGui.QFontDatabase.applicationFontFamilies(font_id))

        self.note_font_stands_in = (
            self.STAND_IN_FONT in families
            and self.stand_in_where_missing(self.NOTE_FONT))
        # The stand-in is never a choice of its own: it is only ever
        # seen as the font it stands in for. Nor is the font for word
        # starts in bold, which is only seen in place of the note font.
        offered = sorted(families - {self.STAND_IN_FONT, self.READING_FONT})
        if not offered:
            logger.warning('No bundled fonts loaded; using the default font')
            return None
        logger.debug(f'Loaded font families: {sorted(families)}')
        return offered[0]

    # Notes are written in the interface font of Windows, where boards
    # are mostly made. A Mac has no such font, and wrote the same note
    # in one of its own, wider here and narrower there, so the lines
    # broke in other places. A copy of Selawik, the font Microsoft made
    # to stand in for it, travels with the application instead: the
    # same widths letter for letter and the same height of line, so a
    # note looks alike on both. See tools/make_note_font.py for what
    # the copy changes, and why it goes by another name.
    NOTE_FONT = 'Segoe UI'
    NOTE_FONT_SIZE = 9
    STAND_IN_FONT = 'Blackboard Sans'
    # The note font again, with the start of every word in bold; see
    # reading.py and tools/make_reading_font.py
    READING_FONT = 'Blackboard Reading'

    def stand_in_where_missing(self, family):
        """Draw the stand-in wherever a font that is not installed is
        asked for by this name. Says whether it now stands in.

        The note goes on naming the font it was written in, so it is
        drawn in that font again wherever that font is installed.
        """

        if family in QtGui.QFontDatabase.families():
            return False
        QtGui.QFont.insertSubstitution(family, self.STAND_IN_FONT)
        logger.info(f'{family} is not installed; drawn as '
                    f'{self.STAND_IN_FONT}')
        return True

    ICON_COLOR = (220, 220, 220)
    ICON_SIZE = 64

    def tool_icon(self, name):
        """A toolbar icon, drawn in a colour that suits a dark interface.

        The icons are black line art, so they are recoloured rather than
        used as they are.
        """

        return self.load_icon(name, recolor=True)

    def color_icon(self, name):
        """An icon drawn as it was made, colours and all.

        Most icons here are black line art and are repainted to suit a
        dark interface. One that is coloured on purpose must not be:
        repainting it would flatten it to a single shape.
        """

        return self.load_icon(name, recolor=False)

    def load_icon(self, name, recolor):
        key = (name, recolor)
        if key in self._tool_icons:
            return self._tool_icons[key]

        path = self.PATH.joinpath('icons', f'{name}.svg')
        image = QtGui.QImage(
            self.ICON_SIZE, self.ICON_SIZE,
            QtGui.QImage.Format.Format_ARGB32)
        image.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(image)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        renderer = QtSvg.QSvgRenderer(str(path))
        if renderer.isValid():
            renderer.render(painter)
            if recolor:
                # Keep the shape, replace the colour
                painter.setCompositionMode(
                    QtGui.QPainter.CompositionMode.CompositionMode_SourceIn)
                painter.fillRect(image.rect(), QtGui.QColor(*self.ICON_COLOR))
        else:
            logger.warning(f'Could not load icon: {path}')
        painter.end()

        icon = QtGui.QIcon(QtGui.QPixmap.fromImage(image))
        self._tool_icons[key] = icon
        return icon

    # Where the icon ends and the word begins, as a fraction of the
    # artwork's width. Measured from the artwork: the tile finishes at
    # 0.17 and the B of Blackboard starts at 0.24.
    WORDMARK_SPLIT = 0.21

    def wordmark(self, width, light_word=False):
        """The Blackboard wordmark, drawn at the given width.

        The icon is left exactly as drawn -- a dark tile with a light B,
        which reads on a dark background already. Only the word beside
        it is repainted, since the artwork has it in black for a light
        background. Returns ``None`` when the artwork cannot be loaded.
        """

        key = (round(width), light_word)
        if key in self._wordmarks:
            return self._wordmarks[key]

        path = self.PATH.joinpath('wordmark.svg')
        renderer = QtSvg.QSvgRenderer(str(path))
        if not renderer.isValid():
            logger.warning(f'Could not load wordmark: {path}')
            self._wordmarks[key] = None
            return None

        size = renderer.defaultSize()
        height = round(width * size.height() / size.width())
        image = QtGui.QImage(
            round(width), height, QtGui.QImage.Format.Format_ARGB32)
        image.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(image)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        renderer.render(painter)
        if light_word:
            # Only the part beyond the icon, and only its colour: the
            # shape it already has is kept by drawing inside it
            painter.setCompositionMode(
                QtGui.QPainter.CompositionMode.CompositionMode_SourceIn)
            split = round(image.width() * self.WORDMARK_SPLIT)
            painter.fillRect(
                QtCore.QRect(split, 0, image.width() - split, image.height()),
                QtGui.QColor(255, 255, 255))
        painter.end()

        self._wordmarks[key] = image
        return image

    def load_palette(self):
        """The colours offered by the colour pickers.

        One hex value per line, as palette files are usually written, so
        the file can be replaced with any other palette without touching
        code. Anything unreadable is skipped rather than bringing the
        application down over a colour swatch.
        """

        colors = []
        path = self.PATH.joinpath(self.PALETTE_FILE)
        try:
            text = path.read_text(encoding='utf-8')
        except OSError:
            logger.exception(f'Could not read palette {path}')
            return colors

        for line in text.splitlines():
            line = line.strip().lstrip('#')
            if not line:
                continue
            color = QtGui.QColor(f'#{line}')
            if color.isValid():
                colors.append(color)
            else:
                logger.warning(f'Skipping unreadable palette entry: {line}')
        logger.debug(f'Loaded {len(colors)} palette colours')
        return colors

    def cursor_text(self):
        """A T-shaped cursor, for when clicking writes a note."""

        if not hasattr(self, '_cursor_text'):
            icon = self.tool_icon('text')
            pixmap = icon.pixmap(QtCore.QSize(24, 24))
            self._cursor_text = QtGui.QCursor(pixmap, 12, 2)
        return self._cursor_text

    def cursor_tool(self, name):
        """A cursor made of a tool's own icon, pointing at its middle.

        For the tools that put something down where the board is clicked
        next: it is put down centred on the point, so that is where the
        cursor points.
        """

        if not hasattr(self, '_tool_cursors'):
            self._tool_cursors = {}
        if name not in self._tool_cursors:
            pixmap = self.tool_icon(name).pixmap(QtCore.QSize(24, 24))
            self._tool_cursors[name] = QtGui.QCursor(pixmap, 12, 12)
        return self._tool_cursors[name]

    def cursor_from_image(self, filename, hotspot):
        app = QtWidgets.QApplication.instance()
        scaling = app.primaryScreen().devicePixelRatio()
        img = QtGui.QImage(str(self.PATH.joinpath(filename)))
        assert img.isNull() is False
        pixmap = QtGui.QPixmap.fromImage(img)
        pixmap.setDevicePixelRatio(scaling)
        return QtGui.QCursor(
            pixmap, int(hotspot[0]/scaling), int(hotspot[1]/scaling))
