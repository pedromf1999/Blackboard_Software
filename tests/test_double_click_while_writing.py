"""A double-click on words being written picks out a word.

Double-clicking a caption, or the title of a group or a note, opens it
for writing. A second double-click on those words was taken for one on
something on the board, which the line being written in is not: asked
whether it could be opened, it had no answer, and the error closed the
application.
"""

from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
import pytest

from beeref.items import BeePixmapItem, BeeTextItem


@pytest.fixture
def board(main_window, view, qtbot):
    main_window.resize(1000, 700)
    main_window.show()
    qtbot.waitExposed(main_window)
    view.shortcuts_hint.hide()
    return view


def picture(view, caption):
    image = QtGui.QImage(400, 300, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(90, 90, 120))
    item = BeePixmapItem(image)
    item.caption = caption
    view.scene.addItem(item)
    return item


def double_click(view, qtbot, scene_point):
    QTest.mouseDClick(view.viewport(), Qt.MouseButton.LeftButton,
                      Qt.KeyboardModifier.NoModifier,
                      view.mapFromScene(scene_point))
    # Two double-clicks, not one quadruple click
    qtbot.wait(QtWidgets.QApplication.doubleClickInterval() + 50)


def in_sight(view, *items):
    rect = items[0].sceneBoundingRect()
    for item in items[1:]:
        rect = rect.united(item.sceneBoundingRect())
    view.fitInView(rect.adjusted(-200, -200, 200, 200),
                   Qt.AspectRatioMode.KeepAspectRatio)


def picked_out(editor, words):
    """The one word of these the editor has selected."""

    selected = editor.textCursor().selectedText()
    assert selected in words.split()
    return selected


def test_double_clicking_a_caption_being_written(board, qtbot):
    item = picture(board, 'A caption under the picture')
    in_sight(board, item)
    words = item.mapToScene(item.caption_rect().center())
    double_click(board, qtbot, words)
    assert item.caption_editing

    double_click(board, qtbot, words)
    assert item.caption_editing
    picked_out(item.caption_editor, item.caption)


def test_double_clicking_a_group_title_being_written(board, qtbot):
    first = picture(board, '')
    second = picture(board, '')
    second.setPos(600, 0)
    first.setSelected(True)
    second.setSelected(True)
    board.on_action_group_items()
    group = board.scene.selected_groups()[0]
    group.title = 'Group title'
    board.scene.deselect_all_items()
    in_sight(board, group)
    words = group.mapToScene(group.header_rect().center())
    double_click(board, qtbot, words)
    assert group.title_editor is not None

    double_click(board, qtbot, words)
    assert group.title_editor is not None
    picked_out(group.title_editor, group.title)


def test_double_clicking_a_note_title_being_written(board, qtbot):
    note = BeeTextItem('Some words in a note')
    note.title = 'Note title'
    board.scene.addItem(note)
    in_sight(board, note)
    words = note.mapToScene(note.header_rect().center())
    double_click(board, qtbot, words)
    assert note.title_editor is not None

    double_click(board, qtbot, words)
    assert note.title_editor is not None
    picked_out(note.title_editor, note.title)


def test_the_board_is_still_double_clicked_as_before(board, qtbot):
    """Opening a caption by double-clicking it is unchanged."""

    item = picture(board, 'Words')
    in_sight(board, item)
    double_click(board, qtbot,
                 item.mapToScene(item.caption_rect().center()))
    assert item.caption_editing
    item.exit_caption_edit_mode()
    double_click(board, qtbot, item.mapToScene(QtCore.QPointF(200, 150)))
    assert not item.caption_editing
