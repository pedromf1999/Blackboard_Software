import base64
from email.message import EmailMessage
import json
import os
import struct
from unittest.mock import MagicMock, patch

from PyQt6 import QtCore
from PyQt6.QtCore import Qt

from beeref import mail_drop
from beeref.items import BeeTextItem


def chromium_pickle(entries):
    """What a Chromium page puts in a drag, the way the new Outlook
    does: a count, then each kind and text as UTF-16, padded to four."""

    body = struct.pack('<I', len(entries))
    for kind, text in entries.items():
        for part in (kind, text):
            data = part.encode('utf-16-le')
            body += struct.pack('<I', len(part)) + data
            body += b'\0' * ((-len(body)) % 4)
    return struct.pack('<I', len(body)) + body


def outlook_drag(subjects, ids):
    rows = {'itemType': 'multimaillistconversationrows',
            'subjects': subjects, 'latestItemIds': ids,
            'rowKeys': ['x'] * len(ids)}
    mimedata = QtCore.QMimeData()
    mimedata.setData(mail_drop.OUTLOOK_FORMAT, chromium_pickle(
        {'multimaillistconversationrows': json.dumps(rows)}))
    # The new Outlook offers an empty list of files as well
    mimedata.setData('text/uri-list', b'')
    return mimedata


def sample_mail(html=False):
    message = EmailMessage()
    message['Subject'] = 'Molas para o protótipo'
    message['From'] = 'Ana Exemplo <ana@example.com>'
    message['To'] = 'pedro@example.com'
    message['Date'] = 'Mon, 21 Dec 2026 12:11:51 +0000'
    text = ('Olá Pedro,\n\nAs molas chegaram.\n\nAna\n\n'
            '________________________________\n'
            'De: Pedro\nAssunto: pedido\n\nTexto antigo')
    if html:
        message.set_content(
            '<p>Olá Pedro,</p><p>As molas <b>chegaram</b>.</p>',
            subtype='html')
    else:
        message.set_content(text)
    message.add_attachment(b'%PDF', maintype='application', subtype='pdf',
                           filename='Guia.pdf')
    return bytes(message)


def drop_event(mimedata):
    event = MagicMock()
    event.mimeData.return_value = mimedata
    event.position.return_value = QtCore.QPointF(10.0, 20.0)
    return event


def notes_on(view):
    return [item for item in view.scene.items()
            if isinstance(item, BeeTextItem)]


def test_chromium_entries_reads_what_outlook_drags():
    raw = chromium_pickle({'a': 'one', 'bc': 'twotwo'})
    assert mail_drop.chromium_entries(raw) == {'a': 'one', 'bc': 'twotwo'}


def test_chromium_entries_of_something_else_is_nothing():
    assert mail_drop.chromium_entries(b'\x01\x02') == {}
    assert mail_drop.chromium_entries(b'\0' * 4 + b'\xff' * 8) == {}


def test_outlook_mails_gives_subject_and_the_address_that_opens_it():
    mails = mail_drop.outlook_mails(
        outlook_drag(['Springs', 'Other'], ['AAk/1+2=', 'BBB']))
    assert mails == [
        ('Springs', 'https://outlook.office365.com/owa/?ItemID='
         'AAk%2F1%2B2%3D&exvsurl=1&viewmodel=ReadMessageItem'),
        ('Other', 'https://outlook.office365.com/owa/?ItemID='
         'BBB&exvsurl=1&viewmodel=ReadMessageItem')]


def test_outlook_mails_of_another_drag_is_nothing():
    mimedata = QtCore.QMimeData()
    mimedata.setText('hello')
    assert mail_drop.outlook_mails(mimedata) == []


def test_read_mail_leaves_out_the_quoted_replies():
    mail = mail_drop.read_mail(sample_mail())
    assert mail['subject'] == 'Molas para o protótipo'
    assert mail['sender'] == 'Ana Exemplo'
    assert mail['date'].strftime('%Y-%m-%d') == '2026-12-21'
    assert mail['text'] == 'Olá Pedro,\n\nAs molas chegaram.\n\nAna'
    assert mail['attachments'] == ['Guia.pdf']


