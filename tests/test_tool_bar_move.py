"""The bar of tools, taken by its grip and put anywhere in the window:
upright against the left or right side, flat elsewhere, and kept there
for this computer."""

import pytest
from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from beeref.items import BeePixmapItem, BeeTextItem
from tests.elsewhere import saved_elsewhere


@pytest.fixture
def board(main_window, view, qtbot):
    main_window.resize(1200, 800)
    main_window.show()
    qtbot.waitExposed(main_window)
    view.shortcuts_hint.hide()
    image = QtGui.QImage(400, 300, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(90, 90, 120))
    view.scene.addItem(BeePixmapItem(image))
    view.setTransform(QtGui.QTransform())
    QtWidgets.QApplication.processEvents()
    return view


def drag_grip(view, to, steps=10):
    """Take the bar by its grip and let go of it with the mouse here, in
    the view's own pixels."""

    grip = view.draw_toolbar.grip
    start = grip.rect().center()
    QTest.mousePress(grip, Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, start)
    start_global = grip.mapToGlobal(start)
    end_global = view.mapToGlobal(to)
    for step in range(1, steps + 1):
        point = start_global + (end_global - start_global) * step / steps
        event = QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseMove,
            QtCore.QPointF(grip.mapFromGlobal(point)), QtCore.QPointF(point),
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier)
        QtGui.QGuiApplication.sendEvent(grip, event)
    QTest.mouseRelease(grip, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier,
                       grip.mapFromGlobal(end_global))
    QtWidgets.QApplication.processEvents()


def grip_centre(view):
    grip = view.draw_toolbar.grip
    return grip.mapTo(view, grip.rect().center())


def test_at_first_it_lies_along_the_top_left_corner(board):
    bar = board.draw_toolbar
    assert bar.pos() == QtCore.QPoint(bar.MARGIN, bar.MARGIN)
    assert not bar.vertical
    assert bar.width() > bar.height()
    # Taken by the grip at its start
    assert bar.layout().itemAt(0).widget() is bar.grip
    assert bar.grip.x() < bar.buttons[None].x()


def test_dragged_by_its_grip_it_follows_the_mouse(board):
    bar = board.draw_toolbar
    steps = board.undo_stack.count()
    drag_grip(board, QtCore.QPoint(400, 300))
    assert not bar.vertical
    assert (grip_centre(board) - QtCore.QPoint(400, 300)).manhattanLength() \
        <= 2
    # Rearranging the window, not the board
    assert board.undo_stack.count() == steps


def test_against_the_left_side_it_stands_upright(board):
    bar = board.draw_toolbar
    drag_grip(board, QtCore.QPoint(10, 120))
    assert bar.vertical
    assert bar.height() > bar.width()
    assert bar.x() == bar.MARGIN
    # The grip at its top, still under the mouse
    assert bar.grip.y() < bar.buttons[None].y()
    assert abs(grip_centre(board).y() - 120) <= 8


def test_against_the_right_side_it_stands_upright(board):
    bar = board.draw_toolbar
    drag_grip(board, QtCore.QPoint(board.width() - 10, 250))
    assert bar.vertical
    assert board.width() - bar.geometry().right() - 1 == bar.MARGIN


def test_away_from_the_sides_it_lies_flat_again(board):
    bar = board.draw_toolbar
    drag_grip(board, QtCore.QPoint(10, 250))
    assert bar.vertical
    drag_grip(board, QtCore.QPoint(500, 600))
    assert not bar.vertical
    assert bar.width() > bar.height()


def test_it_never_leaves_the_window(board):
    bar = board.draw_toolbar
    drag_grip(board, QtCore.QPoint(700, board.height() + 300))
    assert board.rect().contains(bar.geometry())


def test_where_it_was_put_is_kept_for_next_time(board):
    bar = board.draw_toolbar
    drag_grip(board, QtCore.QPoint(board.width() - 10, 300))
    where = bar.geometry()
    assert bar.settings.value(bar.PLACE_KEY).endswith(' vertical')
    # As a new window would read it
    bar.set_vertical(False)
    bar.move(0, 0)
    bar.reposition()
    assert bar.vertical
    assert bar.geometry() == where


