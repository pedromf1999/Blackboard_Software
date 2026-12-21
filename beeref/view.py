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

from functools import partial
import logging
import math
import os
import os.path
import time

from PyQt6 import QtCore, QtGui, QtNetwork, QtWidgets, sip
from PyQt6.QtCore import Qt

from beeref.assets import BeeAssets
from beeref.actions import ActionsMixin, actions
from beeref import commands, imagecache, reading
from beeref.config import (
    CommandlineArgs, BeeSettings, KeyboardSettings, settings_events)
from beeref import constants
from beeref import tables
from beeref import fileio
from beeref import link_preview
from beeref.fileio.errors import IMG_LOADING_ERROR_MSG
from beeref.fileio.ondisk import BoardOnDisk, looks, new_mark
from beeref.fileio.export import exporter_registry, ImagesToDirectoryExporter
from beeref import widgets
from beeref.items import (
    BeeDrawItem, BeeGroupItem, BeePixmapItem, BeeStampItem, BeeTextItem,
    in_reading_order, is_stamp, passages, size_on_board, stamp_picture,
    stamps_on, without_pointless_alpha)
from beeref.main_controls import MainControlsMixin
from beeref.sheets import SheetBook
from beeref.spelling import speller
from beeref.nowplaying import NowPlaying
from beeref.utils import get_file_extension_from_format, qcolor_to_hex


commandline_args = CommandlineArgs()
logger = logging.getLogger(__name__)


def save_dialog_filter():
    """What the save dialog offers: our own files only."""

    return f'{constants.APPNAME} File (*{constants.FILE_EXT})'


def open_dialog_filter():
    """What the open dialog offers.

    Our own files, and separately the ones BeeRef writes, so older
    boards can still be opened without cluttering the usual case.
    """

    return (f'{constants.APPNAME} Files (*{constants.FILE_EXT});;'
            f'{constants.UPSTREAM_NAME} Files '
            f'(*{constants.LEGACY_FILE_EXT});;'
            'All Files (*)')


