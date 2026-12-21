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

"""Classes for items that are added to the scene by the user (images,
text).
"""

from collections import defaultdict
import contextlib
import datetime
from functools import cached_property
import html
import logging
import math
import os.path
import re

from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import Qt

from beeref import commands, imagecache, link_preview, reading, tables
from beeref.assets import BeeAssets
from beeref.config import BeeSettings
from beeref.constants import COLORS, CORNER_RADIUS
from beeref.selection import SelectableMixin
from beeref.spelling import speller
from beeref.utils import blend_over, date_now, readable_grey


logger = logging.getLogger(__name__)

item_registry = {}


def register_item(cls):
    item_registry[cls.TYPE] = cls
    return cls


def sort_by_filename(items):
    """Order items by filename.

    Items with a filename (ordered by filename) first, then items
    without a filename but with a save_id follow (ordered by
    save_id), then remaining items in the order that they have
    been inserted into the scene.
    """

    items_by_filename = []
    items_by_save_id = []
    items_remaining = []

    for item in items:
        if getattr(item, 'filename', None):
            items_by_filename.append(item)
        elif getattr(item, 'save_id', None):
            items_by_save_id.append(item)
        else:
            items_remaining.append(item)

    items_by_filename.sort(key=lambda x: x.filename)
    items_by_save_id.sort(key=lambda x: x.save_id)
    return items_by_filename + items_by_save_id + items_remaining


def in_reading_order(items):
    """Items in the order they are read: rows from the top, each row
    from the left.

    An item joins a row when its top is above the middle of the row's
    first item, so that notes laid side by side are read across even
    when their tops are not quite level.
    """

    rows = []
    for item in sorted(items, key=lambda i: i.sceneBoundingRect().top()):
        if (rows and item.sceneBoundingRect().top()
                < rows[-1][0].sceneBoundingRect().center().y()):
            rows[-1].append(item)
        else:
            rows.append([item])
    return [item for row in rows
            for item in sorted(row,
                               key=lambda i: i.sceneBoundingRect().left())]


def passages(texts):
    """Pieces of writing one after another, a blank line between them.

    Empty ones are left out, so an item with nothing to say leaves no
    gap behind.
    """

    return '\n\n'.join(text.strip('\n') for text in texts if text.strip())


def plain_words(text):
    """A paragraph's words as other programs read them.

    Qt keeps a line broken with Shift+Enter, a space that does not
    break, and a picture in the text as characters of its own, which
    its own plain text turns into ordinary ones. So does this.
    """

    return (text.replace('\u2028', '\n').replace('\xa0', ' ')
            .replace('\ufffc', ''))


# A picture with fewer see-through pixels than this is treated as
# having none. Antialiasing along an edge leaves a few; a picture that
# really is cut out leaves a great many.
OPAQUE_ENOUGH = 0.995


def text_at_screen_size(painter, rect, size):
    """Put the painter into screen units for drawing words.

    Text is rasterised at the size the font asks for rather than at the
    size it ends up on screen. A title is sized from the box holding it,
    and a box on a real board reaches hundreds of thousands of units
    across, so its letters ask for thousands of point and arrive four
    pixels tall: on one real board that cost sixteen milliseconds a
    frame for a title nobody could read.

    Scaling the painter down and the letters with it draws exactly the
    same picture from a font the size it is actually seen at. Returns
    the rectangle and point size to draw with, both in the painter's
    new units, and leaves the painter saved for the caller to restore.
    Rotation and flip are untouched: they are still in the transform
    this scales.
    """

    painter.save()
    transform = painter.combinedTransform()
    scale = math.hypot(transform.m11(), transform.m12())
    if scale <= 0:
        scale = 1
    if size > SAFE_FONT_SIZE:
        # Brought down to what the screen shows, the letters can still
        # be more than the engine will draw: a title on a very large
        # group asks for hundreds of thousands of point, and a board
        # half zoomed out still leaves hundreds of thousands. Windows
        # then writes "GetGlyphRunOutline failed" once per word and
        # draws nothing. The painter makes up whatever is left over.
        scale = min(scale, SAFE_FONT_SIZE / size)
    if scale >= 1:
        # Drawn at its own size or larger: nothing to gain from a
        # smaller font, and scaling up a rasterised letter is worse
        # than asking for a big one
        return rect, size
    painter.scale(1 / scale, 1 / scale)
    smaller = QtCore.QRectF(rect.x() * scale, rect.y() * scale,
                            rect.width() * scale, rect.height() * scale)
    return smaller, size * scale


def image_to_base64_png(image):
    """A small picture as text, to be kept among an item's settings."""

    data = QtCore.QByteArray()
    buffer = QtCore.QBuffer(data)
    buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, 'PNG')
    buffer.close()
    return bytes(data.toBase64()).decode('ascii')


def web_addresses(text):
    """The web addresses in some words, found as a note finds them.

    ``(start, end, url)`` for each: where it starts and ends in the
    words, leaving out the sentence's punctuation after it, and the
    address to open, with "http://" put in front of one that starts at
    "www.".
    """

    found = []
    for match in BeeTextItem.URL_RE.finditer(text):
        url = match.group().rstrip(BeeTextItem.URL_TRAILING_CHARS)
        if not url:
            continue
        opened = f'http://{url}' if url.lower().startswith('www.') else url
        found.append((match.start(), match.start() + len(url), opened))
    return found


# How much bigger or smaller than its natural size the words in a band
# may be made. A group's title is measured from the width of its box and
# a picture's caption from the width of its crop, and this is the share
# of that the reader asked for -- so an item that grows still grows its
# band, and a board written before there was a choice looks unchanged.
# Qt's font engine is linear up to about eight thousand point and
# comes apart above ten: the line height comes back as zero and the
# widths go negative. Letters are measured at this size and the answer
# scaled by arithmetic, which is exact -- metrics are linear in the
# point size -- so a title on a very large group is not held back by
# what the engine can do.
SAFE_FONT_SIZE = 2000

# Letters smaller than this are not drawn at all. They cover less than
# a pixel, so there is nothing to read, and Windows will not make them:
# it writes "GetGlyphRunOutline failed" once per word -- thousands of
# lines of log for a board with a band on every group -- and then draws
# nothing anyway. Measured: below 0.4 point it refuses, above it does not.
UNREADABLE_SIZE = 0.5

# Letters smaller than this on screen, in points -- some three pixels --
# are drawn as a faint bar for each line instead. Nothing smaller can be
# read: group titles a little larger still can, so they stay words. Drawing
# words letter by letter costs the same at a pixel as at a page: with a
# large board seen whole -- every note's words under a pixel, most
# captions under two -- it was most of the tenth of a second the board
# took to come up sharp after every zoom. A bar the length of the line
# looks from that distance as the words do.
READABLE_SIZE = 2.5
# How strong the bars are, against the letters they stand for
TEXT_BAR_ALPHA = 0.4


def size_on_screen(painter, size):
    """How big letters this size come out where the painter draws."""

    transform = painter.combinedTransform()
    return size * math.hypot(transform.m11(), transform.m12())


def scene_scale_of(item):
    """How many units of the board one of an item's own stands for,
    with the scale of any group it is in."""

    transform = item.sceneTransform()
    return math.hypot(transform.m21(), transform.m22())


def paint_text_bars(painter, bars, color):
    """Lines of words too small to read, as a faint bar each."""

    if not bars:
        return
    color = QtGui.QColor(color)
    color.setAlphaF(color.alphaF() * TEXT_BAR_ALPHA)
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawRects(bars)
    painter.restore()


def bar_for(rect):
    """The bar a line of words this tall stands as: its middle part."""

    return QtCore.QRectF(rect.x(), rect.y() + rect.height() * 0.3,
                         rect.width(), rect.height() * 0.4)


BAND_SCALE_MIN = 0.25
BAND_SCALE_MAX = 10


class BandTextMixin:
    """The words in a band can be made bigger or smaller.

    Only the share is kept, never a size in points: what the band is
    measured from goes on being what it always was.
    """

    band_scale = 1

    def max_band_scale(self):
        """How much bigger than its natural size the words may be made.

        Up to the item. A group answers with what its box can show, so
        that the answer is never a number somebody has to guess at.
        """

        return BAND_SCALE_MAX

    def min_band_scale(self):
        """How much smaller than its natural size they may be made."""

        return BAND_SCALE_MIN

    def set_band_text_scale(self, scale):
        self.band_scale = min(self.max_band_scale(),
                              max(self.min_band_scale(), scale))
        self.band_text_changed()

    def grow_band_text(self, factor):
        self.set_band_text_scale(self.band_scale * factor)

    def band_text_changed(self):
        """Take in a band that is now a different height. Up to the item."""

        raise NotImplementedError

    def band_scale_save_data(self):
        """Only written once it has been changed, so a board written
        before there was a choice saves exactly as it did."""

        return {'band_scale': self.band_scale} if self.band_scale != 1 else {}


def half_rounded_path(rect, radius, top):
    """A rectangle with two of its corners taken off.

    The other two stay square, because that end meets something: a
    title band meets the note under it, a caption band the picture
    above it, and rounding both sides of a join leaves the canvas
    showing through it.
    """

    path = QtGui.QPainterPath()
    radius = min(radius, rect.height(), rect.width() / 2)
    if radius <= 0:
        path.addRect(rect)
        return path
    if top:
        path.moveTo(rect.left(), rect.bottom())
        path.lineTo(rect.left(), rect.top() + radius)
        path.quadTo(rect.topLeft(),
                    QtCore.QPointF(rect.left() + radius, rect.top()))
        path.lineTo(rect.right() - radius, rect.top())
        path.quadTo(rect.topRight(),
                    QtCore.QPointF(rect.right(), rect.top() + radius))
        path.lineTo(rect.right(), rect.bottom())
    else:
        path.moveTo(rect.topLeft())
        path.lineTo(rect.topRight())
        path.lineTo(rect.right(), rect.bottom() - radius)
        path.quadTo(rect.bottomRight(),
                    QtCore.QPointF(rect.right() - radius, rect.bottom()))
        path.lineTo(rect.left() + radius, rect.bottom())
        path.quadTo(rect.bottomLeft(),
                    QtCore.QPointF(rect.left(), rect.bottom() - radius))
    path.closeSubpath()
    return path


def without_pointless_alpha(image):
    """The picture with its alpha channel dropped when nothing uses it.

    A screenshot arrives with an alpha channel whether or not anything
    in it is see-through, and the storage format is chosen by whether
    that channel is there. A handful of half-transparent pixels along
    an antialiased edge was enough to have a ten-megapixel screenshot
    kept as PNG: on a board of them that came to three and a quarter
    gigabytes where JPEG would have taken thirty megabytes, and the
    pictures measured 99.97% opaque.

    A picture that really does use transparency keeps it, and so does
    every picture when the storage format has been asked for by name
    rather than left to be chosen.
    """

    if image.isNull() or not image.hasAlphaChannel():
        return image
    if BeeSettings().valueOrDefault('Items/image_storage_format') != 'best':
        return image

    alpha = image.convertToFormat(QtGui.QImage.Format.Format_Alpha8)
    data = alpha.constBits()
    data.setsize(alpha.sizeInBytes())
    values = bytes(data)
    width, height, line = alpha.width(), alpha.height(), alpha.bytesPerLine()
    if not width or not height:
        return image
    # Row by row: a row is padded out to a multiple of four bytes, and
    # counting the padding would make a narrow picture look see-through
    opaque = sum(values[y * line:y * line + width].count(255)
                 for y in range(height))
    if opaque / (width * height) < OPAQUE_ENOUGH:
        return image
    logger.debug('Dropping an alpha channel that nothing uses')
    return image.convertToFormat(QtGui.QImage.Format.Format_RGB32)


class BeeItemMixin(SelectableMixin):
    """Base for all items added by the user."""

    @cached_property
    def settings(self):
        """The settings, made the first time they are asked for.

        Most items never ask, and making a link to the settings for
        every one of them as a board was read took most of half a second
        on the real board.
        """

        return BeeSettings()

    # A name given by the user, shown in the layers panel. Items fall
    # back to a description of their contents when this isn't set.
    name = None

    # When the item was made, and when what it says last changed: text
    # as date_now writes it, or None where nobody knows -- anything made
    # before 19.4, when only groups kept dates. Read by people in the
    # layers panel, and by Claude through the board's MCP; changed by
    # the commands that change words, see commands.EditDates. Groups
    # keep theirs their own way, and so leave this False.
    KEEPS_DATES = True
    created = None
    modified = None

    def init_dates(self):
        """Made just now: a file read later says otherwise, if it does;
        see update_from_data."""

        self.created = self.modified = date_now()

    def copy_dates(self, original):
        """A copy says what the original says, written when it was."""

        self.created = original.created
        self.modified = original.modified

    @staticmethod
    def format_date(value):
        """A stored date as something readable, for the layers panel."""

        if not value:
            return 'unknown'
        try:
            return datetime.datetime.fromisoformat(value).strftime(
                '%d %b %Y, %H:%M')
        except ValueError:
            return value

    def get_details(self):
        """The item's dates, shown in the layers panel."""

        return (f'Created: {self.format_date(self.created)}\n'
                f'Last edited: {self.format_date(self.modified)}')

    def even_stroke(self, painter):
        """Move the painter to a space whose axes scale alike.

        Dragging an edge stretches an item, and a stretch is a scale
        that differs by axis, so everything the item paints is stretched
        with it -- a line included. A circle pulled three times wider
        came out with a line three times thicker down its sides than
        across its top.

        Undoing the stretch on the painter and putting it on the
        geometry instead leaves the shape distorted, which is what was
        asked for, and the line even, which is what a line should be.
        Returns the factors the geometry has to be scaled by, or None
        when there is nothing to correct -- in which case the painter is
        untouched and must not be restored.
        """

        across, down = self.stretch
        if across <= 0 or down <= 0 or abs(across - down) < 1e-9:
            return None
        painter.save()
        painter.scale(1 / across, 1 / down)
        return across, down

    def get_display_name(self):
        """The name to show for this item in the layers panel."""

        return self.name or self.get_default_name()

    def get_default_name(self):
        return 'Item'

    def text_for_other_programs(self):
        """What the item says, written out for another application.

        Copying hands this to whatever is pasted into outside the
        board. Nothing, for an item without words.
        """

        return ''

    def set_pos_center(self, pos):
        """Sets the position using the item's center as the origin point."""

        self.setPos(pos - self.center_scene_coords)

    def has_selection_outline(self):
        return self.isSelected()

    def has_selection_handles(self):
        return (self.isSelected()
                and self.scene()
                and self.scene().has_single_selection())

    def selection_action_items(self):
        """The items affected by selection actions like scaling and rotating.
        """
        return [self]

    def get_save_data(self):
        """The item's data for saving, including its group membership."""

        data = self.get_extra_save_data()
        if self.name:
            data['name'] = self.name
        if self.KEEPS_DATES and (self.created or self.modified):
            # Passed by in a version before 19.4, and lost if it saves
            # the item again. An item older than its dates has only the
            # last time it was edited.
            if self.created:
                data['created'] = self.created
            data['modified'] = self.modified or self.created
        stretch = self.stretch
        if stretch != (1, 1):
            # Only written when the item has been stretched, so files
            # without it are unaffected
            data['stretch'] = list(stretch)
        parent = self.parentItem()
        # Any item that is saved can hold another: a group holds what
        # was grouped, and a picture holds what was sketched on it
        if getattr(parent, 'save_id', None) is not None:
            data['parent_group'] = parent.save_id
        return data

    def update_from_data(self, **kwargs):
        self.save_id = kwargs.get('save_id', self.save_id)
        self.name = kwargs.get('data', {}).get('name', self.name)
        if self.KEEPS_DATES:
            # Read from a file: the dates it gives, or none at all --
            # not the moment it happened to be read
            data = kwargs.get('data', {})
            created = data.get('created')
            modified = data.get('modified')
            self.created = created if isinstance(created, str) else None
            self.modified = (modified if isinstance(modified, str)
                             else self.created)
        self.setPos(kwargs.get('x', self.pos().x()),
                    kwargs.get('y', self.pos().y()))
        self.setZValue(kwargs.get('z', self.zValue()))
        self.setScale(kwargs.get('scale', self.scale()))
        self.setRotation(kwargs.get('rotation', self.rotation()))
        if kwargs.get('flip', 1) != self.flip():
            self.do_flip()
        stretch = kwargs.get('data', {}).get('stretch')
        if stretch:
            self.set_stretch(*stretch)


@register_item
class BeeDrawItem(BeeItemMixin, QtWidgets.QGraphicsItem):
    """Something drawn by hand: a sketch, a line, a curve or an arrow."""

    TYPE = 'draw'

    SKETCH = 'sketch'
    LINE = 'line'
    SPLINE = 'spline'
    ARROW = 'arrow'
    SPLINE_ARROW = 'spline_arrow'
    CIRCLE = 'circle'
    SQUARE = 'square'
    TRIANGLE = 'triangle'
    PENTAGON = 'pentagon'
    HEXAGON = 'hexagon'
    # Drawn by dragging out a box rather than by following the hand,
    # and closed, so they have no ends to fasten to anything
    SHAPES = (CIRCLE, SQUARE, TRIANGLE, PENTAGON, HEXAGON)
    # The drawings that fasten themselves to what they are drawn
    # against. A sketch follows the hand rather than being aimed from
    # one thing to another, so it stays free of everything.
    FASTENING = (LINE, SPLINE, ARROW, SPLINE_ARROW)
    # How many sides each of them has; a circle has none
    SHAPE_SIDES = {TRIANGLE: 3, SQUARE: 4, PENTAGON: 5, HEXAGON: 6}
    KINDS = (SKETCH, LINE, SPLINE, ARROW, SPLINE_ARROW) + SHAPES

    NAMES = {
        SKETCH: 'Sketch',
        LINE: 'Line',
        SPLINE: 'Curve',
        ARROW: 'Arrow',
        SPLINE_ARROW: 'Curved Arrow',
        CIRCLE: 'Circle',
        SQUARE: 'Square',
        TRIANGLE: 'Triangle',
        PENTAGON: 'Pentagon',
        HEXAGON: 'Hexagon',
    }

    DEFAULT_COLOR = (235, 235, 235, 255)
    DEFAULT_WIDTH = 4
    # A line thinner than this disappears. The upper limit is a
    # floor for short drawings; see max_line_width.
    MIN_WIDTH = 0.5
    MAX_WIDTH = 400
    # Length of the arrow head, as a multiple of the line width
    ARROW_SIZE = 4

    def __init__(self, points=None, kind=SKETCH, color=None,
                 width=None, ends=None, **kwargs):
        super().__init__()
        self.save_id = None
        self.is_image = False
        self.init_selectable()
        self.is_editable = False
        self.kind = kind if kind in self.KINDS else self.SKETCH
        self.color = QtGui.QColor(*(color or self.DEFAULT_COLOR))
        self.line_width = width or self.DEFAULT_WIDTH
        self.init_dates()
        # Ends fastened to other items; see attach_end
        self.ends = {}
        self.pending_ends = ends or {}
        self.set_points(points or [])
        logger.trace(f'Initialized {self}')

    def __str__(self):
        return f'{self.NAMES[self.kind]} ({len(self.points)} points)'

    def get_default_name(self):
        return self.NAMES[self.kind]

    def fastens(self):
        """Whether this drawing takes hold of what it is drawn against."""

        return self.kind in self.FASTENING

    def max_line_width(self):
        """The thickest this drawing may be drawn.

        A fixed number used to be the whole of it, but the thickness is
        in item coordinates and a stroke is created relative to the
        zoom it was drawn at: on a board zoomed well out, a line
        reached the limit while it was still twenty pixels on screen.
        A line is a blob once it is thicker than it is long, so the
        drawing's own reach is what decides.
        """

        reach = self.path.boundingRect()
        return max(self.MAX_WIDTH, reach.width(), reach.height())

    def set_line_width(self, width):
        """Set how thick the line is drawn, in item coordinates."""

        self.prepareGeometryChange()
        self.line_width = min(self.max_line_width(),
                              max(self.MIN_WIDTH, width))
        self.update()

    @classmethod
    def create_from_data(cls, **kwargs):
        return cls(**kwargs.get('data', {}))

    def set_points(self, points):
        """Set the points the drawing runs through, in item coordinates."""

        self.prepareGeometryChange()
        self.points = [QtCore.QPointF(x, y) for x, y in points]
        self.path = self.build_path()

    def build_path(self):
        """The line itself, which depends on the kind of drawing."""

        path = QtGui.QPainterPath()
        if not self.points:
            return path
        if self.kind in self.SHAPES:
            return self.build_shape_path()

        path.moveTo(self.points[0])
        if self.kind == self.SKETCH:
            for point in self.points[1:]:
                path.lineTo(point)
        elif self.kind in (self.LINE, self.ARROW):
            path.lineTo(self.points[-1])
        else:
            # A curve bending towards the middle of the drawn path, so
            # it follows the direction the hand moved in
            start = self.points[0]
            end = self.points[-1]
            middle = self.points[len(self.points) // 2]
            control = middle * 2 - (start + end) / 2
            path.quadTo(control, end)
        return path

    def shape_rect(self):
        """The box a shape was dragged out in."""

        return QtCore.QRectF(self.points[0], self.points[-1]).normalized()

    def build_shape_path(self):
        """A closed shape drawn inside the box that was dragged.

        Inscribed in the box rather than held square, so a wide box
        gives a wide shape: forcing them regular would leave no way to
        draw an oval or an oblong at all.
        """

        path = QtGui.QPainterPath()
        rect = self.shape_rect()
        if self.kind == self.CIRCLE:
            path.addEllipse(rect)
            return path

        sides = self.SHAPE_SIDES[self.kind]
        if sides == 4:
            # A square drawn as a polygon would stand on a corner
            path.addRect(rect)
            return path

        center = rect.center()
        across, down = rect.width() / 2, rect.height() / 2
        for i in range(sides):
            # Starting at the top, so a triangle points upwards
            angle = math.radians(-90 + i * 360 / sides)
            point = QtCore.QPointF(center.x() + across * math.cos(angle),
                                   center.y() + down * math.sin(angle))
            if i == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)
        path.closeSubpath()
        return path

    def arrow_head(self, path=None):
        """The arrow head at the end, as a triangle.

        Built against a given path when there is one, so that a
        stretched arrow gets a head that sits on the line as drawn
        while keeping its own proportions.
        """

        if self.kind not in (self.ARROW, self.SPLINE_ARROW):
            return None
        if len(self.points) < 2:
            return None

        path = self.path if path is None else path
        if path.isEmpty():
            return None
        end = path.pointAtPercent(1)
        # Point the head along the last bit of the line
        percent = path.percentAtLength(max(path.length() - 1, 0))
        angle = math.radians(path.angleAtPercent(percent))
        size = self.line_width * self.ARROW_SIZE
        direction = QtCore.QPointF(math.cos(angle), -math.sin(angle))
        across = QtCore.QPointF(-direction.y(), direction.x())
        base = end - direction * size
        return QtGui.QPolygonF([
            end,
            base + across * size / 2.5,
            base - across * size / 2.5])

    def bounding_rect_unselected(self):
        # A stroke reaches half its width beyond the path it follows,
        # round caps included. An arrow head is drawn separately from
        # that path, so where there is one its own outline is taken in
        # as well.
        #
        # Allowing every side a whole head-length instead -- the head
        # can point any way, so it looked like the safe thing -- grew
        # the box four times faster than the arrow: a line 400 long at
        # sixty thick came out in a box 880 by 480.
        margin = self.line_width / 2
        rect = self.path.boundingRect().adjusted(
            -margin, -margin, margin, margin)
        head = self.arrow_head()
        if head is not None:
            rect = rect.united(head.boundingRect().adjusted(
                -margin, -margin, margin, margin))
        return rect

    def boundingRect(self):
        if not self.has_selection_outline():
            return self.bounding_rect_unselected()
        margin = self.select_resize_size / 2 + self.select_rotate_size
        return self.bounding_rect_unselected().marginsAdded(
            QtCore.QMarginsF(margin, margin, margin, margin))

    def shape(self):
        if self.has_selection_handles():
            return super().shape()
        # Only the line itself is clickable, so items behind a long
        # diagonal stroke stay reachable
        stroker = QtGui.QPainterPathStroker()
        stroker.setWidth(max(self.line_width * 3, 12))
        return stroker.createStroke(self.path)

    def paint(self, painter, option, widget):
        # A stretched drawing keeps an even line; see even_stroke
        stretch = self.even_stroke(painter)
        path = self.path
        if stretch is not None:
            path = QtGui.QTransform.fromScale(*stretch).map(path)
        head = self.arrow_head(path)

        # Stroked in the window's own pixels rather than the drawing's.
        # Qt leaves out a stroke whose line runs to millions of its own
        # units, however small that comes to on screen: on a board seen
        # at a ten-thousandth of its size, which a board as big as the
        # real one is worked at, every line drawn there was missing --
        # only arrow heads, which are filled rather than stroked, showed.
        # In pixels the numbers are small at any zoom.
        transform = painter.worldTransform()
        scale = math.sqrt(abs(transform.determinant())) or 1
        painter.save()
        painter.resetTransform()
        pen = QtGui.QPen(self.color)
        pen.setWidthF(self.line_width * scale)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(QtGui.QBrush())
        painter.drawPath(transform.map(path))
        if head is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QBrush(self.color))
            painter.drawPolygon(transform.map(head))
        painter.restore()

        if stretch is not None:
            painter.restore()
        self.paint_selectable(painter, option, widget)

    # How close to an item an end has to be dropped to catch on it, in
    # pixels on the screen. It was in the board's own units, which on a
    # board seen at a hundredth of its size is a quarter of a pixel, and
    # zoomed right in is a good way off.
    SNAP_DISTANCE = 24

    # How close to an end the cursor has to be to take hold of it, in
    # screen pixels so it does not change with the zoom.
    END_GRIP = 10
    END_MODE = 10

    def end_at(self, pos):
        """Which end the cursor is on, if any: 'start', 'end' or None."""

        if len(self.points) < 2 or not self.has_selection_handles():
            return None
        if self.kind in self.SHAPES:
            # A shape is closed. Its two points are opposite corners of
            # the box it was drawn in, and dragging one about would
            # bend the shape rather than move an end of it.
            return None
        grip = self.fixed_length_for_viewport(self.END_GRIP)
        for which, index in (('start', 0), ('end', -1)):
            gap = pos - self.points[index]
            if gap.x() ** 2 + gap.y() ** 2 <= grip ** 2:
                return which
        return None

    def end_index(self, which):
        return 0 if which == 'start' else -1

    def show_end_marker(self, which):
        """Mark the end under the cursor, the way snapping does."""

        view = self.scene().views()[0] if self.scene() else None
        if view is None:
            return
        point = (None if which is None
                 else self.mapToScene(self.points[self.end_index(which)]))
        view.show_marker(point)

    def move_end_to(self, which, scene_pos):
        """Put one end of the line where the cursor is."""

        index = self.end_index(which)
        self.prepareGeometryChange()
        self.points[index] = self.mapFromScene(scene_pos)
        self.path = self.build_path()
        self.update()

    def attach_end(self, which, item, scene_pos=None):
        """Fasten one end of this drawing to a note or a group.

        ``which`` is 'start' or 'end'. Only what it holds is
        remembered: where on the edge it meets is worked out from
        where the line comes from, every time either of them moves.
        """

        self.ends[which] = {'item': item}
        logger.debug(f'Attached {which} of {self} to {item}')

    @staticmethod
    def edge_point_towards(rect, point):
        """Where a line from the middle of the box towards ``point``
        crosses the box's edge.

        This is what keeps a line from lying across the thing it is
        joined to: the end always meets the side the line comes from.
        """

        centre = rect.center()
        dx = point.x() - centre.x()
        dy = point.y() - centre.y()
        half_width = rect.width() / 2
        half_height = rect.height() / 2
        if (not dx and not dy) or not half_width or not half_height:
            return centre
        steps = []
        if dx:
            steps.append(half_width / abs(dx))
        if dy:
            steps.append(half_height / abs(dy))
        step = min(steps)
        return QtCore.QPointF(centre.x() + dx * step,
                              centre.y() + dy * step)

    def approach_from(self, which, rect):
        """Where this end should look towards to find its side.

        When the other end holds something too, that item's middle is
        what counts, not the line's own far point: the far point is
        itself being worked out, and using it means whichever end is
        recalculated first decides from where the other one used to be.
        """

        other = 'end' if which == 'start' else 'start'
        held = self.ends.get(other)
        if held is not None and held['item'].scene() is not None:
            return held['item'].attach_rect().center()
        return self.approach_point(which, rect)

    def approach_point(self, which, rect):
        """Where the line comes from, as seen by one of its ends.

        The nearest point along the line that is outside the box, so a
        curve doubling back inside it does not decide the direction.
        """

        order = (range(1, len(self.points)) if which == 'start'
                 else range(len(self.points) - 2, -1, -1))
        far = None
        for index in order:
            scene_point = self.mapToScene(self.points[index])
            far = scene_point
            if not rect.contains(scene_point):
                return scene_point
        return far

    def detach_end(self, which):
        self.ends.pop(which, None)

    def attached_items(self):
        return [end['item'] for end in self.ends.values()]

    def follow_attachments(self):
        """Move the fastened ends to where the items they hold have gone."""

        if not self.ends or len(self.points) < 2:
            return
        moved = False
        for which, index in (('start', 0), ('end', -1)):
            end = self.ends.get(which)
            if end is None:
                continue
            target = end['item']
            if target.scene() is None:
                # Whatever it held has gone; the line stays where it is
                self.detach_end(which)
                continue
            rect = target.attach_rect()
            approach = self.approach_from(which, rect)
            if approach is None:
                continue
            wanted = self.mapFromScene(
                self.edge_point_towards(rect, approach))
            if wanted != self.points[index]:
                self.points[index] = wanted
                moved = True
        if moved:
            self.prepareGeometryChange()
            self.path = self.build_path()
            self.update()

    def hoverMoveEvent(self, event):
        which = self.end_at(event.pos())
        self.show_end_marker(which)
        if which is not None:
            self.set_cursor(Qt.CursorShape.SizeAllCursor)
            return
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event):
        self.show_end_marker(None)
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event):
        which = (self.end_at(event.pos())
                 if event.button() == Qt.MouseButton.LeftButton else None)
        if which is not None:
            self.active_mode = self.END_MODE
            self.dragged_end = which
            self.end_orig_points = [QtCore.QPointF(p) for p in self.points]
            self.end_orig_ends = dict(self.ends)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.active_mode == self.END_MODE:
            self.move_end_to(self.dragged_end, event.scenePos())
            view = self.scene().views()[0] if self.scene() else None
            if view is not None:
                view.show_snap_preview(event.scenePos())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.active_mode == self.END_MODE:
            self.active_mode = None
            view = self.scene().views()[0] if self.scene() else None
            self.detach_end(self.dragged_end)
            if view is not None:
                view.snap_end(self, self.dragged_end, event.scenePos())
                view.show_marker(None)
            points = [[p.x(), p.y()] for p in self.points]
            if points != [[p.x(), p.y()] for p in self.end_orig_points]:
                self.scene().undo_stack.push(commands.ChangeDrawPoints(
                    self, points, self.end_orig_points, self.ends,
                    self.end_orig_ends))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def get_extra_save_data(self):
        data = {'kind': self.kind,
                'color': self.color.getRgb(),
                'width': self.line_width,
                'points': [[p.x(), p.y()] for p in self.points]}
        # Fastened ends, named by the save id of what they hold. An
        # older version ignores this and the line simply stays put.
        ends = {}
        for which, end in self.ends.items():
            if end['item'].save_id is not None:
                ends[which] = {'item': end['item'].save_id}
        if ends:
            data['ends'] = ends
        return data

    def create_copy(self):
        item = BeeDrawItem(
            points=[[p.x(), p.y()] for p in self.points],
            kind=self.kind,
            color=self.color.getRgb(),
            width=self.line_width)
        item.copy_dates(self)
        item.setPos(self.pos())
        item.setZValue(self.zValue())
        item.setScale(self.scale())
        item.setRotation(self.rotation())
        item.set_stretch(*self.stretch)
        if self.flip() == -1:
            item.do_flip()
        copy_stamps(self, item)
        return item

    def add_to_mimedata(self, mimedata):
        # Nothing sensible to hand to other applications
        pass


