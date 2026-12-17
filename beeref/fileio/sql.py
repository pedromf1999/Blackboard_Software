# This file is part of BeeRef.
#
# BeeRef is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# BeeRef is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with BeeRef.  If not, see <https://www.gnu.org/licenses/>.

"""BeeRef's native file format is using SQLite. Embedded files are
stored in an sqlar table so that they can be extracted using sqlite's
archive command line option.

For more info, see:

https://www.sqlite.org/appfileformat.html
https://www.sqlite.org/sqlar.html
"""

import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import logging
import os
import pathlib
import shutil
import sqlite3
import tempfile
import time

from PyQt6 import QtCore, QtGui

from beeref import constants, imagecache
from beeref.items import (
    BeePixmapItem, BeeErrorItem, without_pointless_alpha)
from beeref.scene import BeeGraphicsScene
from .errors import BeeFileIOError, IMG_LOADING_ERROR_MSG
from .schema import (SCHEMA, USER_VERSION, MIGRATIONS, APPLICATION_ID,
                     META_TABLE, META_VERSION_KEY,
                     META_THUMBNAIL_KEY, META_LEGEND_KEY, META_PINS_TAB_KEY,
                     META_SAVE_MARK_KEY, META_SHEETS_KEY, ITEM_SHEETS_TABLE,
                     META_STAMP_WORDS_KEY)


logger = logging.getLogger(__name__)


def is_bee_file(path):
    """Check whether the file at the given path is one of ours.

    Files saved by BeeRef count too, so older boards still open.
    """

    return os.path.splitext(path)[1].lower() in constants.FILE_EXTS


def version_as_numbers(version):
    """Turn a version like '3.10' into (3, 10) so it can be compared.

    Returns None for anything not purely numeric, so an unexpected
    version string is simply not compared rather than guessed at.
    """

    try:
        return tuple(int(part) for part in version.split('.'))
    except (AttributeError, ValueError):
        return None


def handle_sqlite_errors(func):
    def wrapper(self, *args, **kwargs):
        try:
            func(self, *args, **kwargs)
        except Exception as e:
            logger.exception(f'Error while reading/writing {self.filename}')
            try:
                # Try to roll back transaction if there is any
                if (hasattr(self, '_connection')
                        and self._connection.in_transaction):
                    self.ex('ROLLBACK')
                    logger.debug('Transaction rolled back')
            except sqlite3.Error:
                pass
            self._close_connection()
            if self.worker:
                self.worker.finished.emit(self.filename, [str(e)])
            else:
                raise BeeFileIOError(msg=str(e), filename=self.filename) from e

    return wrapper


