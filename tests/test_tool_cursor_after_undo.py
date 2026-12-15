"""Ctrl+Z with a tool in hand leaves the tool's cursor showing.

The undo went through the end of picking a colour off the board, which
put the arrow back. The tool stayed in hand -- the next click still put
a stamp down, or drew -- with the arrow saying it had been put away.
"""

from PyQt6 import QtCore, QtGui
from PyQt6.QtCore import Qt
import pytest

from beeref import constants
from beeref.items import BeeDrawItem, BeePixmapItem, BeeStampItem


@pytest.fixture
def board(main_window, view, qtbot):
    main_window.resize(1000, 700)
    main_window.show()
    qtbot.waitExposed(main_window)
    view.shortcuts_hint.hide()
    view.setTransform(QtGui.QTransform())
    return view


def picture(view):
    image = QtGui.QImage(300, 200, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(90, 90, 120))
    item = BeePixmapItem(image)
    view.scene.addItem(item)
    return item


def cursor(view):
    return view.viewport().cursor().shape()


def test_the_stamp_stays_the_cursor_after_ctrl_z(board):
    item = picture(board)
    board.set_draw_tool(constants.STAMP_TOOL_PREFIX + BeeStampItem.EYE)
    board.stamp_at(board.mapFromScene(item.sceneBoundingRect().center()))
    board.on_action_undo()
    assert board.draw_tool == constants.STAMP_TOOL_PREFIX + BeeStampItem.EYE
    assert cursor(board) == Qt.CursorShape.BitmapCursor


def test_the_cross_of_a_drawing_tool_stays_after_ctrl_z(board):
    picture(board)
    board.set_draw_tool(BeeDrawItem.SKETCH)
    board.on_action_undo()
    assert cursor(board) == Qt.CursorShape.CrossCursor


def test_with_no_tool_it_is_the_arrow(board):
    picture(board)
    board.set_draw_tool(None)
    board.on_action_undo()
    assert cursor(board) == Qt.CursorShape.ArrowCursor


def test_picking_a_colour_off_the_board_still_ends_with_the_arrow(board):
    picture(board)
    board.set_draw_tool(None)
    board.active_mode = board.SAMPLE_COLOR_MODE
    board.viewport().setCursor(Qt.CursorShape.CrossCursor)
    board.cancel_sample_color_mode()
    assert cursor(board) == Qt.CursorShape.ArrowCursor
    assert board.active_mode is None


def test_redo_too(board):
    item = picture(board)
    board.set_draw_tool(constants.STAMP_TOOL_PREFIX + BeeStampItem.CHECK)
    board.stamp_at(board.mapFromScene(QtCore.QPointF(
        item.sceneBoundingRect().center())))
    board.on_action_undo()
    board.on_action_redo()
    assert cursor(board) == Qt.CursorShape.BitmapCursor
