import inspect
import json
import os
import os.path
import stat
from unittest.mock import MagicMock, patch

from PyQt6 import QtCore, QtGui
import pytest

from beeref.fileio import schema, is_bee_file
from beeref.fileio.errors import BeeFileIOError
from beeref.fileio.sql import SQLiteIO, version_as_numbers
from beeref import commands, constants
from beeref.items import (
    BeeGroupItem, BeePixmapItem, BeeTextItem, BeeErrorItem)


@pytest.mark.parametrize('filename,expected',
                         [(os.path.join('foo', 'bar.blk'), True),
                          # Boards saved by BeeRef still count
                          (os.path.join('foo', 'bar.bee'), True),
                          (os.path.join('foo', 'bar.BLK'), True),
                          (os.path.join('foo', 'bar.png'), False),
                          (os.path.join('foo', 'bar'), False)])
def test_is_bee_file(filename, expected):
    assert is_bee_file(filename) is expected


def test_old_bee_files_still_open(tmpdir, view):
    """A board saved with the old extension has to keep working."""

    item = BeeTextItem(text='from an older board')
    view.scene.addItem(item)
    old = os.path.join(tmpdir, 'board.bee')
    SQLiteIO(old, view.scene, create_new=True).write()

    for existing in list(view.scene.items_for_save()):
        if existing.parentItem() is None:
            view.scene.removeItem(existing)

    SQLiteIO(old, view.scene).read()
    view.scene.add_queued_items()
    texts = [i.toPlainText() for i in view.scene.items_by_type('text')]
    assert texts == ['from an older board']


def test_sqliteio_migrate_does_nothing_when_version_ok(tmpfile):
    io = SQLiteIO(tmpfile, MagicMock(), create_new=True)
    io.ex('PRAGMA user_version=%s' % schema.USER_VERSION)
    io.connection.commit()
    del io
    with patch('beeref.fileio.sql.SQLiteIO.ex') as ex_mock:
        SQLiteIO(tmpfile, MagicMock())
        ex_mock.assert_not_called()


@patch('beeref.fileio.sql.USER_VERSION', 3)
@patch('beeref.fileio.sql.MIGRATIONS', {
    2: ['CREATE TABLE foo (col1 INT)',
        'CREATE TABLE bar (baz INT)'],
    3: ['ALTER TABLE foo ADD COLUMN col2 TEXT']})
def test_sqliteio_migrate_migrates(tmpfile):
    io = SQLiteIO(tmpfile, MagicMock(), create_new=True)
    io.ex('PRAGMA user_version=1')
    io.connection.commit()
    del io
    io = SQLiteIO(tmpfile, MagicMock())
    io.ex('INSERT INTO foo (col1, col2) VALUES (22, "hello world")')
    io.ex('INSERT INTO bar (baz) VALUES (55)')
    result = io.fetchone('PRAGMA user_version')
    assert result[0] == 3


@patch('beeref.fileio.sql.USER_VERSION', 3)
@patch('beeref.fileio.sql.MIGRATIONS', {
    2: ['CREATE TABLE foo (col1 INT)',
        'CREATE TABLE bar (baz INT)'],
    3: ['ALTER TABLE foo ADD COLUMN col2 TEXT']})
def test_sqliteio_migrate_migrates_when_file_not_writable(tmpfile):
    io = SQLiteIO(tmpfile, MagicMock(), create_new=True)
    io.ex('PRAGMA user_version=1')
    io.connection.commit()
    del io
    os.chmod(tmpfile, stat.S_IREAD)
    with pytest.raises(PermissionError):
        open(tmpfile, 'w')
    io = SQLiteIO(tmpfile, MagicMock(), readonly=True)
    io.ex('INSERT INTO foo (col1, col2) VALUES (22, "hello world")')
    io.ex('INSERT INTO bar (baz) VALUES (55)')
    result = io.fetchone('PRAGMA user_version')
    assert result[0] == 3
    newdir = io._tmpdir.name
    del io
    assert os.path.exists(newdir) is False


def test_all_migrations(tmpfile):
    io = SQLiteIO(tmpfile, MagicMock(), create_new=True)

    # Set up version 1 bee file
    io.ex('PRAGMA user_version=1')
    io.ex("""
        CREATE TABLE items (
          id INTEGER PRIMARY KEY,
          type TEXT NOT NULL,
          x REAL DEFAULT 0,
          y REAL DEFAULT 0,
          z REAL DEFAULT 0,
          scale REAL DEFAULT 1,
          rotation REAL DEFAULT 0,
          flip INTEGER DEFAULT 1,
          filename TEXT)""")
    io.ex("""
        CREATE TABLE sqlar (
            name TEXT PRIMARY KEY,
            item_id INTEGER NOT NULL,
            mode INT,
            mtime INT default current_timestamp,
            sz INT,
            data BLOB,
            FOREIGN KEY (item_id)
              REFERENCES items (id)
                 ON DELETE CASCADE
                 ON UPDATE NO ACTION)""")
    io.ex('INSERT INTO items '
          '(type, x, y, z, scale, rotation, flip, filename) '
          'VALUES (?, ?, ?, ?, ?, ?, ?, ?) ',
          ('pixmap', 22.2, 33.3, 0.22, 3.4, 45, -1, 'bee.png'))
    io.ex('INSERT INTO sqlar (item_id, data) VALUES (?, ?)',
          (1, b'bla'))
    io.connection.commit()
    del io

    io = SQLiteIO(tmpfile, MagicMock(), create_new=False)
    result = io.fetchone('PRAGMA user_version')
    assert result[0] == schema.USER_VERSION
    result = io.fetchone(
        'SELECT x, y, items.data, sqlar.data FROM items '
        'LEFT OUTER JOIN sqlar on sqlar.item_id = items.id')
    assert result[0] == 22.2
    assert result[1] == 33.3
    assert json.loads(result[2]) == {'filename': 'bee.png'}
    assert result[3] == b'bla'


