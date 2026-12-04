"""Pictures copied in a folder and pasted come in as pictures, as the
same files dropped do, rather than as a note of their paths."""

import os
import shutil
from unittest.mock import patch

from PyQt6 import QtCore, QtGui, QtWidgets


class Clipboard:
    """The clipboard, made up: the computer's own is left alone."""

    def __init__(self, mimedata):
        self.mimedata = mimedata

    def mimeData(self, mode=None):
        return self.mimedata

    def text(self, mode=None):
        return self.mimedata.text()

    def image(self, mode=None):
        return QtGui.QImage()


def copied_in_a_folder(*paths):
    """What a folder's Copy hands over: the files, and their paths as
    words."""

    mimedata = QtCore.QMimeData()
    mimedata.setUrls([QtCore.QUrl.fromLocalFile(path) for path in paths])
    mimedata.setText('\r\n'.join(paths))
    return mimedata


def paste(view, mimedata):
    with patch.object(QtWidgets.QApplication, 'clipboard',
                      return_value=Clipboard(mimedata)):
        with patch.object(view, 'paste_position',
                          return_value=QtCore.QPointF(30, 40)):
            view.on_action_paste()


def test_pictures_copied_in_a_folder_come_in_as_pictures(
        view, imgfilename3x3, tmpdir):
    second = str(tmpdir.join('second.png'))
    shutil.copy(imgfilename3x3, second)
    with patch.object(view, 'do_insert_images') as inserted, \
            patch.object(view, 'paste_text') as written:
        paste(view, copied_in_a_folder(imgfilename3x3, second))

    written.assert_not_called()
    inserted.assert_called_once()
    sources, pos = inserted.call_args.args
    try:
        assert [path for path, _ in sources] == [
            os.path.normpath(imgfilename3x3), os.path.normpath(second)]
        # Held open, as dropped files are
        assert not any(held.closed for _, held in sources)
    finally:
        for _, held in sources:
            held.close()
    assert view.mapToScene(pos) == view.mapToScene(
        view.mapFromScene(QtCore.QPointF(30, 40)))


def test_they_are_read_and_put_on_the_board(view, imgfilename3x3, qapp):
    paste(view, copied_in_a_folder(imgfilename3x3))
    view.worker.wait()
    qapp.processEvents()

    pictures = [item for item in view.scene.items()
                if getattr(item, 'TYPE', None) == 'pixmap']
    assert len(pictures) == 1
    assert not [item for item in view.scene.items()
                if getattr(item, 'TYPE', None) == 'text']


def test_an_address_copied_from_a_browser_is_still_a_link(view):
    mimedata = QtCore.QMimeData()
    mimedata.setUrls([QtCore.QUrl('https://example.com/page')])
    mimedata.setText('https://example.com/page')
    with patch.object(view, 'do_insert_images') as inserted, \
            patch.object(view, 'paste_link') as linked, \
            patch.object(view, 'paste_text') as written:
        paste(view, mimedata)

    inserted.assert_not_called()
    assert linked.called or written.called


def test_paths_typed_as_words_are_still_a_note(view, imgfilename3x3):
    mimedata = QtCore.QMimeData()
    mimedata.setText(imgfilename3x3)
    with patch.object(view, 'do_insert_images') as inserted, \
            patch.object(view, 'paste_text') as written:
        paste(view, mimedata)

    inserted.assert_not_called()
    written.assert_called_once()
