#!/usr/bin/env python3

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

from functools import partial
import logging
import os
import platform
import signal
import sys
import traceback

from PyQt6 import QtCore, QtGui, QtWidgets

from beeref import constants, spacemouse
from beeref.assets import BeeAssets
from beeref.config import CommandlineArgs, BeeSettings, logfile_name
from beeref.utils import create_palette_from_dict
from beeref.view import BeeGraphicsView

logger = logging.getLogger(__name__)


class BeeRefApplication(QtWidgets.QApplication):

    def event(self, event):
        if event.type() == QtCore.QEvent.Type.FileOpen:
            for widget in self.topLevelWidgets():
                if isinstance(widget, BeeRefMainWindow):
                    widget.view.open_from_outside(event.file())
                    return True
            return False
        else:
            return super().event(event)


class BeeRefMainWindow(QtWidgets.QMainWindow):

    def __init__(self, app):
        super().__init__()
        app.setOrganizationName(constants.APPNAME)
        app.setApplicationName(constants.APPNAME)
        self.setWindowIcon(BeeAssets().logo)
        self.view = BeeGraphicsView(app, self)
        default_window_size = QtCore.QSize(500, 300)
        geom = self.view.settings.value('MainWindow/geometry')
        if geom is None:
            self.resize(default_window_size)
        else:
            if not self.restoreGeometry(geom):
                self.resize(default_window_size)
        self.setCentralWidget(self.view)
        # The errors already told about, and the warning on screen
        self.errors_told = set()
        self.error_box = None
        self.show()

    def tell_about_error(self, exc_type, exc, tb):
        """Say that something went wrong, and keep going.

        An error nobody caught used to close the application, with
        whatever was not saved; a small one, in a double-click, did
        that for months before its cause was found. Now it is told,
        and the board stays open. Told once per error: one that comes
        back, as one in drawing does on every frame, is only logged.
        And never two warnings at once.
        """

        frames = traceback.extract_tb(tb)
        place = (frames[-1].filename, frames[-1].lineno) if frames else None
        key = (exc_type.__name__, place)
        if key in self.errors_told or self.error_box is not None:
            return
        self.errors_told.add(key)
        box = QtWidgets.QMessageBox(
            QtWidgets.QMessageBox.Icon.Warning, 'Something went wrong',
            'Blackboard ran into an error, and carried on instead of '
            'closing. What you were doing just then may not have '
            'finished: check it, or undo it (Ctrl+Z).',
            QtWidgets.QMessageBox.StandardButton.Ok, self)
        box.setInformativeText(
            f'{exc_type.__name__}: {exc}\n\n'
            'It is also kept in the Help menu, Show Debug Log.')
        box.setDetailedText(
            ''.join(traceback.format_exception(exc_type, exc, tb)))
        # Left open while working, if wanted
        box.setWindowModality(QtCore.Qt.WindowModality.NonModal)
        box.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
        box.finished.connect(self.on_error_box_closed)
        self.error_box = box
        box.show()

    def on_error_box_closed(self):
        self.error_box = None

    def closeEvent(self, event):
        # Closing by the window's own button asked nothing and threw
        # the board away; only File -> Quit ever stopped to ask
        if not self.view.get_confirmation_unsaved_changes(
                'This board has changes that are not saved. '
                'Save them before closing?'):
            event.ignore()
            return
        geom = self.saveGeometry()
        self.view.settings.setValue('MainWindow/geometry', geom)
        event.accept()

    def __del__(self):
        del self.view


def safe_timer(timeout, func, *args, **kwargs):
    """Create a timer that is safe against garbage collection and
    overlapping calls.
    See: http://ralsina.me/weblog/posts/BB974.html
    """
    def timer_event():
        try:
            func(*args, **kwargs)
        finally:
            QtCore.QTimer.singleShot(timeout, timer_event)
    QtCore.QTimer.singleShot(timeout, timer_event)


def handle_sigint(signum, frame):
    logger.info('Received interrupt. Exiting...')
    QtWidgets.QApplication.quit()


