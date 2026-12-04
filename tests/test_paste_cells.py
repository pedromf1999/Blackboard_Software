"""Cells copied from a table and pasted into one go one to a cell, from
the cell the cursor is in, rather than all into that cell."""

from unittest.mock import patch

from PyQt6 import QtCore, QtGui, QtWidgets

from beeref.items import BeeTextItem


class Clipboard:
    """The clipboard, made up: the computer's own is left alone."""

    def __init__(self, mimedata=None):
        self.mimedata = mimedata or QtCore.QMimeData()

    def setMimeData(self, mimedata, mode=None):
        self.mimedata = mimedata

    def mimeData(self, mode=None):
        return self.mimedata

    def text(self, mode=None):
        return self.mimedata.text()


def holding(clipboard):
    return patch.object(QtWidgets.QApplication, 'clipboard',
                        return_value=clipboard)


def key(sequence):
    shortcut = QtGui.QKeySequence(sequence)[0]
    return QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress, shortcut.key(),
                           shortcut.keyboardModifiers())


NAMES = ['Servo', 'Drive', 'Cable', 'Bearing', 'Gearbox']


def table_note(view, rows=5, columns=3, size=None):
    """A note holding a table, the first column filled in."""

    note = BeeTextItem('')
    view.scene.addItem(note)
    note.enter_edit_mode()
    table = note.insert_table(rows, columns)
    for row in range(min(rows, len(NAMES))):
        table.cellAt(row, 0).firstCursorPosition().insertText(NAMES[row])
    if size:
        cursor = note.textCursor()
        cursor.select(QtGui.QTextCursor.SelectionType.Document)
        charformat = QtGui.QTextCharFormat()
        charformat.setFontPointSize(size)
        cursor.mergeCharFormat(charformat)
    return note, table


def words_in(table, row, column):
    cell = table.cellAt(row, column)
    cursor = cell.firstCursorPosition()
    cursor.setPosition(cell.lastCursorPosition().position(),
                       QtGui.QTextCursor.MoveMode.KeepAnchor)
    return cursor.selectedText()


def column_of(table, column):
    return [words_in(table, row, column) for row in range(table.rows())]


def pick(note, table, first, last):
    """Choose the cells from one to another, as dragging across does."""

    cursor = table.cellAt(*first).firstCursorPosition()
    cursor.setPosition(table.cellAt(*last).lastCursorPosition().position(),
                       QtGui.QTextCursor.MoveMode.KeepAnchor)
    note.setTextCursor(cursor)


def into(note, table, row, column):
    note.setTextCursor(table.cellAt(row, column).firstCursorPosition())


def nested_tables(note):
    return [frame for table in note.tables()
            for frame in table.childFrames()
            if isinstance(frame, QtGui.QTextTable)]


def test_a_column_cut_and_pasted_goes_a_cell_at_a_time(view):
    note, table = table_note(view)
    clipboard = Clipboard()
    pick(note, table, (0, 0), (4, 0))
    with holding(clipboard):
        note.keyPressEvent(key('Ctrl+X'))
        into(note, table, 0, 1)
        note.keyPressEvent(key('Ctrl+V'))

    assert column_of(table, 1) == NAMES
    assert column_of(table, 0) == [''] * 5
    assert not nested_tables(note)
    note.exit_edit_mode()


def test_a_column_copied_lands_from_the_cell_the_cursor_is_in(view):
    note, table = table_note(view)
    clipboard = Clipboard()
    pick(note, table, (1, 0), (3, 0))
    with holding(clipboard):
        note.keyPressEvent(key('Ctrl+C'))
        into(note, table, 2, 2)
        note.keyPressEvent(key('Ctrl+V'))

    assert column_of(table, 2) == ['', '', 'Drive', 'Cable', 'Bearing']
    assert column_of(table, 0) == NAMES
    note.exit_edit_mode()


def test_the_table_grows_to_take_what_does_not_fit(view):
    note, table = table_note(view, rows=5, columns=2)
    clipboard = Clipboard()
    pick(note, table, (0, 0), (4, 0))
    with holding(clipboard):
        note.keyPressEvent(key('Ctrl+C'))
        into(note, table, 3, 1)
        note.keyPressEvent(key('Ctrl+V'))

    assert table.rows() == 8
    assert column_of(table, 1)[3:] == NAMES
    note.exit_edit_mode()


def test_a_row_goes_across_adding_columns(view):
    note, table = table_note(view, rows=2, columns=2)
    table.cellAt(1, 1).firstCursorPosition().insertText('right')
    clipboard = Clipboard()
    pick(note, table, (1, 0), (1, 1))
    with holding(clipboard):
        note.keyPressEvent(key('Ctrl+C'))
        into(note, table, 0, 1)
        note.keyPressEvent(key('Ctrl+V'))

    assert table.columns() == 3
    assert [words_in(table, 0, column) for column in range(3)] == [
        'Servo', 'Drive', 'right']
    assert len(table.format().columnWidthConstraints()) == 3
    note.exit_edit_mode()