class TitleBandMixin:
    """A band across the top of an item, holding a title.

    Groups and notes both have one, and it behaves the same on either:
    empty means no band at all, the band can take a colour of its own,
    and the words are typed straight onto the item. What differs is how
    big the letters are and where the band sits, which is left to the
    item to say.
    """

    # Room above and below the letters, as a fraction of their size
    TITLE_PADDING_FRACTION = 0.35
    TITLE_MIN_SIZE = 7
    # The most a note's heading can be set to. Its size is in points
    # rather than a share of anything, so it needs an end somewhere; a
    # group's title is held by its own box instead, which is what a
    # very large group needs -- see BeeGroupItem.title_ceiling_for.
    TITLE_MAX_SIZE = 8000

    # Whether a title too long for its band goes onto another row or is
    # cut off with an ellipsis. A group's box is a container and can
    # grow taller to hold the words; a note's band is measured from the
    # note, so letting it wrap would put its height back at the mercy
    # of the note's own words, which is what it was taken away from.
    TITLE_WRAPS = False

    # Where the title sits in its band
    TITLE_CENTER = 'center'
    TITLE_LEFT = 'left'
    TITLE_ALIGNMENTS = (TITLE_CENTER, TITLE_LEFT)

    def init_title(self, title=None, header_color=None, title_align=None):
        """Start with no band, or with the one a file remembered."""

        self._title = title or ''
        # None means the band takes the item's own colour, so it keeps
        # following it when the item is recoloured
        self.header_color = (QtGui.QColor(*header_color)
                             if header_color else None)
        # Centred is what titles did before there was a choice, so a
        # board written then opens looking the way it did
        self.title_align = (title_align if title_align in
                            self.TITLE_ALIGNMENTS else self.TITLE_CENTER)
        # The line being typed into, while a title is being written
        self.title_editor = None
        self.title_editing = False

    @property
    def title(self):
        return self._title

    @title.setter
    def title(self, value):
        self._title = value or ''
        self.on_title_changed()

    def on_title_changed(self):
        """Take account of a band that has just come or gone."""

        self.update()

    def title_save_data(self):
        """The three things a band is made of, for the file."""

        return {'title': self.title,
                'title_align': self.title_align,
                'header_color': (self.header_color.getRgb()
                                 if self.header_color else None)}

    def stored_title_size(self):
        """A size the item holds on to for its title, if it holds one.

        A group's title is measured from its box every time, so there
        is nothing to keep. A note's is not.
        """

        return None

    def shows_header(self):
        """Whether there is a band to draw.

        A title being written counts, even before the first letter: the
        band has to be there to type into.
        """

        return bool(self._title) or self.title_editing

    def title_size(self):
        """How big the title's letters are. Up to the item."""

        raise NotImplementedError

    def title_font_of_size(self, size):
        """Bold, and in the bundled face -- a title is not a note.

        Falls back to the interface font on the rare install where the
        bundled one could not be loaded, which is better than no title.

        Hinted the way a note's own text is hinted, and for the same
        reason: left to what the platform gives, the letters were being
        snapped to whole pixels in both directions, so a title got a
        pixel shorter here and a pixel taller there as the board was
        zoomed. Against a note beside it, which does not do this, it
        read as trembling.
        """

        family = BeeAssets().font_family
        font = QtGui.QFont(family) if family else QtWidgets.QApplication.font()
        font.setBold(True)
        font.setPointSizeF(size)
        font.setHintingPreference(
            QtGui.QFont.HintingPreference.PreferVerticalHinting)
        return font

    def title_font(self):
        return self.title_font_of_size(self.title_size())

    def title_metrics(self, size):
        """Letters this size, measured, and what to multiply that by.

        Taken at a size the font engine can manage and scaled, so that
        a title on a very large group -- which asks for tens of
        thousands of point -- is measured rather than coming back as
        nothing; see SAFE_FONT_SIZE.
        """

        if size <= SAFE_FONT_SIZE:
            return QtGui.QFontMetricsF(self.title_font_of_size(size)), 1
        return (QtGui.QFontMetricsF(self.title_font_of_size(SAFE_FONT_SIZE)),
                size / SAFE_FONT_SIZE)

    def line_height_for(self, size):
        """The height of one line of letters this size."""

        metrics, factor = self.title_metrics(size)
        line = metrics.height() * factor
        if line > 0:
            return line
        # Whatever the font engine made of it, a band still has to have
        # a height, or the title is simply not there
        return size * 1.8

    def title_text_height(self, size, width):
        """How tall the title is once wrapped to that width.

        A title too long for the box wraps onto another row and the
        band grows down to hold it. Cutting it off with an ellipsis ate
        the words as the letters were made bigger, so asking for a
        bigger title gave less of it rather than more.
        """

        line = self.line_height_for(size)
        if self.title_editor is not None:
            # Ask the editor rather than measuring the same words a
            # second way: the band has to hold exactly what it lays out
            return max(self.title_editor.band_height(), line)
        if not self._title or not self.TITLE_WRAPS:
            return line
        metrics, factor = self.title_metrics(size)
        wrapped = metrics.boundingRect(
            QtCore.QRectF(0, 0, max(1.0, width / factor), 0),
            int(self.title_text_alignment() | Qt.TextFlag.TextWordWrap),
            self._title)
        return max(wrapped.height() * factor, line)

    def band_height_of_one_line(self, size):
        """What the band would be if the title fitted on a single row."""

        line = self.line_height_for(size)
        return line * (1 + 2 * self.TITLE_PADDING_FRACTION)

    def band_height_for(self, size, width):
        """The band that these words need, at this size, across this width.

        Kept for the words, size and width it was last worked out for:
        it is asked for every time the item is measured, which is many
        times a frame, and each time meant building a font to measure.
        Never kept while the title is being written, when the editor
        has the last word on how tall it is.
        """

        key = (self._title, size, width, self.title_align, self.TITLE_WRAPS)
        if self.title_editor is None:
            kept = getattr(self, '_band_height', None)
            if kept is not None and kept[0] == key:
                return kept[1]
        line = self.line_height_for(size)
        room = line * self.TITLE_PADDING_FRACTION
        height = self.title_text_height(size, width) + 2 * room
        if self.title_editor is None:
            self._band_height = (key, height)
        return height

    def band_width(self):
        """How wide the band is. Up to the item."""

        raise NotImplementedError

    def header_height(self):
        if not self.shows_header():
            return 0
        size = self.title_size()
        return self.band_height_for(
            size, self.band_width() - 2 * self.title_inset_for(size))

    def title_inset_for(self, size):
        """The gap kept between the words and the ends of the band.

        Measured from what a single row would give rather than from the
        band itself, which now depends on how many rows the words turn
        out to need -- and the width they wrap at depends on this.
        """

        return self.band_height_of_one_line(size) * self.TITLE_PADDING_FRACTION

    def title_inset(self):
        return self.title_inset_for(self.title_size())

    def title_room_kept(self):
        """How much of the right end of the band the words keep off.

        Nothing, unless the item has something of its own to put there.
        """

        return 0

    def header_rect(self):
        """The band itself, in item coordinates. Up to the item."""

        raise NotImplementedError

    def title_alignment(self):
        """Where the title sits in its band, as Qt wants it."""

        if self.title_align == self.TITLE_LEFT:
            return (Qt.AlignmentFlag.AlignLeft
                    | Qt.AlignmentFlag.AlignVCenter)
        return Qt.AlignmentFlag.AlignCenter

    def title_text_alignment(self):
        """The same, for a document, which only knows across."""

        if self.title_align == self.TITLE_LEFT:
            return Qt.AlignmentFlag.AlignLeft
        return Qt.AlignmentFlag.AlignHCenter

    def default_header_color(self):
        """The colour a band with none of its own takes."""

        raise NotImplementedError

    def visible_header_color(self):
        """The colour the band actually appears in.

        A translucent band lets the canvas through, and that is what
        the title has to stay readable against.
        """

        canvas = QtGui.QColor(
            self.settings.valueOrDefault('View/canvas_color'))
        return blend_over(self.header_color or self.default_header_color(),
                          canvas)

    def paint_title_text(self, painter):
        """Draw the words in the band, or nothing while they are typed."""

        if self.title_editing:
            # The words are the editor's while it is open, and drawing
            # them here as well would double them up
            return
        band = self.header_rect()
        inset = self.title_inset()
        room = band.adjusted(inset, 0, -inset - self.title_room_kept(), 0)
        room, size = text_at_screen_size(painter, room, self.title_size())
        if size < UNREADABLE_SIZE:
            # A board this far away shows the band as a line and the
            # words as nothing; see UNREADABLE_SIZE
            painter.restore()
            return
        if size < READABLE_SIZE:
            # Too small to read: a bar where the words are; see
            # READABLE_SIZE
            paint_text_bars(painter, self.title_bars(room, size),
                            readable_grey(self.visible_header_color()))
            painter.restore()
            return
        font = self.title_font_of_size(size)
        painter.setFont(font)
        painter.setPen(QtGui.QPen(readable_grey(self.visible_header_color())))
        if self.TITLE_WRAPS:
            painter.drawText(
                room,
                int(self.title_alignment() | Qt.TextFlag.TextWordWrap),
                self._title)
        else:
            metrics = QtGui.QFontMetricsF(font)
            painter.drawText(
                room, int(self.title_alignment()),
                metrics.elidedText(self._title, Qt.TextElideMode.ElideRight,
                                   room.width()))
        painter.restore()

    def title_bars(self, room, size):
        """A bar for each line of the title, placed as the words are."""

        # Measured where the font engine is at ease, and brought to size
        metrics = QtGui.QFontMetricsF(self.title_font_of_size(100))
        factor = size / 100
        width = metrics.horizontalAdvance(self._title) * factor
        height = metrics.height() * factor
        if room.width() <= 0 or width <= 0:
            return []
        lines = []
        if self.TITLE_WRAPS:
            while width > room.width():
                lines.append(room.width())
                width -= room.width()
        lines.append(min(width, room.width()))
        top = room.y() + (room.height() - height * len(lines)) / 2
        bars = []
        for number, length in enumerate(lines):
            left = room.x()
            if self.title_align != self.TITLE_LEFT:
                left += (room.width() - length) / 2
            bars.append(bar_for(QtCore.QRectF(
                left, top + number * height, length, height)))
        return bars

    def title_opens_at(self, scene_pos):
        """Whether a double-click at this point on the board opens the
        title for writing: anywhere on the band, if there is one."""

        return (self.shows_header() and self.header_rect().contains(
            self.mapFromScene(scene_pos)))

    def title_search_rect(self):
        """Where the title sits on the board, for Find to go to.

        The band rather than the word in it: the words are drawn
        straight onto the item rather than laid out in a document, so
        there is no letter to measure against, and a band is small
        enough to be worth going to whole.
        """

        return self.mapToScene(self.header_rect()).boundingRect()

    def title_search_line_height(self):
        """How tall one line of the title stands on the board, for Find
        to bring it up to a size to read."""

        return self.line_height_for(self.title_size()) * scene_scale_of(self)

    def enter_title_edit_mode(self):
        """Open the title for writing, on the item itself."""

        if self.title_editor is not None:
            self.title_editor.setFocus()
            return
        logger.debug(f'Writing the title of {self}')
        self.title_editing = True
        self.on_title_changed()
        self.title_editor = TitleEditor(self)
        self.title_editor.setFocus()
        scene = self.scene()
        if scene is not None:
            scene.title_item = self
            for view in scene.views():
                view.reveal(self.mapRectToScene(self.header_rect()))
        self.update()

    def exit_title_edit_mode(self, commit=True):
        """Take the words out of the editor and put the editor away."""

        editor = self.title_editor
        if editor is None:
            return
        logger.debug(f'Finished the title of {self}')
        text = editor.toPlainText().strip()
        self.title_editor = None
        scene = self.scene()
        if scene is not None:
            if scene.title_item is self:
                scene.title_item = None
            scene.removeItem(editor)
        self.title_editing = False

        if commit and text != self._title and scene is not None:
            scene.undo_stack.push(commands.ChangeTitle(
                [self], text, self.header_color, self.title_align,
                self.stored_title_size()))
        else:
            # Nothing to record, but the band still has to go if the
            # title was left empty
            self.on_title_changed()
            self.update()

    def refresh_title_editor(self):
        """Follow a change of colour or alignment while writing."""

        if self.title_editor is not None:
            self.title_editor.refresh()


@register_item
class BeeGroupItem(TitleBandMixin, BandTextMixin, BeeItemMixin,
                   QtWidgets.QGraphicsRectItem):
    """A coloured box holding a group of items.

    The items are real children of this item, so moving, scaling or
    rotating the group moves its contents with it. The box itself is
    drawn behind the children and grows to fit them.
    """

    TYPE = 'group'

    # A box can grow taller to hold the words, so a title too long for
    # it goes onto another row rather than being cut off
    TITLE_WRAPS = True

    DEFAULT_BOX_COLOR = (52, 52, 52, 255)
    # Smallest space between the box edge and the items inside it
    PADDING = 20
    # ...and the same space as a fraction of the contents' shorter side,
    # so the margin stays visible around large contents instead of
    # thinning to a hairline that looks like the box is touching them
    PADDING_FRACTION = 0.05
    # Width of the border shown when the group is a drop target
    DROP_BORDER_SIZE = 4
    # The box's rounded corners, as a fraction of its shorter side. A
    # fixed radius does not read as the same shape at different sizes: on
    # a large box it looks almost square, on a small one like a lozenge.
    # A fraction makes every group look like the same box, scaled.
    CORNER_RADIUS_FRACTION = 0.04

    # The title band across the top. Sized from the box's width, which
    # the band does not change -- taking it from the shorter side would
    # be circular, since the band is added to the height.
    TITLE_FRACTION = 0.04

    # A group with no title has no band, and is taken up by its top
    # edge instead: a strip this deep on the screen, whatever the zoom,
    # but no deeper than the margin above what the group holds -- unless
    # that margin is thinner on the screen than the shallowest strip a
    # mouse can still find.
    TOP_EDGE_DEPTH = 16
    TOP_EDGE_MIN_DEPTH = 8

    def __init__(self, box_color=None, locked=False,
                 created=None, modified=None, title=None,
                 header_color=None, title_align=None, band_scale=None,
                 **kwargs):
        super().__init__()
        self.save_id = None
        self.is_image = False
        self.init_selectable()
        self.is_editable = False
        self.box_color = QtGui.QColor(*(box_color or self.DEFAULT_BOX_COLOR))
        # An empty title means no band at all; the group looks exactly
        # as it did before there were titles
        self.init_title(title, header_color, title_align)
        # The margin left above what the group holds, which its top
        # edge is measured against; see fit_to_children
        self.top_padding = self.PADDING
        # How big the title is asked to be, as a share of what the box
        # gives it; see BandTextMixin
        self.band_scale = band_scale or 1
        # A locked group can't be opened up to edit the items inside it
        self.locked = locked
        self._drop_target = False
        # Groups loaded from a file keep their dates; new ones start now
        now = date_now()
        self.created = created or now
        self.modified = modified or self.created
        logger.trace(f'Initialized {self}')

    # Its dates are kept with the rest of what it is, from before the
    # other items kept any; see get_extra_save_data
    KEEPS_DATES = False

    def touch(self):
        """Record that the group has just been changed."""

        self.modified = date_now()

    @property
    def drop_target(self):
        """Whether items dragged right now would land in this group."""

        return self._drop_target

    @drop_target.setter
    def drop_target(self, value):
        if value != self._drop_target:
            self._drop_target = value
            self.update()

    @classmethod
    def create_from_data(cls, **kwargs):
        data = kwargs.get('data', {})
        return cls(**data)

    def __str__(self):
        return f'Group ({len(self.childItems())} items)'

    def get_default_name(self):
        return f'Group ({len(self.bee_children())})'

    @property
    def box_color(self):
        return self._box_color

    @box_color.setter
    def box_color(self, value):
        logger.trace(f'Setting box colour for {self} to {value.name()}')
        self._box_color = value
        self.update()

    def on_title_changed(self):
        # The band is added above the items, never over them, so the
        # box has to be re-measured when a title comes or goes
        self.fit_to_children()
        self.update()

    def get_extra_save_data(self):
        data = {'box_color': self.box_color.getRgb(),
                'locked': self.locked,
                'created': self.created,
                'modified': self.modified}
        data.update(self.title_save_data())
        data.update(self.band_scale_save_data())
        return data

    def band_text_changed(self):
        # The band is added above the items, so a taller one makes the
        # box taller too
        self.on_title_changed()
        self.refresh_title_editor()

    def bee_children(self):
        """The items grouped inside this one.

        Not the stamps put on the group itself: they are marks on it,
        not things in it, so the box is not sized round them and they
        are not let loose when the group is undone.
        """

        return [item for item in self.childItems()
                if hasattr(item, 'save_id') and not is_stamp(item)]

    def padding_for(self, rect):
        """The margin to leave around contents of the given size.

        Proportional to the shorter side, with ``PADDING`` as a floor, so
        a group of small items keeps a sensible margin and a group of
        large ones gets a margin in proportion rather than a hairline.
        """

        shorter = min(rect.width(), rect.height())
        return max(self.PADDING, shorter * self.PADDING_FRACTION)

    def get_edge_bounds(self):
        """Groups scale from the corners only, never from an edge.

        Dragging an edge stretches an item out of proportion, which on
        a group squashes everything inside it. A group is a container
        rather than a picture: there is nothing of its own to distort,
        only other people's work.
        """

        return []

    def fit_to_children(self):
        """Grow the box so that it contains all its items, with padding.

        A title takes its band from above the padding rather than out
        of it, so the words never come down over somebody's work.
        """

        children = self.bee_children()
        if not children:
            return
        # The grouped items only. ``childrenBoundingRect`` would take in
        # the line being typed into as well, and the box would then
        # chase the words being written into it.
        rect = QtCore.QRectF()
        for child in children:
            rect = rect.united(child.mapRectToParent(child.boundingRect()))
        padding = self.padding_for(rect)
        self.top_padding = padding
        box = rect.adjusted(-padding, -padding, padding, padding)
        self.prepareGeometryChange()
        header = self.header_height_for(box.width())
        self.setRect(box.adjusted(0, -header, 0, 0))

    def title_size_for(self, width):
        """How big the title's letters are, for a box this wide.

        Measured from the width because the band is added to the height:
        taking it from the shorter side would have the size depend on
        the band and the band depend on the size.

        The size is a share of the width whatever the width is. It used
        to stop at eight thousand point, which is as far as the font
        engine could once go, and a box on a real board asks for far
        more than that: the bigger the group, the smaller its title
        looked, until at thirteen million units across it was a
        hundredth of the size a title is meant to be. Letters are
        measured in miniature and the answer scaled by arithmetic now,
        so nothing is held back by what the engine can do.
        """

        natural = max(self.TITLE_MIN_SIZE, width * self.TITLE_FRACTION)
        return max(self.TITLE_MIN_SIZE,
                   min(natural * self.band_scale,
                       self.title_ceiling_for(width)))

    def title_ceiling_for(self, width):
        """The biggest a title may be made on a box this wide.

        One row of letters as tall as the box is wide. Past that the
        band is not a heading over the group any more, it is the group.
        Measured from the font rather than assumed, since how tall a row
        stands for its point size is the font's business.
        """

        per_point = self.line_height_for(SAFE_FONT_SIZE) / SAFE_FONT_SIZE
        return width / max(per_point, 0.01)

    def max_band_scale(self):
        """As far as the box can show, never less than every board had."""

        width = self.rect().width()
        natural = max(self.TITLE_MIN_SIZE, width * self.TITLE_FRACTION)
        return max(BAND_SCALE_MAX, self.title_ceiling_for(width) / natural)

    def min_band_scale(self):
        """As far below the natural size as the box allows above it.

        A quarter was the floor for every band, which was ample while a
        title stopped at eight thousand point. Measured from the box
        instead, a quarter of the natural size on a group millions of
        units across is still a banner, so there was no way back down
        to a discreet title.
        """

        return 1 / self.max_band_scale()

    def title_size(self):
        return self.title_size_for(self.rect().width())

    def search_text(self):
        """What Find looks through: the title across the top."""

        return self.title

    def search_rect(self, query):
        """Where a match sits on the board, for Find to go to.

        The band rather than the word in it: the words are drawn
        straight onto the box rather than laid out in a document, so
        there is no letter to measure against, and a band is small
        enough to be worth going to whole.
        """

        return self.title_search_rect()

    def search_line_height(self, query):
        return self.title_search_line_height()

    def header_height_for(self, width):
        """The height of the title band, or nothing without a title.

        Takes the width because the box is measured before it is set:
        ``fit_to_children`` has to know how tall the band will be on a
        box it has not given itself yet.
        """

        if not self.shows_header():
            return 0
        size = self.title_size_for(width)
        return self.band_height_for(
            size, width - 2 * self.title_inset_for(size))

    def band_width(self):
        return self.rect().width()

    def header_rect(self):
        """The band across the top of the box."""

        rect = self.rect()
        return QtCore.QRectF(rect.x(), rect.y(),
                             rect.width(), self.header_height())

    # How far the band of a group with no colour of its own is shaded
    # away from the box, towards the colour its words are written in
    BAND_TINT = 0.12

    def default_header_color(self):
        """A band with no colour of its own: the group's colour, shaded.

        The group is taken up by its band, so the band has to be seen:
        in the box's own colour an untitled band could not be told from
        the rest of the box. Shaded towards the colour of its words, so
        lighter on a dark box and darker on a light one.
        """

        canvas = QtGui.QColor(
            self.settings.valueOrDefault('View/canvas_color'))
        box = blend_over(self.box_color, canvas)
        tint = QtGui.QColor(readable_grey(box))
        tint.setAlphaF(self.BAND_TINT)
        return blend_over(tint, box)

    def paint_header(self, painter):
        """Draw the title band and the title in it."""

        if not self.shows_header():
            return
        band = self.header_rect()
        radius = self.corner_radius()

        # Clipped to the box so the band takes the box's rounded top
        # corners without having to be built out of arcs
        path = QtGui.QPainterPath()
        path.addRoundedRect(self.rect(), radius, radius)
        painter.save()
        painter.setClipPath(path)
        color = self.header_color or self.default_header_color()
        painter.fillRect(band, QtGui.QBrush(color))
        self.paint_title_text(painter)
        painter.restore()

    def top_edge_rect(self):
        """The strip along the top of the box that an untitled group is
        taken up by, in item coordinates; see TOP_EDGE_DEPTH."""

        rect = self.rect()
        depth = min(self.top_padding,
                    self.fixed_length_for_viewport(self.TOP_EDGE_DEPTH))
        depth = max(depth,
                    self.fixed_length_for_viewport(self.TOP_EDGE_MIN_DEPTH))
        # A box so small on the screen that even that would be most of
        # it keeps its lower half for what is in it
        depth = min(depth, rect.height() / 2)
        return QtCore.QRectF(rect.x(), rect.y(), rect.width(), depth)

    def grab_rect(self):
        """Where the group is taken up: its band, or its top edge."""

        if self.shows_header():
            return self.header_rect()
        return self.top_edge_rect()

    def title_opens_at(self, scene_pos):
        # The top edge stands in for the band a group with no title does
        # not have: double-clicked, it opens the band to write one
        return self.grab_rect().contains(self.mapFromScene(scene_pos))

    def on_top_edge(self, pos):
        """Whether the point is on the top edge of an untitled group,
        and not on one of the handles that size and turn it."""

        if self.shows_header() or not self.top_edge_rect().contains(pos):
            return False
        return not self.on_corner_handle(pos)

    def on_corner_handle(self, pos):
        """Whether the point would size or turn the group."""

        if not self.has_selection_handles():
            return False
        if pos in self.select_handle_free_center():
            return False
        return any(self.get_scale_bounds(corner).contains(pos)
                   or self.get_rotate_bounds(corner).contains(pos)
                   for corner in self.corner_handles())

    def hoverMoveEvent(self, event):
        # Nothing shows where the edge is, so the hand does: the group
        # can be taken up here and moved
        if self.on_top_edge(event.pos()):
            self.set_cursor(Qt.CursorShape.OpenHandCursor)
            return
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event):
        grabbed = (event.button() == Qt.MouseButton.LeftButton
                   and self.on_top_edge(event.pos()))
        super().mousePressEvent(event)
        if grabbed:
            self.set_cursor(Qt.CursorShape.ClosedHandCursor)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self.on_top_edge(event.pos()):
            self.set_cursor(Qt.CursorShape.OpenHandCursor)

    def keeps_contents(self):
        """Whether this group, or one it sits in, is locked.

        A locked group is one piece: what is in it cannot be picked out.
        Checked up the chain, or an item in an open group inside a locked
        one would get round the lock.
        """

        group = self
        while group is not None:
            if getattr(group, 'locked', False):
                return True
            group = group.parentItem()
        return False

    def set_children_interactive(self, value=None):
        """Let the items inside the group be clicked on their own.

        They always can be now, unless the group is locked: a group is
        taken up by its band, so a click on anything inside it is a
        click on that thing. ``value`` is what was asked for when groups
        had to be opened first, and no longer decides anything.
        """

        interactive = not self.keeps_contents()
        for item in self.bee_children():
            item.setFlag(
                QtWidgets.QGraphicsItem.GraphicsItemFlag.ItemIsSelectable,
                interactive)
            item.setFlag(
                QtWidgets.QGraphicsItem.GraphicsItemFlag.ItemIsMovable,
                interactive)
            if not interactive:
                item.setSelected(False)
            if getattr(item, 'TYPE', None) == self.TYPE:
                # Locking an outer group closes the ones inside it too
                item.set_children_interactive()

    def shape(self):
        """Where a press takes the group up: its band, or the top edge
        of a group with no title.

        And its corner handles while it is selected, to size and turn it
        by. The inside of the box is left to what is in it, and a press
        on its empty part is a press on the board -- see
        BeeGraphicsScene.item_or_group_inside_at. A locked group is one
        piece, and answers everywhere.
        """

        if self.keeps_contents():
            return super().shape()
        path = QtGui.QPainterPath()
        path.addRect(self.grab_rect())
        if self.has_selection_handles():
            for corner in self.corners:
                path.addPath(self.get_scale_bounds(corner))
                path.addPath(self.get_rotate_bounds(corner))
        # Overlapping pieces all count as inside, rather than cancelling
        # each other out the way Qt's usual rule has them do
        path.setFillRule(Qt.FillRule.WindingFill)
        return path

    def contains_scene_pos(self, pos):
        """Whether the given scene position falls inside the box."""

        return self.rect().contains(self.mapFromScene(pos))

    def corner_radius(self):
        """The corner radius to draw the box with at its current size.

        Proportional to the shorter side, so the corners keep their
        weight relative to the box however big it grows, with
        ``CORNER_RADIUS`` as a floor for very small groups.
        """

        rect = self.rect()
        shorter = min(rect.width(), rect.height())
        return max(CORNER_RADIUS, shorter * self.CORNER_RADIUS_FRACTION)

    def selection_corner_radius(self):
        """Match the box the group draws."""

        return self.corner_radius()

    def paint(self, painter, option, widget):
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QBrush(self.box_color))
        radius = self.corner_radius()
        painter.drawRoundedRect(self.rect(), radius, radius)
        self.paint_header(painter)
        if self.drop_target:
            self.paint_drop_target(painter)
        self.paint_selectable(painter, option, widget)

    def paint_drop_target(self, painter):
        """Show that dropping here will add the item to this group."""

        color = QtGui.QColor(*COLORS['Scene:Selection'])
        fill = QtGui.QColor(color)
        fill.setAlpha(40)
        painter.setBrush(QtGui.QBrush(fill))
        pen = QtGui.QPen(color)
        pen.setWidth(
            int(self.fixed_length_for_viewport(self.DROP_BORDER_SIZE)))
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(pen)
        # Inset by half the pen width so the border stays inside the box.
        # The radius shrinks by the same amount, so the border stays
        # concentric with the corner it sits inside.
        inset = pen.width() / 2
        radius = max(0, self.corner_radius() - inset)
        painter.drawRoundedRect(
            self.rect().adjusted(inset, inset, -inset, -inset),
            radius, radius)

    def create_copy(self):
        item = BeeGroupItem(
            box_color=self.box_color.getRgb(),
            locked=self.locked,
            title=self.title,
            title_align=self.title_align,
            band_scale=self.band_scale,
            header_color=(self.header_color.getRgb()
                          if self.header_color else None))
        item.setPos(self.pos())
        item.setZValue(self.zValue())
        item.setScale(self.scale())
        item.setRotation(self.rotation())
        if self.flip() == -1:
            item.do_flip()
        for child in self.bee_children():
            copy = child.create_copy()
            copy.setParentItem(item)
        item.fit_to_children()
        # The copy has to behave like a group, not like loose items
        item.set_children_interactive(False)
        copy_stamps(self, item)
        return item

    def add_to_mimedata(self, mimedata):
        # Nothing sensible to hand to other applications
        pass

    def text_for_other_programs(self):
        """Its title, over what it holds in the order it is read."""

        return passages(
            [self.title]
            + [child.text_for_other_programs()
               for child in in_reading_order(self.bee_children())])


class ImageCaptionEditor(QtWidgets.QGraphicsTextItem):
    """The line an image's caption is typed into, on the picture itself.

    The same idea as the one a group's title is written in; kept apart
    because the band it sits in is measured differently.
    """

    def __init__(self, item):
        super().__init__(item.caption, item)
        self.item = item
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextEditorInteraction)
        # No margin of its own: the band is measured to the width the
        # words are given, and Qt's four units on each side would have
        # them wrapping narrower than that and standing taller than the
        # band that was made for them
        self.document().setDocumentMargin(0)
        self.settling = False
        self.refresh()
        cursor = self.textCursor()
        cursor.select(QtGui.QTextCursor.SelectionType.Document)
        self.setTextCursor(cursor)
        # The band grows under the words as they are typed
        self.document().contentsChanged.connect(self.on_text_changed)

    def on_text_changed(self):
        if self.settling:
            return
        self.settling = True
        self.item.prepareGeometryChange()
        self.refresh()
        self.item.update()
        self.settling = False

    def refresh(self):
        item = self.item
        band = item.caption_rect()
        inset = item.caption_inset()
        self.setFont(item.caption_font())
        self.setDefaultTextColor(
            readable_grey(item.visible_caption_color()))
        self.setTextWidth(max(1.0, band.width() - 2 * inset))
        option = self.document().defaultTextOption()
        option.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        # Between words, like the drawn caption. Qt's own default for a
        # document breaks inside a word when it has to, which had a
        # long one looking right while it was typed and losing its
        # beginning the moment the writing finished.
        option.setWrapMode(QtGui.QTextOption.WrapMode.WordWrap)
        self.document().setDefaultTextOption(option)
        # From the top of the band, not centred on it: the band is
        # built to fit these words, so there is nothing to centre in.
        # On a picture seen mirrored, mirrored back with the band, so
        # the words being typed read too; see caption_turn.
        turn = item.caption_turn()
        self.setTransform(QtGui.QTransform(
            turn.m11(), turn.m12(), turn.m21(), turn.m22(), 0, 0))
        self.setPos(turn.map(
            QtCore.QPointF(band.x() + inset, band.y() + inset)))

    def paint(self, painter, option, widget):
        super().paint(painter, option, widget)
        # The web addresses underlined as they are typed, as they are
        # once the caption is written
        metrics = QtGui.QFontMetricsF(self.font())
        pen = QtGui.QPen(self.defaultTextColor(), metrics.lineWidth())
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        painter.save()
        painter.setPen(pen)
        block = self.document().begin()
        while block.isValid():
            layout = block.layout()
            origin = layout.position()
            for start, end, _ in web_addresses(block.text()):
                for number in range(layout.lineCount()):
                    line = layout.lineAt(number)
                    first = max(start, line.textStart())
                    last = min(end, line.textStart() + line.textLength())
                    if first >= last:
                        continue
                    y = (origin.y() + line.y() + line.ascent()
                         + metrics.underlinePos())
                    painter.drawLine(QtCore.QLineF(
                        origin.x() + line.cursorToX(first)[0], y,
                        origin.x() + line.cursorToX(last)[0], y))
            block = block.next()
        painter.restore()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.item.exit_caption_edit_mode()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.item.exit_caption_edit_mode(commit=False)
            event.accept()
            return
        if paste_plain_words(self, event):
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.item.exit_caption_edit_mode()


def paste_plain_words(editor, event):
    """Paste into a title or a caption: the words alone, on one line.

    A band is drawn in its own font, at its own size, from plain words;
    Qt's paste brought the copied formatting along, so the words being
    typed showed at the size and in the face they were copied in, until
    the writing was done. And a band is one line: lines copied together
    come in side by side. Returns whether the key was answered.
    """

    if not event.matches(QtGui.QKeySequence.StandardKey.Paste):
        return False
    words = ' '.join(QtWidgets.QApplication.clipboard().text().split())
    cursor = editor.textCursor()
    cursor.insertText(words)
    editor.setTextCursor(cursor)
    event.accept()
    return True


class TitleEditor(QtWidgets.QGraphicsTextItem):
    """The line a title is typed into, on the item it belongs to.

    Not saved and not selectable: it exists only while a title is being
    written, and what it is for is handing its words to the item.
    """

    def __init__(self, item):
        super().__init__(item.title, item)
        self.item = item
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextEditorInteraction)
        # No margin of its own: the band is measured to the width the
        # words are given, and Qt's four units on each side would have
        # them wrapping narrower and standing taller than the band
        self.document().setDocumentMargin(0)
        self.refresh()
        cursor = self.textCursor()
        cursor.select(QtGui.QTextCursor.SelectionType.Document)
        self.setTextCursor(cursor)

    def refresh(self):
        """Sit in the band, in the band's own font and colour."""

        item = self.item
        band = item.header_rect()
        inset = item.title_inset()
        shrink = self.shrink_for(item.title_size())
        # Laid out at a size the font engine can manage and scaled up to
        # make the difference. Past about ten thousand point Qt gives up
        # -- GetTextMetrics fails, the line height comes back as nothing
        # and the words came out on one line, overflowing the band and
        # cut off at both ends. The painted title already does this; the
        # line being typed into has to do it too, or writing a title on
        # a large group means writing into a mess.
        self.setScale(1 / shrink)
        self.setFont(item.title_font_of_size(item.title_size() * shrink))
        self.setDefaultTextColor(
            readable_grey(item.visible_header_color()))
        self.setTextWidth(max(1.0, (band.width() - 2 * inset) * shrink))
        option = self.document().defaultTextOption()
        option.setAlignment(item.title_text_alignment())
        self.document().setDefaultTextOption(option)
        # From the top of the band, not centred in it: the band is
        # built to fit these words, so there is nothing to centre
        self.setPos(band.x() + inset, band.y() + inset)

    @staticmethod
    def shrink_for(size):
        """What the letters have to be multiplied by to be laid out."""

        if size <= SAFE_FONT_SIZE or size <= 0:
            return 1
        return SAFE_FONT_SIZE / size

    def band_height(self):
        """How tall the line being typed is, in the item's own units."""

        return self.boundingRect().height() * self.scale()

    def keyPressEvent(self, event):
        # A title is one line: Enter finishes it rather than starting a
        # second one. Escape throws the change away.
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.item.exit_title_edit_mode()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.item.exit_title_edit_mode(commit=False)
            event.accept()
            return
        if paste_plain_words(self, event):
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        # Clicking away finishes the title, the way clicking away from
        # a note finishes the note
        self.item.exit_title_edit_mode()


class PinnableMixin:
    """What fastens an item to the window: a note, or a picture."""

    # Pinned notes and pictures: fastened to the window rather than to
    # the board, so that a to-do list, or the picture of a link, stays in
    # sight wherever the board is moved and however far it is zoomed.
    # It is still an item on the board -- boxes, numbers, formatting,
    # captions, undo all work as on any other -- that ignores the zoom
    # and is put back in its place in the tab of pinned notes whenever
    # the board moves under it; see BeeGraphicsView.place_pinned_notes.
    # What it keeps, saved with the board:
    #   order      its place in the order the tab is laid out in
    #   after      the place of the note it stands to the right of, or
    #              None at the left of the tab
    #   board_scale
    #              the size it had on the board, to go back to unpinned
    #   minimized  whether it is folded away to a small label
    #   corner, offset
    #              where it was last shown, for the versions before the
    #              tab, which placed each pinned note on its own
    #   width      a picture only: how wide it is shown, in pixels, once
    #              made bigger or smaller with the size buttons

    # Above everything on the board
    PINNED_Z = 2.0 ** 40

    # Set before anything can give the item a place in the stack
    pin = None
    # The part of it the tab shows, in its own coordinates, while the tab
    # is too tall for the window and scrolled; None when all of it shows.
    # See BeeGraphicsView.clip_pinned_note.
    pin_clip = None

    @property
    def is_pinned(self):
        return self.pin is not None

    def set_pin_clip(self, clip):
        """Show only this part of the item, and take the mouse only there.

        Qt's own clipping to the shape does both, and leaves the picture
        it keeps of the item as it is: the clip is laid over that picture
        as it is drawn, so scrolling the tab does not draw the item again.
        """

        old = self.pin_clip
        if clip is None and old is None:
            return
        if (clip is not None and old is not None
                and all(abs(a - b) < 0.01 for a, b in zip(
                    clip.getRect(), old.getRect()))):
            return
        self.pin_clip = None if clip is None else QtCore.QRectF(clip)
        flags = QtWidgets.QGraphicsItem.GraphicsItemFlag
        self.setFlag(flags.ItemClipsToShape, clip is not None)
        self.setFlag(flags.ItemClipsChildrenToShape, clip is not None)
        scene = self.scene()
        if scene is not None:
            scene.update(self.sceneBoundingRect())

    @contextlib.contextmanager
    def board_kept_still(self):
        """Leave the board where it is through what Qt does to an item
        pinned to the window.

        Qt's text item scrolls the board to bring the cursor being
        written at into sight, working out where the cursor is as if the
        note were on the board. A pinned note follows the window, so the
        board moving never brings the cursor any nearer: with the note's
        top scrolled up out of the window, the board slid away at every
        key. The tab scrolls instead; see
        BeeGraphicsView.keep_pinned_cursor_in_sight.
        """

        scene = self.scene()
        bars = []
        for view in (scene.views() if scene is not None else []):
            for bar in (view.horizontalScrollBar(), view.verticalScrollBar()):
                bars.append((bar, bar.value()))
        try:
            yield
        finally:
            for bar, value in bars:
                if bar.value() != value:
                    bar.setValue(value)

    def clipped_to_pins(self, path):
        """A shape cut down to what the tab of pinned notes shows of it."""

        if self.pin is None or self.pin_clip is None:
            return path
        seen = QtGui.QPainterPath()
        seen.addRect(self.pin_clip)
        return path.intersected(seen)

    @property
    def is_minimized(self):
        return self.pin is not None and bool(self.pin.get('minimized'))

    def pin_save_data(self):
        """What a file keeps of the pin; nothing for an item on the board.

        Read by nothing before 10.8: a version that does not know it
        shows the item on the board, where it was last seen. Its place
        in the tab of pinned notes, the item it stands beside, and
        whether it is folded away; and, for the versions before the tab,
        which placed each note on its own, where it was last shown. The
        versions that know only the place show the notes one under
        another, in that order. Pictures are pinned since 15.8: a
        version before that shows a pinned picture on the board.
        """

        if self.pin is None:
            return {}
        after = self.pin.get('after')
        data = {
            'order': int(self.pin.get('order') or 0),
            'after': after if isinstance(after, int) else None,
            # The size it had on the board, to go back to
            'board_scale': self.pin.get('board_scale'),
            'minimized': bool(self.pin.get('minimized')),
            'corner': list(self.pin.get('corner', [0, 0])),
            'offset': list(self.pin.get('offset', [16, 16]))}
        if self.pin.get('width'):
            data['width'] = self.pin['width']
        return {'pin': data}

    def set_pin(self, pin):
        """Fasten the note to the window, or back to the board with None.

        Only what it is: where it goes is up to the view, which knows
        the window.
        """

        self.prepareGeometryChange()
        if not pin:
            # Back on the board, all of it in sight
            self.set_pin_clip(None)
        self.pin = dict(pin) if pin else None
        flags = QtWidgets.QGraphicsItem.GraphicsItemFlag
        self.setFlag(flags.ItemIgnoresTransformations, self.pin is not None)
        if self.pin is not None:
            self.setZValue(self.PINNED_Z)
            self.join_pinned_notes()
        self.show_or_fold_away()

    def join_pinned_notes(self):
        scene = self.scene()
        if scene is not None and hasattr(scene, 'note_pinned'):
            scene.note_pinned(self)

    def set_minimized(self, minimized):
        """Fold a pinned note away to its label, or open it out again."""

        if self.pin is None:
            return
        self.pin['minimized'] = bool(minimized)
        self.show_or_fold_away()

    def show_or_fold_away(self):
        folded = self.is_minimized
        if folded:
            if getattr(self, 'edit_mode', False):
                self.exit_edit_mode()
            self.setSelected(False)
        self.setVisible(not folded)

    def setZValue(self, value):
        if self.pin is not None:
            # Always on top, and left out of the board's reckoning of how
            # high things go: otherwise the next item brought to the
            # front would be put above it. One being dragged goes over
            # the other pinned notes as well, on its way to its new place.
            QtWidgets.QGraphicsItem.setZValue(
                self, self.PINNED_Z + (1 if self.being_dragged() else 0))
            return
        super().setZValue(value)

    def being_dragged(self):
        scene = self.scene()
        return any(item is self
                   for item, _ in getattr(scene, 'dragged_z', None) or [])

    def screen_rect(self, view):
        """Where the item is in the window, in the window's pixels.

        All of it: a note's box and the title band standing on top of
        it, a picture and the caption hanging under it; see pin_rect.
        """

        return self.deviceTransform(view.viewportTransform()).mapRect(
            self.pin_rect())

    def board_transform(self):
        """How a pinned note's own points land on the board, as seen now.

        None for a note on the board. A pinned note ignores the zoom, so
        Qt's own mapping to the board leaves the zoom out: fine for Qt,
        which only asks with the view in hand, but wrong for everything
        here that asks where on the board something is -- where a click
        landed in it, where its bar goes, what a search should look at.
        """

        if self.pin is None or self.scene() is None:
            return None
        views = self.scene().views()
        if not views:
            return None
        viewport = views[0].viewportTransform()
        to_board, invertible = viewport.inverted()
        if not invertible:
            return None
        return self.deviceTransform(viewport) * to_board

    @staticmethod
    def map_with(transform, *args):
        """Map a point, rectangle, polygon or path, as Qt's own do."""

        if len(args) == 2:
            return transform.map(QtCore.QPointF(*args))
        [what] = args
        if isinstance(what, (QtCore.QRectF, QtCore.QRect)):
            return transform.map(QtGui.QPolygonF(QtCore.QRectF(what)))
        return transform.map(what)

    def mapToScene(self, *args):
        transform = self.board_transform()
        if transform is None:
            return super().mapToScene(*args)
        return self.map_with(transform, *args)

    def mapFromScene(self, *args):
        transform = self.board_transform()
        if transform is None:
            return super().mapFromScene(*args)
        inverse, _ = transform.inverted()
        return self.map_with(inverse, *args)

    def sceneBoundingRect(self):
        transform = self.board_transform()
        if transform is None:
            return super().sceneBoundingRect()
        return transform.mapRect(self.boundingRect())

    def itemChange(self, change, value):
        changes = QtWidgets.QGraphicsItem.GraphicsItemChange
        if change == changes.ItemSceneHasChanged and self.pin is not None:
            self.join_pinned_notes()
        return super().itemChange(change, value)


