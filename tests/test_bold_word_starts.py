"""Word starts in bold: drawn by a font of their own, while nothing in
the notes changes."""

import pytest
from PyQt6 import QtCore, QtGui

from beeref import reading
from beeref.actions.actions import actions
from beeref.assets import BeeAssets
from beeref.items import BeePixmapItem, BeeTextItem


@pytest.fixture(autouse=True)
def off_afterwards():
    yield
    reading.set_on(False)


@pytest.fixture
def fonts(qapp):
    BeeAssets._instance = None
    BeeAssets()


WORDS = 'a de que casa porta janela cadeira desenvolvimento'
# How many letters of each of those come out bold
BOLD = [1, 1, 1, 2, 3, 3, 4, 6]
# What words in the note font name while it is on: the reading font,
# then what they named before
SHOWN = (reading.READING_FONT, reading.NOTE_FONT)


def glyphs(family, text, bold=False):
    font = QtGui.QFont(family)
    font.setPointSizeF(20)
    font.setBold(bold)
    layout = QtGui.QTextLayout(text, font)
    layout.beginLayout()
    layout.createLine()
    layout.endLayout()
    return [index for run in layout.glyphRuns()
            for index in run.glyphIndexes()]


def families(item):
    """The fonts of each piece of a note's words."""

    found = set()
    block = item.document().begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            found.add(tuple(it.fragment().charFormat().fontFamilies()))
            it += 1
        block = block.next()
    return found


def note(view, words='some words in a note', width=None):
    item = BeeTextItem(words)
    view.scene.addItem(item)
    if width:
        item.setTextWidth(width)
    # As every note on an opened board is: each piece of its words
    # naming the font, rather than taking the note's own
    item.setHtml(item.toHtml())
    return item


# The font

def test_the_font_is_shipped_and_known_to_qt(fonts):
    names = {path.name for path in BeeAssets.PATH.joinpath('fonts').iterdir()}
    assert 'BlackboardReading-Regular.ttf' in names
    assert 'BlackboardReading-Bold.ttf' in names
    styles = QtGui.QFontDatabase.styles(reading.READING_FONT)
    assert 'Regular' in styles
    assert 'Bold' in styles


def test_it_is_never_offered_as_a_font_to_write_in(fonts):
    assert BeeAssets().font_family == 'Ranade'


def test_the_start_of_each_word_comes_out_bold(fonts):
    # The font it was made from has no twins: where the two differ, a
    # letter was swapped for its bold twin
    plain = glyphs(BeeAssets.STAND_IN_FONT, WORDS)
    shown = glyphs(reading.READING_FONT, WORDS)
    assert len(plain) == len(shown) == len(WORDS)
    swapped = ''.join('B' if a != b else ('-' if char != ' ' else ' ')
                      for a, b, char in zip(plain, shown, WORDS))
    assert [len(word.rstrip('-')) for word in swapped.split()] == BOLD
    # Always the first letters, and nothing after them
    assert all(set(word.lstrip('B')) <= {'-'} for word in swapped.split())


def test_accented_letters_count_as_letters(fonts):
    plain = glyphs(BeeAssets.STAND_IN_FONT, 'ação água')
    shown = glyphs(reading.READING_FONT, 'ação água')
    assert [a != b for a, b in zip(plain, shown)] == [
        True, True, False, False, False, True, True, False, False]


def test_the_bold_letters_take_no_more_room(fonts):
    sentence = 'Leitura rápida: o início de cada palavra fica a negrito.'
    for size in (9, 15, 40):
        widths = set()
        for family in (BeeAssets.STAND_IN_FONT, reading.READING_FONT):
            font = QtGui.QFont(family)
            font.setPointSizeF(size)
            widths.add(QtGui.QFontMetricsF(font).horizontalAdvance(sentence))
        assert len(widths) == 1


def test_bold_words_stay_plainly_bold(fonts):
    assert (glyphs(reading.READING_FONT, WORDS, bold=True)
            == glyphs(BeeAssets.STAND_IN_FONT, WORDS, bold=True))