def test_sqliteio_roundtrip_group(tmpfile, view):
    item1 = BeeTextItem(text='inside one')
    view.scene.addItem(item1)
    item2 = BeeTextItem(text='inside two')
    view.scene.addItem(item2)
    item2.setPos(0, 80)
    loose = BeeTextItem(text='outside')
    view.scene.addItem(loose)
    loose.setPos(500, 500)

    group = BeeGroupItem(box_color=(10, 20, 30, 200))
    commands.GroupItems(view.scene, [item1, item2], group).redo()

    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()

    # Groups have to be written before the items they contain
    types = [row[0] for row in io.fetchall(
        'SELECT type FROM items ORDER BY id')]
    assert types[0] == 'group'

    for item in list(view.scene.items_for_save()):
        if item.parentItem() is None:
            view.scene.removeItem(item)

    io = SQLiteIO(tmpfile, view.scene)
    io.read()
    view.scene.add_queued_items()

    groups = list(view.scene.items_by_type('group'))
    assert len(groups) == 1
    assert groups[0].box_color == QtGui.QColor(10, 20, 30, 200)
    children = groups[0].bee_children()
    assert len(children) == 2
    assert sorted(c.toPlainText() for c in children) == [
        'inside one', 'inside two']
    # The item outside the group stays outside it
    outside = [i for i in view.scene.items_by_type('text')
               if i.parentItem() is None]
    assert len(outside) == 1
    assert outside[0].toPlainText() == 'outside'


def test_sqliteio_write_meta_application_id(tmpfile):
    io = SQLiteIO(tmpfile, MagicMock(), create_new=True)
    io.write_meta()
    result = io.fetchone('PRAGMA application_id')
    assert result[0] == schema.APPLICATION_ID


def test_sqliteio_write_meta_user_version(tmpfile):
    io = SQLiteIO(tmpfile, MagicMock(), create_new=True)
    io.write_meta()
    result = io.fetchone('PRAGMA user_version')
    assert result[0] == schema.USER_VERSION


def test_sqliteio_write_meta_foreign_keys(tmpfile):
    io = SQLiteIO(tmpfile, MagicMock(), create_new=True)
    io.write_meta()
    result = io.fetchone('PRAGMA foreign_keys')
    assert result[0] == 1


def test_sqliteio_create_schema_on_new_when_create_new(tmpfile):
    scene_mock = MagicMock()
    io = SQLiteIO(tmpfile, scene_mock, create_new=True)
    io.create_schema_on_new()
    result = io.fetchone(
        'SELECT COUNT(*) FROM sqlite_master '
        'WHERE type="table" AND name NOT LIKE "sqlite_%"')
    assert result[0] == 2
    scene_mock.clear_save_ids.assert_called_once()


@patch('beeref.fileio.sql.SQLiteIO._migrate')
def test_sqliteio_create_schema_on_new_when_not_create_new(
        migrate_mock, tmpfile):
    scene_mock = MagicMock()
    io = SQLiteIO(tmpfile, scene_mock, create_new=False)
    io.create_schema_on_new()
    result = io.fetchone(
        'SELECT COUNT(*) FROM sqlite_master '
        'WHERE type="table" AND name NOT LIKE "sqlite_%"')
    assert result[0] == 0
    scene_mock.clear_save_ids.assert_not_called()


def test_sqliteio_readonly_doesnt_allow_write(view, tmpfile):
    with open(tmpfile, 'w') as f:
        f.write('foobar')
    io = SQLiteIO(tmpfile, view.scene, readonly=True)

    with pytest.raises(BeeFileIOError) as exinfo:
        io.write()

    assert exinfo.value.filename == tmpfile
    with open(tmpfile, 'r') as f:
        f.read() == 'foobar'


def test_sqliteio_write_calls_create_schema_on_new(tmpfile, view):
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    with patch.object(io, 'create_schema_on_new') as crmock:
        with patch.object(io, 'fetchall'):
            with patch.object(io, 'exmany'):
                io.write()
                crmock.assert_called_once()


def test_sqliteio_write_calls_write_meta(tmpfile, view):
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    with patch.object(io, 'write_meta') as metamock:
        with patch.object(io, 'fetchall'):
            with patch.object(io, 'exmany'):
                io.write()
                metamock.assert_called_once()


