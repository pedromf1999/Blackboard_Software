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

from PyQt6 import QtCore, QtGui

from beeref.utils import date_now


class EditDates:
    """The last-edited dates of items whose words a command changes.

    Marked with the moment of the change when it is made, and given back
    what they were when it is undone -- an undone edit is not an edit.
    Redone, the change is dated when it was first made. Items that keep
    no dates of their own way (groups) are left out.
    """

    def __init__(self, items):
        self.items = [item for item in items
                      if getattr(item, 'KEEPS_DATES', False)]
        self.before = [item.modified for item in self.items]
        self.when = None

    def redo(self):
        if self.when is None:
            self.when = date_now()
        for item in self.items:
            item.modified = self.when

    def undo(self):
        for item, before in zip(self.items, self.before):
            item.modified = before


class InsertItems(QtGui.QUndoCommand):

    def __init__(self, scene, items, position=None, ignore_first_redo=False):
        super().__init__('Insert items')
        self.scene = scene
        self.items = items
        self.position = position
        self.ignore_first_redo = ignore_first_redo

    def redo(self):
        if self.ignore_first_redo:
            self.ignore_first_redo = False
            return

        self.scene.deselect_all_items()
        if self.position:
            self.old_positions = []
            rect = self.scene.itemsBoundingRect(items=self.items)
            for item in self.items:
                self.old_positions.append(item.pos())
                item.setPos(item.pos() + self.position - rect.center())
        for item in self.items:
            self.scene.addItem(item)
            item.setSelected(True)
            item.bring_to_front()

    def undo(self):
        self.scene.deselect_all_items()
        for item in self.items:
            self.scene.removeItem(item)
        if self.position:
            for item, pos in zip(self.items, self.old_positions):
                item.setPos(pos)


class DeleteItems(QtGui.QUndoCommand):
    """Take items off the board.

    Qt takes an item out of its group as it takes it off the board, so
    undoing put it back on the board itself, at its own scale and
    position -- which inside a group are the group's to multiply: a
    note deleted from a group made a quarter of the size came back four
    times as big, and somewhere else. The same for a drawing on a
    picture. Each item's parent is remembered, and the boxes of the
    groups it was in, which may have been refitted without it since.
    """

    def __init__(self, scene, items):
        super().__init__('Delete items')
        self.scene = scene
        self.items = items
        self.places = []
        self.boxes = {}

    def redo(self):
        self.places = []
        self.boxes = {}
        for item in self.items:
            depth = 0
            parent = item.parentItem()
            while parent is not None:
                if getattr(parent, 'TYPE', None) == 'group':
                    self.boxes.setdefault(parent, parent.rect())
                depth += 1
                parent = parent.parentItem()
            self.places.append((item.parentItem(), depth, item.scenePos(),
                                item.get_appearance()))
        for item in self.items:
            self.scene.removeItem(item)

    def undo(self):
        self.scene.deselect_all_items()
        # Outer ones first, should a group and something in it both
        # have gone: what is in it comes back with it
        order = sorted(zip(self.items, self.places), key=lambda p: p[1][1])
        for item, (parent, _, scene_pos, appearance) in order:
            if item.scene() is self.scene:
                continue
            if parent is not None and parent.scene() is self.scene:
                # Its own position and scale mean what they did in there
                item.setParentItem(parent)
            else:
                self.scene.addItem(item)
                if parent is not None:
                    # Its group is gone: as it was seen, on the board
                    item.set_appearance(appearance)
                    item.setPos(scene_pos)
        for group, rect in self.boxes.items():
            if group.scene() is self.scene and group.rect() != rect:
                group.prepareGeometryChange()
                group.setRect(rect)
        for item in self.items:
            item.setSelected(True)


def move_on_board(item, dx, dy):
    """Move an item this far on the board.

    Its position is kept on what holds it, which may be scaled or
    turned: a stamp on a picture shown three times its size, moved by
    the board's distance, went three times too far.
    """

    parent = item.parentItem()
    if parent is not None:
        shift = (parent.mapFromScene(QtCore.QPointF(dx, dy))
                 - parent.mapFromScene(QtCore.QPointF(0, 0)))
        dx, dy = shift.x(), shift.y()
    item.moveBy(dx, dy)


class MoveItemsBy(QtGui.QUndoCommand):
    """Move items by a distance on the board."""

    def __init__(self, items, delta, ignore_first_redo=False):
        super().__init__('Move items')
        self.items = items
        self.delta = delta
        self.ignore_first_redo = ignore_first_redo

    def redo(self):
        if self.ignore_first_redo:
            self.ignore_first_redo = False
            return
        for item in self.items:
            move_on_board(item, self.delta.x(), self.delta.y())

    def undo(self):
        for item in self.items:
            move_on_board(item, -self.delta.x(), -self.delta.y())