# Turning it on and off

def test_it_is_off_to_begin_with(view):
    assert reading.is_on() is False
    assert families(note(view)) == {(reading.NOTE_FONT,)}


def test_turning_it_on_draws_notes_in_the_font(view):
    item = note(view)
    view.on_action_bold_word_starts(True)
    assert families(item) == {SHOWN}
    view.on_action_bold_word_starts(False)
    assert families(item) == {(reading.NOTE_FONT,)}


def test_notes_on_every_page_follow(view):
    first = note(view)
    view.on_action_new_sheet()
    second = note(view)
    view.on_action_bold_word_starts(True)
    assert families(first) == {SHOWN}
    assert families(second) == {SHOWN}


def test_nothing_moves(view):
    item = note(view, 'some words that wrap onto a few lines in a narrow '
                'note, to see that they break in the same places', 120)
    lines = item.document().lineCount()
    size = item.document().size()
    view.on_action_bold_word_starts(True)
    assert item.document().lineCount() == lines
    assert item.document().size().height() == size.height()


def test_another_font_is_left_alone(view):
    item = note(view, 'one two')
    cursor = item.textCursor()
    cursor.setPosition(0)
    cursor.setPosition(3, QtGui.QTextCursor.MoveMode.KeepAnchor)
    item.setTextCursor(cursor)
    item.apply_font_family('Ranade')
    view.on_action_bold_word_starts(True)
    assert families(item) == {('Ranade',), SHOWN}


def test_words_named_by_a_list_follow_if_drawn_in_the_note_font(view):
    # As words copied from a web page come: the page's own font first,
    # which this computer does not have, and the note font further on
    web = ['some-web-font', 'system-ui', reading.NOTE_FONT, 'sans-serif']
    item = note(view, 'from the web')
    cursor = item.textCursor()
    cursor.select(QtGui.QTextCursor.SelectionType.Document)
    charformat = QtGui.QTextCharFormat()
    charformat.setFontFamilies(web)
    cursor.mergeCharFormat(charformat)
    before = item.toHtml()
    view.on_action_bold_word_starts(True)
    assert families(item) == {tuple([reading.READING_FONT] + web)}
    assert item.toHtml() == before
    view.on_action_bold_word_starts(False)
    assert families(item) == {tuple(web)}


def test_words_in_a_font_this_computer_lacks_are_left_alone(view):
    # Drawn in whatever stands in for it, which is not the note font
    item = note(view, 'odd font')
    item.apply_font_family('A Font Nobody Has')
    view.on_action_bold_word_starts(True)
    assert families(item) == {('A Font Nobody Has',)}


def test_turning_it_off_gives_back_exactly_what_was_there(view):
    item = note(view, 'one\n\nthree')
    before = super(BeeTextItem, item).toHtml()
    view.on_action_bold_word_starts(True)
    view.on_action_bold_word_starts(False)
    assert super(BeeTextItem, item).toHtml() == before


def test_words_that_name_the_font_are_not_rewritten(view):
    item = note(view, "the 'Blackboard Reading' font")
    view.on_action_bold_word_starts(True)
    assert "'Blackboard Reading' font" in item.toHtml()
    assert item.toPlainText() == "the 'Blackboard Reading' font"


def test_an_empty_line_follows_too(view):
    item = note(view, 'one\n\nthree')
    view.on_action_bold_word_starts(True)
    empty = item.document().findBlockByNumber(1)
    assert tuple(empty.charFormat().fontFamilies()) == SHOWN


# What leaves a note is as it was

def test_what_is_saved_is_the_same_either_way(view):
    item = note(view)
    before = item.get_extra_save_data()
    view.on_action_bold_word_starts(True)
    after = item.get_extra_save_data()
    assert after == before
    assert reading.READING_FONT not in after['html']