def test_sqliteio_write_inserts_new_text_item(tmpfile, view):
    item = BeeTextItem(text='foo bar')
    view.scene.addItem(item)
    item.setScale(1.3)
    item.setPos(44, 55)
    item.setZValue(0.22)
    item.setRotation(33)
    item.do_flip()
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()

    assert item.save_id == 1
    result = io.fetchone(
        'SELECT x, y, z, scale, rotation, flip, items.data, type, '
        'sqlar.data, sqlar.name '
        'FROM items '
        'LEFT OUTER JOIN sqlar on sqlar.item_id = items.id')
    assert result[0] == 44.0
    assert result[1] == 55.0
    assert result[2] == 0.22
    assert result[3] == 1.3
    assert result[4] == 33
    assert result[5] == -1
    data = json.loads(result[6])
    assert data['text'] == 'foo bar'
    assert data['box_color'] == [0, 0, 0, 255]
    assert 'foo bar' in data['html']
    assert result[7] == 'text'
    assert result[8] is None
    assert result[9] is None


def test_sqliteio_write_inserts_new_pixmap_item_png(tmpfile, view):
    item = BeePixmapItem(QtGui.QImage(), filename='bee.jpg')
    view.scene.addItem(item)
    item.setOpacity(0.66)
    item.setScale(1.3)
    item.setPos(44, 55)
    item.setZValue(0.22)
    item.setRotation(33)
    item.do_flip()
    item.crop = QtCore.QRectF(5, 5, 100, 80)
    item.grayscale = True
    item.pixmap_to_bytes = MagicMock(return_value=(b'abc', 'png'))
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()

    assert item.save_id == 1
    result = io.fetchone(
        'SELECT x, y, z, scale, rotation, flip, items.data, type, '
        'sqlar.data, sqlar.name '
        'FROM items '
        'INNER JOIN sqlar on sqlar.item_id = items.id')
    assert result[0] == 44.0
    assert result[1] == 55.0
    assert result[2] == 0.22
    assert result[3] == 1.3
    assert result[4] == 33
    assert result[5] == -1
    assert json.loads(result[6]) == {
        'filename': 'bee.jpg',
        'crop': [5, 5, 100, 80],
        'opacity': 0.66,
        'grayscale': True,
        'outline_width': 0,
        'outline_color': [235, 235, 235, 255],
        'caption': '',
        'caption_color': [52, 52, 52, 255],
        # When the picture was added, from 19.4
        'created': item.created,
        'modified': item.created,
    }
    assert result[7] == 'pixmap'
    assert result[8] == b'abc'
    assert result[9] == '0001-bee.png'


def test_sqliteio_write_inserts_new_pixmap_item_jpg(tmpfile, view):
    item = BeePixmapItem(QtGui.QImage(), filename='bee.jpg')
    view.scene.addItem(item)
    item.pixmap_to_bytes = MagicMock(return_value=(b'abc', 'jpg'))
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()

    assert item.save_id == 1
    result = io.fetchone(
        'SELECT type, sqlar.data, sqlar.name '
        'FROM items '
        'INNER JOIN sqlar on sqlar.item_id = items.id')
    assert result[0] == 'pixmap'
    assert result[1] == b'abc'
    assert result[2] == '0001-bee.jpg'


def test_sqliteio_write_inserts_new_pixmap_item_without_filename(
        tmpfile, view, item):
    view.scene.addItem(item)
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()

    assert item.save_id == 1
    result = io.fetchone(
        'SELECT items.data, sqlar.name FROM items '
        'INNER JOIN sqlar on sqlar.item_id = items.id')
    assert json.loads(result[0])['filename'] is None
    assert result[1] == '0001.png'


def test_sqliteio_write_updates_existing_text_item(tmpfile, view):
    item = BeeTextItem(text='foo bar')
    view.scene.addItem(item)
    item.setScale(1.3)
    item.setPos(44, 55)
    item.setZValue(0.22)
    item.setRotation(33)
    item.save_id = 1
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()
    assert io.fetchone('SELECT COUNT(*) from items') == (1,)

    item.setScale(0.7)
    item.setPos(20, 30)
    item.setZValue(0.33)
    item.setRotation(100)
    item.do_flip()
    item.setPlainText('updated')
    io.create_new = False
    io.write()

    assert io.fetchone('SELECT COUNT(*) from items') == (1,)
    result = io.fetchone(
        'SELECT x, y, z, scale, rotation, flip, items.data, sqlar.data '
        'FROM items '
        'LEFT OUTER JOIN sqlar on sqlar.item_id = items.id')
    assert result[0] == 20
    assert result[1] == 30
    assert result[2] == 0.33
    assert result[3] == 0.7
    assert result[4] == 100
    assert result[5] == -1
    data = json.loads(result[6])
    assert data['text'] == 'updated'
    assert 'updated' in data['html']
    assert result[7] is None