@register_item
class BeePixmapItem(PinnableMixin, BandTextMixin, BeeItemMixin,
                    QtWidgets.QGraphicsPixmapItem):
    """Class for images added by the user."""

    TYPE = 'pixmap'
    CROP_HANDLE_SIZE = 15

    # The contour drawn round the image. Its width is in item
    # coordinates, like a drawing's line width, so it grows and shrinks
    # with the image instead of staying a fixed number of screen pixels.
    # The default and the limit are fractions of the shorter side, so a
    # contour looks the same on a thumbnail and on a photograph.
    DEFAULT_OUTLINE_COLOR = (235, 235, 235, 255)
    OUTLINE_DEFAULT_FRACTION = 0.02
    OUTLINE_MAX_FRACTION = 0.25
    OUTLINE_MIN_WIDTH = 0.5

    # The caption along the bottom edge. Sized from the picture's width,
    # which the band does not change, and measured against the cropped
    # picture rather than the whole file, so a crop takes its caption
    # with it.
    CAPTION_FRACTION = 0.04
    CAPTION_MIN_SIZE = 7
    # Which way the caption is laid, for the way the picture is seen;
    # see caption_side_on_board. Here, not in __init__, because Qt tells
    # a picture it was turned while it is still being made.
    _caption_side = 0
    # As for a group's title: past this the font engine overflows and
    # the band works out to nothing
    CAPTION_MAX_SIZE = 8000
    CAPTION_PADDING_FRACTION = 0.35
    DEFAULT_CAPTION_COLOR = (52, 52, 52, 255)
    # Between words only. A word longer than the band runs off the end
    # of it rather than being taken apart, which is what a caption of
    # ordinary words wants and what one long run of letters gets for
    # asking.
    CAPTION_WRAP = Qt.TextFlag.TextWordWrap

    def __init__(self, image, filename=None, **kwargs):
        # Nothing is handed to Qt's own picture: it would keep the whole
        # picture open for as long as it is on the board, which is what
        # took a board of pictures into gigabytes. The picture is kept
        # here instead, and opened as far as it is seen; see imagecache.
        super().__init__()
        self.save_id = None
        self.init_dates()
        self.filename = filename
        self.image_key = imagecache.new_key()
        # Compressed, as a file keeps it, with what it is stored as
        self._encoded = None
        self._encoded_format = None
        # Or open, for a picture that has not been compressed yet
        self._source = None
        self._size = QtCore.QSize(0, 0)
        # The small copy drawn while nothing larger is open, and ready to
        # draw versions of it, made when first drawn
        self._thumbnail = QtGui.QImage()
        self._thumbnail_pixmap = None
        self._thumbnail_grey = None
        # The version of the picture last drawn, which the view keeps
        # open while the picture is in sight
        self.painted = None
        # Before the crop: setting the crop measures the contour against
        # what is left of the picture, and so needs these to exist
        self.outline_width = 0
        self.outline_color = QtGui.QColor(*self.DEFAULT_OUTLINE_COLOR)
        # An empty caption means no band at all
        self._caption = ''
        # Where its lines break, kept with what they were worked out
        # for; see caption_breaks
        self._caption_breaks = None
        # The height of one line and of the words, kept with what they
        # were measured for; see caption_text_height
        self._caption_line = None
        self._caption_height = None
        # How big the picture is to Qt, kept till it changes; see
        # boundingRect
        self._bounds = None
        # The icon of the site a link's picture came from, shown in its
        # corner; null for any other picture
        self._link_icon = QtGui.QImage()
        self._link_icon_pixmap = None
        # A link's picture shown as a card, and what its page is called;
        # see shows_card
        self._link_card = False
        self.link_title = ''
        # How wide the card's band is, for its height; see card_band_rect
        self.card_band_ratio = self.CARD_BAND_RATIO
        self.caption_color = QtGui.QColor(*self.DEFAULT_CAPTION_COLOR)
        self.caption_editing = False
        self.caption_editor = None
        self.set_source_image(image)
        logger.trace(f'Initialized {self}')
        self.is_image = True
        self.crop_mode = False
        self.init_selectable()
        self.grayscale = False

    @classmethod
    def create_from_data(self, **kwargs):
        item = kwargs.pop('item')
        data = kwargs.pop('data', {})
        item.filename = item.filename or data.get('filename')
        if data.get('page'):
            item.show_page(data['page'])
        if 'crop' in data:
            item.crop = QtCore.QRectF(*data['crop'])
        item.setOpacity(data.get('opacity', 1))
        item.grayscale = data.get('grayscale', False)
        item.outline_width = data.get('outline_width', 0)
        color = data.get('outline_color')
        if color:
            item.outline_color = QtGui.QColor(*color)
        item.caption = data.get('caption', '')
        item.band_scale = data.get('band_scale', 1)
        if isinstance(data.get('pin'), dict):
            item.set_pin(data['pin'])
        if data.get('link_icon'):
            item.link_icon = QtGui.QImage.fromData(
                QtCore.QByteArray.fromBase64(data['link_icon'].encode()))
        item.link_title = data.get('link_title') or ''
        item.link_card = bool(data.get('link_card'))
        try:
            band = float(data.get('link_card_band') or item.CARD_BAND_RATIO)
        except (TypeError, ValueError):
            band = item.CARD_BAND_RATIO
        item.set_card_band_ratio(band)
        color = data.get('caption_color')
        if color:
            item.caption_color = QtGui.QColor(*color)
        return item

    def __str__(self):
        size = self.image_size()
        return (f'Image "{self.filename}" {size.width()} x {size.height()}')

    def get_default_name(self):
        if self.link_title:
            return self.link_title
        if self.filename:
            return os.path.basename(self.filename)
        return 'Image'

    @property
    def crop(self):
        return self._crop

    @crop.setter
    def crop(self, value):
        logger.trace(f'Setting crop for {self} to {value}')
        self.prepareGeometryChange()
        self._crop = value
        # A contour frames the picture, so it is measured against the
        # picture. Cropping a photograph down to a stamp used to leave
        # the frame at its old thickness, which then swallowed what was
        # left of the image.
        if self.outline_width:
            self.outline_width = min(self.outline_width,
                                     self.max_outline_width())
        self.update()

    @property
    def grayscale(self):
        return self._grayscale

    @grayscale.setter
    def grayscale(self, value):
        logger.trace(f'Setting grayscale for {self} to {value}')
        self._grayscale = value
        # Using the grayscale image format to convert to grayscale loses
        # an image's transparency, which comes out an ugly black. So the
        # picture is drawn over the canvas colour instead, which only
        # shows where it overlaps other pictures -- as long as the canvas
        # colour is itself grey. See imagecache.in_grey.
        #
        # Alternatives, with their own issues: setAlphaChannel on the
        # grey picture, which needs an alpha channel nothing gives
        # cleanly; a QGraphicsColorizeEffect, which turns the selection
        # outline and handles grey too; going through every pixel by
        # hand, which is slow.
        #
        # The grey version used to be made at once, as a second copy of
        # the whole picture held for as long as the picture was on the
        # board. It is made now for each size the picture is opened at.
        self.update()

    def grey_background(self):
        """What a picture turned grey is drawn over."""

        return QtGui.QColor(*COLORS['Scene:Canvas'])

    def sample_color_at(self, pos):
        """The colour under the eyedropper, as the picture is shown.

        Read from the version of the picture on screen, which is what
        the eye is picking from, rather than opening all of it to read
        one pixel on every move of the mouse.
        """

        pixmap = self.drawn_pixmap()
        size = self.image_size()
        if pixmap.isNull() or size.isEmpty():
            return None
        ipos = self.mapFromScene(pos)
        x = int(ipos.x() * pixmap.width() / size.width())
        y = int(ipos.y() * pixmap.height() / size.height())
        color = pixmap.toImage().pixelColor(x, y)
        if color.alpha():
            return color

    def bounding_rect_unselected(self):
        if self.crop_mode:
            # The whole picture, with the half pixel Qt's own picture
            # item leaves round it
            return self.whole_rect().adjusted(-0.5, -0.5, 0.5, 0.5)
        elif self.shows_card():
            # The card is the item: chosen, sized and lined up whole
            return self.card_rect()
        else:
            return self.crop

    def whole_rect(self):
        """The whole picture, uncropped, in its own coordinates."""

        size = self.image_size()
        return QtCore.QRectF(0, 0, size.width(), size.height())

    # Pinned to the window: see PinnableMixin

    # How wide a picture pinned to the window is shown, in pixels, until
    # it is made bigger or smaller with the size buttons; and the
    # narrowest and widest those take it
    PINNED_WIDTH = 240
    PINNED_MIN_WIDTH = 80
    PINNED_MAX_WIDTH = 1200

    def pin_rect(self):
        """What of the picture is laid out in the tab: what is left of
        it after the crop, and the caption hanging under it."""

        if self.shows_card():
            return self.card_rect()
        rect = QtCore.QRectF(self.crop)
        if self.shows_caption():
            rect = rect.united(self.caption_area())
        return rect

    def pinned_width(self):
        try:
            width = float(self.pin.get('width') or 0) if self.pin else 0
        except (TypeError, ValueError):
            width = 0
        return width if width > 0 else self.PINNED_WIDTH

    def pin_label_text(self):
        """What its label says it is, folded away: a link's title, its
        caption -- the address, for a link's picture -- or its file's
        name."""

        if self.link_title:
            return self.link_title
        if self.caption.strip():
            return self.caption.strip().splitlines()[0]
        return self.get_default_name()

    def pin_label_color(self):
        return QtGui.QColor(self.caption_color if self.shows_caption()
                            else QtGui.QColor(*COLORS['Active:Base']))

    def pin_controls_place(self):
        """Its buttons go in the picture's top right corner, on a tile
        of the caption's colour so that they show on any picture."""

        rect = self.card_rect() if self.shows_card() else self.crop
        return QtCore.QRectF(rect), self.pin_label_color(), False

    def has_selection_handles(self):
        # Pinned, it keeps the width it is shown at and its angle: the
        # size buttons make it bigger or smaller
        return super().has_selection_handles() and self.pin is None

    def boundingRect(self):
        """Room for the contour on top of whatever else needs room.

        Only the painting bounds grow. The image's own rectangle stays
        what it was, so the selection box, the handles and the point a
        line fastens to all stay on the edge of the picture rather than
        stepping outward when a contour is put on.
        """

        # Qt asks a picture how big it is hundreds of times for every
        # frame drawn. Unless it is selected -- when its handles grow
        # and shrink with the zoom -- the answer only changes when Qt
        # is told it will, by prepareGeometryChange, so it is kept till
        # then; and with the contour it was worked out for, which is
        # also set straight, when a board is read or a picture copied.
        plain = not self.has_selection_outline()
        if plain:
            kept = self._bounds
            if kept is not None and kept[0] == self.outline_width:
                return QtCore.QRectF(kept[1])
        # The caption hangs below the picture rather than over it, so
        # there has to be room under it to paint in -- and the contour
        # goes round both, so its own margin is added after that
        height = self.caption_height()
        if self.caption_turn().m22() < 0:
            # Over it, on a picture seen upside down; see caption_turn
            rect = super().boundingRect().adjusted(0, -height, 0, 0)
        else:
            rect = super().boundingRect().adjusted(0, 0, 0, height)
        if self.outline_width:
            margin = self.outline_width / 2
            rect = rect.marginsAdded(
                QtCore.QMarginsF(margin, margin, margin, margin))
        if plain:
            self._bounds = (self.outline_width, QtCore.QRectF(rect))
        return rect

    @property
    def caption(self):
        return self._caption

    @caption.setter
    def caption(self, value):
        self.prepareGeometryChange()
        self._caption = value or ''
        self.update()

    def search_text(self):
        """What Find looks through: the caption along the bottom, and
        what a link's page is called."""

        return passages([self.link_title, self.caption])

    def text_for_other_programs(self):
        return passages([self.link_title, self.caption])

    def search_rect(self, query):
        band = (self.card_band_rect() if self.shows_card()
                else self.caption_area())
        return self.mapToScene(band).boundingRect()

    def search_line_height(self, query):
        if self.shows_card():
            line = (self.card_picture_rect().height()
                    * self.CARD_TITLE_FRACTION * 1.4)
            return line * scene_scale_of(self)
        return self.caption_line_height() * scene_scale_of(self)

    def shows_caption(self):
        """Whether there is a band to draw.

        A caption being written counts, even before the first letter:
        the band has to be there to type into. A card has none: its
        words are in the card.
        """

        return ((bool(self._caption) or self.caption_editing)
                and not self.shows_card())

    def caption_size(self):
        """How big the caption's letters are, for this picture.

        Measured against the crop, so a picture cut down to a corner
        gets a caption in proportion to what is left of it rather than
        to the file it came from.
        """

        return min(self.CAPTION_MAX_SIZE,
                   max(self.CAPTION_MIN_SIZE,
                       self.crop.width() * self.CAPTION_FRACTION
                       * self.band_scale))

    def band_text_changed(self):
        # The band hangs below the picture, so a taller one needs more
        # room to paint in
        self.prepareGeometryChange()
        self.update()
        if self.caption_editor is not None:
            self.caption_editor.refresh()

    def caption_font(self):
        """The interface font, plain.

        A caption is a note about a picture rather than a heading over
        one, so it does not take the weight or the face a group title
        does.
        """

        font = QtGui.QFont(QtWidgets.QApplication.font())
        font.setFamilies(reading.shown_families(font.family()))
        font.setPointSizeF(self.caption_size())
        # Left as the interface font has it. A group's title asks for
        # vertical hinting to stop it trembling as the board is zoomed;
        # a caption measured steady without it, and changing it here
        # puts the band and the line being typed into it out of step --
        # the band is measured from these metrics and the editor lays
        # the words out from its own.
        return font

    def caption_draft(self):
        """What the caption says right now, the editor included.

        So the band grows under the words as they are typed rather than
        only once the writing is finished.
        """

        if self.caption_editor is not None:
            return self.caption_editor.toPlainText()
        return self._caption

    def caption_line_height(self):
        # Asked for thousands of times a second -- Qt asks a picture how
        # big it is that often, and the band is part of that -- so kept
        # for the size it was measured at; see caption_text_height
        size = self.caption_size()
        kept = self._caption_line
        if kept is not None and kept[0] == size:
            return kept[1]
        line = QtGui.QFontMetricsF(self.caption_font()).height()
        # A band still has to have a height, whatever the font engine
        # made of a very large one
        line = line if line > 0 else size * 1.8
        self._caption_line = (size, line)
        return line

    def caption_text_width(self):
        """The room the words have across the picture."""

        return max(1.0, self.crop.width() - 2 * self.caption_inset())

    def caption_text_height(self):
        """How tall the words are once wrapped to that width.

        A caption too long for the picture wraps and the band grows
        down to hold it. Cutting it off with an ellipsis hid the very
        thing the caption was written to say.
        """

        line = self.caption_line_height()
        if self.caption_editor is not None:
            # Ask the editor rather than measuring the same words a
            # second way: the band has to hold exactly what it lays out
            return max(self.caption_editor.boundingRect().height(), line)
        text = self.caption_draft()
        if not text:
            return line
        # Measuring wrapped words is slow, and Qt asks how big a picture
        # is thousands of times a second: on the real board, measuring
        # the same captions over again took two and a half seconds of
        # every ten spent moving and zooming. The words, their size and
        # the room they have are all the answer depends on.
        key = (text, self.caption_size(), self.crop.width())
        kept = self._caption_height
        if kept is not None and kept[0] == key:
            return kept[1]
        metrics = QtGui.QFontMetricsF(self.caption_font())
        rect = metrics.boundingRect(
            QtCore.QRectF(0, 0, self.caption_text_width(), 0),
            int(Qt.AlignmentFlag.AlignHCenter | self.CAPTION_WRAP),
            text)
        height = max(rect.height(), line)
        self._caption_height = (key, height)
        return height

    def caption_height(self):
        if not self.shows_caption():
            return 0
        return self.caption_text_height() + 2 * self.caption_inset()

    def caption_rect(self):
        """The band along the bottom edge, hanging below the picture.

        As it is laid out, the words the right way round; where it is
        drawn on a picture seen mirrored is caption_area.
        """

        rect = self.crop
        return QtCore.QRectF(rect.x(), rect.bottom(),
                             rect.width(), self.caption_height())

    def caption_side_on_board(self):
        """Which way the caption has to be laid to read on the board.

        0 for a picture seen the right way round: the caption is under
        it, as written. A picture seen mirrored -- flipped itself, or in
        a group that is -- showed its caption mirrored as well, and one
        turned upside down -- flipped both ways, or turned past a
        quarter -- showed it upside down above it. Of the ways it can be
        laid, the one whose words are seen going left to right is
        taken. 1 is mirrored across: the band stays along the bottom
        edge and its words are mirrored back. -1 is mirrored upside
        down and 2 turned upside down: the band goes along the top
        edge, which is the one then seen at the bottom, and its words
        are turned back up.
        """

        t = self.sceneTransform()
        if t.m11() * t.m22() - t.m12() * t.m21() < 0:
            # Mirrored back across, the words run the way the picture's
            # own width does, backwards
            return 1 if t.m11() <= 1e-9 else -1
        # The picture's width seen going right to left
        return 2 if t.m11() < -1e-9 else 0

    def turned_on_board(self):
        """Lay the caption the way that reads, once the picture is seen
        another way round; see caption_side_on_board."""

        side = self.caption_side_on_board()
        if side == self._caption_side:
            return
        # Told before the band moves, as Qt wants: it finds the picture
        # by how big it was
        self.prepareGeometryChange()
        self._caption_side = side
        editor = getattr(self, 'caption_editor', None)
        if editor is not None:
            editor.refresh()
        self.update()

    def caption_turn(self):
        """From the band as laid out to where it is drawn on the picture.

        Nothing to do for a picture seen the right way round. For one
        seen mirrored, a mirror of its own through the middle of the
        picture, which undoes it; for one seen upside down, half a turn
        about the middle; see caption_side_on_board.
        """

        side = self._caption_side
        if side == 0:
            return QtGui.QTransform()
        middle = QtCore.QRectF(self.crop).center()
        x, y = 2 * middle.x(), 2 * middle.y()
        if side == 1:
            return QtGui.QTransform(-1, 0, 0, 1, x, 0)
        if side == -1:
            return QtGui.QTransform(1, 0, 0, -1, 0, y)
        return QtGui.QTransform(-1, 0, 0, -1, x, y)

    def caption_area(self):
        """Where the band is on the picture: under it, or over it on a
        picture seen upside down."""

        return self.caption_turn().mapRect(self.caption_rect())

    def caption_inset(self):
        """The gap kept round the words.

        Measured from one line rather than from the band, which now
        depends on how many lines there turn out to be.
        """

        return self.caption_line_height() * self.CAPTION_PADDING_FRACTION

    def caption_radius(self):
        """How round the band's bottom corners are.

        Proportional to the band, so it keeps its weight whatever size
        the picture is, with the usual floor for very small ones.
        """

        band = self.caption_rect()
        # From one line, not from the band: a caption that wrapped onto
        # four lines would otherwise be given corners to match
        return min(max(CORNER_RADIUS, self.caption_line_height() * 0.5),
                   band.height(), band.width() / 2)

    def framed_rect(self):
        """The picture and its caption together, the band on whichever
        edge it is drawn; see caption_turn."""

        if self.shows_card():
            return self.card_rect()
        return self.caption_turn().mapRect(self.framed_layout())

    def framed_layout(self):
        """The picture with the band under it, as laid out."""

        rect = QtCore.QRectF(self.crop)
        rect.setHeight(rect.height() + self.caption_height())
        return rect

    def rounded_bottom_path(self, rect):
        """A rectangle with its two bottom corners taken off.

        The top meets the picture square, the way the band under a
        group's title does at the other end.
        """

        radius = self.caption_radius() if self.shows_caption() else 0
        return half_rounded_path(rect, radius, top=False)

    def visible_caption_color(self):
        """The colour the band actually appears in."""

        canvas = QtGui.QColor(
            self.settings.valueOrDefault('View/canvas_color'))
        return blend_over(self.caption_color, canvas)

    def shape(self):
        """The picture, and the caption band hanging under it.

        So that the band can be clicked and double-clicked like part of
        the picture. Only the shape grows: the picture's own rectangle
        is what the handles, the sizing and a line joined to it all go
        by, and none of those should move because a caption was added.
        """

        path = super().shape()
        if self.shows_caption():
            path.addRect(self.caption_area())
        return self.clipped_to_pins(path)

    def paint_caption(self, painter):
        """Draw the caption band and the words in it."""

        if not self.shows_caption():
            return
        band = self.caption_rect()
        painter.save()
        # Drawn as laid out, and moved to where it reads; see
        # caption_turn
        painter.setTransform(self.caption_turn(), True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QBrush(self.caption_color))
        painter.drawPath(self.rounded_bottom_path(band))
        if self.caption_editing:
            # The words are the editor's while it is open
            painter.restore()
            return

        inset = self.caption_inset()
        room = band.adjusted(inset, inset, -inset, -inset)
        room, size = text_at_screen_size(painter, room, self.caption_size())
        if size < UNREADABLE_SIZE:
            # Nothing to read at this distance; see UNREADABLE_SIZE.
            # Twice: this painter is saved here and again in there
            painter.restore()
            painter.restore()
            return
        if size < READABLE_SIZE:
            # Too small to read: a bar for each line; see READABLE_SIZE
            paint_text_bars(painter, self.caption_bars(room, size),
                            readable_grey(self.visible_caption_color()))
            painter.restore()
            painter.restore()
            return
        painter.setPen(QtGui.QPen(
            readable_grey(self.visible_caption_color())))
        layout, places = self.caption_lines(room, size)
        for number, place in enumerate(places):
            layout.lineAt(number).draw(painter, place)
        painter.restore()
        painter.restore()

    def caption_bars(self, room, size):
        """A bar for each line of the caption, centred as the words are,
        for ``room`` and letters ``size`` big."""

        text = self.caption.replace('\n', chr(0x2028))
        breaks = self.caption_breaks(text)
        # Measured at the caption's own size, where the lines were
        # broken, and brought to this one
        measured = min(self.caption_size(), SAFE_FONT_SIZE)
        font = self.caption_font()
        font.setPointSizeF(measured)
        metrics = QtGui.QFontMetricsF(font)
        factor = size / measured
        height = metrics.height() * factor
        top = room.y() + (room.height() - height * len(breaks)) / 2
        bars = []
        for number, (start, length) in enumerate(breaks):
            words = text[start:start + length].rstrip()
            width = min(room.width(),
                        metrics.horizontalAdvance(words) * factor)
            bars.append(bar_for(QtCore.QRectF(
                room.x() + (room.width() - width) / 2,
                top + number * height, width, height)))
        return bars

    def caption_lines(self, room, size):
        """The caption laid out in ``room``, with letters ``size`` big.

        The way Qt's own drawText lays words out -- wrapped between
        words, each line centred, the lines together centred down the
        room -- which the band is measured by, but done here so that
        what drew the words can also say where each one is: the web
        addresses in it are underlined, and found under the mouse.
        Returns the layout, and where each of its lines is drawn from.
        """

        font = self.caption_font()
        font.setPointSizeF(size)
        # A new line pasted in stays one, as drawText has it, without
        # changing where anything is in the words
        text = self.caption.replace('\n', chr(0x2028))
        breaks = self.caption_breaks(text)
        layout = QtGui.QTextLayout(text, font)
        option = QtGui.QTextOption()
        option.setWrapMode(QtGui.QTextOption.WrapMode.WordWrap)
        layout.setTextOption(option)
        underline = QtGui.QTextCharFormat()
        underline.setFontUnderline(True)
        formats = []
        for start, end, _ in web_addresses(text):
            part = QtGui.QTextLayout.FormatRange()
            part.start = start
            part.length = end - start
            part.format = underline
            formats.append(part)
        layout.setFormats(formats)

        leading = QtGui.QFontMetricsF(font).leading()
        height = -leading
        layout.beginLayout()
        for start, length in breaks:
            line = layout.createLine()
            if not line.isValid():
                break
            # The words this line had at the caption's own size; see
            # caption_breaks
            line.setNumColumns(length)
            # On whole pixels, as drawText puts them
            height = math.ceil(height + leading)
            line.setPosition(QtCore.QPointF(0, height))
            height += line.height()
        layout.endLayout()

        top = room.y() + (room.height() - height) / 2
        places = []
        for number in range(layout.lineCount()):
            line = layout.lineAt(number)
            places.append(QtCore.QPointF(
                room.x() + (room.width() - line.horizontalAdvance()) / 2,
                top))
        return layout, places

    def caption_breaks(self, text):
        """Where each line of the caption starts, and how many letters
        it holds: (start, length) for each.

        Decided once, at the caption's own size in the picture's width,
        not at the size it is seen at. Letters at different sizes are
        not quite in proportion -- the screen snaps them to its pixels
        -- so wrapping at the size on screen moved words from line to
        line as the board was zoomed, and the same caption came out in
        four, five or six lines. The band is measured at this size too.
        """

        size = self.caption_size()
        width = self.caption_text_width()
        if size > SAFE_FONT_SIZE:
            # What the font engine can manage, the room scaled with it
            width *= SAFE_FONT_SIZE / size
            size = SAFE_FONT_SIZE
        key = (text, size, width)
        if self._caption_breaks is not None and (
                self._caption_breaks[0] == key):
            return self._caption_breaks[1]
        font = self.caption_font()
        font.setPointSizeF(size)
        layout = QtGui.QTextLayout(text, font)
        option = QtGui.QTextOption()
        option.setWrapMode(QtGui.QTextOption.WrapMode.WordWrap)
        layout.setTextOption(option)
        breaks = []
        layout.beginLayout()
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            breaks.append((line.textStart(), line.textLength()))
        layout.endLayout()
        self._caption_breaks = (key, breaks)
        return breaks

    def caption_url_at(self, pos):
        """The web address in the caption under this point, if any."""

        if self.shows_card():
            # Anywhere on the card: it stands for the link whole
            found = web_addresses(self._caption)
            if found and self.card_rect().contains(pos):
                return found[0][2]
            return None
        if (not self._caption or self.caption_editing
                or not web_addresses(self._caption)):
            return None
        # Back to where the words are laid out: a mirror, or half a
        # turn, is its own undo
        pos = self.caption_turn().map(pos)
        band = self.caption_rect()
        if not band.contains(pos):
            return None
        inset = self.caption_inset()
        room = band.adjusted(inset, inset, -inset, -inset)
        size = self.caption_size()
        # Laid out at a size the font engine can manage, and the point
        # brought down with it
        factor = min(1, SAFE_FONT_SIZE / size)
        room = QtCore.QRectF(room.x() * factor, room.y() * factor,
                             room.width() * factor, room.height() * factor)
        point = QtCore.QPointF(pos.x() * factor, pos.y() * factor)
        layout, places = self.caption_lines(room, size * factor)
        for number, place in enumerate(places):
            line = layout.lineAt(number)
            top = place.y() + line.y()
            if not top <= point.y() < top + line.height():
                continue
            across = point.x() - place.x()
            if not 0 <= across <= line.naturalTextWidth():
                return None
            index = line.xToCursor(
                across, QtGui.QTextLine.CursorPosition.CursorOnCharacter)
            for start, end, url in web_addresses(layout.text()):
                if start <= index < end:
                    return url
            return None
        return None

    def enter_caption_edit_mode(self):
        """Open the caption for writing, on the picture itself."""

        if self.shows_card():
            # Its words are the link's, not a caption's
            return
        if self.caption_editor is not None:
            self.caption_editor.setFocus()
            return
        logger.debug(f'Writing the caption of {self}')
        self.caption_editing = True
        self.prepareGeometryChange()
        self.caption_editor = ImageCaptionEditor(self)
        self.caption_editor.setFocus()
        scene = self.scene()
        if scene is not None:
            scene.caption_item = self
            for view in scene.views():
                view.reveal(self.mapRectToScene(self.caption_area()))
        self.update()

    def exit_caption_edit_mode(self, commit=True):
        """Take the words out of the editor and put the editor away."""

        editor = self.caption_editor
        if editor is None:
            return
        text = editor.toPlainText().strip()
        self.caption_editor = None
        scene = self.scene()
        if scene is not None:
            if scene.caption_item is self:
                scene.caption_item = None
            scene.removeItem(editor)
        self.caption_editing = False

        if commit and text != self.caption and scene is not None:
            scene.undo_stack.push(commands.ChangeCaption(
                [self], text, self.caption_color))
        else:
            self.prepareGeometryChange()
            self.update()

    def refresh_caption_editor(self):
        if self.caption_editor is not None:
            self.caption_editor.refresh()

    def default_outline_width(self):
        """How thick a contour starts out, for an image this size."""

        rect = self.crop
        return max(self.OUTLINE_MIN_WIDTH,
                   min(rect.width(), rect.height())
                   * self.OUTLINE_DEFAULT_FRACTION)

    def max_outline_width(self):
        """Past this the contour is eating the picture."""

        rect = self.crop
        return max(self.OUTLINE_MIN_WIDTH,
                   min(rect.width(), rect.height())
                   * self.OUTLINE_MAX_FRACTION)

    def set_outline_width(self, width):
        """Set how thick the contour is, in item coordinates."""

        self.prepareGeometryChange()
        if width <= 0:
            self.outline_width = 0
        else:
            self.outline_width = min(self.max_outline_width(),
                                     max(self.OUTLINE_MIN_WIDTH, width))
        self.update()

    def has_outline(self):
        return bool(self.outline_width)

    def get_extra_save_data(self):
        data = {'filename': self.filename,
                'opacity': self.opacity(),
                'grayscale': self.grayscale,
                'outline_width': self.outline_width,
                'outline_color': self.outline_color.getRgb(),
                'caption': self.caption,
                'caption_color': self.caption_color.getRgb(),
                'crop': [self.crop.topLeft().x(),
                         self.crop.topLeft().y(),
                         self.crop.width(),
                         self.crop.height()]}
        if self.page:
            # Read by nothing before 16.8, which shows the first page
            data['page'] = self.page
        data.update(self.band_scale_save_data())
        if not self.link_icon.isNull():
            # Small, so kept with the rest rather than as a picture of
            # its own; a version that knows nothing of it passes it by
            data['link_icon'] = image_to_base64_png(self.link_icon)
        # Both passed by in a version before 18.0, which shows the whole
        # picture with the address under it
        if self.link_title:
            data['link_title'] = self.link_title
        if self.link_card:
            data['link_card'] = True
        if self.card_band_ratio != self.CARD_BAND_RATIO:
            # Read by nothing before 18.1, which draws the usual width
            data['link_card_band'] = self.card_band_ratio
        data.update(self.pin_save_data())
        return data

    def get_filename_for_export(self, imgformat, save_id_default=None):
        save_id = self.save_id or save_id_default
        assert save_id is not None

        if self.filename:
            basename = os.path.splitext(os.path.basename(self.filename))[0]
            return f'{save_id:04}-{basename}.{imgformat}'
        else:
            return f'{save_id:04}.{imgformat}'

    def get_imgformat(self, img):
        """Determines the format for storing this image."""

        formt = self.settings.valueOrDefault('Items/image_storage_format')

        if formt == 'best':
            # Images with alpha channel and small images are stored as png
            if (img.hasAlphaChannel()
                    or (img.height() < 500 and img.width() < 500)):
                formt = 'png'
            else:
                formt = 'jpg'

        logger.debug(f'Found format {formt} for {self}')
        return formt

    def fit_scale_to(self, size):
        """The scale that fits this image inside the given size.

        Used when an image arrives on the board, so that a small one
        does not turn up too small to work with and a large one does
        not take over the window.
        """

        if not self.width or not self.height or size.isEmpty():
            return 1
        return min(size.width() / self.width, size.height() / self.height)

    def pixmap_to_bytes(self, apply_grayscale=False, apply_crop=False):
        """The picture compressed, as a file keeps it: (bytes, format).

        A picture already kept compressed, in the format it would be
        stored in now, is handed over as it is: saving it again needs no
        opening, and a photograph loses nothing to being compressed a
        second time. Anything else is opened whole and compressed, as it
        always was. Safe off the main thread, where saving happens.
        """

        encoded, fmt = self._encoded, self._encoded_format
        if (encoded is not None and not apply_crop
                and not (apply_grayscale and self.grayscale)
                and self.keeps_format(fmt)):
            if isinstance(encoded, imagecache.PdfPage):
                # The whole PDF, every page of it, as it came
                return (encoded.data, fmt)
            return (encoded, fmt)

        img = self.full_image()
        if apply_grayscale and self.grayscale:
            img = imagecache.in_grey(img, self.grey_background())
        if apply_crop:
            img = img.copy(self.crop.toRect())

        barray = QtCore.QByteArray()
        buffer = QtCore.QBuffer(barray)
        buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
        imgformat = self.get_imgformat(img)
        img.save(buffer, imgformat.upper(), quality=90)
        return (barray.data(), imgformat)

    def keeps_format(self, fmt):
        """Whether a picture stored as this would be stored the same now."""

        if fmt == 'pdf':
            # Kept as the PDF it is, whatever pictures are stored as
            return True
        wanted = self.settings.valueOrDefault('Items/image_storage_format')
        return fmt in ('png', 'jpg') and wanted in ('best', fmt)

    def stored_as(self, data, fmt):
        """The picture has been compressed into a file: keep that instead.

        A picture that came in open -- pasted, or dropped in -- is let
        go of once it is stored, and opened again from what was stored
        as it is needed, the way one read from a file is. The compressed
        picture is set first, so there is always one or the other.
        """

        if fmt == 'pdf':
            # Still showing the page it was showing
            data = imagecache.PdfPage(data, self.page, self.page_count())
        self._encoded = data
        self._encoded_format = fmt
        self._source = None

    def compress(self):
        """Compress an open picture now, rather than when first saved.

        For pictures coming in from files, which arrive on a thread of
        their own where the time it takes is not noticed.
        """

        if self._source is not None:
            self.stored_as(*self.pixmap_to_bytes())

    def setPixmap(self, pixmap):
        # Qt's own picture is left empty; see __init__
        self.set_source_image(pixmap.toImage())

    def pixmap(self):
        """The whole picture, opened at its full size.

        Opened on every call and not kept: most of what asks for it --
        copying to the clipboard, exporting -- asks once. Drawing never
        does; see picture_to_draw.
        """

        return QtGui.QPixmap.fromImage(self.full_image())

    def full_image(self):
        """The whole picture as an image. Safe off the main thread."""

        source = self._source
        if source is not None:
            return source
        if self._encoded is None:
            return QtGui.QImage()
        return imagecache.open_image(self._encoded)

    def image_at_most(self, side):
        """The picture opened no bigger than this on its longest side."""

        size = self.image_size()
        longest = max(size.width(), size.height())
        if longest <= side:
            return self.full_image()
        factor = side / longest
        wanted = QtCore.QSize(max(1, round(size.width() * factor)),
                              max(1, round(size.height() * factor)))
        source = self._source if self._source is not None else self._encoded
        return imagecache.open_image(source, wanted)

    def image_size(self):
        return QtCore.QSize(self._size)

    def is_null(self):
        return self._size.isEmpty()

    def set_source_image(self, image):
        """Show a picture that is open already, keeping it open.

        Until it is stored compressed: see stored_as.
        """

        had_picture = not self._size.isEmpty()
        if image.isNull():
            self._source = None
            self._thumbnail = QtGui.QImage()
        else:
            self._source = image
            self._thumbnail = imagecache.open_image(
                image, imagecache.thumbnail_size(image.size()))
        self._encoded = None
        self._encoded_format = None
        size = QtCore.QSize() if image.isNull() else image.size()
        self.picture_changed(had_picture, size)

    def set_encoded(self, data, fmt=None, small=None):
        """Show a picture from its compressed bytes, as a file keeps them.

        Only the small copy is opened now -- or handed over ready, as
        imagecache.small_copy made it, when it was opened beforehand. A
        picture that cannot be read is shown as no picture at all, which
        the file reader turns into an error item. Safe off the main
        thread, where files are read.
        """

        had_picture = not self._size.isEmpty()
        # A PDF is kept whole, and shows its first page; see show_page
        data = imagecache.as_source(bytes(data))
        size, thumbnail = small or imagecache.small_copy(data)
        if thumbnail.isNull():
            self._encoded = None
            self._encoded_format = None
            size = QtCore.QSize()
        else:
            self._encoded = data
            self._encoded_format = fmt or imagecache.image_format(data)
        self._source = None
        self._thumbnail = thumbnail
        self.picture_changed(had_picture, size)

    @property
    def pdf(self):
        """The page of a PDF the picture shows, if it is a PDF's."""

        if isinstance(self._encoded, imagecache.PdfPage):
            return self._encoded
        return None

    @property
    def page(self):
        """Which page of its PDF the picture shows, from nought."""

        pdf = self.pdf
        return pdf.page if pdf is not None else 0

    def page_count(self):
        """How many pages its PDF has: one, for any other picture."""

        pdf = self.pdf
        return pdf.count() if pdf is not None else 1

    def show_page(self, page):
        """Show another page of its PDF, in the same picture.

        Pages need not all be the same size: the picture takes on the
        size of the one it shows, at the same scale, so that a page
        turned sideways is as legible as the rest. A crop is kept from
        one page to another the same size, and let go otherwise.
        """

        pdf = self.pdf
        try:
            page = int(page)
        except (TypeError, ValueError):
            return
        if pdf is None:
            return
        page = max(0, min(page, pdf.count() - 1))
        if page == pdf.page:
            return
        crop = QtCore.QRectF(self.crop)
        before = self.image_size()
        shown = pdf.turned_to(page)
        size, thumbnail = imagecache.small_copy(shown)
        if thumbnail.isNull():
            return
        self._encoded = shown
        self._thumbnail = thumbnail
        self.picture_changed(True, size)
        if size == before:
            self.crop = crop
        self.update()

    def share_picture(self, other):
        """Show the same picture as another item, without a copy of it."""

        had_picture = not self._size.isEmpty()
        self._encoded = other._encoded
        self._encoded_format = other._encoded_format
        self._source = other._source
        self._thumbnail = other._thumbnail
        self.picture_changed(had_picture, other.image_size())

    def picture_changed(self, had_picture, size):
        """Take on a new size, and let go of anything opened of the old."""

        self.prepareGeometryChange()
        # No picture is nought by nought, as it was for Qt's own picture,
        # rather than the minus one Qt gives a size never set
        self._size = (QtCore.QSize(size) if size.isValid()
                      else QtCore.QSize(0, 0))
        self._thumbnail_pixmap = None
        self._thumbnail_grey = None
        self.painted = None
        # Worked out from the picture, so worked out again
        self.__dict__.pop('color_gamut', None)
        if had_picture:
            imagecache.forget(self.image_key)
        self.reset_crop()

    def pixmap_from_bytes(self, data, small=None):
        """Set the picture from a bytestring, as a file keeps it."""

        self.set_encoded(data, small=small)

    def create_copy(self):
        """The same picture, looking the same: everything a file keeps.

        Its caption, with its colour and size, its outline, a stretch,
        and what was sketched on it, which it carries the way a group
        carries what is inside it. The copy used to come without them.
        """

        item = BeePixmapItem(QtGui.QImage(), self.filename)
        item.copy_dates(self)
        # The same picture, compressed or open, rather than a second one
        item.share_picture(self)
        item.setPos(self.pos())
        if self.pin is None:
            item.setZValue(self.zValue())
            item.setScale(self.scale())
        else:
            # A copy of a pinned picture goes on the board, the size it
            # is seen at; and not above the pinned ones, where the
            # pinned picture's own place in the stack would put it
            views = self.scene().views() if self.scene() else []
            item.setScale(self.scale() / views[0].get_scale() if views
                          else self.scale())
        item.setRotation(self.rotation())
        item.setOpacity(self.opacity())
        item.grayscale = self.grayscale
        if self.stretch != (1, 1):
            item.set_stretch(*self.stretch)
        if self.flip() == -1:
            item.do_flip()
        item.crop = self.crop
        # After the crop, as when a file is opened: the outline is
        # measured against what is left of the picture
        item.outline_width = self.outline_width
        item.outline_color = QtGui.QColor(self.outline_color)
        item.caption = self.caption
        item.caption_color = QtGui.QColor(self.caption_color)
        item.band_scale = self.band_scale
        item.link_icon = self.link_icon
        item.link_title = self.link_title
        item.link_card = self.link_card
        item.card_band_ratio = self.card_band_ratio
        for child in self.childItems():
            if hasattr(child, 'save_id'):
                copy = child.create_copy()
                copy.setParentItem(item)
        return item

    @cached_property
    def color_gamut(self):
        logger.debug(f'Calculating color gamut for {self}')
        gamut = defaultdict(int)
        # Opened no bigger than what is looked at, rather than whole
        img = self.image_at_most(1000)
        # Don't evaluate every pixel for larger images:
        step = max(1, int(max(img.width(), img.height()) / 1000))
        logger.debug(f'Considering every {step}. row/column')

        # Not actually faster than solution below :(
        # ptr = img.bits()
        # size = img.sizeInBytes()
        # pixelsize = int(img.sizeInBytes() / img.width() / img.height())
        # ptr.setsize(size)
        # for pixel in batched(ptr, n=pixelsize):
        #     r, g, b, alpha = tuple(map(ord, pixel))
        #     if 5 < alpha and 5 < r < 250 and 5 < g < 250 and 5 < b < 250:
        #         # Only consider pixels that aren't close to
        #         # transparent, white or black
        #         rgb = QtGui.QColor(r, g, b)
        #         gamut[rgb.hue(), rgb.saturation()] += 1

        for i in range(0, img.width(), step):
            for j in range(0, img.height(), step):
                rgb = img.pixelColor(i, j)
                rgbtuple = (rgb.red(), rgb.blue(), rgb.green())
                if (5 < rgb.alpha()
                        and min(rgbtuple) < 250 and max(rgbtuple) > 5):
                    # Only consider pixels that aren't close to
                    # transparent, white or black
                    gamut[rgb.hue(), rgb.saturation()] += 1

        logger.debug(f'Got {len(gamut)} color gamut values')
        return gamut

    def add_to_mimedata(self, mimedata):
        mimedata.setImageData(self.full_image())

    def reset_crop(self):
        self.crop = self.whole_rect()

    @property
    def crop_handle_size(self):
        return self.fixed_length_for_viewport(self.CROP_HANDLE_SIZE)

    def crop_handle_topleft(self):
        topleft = self.crop_temp.topLeft()
        return QtCore.QRectF(
            topleft.x(),
            topleft.y(),
            self.crop_handle_size,
            self.crop_handle_size)

    def crop_handle_bottomleft(self):
        bottomleft = self.crop_temp.bottomLeft()
        return QtCore.QRectF(
            bottomleft.x(),
            bottomleft.y() - self.crop_handle_size,
            self.crop_handle_size,
            self.crop_handle_size)

    def crop_handle_bottomright(self):
        bottomright = self.crop_temp.bottomRight()
        return QtCore.QRectF(
            bottomright.x() - self.crop_handle_size,
            bottomright.y() - self.crop_handle_size,
            self.crop_handle_size,
            self.crop_handle_size)

    def crop_handle_topright(self):
        topright = self.crop_temp.topRight()
        return QtCore.QRectF(
            topright.x() - self.crop_handle_size,
            topright.y(),
            self.crop_handle_size,
            self.crop_handle_size)

    def crop_handles(self):
        return (self.crop_handle_topleft,
                self.crop_handle_bottomleft,
                self.crop_handle_bottomright,
                self.crop_handle_topright)

    def crop_edge_top(self):
        topleft = self.crop_temp.topLeft()
        return QtCore.QRectF(
            topleft.x() + self.crop_handle_size,
            topleft.y(),
            self.crop_temp.width() - 2 * self.crop_handle_size,
            self.crop_handle_size)

    def crop_edge_left(self):
        topleft = self.crop_temp.topLeft()
        return QtCore.QRectF(
            topleft.x(),
            topleft.y() + self.crop_handle_size,
            self.crop_handle_size,
            self.crop_temp.height() - 2 * self.crop_handle_size)

    def crop_edge_bottom(self):
        bottomleft = self.crop_temp.bottomLeft()
        return QtCore.QRectF(
            bottomleft.x() + self.crop_handle_size,
            bottomleft.y() - self.crop_handle_size,
            self.crop_temp.width() - 2 * self.crop_handle_size,
            self.crop_handle_size)

    def crop_edge_right(self):
        topright = self.crop_temp.topRight()
        return QtCore.QRectF(
            topright.x() - self.crop_handle_size,
            topright.y() + self.crop_handle_size,
            self.crop_handle_size,
            self.crop_temp.height() - 2 * self.crop_handle_size)

    def crop_edges(self):
        return (self.crop_edge_top,
                self.crop_edge_left,
                self.crop_edge_bottom,
                self.crop_edge_right)

    def get_crop_handle_cursor(self, handle):
        """Gets the crop cursor for the given handle."""

        is_topleft_or_bottomright = handle in (
            self.crop_handle_topleft, self.crop_handle_bottomright)
        return self.get_diag_cursor(is_topleft_or_bottomright)

    def get_crop_edge_cursor(self, edge):
        """Gets the crop edge cursor for the given edge."""

        top_or_bottom = edge in (
            self.crop_edge_top, self.crop_edge_bottom)
        sideways = (45 < self.rotation() < 135
                    or 225 < self.rotation() < 315)

        if top_or_bottom is sideways:
            return Qt.CursorShape.SizeHorCursor
        else:
            return Qt.CursorShape.SizeVerCursor

    def draw_crop_rect(self, painter, rect):
        """Paint a dotted rectangle for the cropping UI."""
        pen = QtGui.QPen(QtGui.QColor(255, 255, 255))
        pen.setWidth(2)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawRect(rect)
        pen.setColor(QtGui.QColor(0, 0, 0))
        pen.setStyle(Qt.PenStyle.DotLine)
        painter.setPen(pen)
        painter.drawRect(rect)

    def drawing_scale(self, painter):
        """How many pixels on screen one of the picture's pixels takes.

        Along whichever of its sides is drawn larger, so that a picture
        stretched one way is not drawn blurry that way; and in the
        screen's own pixels, which on a high-resolution screen are more
        than the window's.
        """

        try:
            transform = painter.combinedTransform()
            scale = max(math.hypot(float(transform.m11()),
                                   float(transform.m12())),
                        math.hypot(float(transform.m21()),
                                   float(transform.m22())))
            scale *= float(painter.device().devicePixelRatioF())
        except (AttributeError, TypeError, ValueError):
            return 1.0
        return scale if scale > 0 else 1.0

    def thumbnail_pixmap(self, grey):
        """The small copy, ready to draw, grey if the picture is."""

        if self._thumbnail_pixmap is None:
            self._thumbnail_pixmap = QtGui.QPixmap.fromImage(self._thumbnail)
        if not grey:
            return self._thumbnail_pixmap
        if self._thumbnail_grey is None:
            self._thumbnail_grey = QtGui.QPixmap.fromImage(
                imagecache.in_grey(self._thumbnail, self.grey_background()))
        return self._thumbnail_grey

    def picture_to_draw(self, painter, exact=False):
        """The version of the picture to draw now.

        The small copy while that is enough for the size it is drawn at.
        Past that, the picture halved as many times as the size allows,
        opened in the background -- the largest version already open, or
        the small copy, standing in until it arrives -- or straight away
        when ``exact``.
        """

        size = self._size
        if size.isEmpty():
            return QtGui.QPixmap()
        grey = self.grayscale
        small = self.thumbnail_pixmap(grey)
        scale = self.drawing_scale(painter)
        if (small.size() == size
                or small.width() >= size.width() * scale):
            self.painted = None
            return small

        level = imagecache.level_for(scale)
        name = (self.image_key, level, grey)
        store = imagecache.opened_pictures()
        pixmap = store.get(name)
        if pixmap is None:
            source = self._source
            if source is None:
                source = self._encoded
            background = self.grey_background() if grey else None
            wanted = imagecache.level_size(size, level)
            if exact:
                pixmap = store.open_now(name, source, wanted, background)
            else:
                store.ask_for(self, name, source, wanted, background)
                pixmap = store.best(self.image_key, grey)
        self.painted = name
        if pixmap is None or pixmap.isNull():
            return small
        return pixmap

    def drawn_pixmap(self):
        """The version of the picture last drawn, or the small copy."""

        if self.painted is not None:
            pixmap = imagecache.opened(self.painted)
            if pixmap is not None:
                return pixmap
        return self.thumbnail_pixmap(self.grayscale)

    def paint(self, painter, option, widget):
        if abs(painter.combinedTransform().m11()) < 2:
            # We want image smoothing, but only for images where we
            # are not zoomed in a lot. This is to ensure that for
            # example icons and pixel sprites can be viewed correctly.
            painter.setRenderHint(painter.RenderHint.SmoothPixmapTransform)

        # Straight away for a picture of the board -- an export, a file's
        # thumbnail -- which has no later frame to wait for; in the
        # background for the window, which does
        picture = self.picture_to_draw(painter, exact=widget is None)
        whole = self.whole_rect()
        if self.crop_mode:
            self.paint_debug(painter, option, widget)

            # Darken image outside of cropped area
            painter.drawPixmap(whole, picture, QtCore.QRectF(picture.rect()))
            path = QtGui.QPainterPath()
            path.addRect(whole)
            path.addRect(self.crop_temp)
            color = QtGui.QColor(0, 0, 0)
            color.setAlpha(100)
            painter.setBrush(QtGui.QBrush(color))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPath(path)
            painter.setBrush(QtGui.QBrush())

            for handle in self.crop_handles():
                self.draw_crop_rect(painter, handle())
            self.draw_crop_rect(painter, self.crop_temp)
        elif self.shows_card():
            self.paint_card(painter, picture)
            self.paint_outline(painter)
            self.paint_selectable(painter, option, widget)
        else:
            # The crop, in the pixels of whichever version is drawn
            fx = picture.width() / whole.width() if whole.width() else 1
            fy = picture.height() / whole.height() if whole.height() else 1
            crop = self.crop
            source = QtCore.QRectF(crop.x() * fx, crop.y() * fy,
                                   crop.width() * fx, crop.height() * fy)
            painter.drawPixmap(crop, picture, source)
            self.paint_link_icon(painter)
            if not getattr(self.scene(), 'drawing_afresh', False):
                # On screen only: an exported picture is the page itself
                self.paint_page_badge(painter)
            # The caption first: a contour is centred on the edge it
            # follows, and the band drawn over it swallowed the inner
            # half, leaving the frame half as thick along the caption
            # as it was along the picture
            self.paint_caption(painter)
            self.paint_outline(painter)
            self.paint_selectable(painter, option, widget)

    # The site's icon in the top left corner of a link's picture: a share
    # of the picture's shorter side, set in from the corner, on a white
    # tile so that a dark icon still shows on a dark picture
    LINK_ICON_FRACTION = 0.12
    LINK_ICON_INSET_FRACTION = 0.035
    LINK_ICON_PADDING_FRACTION = 0.14
    # The largest the icon is kept at: it is shown small
    LINK_ICON_KEPT = 128

    @property
    def link_icon(self):
        return self._link_icon

    @link_icon.setter
    def link_icon(self, image):
        image = QtGui.QImage(image) if image is not None else QtGui.QImage()
        if not image.isNull() and max(image.width(),
                                      image.height()) > self.LINK_ICON_KEPT:
            image = image.scaled(
                self.LINK_ICON_KEPT, self.LINK_ICON_KEPT,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
        self._link_icon = image
        self._link_icon_pixmap = None
        self.update()

    def link_icon_rect(self, stretch=(1, 1), flip=1):
        """Where the white tile goes, in a space with the stretch and the
        flip taken off, so that the icon keeps its shape and is never
        mirrored. None when the picture has no icon."""

        if self._link_icon.isNull():
            return None
        across, down = stretch
        crop = QtCore.QRectF(
            QtCore.QPointF(self.crop.left() * across * flip,
                           self.crop.top() * down),
            QtCore.QPointF(self.crop.right() * across * flip,
                           self.crop.bottom() * down)).normalized()
        side = min(crop.width(), crop.height())
        size = side * self.LINK_ICON_FRACTION
        inset = side * self.LINK_ICON_INSET_FRACTION
        return QtCore.QRectF(crop.left() + inset, crop.top() + inset,
                             size, size)

    def paint_link_icon(self, painter):
        across, down = self.stretch
        flip = self.flip()
        tile = self.link_icon_rect((across, down), flip)
        if tile is None or across <= 0 or down <= 0:
            return
        painter.save()
        painter.scale(flip / across, 1 / down)
        self.paint_link_icon_tile(painter, tile)
        painter.restore()

    def paint_link_icon_tile(self, painter, tile):
        """The site's icon on its white tile, filling ``tile``."""

        if self._link_icon_pixmap is None:
            self._link_icon_pixmap = QtGui.QPixmap.fromImage(self._link_icon)
        painter.save()
        painter.setRenderHint(
            QtGui.QPainter.RenderHint.SmoothPixmapTransform)
        # A faint edge, so that the tile still shows on a white picture
        edge = QtGui.QPen(QtGui.QColor(0, 0, 0, 45), tile.width() * 0.03)
        painter.setPen(edge)
        painter.setBrush(QtGui.QColor(255, 255, 255))
        radius = tile.width() * 0.22
        painter.drawRoundedRect(tile, radius, radius)
        padding = tile.width() * self.LINK_ICON_PADDING_FRACTION
        room = tile.adjusted(padding, padding, -padding, -padding)
        icon = self._link_icon_pixmap
        # Its own proportions, in the middle of the tile
        fit = min(room.width() / icon.width(), room.height() / icon.height())
        drawn = QtCore.QRectF(0, 0, icon.width() * fit, icon.height() * fit)
        drawn.moveCenter(room.center())
        painter.drawPixmap(drawn, icon, QtCore.QRectF(icon.rect()))
        painter.restore()

    # A link shown as a card (18.0): the square in the middle of its
    # picture, and a band beside it with what the page is called and
    # where it is, as a list of saved links shows them. The band is so
    # many times as wide as the card is tall, so that cards the same
    # height are the same width and line up into a list; the words are a
    # share of the height, so a card made bigger reads the same.
    # Dragging a side makes the band wider or narrower, between these,
    # and leaves the picture square (18.1).
    CARD_BAND_RATIO = 3.2
    CARD_BAND_MIN = 1.5
    CARD_BAND_MAX = 12
    CARD_RADIUS_FRACTION = 0.07
    CARD_PADDING_FRACTION = 0.14
    CARD_TITLE_FRACTION = 0.115
    CARD_ADDRESS_FRACTION = 0.092
    CARD_TITLE_LINES = 2
    # How strong the address is, against the title
    CARD_ADDRESS_ALPHA = 0.7

    @property
    def link_card(self):
        return self._link_card

    @link_card.setter
    def link_card(self, value):
        self.prepareGeometryChange()
        self._link_card = bool(value)
        self.update()

    def shows_card(self):
        """Whether the picture is shown as a card. Not while it is being
        cropped: the crop is chosen on the whole picture."""

        return self._link_card and not self.crop_mode

    def card_picture_rect(self):
        """The part of the picture on the card: the square in the middle
        of what the crop leaves, where it is in the picture. So the card
        starts where its picture is, and cropping chooses what it shows.
        """

        crop = self.crop
        side = min(crop.width(), crop.height())
        return QtCore.QRectF(crop.center().x() - side / 2,
                             crop.center().y() - side / 2, side, side)

    def card_band_rect(self):
        """The band beside the picture, for the words."""

        square = self.card_picture_rect()
        return QtCore.QRectF(square.right(), square.top(),
                             square.width() * self.card_band_ratio,
                             square.height())

    def set_card_band_ratio(self, ratio):
        self.prepareGeometryChange()
        self.card_band_ratio = min(self.CARD_BAND_MAX,
                                   max(self.CARD_BAND_MIN, ratio))
        self.update()

    def reflows_text(self):
        """A card's sides make room for its words, as a note's do: the
        band grows, and the picture stays square. Stretching pulled the
        picture out of shape along with it."""

        return self.shows_card()

    def wrap_width(self):
        return self.card_rect().width()

    def set_wrap_width(self, width):
        """Make the card this wide, in item coordinates, with the room
        going to the band."""

        side = self.card_picture_rect().width()
        if side > 0:
            self.set_card_band_ratio((width - side) / side)

    def card_rect(self):
        """The whole card: the picture and the band."""

        return self.card_picture_rect().united(self.card_band_rect())

    def card_radius(self):
        return self.card_picture_rect().height() * self.CARD_RADIUS_FRACTION

    def card_title(self):
        """What the card is called: the page's title, or the site's name
        when the page gave none, or failing that the address."""

        return (self.link_title or link_preview.site_name(self.caption)
                or link_preview.short_address(self.caption))

    def paint_card(self, painter, picture):
        """Draw the link as a card: the band in the caption's colour,
        and the picture's square over its left end, rounded only on the
        outside."""

        square = self.card_picture_rect()
        radius = self.card_radius()
        painter.save()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        # Under the picture too: two edges meeting side by side leave the
        # canvas showing faintly through the seam
        painter.setBrush(QtGui.QBrush(self.caption_color))
        painter.drawRoundedRect(self.card_rect(), radius, radius)
        whole = self.whole_rect()
        if (not picture.isNull() and not square.isEmpty()
                and whole.width() and whole.height()):
            # The picture laid over the item's own coordinates, whichever
            # version of it is drawn, so that the square shows the part
            # of it that is there
            brush = QtGui.QBrush(picture)
            brush.setTransform(QtGui.QTransform.fromScale(
                whole.width() / picture.width(),
                whole.height() / picture.height()))
            painter.setBrush(brush)
            rounded = QtGui.QPainterPath()
            rounded.addRoundedRect(square, radius, radius)
            inner = QtGui.QPainterPath()
            inner.addRect(square.adjusted(square.width() / 2, 0, 0, 0))
            painter.drawPath(rounded.united(inner))
        painter.restore()
        self.paint_card_words(painter)

    def paint_card_words(self, painter):
        """The title and the address, upright and unstretched however
        the card is flipped or pulled, as the site's icon is."""

        across, down = self.stretch
        if across <= 0 or down <= 0:
            return
        flip = self.flip()
        band = self.card_band_rect()
        band = QtCore.QRectF(
            QtCore.QPointF(band.left() * across * flip, band.top() * down),
            QtCore.QPointF(band.right() * across * flip,
                           band.bottom() * down)).normalized()
        height = band.height()
        if height <= 0:
            return
        painter.save()
        painter.scale(flip / across, 1 / down)
        padding = height * self.CARD_PADDING_FRACTION
        room = band.adjusted(padding, padding, -padding, -padding)
        title_size = height * self.CARD_TITLE_FRACTION
        room, size = text_at_screen_size(painter, room, title_size)
        address_size = height * self.CARD_ADDRESS_FRACTION * size / title_size
        seen = size_on_screen(painter, size)
        if seen < UNREADABLE_SIZE or room.width() <= 0:
            # Twice: this painter is saved here and again in there
            painter.restore()
            painter.restore()
            return
        color = readable_grey(self.visible_caption_color())
        lines, icon = self.card_lines(room, size, address_size)
        if seen < READABLE_SIZE:
            # Too small to read; see READABLE_SIZE
            paint_text_bars(painter, [bar_for(rect) for rect, *_ in lines],
                            color)
            painter.restore()
            painter.restore()
            return
        if icon is not None:
            self.paint_link_icon_tile(painter, icon)
        for rect, words, font, strength in lines:
            shade = QtGui.QColor(color)
            shade.setAlphaF(strength)
            painter.setPen(shade)
            painter.setFont(font)
            painter.drawText(
                rect, Qt.AlignmentFlag.AlignLeft
                | Qt.AlignmentFlag.AlignVCenter, words)
        painter.restore()
        painter.restore()

    def card_lines(self, room, title_size, address_size):
        """Where the card's words go in ``room``: the title on up to two
        lines, cut short with an ellipsis if it runs on, and the address
        on one line under it, after the site's icon. Returns (rect,
        words, font, strength) for each line, and the icon's tile or
        None. The lines together are centred down the room.
        """

        title_font = QtGui.QFont(QtWidgets.QApplication.font())
        title_font.setPointSizeF(title_size)
        title_font.setWeight(QtGui.QFont.Weight.DemiBold)
        address_font = QtGui.QFont(QtWidgets.QApplication.font())
        address_font.setPointSizeF(address_size)
        title_metrics = QtGui.QFontMetricsF(title_font)
        address_metrics = QtGui.QFontMetricsF(address_font)
        width = room.width()

        title = self.card_title()
        layout = QtGui.QTextLayout(title, title_font)
        option = QtGui.QTextOption()
        option.setWrapMode(
            QtGui.QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        spans = []
        layout.beginLayout()
        while len(spans) < self.CARD_TITLE_LINES:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            spans.append((line.textStart(), line.textLength()))
        layout.endLayout()
        titles = [title[start:start + length].strip()
                  for start, length in spans]
        if spans and sum(spans[-1]) < len(title):
            # More than fits: the last line runs on into an ellipsis
            titles[-1] = title_metrics.elidedText(
                title[spans[-1][0]:].strip(), Qt.TextElideMode.ElideRight,
                width)

        title_line = title_metrics.height()
        address_line = address_metrics.height()
        gap = address_line * 0.4
        total = len(titles) * title_line + gap + address_line
        top = room.top() + max(0, (room.height() - total) / 2)
        lines = []
        for number, words in enumerate(titles):
            lines.append((QtCore.QRectF(room.left(),
                                        top + number * title_line,
                                        width, title_line),
                          words, title_font, 1.0))
        top += len(titles) * title_line + gap
        left = room.left()
        icon = None
        if not self._link_icon.isNull():
            side = address_line * 1.1
            icon = QtCore.QRectF(left, top + (address_line - side) / 2,
                                 side, side)
            left += side + address_line * 0.4
        address = address_metrics.elidedText(
            link_preview.short_address(self.caption),
            Qt.TextElideMode.ElideRight, max(0, room.right() - left))
        lines.append((QtCore.QRectF(left, top, max(0, room.right() - left),
                                    address_line),
                      address, address_font, self.CARD_ADDRESS_ALPHA))
        return lines, icon

    # Which page of a PDF of several is shown, in the bottom right corner
    # of the picture: always in sight, so that a PDF can be told from a
    # picture of its first page without choosing it. The same size on
    # screen at any zoom, like the buttons, set in from the corner; and
    # left out where the picture is drawn too small to carry it.
    PAGE_BADGE_FONT_PX = 11
    PAGE_BADGE_PADDING = (7, 3)
    PAGE_BADGE_INSET = 6
    PAGE_BADGE_ROOM = 3

    def page_badge_text(self):
        return f'{self.page + 1} / {self.page_count()}'

    def page_badge_rect(self, transform, font):
        """Where the badge goes on screen, given how the picture is
        drawn there; None when it is not shown.

        Worked out on screen rather than on the picture, so that its
        words stay upright and the right way round on a picture turned
        or flipped: set in from wherever the picture's bottom right
        corner has gone, towards the middle.
        """

        if self.page_count() < 2:
            return None
        crop = QtCore.QRectF(self.crop)
        corner = transform.map(crop.bottomRight())
        middle = transform.map(crop.center())
        drawn = transform.mapRect(crop)
        metrics = QtGui.QFontMetricsF(font)
        across, down = self.PAGE_BADGE_PADDING
        width = metrics.horizontalAdvance(self.page_badge_text()) + 2 * across
        height = metrics.height() + 2 * down
        if (drawn.width() < width * self.PAGE_BADGE_ROOM
                or drawn.height() < height * self.PAGE_BADGE_ROOM):
            return None
        inset = self.PAGE_BADGE_INSET
        towards_x = 1 if middle.x() >= corner.x() else -1
        towards_y = 1 if middle.y() >= corner.y() else -1
        x = corner.x() + towards_x * inset
        y = corner.y() + towards_y * inset
        return QtCore.QRectF(min(x, x + towards_x * width),
                             min(y, y + towards_y * height),
                             width, height)

    def paint_page_badge(self, painter):
        if self.page_count() < 2:
            return
        font = QtGui.QFont(painter.font())
        font.setPixelSize(self.PAGE_BADGE_FONT_PX)
        transform = painter.worldTransform()
        rect = self.page_badge_rect(transform, font)
        if rect is None:
            return
        painter.save()
        # Drawn on screen, where its size is measured
        painter.resetTransform()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QColor(0, 0, 0, 160))
        radius = rect.height() / 2
        painter.drawRoundedRect(rect, radius, radius)
        painter.setFont(font)
        painter.setPen(QtGui.QColor(255, 255, 255))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter,
                         self.page_badge_text())
        painter.restore()

    def paint_outline(self, painter):
        """Draw the contour, sitting astride the edge of the picture.

        Not inset: a thick contour drawn inside would cover the outer
        band of the image, which is the part a frame is meant to set
        off rather than hide.
        """

        if not self.outline_width:
            return
        # A contour goes round the picture and its caption together:
        # a frame that stopped above the words would leave them hanging
        # outside it. Round a card, as the card is rounded.
        if self.shows_card():
            path = QtGui.QPainterPath()
            radius = self.card_radius()
            path.addRoundedRect(self.card_rect(), radius, radius)
        else:
            # Rounded at the band's end, wherever the band is drawn
            path = self.caption_turn().map(
                self.rounded_bottom_path(self.framed_layout()))
        # A stretched picture keeps an even contour; see even_stroke
        stretch = self.even_stroke(painter)
        if stretch is not None:
            path = QtGui.QTransform.fromScale(*stretch).map(path)

        pen = QtGui.QPen(self.outline_color)
        pen.setWidthF(self.outline_width)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(pen)
        painter.setBrush(QtGui.QBrush())
        painter.drawPath(path)
        if stretch is not None:
            painter.restore()

    def enter_crop_mode(self):
        logger.debug(f'Entering crop mode on {self}')
        self.prepareGeometryChange()
        self.crop_mode = True
        self.crop_temp = QtCore.QRectF(self.crop)
        self.crop_mode_move = None
        self.crop_mode_event_start = None
        self.grabKeyboard()
        self.update()
        self.scene().crop_item = self

    def exit_crop_mode(self, confirm):
        logger.debug(f'Exiting crop mode with {confirm} on {self}')
        if confirm and self.crop != self.crop_temp:
            self.scene().undo_stack.push(
                commands.CropItem(self, self.crop_temp))
        self.prepareGeometryChange()
        self.crop_mode = False
        self.crop_temp = None
        self.crop_mode_move = None
        self.crop_mode_event_start = None
        self.ungrabKeyboard()
        self.update()
        self.scene().crop_item = None

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.exit_crop_mode(confirm=True)
        elif event.key() == Qt.Key.Key_Escape:
            self.exit_crop_mode(confirm=False)
        else:
            super().keyPressEvent(event)

    def hoverMoveEvent(self, event):
        if not self.crop_mode:
            return super().hoverMoveEvent(event)

        for handle in self.crop_handles():
            if handle().contains(event.pos()):
                self.set_cursor(self.get_crop_handle_cursor(handle))
                return
        for edge in self.crop_edges():
            if edge().contains(event.pos()):
                self.set_cursor(self.get_crop_edge_cursor(edge))
                return
        self.unset_cursor()

    def mousePressEvent(self, event):
        # Each press starts afresh: the letting go of one that opened a
        # web address can go to the browser instead
        self.press_answered = False
        if (not self.crop_mode
                and event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() == Qt.KeyboardModifier.ControlModifier):
            # A web address in the caption opens as one in a note does
            url = self.caption_url_at(event.pos())
            if url:
                logger.debug(f'Opening url: {url}')
                QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))
                self.press_answered = True
                event.accept()
                return
        if not self.crop_mode:
            return super().mousePressEvent(event)

        event.accept()
        for handle in self.crop_handles():
            # Click into a handle?
            if handle().contains(event.pos()):
                self.crop_mode_event_start = event.pos()
                self.crop_mode_move = handle
                return
        for edge in self.crop_edges():
            # Click into an edge handle?
            if edge().contains(event.pos()):
                self.crop_mode_event_start = event.pos()
                self.crop_mode_move = edge
                return
        # Click not in handle, end cropping mode:
        self.exit_crop_mode(
            confirm=self.crop_temp.contains(event.pos()))

    def ensure_point_within_crop_bounds(self, point, handle):
        """Returns the point, or the nearest point within the pixmap."""

        if handle == self.crop_handle_topleft:
            topleft = QtCore.QPointF(0, 0)
            bottomright = self.crop_temp.bottomRight()
        if handle == self.crop_handle_bottomleft:
            topleft = QtCore.QPointF(0, self.crop_temp.top())
            bottomright = QtCore.QPointF(
                self.crop_temp.right(), self.image_size().height())
        if handle == self.crop_handle_bottomright:
            topleft = self.crop_temp.topLeft()
            bottomright = QtCore.QPointF(
                self.image_size().width(), self.image_size().height())
        if handle == self.crop_handle_topright:
            topleft = QtCore.QPointF(self.crop_temp.left(), 0)
            bottomright = QtCore.QPointF(
                self.image_size().width(), self.crop_temp.bottom())
        if handle == self.crop_edge_top:
            topleft = QtCore.QPointF(0, 0)
            bottomright = QtCore.QPointF(
                self.image_size().width(), self.crop_temp.bottom())
        if handle == self.crop_edge_bottom:
            topleft = QtCore.QPointF(0, self.crop_temp.top())
            bottomright = QtCore.QPointF(
                self.image_size().width(), self.image_size().height())
        if handle == self.crop_edge_left:
            topleft = QtCore.QPointF(0, 0)
            bottomright = QtCore.QPointF(
                self.crop_temp.right(), self.image_size().height())
        if handle == self.crop_edge_right:
            topleft = QtCore.QPointF(self.crop_temp.left(), 0)
            bottomright = QtCore.QPointF(
                self.image_size().width(), self.image_size().height())

        point.setX(min(bottomright.x(), max(topleft.x(), point.x())))
        point.setY(min(bottomright.y(), max(topleft.y(), point.y())))

        return point

    def mouseMoveEvent(self, event):
        if self.crop_mode and self.crop_mode_event_start:
            diff = event.pos() - self.crop_mode_event_start
            if self.crop_mode_move == self.crop_handle_topleft:
                new = self.ensure_point_within_crop_bounds(
                    self.crop_temp.topLeft() + diff, self.crop_mode_move)
                self.crop_temp.setTopLeft(new)
            if self.crop_mode_move == self.crop_handle_bottomleft:
                new = self.ensure_point_within_crop_bounds(
                    self.crop_temp.bottomLeft() + diff, self.crop_mode_move)
                self.crop_temp.setBottomLeft(new)
            if self.crop_mode_move == self.crop_handle_bottomright:
                new = self.ensure_point_within_crop_bounds(
                    self.crop_temp.bottomRight() + diff, self.crop_mode_move)
                self.crop_temp.setBottomRight(new)
            if self.crop_mode_move == self.crop_handle_topright:
                new = self.ensure_point_within_crop_bounds(
                    self.crop_temp.topRight() + diff, self.crop_mode_move)
                self.crop_temp.setTopRight(new)
            if self.crop_mode_move == self.crop_edge_top:
                new = self.ensure_point_within_crop_bounds(
                    self.crop_temp.topLeft() + diff, self.crop_mode_move)
                self.crop_temp.setTop(new.y())
            if self.crop_mode_move == self.crop_edge_left:
                new = self.ensure_point_within_crop_bounds(
                    self.crop_temp.topLeft() + diff, self.crop_mode_move)
                self.crop_temp.setLeft(new.x())
            if self.crop_mode_move == self.crop_edge_bottom:
                new = self.ensure_point_within_crop_bounds(
                    self.crop_temp.bottomLeft() + diff, self.crop_mode_move)
                self.crop_temp.setBottom(new.y())
            if self.crop_mode_move == self.crop_edge_right:
                new = self.ensure_point_within_crop_bounds(
                    self.crop_temp.topRight() + diff, self.crop_mode_move)
                self.crop_temp.setRight(new.x())
            self.update()
            self.crop_mode_event_start = event.pos()
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.crop_mode:
            self.crop_mode_move = None
            self.crop_mode_event_start = None
            event.accept()
        else:
            super().mouseReleaseEvent(event)


