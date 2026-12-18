"""When each note, picture, stamp and drawing was made, and when its words
last changed: kept in the file, from 19.4."""

import json
import sqlite3
from unittest.mock import patch

from PyQt6 import QtGui

from beeref import commands
from beeref.fileio.sql import SQLiteIO
from beeref.items import (
    BeeDrawItem, BeeGroupItem, BeePixmapItem, BeeStampItem, BeeTextItem)
from beeref.scene import BeeGraphicsScene


def picture():
    image = QtGui.QImage(40, 30, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(90, 90, 120))
    return BeePixmapItem(image)


def every_kind():
    return [BeeTextItem('a note'), picture(), BeeStampItem('check'),
            BeeDrawItem(points=[[0, 0], [10, 10]])]


def at(when):
    """The clock stopped at this moment, wherever it is read."""

    return patch('beeref.items.date_now', return_value=when), \
        patch('beeref.commands.date_now', return_value=when)


def saved_and_read(tmpdir, items):
    path = str(tmpdir.join('board.blk'))
    scene = BeeGraphicsScene(QtGui.QUndoStack())
    for item in items:
        scene.addItem(item)
    SQLiteIO(path, scene, create_new=True).write()
    again = BeeGraphicsScene(QtGui.QUndoStack())
    SQLiteIO(path, again, readonly=True).read()
    again.add_queued_items()
    return path, again


def test_new_items_are_made_now(qapp):
    one, two = at('2026-12-18T10:00:00')
    with one, two:
        items = every_kind()
    for item in items:
        assert item.created == '2026-12-18T10:00:00'
        assert item.modified == '2026-12-18T10:00:00'


def test_the_file_keeps_them(qapp, tmpdir):
    one, two = at('2026-11-02T08:30:00')
    with one, two:
        items = every_kind()
    items[0].modified = '2026-12-01T17:45:10'
    path, again = saved_and_read(tmpdir, items)

    read = {item.TYPE: item for item in again.items()
            if hasattr(item, 'save_id')}
    assert read['text'].created == '2026-11-02T08:30:00'
    assert read['text'].modified == '2026-12-01T17:45:10'
    for kind in ('pixmap', 'stamp', 'draw'):
        assert read[kind].created == '2026-11-02T08:30:00'
        assert read[kind].modified == '2026-11-02T08:30:00'


def test_reading_a_board_is_not_making_its_items(qapp, tmpdir):
    """Notes made before 19.4 have no dates, and are not given the
    moment the board was opened as one."""

    path, _ = saved_and_read(tmpdir, [BeeTextItem('old')])
    connection = sqlite3.connect(path)
    try:
        data = json.loads(connection.execute(
            "SELECT data FROM items WHERE type='text'").fetchone()[0])
        del data['created'], data['modified']
        connection.execute("UPDATE items SET data=? WHERE type='text'",
                           (json.dumps(data),))
        connection.commit()
    finally:
        connection.close()

    again = BeeGraphicsScene(QtGui.QUndoStack())
    SQLiteIO(path, again, readonly=True).read()
    again.add_queued_items()
    note = next(again.items_by_type('text'))
    assert note.created is None
    assert note.modified is None
    # And saved again, it still has none
    assert 'created' not in note.get_save_data()
    assert note.get_details() == 'Created: unknown\nLast edited: unknown'


def test_an_old_note_edited_keeps_when_it_was_edited(qapp, tmpdir):
    """Made before there were dates, but edited since: that much is
    known, and kept. Found on the real board, where it was lost."""

    note = BeeTextItem('old words')
    note.created = note.modified = None
    old = note.toHtml()
    note.setPlainText('new words')
    one, two = at('2026-12-18T11:00:00')
    with one, two:
        commands.ChangeText(note, note.toHtml(), old).redo()
    _, again = saved_and_read(tmpdir, [note])

    read = next(again.items_by_type('text'))
    assert read.created is None
    assert read.modified == '2026-12-18T11:00:00'
    assert read.get_details() == (
        'Created: unknown\nLast edited: 18 Dec 2026, 11:00')