def test_read_mail_of_html_only_gives_its_words():
    mail = mail_drop.read_mail(sample_mail(html=True))
    assert 'As molas chegaram.' in mail['text']
    assert '<b>' not in mail['text']


def test_note_text_says_who_when_what_and_what_came_with_it():
    mail = mail_drop.read_mail(sample_mail())
    text = mail_drop.note_text(mail)
    lines = text.splitlines()
    assert lines[0].startswith('From Ana Exemplo · ')
    assert '21/12/2026' in lines[0]
    assert 'As molas chegaram.' in text
    assert lines[-1] == 'Attachments: Guia.pdf'


def test_note_text_keeps_a_long_email_short():
    mail = {'subject': 's', 'sender': '', 'date': None,
            'text': 'word ' * 1000, 'attachments': []}
    text = mail_drop.note_text(mail)
    assert len(text) <= mail_drop.TEXT_LIMIT + 5
    assert text.endswith(' …')


@patch('PyQt6.QtGui.QDesktopServices.openUrl')
def test_open_mail_opens_the_outlook_address(open_mock):
    assert mail_drop.open_mail({'link': 'https://example.com/m'}) is True
    assert open_mock.call_args.args[0].toString() == 'https://example.com/m'


@patch('PyQt6.QtGui.QDesktopServices.openUrl')
def test_open_mail_writes_out_the_kept_file_and_opens_it(open_mock):
    data = sample_mail()
    mail = {'eml': base64.b64encode(data).decode(), 'name': 'a:b.eml'}
    assert mail_drop.open_mail(mail) is True
    path = open_mock.call_args.args[0].toLocalFile()
    assert os.path.basename(path) == 'a_b.eml'
    with open(path, 'rb') as f:
        assert f.read() == data


def test_drop_from_outlook_puts_a_note_per_email(view):
    view.dragEnterEvent(event := drop_event(outlook_drag(['A'], ['1'])))
    event.acceptProposedAction.assert_called_once()
    view.dropEvent(drop_event(outlook_drag(['Springs', 'Other'],
                                           ['1', '2'])))
    notes = sorted(notes_on(view), key=lambda note: note.pos().y())
    assert [note.title for note in notes] == ['Springs', 'Other']
    assert notes[0].mail['link'].endswith(
        'ItemID=1&exvsurl=1&viewmodel=ReadMessageItem')
    # One under the other, not on top of each other (measured without
    # the handles a selected note grows)
    view.scene.deselect_all_items()
    assert (notes[1].sceneBoundingRect().top()
            > notes[0].sceneBoundingRect().bottom())
    # One step of undo takes them all away
    view.undo_stack.undo()
    assert notes_on(view) == []


@patch('beeref.view.BeeGraphicsView.do_insert_images')
def test_drop_email_file_puts_its_note_and_keeps_the_file(
        insert_mock, view, tmpdir):
    path = str(tmpdir.join('Molas.eml'))
    data = sample_mail()
    with open(path, 'wb') as f:
        f.write(data)
    mimedata = QtCore.QMimeData()
    mimedata.setUrls([QtCore.QUrl.fromLocalFile(path)])
    view.dropEvent(drop_event(mimedata))
    insert_mock.assert_not_called()
    [note] = notes_on(view)
    assert note.title == 'Molas para o protótipo'
    assert 'As molas chegaram.' in note.toPlainText()
    assert base64.b64decode(note.mail['eml']) == data
    assert note.mail['name'] == 'Molas.eml'


@patch('beeref.view.BeeGraphicsView.do_insert_images')
def test_drop_email_file_with_a_picture_inserts_both(
        insert_mock, view, tmpdir, imgfilename3x3):
    path = str(tmpdir.join('Molas.eml'))
    with open(path, 'wb') as f:
        f.write(sample_mail())
    mimedata = QtCore.QMimeData()
    mimedata.setUrls([QtCore.QUrl.fromLocalFile(path),
                      QtCore.QUrl.fromLocalFile(imgfilename3x3)])
    view.dropEvent(drop_event(mimedata))
    assert len(notes_on(view)) == 1
    [(dropped, held)], pos = insert_mock.call_args.args
    held.close()
    assert dropped == os.path.normpath(imgfilename3x3)