class SQLiteIO:

    def __init__(self, filename, scene, create_new=False, readonly=False,
                 worker=None, thumbnail=None, legend=None, mark=None,
                 book=None):
        # The first page's scene, with a ``book`` of the board's pages;
        # see beeref/sheets.py. Without one, this scene is all there is.
        self.scene = scene
        self.book = book
        # Which page each item read goes to, by its id
        self.item_sheets = {}
        self.thumbnail = thumbnail
        self.legend = legend
        # Left in the file by this save; see fileio/ondisk.py
        self.mark = mark
        self.create_new = create_new
        self.filename = filename
        self.readonly = readonly
        self.worker = worker
        self.retry = False

    def __del__(self):
        self._close_connection()

    def scenes(self):
        """Every scene that goes into the file."""

        if self.book is not None:
            return [sheet.scene for sheet in self.book]
        return [self.scene]

    def _close_connection(self):
        if hasattr(self, '_connection'):
            self._connection.close()
            delattr(self, '_connection')
        if hasattr(self, '_cursor'):
            delattr(self, '_cursor')
        if hasattr(self, '_tmpdir'):
            self._tmpdir.cleanup()
            delattr(self, '_tmpdir')

    def _establish_connection(self):
        if (self.create_new
                and not self.readonly
                and os.path.exists(self.filename)):
            os.remove(self.filename)

        if self.create_new:
            for scene in self.scenes():
                scene.clear_save_ids()

        uri = pathlib.Path(self.filename).resolve().as_uri()
        if self.readonly:
            uri = f'{uri}?mode=rw'
        self._connection = sqlite3.connect(uri, uri=True)
        self._cursor = self.connection.cursor()
        if not self.create_new:
            try:
                self._migrate()
            except Exception:
                # Updating a file failed; try creating it from scratch instead
                logger.exception('Error migrating bee file')
                self.create_new = True
                self._establish_connection()

    def _migrate(self):
        """Migrate database if necessary."""

        version = self.fetchone('PRAGMA user_version')[0]
        logger.debug(f'Found bee file version: {version}')
        if version >= USER_VERSION:
            logger.debug('Version ok; no migrations necessary')
            return

        if self.readonly:
            try:
                # See whether file is writable so we can migrate it directly
                self.ex('PRAGMA application_id=%s' % APPLICATION_ID)
            except sqlite3.Error:
                logger.debug('File not writable; use temporary copy instead')
                self._connection.close()
                self._tmpdir = tempfile.TemporaryDirectory(
                    prefix=constants.APPNAME)
                tmpname = os.path.join(
                    self._tmpdir.name, f'mig{constants.FILE_EXT}')
                shutil.copyfile(self.filename, tmpname)
                self._connection = sqlite3.connect(tmpname)
                self._cursor = self.connection.cursor()

        self.ex('BEGIN TRANSACTION')
        for i in range(version, USER_VERSION):
            logger.debug(f'Migrating from version {i} to {i + 1}...')
            for migration in MIGRATIONS[i + 1]:
                self.ex(migration)
        self.write_meta()
        self.connection.commit()
        logger.debug('Migration finished')

    @property
    def connection(self):
        if not hasattr(self, '_connection'):
            self._establish_connection()
        return self._connection

    @property
    def cursor(self):
        if not hasattr(self, '_cursor'):
            self._establish_connection()
        return self._cursor

    def ex(self, *args, **kwargs):
        return self.cursor.execute(*args, **kwargs)

    def exmany(self, *args, **kwargs):
        return self.cursor.executemany(*args, **kwargs)

    def fetchone(self, *args, **kwargs):
        self.ex(*args, **kwargs)
        return self.cursor.fetchone()

    def fetchall(self, *args, **kwargs):
        self.ex(*args, **kwargs)
        return self.cursor.fetchall()

    def write_meta(self):
        self.ex('PRAGMA application_id=%s' % APPLICATION_ID)
        self.ex('PRAGMA user_version=%s' % USER_VERSION)
        self.ex('PRAGMA foreign_keys=ON')

    def write_blackboard_meta(self):
        """Record which version wrote this file, and what it looked like."""

        self.ex(META_TABLE)
        self.ex('INSERT OR REPLACE INTO blackboard_meta (key, value) '
                'VALUES (?, ?)', (META_VERSION_KEY, constants.VERSION))
        if self.thumbnail:
            self.ex(
                'INSERT OR REPLACE INTO blackboard_meta (key, value) '
                'VALUES (?, ?)',
                (META_THUMBNAIL_KEY,
                 base64.b64encode(self.thumbnail).decode('ascii')))
        # Written even when empty, so that clearing the legend of a
        # board that had one is saved rather than silently ignored
        if self.legend is not None:
            self.ex(
                'INSERT OR REPLACE INTO blackboard_meta (key, value) '
                'VALUES (?, ?)',
                (META_LEGEND_KEY, json.dumps(self.legend)))
        pins_tab = getattr(self.scene, 'pins_tab', None)
        if pins_tab is not None:
            self.ex(
                'INSERT OR REPLACE INTO blackboard_meta (key, value) '
                'VALUES (?, ?)',
                (META_PINS_TAB_KEY, json.dumps(pins_tab)))
        if self.mark:
            self.ex(
                'INSERT OR REPLACE INTO blackboard_meta (key, value) '
                'VALUES (?, ?)',
                (META_SAVE_MARK_KEY, self.mark))
        if self.book is not None:
            # Taken out once none are left, so that removing the last
            # one is saved too
            words = self.book.stamp_words
            if words:
                self.ex(
                    'INSERT OR REPLACE INTO blackboard_meta (key, value) '
                    'VALUES (?, ?)',
                    (META_STAMP_WORDS_KEY, json.dumps(words)))
            else:
                self.ex('DELETE FROM blackboard_meta WHERE key=?',
                        (META_STAMP_WORDS_KEY,))
            sheets = self.book.to_save()
            if sheets is None:
                self.ex('DELETE FROM blackboard_meta WHERE key=?',
                        (META_SHEETS_KEY,))
            else:
                self.ex(
                    'INSERT OR REPLACE INTO blackboard_meta (key, value) '
                    'VALUES (?, ?)',
                    (META_SHEETS_KEY, json.dumps(sheets)))

    def write_item_sheets(self):
        """Note which page each item is on, once they all have an id."""

        if self.book is None:
            return
        if self.book.is_plain():
            self.ex('DROP TABLE IF EXISTS blackboard_item_sheets')
            return
        self.ex(ITEM_SHEETS_TABLE)
        self.ex('DELETE FROM blackboard_item_sheets')
        for sheet in self.book.sheets[1:]:
            ids = [item.save_id for item in sheet.scene.items_for_save()]
            ids += [item.original_save_id for item
                    in sheet.scene.items_by_type(BeeErrorItem.TYPE)]
            self.cursor.executemany(
                'INSERT OR REPLACE INTO blackboard_item_sheets '
                '(item_id, sheet_id) VALUES (?, ?)',
                [(item_id, sheet.id) for item_id in ids
                 if item_id is not None])

    def read_item_sheets(self):
        table = self.fetchone(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='blackboard_item_sheets'")
        if not table:
            return {}
        return dict(self.fetchall(
            'SELECT item_id, sheet_id FROM blackboard_item_sheets'))

    def read_sheets(self):
        """What the file says about its pages, or None if nothing.

        Anything not understood is left out, so that whatever else is
        wrong with it the board can be opened. Its first page is always
        there: it is where the items not marked as elsewhere go.
        """

        table = self.fetchone(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='blackboard_meta'")
        if not table:
            return None
        row = self.fetchone(
            'SELECT value FROM blackboard_meta WHERE key=?',
            (META_SHEETS_KEY,))
        if not row or not row[0]:
            return None
        try:
            saved = json.loads(row[0])
            entries = saved['sheets']
        except (ValueError, TypeError, KeyError):
            logger.debug(f'Unreadable pages in {self.filename}')
            return None
        sheets = []
        seen = set()
        for entry in entries if isinstance(entries, list) else []:
            if (not isinstance(entry, dict)
                    or not isinstance(entry.get('id'), int)
                    or entry['id'] in seen):
                continue
            seen.add(entry['id'])
            color = entry.get('color')
            valid = (isinstance(color, list) and len(color) == 4
                     and all(isinstance(c, int) for c in color))
            sheets.append({
                'id': entry['id'],
                'name': str(entry.get('name') or f'Page {len(sheets) + 1}'),
                'color': tuple(color) if valid else None,
                'legend': self.legend_from(entry.get('legend')),
                'pins_tab': self.pins_tab_from(
                    entry.get('pins_tab'),
                    copy.deepcopy(BeeGraphicsScene.PINS_TAB)),
            })
        if not sheets:
            return None
        return {'current': saved.get('current'), 'sheets': sheets}

    def read_thumbnail(self):
        """The picture of the board saved with it, or None."""

        table = self.fetchone(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='blackboard_meta'")
        if not table:
            return None
        row = self.fetchone(
            'SELECT value FROM blackboard_meta WHERE key=?',
            (META_THUMBNAIL_KEY,))
        if not row or not row[0]:
            return None
        try:
            return base64.b64decode(row[0])
        except (ValueError, TypeError):
            logger.debug(f'Unreadable thumbnail in {self.filename}')
            return None

    def read_stamp_words(self):
        """The words kept for text stamps, or none.

        Only words, each once: anything else is left out, so that the
        board still opens whatever is wrong with the list.
        """

        table = self.fetchone(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='blackboard_meta'")
        if not table:
            return []
        row = self.fetchone(
            'SELECT value FROM blackboard_meta WHERE key=?',
            (META_STAMP_WORDS_KEY,))
        if not row or not row[0]:
            return []
        try:
            saved = json.loads(row[0])
        except ValueError:
            logger.debug(f'Unreadable stamp words in {self.filename}')
            return []
        words = []
        for word in saved if isinstance(saved, list) else []:
            if isinstance(word, str) and word.strip() and word not in words:
                words.append(word)
        return words

    def read_legend(self):
        """The legend saved with the board, or an empty one."""

        table = self.fetchone(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='blackboard_meta'")
        if not table:
            return []
        row = self.fetchone(
            'SELECT value FROM blackboard_meta WHERE key=?',
            (META_LEGEND_KEY,))
        if not row or not row[0]:
            return []
        try:
            rows = json.loads(row[0])
        except ValueError:
            logger.debug(f'Unreadable legend in {self.filename}')
            return []
        return self.legend_from(rows)

    @staticmethod
    def legend_from(rows):
        if not isinstance(rows, list):
            return []
        return [{'color': tuple(entry.get('color') or (255, 255, 255, 255)),
                 'text': str(entry.get('text', ''))}
                for entry in rows if isinstance(entry, dict)]

    def read_pins_tab(self, default):
        """Where the tab of pinned notes was, or ``default`` if nowhere.

        Anything missing or not understood is taken from the default,
        so a board saved before there was a tab, or by a later version
        with more to say, still opens with one in a sensible place.
        """

        state = copy.deepcopy(default)
        table = self.fetchone(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='blackboard_meta'")
        if not table:
            return state
        row = self.fetchone(
            'SELECT value FROM blackboard_meta WHERE key=?',
            (META_PINS_TAB_KEY,))
        if not row or not row[0]:
            return state
        try:
            saved = json.loads(row[0])
        except ValueError:
            logger.debug(f'Unreadable pins tab in {self.filename}')
            return state
        return self.pins_tab_from(saved, state)

    @staticmethod
    def pins_tab_from(saved, state):
        if not isinstance(saved, dict):
            return state
        for key in ('corner', 'offset'):
            value = saved.get(key)
            if (isinstance(value, list) and len(value) == 2
                    and all(isinstance(v, (int, float)) for v in value)):
                state[key] = list(value)
        state['minimized'] = bool(saved.get('minimized', False))
        return state

    def saved_by_version(self):
        """The version that last wrote this file, or None.

        Files written by BeeRef, or by Blackboard before this was
        recorded, simply have no such entry.
        """

        table = self.fetchone(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='blackboard_meta'")
        if not table:
            return None
        row = self.fetchone(
            'SELECT value FROM blackboard_meta WHERE key=?',
            (META_VERSION_KEY,))
        return row[0] if row else None

    def warn_if_written_by_newer(self):
        """Log a warning if a later version of Blackboard wrote this file.

        Opening is still safe: item types this version does not know are
        shown as error items and left untouched when saving. The board
        will not look the way it did when it was saved, though, and that
        is worth saying out loud.
        """

        written_by = self.saved_by_version()
        if not written_by:
            return
        theirs = version_as_numbers(written_by)
        ours = version_as_numbers(constants.VERSION)
        if theirs and ours and theirs > ours:
            logger.warning(
                f'{self.filename} was saved by {constants.APPNAME} '
                f'{written_by}, which is newer than this version '
                f'({constants.VERSION}). Items this version does not know '
                'are shown as errors, and kept as they are when saving.')

    def create_schema_on_new(self):
        if self.create_new:
            self.write_meta()
            for schema in SCHEMA:
                self.ex(schema)

    IMAGE_ROWS = ('SELECT items.id, type, x, y, z, scale, rotation, flip, '
                  'items.data, sqlar.data '
                  'FROM sqlar JOIN items on sqlar.item_id = items.id')

    # Avoid OUTER JOIN for performance reasons; fetch the items
    # without image data separately instead.
    #
    # Everything without image data is fetched, whatever its type. This
    # used to list the known types instead, which lost items twice over
    # when a file written by a newer version was opened: the unknown
    # rows were never read, and the next save then deleted them as
    # items that no longer existed. Reading them means the scene turns
    # them into visible error items, and error items are preserved on
    # save. Adding a new item type no longer needs a change here.
    OTHER_ROWS = ('SELECT items.id, type, x, y, z, scale, rotation, flip, '
                  ' items.data, null as data '
                  'FROM items '
                  'WHERE items.id NOT IN (SELECT item_id FROM sqlar)')

    # How many items to hand over before pausing for the main thread.
    # The pause used to come after every single item, and a pause is far
    # more expensive than it looks: Windows rounds any sleep up to the
    # system timer granularity, so asking for ten milliseconds actually
    # costs about fifteen. On a five hundred image board that was the
    # best part of eight seconds spent doing nothing. Sleeping less
    # often is the only lever that works -- sleeping for less time does
    # nothing at all, since the granularity is the same either way.
    ITEMS_PER_PAUSE = 10
    # And Python's own sleep, which since 3.11 keeps to what is asked on
    # Windows too, rather than Qt's: a pause of a couple of milliseconds
    # is enough for the window to take what has been read, where Qt's
    # pause of ten came to sixteen, a second in all on the real board.
    PAUSE_SECONDS = 0.002
    # How many pictures' small copies are opened side by side as a board
    # is read: four took the real board's from 1.3 seconds to 0.35. At
    # most, and always one core short of the computer's, which is left
    # to the window.
    OPENERS = 4

    def count_rows(self):
        """How many items the file holds, without reading any of them."""

        return self.fetchone(
            f'SELECT (SELECT COUNT(*) FROM ({self.IMAGE_ROWS})) '
            f'+ (SELECT COUNT(*) FROM ({self.OTHER_ROWS}))')[0]

    def iter_rows(self):
        """Yield the item rows one at a time.

        Reading them all up front meant every image in the file sat in
        memory at once, which on a multi-gigabyte board is enough to
        push the machine into swapping. Streaming costs no more time --
        the database reads the same bytes either way -- and never holds
        more than one image.

        Each query gets its own cursor, since the shared one would be
        rebound by the second query while the first is still being read.
        """

        for query in (self.IMAGE_ROWS, self.OTHER_ROWS):
            cursor = self.connection.cursor()
            cursor.execute(query)
            yield from cursor

    @handle_sqlite_errors
    def read(self):
        self.warn_if_written_by_newer()
        # Only the list, not the panel showing it: this runs on the
        # loading thread, where Qt quietly refuses to put new widgets
        # into a window. The view builds the panel once loading is done.
        self.scene.legend = self.read_legend()
        if hasattr(self.scene, 'PINS_TAB'):
            self.scene.pins_tab = self.read_pins_tab(self.scene.PINS_TAB)
        if self.book is not None:
            self.item_sheets = self.read_item_sheets()
            # Plain words: fine to hand over from the loading thread
            self.book.stamp_words = self.read_stamp_words()
        if self.worker:
            self.worker.begin_processing.emit(self.count_rows())

        openers = max(1, min(self.OPENERS,
                             QtCore.QThread.idealThreadCount() - 1))
        with ThreadPoolExecutor(openers) as pool:
            # The rows a little ahead of the one being added, each with
            # its picture's small copy on the way
            ahead = deque()
            for i, row in enumerate(self.iter_rows()):
                small = None
                if row[1] == 'pixmap' and row[9] is not None:
                    small = pool.submit(imagecache.small_copy, row[9])
                ahead.append((i, row, small))
                if len(ahead) > 2 * openers:
                    if not self.add_row(*ahead.popleft()):
                        return
            while ahead:
                if not self.add_row(*ahead.popleft()):
                    return
        if self.worker:
            self.worker.finished.emit(self.filename, [])

    def add_row(self, i, row, small):
        """Make the item a row describes, and hand it to the board.

        Says whether to go on: not once reading has been cancelled.
        """

        data = {
            'save_id': row[0],
            'type': row[1],
            'x': row[2],
            'y': row[3],
            'z': row[4],
            'scale': row[5],
            'rotation': row[6],
            'flip': row[7],
            'data': json.loads(row[8]),
        }

        if data['type'] == 'pixmap':
            if row[9] is None:
                # An image item with no matching row in the archive.
                # Only reachable now that items are fetched by absence
                # of image data rather than by type; show it as an
                # error instead of handing None to the image loader.
                data['data']['text'] = (
                    'Image data is missing from this file.\n'
                    + IMG_LOADING_ERROR_MSG)
                data['type'] = BeeErrorItem.TYPE
            else:
                # Kept compressed, as stored here: only a small copy
                # is opened now, and the rest as it is looked at
                item = BeePixmapItem(QtGui.QImage())
                item.pixmap_from_bytes(row[9], small=small.result())
                if item.is_null():
                    item = data['data']['text'] = (
                        f'Image could not be loaded: {item.filename}\n'
                        + IMG_LOADING_ERROR_MSG)
                    data['type'] = BeeErrorItem.TYPE
                data['item'] = item

        self.scene_of(row[0]).add_item_later(data)

        if self.worker:
            logger.trace(f'Emit progress: {i}')
            self.worker.progress.emit(i)
            if self.worker.canceled:
                self.worker.finished.emit('', [])
                return False
            # Give main thread time to process items:
            if (i + 1) % self.ITEMS_PER_PAUSE == 0:
                time.sleep(self.PAUSE_SECONDS)
        return True

    def scene_of(self, item_id):
        """The scene of the page an item is on."""

        sheet_id = self.item_sheets.get(item_id)
        if sheet_id is not None and self.book is not None:
            sheet = self.book.by_id(sheet_id)
            if sheet is not None:
                return sheet.scene
        return self.scene

    @handle_sqlite_errors
    def write(self):
        if self.readonly:
            raise sqlite3.OperationalError(
                'Attempt to write to a readonly database')
        try:
            self.create_schema_on_new()
            self.write_data()
        except Exception:
            if self.retry:
                # Trying to recover failed
                raise
            else:
                self.retry = True
                # Try creating file from scratch and save again
                logger.exception(
                    f'Updating to existing file {self.filename} failed')
                self.create_new = True
                self._close_connection()
                self.write()

    def write_data(self):
        self.write_blackboard_meta()
        to_delete = {row[0] for row in self.fetchall('SELECT id from ITEMS')}
        # We don't want to touch existing items that are displayed as errors:
        keep = {item.original_save_id for scene in self.scenes()
                for item in scene.items_by_type(BeeErrorItem.TYPE)}
        logger.debug(f'Not saving error items: {keep}')
        to_delete = to_delete - keep

        to_save = [item for scene in self.scenes()
                   for item in scene.items_for_save()]
        if self.worker:
            self.worker.begin_processing.emit(len(to_save))
        for i, item in enumerate(to_save):
            logger.debug(f'Saving {item} with id {item.save_id}')
            if item.save_id:
                self.update_item(item)
                to_delete.remove(item.save_id)
            else:
                self.insert_item(item)
            if self.worker:
                # One-based: emitting the index left the bar one item short
                # of full, so it sat at 99% for everything that happens
                # after this loop -- deleting, committing, vacuuming -- and
                # looked like a hang at the very end of every save.
                self.worker.progress.emit(i + 1)
                if self.worker.canceled:
                    break
        self.delete_items(to_delete)
        self.write_item_sheets()
        # Everything above is one transaction, committed here. Committing
        # per item makes saving a large file needlessly slow.
        self.connection.commit()

        # Deleted rows leave free space in the file, which SQLite hands
        # back out to whatever is written next. Returning it to the disk
        # means rewriting the file from scratch, and that was done here
        # on every save that removed anything: deleting one image from a
        # big board turned a save that took a moment into one that took
        # the better part of a minute. Compacting is its own command now.

        if self.worker:
            self.worker.finished.emit(self.filename, [])

    def shrink_images(self):
        """Store again, as photographs, the pictures kept losslessly.

        A screenshot arrives with an alpha channel whether or not
        anything in it is see-through, and that alone had it kept as
        PNG. Boards written before that was noticed are full of them.
        Pictures that really are cut out are left alone, and so is
        anything already stored as a photograph. A picture keeps its
        size in pixels; only how it is stored changes.

        Lossy and not undoable, which is why it is asked for rather
        than done while saving. Part of compact(), which handles its
        errors; how much was saved is logged, since the caller can see
        the file's size for itself.
        """

        if self.readonly:
            raise sqlite3.OperationalError(
                'Attempt to write to a readonly database')

        rows = self.fetchall('SELECT item_id, name, sz FROM sqlar')
        if self.worker:
            self.worker.begin_processing.emit(len(rows))

        saved = 0
        for i, (item_id, name, size) in enumerate(rows):
            saved += self.shrink_one_image(item_id, name, size)
            if self.worker:
                self.worker.progress.emit(i + 1)
                if self.worker.canceled:
                    break
        self.connection.commit()
        logger.info(f'Shrinking images saved {saved} bytes')

    def shrink_one_image(self, item_id, name, size):
        """Store one picture as a photograph, if that is worth doing."""

        row = self.fetchone(
            'SELECT data FROM sqlar WHERE item_id=?', (item_id,))
        if not row:
            return 0
        if imagecache.is_pdf(row[0]):
            # A PDF is kept whole, every page of it; Qt would read its
            # first page as a picture, and that is all that would be kept
            return 0
        image = QtGui.QImage()
        if not image.loadFromData(row[0]):
            logger.debug(f'Could not read image {name}')
            return 0

        flat = without_pointless_alpha(image)
        if flat is image:
            # Either it uses its transparency or it never had any
            return 0

        barray = QtCore.QByteArray()
        buffer = QtCore.QBuffer(barray)
        buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
        if not flat.save(buffer, 'JPG', quality=90):
            logger.debug(f'Could not write image {name}')
            return 0
        data = barray.data()
        if len(data) >= size:
            # No sense trading quality for nothing
            return 0

        self.ex('UPDATE sqlar SET name=?, sz=?, data=? WHERE item_id=?',
                (f'{pathlib.Path(name).stem}.jpg', len(data), data, item_id))
        return size - len(data)

    def vacuum(self):
        """Rewrite the file without the space deleted items left behind.

        Slow -- the whole file is written again -- so this is asked for
        rather than done as part of saving.
        """

        if self.readonly:
            raise sqlite3.OperationalError(
                'Attempt to write to a readonly database')
        if self.worker:
            self.worker.begin_processing.emit(0)
        logger.debug(f'Compacting {self.filename}')
        self.ex('VACUUM')
        self.connection.commit()

    @handle_sqlite_errors
    def compact(self):
        """Make the file as small as it will go.

        The pictures kept losslessly for no reason are stored as
        photographs, then the whole file is written again without the
        space that frees. One step rather than two in a row, so an error
        in the first stops the second and is reported once.
        """

        self.shrink_images()
        self.vacuum()
        if self.worker:
            self.worker.finished.emit(self.filename, [])

    def lossless_image_count(self):
        """How many pictures are stored as PNG, going by their names.

        A picture is stored under a name ending in its format, so this
        needs no picture read, even on a board of several gigabytes.
        """

        return self.fetchone(
            "SELECT COUNT(*) FROM sqlar WHERE name LIKE '%.png'")[0]

    def delete_items(self, to_delete):
        to_delete = [(pk,) for pk in to_delete]
        self.exmany('DELETE FROM items WHERE id=?', to_delete)
        self.exmany('DELETE FROM sqlar WHERE item_id=?', to_delete)

    def insert_item(self, item):
        self.ex(
            'INSERT INTO items (type, x, y, z, scale, rotation, flip, '
            'data) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
            (item.TYPE, item.pos().x(), item.pos().y(), item.zValue(),
             item.scale(), item.rotation(), item.flip(),
             json.dumps(item.get_save_data())))
        item.save_id = self.cursor.lastrowid

        if hasattr(item, 'pixmap_to_bytes'):
            pixmap, imgformat = item.pixmap_to_bytes()
            name = item.get_filename_for_export(imgformat)
            self.ex(
                'INSERT INTO sqlar (item_id, name, mode, sz, data) '
                'VALUES (?, ?, ?, ?, ?)',
                (item.save_id, name, 0o644, len(pixmap), pixmap))
            # A picture that was open until now -- pasted, say -- is
            # kept as it has been stored from here on, and let go of
            item.stored_as(pixmap, imgformat)

    def update_item(self, item):
        """Update item data.

        We only update the item data, not the pixmap data, as pixmap
        data never changes and is also time-consuming to save.
        """
        self.ex(
            'UPDATE items SET x=?, y=?, z=?, scale=?, rotation=?, flip=?, '
            'data=? '
            'WHERE id=?',
            (item.pos().x(), item.pos().y(), item.zValue(), item.scale(),
             item.rotation(), item.flip(),
             json.dumps(item.get_save_data()),
             item.save_id))
