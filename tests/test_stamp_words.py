"""Words for text stamps the board keeps, to pick again from a menu under
the text stamp's button."""

import json
import os
import sqlite3
from unittest.mock import patch

import pytest
from PyQt6 import QtCore, QtGui, QtWidgets

from beeref import constants
from beeref.fileio.sql import SQLiteIO
from beeref.items import BeeStampItem, BeeTextItem
from beeref.scene import BeeGraphicsScene
from beeref.sheets import SheetBook
from beeref.widgets.stamp_words import StampWordsDialog
from tests.elsewhere import save
from tests.test_sheets import reopen

TEXT_TOOL = constants.STAMP_TOOL_PREFIX + BeeStampItem.TEXT


@pytest.fixture
def board(main_window, view, qtbot):
    main_window.resize(1000, 700)
    main_window.show()
    qtbot.waitExposed(main_window)
    view.shortcuts_hint.hide()
    view.draw_toolbar.stamps.click()
    return view


def text_button(board):
    return board.draw_toolbar.buttons[TEXT_TOOL]


def asked(words, keep=True):
    return patch.object(StampWordsDialog, 'exec',
                        new=fake_dialog(words, keep))


def fake_dialog(words, keep):
    """The dialog, answered with these words: OK, or Cancel if none."""

    def exec_(dialog):
        dialog.line.setText(words)
        dialog.keep.setChecked(keep)
        fake_dialog.offered.append(dialog)
        return (QtWidgets.QDialog.DialogCode.Accepted if words
                else QtWidgets.QDialog.DialogCode.Rejected)
    fake_dialog.offered = []
    return exec_


def picked(chosen):
    """The menu, answered by picking the entry with this text, in it or
    in its submenu; None picks nothing, as clicking away does."""

    def exec_(menu, *args):
        picked.menus.append((menu, args))
        if chosen is None:
            return None
        return find(menu, chosen)
    picked.menus = []
    return patch.object(QtWidgets.QMenu, 'exec', new=exec_)


def find(menu, text, kind=None):
    for action in menu.actions():
        if action.menu() is not None:
            found = find(action.menu(), text, kind)
            if found is not None:
                return found
        elif action.text() == text and (
                kind is None or action.data()[0] == kind):
            return action
    return None


def entries(menu):
    return [(action.text(), action.isChecked())
            for action in menu.actions()]


def test_with_none_kept_it_asks_and_keeps_the_new_words(board):
    with asked('Later'):
        text_button(board).click()

    assert board.draw_tool == TEXT_TOOL
    assert board.stamp_text == 'Later'
    assert board.sheets.stamp_words == ['Later']
    # Something to save
    assert not board.sheets.is_clean()
    assert board.parent.windowTitle().split(' - ')[0].endswith('*')


def test_words_not_to_be_kept_are_used_but_not_kept(board):
    with asked('Once', keep=False):
        text_button(board).click()

    assert board.draw_tool == TEXT_TOOL
    assert board.stamp_text == 'Once'
    assert board.sheets.stamp_words == []
    assert board.sheets.is_clean()


def test_the_dialog_keeps_them_unless_told_otherwise(board):
    dialog = StampWordsDialog(board)
    assert dialog.keep.isChecked()
    # No more letters than a stamp takes, and no spaces around them
    dialog.line.setText('  a long line of words  ')
    assert dialog.words() == 'a long l'


def test_with_some_kept_a_menu_offers_them(board):
    board.sheets.stamp_words = ['OK', 'Later', 'Ana']
    board.stamp_text = 'Later'
    with picked(None):
        text_button(board).click()

    menu, args = picked.menus[0]
    assert entries(menu)[:3] == [
        ('OK', False), ('Later', True), ('Ana', False)]
    texts = [action.text() for action in menu.actions()]
    assert texts[4:] == ['New Word Stamp...', 'Remove Saved Stamp']
    remove = menu.actions()[-1].menu()
    assert [a.text() for a in remove.actions()] == ['OK', 'Later', 'Ana']
    # Under the button
    button = text_button(board)
    assert args[0] == button.mapToGlobal(QtCore.QPoint(0, button.height()))


def test_picking_kept_words_stamps_with_them_without_asking(board):
    board.sheets.stamp_words = ['OK', 'Later']
    with picked('OK'), patch.object(board, 'ask_stamp_text') as ask:
        text_button(board).click()

    ask.assert_not_called()
    assert board.draw_tool == TEXT_TOOL
    assert board.stamp_text == 'OK'
    assert board.sheets.is_clean()


def test_and_they_are_what_is_stamped(board):
    board.sheets.stamp_words = ['OK']
    item = BeeTextItem('note')
    board.scene.addItem(item)
    with picked('OK'):
        text_button(board).click()
    board.stamp_at(board.mapFromScene(item.sceneBoundingRect().center()))

    stamps = [child for child in item.childItems()
              if isinstance(child, BeeStampItem)]
    assert [(s.kind, s.text) for s in stamps] == [(BeeStampItem.TEXT, 'OK')]


