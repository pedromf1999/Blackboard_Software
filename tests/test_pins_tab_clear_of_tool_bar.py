"""The tab of pinned notes never goes under the bar of tools.

The bar is a widget over the window, and the tab is drawn on the board
under it: dragged up behind the bar, the tab's header -- what it is
dragged by and folded with -- could no longer be reached.
"""

import pytest
from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from beeref.items import BeePixmapItem, BeeTextItem


@pytest.fixture
def board(main_window, view, qtbot):
    main_window.resize(1000, 700)
    main_window.show()
    qtbot.waitExposed(main_window)
    view.shortcuts_hint.hide()
    # Something on the board, so that the welcome screen is gone
    image = QtGui.QImage(400, 300, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(90, 90, 120))
    view.scene.addItem(BeePixmapItem(image))
    view.setTransform(QtGui.QTransform())
    QtWidgets.QApplication.processEvents()
    return view


def bar_rect(view):
    """Where the bar of tools is, in the window's pixels."""

    return QtCore.QRectF(view.draw_toolbar.geometry()).translated(
        -QtCore.QPointF(view.viewport().pos()))


def pinned(view, *texts):
    notes = []
    for n, text in enumerate(texts):
        note = BeeTextItem(text)
        view.scene.addItem(note)
        note.setPos(view.mapToScene(QtCore.QPoint(300, 200 + 40 * n)))
        view.scene.clearSelection()
        note.setSelected(True)
        view.on_action_pin_note()
        notes.append(note)
    view.scene.clearSelection()
    # What the board says has changed arrives a moment later
    QtWidgets.QApplication.processEvents()
    return notes


def mouse_move(widget, point):
    event = QtGui.QMouseEvent(
        QtCore.QEvent.Type.MouseMove, QtCore.QPointF(point),
        QtCore.QPointF(widget.mapToGlobal(point)),
        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier)
    QtGui.QGuiApplication.sendEvent(widget, event)


def drag(widget, start, end, steps=8):
    QTest.mousePress(widget, Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, start)
    for step in range(1, steps + 1):
        mouse_move(widget, start + (end - start) * step / steps)
    QTest.mouseRelease(widget, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier, end)


def header_centre(board):
    rect = board.pins_tab_rect()
    return QtCore.QPoint(round(rect.left() + 40),
                         round(rect.top() + board.pins_tab.HEADER / 2))


def reachable(board, point):
    """Whether a click there reaches the board, not a widget over it."""

    widget = board.childAt(board.viewport().mapTo(board, point))
    return widget is board.viewport()


def test_dragged_up_into_the_tool_bar_it_stops_under_it(board):
    pinned(board, 'one')
    bar = bar_rect(board)
    start = header_centre(board)
    # Up into the middle of the bar, from the right of the window
    target = QtCore.QPoint(round(bar.center().x()), round(bar.center().y()))
    drag(board.viewport(), start, target)

    tab = board.pins_tab_rect()
    assert tab.top() >= bar.bottom()
    assert not tab.intersects(bar)
    assert reachable(board, header_centre(board))


def test_a_tab_kept_under_the_tool_bar_comes_out_from_under_it(board):
    """As a board saved like that opens: the place it was dragged to is
    in the file."""

    board.scene.pins_tab = {'corner': [0, 0], 'offset': [30, 10],
                            'minimized': False}
    pinned(board, 'one')
    bar = bar_rect(board)
    tab = board.pins_tab_rect()
    assert tab.top() == pytest.approx(bar.bottom() + 8)
    assert tab.left() == pytest.approx(30)
    assert reachable(board, header_centre(board))
    # Its own place is kept, for when the bar is not in the way
    assert board.scene.pins_tab['offset'] == [30, 10]


def test_folded_under_the_tool_bar_its_button_can_be_reached(board):
    board.scene.pins_tab = {'corner': [0, 0], 'offset': [30, 10],
                            'minimized': False}
    pinned(board, 'one')
    tab = board.pins_tab
    button = tab.button_rect()
    rect = board.pins_tab_rect()
    point = QtCore.QPoint(round(rect.left() + button.center().x()),
                          round(rect.top() + button.center().y()))
    assert reachable(board, point)
    QTest.mouseClick(board.viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, point)
    assert tab.folded
    assert reachable(board, header_centre(board))


def test_beside_the_tool_bar_it_keeps_its_place(board):
    pinned(board, 'one')
    bar = bar_rect(board)
    tab = board.pins_tab_rect()
    # In its corner at the top right, well clear of the bar
    assert tab.left() > bar.right()
    assert tab.top() == pytest.approx(board.scene.pins_tab['offset'][1])


def test_a_tall_tab_under_the_tool_bar_still_fits_the_window(board):
    board.scene.pins_tab = {'corner': [0, 0], 'offset': [30, 10],
                            'minimized': False}
    pinned(board, *['\n'.join(['line'] * 8)] * 6)
    bar = bar_rect(board)
    tab = board.pins_tab_rect()
    assert tab.top() >= bar.bottom()
    assert tab.bottom() <= board.viewport().height()
    # Too tall to show whole, so it scrolls
    assert board.pins_tab.scrolled is not None


def test_a_tab_standing_at_the_bottom_stays_clear_too(board):
    """Grown up out of the bottom left corner, past the bar."""

    board.scene.pins_tab = {'corner': [0, 1], 'offset': [30, 16],
                            'minimized': False}
    pinned(board, *['\n'.join(['line'] * 8)] * 6)
    bar = bar_rect(board)
    tab = board.pins_tab_rect()
    assert tab.top() >= bar.bottom()
    assert tab.bottom() <= board.viewport().height()