def test_sqliteio_write_updates_existing_pixmap_item(tmpfile, view):
    item = BeePixmapItem(QtGui.QImage(), filename='bee.png')
    view.scene.addItem(item)
    item.setScale(1.3)
    item.setPos(44, 55)
    item.setZValue(0.22)
    item.setRotation(33)
    item.setOpacity(0.2)
    item.save_id = 1
    item.crop = QtCore.QRectF(5, 5, 80, 100)
    item.pixmap_to_bytes = MagicMock(return_value=(b'abc', 'png'))
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()
    assert io.fetchone('SELECT COUNT(*) from items') == (1,)

    item.setScale(0.7)
    item.setPos(20, 30)
    item.setZValue(0.33)
    item.setRotation(100)
    item.setOpacity(0.75)
    item.do_flip()
    item.crop = QtCore.QRectF(1, 2, 30, 40)
    item.grayscale = True
    item.filename = 'new.png'
    item.pixmap_to_bytes.return_value = b'updated'
    io.create_new = False
    io.write()

    assert io.fetchone('SELECT COUNT(*) from items') == (1,)
    result = io.fetchone(
        'SELECT x, y, z, scale, rotation, flip, items.data, sqlar.data '
        'FROM items '
        'INNER JOIN sqlar on sqlar.item_id = items.id')
    assert result[0] == 20
    assert result[1] == 30
    assert result[2] == 0.33
    assert result[3] == 0.7
    assert result[4] == 100
    assert result[5] == -1
    assert json.loads(result[6]) == {
        'filename': 'new.png',
        'crop': [1, 2, 30, 40],
        'opacity': 0.75,
        'grayscale': True,
        'outline_width': 0,
        'outline_color': [235, 235, 235, 255],
        'caption': '',
        'caption_color': [52, 52, 52, 255],
        # When the picture was added, from 19.4
        'created': item.created,
        'modified': item.created,
    }
    assert result[7] == b'abc'


def test_sqliteio_write_keeps_pixmap_item_of_error_item(tmpfile, view):
    item = BeePixmapItem(QtGui.QImage(), filename='bee.png')
    view.scene.addItem(item)
    item.setScale(1.3)
    item.setPos(44, 55)
    item.setZValue(0.22)
    item.setRotation(33)
    item.setOpacity(0.2)
    item.save_id = 1
    item.crop = QtCore.QRectF(5, 5, 80, 100)
    item.pixmap_to_bytes = MagicMock(return_value=(b'abc', 'png'))
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()
    view.scene.removeItem(item)
    assert io.fetchone('SELECT COUNT(*) from items') == (1,)

    err_item = BeeErrorItem('errormsg')
    err_item.original_save_id = 1
    err_item.setScale(0.7)
    err_item.setPos(20, 30)
    err_item.setZValue(0.33)
    err_item.setRotation(100)
    view.scene.addItem(err_item)
    io.create_new = False
    io.write()

    assert io.fetchone('SELECT COUNT(*) from items') == (1,)
    result = io.fetchone(
        'SELECT x, y, z, scale, rotation, flip, items.data, sqlar.data '
        'FROM items '
        'INNER JOIN sqlar on sqlar.item_id = items.id')
    assert result[0] == 44
    assert result[1] == 55
    assert result[2] == 0.22
    assert result[3] == 1.3
    assert result[4] == 33
    assert result[5] == 1
    assert json.loads(result[6]) == {
        'filename': 'bee.png',
        'crop': [5, 5, 80, 100],
        'opacity': 0.2,
        'grayscale': False,
        'outline_width': 0,
        'outline_color': [235, 235, 235, 255],
        'caption': '',
        'caption_color': [52, 52, 52, 255],
        # When the picture was added, from 19.4
        'created': item.created,
        'modified': item.created,
    }
    assert result[7] == b'abc'


def test_sqliteio_doesnt_write_error_item_to_new_file(tmpfile, view):
    err_item = BeeErrorItem('errormsg')
    err_item.original_save_id = 1
    view.scene.addItem(err_item)
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.create_new = True
    io.write()
    assert io.fetchone('SELECT COUNT(*) from items') == (0,)


def test_sqliteio_write_removes_nonexisting_text_item(tmpfile, view):
    item = BeeTextItem('foo bar')
    item.setScale(1.3)
    item.setPos(44, 55)
    view.scene.addItem(item)
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()

    view.scene.removeItem(item)
    io.create_new = False
    io.write()

    assert io.fetchone('SELECT COUNT(*) from items') == (0,)
    assert io.fetchone('SELECT COUNT(*) from sqlar') == (0,)


def test_sqliteio_write_removes_nonexisting_pixmap_item(tmpfile, view):
    item = BeePixmapItem(QtGui.QImage(), filename='bee.png')
    item.setScale(1.3)
    item.setPos(44, 55)
    view.scene.addItem(item)
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()
    assert io.fetchone('SELECT COUNT(*) from items') == (1,)
    assert io.fetchone('SELECT COUNT(*) from sqlar') == (1,)

    view.scene.removeItem(item)

    io = SQLiteIO(tmpfile, view.scene, create_new=False)
    io.create_new = False
    io.write()

    assert io.fetchone('SELECT COUNT(*) from items') == (0,)
    assert io.fetchone('SELECT COUNT(*) from sqlar') == (0,)


def statements_of(io, action):
    with patch.object(io, 'ex', wraps=io.ex) as ex_mock:
        action()
    return [call.args[0] for call in ex_mock.call_args_list]