def test_it_keeps_to_the_corner_it_is_nearest(board, main_window):
    bar = board.draw_toolbar
    drag_grip(board, QtCore.QPoint(board.width() - 300, board.height() - 20))
    right_gap = board.width() - bar.geometry().right()
    bottom_gap = board.height() - bar.geometry().bottom()
    main_window.resize(1000, 650)
    QtWidgets.QApplication.processEvents()
    assert board.width() - bar.geometry().right() == right_gap
    assert board.height() - bar.geometry().bottom() == bottom_gap


def test_a_strip_opens_beside_it_upright(board):
    bar = board.draw_toolbar
    drag_grip(board, QtCore.QPoint(10, 200))
    bar.shapes.click()
    strip = bar.shape_bar.geometry()
    assert strip.left() > bar.geometry().right()
    assert not strip.intersects(bar.geometry())
    # Level with the button that opened it
    button = bar.shapes.geometry().translated(bar.pos())
    assert strip.top() < button.center().y() < strip.bottom()


def test_a_strip_opens_on_the_inside_of_the_right_side(board):
    bar = board.draw_toolbar
    drag_grip(board, QtCore.QPoint(board.width() - 10, 200))
    bar.stamps.click()
    strip = bar.stamp_bar.geometry()
    assert strip.right() < bar.geometry().left()


def test_a_strip_opens_above_it_at_the_bottom(board):
    bar = board.draw_toolbar
    drag_grip(board, QtCore.QPoint(400, board.height() - 10))
    bar.shapes.click()
    strip = bar.shape_bar.geometry()
    assert strip.bottom() < bar.geometry().top()


def test_it_keeps_out_of_the_way_of_a_panel_handle(board):
    bar = board.draw_toolbar
    handle = board.layers_handle
    handle.reposition()
    handle.show()
    board.place_tool_bar()
    drag_grip(board, QtCore.QPoint(board.width() - 10, 5))
    assert not bar.geometry().intersects(handle.geometry())
    assert bar.y() > handle.geometry().bottom()


def pins(board):
    note = BeeTextItem('pinned')
    board.scene.addItem(note)
    board.scene.clearSelection()
    note.setSelected(True)
    board.on_action_pin_note()
    board.scene.clearSelection()
    board.scene.pins_tab = {'corner': [0, 0], 'offset': [30, 30],
                            'minimized': False}
    board.place_pinned_notes()


def bar_in_view(board):
    return QtCore.QRectF(board.draw_toolbar.geometry()).translated(
        -QtCore.QPointF(board.viewport().pos()))


def test_the_pins_tab_stands_beside_it_upright(board):
    pins(board)
    drag_grip(board, QtCore.QPoint(10, 20))
    tab = board.pins_tab_rect()
    bar = bar_in_view(board)
    assert not tab.intersects(bar)
    assert tab.left() > bar.right()
    # Not pushed down: it is beside the bar
    assert tab.top() == pytest.approx(30)


def test_the_pins_tab_comes_back_when_it_is_moved_away(board):
    pins(board)
    assert board.pins_tab_rect().top() > bar_in_view(board).bottom()
    drag_grip(board, QtCore.QPoint(600, board.height() - 20))
    tab = board.pins_tab_rect()
    assert tab.topLeft() == QtCore.QPointF(30, 30)


def test_the_pins_tab_stands_above_it_at_the_bottom(board):
    board.scene.pins_tab = {'corner': [0, 1], 'offset': [30, 10],
                            'minimized': False}
    note = BeeTextItem('pinned')
    board.scene.addItem(note)
    board.scene.clearSelection()
    note.setSelected(True)
    board.on_action_pin_note()
    drag_grip(board, QtCore.QPoint(30, board.height() - 300))
    drag_grip(board, QtCore.QPoint(100, board.height() - 10))
    tab = board.pins_tab_rect()
    bar = bar_in_view(board)
    assert not bar.isEmpty() and not board.draw_toolbar.vertical
    assert tab.bottom() < bar.top()


def test_the_elsewhere_bar_goes_to_the_top_with_the_bar_upright(
        view, saved_board):
    view.resize(1200, 800)
    toolbar = view.draw_toolbar
    toolbar.set_vertical(True)
    toolbar.move(toolbar.MARGIN, 200)
    saved_elsewhere(saved_board)
    view.check_elsewhere()
    view.check_elsewhere()
    bar = view.elsewhere_bar
    assert not bar.isHidden()
    assert bar.y() == bar.GAP