@register_item
class BeeTextItem(PinnableMixin, TitleBandMixin, BeeItemMixin,
                  QtWidgets.QGraphicsTextItem):
    """Class for text added by the user."""

    TYPE = 'text'

    # The box's rounded corners, as a fraction of the height one line of
    # its largest text would give the box. A third is what the corners
    # have always been, so notes look unchanged.
    CORNER_RADIUS_FRACTION = 1 / 3

    # The gap between the text and the edge of its box, as a fraction of
    # the height of a line. Qt's own margin is a fixed four pixels,
    # which is this fraction of a line at the default text size: making
    # the text bigger then left the gap where it was, so the text crept
    # towards the edge. Scaling the item scales the gap by itself, and
    # this makes the toolbar behave the same way.
    TEXT_MARGIN_FRACTION = 4 / 15

    # Lists, the way Word makes them: a dash and a space typed at the
    # start of a line turn it into a list item, marked with a dash.
    LIST_START = '- '
    LIST_MARKER = '–'
    # How far each level of a list pushes its lines along, and the gap
    # between a dash and the words after it, as fractions of the height
    # of a line
    LIST_INDENT_FRACTION = 1.5
    LIST_MARKER_GAP_FRACTION = 0.35
    # The lists drawn with a dash. Numbered ones keep their numbers.
    LIST_BULLETS = (QtGui.QTextListFormat.Style.ListDisc,
                    QtGui.QTextListFormat.Style.ListCircle,
                    QtGui.QTextListFormat.Style.ListSquare)

    # A task list: a list whose lines carry a box to tick off. The box
    # is drawn where the dash would go, and its size and the weight of
    # its lines are fractions of the height of a line, so it grows with
    # the words beside it.
    TASK_BOX_FRACTION = 0.56
    TASK_BOX_PEN_FRACTION = 0.07
    # How much larger than the box the area that answers a click is
    TASK_BOX_REACH = 1.5
    # The grip a task is dragged up and down the list by, the dots it is
    # drawn with, and the gap between a task's number and its words --
    # all fractions of the height of a line
    TASK_GRIP_FRACTION = 0.42
    TASK_GRIP_DOT_FRACTION = 0.085
    TASK_NUMBER_GAP_FRACTION = 0.3
    # The strip at the foot of a note holding the finished tasks, and
    # the arrow on it, both as fractions of the height of a line
    DONE_BAR_FRACTION = 1.5
    DONE_ARROW_FRACTION = 0.3

    # The box drawn behind text by default: fully opaque, so text stays
    # readable whatever is behind it
    DEFAULT_BOX_COLOR = (0, 0, 0, 255)

    # Plain URL detection for ctrl+click. Trailing punctuation is
    # stripped afterwards, since it is usually sentence punctuation
    # rather than part of the address.
    URL_RE = re.compile(r'(?:https?://|www\.)\S+', re.IGNORECASE)
    URL_TRAILING_CHARS = '.,;:!?)]}\'"'

    # How much larger than the note's own text its title is. A note has
    # a type size of its own, unlike a group, so the heading is measured
    # against that rather than against the width -- a wide one-line note
    # would otherwise be given a heading fit for a poster.
    TITLE_SIZE_FRACTION = 1.15

    def __init__(self, text=None, html=None, box_color=None,
                 text_width=None, title=None, header_color=None,
                 title_align=None, title_size=None, tasks_collapsed=None,
                 tasks_numbered=None, lines_spaced=None, pin=None,
                 mail=None, **kwargs):
        super().__init__(text or "Text")
        # The email the note was made of, if it was: how to open it
        # again; see mail_drop
        self.mail = mail if isinstance(mail, dict) else None
        self.save_id = None
        self.init_dates()
        # What the note's lines hold, counted once for each change of
        # them; see census
        self._census = None
        self._document = self.document()
        self.document().contentsChanged.connect(self.forget_census)
        self.document().documentLayout().update.connect(self.draw_afresh)
        # Fastened to the window rather than to the board; see set_pin.
        # Set before anything can give the note a place in the stack.
        self.pin = None
        self.placing = False
        logger.trace(f'Initialized {self}')
        self.is_image = False
        self.init_selectable()
        # Before anything can ask how big the note is: an empty title
        # means no band, and a note that looks as it always did
        self.init_title(title, header_color, title_align)
        # A heading keeps the size it was given. Measuring it against
        # the words underneath meant that making one of them bigger
        # moved the band as well, which is not what was asked for.
        # None on a note written before this, which then takes the size
        # it used to be drawn at.
        self._title_size = title_size
        self.is_editable = True
        self.edit_mode = False
        # Wrap at whole words only. Qt's default also breaks inside a
        # word when one does not fit, which is never what is wanted in a
        # note: a word too long for the box hangs over the edge instead.
        option = self.document().defaultTextOption()
        option.setWrapMode(QtGui.QTextOption.WrapMode.WordWrap)
        self.document().setDefaultTextOption(option)
        if text_width:
            self.set_wrap_width(text_width)
        # Setting the box colour also picks the text colour to go with it
        self.box_color = QtGui.QColor(*(box_color or self.DEFAULT_BOX_COLOR))
        self.setFont(self.get_text_font())
        self.table_drag = None
        # Whether the press being answered was answered by the note
        # itself -- a box ticked off, the strip of finished tasks opened,
        # a web address opened -- and so is not the start of dragging
        # the note about
        self.press_answered = False
        # Finished tasks are kept out of sight until they are asked for,
        # the way they are in Google Keep. Set before any text arrives:
        # putting text in is what hides them.
        self.tasks_collapsed = True if tasks_collapsed is None else (
            bool(tasks_collapsed))
        # Whether the tasks still to do carry a number, 1 to however
        # many, in the order they stand in
        self.tasks_numbered = bool(tasks_numbered)
        # The task under the mouse, whose grip shows, and the one being
        # dragged by it -- both kept as where its line starts
        self.hovered_task = None
        self.task_drag = None
        # Where each task ticked off stood among those still to do, by
        # its words, so that putting it back puts it back there
        self.task_places = {}
        # Whatever changes the text can change how big it is, so the
        # margin is kept up to date from one place rather than from
        # every caller that might resize a word
        self.document().contentsChanged.connect(self.update_document_margin)
        if html:
            # Rich text takes precedence over the plain text version,
            # which is only kept for compatibility with BeeRef
            self.setHtml(html)
            # Stored text carries its own colours, which have to
            # follow the box it now sits in
            self.refresh_text_colors()
        if lines_spaced:
            # Saved by the one version that spaced whole notes only
            self.space_lines(self.all_lines(), True)
        self.update_document_margin()
        if self._title and not self._title_size:
            # A note titled before headings kept a size of their own:
            # fixed here at what it has been being drawn at, so it
            # opens looking the way it did and then stays put
            self._title_size = self.title_size_from_text()
        if pin:
            self.set_pin(pin)
        self.follow_reading_font()

    def follow_reading_font(self):
        """Draw the words with word starts in bold, or not, as the View
        menu has it; see reading.py. Says whether anything changed."""

        return reading.follow(self.document(), editing=self.edit_mode)

    def toHtml(self):
        # Kept naming the font the words were written in, whichever one
        # they are drawn in: this is what is saved, undone and copied
        return reading.stored_html(super().toHtml())

    def get_text_font(self):
        """The font new text is written in: the interface font.

        The bundled Ranade used to be forced on every note. It is one
        of two choices now, so nothing is forced -- including on notes
        written before, which keep whatever they were written in.
        """

        font = self.font()
        # Vertical hinting, not full. Full hinting snaps each letter's
        # width to a whole pixel, and it does not snap them all by the
        # same amount: in "minimum" at 9pt an m gains two thirds of a
        # pixel while an i gains a tenth, so the spacing within a word
        # comes out uneven -- and the canvas then magnifies that as it
        # is zoomed. Hinting only vertically keeps the crispness along
        # the baseline that small text wants, and leaves the widths
        # alone.
        font.setHintingPreference(
            QtGui.QFont.HintingPreference.PreferVerticalHinting)
        return font

    def font_families(self):
        """The two fonts text can be written in.

        The interface font, and the bundled one. The bundled one is
        ``None`` when the font files could not be loaded.
        """

        return QtWidgets.QApplication.font().family(), BeeAssets().font_family

    def uses_bundled_font(self):
        """Whether the selection, or the whole text, is in Ranade."""

        _, bundled = self.font_families()
        if not bundled:
            return False
        cursor = self.textCursor()
        if not cursor.hasSelection():
            cursor.select(QtGui.QTextCursor.SelectionType.Document)
        return cursor.charFormat().font().family() == bundled

    def apply_font_family(self, family):
        charformat = QtGui.QTextCharFormat()
        charformat.setFontFamilies(reading.shown_families(family))
        self.apply_char_format(charformat)

    @classmethod
    def create_from_data(cls, **kwargs):
        data = kwargs.get('data', {})
        item = cls(**data)
        return item

    def __str__(self):
        txt = self.toPlainText()[:40]
        return (f'Text "{txt}"')

    def get_default_name(self):
        text = self.toPlainText().strip().splitlines()
        if not text:
            return 'Text'
        return text[0][:40]

    @property
    def box_color(self):
        return self._box_color

    @box_color.setter
    def box_color(self, value):
        logger.trace(f'Setting box colour for {self} to {value.name()}')
        self._box_color = value
        self.setDefaultTextColor(readable_grey(self.visible_box_color()))
        self.update()

    def visible_box_color(self):
        """The box colour as it actually appears.

        A translucent box lets the canvas show through, so that is what
        the text has to be readable against.
        """

        canvas = QtGui.QColor(
            self.settings.valueOrDefault('View/canvas_color'))
        return blend_over(self.box_color, canvas)

    def get_extra_save_data(self):
        # 'text' is the plain text version, which BeeRef (and older
        # versions of this fork) will read; 'html' holds the formatting
        # and is ignored by anything that doesn't know about it.
        data = {'text': self.toPlainText(),
                'html': self.toHtml(),
                'box_color': self.box_color.getRgb()}
        if self.has_tasks() and not self.tasks_collapsed:
            # Only when it differs from how a note opens, so a note
            # without tasks saves exactly as it did before
            data['tasks_collapsed'] = False
        if self.has_tasks() and self.tasks_numbered:
            data['tasks_numbered'] = True
        data.update(self.title_save_data())
        if self._title_size:
            data['title_size'] = self._title_size
        if self.textWidth() > 0:
            # Only stored once the box has been given a width to wrap
            # at, so untouched text items save exactly as before
            data['text_width'] = self.textWidth()
        data.update(self.pin_save_data())
        if self.mail:
            data['mail'] = self.mail
        return data

    def contains(self, point):
        return self.boundingRect().contains(point)

    def text_line_height(self):
        """The height of a line of the box's largest text.

        In item coordinates, like everything else drawn here, so it
        already carries the item's own scale: text made bigger with the
        toolbar and text made bigger by dragging a corner both end up
        with the same size on the canvas, and so does anything measured
        against this.
        """

        font = QtGui.QFont(self.font())
        largest = self.largest_point_size()
        if largest > 0:
            font.setPointSizeF(largest)
        return QtGui.QFontMetricsF(font).height()

    def largest_point_size(self):
        """The size of the biggest text in the note, in points.

        Zero when nothing was ever sized, which means the note is being
        drawn at its own font's size.
        """

        return self.census()['largest']

    def census(self):
        """What the note's lines hold: the ones with a box to tick, the
        ticked and unticked among them, and the biggest letters.

        Asked for dozens of times in every frame, by everything that
        measures the note -- its box, its band, its outline -- and going
        through every line each time was most of what drawing a board
        of notes cost. Counted once now, and again only once the words
        or their formatting have changed: Qt numbers each change of the
        document, and says when one is finished.

        Inside a grouped edit Qt does neither until the group ends, so
        this would be out of date if asked between two changes of one.
        Nothing asks it there; keep it that way.
        """

        # Qt hands over a new wrapper for the document every time it is
        # asked for one, which at this rate was a cost of its own; the
        # note never changes its document, so it is kept
        document = self._document
        revision = document.revision()
        census = self._census
        if census is not None and census['revision'] == revision:
            return census
        tasks, done, to_do = [], [], []
        largest = 0
        # How many letters are written at each size; 0 for the note's own
        letters = {}
        block = document.begin()
        while block.isValid():
            marker = block.blockFormat().marker()
            if marker != self.NO_MARK:
                tasks.append(block)
                (done if marker == self.DONE else to_do).append(block)
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                it += 1
                if fragment.isValid():
                    size = fragment.charFormat().fontPointSize()
                    largest = max(largest, size)
                    letters[size] = letters.get(size, 0) + fragment.length()
            block = block.next()
        census = {'revision': revision, 'tasks': tasks, 'done': done,
                  'to_do': to_do, 'largest': largest,
                  'most': max(letters, key=letters.get) if letters else 0}
        self._census = census
        return census

    def forget_census(self):
        self._census = None

    def draw_afresh(self, rect=None):
        """Draw the whole note again when its words are laid out again.

        After a change to the words Qt asks for "everything from here
        on" to be drawn again, as a rectangle two thousand million
        across. A note is kept drawn as it is seen -- see
        SelectableMixin.init_selectable -- and a size like that
        overflows on its way to what is kept, so none of it was drawn
        again: in a note of a set width, which typing does not make
        wider, what was typed stayed out of sight until the writing
        ended. Asking for the whole note takes the place of that
        rectangle.
        """

        self.update()

    def usual_point_size(self):
        """The size most of the note's words are written at, in points."""

        size = self.census()['most']
        if size <= 0:
            size = QtGui.QFontInfo(self.font()).pointSizeF()
        return size

    def title_size(self):
        """How big the title's letters are.

        The size the heading was given, or -- on a note that has not
        been given one -- a little more than the words underneath.
        Pinned, every note's title is the same size, as its words are:
        the usual step above them, whatever it was given on the board.
        """

        if self.pin is not None:
            return self.usual_point_size() * self.TITLE_SIZE_FRACTION
        if self._title_size:
            return self._title_size
        return self.title_size_from_text()

    def title_size_from_text(self):
        """What a heading over this note would start out at."""

        size = self.largest_point_size()
        if size <= 0:
            size = QtGui.QFontInfo(self.font()).pointSizeF()
        return min(self.TITLE_MAX_SIZE,
                   max(self.TITLE_MIN_SIZE, size * self.TITLE_SIZE_FRACTION))

    def stored_title_size(self):
        return self._title_size

    def set_title_size(self, size):
        """Make the heading bigger or smaller, band and all."""

        self._title_size = min(self.TITLE_MAX_SIZE,
                               max(self.TITLE_MIN_SIZE, size))
        self.on_title_changed()
        self.refresh_title_editor()

    def default_header_color(self):
        """A band with no colour of its own is the note's own box."""

        return self.box_color

    def text_rect(self):
        """The note without its band: the box the words sit in."""

        return QtWidgets.QGraphicsTextItem.boundingRect(self)

    def band_width(self):
        # As wide as the box, which the strip of finished tasks can
        # make wider than the words
        return self.box_rect().width()

    def header_rect(self):
        """The band sitting on top of the note.

        Above the words rather than over them, so adding a title never
        covers up what was written.
        """

        rect = self.box_rect()
        height = self.header_height()
        return QtCore.QRectF(rect.x(), rect.y() - height,
                             rect.width(), height)

    def on_title_changed(self):
        # The band is added above the words, so the note is a different
        # size once a title comes or goes
        if self._title and not self._title_size:
            # Fixed the moment the band first appears, so that it stops
            # moving when the words under it change
            self._title_size = self.title_size_from_text()
        self.prepareGeometryChange()
        self.update()

    def title_band_path(self):
        """The band, with its top corners taken off."""

        return half_rounded_path(
            self.header_rect(), self.corner_radius(), top=True)

    def box_rect(self):
        """The whole box drawn behind the note.

        The words, and under them the strip of finished tasks when the
        note has any: the strip is part of the note rather than
        something laid beside it.
        """

        rect = self.text_rect()
        if not self.shows_done_bar():
            return rect
        if self.tasks_collapsed:
            # Opened out, the strip sits in a gap inside the text, so
            # the note is already as tall as it needs to be
            rect.setHeight(rect.height() + self.done_bar_height())
        # And wide enough for what the strip says: a note of short tasks
        # cut it off at "1 comple"
        rect.setWidth(max(rect.width(), self.done_bar_width()))
        return rect

    def bounding_rect_unselected(self):
        """The note's own rectangle: the words, and the strip under them.

        So the outline drawn round a selected note, its handles, and the
        point a line fastens to take in the strip of finished tasks,
        which is part of the note. The strip hung out of the outline.
        The title band stays out of it, as it always has.
        """

        return self.box_rect()

    def text_box_path(self):
        """The box behind the words.

        Square across the top when a band sits on it: the band brings
        the rounded corners, and rounding both sides of the join left
        the canvas showing through it.
        """

        rect = self.box_rect()
        radius = self.corner_radius()
        if not self.shows_header():
            path = QtGui.QPainterPath()
            path.addRoundedRect(rect, radius, radius)
            return path
        return half_rounded_path(rect, radius, top=False)

    def paint_header(self, painter):
        """Draw the title band and the title in it."""

        if not self.shows_header():
            return
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QBrush(self.header_color or self.box_color))
        painter.drawPath(self.title_band_path())
        self.paint_title_text(painter)
        painter.restore()
        self.paint_mail_button(painter)

    # The envelope that opens a note's email, as a fraction of the
    # band's height, and the gap kept between it and the band's end
    MAIL_BUTTON_FRACTION = 0.55

    def mail_button_rect(self):
        """Where the envelope sits, at the right end of the band."""

        if not (self.mail and self.shows_header()):
            return None
        band = self.header_rect()
        side = band.height() * self.MAIL_BUTTON_FRACTION
        gap = (band.height() - side) / 2
        return QtCore.QRectF(band.right() - gap - side * 1.3,
                             band.top() + gap, side * 1.3, side)

    def title_room_kept(self):
        rect = self.mail_button_rect()
        return rect.width() + self.title_inset() if rect else 0

    def paint_mail_button(self, painter):
        """An envelope, in the colour of the title beside it."""

        rect = self.mail_button_rect()
        if rect is None:
            return
        painter.save()
        pen = QtGui.QPen(readable_grey(self.visible_header_color()))
        pen.setWidthF(rect.height() * 0.1)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        envelope = rect.adjusted(pen.widthF(), pen.widthF(),
                                 -pen.widthF(), -pen.widthF())
        painter.drawRoundedRect(envelope, pen.widthF(), pen.widthF())
        painter.drawPolyline(QtGui.QPolygonF([
            envelope.topLeft(),
            QtCore.QPointF(envelope.center().x(),
                           envelope.top() + envelope.height() * 0.55),
            envelope.topRight()]))
        painter.restore()

    def open_mail(self):
        """Open the email the note was made of."""

        from beeref import mail_drop
        return bool(self.mail) and mail_drop.open_mail(self.mail)

    def boundingRect(self):
        """Room for the title band on top of whatever else needs room.

        Only the painting bounds grow. The note's own rectangle stays
        what it was, so the selection handles and the point a line
        fastens to stay on the words rather than stepping up over a
        heading.
        """

        # The strip of finished tasks is in the note's own rectangle
        # already; see bounding_rect_unselected
        rect = super().boundingRect()
        if self.shows_header():
            rect = rect.adjusted(0, -self.header_height(), 0, 0)
        return rect

    def shape(self):
        """The note, the band on top of it and the strip beneath.

        So that both can be clicked and double-clicked like part of the
        note.
        """

        path = super().shape()
        if self.shows_header():
            path.addRect(self.header_rect())
        if self.shows_done_bar():
            path.addRect(self.done_bar_rect())
        # Every rectangle counts as inside. Under Qt's usual rule one
        # laid inside another is a hole instead, and the strip sits
        # inside the words once the finished tasks are opened out --
        # so pressing it to fold them away again did nothing at all.
        path.setFillRule(Qt.FillRule.WindingFill)
        return self.clipped_to_pins(path)

    def update_document_margin(self):
        """Keep the gap around the text in proportion to the text.

        The step a list is pushed along by as well: a fixed step would
        be lost next to big letters and swallow small ones.
        """

        # Qt grows the note itself as words are typed, without passing
        # by prepareGeometryChange here, so the board is told from here
        self.board_extent_changed()
        height = self.text_line_height()
        document = self.document()
        document.setDocumentMargin(height * self.TEXT_MARGIN_FRACTION)
        indent = height * self.LIST_INDENT_FRACTION
        if abs(document.indentWidth() - indent) > 0.01:
            # Only when it changes: setting it lays the text out again
            document.setIndentWidth(indent)

    def one_line_height(self):
        """The height this box would have if it held a single line."""

        return self.text_line_height() + 2 * self.document().documentMargin()

    def corner_radius(self):
        """The corner radius for the box at its current size.

        A third of the height of one line of text, rather than a third
        of the whole box. Measuring the whole box meant a note with many
        lines got corners far larger than its own line height, and the
        curve then cut into the text sitting in those corners.

        Using the height one line would give -- margins included --
        rather than the bare text keeps the corners at the same third of
        the box they have always been at every text size. Going by the
        bare text made them creep towards half the box as the text grew,
        until the box looked like a capsule.

        The width still counts, so a box only a character or two wide
        does not get rounded away.
        """

        rect = QtWidgets.QGraphicsTextItem.boundingRect(self)
        shorter = min(rect.width(), self.one_line_height())
        return shorter * self.CORNER_RADIUS_FRACTION

    def selection_corner_radius(self):
        """Match the box drawn behind the text.

        The default outline radius is fixed to the screen instead, which
        left the blue line square against rounded corners.
        """

        return self.corner_radius()

    def paint(self, painter, option, widget):
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QtGui.QBrush(self.box_color))
        painter.drawPath(self.text_box_path())
        self.paint_header(painter)
        option.state = QtWidgets.QStyle.StateFlag.State_Enabled
        if (not self.edit_mode and size_on_screen(
                painter, self.usual_point_size()) < READABLE_SIZE):
            # Too small to read: a bar for each line; see READABLE_SIZE.
            # Never while it is being written in.
            if size_on_screen(painter, self.usual_point_size()) >= (
                    UNREADABLE_SIZE):
                paint_text_bars(painter, self.text_bars(),
                                self.defaultTextColor())
            self.paint_done_bar(painter)
            self.paint_selectable(painter, option, widget)
            return
        markers = self.list_markers()
        if markers:
            # Qt puts a dot in front of every list item and cannot be
            # asked for anything else, so the dots are left out and a
            # dash is drawn where each one would have gone
            painter.save()
            painter.setClipPath(self.path_without_markers(option, markers),
                                Qt.ClipOperation.IntersectClip)
            super().paint(painter, option, widget)
            painter.restore()
            self.paint_list_markers(painter, markers)
        else:
            super().paint(painter, option, widget)
        self.paint_done_bar(painter)
        self.paint_url_underlines(painter)
        self.paint_misspelt(painter)
        self.paint_selectable(painter, option, widget)

    def text_bars(self):
        """A bar where each line of the words is, as long as the line.

        What stands for the words where they are too small to read; see
        READABLE_SIZE. Finished tasks folded away have no line.
        """

        bars = []
        block = self.document().begin()
        while block.isValid():
            if block.isVisible():
                layout = block.layout()
                origin = layout.position()
                for number in range(layout.lineCount()):
                    line = layout.lineAt(number)
                    width = line.naturalTextWidth()
                    if width <= 0:
                        continue
                    left = origin.x() + line.cursorToX(line.textStart())[0]
                    bars.append(bar_for(QtCore.QRectF(
                        left, origin.y() + line.y(), width,
                        line.height())))
            block = block.next()
        return bars

    # How close to a boundary counts as grabbing it, and how small a
    # row or column may be dragged, both in item coordinates.
    TABLE_GRIP = 5
    TABLE_MIN_WIDTH = 20
    TABLE_MIN_EXTRA_HEIGHT = 0

    def cell_rect(self, table, row, column):
        """Where a cell's contents sit, in item coordinates."""

        layout = self.document().documentLayout()
        return layout.blockBoundingRect(
            table.cellAt(row, column).firstCursorPosition().block())

    def table_boundaries(self, table):
        """Where the column and row boundaries are.

        Each entry is the index of the column or row that a drag there
        resizes, paired with its position. Taken from the laid out
        cells rather than added up from the stored widths, so borders
        and padding are already accounted for.
        """

        layout = self.document().documentLayout()
        frame = layout.frameBoundingRect(table)

        columns = []
        for c in range(table.columns() - 1):
            here = self.cell_rect(table, 0, c).right()
            next_one = self.cell_rect(table, 0, c + 1).left()
            columns.append((c, (here + next_one) / 2))
        columns.append((table.columns() - 1, frame.right()))

        rows = []
        for r in range(table.rows() - 1):
            here = self.cell_rect(table, r, 0).bottom()
            next_one = self.cell_rect(table, r + 1, 0).top()
            rows.append((r, (here + next_one) / 2))
        rows.append((table.rows() - 1, frame.bottom()))
        return columns, rows

    def table_grip_at(self, pos):
        """What a press at this point would resize, if anything.

        Returns ``(kind, table number, index)`` -- the kind being
        'column' or 'row' -- or None. The table is named by its number
        in the note rather than handed back: a note can hold more than
        one, and the drag must not end up resizing a different one.
        Only boundaries within the table's own height or width count,
        so the space beside a table does not grab its rows.
        """

        layout = self.document().documentLayout()
        grip = self.TABLE_GRIP
        for number, table in enumerate(self.tables()):
            frame = layout.frameBoundingRect(table)
            columns, rows = self.table_boundaries(table)
            if frame.top() - grip <= pos.y() <= frame.bottom() + grip:
                for index, x in columns:
                    if abs(pos.x() - x) <= grip:
                        return ('column', number, index)
            if frame.left() - grip <= pos.x() <= frame.right() + grip:
                for index, y in rows:
                    if abs(pos.y() - y) <= grip:
                        return ('row', number, index)
        return None

    def row_extra_height(self, table, row):
        """The padding added to a row on top of the table's own."""

        return table.cellAt(row, 0).format().toTableCellFormat(
            ).bottomPadding()

    def set_row_extra_height(self, table, row, extra):
        """Make a row taller by padding its cells underneath.

        Qt sizes rows to their contents and offers no row height, so
        the padding is the only handle there is.
        """

        extra = max(self.TABLE_MIN_EXTRA_HEIGHT, extra)
        for column in range(table.columns()):
            cell = table.cellAt(row, column)
            fmt = cell.format().toTableCellFormat()
            fmt.setBottomPadding(extra)
            cell.setFormat(fmt)

    def put_cursor_at(self, pos):
        """Move the cursor to a point given in item coordinates.

        Right-clicking a cell has to put the cursor in it, or the table
        commands would have no cell to work from and would stay greyed
        out on a note that plainly holds a table.
        """

        layout = self.document().documentLayout()
        cursor_pos = layout.hitTest(pos, Qt.HitTestAccuracy.FuzzyHit)
        if cursor_pos < 0:
            return
        cursor = self.textCursor()
        cursor.setPosition(cursor_pos)
        self.setTextCursor(cursor)

    def get_url_at(self, pos):
        """The URL at the given position in item coordinates, if any."""

        layout = self.document().documentLayout()
        cursor_pos = layout.hitTest(pos, Qt.HitTestAccuracy.ExactHit)
        if cursor_pos < 0:
            return None
        return self.get_url_at_cursor_pos(cursor_pos)

    def get_url_at_cursor_pos(self, cursor_pos):
        """The URL at the given position in the text, if any."""

        block = self.document().findBlock(cursor_pos)
        offset = cursor_pos - block.position()
        for match in self.URL_RE.finditer(block.text()):
            if match.start() <= offset < match.end():
                url = match.group().rstrip(self.URL_TRAILING_CHARS)
                if url.lower().startswith('www.'):
                    url = f'http://{url}'
                return url
        return None

    def task_row_at(self, pos):
        """The task still to do whose line is under this point, if any."""

        for marker in self.list_markers():
            if marker['grip'] is not None and marker['row'].contains(pos):
                return marker
        return None

    def task_grip_at(self, pos):
        """The task whose grip is under this point, if any.

        The grip answers a little beyond its dots, which are small.
        """

        marker = self.task_row_at(pos)
        if marker is None:
            return None
        grip = marker['grip']
        reach = grip.width() / 3
        if grip.adjusted(-reach, -reach, reach, reach).contains(pos):
            return marker
        return None

    def hoverLeaveEvent(self, event):
        if self.hovered_task is not None:
            self.hovered_task = None
            self.update()
        super().hoverLeaveEvent(event)

    def hoverMoveEvent(self, event):
        """Show a task's grip, and a split cursor over a table boundary."""

        # The grip of whichever task is under the mouse, as in Keep
        row = self.task_row_at(event.pos())
        hovered = row['position'] if row is not None else None
        if hovered != self.hovered_task:
            self.hovered_task = hovered
            self.update()
        button = self.mail_button_rect()
        if button is not None and button.contains(event.pos()):
            self.set_cursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip('Open the email')
            return
        if self.mail:
            self.setToolTip('')
        if self.task_grip_at(event.pos()) is not None:
            self.set_cursor(Qt.CursorShape.OpenHandCursor)
            return

        grip = self.table_grip_at(event.pos())
        if grip is not None:
            self.set_cursor(Qt.CursorShape.SplitHCursor
                            if grip[0] == 'column'
                            else Qt.CursorShape.SplitVCursor)
            return
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event):
        # Each press starts afresh: the letting go of one that opened a
        # web address can go to the browser instead
        self.press_answered = False
        button = self.mail_button_rect()
        if (button is not None and not self.edit_mode
                and event.button() == Qt.MouseButton.LeftButton
                and button.contains(event.pos())):
            self.open_mail()
            self.press_answered = True
            event.accept()
            return
        if (event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() == Qt.KeyboardModifier.ControlModifier):
            url = self.get_url_at(event.pos())
            if url:
                logger.debug(f'Opening url: {url}')
                QtGui.QDesktopServices.openUrl(QtCore.QUrl(url))
                self.press_answered = True
                event.accept()
                return

        if (event.button() == Qt.MouseButton.LeftButton
                and not event.modifiers()):
            # A task is taken up by its grip, to be put down elsewhere
            # in the list
            dragged = self.task_grip_at(event.pos())
            if dragged is not None:
                self.task_drag = {'position': dragged['position'],
                                  'html': self.toHtml(), 'slot': None}
                self.set_cursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
            # A box is ticked off with one press, without opening the
            # note for writing first
            if self.toggle_task_at(event.pos()):
                self.press_answered = True
                event.accept()
                return
            if (self.shows_done_bar()
                    and self.done_bar_rect().contains(event.pos())):
                self.set_tasks_collapsed(not self.tasks_collapsed)
                self.press_answered = True
                event.accept()
                return
            grip = self.table_grip_at(event.pos())
            if grip is not None:
                self.start_table_drag(grip, event.pos())
                event.accept()
                return

        super().mousePressEvent(event)

    def start_table_drag(self, grip, pos):
        """Begin dragging a row or column boundary.

        Only numbers are remembered, never the table itself: finishing
        the drag replaces the note's html, which destroys every frame
        in the document and would leave a held table dangling.
        """

        kind, number, index = grip
        table = self.tables()[number]
        if kind == 'column':
            size = self.column_widths(table)[index]
        else:
            size = self.row_extra_height(table, index)
        self.table_drag = {
            'kind': kind,
            'number': number,
            'index': index,
            'start': pos,
            'size': size,
            'html': self.toHtml(),
        }
        logger.debug(f'Started dragging table {kind} {index}')

    def mouseMoveEvent(self, event):
        if self.task_drag is not None:
            self.task_drag['slot'] = self.task_slot_at(event.pos())
            self.update()
            event.accept()
            return
        if getattr(self, 'table_drag', None):
            self.drag_table_boundary(event.pos())
            event.accept()
            return
        if getattr(self, 'press_answered', False):
            # A box, the strip or a web address was pressed, so the
            # press never reached the part that moves a note about:
            # there is no drag to follow, and asking it to follow one
            # raised an error that closed Blackboard
            event.accept()
            return
        super().mouseMoveEvent(event)

    def drag_table_boundary(self, pos):
        drag = self.table_drag
        table = self.tables()[drag['number']]
        if drag['kind'] == 'column':
            widths = self.column_widths(table)
            moved = pos.x() - drag['start'].x()
            widths[drag['index']] = max(
                self.TABLE_MIN_WIDTH, drag['size'] + moved)
            self.set_column_widths(table, widths)
        else:
            moved = pos.y() - drag['start'].y()
            self.set_row_extra_height(
                table, drag['index'], drag['size'] + moved)

    def mouseReleaseEvent(self, event):
        if self.task_drag is not None:
            drag = self.task_drag
            self.task_drag = None
            self.hovered_task = None
            self.unset_cursor()
            self.drop_task(drag)
            event.accept()
            return
        if getattr(self, 'press_answered', False):
            self.press_answered = False
            event.accept()
            return
        drag = getattr(self, 'table_drag', None)
        if drag:
            self.table_drag = None
            self.scene().undo_stack.push(commands.ChangeTextFormat(
                [self], [self.toHtml()], [drag['html']]))
            event.accept()
            return
        marks = self.task_marks()
        rewrapped = self.active_mode == self.WRAP_MODE
        super().mouseReleaseEvent(event)
        self.keep_task_marks(marks)
        self.cursor_may_have_moved()
        if rewrapped and self.pin is not None and self.scene() is not None:
            # Made wider or narrower where it is: its tab is kept there
            # from now on, rather than put back against its corner
            for view in self.scene().views():
                view.pinned_note_let_go()

    def task_marks(self):
        """Which line carries which box, to put back what Qt changes."""

        return [(block.position(), block.blockFormat().marker())
                for block in self.task_blocks()]

    def keep_task_marks(self, marks):
        """Take back Qt's own ticking of a box.

        Qt ticks a box when the mouse is let go over where it believes
        the box to be -- which it works out as if every list were pushed
        along forty units, and in a note that is the start of the words.
        It ticks it without striking the words through or moving the
        line, so the box and the list fell out of step: a ticked task
        left among the ones still to do, and the strip of finished ones
        drawn over it. Only a press on the box drawn here ticks one now.
        """

        for position, marker in marks:
            block = self.document().findBlock(position)
            if (not block.isValid() or block.position() != position
                    or block.blockFormat().marker() == marker):
                continue
            fmt = block.blockFormat()
            fmt.setMarker(marker)
            cursor = QtGui.QTextCursor(block)
            # Joined to Qt's own change, so that undoing while writing
            # does not bring the stray tick back
            cursor.joinPreviousEditBlock()
            cursor.setBlockFormat(fmt)
            cursor.endEditBlock()

    def search_text(self):
        """What Find looks through: the title and the note under it.

        The plain text of a note runs a table's cells together with the
        rest of it, which is exactly what a search wants.
        """

        if self.title:
            return f'{self.title}\n{self.toPlainText()}'
        return self.toPlainText()

    def search_rect(self, query):
        """Where the first match sits on the board, in scene coordinates."""

        text = self.toPlainText()
        start = text.lower().find(query.lower())
        if start < 0:
            if self.title and query.lower() in self.title.lower():
                # Only the heading matches, and it is drawn straight
                # onto the note rather than laid out in a document, so
                # the band is what there is to go to
                return self.title_search_rect()
            return None
        rect = self.words_rect(start, len(query))
        if rect is None:
            return None
        return self.mapToScene(rect).boundingRect()

    def words_rect(self, start, length=0):
        """Where a stretch of the words sits on its line, in the note's
        own coordinates: for a length of none, where the cursor stands
        there. None for a line not laid out."""

        cursor = QtGui.QTextCursor(self.document())
        cursor.setPosition(
            max(0, min(start, self.document().characterCount() - 1)))
        block = cursor.block()
        # Laid out now, if it is not yet
        origin = self.document().documentLayout().blockBoundingRect(
            block).topLeft()
        layout = block.layout()
        if layout is None:
            return None
        offset = cursor.position() - block.position()
        line = layout.lineForTextPosition(offset)
        if not line.isValid():
            return None
        left = line.cursorToX(offset)[0]
        right = line.cursorToX(min(offset + length,
                                   block.length() - 1))[0]
        return QtCore.QRectF(origin.x() + min(left, right),
                             origin.y() + line.y(),
                             max(abs(right - left), 1), line.height())

    def search_line_height(self, query):
        """How tall the line a match sits on stands on the board, for
        Find to bring it up to a size to read."""

        if query.lower() not in self.toPlainText().lower():
            return self.title_search_line_height()
        word = self.search_rect(query)
        return word.height() if word is not None else 0

    def selected_range(self):
        """The selected text, or all of it when nothing is selected."""

        cursor = self.textCursor()
        if cursor.hasSelection():
            return cursor.selectionStart(), cursor.selectionEnd()
        return 0, self.document().characterCount() - 1

    def text_runs(self, start, end):
        """Each stretch of text between start and end sharing a format.

        Returns (from, to, format) tuples, collected before anything is
        changed: editing the document while walking it invalidates the
        fragments being walked.
        """

        runs = []
        block = self.document().findBlock(start)
        while block.isValid() and block.position() < end:
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                it += 1
                if not fragment.isValid():
                    continue
                frag_start = fragment.position()
                frag_end = frag_start + fragment.length()
                if frag_end <= start or frag_start >= end:
                    continue
                runs.append((max(frag_start, start), min(frag_end, end),
                             fragment.charFormat()))
            block = block.next()
        return runs

    def apply_to_run(self, start, end, charformat):
        """Merge a format into one stretch of text."""

        cursor = QtGui.QTextCursor(self.document())
        cursor.setPosition(start)
        cursor.setPosition(end, QtGui.QTextCursor.MoveMode.KeepAnchor)
        cursor.mergeCharFormat(charformat)

    def text_color_over(self, background=None):
        """The colour text reads best in where it sits.

        Highlighted words sit on their highlight, everything else on the
        box, and a translucent highlight is judged by what it looks like
        over that box.
        """

        if (background is None or not background.isValid()
                or background.alpha() == 0):
            return QtGui.QColor(self.defaultTextColor())
        return readable_grey(blend_over(background, self.visible_box_color()))

    def run_background(self, charformat):
        """The highlight colour of a run, or None if it has none."""

        brush = charformat.background()
        if brush.style() == Qt.BrushStyle.NoBrush:
            return None
        return brush.color()

    # A new table's shape and spacing, in item coordinates. The column
    # width is a starting point only: dragging a boundary changes it.
    TABLE_ROWS = 3
    TABLE_COLUMNS = 3
    TABLE_COLUMN_WIDTH = 90
    TABLE_PADDING = 4

    def table_format(self):
        """The look of a table: thin borders in the text's own colour."""

        fmt = QtGui.QTextTableFormat()
        fmt.setBorder(1)
        fmt.setBorderStyle(
            QtGui.QTextFrameFormat.BorderStyle.BorderStyle_Solid)
        fmt.setBorderBrush(QtGui.QBrush(self.defaultTextColor()))
        fmt.setCellPadding(self.TABLE_PADDING)
        fmt.setCellSpacing(0)
        return fmt

    def insert_table(self, rows=None, columns=None):
        """Put a table where the cursor is."""

        rows = rows or self.TABLE_ROWS
        columns = columns or self.TABLE_COLUMNS
        fmt = self.table_format()
        fmt.setColumnWidthConstraints([
            QtGui.QTextLength(QtGui.QTextLength.Type.FixedLength,
                              self.TABLE_COLUMN_WIDTH)] * columns)
        table = self.textCursor().insertTable(rows, columns, fmt)
        # Leave the cursor in the first cell, ready to type
        self.setTextCursor(table.cellAt(0, 0).firstCursorPosition())
        return table

    def tables(self):
        """Every table in this item, outermost first.

        Only for looking at what a note contains. Use
        ``current_table`` for the one being worked on.
        """

        return [frame for frame in self.document().rootFrame().childFrames()
                if isinstance(frame, QtGui.QTextTable)]

    def current_table(self):
        """The table the cursor is in, or None.

        Asked of the cursor rather than found by walking the document's
        frames. This is called on every selection change, and each walk
        made a fresh handle for every table in the note -- handles onto
        objects the document owns and destroys without warning.
        """

        return self.textCursor().currentTable()

    def current_cell(self):
        table = self.current_table()
        if table is None:
            return None
        return table.cellAt(self.textCursor())

    def insert_table_row(self, below=True):
        cell = self.current_cell()
        if cell is None:
            return
        row = cell.row() + (1 if below else 0)
        self.current_table().insertRows(row, 1)

    def insert_table_column(self, right=True):
        cell = self.current_cell()
        if cell is None:
            return
        table = self.current_table()
        column = cell.column() + (1 if right else 0)
        table.insertColumns(column, 1)
        self.spread_column_widths(table)

    def remove_table_row(self):
        cell = self.current_cell()
        if cell is None:
            return
        table = self.current_table()
        if table.rows() <= 1:
            # The last row is the table; removing it would leave nothing
            return
        row, column = cell.row(), cell.column()
        table.removeRows(row, 1)
        self.put_cursor_in_cell(table, row, column)

    def remove_table_column(self):
        cell = self.current_cell()
        if cell is None:
            return
        table = self.current_table()
        if table.columns() <= 1:
            return
        row, column = cell.row(), cell.column()
        table.removeColumns(column, 1)
        self.spread_column_widths(table)
        self.put_cursor_in_cell(table, row, column)

    def can_merge_table_cells(self):
        """Whether the selection spans more than one cell to join.

        Dragging across cells selects a block of them; words selected
        inside a single cell are not that, and leave nothing to merge.
        """

        cursor = self.textCursor()
        if not cursor.hasComplexSelection():
            return False
        _row, rows, _column, columns = cursor.selectedTableCells()
        return rows * columns > 1

    def merge_table_cells(self):
        """Join the selected cells into one, keeping all of their words."""

        if not self.can_merge_table_cells():
            return
        cursor = self.textCursor()
        table = cursor.currentTable()
        row, _rows, column, _columns = cursor.selectedTableCells()
        table.mergeCells(cursor)
        self.put_cursor_in_cell(table, row, column)

    def can_split_table_cell(self):
        """Whether the cursor is in a cell made by merging others."""

        cell = self.current_cell()
        return (cell is not None
                and (cell.rowSpan() > 1 or cell.columnSpan() > 1))

    def split_table_cell(self):
        """Take a merged cell apart into the cells it covered.

        The words stay in the first of them. Qt can only undo a merge:
        it cannot share the words out again, nor divide a cell that was
        never merged.
        """

        if not self.can_split_table_cell():
            return
        cell = self.current_cell()
        table = self.current_table()
        row, column = cell.row(), cell.column()
        table.splitCell(row, column, 1, 1)
        self.put_cursor_in_cell(table, row, column)

    def put_cursor_in_cell(self, table, row, column):
        """Keep the cursor in the table after a row or column goes.

        Removing what the cursor was in leaves it outside the table, so
        the next command would find no table to work on -- two rows
        could not be removed one after the other.
        """

        row = min(row, table.rows() - 1)
        column = min(column, table.columns() - 1)
        self.setTextCursor(table.cellAt(row, column).firstCursorPosition())

    def spread_column_widths(self, table):
        """Give every column a width, after their number has changed.

        Qt keeps the old list of widths, which then has the wrong length
        and leaves the new column sized by whatever it holds.
        """

        widths = [w.rawValue() for w in
                  table.format().columnWidthConstraints()]
        default = widths[0] if widths else self.TABLE_COLUMN_WIDTH
        widths = (widths + [default] * table.columns())[:table.columns()]
        self.set_column_widths(table, widths)

    def set_column_widths(self, table, widths):
        fmt = table.format()
        fmt.setColumnWidthConstraints([
            QtGui.QTextLength(QtGui.QTextLength.Type.FixedLength, w)
            for w in widths])
        table.setFormat(fmt)

    def column_widths(self, table):
        return [w.rawValue() for w in table.format().columnWidthConstraints()]

    # How far a header cell's background moves from the box towards the
    # text colour. Enough to read as a heading, not so much that it
    # fights with a cell coloured on purpose.
    HEADER_TINT = 0.18

    def header_shade(self):
        """The background a header row or column is given.

        Worked out from the box the note is drawn on, so a header looks
        right on a black board and on a coloured note alike.
        """

        tint = QtGui.QColor(self.defaultTextColor())
        tint.setAlphaF(self.HEADER_TINT)
        return blend_over(tint, self.visible_box_color())

    def header_cells(self, table, index, column=False):
        """One row of cells, or one column of them."""

        if column:
            return [table.cellAt(row, index) for row in range(table.rows())]
        return [table.cellAt(index, col) for col in range(table.columns())]

    def shared_background(self, cells):
        """The one background these cells share, or None if they differ."""

        shades = set()
        for cell in cells:
            brush = cell.format().background()
            shades.add(None if brush.style() == Qt.BrushStyle.NoBrush
                       else brush.color().rgba())
        return shades.pop() if len(shades) == 1 else None

    def has_header(self, table, column=False):
        """Whether the first row -- or column -- is set apart as a header.

        Read off the shading rather than kept in a flag. The shading is
        what makes a header look like one, and unlike a flag of our own
        it survives being written to a file and read back.
        """

        shade = self.shared_background(self.header_cells(table, 0, column))
        if shade is None:
            return False
        neighbours = table.columns() if column else table.rows()
        if neighbours < 2:
            # Nothing to stand out from, so the shading is the header
            return True
        return shade != self.shared_background(
            self.header_cells(table, 1, column))

    def set_header(self, table, on, column=False):
        """Shade the first row -- or the first column -- or clear it.

        The shading is the whole of it. Bold was the obvious companion,
        but Qt keeps no formatting in a cell with nothing in it, so the
        header cells still empty would come back from a file unbold
        while the filled ones stayed bold.
        """

        shade = self.header_shade()
        # The corner cell belongs to both headers. Asked now, before
        # anything is cleared, because clearing it is what would make
        # the other header stop counting as one.
        corner_stays = not on and self.has_header(table, not column)

        for cell in self.header_cells(table, 0, column):
            fmt = cell.format().toTableCellFormat()
            fmt.setBackground(QtGui.QBrush(shade) if on else QtGui.QBrush())
            cell.setFormat(fmt)
        if corner_stays:
            corner = table.cellAt(0, 0)
            fmt = corner.format().toTableCellFormat()
            fmt.setBackground(QtGui.QBrush(shade))
            corner.setFormat(fmt)
        if not column:
            # Qt's own idea of a header row. It changes nothing on
            # screen, but it is the right thing to record and it is
            # what a table carries into other programs.
            fmt = table.format()
            fmt.setHeaderRowCount(1 if on else 0)
            table.setFormat(fmt)

    def toggle_header(self, column=False):
        """Turn the header of the table being edited on or off."""

        table = self.current_table()
        if table is None:
            return
        self.set_header(table, not self.has_header(table, column), column)

    def apply_cell_color(self, color):
        """Colour the cells the selection touches, or the one cursor is in."""

        cells = self.selected_cells()
        for cell in cells:
            fmt = cell.format().toTableCellFormat()
            fmt.setBackground(color)
            cell.setFormat(fmt)
            # The words in the cell have to stay readable on it
            charformat = QtGui.QTextCharFormat()
            charformat.setForeground(self.text_color_over(color))
            cursor = cell.firstCursorPosition()
            cursor.setPosition(cell.lastCursorPosition().position(),
                               QtGui.QTextCursor.MoveMode.KeepAnchor)
            cursor.mergeCharFormat(charformat)

    def selected_cells(self):
        """The cells the selection covers, or the single cell cursor is in."""

        table = self.current_table()
        if table is None:
            return []
        cursor = self.textCursor()
        if cursor.hasComplexSelection():
            first_row, rows, first_col, cols = cursor.selectedTableCells()
            return [table.cellAt(first_row + r, first_col + c)
                    for r in range(rows) for c in range(cols)]
        cell = table.cellAt(cursor)
        return [cell] if cell.isValid() else []

    def apply_highlight(self, color):
        """Highlight the selection, in a colour the words can be read on.

        No colour takes the highlight off.
        """

        if color is None or not color.isValid():
            self.remove_highlight()
            return
        charformat = QtGui.QTextCharFormat()
        charformat.setBackground(color)
        charformat.setForeground(self.text_color_over(color))
        self.apply_char_format(charformat)

    def remove_highlight(self):
        """Take the highlight off the selection, or off all the text.

        A highlight cannot be merged away, since merging only adds to a
        format: each run is given its own format back without one, in
        the colour of the box, and keeps everything else it had.
        """

        start, end = self.selected_range()
        cursor = QtGui.QTextCursor(self.document())
        cursor.beginEditBlock()
        for run_start, run_end, charformat in self.text_runs(start, end):
            if self.run_background(charformat) is None:
                continue
            charformat.clearBackground()
            charformat.setForeground(self.text_color_over(None))
            cursor.setPosition(run_start)
            cursor.setPosition(run_end, QtGui.QTextCursor.MoveMode.KeepAnchor)
            cursor.setCharFormat(charformat)
        cursor.endEditBlock()
        self.update()

    def refresh_text_colors(self):
        """Recolour every run for the background it sits on.

        Plain text follows the box, highlighted words follow their own
        highlight. One colour across the whole text would make
        highlighted words unreadable whenever the box colour changed.
        """

        for start, end, charformat in self.text_runs(
                0, self.document().characterCount() - 1):
            new_format = QtGui.QTextCharFormat()
            new_format.setForeground(
                self.text_color_over(self.run_background(charformat)))
            self.apply_to_run(start, end, new_format)

    def scale_font_size(self, factor, minimum, maximum):
        """Multiply the size of the selected text, or of all of it.

        Every run of text is scaled by its own size, so differences
        within the selection survive: a heading stays bigger than the
        body text around it. Setting one size for the whole selection,
        as a plain point size does, would flatten them together.
        """

        # Pinned to what it is now, so that bigger words wrap inside
        # the note instead of pushing its edges out and shoving the rest
        # of the board along with them. The note still grows downwards,
        # so nothing written in it is hidden.
        if self.textWidth() <= 0:
            self.set_wrap_width(self.text_rect().width())

        start, end = self.selected_range()
        edits = []
        for run_start, run_end, charformat in self.text_runs(start, end):
            size = charformat.fontPointSize()
            if size <= 0:
                # Text that was never sized reports zero; QFontInfo
                # resolves what it is actually being drawn at
                size = QtGui.QFontInfo(self.font()).pointSize()
            edits.append((run_start, run_end,
                          min(maximum, max(minimum, size * factor))))

        for run_start, run_end, size in edits:
            charformat = QtGui.QTextCharFormat()
            charformat.setFontPointSize(size)
            self.apply_to_run(run_start, run_end, charformat)

        # An empty line has no run to scale, only the size it gives what
        # is written in it; left out, a note made bigger went on writing
        # its empty lines at the old size
        block = self.document().findBlock(start)
        while block.isValid() and block.position() <= end:
            if block.length() == 1:
                cursor = QtGui.QTextCursor(block)
                size = cursor.charFormat().fontPointSize()
                if size <= 0:
                    size = QtGui.QFontInfo(self.font()).pointSize()
                charformat = QtGui.QTextCharFormat()
                charformat.setFontPointSize(
                    min(maximum, max(minimum, size * factor)))
                cursor.mergeBlockCharFormat(charformat)
            block = block.next()

    def apply_char_format(self, charformat):
        """Apply the given char format to the current selection, or to the
        whole text if nothing is selected."""

        cursor = self.textCursor()
        if not cursor.hasSelection():
            cursor.select(QtGui.QTextCursor.SelectionType.Document)
        cursor.mergeCharFormat(charformat)

    # Narrower than this and the text has nowhere to go
    MIN_WRAP_WIDTH = 40

    def reflows_text(self):
        """Dragging an edge rewraps the text rather than stretching it."""

        return True

    def wrap_width(self):
        """The width the text wraps at now, in item coordinates."""

        return self.textWidth() if self.textWidth() > 0 else self.width

    def set_wrap_width(self, width):
        """Set the width the text wraps at, in item coordinates."""

        self.prepareGeometryChange()
        self.setTextWidth(max(self.MIN_WRAP_WIDTH, width))
        self.update_document_margin()

    def create_copy(self):
        item = BeeTextItem(html=self.toHtml(),
                           box_color=self.box_color.getRgb(),
                           tasks_collapsed=self.tasks_collapsed,
                           tasks_numbered=self.tasks_numbered,
                           text_width=(self.textWidth()
                                       if self.textWidth() > 0 else None),
                           title=self.title,
                           title_align=self.title_align,
                           title_size=self._title_size,
                           header_color=(self.header_color.getRgb()
                                         if self.header_color else None))
        item.copy_dates(self)
        item.setPos(self.pos())
        if self.pin is None:
            item.setZValue(self.zValue())
            item.setScale(self.scale())
        else:
            # A copy of a pinned note goes on the board, the size it is
            # seen at; and not above the pinned ones, where the pinned
            # note's own place in the stack would put it
            views = self.scene().views() if self.scene() else []
            item.setScale(self.scale() / views[0].get_scale() if views
                          else self.scale())
        item.setRotation(self.rotation())
        if self.flip() == -1:
            item.do_flip()
        copy_stamps(self, item)
        return item

    def enter_edit_mode(self):
        logger.debug(f'Entering edit mode on {self}')
        self.edit_mode = True
        self.old_text = self.toHtml()
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextEditorInteraction)
        # Explicit, so that editing also works when edit mode isn't
        # entered by clicking the item
        self.setFocus()
        self.scene().edit_item = self
        if (self.settings.valueOrDefault('Text/check_spelling')
                or self.settings.valueOrDefault('Text/correct_slips')):
            speller.start_loading()

    def cursor_may_have_moved(self):
        """Keep the table commands in step with the cell being written in.

        Called after the events that move the cursor. The document's own
        ``cursorPositionChanged`` looked like the obvious signal for
        this, but it does not fire when the cursor is only moved -- which
        is exactly the case that matters here.
        """

        scene = self.scene()
        if scene is not None and self.edit_mode:
            scene.text_cursor_moved()
        if self.checks_spelling():
            # The word the cursor leaves may be underlined now
            self.update()

    def exit_edit_mode(self, commit=True):
        logger.debug(f'Exiting edit mode on {self}')
        self.edit_mode = False
        # reset selection:
        self.setTextCursor(QtGui.QTextCursor(self.document()))
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.scene().edit_item = None
        # Words are underlined only while being written
        self.update()
        if commit:
            self.scene().undo_stack.push(
                commands.ChangeText(self, self.toHtml(), self.old_text))
            if not self.toPlainText().strip() and not self.tables():
                # A note holding a table is not empty, even before a
                # word is typed into it: an empty table is the whole
                # point of having just made one
                logger.debug('Removing empty text item')
                self.scene().undo_stack.push(
                    commands.DeleteItems(self.scene(), [self]))
        else:
            self.setHtml(self.old_text)

    def has_selection_handles(self):
        return super().has_selection_handles() and not self.edit_mode

    def offers_corner_handles(self):
        # A pinned note keeps the size it was given on screen and its
        # angle: its sides still make it wider or narrower, and its words
        # are made bigger with the text buttons, as on any note
        return self.pin is None

    def whole_rect(self):
        """The note as it is drawn, band and all, in its own coordinates."""

        rect = self.bounding_rect_unselected()
        if self.shows_header():
            rect = rect.united(self.header_rect())
        return rect

    def pin_rect(self):
        """What of the note is laid out in the tab: all of it."""

        return self.whole_rect()

    def pin_label_text(self):
        """What its label says it is, folded away: its title, or failing
        that its first line."""

        if self.title.strip():
            return self.title.strip()
        lines = [line.strip() for line in self.toPlainText().splitlines()
                 if line.strip()]
        return lines[0] if lines else 'Note'

    def pin_label_color(self):
        """The colour of its label: its title band's, or its box's,
        which is what its band is drawn in."""

        return self.visible_header_color()

    def pin_controls_place(self):
        """Where its buttons go, in its own coordinates, in what colour,
        and whether centred in a band: its title band, or its top corner
        when it has none."""

        if self.shows_header():
            return self.header_rect(), self.visible_header_color(), True
        return self.whole_rect(), self.visible_box_color(), False

    def list_level(self, block):
        """How deep in a list a paragraph is: 0 when it is in none."""

        text_list = block.textList()
        return text_list.format().indent() if text_list is not None else 0

    def text_container(self, block):
        """What a paragraph sits in: a table cell, or None for the note."""

        cursor = QtGui.QTextCursor(block)
        table = cursor.currentTable()
        if table is None:
            return None
        cell = table.cellAt(cursor)
        return (table.firstPosition(), cell.row(), cell.column())

    def list_above(self, block, level):
        """The list the items above a paragraph are in, at this level.

        None when something else comes first -- a paragraph outside any
        list, a shallower item, or the edge of a table cell -- since the
        list ended there and this item starts a new one.
        """

        container = self.text_container(block)
        previous = block.previous()
        while (previous.isValid()
               and self.text_container(previous) == container):
            level_above = self.list_level(previous)
            if level_above == level:
                return previous.textList()
            if level_above < level:
                return None
            previous = previous.previous()
        return None

    def set_list_level(self, block, level, style=None):
        """Put a paragraph at a level of list, or 0 to take it out.

        It joins the list the items above it are in, so that a list
        stays one list -- which is what other programs are handed when
        it is copied, and what numbers its items one after another --
        rather than a string of lists of one. Only a list of its own
        kind, though: ``style`` says whether it is marked with a dash or
        a number, and by default it stays the kind it was, or a dash.
        """

        cursor = QtGui.QTextCursor(block)
        cursor.beginEditBlock()
        current = block.textList()
        if style is None:
            style = (current.format().style() if current is not None
                     else QtGui.QTextListFormat.Style.ListDisc)
        if current is not None:
            current.remove(block)
        # Qt leaves a paragraph taken out of a list pushed along as far
        # as the list was, which is not what leaving a list looks like
        fmt = cursor.blockFormat()
        fmt.setIndent(0)
        if level == 0:
            # A box to tick belongs to a line in a list; out of the
            # list, there is nothing for it to sit in front of
            fmt.setMarker(self.NO_MARK)
        cursor.setBlockFormat(fmt)
        if level > 0:
            above = self.list_above(block, level)
            if above is not None and above.format().style() == style:
                above.add(block)
            else:
                list_format = QtGui.QTextListFormat()
                list_format.setStyle(style)
                list_format.setIndent(level)
                cursor.createList(list_format)
        cursor.endEditBlock()

    def start_list_if_typed(self):
        """Turn a line begun with a dash and a space into a list item."""

        cursor = self.textCursor()
        block = cursor.block()
        typed = block.text()[:cursor.positionInBlock()]
        if (cursor.hasSelection() or typed != self.LIST_START
                or block.textList() is not None):
            return
        edit = QtGui.QTextCursor(block)
        # A step of its own, so that undoing it gives back the dash and
        # the space just as they were typed
        edit.beginEditBlock()
        edit.movePosition(QtGui.QTextCursor.MoveOperation.NextCharacter,
                          QtGui.QTextCursor.MoveMode.KeepAnchor,
                          len(self.LIST_START))
        edit.removeSelectedText()
        # A line still pushed along from an item it used to be goes back
        # in at that depth
        self.set_list_level(block, max(1, block.blockFormat().indent()))
        edit.endEditBlock()

    def list_key_press(self, event):
        """Answer the keys that work differently in a list item.

        Returns whether the key was answered here. Enter on an item with
        words in it is left to Qt, which already starts the next item;
        so is Backspace at the start of one, which already takes its
        dash away.
        """

        cursor = self.textCursor()
        block = cursor.block()
        level = self.list_level(block)
        if level == 0 or cursor.hasSelection():
            return False
        key = event.key()
        modifiers = event.modifiers()
        plain = modifiers == Qt.KeyboardModifier.NoModifier
        if (key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and plain
                and not block.text()):
            # Enter on an empty item ends the list, or steps back out of
            # a list inside a list
            self.set_list_level(block, level - 1)
            return True
        if key == Qt.Key.Key_Tab and plain and cursor.atBlockStart():
            self.set_list_level(block, level + 1)
            return True
        # Shift+Tab usually arrives as a key of its own, Backtab, but not
        # always
        if (key == Qt.Key.Key_Backtab
                or (key == Qt.Key.Key_Tab
                    and modifiers == Qt.KeyboardModifier.ShiftModifier)):
            if level > 1:
                self.set_list_level(block, level - 1)
            # Answered even at the top level, where there is nowhere to
            # go, so that it does not move the focus off the note
            return True
        return False

    # Tasks: lines with a box to tick off. Qt has a mark of its own for
    # them, which is what a file keeps, and it draws a box nobody can
    # size or click; the box here is drawn and answered for instead.

    NO_MARK = QtGui.QTextBlockFormat.MarkerType.NoMarker
    TO_DO = QtGui.QTextBlockFormat.MarkerType.Unchecked
    DONE = QtGui.QTextBlockFormat.MarkerType.Checked

    def is_task(self, block):
        return block.blockFormat().marker() != self.NO_MARK

    def task_is_done(self, block):
        return block.blockFormat().marker() == self.DONE

    def task_blocks(self, done=None):
        """The lines carrying a box, or only the ticked or unticked ones."""

        census = self.census()
        if done is None:
            return list(census['tasks'])
        return list(census['done'] if done else census['to_do'])

    def has_tasks(self):
        return bool(self.task_blocks())

    def done_count(self):
        # Counted from the census itself, without the copy task_blocks
        # hands out: asked whenever the note is measured
        return len(self.census()['done'])

    def set_tasks_collapsed(self, collapsed):
        """Fold the finished tasks away, or show them."""

        self.tasks_collapsed = bool(collapsed)
        self.refresh_tasks()

    def refresh_tasks(self):
        """Hide the finished tasks, or bring them back.

        Called wherever text arrives -- a file being opened, an undo, an
        edit thrown away -- because which lines are hidden is not
        something the text itself can carry.
        """

        self.prepareGeometryChange()
        document = self.document()
        changed = False
        wanted = not self.tasks_collapsed
        # Room for the strip itself above the first finished task, so
        # that opened out they appear under it rather than over it --
        # and the note's own margin above that, or the line across the
        # top of the strip would sit on the words before it
        gap = 0 if self.tasks_collapsed else (
            self.done_bar_height() + document.documentMargin())
        # Room in front of every task's words for a number, when they
        # are numbered -- finished ones too, so that they line up
        numbers = self.number_room()
        for block in self.task_blocks(done=False):
            # A task put back on the list shows again wherever it was
            if not block.isVisible():
                block.setVisible(True)
                changed = True
            # And without the room it had while it headed the finished
            # ones, which it carried back up with it as a gap
            self.set_room_above(block, 0)
            self.set_room_before(block, numbers)
            # Only a finished task is struck through. Ticking off the
            # task at the top of a list used to leave its strike on the
            # one below; a note saved like that is mended here.
            if self.is_struck_through(block):
                self.strike_through(block, False)
        for number, block in enumerate(self.task_blocks(done=True)):
            if block.isVisible() != wanted:
                block.setVisible(wanted)
                changed = True
            self.set_room_above(block, gap if number == 0 else 0)
            self.set_room_before(block, numbers)
        # Numbered lines need room for their numbers just the same, and
        # this is where every way of putting text into a note comes by
        self.refresh_numbers()
        # Last, once it is settled which lines are in sight
        self.refresh_line_gaps()
        if changed:
            document.markContentsDirty(0, document.characterCount())
        self.update()

    def set_room_above(self, block, room):
        """Keep this much space above a line, and only this much."""

        fmt = block.blockFormat()
        if abs(fmt.topMargin() - room) > 0.01:
            fmt.setTopMargin(room)
            QtGui.QTextCursor(block).setBlockFormat(fmt)

    def set_room_before(self, block, room):
        """Push a line's words along by this much, and only this much."""

        fmt = block.blockFormat()
        if abs(fmt.leftMargin() - room) > 0.01:
            fmt.setLeftMargin(room)
            QtGui.QTextCursor(block).setBlockFormat(fmt)

    def number_room(self):
        """How far a numbered task's words are pushed along.

        Room for the widest number the list shows, at the size of the
        note's largest words, and the gap after it. Nothing when the
        tasks are not numbered.
        """

        if not self.tasks_numbered:
            return 0
        count = len(self.task_blocks(done=False))
        if not count:
            return 0
        font = QtGui.QFont(self.font())
        largest = self.largest_point_size()
        if largest > 0:
            font.setPointSizeF(largest)
        metrics = QtGui.QFontMetricsF(font)
        widest = metrics.horizontalAdvance('8' * len(str(count)) + '.')
        return widest + metrics.height() * self.TASK_NUMBER_GAP_FRACTION

    def set_tasks_numbered(self, numbered):
        """Number the tasks still to do, or take their numbers away."""

        self.tasks_numbered = bool(numbered)
        self.refresh_tasks()

    # Marks a line that stands apart from the next. Qt keeps this number
    # with a line's text, in a file and on the clipboard as well, so that
    # the mark goes wherever the text goes.
    LINE_SPACED = 1

    def line_is_spaced(self, block):
        """Whether a line stands apart from the next, as if an empty line
        were between them.

        Room of just that size counts: undoing while writing brings a line
        back with its room, but without Qt's mark.
        """

        if block.userState() == self.LINE_SPACED:
            return True
        margin = block.blockFormat().bottomMargin()
        return (margin > 0 and block.isVisible()
                and abs(margin - self.line_height_of(block)) < 0.5)

    def lines_are_spaced(self, positions):
        """Whether every line there that can be spaced already is."""

        document = self.document()
        blocks = [document.findBlock(position) for position in positions]
        blocks = [block for block in blocks if self.can_be_spaced(block)]
        return bool(blocks) and all(self.line_is_spaced(block)
                                    for block in blocks)

    def can_be_spaced(self, block):
        """A table's cells keep to their rows."""

        return QtGui.QTextCursor(block).currentTable() is None

    def spaced_lines_chosen(self):
        """Whether what the note's buttons act on is spaced: the lines
        being written on, or all of a note chosen on the board."""

        return self.lines_are_spaced(
            self.chosen_lines() if self.edit_mode else self.all_lines())

    def space_lines(self, positions, on):
        """Stand these lines apart from the next, or close them up."""

        document = self.document()
        for position in positions:
            block = document.findBlock(position)
            if not self.can_be_spaced(block):
                continue
            if on:
                block.setUserState(self.LINE_SPACED)
            else:
                block.setUserState(-1)
                if block.blockFormat().bottomMargin() > 0:
                    self.set_room_below(block, 0)
        self.refresh_line_gaps()

    def refresh_line_gaps(self):
        """Keep the room under each line that stands apart.

        As much as an empty line there would take, so that a line of big
        letters is followed by a big gap: as if there were one, without
        one to delete, to tick off or to get in the way of a task being
        dragged. None under the last line in sight, or the strip of finished
        tasks would stand off from the words and the note grow by a line it
        does not show; the line keeps its mark, and has the room once
        another comes after it.

        The room stays in the text like any other formatting, so that a
        version knowing nothing of this still shows it.
        """

        document = self.document()
        spaced = []
        last = None
        block = document.begin()
        while block.isValid():
            if block.isVisible():
                last = block.position()
            if self.line_is_spaced(block):
                spaced.append(block)
            block = block.next()
        # Measured before any is changed: changing one lays out all those
        # after it over again, for each of them
        rooms = []
        for block in spaced:
            if not self.can_be_spaced(block):
                continue
            block.setUserState(self.LINE_SPACED)
            rooms.append((block, 0 if (not block.isVisible()
                                       or block.position() == last)
                          else self.line_height_of(block)))
        for block, room in rooms:
            if abs(block.blockFormat().bottomMargin() - room) > 0.01:
                self.set_room_below(block, room)

    def line_height_of(self, block):
        """How tall the first line of a block stands."""

        self.document().documentLayout().blockBoundingRect(block)
        layout = block.layout()
        return layout.lineAt(0).height() if layout.lineCount() else 0

    def set_room_below(self, block, room):
        fmt = block.blockFormat()
        fmt.setBottomMargin(room)
        cursor = QtGui.QTextCursor(block)
        if not self.edit_mode:
            cursor.setBlockFormat(fmt)
            return
        # Part of what was just typed, for undoing while writing: as a step
        # of its own, undoing it would only have it put back again
        cursor.joinPreviousEditBlock()
        cursor.setBlockFormat(fmt)
        cursor.endEditBlock()

    def setHtml(self, html):
        # Every way of putting text back into a note comes through here
        super().setHtml(html)
        if hasattr(self, 'tasks_collapsed'):
            self.refresh_tasks()
        reading.follow(self.document())

    def make_tasks(self, on):
        """Put a box on the lines being written, or take it off.

        The lines the selection touches, or the line the cursor is in.
        A line with a box is a list item as well, so that the words line
        up beside the box rather than under it.
        """

        edit = QtGui.QTextCursor(self.document())
        edit.beginEditBlock()
        for position in self.chosen_lines():
            self.set_task(self.document().findBlock(position), on)
        edit.endEditBlock()
        self.refresh_tasks()

    def chosen_lines(self):
        """Where the lines the selection touches start, or the cursor's.

        Positions rather than the lines themselves, which can go stale
        once a line is put in a list or taken out of one.
        """

        cursor = self.textCursor()
        document = self.document()
        end = document.findBlock(cursor.selectionEnd())
        block = document.findBlock(cursor.selectionStart())
        positions = []
        while block.isValid():
            positions.append(block.position())
            if block.position() >= end.position():
                break
            block = block.next()
        return positions

    def all_lines(self):
        """Where each of the note's lines starts."""

        positions = []
        block = self.document().begin()
        while block.isValid():
            positions.append(block.position())
            block = block.next()
        return positions

    # The lists numbered 1, 2, 3, which Qt numbers as the lines come
    NUMBERED = QtGui.QTextListFormat.Style.ListDecimal

    def can_be_numbered(self, block):
        """Whether a line can join a numbered list.

        Not a task, whose box is numbered with the others' instead, and
        not a cell of a table, which has its own place already.
        """

        return not self.is_task(block) and self.text_container(block) is None

    def is_numbered(self, block):
        text_list = block.textList()
        return (text_list is not None and not self.is_task(block)
                and text_list.format().style() not in self.LIST_BULLETS)

    def lines_are_numbered(self, positions):
        """Whether every line there that can be numbered already is."""

        document = self.document()
        blocks = [document.findBlock(position) for position in positions]
        blocks = [block for block in blocks if self.can_be_numbered(block)]
        return bool(blocks) and all(self.is_numbered(block)
                                    for block in blocks)

    def number_lines(self, positions, on):
        """Make lines a numbered list, or take them out of it.

        A line already in a list keeps its depth, and one out of any
        goes in at the top level. Lines one after another make one list,
        numbered on from one line to the next; Enter at the end of it
        carries the numbers on, as in Word.
        """

        document = self.document()
        edit = QtGui.QTextCursor(document)
        edit.beginEditBlock()
        for position in positions:
            block = document.findBlock(position)
            if not self.can_be_numbered(block):
                continue
            if on and not self.is_numbered(block):
                self.set_list_level(block, max(1, self.list_level(block)),
                                    style=self.NUMBERED)
            elif not on and self.is_numbered(block):
                self.set_list_level(block, 0)
        edit.endEditBlock()
        self.refresh_numbers()

    # Marks the room kept in front of a numbered line for its number, so
    # that it can be taken away again once the line is out of the list,
    # rather than any margin a pasted line came with
    NUMBER_ROOM = QtGui.QTextFormat.Property.UserProperty + 1

    def refresh_numbers(self):
        """Keep room in front of each numbered list for its widest number.

        Qt puts a number just in front of the words, in the room one
        level of list is given, which "10." does not fit: the numbers
        stuck out of the box. Each list is pushed along by what its
        widest number needs, all its lines alike so that they line up.
        """

        document = self.document()
        lists = {}
        block = document.begin()
        while block.isValid():
            if self.is_numbered(block):
                first = block.textList().item(0).position()
                lists.setdefault(first, []).append(block)
            elif (not self.is_task(block)
                  and block.blockFormat().hasProperty(self.NUMBER_ROOM)):
                # Out of its list: the room goes with it. A task has
                # room of its own, looked after with the tasks.
                cursor = QtGui.QTextCursor(block)
                fmt = block.blockFormat()
                fmt.setLeftMargin(0)
                fmt.clearProperty(self.NUMBER_ROOM)
                cursor.setBlockFormat(fmt)
            block = block.next()

        for blocks in lists.values():
            need = 0
            for block in blocks:
                # Qt draws the number in the line's own format, which
                # need not be that of the words in it
                font = block.charFormat().font().resolve(
                    document.defaultFont())
                metrics = QtGui.QFontMetricsF(font)
                need = max(need, metrics.horizontalAdvance(
                    block.textList().itemText(block) + ' '))
            level = self.list_level(blocks[0])
            room = max(0.0, need - document.indentWidth() * level)
            for block in blocks:
                fmt = block.blockFormat()
                if (abs(fmt.leftMargin() - room) > 0.01
                        or not fmt.hasProperty(self.NUMBER_ROOM)):
                    fmt.setLeftMargin(room)
                    fmt.setProperty(self.NUMBER_ROOM, True)
                    QtGui.QTextCursor(block).setBlockFormat(fmt)

    def set_task(self, block, on):
        """Give one line a box to tick off, or take its box away."""

        if on == self.is_task(block):
            return
        if on:
            if self.list_level(block) == 0 or self.is_numbered(block):
                # A box goes where a dash would, so a numbered line
                # moves to a list of those
                self.set_list_level(
                    block, max(1, self.list_level(block)),
                    style=QtGui.QTextListFormat.Style.ListDisc)
            block = self.document().findBlock(block.position())
        fmt = block.blockFormat()
        fmt.setMarker(self.TO_DO if on else self.NO_MARK)
        cursor = QtGui.QTextCursor(block)
        cursor.setBlockFormat(fmt)
        if not on:
            self.strike_through(block, False)

    def start_task_list(self):
        """Turn an empty note into a task list, ready to type into."""

        cursor = self.textCursor()
        cursor.movePosition(QtGui.QTextCursor.MoveOperation.Start)
        self.setTextCursor(cursor)
        self.make_tasks(True)

    def set_task_done(self, block, done):
        """Tick a task off, or put it back on the list.

        A finished task drops to the foot of the note, where the
        finished ones gather; an unfinished one comes back where it
        stood among those still to do. The words keep the formatting
        they were given.
        """

        if not self.is_task(block) or self.task_is_done(block) == done:
            return
        if done:
            # Where it stands among those still to do, to come back to
            to_do = [other.position()
                     for other in self.task_blocks(done=False)]
            if block.position() in to_do:
                self.task_places[block.text()] = to_do.index(
                    block.position())
        home = self.task_home(block, done)
        edit = QtGui.QTextCursor(self.document())
        edit.beginEditBlock()
        self.strike_through(block, done)
        block = self.document().findBlock(block.position())
        if home is not False:
            block = self.move_block(block, home)
        fmt = block.blockFormat()
        fmt.setMarker(self.DONE if done else self.TO_DO)
        QtGui.QTextCursor(block).setBlockFormat(fmt)
        edit.endEditBlock()
        if not done:
            self.task_places.pop(block.text(), None)
        # Counted afresh: inside the one step a tick is while writing, Qt
        # has not yet numbered the change, and what the census kept from
        # before the move would be taken for what is there now
        self._census = None
        self.refresh_tasks()
        if self.edit_mode:
            self._census = None
            self.keep_cursor_on_the_list()

    def task_home(self, block, done):
        """Which line a task should follow once it is ticked, or unticked.

        A finished task goes to the very end of the note, below all of
        its words, so that the finished ones and their strip are always
        at the foot of it, even with tasks in the middle of what it
        says. An unfinished one goes back where it stood among those
        still to do, or after the last of them. False when it already
        sits there, and None when it belongs in front of everything.
        """

        tasks = [other for other in self.task_blocks()
                 if other.position() != block.position()]
        if done:
            last = self.document().lastBlock()
            if last.position() == block.position():
                return False
            return last
        if not tasks:
            return False
        else:
            to_do = [other for other in tasks if not self.task_is_done(other)]
            place = self.task_places.get(block.text())
            if place is not None and to_do and place < len(to_do):
                # Back where it stood when it was ticked off: in front of
                # the task that is now in its place
                if place == 0:
                    above = to_do[0].previous()
                    if (above.isValid()
                            and above.position() == block.position()):
                        return False
                    after = above if above.isValid() else None
                    if after is None:
                        first = self.document().firstBlock()
                        return (False if block.position() == first.position()
                                else None)
                    return after
                after = to_do[place - 1]
            else:
                after = to_do[-1] if to_do else None
        if after is None:
            first = self.document().firstBlock()
            return False if block.position() == first.position() else None
        previous = block.previous()
        if previous.isValid() and previous.position() == after.position():
            return False
        return after

    def move_block(self, block, after):
        """Take a line out of the text and put it back after another.

        ``after`` is the line it should follow, or None to put it in
        front of everything. Returns the line in its new place: the
        words are carried over as they are, bold and highlight and all.

        Qt keeps how a line looks -- its box, its place in a list, the
        strike through a finished task -- in the paragraph mark in front
        of it. So every line keeps its own mark here: the moved one
        leaves with its mark and comes back with a new one given its
        look. Taking the top line out used to leave the line below it
        on the top line's mark instead, and a task ticked off at the
        top struck through the task that took its place.
        """

        document = self.document()
        fmt = block.blockFormat()
        char_fmt = block.charFormat()
        runs = self.block_runs(block)
        # Qt's mark on a line stays with the paragraph mark behind it, which
        # goes with whatever is cut or split; see LINE_SPACED
        state = block.userState()

        # Where it goes, held by a cursor so that it follows the text
        # while the line is taken out
        home = QtGui.QTextCursor(
            after if after is not None else document.firstBlock())
        if after is not None:
            home.movePosition(QtGui.QTextCursor.MoveOperation.EndOfBlock)

        keep = QtGui.QTextCursor.MoveMode.KeepAnchor
        cutter = QtGui.QTextCursor(document)
        if block.previous().isValid():
            # Its words, and the mark in front of them, which is its own
            above_state = block.previous().userState()
            cutter.setPosition(block.position() - 1)
            cutter.setPosition(block.position() + block.length() - 1, keep)
            cutter.removeSelectedText()
            cutter.block().setUserState(above_state)
        else:
            # The top line has no mark in front of it to take along,
            # only the one behind it, which is the next line's. That
            # line is left on the top line's mark, so it is given back
            # its own look.
            below = block.next()
            if not below.isValid():
                return block
            below_fmt = below.blockFormat()
            below_char_fmt = below.charFormat()
            cutter.setPosition(block.position())
            cutter.setPosition(below.position(), keep)
            cutter.removeSelectedText()
            cutter.setBlockFormat(below_fmt)
            cutter.setBlockCharFormat(below_char_fmt)

        if after is not None:
            home.insertBlock(fmt, char_fmt)
        else:
            # In front of the top line: a new mark goes in front of its
            # words, given their own look, and the mark left at the very
            # top is given the moved line's
            top = home.block()
            top_state = top.userState()
            home.insertBlock(top.blockFormat(), top.charFormat())
            home.block().setUserState(top_state)
            home.movePosition(QtGui.QTextCursor.MoveOperation.PreviousBlock)
            home.setBlockFormat(fmt)
            home.setBlockCharFormat(char_fmt)
        home.block().setUserState(state)
        for text, char in runs:
            if char.isImageFormat():
                for _ in text:
                    home.insertImage(char.toImageFormat())
            else:
                home.insertText(text, char)
        return home.block()

    def block_runs(self, block):
        """A line's words, as stretches that each look one way."""

        runs = []
        it = block.begin()
        while not it.atEnd():
            fragment = it.fragment()
            if fragment.isValid():
                runs.append((fragment.text(), fragment.charFormat()))
            it += 1
        return runs

    def is_struck_through(self, block):
        """Whether any of a line's words, or what is typed next, is."""

        if block.charFormat().fontStrikeOut():
            return True
        return any(char.fontStrikeOut() for _, char in self.block_runs(block))

    def strike_through(self, block, on):
        """Draw a line through a finished task's words, or take it off."""

        cursor = QtGui.QTextCursor(block)
        cursor.movePosition(QtGui.QTextCursor.MoveOperation.StartOfBlock)
        cursor.movePosition(QtGui.QTextCursor.MoveOperation.EndOfBlock,
                            QtGui.QTextCursor.MoveMode.KeepAnchor)
        fmt = QtGui.QTextCharFormat()
        fmt.setFontStrikeOut(on)
        cursor.mergeCharFormat(fmt)
        # So that what is typed next carries on the same way
        block_fmt = block.charFormat()
        block_fmt.setFontStrikeOut(on)
        QtGui.QTextCursor(block).setBlockCharFormat(block_fmt)

    def list_markers(self):
        """What goes in front of each list item, and the room it takes.

        One entry per item: the stretch in front of its first line that
        is kept clear of Qt's own dot, and what to draw there instead --
        a dash, or a box to tick off on a line that carries one.
        """

        markers = []
        room = self.number_room()
        count = 0
        block = self.document().begin()
        while block.isValid():
            text_list = block.textList()
            number = None
            if self.is_task(block) and not self.task_is_done(block):
                # Counted whether or not it can be seen, so that the
                # numbers go on from one line to the next
                count += 1
                number = count if room else None
            if (text_list is not None and block.isVisible()
                    and text_list.format().style() in self.LIST_BULLETS
                    and block.layout().lineCount() > 0):
                markers.append(self.list_marker(block, room, number))
            block = block.next()
        return markers

    def list_marker(self, block, room=0, number=None):
        """What goes in front of one list item.

        ``room`` is how far a numbered task's words are pushed along to
        leave space for its number, and ``number`` the number, if any.
        """

        document = self.document()
        layout = block.layout()
        line = layout.lineAt(0)
        origin = layout.position()
        text_left = origin.x() + line.naturalTextRect().left()
        top = origin.y() + line.y()

        # Qt sizes its dot by the paragraph's own format, which need not
        # be the size of the words in it
        dot_metrics = QtGui.QFontMetricsF(
            block.charFormat().font().resolve(document.defaultFont()))
        dot_reach = (dot_metrics.horizontalAdvance(' ')
                     + dot_metrics.lineSpacing() / 3 + 2)
        reach = max(document.indentWidth() * self.list_level(block)
                    + (room if self.is_task(block) else 0),
                    dot_reach)
        height = max(line.height(), dot_metrics.height())
        # Stopping just short of the words leaves the text cursor whole
        # when it stands in front of them
        clear = QtCore.QRectF(text_left - reach, top - 1,
                              reach - 0.5, height + 2)

        # Looking like the item's first letter, whatever goes in front
        # grows with the words it stands before and is as readable
        font, color = self.marker_look(block)
        metrics = QtGui.QFontMetricsF(font)
        gap = metrics.height() * self.LIST_MARKER_GAP_FRACTION
        marker = {'clear': clear, 'font': font, 'color': color,
                  'position': block.position(), 'box': None,
                  'grip': None, 'number': None,
                  'done': self.task_is_done(block)}
        if self.is_task(block):
            side = metrics.height() * self.TASK_BOX_FRACTION
            # A numbered task's words are pushed along by the room its
            # number needs, and the box stays where it always was
            marker['box'] = QtCore.QRectF(
                text_left - room - gap - side,
                top + (line.height() - side) / 2, side, side)
            marker['pen'] = metrics.height() * self.TASK_BOX_PEN_FRACTION
            if number is not None:
                marker['number'] = f'{number}.'
                marker['number_end'] = QtCore.QPointF(
                    text_left - metrics.height()
                    * self.TASK_NUMBER_GAP_FRACTION,
                    top + line.ascent())
            if not marker['done']:
                # The grip it is dragged up and down the list by, just
                # in front of the box, and the whole of its line, over
                # which the grip shows
                box = marker['box']
                width = metrics.height() * self.TASK_GRIP_FRACTION
                marker['grip'] = QtCore.QRectF(
                    box.left() - width * 1.25, box.top(), width, side)
                row = document.documentLayout().blockBoundingRect(block)
                note = self.text_rect()
                marker['row'] = QtCore.QRectF(
                    note.left(), row.top(), note.width(), row.height())
        else:
            marker['start'] = QtCore.QPointF(
                text_left - gap - metrics.horizontalAdvance(self.LIST_MARKER),
                top + line.ascent())
        return marker

    def char_look(self, block, offset=0):
        """The font and colour of a letter in a paragraph.

        An empty paragraph has no letters, and answers with the look the
        next letter typed into it would have.
        """

        fmt = self.char_format_at(block, offset)
        font = fmt.font().resolve(self.document().defaultFont())
        brush = fmt.foreground()
        if brush.style() == Qt.BrushStyle.NoBrush:
            return font, QtGui.QColor(self.defaultTextColor())
        return font, brush.color()

    def char_format_at(self, block, offset=0):
        """How a letter in a paragraph is written, or how the next one
        typed into an empty paragraph would be."""

        position = block.position() + offset
        it = block.begin()
        while not it.atEnd():
            fragment = it.fragment()
            it += 1
            if fragment.isValid() and fragment.contains(position):
                return fragment.charFormat()
        return block.charFormat()

    def marker_look(self, block):
        """The font and colour of whatever stands in front of a list item.

        Those of the item's first letter, so that it grows with the words
        it stands before and is as readable -- but not the colour of a
        letter that is highlighted. That colour was chosen to be read on
        the highlight, and what stands in front of the line stands beside
        the highlight, on the box: in front of words highlighted in yellow
        the dash, the box of a task and its number all came out black on
        a black note. There they take the colour words have on the box.
        """

        font, color = self.char_look(block)
        highlight = self.run_background(self.char_format_at(block))
        if highlight is not None and highlight.alpha() > 0:
            color = self.text_color_over()
        return font, color

    def path_without_markers(self, option, markers):
        """Everything the text may be drawn over, less the dashes' room."""

        area = self.boundingRect().united(option.exposedRect)
        # Well beyond the box, so that a word too long for its line
        # still hangs over the edge the way it does without a list
        spare = max(area.width(), area.height())
        path = QtGui.QPainterPath()
        path.addRect(area.adjusted(-spare, -spare, spare, spare))
        room = QtGui.QPainterPath()
        for marker in markers:
            room.addRect(marker['clear'])
        return path.subtracted(room)

    def paint_list_markers(self, painter, markers):
        painter.save()
        for marker in markers:
            if marker['box'] is not None:
                self.paint_task_box(painter, marker)
                self.paint_task_number(painter, marker)
                self.paint_task_grip(painter, marker)
                continue
            painter.setFont(marker['font'])
            painter.setPen(marker['color'])
            painter.drawText(marker['start'], self.LIST_MARKER)
        painter.restore()
        self.paint_drop_line(painter, markers)

    def paint_task_number(self, painter, marker):
        """A task's number, ending just before its words."""

        if marker['number'] is None:
            return
        painter.save()
        painter.setFont(marker['font'])
        painter.setPen(marker['color'])
        width = QtGui.QFontMetricsF(marker['font']).horizontalAdvance(
            marker['number'])
        end = marker['number_end']
        painter.drawText(QtCore.QPointF(end.x() - width, end.y()),
                         marker['number'])
        painter.restore()

    def grip_shows(self, marker):
        """Whether a task's grip is drawn: under the mouse, or in hand."""

        if marker['grip'] is None:
            return False
        position = marker['position']
        dragged = self.task_drag['position'] if self.task_drag else None
        return position in (self.hovered_task, dragged)

    def paint_task_grip(self, painter, marker):
        """Six dots in two columns, the way Google Keep shows one."""

        if not self.grip_shows(marker):
            return
        grip = marker['grip']
        color = QtGui.QColor(marker['color'])
        color.setAlphaF(0.6)
        radius = QtGui.QFontMetricsF(marker['font']).height() * (
            self.TASK_GRIP_DOT_FRACTION / 2)
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        for column in (0.28, 0.72):
            for row in (0.15, 0.5, 0.85):
                painter.drawEllipse(
                    QtCore.QPointF(grip.x() + grip.width() * column,
                                   grip.y() + grip.height() * row),
                    radius, radius)
        painter.restore()

    def paint_drop_line(self, painter, markers):
        """Where a task being dragged would land, as a line across."""

        if not self.task_drag or self.task_drag.get('slot') is None:
            return
        rows = [marker for marker in markers if marker['grip'] is not None]
        if not rows:
            return
        slot = self.task_drag['slot']
        if slot < len(rows):
            y = rows[slot]['row'].top()
        else:
            y = rows[-1]['row'].bottom()
        left = rows[0]['box'].left()
        right = self.text_rect().right() - self.document().documentMargin()
        pen = QtGui.QPen(QtGui.QColor(self.defaultTextColor()),
                         max(rows[0]['box'].width() * 0.18, 0.05))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.save()
        painter.setPen(pen)
        painter.drawLine(QtCore.QPointF(left, y), QtCore.QPointF(right, y))
        painter.restore()

    def paint_task_box(self, painter, marker):
        """The box in front of a task, ticked or waiting."""

        box = marker['box']
        pen = QtGui.QPen(marker['color'], marker['pen'])
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        radius = box.width() * 0.2
        painter.drawRoundedRect(box, radius, radius)
        if not marker['done']:
            return
        # The tick, drawn across the box rather than fitted to it, so
        # that it looks the same at every size
        tick = QtGui.QPainterPath()
        tick.moveTo(box.x() + box.width() * 0.23,
                    box.y() + box.height() * 0.53)
        tick.lineTo(box.x() + box.width() * 0.43,
                    box.y() + box.height() * 0.74)
        tick.lineTo(box.x() + box.width() * 0.79,
                    box.y() + box.height() * 0.28)
        painter.drawPath(tick)

    def shows_done_bar(self):
        """Whether the note has finished tasks to show a strip for."""

        return self.done_count() > 0

    def done_bar_height(self):
        return self.text_line_height() * self.DONE_BAR_FRACTION

    def done_bar_rect(self):
        """The strip that heads the finished tasks.

        Under the words while they are folded away, and in the gap kept
        above the first of them once they are open.
        """

        rect = self.text_rect()
        height = self.done_bar_height()
        width = max(rect.width(), self.done_bar_width())
        top = rect.bottom()
        if not self.tasks_collapsed:
            done = self.task_blocks(done=True)
            if done:
                # The block's own box starts after the room kept above
                # it, which is exactly where the strip goes
                top = self.document().documentLayout().blockBoundingRect(
                    done[0]).top() - height
        return QtCore.QRectF(rect.x(), top, width, height)

    def done_bar_text(self):
        count = self.done_count()
        return f'{count} completed' if count != 1 else '1 completed'

    def done_bar_width(self):
        """How wide the strip has to be to say what it says in full."""

        inset = self.document().documentMargin()
        arrow = self.text_line_height() * self.DONE_ARROW_FRACTION
        words = QtGui.QFontMetricsF(self.done_bar_font()).horizontalAdvance(
            self.done_bar_text())
        return 2 * inset + arrow * 2.2 + words

    def done_bar_font(self):
        """The interface font, a little smaller than the note's lines."""

        font = self.get_text_font()
        metrics = QtGui.QFontMetricsF(font)
        size = QtGui.QFontInfo(font).pointSizeF()
        if metrics.height() > 0:
            font.setPointSizeF(
                size * self.text_line_height() * 0.75 / metrics.height())
        return font

    def paint_done_bar(self, painter):
        """Draw the strip of finished tasks, folded away or open."""

        if not self.shows_done_bar():
            return
        bar = self.done_bar_rect()
        inset = self.document().documentMargin()
        line_height = self.text_line_height()
        color = QtGui.QColor(self.defaultTextColor())

        painter.save()
        faint = QtGui.QColor(color)
        faint.setAlphaF(0.4)
        painter.setPen(QtGui.QPen(faint, max(line_height * 0.04, 0.05)))
        painter.drawLine(QtCore.QPointF(bar.x() + inset, bar.y()),
                         QtCore.QPointF(bar.right() - inset, bar.y()))

        # The arrow: pointing along while the finished tasks are folded
        # away, pointing down at them while they are open
        arrow = line_height * self.DONE_ARROW_FRACTION
        middle = bar.center().y()
        left = bar.x() + inset
        path = QtGui.QPainterPath()
        if self.tasks_collapsed:
            path.moveTo(left, middle - arrow)
            path.lineTo(left + arrow, middle)
            path.lineTo(left, middle + arrow)
        else:
            path.moveTo(left - arrow / 2, middle - arrow / 2)
            path.lineTo(left + arrow * 1.5, middle - arrow / 2)
            path.lineTo(left + arrow / 2, middle + arrow)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(path)
        painter.restore()

        room = QtCore.QRectF(left + arrow * 2.2, bar.y(),
                             bar.width() - 2 * inset - arrow * 2.2,
                             bar.height())
        font = self.done_bar_font()
        room, size = text_at_screen_size(
            painter, room, QtGui.QFontInfo(font).pointSizeF())
        if size >= UNREADABLE_SIZE:
            font.setPointSizeF(size)
            painter.setFont(font)
            painter.setPen(color)
            painter.drawText(
                room,
                int(Qt.AlignmentFlag.AlignVCenter
                    | Qt.AlignmentFlag.AlignLeft),
                self.done_bar_text())
        painter.restore()

    def toggle_task_at(self, pos):
        """Tick off the box at this point, if there is one.

        Returns whether there was. The box answers a little beyond
        itself, so that a small box on a note is still easy to hit.
        """

        for marker in self.list_markers():
            box = marker['box']
            if box is None:
                continue
            reach = box.width() * (self.TASK_BOX_REACH - 1) / 2
            if box.adjusted(-reach, -reach, reach, reach).contains(pos):
                block = self.document().findBlock(marker['position'])
                if not block.text() and not self.task_is_done(block):
                    # Nothing written, so nothing to finish: the press
                    # puts the cursor on the line instead, to write it.
                    # Ticked, it vanished into the finished ones and
                    # the cursor went on to the line above.
                    if self.edit_mode:
                        self.setTextCursor(QtGui.QTextCursor(block))
                    return True
                self.change_task(block, not self.task_is_done(block))
                return True
        return False

    def task_slot_at(self, pos):
        """Where among the tasks still to do a dragged one would land.

        A number from 0, in front of the first, to how many there are,
        after the last: the gap between the two lines the point falls
        nearest to.
        """

        rows = [marker for marker in self.list_markers()
                if marker['grip'] is not None]
        for index, marker in enumerate(rows):
            if pos.y() < marker['row'].center().y():
                return index
        return len(rows)

    def drop_task(self, drag):
        """Put a dragged task down where the line showed it would go.

        Only among the tasks still to do, as in Keep: the finished ones
        keep the order they were ticked off in. One step of undo.
        """

        slot = drag.get('slot')
        to_do = self.task_blocks(done=False)
        positions = [block.position() for block in to_do]
        if slot is None or drag['position'] not in positions:
            self.update()
            return
        index = positions.index(drag['position'])
        if slot in (index, index + 1):
            # Put down where it was taken up
            self.update()
            return
        if slot == 0:
            # In front of the first task: after whatever comes before
            # the list, or first of all
            first = to_do[0]
            after = first.previous() if first.previous().isValid() else None
        else:
            after = to_do[slot - 1]
        edit = QtGui.QTextCursor(self.document())
        edit.beginEditBlock()
        self.move_block(to_do[index], after)
        edit.endEditBlock()
        self.refresh_tasks()
        scene = self.scene()
        if scene is not None:
            scene.undo_stack.push(commands.ChangeTextFormat(
                [self], [self.toHtml()], [drag['html']]))

    def change_task(self, block, done):
        """Tick a task off, or put it back, as one undoable step.

        While the note is being written in, one step of the writing's
        own, which Ctrl+Z takes back whole with whatever was typed. Put
        on the board's list instead, its text set afresh threw away all
        the writing could undo, the tick included: Ctrl+Z did nothing.
        The board's list gets the whole of the writing, ticks and all,
        once it is done.
        """

        if self.edit_mode:
            # One step, the tidying after it included: as several, Ctrl+Z
            # took back the box before the words, and left it empty
            writing = QtGui.QTextCursor(self.document())
            writing.beginEditBlock()
            try:
                self.set_task_done(block, done)
            finally:
                writing.endEditBlock()
            self.refresh_tasks()
            return
        old_html = self.toHtml()
        self.set_task_done(block, done)
        scene = self.scene()
        if scene is not None:
            scene.undo_stack.push(commands.ChangeTextFormat(
                [self], [self.toHtml()], [old_html]))

    def url_underlines(self):
        """The lines under the web addresses in the note.

        Drawn rather than stored as formatting. The addresses are found
        afresh each time, so one being typed is underlined the moment it
        becomes an address, and nothing typed after it picks the
        underline up. Returns (line, thickness, colour) for each line of
        text an address sits on.
        """

        underlines = []
        block = self.document().begin()
        while block.isValid():
            if block.layout().lineCount() > 0:
                for match in self.URL_RE.finditer(block.text()):
                    # The same address a ctrl+click opens, without the
                    # sentence's punctuation after it
                    url = match.group().rstrip(self.URL_TRAILING_CHARS)
                    underlines.extend(self.underline_parts(
                        block, match.start(), match.start() + len(url)))
            block = block.next()
        return underlines

    def underline_parts(self, block, start, end):
        """An underline for this stretch of a paragraph, line by line."""

        layout = block.layout()
        origin = layout.position()
        font, color = self.char_look(block, start)
        metrics = QtGui.QFontMetricsF(font)
        parts = []
        for number in range(layout.lineCount()):
            line = layout.lineAt(number)
            first = max(start, line.textStart())
            last = min(end, line.textStart() + line.textLength())
            if first >= last:
                continue
            y = origin.y() + line.y() + line.ascent() + metrics.underlinePos()
            left = origin.x() + line.cursorToX(first)[0]
            right = origin.x() + line.cursorToX(last)[0]
            parts.append((QtCore.QLineF(left, y, right, y),
                          metrics.lineWidth(), color))
        return parts

    def paint_url_underlines(self, painter):
        underlines = self.url_underlines()
        if not underlines:
            return
        painter.save()
        for line, thickness, color in underlines:
            pen = QtGui.QPen(color, thickness)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            painter.setPen(pen)
            painter.drawLine(line)
        painter.restore()

    def keyPressEvent(self, event):
        # Enter starts a new paragraph, the way it does when typing
        # anywhere else. Editing ends by clicking outside the item, or
        # with Escape to throw the changes away.
        if (event.key() == Qt.Key.Key_Escape
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            self.exit_edit_mode(commit=False)
            event.accept()
            return
        if self.would_change_a_finished_task(event):
            # A finished task keeps the words it was ticked off with
            event.accept()
            return
        word_end = self.word_ended_by(event)
        spaced_from = self.line_making_more_lines(event)
        if (event.matches(QtGui.QKeySequence.StandardKey.Paste)
                or (event.text() and event.text().isprintable())):
            self.fit_cursor_to_words()
        if self.list_key_press(event):
            event.accept()
        else:
            if self.copy_key_press(event) or self.paste_key_press(event):
                event.accept()
            else:
                super().keyPressEvent(event)
            if event.key() == Qt.Key.Key_Space:
                self.start_list_if_typed()
            self.tidy_task()
            if self.tasks_numbered:
                # A tenth task needs room for a number two digits wide
                self.refresh_tasks()
            else:
                # And so does a tenth numbered line
                self.refresh_numbers()
        if spaced_from is not None:
            self.spread_spacing(spaced_from)
        # The line before a new one no longer is the last
        self.refresh_line_gaps()
        if word_end is not None:
            self.word_finished(word_end)
        self.cursor_may_have_moved()

    def line_making_more_lines(self, event):
        """Where a spaced line starts that this key is about to make more
        lines of: Enter, or a paste. None for anything else."""

        if (event.key() not in self.WORD_ENDING_KEYS
                and not event.matches(QtGui.QKeySequence.StandardKey.Paste)):
            return None
        cursor = self.textCursor()
        block = self.document().findBlock(cursor.selectionStart())
        return block.position() if self.line_is_spaced(block) else None

    def spread_spacing(self, start):
        """The lines just made stand apart like the one they came from:
        Qt starts each new line without the mark."""

        document = self.document()
        end = document.findBlock(self.textCursor().position())
        block = document.findBlock(start)
        while block.isValid() and block.position() <= end.position():
            if self.can_be_spaced(block):
                block.setUserState(self.LINE_SPACED)
            block = block.next()

    # The keys and characters that end a word being typed
    WORD_ENDING_KEYS = (Qt.Key.Key_Return, Qt.Key.Key_Enter)
    WORD_ENDING_CHARACTERS = ' .,;:!?)]}"”»'

    def word_ended_by(self, event):
        """Where the word a key finishes ends, if it finishes one."""

        if not self.edit_mode or self.textCursor().hasSelection():
            return None
        if (event.key() in self.WORD_ENDING_KEYS
                or (event.text() and event.text()
                    in self.WORD_ENDING_CHARACTERS)):
            return self.textCursor().position()
        return None

    def word_finished(self, position):
        """Put right a common slip just typed, and get ready to be asked
        about the words underlined in that line.

        The key that finished the word has been answered by now, and
        whatever it typed is after the word, so the word is still where
        it was.
        """

        if self.settings.valueOrDefault('Text/correct_slips'):
            self.correct_slip_before(position)
        if self.checks_spelling():
            block = self.document().findBlock(position)
            text = block.text()
            for start, end in speller.misspelt(text):
                speller.prepare_suggestions(text[start:end], text)

    def correct_slip_before(self, position):
        block = self.document().findBlock(position)
        slip = speller.slip_at_end(block.text()[:position - block.position()])
        if slip is None:
            return
        start, correction = slip
        self.replace_words(block.position() + start, position, correction)

    def replace_words(self, start, end, words):
        """Put words in place of a stretch of the text, in its own look.

        One step for Undo, which then gives back what was there.
        """

        cursor = QtGui.QTextCursor(self.document())
        # The look of its first letter: the one before it, which is what
        # Qt would take, may be in another colour or not highlighted
        cursor.setPosition(start + 1)
        charformat = cursor.charFormat()
        cursor.setPosition(start)
        cursor.setPosition(end, QtGui.QTextCursor.MoveMode.KeepAnchor)
        cursor.beginEditBlock()
        cursor.insertText(words, charformat)
        cursor.endEditBlock()
        self.update()

    def checks_spelling(self):
        """Whether words are underlined: only while being written in."""

        return (self.edit_mode
                and self.settings.valueOrDefault('Text/check_spelling'))

    def misspelt_words(self):
        """The words no language knows, as (block, start, end) each.

        The word the cursor is at the end of is still being typed, and
        is not called wrong until it is finished. Finished tasks stay as
        they were written.
        """

        if not self.checks_spelling():
            return []
        cursor = self.textCursor()
        found = []
        block = self.document().begin()
        while block.isValid():
            if (block.layout().lineCount() > 0
                    and not self.task_is_done(block)):
                for start, end in speller.misspelt(block.text()):
                    if (block == cursor.block()
                            and not cursor.hasSelection()
                            and cursor.positionInBlock() == end):
                        continue
                    found.append((block, start, end))
            block = block.next()
        return found

    def misspelt_word_at_cursor(self):
        """The underlined word the cursor is in or at the end of, as
        (start, end) in the whole text and the line it is in; or None.
        """

        cursor = self.textCursor()
        block = cursor.block()
        if not self.checks_spelling() or self.task_is_done(block):
            return None
        at = cursor.positionInBlock()
        for start, end in speller.misspelt(block.text()):
            if start <= at <= end:
                return (block.position() + start, block.position() + end,
                        block.text())
        return None

    # The colour of the line under a word no language knows
    MISSPELT_COLOR = QtGui.QColor(235, 70, 70)

    def paint_misspelt(self, painter):
        words = self.misspelt_words()
        if not words:
            return
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for block, start, end in words:
            for line, thickness, color in self.underline_parts(
                    block, start, end):
                painter.setPen(QtGui.QPen(self.MISSPELT_COLOR, thickness))
                painter.drawPath(self.wavy_line(line, thickness))
        painter.restore()

    @staticmethod
    def wavy_line(line, thickness):
        """A line that waves up and down along a straight one."""

        height = thickness * 1.5
        step = thickness * 2
        path = QtGui.QPainterPath(line.p1())
        x = line.x1()
        y = line.y1()
        up = True
        while x < line.x2():
            next_x = min(x + step, line.x2())
            path.quadTo((x + next_x) / 2, y - height if up else y + height,
                        next_x, y)
            x = next_x
            up = not up
        return path

    def tidy_task(self):
        """Keep a box and the line it sits on in step, after a key press.

        Qt's own Backspace takes a line out of its list without knowing
        about the box in front of it.
        """

        block = self.textCursor().block()
        if self.is_task(block) and self.list_level(block) == 0:
            self.set_task(block, False)

    # The keys that change words rather than move about in them, beyond
    # the ones that simply type a letter
    EDITING_KEYS = (Qt.Key.Key_Backspace, Qt.Key.Key_Delete,
                    Qt.Key.Key_Return, Qt.Key.Key_Enter,
                    Qt.Key.Key_Tab, Qt.Key.Key_Backtab)
    EDITING_SEQUENCES = (QtGui.QKeySequence.StandardKey.Paste,
                         QtGui.QKeySequence.StandardKey.Cut,
                         QtGui.QKeySequence.StandardKey.Undo,
                         QtGui.QKeySequence.StandardKey.Redo)

    def is_editing_key(self, event):
        """Whether a key changes the words, rather than moving about."""

        if event.key() in self.EDITING_KEYS:
            return True
        if any(event.matches(sequence)
               for sequence in self.EDITING_SEQUENCES):
            return True
        text = event.text()
        return bool(text) and text.isprintable()

    def would_change_a_finished_task(self, event):
        """Whether a key would change the words of a finished task.

        Those stay as they were when they were ticked off; to change one,
        it goes back on the list first. The cursor can still be put in
        one, moved about, and the words picked out and copied. Typing
        into one had the words struck through as they came, since that
        is how a finished task is written.
        """

        if not self.done_count() or not self.is_editing_key(event):
            return False
        cursor = self.textCursor()
        document = self.document()
        block = document.findBlock(cursor.selectionStart())
        last = document.findBlock(cursor.selectionEnd())
        while block.isValid():
            if self.task_is_done(block):
                return True
            if block.position() >= last.position():
                break
            block = block.next()
        if cursor.hasSelection():
            return False
        # Deleting over the end or the start of a line joins its
        # neighbour to it, and that neighbour may be a finished task
        here = cursor.block()
        if (event.key() == Qt.Key.Key_Delete and cursor.atBlockEnd()
                and self.task_is_done(here.next())):
            return True
        return (event.key() == Qt.Key.Key_Backspace and cursor.atBlockStart()
                and self.task_is_done(here.previous()))

    def keep_cursor_on_the_list(self):
        """Take the text cursor off a finished task, onto the list.

        Ticking off the task being written in left the cursor in it, so
        whatever was typed next went into a finished task -- folded away
        out of sight, and struck through.
        """

        if not self.task_is_done(self.textCursor().block()):
            return
        to_do = self.task_blocks(done=False)
        if not to_do:
            return
        cursor = QtGui.QTextCursor(to_do[-1])
        cursor.movePosition(QtGui.QTextCursor.MoveOperation.EndOfBlock)
        self.setTextCursor(cursor)

    def sceneEvent(self, event):
        # Qt hands Tab and Shift+Tab straight to the text, past
        # keyPressEvent, so a list would never hear of them
        if (event.type() == QtCore.QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)
                and (self.would_change_a_finished_task(event)
                     or self.list_key_press(event))):
            event.accept()
            self.cursor_may_have_moved()
            return True
        if self.pin is not None and self.edit_mode:
            with self.board_kept_still():
                return super().sceneEvent(event)
        return super().sceneEvent(event)

    def add_to_mimedata(self, mimedata):
        mimedata.setText(self.text_for_other_programs())

    # How a task is marked in words, where there is no box to draw
    TASK_TO_DO_TEXT = '☐'
    TASK_DONE_TEXT = '☑'

    def text_for_other_programs(self):
        """The note as plain text, with what is drawn in front of lines.

        Qt's own plain text has only what was typed, so a list lost its
        dashes, a task list its boxes and its numbers, and a numbered
        list its numbers -- pasted elsewhere, a list was no longer a
        list. Here each line carries them as words, the title goes on
        top, and a table's rows go one to a line with a tab between the
        cells, which is how other programs take a table as text.
        """

        lines = self.lines_for_other_programs(self.document())
        return passages([self.title, '\n'.join(lines)])

    def lines_for_other_programs(self, document, count=0):
        """Each line of a document with its dash, box or number.

        The document is the note's own, or the part of it picked out to
        be copied; ``count`` is how many tasks still to do come before
        it, so that a part keeps the numbers it shows on the note.
        """

        lines = []
        done_table = None
        block = document.begin()
        while block.isValid():
            table = QtGui.QTextCursor(block).currentTable()
            if table is not None:
                # Written whole at its first paragraph, and passed over
                # for the rest of them
                if table.firstPosition() != done_table:
                    done_table = table.firstPosition()
                    lines.extend(self.table_as_text(table))
                block = block.next()
                continue
            words = plain_words(block.text())
            level = self.list_level(block)
            indent = '\t' * max(0, level - 1)
            if self.is_task(block):
                if self.task_is_done(block):
                    front = f'{self.TASK_DONE_TEXT} '
                else:
                    # The same count as the numbers drawn on the note
                    count += 1
                    front = f'{self.TASK_TO_DO_TEXT} '
                    if self.tasks_numbered:
                        front += f'{count}. '
                lines.append(indent + front + words)
            elif level:
                text_list = block.textList()
                if text_list.format().style() in self.LIST_BULLETS:
                    front = self.LIST_START
                else:
                    front = f'{text_list.itemText(block)} '
                lines.append(indent + front + words)
            else:
                lines.append(words)
            block = block.next()
        return lines

    def copy_key_press(self, event):
        """Answer Copy and Cut while writing.

        Qt hands other programs only the words typed: copying a task
        list from inside a note left its numbers and its title behind.
        And a stretch within one line it handed over with an empty line
        in front; see words_for_other_programs. Returns whether the key
        was answered here: with nothing picked out, Qt has it.
        """

        cut = event.matches(QtGui.QKeySequence.StandardKey.Cut)
        if not (cut or event.matches(QtGui.QKeySequence.StandardKey.Copy)):
            return False
        mimedata = self.selection_for_other_programs()
        if mimedata is None:
            return False
        QtWidgets.QApplication.clipboard().setMimeData(mimedata)
        if cut:
            cursor = self.textCursor()
            cursor.removeSelectedText()
            self.setTextCursor(cursor)
        return True

    # The smallest and largest pasted words are brought to, in points: as
    # far as the size buttons go
    PASTED_SIZES = (4, 400)

    def paste_key_press(self, event):
        """Answer Paste while writing: the words come in at the size of
        the words they are put among.

        Qt's own paste kept the sizes the words had where they were
        copied from. A size here is in the note's own points, and a note
        is as big as its points times its own scale -- one note written
        at ten points and made four hundred times bigger, another at
        fourteen and left as it was. Words copied from the one came into
        the other at ten points, a fraction of the words beside them; a
        web page's came in at whatever its pixels were. Returns whether
        the key was answered here.
        """

        if not event.matches(QtGui.QKeySequence.StandardKey.Paste):
            return False
        return self.paste_mimedata(QtWidgets.QApplication.clipboard()
                                   .mimeData())

    def paste_mimedata(self, mimedata):
        """Put what was copied where the cursor is, fitted to the note.

        Only what comes with its own formatting needs it: plain words
        are typed in the format already at the cursor. Returns whether
        anything was put in.
        """

        if mimedata is None:
            return False
        if self.paste_into_cells(mimedata):
            self.follow_reading_font()
            return True
        page = self.copied_page(mimedata)
        if page is None:
            return False
        cursor = self.textCursor()
        fragment = self.fitted_fragment(page, self.size_for_words_at(cursor))
        if fragment is None:
            return False
        cursor.insertFragment(fragment)
        self.setTextCursor(cursor)
        # Words come in naming the font they were written in
        self.follow_reading_font()
        return True

    def paste_into_cells(self, mimedata):
        """Paste cells copied from a table one to a cell, from the cell
        the cursor is in to the right and down.

        Qt put them all into that one cell, as a table inside it: moving
        a column of a table already filled in meant copying it over a
        cell at a time. What the cells pasted over held is replaced, as
        in a spreadsheet, and the table grows the rows and columns that
        what was copied needs. The cells keep their own look -- a header
        stays a header -- and the words are made readable on it. Returns
        whether cells were pasted.
        """

        table = self.current_table()
        if table is None:
            return False
        cursor = self.textCursor()
        grid = self.copied_cells(mimedata, self.size_for_words_at(cursor))
        if grid is None:
            return False
        if cursor.hasComplexSelection():
            row, _rows, column, _columns = cursor.selectedTableCells()
        else:
            cell = table.cellAt(cursor)
            row, column = cell.row(), cell.column()
        rows, columns = len(grid), len(grid[0])

        # One step to undo, table grown and cells filled
        edit = QtGui.QTextCursor(self.document())
        edit.beginEditBlock()
        if row + rows > table.rows():
            table.appendRows(row + rows - table.rows())
        if column + columns > table.columns():
            table.appendColumns(column + columns - table.columns())
            self.spread_column_widths(table)
        last = (row, column)
        for down, line in enumerate(grid):
            for across, fragment in enumerate(line):
                at = (row + down, column + across)
                cell = table.cellAt(*at)
                if (cell.row(), cell.column()) != at:
                    # Covered by a cell merged across it
                    continue
                words = cell.firstCursorPosition()
                words.setPosition(cell.lastCursorPosition().position(),
                                  QtGui.QTextCursor.MoveMode.KeepAnchor)
                if fragment is None:
                    words.removeSelectedText()
                else:
                    words.insertFragment(fragment)
                self.words_readable_in(table.cellAt(*at))
                last = at
        edit.endEditBlock()
        self.setTextCursor(table.cellAt(*last).lastCursorPosition())
        return True

    def copied_cells(self, mimedata, size):
        """What is in each of the cells on the clipboard, as rows, fitted
        to this size; None for an empty cell. None altogether when what
        was copied is not cells: words, a single cell, or a table with
        words around it go in as before."""

        page = self.copied_page(mimedata)
        if page is not None:
            fitted = self.fitted_fragment(page, size)
            if fitted is None:
                return None
            copied = QtGui.QTextDocument()
            copied.setDefaultFont(self.document().defaultFont())
            QtGui.QTextCursor(copied).insertFragment(fitted)
            return self.cells_of(copied)
        if mimedata.hasText():
            rows = tables.table_from_text(mimedata.text())
            if rows and len(rows) * len(rows[0]) > 1:
                return [[QtGui.QTextDocumentFragment.fromPlainText(words)
                         if words else None for words in line]
                        for line in rows]
        return None

    def cells_of(self, document):
        """The cells of the one table a document holds and nothing else
        besides, as rows of what is in each; None otherwise."""

        found = [frame for frame in document.rootFrame().childFrames()
                 if isinstance(frame, QtGui.QTextTable)]
        if len(found) != 1:
            return None
        table = found[0]
        if table.rows() * table.columns() < 2:
            return None
        block = document.begin()
        while block.isValid():
            if (QtGui.QTextCursor(block).currentTable() is None
                    and block.text().strip()):
                return None
            block = block.next()
        grid = []
        for row in range(table.rows()):
            line = []
            for column in range(table.columns()):
                cell = table.cellAt(row, column)
                words = cell.firstCursorPosition()
                words.setPosition(cell.lastCursorPosition().position(),
                                  QtGui.QTextCursor.MoveMode.KeepAnchor)
                if (cell.row(), cell.column()) != (row, column) \
                        or not words.hasSelection():
                    line.append(None)
                else:
                    line.append(words.selection())
            grid.append(line)
        return grid

    def words_readable_in(self, cell):
        """Make the words of a coloured cell readable on its colour."""

        background = cell.format().background()
        if background.style() == Qt.BrushStyle.NoBrush:
            return
        charformat = QtGui.QTextCharFormat()
        charformat.setForeground(self.text_color_over(background.color()))
        words = cell.firstCursorPosition()
        words.setPosition(cell.lastCursorPosition().position(),
                          QtGui.QTextCursor.MoveMode.KeepAnchor)
        words.mergeCharFormat(charformat)

    def drawn_size(self, charformat):
        """The size, in points, words in this format are drawn at."""

        return (charformat.fontPointSize()
                or QtGui.QFontInfo(self.font()).pointSizeF())

    def size_for_words_at(self, cursor):
        """The size words put in at the cursor take, in points: the size
        of the words they are put among.

        An empty line is the exception. It has no words, only the size it
        gives what is written in it, which making the note bigger left
        behind until 18.5: on the real board a third of the empty lines
        were still at nine points in notes at fourteen to nineteen, and
        words pasted or typed into one came in at half the size of the
        rest. An empty line at the size of the words before it or after
        it keeps its own; one at neither takes the size of the words
        before it.
        """

        own = cursor.charFormat().fontPointSize()
        block = cursor.block()
        if cursor.hasSelection() or block.length() > 1:
            return own if own > 0 else self.usual_point_size()
        own = self.drawn_size(cursor.charFormat())
        around = [size for size in (self.words_size_beside(block, -1),
                                    self.words_size_beside(block, 1))
                  if size is not None]
        if not around or any(abs(own - size) < 0.01 for size in around):
            return own
        return around[0]

    def words_size_beside(self, block, step):
        """The size of the nearest words before an empty line (step -1)
        or after it (step 1), or None when there are none."""

        block = block.previous() if step < 0 else block.next()
        while block.isValid():
            if block.length() > 1:
                cursor = QtGui.QTextCursor(block)
                if step < 0:
                    # The format of its last letter rather than its first
                    cursor.movePosition(
                        QtGui.QTextCursor.MoveOperation.EndOfBlock)
                return self.drawn_size(cursor.charFormat())
            block = block.previous() if step < 0 else block.next()
        return None

    def fit_cursor_to_words(self):
        """In an empty line left at another size, give the cursor the size
        of the words around it, for what is typed or pasted next.

        The size goes on the cursor alone, as a size chosen before typing
        does: nothing in the note changes until words come in.
        """

        cursor = self.textCursor()
        if cursor.hasSelection() or cursor.block().length() > 1:
            return
        size = self.size_for_words_at(cursor)
        if abs(size - self.drawn_size(cursor.charFormat())) < 0.01:
            return
        charformat = QtGui.QTextCharFormat()
        charformat.setFontPointSize(size)
        cursor.mergeCharFormat(charformat)
        self.setTextCursor(cursor)

    # What a note hands over for pasting into a note; see
    # selection_for_other_programs
    NOTE_FORMAT = 'application/x-blackboard-note'

    def copied_page(self, mimedata):
        """The HTML of what was copied, for pasting into a note: a note's
        own, its tasks still tasks, when it came from one; None when
        there is none."""

        if mimedata.hasFormat(self.NOTE_FORMAT):
            return bytes(mimedata.data(self.NOTE_FORMAT)).decode('utf-8')
        if mimedata.hasHtml():
            return mimedata.html()
        return None

    def fitted_fragment(self, html, size):
        """What was copied, with its words brought to this size.

        The size most of its words are written at becomes this one, and
        the rest keep their size next to that: a heading copied with its
        paragraph is still bigger than the paragraph. Copied from another
        program, it also leaves its own typeface and the backgrounds
        behind -- a page's white behind every word would read here as a
        highlight -- and takes the note's. From another note it keeps
        its highlights, which are its own.
        """

        copied = QtGui.QTextDocument()
        copied.setDefaultFont(self.document().defaultFont())
        copied.setHtml(html)
        if copied.isEmpty():
            return None
        own = 'name="qrichtext"' in html
        default = QtGui.QFontInfo(copied.defaultFont()).pointSizeF()
        letters = {}
        runs = []
        block = copied.begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                it += 1
                if not fragment.isValid():
                    continue
                run_size = fragment.charFormat().fontPointSize() or default
                letters[run_size] = letters.get(run_size, 0) + \
                    fragment.length()
                runs.append((fragment.position(), fragment.length(),
                             run_size, fragment.charFormat()))
            block = block.next()
        if not runs:
            return QtGui.QTextDocumentFragment(copied)
        usual = max(letters, key=letters.get)
        factor = size / usual if usual > 0 else 1
        smallest, largest = self.PASTED_SIZES
        cursor = QtGui.QTextCursor(copied)
        for position, length, run_size, run_format in runs:
            cursor.setPosition(position)
            cursor.setPosition(position + length,
                               QtGui.QTextCursor.MoveMode.KeepAnchor)
            # The run's own format, for its bold, italics and links
            charformat = QtGui.QTextCharFormat(run_format)
            if not own:
                # Cleared rather than set to nothing: what is cleared
                # falls back to the note's own
                charformat.clearBackground()
                charformat.clearProperty(
                    QtGui.QTextFormat.Property.FontFamilies)
            # Most of it brought exactly to the size, the rest by the same
            # step; kept to a hundredth, as the size buttons are
            fitted = size if run_size == usual else run_size * factor
            charformat.setFontPointSize(
                round(min(largest, max(smallest, fitted)), 2))
            # In the colour words take here, on the box or on their own
            # highlight: copied from a page with a white background,
            # they came in black on a dark box. Set before the words go
            # in, so that the paste is one step to undo
            charformat.setForeground(QtGui.QBrush(
                self.text_color_over(self.run_background(charformat))))
            cursor.setCharFormat(charformat)
        return QtGui.QTextDocumentFragment(copied)

    def selection_for_other_programs(self):
        """The words picked out while writing, the way the note shows them.

        Plain text for programs that take only that, and a page for the
        ones that take more -- a browser, a word processor, an email --
        with the words formatted as they are here and each task written
        out with its box and number in front. Picking out the whole
        note brings its title along, as copying it from the board does.
        Words within one line go as words; see words_for_other_programs.
        """

        cursor = self.textCursor()
        if not cursor.hasSelection():
            return None
        document = self.document()
        start = cursor.selectionStart()
        whole = (start == 0
                 and cursor.selectionEnd() >= document.characterCount() - 1)
        first = document.findBlock(start)
        if not whole and first == document.findBlock(cursor.selectionEnd()):
            return self.words_for_other_programs(cursor)

        # Put straight into a document of its own: passed through HTML,
        # a list at the very top loses its first item's box
        picked = QtGui.QTextDocument()
        picked.setDefaultFont(document.defaultFont())
        QtGui.QTextCursor(picked).insertFragment(cursor.selection())
        first_line = picked.firstBlock()
        if (start > 0 and picked.blockCount() > 1 and not first_line.text()
                and not self.is_task(first_line)):
            # Qt starts a part picked out below the top with an empty
            # line of its own. Taking the line away this way leaves the
            # one after it with its box and its place in the list.
            QtGui.QTextCursor(picked).deleteChar()
        # The part keeps the numbers it has on the note
        count = len([block for block in self.task_blocks(done=False)
                     if block.position() < first.position()])
        title = self.title if whole else ''

        mimedata = QtCore.QMimeData()
        lines = self.lines_for_other_programs(picked, count)
        mimedata.setText(passages([title, '\n'.join(lines)]))

        def page_of(document):
            page = reading.stored_html(document.toHtml())
            if title:
                body = page.find('>', page.find('<body')) + 1
                page = (page[:body]
                        + f'\n<p><b>{html.escape(title)}</b></p>'
                        + page[body:])
            return page

        # For pasting into a note: its tasks still tasks. With the boxes
        # written into the words for other programs, a task list pasted
        # back came in as lines of "☐" with a stray one at the end
        mimedata.setData(self.NOTE_FORMAT,
                         QtCore.QByteArray(page_of(picked).encode('utf-8')))
        self.write_task_marks(picked, count)
        mimedata.setHtml(page_of(picked))
        return mimedata

    def words_for_other_programs(self, cursor):
        """Words picked out within one line: the words alone, as they
        look, without the line's box, dash or number.

        This was left to Qt, which starts a stretch of a line below the
        top with an empty line, and hands the words over as the list
        item or task the line is -- the plain words too began with an
        empty line. Pasted on the empty task below a task list, the
        words went onto a line of their own under an empty box.
        """

        picked = QtGui.QTextDocument()
        picked.setDefaultFont(self.document().defaultFont())
        QtGui.QTextCursor(picked).insertFragment(cursor.selection())
        while picked.blockCount() > 1 and not picked.firstBlock().text():
            QtGui.QTextCursor(picked).deleteChar()
        line = picked.firstBlock()
        if line.textList() is not None:
            line.textList().remove(line)
        fmt = line.blockFormat()
        fmt.setMarker(self.NO_MARK)
        fmt.setIndent(0)
        fmt.setLeftMargin(0)
        fmt.setTopMargin(0)
        QtGui.QTextCursor(line).setBlockFormat(fmt)
        page = reading.stored_html(picked.toHtml())
        mimedata = QtCore.QMimeData()
        mimedata.setText(plain_words(cursor.selectedText()))
        mimedata.setHtml(page)
        mimedata.setData(self.NOTE_FORMAT,
                         QtCore.QByteArray(page.encode('utf-8')))
        return mimedata

    def write_task_marks(self, document, count=0):
        """Put each task's box and number into its words.

        Other programs know nothing of a box drawn in front of a line,
        and Qt hands a task over as a plain list item: pasted, a task
        list came out as dots. Written into the words, they arrive.
        """

        block = document.begin()
        while block.isValid():
            if self.is_task(block):
                if self.task_is_done(block):
                    front = f'{self.TASK_DONE_TEXT} '
                else:
                    count += 1
                    front = f'{self.TASK_TO_DO_TEXT} '
                    if self.tasks_numbered:
                        front += f'{count}. '
                level = self.list_level(block)
                cursor = QtGui.QTextCursor(block)
                if block.textList() is not None:
                    block.textList().remove(block)
                fmt = cursor.blockFormat()
                fmt.setMarker(self.NO_MARK)
                fmt.setIndent(max(0, level - 1))
                # The room kept for a drawn number, and above the
                # finished ones for their strip, mean nothing elsewhere
                fmt.setLeftMargin(0)
                fmt.setTopMargin(0)
                cursor.setBlockFormat(fmt)
                # Looking like the words after it, but never struck
                # through: a finished task's box is not crossed out
                look = QtGui.QTextCursor(block)
                if block.length() > 1:
                    look.movePosition(
                        QtGui.QTextCursor.MoveOperation.NextCharacter)
                char = look.charFormat()
                char.setFontStrikeOut(False)
                cursor.insertText(front, char)
            block = block.next()

    def table_as_text(self, table):
        """A table's rows, each a line with a tab between its cells.

        A cell merged over others is written once, where it starts, and
        the ones it covers are left empty, so that every row still has
        its cells under the right columns.
        """

        rows = []
        for r in range(table.rows()):
            cells = []
            for c in range(table.columns()):
                cell = table.cellAt(r, c)
                if cell.row() != r or cell.column() != c:
                    cells.append('')
                    continue
                cursor = cell.firstCursorPosition()
                cursor.setPosition(cell.lastCursorPosition().position(),
                                   QtGui.QTextCursor.MoveMode.KeepAnchor)
                # A cell is one field: its paragraphs run on in it
                words = cursor.selectedText().replace('\u2029', ' ')
                cells.append(plain_words(words).replace('\n', ' '))
            rows.append('\t'.join(cells))
        return rows