def test_sqliteio_write_never_vacuums(tmpfile, view):
    """Vacuuming rewrites the whole file, so saving must not do it.

    It used to happen on any save that removed an item, which made
    deleting one image from a big board far slower than adding one.
    """

    item = BeeTextItem('foo bar')
    view.scene.addItem(item)
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()

    item.setPos(44, 55)
    io.create_new = False
    assert 'VACUUM' not in statements_of(io, io.write)

    view.scene.removeItem(item)
    assert 'VACUUM' not in statements_of(io, io.write)


def test_sqliteio_vacuum_reclaims_the_space(tmpfile, view):
    """Compacting is asked for, and does give the disk space back."""

    for i in range(5):
        item = BeePixmapItem(QtGui.QImage(), filename=f'bee{i}.png')
        view.scene.addItem(item)
    SQLiteIO(tmpfile, view.scene, create_new=True).write()

    io = SQLiteIO(tmpfile, view.scene)
    free_before = io.fetchone('PRAGMA freelist_count')[0]
    for item in list(view.scene.items_for_save()):
        if item.parentItem() is None:
            view.scene.removeItem(item)
    io.write()
    assert io.fetchone('PRAGMA freelist_count')[0] >= free_before

    assert 'VACUUM' in statements_of(io, io.vacuum)
    assert io.fetchone('PRAGMA freelist_count')[0] == 0


def test_sqliteio_write_commits_changes(tmpfile, view):
    # The whole save is one transaction now; make sure it is committed
    item = BeeTextItem('foo bar')
    view.scene.addItem(item)
    SQLiteIO(tmpfile, view.scene, create_new=True).write()

    item.setPos(44, 55)
    SQLiteIO(tmpfile, view.scene).write()

    # A fresh connection only sees committed data
    io = SQLiteIO(tmpfile, view.scene, readonly=True)
    assert io.fetchone('SELECT x, y FROM items') == (44, 55)


def test_sqliteio_write_update_recovers_from_borked_file(view, tmpfile):
    item = BeePixmapItem(QtGui.QImage(), filename='bee.png')
    item.save_id = 1
    view.scene.addItem(item)

    with open(tmpfile, 'w') as f:
        f.write('foobar')

    io = SQLiteIO(tmpfile, view.scene, create_new=False)
    io.write()
    result = io.fetchone('SELECT COUNT(*) FROM items')
    assert result[0] == 1


def test_sqliteio_write_update_recovers_from_nonexisting_file(view, tmpfile):
    item = BeePixmapItem(QtGui.QImage(), filename='bee.png')
    item.save_id = 1
    view.scene.addItem(item)
    io = SQLiteIO(tmpfile, view.scene, create_new=False)
    io.write()
    result = io.fetchone('SELECT COUNT(*) FROM items')
    assert result[0] == 1


def test_sqliteio_write_updates_progress(tmpfile, view):
    worker = MagicMock(canceled=False)
    io = SQLiteIO(tmpfile, view.scene, create_new=True, worker=worker)
    item = BeePixmapItem(QtGui.QImage())
    view.scene.addItem(item)
    io.write()
    worker.begin_processing.emit.assert_called_once_with(1)
    # One-based, so the bar actually reaches full when the last item is done
    worker.progress.emit.assert_called_once_with(1)
    worker.finished.emit.assert_called_once_with(tmpfile, [])


def test_sqliteio_write_canceled(tmpfile, view):
    worker = MagicMock(canceled=True)
    io = SQLiteIO(tmpfile, view.scene, create_new=True, worker=worker)
    item = BeePixmapItem(QtGui.QImage())
    view.scene.addItem(item)
    item = BeePixmapItem(QtGui.QImage())
    view.scene.addItem(item)
    io.write()
    worker.begin_processing.emit.assert_called_once_with(2)
    worker.progress.emit.assert_called_once_with(1)
    worker.finished.emit.assert_called_once_with(tmpfile, [])


def test_sqliteio_read_reads_readonly_text_item(tmpfile, view):
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.create_schema_on_new()
    io.ex('INSERT INTO items '
          '(type, x, y, z, scale, rotation, flip, data) '
          'VALUES (?, ?, ?, ?, ?, ?, ?, ?) ',
          ('text', 22.2, 33.3, 0.22, 3.4, 45, -1,
           json.dumps({'text': 'foo bar'})))
    io.connection.commit()
    del io

    io = SQLiteIO(tmpfile, view.scene, readonly=True)
    io.read()
    view.scene.add_queued_items()
    assert len(view.scene.items()) == 1
    item = view.scene.items()[0]
    assert isinstance(item, BeeTextItem)
    assert item.isSelected() is False
    assert item.save_id == 1
    assert item.pos().x() == 22.2
    assert item.pos().y() == 33.3
    assert item.zValue() == 0.22
    assert item.scale() == 3.4
    assert item.rotation() == 45
    assert item.flip() == -1
    assert item.toPlainText() == 'foo bar'
    assert view.scene.items_to_add.empty() is True


