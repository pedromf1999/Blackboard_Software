"""Stamps: marks put on what is clicked, which go where it goes."""

import math
import os
from unittest.mock import patch

import pytest
from PyQt6 import QtCore, QtGui
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from beeref import commands, constants
from beeref.fileio.sql import SQLiteIO
from beeref.items import (
    BeeDrawItem, BeePixmapItem, BeeStampItem, BeeTextItem,
    stamps_on)
from beeref.scene import BeeGraphicsScene


@pytest.fixture
def board(main_window, view, qtbot):
    """A window on screen, the board seen at 100%."""

    main_window.resize(1000, 700)
    main_window.show()
    qtbot.waitExposed(main_window)
    view.shortcuts_hint.hide()
    view.setTransform(QtGui.QTransform())
    return view


def picture(view, pos=(0, 0), size=(400, 300)):
    image = QtGui.QImage(*size, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(90, 90, 120))
    item = BeePixmapItem(image)
    view.scene.addItem(item)
    item.setPos(*pos)
    return item


def stamp(view, kind, scene_pos, text=''):
    """Stamp with the tool, clicking at a point on the board."""

    view.stamp_text = text
    view.set_draw_tool(constants.STAMP_TOOL_PREFIX + kind)
    view.stamp_at(view.mapFromScene(QtCore.QPointF(*scene_pos)))


def select(view, items):
    view.scene.deselect_all_items()
    for item in items:
        item.setSelected(True)


def upright_size(item):
    """How big a stamp is on the board, checking it is upright and in
    proportion: a turn or a flip or a stretch shows in its transform."""

    transform = item.sceneTransform()
    assert transform.m12() == pytest.approx(0, abs=1e-9)
    assert transform.m21() == pytest.approx(0, abs=1e-9)
    assert transform.m11() > 0
    assert transform.m11() == pytest.approx(transform.m22())
    return transform.m11() * BeeStampItem.SIZE


def test_a_stamp_goes_on_what_is_clicked_where_it_is_clicked(board):
    item = picture(board)
    stamp(board, BeeStampItem.QUESTION, (100, 50))
    [mark] = stamps_on(item)
    assert mark.kind == BeeStampItem.QUESTION
    assert mark.parentItem() is item
    assert mark.scenePos() == QtCore.QPointF(100, 50)


def test_it_is_as_big_on_screen_as_the_stamps_on_the_strip(board):
    item = picture(board)
    item.setScale(3)
    board.scale(0.5, 0.5)
    stamp(board, BeeStampItem.EYE, (100, 50))
    [mark] = stamps_on(item)
    on_screen = upright_size(mark) * board.get_scale()
    assert on_screen == pytest.approx(BeeStampItem.SCREEN_SIZE)


def test_it_goes_where_what_it_is_on_goes(board):
    item = picture(board)
    stamp(board, BeeStampItem.CHECK, (100, 50))
    [mark] = stamps_on(item)
    item.setPos(500, 200)
    assert mark.scenePos() == QtCore.QPointF(600, 250)


def test_it_stays_on_top_of_what_it_is_on(board):
    item = picture(board)
    stamp(board, BeeStampItem.CHECK, (100, 50))
    [mark] = stamps_on(item)
    found = board.scene.items(QtCore.QPointF(100, 50))
    assert found.index(mark) < found.index(item)


def test_it_stays_upright_whatever_is_done_to_what_it_is_on(board):
    item = picture(board)
    stamp(board, BeeStampItem.CROSS, (100, 50))
    [mark] = stamps_on(item)
    size = upright_size(mark)

    item.setRotation(35)
    assert upright_size(mark) == pytest.approx(size)
    item.do_flip()
    assert upright_size(mark) == pytest.approx(size)
    item.do_flip(vertical=True)
    assert upright_size(mark) == pytest.approx(size)
    # Stretched: only the size of it comes through, evenly
    item.set_stretch(4, 1)
    assert upright_size(mark) == pytest.approx(size * 2)
    item.set_stretch(1, 1)
    item.setScale(2)
    assert upright_size(mark) == pytest.approx(size * 2)


