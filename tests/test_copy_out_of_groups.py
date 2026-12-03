"""Something copied out of a group comes back as big, as turned and
where it was seen: the group that scaled it is not there to do that for
the copy."""

import pytest
from PyQt6 import QtCore, QtGui

from beeref import commands
from beeref.items import BeePixmapItem, BeeTextItem


def picture(view, x=0, y=0):
    img = QtGui.QImage(300, 200, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(60, 60, 60))
    item = BeePixmapItem(img)
    view.scene.addItem(item)
    item.setPos(x, y)
    return item


def note(view, x=0, y=0, words='copied words'):
    item = BeeTextItem(words)
    view.scene.addItem(item)
    item.setPos(x, y)
    item.setScale(3)
    return item


def group_of(view, *items):
    view.scene.clearSelection()
    for item in items:
        item.setSelected(True)
    view.on_action_group_items()
    group = items[0].parentItem()
    view.scene.clearSelection()
    return group


def copy(view, *items):
    """Copy items chosen inside their group, as the board's Copy does."""

    view.scene.enter_group(items[0].parentItem(), items[0])
    for item in items:
        item.setSelected(True)
    view.scene.copy_selection_to_internal_clipboard()
    view.scene.exit_group()
    view.scene.clearSelection()


def paste(view, where):
    before = [item for item in view.scene.items()
              if hasattr(item, 'save_id')]
    view.scene.paste_from_internal_clipboard(where)
    return [item for item in view.scene.items()
            if hasattr(item, 'save_id') and item not in before
            and getattr(item, 'TYPE', None) != 'group']


def looks(item):
    scale, rotation, flip = item.get_appearance()
    return round(scale, 6), round(rotation, 6) % 360, flip


def test_a_note_copied_out_of_a_shrunk_group_keeps_its_size(view):
    copied = note(view)
    group = group_of(view, copied, picture(view, 400, 0))
    group.setScale(0.25)
    copy(view, copied)

    [pasted] = paste(view, QtCore.QPointF(50000, 50000))

    assert pasted.parentItem() is None
    assert looks(pasted) == looks(copied) == (0.75, 0, 1)


def test_pasted_into_another_group_it_keeps_its_size_too(view):
    copied = note(view)
    group_of(view, copied, picture(view, 400, 0)).setScale(0.25)
    other = group_of(view, picture(view, 20000, 0))
    other.setScale(4)
    copy(view, copied)

    [pasted] = paste(view, other.mapToScene(other.rect().center()))

    assert pasted.parentItem() is other
    assert looks(pasted) == looks(copied)


def test_a_note_in_a_subgroup_keeps_its_size(view):
    copied = note(view)
    inner = group_of(view, copied, picture(view, 400, 0))
    inner.setScale(0.5)
    outer = group_of(view, inner, picture(view, 0, 2000))
    outer.setScale(0.4)
    copy(view, copied)

    [pasted] = paste(view, QtCore.QPointF(50000, 50000))

    assert looks(pasted) == looks(copied) == (0.6, 0, 1)


def test_cut_out_of_a_group_it_keeps_its_size(view):
    # Cut takes it out of the group before it is pasted
    copied = note(view)
    group_of(view, copied, picture(view, 400, 0)).setScale(0.25)
    seen = looks(copied)
    copy(view, copied)
    view.scene.undo_stack.push(commands.DeleteItems(view.scene, [copied]))

    [pasted] = paste(view, QtCore.QPointF(50000, 50000))

    assert looks(pasted) == seen


@pytest.mark.parametrize('turn, flip', [(30, False), (0, True)])
def test_a_turned_or_flipped_group_turns_or_flips_the_copy(view, turn, flip):
    copied = picture(view)
    group = group_of(view, copied, picture(view, 400, 0))
    group.setRotation(turn)
    if flip:
        group.do_flip()
    copy(view, copied)

    [pasted] = paste(view, QtCore.QPointF(50000, 50000))

    assert looks(pasted) == looks(copied)


def test_several_copied_together_stay_where_they_were_to_each_other(view):
    first = note(view, 0, 0, 'first')
    second = note(view, 1000, 600, 'second')
    group_of(view, first, second).setScale(0.25)
    apart = second.scenePos() - first.scenePos()
    copy(view, first, second)

    pasted = paste(view, QtCore.QPointF(50000, 50000))
    by_words = {item.toPlainText(): item for item in pasted}

    moved = by_words['second'].scenePos() - by_words['first'].scenePos()
    assert moved.x() == pytest.approx(apart.x())
    assert moved.y() == pytest.approx(apart.y())


def test_copied_on_the_board_nothing_changes(view):
    loose = note(view)
    loose.setRotation(10)
    view.scene.clearSelection()
    loose.setSelected(True)
    view.scene.copy_selection_to_internal_clipboard()

    [pasted] = paste(view, QtCore.QPointF(50000, 50000))

    assert looks(pasted) == looks(loose)
