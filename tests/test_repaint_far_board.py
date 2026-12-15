"""What is taken off the board goes off the screen, however far the
board reaches.

Qt repaints what changed by turning it into the window's pixels, in
whole numbers that run out at two thousand million, and drops a change
reaching further. Taking something off asks for the whole board, as Qt
measures it, to be repainted -- and on the real board stamps thrown far
away by 18.7 made that 10^301 units across: a stamp undone stayed on
the screen until something else was drawn where it had been.
"""

from PyQt6 import QtCore, QtGui, QtWidgets
import pytest

from beeref import constants
from beeref.items import BeePixmapItem, BeeStampItem


@pytest.fixture
def board(main_window, view, qtbot):
    main_window.resize(1000, 700)
    main_window.show()
    qtbot.waitExposed(main_window)
    view.shortcuts_hint.hide()
    view.setTransform(QtGui.QTransform())
    return view


class Paints(QtCore.QObject):
    """The parts of the window repainted."""

    def __init__(self):
        super().__init__()
        self.regions = []

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Type.Paint:
            self.regions.append(QtGui.QRegion(event.region()))
        return False

    def covered(self, rect):
        return any(QtGui.QRegion(rect).subtracted(region).isEmpty()
                   for region in self.regions)


def picture(view, pos):
    image = QtGui.QImage(300, 200, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(90, 90, 120))
    item = BeePixmapItem(image)
    view.scene.addItem(item)
    item.setPos(*pos)
    return item


def stamp(view, item):
    view.set_draw_tool(constants.STAMP_TOOL_PREFIX + BeeStampItem.EYE)
    before = set(item.childItems())
    view.stamp_at(view.mapFromScene(item.sceneBoundingRect().center()))
    view.set_draw_tool(None)
    [mark] = set(item.childItems()) - before
    return mark


def settle(qtbot):
    QtWidgets.QApplication.processEvents()
    qtbot.wait(50)


@pytest.mark.parametrize('far', [True, False])
def test_a_stamp_undone_goes_off_the_screen(board, qtbot, far):
    first = picture(board, (-350, -100))
    second = picture(board, (50, -100))
    board.centerOn(QtCore.QPointF(0, 0))
    if far:
        # As on the real board: a stamp put on with 18.7 and sized by
        # its corner, thrown far out of sight
        lost = stamp(board, first)
        lost.setPos(1e210, 5e209)
        assert board.scene.sceneRect().width() > 1e200
    mark = stamp(board, second)
    settle(qtbot)
    where = board.mapFromScene(mark.sceneBoundingRect()).boundingRect()
    paints = Paints()
    board.viewport().installEventFilter(paints)
    try:
        board.on_action_undo()
        settle(qtbot)
    finally:
        board.viewport().removeEventFilter(paints)
    assert mark.scene() is None
    assert paints.covered(where)


def test_anything_deleted_goes_off_the_screen(board, qtbot):
    first = picture(board, (-350, -100))
    second = picture(board, (50, -100))
    board.centerOn(QtCore.QPointF(0, 0))
    stamp(board, first).setPos(1e210, 5e209)
    settle(qtbot)
    where = board.mapFromScene(second.sceneBoundingRect()).boundingRect()
    board.scene.deselect_all_items()
    second.setSelected(True)
    paints = Paints()
    board.viewport().installEventFilter(paints)
    try:
        board.on_action_delete_items()
        settle(qtbot)
    finally:
        board.viewport().removeEventFilter(paints)
    assert second.scene() is None
    assert paints.covered(where)


def test_a_change_that_can_be_counted_is_left_to_qt(board, qtbot):
    """Nothing more is repainted than before for an ordinary change."""

    picture(board, (-350, -100))
    settle(qtbot)
    updates = []
    viewport = board.viewport()
    original = viewport.update
    viewport.update = lambda *args: updates.append(args)
    try:
        board.repaint_beyond_count([QtCore.QRectF(-350, -100, 300, 200)])
        board.repaint_beyond_count(None)
        assert updates == []
        board.repaint_beyond_count([QtCore.QRectF(-1e300, 0, 2e300, 1)])
        assert updates == [()]
    finally:
        viewport.update = original
