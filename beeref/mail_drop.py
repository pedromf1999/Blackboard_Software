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

"""Emails put on the board as notes.

Two ways in, because the new Outlook gives away very little:

* An email dragged out of the new Outlook (a web page in a window)
  brings only its subject and its id -- no sender, no text, no file.
  It becomes a note with the subject, and the note opens the email in
  Outlook on the web, which is the address Microsoft itself gives for
  that id.
* An email saved as a file (``.eml``) and that file dropped brings
  everything. It becomes a note with the subject, who sent it, when
  and what it says, and the file itself is kept inside the note, so
  the note opens the original, attachments and all.
"""

import base64
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
import json
import logging
import os
import re
import struct
import tempfile
from urllib.parse import quote

from PyQt6 import QtCore, QtGui


logger = logging.getLogger(__name__)


# Where the new Outlook, being Chromium, puts what a web page drags
OUTLOOK_FORMAT = ('application/x-qt-windows-mime;'
                  'value="Chromium Web Custom MIME Data Format"')

# The address Microsoft gives an email by its id (the webLink of the
# Graph API); the other forms of address opened the inbox instead
OUTLOOK_LINK = ('https://outlook.office365.com/owa/?ItemID={id}'
                '&exvsurl=1&viewmodel=ReadMessageItem')

# How much of what an email says goes on its note. Its first message
# is what matters; a whole thread of replies made a note too long to
# have on a board, and the original is a click away.
TEXT_LIMIT = 1500

# Where the replies quoted beneath an email start
QUOTE_STARTS = (
    re.compile(r'^\s*_{8,}\s*$'),
    re.compile(r'^\s*-{2,}\s*(Original Message|Mensagem original)',
               re.IGNORECASE),
    re.compile(r'^\s*(From|De):\s.+', re.IGNORECASE),
    re.compile(r'^\s*(On|Em)\s.+(wrote|escreveu):\s*$', re.IGNORECASE),
)


def chromium_entries(raw):
    """What a Chromium page put in a drag, as a dict of kind to text.

    It comes as a Chromium "pickle": the size of what follows, how many
    entries, then each entry's kind and text, each a count of UTF-16
    letters followed by the letters, padded to four bytes.
    """

    entries = {}
    try:
        count = struct.unpack_from('<I', raw, 4)[0]
        pos = 8
        texts = []
        for _ in range(2 * count):
            length = struct.unpack_from('<I', raw, pos)[0]
            pos += 4
            end = pos + 2 * length
            if end > len(raw):
                raise ValueError('Entry runs past the end')
            texts.append(raw[pos:end].decode('utf-16-le'))
            pos = end + (-end) % 4
    except (struct.error, ValueError, UnicodeDecodeError) as e:
        logger.debug(f'Not a Chromium drag: {e}')
        return {}
    for kind, text in zip(texts[::2], texts[1::2]):
        entries[kind] = text
    return entries


def outlook_mails(mimedata):
    """The emails dragged out of the new Outlook, as (subject, link).

    An empty list for any other drag.
    """

    if not mimedata.hasFormat(OUTLOOK_FORMAT):
        return []
    entries = chromium_entries(bytes(mimedata.data(OUTLOOK_FORMAT)))
    mails = []
    # Whatever the drag is called: the list of conversations makes
    # "multimaillistconversationrows", the list of single emails
    # "maillistrow", and there may be others. What matters is that it
    # holds subjects and the ids of the emails.
    for kind, text in entries.items():
        try:
            rows = json.loads(text)
        except ValueError:
            continue
        if not isinstance(rows, dict):
            continue
        subjects = rows.get('subjects') or []
        # The email itself where the drag says which; a conversation
        # gives its latest email
        ids = rows.get('itemIds') or rows.get('latestItemIds') or []
        if not (isinstance(subjects, list) and isinstance(ids, list)):
            continue
        logger.debug(f'Emails dragged from Outlook as {kind}')
        for subject, item_id in zip(subjects, ids):
            if item_id:
                mails.append((subject or '(no subject)',
                              OUTLOOK_LINK.format(id=quote(item_id,
                                                           safe=''))))
    return mails


