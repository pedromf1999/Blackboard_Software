"""Ungrouping keeps everything where it was seen, however the group was
moved, scaled or turned; undoing puts the group back where it was, in
the group around it if it had one."""

import pytest
from PyQt6 import QtGui

from beeref.items import BeePixmapItem, BeeTextItem


def picture(view, x=0, y=0):
    img = QtGui.QImage(300, 200, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(60, 60, 60))
    item = BeePixmapItem(img)
    view.scene.addItem(item)
    item.setPos(x, y)
    return item


def note(view, x=0, y=0):
    item = BeeTextItem('words')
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


def seen(item):
    """How big, turned and flipped it is seen, and where."""

    scale, rotation, flip = item.get_appearance()
    pos = item.scenePos()
    return (round(scale, 6), round(rotation, 6) % 360, flip,
            round(pos.x(), 3), round(pos.y(), 3))


def own(item):
    """Its own values, in whatever it sits in."""

    pos = item.pos()
    return (item.parentItem(), item.scale(), item.rotation(),
            item.transform(), round(pos.x(), 6), round(pos.y(), 6))


def ungroup(view, group):
    view.scene.clearSelection()
    if group.parentItem() is not None:
        view.scene.enter_group(group.parentItem(), group)
    else:
        group.setSelected(True)
    view.on_action_ungroup_items()


def nested(view):
    """A note in a subgroup made half the size and moved, in a group of
    its own made bigger, moved and turned."""

    inside = note(view, 500, 0)
    inner = group_of(view, inside, picture(view))
    inner.setScale(0.5)
    inner.moveBy(700, 300)
    outer = group_of(view, inner, picture(view, 0, 3000))
    outer.setScale(1.5)
    outer.setRotation(10)
    outer.moveBy(-200, 400)
    return inside, inner, outer


def test_a_moved_and_shrunk_subgroup_ungrouped_keeps_its_note_in_place(view):
    inside, inner, outer = nested(view)
    before = seen(inside)

    ungroup(view, inner)

    assert inner.scene() is None
    assert inside.parentItem() is outer
    assert seen(inside) == before


def test_a_group_on_the_board_ungrouped_keeps_its_items_in_place(view):
    inside = note(view, 500, 0)
    group = group_of(view, inside, picture(view))
    group.setScale(0.25)
    group.setRotation(30)
    group.moveBy(900, -400)
    before = seen(inside)

    ungroup(view, group)

    assert inside.parentItem() is None
    assert seen(inside) == before


def test_a_flipped_group_ungrouped_leaves_its_items_flipped(view):
    inside = picture(view, 500, 0)
    group = group_of(view, inside, picture(view))
    group.do_flip()
    before = seen(inside)

    ungroup(view, group)

    assert seen(inside) == before


def test_undone_the_subgroup_is_back_in_its_group_as_it_was(view):
    inside, inner, outer = nested(view)
    before = (own(inside), own(inner), seen(inside))

    ungroup(view, inner)
    view.undo_stack.undo()

    assert inner.parentItem() is outer
    assert (own(inside), own(inner), seen(inside)) == before
    assert inner.isSelected()


def test_undone_the_boxes_are_as_they_were(view):
    inside, inner, outer = nested(view)
    boxes = (inner.rect(), outer.rect())

    ungroup(view, inner)
    # Leaving the group around it refits its box without the subgroup
    view.scene.refit_group(outer)
    view.undo_stack.undo()

    assert (inner.rect(), outer.rect()) == boxes


def test_undone_and_done_again_each_time_alike(view):
    inside, inner, outer = nested(view)
    before = seen(inside)

    ungroup(view, inner)
    for _ in range(2):
        view.undo_stack.undo()
        assert inner.parentItem() is outer
        assert seen(inside) == before
        view.undo_stack.redo()
        assert inside.parentItem() is outer
        assert seen(inside) == before


def test_a_stretched_picture_keeps_its_stretch_through_it_all(view):
    stretched = picture(view, 500, 0)
    stretched.set_stretch(2, 1)
    group = group_of(view, stretched, picture(view))
    group.setScale(0.5)
    before = (seen(stretched), stretched.stretch)
    inside = own(stretched)

    ungroup(view, group)
    assert (seen(stretched), stretched.stretch) == before
    view.undo_stack.undo()

    assert own(stretched) == inside


@pytest.mark.parametrize('in_a_group', [False, True])
def test_a_group_left_as_it_was_made_ungroups_as_before(view, in_a_group):
    inside = note(view, 500, 0)
    group = group_of(view, inside, picture(view))
    if in_a_group:
        group_of(view, group, picture(view, 0, 3000))
    before = seen(inside)
    parent = group.parentItem()

    ungroup(view, group)

    assert inside.parentItem() is parent
    assert seen(inside) == before
