"""Undoing a delete puts each item back where it was: in its group, at
the size the group made it, with the group's box as it was."""

from unittest.mock import patch

import pytest
from PyQt6 import QtGui, QtWidgets

from beeref import commands
from beeref.items import BeeDrawItem, BeePixmapItem, BeeTextItem


def picture(view, x=0, y=0):
    img = QtGui.QImage(300, 200, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(60, 60, 60))
    item = BeePixmapItem(img)
    view.scene.addItem(item)
    item.setPos(x, y)
    return item


def note(view, x=0, y=0, words='words'):
    item = BeeTextItem(words)
    view.scene.addItem(item)
    item.setPos(x, y)
    return item


def group_of(view, *items):
    view.scene.clearSelection()
    for item in items:
        item.setSelected(True)
    view.on_action_group_items()
    group = items[0].parentItem()
    view.scene.clearSelection()
    return group


class Clipboard:
    """The clipboard, made up: the computer's own is left alone."""

    def setMimeData(self, mimedata, mode=None):
        self.mimedata = mimedata


def where(item):
    """Its group, how big and turned it is seen, and where."""

    scale, rotation, flip = item.get_appearance()
    pos = item.scenePos()
    return (item.parentItem(), round(scale, 6), round(rotation, 6), flip,
            round(pos.x(), 4), round(pos.y(), 4))


def delete_inside(view, item):
    """Choose an item inside its group and press Delete."""

    view.scene.enter_group(item.parentItem(), item)
    view.on_action_delete_items()


def test_a_note_deleted_from_a_shrunk_group_comes_back_in_it(view):
    deleted = note(view, 500, 0)
    group = group_of(view, picture(view), deleted)
    group.setScale(0.25)
    before = where(deleted)

    delete_inside(view, deleted)
    assert deleted.scene() is None
    view.undo_stack.undo()

    assert where(deleted) == before
    assert deleted.parentItem() is group
    assert deleted.isSelected()


def test_one_deleted_from_a_subgroup_comes_back_in_the_subgroup(view):
    deleted = note(view, 500, 0)
    inner = group_of(view, picture(view), deleted)
    inner.setScale(0.5)
    inner.setRotation(20)
    outer = group_of(view, inner, picture(view, 0, 3000))
    outer.setScale(0.4)
    before = where(deleted)

    delete_inside(view, deleted)
    view.undo_stack.undo()

    assert where(deleted) == before
    assert deleted.parentItem() is inner


def test_undone_and_done_again_it_goes_and_comes_back_each_time(view):
    deleted = note(view, 500, 0)
    group_of(view, picture(view), deleted).setScale(0.25)
    before = where(deleted)

    delete_inside(view, deleted)
    for _ in range(2):
        view.undo_stack.undo()
        assert where(deleted) == before
        view.undo_stack.redo()
        assert deleted.scene() is None
    view.undo_stack.undo()
    assert where(deleted) == before


def test_the_group_box_is_as_it_was_though_refitted_since(view):
    deleted = note(view, 3000, 2000)
    group = group_of(view, picture(view), deleted)
    box = group.rect()

    delete_inside(view, deleted)
    # Leaving the group refits its box without what was deleted
    view.scene.refit_group(group)
    assert group.rect() != box
    view.undo_stack.undo()

    assert group.rect() == box


def test_cut_out_of_a_group_and_undone_it_comes_back_in_it(view):
    cut = note(view, 500, 0)
    group = group_of(view, picture(view), cut)
    group.setScale(0.25)
    before = where(cut)

    view.scene.enter_group(group, cut)
    with patch.object(QtWidgets.QApplication, 'clipboard',
                      return_value=Clipboard()):
        view.on_action_cut()
    view.undo_stack.undo()

    assert where(cut) == before


def test_an_empty_note_dropped_from_a_group_comes_back_in_it(view):
    # Writing a note empty takes it away when the writing ends
    emptied = note(view, 500, 0)
    group = group_of(view, picture(view), emptied)
    group.setScale(0.25)
    before = where(emptied)
    emptied.enter_edit_mode()
    emptied.setPlainText('')
    emptied.exit_edit_mode()
    assert emptied.scene() is None

    view.undo_stack.undo()

    assert where(emptied) == before


def test_a_drawing_deleted_from_a_picture_comes_back_on_it(view):
    drawn_on = picture(view)
    drawn_on.setScale(3)
    sketch = BeeDrawItem(points=[[0, 0], [30, 20]], kind=BeeDrawItem.SKETCH)
    sketch.setParentItem(drawn_on)
    sketch.setPos(50, 40)
    before = where(sketch)

    view.undo_stack.push(commands.DeleteItems(view.scene, [sketch]))
    view.undo_stack.undo()

    assert where(sketch) == before
    assert sketch.parentItem() is drawn_on


def test_a_deleted_group_comes_back_with_what_is_in_it(view):
    inside = note(view, 500, 0)
    group = group_of(view, picture(view), inside)
    group.setScale(0.25)
    before = where(inside)
    group.setSelected(True)

    view.on_action_delete_items()
    view.undo_stack.undo()

    assert group.scene() is view.scene
    assert where(inside) == before


@pytest.mark.parametrize('scale', [1, 0.25])
def test_on_the_board_nothing_changes(view, scale):
    loose = note(view, 500, 0)
    loose.setScale(scale)
    before = where(loose)
    view.scene.clearSelection()
    loose.setSelected(True)

    view.on_action_delete_items()
    view.undo_stack.undo()

    assert where(loose) == before
    assert loose.parentItem() is None


def test_its_group_gone_it_comes_back_as_it_was_seen(view):
    # Should its group have left the board some other way meanwhile
    deleted = note(view, 500, 0)
    group = group_of(view, picture(view), deleted)
    group.setScale(0.25)
    seen = where(deleted)[1:]
    command = commands.DeleteItems(view.scene, [deleted])
    command.redo()
    view.scene.removeItem(group)

    command.undo()

    assert deleted.parentItem() is None
    assert deleted.scene() is view.scene
    assert where(deleted)[1:] == seen