class KeepGroupBoxes(QtGui.QUndoCommand):
    """Put every group's box back exactly as it was, around a drag.

    Letting go of a drag refits the boxes of the groups involved, and
    undoing it only put the items back: a box grown to follow an item
    dragged past its edge stayed grown. Refitting again on undo would
    not do either, since a box fitted with its items selected takes in
    their handles and one fitted without does not.

    So a drag's steps are wrapped in two of these. The first remembers
    the boxes from before and puts them back when the drag is undone --
    its undo runs last. The second remembers them from after and puts
    them back when the drag is redone -- its redo runs last.
    """

    BEFORE = 'before'
    AFTER = 'after'

    def __init__(self, scene, when):
        super().__init__('Keep group boxes')
        self.scene = scene
        self.when = when
        self.rects = {group: group.rect()
                      for group in scene.items_by_type('group')}

    def put_back(self):
        for group, rect in self.rects.items():
            if group.scene() is self.scene and group.rect() != rect:
                group.prepareGeometryChange()
                group.setRect(rect)

    def redo(self):
        if self.when == self.AFTER:
            self.put_back()

    def undo(self):
        if self.when == self.BEFORE:
            self.put_back()


class ScaleItemsBy(QtGui.QUndoCommand):
    """Scale items by a given factor around the given anchor."""

    def __init__(self, items, factor, anchor, ignore_first_redo=False):
        super().__init__('Scale items')
        self.ignore_first_redo = ignore_first_redo
        self.items = items
        self.factor = factor
        self.anchor = anchor

    def redo(self):
        if self.ignore_first_redo:
            self.ignore_first_redo = False
            return
        for item in self.items:
            item.setScale(item.scale() * self.factor,
                          item.mapFromScene(self.anchor))

    def undo(self):
        for item in self.items:
            item.setScale(item.scale() / self.factor,
                          item.mapFromScene(self.anchor))


class StretchItemsBy(QtGui.QUndoCommand):
    """Stretch items in one direction only, from the edge handles."""

    def __init__(self, items, factor, vertical, anchor,
                 ignore_first_redo=False):
        super().__init__('Stretch items')
        self.items = list(items)
        self.factor = factor
        self.vertical = vertical
        self.anchor = anchor
        self.ignore_first_redo = ignore_first_redo

    def apply(self, factor):
        for item in self.items:
            x, y = item.stretch
            item_anchor = item.mapFromScene(self.anchor)
            if self.vertical:
                item.set_stretch(x, y * factor, item_anchor)
            else:
                item.set_stretch(x * factor, y, item_anchor)

    def redo(self):
        if self.ignore_first_redo:
            self.ignore_first_redo = False
            return
        self.apply(self.factor)

    def undo(self):
        self.apply(1 / self.factor)


class RotateItemsBy(QtGui.QUndoCommand):
    """Rotate items by a given delta around the given anchor."""

    def __init__(self, items, delta, anchor, ignore_first_redo=False):
        super().__init__('Rotate items')
        self.ignore_first_redo = ignore_first_redo
        self.items = items
        self.delta = delta
        self.anchor = anchor

    def redo(self):
        if self.ignore_first_redo:
            self.ignore_first_redo = False
            return
        for item in self.items:
            item.setRotation(
                item.rotation() + self.delta * item.flip(),
                item.mapFromScene(self.anchor))

    def undo(self):
        for item in self.items:
            item.setRotation(item.rotation() - self.delta * item.flip(),
                             item.mapFromScene(self.anchor))


class NormalizeItems(QtGui.QUndoCommand):

    def __init__(self, items, scale_factors):
        super().__init__('Normalize items')
        self.items = items
        self.scale_factors = scale_factors

    def redo(self):
        self.old_scale_factors = []
        for item, factor in zip(self.items, self.scale_factors):
            self.old_scale_factors.append(item.scale())
            item.setScale(item.scale() * factor, item.center)

    def undo(self):
        for item, factor in zip(self.items, self.old_scale_factors):
            item.setScale(factor, item.center)


class FlipItems(QtGui.QUndoCommand):

    def __init__(self, items, anchor, vertical):
        super().__init__('Flip items')
        self.items = items
        self.anchor = anchor
        self.vertical = vertical

    def redo(self):
        for item in self.items:
            item.do_flip(self.vertical, item.mapFromScene(self.anchor))

    def undo(self):
        self.redo()


class ResetScale(QtGui.QUndoCommand):

    def __init__(self, items):
        super().__init__('Reset Scale')
        self.items = items

    def redo(self):
        self.old_scale_factors = []
        for item in self.items:
            self.old_scale_factors.append(item.scale())
            item.setScale(1, anchor=item.center)

    def undo(self):
        for item, scale_factor in zip(self.items, self.old_scale_factors):
            item.setScale(scale_factor, anchor=item.center)


