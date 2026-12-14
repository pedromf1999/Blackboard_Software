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

"""Classes that draw and handle selection stuff for items."""

import logging
import math

from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QGraphicsItem

from beeref.assets import BeeAssets
from beeref import commands
from beeref.config import CommandlineArgs
from beeref.constants import COLORS, CORNER_RADIUS
from beeref import utils


commandline_args = CommandlineArgs()
logger = logging.getLogger(__name__)
SELECT_COLOR = QtGui.QColor(*COLORS['Scene:Selection'])


def keep_stamps_upright(item):
    """Set the stamps on an item, and on what it holds, upright again.

    Qt says nothing to an item when what holds it is turned, flipped or
    sized, so what holds the stamps has to see to them. A board that
    has never had a stamp does not look.
    """

    scene = item.scene()
    if scene is not None and not getattr(scene, 'uses_stamps', True):
        return
    for child in item.childItems():
        if hasattr(child, 'stand_upright'):
            child.stand_upright()
        else:
            keep_stamps_upright(child)


def tell_turned(item):
    """Tell an item, and what it holds, that it may be seen another way
    round on the board.

    Qt tells an item when it is turned or flipped itself, but not when
    what holds it is: a picture in a group that is flipped is seen
    mirrored without being told. An item that cares answers to
    turned_on_board.
    """

    turned = getattr(item, 'turned_on_board', None)
    if turned is not None:
        turned()
    for child in item.childItems():
        tell_turned(child)


def with_anchor(func):
    """Decorator that adds an anchor parameter to transform operations.

    The anchor is given in item coordinates.
    """

    def wrapper(self, *args, **kwargs):
        # We calculate where the anchor is before and after the transformation
        # and then move the item accordingly to keep the anchor fixed

        anchor = kwargs.pop('anchor', None)
        if not anchor:
            if args and isinstance(args[-1], QtCore.QPointF):
                anchor = args[-1]
                args = args[:-1]

        anchor = anchor or QtCore.QPointF(0, 0)
        # Measured where the item's position is kept: on what holds it.
        # Measured on the board, a stamp on a picture scaled three times
        # slid three times too far, and grew from somewhere else.
        prev = self.mapToParent(anchor)
        func(self, *args, **kwargs)
        diff = self.mapToParent(anchor) - prev
        self.setPos(self.pos() - diff)

    return wrapper


class BaseItemMixin:

    @with_anchor
    def setScale(self, value):
        if value <= 0:
            return

        logger.trace(f'Setting scale for {self} to {value}')
        self.prepareGeometryChange()
        super().setScale(value)

    def setZValue(self, value):
        logger.trace(f'Setting z-value for {self} to {value}')
        super().setZValue(value)
        if self.scene():
            self.scene().max_z = max(self.scene().max_z, value)
            self.scene().min_z = min(self.scene().min_z, value)

    def bring_to_front(self):
        self.setZValue(self.scene().max_z + self.scene().Z_STEP)

    @with_anchor
    def setRotation(self, value):
        logger.trace(f'Setting rotation for {self} to {value}')
        super().setRotation(value % 360)

    def flip(self):
        """Returns the flip value (1 or -1)"""
        # The transformation matrix carries the flip and the stretch,
        # so the flip is the direction of the x scale
        return -1.0 if self.transform().m11() < 0 else 1.0

    @property
    def stretch(self):
        """How far the item is stretched, as (horizontal, vertical).

        Scaling keeps an item's proportions; stretching is what the
        edge handles do, and is kept separately so the two don't
        interfere with each other.
        """

        transform = self.transform()
        return (abs(transform.m11()), abs(transform.m22()))

    @with_anchor
    def set_stretch(self, x, y):
        """Stretch the item, keeping whichever way it is flipped."""

        logger.trace(f'Setting stretch for {self} to {x}, {y}')
        self.prepareGeometryChange()
        self.setTransform(QtGui.QTransform.fromScale(self.flip() * x, y))

    @with_anchor
    def do_flip(self, vertical=False):
        """Flips the item."""
        x, y = self.stretch
        self.setTransform(QtGui.QTransform.fromScale(-self.flip() * x, y))
        if vertical:
            self.setRotation(self.rotation() + 180)

    def reflows_text(self):
        """Whether dragging an edge rewraps rather than stretches.

        Text items override this: squashing letters out of shape is not
        what dragging the side of a text box means anywhere else. One
        that does says how wide it is with wrap_width, and is made a
        width with set_wrap_width.
        """

        return False

    def parent_scale(self):
        """The scale applied by the groups this item sits in."""

        scale = 1
        parent = self.parentItem()
        while parent is not None:
            scale *= parent.scale()
            parent = parent.parentItem()
        return scale

    def parent_rotation(self):
        """The rotation applied by the groups this item sits in."""

        rotation = 0
        parent = self.parentItem()
        while parent is not None:
            rotation += parent.rotation()
            parent = parent.parentItem()
        return rotation

    def parent_flip(self):
        """The flip applied by the groups this item sits in."""

        flip = 1
        parent = self.parentItem()
        while parent is not None:
            flip *= parent.flip()
            parent = parent.parentItem()
        return flip

    def get_appearance(self):
        """How the item appears in the scene, whatever it sits in."""

        return (self.scale() * self.parent_scale(),
                self.rotation() + self.parent_rotation(),
                self.flip() * self.parent_flip())

    def set_appearance(self, appearance):
        """Adjust the item so that it appears as it did before.

        Used when an item changes group: the groups it is in scale and
        rotate it, so its own values have to take up the difference.
        """

        scale, rotation, flip = appearance
        self.setScale(scale / self.parent_scale())
        self.setRotation(rotation - self.parent_rotation())
        if flip != self.flip() * self.parent_flip():
            self.do_flip()

    def bounding_rect_unselected(self):
        return super().boundingRect()

    def attach_rect(self):
        """The box as it is drawn, in scene coordinates.

        Not ``sceneBoundingRect``: that grows by the room the selection
        handles need, so a line joined to a note stopped twenty pixels
        short of it as soon as the note was selected.
        """

        return self.mapToScene(
            self.bounding_rect_unselected()).boundingRect()

    @property
    def width(self):
        return self.bounding_rect_unselected().width()

    @property
    def height(self):
        return self.bounding_rect_unselected().height()

    @property
    def center(self):
        return self.bounding_rect_unselected().center()

    @property
    def center_scene_coords(self):
        """The item's center in scene coordinates."""
        return self.mapToScene(self.center)

    def set_cursor(self, cursor):
        # Can't use setCursor on the item itself because of bug
        # https://bugreports.qt.io/browse/QTBUG-4190
        if self.scene():
            self.scene().cursor_changed.emit(cursor)

    def unset_cursor(self):
        # Can't use unsetCursor on the item itself because of bug
        # https://bugreports.qt.io/browse/QTBUG-4190
        if self.scene():
            self.scene().cursor_cleared.emit()

    def sample_color_at(self, pos):
        return None


