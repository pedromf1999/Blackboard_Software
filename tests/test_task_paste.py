"""A line of a task list copied and pasted back into one comes in on the
line it is pasted on, as a task, with no empty box beside it."""

from unittest.mock import patch

from PyQt6 import QtCore, QtGui, QtWidgets
from PyQt6.QtCore import Qt

from tests.test_task_lists import lines, press, task_note


class Clipboard:
    """The clipboard, made up: the computer's own is left alone."""

    def __init__(self):
        self.mimedata = QtCore.QMimeData()

    def setMimeData(self, mimedata, mode=None):
        self.mimedata = mimedata

    def mimeData(self, mode=None):
        return self.mimedata

    def text(self, mode=None):
        return self.mimedata.text()


def key(sequence):
    shortcut = QtGui.QKeySequence(sequence)[0]
    return QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress, shortcut.key(),
                           shortcut.keyboardModifiers())


def select(item, start, end):
    cursor = item.textCursor()
    cursor.setPosition(start)
    cursor.setPosition(end, QtGui.QTextCursor.MoveMode.KeepAnchor)
    item.setTextCursor(cursor)


def to_end(item):
    cursor = item.textCursor()
    cursor.movePosition(QtGui.QTextCursor.MoveOperation.End)
    item.setTextCursor(cursor)


def copy_and_paste(item, start, end, new_task=True, sequence='Ctrl+C'):
    """Pick out from start to end, copy, and paste under the list: on a
    new task, or at the end of the last one."""

    clipboard = Clipboard()
    with patch.object(QtWidgets.QApplication, 'clipboard',
                      return_value=clipboard):
        select(item, start, end)
        assert item.copy_key_press(key(sequence))
        to_end(item)
        if new_task:
            press(item, Qt.Key.Key_Return, '\r')
        item.keyPressEvent(key('Ctrl+V'))
    return clipboard.mimedata


def tasks(item):
    block = item.document().begin()
    found = []
    while block.isValid():
        found.append(item.is_task(block))
        block = block.next()
    return found


def test_the_words_of_a_line_go_on_the_new_task_with_no_empty_one(view):
    item = task_note(view)
    # "two", the second line: Qt started it with an empty line
    copy_and_paste(item, 4, 7)

    assert lines(item) == [('one', False, True), ('two', False, True),
                           ('three', False, True), ('two', False, True)]
    assert tasks(item) == [True] * 4
    item.exit_edit_mode()


def test_the_words_of_a_line_join_the_line_they_are_pasted_at(view):
    item = task_note(view)
    copy_and_paste(item, 4, 7, new_task=False)

    assert [text for text, _, _ in lines(item)] == ['one', 'two', 'threetwo']
    item.exit_edit_mode()


def test_whole_lines_come_back_as_tasks_without_boxes_in_words(view):
    item = task_note(view)
    copy_and_paste(item, 0, 7)

    assert [text for text, _, _ in lines(item)] == [
        'one', 'two', 'three', 'one', 'two']
    assert tasks(item) == [True] * 5
    item.exit_edit_mode()


def test_a_line_picked_out_from_the_end_of_the_one_above(view):
    item = task_note(view)
    copy_and_paste(item, 3, 7)

    assert [text for text, _, _ in lines(item)] == [
        'one', 'two', 'three', 'two']
    assert tasks(item) == [True] * 4
    item.exit_edit_mode()


def test_words_of_a_line_go_to_other_programs_as_words_alone(view):
    item = task_note(view)
    select(item, 4, 7)

    mimedata = item.selection_for_other_programs()

    assert mimedata.text() == 'two'
    copied = QtGui.QTextDocument()
    copied.setHtml(mimedata.html())
    assert copied.toPlainText() == 'two'
    assert copied.firstBlock().textList() is None
    item.exit_edit_mode()


def test_tasks_still_go_to_other_programs_with_their_boxes(view):
    item = task_note(view)
    select(item, 0, 7)

    mimedata = item.selection_for_other_programs()

    assert mimedata.text() == '☐ one\n☐ two'
    assert '☐' in mimedata.html()
    item.exit_edit_mode()


def test_words_cut_within_a_line_are_taken_out(view):
    item = task_note(view)
    clipboard = Clipboard()
    with patch.object(QtWidgets.QApplication, 'clipboard',
                      return_value=clipboard):
        select(item, 4, 7)
        assert item.copy_key_press(key('Ctrl+X'))

    assert [text for text, _, _ in lines(item)] == ['one', '', 'three']
    assert clipboard.mimedata.text() == 'two'
    item.exit_edit_mode()


def test_bold_words_copied_within_a_line_stay_bold(view):
    item = task_note(view)
    select(item, 4, 7)
    bold = QtGui.QTextCharFormat()
    bold.setFontWeight(QtGui.QFont.Weight.Bold)
    item.textCursor().mergeCharFormat(bold)
    copy_and_paste(item, 4, 7)

    last = item.document().lastBlock()
    cursor = QtGui.QTextCursor(last)
    cursor.movePosition(QtGui.QTextCursor.MoveOperation.EndOfBlock)
    assert last.text() == 'two'
    assert cursor.charFormat().fontWeight() == QtGui.QFont.Weight.Bold
    item.exit_edit_mode()