def test_new_words_from_the_menu_go_at_the_end_of_the_list(board):
    board.sheets.stamp_words = ['OK']
    board.stamp_text = 'OK'
    with picked('New Word Stamp...'), asked('Later'):
        text_button(board).click()

    # Nothing offered: the words in hand are kept already
    assert fake_dialog.offered[0].line.text() == 'Later'
    assert board.stamp_text == 'Later'
    assert board.draw_tool == TEXT_TOOL
    assert board.sheets.stamp_words == ['OK', 'Later']


def test_the_last_words_are_offered_when_not_kept(board):
    board.sheets.stamp_words = ['OK']
    board.stamp_text = 'Once'
    offered = []

    def exec_(dialog):
        offered.append(dialog.line.text())
        return QtWidgets.QDialog.DialogCode.Rejected
    with picked('New Word Stamp...'), patch.object(
            StampWordsDialog, 'exec', new=exec_):
        text_button(board).click()
    assert offered == ['Once']


def test_kept_words_given_again_are_kept_once(board):
    board.sheets.stamp_words = ['OK']
    with picked('New Word Stamp...'), asked('OK'):
        text_button(board).click()
    assert board.sheets.stamp_words == ['OK']
    assert board.stamp_text == 'OK'


def test_kept_words_can_be_taken_off_the_list(board):
    board.sheets.stamp_words = ['OK', 'Later']
    with picked(None):
        text_button(board).click()
    menu = picked.menus[0][0]
    remove = find(menu, 'Later', 'remove')
    with patch.object(QtWidgets.QMenu, 'exec',
                      new=lambda menu, *args: remove):
        text_button(board).click()

    assert board.sheets.stamp_words == ['OK']
    assert not board.sheets.is_clean()
    # Not a stamp to put down
    assert board.draw_tool is None
    assert not text_button(board).isChecked()


def test_clicking_away_from_the_menu_changes_nothing(board):
    board.sheets.stamp_words = ['OK']
    with picked(None):
        text_button(board).click()
    assert board.draw_tool is None
    assert not text_button(board).isChecked()
    assert board.sheets.stamp_words == ['OK']


def test_the_board_saves_and_opens_with_them(board, qtbot, tmpdir):
    with asked('Later'):
        text_button(board).click()
    board.keep_stamp_words('OK')
    path = os.path.join(tmpdir, 'board.blk')
    save(board, qtbot, path)
    assert board.sheets.is_clean()

    board.sheets.stamp_words = []
    reopen(board, qtbot, path)
    assert board.sheets.stamp_words == ['Later', 'OK']
    assert board.sheets.is_clean()


def test_taking_the_last_off_is_saved_too(board, qtbot, tmpdir):
    board.sheets.stamp_words = ['OK']
    path = os.path.join(tmpdir, 'board.blk')
    save(board, qtbot, path)
    board.forget_stamp_words('OK')
    save(board, qtbot, path, create_new=False)
    connection = sqlite3.connect(path)
    try:
        rows = connection.execute(
            "SELECT * FROM blackboard_meta WHERE key='stamp_words'"
        ).fetchall()
    finally:
        connection.close()
    assert rows == []

    reopen(board, qtbot, path)
    assert board.sheets.stamp_words == []


def test_a_new_board_starts_with_none(board):
    board.sheets.stamp_words = ['OK']
    board.clear_scene()
    assert board.sheets.stamp_words == []


def write_board(path, words):
    book = SheetBook()
    book.stamp_words = words
    SQLiteIO(path, book.first.scene, create_new=True, book=book).write()


def read_words(path):
    book = SheetBook()
    SQLiteIO(path, book.first.scene, readonly=True, book=book).read()
    return book.stamp_words


def test_a_board_without_any_opens_with_none(tmpdir):
    path = os.path.join(tmpdir, 'plain.blk')
    scene = BeeGraphicsScene(QtGui.QUndoStack())
    SQLiteIO(path, scene, create_new=True).write()
    assert read_words(path) == []


def test_anything_but_words_in_the_list_is_left_out(tmpdir):
    path = os.path.join(tmpdir, 'odd.blk')
    write_board(path, ['OK'])
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "UPDATE blackboard_meta SET value=? WHERE key='stamp_words'",
            (json.dumps(['OK', 3, None, '', '  ', 'OK', 'Later',
                         {'a': 1}]),))
        connection.commit()
    finally:
        connection.close()
    assert read_words(path) == ['OK', 'Later']


def test_an_unreadable_list_still_opens_the_board(tmpdir):
    path = os.path.join(tmpdir, 'broken.blk')
    write_board(path, ['OK'])
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "UPDATE blackboard_meta SET value='[not json' "
            "WHERE key='stamp_words'")
        connection.commit()
    finally:
        connection.close()
    assert read_words(path) == []


def test_one_list_for_every_page(board):
    board.sheets.stamp_words = ['OK']
    board.on_action_new_sheet()
    assert board.scene is not board.sheets.first.scene
    with picked('OK'):
        text_button(board).click()
    assert board.stamp_text == 'OK'
