from unittest.mock import patch

from PyQt6 import QtWidgets
from PyQt6.QtCore import Qt

from beeref import constants
from beeref.widgets.shortcuts_hint import ShortcutsHint


def test_shown_on_startup(view):
    assert view.shortcuts_hint.isVisible() is True


def test_lists_the_shortcuts(view):
    said = dict(view.shortcuts_hint.lines())
    assert said['Ctrl + J'] == 'Show or hide the layers panel'
    assert said['Ctrl + T'] == 'Add a text note, ready to type'
    assert said['Ctrl + G'] == 'Group the selected items'
    assert said['Alt + drag'] == 'Take an item out of its group'
    assert said['Ctrl + P'] == 'Pin a note to the window, or unpin it'
    assert said['Ctrl + F  /  F3'] == 'Find text, and jump to the next match'
    # Every shortcut says what it does
    assert all(what for keys, what in view.shortcuts_hint.lines())


def test_the_hint_says_what_the_shortcuts_do_now(view):
    """Ctrl+Shift+T became the task list and Alt+T the table in 9.1."""

    said = dict(view.shortcuts_hint.lines())
    assert said['Ctrl + Shift + T'] == 'Add a task list'
    assert said['Alt + T'] == 'Add a table'


def test_lists_what_came_after_it_was_written(view):
    said = dict(view.shortcuts_hint.lines())
    assert said['Ctrl + Shift + B'] == 'Bold the start of every word, or stop'
    assert said['Ctrl + L'] == 'Show or hide the legend'
    assert said['Ctrl + Shift + N'] == 'Add a page'
    # What the two keys share is said once
    assert said['Ctrl + PgDown  /  PgUp'] == (
        'Go to the next page, or the one before')


def test_every_command_listed_is_one_there_is():
    """A command renamed must not leave the card asking for one gone."""

    from beeref.actions.actions import actions
    for keys, what in ShortcutsHint.SHORTCUTS:
        if not isinstance(keys, str):
            assert all(action_id in actions for action_id in keys), what


def test_gives_a_shortcut_as_changed_in_the_settings(view):
    from beeref.actions.actions import actions
    hint = view.shortcuts_hint
    actions['insert_text'].set_shortcuts(['Ctrl+Alt+N'])
    hint.show_again()
    said = dict(hint.lines())
    assert said['Ctrl + Alt + N'] == 'Add a text note, ready to type'
    assert 'Ctrl + T' not in said
    assert '<b>Ctrl + Alt + N</b>' in labels(hint)


def test_a_command_with_no_shortcut_is_left_off(view):
    from beeref.actions.actions import actions
    hint = view.shortcuts_hint
    actions['crop'].set_shortcuts([])
    hint.show_again()
    assert 'Crop the selected image' not in dict(hint.lines()).values()
    shown = [label.text() for label in hint.findChildren(QtWidgets.QLabel)
             if label.isVisibleTo(hint)]
    assert 'Crop the selected image' not in shown


def test_a_shortcut_with_a_plus_in_it_keeps_it(view):
    from beeref.actions.actions import actions
    hint = view.shortcuts_hint
    actions['group_items'].set_shortcuts(['Ctrl++'])
    hint.show_again()
    assert dict(hint.lines())['Ctrl + +'] == 'Group the selected items'


def labels(hint):
    return [label.text() for label in hint.findChildren(QtWidgets.QLabel)]


def test_on_a_mac_the_keys_go_by_the_names_on_its_keyboard(view):
    """Qt hands what is Ctrl on Windows to the Command key of a Mac."""

    with patch('beeref.widgets.shortcuts_hint.sys.platform', 'darwin'):
        said = labels(ShortcutsHint(view))
    assert '<b>Cmd + Shift + T</b>' in said
    assert '<b>Option + drag</b>' in said
    assert not any('Ctrl' in text or 'Alt' in text for text in said)


def test_and_on_windows_by_the_names_they_always_had(view):
    with patch('beeref.widgets.shortcuts_hint.sys.platform', 'win32'):
        said = labels(ShortcutsHint(view))
    assert '<b>Ctrl + Shift + T</b>' in said
    assert '<b>Alt + drag</b>' in said


def test_closing_hides_it(view):
    hint = view.shortcuts_hint
    hint.on_close_clicked()
    assert hint.isVisible() is False


def test_closing_does_not_stop_it_returning(view, settings):
    """Closing is for now; the checkbox is for good."""

    hint = view.shortcuts_hint
    hint.on_close_clicked()
    assert hint.wanted_on_startup() is True


def test_dont_show_again(view, settings):
    hint = view.shortcuts_hint
    hint.on_hide_changed(Qt.CheckState.Checked.value)
    assert hint.wanted_on_startup() is False

    hint.on_hide_changed(Qt.CheckState.Unchecked.value)
    assert hint.wanted_on_startup() is True


def test_not_shown_when_switched_off(view, settings):
    settings.setValue(ShortcutsHint.SETTINGS_KEY, False)
    hint = ShortcutsHint(view)
    hint.show_if_wanted()
    assert hint.isVisible() is False


def test_sits_in_the_bottom_left(view):
    view.resize(800, 600)
    hint = view.shortcuts_hint
    hint.reposition()
    assert hint.x() == hint.MARGIN
    assert hint.y() + hint.height() + hint.MARGIN == view.height()


def test_shows_the_version(view):
    """Which build this is has to be readable without opening a dialog."""

    labels = view.shortcuts_hint.findChildren(QtWidgets.QLabel)
    assert any(constants.VERSION in label.text() for label in labels)


def test_help_brings_it_back_after_closing(view):
    """Closing the card must not put the shortcuts out of reach."""

    hint = view.shortcuts_hint
    hint.on_close_clicked()
    assert hint.isVisible() is False

    with patch('beeref.widgets.HelpDialog'):
        view.on_action_help()
    assert hint.isVisible() is True


def test_help_brings_it_back_even_when_switched_off(view):
    """The checkbox governs the startup greeting, not asking for help."""

    hint = view.shortcuts_hint
    hint.hide_box.setChecked(True)
    hint.on_close_clicked()
    assert hint.wanted_on_startup() is False

    with patch('beeref.widgets.HelpDialog'):
        view.on_action_help()
    assert hint.isVisible() is True


def test_checkbox_remembers_what_was_chosen(view):
    """Reopening the card must not show the box unticked when it is on."""

    view.shortcuts_hint.hide_box.setChecked(True)
    fresh = ShortcutsHint(view)
    assert fresh.hide_box.isChecked() is True


def test_draws_its_own_background(view):
    """A plain widget ignores the background its style sheet gives it
    unless asked: the card was words straight over the board."""

    hint = view.shortcuts_hint
    assert hint.testAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    # And the background is the card's colour, not the board showing
    # through: a pixel by its bottom edge, clear of words and corners
    picture = hint.grab().toImage()
    inside = picture.pixelColor(picture.width() // 2, picture.height() - 4)
    color = constants.COLORS['Active:Window']
    assert abs(inside.red() - color[0]) <= 3
    assert abs(inside.green() - color[1]) <= 3
    assert abs(inside.blue() - color[2]) <= 3