def test_it_stays_upright_when_the_group_it_is_in_turns(board):
    item = picture(board)
    stamp(board, BeeStampItem.CROSS, (100, 50))
    [mark] = stamps_on(item)
    size = upright_size(mark)
    select(board, [item])
    board.on_action_group_items()
    group = item.parentItem()
    assert group.TYPE == 'group'
    group.setRotation(70)
    group.do_flip()
    assert upright_size(mark) == pytest.approx(size)


def test_it_can_be_made_bigger_but_not_turned_flipped_or_stretched(board):
    item = picture(board)
    stamp(board, BeeStampItem.QUESTION, (100, 50))
    [mark] = stamps_on(item)
    size = upright_size(mark)

    mark.setRotation(45)
    mark.do_flip()
    mark.set_stretch(3, 1)
    assert upright_size(mark) == pytest.approx(size)
    mark.setScale(mark.scale() * 2)
    assert upright_size(mark) == pytest.approx(size * 2)

    # Its handles: the corners size it, and nothing else answers
    board.scene.deselect_all_items()
    mark.setSelected(True)
    assert mark.get_edge_bounds() == []
    for corner in mark.corners:
        assert mark.get_rotate_bounds(corner).isEmpty()
        assert not mark.get_scale_bounds(corner).isEmpty()


def test_the_tool_stays_in_hand_until_esc(board):
    item = picture(board)
    stamp(board, BeeStampItem.QUESTION, (100, 50))
    board.stamp_at(board.mapFromScene(QtCore.QPointF(200, 80)))
    assert len(stamps_on(item)) == 2
    assert board.draw_tool == constants.STAMP_TOOL_PREFIX + 'question'
    board.escape()
    assert board.draw_tool is None


def test_a_click_on_the_empty_board_stamps_nothing(board):
    item = picture(board)
    stamp(board, BeeStampItem.QUESTION, (900, 900))
    assert stamps_on(item) == []
    assert list(board.scene.items_by_type('stamp')) == []


def test_a_picture_in_a_group_gets_it_not_the_group(board):
    item = picture(board)
    other = picture(board, pos=(500, 0))
    select(board, [item, other])
    board.on_action_group_items()
    group = item.parentItem()
    stamp(board, BeeStampItem.EYE, (100, 50))
    assert len(stamps_on(item)) == 1
    assert stamps_on(group) == []


def test_a_click_on_a_stamp_stamps_what_it_is_on(board):
    item = picture(board)
    stamp(board, BeeStampItem.EYE, (100, 50))
    stamp(board, BeeStampItem.CHECK, (100, 50))
    assert sorted(mark.kind for mark in stamps_on(item)) == [
        BeeStampItem.CHECK, BeeStampItem.EYE]


def test_a_text_stamp_holds_ten_letters_at_most():
    mark = BeeStampItem(BeeStampItem.TEXT, 'abcdefghijklmnop')
    assert mark.text == 'abcdefghij'
    assert BeeStampItem(BeeStampItem.EYE, 'words').text == ''


def test_undo_takes_it_off_and_redo_puts_it_back(board):
    item = picture(board)
    stamp(board, BeeStampItem.QUESTION, (100, 50))
    [mark] = stamps_on(item)
    scale = mark.scale()
    board.undo_stack.undo()
    assert stamps_on(item) == []
    assert mark.scene() is None
    board.undo_stack.redo()
    assert stamps_on(item) == [mark]
    assert mark.scenePos() == QtCore.QPointF(100, 50)
    assert mark.scale() == scale


def test_deleting_what_it_is_on_deletes_it_and_undo_brings_it_back(board):
    item = picture(board)
    stamp(board, BeeStampItem.QUESTION, (100, 50))
    [mark] = stamps_on(item)
    board.undo_stack.push(commands.DeleteItems(board.scene, [item]))
    assert mark.scene() is None
    board.undo_stack.undo()
    assert mark.scene() is board.scene
    assert stamps_on(item) == [mark]