class ResetRotation(QtGui.QUndoCommand):

    def __init__(self, items):
        super().__init__('Reset Rotation')
        self.items = items

    def redo(self):
        self.old_rotations = []
        for item in self.items:
            self.old_rotations.append(item.rotation())
            item.setRotation(0, anchor=item.center)

    def undo(self):
        for item, rotation in zip(self.items, self.old_rotations):
            item.setRotation(rotation, anchor=item.center)


class ResetFlip(QtGui.QUndoCommand):

    def __init__(self, items):
        super().__init__('Reset Flip')
        self.items = items

    def redo(self):
        self.old_flips = []
        for item in self.items:
            self.old_flips.append(item.flip())
            if item.flip() == -1:
                item.do_flip(anchor=item.center)

    def undo(self):
        for item, flip in zip(self.items, self.old_flips):
            if flip == -1:
                item.do_flip(anchor=item.center)


class ResetCrop(QtGui.QUndoCommand):

    def __init__(self, items):
        super().__init__('Reset Crop')
        self.items = [item for item in items if item.is_image]

    def redo(self):
        self.old_crops = []
        for item in self.items:
            self.old_crops.append(item.crop)
            item.reset_crop()

    def undo(self):
        for item, crop in zip(self.items, self.old_crops):
            item.crop = crop


class ResetTransforms(QtGui.QUndoCommand):

    def __init__(self, items):
        super().__init__('Reset All Transformations')
        self.items = items

    def redo(self):
        self.old_values = []
        for item in self.items:
            values = {
                'scale': item.scale(),
                'rotation': item.rotation(),
                'flip': item.flip(),
            }
            if item.is_image:
                values['crop'] = item.crop
                item.reset_crop()
            self.old_values.append(values)

            item.setScale(1, anchor=item.center)
            item.setRotation(0, anchor=item.center)
            if item.flip() == -1:
                item.do_flip(anchor=item.center)

    def undo(self):
        for item, old in zip(self.items, self.old_values):
            item.setScale(old['scale'], anchor=item.center)
            item.setRotation(old['rotation'], anchor=item.center)
            if old['flip'] == -1:
                item.do_flip(anchor=item.center)
            if item.is_image:
                item.crop = old['crop']


class ArrangeItems(QtGui.QUndoCommand):

    def __init__(self, scene, items, positions):
        super().__init__('Arrange items')
        self.scene = scene
        self.items = items
        self.positions = positions

    def redo(self):
        self.old_positions = []
        for item, pos in zip(self.items, self.positions):
            self.old_positions.append(item.pos())
            orig_topleft = item.mapToScene(QtCore.QPointF(0, 0))
            rect_topleft = self.scene.itemsBoundingRect(
                items=[item]).topLeft()
            target = pos + orig_topleft - rect_topleft
            # The position is kept on what holds the item -- for a stamp,
            # a picture that may be scaled or turned
            parent = item.parentItem()
            item.setPos(target if parent is None
                        else parent.mapFromScene(target))

    def undo(self):
        for item, pos in zip(self.items, self.old_positions):
            item.setPos(pos)


class CropItem(QtGui.QUndoCommand):
    def __init__(self, item, crop):
        super().__init__('Crop item')
        self.item = item
        self.crop = crop

    def redo(self):
        self.old_crop = self.item.crop
        # Cropping thins a contour that no longer fits, so undoing the
        # crop has to give the frame back as well as the picture
        self.old_outline = self.item.outline_width
        self.item.crop = self.crop

    def undo(self):
        self.item.crop = self.old_crop
        self.item.set_outline_width(self.old_outline)


class GroupItems(QtGui.QUndoCommand):
    """Put the given items into a new group."""

    def __init__(self, scene, items, group):
        super().__init__('Group items')
        self.scene = scene
        self.items = list(items)
        self.group = group
        # Positions are relative to the parent, so they need restoring
        # when the items are taken out of the group again
        self.old_parents = [item.parentItem() for item in self.items]
        self.old_positions = [item.pos() for item in self.items]

        # Grouping items that are already in a group creates a group
        # inside that one, rather than pulling them out of it
        parents = set(self.old_parents)
        parent = parents.pop() if len(parents) == 1 else None
        self.parent_group = (
            parent if getattr(parent, 'TYPE', None) == 'group' else None)

    def restore_parent_state(self):
        """Put the surrounding group back the way it was."""

        if self.parent_group is None:
            self.scene.deselect_all_items()
            return
        self.scene.refit_group(self.parent_group)
        self.parent_group.set_children_interactive(
            self.parent_group is self.scene.active_group)
        # Not deselect_all_items(), which would close the parent group
        self.scene.clearSelection()

    def redo(self):
        if self.parent_group is None:
            self.scene.addItem(self.group)
        else:
            self.group.setParentItem(self.parent_group)
        self.group.setPos(0, 0)
        self.group.setZValue(
            min(item.zValue() for item in self.items) - self.scene.Z_STEP)
        for item in self.items:
            # Keep the items where they appear on screen, whatever the
            # surrounding group is doing
            scene_pos = item.scenePos()
            item.setParentItem(self.group)
            item.setPos(self.group.mapFromScene(scene_pos))
        self.group.fit_to_children()
        self.group.set_children_interactive(False)
        self.restore_parent_state()
        self.group.setSelected(True)

    def undo(self):
        self.group.set_children_interactive(True)
        for item, parent, pos in zip(
                self.items, self.old_parents, self.old_positions):
            item.setParentItem(parent)
            if item.scene() is None:
                self.scene.addItem(item)
            item.setPos(pos)
        if self.group.scene() is not None:
            self.group.setParentItem(None)
            self.scene.removeItem(self.group)
        self.restore_parent_state()
        for item in self.items:
            item.setSelected(True)