def test_sqliteio_read_reads_readonly_pixmap_item(tmpfile, view, imgdata3x3):
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.create_schema_on_new()
    io.ex('INSERT INTO items '
          '(type, x, y, z, scale, rotation, flip, data) '
          'VALUES (?, ?, ?, ?, ?, ?, ?, ?) ',
          ('pixmap', 22.2, 33.3, 0.22, 3.4, 45, -1,
           json.dumps({'filename': 'bee.png'})))
    io.ex('INSERT INTO sqlar (item_id, data) VALUES (?, ?)',
          (1, imgdata3x3))
    io.connection.commit()
    del io

    io = SQLiteIO(tmpfile, view.scene, readonly=True)
    io.read()
    view.scene.add_queued_items()
    assert len(view.scene.items()) == 1
    item = view.scene.items()[0]
    assert isinstance(item, BeePixmapItem)
    assert item.isSelected() is False
    assert item.save_id == 1
    assert item.pos().x() == 22.2
    assert item.pos().y() == 33.3
    assert item.zValue() == 0.22
    assert item.scale() == 3.4
    assert item.rotation() == 45
    assert item.flip() == -1
    assert item.filename == 'bee.png'
    assert item.width == 3
    assert item.height == 3
    assert item.crop == QtCore.QRectF(0, 0, 3, 3)
    assert item.opacity() == 1
    assert item.grayscale is False
    assert view.scene.items_to_add.empty() is True


def test_sqliteio_read_reads_readonly_pixmap_item_error(tmpfile, view):
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.create_schema_on_new()
    io.ex('INSERT INTO items '
          '(type, x, y, z, scale, rotation, flip, data) '
          'VALUES (?, ?, ?, ?, ?, ?, ?, ?) ',
          ('pixmap', 22.2, 33.3, 0.22, 3.4, 45, -1,
           json.dumps({'filename': 'bee.png'})))
    io.ex('INSERT INTO sqlar (item_id, data) VALUES (?, ?)',
          (1, b'not an image'))
    io.connection.commit()
    del io

    io = SQLiteIO(tmpfile, view.scene, readonly=True)
    io.read()
    view.scene.add_queued_items()
    assert len(view.scene.items()) == 1
    item = view.scene.items()[0]
    assert isinstance(item, BeeErrorItem)
    item.toPlainText().startswith('Unknown')
    assert view.scene.items_to_add.empty() is True


def test_sqliteio_read_updates_progress(tmpfile, view):
    worker = MagicMock(canceled=False)
    io = SQLiteIO(tmpfile, view.scene, create_new=True,
                  worker=worker)

    io.create_schema_on_new()
    io.ex('INSERT INTO items (type, x, y, z, scale, data) '
          'VALUES (?, ?, ?, ?, ?, ?) ',
          ('pixmap', 0, 0, 0, 1, json.dumps({'filename': 'bee.png'})))
    io.ex('INSERT INTO sqlar (item_id, data) VALUES (?, ?)', (1, b''))
    io.connection.commit()

    io.read()
    worker.begin_processing.emit.assert_called_once_with(1)
    worker.progress.emit.assert_called_once_with(0)
    worker.finished.emit.assert_called_once_with(tmpfile, [])


def test_sqliteio_read_streams_rows(tmpfile, view):
    """Rows arrive one at a time, not all of them at once.

    Reading them all up front held every image in the file in memory
    together, which a multi-gigabyte board cannot afford.
    """

    for i in range(3):
        item = BeePixmapItem(QtGui.QImage(), filename=f'bee{i}.png')
        view.scene.addItem(item)
    view.scene.addItem(BeeTextItem('a note'))
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()

    io = SQLiteIO(tmpfile, view.scene, readonly=True)
    rows = io.iter_rows()
    assert inspect.isgenerator(rows)
    # Images come first, then everything without image data
    types = [row[1] for row in rows]
    assert types == ['pixmap', 'pixmap', 'pixmap', 'text']


def test_sqliteio_count_rows_counts_every_item(tmpfile, view):
    for i in range(3):
        item = BeePixmapItem(QtGui.QImage(), filename=f'bee{i}.png')
        view.scene.addItem(item)
    view.scene.addItem(BeeTextItem('a note'))
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()

    io = SQLiteIO(tmpfile, view.scene, readonly=True)
    assert io.count_rows() == 4
    assert io.count_rows() == len(list(io.iter_rows()))


def test_sqliteio_read_pauses_for_the_main_thread_in_batches(tmpfile, view):
    """A pause per item was most of the time spent loading.

    Qt's pause is rounded up by Windows to its timer, some fifteen
    milliseconds however short it asks to be; Python's own keeps to
    what it is asked, since 3.11. So a short one, and not every item.
    """

    count = SQLiteIO.ITEMS_PER_PAUSE * 3
    for i in range(count):
        view.scene.addItem(BeeTextItem(f'note {i}'))
    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.write()

    worker = MagicMock(canceled=False)
    io = SQLiteIO(tmpfile, view.scene, readonly=True, worker=worker)
    with patch('beeref.fileio.sql.time.sleep') as sleep:
        io.read()

    assert worker.progress.emit.call_count == count
    assert sleep.call_count == 3
    sleep.assert_called_with(SQLiteIO.PAUSE_SECONDS)
    worker.msleep.assert_not_called()


