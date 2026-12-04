"""Pictures of any size are laid out side by side, however far out the
board is seen: rpack counts in numbers that fit in 32 bits on Windows."""

from unittest.mock import MagicMock, patch

import pytest
from PyQt6 import QtCore, QtGui

from beeref import commands
from beeref.items import BeePixmapItem


def pictures(view, count, scale):
    found = []
    for _ in range(count):
        item = BeePixmapItem(QtGui.QImage())
        item.crop = QtCore.QRectF(0, 0, 800, 500)
        item.setScale(scale)
        view.scene.addItem(item)
        item.setSelected(True)
        found.append(item)
    return found


def overlapping(items):
    rects = [view_rect(item) for item in items]
    return [(a, b) for i, a in enumerate(rects) for b in rects[i + 1:]
            if a.intersected(b).width() > 0 and a.intersected(b).height() > 0]


def view_rect(item):
    return item.mapToScene(item.bounding_rect_unselected()).boundingRect()


@pytest.mark.parametrize('scale', [1e3, 1e7])
def test_huge_pictures_are_laid_out_side_by_side(view, scale):
    items = pictures(view, 5, scale)
    view.scene.cancel_crop_mode = MagicMock()

    view.scene.arrange_optimal()

    assert not overlapping(items)
    # Close together still: laid out, not scattered
    whole = view.scene.itemsBoundingRect(items=items)
    assert whole.width() * whole.height() < 3 * 5 * 800 * 500 * scale ** 2


def test_pictures_of_very_different_sizes_do_not_overlap(view):
    big = pictures(view, 1, 1e7)
    small = pictures(view, 4, 1)
    view.scene.cancel_crop_mode = MagicMock()

    view.scene.arrange_optimal()

    assert not overlapping(big + small)


def test_the_step_of_undo_is_closed_whatever_goes_wrong(view):
    item = BeePixmapItem(QtGui.QImage())
    view.undo_stack.beginMacro('Insert Images')
    view.undo_stack.push(commands.InsertItems(view.scene, [item]))
    with patch.object(view.scene, 'arrange_default',
                      side_effect=OverflowError('too large')):
        with pytest.raises(OverflowError):
            view.on_insert_images_finished(False, None, [])

    # Inside an open step there is nothing to undo
    assert view.undo_stack.canUndo()
