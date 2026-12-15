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

"""The bar of drawing tools."""

import logging

from PyQt6 import QtCore, QtGui, QtWidgets

from beeref import constants
from beeref.actions.actions import actions
from beeref.assets import BeeAssets
from beeref.items import BeeDrawItem, BeeStampItem, stamp_picture


logger = logging.getLogger(__name__)


class DrawToolBar(QtWidgets.QWidget):
    """Buttons for picking a drawing tool and its colour."""

    MARGIN = 20
    BUTTON_SIZE = 34
    ICON_SIZE = 20

    # The tools, in the order they appear
    TOOLS = (
        (None, 'select', 'Select and move items'),
        (constants.TEXT_TOOL, 'text', 'Write a note (T)'),
        (BeeDrawItem.SKETCH, 'sketch', 'Sketch freehand'),
        (BeeDrawItem.LINE, 'line', 'Draw a straight line'),
        (BeeDrawItem.SPLINE, 'spline', 'Draw a curve'),
        (BeeDrawItem.ARROW, 'arrow', 'Draw a straight arrow'),
        (BeeDrawItem.SPLINE_ARROW, 'spline_arrow', 'Draw a curved arrow'),
    )

    # Kept behind one button rather than laid out beside the rest:
    # five more buttons on the bar crowded out everything else
    SHAPE_TOOLS = (
        (BeeDrawItem.CIRCLE, 'shape_circle', 'Draw a circle'),
        (BeeDrawItem.SQUARE, 'shape_square', 'Draw a square'),
        (BeeDrawItem.TRIANGLE, 'shape_triangle', 'Draw a triangle'),
        (BeeDrawItem.PENTAGON, 'shape_pentagon', 'Draw a pentagon'),
        (BeeDrawItem.HEXAGON, 'shape_hexagon', 'Draw a hexagon'),
    )

    # The stamps, on a strip of their own like the shapes
    STAMPS = (
        (BeeStampItem.QUESTION, 'Stamp a question mark on what is clicked'),
        (BeeStampItem.EYE, 'Stamp an eye on what is clicked'),
        (BeeStampItem.CROSS, 'Stamp a cross on what is clicked'),
        (BeeStampItem.CHECK, 'Stamp a tick on what is clicked'),
        (BeeStampItem.WARNING, 'Stamp a warning sign on what is clicked'),
        (BeeStampItem.HOURGLASS,
         'Stamp an hourglass on what is clicked: waiting, or under way'),
        (BeeStampItem.TEXT,
         f'Stamp a few words (up to {BeeStampItem.MAX_TEXT} letters) on '
         'what is clicked'),
    )

    def __init__(self, parent, view):
        super().__init__(parent)
        self.view = view
        self.setObjectName('DrawToolBar')
        self.buttons = {}

        layout = QtWidgets.QHBoxLayout()
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        for kind, icon, tooltip in self.TOOLS:
            layout.addWidget(self.tool_button(kind, icon, tooltip))

        # The shapes live on their own strip, opened by this button
        self.shape_bar = ShapeToolBar(parent, view, self)
        self.shape_bar.hide()
        self.shapes = QtWidgets.QToolButton(self)
        self.shapes.setCheckable(True)
        self.shapes.setToolTip('Shapes')
        self.shapes.setFixedSize(self.BUTTON_SIZE, self.BUTTON_SIZE)
        self.shapes.setIconSize(
            QtCore.QSize(self.ICON_SIZE, self.ICON_SIZE))
        self.shapes.setIcon(BeeAssets().tool_icon('shapes'))
        self.shapes.clicked.connect(self.on_shapes_clicked)
        layout.addWidget(self.shapes)

        # And the stamps on theirs
        self.stamp_bar = StampToolBar(parent, view, self)
        self.stamp_bar.hide()
        self.stamps = QtWidgets.QToolButton(self)
        self.stamps.setCheckable(True)
        self.stamps.setToolTip(
            'Stamps: a mark put on a picture, note or group, which goes '
            'where it goes. Esc when done.')
        self.stamps.setFixedSize(self.BUTTON_SIZE, self.BUTTON_SIZE)
        self.stamps.setIconSize(
            QtCore.QSize(self.ICON_SIZE, self.ICON_SIZE))
        self.stamps.setIcon(BeeAssets().tool_icon('stamp'))
        self.stamps.clicked.connect(self.on_stamps_clicked)
        layout.addWidget(self.stamps)

        # Not a tool to work in, so it does not stay pressed the way the
        # tools do. Spaced like every other button: the extra gap once
        # set it apart from a group of its own, which is gone.
        self.find_text = QtWidgets.QToolButton(self)
        self.find_text.setToolTip(
            'Find text (Ctrl+F), then Find Next or F3 for each match')
        self.find_text.setFixedSize(self.BUTTON_SIZE, self.BUTTON_SIZE)
        self.find_text.setIconSize(
            QtCore.QSize(self.ICON_SIZE, self.ICON_SIZE))
        self.find_text.setIcon(BeeAssets().tool_icon('search'))
        self.find_text.clicked.connect(self.view.on_action_find_text)
        layout.addWidget(self.find_text)

        # Not a tool either: a switch, which stays pressed while it is on
        self.snap = QtWidgets.QToolButton(self)
        self.snap.setCheckable(True)
        self.snap.setToolTip(
            'Snap to the grid (Shift+G): what is moved or sized lands on '
            'the grid, in steps that follow the zoom')
        self.snap.setFixedSize(self.BUTTON_SIZE, self.BUTTON_SIZE)
        self.snap.setIconSize(QtCore.QSize(self.ICON_SIZE, self.ICON_SIZE))
        self.snap.setIcon(BeeAssets().tool_icon('grid_snap'))
        self.snap.setChecked(view.snap_to_grid)
        self.snap.clicked.connect(self.on_snap_clicked)
        layout.addWidget(self.snap)

        # Tools like the text tool: pressed, they wait for a click on
        # the board to say where the task list or the table goes
        self.insert_tasks = self.tool_button(
            constants.TASKS_TOOL, 'tasks',
            'Task list: click where it goes (Ctrl+Shift+T puts one '
            'under the mouse)',
            callback=self.view.on_tasks_button)
        layout.addWidget(self.insert_tasks)

        self.insert_table = self.tool_button(
            constants.TABLE_TOOL, 'table',
            'Table: click where it goes, or into the note being written '
            '(Alt+T puts one under the mouse)',
            callback=self.view.on_table_button)
        layout.addWidget(self.insert_table)

        # A switch like the snap: pressed while the Spotify player is up
        self.music = QtWidgets.QToolButton(self)
        self.music.setCheckable(True)
        self.music.setToolTip('Spotify player (Ctrl+Shift+M): what is '
                              'playing, and its buttons')
        self.music.setFixedSize(self.BUTTON_SIZE, self.BUTTON_SIZE)
        self.music.setIconSize(QtCore.QSize(self.ICON_SIZE, self.ICON_SIZE))
        self.music.setIcon(BeeAssets().tool_icon('music'))
        # The player may already be up, brought back from last time
        self.music.setChecked(actions['show_spotify'].qaction.isChecked())
        self.music.clicked.connect(self.on_music_clicked)
        layout.addWidget(self.music)

        # The colour lives on the bar that follows a selected drawing,
        # where it is next to the line it recolours
        self.setLayout(layout)
        self.update_checked(None)
        self.adjustSize()

    def tool_button(self, kind, icon, tooltip, parent=None, callback=None):
        """One tool button, wherever it is going to sit.

        Pressing it picks the tool, unless something else has to be
        asked first -- then ``callback`` decides.
        """

        button = QtWidgets.QToolButton(parent or self)
        button.setCheckable(True)
        button.setToolTip(tooltip)
        button.setFixedSize(self.BUTTON_SIZE, self.BUTTON_SIZE)
        button.setIconSize(QtCore.QSize(self.ICON_SIZE, self.ICON_SIZE))
        if isinstance(icon, QtGui.QIcon):
            button.setIcon(icon)
        else:
            button.setIcon(BeeAssets().tool_icon(icon))
        if callback is None:
            button.clicked.connect(
                lambda checked, kind=kind: self.view.set_draw_tool(kind))
        else:
            button.clicked.connect(lambda checked: callback())
        self.buttons[kind] = button
        return button

    def on_snap_clicked(self):
        """Go through the menu entry, so that it, the setting and this
        button keep step."""

        actions['snap_to_grid'].qaction.trigger()

    def on_music_clicked(self):
        """Through the menu entry, like the snap."""

        actions['show_spotify'].qaction.trigger()

    def on_shapes_clicked(self):
        self.set_stamps_open(False)
        self.set_shapes_open(not self.shape_bar.isVisible())

    def on_stamps_clicked(self):
        self.set_shapes_open(False)
        self.set_stamps_open(not self.stamp_bar.isVisible())

    def set_stamps_open(self, open_):
        """Show or hide the strip of stamps.

        It opens under this bar; once a stamp is put down it goes to sit
        beside it; see StampToolBar.
        """

        self.stamps.setChecked(open_)
        if open_:
            self.stamp_bar.reposition()
            self.stamp_bar.show()
            self.stamp_bar.raise_()
        else:
            self.stamp_bar.hide()
            self.stamp_bar.forget_stamps()

    def set_shapes_open(self, open_):
        """Show or hide the strip of shapes."""

        self.shapes.setChecked(open_)
        if open_:
            self.shape_bar.reposition()
            self.shape_bar.show()
            self.shape_bar.raise_()
        else:
            self.shape_bar.hide()

    def update_checked(self, kind):
        """Show which tool is in use."""

        for tool, button in self.buttons.items():
            button.setChecked(tool == kind)
        if kind in BeeDrawItem.SHAPES:
            # Picking one shape leaves the strip up, so the next one is
            # a single click away
            self.shapes.setChecked(True)
        else:
            self.set_shapes_open(False)
        if kind in constants.STAMP_TOOLS:
            # Likewise: the next stamp is a click away
            self.stamps.setChecked(True)
        else:
            self.set_stamps_open(False)

    def reposition(self):
        """Sit in the top left corner of the view."""

        self.move(self.MARGIN, self.MARGIN)
        if self.shape_bar.isVisible():
            self.shape_bar.reposition()
        if self.stamp_bar.isVisible():
            self.stamp_bar.reposition()