class SelectableMixin(BaseItemMixin):
    """Common code for selectable items: Selection outline, handles etc."""

    SELECT_LINE_WIDTH = 4  # line width for the selection box
    SELECT_HANDLE_SIZE = 15  # size of selection handles for scaling
    SELECT_RESIZE_SIZE = 20  # size of hover area for scaling
    SELECT_ROTATE_SIZE = 10  # size of hover area for rotating
    SELECT_FREE_CENTER = 20  # size of handle-free area in the center

    SCALE_MODE = 1
    ROTATE_MODE = 2
    STRETCH_MODE = 3
    WRAP_MODE = 4

    def init_selectable(self):
        self.setAcceptHoverEvents(True)
        flags = QtWidgets.QGraphicsItem.GraphicsItemFlag
        self.setFlags(
            flags.ItemIsMovable
            | flags.ItemIsSelectable
            # Without this Qt never says an item has moved, and a line
            # fastened to it would be left behind
            | flags.ItemSendsGeometryChanges)
        # Kept drawn as it is seen, and put straight back on the screen
        # while the board is moved under it. The window can never just
        # shift what it shows and draw the strip coming into view: the
        # bars and handles floating over the board stop Qt doing that,
        # so every step of a pan drew the whole board again. Drawn
        # afresh when the item changes, and when it is zoomed.
        self.setCacheMode(
            QtWidgets.QGraphicsItem.CacheMode.DeviceCoordinateCache)

        self.viewport_scale = 1
        self.active_mode = None
        self.is_editable = False

    def prepareGeometryChange(self):
        """Tell Qt the item is about to change size, and draw it afresh.

        Every item is kept drawn as it is seen; see init_selectable. Of an
        item larger than the window Qt keeps only the part in sight, and
        when such an item changes size towards the top or the left --
        chosen, so that its outline and handles go round it, or given a
        title band -- it put the part it had kept back in the wrong
        place: a note jumped up and across, cut off where the window had
        been. What was kept is thrown away instead, and the item drawn
        again as it is.
        """

        super().prepareGeometryChange()
        # Whatever was kept of how big the item is goes; see
        # BeePixmapItem.boundingRect
        self._bounds = None
        self.board_extent_changed()
        mode = self.cacheMode()
        if mode != QtWidgets.QGraphicsItem.CacheMode.NoCache:
            self.setCacheMode(QtWidgets.QGraphicsItem.CacheMode.NoCache)
            self.setCacheMode(mode)

    def fixed_length_for_viewport(self, value):
        """The interactable areas need to stay the same size on the
        screen so we need to adjust the values according to the scale
        factor sof the view and the item."""

        flags = QtWidgets.QGraphicsItem.GraphicsItemFlag
        if self.flags() & flags.ItemIgnoresTransformations:
            # Drawn at its own size whatever the zoom, like the window
            # around it: only its own scale to make up for
            return value / self.scale()

        if self.scene() and self.scene().views():
            scale = self.scene().views()[0].get_scale()
            self._view_scale = scale

        # It can happen that the item is already removed from
        # the scene, or the scene from its window, but its
        # boundingRect is still needed. Keep the last known scaling
        # factor for that case
        #
        # With the scale of what it sits in, too. On its own its scale
        # undoes that of a picture it was drawn on, so this came out wrong
        # by the square of the picture's: a real board's pictures are
        # scaled thousands of times, and the corners of a sketch's outline
        # came to tens of thousands of pixels, rounding it into an ellipse.
        return (value / getattr(self, '_view_scale', 1)
                / self.scale() / self.parent_scale())

    @property
    def select_resize_size(self):
        return self.fixed_length_for_viewport(self.SELECT_RESIZE_SIZE)

    @property
    def select_rotate_size(self):
        return self.fixed_length_for_viewport(self.SELECT_ROTATE_SIZE)

    def select_handle_free_center(self):
        """This area should always trigger regular move operations,
         even if it is covered by selection scale/flip/... handles.
         This ensures that small items can always still be moved/edited.
        """
        size = self.fixed_length_for_viewport(self.SELECT_FREE_CENTER)
        return QtCore.QRectF(
            self.center.x() - size/2,
            self.center.y() - size/2,
            size,
            size)

    def draw_debug_shape(self, painter, shape, r, g, b):
        color = QtGui.QColor(r, g, b, 50)
        if isinstance(shape, QtCore.QRectF):
            painter.fillRect(shape, color)
        else:
            painter.fillPath(shape, color)

    def paint_debug(self, painter, option, widget):
        if commandline_args.debug_shapes:
            self.draw_debug_shape(painter, self.shape(), 255, 0, 0)
        if commandline_args.debug_boundingrects:
            self.draw_debug_shape(painter, self.boundingRect(), 0, 255, 0)
        if (commandline_args.debug_handles and self.has_selection_handles()):
            for corner in self.corners:
                self.draw_debug_shape(
                    painter, self.get_scale_bounds(corner), 0, 0, 255)
                self.draw_debug_shape(
                    painter, self.get_rotate_bounds(corner), 0, 255, 255)
            for edge in self.get_edge_bounds():
                self.draw_debug_shape(painter, edge['rect'], 255, 255, 0)
            self.draw_debug_shape(
                painter, self.select_handle_free_center(), 255, 0, 255)

    def selection_corner_radius(self):
        """How much to round the corners of the selection outline.

        Items that draw no box of their own get a radius that stays the
        same size on screen at any zoom. Items that do draw a box --
        text items, groups -- override this to return their own radius,
        so the outline sits on the shape rather than cutting across it.
        """

        return self.fixed_length_for_viewport(CORNER_RADIUS)

    def paint_selectable(self, painter, option, widget):
        self.paint_debug(painter, option, widget)

        if not self.has_selection_outline():
            return

        pen = QtGui.QPen(SELECT_COLOR)
        pen.setWidth(self.SELECT_LINE_WIDTH)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(QtGui.QBrush())

        # Draw the main selection rectangle, rounded to match whatever
        # the item itself draws.
        radius = self.selection_corner_radius()
        painter.drawRoundedRect(
            self.bounding_rect_unselected(), radius, radius)

        # If it's a single selection, draw the handles:
        if self.has_selection_handles() and self.offers_corner_handles():
            pen.setWidth(self.SELECT_HANDLE_SIZE)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            for corner in self.corners:
                painter.drawPoint(corner)

    def offers_corner_handles(self):
        """Whether the corners size and turn the item, as well as the edges.

        All but a note pinned to the window, which keeps the size and
        the angle it was pinned at and is only made wider or narrower.
        """

        return True

    def corner_handles(self):
        """The corners that answer the mouse: all of them, or none."""

        return self.corners if self.offers_corner_handles() else ()

    @property
    def corners(self):
        """The corners of the item. Used for scale and rotate handles."""
        return (self.bounding_rect_unselected().topLeft(),
                self.bounding_rect_unselected().topRight(),
                self.bounding_rect_unselected().bottomRight(),
                self.bounding_rect_unselected().bottomLeft())

    @property
    def corners_scene_coords(self):
        """The corners of the item mapped to scene coordinates."""

        return [self.mapToScene(corner) for corner in self.corners]

    def get_scale_bounds(self, corner, margin=0):
        """The interactable shape of the scale handles. The scale handles sit
        centered around the visible handle."""
        path = QtGui.QPainterPath()
        path.addRect(QtCore.QRectF(
            corner.x() - self.select_resize_size/2 - margin,
            corner.y() - self.select_resize_size/2 - margin,
            self.select_resize_size + 2 * margin,
            self.select_resize_size + 2 * margin))
        return path

    def get_rotate_bounds(self, corner):
        """The interactable shape of the rotation area. It sits around the
        scale area like an L shape, e.g. for the bottom right corner:
          │
         ┌┴┬─┐
        ─┤S│R│
         ├─┘ │
         │R R│
         └───┘
        """

        path = QtGui.QPainterPath()

        # The whole square containing the rotate area:
        d = self.get_corner_direction(corner)
        p1 = corner - d * self.select_resize_size / 2
        p2 = p1 + d * (self.select_resize_size + self.select_rotate_size)
        path.addRect(utils.get_rect_from_points(p1, p2))

        # Substract the scale area:
        # We need to make the substracted shape slightly bigger due to:
        # https://bugreports.qt.io/browse/QTBUG-57567
        return path - self.get_scale_bounds(corner, margin=0.001)

    def get_edge_bounds(self):
        """The interactable shape of the edge resize handles.

        These stretch around the edge of the item filling the areas
        between the scale handles, e.g. for the bottom right corner:

          │F│
        ──┼─┼─┐
        FF│S│R│
        ──┼─┘ │
          │R R│
          └───┘
        """

        outer_margin = self.select_resize_size / 2
        inner_margin = self.select_resize_size / 2
        origin = self.bounding_rect_unselected().topLeft()

        # The sides keep a usable height on a short item. Taking the
        # margins out of the height left a sliver of a few units to grab
        # a one-line note by, and nothing at all on anything shorter
        # than the two margins together. The corner handles are checked
        # before these, so they still win where the two overlap.
        side_height = max(self.height - 2 * inner_margin,
                          min(self.height, self.select_resize_size))
        side_y = origin.y() + (self.height - side_height) / 2

        edges = [
            # top:
            {
                'rect': QtCore.QRectF(
                    origin.x() + inner_margin,
                    origin.y() - outer_margin,
                    self.width - 2 * inner_margin,
                    outer_margin + inner_margin),
                'vertical': True,
            },
            # bottom:
            {
                'rect': QtCore.QRectF(
                    origin.x() + inner_margin,
                    origin.y() + self.height - inner_margin,
                    self.width - 2 * inner_margin,
                    outer_margin + inner_margin),
                'vertical': True,
            },
            # left:
            {
                'rect': QtCore.QRectF(
                    origin.x() - outer_margin,
                    side_y,
                    outer_margin + inner_margin,
                    side_height),
                'vertical': False,
            },
            # right:
            {
                'rect': QtCore.QRectF(
                    origin.x() + self.width - inner_margin,
                    side_y,
                    outer_margin + inner_margin,
                    side_height),
                'vertical': False,
            }
        ]

        if self.reflows_text():
            # A text box is as tall as its text, so there is nothing for
            # the top and bottom to do. Offering handles that cannot
            # change anything is worse than not offering them.
            return [edge for edge in edges if not edge['vertical']]
        return edges

    def boundingRect(self):
        if not self.has_selection_outline():
            return self.bounding_rect_unselected()

        # Add extra space for the interactive areas
        margin = self.select_resize_size / 2 + self.select_rotate_size
        return self.bounding_rect_unselected().marginsAdded(
            QtCore.QMarginsF(margin, margin, margin, margin))

    def shape(self):
        path = QtGui.QPainterPath()
        if self.has_selection_handles():
            margin = self.select_resize_size / 2
            rect = self.bounding_rect_unselected().marginsAdded(
                QtCore.QMarginsF(margin, margin, margin, margin))
            path.addRect(rect)
            for corner in self.corner_handles():
                path.addPath(self.get_rotate_bounds(corner))
        else:
            rect = self.bounding_rect_unselected()
            path.addRect(rect)
        return path

    def hoverMoveEvent(self, event):
        if not self.has_selection_handles():
            return

        if event.pos() in self.select_handle_free_center():
            # This area should always trigger regular move operations,
            # even if it is covered by selection scale/flip/... handles.
            # This ensures that small items can always still be moved/edited.
            self.unset_cursor()
            return

        for corner in self.corner_handles():
            # See if we need to change the cursor for interactable areas
            if self.get_scale_bounds(corner).contains(event.pos()):
                self.scene().cursor_changed.emit(
                    self.get_corner_scale_cursor(corner))
                self.set_cursor(self.get_corner_scale_cursor(corner))
                return
            elif self.get_rotate_bounds(corner).contains(event.pos()):
                self.set_cursor(BeeAssets().cursor_rotate)
                return
        for edge in self.get_edge_bounds():
            if edge['rect'].contains(event.pos()):
                self.set_cursor(self.get_edge_stretch_cursor(edge))
                return

        self.unset_cursor()

    def hoverLeaveEvent(self, event):
        self.unset_cursor()

    def mousePressEvent(self, event):
        self.event_start = event.scenePos()
        self.scene().views()[0].reset_previous_transform(toggle_item=self)

        selectable = bool(
            self.flags()
            & QtWidgets.QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        if selectable and event.button() == Qt.MouseButton.LeftButton:
            # Items inside a group aren't selectable, and must be left
            # alone here so that the click reaches the group itself
            modifiers = event.modifiers()
            if modifiers & Qt.KeyboardModifier.ShiftModifier:
                # Add to the selection
                self.setSelected(True)
                event.accept()
                return
            if modifiers & Qt.KeyboardModifier.ControlModifier:
                # Take out of the selection
                self.setSelected(False)
                event.accept()
                return

        if not self.isSelected():
            # User has just selected this item with this click; don't
            # activate any transformations yet
            super().mousePressEvent(event)
            return

        if event.pos() in self.select_handle_free_center():
            # This area should always trigger regular move operations,
            # even if it is covered by selection scale/flip/... handles.
            # This ensures that small items can always still be moved/edited.
            super().mousePressEvent(event)
            return

        if (event.button() == Qt.MouseButton.LeftButton
                and self.has_selection_handles()):
            for corner in self.corner_handles():
                # Check if we are in one of the corner's scale areas
                if self.get_scale_bounds(corner).contains(event.pos()):
                    # Start scale action for this corner
                    self.active_mode = self.SCALE_MODE
                    self.event_direction = self.get_direction_from_center(
                        event.scenePos())
                    self.event_anchor = self.mapToScene(
                        self.get_scale_anchor(corner))
                    # The corner dragged, so that it can be put on the
                    # grid; see grid_scale_factor
                    self.scale_corner = self.mapToScene(corner)
                    for item in self.selection_action_items():
                        item.scale_orig_factor = item.scale()
                    event.accept()
                    return
                # Check if we are in one of the corner's rotate areas
                if self.get_rotate_bounds(corner).contains(event.pos()):
                    # Start rotate action
                    self.active_mode = self.ROTATE_MODE
                    self.event_anchor = self.center_scene_coords
                    self.rotate_start_angle = self.get_rotate_angle(
                        event.scenePos())
                    for item in self.selection_action_items():
                        item.rotate_orig_degrees = item.rotation()
                    event.accept()
                    return
            # Check if we are on one of the edges, which stretch the
            # item in one direction only
            for edge in self.get_edge_bounds():
                if edge['rect'].contains(event.pos()):
                    if self.reflows_text():
                        self.start_wrap(edge)
                    else:
                        self.start_stretch(edge)
                    event.accept()
                    return

        super().mousePressEvent(event)

    def start_wrap(self, edge):
        """Begin rewrapping the text by dragging a side.

        The opposite side stays put, so the distance from it to the
        cursor is the width the text should wrap at.
        """

        self.active_mode = self.WRAP_MODE
        rect = self.bounding_rect_unselected()
        near_right = edge['rect'].center().x() > self.center.x()
        fixed = rect.left() if near_right else rect.right()
        anchor = QtCore.QPointF(fixed, self.center.y())
        axis = QtCore.QPointF(1 if near_right else -1, 0)

        self.event_anchor = self.mapToScene(anchor)
        origin = self.mapToScene(QtCore.QPointF(0, 0))
        direction = self.mapToScene(axis) - origin
        length = math.sqrt(QtCore.QPointF.dotProduct(direction, direction))
        self.wrap_axis = direction / length
        # How far on the canvas one unit of the item's own width goes:
        # its scale, and any group's around it -- or, for a note pinned
        # to the window, its scale less the zoom it ignores
        self.wrap_unit = length
        self.wrap_orig = {item: item.wrap_width()
                          for item in self.selection_action_items()
                          if item.reflows_text()}

    def grid_step(self):
        """The grid's spacing while what is sized is to land on it, or
        None. Never for a note pinned to the window, which is not on the
        board the grid is drawn on."""

        scene = self.scene()
        if (scene is None or not hasattr(scene, 'grid_step')
                or getattr(self, 'is_pinned', False)):
            return None
        return scene.grid_step()

    def grid_point(self, point):
        """A point on the board, put on the grid while snapping to it."""

        step = self.grid_step()
        if not step:
            return point
        on_grid = self.scene().on_grid
        return QtCore.QPointF(on_grid(point.x(), step),
                              on_grid(point.y(), step))

    def get_wrap_width(self, event):
        """The width the text should wrap at, for the current drag.

        The side dragged is where the mouse is, so that is what goes on
        the grid while snapping to it.
        """

        moved = self.grid_point(event.scenePos()) - self.event_anchor
        distance = QtCore.QPointF.dotProduct(self.wrap_axis, moved)
        # The drag is measured on the canvas; the width is in the item's
        # own coordinates
        return distance / self.wrap_unit

    def start_stretch(self, edge):
        """Begin stretching the item by one of its edges.

        The opposite edge stays put, so the item grows away from it.
        """

        self.active_mode = self.STRETCH_MODE
        self.stretch_vertical = edge['vertical']
        rect = self.bounding_rect_unselected()
        if self.stretch_vertical:
            # Dragging the top or bottom edge
            near_bottom = edge['rect'].center().y() > self.center.y()
            fixed = rect.top() if near_bottom else rect.bottom()
            anchor = QtCore.QPointF(self.center.x(), fixed)
            axis = QtCore.QPointF(0, 1 if near_bottom else -1)
        else:
            near_right = edge['rect'].center().x() > self.center.x()
            fixed = rect.left() if near_right else rect.right()
            anchor = QtCore.QPointF(fixed, self.center.y())
            axis = QtCore.QPointF(1 if near_right else -1, 0)

        self.event_anchor = self.mapToScene(anchor)
        # The direction the item grows in, as seen on the canvas
        origin = self.mapToScene(QtCore.QPointF(0, 0))
        direction = self.mapToScene(axis) - origin
        length = math.sqrt(QtCore.QPointF.dotProduct(direction, direction))
        self.stretch_axis = direction / length
        for item in self.selection_action_items():
            item.stretch_orig = item.stretch

    def get_stretch_factor(self, event):
        """How much the item has been stretched by the current drag.

        The edge dragged is where the mouse is, so that is what goes on
        the grid while snapping to it.
        """

        moved = self.grid_point(event.scenePos()) - self.event_anchor
        distance = QtCore.QPointF.dotProduct(self.stretch_axis, moved)
        size = self.height if self.stretch_vertical else self.width
        # The size the item would have without any stretch
        unstretched = size * self.scale() * self.parent_scale()
        if unstretched == 0:
            return 1
        index = 1 if self.stretch_vertical else 0
        factor = distance / unstretched / self.stretch_orig[index]
        # Items can't be turned inside out by dragging past the anchor
        return max(factor, 0.05)

    def apply_stretch(self, factor):
        for item in self.selection_action_items():
            x, y = item.stretch_orig
            anchor = item.mapFromScene(self.event_anchor)
            if self.stretch_vertical:
                item.set_stretch(x, y * factor, anchor)
            else:
                item.set_stretch(x * factor, y, anchor)

    def get_scale_factor(self, event):
        """Get the scale factor for the current mouse movement."""

        # setScale is relative to the item's parent, while the mouse is
        # measured on the canvas. For an item sitting loose in the scene
        # those are the same thing, but inside a group they differ by the
        # group's scale -- so without this the item raced away from the
        # cursor, or crawled behind it, by exactly that factor.
        # get_stretch_factor allows for the same thing.
        imgsize = (math.sqrt(self.width**2 + self.height**2)
                   * self.parent_scale())
        p = event.scenePos() - self.event_start
        direction = self.event_direction
        delta = QtCore.QPointF.dotProduct(direction, p) / imgsize
        return self.grid_scale_factor(
            (self.scale_orig_factor + delta) / self.scale_orig_factor)

    def grid_scale_factor(self, factor):
        """The scale nearest to this that puts the corner being dragged
        on a line of the grid, across or down, while snapping to it.

        Sizing from a corner keeps the shape, so the corner can only be
        brought onto one line of the grid, not onto both at once: the
        one it is nearest to.
        """

        step = self.grid_step()
        corner = getattr(self, 'scale_corner', None)
        if not step or corner is None:
            return factor
        on_grid = self.scene().on_grid
        anchor = self.event_anchor
        nearest = None
        for reach, start in ((corner.x() - anchor.x(), anchor.x()),
                             (corner.y() - anchor.y(), anchor.y())):
            if abs(reach) < 1e-9:
                continue
            snapped = (on_grid(start + reach * factor, step) - start) / reach
            if snapped > 0.01 and (nearest is None or abs(snapped - factor)
                                   < abs(nearest - factor)):
                nearest = snapped
        return factor if nearest is None else nearest

    def get_scale_anchor(self, corner):
        """Get the anchor around which the scale for this corner operates."""
        origin = self.bounding_rect_unselected().topLeft()
        return QtCore.QPointF(self.width - corner.x() + 2*origin.x(),
                              self.height - corner.y() + 2*origin.y())

    def get_corner_direction(self, corner):
        """Get the direction facing away from the center, e.g. the direction
        in which the scale for this corner increases."""
        return QtCore.QPointF(1 if corner.x() > self.center.x() else -1,
                              1 if corner.y() > self.center.y() else -1)

    def get_direction_from_center(self, pos):
        """The direction of a point in relation to the item's center."""
        diff = pos - self.center_scene_coords
        length = math.sqrt(QtCore.QPointF.dotProduct(diff, diff))
        return diff / length

    def get_rotate_angle(self, pos):
        """Get the angle of the given position towards the event anchor."""

        diff = pos - self.event_anchor
        return -math.degrees(math.atan2(diff.x(), diff.y()))

    def get_rotate_delta(self, pos, snap=False):
        """Get the rotate delta for the current mouse movement.

        If ``snap`` is True, snap to 15 degree units."""

        delta = self.get_rotate_angle(pos) - self.rotate_start_angle
        if snap:
            target = utils.round_to(self.rotate_orig_degrees + delta, 15)
            delta = target - self.rotate_orig_degrees

        return delta

    def get_corner_scale_cursor(self, corner):
        """Gets the scale cursor for the given corner."""

        is_topleft_or_bottomright = corner in (
            self.bounding_rect_unselected().topLeft(),
            self.bounding_rect_unselected().bottomRight())
        return self.get_diag_cursor(is_topleft_or_bottomright)

    def get_diag_cursor(self, is_topleft_or_bottomright):
        rotation = self.rotation() % 180
        flipped = self.flip() == -1

        if is_topleft_or_bottomright:
            if 22.5 < rotation < 67.5:
                return Qt.CursorShape.SizeVerCursor
            elif 67.5 < rotation < 112.5:
                return (Qt.CursorShape.SizeFDiagCursor if flipped
                        else Qt.CursorShape.SizeBDiagCursor)
            elif 112.5 < rotation < 157.5:
                return Qt.CursorShape.SizeHorCursor
            else:
                return (Qt.CursorShape.SizeBDiagCursor if flipped
                        else Qt.CursorShape.SizeFDiagCursor)
        else:
            if 22.5 < rotation < 67.5:
                return Qt.CursorShape.SizeHorCursor
            elif 67.5 < rotation < 112.5:
                return (Qt.CursorShape.SizeBDiagCursor if flipped
                        else Qt.CursorShape.SizeFDiagCursor)
            elif 112.5 < rotation < 157.5:
                return Qt.CursorShape.SizeVerCursor
            else:
                return (Qt.CursorShape.SizeFDiagCursor if flipped
                        else Qt.CursorShape.SizeBDiagCursor)

    def get_edge_stretch_cursor(self, edge):
        """The cursor for an edge, following how the item is turned."""

        vertical = edge['vertical']
        if 45 < self.rotation() < 135 or 225 < self.rotation() < 315:
            vertical = not vertical
        if vertical:
            return QtGui.QCursor(Qt.CursorShape.SizeVerCursor)
        return QtGui.QCursor(Qt.CursorShape.SizeHorCursor)

    def mouseMoveEvent(self, event):
        if (getattr(self, 'press_answered', False)
                or getattr(self, 'event_start', None) is None):
            # The press was answered by the item itself -- a web address
            # opened, a box ticked off -- and never got here, so there
            # is no drag to follow. Following one anyway looked for
            # where it began, and the error closed Blackboard.
            event.accept()
            return
        if (event.scenePos() - self.event_start).manhattanLength() > 5:
            self.scene().views()[0].reset_previous_transform()

        if self.active_mode == self.SCALE_MODE:
            factor = self.get_scale_factor(event)
            for item in self.selection_action_items():
                item.setScale(item.scale_orig_factor * factor,
                              item.mapFromScene(self.event_anchor))
            event.accept()
            return
        if self.active_mode == self.WRAP_MODE:
            width = self.get_wrap_width(event)
            for item in self.wrap_orig:
                item.set_wrap_width(width)
            event.accept()
            return
        if self.active_mode == self.ROTATE_MODE:
            snap = (event.modifiers() == Qt.KeyboardModifier.ControlModifier
                    or event.modifiers() == Qt.KeyboardModifier.ShiftModifier)
            delta = self.get_rotate_delta(event.scenePos(), snap)
            for item in self.selection_action_items():
                item.setRotation(
                    item.rotate_orig_degrees + delta * item.flip(),
                    item.mapFromScene(self.event_anchor))
            event.accept()
            return
        if self.active_mode == self.STRETCH_MODE:
            self.apply_stretch(self.get_stretch_factor(event))
            event.accept()
            return

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if getattr(self, 'press_answered', False):
            self.press_answered = False
            event.accept()
            return
        if self.active_mode == self.SCALE_MODE:
            if self.get_scale_factor(event) != 1:
                self.scene().undo_stack.push(
                    commands.ScaleItemsBy(
                        self.selection_action_items(),
                        self.get_scale_factor(event),
                        self.event_anchor,
                        ignore_first_redo=True))
            event.accept()
            self.active_mode = None
            return
        elif self.active_mode == self.ROTATE_MODE:
            self.scene().on_selection_change()
            if self.get_rotate_delta(event.scenePos()) != 0:
                self.scene().undo_stack.push(
                    commands.RotateItemsBy(
                        self.selection_action_items(),
                        self.get_rotate_delta(event.scenePos()),
                        self.event_anchor,
                        ignore_first_redo=True))
            event.accept()
            self.active_mode = None
            return
        elif self.active_mode == self.WRAP_MODE:
            width = self.get_wrap_width(event)
            if any(width != orig for orig in self.wrap_orig.values()):
                self.scene().undo_stack.push(
                    commands.ChangeTextWidth(
                        list(self.wrap_orig), width,
                        list(self.wrap_orig.values()),
                        ignore_first_redo=True))
            event.accept()
            self.active_mode = None
            return
        elif self.active_mode == self.STRETCH_MODE:
            factor = self.get_stretch_factor(event)
            if factor != 1:
                self.scene().undo_stack.push(
                    commands.StretchItemsBy(
                        self.selection_action_items(),
                        factor,
                        self.stretch_vertical,
                        self.event_anchor,
                        ignore_first_redo=True))
            event.accept()
            self.active_mode = None
            return
        self.active_mode = None

        if self.selection_modifier_held(event):
            # Qt clears the rest of the selection on release for any click
            # that did not move, unless its own multi-select modifier
            # (Ctrl) is held. This application selects with Shift and
            # deselects with Ctrl, so Qt saw an ordinary click and threw
            # the rest of the selection away again -- after the press
            # handler had just added to it. Swallow the release the same
            # way the press is swallowed.
            event.accept()
            if (event.scenePos()
                    != event.buttonDownScenePos(Qt.MouseButton.LeftButton)):
                # A drag, though, not a click -- Shift snaps what is
                # dragged. Qt changes no selection at the end of a drag,
                # and it is in its handling of the release that it lets
                # go of where what it dragged started from. Kept, that
                # was the start of the next drag as well: whatever was
                # dragged next, not being in it, was taken to have
                # started at the corner of the board, and leapt there.
                super().mouseReleaseEvent(event)
            return

        super().mouseReleaseEvent(event)

    def selection_modifier_held(self, event):
        """Whether this click is meant to add to or take from the selection."""

        if event.button() != Qt.MouseButton.LeftButton:
            return False
        if not (self.flags()
                & QtWidgets.QGraphicsItem.GraphicsItemFlag.ItemIsSelectable):
            return False
        modifiers = event.modifiers()
        return bool(modifiers & (Qt.KeyboardModifier.ShiftModifier
                                 | Qt.KeyboardModifier.ControlModifier))

    def on_view_scale_change(self):
        self.prepareGeometryChange()

    GEOMETRY_CHANGES = (
        QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged,
        QGraphicsItem.GraphicsItemChange.ItemTransformHasChanged,
        QGraphicsItem.GraphicsItemChange.ItemScaleHasChanged,
        QGraphicsItem.GraphicsItemChange.ItemRotationHasChanged)
    # What can turn, flip, stretch or size the stamps on an item
    TURNING_CHANGES = (
        QGraphicsItem.GraphicsItemChange.ItemTransformHasChanged,
        QGraphicsItem.GraphicsItemChange.ItemScaleHasChanged,
        QGraphicsItem.GraphicsItemChange.ItemRotationHasChanged,
        QGraphicsItem.GraphicsItemChange.ItemParentHasChanged)

    def board_extent_changed(self):
        """Tell the board how far it reaches has to be measured again.

        Not for a pinned note: it moves with the window, all the time,
        and is no part of how far the board reaches.
        """

        scene = self.scene()
        forget = getattr(scene, 'forget_extent', None)
        if forget is not None and not getattr(self, 'is_pinned', False):
            forget()

    def itemChange(self, change, value):
        if change in self.GEOMETRY_CHANGES and self.scene():
            self.board_extent_changed()
            # A line fastened to this item has to come along
            self.scene().follow_moved_item(self)
        if change in self.TURNING_CHANGES:
            keep_stamps_upright(self)
            tell_turned(self)
        if change == QGraphicsItem.GraphicsItemChange.ItemParentHasChanged:
            # In or out of a group: what stands on the board itself
            self.board_extent_changed()
        if change == QGraphicsItem.GraphicsItemChange.ItemSelectedChange:
            # Selecting used to raise the item above everything else,
            # which meant clicking a picture put it over the note
            # written on top of it and left it there. Nothing moves in
            # the stack unless it is asked to: raising is a command of
            # its own, on the right-click menu and on PgUp.
            self.prepareGeometryChange()
        return super().itemChange(change, value)


class MultiSelectItem(SelectableMixin,
                      QtWidgets.QGraphicsRectItem):
    """The multi selection outline around all selected items."""

    def __init__(self):
        super().__init__()
        logger.trace(f'Initialized {self}')
        self.init_selectable()

    def __str__(self):
        return (f'MultiSelectItem {self.width} x {self.height}')

    def paint(self, painter, option, widget):
        self.paint_selectable(painter, option, widget)

    def has_selection_outline(self):
        return True

    def has_selection_handles(self):
        return True

    def selection_action_items(self):
        """The items affected by selection actions like scaling and rotating.
        """
        if self.scene():
            return list(self.scene().selectedItems())
        return []

    def lower_behind_selection(self):
        items = self.selection_action_items()
        if items:
            min_z = min(item.zValue() for item in items)
            self.setZValue(min_z - self.scene().Z_STEP)

    def fit_selection_area(self, rect):
        """Updates itself to fit the given selection area."""

        logger.trace(f'Fit selection area to {rect}')

        # Only update when values have changed, otherwise we end up in an
        # infinite event loop sceneChange -> itemChange -> sceneChange ...
        if self.width != rect.width() or self.height != rect.height():
            self.setRect(0, 0, rect.width(), rect.height())
        if self.pos() != rect.topLeft():
            self.setPos(rect.topLeft())
        if self.scale() != 1:
            self.setScale(1)
        if self.rotation() != 0:
            self.setRotation(0)
        if not self.isSelected():
            self.setSelected(True)
        if self.flip() == -1:
            self.setTransform(QtGui.QTransform.fromScale(1, 1))

    def mousePressEvent(self, event):
        modifiers = (Qt.KeyboardModifier.ShiftModifier
                     | Qt.KeyboardModifier.ControlModifier)
        if (event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() & modifiers):
            # We still need to be able to add items to, or take them out
            # of, the selection while the multi select rectangle covers
            # them, so let those clicks pass through
            event.ignore()
            return

        super().mousePressEvent(event)


class RubberbandItem(BaseItemMixin, QtWidgets.QGraphicsRectItem):
    """The outline for the rubber band selection."""

    def __init__(self):
        super().__init__()
        color = QtGui.QColor(SELECT_COLOR)
        color.setAlpha(40)
        self.setBrush(QtGui.QBrush(color))
        pen = QtGui.QPen(QtGui.QColor(0, 0, 0))
        pen.setWidth(1)
        pen.setCosmetic(True)
        self.setPen(pen)

    def __str__(self):
        return (f'RubberbandItem {self.width} x {self.height}')

    def paint(self, painter, option, widget):
        painter.setPen(self.pen())
        painter.setBrush(self.brush())
        # The rubberband is drawn in scene coordinates, so the radius
        # has to be scaled down to stay the same size on screen
        scale = self.scene().views()[0].get_scale() if self.scene() else 1
        radius = CORNER_RADIUS / scale
        painter.drawRoundedRect(self.rect(), radius, radius)

    def fit(self, point1, point2):
        """Updates itself to fit the two given points."""

        self.setRect(utils.get_rect_from_points(point1, point2))
        logger.trace(f'Updated rubberband {self}')