def is_stamp(item):
    return getattr(item, 'TYPE', None) == BeeStampItem.TYPE


def size_on_board(item):
    """How many units of the board one of the item's own takes up: the
    square root of how much it grows an area, which for a plain scale
    is the scale."""

    return math.sqrt(abs(item.sceneTransform().determinant())) or 1


def stamps_on(item):
    """The stamps put on an item, not those on what it holds."""

    return [child for child in item.childItems() if is_stamp(child)]


def copy_stamps(original, copy):
    """Put the stamps of one item on its copy, where they were."""

    for stamp in stamps_on(original):
        stamp.create_copy().setParentItem(copy)


def stamp_symbol(kind, text=''):
    """The outline of a stamp, filled to draw it, in a box
    ``BeeStampItem.SIZE`` tall centred on the origin.

    Drawn here rather than taken from icon files, so that the same
    shapes make the stamp on the board, its button and the cursor.
    """

    size = BeeStampItem.SIZE
    round_line = QtGui.QPainterPathStroker()
    round_line.setWidth(size * 0.2)
    round_line.setCapStyle(Qt.PenCapStyle.RoundCap)
    round_line.setJoinStyle(Qt.PenJoinStyle.RoundJoin)

    def line(*points):
        path = QtGui.QPainterPath()
        path.moveTo(*points[0])
        for point in points[1:]:
            path.lineTo(*point)
        return round_line.createStroke(path)

    def rounded(*points, radius):
        """A shape with these corners, filled, its corners rounded."""

        shape = stamp_shape(*points)
        edge = QtGui.QPainterPathStroker()
        edge.setWidth(2 * radius)
        edge.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        return shape.united(edge.createStroke(shape))

    def letters(words, height=1.0):
        font = QtGui.QFont(BeeAssets.STAND_IN_FONT)
        font.setBold(True)
        font.setPixelSize(round(size * height))
        path = QtGui.QPainterPath()
        path.addText(0, 0, font, words)
        # Centred on the letters' height from the line they stand on to
        # the top of a capital, so a word sits as high as a symbol
        metrics = QtGui.QFontMetricsF(font)
        width = metrics.horizontalAdvance(words)
        return path.translated(-width / 2, metrics.capHeight() / 2)

    if kind == BeeStampItem.CHECK:
        path = line((-0.38 * size, 0.02 * size), (-0.12 * size, 0.28 * size),
                    (0.38 * size, -0.3 * size))
    elif kind == BeeStampItem.CROSS:
        reach = 0.3 * size
        path = line((-reach, -reach), (reach, reach)).united(
            line((-reach, reach), (reach, -reach)))
    elif kind == BeeStampItem.EYE:
        lid = QtGui.QPainterPath()
        lid.moveTo(-0.48 * size, 0)
        lid.quadTo(0, -0.46 * size, 0.48 * size, 0)
        lid.quadTo(0, 0.46 * size, -0.48 * size, 0)
        thin = QtGui.QPainterPathStroker()
        thin.setWidth(size * 0.11)
        thin.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        iris = QtGui.QPainterPath()
        iris.addEllipse(QtCore.QPointF(0, 0), 0.18 * size, 0.18 * size)
        path = thin.createStroke(lid).united(iris)
    elif kind == BeeStampItem.WARNING:
        # A warning sign: the "!" in it is drawn dark, see stamp_marks
        path = rounded((0, -0.40 * size), (0.44 * size, 0.36 * size),
                       (-0.44 * size, 0.36 * size), radius=0.07 * size)
    elif kind == BeeStampItem.HOURGLASS:
        # The glass between its two ends; the sand, dark, is in
        # stamp_marks
        ends = QtGui.QPainterPathStroker()
        ends.setWidth(size * 0.12)
        ends.setCapStyle(Qt.PenCapStyle.RoundCap)
        path = rounded((-0.25 * size, -0.40 * size),
                       (0.25 * size, -0.40 * size), (0.05 * size, 0),
                       (0.25 * size, 0.40 * size),
                       (-0.25 * size, 0.40 * size), (-0.05 * size, 0),
                       radius=0.04 * size)
        for y in (-0.43 * size, 0.43 * size):
            end = QtGui.QPainterPath()
            end.moveTo(-0.30 * size, y)
            end.lineTo(0.30 * size, y)
            path = path.united(ends.createStroke(end))
    elif kind == BeeStampItem.TEXT:
        path = letters(text or ' ')
    else:
        # Larger than words: a single mark, as tall as the others
        path = letters('?', height=1.3)
    return path.simplified()