def handle_uncaught_exception(exc_type, exc, tb):
    logger.critical('Unhandled exception', exc_info=(exc_type, exc, tb))
    window = None
    if QtWidgets.QApplication.instance() is not None:
        window = next((widget for widget
                       in QtWidgets.QApplication.topLevelWidgets()
                       if isinstance(widget, BeeRefMainWindow)
                       and widget.isVisible()), None)
    if window is None:
        # Nothing on screen yet to go on working in
        QtWidgets.QApplication.quit()
        return
    # Once what went wrong is over: a warning opened in the middle of it
    # would run inside it, a mouse press still half handled
    QtCore.QTimer.singleShot(
        0, partial(window.tell_about_error, exc_type, exc, tb))


sys.excepthook = handle_uncaught_exception


def measure_text_as_windows_does():
    """Give a size in points the height it has on Windows.

    A Mac counts 72 points to the inch where Windows counts 96, so a
    note written at 9 points came out three quarters the size on a Mac,
    in a box as wide as ever: the same board, with every line of every
    note breaking somewhere else. Has to be said before the application
    exists.

    Told 96 alone, Qt takes a Mac's screen for one that wants everything
    a third bigger, and makes it so, the boxes along with the words. So
    it is also told not to size things by what the screen says; a Mac
    sees to its sharper screens by itself, without Qt's help.
    """

    if sys.platform == 'darwin':
        os.environ.setdefault('QT_FONT_DPI', '96')
        os.environ.setdefault('QT_ENABLE_HIGHDPI_SCALING', '0')


def use_the_note_font(app):
    """Where the font notes are written in is not installed, write the
    interface in its stand-in as well, at the size it has on Windows.

    New notes take the interface font, and its name is what a board
    keeps: a note written on a Mac has to name the font of Windows, or
    it would be the one to look different there. The bars and panels
    were laid out round this font at this size, too.
    """

    assets = BeeAssets()
    if assets.note_font_stands_in:
        app.setFont(QtGui.QFont(assets.NOTE_FONT, assets.NOTE_FONT_SIZE))


def main():
    logger.info(f'Starting {constants.APPNAME} version {constants.VERSION}')
    logger.debug('System: %s', ' '.join(platform.uname()))
    logger.debug('Python: %s', platform.python_version())
    logger.debug('LD_LIBRARY_PATH: %s', os.environ.get('LD_LIBRARY_PATH'))
    settings = BeeSettings()
    logger.info(f'Using settings: {settings.fileName()}')
    logger.info(f'Logging to: {logfile_name()}')
    settings.on_startup()
    args = CommandlineArgs(with_check=True)  # Force checking
    assert not args.debug_raise_error, args.debug_raise_error
    if args.mcp:
        # Claude asking about boards: no window, and nothing written to
        # stdout but the replies -- the log goes to stderr and its file
        from beeref import board_mcp
        board_mcp.serve()
        return

    os.environ["QT_DEBUG_PLUGINS"] = "1"
    measure_text_as_windows_does()
    app = BeeRefApplication(sys.argv)
    # The platform's own style paints parts of the interface with the
    # system's colours, so a light Windows theme would show through.
    # Fusion follows the palette everywhere, keeping the interface dark.
    app.setStyle('Fusion')
    palette = create_palette_from_dict(constants.COLORS)
    app.setPalette(palette)

    # Register the bundled font, which text items on the canvas use.
    # The interface keeps the system font: it is hinted for small sizes,
    # so menus and panels stay crisp.
    logger.info(f'Canvas font: {BeeAssets().font_family}')
    use_the_note_font(app)
    bee = BeeRefMainWindow(app)  # NOQA:F841
    # Here rather than in the window, so the test suite's many windows
    # do not each start listening. Kept on the window: the reader stops
    # hearing the device once nothing holds on to it.
    bee.spacemouse = spacemouse.start(bee)

    signal.signal(signal.SIGINT, handle_sigint)
    # Repeatedly run python-noop to give the interpreter time to
    # handle signals
    safe_timer(50, lambda: None)

    app.exec()
    del bee
    del app
    logger.debug('BeeRef closed')
    QtCore.qInstallMessageHandler(None)


if __name__ == '__main__':
    main()  # pragma: no cover