class UngroupItems(QtGui.QUndoCommand):
    """Dissolve the given groups, keeping their items where they are seen.

    A group scales, turns and places what is in it, and an item taken
    out kept its own position and scale, which meant something only in
    there: ungrouping a group made half the size and moved put what was
    in it at twice the size, where it had been before the move. Each
    item now takes up what the group did for it. And Qt takes a group
    out of the group it is in as it takes it off the board, so undoing
    put a subgroup back on the board, loose: where each group sat is
    remembered, and the boxes of the groups around it.
    """

    def __init__(self, scene, groups):
        super().__init__('Ungroup items')
        self.scene = scene
        self.groups = list(groups)
        self.parents = [group.parentItem() for group in self.groups]
        self.children = [group.bee_children() for group in self.groups]
        # Their own values inside the group, to be given back on undo
        self.places = [[(item.pos(), item.scale(), item.rotation(),
                         QtGui.QTransform(item.transform()))
                        for item in children]
                       for children in self.children]
        self.boxes = {}

    def redo(self):
        # Before anything is let go of: leaving the group the ungrouped
        # one is in refits that group's box
        self.boxes = {}
        for group in self.groups:
            box = group
            while box is not None:
                if getattr(box, 'TYPE', None) == 'group':
                    self.boxes.setdefault(box, box.rect())
                box = box.parentItem()
        self.scene.deselect_all_items()
        for group, parent, children in zip(
                self.groups, self.parents, self.children):
            group.set_children_interactive(True)
            for item in children:
                # Keep the item as it appears on screen
                scene_pos = item.scenePos()
                appearance = item.get_appearance()
                item.setParentItem(parent)
                item.set_appearance(appearance)
                if parent is None:
                    item.setPos(scene_pos)
                else:
                    item.setPos(parent.mapFromScene(scene_pos))
                item.setSelected(True)
            self.scene.removeItem(group)

    def undo(self):
        for group, parent, children, places in zip(
                self.groups, self.parents, self.children, self.places):
            if parent is not None and parent.scene() is self.scene:
                group.setParentItem(parent)
            else:
                self.scene.addItem(group)
            for item, (pos, scale, rotation, transform) in zip(
                    children, places):
                item.setParentItem(group)
                item.setTransform(transform)
                item.setScale(scale)
                item.setRotation(rotation)
                item.setPos(pos)
            group.set_children_interactive(False)
        self.scene.deselect_all_items()
        for group, rect in self.boxes.items():
            if group.scene() is self.scene and group.rect() != rect:
                group.prepareGeometryChange()
                group.setRect(rect)
        for group in self.groups:
            group.setSelected(True)


class RenameItem(QtGui.QUndoCommand):
    """Rename an item from the layers panel."""

    def __init__(self, item, name):
        super().__init__('Rename item')
        self.item = item
        self.name = name or None
        self.old_name = item.name

    def set_name(self, name):
        self.item.name = name
        if hasattr(self.item, 'touch'):
            self.item.touch()

    def redo(self):
        self.set_name(self.name)

    def undo(self):
        self.set_name(self.old_name)


class ReorderItems(QtGui.QUndoCommand):
    """Set new z values, for reordering from the layers panel."""

    def __init__(self, items, z_values):
        super().__init__('Reorder items')
        self.items = list(items)
        self.z_values = list(z_values)
        self.old_z_values = [item.zValue() for item in self.items]

    def redo(self):
        for item, z in zip(self.items, self.z_values):
            item.setZValue(z)

    def undo(self):
        for item, z in zip(self.items, self.old_z_values):
            item.setZValue(z)