def test_sqliteio_read_canceled(tmpfile, view):
    worker = MagicMock(canceled=True)
    io = SQLiteIO(tmpfile, view.scene, create_new=True, worker=worker)
    io.create_schema_on_new()
    io.ex('INSERT INTO items (type, x, y, z, scale, data) '
          'VALUES (?, ?, ?, ?, ?, ?) ',
          ('pixmap', 0, 0, 0, 1, json.dumps({'filename': 'bee.png'})))
    io.ex('INSERT INTO sqlar (item_id, data) VALUES (?, ?)', (1, b''))
    io.ex('INSERT INTO items (type, x, y, z, scale, data) '
          'VALUES (?, ?, ?, ?, ?, ?) ',
          ('pixmap', 50, 50, 0, 1, json.dumps({'filename': 'bee2.png'})))
    io.ex('INSERT INTO sqlar (item_id, data) VALUES (?, ?)', (2, b''))
    io.connection.commit()

    io.read()
    worker.begin_processing.emit.assert_called_once_with(2)
    worker.progress.emit.assert_called_once_with(0)
    worker.finished.emit.assert_called_once_with('', [])


def test_sqliteio_read_raises_error_when_file_borked(view, tmpfile):
    with open(tmpfile, 'w') as f:
        f.write('foobar')

    io = SQLiteIO(tmpfile, view.scene, readonly=True)
    with pytest.raises(BeeFileIOError) as exinfo:
        io.read()
    assert exinfo.value.filename == tmpfile


def test_sqliteio_read_emits_error_message_when_file_borked(view, tmpfile):
    with open(tmpfile, 'w') as f:
        f.write('foobar')

    worker = MagicMock()
    io = SQLiteIO(tmpfile, view.scene, readonly=True, worker=worker)
    io.read()
    worker.finished.emit.assert_called_once()
    args = worker.finished.emit.call_args_list[0][0]
    assert args[0] == tmpfile
    assert len(args[1]) == 1


def test_sqliteio_read_raises_error_when_file_empty(view, tmpfile):
    io = SQLiteIO(tmpfile, view.scene, readonly=True)
    with pytest.raises(BeeFileIOError) as exinfo:
        io.read()
    assert exinfo.value.filename == tmpfile

    # should not create a file on reading!
    assert os.path.isfile(tmpfile) is False


def insert_unknown_item(io, itype='sparkle'):
    """Write an item row of a type this version knows nothing about."""

    io.create_schema_on_new()
    io.ex('INSERT INTO items (type, x, y, z, scale, rotation, flip, data) '
          'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
          (itype, 22, 33, 0.6, 2.5, 0, 1, '{}'))
    io.connection.commit()


def test_sqliteio_reads_item_of_unknown_type(tmpfile, view):
    """An item type this version does not know still has to be read.

    It is shown as an error item, the same as an image that failed to
    load, rather than quietly not being there.
    """

    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    insert_unknown_item(io)
    del io

    SQLiteIO(tmpfile, view.scene).read()
    view.scene.add_queued_items()
    errors = list(view.scene.items_by_type(BeeErrorItem.TYPE))
    assert len(errors) == 1
    assert 'sparkle' in errors[0].toPlainText()


def test_sqliteio_write_keeps_item_of_unknown_type(tmpfile, view):
    """Saving must not delete items this version could not display.

    A board written by a newer version and opened here would otherwise
    lose exactly the items that version added.
    """

    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    insert_unknown_item(io)
    del io

    SQLiteIO(tmpfile, view.scene).read()
    view.scene.add_queued_items()
    SQLiteIO(tmpfile, view.scene).write()

    io = SQLiteIO(tmpfile, view.scene)
    rows = io.fetchall('SELECT type, x, y FROM items')
    assert rows == [('sparkle', 22, 33)]


def test_sqliteio_reads_pixmap_item_without_image_data(tmpfile, view):
    """An image item with nothing in the archive must not crash the load."""

    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    insert_unknown_item(io, itype='pixmap')
    del io

    SQLiteIO(tmpfile, view.scene).read()
    view.scene.add_queued_items()
    errors = list(view.scene.items_by_type(BeeErrorItem.TYPE))
    assert len(errors) == 1


def test_sqliteio_write_records_version(tmpfile, view):
    item = BeeTextItem(text='foo')
    view.scene.addItem(item)
    SQLiteIO(tmpfile, view.scene, create_new=True).write()

    io = SQLiteIO(tmpfile, view.scene)
    assert io.saved_by_version() == constants.VERSION


def test_sqliteio_saved_by_version_when_never_recorded(tmpfile, view):
    """Files from BeeRef have no such record, which is not an error."""

    io = SQLiteIO(tmpfile, view.scene, create_new=True)
    io.create_schema_on_new()
    io.connection.commit()
    assert io.saved_by_version() is None


def test_sqliteio_warns_when_written_by_newer_version(tmpfile, view, caplog):
    item = BeeTextItem(text='foo')
    view.scene.addItem(item)
    with patch('beeref.fileio.sql.constants.VERSION', '99.0'):
        SQLiteIO(tmpfile, view.scene, create_new=True).write()

    SQLiteIO(tmpfile, view.scene).read()
    assert 'newer than this version' in caplog.text


def test_sqliteio_doesnt_warn_when_written_by_older_version(
        tmpfile, view, caplog):
    item = BeeTextItem(text='foo')
    view.scene.addItem(item)
    with patch('beeref.fileio.sql.constants.VERSION', '0.1'):
        SQLiteIO(tmpfile, view.scene, create_new=True).write()

    SQLiteIO(tmpfile, view.scene).read()
    assert 'newer than this version' not in caplog.text