def is_mail_file(path):
    return path.lower().endswith('.eml')


def without_quoted_replies(text):
    """What an email says, without the replies quoted under it."""

    lines = text.splitlines()
    for number, line in enumerate(lines):
        if number and any(start.match(line) for start in QUOTE_STARTS):
            lines = lines[:number]
            break
    text = '\n'.join(line.rstrip() for line in lines)
    # Pictures in the text are left out of the plain version as
    # [cid:...] marks, which say nothing on a note
    text = re.sub(r'\[cid:[^\]]*\]', '', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def html_as_text(html):
    document = QtGui.QTextDocument()
    document.setHtml(html)
    return document.toPlainText()


def read_mail(data):
    """An email file's subject, sender, date, words and attachments."""

    message = BytesParser(policy=policy.default).parsebytes(data)
    subject = str(message.get('subject', '') or '').strip()
    sender = ''
    try:
        addresses = message['from'].addresses if message['from'] else ()
        if addresses:
            sender = addresses[0].display_name or addresses[0].addr_spec
    except (AttributeError, IndexError, TypeError):
        sender = str(message.get('from', '') or '')
    date = None
    try:
        if message['date']:
            date = parsedate_to_datetime(str(message['date'])).astimezone()
    except (TypeError, ValueError):
        pass
    text = ''
    body = message.get_body(preferencelist=('plain', 'html'))
    if body is not None:
        try:
            content = body.get_content()
        except (LookupError, ValueError):
            content = ''
        if body.get_content_type() == 'text/html':
            content = html_as_text(content)
        text = without_quoted_replies(content.replace('\u00a0', ' '))
    attachments = [part.get_filename() for part in message.iter_attachments()
                   if part.get_filename()
                   and part.get_content_disposition() == 'attachment']
    return {'subject': subject or '(no subject)', 'sender': sender,
            'date': date, 'text': text, 'attachments': attachments}


def note_text(mail):
    """The words a note made of an email holds, under its subject."""

    lines = []
    said = []
    if mail['sender']:
        said.append(f'From {mail["sender"]}')
    if mail['date']:
        said.append(mail['date'].strftime('%d/%m/%Y %H:%M'))
    if said:
        lines.append(' · '.join(said))
    text = mail['text']
    if len(text) > TEXT_LIMIT:
        text = text[:TEXT_LIMIT].rsplit(' ', 1)[0] + ' …'
    if text:
        lines.extend(['', text])
    if mail['attachments']:
        lines.extend(['', 'Attachments: ' + ', '.join(mail['attachments'])])
    return '\n'.join(lines) or 'Email'


def mail_from_file(path):
    """What a note keeps of an email file: how to open it again."""

    with open(path, 'rb') as f:
        data = f.read()
    return data, {'eml': base64.b64encode(data).decode('ascii'),
                  'name': os.path.basename(path)}


def open_mail(mail):
    """Open the email a note was made of.

    The address of one dragged out of Outlook; the file kept of one
    dropped as a file, written out so the program that opens email
    files can open it.
    """

    if mail.get('link'):
        logger.debug(f'Opening email: {mail["link"]}')
        QtGui.QDesktopServices.openUrl(QtCore.QUrl(mail['link']))
        return True
    if mail.get('eml'):
        folder = os.path.join(tempfile.gettempdir(), 'Blackboard emails')
        os.makedirs(folder, exist_ok=True)
        name = re.sub(r'[\\/:*?"<>|]+', '_', mail.get('name') or 'email.eml')
        if not is_mail_file(name):
            name += '.eml'
        path = os.path.join(folder, name)
        with open(path, 'wb') as f:
            f.write(base64.b64decode(mail['eml']))
        logger.debug(f'Opening email file: {path}')
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))
        return True
    return False