@pytest.mark.parametrize('make', ['picture', 'note', 'drawing', 'group'])
def test_a_copy_carries_the_stamps(board, make):
    if make == 'picture':
        item = picture(board)
    elif make == 'note':
        item = BeeTextItem('a note with some words in it')
        board.scene.addItem(item)
    elif make == 'drawing':
        item = BeeDrawItem(points=[[0, 0], [150, 0]], kind=BeeDrawItem.LINE,
                           width=20)
        board.scene.addItem(item)
    else:
        first = picture(board)
        select(board, [first])
        board.on_action_group_items()
        item = first.parentItem()
    item.setPos(0, 0)
    target = (5, 2) if make in ('note', 'drawing') else (100, 50)
    if make == 'group':
        # Through its band; anywhere inside is the picture in it
        mark = BeeStampItem(BeeStampItem.TEXT, 'ok')
        mark.setParentItem(item)
    else:
        stamp(board, BeeStampItem.TEXT, target, text='ok')
    [mark] = stamps_on(item)
    copy = item.create_copy()
    [copied] = stamps_on(copy)
    assert copied is not mark
    assert (copied.kind, copied.text) == (mark.kind, mark.text)
    assert copied.pos() == mark.pos()
    assert copied.scale() == mark.scale()


def test_a_group_is_not_sized_round_its_stamps_nor_lets_them_go(board):
    item = picture(board)
    select(board, [item])
    board.on_action_group_items()
    group = item.parentItem()
    group.fit_to_children()
    rect = QtCore.QRectF(group.rect())
    mark = BeeStampItem(BeeStampItem.CHECK)
    mark.setParentItem(group)
    mark.setPos(group.rect().bottomRight() + QtCore.QPointF(300, 300))
    assert group.bee_children() == [item]
    group.fit_to_children()
    assert group.rect() == rect

    select(board, [group])
    board.on_action_ungroup_items()
    # Gone with the group, not left about the board
    assert mark.scene() is None
    board.undo_stack.undo()
    assert stamps_on(group) == [mark]


def test_saved_and_read_back(board, tmpdir):
    item = picture(board)
    item.setRotation(30)
    stamp(board, BeeStampItem.TEXT, (100, 50), text='Check me')
    stamp(board, BeeStampItem.EYE, (150, 80))
    marks = sorted(stamps_on(item), key=lambda m: m.kind)
    path = os.path.join(str(tmpdir), 'stamps.blk')
    SQLiteIO(path, board.scene, create_new=True).write()

    scene = BeeGraphicsScene(QtGui.QUndoStack())
    io = SQLiteIO(path, scene, readonly=True)
    io.read()
    scene.add_queued_items()
    [loaded] = scene.items_by_type('pixmap')
    back = sorted(stamps_on(loaded), key=lambda m: m.kind)
    assert [(m.kind, m.text) for m in back] == [
        (m.kind, m.text) for m in marks]
    for mark, original in zip(back, marks):
        assert mark.scale() == pytest.approx(original.scale())
        assert mark.scenePos().x() == pytest.approx(original.scenePos().x())
        assert mark.scenePos().y() == pytest.approx(original.scenePos().y())
        assert upright_size(mark) == pytest.approx(upright_size(original))


def test_the_tool_bar_opens_a_strip_of_stamps(board):
    toolbar = board.draw_toolbar
    assert not toolbar.stamp_bar.isVisible()
    toolbar.stamps.click()
    assert toolbar.stamp_bar.isVisible()
    tools = [constants.STAMP_TOOL_PREFIX + kind
             for kind, _ in toolbar.STAMPS]
    assert tools == list(constants.STAMP_TOOLS)
    toolbar.buttons[constants.STAMP_TOOL_PREFIX + 'eye'].click()
    assert board.draw_tool == constants.STAMP_TOOL_PREFIX + 'eye'
    # Open for the next one, and the cursor is the stamp
    assert toolbar.stamp_bar.isVisible()
    assert board.viewport().cursor().shape() == Qt.CursorShape.BitmapCursor
    toolbar.buttons[None].click()
    assert not toolbar.stamp_bar.isVisible()


def test_the_text_stamp_asks_for_its_words(board):
    toolbar = board.draw_toolbar
    toolbar.stamps.click()
    with patch.object(board, 'ask_stamp_text',
                      return_value=('Later', False)):
        toolbar.buttons[constants.STAMP_TOOL_PREFIX + 'text'].click()
    assert board.draw_tool == constants.STAMP_TOOL_PREFIX + 'text'
    assert board.stamp_text == 'Later'

    board.set_draw_tool(None)
    with patch.object(board, 'ask_stamp_text', return_value=('', False)):
        toolbar.buttons[constants.STAMP_TOOL_PREFIX + 'text'].click()
    # Nothing given, nothing to stamp with
    assert board.draw_tool is None
    assert not toolbar.buttons[
        constants.STAMP_TOOL_PREFIX + 'text'].isChecked()