def test_typing_in_a_note_dates_the_edit_and_undo_takes_it_back(qapp):
    one, two = at('2026-11-02T08:30:00')
    with one, two:
        note = BeeTextItem('first words')
    old = note.toHtml()
    note.setPlainText('other words')
    one, two = at('2026-12-18T11:00:00')
    with one, two:
        command = commands.ChangeText(note, note.toHtml(), old)
        command.redo()
    assert note.modified == '2026-12-18T11:00:00'
    assert note.created == '2026-11-02T08:30:00'

    command.undo()
    assert note.modified == '2026-11-02T08:30:00'
    # Redone later, the edit is still dated when it was made
    one, two = at('2026-12-20T09:00:00')
    with one, two:
        command.redo()
    assert note.modified == '2026-12-18T11:00:00'


def test_leaving_a_note_unchanged_is_not_an_edit(qapp):
    one, two = at('2026-11-02T08:30:00')
    with one, two:
        note = BeeTextItem('same words')
    one, two = at('2026-12-18T11:00:00')
    with one, two:
        commands.ChangeText(note, note.toHtml(), note.toHtml()).redo()
    assert note.modified == '2026-11-02T08:30:00'


def test_a_change_of_format_is_an_edit(qapp):
    one, two = at('2026-11-02T08:30:00')
    with one, two:
        note = BeeTextItem('words')
    old = note.toHtml()
    one, two = at('2026-12-18T11:00:00')
    with one, two:
        commands.ChangeTextFormat(
            [note], ['<b>words</b>'], [old]).redo()
    assert note.modified == '2026-12-18T11:00:00'


def test_a_caption_is_an_edit_of_the_picture_but_its_colour_is_not(qapp):
    one, two = at('2026-11-02T08:30:00')
    with one, two:
        item = picture()
    one, two = at('2026-12-18T11:00:00')
    with one, two:
        commands.ChangeCaption(
            [item], '', QtGui.QColor(200, 0, 0)).redo()
    assert item.modified == '2026-11-02T08:30:00'
    with one, two:
        command = commands.ChangeCaption(
            [item], 'Virar baterias', QtGui.QColor(200, 0, 0))
        command.redo()
    assert item.modified == '2026-12-18T11:00:00'
    command.undo()
    assert item.modified == '2026-11-02T08:30:00'


def test_a_note_title_is_an_edit_and_groups_keep_their_own_way(qapp):
    one, two = at('2026-11-02T08:30:00')
    with one, two:
        note = BeeTextItem('words')
        group = BeeGroupItem()
    one, two = at('2026-12-18T11:00:00')
    with one, two:
        command = commands.ChangeTitle([note, group], 'Battery', None)
        command.redo()
    assert note.modified == '2026-12-18T11:00:00'
    assert group.modified == '2026-12-18T11:00:00'
    one, two = at('2026-12-18T12:00:00')
    with one, two:
        command.undo()
    assert note.modified == '2026-11-02T08:30:00'
    # As they always were: an undo is a change to a group too
    assert group.modified == '2026-12-18T12:00:00'


def test_groups_save_their_dates_once(qapp):
    group = BeeGroupItem()
    data = group.get_save_data()
    assert data['created'] == group.created
    assert list(data).count('created') == 1


def test_a_copy_was_written_when_the_original_was(qapp):
    one, two = at('2026-11-02T08:30:00')
    with one, two:
        items = every_kind()
    one, two = at('2026-12-18T11:00:00')
    scene = BeeGraphicsScene(QtGui.QUndoStack())
    with one, two:
        for item in items:
            scene.addItem(item)
            copy = item.create_copy()
            assert copy.created == '2026-11-02T08:30:00', item
            assert copy.modified == '2026-11-02T08:30:00', item


def test_the_layers_panel_shows_them(qapp):
    one, two = at('2026-11-02T08:30:00')
    with one, two:
        note = BeeTextItem('words')
    assert note.get_details() == (
        'Created: 02 Nov 2026, 08:30\nLast edited: 02 Nov 2026, 08:30')