class BeeGraphicsView(MainControlsMixin,
                      QtWidgets.QGraphicsView,
                      ActionsMixin):

    PAN_MODE = 1
    ZOOM_MODE = 2

    # How much of the window an image takes when it arrives. Images
    # used to come in at their own pixel size, so a small one landed
    # too small to see and had to be scaled up by hand every time.
    NEW_IMAGE_SHARE = 0.5
    # How tall a link's card arrives, in pixels on the screen: a line of
    # a list, its title about the size of a note's words
    NEW_CARD_HEIGHT = 84

    # How often, in milliseconds, to look whether the board's file was
    # saved somewhere else. A look is one question to the disk, of a
    # file's size and time; only when they change is the file opened.
    ELSEWHERE_INTERVAL = 2000

    # How wide the picture saved with a board is. Small enough to sit
    # in the file without being noticed, big enough to recognise a
    # board by in the recent files list.
    THUMBNAIL_WIDTH = 320

    # Smoothing the wheel zoom: how often a step is taken, how much of
    # what is left each step covers, and how little is worth another
    # step. Dragging to zoom is left alone -- it already follows the
    # mouse, and easing it would only add lag.
    ZOOM_INTERVAL = 16
    ZOOM_SMOOTHING = 0.3
    ZOOM_REMAINDER = 1
    # The most a single late frame may make up for. Without it, coming
    # back to a window that was buried would finish the zoom in one jump
    ZOOM_MAX_CATCHUP = 6
    # While the board is being zoomed it is drawn from a picture of it
    # taken as the zoom began, scaled, rather than drawn afresh for
    # every frame; once the zoom has stopped for this long, in
    # milliseconds, it is drawn sharp again. See start_quick_zoom.
    QUICK_ZOOM_SETTLE = 160
    # How far the picture is scaled, down or up, before it is taken again
    QUICK_ZOOM_RANGE = (0.5, 2.5)
    SAMPLE_COLOR_MODE = 3

    # On-screen bounds in pixels between which the grid spacing is kept
    # The closest and furthest apart the grid is allowed to look on
    # screen, whatever spacing the settings ask for.
    GRID_MIN_SPACING = 25
    GRID_MAX_SPACING = 250

    # Range offered when changing the size of text
    TEXT_SIZE_MIN = 4
    TEXT_SIZE_MAX = 400
    # How much one press of the bigger/smaller buttons changes the text.
    # A factor, not a number of points, so the step stays proportional:
    # 10% of a heading is a lot more than 10% of a caption, which is what
    # keeps them looking related as they are scaled.
    TEXT_SIZE_STEP = 1.1
    # Lines are small numbers, so they need a bigger step than text to
    # get anywhere in a few presses
    LINE_WIDTH_STEP = 1.25

    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self.parent = parent
        self.settings = BeeSettings()
        self.keyboard_settings = KeyboardSettings()
        self.welcome_overlay = widgets.welcome_overlay.WelcomeOverlay(self)
        # Built early: a resize can arrive before the end of setup
        self.shortcuts_hint = widgets.shortcuts_hint.ShortcutsHint(self)
        self.find_bar = widgets.find_bar.FindBar(self, self)
        self.loading_overlay = (
            widgets.loading_overlay.LoadingOverlay(self))
        self.layers_handle = widgets.layers.LayersHandle(self, self)
        self.legend_handle = widgets.legend.LegendHandle(self, self)
        # The Spotify player, and what it learns what plays from: made
        # the first time it is shown, so that nothing is asked by anyone
        # who never uses it
        self.music = None
        self.spotify_player = None

        # Set before the actions are built, since the grid toggle acts
        # on it as soon as it is restored from the settings
        self.show_grid = False
        # Whether what is moved or sized lands on the grid; see
        # grid_snap_step
        self.snap_to_grid = False
        self.on_canvas_color_changed(
            self.settings.valueOrDefault('View/canvas_color'))
        settings_events.canvas_color_changed.connect(
            self.on_canvas_color_changed)
        settings_events.grid_changed.connect(self.on_grid_changed)
        settings_events.pinned_text_size_changed.connect(
            self.on_pinned_text_size_changed)
        speller.events.ready.connect(self.on_spelling_ready)
        self.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        # Without this, text on the canvas is left to whatever the
        # painter defaults to, which reads poorly at small sizes
        self.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing)
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)

        # Links pasted whose preview is still being fetched, and what
        # fetches them, made when first needed
        self.link_previews = []
        self.network = None
        # The pages of the board. ``scene`` and ``undo_stack`` are the
        # current one's: all there is to the rest of the application.
        self.sheets = SheetBook(self)
        self.scene = self.sheets.current.scene
        self.undo_stack = self.sheets.current.undo_stack
        self.watch_sheet(self.sheets.current)

        self.filename = None
        # The board's file as this window last read or wrote it, to know
        # when somebody else has written it since; see fileio/ondisk.py
        self.on_disk = BoardOnDisk()
        # The mark the save under way leaves in the file
        self.saving_mark = None
        # Every so often, whether the board's file has been saved
        # somewhere else since; see check_elsewhere
        self.elsewhere_timer = QtCore.QTimer(self)
        self.elsewhere_timer.setInterval(self.ELSEWHERE_INTERVAL)
        self.elsewhere_timer.timeout.connect(self.check_elsewhere)
        self.elsewhere_timer.start()
        # How the file looked at the last look that found it different,
        # and when told "not now"
        self.elsewhere_seen = None
        self.elsewhere_dismissed = None
        # How the board was being looked at, for after it is read again,
        # and on which page
        self.view_after_loading = None
        self.sheet_after_loading = None
        self.previous_transform = None
        # Where the board was, and what was selected, before a search
        # first moved it: what Go Back in the find bar returns to
        self.before_search = None
        self.active_mode = None
        # Wheel zooming is spread over a few frames: a notch of the
        # wheel is a change of about twelve percent, and arriving there
        # in one jump is what makes zooming feel steppy
        self.pending_zoom = 0
        self.zoom_anchor = None
        self.last_zoom_step = None
        # Where a line being drawn would fasten itself, if it were let
        # go now; see show_snap_preview
        self.snap_preview = None
        # What a pan could not spend, kept for the next one
        self.pan_remainder = QtCore.QPointF(0, 0)
        self.zoom_timer = QtCore.QTimer(self)
        self.zoom_timer.setInterval(self.ZOOM_INTERVAL)
        self.zoom_timer.timeout.connect(self.step_zoom)
        # A picture of the board, and how it was seen when it was
        # taken, while it is being zoomed; see start_quick_zoom
        self.quick_zoom = None
        self.quick_zoom_timer = QtCore.QTimer(self)
        self.quick_zoom_timer.setSingleShot(True)
        self.quick_zoom_timer.setInterval(self.QUICK_ZOOM_SETTLE)
        self.quick_zoom_timer.timeout.connect(self.end_quick_zoom)
        # Pictures are opened as far as they are seen; every so often,
        # what is no longer seen is let go. See imagecache.
        self.picture_trim_timer = QtCore.QTimer(self)
        self.picture_trim_timer.setInterval(self.PICTURE_TRIM_INTERVAL)
        self.picture_trim_timer.timeout.connect(self.trim_opened_pictures)
        self.picture_trim_timer.start()
        # Every item is kept drawn as it is seen; see
        # SelectableMixin.init_selectable. Qt keeps ten megabytes of
        # that by default, which a board seen whole goes past, and what
        # does not fit is drawn afresh every frame again.
        QtGui.QPixmapCache.setCacheLimit(self.DRAWN_ITEMS_MB * 1024)
        self.text_search_query = ''
        self.text_search_index = -1
        # 'all', 'pinned' or 'board'; see in_text_search_scope
        self.text_search_scope = 'all'
        # The kind of stamp looked for, 'any' for any of them, or None
        # for no stamp; see stamp_search_matches
        self.text_search_stamp = None

        # Drawing tools
        self.draw_tool = None
        # The words of the text stamp, as last asked for
        self.stamp_text = ''
        self.drawing_item = None
        self.drawing_points = []
        self.draw_color = QtGui.QColor(*BeeDrawItem.DEFAULT_COLOR)
        self.draw_width = BeeDrawItem.DEFAULT_WIDTH

        self.connect_current_sheet()
        self.setScene(self.scene)

        # Built before the actions, since the toggle acts on it as soon
        # as it is restored from the settings
        self.layers_dock = widgets.layers.LayersDock(parent, self)
        self.update_layers_handle()
        self.legend_dock = widgets.legend.LegendDock(parent, self)
        self.update_legend_handle()

        # Context menu and actions
        self.build_menu_and_actions()
        self.control_target = self
        self.init_main_controls(main_window=parent)

        # Load files given via command line
        if commandline_args.filenames:
            fn = commandline_args.filenames[0]
            if fileio.is_bee_file(fn):
                self.open_from_file(fn)
            else:
                self.do_insert_images(commandline_args.filenames)

        self.update_window_title()

        # The drawing tools, in the top left corner
        self.draw_toolbar = widgets.draw_toolbar.DrawToolBar(self, self)
        self.draw_toolbar.reposition()
        self.draw_toolbar.show()
        # Under it, when the board was saved somewhere else
        self.elsewhere_bar = widgets.elsewhere_bar.ElsewhereBar(self, self)
        application = QtGui.QGuiApplication.instance()
        if application is not None:
            # Coming back to the window is when a newer version has most
            # likely come in, from the computer just left
            application.applicationStateChanged.connect(
                self.on_application_state_for_elsewhere)

        # These follow what is selected; see update_pinned_toolbars
        self.text_toolbar = widgets.text_toolbar.TextToolBar(self, self)
        self.text_toolbar.hide()
        self.draw_item_toolbar = widgets.draw_item_toolbar.DrawItemToolBar(
            self, self)
        self.draw_item_toolbar.hide()
        self.group_toolbar = widgets.group_toolbar.GroupToolBar(self, self)
        self.group_toolbar.hide()
        self.image_toolbar = widgets.image_toolbar.ImageToolBar(self, self)
        self.image_toolbar.hide()
        self.table_toolbar = widgets.table_toolbar.TableToolBar(self, self)
        self.table_toolbar.hide()
        # The buttons and labels of the notes pinned to the window, by
        # note; see place_pinned_notes
        self.pinned_note_widgets = {}
        self.place_pinned_notes()

        self.apply_palette_to_color_dialogs()

        # A reminder of the shortcuts, until the user dismisses it
        self.shortcuts_hint.show_if_wanted()

        # The pages of the board, along the top of the window
        self.sheet_tabs = widgets.sheet_tabs.SheetTabs(parent, self)
        parent.addToolBar(Qt.ToolBarArea.TopToolBarArea, self.sheet_tabs)

    @property
    def filename(self):
        return self._filename

    @filename.setter
    def filename(self, value):
        self._filename = value
        self.update_window_title()
        if value:
            self.settings.update_recent_files(value)
            self.update_menu_and_actions()

    def cancel_active_modes(self):
        self.scene.cancel_active_modes()
        self.cancel_sample_color_mode()
        self.active_mode = None

    def cancel_sample_color_mode(self):
        logger.debug('Cancel sample color mode')
        self.active_mode = None
        # Back to the cursor of the tool in hand, not the arrow. Ctrl+Z
        # comes through here, and left the arrow while the stamp or the
        # pencil was still in hand, saying it had been put away.
        self.on_cursor_cleared()
        if hasattr(self, 'sample_color_widget'):
            self.sample_color_widget.hide()
            del self.sample_color_widget
        if self.scene.has_multi_selection():
            self.scene.multi_select_item.bring_to_front()

    def update_window_title(self):
        # The version goes in the title because two computers run this,
        # and the only way to tell which build a window belongs to used
        # to be opening Help - About
        app = f'{constants.APPNAME} {constants.VERSION}'
        clean = self.sheets.is_clean()
        if clean and not self.filename:
            title = app
        else:
            name = os.path.basename(self.filename or '[Untitled]')
            clean = '' if clean else '*'
            title = f'{name}{clean} - {app}'
        self.parent.setWindowTitle(title)

    def on_canvas_color_changed(self, color):
        logger.debug(f'Canvas colour changed to: {color}')
        self.setBackgroundBrush(QtGui.QBrush(QtGui.QColor(color)))
        # Bands and boxes are blended over the board's colour, and each
        # item is kept drawn: they all have to be drawn again. Not yet
        # while the window is being built, before there is a board.
        scene = getattr(self, 'scene', None)
        if isinstance(scene, QtWidgets.QGraphicsScene):
            for item in scene.items():
                item.update()

    def on_action_show_layers(self, checked):
        """Open the layers panel, or put it away behind its handle."""

        self.layers_dock.set_collapsed(not checked)
        if checked:
            self.layers_dock.tree.refresh()

    def toggle_layers_panel(self):
        """Open or put away the panel, from wherever it was asked for.

        Everything goes through the menu entry: ticking it runs the
        callback and stores the setting, so the panel, the menu and what
        is remembered for next time cannot drift apart.
        """

        qaction = actions.actions['show_layers'].qaction
        qaction.setChecked(not qaction.isChecked())

    def update_layers_handle(self):
        """Show the handle only while the panel itself is away."""

        dock = getattr(self, 'layers_dock', None)
        if dock is None:
            # The panel settles its own state while it is being built,
            # before the view has a name for it. The view puts the
            # handle right as soon as it does.
            return
        if dock.collapsed:
            self.layers_handle.set_side(
                self.parent.dockWidgetArea(dock))
            self.layers_handle.reposition()
            self.layers_handle.show()
            self.layers_handle.raise_()
        else:
            self.layers_handle.hide()
        # Out of the handle's way, or back where it was put
        self.place_tool_bar()

    def on_action_show_legend(self, checked):
        """Open the legend, or put it away behind its handle."""

        self.legend_dock.set_collapsed(not checked)

    def toggle_legend_panel(self):
        """Open or put away the legend, from wherever it was asked for."""

        qaction = actions.actions['show_legend'].qaction
        qaction.setChecked(not qaction.isChecked())

    def on_action_show_spotify(self, checked):
        """Show the Spotify player over the board, or put it away."""

        if checked:
            if self.spotify_player is None:
                self.music = NowPlaying(self)
                self.spotify_player = widgets.spotify_player.SpotifyPlayer(
                    self, self, self.music)
            self.spotify_player.open()
        elif self.spotify_player is not None:
            self.spotify_player.put_away()
        toolbar = getattr(self, 'draw_toolbar', None)
        if toolbar is not None:
            toolbar.music.setChecked(checked)

    def toggle_spotify_player(self, shown=None):
        """Show or put away the player, from wherever it was asked for.

        Through the menu entry, like the panels, so that the player, the
        menu and what is remembered for next time cannot drift apart.
        """

        qaction = actions.actions['show_spotify'].qaction
        if shown is None:
            shown = not qaction.isChecked()
        qaction.setChecked(shown)

    def update_legend_handle(self):
        """Show the handle only while the panel itself is away."""

        dock = getattr(self, 'legend_dock', None)
        if dock is None:
            return
        if dock.collapsed:
            self.legend_handle.set_side(self.parent.dockWidgetArea(dock))
            self.legend_handle.reposition()
            self.legend_handle.show()
            self.legend_handle.raise_()
        else:
            self.legend_handle.hide()
        self.place_tool_bar()

    def refresh_legend(self):
        """Follow the board's legend, however it came to change."""

        dock = getattr(self, 'legend_dock', None)
        if dock is not None:
            dock.panel.refresh()

    def set_draw_tool(self, kind):
        """Pick a drawing tool, or ``None`` to go back to selecting."""

        logger.debug(f'Drawing tool: {kind}')
        self.draw_tool = kind
        if kind is None:
            self.viewport().unsetCursor()
        else:
            self.cancel_active_modes()
            self.scene.deselect_all_items()
            self.viewport().setCursor(self.tool_cursor())
        if hasattr(self, 'draw_toolbar'):
            self.draw_toolbar.update_checked(kind)

    def on_action_text_tool(self):
        """Switch to writing notes: T, then click where one goes."""

        self.set_draw_tool(constants.TEXT_TOOL)

    def write_note_at(self, point):
        """Write where the text tool was clicked.

        A note already there is opened for writing, wherever it lives:
        that is the point of the tool, reaching a note inside a group
        without opening the group or double-clicking anything. Only
        where there is no note does it make one, and a note made on a
        group goes inside it.

        Either way the tool then steps aside: what follows is typing,
        and a T over the words being written would only be in the way.
        """

        scene_pos = self.mapToScene(point)
        titled = self.title_band_at(point)
        if titled is not None and not getattr(titled, 'locked', False):
            # A title is text too, and clicking one with the tool should
            # open it rather than lay a note over it
            self.set_draw_tool(None)
            titled.setSelected(True)
            titled.enter_title_edit_mode()
            self.update_group_toolbar()
            self.update_text_toolbar()
            return

        caption = self.image_caption_at(point)
        if caption is not None:
            # A picture's caption is text too, and clicking it with the
            # tool should open it rather than lay a note over it
            self.set_draw_tool(None)
            caption.setSelected(True)
            caption.enter_caption_edit_mode()
            self.update_image_toolbar()
            return

        existing = self.get_text_item_at(point)
        if existing is not None:
            group = self.scene.get_group_ancestor(existing)
            if group is None or not group.locked:
                self.edit_note(existing, scene_pos, group)
                return
            # A locked group keeps its contents to itself, so this
            # falls through and writes a new note on the board

        item = BeeTextItem()
        item.setScale(1 / self.get_scale())
        group = self.group_to_write_in(point, scene_pos)
        self.undo_stack.beginMacro('Write note')
        self.undo_stack.push(
            commands.InsertItems(self.scene, [item], scene_pos))
        if group is not None and not group.locked:
            self.undo_stack.push(
                commands.MoveToGroup(self.scene, [item], group))
        self.undo_stack.endMacro()

        self.set_draw_tool(None)
        item.enter_edit_mode()
        cursor = item.textCursor()
        cursor.select(QtGui.QTextCursor.SelectionType.Document)
        item.setTextCursor(cursor)

    def title_band_at(self, point):
        """An item whose title band lies under the given viewport point.

        Groups and notes both have one, and the band belongs to
        whichever of them is drawn on top. A group with no title has
        its top edge instead, where a title is written to make one.
        """

        scene_pos = self.mapToScene(point)
        # Asked of the view, which knows where a pinned note is
        for item in self.items(point):
            if not hasattr(item, 'title_opens_at'):
                continue
            if item.title_opens_at(scene_pos):
                return item
        return None

    def image_caption_at(self, point):
        """A picture whose caption band lies under the given point."""

        scene_pos = self.mapToScene(point)
        for item in self.scene.items(scene_pos):
            if getattr(item, 'TYPE', None) != BeePixmapItem.TYPE:
                continue
            if not item.shows_caption():
                continue
            if item.caption_area().contains(item.mapFromScene(scene_pos)):
                return item
        return None

    def group_to_write_in(self, point, scene_pos):
        """The group a new note clicked here should go into, if any.

        Found by its box, the way anything put on a group is: a click on
        its empty inside reaches no group item any more, since a group
        is taken up by its band.
        """

        return self.scene.group_at(scene_pos)

    def edit_note(self, item, scene_pos, group):
        """Open a note that is already there, at the word clicked on."""

        if group is not None:
            # Its contents have to be reachable before one can be edited
            self.scene.enter_group(group, item)
        self.set_draw_tool(None)
        item.setSelected(True)
        item.enter_edit_mode()
        item.put_cursor_at(item.mapFromScene(scene_pos))

    def start_drawing(self, pos):
        """Begin a new drawing at the given scene position."""

        self.drawing_points = [pos]
        # draw_width is how thick the line should look on screen, so the
        # width the item is given has to allow for the zoom: at 25% a
        # four unit line is one pixel of hairline, and at 400% it is a
        # slab. The stroke then scales with the scene like everything
        # else, keeping its size relative to what it was drawn over.
        self.drawing_item = BeeDrawItem(
            points=[[pos.x(), pos.y()]],
            kind=self.draw_tool,
            color=self.draw_color.getRgb(),
            width=self.draw_width / self.get_scale())
        self.scene.addItem(self.drawing_item)
        self.drawing_item.bring_to_front()

    def continue_drawing(self, pos, proportional=False):
        if self.draw_tool in BeeDrawItem.SHAPES:
            # A shape is the box between where the drag began and where
            # it is now; the wandering in between is not part of it
            start = self.drawing_points[0]
            if proportional:
                pos = self.square_corner(start, pos)
            self.drawing_points = [start, pos]
        else:
            self.drawing_points.append(pos)
        self.drawing_item.set_points(
            [[p.x(), p.y()] for p in self.drawing_points])
        if self.draw_tool in BeeDrawItem.FASTENING:
            # Only what can fasten promises to; a shape has no ends and
            # a sketch is not aimed at anything
            self.show_snap_preview(pos)

    @staticmethod
    def square_corner(start, pos):
        """The corner that makes the drag box square.

        Shapes fill the box they are dragged in, which is what lets one
        be drawn as an oval or an oblong. Holding Shift squares the box
        instead, so a circle comes out round and a hexagon regular.

        The side is the longer of the two the drag covered, so the shape
        reaches as far as the hand went rather than stopping short.
        """

        across = pos.x() - start.x()
        down = pos.y() - start.y()
        side = max(abs(across), abs(down))
        return QtCore.QPointF(
            start.x() + math.copysign(side, across or 1),
            start.y() + math.copysign(side, down or 1))

    def show_snap_preview(self, pos):
        """Mark the spot this end would catch on, if it would catch.

        Drawn while a line is being drawn or an end dragged, so it is
        clear that letting go here fastens it -- and to what.
        """

        target = self.snap_target_at(pos)
        self.show_marker(
            None if target is None else self.nearest_edge_point(target, pos))

    def show_marker(self, point):
        """Put the round mark at a point on the board, or take it away."""

        if point != self.snap_preview:
            self.snap_preview = point
            self.viewport().update()

    def snap_end(self, item, which, scene_pos):
        """Fasten one end of an existing drawing, if it landed on something."""

        if not item.fastens():
            return
        target = self.snap_target_at(scene_pos)
        if target is None or target is item:
            return
        item.attach_end(which, target)
        self.scene.uses_attachments = True
        item.follow_attachments()

    def finish_drawing(self):
        """Turn the drawing into a real item, or drop it if it's a dot."""

        item = self.drawing_item
        points = self.drawing_points
        self.drawing_item = None
        self.drawing_points = []
        self.snap_preview = None
        self.viewport().update()
        self.scene.removeItem(item)

        if len(points) < 2:
            logger.debug('Drawing too short, dropping it')
            return

        # Points are kept relative to the item, so it can be moved,
        # scaled and rotated like anything else
        origin = QtCore.QPointF(
            min(p.x() for p in points), min(p.y() for p in points))
        item.set_points([[p.x() - origin.x(), p.y() - origin.y()]
                         for p in points])
        item.setPos(origin)
        if item.fastens():
            self.snap_ends(item, points[0], points[-1])

        host = self.image_drawn_on(item)
        if host is None:
            self.undo_stack.push(commands.InsertItems(self.scene, [item]))
            return
        # One step to undo, not two: drawing on a picture is one act
        self.undo_stack.beginMacro('Sketch on image')
        self.undo_stack.push(commands.InsertItems(self.scene, [item]))
        self.undo_stack.push(commands.DrawOnItem(self.scene, item, host))
        self.undo_stack.endMacro()

    def image_drawn_on(self, item):
        """The picture a sketch was drawn inside, if it was drawn in one.

        Sketches only. A line is aimed from one thing to another and
        fastens its ends instead, and a shape is a shape wherever it is
        put. Decided by where the middle of the sketch fell, which is
        the same rule that decides which group something is dropped
        into.
        """

        if item.kind != BeeDrawItem.SKETCH:
            return None
        center = item.mapToScene(item.center)
        for candidate in self.scene.items(center):
            if getattr(candidate, 'TYPE', None) == BeePixmapItem.TYPE:
                return candidate
        return None

    def snap_ends(self, item, start, end):
        """Fasten either end of a new drawing to whatever it landed on.

        Notes, groups and images can all be held on to: they are the
        things a line is drawn between. The end is pulled to the
        nearest point on the item's edge, so it meets the box rather
        than stopping short of it or burying itself inside.
        """

        targets = {which: self.snap_target_at(scene_pos)
                   for which, scene_pos in (('start', start), ('end', end))}
        if targets['start'] is not None \
                and targets['start'] is targets['end']:
            # Drawn across one thing, from it to itself: held at both
            # ends, both were pulled to its nearest edge and the line
            # shrank to a dot there. It is a line drawn over it.
            return
        for which, target in targets.items():
            if target is None:
                continue
            item.attach_end(which, target)
            self.scene.uses_attachments = True
        item.follow_attachments()

    # What a line can take hold of: the things a line is drawn between.
    # Not other drawings -- a line held by a line has nothing to meet
    # the edge of, and joining two of them says nothing.
    SNAP_TYPES = ('text', 'group', 'pixmap')

    def snap_target_at(self, scene_pos):
        """The item near enough to this point to catch an end.

        Near enough is within BeeDrawItem.SNAP_DISTANCE pixels on the
        screen, whatever the zoom. A note or a picture catches an end
        dropped on it or near it; a group only one dropped near its
        edge. Inside, a group is mostly empty board -- and on a board
        laid out in groups, a line drawn between two things in one had
        both its ends caught by the group and pulled out to its sides,
        bending a curve out of shape or shrinking a line to a dot.
        """

        reach = BeeDrawItem.SNAP_DISTANCE / max(self.get_scale(), 1e-12)
        best = None
        best_distance = None
        for target in self.scene.items():
            kind = getattr(target, 'TYPE', None)
            if kind not in self.SNAP_TYPES:
                continue
            if getattr(target, 'is_pinned', False):
                # It floats over the board: a line held by it would be
                # dragged across the board whenever the board moved
                continue
            rect = target.attach_rect()
            if not rect.adjusted(-reach, -reach, reach, reach).contains(
                    scene_pos):
                continue
            edge = min(abs(scene_pos.x() - rect.left()),
                       abs(scene_pos.x() - rect.right()),
                       abs(scene_pos.y() - rect.top()),
                       abs(scene_pos.y() - rect.bottom()))
            if kind == BeeGroupItem.TYPE:
                # And nearer still: a group's box is big, and an end put
                # down inside it near a side was caught when it was meant
                # for nothing
                if edge > reach / 2:
                    continue
                distance = edge
            else:
                distance = 0 if rect.contains(scene_pos) else edge
            if best_distance is None or distance < best_distance:
                best, best_distance = target, distance
        return best

    @staticmethod
    def nearest_edge_point(target, scene_pos):
        """The closest point on the item's edge, in scene coordinates."""

        rect = target.attach_rect()
        x = min(max(scene_pos.x(), rect.left()), rect.right())
        y = min(max(scene_pos.y(), rect.top()), rect.bottom())
        # Push out to whichever side is nearest, so it sits on the edge
        # rather than floating inside the box
        gaps = ((x - rect.left(), QtCore.QPointF(rect.left(), y)),
                (rect.right() - x, QtCore.QPointF(rect.right(), y)),
                (y - rect.top(), QtCore.QPointF(x, rect.top())),
                (rect.bottom() - y, QtCore.QPointF(x, rect.bottom())))
        return min(gaps, key=lambda gap: gap[0])[1]

    def on_action_draw_color(self):
        """Set the colour for new drawings, and for any selected ones."""

        items = self.scene.selected_draw_items()
        originals = [item.color for item in items]

        def preview(color):
            for item in items:
                item.color = color
                item.update()

        color = self.pick_color_live(
            'Choose Drawing Colour', self.draw_color, preview)

        # Back to the colours they had, so the undo command records what
        # was there before rather than the last thing previewed
        for item, original in zip(items, originals):
            item.color = original
            item.update()
        if color is None:
            return
        self.draw_color = color
        if items:
            self.undo_stack.push(commands.ChangeDrawColor(items, color))

    def on_action_show_grid(self, checked):
        self.show_grid = checked
        self.viewport().update()

    def on_action_fast_reading(self, checked):
        """Draw the start of every word in bold, in the notes and the
        captions of every page, or stop.

        Only how the words are drawn changes, and not how wide they
        are: nothing moves, and nothing is saved differently.
        """

        reading.set_on(checked)
        for sheet in self.sheets:
            for item in sheet.scene.items():
                if isinstance(item, BeeTextItem):
                    item.follow_reading_font()
                    # Kept drawn as it was; see SelectableMixin
                    item.update()
                elif isinstance(item, BeePixmapItem) and item.caption:
                    item.band_text_changed()

    def on_action_snap_to_grid(self, checked):
        """Have what is moved or sized land on the grid, or not."""

        self.snap_to_grid = checked
        toolbar = getattr(self, 'draw_toolbar', None)
        if toolbar is not None:
            toolbar.snap.setChecked(checked)

    def grid_snap_step(self):
        """The spacing things land on while snapping to the grid, on the
        board -- or None while not snapping.

        The grid as it is drawn at this zoom: its finer lines once they
        are more than half in, else the coarser ones -- so that zoomed in,
        things move and grow in small steps, and zoomed out in large ones.
        """

        if not self.snap_to_grid:
            return None
        fine, coarse, fade = self.grid_levels()
        step = fine if fade >= 0.5 else coarse
        return step if step > 0 else None

    def on_grid_changed(self):
        self.viewport().update()

    # How wide a dot of the dotted grid is drawn, in screen pixels
    GRID_DOT_SIZE = 4

    # How big the mark showing where a line would fasten is drawn, on
    # screen rather than on the board, so it stays the same at any zoom.
    SNAP_MARKER_SIZE = 7

    def drawForeground(self, painter, rect):
        """The dot showing where a line being drawn would fasten, and the
        lines showing what something dragged has snapped to."""

        super().drawForeground(painter, rect)
        guides = getattr(self.scene, 'snap_guides', [])
        if guides:
            color = QtGui.QColor(*constants.COLORS['Scene:Selection'])
            pen = QtGui.QPen(color)
            pen.setCosmetic(True)
            pen.setWidth(1)
            painter.save()
            painter.setPen(pen)
            for line in guides:
                painter.drawLine(line)
            painter.restore()
        if self.snap_preview is None:
            return
        radius = self.SNAP_MARKER_SIZE / self.get_scale()
        color = QtGui.QColor(*constants.COLORS['Scene:Selection'])
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pen = QtGui.QPen(color)
        pen.setWidthF(radius / 3)
        painter.setPen(pen)
        painter.setBrush(QtGui.QBrush(QtGui.QColor(
            color.red(), color.green(), color.blue(), 110)))
        painter.drawEllipse(self.snap_preview, radius, radius)

    def drawBackground(self, painter, rect):
        """Draws the canvas background, and the grid on top of it.

        The grid lives on the view rather than the scene so that it
        never ends up in exported images, which render the scene.
        """

        super().drawBackground(painter, rect)
        if not self.show_grid:
            return

        fine, coarse, fade = self.grid_levels()
        dots = self.settings.valueOrDefault('View/grid_style') == 'dots'
        # The finer level first and faded, the coarser one over it at
        # full strength. Every second line of the fine grid is a coarse
        # line, so what this actually does is bring the lines in
        # between in and out.
        if fade > 0.02:
            self.draw_grid(painter, rect, fine, fade, dots)
        self.draw_grid(painter, rect, coarse, 1, dots)

    def grid_levels(self):
        """The two spacings to draw, and how far the finer one is in.

        A grid tied to the board has to change spacing somewhere, or it
        turns into a wall zoomed out and vanishes zoomed in. What was
        being noticed was not the change itself but its suddenness: a
        whole set of lines arriving between one turn of the wheel and
        the next.

        So two are drawn at once, an octave apart, and the finer of
        them fades in as it is approached and out again as it gets too
        close. Every second line of the finer grid is a line of the
        coarser one, so nothing ever moves: lines only come in and go
        out between the ones that stay.
        """

        zoom = self.get_scale()
        base = self.settings.valueOrDefault('View/grid_size')
        if zoom <= 0 or base <= 0:
            return base, base * 2, 0

        # What the grid looks like at the board's own size is what the
        # settings ask for, reined in so it is never a mess or a pair
        # of lines
        on_screen = min(self.GRID_MAX_SPACING,
                        max(self.GRID_MIN_SPACING, base))
        octaves = math.log2(on_screen / zoom / base)
        whole = math.floor(octaves)
        fine = base * 2 ** whole
        return fine, fine * 2, 1 - (octaves - whole)

    def draw_grid(self, painter, rect, step, fade, dots):
        """One level of the grid, at the given strength."""

        color = QtGui.QColor(
            self.settings.valueOrDefault('View/grid_color'))
        color.setAlphaF(color.alphaF() * fade)
        pen = QtGui.QPen(color)
        # Keep lines one pixel wide whatever the zoom level
        pen.setCosmetic(True)

        across = self.grid_positions(rect.left(), rect.right(), step)
        down = self.grid_positions(rect.top(), rect.bottom(), step)
        if dots:
            self.draw_grid_dots(painter, pen, across, down)
            return

        self.draw_grid_lines(painter, pen, across, down)

    def draw_grid_lines(self, painter, pen, across, down):
        """The ruled grid, drawn on the screen rather than on the board.

        In device coordinates, like the dots, and for the same two
        reasons. A line landing on a fractional pixel is spread over
        its neighbours, so a one-pixel line came out two pixels of
        half-strength at some zooms; and drawing through the board's
        transform with a cosmetic pen was, on a real board, most of
        what a zoom frame cost -- more than every picture on it put
        together. Antialiasing goes off with it: these are upright and
        across and a pixel wide, so it has nothing to smooth.
        """

        view = self.viewport().rect()
        columns = sorted({round(self.mapFromScene(QtCore.QPointF(x, 0)).x())
                          for x in across})
        rows = sorted({round(self.mapFromScene(QtCore.QPointF(0, y)).y())
                       for y in down})

        painter.save()
        painter.setTransform(QtGui.QTransform())
        painter.setRenderHint(painter.RenderHint.Antialiasing, False)
        # Filled rectangles a pixel wide rather than drawn lines. On
        # whole pixels the two come out identical, and the line
        # rasteriser is the slower of the two by half again -- which on
        # a board being zoomed is worth more than it sounds, since a
        # single turn of the wheel is eased out over a dozen frames.
        # All of them in one go: one at a time, the forty or so of them
        # came to over a millisecond of every frame, most of it spent
        # passing each one over to Qt
        height = view.height()
        width = view.width()
        lines = ([QtCore.QRect(x, 0, 1, height) for x in columns]
                 + [QtCore.QRect(0, y, width, 1) for y in rows])
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QBrush(pen.color()))
        painter.drawRects(lines)
        painter.restore()

    def draw_grid_dots(self, painter, pen, across, down):
        """A dot where the lines would have crossed.

        Drawn on whole screen pixels rather than at the point of the
        board the dot belongs to. Those points land wherever the zoom
        puts them, and a round dot on a fractional pixel is spread over
        its neighbours: the same dot measured two pixels across at one
        zoom and five at another, which is the difference that gets
        noticed.

        Wider than the lines because it has to be. The grid colour is
        chosen to be barely there, and a dot the width of a line is one
        pixel of it: against the ruled grid on the same screen that
        came to twelve pixels of ink where the lines came to five
        thousand.
        """

        pen.setWidth(self.GRID_DOT_SIZE)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)

        painter.save()
        painter.setTransform(QtGui.QTransform())
        painter.setPen(pen)
        painter.drawPoints([
            QtCore.QPointF(round(point.x()), round(point.y()))
            for point in (self.mapFromScene(QtCore.QPointF(x, y))
                          for x in across for y in down)])
        painter.restore()

    @staticmethod
    def grid_positions(start, end, step):
        """Where the grid falls between the two, in scene coordinates."""

        positions = []
        at = start - (start % step)
        while at < end:
            positions.append(at)
            at += step
        return positions

    def on_scene_changed(self, region):
        # Anything that moves or resizes an item lands here, which is
        # what keeps the bars stuck to what they act on
        self.update_pinned_toolbars()
        self.repaint_beyond_count(region)
        if not self.scene.items():
            logger.debug('No items in scene')
            self.setTransform(QtGui.QTransform())
            self.actiongroup_set_enabled('active_when_items_in_scene', False)
            if len(self.sheets) == 1:
                self.welcome_overlay.setFocus()
                self.clearFocus()
                self.welcome_overlay.show()
            else:
                # A page with nothing on it yet, of a board that has
                # others. Opening a board from the welcome list would
                # replace them all; and there is something to save.
                self.setFocus()
                self.welcome_overlay.clearFocus()
                self.welcome_overlay.hide()
                if self.sheets.any_items():
                    for action in ('save', 'save_as'):
                        actions.actions[action].qaction.setEnabled(True)
        else:
            self.setFocus()
            self.welcome_overlay.clearFocus()
            self.welcome_overlay.hide()
            self.actiongroup_set_enabled('active_when_items_in_scene', True)
        self.recalc_scene_rect()

    def repaint_beyond_count(self, region):
        """Repaint the whole window for a change Qt cannot count in it.

        Qt repaints what changed by turning it into the window's pixels,
        in whole numbers, which run out at two thousand million; a
        change reaching further is dropped without a word. Taking
        anything off the board asks for the whole board to be repainted,
        and the board as Qt measures it takes in everything that was
        ever on it. On the real board, stamps thrown far away by 18.7
        made that 10^301 units across, and a stamp undone stayed on the
        screen until something else was drawn where it had been.
        """

        transform = self.viewportTransform()
        # None when called by hand, as a board finishes loading
        for rect in region or ():
            seen = transform.mapRect(rect)
            if max(abs(seen.left()), abs(seen.right()), abs(seen.top()),
                   abs(seen.bottom())) > self.PIXEL_LIMIT:
                self.viewport().update()
                return

    def on_can_redo_changed(self, can_redo):
        self.actiongroup_set_enabled('active_when_can_redo', can_redo)

    def on_can_undo_changed(self, can_undo):
        self.actiongroup_set_enabled('active_when_can_undo', can_undo)

    def on_undo_clean_changed(self, clean):
        self.update_window_title()

    # The pages of the board; see beeref/sheets.py

    def watch_sheet(self, sheet):
        """Whether it has changes counts whichever page is shown."""

        sheet.undo_stack.cleanChanged.connect(self.on_undo_clean_changed)
        sheet.undo_stack.cleanChanged.connect(self.on_clean_for_elsewhere)

    def connect_current_sheet(self):
        self.scene.changed.connect(self.on_scene_changed)
        self.scene.selectionChanged.connect(self.on_selection_changed)
        self.scene.cursor_changed.connect(self.on_cursor_changed)
        self.scene.cursor_cleared.connect(self.on_cursor_cleared)
        self.undo_stack.canRedoChanged.connect(self.on_can_redo_changed)
        self.undo_stack.canUndoChanged.connect(self.on_can_undo_changed)

    def disconnect_current_sheet(self):
        self.scene.changed.disconnect(self.on_scene_changed)
        self.scene.selectionChanged.disconnect(self.on_selection_changed)
        self.scene.cursor_changed.disconnect(self.on_cursor_changed)
        self.scene.cursor_cleared.disconnect(self.on_cursor_cleared)
        self.undo_stack.canRedoChanged.disconnect(self.on_can_redo_changed)
        self.undo_stack.canUndoChanged.disconnect(self.on_can_undo_changed)

    def busy_with_file(self):
        worker = getattr(self, 'worker', None)
        return worker is not None and worker.isRunning()

    def choose_sheet(self, sheet):
        """Go to a page; not while the board is being read or written,
        which has what is on the page to hand."""

        if not self.busy_with_file():
            self.show_sheet(sheet)

    def show_sheet(self, sheet):
        """Put another page in the window, as it was last looked at."""

        current = self.sheets.current
        if sheet is current:
            return
        logger.debug(f'Going to page {sheet.name}')
        self.leave_current_sheet()
        current.view_state = (
            QtGui.QTransform(self.transform()),
            self.mapToScene(self.viewport().rect().center()))
        # Copied here, pasted there
        sheet.scene.internal_clipboard = self.scene.internal_clipboard
        sheet.scene.internal_clipboard_places = (
            self.scene.internal_clipboard_places)

        self.disconnect_current_sheet()
        self.sheets.current = sheet
        self.scene = sheet.scene
        self.undo_stack = sheet.undo_stack
        self.connect_current_sheet()
        self.setScene(self.scene)
        self.layers_dock.tree.set_scene(self.scene)

        if sheet.view_state is not None:
            transform, center = sheet.view_state
            self.recalc_scene_rect()
            self.setTransform(transform)
            self.centerOn(center)
        elif self.scene.items():
            self.on_action_fit_scene()
        else:
            self.setTransform(QtGui.QTransform())
        self.scene.on_view_scale_change()

        # Nothing that signals when another page's history is put in
        self.on_can_undo_changed(self.undo_stack.canUndo())
        self.on_can_redo_changed(self.undo_stack.canRedo())
        self.on_selection_changed()
        self.on_scene_changed(None)
        self.refresh_legend()
        self.place_pinned_notes()
        self.refresh_sheet_tabs()

    def leave_current_sheet(self):
        """Finish whatever is under way on the page being left."""

        self.cancel_active_modes()
        self.end_quick_zoom()
        self.zoom_timer.stop()
        self.pending_zoom = 0
        self.previous_transform = None
        self.snap_preview = None
        if self.drawing_item is not None:
            self.finish_drawing()
        if getattr(self, 'find_bar', None) is not None:
            self.forget_before_search()
        self.text_search_index = -1
        # What is being written is kept, as on clicking away from it
        if self.scene.edit_item:
            self.scene.edit_item.exit_edit_mode()
        if self.scene.title_item is not None:
            self.scene.title_item.exit_title_edit_mode()
        if self.scene.caption_item is not None:
            self.scene.caption_item.exit_caption_edit_mode()
        self.scene.deselect_all_items()
        self.scene.clearFocus()

    def refresh_sheet_tabs(self):
        tabs = getattr(self, 'sheet_tabs', None)
        if tabs is not None:
            tabs.refresh()

    def sheets_changed(self):
        """Something about the pages to save, with no history to show."""

        self.sheets.changed = True
        self.update_window_title()
        self.refresh_sheet_tabs()

    def on_action_new_sheet(self):
        if self.busy_with_file():
            return
        sheet = self.sheets.add()
        self.watch_sheet(sheet)
        self.sheets_changed()
        self.choose_sheet(sheet)

    def step_sheet(self, step):
        count = len(self.sheets)
        index = self.sheets.sheets.index(self.sheets.current)
        self.choose_sheet(self.sheets.sheets[(index + step) % count])

    def on_action_next_sheet(self):
        self.step_sheet(1)

    def on_action_previous_sheet(self):
        self.step_sheet(-1)

    def rename_sheet(self, sheet, name):
        name = name.strip()
        if name and name != sheet.name:
            sheet.name = name
            self.sheets_changed()

    def move_sheet(self, start, end):
        self.sheets.move(start, end)
        self.sheets_changed()

    def pick_sheet_color(self, sheet):
        """Colour a page's tab, and nothing else: the board keeps the
        colour it has."""

        before = sheet.color

        def preview(color):
            sheet.color = color.getRgb() if color.isValid() else None
            self.refresh_sheet_tabs()

        initial = QtGui.QColor(*before) if before else QtGui.QColor(
            *constants.COLORS['Active:Highlight'])
        color = self.pick_color_live(
            'Page colour', initial, preview, alpha=False,
            none_label='No colour')
        sheet.color = before
        if color is not None:
            chosen = color.getRgb() if color.isValid() else None
            if chosen != before:
                sheet.color = chosen
                self.sheets_changed()
        self.refresh_sheet_tabs()

    def delete_sheet(self, sheet):
        """Take a page away, with all that is on it. There is no history
        that could bring it back, so it is asked first when anything
        would be lost."""

        if len(self.sheets) < 2:
            return
        if sheet.scene.items() or not sheet.undo_stack.isClean():
            button = QtWidgets.QMessageBox.StandardButton
            answer = QtWidgets.QMessageBox.question(
                self,
                'Delete page?',
                f'Delete "{sheet.name}" and everything on it? '
                'This cannot be undone.',
                button.Yes | button.Cancel,
                button.Cancel)
            if answer != button.Yes:
                return
        if self.busy_with_file():
            return
        if sheet is self.sheets.current:
            index = self.sheets.sheets.index(sheet)
            neighbour = self.sheets.sheets[index + 1 if index == 0
                                           else index - 1]
            self.show_sheet(neighbour)
        self.sheets.remove(sheet)
        self.sheets_changed()
        self.on_scene_changed(None)

    def get_text_item_at(self, point):
        """The topmost text item at the given view position, if any.

        Asked of the view rather than the board: it knows the zoom, which
        a note pinned to the window ignores, so the board alone would
        look for it in the wrong place.
        """

        for item in self.items(point):
            # Not every item in the scene is a user item (e.g. the
            # multi-select rectangle), so TYPE may be missing
            if getattr(item, 'TYPE', None) == 'text':
                return item

    def get_item_at(self, point):
        """The topmost item at the given view position, if any.

        Groups themselves are skipped, so this finds what is inside
        them rather than the group. Asked of the view, as above.
        """

        for item in self.items(point):
            if not hasattr(item, 'save_id'):
                continue
            if getattr(item, 'TYPE', None) == BeeGroupItem.TYPE:
                continue
            return item

    def get_group_at(self, point):
        """The group a click at the given view position is about, if any.

        An open group by its band, which is what it is taken up by: what
        is inside it answers for itself. A locked group anywhere, since
        it is one piece -- the outermost locked one, if they are nested.
        """

        item, _inside = self.scene.item_or_group_inside_at(
            self.mapToScene(point))
        if item is None:
            return None
        locked = [group for group in self.scene.group_chain(item)
                  if group.locked]
        if locked:
            return locked[-1]
        if getattr(item, 'TYPE', None) == BeeGroupItem.TYPE:
            return item
        return None

    # Where the menu of a right click was opened, while it is open
    context_menu_pos = None

    def on_context_menu(self, point):
        # Paste from the menu goes where it was opened
        self.context_menu_pos = self.mapToScene(point)
        try:
            self.show_context_menu(point)
        finally:
            self.context_menu_pos = None

    def add_spelling_actions(self, item, menu):
        """Offer what a word no language knows might have been meant to
        be, at the top of the menu, when it was right-clicked while being
        written. Returns the entries added, to be taken out again.
        """

        found = item.misspelt_word_at_cursor() if item.edit_mode else None
        if found is None:
            return []
        start, end, line = found
        word = item.document().toPlainText()[start:end]
        added = []
        suggestions = speller.suggestions(word, line)
        for suggestion in suggestions:
            action = QtGui.QAction(suggestion, menu)
            font = action.font()
            font.setBold(True)
            action.setFont(font)
            action.triggered.connect(
                partial(item.replace_words, start, end, suggestion))
            added.append(action)
        if not suggestions:
            action = QtGui.QAction('No suggestions', menu)
            action.setEnabled(False)
            added.append(action)
        action = QtGui.QAction(f'Add “{word}” to Dictionary', menu)
        action.triggered.connect(partial(self.add_to_dictionary, item, word))
        added.append(action)
        separator = QtGui.QAction(menu)
        separator.setSeparator(True)
        added.append(separator)
        first = menu.actions()[0] if menu.actions() else None
        menu.insertActions(first, added)
        return added

    def add_to_dictionary(self, item, word):
        speller.add_word(word)
        item.update()

    def on_spelling_ready(self):
        # The note being written in, written before the dictionaries
        # were read, can be underlined now
        item = self.scene.edit_item
        if item is not None:
            item.update()

    def show_context_menu(self, point):
        # Text items offer the text options, even inside a group, so
        # that their colours stay reachable
        item = self.get_text_item_at(point)
        group = self.scene.get_group_ancestor(item) if item else None
        if item is not None and not (group is not None and group.locked):
            if group is not None:
                # The item has to be reachable for the options to apply
                self.scene.enter_group(group, item)
            elif not item.isSelected():
                self.scene.deselect_all_items()
                item.setSelected(True)
            # Work the table commands from the cell that was clicked
            item.put_cursor_at(item.mapFromScene(self.mapToScene(point)))
            self.update_table_actions()
            added = self.add_spelling_actions(item, self.text_context_menu)
            try:
                self.text_context_menu.exec(self.mapToGlobal(point))
            finally:
                for action in added:
                    self.text_context_menu.removeAction(action)
                    action.deleteLater()
            return

        # Images offer their own options the same way, so that cropping
        # and the stacking order are a click away rather than buried in
        # the long menu
        item = self.get_item_at(point)
        group = self.scene.get_group_ancestor(item) if item else None
        if (item is not None
                and getattr(item, 'TYPE', None) == BeePixmapItem.TYPE
                and not (group is not None and group.locked)):
            if group is not None:
                self.scene.enter_group(group, item)
            elif not item.isSelected():
                self.scene.deselect_all_items()
                item.setSelected(True)
            self.image_context_menu.exec(self.mapToGlobal(point))
            return

        # Anything else inside a group offers its own actions, with the
        # group opened up so they apply. The full menu still holds the
        # group's own actions.
        if item is not None and group is not None and not group.locked:
            self.scene.enter_group(group, item)
            self.context_menu.exec(self.mapToGlobal(point))
            return

        group = self.get_group_at(point)
        if group is not None:
            if not group.isSelected():
                self.scene.deselect_all_items()
                group.setSelected(True)
            actions.actions['lock_group'].qaction.setChecked(group.locked)
            self.group_context_menu.exec(self.mapToGlobal(point))
            return

        self.context_menu.exec(self.mapToGlobal(point))

    def get_supported_image_formats(self, cls):
        formats = []

        for f in cls.supportedImageFormats():
            string = f'*.{f.data().decode()}'
            formats.extend((string, string.upper()))
        return ' '.join(formats)

    def get_view_center(self):
        return QtCore.QPoint(round(self.size().width() / 2),
                             round(self.size().height() / 2))

    # How often what is opened of pictures no longer seen is let go, in
    # milliseconds
    PICTURE_TRIM_INTERVAL = 3000

    # How much memory the items kept drawn may take between them: a
    # board seen whole takes a few tens of megabytes
    DRAWN_ITEMS_MB = 128

    def trim_opened_pictures(self):
        """Let go of what is opened of pictures no longer in sight.

        What each picture in view last drew is kept, however long ago
        that was, so that coming back to a board left alone does not
        start from blurry copies. See imagecache.OpenedPictures.trim.
        """

        rect = self.mapToScene(self.viewport().rect()).boundingRect()
        in_view = {}
        for item in self.scene.items(rect):
            if (getattr(item, 'TYPE', None) == BeePixmapItem.TYPE
                    and item.painted is not None):
                in_view[item.image_key] = item.painted
        imagecache.opened_pictures().trim(in_view)

    def clear_scene(self):
        logging.debug('Clearing scene...')
        self.cancel_active_modes()
        self.end_quick_zoom()
        if self.sheets.current is not self.sheets.first:
            self.show_sheet(self.sheets.first)
        # Before the items go: the layers panel holds on to each of them
        dock = getattr(self, 'layers_dock', None)
        if dock is not None:
            dock.tree.forget_items()
        # Nowhere on the next board to go back to
        if getattr(self, 'find_bar', None) is not None:
            self.forget_before_search()
        # A link pasted on the board being closed is not wanted on the
        # next one
        for preview in self.link_previews:
            preview.cancel()
        self.link_previews = []
        self.scene.clear()
        # Back to the one page a new board has
        self.sheets.reset()
        self.refresh_sheet_tabs()
        # Nothing of the old board's pictures is wanted any more
        imagecache.opened_pictures().clear()
        self.refresh_legend()
        self.undo_stack.clear()
        self.filename = None
        self.on_disk.forget()
        self.forget_elsewhere()
        self.setTransform(QtGui.QTransform())

    def reset_previous_transform(self, toggle_item=None):
        if (self.previous_transform
                and self.previous_transform['toggle_item'] != toggle_item):
            self.previous_transform = None

    def fit_rect(self, rect, toggle_item=None):
        if toggle_item and self.previous_transform:
            logger.debug('Fit view: Reset to previous')
            self.setTransform(self.previous_transform['transform'])
            self.centerOn(self.previous_transform['center'])
            self.previous_transform = None
            return
        if toggle_item:
            self.previous_transform = {
                'toggle_item': toggle_item,
                'transform': QtGui.QTransform(self.transform()),
                'center': self.mapToScene(self.get_view_center()),
            }
        else:
            self.previous_transform = None

        logger.debug(f'Fit view: {rect}')
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
        self.recalc_scene_rect()
        # It seems to be more reliable when we fit a second time
        # Sometimes a changing scene rect can mess up the fitting
        self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
        limit = self.zoom_in_limit()
        if self.get_scale() > limit:
            # Something small, far out on a big board: as close as the
            # window can count to, rather than past it, where it would
            # no longer scroll at all
            self.setTransform(QtGui.QTransform.fromScale(limit, limit))
            self.recalc_scene_rect()
            self.centerOn(rect.center())
        # Qt's own fitting passes by setTransform and scale here, so the
        # pinned notes and the bars are told of the new zoom directly
        self.update_pinned_toolbars()
        logger.trace('Fit view done')

    def get_confirmation_unsaved_changes(self, msg):
        """Ask what to do with changes that are not on disk yet.

        The board is about to be thrown away, so the chance to keep it
        is offered here rather than left to be remembered: saving is
        the third answer, not something to go and do first.
        """

        confirm = self.settings.valueOrDefault('Save/confirm_close_unsaved')
        if not confirm or self.sheets.is_clean():
            return True

        button = QtWidgets.QMessageBox.StandardButton
        answer = QtWidgets.QMessageBox.question(
            self,
            'Save your changes?',
            msg,
            button.Save | button.Discard | button.Cancel,
            button.Save)
        if answer == button.Save:
            return self.save_and_wait()
        return answer == button.Discard

    def save_and_wait(self):
        """Save the board and say whether it is safely on disk.

        Saving runs in a thread of its own behind a progress bar, and
        what asked for it is about to close the board, so it has to
        wait for the answer instead of taking the save on trust.
        """

        started_with = getattr(self, 'worker', None)
        self.on_action_save()
        worker = getattr(self, 'worker', None)
        if worker is None or worker is started_with:
            # Save As was needed and the file dialog was dismissed
            return False

        waiting = QtCore.QEventLoop()
        worker.finished.connect(waiting.quit)
        if worker.isRunning():
            waiting.exec()
        # Saving marks the undo stack clean; a failed save does not
        return self.sheets.is_clean()

    def on_action_new_scene(self):
        confirm = self.get_confirmation_unsaved_changes(
            'This board has changes that are not saved. '
            'Save them before opening another board?')
        if confirm:
            self.clear_scene()

    def on_action_fit_scene(self):
        # Measured afresh, whatever has been kept: this is the one place
        # where a board reaching a little further than kept would show
        self.scene.forget_extent()
        self.fit_rect(self.scene.itemsBoundingRect())

    def on_action_fit_selection(self):
        self.fit_rect(self.scene.itemsBoundingRect(selection_only=True))

    def on_action_fullscreen(self, checked):
        if checked:
            self.parent.showFullScreen()
        else:
            self.parent.showNormal()

    def on_action_always_on_top(self, checked):
        self.parent.setWindowFlag(
            Qt.WindowType.WindowStaysOnTopHint, on=checked)
        self.parent.destroy()
        self.parent.create()
        self.parent.show()

    def on_action_show_scrollbars(self, checked):
        if checked:
            self.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            self.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        else:
            self.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def on_action_show_menubar(self, checked):
        if checked:
            self.parent.setMenuBar(self.create_menubar())
        else:
            self.parent.setMenuBar(None)

    def on_action_show_titlebar(self, checked):
        self.parent.setWindowFlag(
            Qt.WindowType.FramelessWindowHint, on=not checked)
        self.parent.destroy()
        self.parent.create()
        self.parent.show()

    def on_action_move_window(self):
        if self.welcome_overlay.isHidden():
            self.on_action_movewin_mode()
        else:
            self.welcome_overlay.on_action_movewin_mode()

    def on_action_undo(self):
        logger.debug('Undo: %s' % self.undo_stack.undoText())
        self.cancel_active_modes()
        self.undo_stack.undo()

    def on_action_redo(self):
        logger.debug('Redo: %s' % self.undo_stack.redoText())
        self.cancel_active_modes()
        self.undo_stack.redo()

    def on_action_select_all(self):
        self.scene.select_all_items()

    def on_action_deselect_all(self):
        self.scene.deselect_all_items()

    def on_action_delete_items(self):
        logger.debug('Deleting items...')
        self.cancel_active_modes()
        self.undo_stack.push(
            commands.DeleteItems(
                self.scene, self.scene.selectedItems(user_only=True)))

    def on_action_cut(self):
        logger.debug('Cutting items...')
        self.on_action_copy()
        self.undo_stack.push(
            commands.DeleteItems(
                self.scene, self.scene.selectedItems(user_only=True)))

    def on_action_raise_to_top(self):
        self.scene.raise_to_top()

    def on_action_lower_to_bottom(self):
        self.scene.lower_to_bottom()

    def on_action_normalize_height(self):
        self.scene.normalize_height()

    def on_action_normalize_width(self):
        self.scene.normalize_width()

    def on_action_normalize_size(self):
        self.scene.normalize_size()

    def on_action_arrange_horizontal(self):
        self.scene.arrange()

    def on_action_arrange_vertical(self):
        self.scene.arrange(vertical=True)

    def on_action_arrange_optimal(self):
        self.scene.arrange_optimal()

    def on_action_arrange_square(self):
        self.scene.arrange_square()

    def on_action_change_opacity(self):
        images = list(filter(
            lambda item: item.is_image,
            self.scene.selectedItems(user_only=True)))
        widgets.ChangeOpacityDialog(self, images, self.undo_stack)

    def on_action_grayscale(self, checked):
        images = list(filter(
            lambda item: item.is_image,
            self.scene.selectedItems(user_only=True)))
        if images:
            self.undo_stack.push(
                commands.ToggleGrayscale(images, checked))

    def on_action_group_items(self):
        items = self.scene.gathered_for_grouping(
            self.scene.selectedItems(user_only=True))
        if not items:
            return
        logger.debug(f'Grouping {len(items)} items')
        self.undo_stack.push(
            commands.GroupItems(self.scene, items, BeeGroupItem()))

    def on_action_ungroup_items(self):
        groups = [item for item in self.scene.selectedItems(user_only=True)
                  if item.TYPE == BeeGroupItem.TYPE]
        if not groups:
            widgets.BeeNotification(self, 'No group selected')
            return
        logger.debug(f'Ungrouping {len(groups)} groups')
        self.undo_stack.push(commands.UngroupItems(self.scene, groups))

    def on_action_lock_group(self, checked):
        groups = [item for item in self.scene.selectedItems(user_only=True)
                  if item.TYPE == BeeGroupItem.TYPE]
        for group in groups:
            logger.debug(f'Setting locked for {group} to {checked}')
            group.locked = checked
            # What is inside can be picked out on its own, or no longer
            group.set_children_interactive()
            group.touch()
            if checked and self.scene.active_group is group:
                self.scene.exit_group()

    # Space left between the picker and what it is recolouring
    DIALOG_GAP = 16

    def move_dialog_beside_selection(self, dialog):
        """Put a dialog next to the selection instead of over it.

        Previewing a colour is pointless if the picker is covering the
        thing being coloured, and dialogs open centred on their parent,
        which is exactly where the selection usually is. Prefers the
        right of the selection, falls back to its left, and stays on the
        screen either way.
        """

        items = self.scene.selectedItems(user_only=True)
        if not items:
            return
        dialog.adjustSize()
        size = dialog.sizeHint()

        rect = items[0].sceneBoundingRect()
        for item in items[1:]:
            rect = rect.united(item.sceneBoundingRect())
        on_view = self.mapFromScene(rect).boundingRect()
        topleft = self.viewport().mapToGlobal(on_view.topLeft())
        topright = self.viewport().mapToGlobal(on_view.topRight())

        screen = self.screen().availableGeometry()
        x = topright.x() + self.DIALOG_GAP
        if x + size.width() > screen.right():
            x = topleft.x() - self.DIALOG_GAP - size.width()
        x = max(screen.left(), min(x, screen.right() - size.width()))
        y = max(screen.top(),
                min(topleft.y(), screen.bottom() - size.height()))
        dialog.move(x, y)

    @staticmethod
    def apply_palette_to_color_dialogs():
        """Put our palette in the colour picker's swatches.

        The grid holds 48, and the palette leads with black -- which is
        also the first of the greys offered under the grid, so it would
        be there twice. Skipping it leaves room for one more colour
        rather than a gap.

        The setters are static, so this reaches every colour dialog the
        application opens, including the ones in the settings.
        """

        colors = [color for color in BeeAssets().palette
                  if color != QtGui.QColor(0, 0, 0)]
        for i, color in enumerate(colors[:48]):
            QtWidgets.QColorDialog.setStandardColor(i, color)

    def pick_color_live(self, title, initial, preview, alpha=True,
                        none_label=None):
        """Ask for a colour, showing each choice on the board as it is made.

        ``QColorDialog.getColor()`` reports nothing until OK is pressed,
        so a colour can only be judged against the dialog's own swatch
        rather than against the board it will sit on. Driving the dialog
        directly gives ``currentColorChanged``, which fires on every
        change.

        Returns the chosen colour, or None if the dialog was cancelled.
        With ``none_label``, the dialog also has a button for no colour
        at all, which says that when pointed at, and which is previewed
        and returned as an invalid colour.

        The preview writes straight to the items and deliberately does
        not touch the undo stack, so the caller has to put the original
        colours back afterwards -- see the callers below for why that
        matters even when the dialog was accepted.
        """

        dialog = QtWidgets.QColorDialog(initial, self)
        dialog.setWindowTitle(title)
        if alpha:
            dialog.setOption(
                QtWidgets.QColorDialog.ColorDialogOption.ShowAlphaChannel)
        dialog.currentColorChanged.connect(preview)
        widgets.color_dialog.simplify_color_dialog(
            dialog, self.scene.legend)
        chose_none = []
        if none_label:
            def choose_none():
                chose_none.append(True)
                preview(QtGui.QColor())
                dialog.accept()

            widgets.color_dialog.add_no_color_button(
                dialog, none_label, choose_none)
        # After simplifying, so the dialog is placed at the size it
        # ends up being rather than the size Qt built it at
        self.move_dialog_beside_selection(dialog)
        accepted = dialog.exec()
        if chose_none:
            return QtGui.QColor()
        color = dialog.currentColor()
        if accepted and color.isValid():
            return color
        return None

    def on_action_group_title(self):
        """Write the title on the group itself."""

        groups = self.scene.selected_groups()
        if not groups:
            widgets.BeeNotification(self, 'No group selected')
            return
        self.set_draw_tool(None)
        groups[0].enter_title_edit_mode()
        self.update_group_toolbar()

    def reveal(self, rect):
        """Scroll until the given part of the board is in sight.

        A band that has just been opened for writing can be off the
        edge of the window: it is added above a group or below a
        picture, and on a big one it is thousands of units of it, so it
        opens somewhere nothing can be seen of it and the writing goes
        on blind.
        """

        self.ensureVisible(rect, self.REVEAL_MARGIN, self.REVEAL_MARGIN)

    def item_being_titled(self, kind=None):
        """The item whose title is being written, if one is.

        A kind narrows it to groups or to notes, so that the colour
        button on one bar cannot act on what the other bar is writing.
        """

        item = self.scene.title_item
        if item is None:
            return None
        if kind is not None and getattr(item, 'TYPE', None) != kind:
            return None
        return item

    def group_being_titled(self):
        """The group whose title is being written, if one is."""

        return self.item_being_titled(BeeGroupItem.TYPE)

    def titled_items(self, kind, selected):
        """What a title command acts on, and whether there is anything.

        While a title is being written it is that one item, whatever
        else happens to be selected.
        """

        writing = self.item_being_titled(kind)
        return [writing] if writing is not None else selected

    def pick_title_color(self, items):
        """Ask for a colour for the title band, showing it as it is picked.

        The band is only visible once there are words in it, so this is
        offered where the words are: the same button that colours an
        item colours its title while the title is being written.
        """

        originals = [item.header_color for item in items]

        def preview(color):
            for item in items:
                item.header_color = color
                item.refresh_title_editor()
                item.update()

        color = self.pick_color_live(
            'Choose Title Colour',
            items[0].header_color or items[0].default_header_color(),
            preview)

        for item, original in zip(items, originals):
            item.header_color = original
            item.refresh_title_editor()
            item.update()
        if color is None:
            return
        self.undo_stack.push(commands.ChangeTitle(
            items, items[0].title, color, items[0].title_align))
        for item in items:
            item.refresh_title_editor()

    def set_title_align(self, kind, items, align):
        """Put the title of the given items left or centred."""

        if self.item_being_titled(kind) is not None:
            # Mid-writing there is nothing to record yet; the title is
            # still in the editor and goes on the stack when it is done
            for item in items:
                item.title_align = align
                item.refresh_title_editor()
                item.update()
        else:
            self.undo_stack.push(commands.ChangeTitle(
                items, items[0].title, items[0].header_color, align))

    def on_action_group_title_color(self):
        groups = self.titled_items(
            BeeGroupItem.TYPE, self.scene.selected_groups())
        if not groups:
            widgets.BeeNotification(self, 'No group selected')
            return
        self.pick_title_color(groups)

    def set_group_title_align(self, align):
        """Put the title of the selected groups left or centred."""

        groups = self.titled_items(
            BeeGroupItem.TYPE, self.scene.selected_groups())
        if not groups:
            widgets.BeeNotification(self, 'No group selected')
            return
        self.set_title_align(BeeGroupItem.TYPE, groups, align)
        self.update_group_toolbar()

    def on_action_group_title_align_left(self):
        self.set_group_title_align(BeeGroupItem.TITLE_LEFT)

    def on_action_group_title_align_center(self):
        self.set_group_title_align(BeeGroupItem.TITLE_CENTER)

    def on_action_text_title(self):
        """Write the title on the note itself."""

        items = self.scene.selected_text_items()
        if not items:
            widgets.BeeNotification(self, 'No text selected')
            return
        self.set_draw_tool(None)
        items[0].enter_title_edit_mode()
        self.update_text_toolbar()

    def on_action_text_title_color(self):
        items = self.titled_items(
            BeeTextItem.TYPE, self.scene.selected_text_items())
        if not items:
            widgets.BeeNotification(self, 'No text selected')
            return
        self.pick_title_color(items)

    def set_text_title_align(self, align):
        """Put the title of the selected notes left or centred."""

        items = self.titled_items(
            BeeTextItem.TYPE, self.scene.selected_text_items())
        if not items:
            widgets.BeeNotification(self, 'No text selected')
            return
        self.set_title_align(BeeTextItem.TYPE, items, align)
        self.update_text_toolbar()

    def on_action_text_title_align_left(self):
        self.set_text_title_align(BeeTextItem.TITLE_LEFT)

    def on_action_text_title_align_center(self):
        self.set_text_title_align(BeeTextItem.TITLE_CENTER)

    def on_action_group_box_color(self):
        groups = [item for item in self.scene.selectedItems(user_only=True)
                  if item.TYPE == BeeGroupItem.TYPE]
        if not groups:
            widgets.BeeNotification(self, 'No group selected')
            return
        originals = [group.box_color for group in groups]

        def preview(color):
            for group in groups:
                group.box_color = color

        color = self.pick_color_live(
            'Choose Group Colour', groups[0].box_color, preview)

        # Put the originals back whichever way the dialog went. Cancelling
        # has to undo the preview; accepting has to as well, because the
        # undo command records the colours it finds at the moment it is
        # built, and those must be the ones from before the preview.
        for group, original in zip(groups, originals):
            group.box_color = original
        if color is not None:
            self.undo_stack.push(
                commands.ChangeGroupBoxColor(groups, color))

    def on_action_image_caption(self):
        """Write the caption on the picture itself."""

        items = self.scene.selected_images()
        if not items:
            widgets.BeeNotification(self, 'No image selected')
            return
        self.set_draw_tool(None)
        items[0].enter_caption_edit_mode()
        self.update_image_toolbar()

    def image_being_captioned(self):
        return self.scene.caption_item

    def on_action_image_caption_color(self):
        """Ask for a colour for the caption band, showing it as picked."""

        item = self.image_being_captioned()
        items = [item] if item is not None else self.scene.selected_images()
        if not items:
            widgets.BeeNotification(self, 'No image selected')
            return
        originals = [each.caption_color for each in items]

        def preview(color):
            for each in items:
                each.caption_color = color
                each.refresh_caption_editor()
                each.update()

        color = self.pick_color_live(
            'Choose Caption Colour', items[0].caption_color, preview)

        for each, original in zip(items, originals):
            each.caption_color = original
            each.refresh_caption_editor()
            each.update()
        if color is None:
            return
        self.undo_stack.push(commands.ChangeCaption(
            items, items[0].caption, color))
        for each in items:
            each.refresh_caption_editor()

    def on_action_image_outline_color(self):
        """Ask for a contour colour, showing it on the board as picked."""

        items = self.scene.selected_images()
        if not items:
            widgets.BeeNotification(self, 'No image selected')
            return
        originals = [item.outline_color for item in items]

        def preview(color):
            for item in items:
                item.outline_color = color
                item.update()

        color = self.pick_color_live(
            'Choose Outline Colour', items[0].outline_color, preview)

        # The originals go back whichever way the dialog went: the undo
        # command records what it finds when it is built, and that has
        # to be the colour from before the preview
        for item, original in zip(items, originals):
            item.outline_color = original
            item.update()
        if color is not None:
            self.undo_stack.push(commands.ChangeOutlineColor(items, color))

    def on_action_find_text(self):
        """Open the find bar, holding the last word looked for."""

        self.find_bar.open(self.text_search_query)

    def find_from_bar(self, query, step=1):
        """Go to the next match, or the previous one, for the bar's word.

        A different word starts again from its first match instead of
        carrying on from wherever the last word had got to.
        """

        if not query and self.text_search_stamp is None:
            return
        if query != self.text_search_query:
            self.text_search_query = query
            self.text_search_index = -1
        self.find_next_text_match(step)

    def set_text_search_stamp(self, kind):
        """Find only what carries a stamp of this kind, 'any' for any
        stamp, or None to find by words alone.

        Others are found then, so the search starts again from the
        first of them, straight away if the bar has something to look
        for, as with the scope.
        """

        if kind == self.text_search_stamp:
            return
        logger.debug(f'Searching for stamp {kind}')
        self.text_search_stamp = kind
        self.text_search_index = -1
        if not self.find_bar.isHidden() and self.find_bar.can_search():
            self.find_from_bar(self.find_bar.input.text())

    def passes_filter(self, item, kind):
        """Whether an item is what the find bar's filter asks for: an
        email put on the board for 'mail', otherwise a stamp."""

        if kind == 'mail':
            return bool(getattr(item, 'mail', None))
        return self.carries_stamp(item, kind)

    def carries_stamp(self, item, kind):
        """Whether an item has a stamp of this kind on it, or any
        stamp for 'any'."""

        return any(kind == 'any' or stamp.kind == kind
                   for stamp in stamps_on(item))

    def says_in_words(self, item, query):
        """Whether the item's own words hold the query."""

        return (hasattr(item, 'search_text')
                and query in item.search_text().lower())

    def says(self, item, query):
        """Whether the item holds the query: in its own words, or in
        the words of a text stamp on it."""

        return self.says_in_words(item, query) or any(
            query in stamp.text.lower() for stamp in stamps_on(item))

    def text_search_description(self):
        """What is being looked for, as a notification says it."""

        words = (f'"{self.text_search_query}"' if self.text_search_query
                 else '')
        kind = self.text_search_stamp
        if kind is None:
            return words
        if kind == 'mail':
            return f'{words} in emails' if words else 'in emails'
        stamp = ('any stamp' if kind == 'any' else
                 f'the {BeeStampItem.NAMES[kind].lower()} stamp')
        return f'{words} with {stamp}' if words else f'with {stamp}'

    def set_text_search_scope(self, scope):
        """Look everywhere, only in what is pinned, or only on the board.

        The matches are others then, so the search starts again from the
        first of them -- straight away, if the bar holds a word to look
        for, as the scope was chosen to see what it finds.
        """

        if scope == self.text_search_scope:
            return
        logger.debug(f'Searching {scope}')
        self.text_search_scope = scope
        self.text_search_index = -1
        if not self.find_bar.isHidden() and self.find_bar.input.text():
            self.find_from_bar(self.find_bar.input.text())

    def in_text_search_scope(self, item):
        """Whether the search looks at this item.

        Pinned is anything in the Pins tab: a picture pinned there is
        kept at hand as a note is.
        """

        if self.text_search_scope == 'all':
            return True
        pinned = getattr(item, 'is_pinned', False)
        return pinned == (self.text_search_scope == 'pinned')

    # Said after the word in a notification, the bar being closed
    TEXT_SEARCH_SCOPE_WORDS = {
        'all': '',
        'pinned': ' (only pinned)',
        'board': ' (not pinned)',
    }

    # Room left round something scrolled into sight
    REVEAL_MARGIN = 40

    # How tall on screen a line of found words is brought up to, in
    # pixels: easily read, with what surrounds them still in sight. It
    # used to be a share of the window for the word's width, which put
    # the letters of a short word close enough to fill it, and left a
    # caption, measured by its whole band, too small to read.
    MATCH_LINE_PIXELS = 30
    # And how much of the window what was found may take at most, for
    # words too long to fit at that size
    MATCH_MOST_OF_WINDOW = 0.8

    def on_action_find_next(self):
        # With the bar open, the word to look for is the one in it, even
        # if it was typed and not yet looked for
        if not self.find_bar.isHidden() and self.find_bar.can_search():
            self.find_from_bar(self.find_bar.input.text())
        elif self.text_search_query or self.text_search_stamp is not None:
            self.find_next_text_match()
        else:
            self.on_action_find_text()

    def get_text_search_matches(self):
        """Everything carrying the current search query.

        Notes, tables inside them, the titles of groups and the
        captions on pictures: all of it is writing on the board, so all
        of it is looked through -- unless the search is kept to what is
        pinned, or to what is not. Ordered top to bottom so that cycling
        through them is predictable.

        The words of a text stamp are the words of what it is on. With
        a stamp chosen, only what carries one is found, and with nothing
        typed, all of it.
        """

        query = self.text_search_query.lower()
        kind = self.text_search_stamp
        matches = [item for item in self.scene.items()
                   if hasattr(item, 'save_id') and not is_stamp(item)
                   and self.in_text_search_scope(item)
                   and (kind is None or self.passes_filter(item, kind))
                   and (not query or self.says(item, query))]
        return sorted(
            matches,
            key=lambda item: (item.sceneBoundingRect().top(),
                              item.sceneBoundingRect().left()))

    def find_next_text_match(self, step=1):
        """Select the next match, or the previous one, and go to it.

        With the find bar open the count goes in the bar, next to the
        button just pressed, rather than in a notification across the
        board from it.
        """

        matches = self.get_text_search_matches()
        bar_open = not self.find_bar.isHidden()
        # The bar shows where it looks; a notification has to say it
        scope = self.TEXT_SEARCH_SCOPE_WORDS[self.text_search_scope]
        if not matches:
            self.text_search_index = -1
            if bar_open:
                self.find_bar.show_count(-1, 0)
            elif self.text_search_stamp is None:
                widgets.BeeNotification(
                    self,
                    f'No text matching "{self.text_search_query}"{scope}')
            else:
                widgets.BeeNotification(
                    self,
                    f'Nothing {self.text_search_description()}{scope}')
            return

        if self.text_search_index < 0 and step < 0:
            # Going back from before the first comes round to the last
            self.text_search_index = len(matches) - 1
        else:
            self.text_search_index = (
                (self.text_search_index + step) % len(matches))
        item = matches[self.text_search_index]
        logger.debug(f'Text search match {self.text_search_index}: {item}')
        if not getattr(item, 'is_pinned', False):
            # Before the board is moved and the match selected
            self.remember_before_search()
        self.scene.deselect_all_items()
        if getattr(item, 'is_pinned', False):
            # In sight already, at its own size: opened out if it, or
            # the tab it is in, is folded away, and the board left where
            # it is -- moving the board would not bring it any nearer
            if self.scene.pins_tab.get('minimized'):
                self.set_pins_tab_folded(False)
            if item.is_minimized:
                self.set_pinned_note_minimized(item, False)
            item.setSelected(True)
            # And scrolled into sight, in a tab too tall for the window
            word = item.search_rect(self.text_search_query)
            if word is not None:
                self.keep_in_pins_sight(
                    self.mapFromScene(word).boundingRect())
        else:
            item.setSelected(True)
            query = self.text_search_query.lower()
            if query and self.says_in_words(item, query):
                self.zoom_to_match(item)
            else:
                # Found by a stamp: what it is on is what to see
                self.zoom_to_stamped(item)
        if bar_open:
            self.find_bar.show_count(self.text_search_index, len(matches))
        else:
            widgets.BeeNotification(
                self,
                f'Match {self.text_search_index + 1} of {len(matches)}'
                f' for {self.text_search_description()}{scope}'
                ' -- F3 to cycle through')

    def remember_before_search(self):
        """Keep where the board is, for Go Back, unless a search already
        kept where it was before its first match."""

        if self.before_search is not None:
            return
        self.before_search = {
            'transform': QtGui.QTransform(self.transform()),
            'center': self.mapToScene(self.get_view_center()),
            'selected': self.scene.selectedItems(user_only=True),
        }
        self.find_bar.update_back()

    def forget_before_search(self):
        self.before_search = None
        self.find_bar.update_back()

    def go_back_from_search(self):
        """Put the board back where it was before searching, with what
        was selected then selected again."""

        state = self.before_search
        if state is None:
            return
        logger.debug('Back to where the board was before searching')
        self.before_search = None
        self.setTransform(state['transform'])
        # The room round the board is measured in what the window shows,
        # and measured at the zoom of the match it was too little for
        # the old view to be centred where it was
        self.recalc_scene_rect()
        self.centerOn(state['center'])
        self.update_pinned_toolbars()
        self.scene.deselect_all_items()
        for item in state['selected']:
            # Unless it has been deleted since
            if item.scene() is self.scene:
                item.setSelected(True)
        self.find_bar.update_back()

    def zoom_to_stamped(self, item):
        """Bring a stamped item into sight whole, with its stamps."""

        rect = item.sceneBoundingRect()
        for stamp in stamps_on(item):
            rect = rect.united(stamp.sceneBoundingRect())
        view = self.viewport().rect()
        if view.isEmpty() or rect.isEmpty():
            self.centerOn(rect.center())
            return
        scale = min(view.width() * self.MATCH_MOST_OF_WINDOW / rect.width(),
                    view.height() * self.MATCH_MOST_OF_WINDOW
                    / rect.height())
        box = QtCore.QRectF(0, 0, view.width() / scale, view.height() / scale)
        box.moveCenter(rect.center())
        self.fit_rect(box)

    def zoom_to_match(self, item):
        """Go to the word itself, not merely to the note holding it.

        Centring on the note left a word on a large board still too
        small to read. This brings its letters to the same size on
        screen whatever is found, keeping what surrounds them in sight;
        see MATCH_LINE_PIXELS.
        """

        word = item.search_rect(self.text_search_query)
        if word is None or word.isEmpty():
            self.centerOn(item.sceneBoundingRect().center())
            return

        view = self.viewport().rect()
        if view.isEmpty():
            return
        line = item.search_line_height(self.text_search_query)
        scale = min(
            self.MATCH_LINE_PIXELS / (line if line > 0 else word.height()),
            view.width() * self.MATCH_MOST_OF_WINDOW / word.width(),
            view.height() * self.MATCH_MOST_OF_WINDOW / word.height())
        # In the viewport's own proportions, so that fitting the box
        # comes to exactly that scale
        box = QtCore.QRectF(0, 0, view.width() / scale, view.height() / scale)
        box.moveCenter(word.center())
        self.fit_rect(box)

    def on_action_text_bold(self):
        """Toggle bold on the selected words, or the whole text."""

        items = self.scene.selected_text_items()
        if not items:
            return
        charformat = QtGui.QTextCharFormat()
        # Toggle based on what the first item currently is, so that a
        # second press turns it off again
        weight = (QtGui.QFont.Weight.Normal if self.text_is_bold(items[0])
                  else QtGui.QFont.Weight.Bold)
        charformat.setFontWeight(weight)
        self.apply_text_char_format(items, charformat)

    def on_action_text_font(self):
        """Switch the selected words between the two fonts.

        The interface font is what text is written in; the bundled
        Ranade is the alternative. Toggling from what the first item
        currently uses means a second press puts it back.
        """

        items = self.scene.selected_text_items()
        if not items:
            return
        interface, bundled = items[0].font_families()
        if not bundled:
            logger.debug('Bundled font not available; nothing to switch to')
            return
        family = interface if items[0].uses_bundled_font() else bundled
        charformat = QtGui.QTextCharFormat()
        charformat.setFontFamilies([family])
        self.apply_text_char_format(items, charformat)

    def text_is_bold(self, item):
        cursor = item.textCursor()
        if not cursor.hasSelection():
            cursor.select(QtGui.QTextCursor.SelectionType.Document)
        return cursor.charFormat().fontWeight() > QtGui.QFont.Weight.Normal

    def scale_selected_text(self, factor):
        """Scale the selected words, or the whole text, by a factor."""

        items = self.scene.selected_text_items()
        if not items:
            return
        old_htmls = [item.toHtml() for item in items]
        for item in items:
            item.scale_font_size(
                factor, self.TEXT_SIZE_MIN, self.TEXT_SIZE_MAX)
        new_htmls = [item.toHtml() for item in items]
        self.undo_stack.push(
            commands.ChangeTextFormat(items, new_htmls, old_htmls))

    def scale_selected_drawings(self, factor):
        """Make the selected sketches, lines and arrows thicker or thinner."""

        items = self.scene.selected_draw_items()
        if not items:
            return
        self.undo_stack.push(commands.ChangeLineWidth(items, factor))

    def scale_selected_outlines(self, factor):
        """Make the contours of the selected images thicker or thinner.

        Images without one are left alone: the size buttons are for
        changing a contour, not for putting one on.
        """

        items = [item for item in self.scene.selected_images()
                 if item.has_outline()]
        widths = [item.outline_width * factor for item in items]
        # Held at the limit, every further press would record a step
        # that changes nothing and then has to be undone one by one
        wanted = [min(item.max_outline_width(),
                      max(item.OUTLINE_MIN_WIDTH, width))
                  for item, width in zip(items, widths)]
        if wanted == [item.outline_width for item in items]:
            return
        self.undo_stack.push(commands.ChangeOutline(items, widths))

    def scale_selected_images(self, factor):
        """Make the selected images bigger or smaller, about their middle.

        The size buttons used to change only an image's contour, and
        stood greyed out on an image without one -- which is most of
        them. The contour has entries of its own in the Images menu.
        """

        items = self.scene.selected_images()
        pinned = [item for item in items if item.is_pinned]
        if pinned:
            # Shown wider or narrower in the window. Arranging the window,
            # not the board: not a step to undo.
            for item in pinned:
                item.pin['width'] = round(min(
                    max(item.pinned_width() * factor,
                        item.PINNED_MIN_WIDTH), item.PINNED_MAX_WIDTH))
            self.place_pinned_notes()
            self.update_pinned_toolbars()
        items = [item for item in items if not item.is_pinned]
        if not items:
            return
        middle = QtCore.QRectF()
        for item in items:
            middle = middle.united(item.sceneBoundingRect())
        self.undo_stack.push(
            commands.ScaleItemsBy(items, factor, middle.center()))

    def on_action_image_outline_thinner(self):
        self.scale_selected_outlines(1 / self.LINE_WIDTH_STEP)

    def on_action_image_outline_thicker(self):
        self.scale_selected_outlines(self.LINE_WIDTH_STEP)

    def on_action_size_increase(self):
        """Make whatever is selected bigger: text, line, title or image."""

        self.scale_by(self.TEXT_SIZE_STEP, self.LINE_WIDTH_STEP)

    def on_action_size_decrease(self):
        self.scale_by(1 / self.TEXT_SIZE_STEP, 1 / self.LINE_WIDTH_STEP)

    def scale_by(self, text_factor, line_factor):
        """Size whatever the buttons are pointing at.

        The words being written win, wherever they are: while a title
        or a caption is open, that is what is on screen and that is
        what a press is asking about. A group has only its title to
        size, so it needs no such rule.
        """

        if self.scale_band_being_written(text_factor):
            return
        self.scale_selected_text(text_factor)
        self.scale_selected_drawings(line_factor)
        # An image by the same step as words: a tenth at a time
        self.scale_selected_images(text_factor)
        self.scale_selected_titles(text_factor)

    def scale_band_being_written(self, factor):
        """Size the title or caption that is open for writing.

        Not recorded, the way an alignment picked while writing is not:
        the title is still in the editor, and what goes on the stack is
        the whole of it when the writing is done.
        """

        item = self.scene.title_item
        if item is None:
            item = self.scene.caption_item
        if item is None:
            return False
        if getattr(item, 'TYPE', None) == BeeTextItem.TYPE:
            if item.is_pinned:
                # Every pinned note's title is the same size; see
                # BeeTextItem.title_size
                return True
            # A note's heading keeps a size of its own rather than a
            # share of the note, so that making the note's own words
            # bigger leaves the heading where it was
            item.set_title_size(item.title_size() * factor)
        else:
            item.grow_band_text(factor)
        return True

    def scale_selected_titles(self, factor):
        """Size the title across the top of the selected groups."""

        groups = self.scene.selected_groups()
        if groups:
            self.undo_stack.push(
                commands.ChangeBandTextScale(groups, factor))

    def on_action_image_outline(self):
        """Put a contour on the selected images, or take it off.

        Off when every one of them already has a contour, so a second
        press undoes what the first did rather than leaving a mixed
        selection flipping one image at a time.
        """

        items = self.scene.selected_images()
        if not items:
            widgets.BeeNotification(self, 'No image selected')
            return
        turn_off = all(item.has_outline() for item in items)
        self.undo_stack.push(commands.ChangeOutline(
            items,
            [0 if turn_off else item.default_outline_width()
             for item in items]))
        self.update_image_toolbar()

    def apply_text_char_format(self, items, charformat):
        """Apply the format to the given items, as one undo step."""

        old_htmls = [item.toHtml() for item in items]
        for item in items:
            item.apply_char_format(charformat)
        new_htmls = [item.toHtml() for item in items]
        self.undo_stack.push(
            commands.ChangeTextFormat(items, new_htmls, old_htmls))

    def update_table_actions(self):
        """Enable the table commands when there is a table to work on.

        Separate from the selection handler because right-clicking a
        cell also decides this: it moves the cursor into the cell, and
        the menu about to open has to reflect that.
        """

        self.actiongroup_set_enabled('active_when_table',
                                     self.scene.has_table_selection())
        # Narrower than being in a table: merging wants a block of cells
        # selected, splitting a cell that was merged
        item = self.scene.item_with_table()
        actions.actions['table_cells_merge'].qaction.setEnabled(
            item is not None and item.can_merge_table_cells())
        actions.actions['table_cell_split'].qaction.setEnabled(
            item is not None and item.can_split_table_cell())

    def on_action_insert_table(self):
        """Put a table where the text cursor is, or in a new note."""

        item = self.scene.edit_item
        if item is None or getattr(item, 'TYPE', None) != 'text':
            self.new_table_at(self.mouse_on_board())
            return
        self.change_table(item, lambda: item.insert_table())

    def new_table_at(self, pos):
        """A table on the board, in a note of its own."""

        item = self.new_note_at(pos)
        # Empty rather than holding the placeholder word
        item.textCursor().removeSelectedText()
        self.change_table(item, lambda: item.insert_table())

    def on_action_insert_tasks(self):
        """Put a task list under the mouse, ready to be typed into."""

        self.new_task_list_at(self.mouse_on_board())

    def new_task_list_at(self, pos):
        """A task list on the board, ready to be typed into."""

        item = self.new_note_at(pos)
        # Empty rather than holding the placeholder word: the first task
        # is waiting to be written
        item.textCursor().removeSelectedText()
        item.start_task_list()

    def on_tasks_button(self):
        """The task list button: pick where it goes with the next click.

        The keyboard puts one under the mouse straight away, since the
        mouse is on the board already. The button cannot: the mouse is
        on the button, so the list landed on the toolbar.
        """

        self.set_draw_tool(constants.TASKS_TOOL)

    def on_table_button(self):
        """The table button: into the note being written, or where next.

        While a note is open for writing, the table goes into it at the
        text cursor, as it always has. Otherwise the next click on the
        board says where the table goes.
        """

        item = self.scene.edit_item
        if item is not None and getattr(item, 'TYPE', None) == 'text':
            self.on_action_insert_table()
            # The button stays pressed only while it is waiting for a
            # click, and it is not waiting for one
            if hasattr(self, 'draw_toolbar'):
                self.draw_toolbar.update_checked(self.draw_tool)
            return
        self.set_draw_tool(constants.TABLE_TOOL)

    def put_down_at(self, point):
        """Put down what the tool in use makes, where it was clicked.

        Inside the group clicked on, if any, the way anything written or
        pasted on a group goes into it. The tool then steps aside, the
        way the text tool does: what follows is typing.
        """

        tool = self.draw_tool
        self.set_draw_tool(None)
        pos = self.mapToScene(point)
        if tool == constants.TASKS_TOOL:
            self.new_task_list_at(pos)
        else:
            self.new_table_at(pos)

    def stamp_kind(self):
        """The kind of stamp the tool in use puts down, or None."""

        if self.draw_tool not in constants.STAMP_TOOLS:
            return None
        return self.draw_tool[len(constants.STAMP_TOOL_PREFIX):]

    def stamp_cursor(self):
        """The stamp itself, pointing at its middle, where it goes.

        Words are too many to read at the size of a cursor beyond a
        few letters; a longer text stamp shows as Aa.
        """

        kind = self.stamp_kind()
        text = self.stamp_text if len(self.stamp_text) <= 3 else 'Aa'
        picture = stamp_picture(kind, text, pixels=32)
        return QtGui.QCursor(picture, 16, 16)

    def on_stamp_button(self, kind):
        """A stamp on the strip of stamps: the tool that puts it down.

        The text stamp has its words chosen first, and stays put if none
        are.
        """

        if kind == BeeStampItem.TEXT:
            text = self.choose_stamp_text()
            if not text:
                if hasattr(self, 'draw_toolbar'):
                    self.draw_toolbar.update_checked(self.draw_tool)
                return
            self.stamp_text = text
        self.set_draw_tool(constants.STAMP_TOOL_PREFIX + kind)

    def choose_stamp_text(self):
        """The words for a text stamp, or '' if none were chosen.

        The words the board keeps come in a menu under the button, the
        ones in hand ticked, with new words and taking some off the list
        after them. With none kept yet, straight to asking for new ones.
        The list is the board's, for all its pages, and saved with it.
        """

        kept = self.sheets.stamp_words
        if not kept:
            return self.new_stamp_text()
        menu = widgets.stamp_words.stamp_words_menu(
            self, kept, self.stamp_text)
        chosen = menu.exec(self.stamp_menu_place())
        if chosen is None:
            return ''
        what, words = chosen.data()
        if what == widgets.stamp_words.USE:
            return words
        if what == widgets.stamp_words.NEW:
            return self.new_stamp_text()
        if what == widgets.stamp_words.REMOVE:
            self.forget_stamp_words(words)
        return ''

    def stamp_menu_place(self):
        """Under the text stamp's button, or else at the mouse."""

        toolbar = getattr(self, 'draw_toolbar', None)
        button = toolbar and toolbar.buttons.get(
            constants.STAMP_TOOL_PREFIX + BeeStampItem.TEXT)
        if button is not None and button.isVisible():
            return button.mapToGlobal(QtCore.QPoint(0, button.height()))
        return QtGui.QCursor.pos()

    def new_stamp_text(self):
        """New words for a text stamp, kept by the board if so wished;
        '' if none were given."""

        words, keep = self.ask_stamp_text()
        if words and keep:
            self.keep_stamp_words(words)
        return words

    def ask_stamp_text(self):
        """The words for a text stamp, and whether to keep them; ('',
        False) if none were given.

        The last words used are offered, unless the board keeps them
        already: then they are a pick from the menu away.
        """

        offered = self.stamp_text
        if offered in self.sheets.stamp_words:
            offered = ''
        dialog = widgets.stamp_words.StampWordsDialog(self, offered)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return '', False
        return dialog.words(), dialog.keep.isChecked()

    def keep_stamp_words(self, words):
        if words not in self.sheets.stamp_words:
            self.sheets.stamp_words.append(words)
            self.sheets_changed()

    def forget_stamp_words(self, words):
        if words in self.sheets.stamp_words:
            self.sheets.stamp_words.remove(words)
            self.sheets_changed()

    def stamp_at(self, point):
        """Put the stamp of the tool in use where the board was clicked.

        On the thing clicked, centred on the click, as big on screen as
        the stamps on the strip look: what is being looked at is what is
        stamped, at the zoom it is looked at. The tool stays in hand
        for the next one; Esc puts it away.
        """

        pos = self.mapToScene(point)
        target = self.scene.stamp_target_at(pos)
        if target is None:
            widgets.BeeNotification(
                self, 'Click on a picture, note, group or drawing to '
                'stamp it')
            return
        stamp = BeeStampItem(self.stamp_kind(), self.stamp_text)
        # Upright on the target, it takes up only the target's size: its
        # own scale is what is left to make up
        wanted = BeeStampItem.SCREEN_SIZE / self.get_scale()
        scale = wanted / (BeeStampItem.SIZE * size_on_board(target))
        logger.debug(f'Stamping {target} with {stamp}')
        self.undo_stack.push(commands.PutStamp(
            self.scene, stamp, target, target.mapFromScene(pos), scale))
        if hasattr(self, 'draw_toolbar'):
            # The other stamps come to the mouse, for the next one
            self.draw_toolbar.stamp_bar.put_down(stamp)

    def on_action_text_task_numbers(self):
        """Number lines, or the tasks of a task list, or unnumber them.

        In the note being written, the lines the cursor is on: a task
        there numbers the note's tasks, beside their boxes, and any other
        line becomes a numbered list, with no boxes. Notes chosen on the
        board are numbered whole -- the tasks of a task list, and every
        line of any other note. A second press takes the numbers off.
        """

        writing = self.scene.edit_item
        if writing is not None and getattr(writing, 'TYPE', None) == 'text':
            if writing.is_task(writing.textCursor().block()):
                self.undo_stack.push(commands.ChangeTaskNumbers(
                    [writing], not writing.tasks_numbered))
            else:
                lines = writing.chosen_lines()
                wanted = not writing.lines_are_numbered(lines)
                self.change_note(
                    writing, lambda: writing.number_lines(lines, wanted))
            return

        notes = self.scene.selected_text_items()
        task_lists = [note for note in notes if note.has_tasks()]
        others = [note for note in notes if not note.has_tasks()]
        if not notes:
            return
        self.undo_stack.beginMacro('Number the lines')
        if task_lists:
            self.undo_stack.push(commands.ChangeTaskNumbers(
                task_lists, not task_lists[0].tasks_numbered))
        if others:
            # Going by the first, so that the notes end up alike
            wanted = not others[0].lines_are_numbered(others[0].all_lines())
            old_htmls = [note.toHtml() for note in others]
            for note in others:
                note.number_lines(note.all_lines(), wanted)
            self.undo_stack.push(commands.ChangeTextFormat(
                others, [note.toHtml() for note in others], old_htmls))
        self.undo_stack.endMacro()

    def on_action_text_line_spacing(self):
        """Stand lines apart from the next, or close them up again.

        In the note being written, the lines the selection touches, or the
        one the cursor is on. Notes chosen on the board, the whole of them,
        going by the first so that they end up alike. A second press takes
        it off again.
        """

        writing = self.scene.edit_item
        if writing is not None and getattr(writing, 'TYPE', None) == 'text':
            lines = writing.chosen_lines()
            wanted = not writing.lines_are_spaced(lines)
            self.change_note(
                writing, lambda: writing.space_lines(lines, wanted))
        else:
            notes = self.scene.selected_text_items()
            if not notes:
                return
            wanted = not notes[0].lines_are_spaced(notes[0].all_lines())
            old_htmls = [note.toHtml() for note in notes]
            for note in notes:
                note.space_lines(note.all_lines(), wanted)
            self.undo_stack.push(commands.ChangeTextFormat(
                notes, [note.toHtml() for note in notes], old_htmls))
        self.update_text_toolbar()

    def on_action_text_tasks(self):
        """Put boxes on the lines being written, or take them off."""

        item = self.scene.edit_item
        if item is None or getattr(item, 'TYPE', None) != 'text':
            return
        wanted = not item.is_task(item.textCursor().block())
        self.change_note(item, lambda: item.make_tasks(wanted))

    def change_note(self, item, change):
        """Run a change to a note's text, recording it as one step."""

        old_html = item.toHtml()
        change()
        self.undo_stack.push(commands.ChangeTextFormat(
            [item], [item.toHtml()], [old_html]))

    def change_table(self, item, change):
        """Run a change to a table, recording it as one undoable step."""

        self.change_note(item, change)
        # A table that has just appeared, grown or shrunk changes what
        # the buttons and the menu should offer
        self.update_table_actions()
        self.update_table_toolbar()

    def table_command(self, change):
        """Run a change on whichever table is being edited."""

        item = self.scene.item_with_table()
        if item is None:
            return
        self.change_table(item, change)

    def on_action_table_row_insert(self):
        self.table_command(
            lambda: self.scene.item_with_table().insert_table_row())

    def on_action_table_row_insert_above(self):
        self.table_command(
            lambda: self.scene.item_with_table().insert_table_row(
                below=False))

    def on_action_table_row_remove(self):
        self.table_command(
            lambda: self.scene.item_with_table().remove_table_row())

    def on_action_table_column_insert(self):
        self.table_command(
            lambda: self.scene.item_with_table().insert_table_column())

    def on_action_table_column_remove(self):
        self.table_command(
            lambda: self.scene.item_with_table().remove_table_column())

    def on_action_table_cells_merge(self):
        """Join the selected cells into one."""

        item = self.scene.item_with_table()
        # Checked here too, so a command with nothing to do leaves no
        # empty step on the undo stack and the board not marked changed
        if item is None or not item.can_merge_table_cells():
            return
        self.change_table(item, item.merge_table_cells)

    def on_action_table_cell_split(self):
        """Take a merged cell apart again."""

        item = self.scene.item_with_table()
        if item is None or not item.can_split_table_cell():
            return
        self.change_table(item, item.split_table_cell)

    def on_action_table_header_top(self):
        """Set the first row apart as a heading, or put it back."""

        self.table_command(
            lambda: self.scene.item_with_table().toggle_header())

    def on_action_table_header_left(self):
        """The same for the first column."""

        self.table_command(
            lambda: self.scene.item_with_table().toggle_header(column=True))

    def on_action_table_cell_color(self):
        """Colour the cells the cursor or the selection covers."""

        item = self.scene.item_with_table()
        if item is None:
            return
        old_html = item.toHtml()

        def preview(color):
            item.apply_cell_color(color)

        color = self.pick_color_live(
            'Choose Cell Colour', QtGui.QColor(), preview)
        # As elsewhere, the preview is the result and the original goes
        # back so the undo command records what was there before
        new_html = item.toHtml()
        item.setHtml(old_html)
        if color is not None:
            self.undo_stack.push(
                commands.ChangeTextFormat([item], [new_html], [old_html]))

    def on_action_text_highlight_color(self):
        """Ask for a highlight colour and apply it to the selected text.

        While editing an item, this applies to the selected words only;
        otherwise it applies to the whole text of each selected item.
        The text colour itself comes from the box colour, so there is
        nothing to pick for it.
        """

        items = self.scene.selected_text_items()
        if not items:
            return
        old_htmls = [item.toHtml() for item in items]

        def preview(color):
            for item in items:
                item.apply_highlight(color)

        color = self.pick_color_live(
            'Choose Highlight Colour', QtGui.QColor(), preview,
            none_label='No highlight')
        # Whatever the last preview left behind is the chosen result;
        # the originals go back so the undo command records the text as
        # it was before any of this
        new_htmls = [item.toHtml() for item in items]
        for item, html in zip(items, old_htmls):
            item.setHtml(html)
        if color is not None:
            self.undo_stack.push(
                commands.ChangeTextFormat(items, new_htmls, old_htmls))

    def on_action_text_box_color(self):
        items = self.scene.selected_text_items()
        if not items:
            return
        originals = [item.box_color for item in items]

        def preview(color):
            for item in items:
                commands.ChangeTextBoxColor.set_color(item, color)

        color = self.pick_color_live(
            'Choose Box Colour', items[0].box_color, preview)

        # See on_action_group_box_color for why the originals go back even
        # when the dialog was accepted
        for item, original in zip(items, originals):
            commands.ChangeTextBoxColor.set_color(item, original)
        if color is not None:
            self.undo_stack.push(
                commands.ChangeTextBoxColor(items, color))

    def on_action_crop(self):
        self.scene.crop_items()

    def on_action_flip_horizontally(self):
        self.scene.flip_items(vertical=False)

    def on_action_flip_vertically(self):
        self.scene.flip_items(vertical=True)

    def on_action_reset_scale(self):
        self.cancel_active_modes()
        self.undo_stack.push(commands.ResetScale(
            self.scene.selectedItems(user_only=True)))

    def on_action_reset_rotation(self):
        self.cancel_active_modes()
        self.undo_stack.push(commands.ResetRotation(
            self.scene.selectedItems(user_only=True)))

    def on_action_reset_flip(self):
        self.cancel_active_modes()
        self.undo_stack.push(commands.ResetFlip(
            self.scene.selectedItems(user_only=True)))

    def on_action_reset_crop(self):
        self.cancel_active_modes()
        self.undo_stack.push(commands.ResetCrop(
            self.scene.selectedItems(user_only=True)))

    def on_action_reset_transforms(self):
        self.cancel_active_modes()
        self.undo_stack.push(commands.ResetTransforms(
            self.scene.selectedItems(user_only=True)))

    def on_action_show_color_gamut(self):
        widgets.color_gamut.GamutDialog(self, self.scene.selectedItems()[0])

    def on_action_sample_color(self):
        self.cancel_active_modes()
        logger.debug('Entering sample color mode')
        self.viewport().setCursor(Qt.CursorShape.CrossCursor)
        self.active_mode = self.SAMPLE_COLOR_MODE

        if self.scene.has_multi_selection():
            # We don't want to sample the multi select item, so
            # temporarily send it to the back:
            self.scene.multi_select_item.lower_behind_selection()

        pos = self.mapFromGlobal(self.cursor().pos())
        self.sample_color_widget = widgets.SampleColorWidget(
            self,
            pos,
            self.scene.sample_color_at(self.mapToScene(pos)))

    def on_items_loaded(self, value):
        logger.debug('On items loaded: add queued items')
        for sheet in self.sheets:
            sheet.scene.add_queued_items()

    def on_loading_finished(self, filename, errors):
        self.loading_overlay.hide()
        if errors:
            QtWidgets.QMessageBox.warning(
                self,
                'Problem loading file',
                ('<p>Problem loading file %s</p>'
                 '<p>Not accessible or not a proper bee file</p>') % filename)
        else:
            self.filename = filename
            self.on_disk.remember(filename)
            for sheet in self.sheets:
                scene = sheet.scene
                scene.add_queued_items()
                if scene.items_awaiting_group:
                    # Only reachable if a file names a group it does not
                    # contain; the items stay where they are, loose
                    logger.warning(
                        f'{len(scene.items_awaiting_group)} items name a '
                        'group that is not in this file')
                    scene.items_awaiting_group = []
                # Loading adds images before everything else, which
                # reverses items that share a z value; put them back as
                # they were
                scene.restack_as_saved()
            # The page it was saved on, or being looked at if read again
            sheet = (self.sheets.by_id(self.sheet_after_loading)
                     or self.sheets.by_id(self.sheets.saved_current))
            self.sheet_after_loading = None
            if sheet is not None:
                self.show_sheet(sheet)
            for other in self.sheets:
                # None seen yet: each is fitted when first gone to
                other.view_state = None
            self.on_scene_changed(None)
            if self.view_after_loading is not None:
                # Read again: looked at where it was being looked at
                transform, center = self.view_after_loading
                self.recalc_scene_rect()
                self.setTransform(transform)
                self.centerOn(center)
            else:
                self.on_action_fit_scene()
        self.view_after_loading = None
        # Reading could only record the legend; its lines are made here,
        # on the thread the window belongs to
        self.refresh_legend()

    def on_action_open_recent_file(self, filename):
        confirm = self.get_confirmation_unsaved_changes(
            'This board has changes that are not saved. '
            'Save them before opening another board?')
        if confirm:
            self.open_from_file(filename)

    def open_from_outside(self, filename):
        """Open a file the system hands over to a window already open.

        On a Mac that is every board double-clicked while Blackboard is
        running: there is one Blackboard there, where Windows starts
        another for each. The board takes the place of the one that is
        open, so what is not saved in that one is asked about first, as
        it is when a board is opened from inside -- opened straight
        away, the open board was thrown away without a word. Anything
        that is not a board is taken for a picture, and put on the board
        that is open.
        """

        if fileio.is_bee_file(filename):
            self.on_action_open_recent_file(filename)
        else:
            self.do_insert_images([filename])

    def open_from_file(self, filename):
        logger.info(f'Opening file {filename}')
        self.clear_scene()
        # The pages it has, ready for what comes to them
        self.sheets.set_up(fileio.read_sheets(filename))
        for sheet in self.sheets.sheets[1:]:
            self.watch_sheet(sheet)
        self.refresh_sheet_tabs()
        # A board arrives item by item, and the view is looking at
        # wherever it was left; cover that up until it is whole
        self.loading_overlay.start()
        self.worker = fileio.ThreadedIO(
            fileio.load_bee, filename, self.scene, book=self.sheets)
        self.worker.progress.connect(self.on_items_loaded)
        self.worker.finished.connect(self.on_loading_finished)
        self.progress = widgets.BeeProgressDialog(
            f'Loading {filename}',
            worker=self.worker,
            parent=self)
        # Out of the way of the wordmark behind it
        self.progress.move_below_center()
        self.worker.start()

    def on_action_open(self):
        confirm = self.get_confirmation_unsaved_changes(
            'This board has changes that are not saved. '
            'Save them before opening another board?')
        if not confirm:
            return

        self.cancel_active_modes()
        filename, f = QtWidgets.QFileDialog.getOpenFileName(
            parent=self,
            caption='Open file',
            filter=open_dialog_filter())
        if filename:
            filename = os.path.normpath(filename)
            self.open_from_file(filename)
            self.filename = filename

    def on_saving_finished(self, filename, errors):
        if errors:
            QtWidgets.QMessageBox.warning(
                self,
                'Problem saving file',
                ('<p>Problem saving file %s</p>'
                 '<p>File/directory not accessible</p>') % filename)
        else:
            self.filename = filename
            self.on_disk.remember(filename, self.saving_mark)
            self.forget_elsewhere()
            self.sheets.set_clean()
            self.update_window_title()

    def thumbnail(self):
        """A picture of the board as it is being looked at right now.

        Saved with the file so that a board can be recognised in the
        recent files list without opening it.
        """

        if not self.scene.items():
            return None

        # The scene as this view frames it, drawn rather than grabbed:
        # grabbing takes the toolbars and the shortcuts card with it,
        # and those are not what a board is recognised by
        shot = QtGui.QImage(self.viewport().size(),
                            QtGui.QImage.Format.Format_ARGB32)
        shot.fill(QtGui.QColor(
            self.settings.valueOrDefault('View/canvas_color')))
        painter = QtGui.QPainter(shot)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        # Nor the notes pinned to the window, for the same reason
        with self.scene.pinned_notes_hidden(), self.scene.drawn_afresh():
            self.scene.render(
                painter,
                QtCore.QRectF(shot.rect()),
                self.mapToScene(self.viewport().rect()).boundingRect())
        painter.end()

        image = shot.scaledToWidth(
            self.THUMBNAIL_WIDTH,
            Qt.TransformationMode.SmoothTransformation)
        data = QtCore.QByteArray()
        buffer = QtCore.QBuffer(data)
        buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, 'PNG')
        buffer.close()
        return bytes(data)

    def do_save(self, filename, create_new):
        if not fileio.is_bee_file(filename):
            filename = f'{filename}{constants.FILE_EXT}'
        # Left in the file, so that this save can be told apart from one
        # made somewhere else
        self.saving_mark = new_mark()
        first = self.sheets.first.scene
        self.worker = fileio.ThreadedIO(
            fileio.save_bee, filename, first, create_new=create_new,
            thumbnail=self.thumbnail(),
            legend=first.legend,
            mark=self.saving_mark,
            book=self.sheets)
        self.worker.finished.connect(self.on_saving_finished)
        self.progress = widgets.BeeProgressDialog(
            f'Saving {filename}',
            worker=self.worker,
            parent=self)
        self.worker.start()

    def on_action_compact_file(self):
        """Make the file as small as it will go.

        Once two commands, Compact File and Shrink Images; anyone asking
        for a smaller file wants both. Pictures kept losslessly for no
        reason are stored as photographs: a screenshot arrives with an
        alpha channel whether or not anything in it is see-through, and
        that alone had it kept as PNG -- one board in use came to three
        and a quarter gigabytes that way, its pictures 99.97 per cent
        opaque. Then the file is written again without the space that
        frees, and the space deleted items left behind.

        Asked for rather than done while saving: writing the whole file
        again takes far longer than a save, and a picture stored as a
        photograph cannot be taken back.
        """

        if not self.filename:
            self.on_action_save_as()
            return
        if not self.sheets.is_clean():
            QtWidgets.QMessageBox.information(
                self,
                'Save first',
                'Save your changes before compacting the file.')
            return

        # Only asked when there is a picture it could store again: a
        # board of photographs has nothing to lose
        self.compacting_pictures = fileio.has_lossless_images(self.filename)
        if self.compacting_pictures:
            answer = QtWidgets.QMessageBox.warning(
                self,
                'Compact the file?',
                'Pictures on this board that are stored losslessly will be '
                'stored as photographs instead, at ninety per cent quality. '
                'They keep their size in pixels.' + chr(10) * 2 +
                'On a board of screenshots this makes the file dozens of '
                'times smaller. It cannot be undone: the pictures are '
                'written again and what the encoding leaves out is gone. '
                'Pictures that really use transparency are left alone.'
                + chr(10) * 2 +
                'Copy the file first if you want to keep what it looks '
                'like now.',
                QtWidgets.QMessageBox.StandardButton.Yes
                | QtWidgets.QMessageBox.StandardButton.Cancel,
                QtWidgets.QMessageBox.StandardButton.Cancel)
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return

        self.before_compacting = self.file_size(self.filename)
        self.worker = fileio.ThreadedIO(
            fileio.compact_bee, self.filename, self.scene)
        self.worker.finished.connect(self.on_compacting_finished)
        self.progress = widgets.BeeProgressDialog(
            f'Compacting {self.filename}',
            worker=self.worker,
            parent=self)
        self.worker.start()

    def on_compacting_finished(self, filename, errors):
        self.progress.deleteLater()
        if errors:
            QtWidgets.QMessageBox.warning(
                self, 'Compacting failed', errors[0])
            return
        after = self.file_size(filename)
        if self.before_compacting is None or after is None:
            return
        message = (f'{self.human_size(self.before_compacting)} became '
                   f'{self.human_size(after)}.')
        if self.compacting_pictures:
            message += (chr(10) * 2 + 'Open the board again to see the '
                        'pictures as they are now stored.')
        QtWidgets.QMessageBox.information(self, 'File compacted', message)

    @staticmethod
    def file_size(filename):
        """The size of a file, or None if it cannot be looked at."""

        try:
            return os.path.getsize(filename)
        except OSError:
            return None

    @staticmethod
    def human_size(size):
        for unit in ('bytes', 'KB', 'MB'):
            if size < 1024:
                return f'{size:.0f} {unit}'
            size /= 1024
        return f'{size:.1f} GB'

    def on_action_save_as(self, suggestion=None):
        self.cancel_active_modes()
        directory = os.path.dirname(self.filename) if self.filename else None
        if suggestion:
            # A whole path: the dialog opens in its folder, with its name
            # filled in
            directory = suggestion
        filename, f = QtWidgets.QFileDialog.getSaveFileName(
            parent=self,
            caption='Save file',
            directory=directory,
            filter=save_dialog_filter())
        if filename:
            self.do_save(filename, create_new=True)

    def on_action_save(self):
        self.cancel_active_modes()
        if not self.filename:
            self.on_action_save_as()
        elif self.on_disk.changed_elsewhere():
            self.save_over_changed_elsewhere()
        else:
            self.do_save(self.filename, create_new=False)

    def save_over_changed_elsewhere(self):
        """Ask before saving over a version saved somewhere else.

        Kept in a folder that syncs, the file may have been replaced by
        another computer's since it was opened here. Saving here as
        usual writes only what changed, into that other version, and
        would mix the two boards up; so it is either kept, by saving
        this one as a copy beside it, or replaced -- written again
        whole, from this board alone.
        """

        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Icon.Warning)
        box.setWindowTitle('Saved somewhere else')
        box.setText('This board was saved somewhere else after it was '
                    'opened here — on another computer, most likely.')
        box.setInformativeText(
            'Saving here now would replace that version with this one. '
            'Save this one as a copy to keep both.')
        copy = box.addButton('Save as a Copy...',
                             QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        replace = box.addButton('Replace It',
                                QtWidgets.QMessageBox.ButtonRole.
                                DestructiveRole)
        box.addButton(QtWidgets.QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(copy)
        box.exec()
        clicked = box.clickedButton()
        if clicked is copy:
            self.on_action_save_as(suggestion=self.copy_name())
        elif clicked is replace:
            logger.info(f'Replacing {self.filename}, saved elsewhere')
            self.do_save(self.filename, create_new=True)

    # A version saved somewhere else

    def check_elsewhere(self):
        """Show the bar if the board was saved somewhere else since.

        Only once the file has looked the same twice running: a file
        still coming in from the other computer would be read half
        written.
        """

        if not self.filename or self.on_disk.filename != self.filename:
            return
        worker = getattr(self, 'worker', None)
        if worker is not None and worker.isRunning():
            # This window reading or writing it
            return
        now = looks(self.filename)
        if now is None or now == self.on_disk.looked:
            self.elsewhere_seen = None
            return
        if now != self.elsewhere_seen:
            self.elsewhere_seen = now
            return
        if (now == self.elsewhere_dismissed
                or not self.elsewhere_bar.isHidden()):
            return
        if self.on_disk.changed_elsewhere():
            logger.info(f'{self.filename} was saved somewhere else')
            self.elsewhere_bar.open(not self.sheets.is_clean())

    def on_application_state_for_elsewhere(self, state):
        if state == Qt.ApplicationState.ApplicationActive:
            self.check_elsewhere()

    def on_clean_for_elsewhere(self, clean):
        bar = getattr(self, 'elsewhere_bar', None)
        if bar is not None and not bar.isHidden():
            bar.refresh(not self.sheets.is_clean())

    def forget_elsewhere(self):
        self.elsewhere_seen = None
        self.elsewhere_dismissed = None
        bar = getattr(self, 'elsewhere_bar', None)
        if bar is not None:
            bar.hide()

    def dismiss_elsewhere(self):
        """Not now: put the bar away until the file changes again.
        Saving here still asks before replacing it."""

        self.elsewhere_dismissed = looks(self.filename) \
            if self.filename else None
        self.elsewhere_bar.hide()

    def reload_from_elsewhere(self):
        """Read the board again from its file, as it was saved somewhere
        else, keeping where it is being looked at. What is not saved
        here is lost: the bar says so on the button."""

        if not self.filename:
            return
        logger.info(f'Reading {self.filename} again, saved elsewhere')
        filename = self.filename
        view_now = (QtGui.QTransform(self.transform()),
                    self.mapToScene(self.viewport().rect().center()))
        sheet_now = self.sheets.current.id
        self.elsewhere_bar.hide()
        self.open_from_file(filename)
        self.view_after_loading = view_now
        self.sheet_after_loading = sheet_now

    def save_copy_of_mine(self):
        """Keep the changes made here, in a copy beside the board."""

        self.elsewhere_bar.hide()
        self.on_action_save_as(suggestion=self.copy_name())

    def copy_name(self):
        """Where to suggest a copy of this board goes: beside it, named
        after this computer, so that the two can be told apart."""

        stem, ext = os.path.splitext(self.filename)
        computer = QtCore.QSysInfo.machineHostName() or 'copy'
        return f'{stem} ({computer}){ext or constants.FILE_EXT}'

    def on_action_export_scene(self):
        directory = os.path.dirname(self.filename) if self.filename else None
        filename, formatstr = QtWidgets.QFileDialog.getSaveFileName(
            parent=self,
            caption='Export Board to Image',
            directory=directory,
            filter=';;'.join(('Image Files (*.png *.jpg *.jpeg *.svg)',
                              'PNG (*.png)',
                              'JPEG (*.jpg *.jpeg)',
                              'SVG (*.svg)')))

        if not filename:
            return

        name, ext = os.path.splitext(filename)
        if not ext:
            ext = get_file_extension_from_format(formatstr)
            filename = f'{filename}.{ext}'
        logger.debug(f'Got export filename {filename}')

        exporter_cls = exporter_registry[ext]
        exporter = exporter_cls(self.scene)
        if not exporter.get_user_input(self):
            return

        self.worker = fileio.ThreadedIO(exporter.export, filename)
        self.worker.finished.connect(self.on_export_finished)
        self.progress = widgets.BeeProgressDialog(
            f'Exporting {filename}',
            worker=self.worker,
            parent=self)
        self.worker.start()

    def on_export_finished(self, filename, errors):
        if errors:
            err_msg = '</br>'.join(str(errors))
            QtWidgets.QMessageBox.warning(
                self,
                'Problem writing file',
                f'<p>Problem writing file {filename}</p><p>{err_msg}</p>')

    def on_action_export_images(self):
        directory = os.path.dirname(self.filename) if self.filename else None
        directory = QtWidgets.QFileDialog.getExistingDirectory(
            parent=self,
            caption='Export Images',
            directory=directory)

        if not directory:
            return

        logger.debug(f'Got export directory {directory}')
        self.exporter = ImagesToDirectoryExporter(self.scene, directory)
        self.worker = fileio.ThreadedIO(self.exporter.export)
        self.worker.user_input_required.connect(
            self.on_export_images_file_exists)
        self.worker.finished.connect(self.on_export_finished)
        self.progress = widgets.BeeProgressDialog(
            f'Exporting to {directory}',
            worker=self.worker,
            parent=self)
        self.worker.start()

    def on_export_images_file_exists(self, filename):
        dlg = widgets.ExportImagesFileExistsDialog(self, filename)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.exporter.handle_existing = dlg.get_answer()
            directory = self.exporter.dirname
            self.progress = widgets.BeeProgressDialog(
                f'Exporting to {directory}',
                worker=self.worker,
                parent=self)
            self.worker.start()

    def on_action_quit(self):
        confirm = self.get_confirmation_unsaved_changes(
            'This board has changes that are not saved. '
            'Save them before quitting?')
        if confirm:
            logger.info('User quit. Exiting...')
            self.app.quit()

    def on_action_settings(self):
        widgets.settings.SettingsDialog(self)

    def on_action_keyboard_settings(self):
        widgets.controls.ControlsDialog(self)

    def on_action_help(self):
        # Bring back the shortcuts card too. It is the quickest answer
        # to "what were the shortcuts again", and closing it once should
        # not put it out of reach.
        self.shortcuts_hint.show_again()
        widgets.HelpDialog(self)

    def on_action_about(self):
        QtWidgets.QMessageBox.about(
            self,
            f'About {constants.APPNAME}',
            (f'<h2>{constants.APPNAME} {constants.VERSION}</h2>'
             f'<p>{constants.APPNAME_FULL}</p>'
             f'<p>Based on {constants.UPSTREAM_NAME}</p>'
             f'<p>{constants.COPYRIGHT}</p>'
             f'<p><a href="{constants.WEBSITE}">'
             f'Visit the {constants.UPSTREAM_NAME} website</a></p>'))

    def on_action_connect_claude(self):
        """Let Claude read the boards opened here: tell the Claude app
        and Claude Code how to start Blackboard to ask it, as
        board_mcp.py explains. Their settings are not this program's,
        so it asks first."""

        from beeref import board_mcp
        title = 'Connect to Claude'
        asked = QtWidgets.QMessageBox.question(
            self, title,
            'Let Claude read the boards opened in Blackboard on this '
            'computer: their notes, titles, captions, stamps and dates, '
            'to answer questions about them -- such as why something was '
            'done. It only reads them, and never changes a board.\n\n'
            'This adds Blackboard to the settings of the Claude app and '
            'of Claude Code. Do it once on each computer.',
            QtWidgets.QMessageBox.StandardButton.Ok
            | QtWidgets.QMessageBox.StandardButton.Cancel)
        if asked != QtWidgets.QMessageBox.StandardButton.Ok:
            return
        QtWidgets.QApplication.setOverrideCursor(
            QtCore.Qt.CursorShape.WaitCursor)
        try:
            text, ok = board_mcp.connect_claude()
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        if ok:
            QtWidgets.QMessageBox.information(
                self, title,
                'Done. Once the Claude app has been reopened, ask Claude '
                'about your boards -- for instance, why something was '
                'done.\n\n' + text)
        else:
            QtWidgets.QMessageBox.warning(
                self, title, 'Not everything could be done:\n\n' + text)

    def on_action_debuglog(self):
        widgets.DebugLogDialog(self)

    def on_insert_images_finished(self, new_scene, filename, errors):
        """Callback for when loading of images is finished.

        :param new_scene: True if the scene was empty before, else False
        :param filename: Not used, for compatibility only
        :param errors: List of filenames that couldn't be loaded
        """

        logger.debug('Insert images finished')
        if errors:
            errornames = [
                f'<li>{fn}</li>' for fn in errors]
            errornames = '<ul>%s</ul>' % '\n'.join(errornames)
            num = len(errors)
            msg = f'{num} image(s) could not be opened.<br/>'
            QtWidgets.QMessageBox.warning(
                self,
                'Problem loading images',
                msg + IMG_LOADING_ERROR_MSG + errornames)
        self.scene.add_queued_items()
        try:
            self.scene.arrange_default()
            # Laid out first, so that the box of the group they go into
            # grows round where they finally sit. The new pictures are
            # the ones selected: everything else was let go before they
            # came.
            pos = getattr(self, 'insert_images_pos', None)
            if pos is not None:
                self.scene.put_in_group_at(
                    self.scene.selectedItems(user_only=True), pos)
        finally:
            # Whatever went wrong, the step of undo the pictures came in
            # as is closed: left open, every step after it went in too,
            # and the board could no longer be marked as saved
            self.undo_stack.endMacro()
        if new_scene:
            self.on_action_fit_scene()

    def do_insert_images(self, filenames, pos=None):
        if not pos:
            pos = self.get_view_center()
        self.scene.deselect_all_items()
        self.undo_stack.beginMacro('Insert Images')
        # Where they were dropped, or where the view is looking: a group
        # there takes them in once they have arrived
        self.insert_images_pos = self.mapToScene(pos)
        self.worker = fileio.ThreadedIO(
            fileio.load_images,
            filenames,
            self.insert_images_pos,
            self.scene,
            fit_size=self.new_image_size())
        self.worker.progress.connect(self.on_items_loaded)
        self.worker.finished.connect(
            partial(self.on_insert_images_finished,
                    not self.scene.items()))
        self.progress = widgets.BeeProgressDialog(
            'Loading images',
            worker=self.worker,
            parent=self)
        self.worker.start()

    def on_action_insert_images(self):
        self.cancel_active_modes()
        formats = self.get_supported_image_formats(QtGui.QImageReader)
        logger.debug(f'Supported image types for reading: {formats}')
        filenames, f = QtWidgets.QFileDialog.getOpenFileNames(
            parent=self,
            caption='Select one or more images to open',
            filter=f'Images ({formats})')
        self.do_insert_images(filenames)

    def insert_at(self, items, pos, name):
        """Put new items on the board, in the group they land on.

        One step of undo, whether a group takes them or not.
        """

        self.undo_stack.beginMacro(name)
        self.undo_stack.push(commands.InsertItems(self.scene, items, pos))
        self.scene.put_in_group_at(items, pos)
        self.undo_stack.endMacro()

    def mouse_on_board(self):
        """Where the mouse is, in board coordinates."""

        return self.mapToScene(self.mapFromGlobal(self.cursor().pos()))

    def paste_position(self):
        """Where what is pasted goes, centred there.

        Under the mouse. Pasted from the menu of a right click, where
        the click was, rather than where the menu's Paste ended up under
        the mouse. Pasted from the menu bar, with the mouse off the
        board, in the middle of what can be seen.
        """

        if self.context_menu_pos is not None:
            return self.context_menu_pos
        point = self.viewport().mapFromGlobal(QtGui.QCursor.pos())
        if not self.viewport().rect().contains(point):
            point = self.get_view_center()
        return self.mapToScene(point)

    def new_note_at(self, pos):
        """A new note at a point on the board, open for writing.

        With the placeholder selected, so that typing replaces it.
        """

        self.cancel_active_modes()
        item = BeeTextItem()
        item.setScale(1 / self.get_scale())
        self.insert_at([item], pos, 'Insert text')
        item.enter_edit_mode()
        cursor = item.textCursor()
        cursor.select(QtGui.QTextCursor.SelectionType.Document)
        item.setTextCursor(cursor)
        return item

    def on_action_insert_text(self):
        self.new_note_at(self.mouse_on_board())

    def on_action_copy(self):
        logger.debug('Copying to clipboard...')
        self.cancel_active_modes()
        clipboard = QtWidgets.QApplication.clipboard()
        items = self.scene.selectedItems(user_only=True)

        # Everything goes onto the clipboard in one go. The marker and
        # whatever other applications can use have to be set together:
        # the QMimeData returned by clipboard.mimeData() belongs to the
        # clipboard, and changing it in place is not supported. Doing
        # that lost the marker, and then pasting fell back to whatever
        # was on the clipboard from before -- which is why copying a
        # group, which offers other applications nothing, pasted the
        # image copied before it.
        mimedata = QtCore.QMimeData()

        # What other applications are handed. A picture on its own goes
        # as a picture. Anything else goes as its words, all of them in
        # the order they are read: a group's title over what it holds,
        # a list with its dashes, and a task list with its boxes and
        # numbers, so that pasting it elsewhere keeps all of it. Only a
        # selection with no words at all falls back to a picture.
        text = ''
        if not (len(items) == 1 and items[0].is_image):
            text = passages(item.text_for_other_programs()
                            for item in in_reading_order(items))
        if text:
            mimedata.setText(text)
        else:
            items[0].add_to_mimedata(mimedata)

        # The marker tells us to look up the internal clipboard when
        # pasting, which is where all of the items are kept
        mimedata.setData(
            'beeref/items', QtCore.QByteArray.number(len(items)))
        clipboard.setMimeData(mimedata)

        self.scene.copy_selection_to_internal_clipboard()

    def on_action_paste(self):
        self.cancel_active_modes()
        logger.debug('Pasting from clipboard...')
        clipboard = QtWidgets.QApplication.clipboard()
        pos = self.paste_position()

        # See if we need to look up the internal clipboard:
        data = clipboard.mimeData().data('beeref/items')
        logger.debug(f'Custom data in clipboard: {data}')
        if data and self.scene.internal_clipboard:
            # Checking that internal clipboard exists since the user
            # may have opened a new scene since copying.
            self.scene.paste_from_internal_clipboard(pos)
            return

        # Files copied in a folder on the computer: the pictures, as
        # dropping the same files brings in. The clipboard also names
        # them in words, which came in as a note of their paths.
        urls = clipboard.mimeData().urls()
        if urls and all(url.isLocalFile() for url in urls):
            self.do_insert_images(fileio.held_open(urls),
                                  self.mapFromScene(pos))
            return

        # A table before a picture: Excel puts a picture of the cells on
        # the clipboard beside the cells themselves, and whoever copied
        # cells wants the cells. A picture copied on its own comes with
        # no table, so it still arrives as a picture.
        rows = tables.table_from_mimedata(clipboard.mimeData())
        if rows:
            self.paste_table(rows, pos)
            return

        img = clipboard.image()
        if not img.isNull():
            item = BeePixmapItem(without_pointless_alpha(img))
            item.setScale(item.fit_scale_to(self.new_image_size()))
            self.insert_at([item], pos, 'Paste image')
            if len(self.scene.items()) == 1:
                # This is the first image in the scene
                self.on_action_fit_scene()
            return

        text = clipboard.text()
        written = link_preview.image_in(text)
        if not written.isNull():
            # A picture copied as its address, the address being the
            # picture itself; as a note it was a page of letters
            item = BeePixmapItem(without_pointless_alpha(written))
            item.setScale(item.fit_scale_to(self.new_image_size()))
            self.insert_at([item], pos, 'Paste image')
            return
        link = link_preview.link_in(text)
        if link and self.settings.valueOrDefault('Items/link_previews'):
            self.paste_link(link, text, pos)
            return
        if text:
            self.paste_text(text, pos)
            return

        msg = 'No image data or text in clipboard or image too big'
        logger.info(msg)
        widgets.BeeNotification(self, msg)

    def paste_text(self, text, pos):
        item = BeeTextItem(text)
        item.setScale(1 / self.get_scale())
        self.insert_at([item], pos, 'Paste text')
        return item

    def paste_link(self, url, text, pos):
        """Put a web address on the board at once, as a note, and the
        picture its page offers in the note's place once it is in.

        Fetching takes a second or two, and a paste that showed nothing
        for that long looked as if it had not worked. A page with no
        picture, or a site that cannot be reached, leaves the note.
        """

        note = self.paste_text(text, pos)
        self.fetch_preview(url, text, note)

    def fetch_preview(self, url, text, note):
        """Fetch the picture for a link, to take the place of its note."""

        if self.network is None:
            self.network = QtNetwork.QNetworkAccessManager(self)
        preview = link_preview.LinkPreview(url, self.network, self)
        self.link_previews.append(preview)
        preview.finished.connect(
            partial(self.on_link_preview, preview, url, text, note))
        preview.start()

    def on_link_preview(self, preview, url, text, note, image, icon,
                        reason):
        if preview in self.link_previews:
            self.link_previews.remove(preview)
        preview.deleteLater()
        if image.isNull():
            widgets.BeeNotification(self, 'This link has no preview')
            return
        if (note.scene() is not self.scene or note.edit_mode
                or note.toPlainText() != text):
            # Taken off the board, or being written in, or written in
            # since: the note is what is wanted now, not the picture
            logger.info(f'Preview of {url} not wanted any more')
            return
        item = BeePixmapItem(without_pointless_alpha(image))
        item.caption = preview.caption
        item.link_icon = icon
        item.link_title = preview.title or ''
        # As a card, a line of a list rather than a picture taking half
        # the window; the button beside it shows the whole picture
        item.link_card = True
        item.setScale(self.card_scale(item))
        self.replace_with([(note, item)], 'Show link preview')
        logger.info(f'Pasted a preview of {url}')

    def selected_link_previews(self):
        """The selected pictures that came from pasting a link: their
        caption is a web address and nothing else."""

        return [item for item in self.scene.selected_images()
                if link_preview.link_in(item.caption)]

    def card_scale(self, item):
        """The scale that brings a link's card in NEW_CARD_HEIGHT pixels
        tall at this zoom, inside whatever groups it is in. So cards made
        together are the same size, and line up."""

        side = item.card_picture_rect().height()
        if side <= 0:
            return 1
        if item.is_pinned:
            return self.pinned_scale(item)
        return self.NEW_CARD_HEIGHT / (
            side * self.get_scale() * item.parent_scale())

    def picture_scale(self, item):
        """The scale that brings a link's whole picture in as a pasted
        picture comes in, at this zoom."""

        crop = item.crop
        size = self.new_image_size()
        if crop.isEmpty() or size.isEmpty():
            return 1
        if item.is_pinned:
            return self.pinned_scale(item)
        return min(size.width() / crop.width(),
                   size.height() / crop.height()) / item.parent_scale()

    def show_links_as_card(self, card):
        """Show the selected links' pictures as cards, or whole."""

        pictures = [item for item in self.selected_link_previews()
                    if item.link_card != card]
        if not pictures:
            return
        if self.scene.caption_item in pictures:
            # Its band is about to go into the card
            self.scene.caption_item.exit_caption_edit_mode()
        self.undo_stack.push(commands.ShowLinkAsCard(
            pictures, card,
            self.card_scale if card else self.picture_scale))
        if any(item.is_pinned for item in pictures):
            self.place_pinned_notes()
        self.update_image_toolbar()

    def on_action_link_as_card(self):
        self.show_links_as_card(True)

    def on_action_link_as_picture(self):
        self.show_links_as_card(False)

    def on_action_link_card(self):
        """The button: cards when not all of them are, else pictures."""

        pictures = self.selected_link_previews()
        self.show_links_as_card(
            not pictures or not all(item.link_card for item in pictures))

    def selected_link_notes(self):
        """The selected notes that are a web address and nothing else.

        Not one with a title: its picture would have nowhere to keep it.
        One pinned to the window is, and its picture takes its place in
        the tab.
        """

        return [item for item in self.scene.selected_text_items()
                if not item.shows_header()
                and link_preview.link_in(item.toPlainText())]

    def on_action_link_as_preview(self):
        """Show each selected link as the picture its page offers, with
        the site's icon, as a pasted link is shown."""

        notes = self.selected_link_notes()
        if not notes:
            return
        if self.scene.edit_item in notes:
            # Its words are settled first: a note still being written in
            # is one the picture would not take the place of
            self.scene.edit_item.exit_edit_mode()
        for note in notes:
            text = note.toPlainText()
            self.fetch_preview(link_preview.link_in(text), text, note)
        widgets.BeeNotification(self, 'Fetching a preview of the link...')

    def on_action_link_as_text(self):
        """Put each selected link's picture away, leaving the link as a
        note, the way it was before its preview came in."""

        pictures = self.selected_link_previews()
        if not pictures:
            return
        pairs = []
        for picture in pictures:
            note = BeeTextItem(picture.caption)
            note.setScale(1 / self.get_scale())
            pairs.append((picture, note))
        self.replace_with(pairs, 'Show link as text')

    def replace_with(self, pairs, name):
        """Put each new item where an old one is, in one step of undo.

        Where it is now, which need not be where it was put down, and
        in the group it is in. A new item is selected if the old one
        was, and what else is selected stays selected: the board may
        have gone on being worked on since.
        """

        olds = [old for old, new in pairs]
        selected = [item for item in self.scene.selectedItems(user_only=True)
                    if item not in olds]
        was_selected = [old.isSelected() for old in olds]
        self.undo_stack.beginMacro(name)
        for old, new in pairs:
            # Measured as a paste measures what it puts down: the item
            # itself, without a caption or selection handles
            where = self.scene.itemsBoundingRect(items=[old]).center()
            pin = dict(old.pin) if getattr(old, 'pin', None) else None
            self.undo_stack.push(commands.DeleteItems(self.scene, [old]))
            self.undo_stack.push(
                commands.InsertItems(self.scene, [new], where))
            if pin is not None:
                # Pinned, it takes the old one's place in the tab, at the
                # size pinned things of its kind are shown. Its own: a
                # picture's width means nothing to a note
                pin.pop('width', None)
                new.set_pin(pin)
                new.setScale(self.pinned_scale(new))
            else:
                self.scene.put_in_group_at([new], where)
        self.undo_stack.endMacro()
        if any(getattr(new, 'is_pinned', False) for old, new in pairs):
            self.place_pinned_notes()
        self.scene.deselect_all_items()
        for (old, new), selected_before in zip(pairs, was_selected):
            new.setSelected(selected_before)
        for item in selected:
            item.setSelected(True)

    def paste_table(self, rows, pos):
        """Put a table copied from another application on the board.

        Its shape, its words, its merged cells, and how wide its columns
        are next to each other. Colours, borders and row heights stay
        behind: a table here has nowhere to put them.
        """

        item = BeeTextItem()
        item.setPlainText('')
        table = item.insert_table(len(rows), len(rows[0]))
        widths = tables.board_widths(
            rows, item.TABLE_COLUMN_WIDTH, narrowest=4 * item.TABLE_PADDING)
        if widths:
            item.set_column_widths(table, widths)
        # Merged before anything is written: what a merge covers is
        # empty, so nothing is run together by joining the cells
        for row, column, down, across in getattr(rows, 'merges', ()):
            table.mergeCells(row, column, down, across)
        for r, row in enumerate(rows):
            for c, words in enumerate(row):
                if words:
                    table.cellAt(r, c).firstCursorPosition().insertText(words)
        item.setScale(1 / self.get_scale())
        self.insert_at([item], pos, 'Paste table')
        logger.info(f'Pasted a table of {len(rows)} rows '
                    f'and {len(rows[0])} columns')

    def on_action_open_settings_dir(self):
        dirname = os.path.dirname(self.settings.fileName())
        QtGui.QDesktopServices.openUrl(
            QtCore.QUrl.fromLocalFile(dirname))

    def on_selection_changed(self):
        if sip.isdeleted(self.scene):
            # Closing: the board is taken down before the window, letting
            # go of what was chosen as it goes, one item at a time, and
            # each was an error in the log
            return
        logger.debug('Currently selected items: %s',
                     len(self.scene.selectedItems(user_only=True)))
        self.actiongroup_set_enabled('active_when_selection',
                                     self.scene.has_selection())
        self.actiongroup_set_enabled('active_when_single_image',
                                     self.scene.has_single_image_selection())
        self.actiongroup_set_enabled('active_when_image_selection',
                                     self.scene.has_image_selection())
        self.actiongroup_set_enabled('active_when_text_selection',
                                     self.scene.has_text_selection())
        self.update_table_actions()
        self.actiongroup_set_enabled('active_when_sizeable_selection',
                                     self.scene.has_sizeable_selection())
        self.update_pinned_toolbars()

        if self.scene.has_selection():
            item = self.scene.selectedItems(user_only=True)[0]
            grayscale = getattr(item, 'grayscale', False)
            actions.actions['grayscale'].qaction.setChecked(grayscale)
            actions.actions['lock_group'].qaction.setChecked(
                getattr(item, 'locked', False))
        self.viewport().repaint()

    def tool_cursor(self):
        """The cursor the tool in use wants, or None for the plain arrow."""

        if self.draw_tool is None:
            return None
        if self.draw_tool == constants.TEXT_TOOL:
            return BeeAssets().cursor_text()
        if self.draw_tool in constants.PUT_DOWN_TOOLS:
            return BeeAssets().cursor_tool(self.draw_tool)
        if self.draw_tool in constants.STAMP_TOOLS:
            return self.stamp_cursor()
        return Qt.CursorShape.CrossCursor

    def on_cursor_changed(self, cursor):
        """An item under the mouse asks for a cursor of its own.

        Ignored while a tool is in use. Items ask as the mouse passes
        over them, which took the T away from the text tool -- and the
        cross from the drawing tools -- without anything having been
        put away.
        """

        if self.active_mode is None and self.draw_tool is None:
            self.viewport().setCursor(cursor)

    def on_cursor_cleared(self):
        if self.active_mode is not None:
            return
        tool = self.tool_cursor()
        if tool is None:
            self.viewport().unsetCursor()
        else:
            # Back to the tool's own cursor, not to the arrow
            self.viewport().setCursor(tool)

    def recalc_scene_rect(self):
        """Resize the scene rectangle so that it is always one view width
        wider than all items' bounding box at each side and one view
        width higher on top and bottom. This gives the impression of
        an infinite canvas."""

        if self.previous_transform:
            return
        logger.trace('Recalculating scene rectangle...')
        try:
            items = self.scene.itemsBoundingRect()
            topleft = self.mapFromScene(items.topLeft())
            topleft = self.mapToScene(QtCore.QPoint(
                topleft.x() - self.size().width(),
                topleft.y() - self.size().height()))
            bottomright = self.mapFromScene(items.bottomRight())
            bottomright = self.mapToScene(QtCore.QPoint(
                bottomright.x() + self.size().width(),
                bottomright.y() + self.size().height()))
            self.setSceneRect(QtCore.QRectF(topleft, bottomright))
        except OverflowError:
            logger.info('Maximum scene size reached')
        logger.trace('Done recalculating scene rectangle')

    # How far in the board can be zoomed at most: one unit of the board
    # this many pixels, far past the pixels of any picture on it
    MAX_ZOOM = 10000
    # The furthest from the board's origin, in pixels, the window may
    # have to count. Qt counts them in whole numbers, which run out at
    # two thousand million, and beyond that it stops scrolling at all.
    PIXEL_LIMIT = 1000000000

    def zoom_in_limit(self):
        """How far in the board can be zoomed.

        Until its furthest corner is PIXEL_LIMIT pixels from where Qt
        counts from. It used to be until the whole board came to ten
        million pixels across: on the real board, three hundred and
        eighty million units wide, that stopped a zoom with its first
        pictures still twenty pixels on screen. Measured from the
        origin rather than across, the same board goes a hundred times
        closer; a board near the origin, all the way to MAX_ZOOM.
        """

        items = self.scene.itemsBoundingRect()
        furthest = max(abs(items.left()), abs(items.right()),
                       abs(items.top()), abs(items.bottom()), 1)
        return min(self.MAX_ZOOM, self.PIXEL_LIMIT / furthest)

    def get_zoom_size(self, func):
        """Calculates the size of all items' bounding box in the view's
        coordinates.

        This helps ensure that we never zoom out too much (scene
        becomes so tiny that items become invisible) or zoom in too
        much (causing overflow errors).

        :param func: Function which takes the width and height as
            arguments and turns it into a number, for ex. ``min`` or ``max``.
        """

        # Asked for once: it walks every item on the board, and a
        # smooth zoom lands here on every frame of every step
        items = self.scene.itemsBoundingRect()
        topleft = self.mapFromScene(items.topLeft())
        bottomright = self.mapFromScene(items.bottomRight())
        return func(bottomright.x() - topleft.x(),
                    bottomright.y() - topleft.y())

    def scale(self, *args, **kwargs):
        super().scale(*args, **kwargs)
        self.scene.on_view_scale_change()
        self.recalc_scene_rect()
        self.update_pinned_toolbars()

    def get_scale(self):
        return self.transform().m11()

    def pan(self, delta):
        if not self.scene.items():
            logger.debug('No items in scene; ignore pan')
            return

        # Scroll bars only hold whole numbers, and a smooth zoom asks
        # for many small movements. Throwing away the fraction each
        # time leaves the view shuffling back and forth by a pixel,
        # which reads as everything trembling -- text worst of all, its
        # letters landing on a different pixel from one frame to the
        # next. What is left over is carried into the next move.
        wanted = QtCore.QPointF(delta) + self.pan_remainder
        x = round(wanted.x())
        y = round(wanted.y())
        self.pan_remainder = QtCore.QPointF(wanted.x() - x, wanted.y() - y)

        hscroll = self.horizontalScrollBar()
        hscroll.setValue(hscroll.value() + x)
        vscroll = self.verticalScrollBar()
        vscroll.setValue(vscroll.value() + y)

    def zoom(self, delta, anchor):
        if not self.scene.items():
            logger.debug('No items in scene; ignore zoom')
            return

        # We calculate where the anchor is before and after the zoom
        # and then move the view accordingly to keep the anchor fixed
        # We can't use QGraphicsView's AnchorUnderMouse since it
        # uses the current cursor position while we need the initial mouse
        # press position for zooming with Ctrl + Middle Drag
        # Worked out in fractions of a pixel rather than whole ones.
        # Rounding the anchor, and the correction that follows it, on
        # every step of a smooth zoom is what made the canvas tremble.
        anchor = QtCore.QPointF(anchor)
        to_scene, _ = self.viewportTransform().inverted()
        ref_point = to_scene.map(anchor)
        if delta == 0:
            return
        self.start_quick_zoom()
        factor = 1 + abs(delta / 1000)
        if delta > 0:
            # Up to the limit exactly, rather than stopping a step short
            factor = min(factor, self.zoom_in_limit() / self.get_scale())
            if factor > 1.000001:
                self.scale(factor, factor)
            else:
                logger.debug('Maximum zoom reached')
                return
        else:
            if self.get_zoom_size(min) > 50:
                self.scale(1/factor, 1/factor)
            else:
                logger.debug('Minimum zoom size reached')
                return

        self.pan(self.viewportTransform().map(ref_point) - anchor)
        self.reset_previous_transform()

    def start_quick_zoom(self):
        """Draw the board from a picture of it while it is being zoomed.

        Every item is kept drawn at the size it is seen, which spares
        drawing it again while the board is moved -- but not while it is
        zoomed. Letters are prepared afresh for every size they are drawn
        at, and a zoom draws every word on the board at a new size in
        every frame: with the whole of a large board in sight, that took
        a tenth of a second a frame.

        So as a zoom begins, the board is drawn once into a picture, and
        while it goes on that picture is scaled: a frame costs a few
        milliseconds whatever is on the board. Only what comes into view
        past the picture's edges, and the tab of pinned notes, which is
        never zoomed, are drawn as they are. The board is a little soft
        while the zoom lasts, and drawn sharp again a moment after it
        stops -- see QUICK_ZOOM_SETTLE.
        """

        self.quick_zoom_timer.start()
        if self.quick_zoom is not None:
            # Taken again once it has been scaled so far that it would
            # look blurred -- or, zoomed out, would leave too much of the
            # window to be drawn round it
            _, then = self.quick_zoom
            stretched = self.get_scale() / then.m11() if then.m11() else 1
            low, high = self.QUICK_ZOOM_RANGE
            if low <= stretched <= high:
                return
        viewport = self.viewport()
        ratio = viewport.devicePixelRatioF()
        picture = QtGui.QPixmap(
            max(1, round(viewport.width() * ratio)),
            max(1, round(viewport.height() * ratio)))
        picture.setDevicePixelRatio(ratio)
        picture.fill(self.backgroundBrush().color())
        # Drawn the way the window itself is, which uses what every item
        # keeps of itself drawn: QGraphicsView.render draws each of them
        # afresh, and on the real board that was a tenth of a second
        # every time a zoom began. Without what floats over the board --
        # bars, overlays -- which would be stretched with it, and without
        # the pinned notes, which stay as they are.
        self.quick_zoom = None
        with self.scene.pinned_notes_hidden():
            viewport.render(
                picture, QtCore.QPoint(), QtGui.QRegion(),
                QtWidgets.QWidget.RenderFlag.DrawWindowBackground)
        self.quick_zoom = (picture, QtGui.QTransform(self.viewportTransform()))

    def end_quick_zoom(self):
        """The zoom has stopped: draw the board itself, sharp, again."""

        if self.quick_zoom is None:
            return
        self.quick_zoom = None
        self.viewport().update()

    def paintEvent(self, event):
        if self.quick_zoom is None:
            super().paintEvent(event)
            return
        picture, then = self.quick_zoom
        back, invertible = then.inverted()
        if not invertible:
            super().paintEvent(event)
            return
        # Where the picture lands now: from the window as it was, to the
        # board, to the window as it is
        mapping = back * self.viewportTransform()
        size = picture.deviceIndependentSize()
        landed = mapping.mapRect(QtCore.QRectF(0, 0, size.width(),
                                               size.height()))
        # Whole pixels inside it, so that no seam is left between the
        # picture and what is drawn round it
        inside = QtCore.QRect(
            math.ceil(landed.left()), math.ceil(landed.top()),
            max(0, math.floor(landed.right()) - math.ceil(landed.left())),
            max(0, math.floor(landed.bottom()) - math.ceil(landed.top())))
        window = self.viewport().rect()
        drawn = QtGui.QRegion(window).subtracted(QtGui.QRegion(inside))
        tab = self.pins_tab_rect().toAlignedRect()
        if not tab.isEmpty():
            drawn = drawn.united(QtGui.QRegion(tab))
        drawn = drawn.intersected(event.region())
        if not drawn.isEmpty():
            super().paintEvent(QtGui.QPaintEvent(drawn))
        shown = QtGui.QRegion(inside).intersected(event.region())
        if not tab.isEmpty():
            shown = shown.subtracted(QtGui.QRegion(tab))
        if shown.isEmpty():
            return
        painter = QtGui.QPainter(self.viewport())
        painter.setClipRegion(shown)
        painter.setRenderHint(
            QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        painter.setTransform(mapping)
        painter.drawPixmap(QtCore.QPointF(0, 0), picture)
        painter.end()

    def new_image_size(self):
        """How big an image arriving on the board should be.

        In scene coordinates, so it comes out the same share of the
        window whatever the board is zoomed to.
        """

        scale = self.get_scale()
        return QtCore.QSizeF(
            self.width() * self.NEW_IMAGE_SHARE / scale,
            self.height() * self.NEW_IMAGE_SHARE / scale)

    def smooth_zoom(self, delta, anchor):
        """Zoom towards the anchor over the next few frames.

        Turns of the wheel add up rather than replacing each other, so
        spinning it quickly still arrives where it should.
        """

        self.pending_zoom += delta
        self.zoom_anchor = anchor
        if not self.zoom_timer.isActive():
            self.last_zoom_step = time.monotonic()
            self.zoom_timer.start()

    def step_zoom(self):
        """One frame of a smoothed zoom, by the clock.

        Each step used to take a fixed share of what was left, so a
        zoom took as many frames as it took. On a board where a frame
        costs three times what the timer asks for -- which is what a
        few hundred items zoomed out to fit the window comes to -- a
        turn of the wheel then took three times as long to arrive, and
        the board seemed to drift to a halt rather than stop.

        Taking the share from the time that has actually passed instead
        settles the zoom in the same moment however long the frames
        take: fewer, larger steps when the board is busy.
        """

        now = time.monotonic()
        # Explicitly against None: a clock can read zero, and treating
        # that as "not started yet" left the zoom never moving at all
        started = now if self.last_zoom_step is None else self.last_zoom_step
        elapsed = now - started
        self.last_zoom_step = now

        if abs(self.pending_zoom) <= self.ZOOM_REMAINDER:
            step = self.pending_zoom
            self.pending_zoom = 0
            self.zoom_timer.stop()
        else:
            step = self.pending_zoom * self.zoom_share(elapsed)
            self.pending_zoom -= step
        if step:
            self.zoom(step, self.zoom_anchor)

    def zoom_share(self, elapsed):
        """How much of what is left a step covers, for this long a frame.

        ``ZOOM_SMOOTHING`` per ``ZOOM_INTERVAL``, so a frame arriving on
        time behaves exactly as it always did, and a late one catches up
        by as much as it is late.
        """

        intervals = min(elapsed * 1000 / self.ZOOM_INTERVAL,
                        self.ZOOM_MAX_CATCHUP)
        if intervals <= 0:
            return 0
        return 1 - (1 - self.ZOOM_SMOOTHING) ** intervals

    # What a scroll made with fingers goes through, from touching the
    # trackpad to gliding on after they lift. The wheel of a mouse goes
    # through none of it, and neither does a trackpad on Windows, which
    # is told apart from a wheel no other way.
    TRACKPAD_PHASES = (Qt.ScrollPhase.ScrollBegin,
                       Qt.ScrollPhase.ScrollUpdate,
                       Qt.ScrollPhase.ScrollEnd,
                       Qt.ScrollPhase.ScrollMomentum)

    def is_trackpad_scroll(self, event):
        return event.phase() in self.TRACKPAD_PHASES

    def trackpad_movement(self, event):
        """How far two fingers on a trackpad ask the board to move.

        As far as the fingers went, so that the board stays under them;
        which way round is the Mac's own setting, already seen to by the
        time the movement arrives here.
        """

        moved = event.pixelDelta()
        if moved.isNull():
            # No distance given: go by the turns of a wheel it stands for,
            # as far as the wheel moves the board when it pans
            moved = QtCore.QPointF(event.angleDelta()) * 0.5
        return QtCore.QPointF(-moved.x(), -moved.y())

    def viewportEvent(self, event):
        if (event.type() == QtCore.QEvent.Type.NativeGesture
                and self.pinch(event)):
            return True
        return super().viewportEvent(event)

    def pinch(self, event):
        """Zoom by two fingers pinched or spread on a trackpad.

        About the point under the fingers, and at once rather than over
        the next few frames as a turn of the wheel is: the board has to
        stay under the fingers. Says whether the gesture was a pinch.
        """

        if event.gestureType() != Qt.NativeGestureType.ZoomNativeGesture:
            return False
        # How much bigger the fingers ask for, as a share of what is
        # seen now: 0.02 is two hundredths bigger, -0.02 as much smaller
        grown = event.value()
        if grown > 0:
            self.zoom(1000 * grown, event.position())
        elif -0.9 < grown < 0:
            # zoom makes smaller by dividing, where what is asked for
            # here is to multiply by a little less than one
            self.zoom(-1000 * (1 / (1 + grown) - 1), event.position())
        event.accept()
        return True

    def wheelEvent(self, event):
        spacemouse = getattr(self, 'spacemouse', None)
        if spacemouse is not None and spacemouse.is_moving():
            # 3DxWare can turn a push of the cap into wheel turns too,
            # and zooming by notches on top of the glide makes it jump;
            # see SpaceMouseNavigator.ignore_wheel
            spacemouse.ignore_wheel()
            event.accept()
            return
        if self.scroll_pins_by_wheel(event):
            return
        action, inverted\
            = self.keyboard_settings.mousewheel_action_for_event(event)

        if action == 'zoom' and self.is_trackpad_scroll(event):
            # Two fingers drawn across a trackpad move the board, as in
            # every other program on a Mac, where a wheel would zoom it.
            # Pinching is what zooms there; see pinch.
            self.pan(self.trackpad_movement(event))
            event.accept()
            return

        delta = event.angleDelta().y()
        if inverted:
            delta = delta * -1

        if action == 'zoom':
            self.smooth_zoom(delta, event.position())
            event.accept()
            return
        if action == 'pan_horizontal':
            self.pan(QtCore.QPointF(0, 0.5 * delta))
            event.accept()
            return
        if action == 'pan_vertical':
            self.pan(QtCore.QPointF(0.5 * delta, 0))
            event.accept()
            return

    def mousePressEvent(self, event):
        # Whatever the press does, it is to the board itself, not to a
        # picture of it from a moment ago
        self.end_quick_zoom()
        if self.mousePressEventMainControls(event):
            return

        if (self.draw_tool and event.button() == Qt.MouseButton.LeftButton):
            if self.draw_tool == constants.TEXT_TOOL:
                self.write_note_at(event.pos())
            elif self.draw_tool in constants.PUT_DOWN_TOOLS:
                self.put_down_at(event.pos())
            elif self.draw_tool in constants.STAMP_TOOLS:
                self.stamp_at(event.pos())
            else:
                self.start_drawing(self.mapToScene(event.pos()))
            event.accept()
            return

        if self.active_mode == self.SAMPLE_COLOR_MODE:
            if (event.button() == Qt.MouseButton.LeftButton):
                color = self.scene.sample_color_at(
                    self.mapToScene(event.pos()))
                if color:
                    name = qcolor_to_hex(color)
                    clipboard = QtWidgets.QApplication.clipboard()
                    clipboard.setText(name)
                    self.scene.internal_clipboard = []
                    msg = f'Copied color to clipboard: {name}'
                    logger.debug(msg)
                    widgets.BeeNotification(self, msg)
                else:
                    logger.debug('No color found')
            self.cancel_sample_color_mode()
            event.accept()
            return

        action, inverted = self.keyboard_settings.mouse_action_for_event(event)

        if action == 'zoom':
            self.active_mode = self.ZOOM_MODE
            self.event_start = event.position()
            self.event_anchor = event.position()
            self.event_inverted = inverted
            event.accept()
            return

        if action == 'pan':
            logger.trace('Begin pan')
            self.active_mode = self.PAN_MODE
            self.event_start = event.position()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            # ClosedHandCursor and OpenHandCursor don't work, but I
            # don't know if that's only on my system or a general
            # problem. It works with other cursors.
            event.accept()
            return

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        # The buttons of a pinned note show while the mouse is over it
        self.update_pinned_controls(event.position())
        if self.drawing_item is not None:
            self.continue_drawing(
                self.mapToScene(event.pos()),
                proportional=bool(event.modifiers()
                                  & Qt.KeyboardModifier.ShiftModifier))
            event.accept()
            return

        if self.active_mode == self.PAN_MODE:
            self.reset_previous_transform()
            pos = event.position()
            self.pan(self.event_start - pos)
            self.event_start = pos
            event.accept()
            return

        if self.active_mode == self.ZOOM_MODE:
            self.reset_previous_transform()
            pos = event.position()
            delta = (self.event_start - pos).y()
            if self.event_inverted:
                delta *= -1
            self.event_start = pos
            self.zoom(delta * 20, self.event_anchor)
            event.accept()
            return

        if self.active_mode == self.SAMPLE_COLOR_MODE:
            self.sample_color_widget.update(
                event.position(),
                self.scene.sample_color_at(self.mapToScene(event.pos())))
            event.accept()
            return

        if self.mouseMoveEventMainControls(event):
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.drawing_item is not None:
            self.finish_drawing()
            event.accept()
            return

        if self.active_mode == self.PAN_MODE:
            logger.trace('End pan')
            self.viewport().unsetCursor()
            self.active_mode = None
            event.accept()
            return
        if self.active_mode == self.ZOOM_MODE:
            self.active_mode = None
            event.accept()
            return
        if self.mouseReleaseEventMainControls(event):
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        # Out of the window, and so off any pinned note
        self.update_pinned_controls()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # A picture of the board as it was framed no longer fits it
        self.end_quick_zoom()
        self.recalc_scene_rect()
        if self.layers_handle.isVisible():
            self.layers_handle.reposition()
        if self.legend_handle.isVisible():
            self.legend_handle.reposition()
        toolbar = getattr(self, 'draw_toolbar', None)
        if toolbar is not None:
            # Kept to the corner it is nearest, out of the way of the
            # handles, before what keeps out of its own way is placed
            toolbar.reposition()
        self.update_pinned_toolbars()
        self.welcome_overlay.resize(self.size())
        if self.loading_overlay.isVisible():
            self.loading_overlay.resize(self.size())
        if self.shortcuts_hint.isVisible():
            self.shortcuts_hint.reposition()
        if self.find_bar.isVisible():
            self.find_bar.reposition()
        bar = getattr(self, 'elsewhere_bar', None)
        if bar is not None and not bar.isHidden():
            bar.reposition()
        if self.spotify_player is not None \
                and self.spotify_player.isVisible():
            self.spotify_player.place()

    def pin_toolbar_to(self, toolbar, items, avoid=None):
        """Put a bar over the given items, or hide it if there are none.

        A bar given something to ``avoid`` goes above that bar as well,
        so two of them stack instead of covering each other.
        """

        if toolbar is None:
            return
        if not items:
            toolbar.hide()
            return
        tab = self.pins_tab_rect()
        if (avoid is None and not tab.isEmpty()
                and all(getattr(item, 'is_pinned', False) for item in items)):
            # Beside the tab, level with what it acts on: above it, the
            # bar covered whatever stood above that in the tab. With the
            # tab scrolled, level with what is in sight of it.
            seen = self.pinned_seen_rect(items[0])
            if seen.isEmpty():
                seen = items[0].screen_rect(self)
            self.beside_pins_tab(toolbar, seen, tab)
        else:
            rect = items[0].sceneBoundingRect()
            for item in items[1:]:
                rect = rect.united(item.sceneBoundingRect())
            toolbar.pin_to(self.mapFromScene(rect).boundingRect(),
                           avoid=avoid)
        if toolbar.isHidden():
            toolbar.show()
            # Over the labels of pinned notes; see bring_into_sight
            toolbar.raise_()

    def beside_pins_tab(self, toolbar, rect, tab):
        """Put a bar outside the tab of pinned notes, level with ``rect``:
        on the side of the tab with the more room, kept in the window."""

        toolbar.adjustSize()
        area = self.viewport().rect()
        gap = toolbar.GAP
        if tab.center().x() > area.width() / 2:
            x = tab.left() - toolbar.width() - gap
        else:
            x = tab.right() + gap
        x = max(0, min(round(x), area.width() - toolbar.width()))
        y = max(0, min(round(rect.top()), area.height() - toolbar.height()))
        toolbar.move(x, y)

    def update_text_toolbar(self):
        """Show the text buttons over the selected text, or not at all."""

        toolbar = getattr(self, 'text_toolbar', None)
        items = self.scene.selected_text_items()
        if toolbar is not None and items:
            toolbar.update_title(items[0])
            toolbar.show_link_button(bool(self.selected_link_notes()))
        self.pin_toolbar_to(toolbar, items)

    def update_draw_item_toolbar(self):
        """Show the drawing buttons over the selected drawings."""

        self.pin_toolbar_to(getattr(self, 'draw_item_toolbar', None),
                            self.scene.selected_draw_items())

    def update_group_toolbar(self):
        """Show the group buttons over the selected groups."""

        toolbar = getattr(self, 'group_toolbar', None)
        groups = self.scene.selected_groups()
        if toolbar is not None and groups:
            toolbar.update_lock(groups[0].locked)
            toolbar.update_title(groups[0])
        self.pin_toolbar_to(toolbar, groups)

    def pdf_to_turn(self):
        """The one picture of a PDF of several pages that is selected."""

        images = self.scene.selected_images()
        if len(images) == 1 and images[0].page_count() > 1:
            return images[0]
        return None

    def turn_page(self, step):
        """Show the page before, or after, of the PDF selected."""

        item = self.pdf_to_turn()
        if item is None:
            return False
        page = max(0, min(item.page + step, item.page_count() - 1))
        if page != item.page:
            self.undo_stack.push(commands.TurnPage(self, item, page))
        return True

    def on_action_previous_page(self):
        self.turn_page(-1)

    def on_action_next_page(self):
        self.turn_page(1)

    def update_image_toolbar(self):
        """Show the crop and contour buttons over the selected images."""

        toolbar = getattr(self, 'image_toolbar', None)
        images = self.scene.selected_images()
        if toolbar is not None and images:
            toolbar.update_state(images)
        self.pin_toolbar_to(toolbar, images)

    def update_table_toolbar(self):
        """Show the table buttons while the cursor is inside a table.

        Placed above the text bar rather than on top of it: a note
        holding a table has both, and they would otherwise land in the
        same spot.
        """

        toolbar = getattr(self, 'table_toolbar', None)
        item = self.scene.item_with_table()
        if toolbar is None:
            return
        if item is None:
            toolbar.hide()
            return
        toolbar.update_headers(item)
        toolbar.update_cells(item)
        self.pin_toolbar_to(toolbar, [item],
                            avoid=getattr(self, 'text_toolbar', None))

    def update_pinned_toolbars(self):
        """Keep the bars over what they act on.

        Called whenever anything could have moved an item on screen: the
        selection changing, an item being dragged, zooming, panning, or
        the window being resized. The notes pinned to the window go back
        to their spots first, so that a bar over one of them follows.
        """

        self.place_pinned_notes()
        self.update_text_toolbar()
        self.update_draw_item_toolbar()
        self.update_group_toolbar()
        self.update_image_toolbar()
        self.update_table_toolbar()
        toolbar = getattr(self, 'draw_toolbar', None)
        if toolbar is not None and toolbar.stamp_bar.isVisible():
            # Beside the last stamp put down, wherever that has gone
            toolbar.stamp_bar.reposition()

    def scrollContentsBy(self, dx, dy):
        super().scrollContentsBy(dx, dy)
        # Panning moves items under bars that would otherwise stay put
        self.update_pinned_toolbars()

    def setTransform(self, *args, **kwargs):
        super().setTransform(*args, **kwargs)
        # A zoom set in one go rather than by steps: the pinned notes
        # and the bars have to catch up just the same
        self.update_pinned_toolbars()

    # Notes pinned to the window: see BeeTextItem.set_pin. Every pinned
    # note shows its words at the same size, whatever size they were
    # written at or the note was on the board -- see pinned_scale -- and
    # within these bounds, should a note be written at an absurd size.
    PIN_MIN_SCALE = 0.05
    PIN_MAX_SCALE = 20

    def pinned_scale(self, note):
        """How much a pinned note is scaled for its words to show at the
        size every pinned note's do, set in the settings. Its title then
        shows at the same size as every other pinned title; see
        BeeTextItem.title_size. A pinned picture is scaled to the width
        it is shown at.
        """

        if getattr(note, 'TYPE', None) == BeePixmapItem.TYPE:
            across = note.pin_rect().width()
            if across <= 0:
                return 1
            return min(max(note.pinned_width() / across,
                           self.PIN_MIN_SCALE / 100), self.PIN_MAX_SCALE)
        usual = note.usual_point_size()
        standard = self.settings.valueOrDefault('Items/pinned_text_size')
        if usual <= 0 or standard <= 0:
            return 1
        return min(max(standard / usual, self.PIN_MIN_SCALE),
                   self.PIN_MAX_SCALE)

    def on_pinned_text_size_changed(self):
        """Show the pinned notes at the size just set."""

        self.place_pinned_notes()
        self.update_pinned_toolbars()

    def notes_to_pin(self):
        """What the pin buttons act on: the notes and pictures chosen,
        or the note written in."""

        notes = list(self.scene.selected_text_items())
        notes += list(self.scene.selected_images())
        writing = self.scene.edit_item
        if (writing is not None and getattr(writing, 'TYPE', None) == 'text'
                and writing not in notes):
            notes.append(writing)
        return notes

    def on_action_pin_note(self):
        """Pin the chosen notes to the window, or put them on the board.

        Pinned if any of them is not yet; put back if all of them are,
        so that a second press undoes the first.
        """

        notes = self.notes_to_pin()
        if not notes:
            return
        if all(note.is_pinned for note in notes):
            self.unpin_notes(notes)
        else:
            self.pin_notes([note for note in notes if not note.is_pinned])

    def pin_notes(self, notes):
        self.undo_stack.push(commands.PinNotes(self, notes, True))
        self.update_text_toolbar()
        self.update_pinned_toolbars()

    def unpin_notes(self, notes):
        self.undo_stack.push(commands.PinNotes(self, notes, False))
        self.update_text_toolbar()
        self.update_pinned_toolbars()

    def pin_note(self, item):
        """Fasten a note to the window: into the tab of pinned notes.

        At the left of the tab, under what is there already; out of any
        group it was in -- the window is not part of the board -- and with
        its words the size every pinned note's are. The size it had on
        the board is kept, to go back to when it is unpinned.
        """

        parent = item.parentItem()
        if parent is not None:
            scene_pos = item.scenePos()
            appearance = item.get_appearance()
            item.setParentItem(None)
            item.set_appearance(appearance)
            item.setPos(scene_pos)
            if getattr(parent, 'TYPE', None) == BeeGroupItem.TYPE:
                self.scene.refit_group(parent)
        order = max((self.pin_number(note, 'order') or 0
                     for note in self.scene.pinned_notes()), default=-1) + 1
        item.set_pin({'order': order, 'after': None, 'minimized': False,
                      'board_scale': item.scale()})
        item.setScale(self.pinned_scale(item))
        self.place_pinned_notes()

    def unpin_note(self, item, at=None):
        """Put a pinned note back on the board, where it is seen.

        At the size it had on the board before it was pinned; or, pinned
        in a version that did not keep that, at the size it is seen.
        Dragged out of the tab and let go of, with its top left at ``at``
        in the window's pixels: there, at the size it was seen in hand --
        what was let go of is what lands, rather than a note that jumps
        to another size, as small as a speck at some zooms.
        Whatever stood beside it in the tab now stands beside what it
        stood beside, and closes up the gap it leaves.
        """

        board_scale = None
        if item.pin is not None:
            order = self.pin_number(item, 'order')
            for note in self.scene.pinned_notes():
                if (note is not item
                        and self.pin_number(note, 'after') == order):
                    note.pin['after'] = item.pin.get('after')
            try:
                board_scale = float(item.pin.get('board_scale') or 0)
            except (TypeError, ValueError):
                board_scale = 0
        before = item.screen_rect(self)
        if at is not None:
            before.moveTopLeft(QtCore.QPointF(at))
        on_screen = item.scale()
        item.set_pin(None)
        if at is None and board_scale and board_scale > 0:
            item.setScale(board_scale)
        else:
            item.setScale(on_screen / self.get_scale())
        item.bring_to_front()
        after = item.screen_rect(self)
        item.setPos(item.pos()
                    + (before.topLeft() - after.topLeft()) / self.get_scale())

    # The pinned notes stand in a tab of their own, each this far from
    # the note it stands beside and from those above it, whether open or
    # folded to their labels. See pin_layout, and
    # widgets.pinned_notes.PinsTab.
    PINS_GAP = 8

    @staticmethod
    def pin_number(note, key):
        """A whole number the note keeps in its pin, or None."""

        try:
            value = note.pin.get(key)
            return None if value is None else int(value)
        except (AttributeError, TypeError, ValueError):
            return None

    def pinned_arrangement(self):
        """The pinned notes in the order they are laid out, and what
        each stands beside: the note to its left, or None for the left
        of the tab.

        A note keeps its place in that order as a number, and the note
        it stands beside by that note's number. Two with the same number
        -- one put back by undo after the others were numbered afresh --
        get one each, the later one a new one.
        """

        notes = sorted(self.scene.pinned_notes(),
                       key=lambda note: self.pin_number(note, 'order') or 0)
        spare = max((self.pin_number(note, 'order') for note in notes
                     if self.pin_number(note, 'order') is not None),
                    default=-1) + 1
        numbered = {}
        for note in notes:
            order = self.pin_number(note, 'order')
            if order is None or order in numbered:
                order = spare
                spare += 1
                note.pin['order'] = order
            numbered[order] = note
        notes = [numbered[order] for order in sorted(numbered)]
        anchors = {}
        for note in notes:
            after = self.pin_number(note, 'after')
            anchor = numbered.get(after) if after is not None else None
            anchors[note] = anchor if anchor is not note else None
        return notes, anchors

    def set_pinned_arrangement(self, notes, anchors):
        """Number the notes afresh in this order, each keeping the number
        of the note it stands beside."""

        for index, note in enumerate(notes):
            note.pin['order'] = index
        for note in notes:
            anchor = anchors.get(note)
            note.pin['after'] = (anchor.pin['order']
                                 if anchor in notes else None)

    def pin_layout(self, notes, anchors, sizes):
        """Where each pinned note goes in the tab, from the top left
        inside its margin.

        Across, a note stands a gap to the right of the note it stands
        beside, or at the left. Down, each in turn rises as far as it
        can: to a gap below every note before it that it would otherwise
        come within a gap of. So none is ever over another, and each
        keeps the same gap from what it stands against, whatever size
        those are.
        """

        gap = self.PINS_GAP
        lefts = {}

        def left_of(note, passed=()):
            if note in lefts:
                return lefts[note]
            anchor = anchors.get(note)
            if anchor is None or anchor not in sizes or anchor in passed:
                left = 0
            else:
                left = (left_of(anchor, passed + (note,))
                        + sizes[anchor].width() + gap)
            lefts[note] = left
            return left

        rects = {}
        for note in notes:
            size = sizes[note]
            left = left_of(note)
            right = left + size.width()
            top = 0
            for above in rects.values():
                if above.left() - gap < right and left < above.right() + gap:
                    top = max(top, above.bottom() + gap)
            rects[note] = QtCore.QRectF(left, top,
                                        size.width(), size.height())
        return rects

    def pins_tab_item(self, wanted):
        """The tab, on the board while there are pinned notes, else not.

        Made again when the board has been cleared, which takes every
        item with it, the tab included.
        """

        tab = getattr(self, 'pins_tab', None)
        if tab is not None and sip.isdeleted(tab):
            tab = None
        if not wanted:
            if tab is not None and tab.scene() is not None:
                tab.scene().removeItem(tab)
            return None
        if tab is None:
            tab = widgets.pinned_notes.PinsTab(
                self, BeeTextItem.PINNED_Z - 1)
            self.pins_tab = tab
        if tab.scene() is not self.scene:
            self.scene.addItem(tab)
        return tab

    def pins_tab_rect(self):
        """Where the tab is in the window now, in its pixels."""

        tab = getattr(self, 'pins_tab', None)
        if tab is None or sip.isdeleted(tab) or tab.scene() is None:
            return QtCore.QRectF()
        return tab.deviceTransform(self.viewportTransform()).mapRect(tab.rect)

    def pins_tab_top_left(self, size):
        """Where the tab goes, for its size: in its corner of the window.

        Kept inside the window, so that one made smaller brings the tab
        in with it; its own place is kept, and it goes back there once
        there is room again.
        """

        area = self.viewport().rect()
        state = self.scene.pins_tab
        right, bottom = state['corner']
        x, y = state['offset']
        left = area.width() - x - size.width() if right else x
        top = area.height() - y - size.height() if bottom else y
        left = max(0, min(left, area.width() - size.width()))
        top = max(0, min(top, area.height() - size.height()))
        return self.pins_tab_clear_of_bar(
            QtCore.QRectF(QtCore.QPointF(left, top), size)).topLeft()

    def tool_bar_rect(self):
        """Where the bar of tools is in the window, in its pixels."""

        toolbar = getattr(self, 'draw_toolbar', None)
        if toolbar is None or toolbar.isHidden():
            return QtCore.QRectF()
        return QtCore.QRectF(toolbar.geometry()).translated(
            -QtCore.QPointF(self.viewport().pos()))

    def pins_tab_clear_of_bar(self, rect):
        """The tab's place, moved out from under the bar of tools.

        The bar is a widget over the window and the tab is drawn on the
        board, under it: dragged up behind the bar, the tab's header --
        what it is dragged by and folded with -- was out of reach. Under
        a bar lying flat, the tab stands a gap below it, or above it if
        the bar is in the bottom half of the window; beside a bar
        standing upright, on the side away from the edge it is against.
        Its own place is kept, and it goes back there once the bar is
        not in the way.
        """

        bar = self.tool_bar_rect()
        gap = self.PINS_GAP
        if bar.isEmpty() or not rect.intersects(
                bar.adjusted(-gap, -gap, gap, gap)):
            return rect
        rect = QtCore.QRectF(rect)
        area = self.viewport().rect()
        if bar.height() > bar.width():
            if bar.center().x() < area.width() / 2:
                rect.moveLeft(bar.right() + gap)
            else:
                rect.moveRight(bar.left() - gap)
        elif bar.center().y() < area.height() / 2:
            rect.moveTop(bar.bottom() + gap)
        else:
            rect.moveBottom(bar.top() - gap)
        return rect

    def pins_tab_room(self, width):
        """How tall the tab can be for the bar of tools, standing this
        wide where its corner puts it: the room on its side of a bar
        lying flat across it -- None with nothing in the way, or a bar
        it stands beside."""

        bar = self.tool_bar_rect()
        gap = self.PINS_GAP
        left = self.pins_tab_top_left(QtCore.QSizeF(width, 0)).x()
        if (bar.isEmpty() or bar.height() > bar.width()
                or left >= bar.right() + gap
                or left + width <= bar.left() - gap):
            return None
        area = self.viewport().rect()
        if bar.center().y() < area.height() / 2:
            return area.height() - bar.bottom() - 2 * gap
        return bar.top() - 2 * gap

    def on_tool_bar_moved(self):
        """The bar of tools has been moved, or turned: what keeps out
        of its way moves with it."""

        self.place_pinned_notes()
        bar = getattr(self, 'elsewhere_bar', None)
        if bar is not None and not bar.isHidden():
            bar.reposition()

    def place_tool_bar(self):
        """Put the bar of tools back in its place, as what it keeps out
        of the way of has come or gone."""

        toolbar = getattr(self, 'draw_toolbar', None)
        if toolbar is not None:
            toolbar.reposition()
            self.on_tool_bar_moved()

    def remember_pins_tab(self, rect):
        """Keep where the tab is, from whichever corner it is nearest.

        So that a tab put at the bottom right stays at the bottom right
        when the window is made bigger, or the board opened on a larger
        screen, and grows up out of that corner as notes are added.
        """

        if rect.isEmpty():
            return
        area = self.viewport().rect()
        state = self.scene.pins_tab
        right = rect.center().x() > area.width() / 2
        bottom = rect.center().y() > area.height() / 2
        state['corner'] = [int(right), int(bottom)]
        state['offset'] = [
            area.width() - rect.right() if right else rect.left(),
            area.height() - rect.bottom() if bottom else rect.top()]

    def move_pins_tab(self, top_left):
        """The tab dragged by its header to here. Not a step to undo."""

        rect = QtCore.QRectF(self.pins_tab_rect())
        rect.moveTopLeft(QtCore.QPointF(top_left))
        self.remember_pins_tab(rect)
        self.place_pinned_notes()

    def put_on_screen(self, item, local, target):
        """Move something pinned so that a point of it is at ``target``.

        ``local`` is in the item's own coordinates, and ``target`` in the
        window's pixels. A pinned item ignores the zoom, but not where it
        is on the board, which is what is moved.
        """

        now = item.deviceTransform(self.viewportTransform()).map(local)
        shift = QtCore.QPointF(target) - now
        if abs(shift.x()) < 0.01 and abs(shift.y()) < 0.01:
            return
        item.setPos(item.pos() + shift / self.get_scale())

    def pinned_note_held(self, note):
        """Whether a pinned note is in hand -- dragged, or made wider.

        Left wherever the mouse has it until it is let go, and the tab
        with it, rather than put back in its place at every step.
        """

        if note.active_mode == note.WRAP_MODE:
            return True
        return (self.scene.active_mode == self.scene.MOVE_MODE
                and note.isSelected()
                and bool(QtWidgets.QApplication.mouseButtons()
                         & Qt.MouseButton.LeftButton))

    def place_pinned_notes(self):
        """Lay out the tab of pinned notes, and the notes in it.

        Each note stands ``PINS_GAP`` from the note it stands beside and
        from those above it, whether open or folded to its label -- see
        pin_layout -- so that none is ever over another, and opening one
        or folding it away moves those standing against it to keep the
        gap. The tab holds them all, and keeps to its corner of the
        window; folded away, it is just its header, and the notes are
        out of sight.
        """

        made = getattr(self, 'pinned_note_widgets', None)
        if made is None:
            return
        notes, anchors = self.pinned_arrangement()
        for note in list(made):
            if note not in notes:
                for widget in made.pop(note):
                    widget.hide()
                    widget.deleteLater()
        tab = self.pins_tab_item(bool(notes))
        self.pin_slots = []
        if tab is None:
            self.pins_clip = None
            return

        folded = bool(self.scene.pins_tab.get('minimized'))
        pad = tab.PADDING
        for note in notes:
            # Its words written bigger or smaller, or pinned in a version
            # that kept the size it was seen at: brought to the size every
            # pinned note's words are
            wanted = self.pinned_scale(note)
            if abs(note.scale() - wanted) > 1e-6:
                note.setScale(wanted)
        sizes = {}
        for note in notes:
            if note not in made:
                made[note] = (
                    widgets.pinned_notes.PinnedNoteControls(self, self, note),
                    widgets.pinned_notes.PinnedNoteLabel(self, self, note))
            controls, label = made[note]
            if note.is_minimized:
                label.refresh()
                sizes[note] = QtCore.QSizeF(label.size())
            else:
                # The note alone: its buttons are inside it, and take no
                # room of their own
                sizes[note] = note.screen_rect(self).size()
        rects = self.pin_layout(notes, anchors, sizes)

        scrolled = None
        scroll = 0
        if folded:
            width = tab.folded_width()
            height = tab.HEADER
        else:
            width = max(tab.MIN_WIDTH,
                        max(rect.right() for rect in rects.values())
                        + 2 * pad)
            content = max(rect.bottom() for rect in rects.values())
            height = tab.HEADER + 2 * pad + content
            limit = self.pins_tab_height_limit(width)
            if height > limit:
                # Too tall for the window: as tall as it can be, showing
                # what is scrolled into sight; see scroll_pins
                height = limit
                visible = height - tab.HEADER - 2 * pad
                scroll = max(0, min(self.scene.pins_scroll,
                                    content - visible))
                scrolled = (scroll, content, visible)
            # Kept within what there is to scroll; folded away, the tab
            # keeps how far down it was for when it is opened again
            self.scene.pins_scroll = scroll
        held = any(self.pinned_note_held(note) for note in notes)
        if held and not self.pins_tab_rect().isEmpty():
            # Something in the tab is in hand: the tab stays put and
            # grows from where it is, so that a side being dragged
            # follows the mouse
            top_left = self.pins_tab_rect().topLeft()
        else:
            top_left = self.pins_tab_top_left(QtCore.QSizeF(width, height))
        tab.set_look(width, height, len(notes), folded, scrolled)
        if not held and not any(made[note][1].dragging for note in notes):
            # Nothing in hand, so nothing to show the way to
            tab.set_drop_hint(None)
            self.pin_drop_plan = None
        self.put_on_screen(tab, QtCore.QPointF(0, 0), top_left)

        # What of the window the notes show in: under the header, down to
        # the bottom of the tab, and across all of the window, so that a
        # note being made wider is not cut short
        self.pins_clip = None
        if scrolled is not None:
            self.pins_clip = QtCore.QRectF(
                0, top_left.y() + tab.HEADER,
                self.viewport().width(), height - tab.HEADER)
        # Kept for working out where a note let go of would go
        self.pin_origin = top_left + QtCore.QPointF(
            pad, tab.HEADER + pad - scroll)
        self.pin_anchors = anchors
        self.pin_sizes = sizes
        for note in notes:
            slot = rects[note].translated(self.pin_origin)
            self.pin_slots.append((note, slot))
            self.place_pinned_note(note, slot, folded)
        self.update_pinned_controls()

    def pins_tab_height_limit(self, width=None):
        """How tall the tab of pinned notes may be: from where its corner
        puts it to the far side of the window, a gap short of it.

        Never less than half the window, so that a tab dragged most of
        the way down still shows enough to work in; it is then moved up
        to fit, as a tab too tall always was. But never taller than the
        room beside the bar of tools, when the bar is across it: see
        pins_tab_room.
        """

        area = self.viewport().rect()
        try:
            away = max(0, float(self.scene.pins_tab['offset'][1]))
        except (KeyError, IndexError, TypeError, ValueError):
            away = 0
        limit = max(area.height() - away - self.PINS_GAP,
                    area.height() / 2)
        room = None if width is None else self.pins_tab_room(width)
        if room is not None:
            limit = min(limit, room)
        return max(limit, widgets.pinned_notes.PinsTab.HEADER)

    # How far a pinned note scrolls for each line a turn of the wheel
    # scrolls a page
    PINS_WHEEL_LINE = 20

    def scroll_pins_by_wheel(self, event):
        """A turn of the wheel over a tab of pinned notes too tall for
        the window goes up or down it, as in any list too long to show
        whole. Says whether it did.

        Only while there is more to see: otherwise the wheel does there
        what it does on the rest of the board. And only with no key held,
        leaving those to the board's own zoom and moves.
        """

        tab = getattr(self, 'pins_tab', None)
        if (tab is None or sip.isdeleted(tab) or tab.scrolled is None
                or tab.folded
                or event.modifiers() != Qt.KeyboardModifier.NoModifier
                or not self.pins_tab_rect().contains(event.position())):
            return False
        pixels = event.pixelDelta().y()
        if pixels:
            down = -pixels
        else:
            down = (-event.angleDelta().y() / 120
                    * QtWidgets.QApplication.wheelScrollLines()
                    * self.PINS_WHEEL_LINE)
        if down:
            self.scroll_pins_to(self.scene.pins_scroll + down)
        event.accept()
        return True

    def scroll_pins_to(self, offset):
        """Scroll the tab of pinned notes this far down, in pixels.

        Rearranging the window, not the board: not a step to undo, nor
        kept in the file -- the board opens with the tab at the top.
        """

        if abs(offset - self.scene.pins_scroll) < 0.01:
            return
        self.scene.pins_scroll = offset
        self.update_pinned_toolbars()

    def keep_in_pins_sight(self, rect):
        """Scroll the tab of pinned notes so that this, in the window's
        pixels, is in sight: what a search found, or where the cursor is
        being written at."""

        clip = getattr(self, 'pins_clip', None)
        if clip is None or rect is None:
            return
        margin = self.PINS_GAP
        if rect.top() < clip.top() + margin or rect.height() > clip.height():
            down = rect.top() - clip.top() - margin
        elif rect.bottom() > clip.bottom() - margin:
            down = rect.bottom() - clip.bottom() + margin
        else:
            return
        self.scroll_pins_to(self.scene.pins_scroll + down)

    def pinned_cursor_moved(self):
        """The cursor moved in a note being written in: if the note is
        pinned, keep the line it is on in sight in the tab.

        Once the key that moved it has been dealt with, and the note
        laid out afresh: a line just started is only there then.
        """

        QtCore.QTimer.singleShot(0, self.keep_pinned_cursor_in_sight)

    def keep_pinned_cursor_in_sight(self):
        note = self.scene.edit_item
        if (note is None or not getattr(note, 'is_pinned', False)
                or note.is_minimized or not hasattr(note, 'words_rect')):
            return
        rect = note.words_rect(note.textCursor().position())
        if rect is not None:
            self.keep_in_pins_sight(note.deviceTransform(
                self.viewportTransform()).mapRect(rect))

    def clip_pinned_note(self, note):
        """Show of a pinned note only what is in the tab's sight."""

        clip = getattr(self, 'pins_clip', None)
        if clip is None or self.pinned_note_held(note):
            note.set_pin_clip(None)
            return
        on_screen = note.deviceTransform(self.viewportTransform())
        if clip.contains(on_screen.mapRect(note.boundingRect())):
            note.set_pin_clip(None)
            return
        to_note, invertible = on_screen.inverted()
        note.set_pin_clip(to_note.mapRect(clip) if invertible else None)

    def clip_pinned_widget(self, widget):
        """Show only the part of a label, or of a note's buttons, in the
        tab's sight. Says whether any of it is."""

        clip = getattr(self, 'pins_clip', None)
        geometry = QtCore.QRectF(widget.geometry())
        if clip is None or clip.contains(geometry):
            if not widget.mask().isEmpty():
                widget.clearMask()
            return True
        seen = clip.intersected(geometry)
        if seen.isEmpty():
            return False
        widget.setMask(QtGui.QRegion(
            seen.translated(-geometry.topLeft()).toAlignedRect()))
        return True

    def pinned_seen_rect(self, note):
        """What of a pinned note is in sight, in the window's pixels."""

        rect = note.screen_rect(self)
        clip = getattr(self, 'pins_clip', None)
        if clip is None or self.pinned_note_held(note):
            return rect
        return rect.intersected(clip)

    def place_pinned_note(self, note, slot, folded):
        """Put one pinned note in its slot of the tab -- or its label
        there, if it is folded away."""

        label = self.pinned_note_widgets[note][1]
        # Where a version that places each pinned note on its own will
        # show it, should the board be opened in one
        note.pin['corner'] = [0, 0]
        note.pin['offset'] = [slot.x(), slot.y()]
        if folded:
            note.setVisible(False)
            label.hide()
            return
        if note.is_minimized:
            note.setVisible(False)
            if label.dragging:
                # A label being dragged goes where the mouse takes it,
                # all of it in sight
                if not label.mask().isEmpty():
                    label.clearMask()
            else:
                label.move(round(slot.x()), round(slot.y()))
                if not self.clip_pinned_widget(label):
                    # Scrolled out of the tab's sight
                    label.hide()
                    return
            self.bring_into_sight(label)
            return
        note.setVisible(True)
        label.hide()
        if not self.pinned_note_held(note):
            # By the corner seen at the top left, not its own top left:
            # once flipped, that one is on the far side, and a picture
            # flipped in the tab stood half out of it
            transform = note.deviceTransform(self.viewportTransform())
            seen = transform.mapRect(note.pin_rect()).topLeft()
            note.placing = True
            try:
                self.put_on_screen(
                    note, transform.inverted()[0].map(seen), slot.topLeft())
            finally:
                note.placing = False
        self.clip_pinned_note(note)

    def update_pinned_controls(self, point=None):
        """Show the buttons of the pinned note under the mouse, and no
        others: in its title band, or in its top corner if it has none.

        ``point`` is where the mouse is, in the window's pixels; when it
        is not given, the mouse is asked.
        """

        made = getattr(self, 'pinned_note_widgets', None)
        if not made:
            return
        if point is None:
            point = self.viewport().mapFromGlobal(QtGui.QCursor.pos())
        point = QtCore.QPointF(point)
        folded = bool(self.scene.pins_tab.get('minimized'))
        for note, (controls, _) in made.items():
            if (folded or not note.is_pinned or note.is_minimized
                    or note.scene() is not self.scene
                    or self.pinned_note_held(note)
                    or not self.pinned_seen_rect(note).contains(point)):
                controls.hide()
                continue
            self.place_pinned_controls(note, controls)
            clip = getattr(self, 'pins_clip', None)
            if clip is not None and not clip.contains(
                    QtCore.QRectF(controls.geometry())):
                # The band they sit in is scrolled out of sight
                controls.hide()
                continue
            self.bring_into_sight(controls)

    # The bars of buttons that float over whatever is chosen
    FLOATING_BARS = ('text_toolbar', 'table_toolbar', 'draw_item_toolbar',
                     'group_toolbar', 'image_toolbar')

    def bring_into_sight(self, widget):
        """Show something that floats over the board: over the rest of
        what floats there, and under the bars of buttons.

        The label of a pinned note that is folded away, and the buttons
        a pinned note shows under the mouse, used to be put on top each
        time the pinned notes were laid out, which is every time the
        board moves. The bar over a note being written in then lay under
        the labels of the notes folded away above it, with its first
        buttons out of reach. A bar is what is in use at that moment, so
        it stays over all of them.

        On top only as it comes into sight, and the bars back over it
        only then: done on every frame, moving the board with a note
        pinned took a tenth longer.
        """

        if not widget.isHidden():
            return
        widget.show()
        widget.raise_()
        for name in self.FLOATING_BARS:
            bar = getattr(self, name, None)
            if bar is not None and not bar.isHidden():
                bar.raise_()

    # How far the buttons of a pinned note keep in from the edges of what
    # they sit in
    PIN_CONTROLS_INSET = 3

    def place_pinned_controls(self, note, controls):
        """Put a pinned note's buttons at the right of its title band;
        or, on a note with no band, in its top right corner. As big as
        fits there, so that a narrow band or a note of one line still
        holds them."""

        on_screen = note.deviceTransform(self.viewportTransform())
        local, color, titled = note.pin_controls_place()
        area = on_screen.mapRect(local)
        inset = self.PIN_CONTROLS_INSET
        # Two buttons side by side, and the frame round them
        fits = min(area.height() - 2 * inset - 2,
                   (area.width() - 2 * inset - 3) / 2)
        controls.refresh(color, max(controls.MIN_BUTTON_SIZE,
                                    min(controls.BUTTON_SIZE, int(fits))))
        top = (area.center().y() - controls.height() / 2 if titled
               else area.top() + inset)
        controls.move(round(area.right() - controls.width() - inset),
                      round(top))

    def pinned_element_rect(self, note):
        """Where a pinned note is shown now, in the window's pixels: the
        note, or its label while it is folded away."""

        if note.is_minimized:
            label = self.pinned_note_widgets.get(note, (None, None))[1]
            if label is not None:
                return QtCore.QRectF(label.geometry())
        return note.screen_rect(self)

    def pin_drop(self, note):
        """What letting go of a pinned note where it is now would do.

        Returns ``(plan, hint)``, or None where it would only go back
        to its place. The plan is one of
            ('board',)          its middle is out over the board, away
                                from the tab: it is unpinned, and left
                                there -- with no hint, as it is seen
                                where it goes. Its middle, not all of it:
                                a big note would have to be taken a long
                                way to be clear of the tab
            ('swap', other)     its middle is over another note: the two
                                swap places
            ('place', notes, anchors)
                                it is at the tab: it stands a gap to the
                                right of whichever note's right side it
                                is nearest, or at the left if that is
                                nearer, and before the notes lower down
                                than it -- see pin_layout
        and the hint is where to show it, in the window's pixels: the
        note it would swap with, or where it would end up.
        """

        if self.scene.pins_tab.get('minimized'):
            return None
        slots = getattr(self, 'pin_slots', [])
        tab = self.pins_tab_rect()
        if tab.isEmpty() or not any(other is note for other, _ in slots):
            return None
        dragged = self.pinned_element_rect(note)
        middle = dragged.center()
        for other, slot in slots:
            if other is not note and slot.contains(middle):
                return ('swap', other), slot.adjusted(-3, -3, 3, 3)
        gap = self.PINS_GAP
        # A little way out of the tab still counts: room to put a note
        # under the lowest, or beside the one furthest right
        near = tab.adjusted(-5 * gap, -5 * gap, 5 * gap, 5 * gap)
        if not near.contains(middle):
            return ('board',), None

        origin = self.pin_origin
        rects = {other: slot.translated(-origin.x(), -origin.y())
                 for other, slot in slots}
        left = dragged.left() - origin.x()
        top = dragged.top() - origin.y()
        # What stood beside it now stands beside what it stood beside
        anchors = dict(self.pin_anchors)
        for other, anchor in list(anchors.items()):
            if anchor is note:
                anchors[other] = anchors.get(note)
        others = [other for other, _ in slots if other is not note]
        beside, distance = None, abs(left)
        for other in others:
            away = abs(left - (rects[other].right() + gap))
            if away < distance:
                beside, distance = other, away
        anchors[note] = beside
        ordered = sorted(others, key=lambda other: (rects[other].top(),
                                                    rects[other].left()))
        place = sum(1 for other in ordered
                    if (rects[other].top(), rects[other].left())
                    < (top, left))
        ordered.insert(place, note)
        landed = self.pin_layout(ordered, anchors, self.pin_sizes)
        if all(abs(landed[other].left() - rects[other].left()) < 0.5
               and abs(landed[other].top() - rects[other].top()) < 0.5
               for other in landed):
            # Everything where it is already
            return None
        return ('place', ordered, anchors), landed[note].translated(origin)

    def show_pin_drop(self, note):
        """Show where a pinned note in hand would go, let go of now."""

        tab = getattr(self, 'pins_tab', None)
        if tab is None or sip.isdeleted(tab) or tab.scene() is None:
            return
        drop = self.pin_drop(note)
        self.pin_drop_plan = (note, drop[0]) if drop is not None else None
        if drop is None or drop[1] is None:
            tab.set_drop_hint(None)
            return
        plan, hint = drop
        tab.set_drop_hint(
            plan[0], hint.translated(-self.pins_tab_rect().topLeft()))

    def drop_pinned_note(self, note):
        """A pinned note let go of: put it where the tab showed it going.

        Onto another note, the two swap places; at the tab, it stands
        against the notes there, a gap away -- see pin_drop. Rearranging
        the window, not the board: not a step to undo. Out over the
        board, away from the tab, it is unpinned and left where it was
        let go of, at the size it was seen: that is a step to undo, as
        unpinning is.
        """

        planned = getattr(self, 'pin_drop_plan', None)
        if planned is not None and planned[0] is note:
            plan = planned[1]
        else:
            drop = self.pin_drop(note)
            plan = drop[0] if drop is not None else None
        self.pin_drop_plan = None
        if plan is not None and plan[0] == 'board':
            # Its top left where it is seen: the note, or its label
            at = self.pinned_element_rect(note).topLeft()
            self.undo_stack.push(commands.PinNotes(
                self, [note], False, places={note: at}))
            self.update_text_toolbar()
            self.update_pinned_toolbars()
            return
        if plan is not None and plan[0] == 'swap':
            other = plan[1]
            # Each takes the other's number and what it stood beside;
            # whatever stood beside either now stands beside the one in
            # its place
            for key in ('order', 'after'):
                note.pin[key], other.pin[key] = (other.pin.get(key),
                                                 note.pin.get(key))
        elif plan is not None:
            _, ordered, anchors = plan
            self.set_pinned_arrangement(ordered, anchors)
        self.place_pinned_notes()

    def pinned_note_let_go(self):
        """A pinned note in hand has been let go of.

        The tab stayed where it was while the note was held; it is kept
        there from now on, rather than put back against its corner at
        whatever size it has now.
        """

        self.remember_pins_tab(self.pins_tab_rect())
        self.place_pinned_notes()

    def set_pinned_note_minimized(self, note, minimized):
        """Fold a pinned note away to its label, or open it out again."""

        note.set_minimized(minimized)
        self.place_pinned_notes()
        self.update_pinned_toolbars()

    def set_pins_tab_folded(self, folded):
        """Fold the tab of pinned notes away to its header, or open it."""

        if folded:
            for note in self.scene.pinned_notes():
                if getattr(note, 'edit_mode', False):
                    note.exit_edit_mode()
                note.setSelected(False)
        self.scene.pins_tab['minimized'] = bool(folded)
        self.place_pinned_notes()
        self.update_pinned_toolbars()

    def on_action_fold_pinned_notes(self):
        """Fold the tab of pinned notes away, or open it again."""

        if not self.scene.pinned_notes():
            return
        self.set_pins_tab_folded(not self.scene.pins_tab.get('minimized'))

    def escape(self):
        """Back to the mouse, with nothing selected.

        One key to get out of whatever is going on: put the drawing tool
        away, drop any half-finished mode, and clear the selection.
        """

        self.cancel_active_modes()
        if self.draw_tool is not None:
            self.set_draw_tool(None)
        self.scene.deselect_all_items()

    def keyPressEvent(self, event):
        self.end_quick_zoom()
        if self.keyPressEventMainControls(event):
            return
        if self.active_mode == self.SAMPLE_COLOR_MODE:
            self.cancel_sample_color_mode()
            event.accept()
            return
        if (event.key() == Qt.Key.Key_Escape
                and self.scene.edit_item is None
                and self.scene.crop_item is None):
            # Text being edited and images being cropped answer Escape
            # themselves, by throwing the change away, so leave those to
            # the item and only take over when nothing is mid-edit
            self.escape()
            event.accept()
            return
        if (event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right)
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and self.scene.edit_item is None
                and self.scene.crop_item is None
                and self.scene.focusItem() is None):
            # The arrows turn the pages of a PDF that is selected, and
            # are left to the board otherwise
            step = -1 if event.key() == Qt.Key.Key_Left else 1
            if self.turn_page(step):
                event.accept()
                return
        super().keyPressEvent(event)