def test_note_keeps_its_email_through_the_file(view):
    note = BeeTextItem('x', title='Subject', mail={'link': 'https://a.b'})
    data = note.get_extra_save_data()
    assert data['mail'] == {'link': 'https://a.b'}
    again = BeeTextItem.create_from_data(data=data)
    assert again.mail == {'link': 'https://a.b'}


def test_note_without_email_saves_as_before(view):
    assert 'mail' not in BeeTextItem('x').get_extra_save_data()
    assert BeeTextItem('x').mail_button_rect() is None


def test_envelope_sits_in_the_band_and_keeps_the_title_off_it(view):
    note = BeeTextItem('x', title='Subject', mail={'link': 'https://a.b'})
    note.set_wrap_width(300)
    view.scene.addItem(note)
    button = note.mail_button_rect()
    band = note.header_rect()
    assert band.contains(button)
    assert button.right() < band.right()
    assert note.title_room_kept() > button.width()


@patch('PyQt6.QtGui.QDesktopServices.openUrl')
def test_clicking_the_envelope_opens_the_email(open_mock, view):
    note = BeeTextItem('x', title='Subject', mail={'link': 'https://a.b'})
    view.scene.addItem(note)
    event = MagicMock()
    event.button.return_value = Qt.MouseButton.LeftButton
    event.modifiers.return_value = Qt.KeyboardModifier.NoModifier
    event.pos.return_value = note.mail_button_rect().center()
    note.mousePressEvent(event)
    assert open_mock.call_args.args[0].toString() == 'https://a.b'
    event.accept.assert_called_once()
    assert note.press_answered is True


@patch('PyQt6.QtGui.QDesktopServices.openUrl')
def test_clicking_elsewhere_on_an_email_note_opens_nothing(open_mock, view):
    note = BeeTextItem('x', title='Subject', mail={'link': 'https://a.b'})
    view.scene.addItem(note)
    event = MagicMock()
    event.button.return_value = Qt.MouseButton.LeftButton
    event.modifiers.return_value = Qt.KeyboardModifier.NoModifier
    event.pos.return_value = note.header_rect().topLeft() + QtCore.QPointF(
        2, 2)
    with patch('PyQt6.QtWidgets.QGraphicsTextItem.mousePressEvent'):
        note.mousePressEvent(event)
    open_mock.assert_not_called()


def test_find_bar_offers_emails_as_a_filter(view):
    menu = view.find_bar.stamp
    assert 'mail' in [menu.itemData(i) for i in range(menu.count())]


def test_emails_filter_finds_only_emails(view):
    mail = BeeTextItem('springs', title='A', mail={'link': 'https://a.b'})
    plain = BeeTextItem('springs too')
    view.scene.addItem(mail)
    view.scene.addItem(plain)
    view.set_text_search_stamp('mail')
    # With nothing typed, every email
    view.text_search_query = ''
    assert view.get_text_search_matches() == [mail]
    view.text_search_query = 'springs'
    assert view.get_text_search_matches() == [mail]
    view.text_search_query = 'nothing'
    assert view.get_text_search_matches() == []
    assert view.text_search_description() == '"nothing" in emails'
    view.set_text_search_stamp(None)
    view.text_search_query = 'springs'
    assert len(view.get_text_search_matches()) == 2


def test_outlook_mails_from_the_list_of_single_emails():
    """Dragged from the list of emails rather than of conversations,
    the new Outlook names the drag otherwise, and says which email."""

    rows = {'itemType': 'maillistrow', 'subjects': ['Springs'],
            'latestItemIds': ['LATEST'], 'itemIds': ['THIS'],
            'tableListViewType': 1}
    mimedata = QtCore.QMimeData()
    mimedata.setData(mail_drop.OUTLOOK_FORMAT, chromium_pickle(
        {'maillistrow': json.dumps(rows)}))
    [(subject, link)] = mail_drop.outlook_mails(mimedata)
    assert subject == 'Springs'
    assert 'ItemID=THIS&' in link


def test_outlook_mails_ignores_entries_that_are_not_emails():
    mimedata = QtCore.QMimeData()
    mimedata.setData(mail_drop.OUTLOOK_FORMAT, chromium_pickle(
        {'a': 'not json', 'b': '[1, 2]', 'c': '{"subjects": "x"}'}))
    assert mail_drop.outlook_mails(mimedata) == []