class MoveToGroup(QtGui.QUndoCommand):
    """Move items into a group, or out of their current one.

    This is what happens when items are dragged onto a group's box, or
    dragged out of it. ``group`` of ``None`` means "not in any group".
    """

    def __init__(self, scene, items, group):
        super().__init__('Move items to group')
        self.scene = scene
        self.items = list(items)
        self.group = group
        self.old_parents = [item.parentItem() for item in self.items]
        self.old_positions = [item.pos() for item in self.items]

    def reparent(self, item, group):
        """Re-parent the item, keeping how it looks on screen.

        A group scales and rotates what is inside it, so an item moving
        in or out has to take up the difference itself, or it would
        jump in size.
        """

        scene_pos = item.scenePos()
        appearance = item.get_appearance()
        item.setParentItem(group)
        if group is None and item.scene() is None:
            self.scene.addItem(item)
        item.set_appearance(appearance)
        if group is None:
            item.setPos(scene_pos)
        else:
            item.setPos(group.mapFromScene(scene_pos))

    def refit(self, groups):
        for group in groups:
            if group is not None and group.scene() is not None:
                self.scene.refit_group(group)
                group.touch()
                if group is not self.scene.active_group:
                    group.set_children_interactive(False)

    def redo(self):
        for item in self.items:
            self.reparent(item, self.group)
        self.refit(set(self.old_parents) | {self.group})
        if self.group is not None:
            self.scene.clearSelection()
            self.group.setSelected(True)

    def undo(self):
        for item, parent, pos in zip(
                self.items, self.old_parents, self.old_positions):
            self.reparent(item, parent)
            item.setPos(pos)
        self.refit(set(self.old_parents) | {self.group})


class DrawOnItem(QtGui.QUndoCommand):
    """Make a drawing part of the picture it was drawn on.

    The picture then carries it when it is moved, scaled or turned, the
    way a group carries what is inside it. Kept apart from MoveToGroup
    because a picture has no box to refit and does not take the
    selection off what was just drawn.
    """

    def __init__(self, scene, item, target):
        super().__init__('Draw on image')
        self.scene = scene
        self.item = item
        self.target = target
        self.old_parent = item.parentItem()
        self.old_pos = item.pos()

    def reparent(self, parent):
        """Re-parent, keeping how the drawing looks on screen.

        A picture may be scaled or turned, so what goes onto it has to
        take up the difference itself or it would jump.
        """

        scene_pos = self.item.scenePos()
        appearance = self.item.get_appearance()
        self.item.setParentItem(parent)
        if parent is None and self.item.scene() is None:
            self.scene.addItem(self.item)
        self.item.set_appearance(appearance)
        if parent is None:
            self.item.setPos(scene_pos)
        else:
            self.item.setPos(parent.mapFromScene(scene_pos))

    def redo(self):
        self.reparent(self.target)

    def undo(self):
        self.reparent(self.old_parent)
        self.item.setPos(self.old_pos)


class PutStamp(QtGui.QUndoCommand):
    """Put a stamp on an item: a new one, or one pasted loose.

    ``pos`` and ``scale`` are the stamp's on the item. Qt takes an item
    off whatever holds it as it takes it off the board, so redoing
    gives it its place on the item again, and its size. Undoing takes a
    new stamp off the board, and leaves a pasted one as it was pasted.
    """

    def __init__(self, scene, stamp, target, pos, scale):
        super().__init__('Put a stamp')
        self.scene = scene
        self.stamp = stamp
        self.target = target
        self.pos = pos
        self.scale = scale
        self.was = None
        if stamp.scene() is not None:
            self.was = (stamp.parentItem(), stamp.pos(), stamp.scale())

    def redo(self):
        self.stamp.setParentItem(self.target)
        self.stamp.setPos(self.pos)
        self.stamp.setScale(self.scale)

    def undo(self):
        if self.was is None:
            self.stamp.setSelected(False)
            self.scene.removeItem(self.stamp)
            return
        parent, pos, scale = self.was
        self.stamp.setParentItem(parent)
        self.stamp.setPos(pos)
        self.stamp.setScale(scale)


class ChangeDrawColor(QtGui.QUndoCommand):
    """Change the colour of drawn lines and arrows."""

    def __init__(self, items, color):
        super().__init__('Change drawing colour')
        self.items = list(items)
        self.color = color
        self.old_colors = [item.color for item in self.items]

    def redo(self):
        for item in self.items:
            item.color = self.color
            item.update()

    def undo(self):
        for item, color in zip(self.items, self.old_colors):
            item.color = color
            item.update()


class ChangeGroupBoxColor(QtGui.QUndoCommand):
    """Change the colour of the box behind grouped items."""

    def __init__(self, groups, color):
        super().__init__('Change group colour')
        self.groups = list(groups)
        self.color = color
        self.old_colors = [group.box_color for group in self.groups]

    def redo(self):
        for group in self.groups:
            group.box_color = self.color
            group.touch()

    def undo(self):
        for group, color in zip(self.groups, self.old_colors):
            group.box_color = color
            group.touch()


