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

import argparse
import logging
import os
import os.path

from PyQt6 import QtCore, QtGui

from beeref import constants


logger = logging.getLogger(__name__)


parser = argparse.ArgumentParser(
    description=f'{constants.APPNAME_FULL} {constants.VERSION}')
parser.add_argument(
    'filenames',
    nargs='*',
    default=None,
    help=('Bee file or images to open. '
          'If the first file is a bee file, it will be opened and all '
          'further files will be ignored. If the first argument isn\'t a '
          'bee file, all files will be treated as images and inserted as '
          'if opened with "Insert -> Images".'))
parser.add_argument(
    '--settings-dir',
    help='settings directory to use instead of default location')
parser.add_argument(
    '-l', '--loglevel',
    default='INFO',
    choices=list(logging._nameToLevel.keys()),
    help='log level for console output')
parser.add_argument(
    '--debug-boundingrects',
    default=False,
    action='store_true',
    help='draw item\'s bounding rects for debugging')
parser.add_argument(
    '--debug-shapes',
    default=False,
    action='store_true',
    help='draw item\'s mouse event shapes for debugging')
parser.add_argument(
    '--debug-handles',
    default=False,
    action='store_true',
    help='draw item\'s transform handle areas for debugging')
parser.add_argument(
    '--debug-raise-error',
    default='',
    help='immediately exit with given error message')
parser.add_argument(
    '--mcp',
    default=False,
    action='store_true',
    help=('open no window, but answer Claude about the boards over MCP, '
          'on stdin and stdout; see board_mcp.py'))


class CommandlineArgs:
    """Wrapper around argument parsing.

    Checking for unknown arguments is configurable so that it can be
    deliberately enabled from the main() function while ignored for
    other imports so that unit tests won't fail.

    This is a singleton so that arguments are only parsed once, unless
    ``with_check`` is ``True``.
    """

    _instance = None

    def __new__(cls, *args, **kwargs):
        if not cls._instance or kwargs.get('with_check'):
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, with_check=False):
        if not hasattr(self, '_args'):
            if with_check:
                self._args = parser.parse_args()
            else:
                self._args = parser.parse_known_args()[0]

    def __getattribute__(self, name):
        if name == '_args':
            return super().__getattribute__(name)
        else:
            return getattr(self._args, name)


def as_bool(value):
    """A switch as it was saved, read back as True or False.

    An .ini file keeps true and false as the words themselves, and
    bool() calls any word True, so a switch turned off would come back
    on the next time Blackboard started.
    """

    if isinstance(value, str):
        return value.strip().lower() in ('true', '1', 'yes')
    return bool(value)


class BeeSettingsEvents(QtCore.QObject):
    restore_defaults = QtCore.pyqtSignal()
    restore_keyboard_defaults = QtCore.pyqtSignal()
    # Emitted with the new colour so the view can repaint immediately
    canvas_color_changed = QtCore.pyqtSignal(str)
    # Emitted when a grid setting changes, so the view can repaint
    grid_changed = QtCore.pyqtSignal()
    # Emitted when the size pinned notes are shown at changes
    pinned_text_size_changed = QtCore.pyqtSignal()
    # Emitted when other languages are chosen for spelling
    spelling_languages_changed = QtCore.pyqtSignal()


# We want to send and receive settings events globally, not per
# BeeSettings instance. Since we can't instantiate BeeSettings
# globally on module level (because the Qt app doesn't exist yet), we
# use this events proxy
settings_events = BeeSettingsEvents()


def spelling_languages_changed(value):
    settings_events.spelling_languages_changed.emit()


