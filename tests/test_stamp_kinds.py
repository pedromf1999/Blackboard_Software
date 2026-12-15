"""The warning and hourglass stamps, and a kind of stamp not known yet.

Both are drawn as the others are -- a colour with a dark outline -- and
have something drawn dark inside them: the "!" of the warning, the sand
in the hourglass.
"""

import os

from PyQt6 import QtCore, QtGui
import pytest

from beeref import constants
from beeref.fileio.sql import SQLiteIO
from beeref.items import (
    BeePixmapItem, BeeStampItem, stamp_marks, stamp_picture, stamps_on)
from beeref.scene import BeeGraphicsScene


NEW = (BeeStampItem.WARNING, BeeStampItem.HOURGLASS)


@pytest.fixture
def board(main_window, view, qtbot):
    main_window.resize(1000, 700)
    main_window.show()
    qtbot.waitExposed(main_window)
    view.shortcuts_hint.hide()
    view.setTransform(QtGui.QTransform())
    return view


def picture(view):
    image = QtGui.QImage(400, 300, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(90, 90, 120))
    item = BeePixmapItem(image)
    view.scene.addItem(item)
    view.centerOn(item)
    return item


def put(view, item, kind, dx=0):
    view.set_draw_tool(constants.STAMP_TOOL_PREFIX + kind)
    view.stamp_at(view.mapFromScene(
        item.sceneBoundingRect().center() + QtCore.QPointF(dx, 0)))


def test_they_are_on_the_strip_before_the_words(board):
    tools = [constants.STAMP_TOOL_PREFIX + kind
             for kind, _ in board.draw_toolbar.STAMPS]
    assert tools == list(constants.STAMP_TOOLS)
    kinds = [kind for kind, _ in board.draw_toolbar.STAMPS]
    assert kinds[-3:] == [BeeStampItem.WARNING, BeeStampItem.HOURGLASS,
                          BeeStampItem.TEXT]
    for kind in NEW:
        assert constants.STAMP_TOOL_PREFIX + kind in board.draw_toolbar.buttons


@pytest.mark.parametrize('kind', NEW)
def test_the_tool_puts_one_down(board, kind):
    item = picture(board)
    board.draw_toolbar.stamps.click()
    board.draw_toolbar.buttons[constants.STAMP_TOOL_PREFIX + kind].click()
    assert board.draw_tool == constants.STAMP_TOOL_PREFIX + kind
    board.stamp_at(board.mapFromScene(item.sceneBoundingRect().center()))
    [mark] = stamps_on(item)
    assert mark.kind == kind
    assert str(mark) == f'Stamp ({BeeStampItem.NAMES[kind]} stamp)'


@pytest.mark.parametrize('kind', NEW)
def test_they_can_be_looked_for(board, kind):
    menu = board.find_bar.stamp
    assert kind in [menu.itemData(i) for i in range(menu.count())]
    item = picture(board)
    put(board, item, kind)
    assert board.carries_stamp(item, kind)
    assert not board.carries_stamp(item, BeeStampItem.QUESTION)


def colour_at(image, x, y):
    return QtGui.QColor(image.pixel(x, y))


def near(colour, rgb, slack=40):
    return all(abs(a - b) <= slack for a, b in zip(
        (colour.red(), colour.green(), colour.blue()), rgb))


def test_the_warning_has_a_dark_exclamation_mark():
    image = stamp_picture(BeeStampItem.WARNING, pixels=96).toImage()
    orange = BeeStampItem.COLORS[BeeStampItem.WARNING]
    dark = BeeStampItem.OUTLINE_COLOR
    middle = image.width() // 2
    column = [colour_at(image, middle, y) for y in range(image.height())]
    # Down the middle: the outline, orange, the dark bar, orange between
    # it and the dot, the dark dot, orange, the outline
    runs = []
    for colour in column:
        name = ('orange' if near(colour, orange) else
                'dark' if near(colour, dark) else None)
        if name and (not runs or runs[-1] != name):
            runs.append(name)
    assert runs == ['dark', 'orange', 'dark', 'orange', 'dark', 'orange',
                    'dark']


def test_the_hourglass_has_dark_sand_in_it():
    image = stamp_picture(BeeStampItem.HOURGLASS, pixels=96).toImage()
    purple = BeeStampItem.COLORS[BeeStampItem.HOURGLASS]
    middle = image.width() // 2
    colours = [colour_at(image, middle, y) for y in range(image.height())]
    assert any(near(c, purple) for c in colours)
    # The heap of sand, low down in the middle, is dark
    low = colours[int(image.height() * 0.72)]
    assert near(low, BeeStampItem.OUTLINE_COLOR)


def test_the_others_have_nothing_drawn_inside():
    for kind in (BeeStampItem.QUESTION, BeeStampItem.EYE,
                 BeeStampItem.CROSS, BeeStampItem.CHECK, BeeStampItem.TEXT):
        assert stamp_marks(kind).isEmpty()
    for kind in NEW:
        assert not stamp_marks(kind).isEmpty()


def read_back(path):
    scene = BeeGraphicsScene(QtGui.QUndoStack())
    SQLiteIO(path, scene, readonly=True).read()
    scene.add_queued_items()
    [loaded] = scene.items_by_type('pixmap')
    return sorted((m.kind, m.text) for m in stamps_on(loaded))


def test_saved_and_read_back(board, tmpdir):
    item = picture(board)
    put(board, item, BeeStampItem.WARNING, dx=-60)
    put(board, item, BeeStampItem.HOURGLASS, dx=60)
    path = os.path.join(str(tmpdir), 'stamps.blk')
    SQLiteIO(path, board.scene, create_new=True).write()
    assert read_back(path) == [(BeeStampItem.HOURGLASS, ''),
                               (BeeStampItem.WARNING, '')]


def test_a_kind_not_known_yet_is_kept_as_it_came(board, tmpdir):
    """Written by a later version: shown as a question mark, as before,
    but saved again as it was, not turned into one."""

    stamp = BeeStampItem('lightning', 'Soon')
    assert stamp.kind == BeeStampItem.QUESTION
    assert stamp.get_extra_save_data() == {'kind': 'lightning',
                                           'text': 'Soon'}
    assert stamp.create_copy().get_extra_save_data() == {
        'kind': 'lightning', 'text': 'Soon'}

    item = picture(board)
    stamp.setParentItem(item)
    path = os.path.join(str(tmpdir), 'later.blk')
    SQLiteIO(path, board.scene, create_new=True).write()
    scene = BeeGraphicsScene(QtGui.QUndoStack())
    SQLiteIO(path, scene, readonly=True).read()
    scene.add_queued_items()
    [loaded] = scene.items_by_type('pixmap')
    [back] = stamps_on(loaded)
    assert back.kind == BeeStampItem.QUESTION
    assert back.get_extra_save_data() == {'kind': 'lightning',
                                          'text': 'Soon'}


def test_the_known_kinds_save_as_before():
    assert BeeStampItem(BeeStampItem.EYE).get_extra_save_data() == {
        'kind': 'eye'}
    assert BeeStampItem(BeeStampItem.TEXT, 'Later').get_extra_save_data() \
        == {'kind': 'text', 'text': 'Later'}
    # Words given to a stamp that has none are not kept
    assert BeeStampItem(BeeStampItem.CHECK, 'x').get_extra_save_data() == {
        'kind': 'check'}