@pytest.fixture
def stamped(board):
    """Three pictures down the board: one with a question, one with an
    eye and the words "ask Ana", one with nothing."""

    items = [picture(board, pos=(0, y)) for y in (0, 1000, 2000)]
    items[0].caption = 'first'
    items[1].caption = 'second'
    stamp(board, BeeStampItem.QUESTION, (100, 50))
    stamp(board, BeeStampItem.EYE, (100, 1050))
    stamp(board, BeeStampItem.TEXT, (200, 1050), text='ask Ana')
    board.set_draw_tool(None)
    return items


def choose_stamp(view, kind):
    bar = view.find_bar
    bar.stamp.setCurrentIndex(bar.stamp.findData(kind))


def test_with_a_stamp_chosen_and_nothing_typed_it_finds_all_of_them(
        board, stamped):
    board.on_action_find_text()
    board.find_bar.input.setText('')
    choose_stamp(board, 'any')
    assert board.get_text_search_matches() == stamped[:2]
    # Chosen, it went straight to the first
    assert board.scene.selectedItems() == [stamped[0]]
    board.find_bar.on_next()
    assert board.scene.selectedItems() == [stamped[1]]
    assert board.find_bar.count.text() == '2 of 2'


def test_a_stamp_chosen_keeps_to_what_carries_it(board, stamped):
    board.on_action_find_text()
    choose_stamp(board, BeeStampItem.EYE)
    assert board.get_text_search_matches() == [stamped[1]]
    board.find_bar.input.setText('first')
    board.find_bar.on_next()
    assert board.get_text_search_matches() == []
    board.find_bar.input.setText('second')
    board.find_bar.on_next()
    assert board.get_text_search_matches() == [stamped[1]]


def test_the_words_of_a_text_stamp_are_found(board, stamped):
    board.on_action_find_text()
    board.find_bar.input.setText('ana')
    board.find_bar.on_next()
    assert board.get_text_search_matches() == [stamped[1]]
    assert board.scene.selectedItems() == [stamped[1]]


def test_no_stamp_filter_finds_by_words_as_before(board, stamped):
    board.on_action_find_text()
    choose_stamp(board, None)
    board.find_bar.input.setText('first')
    board.find_bar.on_next()
    assert board.get_text_search_matches() == [stamped[0]]
    board.find_bar.input.setText('')
    assert not board.find_bar.next_button.isEnabled()


def test_a_stamp_is_drawn_in_its_colour_with_a_dark_outline():
    from beeref.items import stamp_picture
    picture_ = stamp_picture(BeeStampItem.CROSS, '', 64).toImage()
    colours = {picture_.pixelColor(x, y).rgb()
               for x in range(64) for y in range(64)
               if picture_.pixelColor(x, y).alpha() == 255}
    red = QtGui.QColor(*BeeStampItem.COLORS[BeeStampItem.CROSS]).rgb()
    dark = QtGui.QColor(*BeeStampItem.OUTLINE_COLOR).rgb()
    assert red in colours
    assert dark in colours


def test_turning_a_stamped_item_costs_no_more_than_it_did_on_a_board_without(
        board):
    """A board that never had a stamp does not look for any."""

    item = picture(board)
    assert board.scene.uses_stamps is False
    with patch.object(BeeStampItem, 'stand_upright') as upright:
        item.setRotation(10)
    upright.assert_not_called()
    assert math.isfinite(item.rotation())