@pytest.mark.parametrize('version,expected',
                         [('3.8', (3, 8)),
                          ('3.10', (3, 10)),
                          ('3', (3,)),
                          ('0.3.4-dev', None),
                          ('', None),
                          (None, None)])
def test_version_as_numbers(version, expected):
    assert version_as_numbers(version) == expected


def test_version_as_numbers_orders_double_digits():
    """3.10 is newer than 3.9, which string comparison gets wrong."""

    assert version_as_numbers('3.10') > version_as_numbers('3.9')


def test_sqliteio_write_progress_reaches_the_total(tmpfile, view):
    """The bar has to fill up, or it looks stuck at the last item."""

    worker = MagicMock(canceled=False)
    io = SQLiteIO(tmpfile, view.scene, create_new=True, worker=worker)
    for i in range(4):
        item = BeeTextItem(text=f'item {i}')
        view.scene.addItem(item)
    io.write()
    total = worker.begin_processing.emit.call_args[0][0]
    last = worker.progress.emit.call_args_list[-1][0][0]
    assert last == total


def test_sqliteio_resaving_unchanged_board_deletes_nothing(tmpfile, view):
    """Nothing to delete means no VACUUM, which is what made saves slow."""

    for i in range(3):
        view.scene.addItem(BeeTextItem(text=f'item {i}'))
    SQLiteIO(tmpfile, view.scene, create_new=True).write()

    io = SQLiteIO(tmpfile, view.scene)
    with patch.object(io, 'ex', wraps=io.ex) as ex_mock:
        io.write()
    statements = [call[0][0] for call in ex_mock.call_args_list]
    assert not any('VACUUM' in text for text in statements)


def test_sqliteio_roundtrip_table(tmpfile, view):
    """A table is html inside a note, so the file format is untouched."""

    item = BeeTextItem('')
    view.scene.addItem(item)
    table = item.insert_table(2, 3)
    table.cellAt(1, 2).firstCursorPosition().insertText('corner')
    item.setTextCursor(table.cellAt(0, 0).firstCursorPosition())
    item.apply_cell_color(QtGui.QColor(60, 140, 200))
    # Let go of the table before the item that owns it is destroyed
    del table

    SQLiteIO(tmpfile, view.scene, create_new=True).write()
    for existing in list(view.scene.items_for_save()):
        if existing.parentItem() is None:
            view.scene.removeItem(existing)
    SQLiteIO(tmpfile, view.scene, readonly=True).read()
    view.scene.add_queued_items()

    loaded = list(view.scene.items_by_type('text'))[0]
    # Still an ordinary text item, so older versions can read the file
    assert loaded.TYPE == 'text'
    assert len(loaded.tables()) == 1
    # Read what is needed without keeping the table: it belongs to the
    # document, and a name for it that outlives the document crashes Qt
    table = loaded.tables()[0]
    shape = (table.rows(), table.columns())
    corner = table.cellAt(1, 2).firstCursorPosition().block().text()
    widths = loaded.column_widths(table)
    background = table.cellAt(0, 0).format().toTableCellFormat(
        ).background().color()
    del table

    assert shape == (2, 3)
    assert corner == 'corner'
    assert widths == [item.TABLE_COLUMN_WIDTH] * 3
    assert background == QtGui.QColor(60, 140, 200)


def stacking(scene):
    """The items back to front, the way Qt stacks them."""

    mine = set(scene.items_for_save())
    return [i for i in reversed(scene.items()) if i in mine]


def test_items_sharing_a_z_keep_their_order(tmpfile, view):
    """Loading adds every image first, which reversed tied items.

    Qt stacks items with the same z by the order they reached the
    scene. A note saved behind an image came back in front of it, which
    looks like things moving about on their own.
    """

    note = BeeTextItem('behind')
    view.scene.addItem(note)
    note.setZValue(0)
    # A real image, so it comes back as a picture rather than as the
    # error item a file with no image data produces
    image = QtGui.QImage(4, 4, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(100, 100, 100))
    picture = BeePixmapItem(image, filename='bee.png')
    view.scene.addItem(picture)
    picture.setZValue(0)

    before = [i.TYPE for i in stacking(view.scene)]
    assert before == ['text', 'pixmap']

    SQLiteIO(tmpfile, view.scene, create_new=True).write()
    for item in list(view.scene.items_for_save()):
        if item.parentItem() is None:
            view.scene.removeItem(item)
    SQLiteIO(tmpfile, view.scene, readonly=True).read()
    view.scene.add_queued_items()
    view.scene.restack_as_saved()

    assert [i.TYPE for i in stacking(view.scene)] == before


def test_restacking_leaves_new_items_on_top(tmpfile, view):
    """Something added since the file was read has no id to sort by."""

    note = BeeTextItem('from the file')
    view.scene.addItem(note)
    note.setZValue(0)
    note.save_id = 1

    fresh = BeeTextItem('added just now')
    view.scene.addItem(fresh)
    fresh.setZValue(0)
    assert fresh.save_id is None

    view.scene.restack_as_saved()
    assert stacking(view.scene)[-1] is fresh