class ChangeText(QtGui.QUndoCommand):
    """Change the contents of a text item.

    Texts are handled as html so that formatting is preserved.
    """

    def __init__(self, item, new_text, old_text):
        super().__init__('Change text')
        self.item = item
        self.new_text = new_text
        self.old_text = old_text
        # Leaving a note without changing it is not an edit
        self.dates = EditDates(
            [item] if new_text != old_text else [])

    def redo(self):
        self.item.setHtml(self.new_text)
        self.dates.redo()

    def undo(self):
        self.item.setHtml(self.old_text)
        self.dates.undo()


class ChangeTextFormat(QtGui.QUndoCommand):
    """Change the formatting of text items.

    Since Qt's char formats are applied to the document directly, we
    store the whole html of each item before and after the change.
    """

    def __init__(self, items, new_htmls, old_htmls):
        super().__init__('Change text format')
        self.items = list(items)
        self.new_htmls = new_htmls
        self.old_htmls = old_htmls
        # Which words were selected when the change was made. Replacing
        # the html throws the cursor away, which would drop the
        # selection after every step -- so the words being formatted
        # would have to be picked again to format them twice.
        self.selections = [(item.textCursor().anchor(),
                            item.textCursor().position())
                           for item in self.items]
        self.dates = EditDates(
            [item for item, new, old in zip(self.items, new_htmls,
                                            old_htmls)
             if new != old])

    def apply(self, htmls):
        for item, html, selection in zip(self.items, htmls, self.selections):
            item.setHtml(html)
            anchor, position = selection
            cursor = item.textCursor()
            cursor.setPosition(anchor)
            cursor.setPosition(
                position, QtGui.QTextCursor.MoveMode.KeepAnchor)
            item.setTextCursor(cursor)

    def redo(self):
        self.apply(self.new_htmls)
        self.dates.redo()

    def undo(self):
        self.apply(self.old_htmls)
        self.dates.undo()


class ChangeTaskNumbers(QtGui.QUndoCommand):
    """Number the tasks of task lists, or take their numbers away."""

    def __init__(self, items, numbered):
        super().__init__('Number tasks')
        self.items = list(items)
        self.numbered = numbered
        self.old = [item.tasks_numbered for item in self.items]

    def redo(self):
        for item in self.items:
            item.set_tasks_numbered(self.numbered)

    def undo(self):
        for item, numbered in zip(self.items, self.old):
            item.set_tasks_numbered(numbered)


class PinNotes(QtGui.QUndoCommand):
    """Fasten notes to the window, or put them back on the board.

    Pinning takes a note out of any group and gives it the size it is
    seen at; putting it back on the board gives it the size that looks
    the same at the zoom of the moment. How it was before -- where, how
    big, in which group, how high in the stack -- is kept for undoing,
    and how it was after for redoing, rather than worked out again from
    a board that may have been moved about in between.
    """

    def __init__(self, view, items, pinned, places=None):
        super().__init__('Pin to the window' if pinned else 'Unpin')
        self.view = view
        self.items = list(items)
        self.pinned = pinned
        # Put back on the board: where in the window each one's top left
        # goes, if not where it is seen -- see BeeGraphicsView.unpin_note
        self.places = places or {}
        self.before = [self.state_of(item) for item in self.items]
        self.after = None

    @staticmethod
    def state_of(item):
        return {'pin': dict(item.pin) if item.pin else None,
                'parent': item.parentItem(),
                'pos': item.pos(),
                'scale': item.scale(),
                'z': item.zValue()}

    def redo(self):
        if self.after is None:
            for item in self.items:
                if self.pinned:
                    self.view.pin_note(item)
                else:
                    self.view.unpin_note(item, self.places.get(item))
            self.after = [self.state_of(item) for item in self.items]
        else:
            self.restore(self.after)
        self.view.place_pinned_notes()

    def undo(self):
        self.restore(self.before)
        self.view.place_pinned_notes()

    def restore(self, states):
        groups = set()
        for item, state in zip(self.items, states):
            # Off the window first, so that what follows is put back the
            # way it is on the board
            item.set_pin(None)
            if item.parentItem() is not state['parent']:
                groups.add(item.parentItem())
                groups.add(state['parent'])
                item.setParentItem(state['parent'])
            item.setPos(state['pos'])
            item.setScale(state['scale'])
            if state['pin'] is not None:
                item.set_pin(state['pin'])
            else:
                item.setZValue(state['z'])
        for group in groups:
            if getattr(group, 'TYPE', None) == 'group':
                self.view.scene.refit_group(group)


class ChangeLineWidth(QtGui.QUndoCommand):
    """Change how thick drawings are."""

    def __init__(self, items, factor):
        super().__init__('Change line width')
        self.items = list(items)
        self.factor = factor
        self.old_widths = [item.line_width for item in self.items]

    def redo(self):
        for item, width in zip(self.items, self.old_widths):
            item.set_line_width(width * self.factor)

    def undo(self):
        for item, width in zip(self.items, self.old_widths):
            item.set_line_width(width)


