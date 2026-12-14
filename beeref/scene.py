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

from collections import defaultdict
from contextlib import contextmanager
import copy
from functools import partial
import logging
import math
from queue import Queue

from PyQt6 import QtCore, QtWidgets, QtGui, sip
from PyQt6.QtCore import Qt

import rpack

from beeref import commands
from beeref.config import BeeSettings
from beeref.items import (
    item_registry, BeeErrorItem, ImageCaptionEditor, TitleEditor, is_stamp,
    size_on_board, sort_by_filename)
from beeref.selection import MultiSelectItem, RubberbandItem


logger = logging.getLogger(__name__)


class BeeGraphicsScene(QtWidgets.QGraphicsScene):
    cursor_changed = QtCore.pyqtSignal(QtGui.QCursor)
    cursor_cleared = QtCore.pyqtSignal()

    MOVE_MODE = 1
    RUBBERBAND_MODE = 2

    # The tab of pinned notes on a board that has never placed it: in
    # the top right corner, clear of the handles of the side panels
    PINS_TAB = {'corner': [1, 0], 'offset': [48, 16], 'minimized': False}

    def __init__(self, undo_stack):
        super().__init__()
        self.active_mode = None
        self.undo_stack = undo_stack
        self.max_z = 0
        self.min_z = 0
        self.Z_STEP = 0.001
        self.selectionChanged.connect(self.on_selection_change)
        self.changed.connect(self.on_change)
        self.items_to_add = Queue()
        # Items read before the group they belong to, waiting for it
        self.items_awaiting_group = []
        # Whether any line is fastened to anything; see
        # follow_moved_item
        self.uses_attachments = False
        # Whether any stamp has been put on anything; see
        # selection.keep_stamps_upright
        self.uses_stamps = False
        self.edit_item = None
        # The item whose title is being written, if any
        self.title_item = None
        # The image whose caption is being written, if any
        self.caption_item = None
        self.crop_item = None
        # The group whose items can currently be edited individually
        self.active_group = None
        # What was selected before the latest change, to tell which of a
        # group and something inside it was chosen last
        self._selected_before = set()
        # Set while everything in an area is being chosen at once, by
        # Select All; see let_groups_speak_for_their_contents
        self._choosing_area = False
        # Set while a picture of the board is drawn; see drawn_afresh
        self.drawing_afresh = False
        # The group highlighted as the drop target during a drag
        self.drop_target = None
        # Original z values of the items being dragged
        self.dragged_z = []
        # How far what is being dragged was moved to snap to something,
        # beyond where the mouse alone took it, and the lines showing
        # what it snapped to; see snap_dragged
        self.drag_snap = QtCore.QPointF(0, 0)
        self.snap_guides = []
        self.settings = BeeSettings()
        # How far the board reaches, kept until something on it moves,
        # changes size, arrives or goes; see itemsBoundingRect
        self._extent = None
        self.clear()
        self._clear_ongoing = False

    def clear(self):
        self._clear_ongoing = True
        super().clear()
        self._extent = None
        # The board's legend: one colour and one word per line. Belongs
        # to the board rather than to any item on it, so it lives here.
        self.legend = []
        # Nothing from the old board is still waiting for a group
        self.items_awaiting_group = []
        # The notes fastened to the window; see pinned_notes
        self.pinned = []
        # Where the tab they sit in is, and whether it is folded away:
        # saved with the board, like the legend
        self.pins_tab = copy.deepcopy(self.PINS_TAB)
        # How far down that tab is scrolled, when it is too tall for the
        # window; not saved
        self.pins_scroll = 0
        self.internal_clipboard = []
        # Where each of those sat on the board when copied; see
        # board_place
        self.internal_clipboard_places = {}
        self.rubberband_item = RubberbandItem()
        self.multi_select_item = MultiSelectItem()
        self._clear_ongoing = False

    def addItem(self, item):
        logger.trace(f'Adding item {item}')
        super().addItem(item)
        self._extent = None

    def removeItem(self, item):
        logger.trace(f'Removing item {item}')
        super().removeItem(item)
        self._extent = None

    def forget_extent(self):
        """Something on the board has moved or changed size."""

        self._extent = None

    def cancel_active_modes(self):
        """Cancels ongoing crop modes, rubberband modes etc, if there are
        any.
        """
        self.cancel_crop_mode()
        self.end_rubberband_mode()

    def get_group_ancestor(self, item):
        """The nearest group containing the given item, if any."""

        chain = self.group_chain(item)
        return chain[0] if chain else None

    def refit_group(self, group):
        """Refit a group's box and those of the groups containing it."""

        while group is not None:
            if group.scene() is self:
                group.fit_to_children()
            group = self.get_group_ancestor(group)

    def get_drop_group(self, item):
        """The group the given item would land in at its current position.

        Returns ``None`` when the item isn't over any group. Groups the
        item itself contains are skipped, so that a group can't be
        dropped inside itself.
        """

        if getattr(item, 'is_pinned', False):
            # It floats over the board, and never joins what is on it
            return None
        return self.group_at(item.mapToScene(item.center), moving=item)

    def group_at(self, pos, moving=None):
        """The group whose box holds this point, if any.

        The innermost one, so that something put into a nested group
        goes into that group; a locked group keeps to itself. ``moving``
        is an item being put somewhere, or a list of them, which cannot
        go inside themselves.
        """

        if moving is None:
            moving = []
        elif not isinstance(moving, (list, tuple)):
            moving = [moving]
        candidates = [
            group for group in self.items_by_type('group')
            if not any(group is item or item.isAncestorOf(group)
                       for item in moving)
            and not group.locked
            and group.contains_scene_pos(pos)]
        if not candidates:
            return None
        return max(candidates, key=lambda group: len(self.group_chain(group)))

    def put_in_group_at(self, items, pos):
        """Put new items into the group under the point they were put at.

        The same as dropping them there: whatever is written, pasted or
        brought in on top of a group belongs to it, without having to
        be dragged in afterwards. Returns the group, or None.

        Never a group among the new items themselves: a group pasted
        lands under the mouse too, and asked to go inside itself it
        jumped to wherever its own box put the point.
        """

        items = [item for item in items
                 if not getattr(item, 'is_pinned', False)]
        group = self.group_at(pos, moving=list(items))
        if group is not None and items:
            logger.debug(f'Putting {len(items)} new items in {group}')
            self.undo_stack.push(commands.MoveToGroup(self, items, group))
            # What was just put down stays in hand, as anything clicked
            # inside a group is, rather than the group that took it
            self.clearSelection()
            for item in items:
                item.setSelected(True)
        return group

    def group_chain(self, item):
        """The groups containing the given item, innermost first."""

        chain = []
        parent = item.parentItem()
        while parent is not None:
            if getattr(parent, 'TYPE', None) == 'group':
                chain.append(parent)
            parent = parent.parentItem()
        return chain

    def update_group_membership(self, items, detach=False):
        """Update which group the dragged items belong to.

        Items join the group they were dropped on. Items never leave
        their group just by being dragged outside its box, since that
        would make it impossible to spread items out within a group;
        the box grows instead. Dragging with ``detach`` (the alt key)
        takes an item out of its group.
        """

        for item in items:
            if is_stamp(item):
                # Never into a group, nor out onto the board, Alt or not
                self.put_dropped_stamp(item)
                continue
            if getattr(item, 'TYPE', None) is None:
                continue
            current = self.get_group_ancestor(item)
            if detach:
                target = None
            else:
                # Falling back to the current group means an item that
                # is dropped over nothing simply stays where it was
                target = self.get_drop_group(item) or current
            if target is current:
                # The box may need to grow around its moved items
                self.refit_group(current)
                if current is not None:
                    current.touch()
                continue
            logger.debug(f'Moving {item} from {current} to {target}')
            self.undo_stack.push(
                commands.MoveToGroup(self, [item], target))

    def enter_group(self, group, item=None):
        """Allow the items inside the given group to be edited individually.

        This is what double-clicking an item inside a group does: the
        group stops behaving like a single object until the user clicks
        somewhere else.
        """

        if self.active_group is not group:
            self.exit_group()
            logger.debug(f'Entering {group}')
            self.active_group = group
            group.set_children_interactive(True)
        if item is not None:
            self.clearSelection()
            item.setSelected(True)

    def belongs_to_active_group(self, item):
        """Whether clicking this item is a click inside the open group.

        The frame drawn around several selected items belongs to the
        scene rather than to the group, so grabbing it to drag them
        looked like a click outside -- the group closed, the selection
        collapsed to one item, and the group moved instead of the items
        chosen. It counts as inside while everything selected is in the
        group.
        """

        if item is None or self.active_group is None:
            return False
        if item is self.active_group or self.active_group.isAncestorOf(item):
            return True
        if item is self.multi_select_item:
            selected = self.selectedItems(user_only=True)
            return bool(selected) and all(
                self.active_group.isAncestorOf(other) for other in selected)
        return False

    def exit_group(self):
        """Make the active group behave like a single object again."""

        group = self.active_group
        if group is None:
            return
        logger.debug(f'Leaving {group}')
        # Cleared first: deselecting the items below triggers selection
        # handling that can call this method again
        self.active_group = None
        if group.scene() is self:
            group.set_children_interactive(False)
            # Items may have been moved around inside the group
            self.refit_group(group)

    def end_rubberband_mode(self):
        if self.rubberband_item.scene():
            logger.debug('Ending rubberband selection')
            self.removeItem(self.rubberband_item)
        self.active_mode = None

    def cancel_crop_mode(self):
        """Cancels an ongoing crop mode, if there is any."""
        if self.crop_item:
            self.crop_item.exit_crop_mode(confirm=False)

    def board_place(self, item):
        """Where an item in a group sits on the board, and how the groups
        it is in scale, turn and flip it. None for one on the board.

        A copy is made outside any group, with the item's own position
        and scale -- which, inside a group, the group multiplies: on the
        real board a note copied out of a subgroup came back five times
        the size of the one copied. Taken when copying, since an item
        cut is out of its group by the time it is pasted.
        """

        if item.parentItem() is None or getattr(item, 'is_pinned', False):
            return None
        return (item.scenePos(), item.parent_scale(),
                item.parent_rotation(), item.parent_flip())

    def copy_selection_to_internal_clipboard(self):
        self.internal_clipboard = []
        self.internal_clipboard_places = {}
        for item in self.selectedItems(user_only=True):
            self.internal_clipboard.append(item)
            self.internal_clipboard_places[item] = self.board_place(item)

    def paste_from_internal_clipboard(self, position):
        copies = []
        for item in self.internal_clipboard:
            copy = item.create_copy()
            if item in self.internal_clipboard_places:
                place = self.internal_clipboard_places[item]
            else:
                place = self.board_place(item)
            if place is not None:
                # As big, as turned and where it was seen, now that no
                # group does that for it
                scene_pos, scale, rotation, flip = place
                copy.setPos(scene_pos)
                copy.set_appearance((copy.scale() * scale,
                                     copy.rotation() + rotation,
                                     copy.flip() * flip))
            copies.append(copy)
        # A stamp goes on what it is pasted onto, not into a group
        stamps = [copy for copy in copies if is_stamp(copy)]
        target = self.stamp_target_at(position) if stamps else None
        self.undo_stack.beginMacro('Paste items')
        self.undo_stack.push(commands.InsertItems(self, copies, position))
        self.put_in_group_at(
            [copy for copy in copies if not is_stamp(copy)], position)
        if target is not None:
            for stamp in stamps:
                # As big on the board as it was pasted
                scale = stamp.scene_scale() / size_on_board(target)
                self.undo_stack.push(commands.PutStamp(
                    self, stamp, target,
                    target.mapFromScene(stamp.scenePos()), scale))
        self.undo_stack.endMacro()

    def stamp_target_at(self, pos, skip=None):
        """What a stamp put at this point on the board goes on.

        The innermost thing there: a picture in a group rather than the
        group, which gets it only where nothing in it is clicked. Not a
        note pinned to the window, which is not on the board. A stamp
        put on a stamp goes on what that one is on. ``skip``, a stamp
        being let go, is looked through.
        """

        item, group = self.item_or_group_inside_at(pos, skip=skip)
        if item is None:
            return group
        while item is not None and (
                not hasattr(item, 'save_id') or is_stamp(item)):
            item = item.parentItem()
        if item is None or getattr(item, 'is_pinned', False):
            return None
        return item

    def put_dropped_stamp(self, stamp):
        """A stamp let go over something else goes on that.

        Left on what it was on, it would be drawn under whatever is
        above that, and lost from sight. Let go over empty board, or
        over what it is on, it stays where it is. Its size on the board
        stays as it is too.
        """

        target = self.stamp_target_at(stamp.scenePos(), skip=stamp)
        if target is None or target is stamp.parentItem():
            return
        logger.debug(f'Moving {stamp} onto {target}')
        self.undo_stack.push(commands.PutStamp(
            self, stamp, target, target.mapFromScene(stamp.scenePos()),
            stamp.scene_scale() / size_on_board(target)))

    def stacking_neighbours(self, parent):
        """The items a given item is stacked against.

        An item inside a group is stacked among that group's items, not
        against the whole board: Qt compares z values between items
        that share a parent.
        """

        if parent is None:
            # Not the pinned notes, which sit above the board rather than
            # in its stack: raising something above them would put it
            # over the window's own notes
            return [item for item in self.items_for_save()
                    if item.parentItem() is None
                    and not getattr(item, 'is_pinned', False)]
        return parent.bee_children()

    def pinned_notes(self):
        """The notes fastened to the window rather than to the board.

        Kept in a list, which notes join as they are pinned or come onto
        the board: this is asked for on every frame of a zoom, and
        looking for them among everything on a big board each time
        would cost more than the frame has. Whatever has been unpinned,
        taken off the board or deleted since drops out here.
        """

        self.pinned = [item for item in self.pinned
                       if not sip.isdeleted(item)
                       and item.scene() is self and item.is_pinned]
        return list(self.pinned)

    def note_pinned(self, item):
        if item not in self.pinned:
            self.pinned.append(item)

    @contextmanager
    def pinned_notes_hidden(self):
        """Leave the pinned notes out of a picture of the board.

        They belong to the window, not to what is on the board, so an
        exported image or a file's thumbnail is taken without them.
        Made see-through rather than hidden: hiding a note being written
        in would take the keyboard away from it, and end the writing.
        """

        notes = [(item, item.opacity()) for item in self.pinned_notes()]
        # And the tab they sit in
        notes += [(item, item.opacity()) for item in self.items()
                  if getattr(item, 'is_pins_tab', False)]
        for item, _ in notes:
            item.setOpacity(0)
        try:
            yield
        finally:
            for item, opacity in notes:
                item.setOpacity(opacity)

    def restack(self, to_top):
        """Put the selection above or below the items around it.

        Done per parent, so items chosen inside a group go to the top
        of that group rather than being given a z from the far end of
        the board. Items chosen together keep their order among
        themselves.
        """

        self.cancel_active_modes()
        chosen_by_parent = defaultdict(list)
        for item in self.selectedItems(user_only=True):
            chosen_by_parent[item.parentItem()].append(item)

        for parent, chosen in chosen_by_parent.items():
            others = [item for item in self.stacking_neighbours(parent)
                      if item not in chosen]
            zs = [item.zValue() for item in chosen]
            if to_top:
                edge = max((i.zValue() for i in others), default=0)
                delta = edge + self.Z_STEP - min(zs)
            else:
                edge = min((i.zValue() for i in others), default=0)
                delta = edge - self.Z_STEP - max(zs)
            logger.debug(f'Restacking {len(chosen)} items by {delta}')
            for item in chosen:
                item.setZValue(item.zValue() + delta)

    def raise_to_top(self):
        self.restack(to_top=True)

    def lower_to_bottom(self):
        self.restack(to_top=False)

    def normalize_width_or_height(self, mode):
        """Scale the selected images to have the same width or height, as
        specified by ``mode``.

        :param mode: "width" or "height".
        """

        self.cancel_active_modes()
        values = []
        items = self.selectedItems(user_only=True)
        for item in items:
            rect = self.itemsBoundingRect(items=[item])
            values.append(getattr(rect, mode)())
        if len(values) < 2:
            return
        avg = sum(values) / len(values)
        logger.debug(f'Calculated average {mode} {avg}')

        scale_factors = []
        for item in items:
            rect = self.itemsBoundingRect(items=[item])
            scale_factors.append(avg / getattr(rect, mode)())
        self.undo_stack.push(
            commands.NormalizeItems(items, scale_factors))

    def normalize_height(self):
        """Scale selected images to the same height."""
        return self.normalize_width_or_height('height')

    def normalize_width(self):
        """Scale selected images to the same width."""
        return self.normalize_width_or_height('width')

    def normalize_size(self):
        """Scale selected images to the same size.

        Size meaning the area = widh * height.
        """

        self.cancel_active_modes()
        sizes = []
        items = self.selectedItems(user_only=True)
        for item in items:
            rect = self.itemsBoundingRect(items=[item])
            sizes.append(rect.width() * rect.height())

        if len(sizes) < 2:
            return

        avg = sum(sizes) / len(sizes)
        logger.debug(f'Calculated average size {avg}')

        scale_factors = []
        for item in items:
            rect = self.itemsBoundingRect(items=[item])
            scale_factors.append(math.sqrt(avg / rect.width() / rect.height()))
        self.undo_stack.push(
            commands.NormalizeItems(items, scale_factors))

    def arrange_default(self):
        default = self.settings.valueOrDefault('Items/arrange_default')
        MAPPING = {
            'optimal': self.arrange_optimal,
            'horizontal': self.arrange,
            'vertical': partial(self.arrange, vertical=True),
            'square': self.arrange_square,
        }

        MAPPING[default]()

    def arrange(self, vertical=False):
        """Arrange items in a line (horizontally or vertically)."""

        self.cancel_active_modes()

        items = sort_by_filename(self.selectedItems(user_only=True))
        if len(items) < 2:
            return

        gap = self.settings.valueOrDefault('Items/arrange_gap')
        center = self.get_selection_center()
        positions = []
        rects = []
        for item in items:
            rects.append({
                'rect': self.itemsBoundingRect(items=[item]),
                'item': item})

        if vertical:
            rects.sort(key=lambda r: r['rect'].topLeft().y())
            sum_height = sum(map(lambda r: r['rect'].height(), rects))
            y = round(center.y() - sum_height/2)
            for rect in rects:
                positions.append(
                    QtCore.QPointF(
                        round(center.x() - rect['rect'].width()/2), y))
                y += rect['rect'].height() + gap

        else:
            rects.sort(key=lambda r: r['rect'].topLeft().x())
            sum_width = sum(map(lambda r: r['rect'].width(), rects))
            x = round(center.x() - sum_width/2)
            for rect in rects:
                positions.append(
                    QtCore.QPointF(
                        x, round(center.y() - rect['rect'].height()/2)))
                x += rect['rect'].width() + gap

        self.undo_stack.push(
            commands.ArrangeItems(self,
                                  [r['item'] for r in rects],
                                  positions))

    # The most whole units the packing measures the largest item in; see
    # arrange_optimal
    PACK_RESOLUTION = 10000

    def arrange_optimal(self):
        self.cancel_active_modes()

        items = self.selectedItems(user_only=True)
        if len(items) < 2:
            return

        gap = self.settings.valueOrDefault('Items/arrange_gap')

        # rpack counts in whole numbers that have to fit in 32 bits on
        # Windows. Pictures brought in with a big board seen whole are
        # hundreds of millions of units across, and packing them failed
        # half way, leaving them on top of each other and the step of
        # undo open. So they are measured in a unit that keeps the
        # largest to some thousands -- rounded up, so nothing overlaps --
        # which at the sizes a board is usually seen at is the board's.
        largest = max(max(rect.width(), rect.height())
                      for rect in (self.itemsBoundingRect(items=[item])
                                   for item in items)) + gap
        unit = max(1, largest / self.PACK_RESOLUTION)
        sizes = []
        for item in items:
            rect = self.itemsBoundingRect(items=[item])
            sizes.append((math.ceil(round(rect.width() + gap) / unit),
                          math.ceil(round(rect.height() + gap) / unit)))

        # The minimal area the items need if they could be packed optimally;
        # we use this as a starting shape for the packing algorithm
        min_area = sum(map(lambda s: s[0] * s[1], sizes))
        width = math.ceil(math.sqrt(min_area))

        positions = None
        while not positions:
            try:
                positions = rpack.pack(
                    sizes, max_width=width, max_height=width)
            except rpack.PackingImpossibleError:
                width = math.ceil(width * 1.2)

        # We want the items to center around the selection's center,
        # not (0, 0)
        center = self.get_selection_center()
        bounds = rpack.bbox_size(sizes, positions)
        diff = center - QtCore.QPointF(bounds[0]/2, bounds[1]/2) * unit
        positions = [QtCore.QPointF(x * unit, y * unit) + diff
                     for x, y in positions]

        self.undo_stack.push(commands.ArrangeItems(self, items, positions))

    def arrange_square(self):
        self.cancel_active_modes()
        max_width = 0
        max_height = 0
        gap = self.settings.valueOrDefault('Items/arrange_gap')
        items = sort_by_filename(self.selectedItems(user_only=True))

        if len(items) < 2:
            return

        for item in items:
            rect = self.itemsBoundingRect(items=[item])
            max_width = max(max_width, rect.width() + gap)
            max_height = max(max_height, rect.height() + gap)

        # We want the items to center around the selection's center,
        # not (0, 0)
        num_rows = math.ceil(math.sqrt(len(items)))
        center = self.get_selection_center()
        diff = center - num_rows/2 * QtCore.QPointF(max_width, max_height)

        iter_items = iter(items)
        positions = []
        for j in range(num_rows):
            for i in range(num_rows):
                try:
                    item = next(iter_items)
                    rect = self.itemsBoundingRect(items=[item])
                    point = QtCore.QPointF(
                        i * max_width + (max_width - rect.width())/2,
                        j * max_height + (max_height - rect.height())/2)
                    positions.append(point + diff)
                except StopIteration:
                    break

        self.undo_stack.push(commands.ArrangeItems(self, items, positions))

    def flip_items(self, vertical=False):
        """Flip selected items."""
        self.cancel_active_modes()
        self.undo_stack.push(
            commands.FlipItems(self.selectedItems(user_only=True),
                               self.get_selection_center(),
                               vertical=vertical))

    def crop_items(self):
        """Crop selected item."""

        if self.crop_item:
            return
        if self.has_single_image_selection():
            item = self.selectedItems(user_only=True)[0]
            # Not a picture pinned to the window, which keeps no handles
            if item.is_image and not getattr(item, 'is_pinned', False):
                item.enter_crop_mode()

    def sample_color_at(self, position):
        item_at_pos = self.itemAt(position, self.views()[0].transform())
        if item_at_pos:
            return item_at_pos.sample_color_at(position)

    def select_all_items(self):
        self.cancel_active_modes()
        path = QtGui.QPainterPath()
        path.addRect(self.itemsBoundingRect())
        # This is faster than looping through all items and calling setSelected
        self._choosing_area = True
        try:
            self.setSelectionArea(path)
        finally:
            self._choosing_area = False
        # All of the board, which the notes pinned to the window are not
        for note in self.pinned_notes():
            note.setSelected(False)

    def deselect_all_items(self):
        self.cancel_active_modes()
        self.exit_group()
        self.clearSelection()

    def has_selection(self):
        """Checks whether there are currently items selected."""

        return bool(self.selectedItems(user_only=True))

    def has_single_selection(self):
        """Checks whether there's currently exactly one item selected."""

        return len(self.selectedItems(user_only=True)) == 1

    def has_multi_selection(self):
        """Checks whether there are currently more than one items selected."""

        return len(self.selectedItems(user_only=True)) > 1

    def has_text_selection(self):
        """Checks whether the current selection contains text items."""

        return bool(self.selected_text_items())

    def selected_text_items(self):
        """The currently selected text items."""

        return [item for item in self.selectedItems(user_only=True)
                if getattr(item, 'TYPE', None) == 'text']

    def item_with_table(self):
        """The text item whose cursor sits in a table, if any.

        Table commands act on the table being edited, which is not the
        same thing as the selection: a note can be selected without the
        cursor being in one of its tables.
        """

        candidates = [self.edit_item] + self.selected_text_items()
        for item in candidates:
            if (item is not None
                    and getattr(item, 'TYPE', None) == 'text'
                    and item.current_table() is not None):
                return item
        return None

    def has_table_selection(self):
        return self.item_with_table() is not None

    def set_legend(self, rows):
        """Replace the legend and tell the panel showing it."""

        self.legend = [dict(row) for row in rows]
        for view in self.views():
            view.refresh_legend()

    def text_cursor_moved(self):
        """The cursor moved inside a note being written in.

        Moving from one cell to the next, or out of a table altogether,
        changes which table commands apply, so the menu and the bar of
        table buttons both have to be told.
        """

        for view in self.views():
            view.update_table_actions()
            view.update_table_toolbar()
            # Whether the lines it is on are spaced shows on the bar
            view.update_text_toolbar()
            # A pinned note's line may be out of the tab's sight
            view.pinned_cursor_moved()

    def selected_draw_items(self):
        """The currently selected sketches, lines, curves and arrows."""

        return [item for item in self.selectedItems(user_only=True)
                if getattr(item, 'TYPE', None) == 'draw']

    def follow_moved_item(self, item):
        """Drag along any line whose end is fastened to this item.

        Called whenever an item moves, scales or turns. Groups carry
        their contents, so a line held by something inside a group has
        to follow the group as well.
        """

        if self._clear_ongoing or not self.uses_attachments:
            # Every item reports every move it makes, so a board with
            # nothing fastened must not pay for looking
            return
        for drawing in self.items_by_type('draw'):
            if not drawing.ends:
                continue
            held = drawing.attached_items()
            if any(target is item or item.isAncestorOf(target)
                   for target in held):
                drawing.follow_attachments()

    def selected_images(self):
        """The currently selected images."""

        return [item for item in self.selectedItems(user_only=True)
                if getattr(item, 'TYPE', None) == 'pixmap']

    def selected_groups(self):
        """The currently selected groups."""

        return [item for item in self.selectedItems(user_only=True)
                if getattr(item, 'TYPE', None) == 'group']

    def has_sizeable_selection(self):
        """Whether anything selected can be made bigger or smaller.

        Text scales its letters, drawings their line thickness, a group
        the title across its top, and a picture its contour -- or the
        caption being written into it, which the same pair of shortcuts
        acts on while it is open. All are driven by that pair.
        """

        return bool(self.selected_text_items()
                    or self.selected_draw_items()
                    or self.selected_groups()
                    or [item for item in self.selected_images()
                        if item.has_outline() or item.caption_editing])

    def has_image_selection(self):
        """Whether any image is selected."""

        return bool(self.selected_images())

    def has_single_image_selection(self):
        """Checks whether the current selection is a single image."""

        if self.has_single_selection():
            return self.selectedItems(user_only=True)[0].is_image
        return False

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            # Right-click invokes the context menu on the
            # GraphicsView. We don't need it here.
            return

        if event.button() == Qt.MouseButton.LeftButton:
            self.event_start = event.scenePos()
            item_at_pos, inside_group = self.item_or_group_inside_at(
                event.scenePos())

            if self.edit_item:
                if item_at_pos != self.edit_item:
                    self.edit_item.exit_edit_mode()
                else:
                    super().mousePressEvent(event)
                    return
            if self.caption_item is not None:
                item = self.caption_item
                if item_at_pos is not item.caption_editor:
                    item.exit_caption_edit_mode()
                else:
                    super().mousePressEvent(event)
                    return
            if self.title_item is not None:
                # Clicking the band itself goes on writing; the editor
                # sits inside it and takes the click
                titled = self.title_item
                if item_at_pos is not titled.title_editor:
                    titled.exit_title_edit_mode()
                else:
                    super().mousePressEvent(event)
                    return
            if self.crop_item:
                if item_at_pos != self.crop_item:
                    self.cancel_crop_mode()
                else:
                    super().mousePressEvent(event)
                    return
            if getattr(item_at_pos, 'is_pins_tab', False):
                # The tab of pinned notes answers for itself -- dragged by
                # its header, folded by its button -- and takes nothing on
                # the board along: whatever is selected stays where it is
                self.active_mode = None
                super().mousePressEvent(event)
                return
            if self.active_group is not None:
                # Clicking outside the active group makes it behave
                # like a single object again
                if not self.belongs_to_active_group(item_at_pos):
                    self.exit_group()
            if inside_group is not None:
                # The empty inside of a group is board: a selection
                # rectangle starts here, and nothing is taken up. Qt is
                # not asked, since it would hand the press to whatever
                # lies behind the group.
                self.active_mode = self.RUBBERBAND_MODE
                keep = (Qt.KeyboardModifier.ControlModifier
                        | Qt.KeyboardModifier.ShiftModifier)
                if not event.modifiers() & keep:
                    self.clearSelection()
                event.accept()
                return
            if item_at_pos:
                self.active_mode = self.MOVE_MODE
            elif self.items():
                self.active_mode = self.RUBBERBAND_MODE

        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.cancel_active_modes()
        item, inside_group = self.item_or_group_inside_at(event.scenePos())
        if getattr(item, 'is_pins_tab', False):
            # The tab of pinned notes is the window's: nothing to open or
            # to zoom to
            event.accept()
            return
        if isinstance(item, (ImageCaptionEditor, TitleEditor)):
            # The line a caption or a title is being written in: there a
            # double-click picks out a word, as in any words being typed.
            # Taken for something on the board, it was asked whether it
            # could be opened, had no answer, and the error closed the
            # application.
            super().mouseDoubleClickEvent(event)
            return
        if inside_group is not None:
            # The empty inside of a group is board, where a double-click
            # does nothing
            event.accept()
            return
        if item:
            # An item in a group is double-clicked like any other now:
            # there is no group to open first. Only a locked group stays
            # one piece, and answers for everything in it.
            locked = [group for group in self.group_chain(item)
                      if group.locked]
            if locked:
                item = locked[-1]
            if self.title_double_clicked(item, event.scenePos()):
                return
            if self.caption_double_clicked(item, event.scenePos()):
                return
            if not item.isSelected():
                item.setSelected(True)
            if item.is_editable:
                item.enter_edit_mode()
                self.mousePressEvent(event)
            else:
                self.views()[0].fit_rect(
                    self.itemsBoundingRect(items=[item]),
                    toggle_item=item)
            return
        super().mouseDoubleClickEvent(event)

    def title_double_clicked(self, item, scene_pos):
        """Open a title when its band is double-clicked.

        Words are opened by double-clicking them everywhere else in the
        application, and the alternative on a group was zooming to it,
        which the rest of the box still does.
        """

        if not hasattr(item, 'title_opens_at'):
            return False
        if getattr(item, 'locked', False):
            return False
        if not item.title_opens_at(scene_pos):
            return False
        if not item.isSelected():
            self.deselect_all_items()
            item.setSelected(True)
        item.enter_title_edit_mode()
        for view in self.views():
            view.update_group_toolbar()
            view.update_text_toolbar()
        return True

    def caption_double_clicked(self, item, scene_pos):
        """Open an image's caption when its band is double-clicked."""

        if getattr(item, 'TYPE', None) != 'pixmap':
            return False
        if not item.shows_caption():
            return False
        if not item.caption_area().contains(item.mapFromScene(scene_pos)):
            return False
        if not item.isSelected():
            self.deselect_all_items()
            item.setSelected(True)
        item.enter_caption_edit_mode()
        for view in self.views():
            view.update_image_toolbar()
        return True

    def mouseMoveEvent(self, event):
        if self.active_mode == self.RUBBERBAND_MODE:
            if not self.rubberband_item.scene():
                logger.debug('Activating rubberband selection')
                self.addItem(self.rubberband_item)
                self.rubberband_item.bring_to_front()
            self.rubberband_item.fit(self.event_start, event.scenePos())
            self.setSelectionArea(self.rubberband_item.shape())
            self.views()[0].reset_previous_transform()
        if self.active_mode == self.MOVE_MODE:
            items = self.selectedItems(user_only=True)
            self.raise_dragged_items(items)
            self.update_drop_target(
                items,
                detach=bool(event.modifiers()
                            & Qt.KeyboardModifier.AltModifier))
        super().mouseMoveEvent(event)
        if self.active_mode == self.MOVE_MODE:
            chosen = self.selectedItems(user_only=True)
            # A pinned note dragged about its tab: where it would go,
            # from where it has just been moved to
            pinned = next((item for item in chosen
                           if getattr(item, 'is_pinned', False)), None)
            if pinned is not None:
                for view in self.views():
                    view.show_pin_drop(pinned)
            else:
                to_items = bool(
                    event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                step = self.grid_step()
                if ((to_items or step)
                        and self.multi_select_item.active_mode is None
                        and all(item.active_mode is None for item in chosen)):
                    self.snap_dragged(self.moved_by_drag(chosen),
                                      to_items, step)
                else:
                    self.end_snapping()

    # How close, in pixels on the screen, an edge of something being
    # dragged with Shift held has to come to another's to be snapped to it
    SNAP_DISTANCE = 10

    def snap_rect(self, item):
        """The rectangle an item is seen to take up on the board.

        What its edges are snapped by: a picture with the caption under
        it, a note with the title band over it, a group's box.
        """

        if hasattr(item, 'framed_rect'):
            local = item.framed_rect()
        elif getattr(item, 'TYPE', None) == 'text':
            local = item.whole_rect()
        else:
            local = item.bounding_rect_unselected()
        return item.mapToScene(local).boundingRect()

    def grid_step(self):
        """The grid's spacing while snapping to it, or None; see
        BeeGraphicsView.grid_snap_step."""

        views = self.views()
        return views[0].grid_snap_step() if views else None

    @staticmethod
    def on_grid(value, step):
        """The grid line nearest a position along one axis."""

        return round(value / step) * step

    def snap_dragged(self, moved, to_items=True, step=None):
        """Bring what is being dragged up against what it comes close to,
        or onto the grid.

        ``to_items``, with Shift held: an edge come within SNAP_DISTANCE
        of another item's edge is moved onto it, so that the two touch --
        or, side by side, so that their tops or bottoms line up, and one
        under another, their left or right sides. Whatever is nearest
        wins, on each axis. ``step``, while snapping to the grid: on an
        axis with nothing of that kind near, the top left corner goes to
        the nearest grid line. Qt puts the items back where the mouse
        alone would have them on every move, so this is worked out afresh
        each time.
        """

        views = self.views()
        scale = views[0].get_scale() if views else 1
        if scale <= 0 or not moved:
            self.end_snapping()
            return
        reach = self.SNAP_DISTANCE / scale
        rect = QtCore.QRectF()
        for item in moved:
            rect = rect.united(self.snap_rect(item))
        others = []
        area = rect.adjusted(-reach, -reach, reach, reach)
        for item in self.items(area) if to_items else []:
            if (not hasattr(item, 'save_id') or not item.isVisible()
                    or getattr(item, 'is_pinned', False)
                    or any(item is mover or mover.isAncestorOf(item)
                           or item.isAncestorOf(mover) for mover in moved)):
                continue
            others.append(self.snap_rect(item))

        dx = self.snap_along(rect, others, reach, across=True)
        dy = self.snap_along(rect, others, reach, across=False)
        if dx is None:
            dx = self.on_grid(rect.left(), step) - rect.left() if step else 0
        if dy is None:
            dy = self.on_grid(rect.top(), step) - rect.top() if step else 0
        if dx or dy:
            for item in moved:
                commands.move_on_board(item, dx, dy)
        self.drag_snap = QtCore.QPointF(dx, dy)
        self.set_snap_guides(self.snap_guides_for(
            rect.translated(dx, dy), others, reach))

    @staticmethod
    def snap_spans(rect, across):
        """The rectangle's extent along an axis, and across it."""

        if across:
            return ((rect.left(), rect.right()), (rect.top(), rect.bottom()))
        return ((rect.top(), rect.bottom()), (rect.left(), rect.right()))

    def snap_options(self, moving, other, reach, across):
        """Where the moving rectangle could be shifted to along an axis,
        to stand against the other one: (shift, edge) for each."""

        (low, high), (side_low, side_high) = self.snap_spans(moving, across)
        (o_low, o_high), (o_side_low, o_side_high) = self.snap_spans(
            other, across)
        options = []
        # Side by side along this axis: the two touch
        if side_low <= o_side_high + reach and side_high >= o_side_low - reach:
            options.append((o_high - low, o_high))
            options.append((o_low - high, o_low))
        # One against the other across it: their sides line up
        if (abs(side_low - o_side_high) <= reach
                or abs(side_high - o_side_low) <= reach):
            options.append((o_low - low, o_low))
            options.append((o_high - high, o_high))
        return options

    def snap_along(self, moving, others, reach, across):
        """The shift along one axis that brings the nearest edge home, or
        None if no edge is close enough."""

        best = None
        for other in others:
            for shift, _ in self.snap_options(moving, other, reach, across):
                if abs(shift) <= reach and (best is None
                                            or abs(shift) < abs(best)):
                    best = shift
        return best

    def snap_guides_for(self, moving, others, reach):
        """Lines along the edges the moving rectangle now stands against."""

        guides = []
        for other in others:
            for across in (True, False):
                for shift, edge in self.snap_options(
                        moving, other, reach, across):
                    if abs(shift) > 1e-6 * max(1.0, reach):
                        continue
                    (_, _), (side_low, side_high) = self.snap_spans(
                        moving, across)
                    (_, _), (o_side_low, o_side_high) = self.snap_spans(
                        other, across)
                    start = min(side_low, o_side_low)
                    end = max(side_high, o_side_high)
                    if across:
                        guides.append(QtCore.QLineF(edge, start, edge, end))
                    else:
                        guides.append(QtCore.QLineF(start, edge, end, edge))
        return guides

    def set_snap_guides(self, guides):
        """Show these lines, and nothing of the ones shown before."""

        old = getattr(self, 'snap_guides', [])
        if not old and not guides:
            return
        self.snap_guides = guides
        views = self.views()
        scale = views[0].get_scale() if views else 1
        # A couple of pixels round each, on the screen, for the line's
        # own width
        margin = 3 / scale if scale > 0 else 3
        for line in old + guides:
            area = QtCore.QRectF(line.p1(), line.p2()).normalized()
            self.update(area.adjusted(-margin, -margin, margin, margin))

    def end_snapping(self):
        self.drag_snap = QtCore.QPointF(0, 0)
        self.set_snap_guides([])

    def raise_dragged_items(self, items):
        """Draw the items being dragged on top of the others.

        The original z values are put back once the drag is over.
        """

        if self.dragged_z or not items:
            return
        self.dragged_z = [(item, item.zValue()) for item in items]
        for i, item in enumerate(items):
            item.setZValue(self.max_z + (i + 1) * self.Z_STEP)

    def reset_dragged_items(self):
        # Let go of first, so that what asks whether it is being dragged
        # while its height is put back hears that it no longer is
        dragged, self.dragged_z = self.dragged_z, []
        for item, z in dragged:
            if item.scene() is self:
                item.setZValue(z)

    def update_drop_target(self, items, detach=False):
        """Highlight the group that the dragged items would land in."""

        target = None
        if not detach:
            for item in items:
                group = self.get_drop_group(item)
                if group is not None and group is not (
                        self.get_group_ancestor(item)):
                    target = group
                    break
        if target is self.drop_target:
            return
        for group in self.items_by_type('group'):
            group.drop_target = group is target
        self.drop_target = target

    def clear_drop_target(self):
        self.update_drop_target([])

    def moved_by_drag(self, items):
        """The selected items that a drag moved in their own right.

        Qt moves an item that sits inside a selected group along with
        the group, not on its own as well. Recorded as moved in its own
        right too, undoing the drag took it back twice -- once with its
        group and once alone -- and left it out of place.
        """

        chosen = set(items)
        movable = QtWidgets.QGraphicsItem.GraphicsItemFlag.ItemIsMovable
        moved = []
        for item in items:
            parent = item.parentItem()
            carried = False
            while parent is not None:
                if parent in chosen and parent.flags() & movable:
                    carried = True
                    break
                parent = parent.parentItem()
            if not carried:
                moved.append(item)
        return moved

    def mouseReleaseEvent(self, event):
        if self.active_mode == self.RUBBERBAND_MODE:
            self.end_rubberband_mode()
        self.reset_dragged_items()
        self.clear_drop_target()
        # A pinned note dragged about its tab, to be put in its new place
        # once it is let go
        dropped = None
        if self.active_mode == self.MOVE_MODE:
            dropped = next((item for item in self.selectedItems(user_only=True)
                            if getattr(item, 'is_pinned', False)), None)
        if (self.active_mode == self.MOVE_MODE
                and self.has_selection()
                and self.multi_select_item.active_mode is None
                and self.selectedItems()[0].active_mode is None):
            # Where the mouse took it, and where it was snapped to
            delta = (QtCore.QPointF(event.scenePos() - self.event_start)
                     + self.drag_snap)
            # A pinned note moved about its tab is the window rearranged,
            # not the board changed: not a step to undo
            moved = [item for item in self.moved_by_drag(self.selectedItems())
                     if not getattr(item, 'is_pinned', False)]
            if not delta.isNull() and moved:
                self.undo_stack.beginMacro('Move items')
                # Around the rest, so the boxes come back exactly as they
                # were whichever way the drag is undone or redone
                self.undo_stack.push(commands.KeepGroupBoxes(
                    self, commands.KeepGroupBoxes.BEFORE))
                self.undo_stack.push(
                    commands.MoveItemsBy(moved,
                                         delta,
                                         ignore_first_redo=True))
                self.update_group_membership(
                    [item for item in moved if hasattr(item, 'save_id')],
                    detach=bool(event.modifiers()
                                & Qt.KeyboardModifier.AltModifier))
                self.undo_stack.push(commands.KeepGroupBoxes(
                    self, commands.KeepGroupBoxes.AFTER))
                self.undo_stack.endMacro()
        self.active_mode = None
        self.end_snapping()
        super().mouseReleaseEvent(event)
        if dropped is not None:
            for view in self.views():
                view.drop_pinned_note(dropped)

    def selectedItems(self, user_only=False):
        """If ``user_only`` is set to ``True``, only return items added
        by the user (i.e. no multi select outlines and other UI items).

        User items are items that have a ``save_id`` attribute. A stamp
        chosen along with what it is on is part of that: a box dragged
        over a picture takes in its stamps too, and copying them as well
        stamped the copy twice.
        """

        items = super().selectedItems()
        if user_only:
            items = [item for item in items if hasattr(item, 'save_id')]
            chosen = set(items)
            return [item for item in items
                    if not (is_stamp(item)
                            and self.held_by_any(item, chosen))]
        return items

    def held_by_any(self, item, holders):
        """Whether anything holding the item is among the holders."""

        parent = item.parentItem()
        while parent is not None:
            if parent in holders:
                return True
            parent = parent.parentItem()
        return False

    def items_by_type(self, itype):
        """Returns all items of the given type."""

        return filter(lambda i: getattr(i, 'TYPE', None) == itype,
                      self.items())

    def items_for_save(self):

        """Returns the items that are to be saved.

        Items to be saved are items that have a save_id attribute.
        """

        items = filter(lambda i: hasattr(i, 'save_id'),
                       self.items(order=Qt.SortOrder.AscendingOrder))

        def depth(item):
            value = 0
            parent = item.parentItem()
            while parent is not None:
                value += 1
                parent = parent.parentItem()
            return value

        # Groups have to be saved before the items inside them, so that
        # those items can refer to the group's save id. Sorting by depth
        # handles groups within groups too, and keeps the z ordering
        # within each level.
        return sorted(items, key=depth)

    def clear_save_ids(self):
        for item in self.items_for_save():
            item.save_id = None

    def on_view_scale_change(self):
        for item in self.selectedItems():
            item.on_view_scale_change()

    def itemsBoundingRect(self, selection_only=False, items=None):
        """Returns the bounding rect of the scene's items; either all of them
        or only selected ones, or the items givin in ``items``.

        Re-implemented to not include the items's selection handles.

        Pinned notes are left out unless asked for by name: they follow
        the window, so counting them in how big the board is would have
        the board grow as it was moved about under them.
        """

        def filter_user_items(ilist):
            return list(filter(
                lambda i: (hasattr(i, 'save_id')
                           and not getattr(i, 'is_pinned', False)),
                ilist))

        if selection_only:
            base = filter_user_items(self.selectedItems())
        elif items:
            base = items
        elif self._extent is not None:
            # Asked on every step of a zoom and after every change on the
            # board, the pinned notes moving with the window among them:
            # going through all of it each time took a second of every
            # ten spent moving and zooming the real board
            return QtCore.QRectF(self._extent)
        else:
            # Only what stands on the board itself: a group's box is
            # fitted round everything in it, so what is inside adds
            # nothing -- and the board is measured on every frame of a
            # zoom, where going through all of it cost more than drawing
            base = filter_user_items(
                item for item in self.items() if item.parentItem() is None)

        if not base:
            return QtCore.QRectF(0, 0, 0, 0)

        x = []
        y = []

        for item in base:
            # The item's own box mapped to the scene in one step. Going
            # corner by corner built four points per item in Python,
            # and this is walked several times on every frame of a
            # zoom: the box of the mapped corners is the same box.
            corners = item.mapToScene(
                item.bounding_rect_unselected()).boundingRect()
            x.append(corners.left())
            x.append(corners.right())
            y.append(corners.top())
            y.append(corners.bottom())

        rect = QtCore.QRectF(
            QtCore.QPointF(min(x), min(y)),
            QtCore.QPointF(max(x), max(y)))
        if not selection_only and not items:
            self._extent = QtCore.QRectF(rect)
        return rect

    def get_selection_center(self):
        rect = self.itemsBoundingRect(selection_only=True)
        return (rect.topLeft() + rect.bottomRight()) / 2

    def on_selection_change(self):
        if self._clear_ongoing:
            # Ignore events while clearing the scene since the
            # multiselect item will get cleared, too
            return
        self.keep_pinned_notes_apart()
        self.let_groups_speak_for_their_contents()
        self.redraw_chosen()
        if self.has_multi_selection():
            self.multi_select_item.fit_selection_area(
                self.itemsBoundingRect(selection_only=True))
        if self.has_multi_selection() and not self.multi_select_item.scene():
            self.addItem(self.multi_select_item)
            self.multi_select_item.bring_to_front()
        if not self.has_multi_selection() and self.multi_select_item.scene():
            self.removeItem(self.multi_select_item)

    def redraw_chosen(self):
        """Draw again what is chosen now, and what was a moment ago.

        An item shows its handles only while it is the one thing chosen,
        so choosing a second changes how the first looks without
        anything happening to it -- and each item is kept drawn, so it
        would go on showing them. See SelectableMixin.init_selectable.
        """

        chosen = self.selectedItems()
        for item in set(getattr(self, '_last_chosen', [])) | set(chosen):
            # One chosen a moment ago may have gone with a board cleared
            if not sip.isdeleted(item) and item.scene() is self:
                item.update()
        self._last_chosen = chosen

    @contextmanager
    def drawn_afresh(self):
        """Draw every item straight from what it is, for a picture of
        the board -- an export, a file's thumbnail -- rather than from
        how it was last drawn on the screen, which is at the screen's
        size and not the picture's.

        And without what is there only to be seen on the screen, such as
        the page a PDF shows: ``drawing_afresh`` says so to the items,
        which cannot tell from how they are asked to draw themselves --
        Qt gives no window either way, drawing into what it keeps of
        them for the screen.
        """

        cached = []
        no_cache = QtWidgets.QGraphicsItem.CacheMode.NoCache
        for item in self.items():
            mode = item.cacheMode()
            if mode != no_cache:
                cached.append((item, mode))
                item.setCacheMode(no_cache)
        self.drawing_afresh = True
        try:
            yield
        finally:
            self.drawing_afresh = False
            for item, mode in cached:
                item.setCacheMode(mode)

    def keep_pinned_notes_apart(self):
        """A pinned note is chosen on its own, never along with the board.

        Select All or a selection rectangle would otherwise take it up
        with everything else, and a drag, a delete or a copy of the lot
        would then carry the window's own note along with the board. A
        selection rectangle never takes one up, even alone: it gathers
        what is on the board, and the note is over it.
        """

        selected = self.selectedItems(user_only=True)
        if len(selected) < 2 and self.active_mode != self.RUBBERBAND_MODE:
            return
        for item in selected:
            if getattr(item, 'is_pinned', False):
                item.setSelected(False)

    def let_groups_speak_for_their_contents(self):
        """Never keep a group and things inside it selected together.

        Items in a group can be picked out on their own now, so both can
        end up selected -- and deleting, copying or moving the lot would
        then do it to the items twice, once themselves and once with
        their group. Whichever was chosen last stays: an item picked out
        of a selected group rather than the group, a group chosen over
        things picked out of it rather than those things. Chosen
        together, by Select All or a selection rectangle, the group
        stays, since it carries the rest.

        A rectangle chooses afresh on every move of the mouse, everything
        under it at once, and used to be taken for one choice after
        another: on one move the group had been chosen before and the
        things in it looked new, so they stayed; on the next it was the
        other way round. Where a large rectangle stopped decided which,
        and a group could be left out while what was in it stayed
        chosen -- and grouping the lot then took those things out of
        their own group. Anything under a rectangle is chosen together.

        What is let go is worked out first, and let go without a word
        for each: every one of them used to tell the window the
        selection had changed, and the window drew itself afresh each
        time -- on a board of seven hundred items, 263 times for one
        move of the mouse, forty seconds. The window hears of it once,
        from the change that brought us here, which reaches it after.
        """

        together = (self._choosing_area
                    or self.active_mode == self.RUBBERBAND_MODE)
        before = self._selected_before
        selected = self.selectedItems()
        let_go = set()
        for group in [item for item in selected
                      if getattr(item, 'TYPE', None) == 'group']:
            inside = [item for item in selected
                      if item is not group and group.isAncestorOf(item)]
            if not inside:
                continue
            if (not together and group in before
                    and any(item not in before for item in inside)):
                let_go.add(group)
            else:
                let_go.update(inside)
        if let_go:
            told = self.blockSignals(True)
            try:
                for item in let_go:
                    item.setSelected(False)
            finally:
                self.blockSignals(told)
        self._selected_before = set(self.selectedItems())

    def gathered_for_grouping(self, items):
        """What goes into a new group made of these items.

        Never anything taken out of the group it is in. An item inside a
        group also chosen goes in with that group, as it is. Items from
        different groups -- or some in a group and some not -- bring the
        whole of their group in with them, up to where they all meet:
        grouping a picture out of a group with something on the board
        used to pull the picture out of its own group, and so did
        grouping a selection that had left a group out by mistake. Items
        all in one group still make a group inside that one.
        """

        items = [item for item in items
                 if not any(other is not item and other.isAncestorOf(item)
                            for other in items)]
        if len({item.parentItem() for item in items}) <= 1:
            return items
        # The innermost group all of them are in, or the board itself
        meet = None
        parent = items[0].parentItem()
        while parent is not None:
            if all(parent.isAncestorOf(item) for item in items):
                meet = parent
                break
            parent = parent.parentItem()
        gathered = []
        for item in items:
            while item.parentItem() is not meet:
                item = item.parentItem()
            if item not in gathered:
                gathered.append(item)
        return gathered

    def item_or_group_inside_at(self, pos, skip=None):
        """What a press at this point on the board lands on.

        Returns ``(item, group)``: the item under the point as ``itemAt``
        would find it, or None; and the open group whose empty inside
        was pressed, or None. A group is taken up by its band only, or
        by its top edge when it has no title, so ``itemAt`` looks
        straight through its inside -- to things behind the group,
        hidden from the eye but not from the mouse. Here the inside
        stops the search, and counts as empty board. ``skip`` is an
        item looked through, as if it were not there.
        """

        views = self.views()
        transform = views[0].transform() if views else QtGui.QTransform()
        item = self.itemAt(pos, transform)
        if skip is not None and item is skip:
            item = next((other for other in self.items(
                pos, Qt.ItemSelectionMode.IntersectsItemShape,
                Qt.SortOrder.DescendingOrder, transform)
                if other is not skip), None)
        insides = [group for group in self.items_by_type('group')
                   if not group.keeps_contents()
                   and group.contains_scene_pos(pos)]
        if not insides:
            return item, None
        # Whichever comes first from the top: something pressed, or the
        # inside of an open group
        for candidate in self.items(
                pos, Qt.ItemSelectionMode.IntersectsItemBoundingRect,
                Qt.SortOrder.DescendingOrder, transform):
            if candidate is skip:
                continue
            if candidate.contains(candidate.mapFromScene(pos)):
                return candidate, None
            if candidate in insides:
                return None, candidate
        return item, None

    def on_change(self, region):
        if self._clear_ongoing:
            # Ignore events while clearing the scene since the
            # multiselect item will get cleared, too
            return
        if (self.multi_select_item.scene()
                and self.multi_select_item.active_mode is None):
            self.multi_select_item.fit_selection_area(
                self.itemsBoundingRect(selection_only=True))

    def add_item_later(self, itemdata, selected=False):
        """Keep an item for adding later via ``add_queued_items``

        :param dict itemdata: Defines the item's data
        :param bool selected: Whether the item is initialised as selected
        """

        self.items_to_add.put((itemdata, selected))

    def add_queued_items(self):
        """Adds items added via ``add_item_later``"""

        grouped = []

        while not self.items_to_add.empty():
            data, selected = self.items_to_add.get()
            typ = data.pop('type')
            cls = item_registry.get(typ)
            if not cls:
                # Just in case we add new item types in future versions
                logger.warning(f'Encountered item of unknown type: {typ}')
                cls = BeeErrorItem
                data['data'] = {'text': f'Item of unknown type: {typ}'}
            item = cls.create_from_data(**data)
            # Set the values common to all item types:
            item.update_from_data(**data)
            self.addItem(item)
            # Force recalculation of min/max z values:
            item.setZValue(item.zValue())
            if selected:
                item.setSelected(True)
                item.bring_to_front()
            parent_group = data.get('data', {}).get('parent_group')
            if parent_group is not None:
                grouped.append((item, parent_group))

        self.restore_groups(grouped)
        self.restore_attachments()

    def restore_attachments(self):
        """Fasten loaded lines back to the items they were fastened to.

        Like the items waiting for their group, a line whose target has
        not been read yet keeps waiting rather than being quietly
        loosened: everything with an image comes before everything
        without one, so a line often arrives first.
        """

        waiting = [item for item in self.items_by_type('draw')
                   if getattr(item, 'pending_ends', None)]
        if not waiting:
            return
        by_id = {item.save_id: item for item in self.items_for_save()
                 if item.save_id is not None}
        for drawing in waiting:
            still = {}
            for which, end in drawing.pending_ends.items():
                target = by_id.get(end['item'])
                if target is None:
                    still[which] = end
                    continue
                # Older files also carry the spot on the edge; it is
                # worked out from the line's direction now
                drawing.ends[which] = {'item': target}
                self.uses_attachments = True
            drawing.pending_ends = still
            drawing.follow_attachments()

    def restack_as_saved(self):
        """Put items that share a z value back in the order they were in.

        Qt stacks items with the same z by the order they reached the
        scene, and loading adds every image before anything else -- so
        an image and a note sharing a z came back the wrong way round,
        which looks like things moving about, and a group's box landing
        over its own contents looks like they left it.

        Row order is the record of what was in front: items are written
        in stacking order, so their ids follow it.
        """

        siblings = defaultdict(list)
        for item in self.items_for_save():
            siblings[item.parentItem()].append(item)

        for group in siblings.values():
            if len(group) < 2:
                continue
            # Items added since the file was read have no id yet, and
            # belong on top of everything that came out of it
            group.sort(key=lambda i: (
                i.zValue(),
                i.save_id if i.save_id is not None else math.inf))
            for behind, in_front in zip(group, group[1:]):
                behind.stackBefore(in_front)

    def restore_groups(self, grouped):
        """Puts loaded items back into their groups.

        ``grouped`` is a list of (item, group save id) tuples. Positions
        are stored relative to the group, so they can be kept as they
        are once the item is re-parented.

        Items whose group has not been read yet are kept for the next
        time round rather than dropped. A file is read in batches while
        it loads, and every image comes before any group -- so an image
        inside a group was routinely handed over before the group
        existed, and used to be abandoned there: out of its group, and
        far from it, since the position it kept was meant to be read
        relative to a parent it no longer had.
        """

        self.items_awaiting_group.extend(grouped)
        if not self.items_awaiting_group:
            return

        # Pictures as well as groups: a sketch drawn on a picture is
        # held by it the way a grouped item is held by its group
        groups = {item.save_id: item for item in self.items()
                  if getattr(item, 'save_id', None) is not None}

        # A group may itself be waiting for the group it sits in, so keep
        # going while anything is still being placed
        waiting = self.items_awaiting_group
        while True:
            still_waiting = []
            for item, parent_group in waiting:
                group = groups.get(parent_group)
                if group is None:
                    still_waiting.append((item, parent_group))
                    continue
                pos = item.pos()
                item.setParentItem(group)
                item.setPos(pos)
            if len(still_waiting) == len(waiting):
                break
            waiting = still_waiting
        self.items_awaiting_group = waiting

        # Groups only: the lookup above holds every item that can hold
        # another, and a picture has no box to size or contents to shut
        holders = [item for item in groups.values()
                   if getattr(item, 'TYPE', None) == 'group']
        # Innermost groups first: an outer group's box can only be
        # sized once the groups inside it know their own size
        for group in sorted(holders,
                            key=lambda g: len(self.group_chain(g)),
                            reverse=True):
            group.fit_to_children()
            group.set_children_interactive(False)