class BeeSettings(QtCore.QSettings):

    FIELDS = {
        'Save/confirm_close_unsaved': {
            'default': True,
            'cast': bool,
        },
        'Items/image_storage_format': {
            'default': 'best',
            'validate': lambda x: x in ('png', 'jpg', 'best'),
        },
        'Items/arrange_gap': {
            'default': 0,
            'cast': int,
            'validate': lambda x: 0 <= x <= 200,
        },
        # The size, in points, every pinned note's words are shown at,
        # whatever they were written at; its title a step above that.
        # Larger than a note on the board starts out at: a pinned note
        # is read at a glance, from wherever the work is, and at the
        # nine points it used to be had to be made bigger every time.
        'Items/pinned_text_size': {
            'default': 14,
            'cast': int,
            'validate': lambda x: 6 <= x <= 48,
            'post_save_callback':
                lambda value: settings_events.pinned_text_size_changed.emit(),
        },
        # Words no dictionary knows underlined while a note is written
        # in, and common slips put right as they are typed; see
        # spelling.py
        'Text/check_spelling': {
            'default': True,
            'cast': as_bool,
        },
        'Text/correct_slips': {
            'default': True,
            'cast': as_bool,
        },
        # The languages words are checked in: one, and a second or none.
        # The names are those of spelling.LANGUAGES, which also leaves
        # out any it does not know.
        'Text/spelling_language': {
            'default': 'pt-PT',
            'cast': str,
            'post_save_callback': spelling_languages_changed,
        },
        'Text/second_spelling_language': {
            'default': 'en',
            'cast': str,
            'post_save_callback': spelling_languages_changed,
        },
        # A web address pasted on its own becomes the picture its page
        # offers, captioned with the address; see link_preview.py
        'Items/link_previews': {
            'default': True,
            'cast': as_bool,
        },
        'Items/arrange_default': {
            'default': 'optimal',
            'validate': lambda x: x in (
                'optimal', 'horizontal', 'vertical', 'square'),
        },
        'Items/image_allocation_limit': {
            'default': 256,
            'cast': int,
            'validate': lambda x: x >= 0,
            'post_save_callback': QtGui.QImageReader.setAllocationLimit,
        },
        'View/canvas_color': {
            'default': QtGui.QColor(
                *constants.COLORS['Scene:Canvas']).name(),
            'cast': str,
            'validate': lambda x: QtGui.QColor.isValidColorName(x),
            'post_save_callback':
                lambda value: settings_events.canvas_color_changed.emit(value),
        },
        'View/grid_color': {
            'default': '#343434',
            'cast': str,
            'validate': lambda x: QtGui.QColor.isValidColorName(x),
            'post_save_callback':
                lambda value: settings_events.grid_changed.emit(),
        },
        'View/grid_style': {
            'default': 'lines',
            'cast': str,
            'validate': lambda x: x in ('lines', 'dots'),
            'post_save_callback':
                lambda value: settings_events.grid_changed.emit(),
        },
        'View/grid_size': {
            'default': 100,
            'cast': int,
            'validate': lambda x: 5 <= x <= 1000,
            'post_save_callback':
                lambda value: settings_events.grid_changed.emit(),
        },
        # Read afresh on every frame the board moves, so a change here
        # takes effect straight away; see spacemouse.py
        'SpaceMouse/speed': {
            'default': 100,
            'cast': int,
            'validate': lambda x: 10 <= x <= 400,
        },
        'SpaceMouse/invert_pan': {
            'default': False,
            'cast': as_bool,
        },
        'SpaceMouse/invert_zoom': {
            'default': False,
            'cast': as_bool,
        },
    }

    def __init__(self):
        settings_format = QtCore.QSettings.Format.IniFormat
        settings_scope = QtCore.QSettings.Scope.UserScope
        settings_dir = self.get_settings_dir()
        if settings_dir:
            QtCore.QSettings.setPath(
                settings_format, settings_scope, settings_dir)
        super().__init__(
            settings_format,
            settings_scope,
            constants.APPNAME,
            constants.APPNAME)

    def on_startup(self):
        """Settings to be applied on application startup."""

        if os.environ.get('QT_IMAGEIO_MAXALLOC'):
            alloc = int(os.environ['QT_IMAGEIO_MAXALLOC'])
        else:
            alloc = self.valueOrDefault('Items/image_allocation_limit')
        QtGui.QImageReader.setAllocationLimit(alloc)

    def setValue(self, key, value):
        super().setValue(key, value)
        if key in self.FIELDS and 'post_save_callback' in self.FIELDS[key]:
            self.FIELDS[key]['post_save_callback'](value)

    def remove(self, key):
        super().remove(key)
        if key in self.FIELDS and 'post_save_callback' in self.FIELDS[key]:
            value = self.valueOrDefault(key)
            self.FIELDS[key]['post_save_callback'](value)

    def valueOrDefault(self, key):
        """Get the value for key, or the default value specified in FIELDS.

        This is the method to be used for configurable settings (as
        opposed to settings that BeeRef stores on its own.)

        This will validate and type cast the given value if 'cast' and
        'validate' are specified in the FIELDS entry for the given
        key. The default value will be returned if validation or type
        casting fails.
        """

        val = self.value(key)
        conf = self.FIELDS[key]
        if val is None:
            val = conf['default']
        if 'cast' in conf:
            try:
                val = conf['cast'](val)
            except (ValueError, TypeError):
                val = conf['default']
        if 'validate' in conf:
            if not conf['validate'](val):
                val = conf['default']
        return val

    def value_changed(self, key):
        """Whether the value for given key has changed from its default."""

        return self.valueOrDefault(key) != self.FIELDS[key]['default']

    # Kept here with the rest, but shown and put back with the keyboard
    # and mouse controls: a SpaceMouse is a way of moving round the board
    CONTROLS_PREFIX = 'SpaceMouse/'

    def restore_defaults(self):
        """Restore all the values specified in FILEDS to their default values
        by removing them from the settings file.

        All but the ones the Keyboard & Mouse dialog restores; see
        restore_controls_defaults.
        """

        logger.debug('Restoring settings to defaults')
        for key in self.FIELDS.keys():
            if not key.startswith(self.CONTROLS_PREFIX):
                self.remove(key)
        settings_events.restore_defaults.emit()

    def restore_controls_defaults(self):
        """Restore the settings shown among the keyboard and mouse controls.

        Tells nobody: the keyboard's own restore, which follows it, says
        so for all the controls at once.
        """

        logger.debug('Restoring SpaceMouse settings to defaults')
        for key in self.FIELDS.keys():
            if key.startswith(self.CONTROLS_PREFIX):
                self.remove(key)

    def fileName(self):
        return os.path.normpath(super().fileName())

    def get_settings_dir(self):  # pragma: no cover
        args = CommandlineArgs()
        return args.settings_dir

    def update_recent_files(self, filename):
        filename = os.path.abspath(filename)
        values = self.get_recent_files()
        if filename in values:
            values.remove(filename)
        values.insert(0, filename)

        self.beginWriteArray('RecentFiles')
        for i, filename in enumerate(values[:10]):
            self.setArrayIndex(i)
            self.setValue('path', filename)
        self.endArray()

    def get_recent_files(self, existing_only=False):
        values = []
        size = self.beginReadArray('RecentFiles')
        for i in range(size):
            self.setArrayIndex(i)
            values.append(self.value('path'))
        self.endArray()

        if existing_only:
            values = [f for f in values if os.path.exists(f)]
        return values