def test_cells_copied_from_a_spreadsheet_go_a_cell_at_a_time(view):
    note, table = table_note(view)
    mimedata = QtCore.QMimeData()
    mimedata.setHtml('<table><tr><td>1FK2204</td></tr><tr><td>6SL5310</td>'
                     '</tr><tr><td>6FX5002</td></tr></table>')
    mimedata.setText('1FK2204\n6SL5310\n6FX5002')
    into(note, table, 0, 2)
    with holding(Clipboard(mimedata)):
        note.keyPressEvent(key('Ctrl+V'))

    assert column_of(table, 2)[:3] == ['1FK2204', '6SL5310', '6FX5002']
    note.exit_edit_mode()


def test_cells_as_tab_separated_words_go_a_cell_at_a_time(view):
    note, table = table_note(view)
    mimedata = QtCore.QMimeData()
    mimedata.setText('a\tb\nc\td\n')
    into(note, table, 0, 1)
    with holding(Clipboard(mimedata)):
        note.keyPressEvent(key('Ctrl+V'))

    assert [words_in(table, 0, 1), words_in(table, 0, 2),
            words_in(table, 1, 1), words_in(table, 1, 2)] == [
                'a', 'b', 'c', 'd']
    note.exit_edit_mode()


def test_words_pasted_into_a_cell_stay_in_it(view):
    note, table = table_note(view)
    mimedata = QtCore.QMimeData()
    mimedata.setHtml('<p>first line</p><p>second line</p>')
    mimedata.setText('first line\nsecond line')
    into(note, table, 0, 1)
    with holding(Clipboard(mimedata)):
        note.keyPressEvent(key('Ctrl+V'))

    assert words_in(table, 0, 1) == 'first line second line'
    assert column_of(table, 1)[1:] == [''] * 4
    note.exit_edit_mode()


def test_a_paste_of_cells_is_one_step_to_undo(view):
    note, table = table_note(view)
    clipboard = Clipboard()
    pick(note, table, (0, 0), (4, 0))
    with holding(clipboard):
        note.keyPressEvent(key('Ctrl+C'))
        into(note, table, 2, 1)
        note.keyPressEvent(key('Ctrl+V'))
    assert table.rows() == 7

    note.document().undo()

    assert table.rows() == 5
    assert column_of(table, 1) == [''] * 5
    note.exit_edit_mode()


def test_cells_from_another_note_take_this_ones_size(view):
    source, source_table = table_note(view, size=9)
    clipboard = Clipboard()
    pick(source, source_table, (0, 0), (4, 0))
    with holding(clipboard):
        source.keyPressEvent(key('Ctrl+C'))
    source.exit_edit_mode()
    note, table = table_note(view, size=14)
    into(note, table, 0, 1)
    with holding(clipboard):
        note.keyPressEvent(key('Ctrl+V'))

    cursor = table.cellAt(2, 1).lastCursorPosition()
    assert cursor.charFormat().fontPointSize() == 14
    note.exit_edit_mode()


def test_a_coloured_cell_keeps_its_colour_and_its_words_can_be_read(view):
    note, table = table_note(view)
    into(note, table, 1, 1)
    note.apply_cell_color(QtGui.QColor('yellow'))
    clipboard = Clipboard()
    pick(note, table, (0, 0), (4, 0))
    with holding(clipboard):
        note.keyPressEvent(key('Ctrl+C'))
        into(note, table, 0, 1)
        note.keyPressEvent(key('Ctrl+V'))

    cell = table.cellAt(1, 1)
    assert cell.format().background().color() == QtGui.QColor('yellow')
    words = cell.lastCursorPosition().charFormat().foreground().color()
    assert words == note.text_color_over(QtGui.QColor('yellow'))
    assert words_in(table, 1, 1) == 'Drive'
    note.exit_edit_mode()


def test_outside_a_table_a_copied_table_still_goes_in_whole(view):
    note, table = table_note(view)
    clipboard = Clipboard()
    pick(note, table, (0, 0), (4, 0))
    with holding(clipboard):
        note.keyPressEvent(key('Ctrl+C'))
    note.exit_edit_mode()
    other = BeeTextItem('words ')
    view.scene.addItem(other)
    other.enter_edit_mode()
    cursor = other.textCursor()
    cursor.movePosition(QtGui.QTextCursor.MoveOperation.End)
    other.setTextCursor(cursor)
    with holding(clipboard):
        other.keyPressEvent(key('Ctrl+V'))

    [pasted] = other.tables()
    assert pasted.rows() == 5
    other.exit_edit_mode()


def test_the_cursor_ends_in_the_last_cell_pasted(view):
    note, table = table_note(view)
    clipboard = Clipboard()
    pick(note, table, (0, 0), (2, 0))
    with holding(clipboard):
        note.keyPressEvent(key('Ctrl+C'))
        into(note, table, 1, 2)
        note.keyPressEvent(key('Ctrl+V'))

    cell = table.cellAt(note.textCursor())
    assert (cell.row(), cell.column()) == (3, 2)
    note.exit_edit_mode()