def test_a_stamp_chosen_with_what_it_is_on_is_part_of_it(board):
    item = picture(board)
    stamp(board, BeeStampItem.QUESTION, (100, 50))
    board.set_draw_tool(None)
    [mark] = stamps_on(item)
    select(board, [item, mark])
    assert board.scene.selectedItems(user_only=True) == [item]
    # Copied together, the copy is stamped once
    with patch('PyQt6.QtWidgets.QApplication.clipboard'):
        board.scene.copy_selection_to_internal_clipboard()
        board.scene.paste_from_internal_clipboard(QtCore.QPointF(800, 0))
    copies = [i for i in board.scene.items_by_type('pixmap') if i is not item]
    [copy] = copies
    assert len(stamps_on(copy)) == 1
    assert len(list(board.scene.items_by_type('stamp'))) == 2
    # On its own, it is itself
    select(board, [mark])
    assert board.scene.selectedItems(user_only=True) == [mark]


def test_a_stamp_pasted_on_its_own_goes_on_what_it_is_pasted_onto(board):
    item = picture(board)
    other = picture(board, pos=(1000, 0))
    other.setScale(2)
    other.setRotation(30)
    stamp(board, BeeStampItem.EYE, (100, 50))
    board.set_draw_tool(None)
    [mark] = stamps_on(item)
    size = upright_size(mark)
    select(board, [mark])
    with patch('PyQt6.QtWidgets.QApplication.clipboard'):
        board.scene.copy_selection_to_internal_clipboard()
        board.scene.paste_from_internal_clipboard(
            other.mapToScene(QtCore.QPointF(200, 150)))
    [pasted] = stamps_on(other)
    assert pasted.kind == BeeStampItem.EYE
    assert upright_size(pasted) == pytest.approx(size)
    board.undo_stack.undo()
    assert stamps_on(other) == []
    assert pasted.scene() is None
    board.undo_stack.redo()
    assert stamps_on(other) == [pasted]
    assert upright_size(pasted) == pytest.approx(size)


def test_a_stamp_let_go_on_empty_board_stays_on_what_it_is_on(board):
    item = picture(board)
    stamp(board, BeeStampItem.CROSS, (100, 50))
    board.set_draw_tool(None)
    [mark] = stamps_on(item)
    # Off its picture, onto empty board -- and with Alt, which takes
    # other things out of their group
    mark.setPos(item.mapFromScene(QtCore.QPointF(1500, 900)))
    board.scene.update_group_membership([mark])
    assert mark.parentItem() is item
    board.scene.update_group_membership([mark], detach=True)
    assert mark.parentItem() is item
    assert board.undo_stack.count() == 1


def test_a_stamp_let_go_on_something_else_goes_on_that(board):
    item = picture(board)
    # Put down later, so on top of the first where the two overlap
    other = picture(board, pos=(300, 200))
    first = picture(board, pos=(2000, 0))
    select(board, [first])
    board.on_action_group_items()
    stamp(board, BeeStampItem.CROSS, (100, 50))
    board.set_draw_tool(None)
    [mark] = stamps_on(item)
    size = upright_size(mark)

    # Where the two overlap: drawn under the other, which is on top
    mark.setPos(item.mapFromScene(QtCore.QPointF(350, 250)))
    board.scene.update_group_membership([mark])
    assert mark.parentItem() is other
    assert mark.scenePos() == pytest.approx(QtCore.QPointF(350, 250))
    assert upright_size(mark) == pytest.approx(size)

    # Back over its first picture: on top there, so found through itself
    mark.setPos(other.mapFromScene(QtCore.QPointF(100, 100)))
    board.scene.update_group_membership([mark])
    assert mark.parentItem() is item

    # A picture in a group gets it, not the group
    mark.setPos(item.mapFromScene(QtCore.QPointF(2200, 150)))
    board.scene.update_group_membership([mark])
    assert mark.parentItem() is first

    # Undo takes it back to each in turn, where it was let go
    board.undo_stack.undo()
    assert mark.parentItem() is item
    assert mark.scenePos() == pytest.approx(QtCore.QPointF(2200, 150))
    board.undo_stack.undo()
    assert mark.parentItem() is other