class TurnPage(QtGui.QUndoCommand):
    """Show another page of a PDF's picture."""

    def __init__(self, view, item, page):
        super().__init__('Turn page')
        self.view = view
        self.item = item
        self.page = page
        self.old_page = item.page

    def redo(self):
        self.turn_to(self.page)

    def undo(self):
        self.turn_to(self.old_page)

    def turn_to(self, page):
        self.item.show_page(page)
        if self.item.is_pinned:
            # A page of another size takes another place in the tab
            self.view.place_pinned_notes()
        self.view.update_image_toolbar()


class ChangeOutline(QtGui.QUndoCommand):
    """Put a contour on images, take it off, or change how thick it is.

    One command for all three, because they are all just a new width:
    zero is no contour.
    """

    def __init__(self, items, widths):
        super().__init__('Change outline')
        self.items = list(items)
        self.widths = list(widths)
        self.old_widths = [item.outline_width for item in self.items]

    def redo(self):
        for item, width in zip(self.items, self.widths):
            item.set_outline_width(width)

    def undo(self):
        for item, width in zip(self.items, self.old_widths):
            item.set_outline_width(width)


class ChangeLegend(QtGui.QUndoCommand):
    """Add, remove, reword or recolour a line of the board's legend.

    One command for all of them: each is simply a new list of lines.
    It goes on the undo stack like anything else, which is also what
    marks the board as having unsaved changes.
    """

    def __init__(self, scene, rows):
        super().__init__('Change legend')
        self.scene = scene
        self.rows = [dict(row) for row in rows]
        self.old_rows = [dict(row) for row in scene.legend]

    def redo(self):
        self.scene.set_legend(self.rows)

    def undo(self):
        self.scene.set_legend(self.old_rows)


class ChangeCaption(QtGui.QUndoCommand):
    """Set an image's caption and the colour of the band it sits in."""

    def __init__(self, items, caption, color):
        super().__init__('Change caption')
        self.items = list(items)
        self.caption = caption
        self.color = color
        self.old = [(item.caption, item.caption_color)
                    for item in self.items]
        # Its words, not only their colour
        self.dates = EditDates(
            [item for item in self.items if item.caption != caption])

    def redo(self):
        for item in self.items:
            item.caption_color = self.color
            item.caption = self.caption
        self.dates.redo()

    def undo(self):
        for item, (caption, color) in zip(self.items, self.old):
            item.caption_color = color
            item.caption = caption
        self.dates.undo()


class ShowLinkAsCard(QtGui.QUndoCommand):
    """Show links' pictures as cards, or as the whole pictures.

    Each keeps its top left corner where it was, so a card opened up
    into its picture grows out from where the card was, and back. How
    big each comes out is asked of ``scale_for`` once its new shape is
    in, the first time only: a redo puts back what was done.
    """

    def __init__(self, items, card, scale_for):
        super().__init__('Show link as card' if card
                         else 'Show link as picture')
        self.items = list(items)
        self.card = card
        self.scale_for = scale_for
        self.scales = None
        self.old = [(item.link_card, item.scale(), item.pos())
                    for item in self.items]

    def redo(self):
        scales = []
        for number, item in enumerate(self.items):
            corner = item.mapToParent(
                item.bounding_rect_unselected().topLeft())
            item.link_card = self.card
            scale = (self.scales[number] if self.scales is not None
                     else self.scale_for(item))
            scales.append(scale)
            item.setScale(scale)
            moved = item.mapToParent(
                item.bounding_rect_unselected().topLeft())
            item.setPos(item.pos() + corner - moved)
        self.scales = scales

    def undo(self):
        for item, (card, scale, pos) in zip(self.items, self.old):
            item.link_card = card
            item.setScale(scale)
            item.setPos(pos)


class ChangeTitle(QtGui.QUndoCommand):
    """Set an item's title and the colour of the band it sits in.

    One command for both, because they are asked for together: the
    words and their colour are chosen side by side. Groups and notes
    both have a title band, and this works on either.
    """

    def __init__(self, items, title, header_color, align=None, size=None):
        super().__init__('Change title')
        self.items = list(items)
        self.title = title
        self.header_color = header_color
        self.align = align
        # A note holds a size for its heading; a group works its own out
        self.size = size
        self.old = [(item.title, item.header_color, item.title_align,
                     item.stored_title_size()) for item in self.items]
        # Notes; groups are touched, as they always were
        self.dates = EditDates(
            [item for item in self.items if item.title != title])

    @staticmethod
    def touch(item):
        # Groups keep a record of when they were last changed their own
        # way; see EditDates
        if hasattr(item, 'touch'):
            item.touch()

    def redo(self):
        for item in self.items:
            item.header_color = self.header_color
            if self.align is not None:
                item.title_align = self.align
            if self.size is not None:
                item.set_title_size(self.size)
            # Last, because setting it re-measures the item
            item.title = self.title
            self.touch(item)
        self.dates.redo()

    def undo(self):
        for item, (title, color, align, size) in zip(self.items, self.old):
            item.header_color = color
            item.title_align = align
            if size is not None:
                item.set_title_size(size)
            item.title = title
            self.touch(item)
        self.dates.undo()


