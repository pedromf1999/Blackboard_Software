"""The flip buttons on a picture's bar do what H and V do."""

from PyQt6 import QtCore, QtGui
import pytest

from beeref.items import BeePixmapItem, BeeTextItem


def image(view, width=200, height=100, pos=(0, 0)):
    img = QtGui.QImage(width, height, QtGui.QImage.Format.Format_ARGB32)
    img.fill(QtGui.QColor('red'))
    item = BeePixmapItem(img)
    view.scene.addItem(item)
    item.setPos(*pos)
    item.setSelected(True)
    return item


def corner(item):
    """Where the picture's own top left corner is on the board."""

    return item.mapToScene(QtCore.QPointF(0, 0))


def test_the_bar_has_both_buttons_naming_their_keys(view):
    bar = view.image_toolbar
    assert bar.flip_across.toolTip() == 'Flip horizontally (H)'
    assert bar.flip_down.toolTip() == 'Flip vertically (V)'


def test_the_buttons_show_on_a_picture(view):
    item = image(view)
    view.image_toolbar.update_state([item])
    assert view.image_toolbar.flip_across.isEnabled()
    assert view.image_toolbar.flip_down.isEnabled()


def test_flip_horizontally_mirrors_it_where_it_is(view):
    item = image(view, pos=(50, 80))
    place = item.sceneBoundingRect()
    view.image_toolbar.flip_across.click()
    assert item.flip() == -1
    assert item.rotation() == 0
    # The same picture the other way round, over the same spot
    assert item.sceneBoundingRect() == place
    assert corner(item) == QtCore.QPointF(250, 80)


def test_flip_vertically_turns_it_over_where_it_is(view):
    item = image(view, pos=(50, 80))
    place = item.sceneBoundingRect()
    view.image_toolbar.flip_down.click()
    assert item.flip() == -1
    assert item.rotation() == pytest.approx(180)
    assert item.sceneBoundingRect() == place
    # Upside down, not round: the top left corner goes to the bottom
    assert corner(item) == QtCore.QPointF(50, 180)


def test_each_press_is_one_step_to_undo(view):
    item = image(view, pos=(50, 80))
    view.image_toolbar.flip_across.click()
    view.image_toolbar.flip_down.click()
    assert view.undo_stack.count() == 2
    view.undo_stack.undo()
    assert item.flip() == -1
    assert item.rotation() == 0
    view.undo_stack.undo()
    assert item.flip() == 1
    assert item.pos() == QtCore.QPointF(50, 80)


def test_everything_chosen_flips_together(view):
    """As H does: about the middle of all of it, so the two swap sides."""

    left = image(view, pos=(0, 0))
    right = image(view, pos=(300, 0))
    note = BeeTextItem('words')
    view.scene.addItem(note)
    note.setSelected(True)
    view.image_toolbar.flip_across.click()
    assert left.flip() == right.flip() == note.flip() == -1
    assert left.sceneBoundingRect().center().x() > \
        right.sceneBoundingRect().center().x()


@pytest.fixture
def window(main_window, view, qtbot):
    """A window on screen, the board seen at 100%."""

    main_window.resize(1000, 700)
    main_window.show()
    qtbot.waitExposed(main_window)
    view.shortcuts_hint.hide()
    view.setTransform(QtGui.QTransform())
    return view


@pytest.mark.parametrize('button', ['flip_across', 'flip_down'])
def test_a_pinned_picture_flips_in_its_place_in_the_tab(window, button):
    """Laid out in the tab by where its own top left corner was: once
    flipped, that corner is on its other side, and the picture stood
    half out of the tab, on top of the board."""

    item = image(window, width=400, height=300)
    item.caption = 'words under it'
    window.scene.clearSelection()
    item.setSelected(True)
    window.on_action_pin_note()
    before = item.screen_rect(window)
    item.setSelected(True)
    getattr(window.image_toolbar, button).click()
    window.place_pinned_notes()
    after = item.screen_rect(window)
    assert item.flip() == -1
    assert window.pins_tab_rect().contains(after)
    assert abs(after.left() - before.left()) < 0.6
    assert abs(after.top() - before.top()) < 0.6
    assert abs(after.width() - before.width()) < 0.01