def test_dragging_a_stamp_onto_another_picture_and_undoing_it(
        board, held_big):
    mark = held_big
    holder = mark.parentItem()
    group = holder.parentItem()
    other = next(child for child in group.bee_children()
                 if child is not holder)
    before = box_of(mark)
    start = board.mapFromScene(mark.sceneBoundingRect().center())
    end = board.mapFromScene(other.sceneBoundingRect().center())
    mouse_drag(board, start, end)
    assert mark.parentItem() is other
    # In sight: on top of the picture it was let go on
    centre = mark.sceneBoundingRect().center()
    assert board.scene.items(
        centre, Qt.ItemSelectionMode.IntersectsItemBoundingRect,
        Qt.SortOrder.DescendingOrder, board.transform())[0] is mark
    after = box_of(mark)
    assert after[2] == pytest.approx(before[2])

    board.undo_stack.undo()
    assert mark.parentItem() is holder
    assert box_of(mark) == pytest.approx(before)
    board.undo_stack.redo()
    assert mark.parentItem() is other
    assert box_of(mark) == pytest.approx(after)


def mouse_drag(view, start, end):
    """Drag with the mouse, from one point in the window to another."""

    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, start)
    for step in range(1, 9):
        point = start + (end - start) * step / 8
        QtGui.QGuiApplication.sendEvent(view.viewport(), QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseMove, QtCore.QPointF(point),
            QtCore.QPointF(view.viewport().mapToGlobal(point)),
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier))
    QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier, end)


@pytest.fixture
def held_big(board):
    """A stamp, chosen, on a picture shown three times its size and
    turned, inside a group: there a distance on the board and the same
    distance on the picture are not the same."""

    item = picture(board, size=(200, 150))
    item.setScale(3)
    item.setRotation(30)
    other = picture(board, pos=(900, 0))
    select(board, [item, other])
    board.on_action_group_items()
    board.fitInView(board.scene.itemsBoundingRect(),
                    Qt.AspectRatioMode.KeepAspectRatio)
    centre = item.sceneBoundingRect().center()
    stamp(board, BeeStampItem.CHECK, (centre.x(), centre.y()))
    board.set_draw_tool(None)
    [mark] = stamps_on(item)
    select(board, [mark])
    return mark


def box_of(item):
    rect = item.sceneBoundingRect()
    return [rect.left(), rect.top(), rect.width(), rect.height()]


def test_undoing_a_drag_puts_a_stamp_back_where_it_was(board, held_big):
    mark = held_big
    holder = mark.parentItem()
    before = box_of(mark)
    start = board.mapFromScene(mark.sceneBoundingRect().center())
    mouse_drag(board, start, start + QtCore.QPoint(120, 60))
    after = box_of(mark)
    # It went where the mouse took it, and stayed on its picture
    assert after[0] - before[0] == pytest.approx(
        120 / board.get_scale(), abs=2 / board.get_scale())
    assert mark.parentItem() is holder

    board.undo_stack.undo()
    assert box_of(mark) == pytest.approx(before)
    board.undo_stack.redo()
    assert box_of(mark) == pytest.approx(after)


def test_stamps_put_in_a_row_stay_where_they_were_chosen(board, held_big):
    first = held_big
    holder = first.parentItem()
    centre = first.sceneBoundingRect().center()
    stamp(board, BeeStampItem.EYE, (centre.x() + 80, centre.y() + 80))
    board.set_draw_tool(None)
    second = next(mark for mark in stamps_on(holder) if mark is not first)
    select(board, [first, second])
    middle = board.scene.get_selection_center()

    board.scene.arrange()
    row = first.sceneBoundingRect().united(second.sceneBoundingRect())
    assert row.center().x() == pytest.approx(middle.x(), abs=2)
    assert row.center().y() == pytest.approx(middle.y(), abs=2)
    assert (first.sceneBoundingRect().center().y()
            == pytest.approx(second.sceneBoundingRect().center().y(), abs=1))


def test_a_stamp_grows_from_its_corner_and_undo_shrinks_it_back(
        board, held_big):
    mark = held_big
    before = box_of(mark)
    corner = board.mapFromScene(mark.mapToScene(
        mark.bounding_rect_unselected().bottomRight()))
    mouse_drag(board, corner, corner + QtCore.QPoint(40, 40))
    after = box_of(mark)
    assert after[2] > before[2] * 1.2
    # The top left corner stays put while the bottom right is pulled
    assert after[:2] == pytest.approx(before[:2])

    board.undo_stack.undo()
    assert box_of(mark) == pytest.approx(before)
    board.undo_stack.redo()
    assert box_of(mark) == pytest.approx(after)