def stamp_shape(*points):
    """A closed shape through the given corners."""

    path = QtGui.QPainterPath()
    path.moveTo(*points[0])
    for point in points[1:]:
        path.lineTo(*point)
    path.closeSubpath()
    return path


def stamp_marks(kind):
    """What is drawn dark inside a stamp, over its colour, as its
    outline is: the "!" of the warning, the sand in the hourglass.
    Nothing, for the others: they are one colour and their outline.

    In the same units as stamp_symbol.
    """

    size = BeeStampItem.SIZE
    path = QtGui.QPainterPath()
    if kind == BeeStampItem.WARNING:
        bar = QtGui.QPainterPathStroker()
        bar.setWidth(size * 0.13)
        bar.setCapStyle(Qt.PenCapStyle.RoundCap)
        stroke = QtGui.QPainterPath()
        stroke.moveTo(0, -0.15 * size)
        stroke.lineTo(0, 0.08 * size)
        path = bar.createStroke(stroke)
        path.addEllipse(QtCore.QPointF(0, 0.24 * size),
                        0.07 * size, 0.07 * size)
    elif kind == BeeStampItem.HOURGLASS:
        # What is left at the top, the heap at the bottom, and the
        # thread of sand falling between
        thread = QtGui.QPainterPathStroker()
        thread.setWidth(size * 0.035)
        fall = QtGui.QPainterPath()
        fall.moveTo(0, -0.07 * size)
        fall.lineTo(0, 0.2 * size)
        path = stamp_shape(
            (-0.13 * size, -0.25 * size), (0.13 * size, -0.25 * size),
            (0, -0.07 * size)).united(stamp_shape(
                (-0.17 * size, 0.33 * size), (0.17 * size, 0.33 * size),
                (0, 0.14 * size))).united(thread.createStroke(fall))
    return path.simplified()