class ShapeToolBar(QtWidgets.QWidget):
    """The shapes, on a strip under the tool bar.

    A sibling of the tool bar rather than a child of it: a child drawn
    outside its parent is simply clipped away.
    """

    GAP = 6

    def __init__(self, parent, view, toolbar):
        super().__init__(parent)
        self.view = view
        self.toolbar = toolbar
        self.setObjectName('DrawToolBar')

        layout = QtWidgets.QHBoxLayout()
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)
        for button in self.make_buttons():
            layout.addWidget(button)
        self.setLayout(layout)
        self.adjustSize()

    def make_buttons(self):
        return [self.toolbar.tool_button(kind, icon, tooltip, self)
                for kind, icon, tooltip in self.toolbar.SHAPE_TOOLS]

    def opener(self):
        """The button on the tool bar that opens the strip."""

        return self.toolbar.shapes

    def reposition(self):
        """Sit under the button that opened it."""

        self.adjustSize()
        bar = self.toolbar
        opener = self.opener()
        # Lined up with its button, but never off the left edge
        left = bar.x() + opener.x() + opener.width() - self.width()
        self.move(max(bar.x(), left), bar.y() + bar.height() + self.GAP)


class StampToolBar(ShapeToolBar):
    """The stamps, on a strip under the tool bar.

    Each drawn as it comes out on the board, rather than as a line
    drawing: the colours are what tells them apart.

    Once a stamp is put down the strip goes to sit beside it, as the
    bar of a drawing just drawn does, and follows it there. Several
    stamps are usually put down one after another, and a different one
    each time was a trip to the corner and back: the strip was in the
    corner, the work under the mouse. Taken off again (Ctrl+Z), it goes
    to the one put before, and back under the tool bar when none is
    left.
    """

    # Drawn at twice the size they are shown, to stay sharp on a
    # screen with more pixels
    PICTURE_SIZE = 2 * DrawToolBar.ICON_SIZE

    # Space between the strip and the stamp it sits beside, as for the
    # bars over what is selected
    BESIDE_GAP = 8

    def __init__(self, parent, view, toolbar):
        # The stamps put down since the strip was opened, the last one
        # last
        self.stamps_put = []
        super().__init__(parent, view, toolbar)

    def put_down(self, stamp):
        """A stamp was put down: sit beside it."""

        self.stamps_put.append(stamp)
        self.reposition()

    def forget_stamps(self):
        self.stamps_put = []

    def beside(self):
        """The stamp the strip sits beside: the last one put down that
        is still on the board, or None."""

        scene = self.view.scene
        while self.stamps_put and self.stamps_put[-1].scene() is not scene:
            # Taken off again, or on another page
            self.stamps_put.pop()
        return self.stamps_put[-1] if self.stamps_put else None

    def reposition(self):
        """Beside the last stamp put down, or else under the tool bar."""

        stamp = self.beside()
        if stamp is None:
            super().reposition()
            return
        self.adjustSize()
        rect = self.view.mapFromScene(
            stamp.sceneBoundingRect()).boundingRect()
        area = self.parentWidget().rect()
        # Above it, as the bars over what is selected; under it where
        # there is no room above, and never out of the window
        x = rect.center().x() - self.width() // 2
        x = max(0, min(x, area.width() - self.width()))
        y = rect.top() - self.height() - self.BESIDE_GAP
        if y < 0:
            y = rect.bottom() + self.BESIDE_GAP
        y = max(0, min(y, area.height() - self.height()))
        self.move(x, y)

    def make_buttons(self):
        buttons = []
        for kind, tooltip in self.toolbar.STAMPS:
            text = 'Aa' if kind == BeeStampItem.TEXT else ''
            icon = QtGui.QIcon(stamp_picture(kind, text, self.PICTURE_SIZE))
            buttons.append(self.toolbar.tool_button(
                constants.STAMP_TOOL_PREFIX + kind, icon, tooltip, self,
                callback=lambda kind=kind: self.view.on_stamp_button(kind)))
        return buttons

    def opener(self):
        return self.toolbar.stamps