def test_turning_it_on_is_not_a_change_to_the_board(view):
    note(view)
    view.undo_stack.setClean()
    view.on_action_bold_word_starts(True)
    assert view.undo_stack.isClean()
    assert view.undo_stack.count() == 0


def test_copying_out_names_the_note_font(view):
    item = note(view, 'first line\nsecond line')
    view.on_action_bold_word_starts(True)
    item.enter_edit_mode()
    cursor = item.textCursor()
    cursor.select(QtGui.QTextCursor.SelectionType.Document)
    item.setTextCursor(cursor)
    mimedata = item.selection_for_other_programs()
    assert reading.READING_FONT not in mimedata.html()
    assert reading.READING_FONT not in bytes(
        mimedata.data(item.NOTE_FORMAT)).decode('utf-8')

    cursor.setPosition(0)
    cursor.setPosition(5, QtGui.QTextCursor.MoveMode.KeepAnchor)
    item.setTextCursor(cursor)
    mimedata = item.selection_for_other_programs()
    assert reading.READING_FONT not in mimedata.html()


# What comes into a note while it is on

def test_a_new_note_is_drawn_in_it(view):
    view.on_action_bold_word_starts(True)
    item = note(view)
    assert families(item) == {SHOWN}
    assert BeeTextItem('fresh').font().family() == reading.READING_FONT


def test_text_put_back_by_undo_is_drawn_in_it(view):
    item = note(view, 'before')
    old = item.toHtml()
    view.on_action_bold_word_starts(True)
    item.setHtml(old)
    assert families(item) == {SHOWN}


def test_pasted_words_are_drawn_in_it(view):
    source = note(view, 'pasted words')
    page = source.toHtml()
    view.on_action_bold_word_starts(True)
    item = note(view, 'here: ')
    item.enter_edit_mode()
    cursor = item.textCursor()
    cursor.movePosition(QtGui.QTextCursor.MoveOperation.End)
    item.setTextCursor(cursor)
    mimedata = QtCore.QMimeData()
    mimedata.setHtml(page)
    assert item.paste_mimedata(mimedata) is True
    assert 'pasted words' in item.toPlainText()
    assert families(item) == {SHOWN}


def test_undoing_a_paste_takes_the_font_back_with_it(view):
    view.on_action_bold_word_starts(True)
    item = note(view, 'here: ')
    item.enter_edit_mode()
    cursor = item.textCursor()
    cursor.movePosition(QtGui.QTextCursor.MoveOperation.End)
    item.setTextCursor(cursor)
    mimedata = QtCore.QMimeData()
    mimedata.setHtml(BeeTextItem('pasted').toHtml())
    item.paste_mimedata(mimedata)
    item.document().undo()
    assert item.toPlainText() == 'here: '
    assert families(item) == {SHOWN}


def test_switching_back_to_the_note_font_keeps_it_on(view):
    view.on_action_bold_word_starts(True)
    item = note(view, 'one two')
    item.apply_font_family('Ranade')
    item.apply_font_family(reading.NOTE_FONT)
    assert families(item) == {SHOWN}


# Captions

def test_captions_are_drawn_in_it(view):
    img = QtGui.QImage(200, 100, QtGui.QImage.Format.Format_RGB32)
    item = BeePixmapItem(img)
    item.caption = 'a picture of a chair'
    view.scene.addItem(item)
    assert item.caption_font().family() == reading.NOTE_FONT
    view.on_action_bold_word_starts(True)
    assert item.caption_font().family() == reading.READING_FONT


# The menu

def test_the_menu_entry_has_a_shortcut_and_is_remembered():
    action = actions['bold_word_starts']
    assert action.checkable is True
    assert action.shortcuts == ['Ctrl+Shift+B']
    assert action.settings == 'View/bold_word_starts'


def test_the_menu_entry_turns_it_on_and_remembers(main_window, settings):
    action = actions['bold_word_starts'].qaction
    action.setChecked(True)
    assert reading.is_on() is True
    assert settings.value('View/bold_word_starts', type=bool) is True
    action.setChecked(False)
    assert reading.is_on() is False
