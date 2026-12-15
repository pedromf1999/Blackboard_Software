"""The strip of stamps comes to the mouse once a stamp is put down.

It opens under the tool bar. Putting several stamps down, a different
one each time, was a trip to the corner and back for each; now the
strip sits beside the last stamp put down, as the bar of a drawing just
drawn does.
"""

from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
import pytest

from beeref import constants
from beeref.items import BeePixmapItem, BeeStampItem


@pytest.fixture
def board(main_window, view, qtbot):
    """A window on screen, the board seen at 100%, the stamps open."""

    main_window.resize(1000, 700)
    main_window.show()
    qtbot.waitExposed(main_window)
    view.shortcuts_hint.hide()
    view.setTransform(QtGui.QTransform())
    view.draw_toolbar.stamps.click()
    return view


def settled():
    """The board takes in what was added a moment later, how far it
    reaches with it."""

    QtWidgets.QApplication.processEvents()


def picture(view, pos):
    image = QtGui.QImage(300, 200, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(90, 90, 120))
    item = BeePixmapItem(image)
    view.scene.addItem(item)
    item.setPos(*pos)
    settled()
    # The pictures are put either side of the middle of the board
    view.centerOn(QtCore.QPointF(0, 0))
    settled()
    return item


def pick(view, kind):
    view.draw_toolbar.buttons[constants.STAMP_TOOL_PREFIX + kind].click()


def put(view, item):
    """A click with the stamp tool on the middle of an item; the stamp
    put down."""

    before = set(item.childItems())
    view.stamp_at(view.mapFromScene(item.sceneBoundingRect().center()))
    [stamp] = set(item.childItems()) - before
    settled()
    return stamp


def strip(view):
    return view.draw_toolbar.stamp_bar


def under_the_tool_bar(view):
    bar = view.draw_toolbar
    return strip(view).y() == bar.y() + bar.height() + strip(view).GAP


def just_above(view, stamp):
    seen = view.mapFromScene(stamp.sceneBoundingRect()).boundingRect()
    geometry = strip(view).geometry()
    return (geometry.bottom() < seen.top()
            and seen.top() - geometry.bottom() <= 2 * strip(view).BESIDE_GAP
            and abs(geometry.center().x() - seen.center().x()) <= 1)


def test_it_opens_under_the_tool_bar(board):
    picture(board, (-350, -100))
    pick(board, BeeStampItem.EYE)
    assert strip(board).isVisible()
    assert under_the_tool_bar(board)


def test_once_a_stamp_is_down_it_sits_beside_it(board):
    item = picture(board, (-350, -100))
    pick(board, BeeStampItem.EYE)
    stamp = put(board, item)
    assert strip(board).isVisible()
    assert just_above(board, stamp)


def test_another_one_is_picked_where_it_is(board):
    first = picture(board, (-350, -100))
    second = picture(board, (150, -50))
    pick(board, BeeStampItem.EYE)
    put(board, first)
    place = strip(board).pos()
    # The buttons on the strip where it now sits
    QTest.mouseClick(board.draw_toolbar.buttons[
        constants.STAMP_TOOL_PREFIX + BeeStampItem.CROSS],
        Qt.MouseButton.LeftButton)
    assert board.draw_tool == \
        constants.STAMP_TOOL_PREFIX + BeeStampItem.CROSS
    assert strip(board).pos() == place
    stamp = put(board, second)
    assert stamp.kind == BeeStampItem.CROSS
    assert just_above(board, stamp)


def test_it_follows_the_stamp_when_the_board_moves(board):
    item = picture(board, (-350, -100))
    pick(board, BeeStampItem.EYE)
    stamp = put(board, item)
    before = strip(board).pos()
    board.pan(QtCore.QPointF(-150, -60))
    assert strip(board).pos() != before
    assert just_above(board, stamp)


def test_undone_it_goes_to_the_stamp_before_and_then_back(board):
    first = picture(board, (-350, -100))
    second = picture(board, (150, -50))
    pick(board, BeeStampItem.EYE)
    earlier = put(board, first)
    put(board, second)
    board.undo_stack.undo()
    settled()
    assert just_above(board, earlier)
    board.undo_stack.undo()
    settled()
    assert strip(board).isVisible()
    assert under_the_tool_bar(board)


def test_put_away_it_opens_under_the_tool_bar_again(board):
    item = picture(board, (-350, -100))
    pick(board, BeeStampItem.EYE)
    put(board, item)
    board.set_draw_tool(None)
    assert not strip(board).isVisible()
    board.draw_toolbar.stamps.click()
    assert strip(board).isVisible()
    assert under_the_tool_bar(board)


def test_with_no_room_above_it_goes_under(board):
    item = picture(board, (-350, -100))
    pick(board, BeeStampItem.EYE)
    # The middle of the picture near the top of the window
    board.pan(QtCore.QPointF(
        0, board.mapFromScene(item.sceneBoundingRect().center()).y() - 10))
    stamp = put(board, item)
    seen = board.mapFromScene(stamp.sceneBoundingRect()).boundingRect()
    assert strip(board).y() >= 0
    assert strip(board).geometry().top() > seen.bottom()


def test_a_click_on_nothing_leaves_it_where_it_is(board):
    item = picture(board, (-350, -100))
    pick(board, BeeStampItem.EYE)
    put(board, item)
    place = strip(board).pos()
    board.stamp_at(board.mapFromScene(QtCore.QPointF(-2000, -2000)))
    assert strip(board).pos() == place