@register_item
class BeeStampItem(BeeItemMixin, QtWidgets.QGraphicsItem):
    """A mark put on an item: a question, an eye, a cross, a tick, a
    warning, an hourglass, or a few words. It goes where the item goes
    and stays on top of it.

    Held by the item it is put on, the way a picture holds what was
    sketched on it, so it is carried, copied, deleted and saved with
    it. It stays upright and in proportion whatever is done to what
    holds it -- turned, flipped or stretched -- and takes up only how
    big that is; see stand_upright. It can be made bigger or smaller,
    and nothing else.
    """

    TYPE = 'stamp'

    QUESTION = 'question'
    EYE = 'eye'
    CROSS = 'cross'
    CHECK = 'check'
    WARNING = 'warning'
    HOURGLASS = 'hourglass'
    TEXT = 'text'
    KINDS = (QUESTION, EYE, CROSS, CHECK, WARNING, HOURGLASS, TEXT)

    NAMES = {
        QUESTION: 'Question',
        EYE: 'Eye',
        CROSS: 'Cross',
        CHECK: 'Check',
        WARNING: 'Warning',
        HOURGLASS: 'Hourglass',
        TEXT: 'Text',
    }

    # Each symbol in a colour of its own, so they tell apart at a
    # glance; the words in white. All of them with a dark outline,
    # which is what keeps them readable over a picture of any colour.
    COLORS = {
        QUESTION: (245, 197, 24),
        EYE: (59, 158, 255),
        CROSS: (229, 72, 77),
        CHECK: (48, 164, 108),
        WARNING: (250, 140, 30),
        HOURGLASS: (160, 110, 235),
        TEXT: (255, 255, 255),
    }
    OUTLINE_COLOR = (20, 20, 20)

    # How tall the symbols are drawn in the stamp's own units, and how
    # far the outline reaches out from them
    SIZE = 100
    OUTLINE = 8
    # The words a stamp can carry
    MAX_TEXT = 10
    # How tall a stamp comes out on the screen as it is put down: it is
    # put on what is being looked at, at the zoom it is looked at
    SCREEN_SIZE = 40

    def __init__(self, kind=QUESTION, text='', **kwargs):
        super().__init__()
        self.save_id = None
        self.is_image = False
        self.init_selectable()
        self.is_editable = False
        self.kind = kind if kind in self.KINDS else self.QUESTION
        # A kind of stamp this version does not know -- written by a
        # later one -- shows as a question mark, but goes back into the
        # file as it came: saved as a question mark, it was lost
        self.stored_kind = kind if kind and isinstance(kind, str) \
            else self.kind
        self.text = (text or '').strip()[:self.MAX_TEXT]
        if self.kind != self.TEXT and self.stored_kind == self.kind:
            self.text = ''
        self.symbol = stamp_symbol(self.kind, self.text)
        self.marks = stamp_marks(self.kind)
        self.init_dates()
        logger.trace(f'Initialized {self}')

    def __str__(self):
        return f'Stamp ({self.get_default_name()})'

    def get_default_name(self):
        if self.kind == self.TEXT:
            return f'Stamp "{self.text}"'
        return f'{self.NAMES[self.kind]} stamp'

    @classmethod
    def create_from_data(cls, **kwargs):
        return cls(**kwargs.get('data', {}))

    def get_extra_save_data(self):
        data = {'kind': self.stored_kind}
        if self.text:
            data['text'] = self.text
        return data

    def create_copy(self):
        item = BeeStampItem(self.stored_kind, self.text)
        item.copy_dates(self)
        item.setPos(self.pos())
        item.setZValue(self.zValue())
        item.setScale(self.scale())
        return item

    def matches(self, kind):
        """Whether this is a stamp of the kind a search looks for."""

        return self.kind == kind

    # Kept upright and in proportion: it turns, flips and stretches
    # with nothing, its own handles included

    def setRotation(self, *args, **kwargs):
        pass

    def flip(self):
        return 1.0

    @property
    def stretch(self):
        return (1, 1)

    def set_stretch(self, *args, **kwargs):
        pass

    def do_flip(self, *args, **kwargs):
        pass

    def get_rotate_bounds(self, corner):
        return QtGui.QPainterPath()

    def get_edge_bounds(self):
        return []

    def stand_upright(self):
        """Undo how what holds the stamp turns, flips and stretches it.

        Only how big it is is let through: the square root of how much
        it grows an area, which for a plain scale is the scale. The
        stamp's own transform is the rest of it, turned back.
        """

        parent = self.parentItem()
        if parent is None:
            transform = QtGui.QTransform()
        else:
            held = parent.sceneTransform()
            a, b = held.m11(), held.m12()
            c, d = held.m21(), held.m22()
            det = a * d - b * c
            if det == 0:
                return
            size = math.sqrt(abs(det))
            transform = QtGui.QTransform(
                size * d / det, -size * b / det,
                -size * c / det, size * a / det, 0, 0)
        now = self.transform()
        if all(math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-12) for x, y in (
                (now.m11(), transform.m11()), (now.m12(), transform.m12()),
                (now.m21(), transform.m21()), (now.m22(), transform.m22()))):
            return
        self.prepareGeometryChange()
        self.setTransform(transform)

    def scene_scale(self):
        """How many units of the board one of the stamp's own takes."""

        return size_on_board(self)

    def fixed_length_for_viewport(self, value):
        # Its own transform holds the scale of what it is on, which the
        # usual reckoning, from the scales of its parents, would miss
        view_scale = 1
        if self.scene() and self.scene().views():
            view_scale = self.scene().views()[0].get_scale()
        return value / view_scale / self.scene_scale()

    def itemChange(self, change, value):
        result = super().itemChange(change, value)
        changes = QtWidgets.QGraphicsItem.GraphicsItemChange
        if change in (changes.ItemParentHasChanged,
                      changes.ItemSceneHasChanged):
            self.stand_upright()
            scene = self.scene()
            if scene is not None:
                # From now on the board keeps its stamps upright
                scene.uses_stamps = True
        return result

    def bounding_rect_unselected(self):
        # The outline, and room for its smoothed edge
        margin = self.OUTLINE * 1.5
        return self.symbol.boundingRect().marginsAdded(
            QtCore.QMarginsF(margin, margin, margin, margin))

    def boundingRect(self):
        if not self.has_selection_outline():
            return self.bounding_rect_unselected()
        margin = self.select_resize_size / 2
        return self.bounding_rect_unselected().marginsAdded(
            QtCore.QMarginsF(margin, margin, margin, margin))

    def shape(self):
        path = QtGui.QPainterPath()
        if self.has_selection_handles():
            path.addRect(self.boundingRect())
        else:
            path.addRect(self.bounding_rect_unselected())
        return path

    def paint(self, painter, option, widget):
        # In the window's own pixels, as a drawing is: the stamp of a
        # picture scaled thousands of times has numbers Qt will not draw
        transform = painter.worldTransform()
        scale = math.sqrt(abs(transform.determinant())) or 1
        path = transform.map(self.symbol)
        painter.save()
        painter.resetTransform()
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pen = QtGui.QPen(QtGui.QColor(*self.OUTLINE_COLOR))
        pen.setWidthF(2 * self.OUTLINE * scale)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.strokePath(path, pen)
        painter.fillPath(path, QtGui.QColor(*self.COLORS[self.kind]))
        if not self.marks.isEmpty():
            # What is drawn dark inside it, as the outline is
            painter.fillPath(transform.map(self.marks),
                             QtGui.QColor(*self.OUTLINE_COLOR))
        painter.restore()
        self.paint_selectable(painter, option, widget)