class ChangeBandTextScale(QtGui.QUndoCommand):
    """Make the words in a band bigger or smaller.

    A group's title is measured from the width of its box and a
    picture's caption from the width of its crop. This changes the
    share of that they take, not a size in points, so an item that
    grows still grows its band.
    """

    def __init__(self, items, factor):
        super().__init__('Change title size')
        self.items = list(items)
        self.factor = factor
        self.old = [item.band_scale for item in self.items]

    def redo(self):
        for item in self.items:
            item.grow_band_text(self.factor)

    def undo(self):
        for item, scale in zip(self.items, self.old):
            item.set_band_text_scale(scale)


class ChangeOutlineColor(QtGui.QUndoCommand):
    """Change the colour of the contour round images."""

    def __init__(self, items, color):
        super().__init__('Change outline colour')
        self.items = list(items)
        self.color = color
        self.old_colors = [item.outline_color for item in self.items]

    def redo(self):
        for item in self.items:
            item.outline_color = self.color
            item.update()

    def undo(self):
        for item, color in zip(self.items, self.old_colors):
            item.outline_color = color
            item.update()


class ChangeTextWidth(QtGui.QUndoCommand):
    """Change the width text items wrap their text at."""

    def __init__(self, items, width, old_widths, ignore_first_redo=False):
        super().__init__('Change text width')
        self.items = list(items)
        self.width = width
        self.old_widths = list(old_widths)
        self.ignore_first_redo = ignore_first_redo
        self.first_redo = True

    def redo(self):
        if self.first_redo:
            self.first_redo = False
            if self.ignore_first_redo:
                # The drag already left the items at the new width
                return
        for item in self.items:
            item.set_wrap_width(self.width)

    def undo(self):
        for item, width in zip(self.items, self.old_widths):
            item.set_wrap_width(width)


class ChangeDrawPoints(QtGui.QUndoCommand):
    """Move one end of a line, arrow or curve.

    The fastenings go with it: dragging an end off a note loosens it,
    and dropping it on another takes hold of that one instead.
    """

    def __init__(self, item, points, old_points, ends, old_ends):
        super().__init__('Move line end')
        self.item = item
        self.points = points
        self.old_points = [[p.x(), p.y()] for p in old_points]
        self.ends = dict(ends)
        self.old_ends = dict(old_ends)

    def apply(self, points, ends):
        self.item.set_points(points)
        self.item.ends = dict(ends)
        self.item.follow_attachments()

    def redo(self):
        self.apply(self.points, self.ends)

    def undo(self):
        self.apply(self.old_points, self.old_ends)


class ChangeTextBoxColor(QtGui.QUndoCommand):
    """Change the colour of the box drawn behind text items."""

    def __init__(self, items, color):
        super().__init__('Change text box colour')
        self.items = list(items)
        self.color = color
        self.old_colors = [item.box_color for item in self.items]

    @staticmethod
    def set_color(item, color):
        item.box_color = color
        # The text colour comes from the box, so it changes along with it.
        # Only the colour: rewriting the font here would undo a choice of
        # font every time the box was recoloured.
        item.refresh_text_colors()

    def redo(self):
        for item in self.items:
            self.set_color(item, self.color)

    def undo(self):
        for item, color in zip(self.items, self.old_colors):
            self.set_color(item, color)


class ChangeOpacity(QtGui.QUndoCommand):
    """Change opacity on images."""

    def __init__(self, items, opacity, ignore_first_redo=False):
        super().__init__('Change Opacity')
        self.ignore_first_redo = ignore_first_redo
        self.items = list(filter(lambda item: item.is_image, items))
        self.opacity = opacity
        self.old_opacities = [item.opacity() for item in items]

    def redo(self):
        if self.ignore_first_redo:
            self.ignore_first_redo = False
            return

        for item in self.items:
            item.setOpacity(self.opacity)

    def undo(self):
        for item, opacity in zip(self.items, self.old_opacities):
            item.setOpacity(opacity)


class ToggleGrayscale(QtGui.QUndoCommand):
    """Toggle grayscale mode on images."""

    def __init__(self, items, grayscale):
        super().__init__('Toggle Grayscale')
        self.items = list(filter(lambda item: item.is_image, items))
        self.grayscale = grayscale
        # Of the images only, as they are put back: taken from everything
        # chosen, a note among the pictures put each picture after it
        # back the way the one before it had been
        self.old_grayscales = [item.grayscale for item in self.items]

    def redo(self):
        for item in self.items:
            item.grayscale = self.grayscale

    def undo(self):
        for item, grayscale in zip(self.items, self.old_grayscales):
            item.grayscale = grayscale
