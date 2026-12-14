"""A caption reads under its picture, however the picture is turned.

Flipped, a picture showed its caption mirrored; flipped upside down or
turned past a quarter, upside down above it. The band is now laid out
as on a picture the right way round, and mirrored or turned back to
where it reads.
"""

from PyQt6 import QtCore, QtGui
import pytest

from beeref.items import BeePixmapItem


def picture(view, caption='Words under the picture', width=400,
            height=300):
    image = QtGui.QImage(width, height, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(90, 90, 120))
    item = BeePixmapItem(image)
    view.scene.addItem(item)
    item.caption = caption
    return item


def flip(view, items, vertical):
    view.scene.clearSelection()
    for item in items:
        item.setSelected(True)
    view.scene.flip_items(vertical=vertical)
    view.scene.clearSelection()


def reads(item):
    """Whether, on the board, the band is lower than the picture and its
    words run left to right."""

    band = item.mapRectToScene(item.caption_area())
    middle = item.mapToScene(QtCore.QRectF(item.crop).center())
    turn = item.caption_turn()
    start = item.mapToScene(turn.map(QtCore.QPointF(0, 0)))
    end = item.mapToScene(turn.map(QtCore.QPointF(100, 0)))
    return band.center().y() > middle.y(), end.x() > start.x()


def test_as_it_is_nothing_changes(view):
    item = picture(view)
    assert item.caption_turn().isIdentity()
    assert item.caption_area() == item.caption_rect()
    assert reads(item) == (True, True)


@pytest.mark.parametrize('flips, side', [
    ([False], 1),
    ([True], -1),
    ([False, True], 2),
])
def test_flipped_it_reads_under_the_picture(view, flips, side):
    item = picture(view)
    for vertical in flips:
        flip(view, [item], vertical)
    assert item._caption_side == side
    assert reads(item) == (True, True)


@pytest.mark.parametrize('angle', [120, 180, 250])
def test_turned_upside_down_it_reads_under_the_picture(view, angle):
    item = picture(view)
    item.setRotation(angle)
    assert reads(item) == (True, True)


@pytest.mark.parametrize('angle', [30, 100, 200])
def test_turned_and_flipped_it_still_reads(view, angle):
    item = picture(view)
    item.setRotation(angle)
    flip(view, [item], False)
    assert reads(item) == (True, True)


def test_in_a_flipped_group_it_reads(view):
    """The group is flipped, not the picture: Qt tells the picture
    nothing, so the group does."""

    item = picture(view)
    other = picture(view)
    other.setPos(600, 0)
    item.setSelected(True)
    other.setSelected(True)
    view.on_action_group_items()
    group = view.scene.selected_groups()[0]
    flip(view, [group], True)
    assert item.flip() == 1
    assert reads(item) == (True, True)
    assert reads(other) == (True, True)
    view.undo_stack.undo()
    assert item._caption_side == 0
    assert reads(item) == (True, True)


def test_undoing_the_flip_puts_it_back(view):
    item = picture(view)
    flip(view, [item], True)
    view.undo_stack.undo()
    assert item._caption_side == 0
    assert item.caption_area() == item.caption_rect()


def test_over_the_edge_it_is_drawn_and_can_be_clicked(view):
    """Upside down, the band is along the picture's top edge, which is
    seen at the bottom: Qt has to leave room there and find it there."""

    item = picture(view)
    flip(view, [item], True)
    area = item.caption_area()
    assert area.bottom() == pytest.approx(item.crop.top())
    assert item.boundingRect().contains(area)
    assert item.shape().contains(area.center())
    assert item.framed_rect().contains(area)
    assert item.pin_rect().contains(area)
    # Snapped by the band where it is
    snap = view.scene.snap_rect(item)
    assert snap.contains(item.mapRectToScene(area).center())


def test_double_clicking_it_where_it_is_seen_opens_it(view):
    item = picture(view)
    flip(view, [item], True)
    seen = item.mapToScene(item.caption_area().center())
    assert view.scene.caption_double_clicked(item, seen) is True
    assert item.caption_editing


def test_the_words_being_typed_read_too(view):
    item = picture(view)
    flip(view, [item], True)
    item.setSelected(True)
    item.enter_caption_edit_mode()
    editor = item.caption_editor
    start = editor.mapToScene(QtCore.QPointF(0, 0))
    end = editor.mapToScene(QtCore.QPointF(100, 0))
    below = editor.mapToScene(QtCore.QPointF(0, 10))
    assert end.x() > start.x()
    assert below.y() > start.y()
    band = item.mapRectToScene(item.caption_area())
    words = editor.mapRectToScene(editor.boundingRect())
    assert band.adjusted(-1, -1, 1, 1).contains(words)


def test_a_link_in_it_is_found_where_it_is_seen(view):
    item = picture(view, 'https://example.com is where the drawings are',
                   width=900)
    flip(view, [item], False)
    # Where the address is laid out, and so where it is seen
    band = item.caption_rect()
    inset = item.caption_inset()
    room = band.adjusted(inset, inset, -inset, -inset)
    layout, places = item.caption_lines(room, item.caption_size())
    line = layout.lineAt(0)
    index = item.caption.index('example')
    x = places[0].x() + line.cursorToX(index)[0] + 2
    y = places[0].y() + line.y() + line.height() / 2
    seen = item.caption_turn().map(QtCore.QPointF(x, y))
    assert item.caption_url_at(seen) == 'https://example.com'
    # Where the address is laid out is seen at the other end of the
    # band, over the plain words
    assert item.caption_url_at(QtCore.QPointF(x, y)) is None
