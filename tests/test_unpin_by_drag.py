"""A pinned note dragged out of its tab onto the board is unpinned, and
stays where it was let go of."""

import pytest
from PyQt6 import QtCore, QtGui
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from beeref.items import BeePixmapItem

from tests import test_pinned_notes
from tests.test_pinned_notes import (
    close, drag, mouse_move, note_at, pin, zoom_to)

# The same board as the other tests of pinned notes: a window on screen,
# with a picture seen at 100%
board = test_pinned_notes.board


def dragged_out(board, note, by):
    """Drag a pinned note by its middle; where its top left was let go."""

    board.scene.clearSelection()
    start = note.screen_rect(board).center().toPoint()
    top_left = note.screen_rect(board).topLeft()
    drag(board.viewport(), start, start + by)
    return top_left + QtCore.QPointF(by)


def test_dragged_out_onto_the_board_it_stays_where_let_go(board):
    note = note_at(board, QtCore.QPoint(100, 120))
    pin(board, note)
    let_go = dragged_out(board, note, QtCore.QPoint(-450, 380))

    assert note.is_pinned is False
    assert close(note.screen_rect(board).topLeft(), let_go, tolerance=1.5)
    # On the board again: it grows with the zoom
    width = note.screen_rect(board).width()
    zoom_to(board, 2)
    assert note.screen_rect(board).width() == pytest.approx(2 * width)


def test_it_lands_at_the_size_it_is_seen_in_hand(board):
    """Not the size it had on the board before it was pinned, which at
    some zooms is a speck: what was let go of is what lands."""

    note = note_at(board, QtCore.QPoint(100, 120))
    note.setScale(3)
    pin(board, note)
    zoom_to(board, 0.05)
    seen = note.screen_rect(board).size()
    let_go = dragged_out(board, note, QtCore.QPoint(-450, 380))

    assert note.is_pinned is False
    after = note.screen_rect(board)
    assert after.width() == pytest.approx(seen.width(), abs=1)
    assert after.height() == pytest.approx(seen.height(), abs=1)
    assert close(after.topLeft(), let_go, tolerance=1.5)
    assert note.scale() != pytest.approx(3)


def test_the_tab_closes_up_behind_it(board):
    first = note_at(board, QtCore.QPoint(100, 120), text='first')
    second = note_at(board, QtCore.QPoint(100, 300), text='second')
    pin(board, first)
    pin(board, second)
    first_place = first.screen_rect(board).topLeft()
    dragged_out(board, first, QtCore.QPoint(-450, 380))

    assert first.is_pinned is False
    assert second.is_pinned is True
    assert board.scene.pinned_notes() == [second]
    # The one left takes the place at the top of the tab
    assert close(second.screen_rect(board).topLeft(), first_place)


def test_it_is_one_step_to_undo_and_redo(board):
    note = note_at(board, QtCore.QPoint(100, 120))
    pin(board, note)
    place = note.screen_rect(board).topLeft()
    steps = board.undo_stack.count()
    let_go = dragged_out(board, note, QtCore.QPoint(-450, 380))
    assert board.undo_stack.count() == steps + 1
    assert board.undo_stack.undoText() == 'Unpin'

    board.undo_stack.undo()
    assert note.is_pinned is True
    assert close(note.screen_rect(board).topLeft(), place)

    board.undo_stack.redo()
    assert note.is_pinned is False
    assert close(note.screen_rect(board).topLeft(), let_go, tolerance=1.5)


def test_it_stays_chosen_on_the_board(board):
    note = note_at(board, QtCore.QPoint(100, 120))
    pin(board, note)
    dragged_out(board, note, QtCore.QPoint(-450, 380))
    assert note.is_pinned is False
    assert note.isSelected()
    assert note.isVisible()