def stamp_picture(kind, text='', pixels=32):
    """A stamp drawn on its own, for a button or the cursor: the symbol
    at its size on the board, or words made to fit."""

    picture = QtGui.QPixmap(pixels, pixels)
    picture.fill(Qt.GlobalColor.transparent)
    symbol = stamp_symbol(kind, text)
    rect = symbol.boundingRect()
    outline = BeeStampItem.OUTLINE
    scale = pixels / (max(rect.width(), rect.height(), BeeStampItem.SIZE)
                      + 3 * outline)
    painter = QtGui.QPainter(picture)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    painter.translate(pixels / 2, pixels / 2)
    painter.scale(scale, scale)
    painter.translate(-rect.center())
    pen = QtGui.QPen(QtGui.QColor(*BeeStampItem.OUTLINE_COLOR))
    pen.setWidthF(2 * BeeStampItem.OUTLINE)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.strokePath(symbol, pen)
    painter.fillPath(symbol, QtGui.QColor(*BeeStampItem.COLORS[kind]))
    painter.fillPath(stamp_marks(kind),
                     QtGui.QColor(*BeeStampItem.OUTLINE_COLOR))
    painter.end()
    return picture


@register_item
class BeeErrorItem(BeeItemMixin, QtWidgets.QGraphicsTextItem):
    """Class for displaying error messages when an item can't be loaded
    from a bee file.

    This item will be displayed instead of the original item. It won't
    save to bee files. The original item will be preserved in the bee
    file, unless this item gets deleted by the user, or a new bee file
    is saved.
    """

    TYPE = 'error'

    def __init__(self, text=None, **kwargs):
        super().__init__(text or "Text")
        self.original_save_id = None
        logger.trace(f'Initialized {self}')
        self.is_image = False
        self.init_selectable()
        self.is_editable = False
        self.setDefaultTextColor(QtGui.QColor(*COLORS['Scene:Text']))

    @classmethod
    def create_from_data(cls, **kwargs):
        data = kwargs.get('data', {})
        item = cls(**data)
        return item

    def __str__(self):
        txt = self.toPlainText()[:40]
        return (f'Error "{txt}"')

    def contains(self, point):
        return self.boundingRect().contains(point)

    def paint(self, painter, option, widget):
        painter.setPen(Qt.PenStyle.NoPen)
        color = QtGui.QColor(200, 0, 0)
        brush = QtGui.QBrush(color)
        painter.setBrush(brush)
        painter.drawRoundedRect(
            QtWidgets.QGraphicsTextItem.boundingRect(self),
            CORNER_RADIUS, CORNER_RADIUS)
        option.state = QtWidgets.QStyle.StateFlag.State_Enabled
        super().paint(painter, option, widget)
        self.paint_selectable(painter, option, widget)

    def update_from_data(self, **kwargs):
        self.original_save_id = kwargs.get('save_id', self.original_save_id)
        self.setPos(kwargs.get('x', self.pos().x()),
                    kwargs.get('y', self.pos().y()))
        self.setZValue(kwargs.get('z', self.zValue()))
        self.setScale(kwargs.get('scale', self.scale()))
        self.setRotation(kwargs.get('rotation', self.rotation()))

    def create_copy(self):
        item = BeeErrorItem(self.toPlainText())
        item.setPos(self.pos())
        item.setZValue(self.zValue())
        item.setScale(self.scale())
        item.setRotation(self.rotation())
        return item

    def flip(self, *args, **kwargs):
        """Returns the flip value (1 or -1)"""
        # Never display error messages flipped
        return 1

    def do_flip(self, *args, **kwargs):
        """Flips the item."""
        # Never flip error messages
        pass

    def add_to_mimedata(self, mimedata):
        mimedata.setText(self.toPlainText())