def test_a_folded_label_dragged_out_is_unpinned_there_open(board):
    note = note_at(board, QtCore.QPoint(100, 120), text='folded\nnote')
    pin(board, note)
    board.set_pinned_note_minimized(note, True)
    label = board.pinned_note_widgets[note][1]
    start = label.rect().center()
    by = QtCore.QPoint(-450, 380)
    let_go = QtCore.QPointF(label.geometry().topLeft() + by)

    QTest.mousePress(label, Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, start)
    target = label.mapToGlobal(start) + by
    for step in range(1, 9):
        point = label.mapToGlobal(start) + (
            target - label.mapToGlobal(start)) * step / 8
        mouse_move(label, label.mapFromGlobal(point))
    QTest.mouseRelease(label, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier,
                       label.mapFromGlobal(target))

    assert note.is_pinned is False
    assert note.isVisible()
    assert close(note.screen_rect(board).topLeft(), let_go, tolerance=1.5)
    assert note not in board.pinned_note_widgets


def test_out_over_the_board_the_tab_shows_no_place(board):
    note = note_at(board, QtCore.QPoint(100, 120))
    pin(board, note)
    board.scene.clearSelection()
    start = note.screen_rect(board).center().toPoint()
    QTest.mousePress(board.viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, start)
    end = start + QtCore.QPoint(-450, 380)
    for step in range(1, 9):
        mouse_move(board.viewport(), start + (end - start) * step / 8)
    assert board.pins_tab.drop_kind is None
    assert board.pin_drop_plan == (note, ('board',))
    QTest.mouseRelease(board.viewport(), Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier, end)
    assert note.is_pinned is False


def test_unpinned_by_its_button_it_stays_where_it_is_seen(board):
    """As before: the button, or Ctrl+P, leave it where it stands, at
    the size it had on the board."""

    note = note_at(board, QtCore.QPoint(100, 120))
    note.setScale(3)
    pin(board, note)
    zoom_to(board, 0.05)
    place = note.screen_rect(board).topLeft()
    board.unpin_notes([note])
    assert note.is_pinned is False
    assert note.scale() == pytest.approx(3)
    assert close(note.screen_rect(board).topLeft(), place)


def test_a_picture_pinned_and_dragged_out_stays_there_too(board):
    """Pictures are pinned the same way, and come out the same way."""

    image = QtGui.QImage(120, 80, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(200, 80, 80))
    picture = BeePixmapItem(image)
    board.scene.addItem(picture)
    picture.setPos(board.mapToScene(QtCore.QPoint(100, 400)))
    board.scene.clearSelection()
    picture.setSelected(True)
    board.on_action_pin_note()
    if not getattr(picture, 'is_pinned', False):
        pytest.skip('pictures are not pinned in this version')
    let_go = dragged_out(board, picture, QtCore.QPoint(-450, 300))
    assert picture.is_pinned is False
    assert close(picture.screen_rect(board).topLeft(), let_go, tolerance=1.5)


def test_a_big_note_comes_out_by_its_middle(board):
    """Its middle out of the tab is enough: a note as wide as the tab
    would otherwise have to be taken a long way to be clear of it."""

    words = '\n'.join(['A long line of words, as a list of tasks has'] * 8)
    note = note_at(board, QtCore.QPoint(100, 120), text=words)
    pin(board, note)
    tab = board.pins_tab_rect()
    rect = note.screen_rect(board)
    # Its middle a little way left of the tab; its right still over it
    by = QtCore.QPoint(round(tab.left() - 60 - rect.center().x()), 40)
    let_go = dragged_out(board, note, by)
    assert QtCore.QRectF(let_go, rect.size()).intersects(tab)

    assert note.is_pinned is False
    assert close(note.screen_rect(board).topLeft(), let_go, tolerance=1.5)


def test_with_its_middle_still_at_the_tab_it_stays_pinned(board):
    words = '\n'.join(['A long line of words, as a list of tasks has'] * 8)
    note = note_at(board, QtCore.QPoint(100, 120), text=words)
    pin(board, note)
    tab = board.pins_tab_rect()
    rect = note.screen_rect(board)
    # Most of it out to the left, but its middle still at the tab
    by = QtCore.QPoint(round(tab.left() + 10 - rect.center().x()), 0)
    dragged_out(board, note, by)

    assert note.is_pinned is True
