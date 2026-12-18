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

"""Claude's way into a board: a small MCP server that only reads.

Claude -- the desktop app, or Claude Code -- starts ``Blackboard --mcp``
and talks to it over stdin and stdout, one JSON message per line (MCP's
stdio transport). It answers with the words on a board: notes, titles,
picture captions and stamps, with where on the board they are and when
they were written. It changes nothing: the file is opened read only, and
Blackboard itself need not be running.

Written out here rather than taken from the MCP package for Python: four
tools need a handful of messages, and the package would bring a web
server and a dozen libraries into the application with it.

The pictures themselves are not read, only the rows describing them, so
reading all of a board takes milliseconds: 7 ms for BVR001, whose words
come to some 10,000 tokens.
"""

from collections import defaultdict
import datetime
from html.parser import HTMLParser
import json
import logging
import os
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import unicodedata

from beeref import constants


logger = logging.getLogger(__name__)


# The versions of MCP this speaks. It uses nothing that changed between
# them -- tools that answer in text -- so it agrees to whichever the
# client asks for, and offers the newest when asked for one it does not
# know, which the client may then accept or not.
PROTOCOL_VERSIONS = ('2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25')

INSTRUCTIONS = """\
Blackboard is a board of pictures and notes that its owner, a product \
designer, uses as a visual notebook for design work: notes, picture \
captions, group titles and stamps record what was decided, why, and what \
is still to do. Use these tools to answer questions about a board -- why \
something was done, what was decided, what changed when -- by reading what \
was written on it. Quote the words that answer, say where they are (page \
and group) and when they were written where that is known, and say so \
plainly when the board does not say. Items made before Blackboard 19.4 \
have no dates; the group around them may.\
"""


# -- Reading a board ------------------------------------------------------

class BoardError(Exception):
    """A board that cannot be found or read: said to Claude as it is."""


class WordsFromHtml(HTMLParser):
    """A note's words from the html it keeps, with its lists and tasks
    marked as text: "[x]" for a ticked task, "[ ]" for one still to do,
    "-" for a point, and the cells of a table set apart by "|".

    The plain text a note keeps beside its html has the words, but not
    which tasks are done.
    """

    def __init__(self):
        super().__init__()
        self.lines = ['']
        self.skipping = 0
        self.cells = 0

    def new_line(self):
        if self.lines[-1].strip():
            self.lines.append('')

    def handle_starttag(self, tag, attrs):
        if tag in ('style', 'head', 'title'):
            self.skipping += 1
        elif tag in ('p', 'div', 'br', 'tr', 'h1', 'h2', 'h3', 'h4'):
            self.new_line()
            self.cells = 0
        elif tag == 'li':
            self.new_line()
            classes = dict(attrs).get('class') or ''
            if 'unchecked' in classes:
                self.lines[-1] = '[ ] '
            elif 'checked' in classes:
                self.lines[-1] = '[x] '
            else:
                self.lines[-1] = '- '
        elif tag in ('td', 'th'):
            if self.cells:
                self.lines[-1] += ' | '
            self.cells += 1

    def handle_endtag(self, tag):
        if tag in ('style', 'head', 'title'):
            self.skipping = max(0, self.skipping - 1)

    def handle_data(self, data):
        if self.skipping:
            return
        # A new line in Qt's html is only ever the space between two
        # tags -- a break the note holds is a <br> -- but Qt's own
        # separators of lines and paragraphs can come through as text
        for i, part in enumerate(data.replace('\u2029', '\n')
                                 .replace('\u2028', '\n').split('\n')):
            if i:
                self.new_line()
            self.lines[-1] += part

    def words(self):
        lines = [line.rstrip() for line in self.lines]
        lines = [line for line in lines if line.strip()
                 and line.strip() not in ('-', '[ ]', '[x]')]
        return '\n'.join(lines)


def note_words(data):
    html = data.get('html')
    if isinstance(html, str) and html:
        parser = WordsFromHtml()
        try:
            parser.feed(html)
            parser.close()
            words = parser.words()
            if words:
                return words
        except Exception:
            logger.debug('Unreadable note html, using its plain text')
    text = data.get('text')
    return text.strip() if isinstance(text, str) else ''


def text_of(value):
    return value.strip() if isinstance(value, str) else ''


def a_date(value):
    """A date as kept in the file, if it is one."""

    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.datetime.fromisoformat(value)
    except ValueError:
        return None


class Item:
    """What a board's file says about one of its items, as far as words
    go."""

    def __init__(self, item_id, kind, x, y, data):
        self.id = item_id
        self.kind = kind
        self.x = x or 0
        self.y = y or 0
        self.parent_id = data.get('parent_group')
        self.name = text_of(data.get('name'))
        self.title = text_of(data.get('title'))
        self.text = note_words(data) if kind == 'text' else ''
        self.caption = text_of(data.get('caption'))
        self.filename = text_of(data.get('filename'))
        self.link_title = text_of(data.get('link_title'))
        self.stamp = None
        if kind == 'stamp':
            stamp = text_of(data.get('kind')) or 'stamp'
            words = text_of(data.get('text'))
            self.stamp = f'"{words}"' if words else stamp
        self.pinned = isinstance(data.get('pin'), dict)
        self.created = a_date(data.get('created'))
        self.modified = a_date(data.get('modified')) or self.created
        self.page = None
        self.parent = None
        self.children = []
        self.stamps = []

    @property
    def label(self):
        return {'text': 'Note', 'pixmap': 'Picture', 'group': 'Group',
                'draw': 'Drawing'}.get(self.kind, self.kind.title())

    def has_words(self):
        return bool(self.title or self.text or self.caption
                    or self.link_title or self.name or self.stamps)

    def heading(self):
        """The item in a line: what it is, and its title or name."""

        parts = [f'{self.label} #{self.id}']
        title = self.title or self.name or self.link_title
        if title:
            parts.append(f'"{title}"')
        if self.pinned:
            parts.append('(pinned to the window)')
        if self.stamps:
            counted = []
            for stamp in dict.fromkeys(self.stamps):
                times = self.stamps.count(stamp)
                counted.append(stamp + (f' x{times}' if times > 1 else ''))
            parts.append('[stamped: ' + ', '.join(counted) + ']')
        return ' '.join(parts)

    def body(self):
        """Its words beyond the heading."""

        if self.kind == 'text':
            return self.text
        if self.kind == 'pixmap':
            return self.caption
        return ''

    def dates(self):
        if not self.created and not self.modified:
            return ''
        if not self.created:
            return f'edited {short(self.modified)}'
        if self.modified and self.modified != self.created:
            return f'made {short(self.created)}, edited {short(self.modified)}'
        return f'made {short(self.created)}'

    def path(self):
        """Where it is: its page, and the groups it is inside."""

        steps = []
        parent = self.parent
        while parent is not None:
            steps.append(f'Group "{parent.title or parent.name or parent.id}"')
            parent = parent.parent
        page = f'page "{self.page}"' if self.page else 'the board'
        return ' > '.join([page] + list(reversed(steps)))

    def searchable(self):
        return folded(' '.join([self.title, self.name, self.text,
                                self.caption, self.link_title,
                                ' '.join(self.stamps)]))


def short(when):
    return when.strftime('%Y-%m-%d %H:%M') if when else '?'


def folded(text):
    """Words as a search sees them: without case or accents, so that
    "Bateria" finds "baterias" and "furacao" finds "Furação"."""

    text = unicodedata.normalize('NFKD', text.casefold())
    return ''.join(c for c in text if not unicodedata.combining(c))


class Board:
    """The words of a board, read from its file."""

    def __init__(self, path):
        self.path = path
        self.name = pathlib.Path(path).stem
        self.items = {}
        self.pages = []
        self.saved_by = None
        self.read()

    def connect(self):
        if not os.path.isfile(self.path):
            raise BoardError(f'There is no board at {self.path}')
        uri = pathlib.Path(self.path).resolve().as_uri() + '?mode=ro'
        try:
            # A while to wait, should Blackboard be saving it right now
            return sqlite3.connect(uri, uri=True, timeout=10)
        except sqlite3.Error as e:
            raise BoardError(f'Could not open {self.path}: {e}') from e

    def read(self):
        connection = self.connect()
        try:
            tables = {row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if 'items' not in tables:
                raise BoardError(f'{self.path} is not a Blackboard board')
            meta = {}
            if 'blackboard_meta' in tables:
                meta = dict(connection.execute(
                    "SELECT key, value FROM blackboard_meta WHERE key IN "
                    "('saved_by_version', 'sheets')").fetchall())
            on_page = {}
            if 'blackboard_item_sheets' in tables:
                on_page = dict(connection.execute(
                    'SELECT item_id, sheet_id FROM blackboard_item_sheets'))
            rows = connection.execute(
                'SELECT id, type, x, y, data FROM items').fetchall()
        except sqlite3.Error as e:
            raise BoardError(f'Could not read {self.path}: {e}') from e
        finally:
            connection.close()

        self.saved_by = meta.get('saved_by_version')
        names = self.page_names(meta.get('sheets'))
        self.pages = list(names.values())
        first = self.pages[0]
        for item_id, kind, x, y, data in rows:
            try:
                data = json.loads(data) if data else {}
            except ValueError:
                data = {}
            if not isinstance(data, dict):
                data = {}
            item = Item(item_id, kind, x, y, data)
            item.page = names.get(on_page.get(item_id), first)
            self.items[item_id] = item
        for item in self.items.values():
            parent = self.items.get(item.parent_id)
            if parent is None:
                continue
            if item.kind == 'stamp':
                parent.stamps.append(item.stamp)
            else:
                item.parent = parent
                parent.children.append(item)

    @staticmethod
    def page_names(saved):
        """The pages by their ids, in the order of their tabs."""

        try:
            sheets = json.loads(saved)['sheets'] if saved else None
        except (ValueError, TypeError, KeyError):
            sheets = None
        names = {}
        for sheet in sheets if isinstance(sheets, list) else []:
            if isinstance(sheet, dict) and isinstance(sheet.get('id'), int):
                names[sheet['id']] = str(sheet.get('name') or
                                         f'Page {len(names) + 1}')
        return names or {1: 'Page 1'}

    def worded(self):
        """The items with words of their own, groups included."""

        return [item for item in self.items.values()
                if item.kind != 'stamp' and item.has_words()]

    @staticmethod
    def in_reading_order(items):
        """Down the board, then across: near enough to how it is read,
        without the sizes of the pictures, which are not read."""

        return sorted(items, key=lambda item: (round(item.y / 50), item.x))

    def undated(self):
        """How many items with words say nothing of when they were made,
        by kind."""

        counts = defaultdict(int)
        for item in self.worded():
            if not item.created and not item.modified:
                counts[item.label.lower() + 's'] += 1
        return ', '.join(f'{n} {kind}' for kind, n in sorted(counts.items()))

    def about(self):
        counts = defaultdict(int)
        for item in self.worded():
            counts[item.label.lower() + 's'] += 1
        made = ', '.join(f'{n} {kind}' for kind, n in sorted(counts.items()))
        saved = datetime.datetime.fromtimestamp(os.path.getmtime(self.path))
        version = f' by Blackboard {self.saved_by}' if self.saved_by else ''
        return (f'Board "{self.name}" ({self.path}), last saved '
                f'{short(saved)}{version}. {len(self.pages)} page(s); with '
                f'words: {made}.')


# -- What Claude can ask --------------------------------------------------

def recent_boards():
    """The boards opened on this computer, the latest first; only those
    still there."""

    from beeref.config import BeeSettings
    return [path for path in BeeSettings().get_recent_files(
        existing_only=True) if isinstance(path, str)]


def find_board(board=None):
    """The board asked for: a file, or a name among the boards opened on
    this computer, or else the one opened last."""

    if board and os.path.isfile(board):
        return Board(board)
    recent = recent_boards()
    if board:
        wanted = folded(board)
        for path in recent:
            if wanted in folded(pathlib.Path(path).stem):
                return Board(path)
        raise BoardError(
            f'No board called "{board}" was opened on this computer. '
            f'The ones that were: {", ".join(recent) or "none"}. A full '
            'path to a .blk file can be given instead.')
    if not recent:
        raise BoardError('No board has been opened in Blackboard on this '
                         'computer yet. Give the full path to a .blk file.')
    return Board(recent[0])


def list_boards():
    recent = recent_boards()
    if not recent:
        return 'No board has been opened in Blackboard on this computer.'
    lines = ['Boards opened in Blackboard on this computer, the latest '
             'first:']
    for path in recent:
        saved = datetime.datetime.fromtimestamp(os.path.getmtime(path))
        size = os.path.getsize(path) / 2**20
        lines.append(f'- {pathlib.Path(path).stem}: {path} '
                     f'({size:.0f} MB, last saved {short(saved)})')
    return '\n'.join(lines)


def indented(text, depth):
    pad = '  ' * depth
    return '\n'.join(pad + line for line in text.splitlines())


def read_board(board=None, page=None):
    found = find_board(board)
    lines = [found.about(),
             'Dates are when an item was made and last edited, where known.']
    undated = found.undated()
    if undated:
        lines.append(f'Without dates, being older than Blackboard 19.4: '
                     f'{undated}.')
    pages = found.pages
    if page:
        pages = [name for name in pages if folded(page) in folded(name)]
        if not pages:
            raise BoardError(f'No page called "{page}". The pages: '
                             f'{", ".join(found.pages)}')

    def write(item, depth):
        if item.kind == 'stamp':
            return
        if not item.has_words() and not any(
                child.has_words() or child.children
                for child in item.children):
            return
        dates = item.dates()
        lines.append('  ' * depth + '- ' + item.heading()
                     + (f' ({dates})' if dates else ''))
        if item.body():
            lines.append(indented(item.body(), depth + 2))
        for child in found.in_reading_order(item.children):
            write(child, depth + 1)

    for name in pages:
        lines.append('')
        lines.append(f'## Page "{name}"')
        roots = [item for item in found.items.values()
                 if item.page == name and item.parent is None]
        for item in found.in_reading_order(roots):
            write(item, 0)
    return '\n'.join(lines)


def search_board(query, board=None, limit=15):
    found = find_board(board)
    words = [folded(word) for word in str(query).split() if word.strip()]
    if not words:
        raise BoardError('Nothing to look for: give some words.')
    scored = []
    for item in found.worded():
        own = item.searchable()
        around = folded(' '.join(
            f'{p.title} {p.name}' for p in ancestors(item)))
        here = sum(1 for word in words if word in own)
        near = sum(1 for word in words if word in own or word in around)
        if near:
            scored.append((here, near, item.modified or datetime.datetime.min,
                           item))
    every = [s for s in scored if s[1] == len(words)]
    chosen = every or scored
    chosen.sort(key=lambda s: (s[0], s[1], s[2]), reverse=True)
    if not chosen:
        return (f'Nothing on {found.name} says "{query}". Try other words, '
                'or the start of a word ("bater" finds "baterias"), or read '
                'the whole board.')
    shown = f', the first {limit} shown' if len(chosen) > limit else ''
    lines = [f'{len(chosen)} found on {found.name} for "{query}"{shown}:']
    if not every:
        lines.append(f'Nothing has all of "{query}"; these have some of it.')
    for _, _, _, item in chosen[:limit]:
        dates = item.dates()
        lines.append('')
        lines.append(f'- {item.heading()} in {item.path()}'
                     + (f' ({dates})' if dates else ''))
        body = item.body()
        if body:
            if len(body) > 1500:
                body = body[:1500] + ' [...]'
            lines.append(indented(body, 2))
    return '\n'.join(lines)


def ancestors(item):
    parent = item.parent
    while parent is not None:
        yield parent
        parent = parent.parent


def a_day(value, end=False):
    if not value:
        return None
    try:
        day = datetime.date.fromisoformat(str(value)[:10])
    except ValueError as e:
        raise BoardError(f'Not a date: {value}. Use YYYY-MM-DD.') from e
    moment = datetime.datetime.combine(day, datetime.time())
    return moment + datetime.timedelta(days=1) if end else moment


def board_timeline(board=None, since=None, until=None, limit=60):
    found = find_board(board)
    start, end = a_day(since), a_day(until, end=True)
    events = []
    for item in found.worded():
        if item.created:
            events.append((item.created, 'made', item))
        if item.modified and item.modified != item.created:
            events.append((item.modified, 'edited', item))
    events = [event for event in events
              if (start is None or event[0] >= start)
              and (end is None or event[0] < end)]
    events.sort(key=lambda event: event[0], reverse=True)
    span = ''
    if since or until:
        span = f' from {since or "the start"} to {until or "now"}'
    lines = [f'What was made and edited on {found.name}{span}, the latest '
             f'first ({len(events)}'
             + (f', the first {limit} shown' if len(events) > limit else '')
             + '):']
    for when, what, item in events[:limit]:
        body = item.body().replace('\n', ' / ')
        if len(body) > 200:
            body = body[:200] + ' [...]'
        lines.append(f'- {short(when)} {what}: {item.heading()} in '
                     f'{item.path()}' + (f': {body}' if body else ''))
    undated = found.undated()
    if undated:
        lines.append(f'\nNot in the timeline, being older than Blackboard '
                     f'19.4 and so without dates: {undated}.')
    return '\n'.join(lines)


BOARD = {
    'type': 'string',
    'description': ('Which board: its name, as list_boards gives it (e.g. '
                    '"BVR001"), or the full path to a .blk file. Leave it '
                    'out for the board opened last on this computer.'),
}

TOOLS = [
    {
        'name': 'list_boards',
        'description': ('The Blackboard boards opened on this computer, the '
                        'latest first, with where they are and when they '
                        'were last saved.'),
        'inputSchema': {'type': 'object', 'properties': {}},
        'call': lambda args: list_boards(),
    },
    {
        'name': 'read_board',
        'description': (
            'Everything written on a Blackboard board -- notes (with which '
            'tasks are done: [x] done, [ ] to do), titles, picture '
            'captions, stamps -- by page and group, in reading order, with '
            'when each was made and last edited where known. A large '
            'board is about 10,000 tokens. Best for questions any note '
            'might answer, such as why something was done or decided, '
            'since the answer may not use the words of the question.'),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'board': BOARD,
                'page': {'type': 'string',
                         'description': 'Only this page, by name.'},
            },
        },
        'call': lambda args: read_board(args.get('board'),
                                        args.get('page')),
    },
    {
        'name': 'search_board',
        'description': (
            'Find the notes, captions and titles on a board holding some '
            'words, with where they are and when they were written. Words '
            'match anywhere in a word, ignoring case and accents: use '
            'stems ("bater" finds "bateria" and "baterias") and try other '
            'phrasings or languages (the board mixes Portuguese and '
            'English) before deciding it is not there.'),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'query': {'type': 'string',
                          'description': 'The words to look for.'},
                'board': BOARD,
                'limit': {'type': 'integer', 'minimum': 1,
                          'description': 'At most this many; 15 if not '
                                         'given.'},
            },
            'required': ['query'],
        },
        'call': lambda args: search_board(args.get('query', ''),
                                          args.get('board'),
                                          int(args.get('limit') or 15)),
    },
    {
        'name': 'board_timeline',
        'description': (
            'What was made and edited on a board, the latest first, between '
            'two dates if given: what was being worked on, and when. Only '
            'items made or edited from Blackboard 19.4 on have dates; '
            'groups have had them for longer.'),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'board': BOARD,
                'since': {'type': 'string',
                          'description': 'From this day, YYYY-MM-DD.'},
                'until': {'type': 'string',
                          'description': 'To this day, YYYY-MM-DD, '
                                         'included.'},
                'limit': {'type': 'integer', 'minimum': 1,
                          'description': 'At most this many; 60 if not '
                                         'given.'},
            },
        },
        'call': lambda args: board_timeline(
            args.get('board'), args.get('since'), args.get('until'),
            int(args.get('limit') or 60)),
    },
]


# -- Talking MCP ----------------------------------------------------------

def answer(message):
    """The reply to one message from the client, or None for a
    notification, which is not replied to."""

    if not isinstance(message, dict):
        return error(None, -32600, 'Not a JSON-RPC message')
    method = message.get('method')
    asked = 'id' in message
    if not asked:
        return None
    ident = message['id']
    params = message.get('params') or {}
    if method == 'initialize':
        wanted = params.get('protocolVersion')
        version = (wanted if wanted in PROTOCOL_VERSIONS
                   else PROTOCOL_VERSIONS[-1])
        return result(ident, {
            'protocolVersion': version,
            'capabilities': {'tools': {}},
            'serverInfo': {'name': 'blackboard',
                           'title': constants.APPNAME,
                           'version': constants.VERSION},
            'instructions': INSTRUCTIONS,
        })
    if method == 'ping':
        return result(ident, {})
    if method == 'tools/list':
        return result(ident, {'tools': [
            {key: value for key, value in tool.items() if key != 'call'}
            for tool in TOOLS]})
    if method == 'tools/call':
        name = params.get('name')
        tool = next((tool for tool in TOOLS if tool['name'] == name), None)
        if tool is None:
            return error(ident, -32602, f'No tool called {name}')
        try:
            text = tool['call'](params.get('arguments') or {})
            failed = False
        except BoardError as e:
            text, failed = str(e), True
        except Exception as e:
            logger.exception(f'{name} failed')
            text, failed = f'{name} failed: {e}', True
        return result(ident, {'content': [{'type': 'text', 'text': text}],
                              'isError': failed})
    return error(ident, -32601, f'Unknown method {method}')


def result(ident, value):
    return {'jsonrpc': '2.0', 'id': ident, 'result': value}


def error(ident, code, text):
    return {'jsonrpc': '2.0', 'id': ident,
            'error': {'code': code, 'message': text}}


def streams():
    """Where the client's messages come from and the replies go: the
    pipes Claude started this with.

    Blackboard on Windows is a windowed program, and Python gives such a
    program no sys.stdin and sys.stdout of its own even when it is
    handed pipes -- so the pipes are opened by their numbers instead.
    """

    incoming = (sys.stdin.buffer if sys.stdin is not None
                else os.fdopen(0, 'rb', buffering=0))
    outgoing = (sys.stdout.buffer if sys.stdout is not None
                else os.fdopen(1, 'wb', buffering=0))
    return incoming, outgoing


# -- Telling Claude where to find this --------------------------------------

SERVER_NAME = 'blackboard'


def installed_program():
    """Where Install.cmd puts Blackboard: always the same place, so what
    Claude is told stays true through every update."""

    local = os.environ.get('LOCALAPPDATA')
    if sys.platform != 'win32' or not local:
        return None
    return os.path.join(local, 'Programs', 'Blackboard', 'Blackboard.exe')


def server_command():
    """How Claude is to start Blackboard to ask it about boards.

    A build names the installed copy, if there is one, rather than
    itself: it may be a copy unzipped in Downloads, there today and
    gone tomorrow. Run from the source, as while developing it, it
    names the source -- through pythonw, which opens no console window
    whenever Claude starts it.
    """

    if getattr(sys, 'frozen', False):
        installed = installed_program()
        if installed and os.path.isfile(installed):
            return installed, ['--mcp']
        return sys.executable, ['--mcp']
    python = sys.executable
    quiet = os.path.join(os.path.dirname(python), 'pythonw.exe')
    if sys.platform == 'win32' and os.path.isfile(quiet):
        python = quiet
    return python, ['-m', 'beeref', '--mcp']


def claude_app_settings():
    """The settings files of the Claude app on this computer: where it
    is told of MCP servers to start."""

    home = pathlib.Path.home()
    if sys.platform == 'win32':
        local = pathlib.Path(os.environ.get('LOCALAPPDATA')
                             or home / 'AppData' / 'Local')
        roaming = pathlib.Path(os.environ.get('APPDATA')
                               or home / 'AppData' / 'Roaming')
        # The app from the Microsoft Store keeps its settings in a
        # Claude-Data folder, and leaves a note in the old one saying
        # they moved
        folders = [folder for folder in sorted(
            local.glob('Claude-Data/claude_*'))
            if (folder / 'claude_desktop_config.json').is_file()]
        folders.append(roaming / 'Claude')
    elif sys.platform == 'darwin':
        folders = [home / 'Library' / 'Application Support' / 'Claude']
    else:
        folders = [home / '.config' / 'Claude']
    return [folder / 'claude_desktop_config.json' for folder in folders
            if folder.is_dir()
            and not any(folder.glob('.user-data-left.*'))]


def tell_claude_app(path, command, args):
    """Add Blackboard to the MCP servers in a settings file of the Claude
    app, keeping everything else in it as it was. True if it changed."""

    settings = {}
    if path.exists():
        with open(path, encoding='utf-8') as f:
            settings = json.load(f)
        if not isinstance(settings, dict):
            raise ValueError('not the settings it should be')
    servers = settings.get('mcpServers')
    if not isinstance(servers, dict):
        servers = settings['mcpServers'] = {}
    entry = {'command': command, 'args': args}
    if servers.get(SERVER_NAME) == entry:
        return False
    servers[SERVER_NAME] = entry
    # Written aside and then put in its place, so that the app never
    # finds half a file
    written = path.with_name(path.name + '.blackboard')
    with open(written, 'w', encoding='utf-8') as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)
    os.replace(written, path)
    return True


def claude_code_program():
    """Claude Code's own program, which keeps its settings: on the PATH,
    or inside the Claude app, which brings one with it."""

    found = shutil.which('claude')
    if found:
        return found
    home = pathlib.Path.home()
    candidates = [home / '.local' / 'bin' / 'claude.exe',
                  home / '.local' / 'bin' / 'claude',
                  home / '.claude' / 'local' / 'claude']
    if sys.platform == 'win32':
        local = pathlib.Path(os.environ.get('LOCALAPPDATA')
                             or home / 'AppData' / 'Local')
        candidates += local.glob(
            'Claude-Data/claude_*/claude-code/*/*/claude.exe')
    present = [path for path in candidates if path.is_file()]
    if not present:
        return None
    return str(max(present, key=lambda path: path.stat().st_mtime))


def run_claude_code(program, *args):
    no_window = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    return subprocess.run([program, *args], capture_output=True,
                          timeout=120, creationflags=no_window)


def tell_claude_code(program, command, args):
    """Add Blackboard to Claude Code's MCP servers, for every folder it
    is used in, through its own `claude mcp` -- its settings file is
    rewritten by every running Claude Code, and an edit made beside them
    could be lost."""

    # Adding a name already there fails, so whatever it was is let go
    run_claude_code(program, 'mcp', 'remove', '--scope', 'user',
                    SERVER_NAME)
    done = run_claude_code(program, 'mcp', 'add', '--scope', 'user',
                           SERVER_NAME, '--', command, *args)
    if done.returncode != 0:
        said = (done.stderr or done.stdout or b'').decode(
            'utf-8', 'replace').strip()
        raise RuntimeError(said or f'claude mcp add gave {done.returncode}')


def connect_claude():
    """Tell the Claude app and Claude Code how to start Blackboard to
    read boards. What was done, a line for each, and whether all went
    well."""

    command, args = server_command()
    lines = [f'Claude will start: {command} {" ".join(args)}', '']
    ok = True
    places = claude_app_settings()
    if not places:
        lines.append('Claude app: not found on this computer.')
    for path in places:
        try:
            changed = tell_claude_app(path, command, args)
        except Exception as e:
            logger.exception(f'Could not change {path}')
            lines.append(f'Claude app: could not change {path}: {e}')
            ok = False
        else:
            lines.append('Claude app: ' + (
                f'added to {path}. Quit and reopen the Claude app.'
                if changed else 'already connected.'))
    program = claude_code_program()
    if program is None:
        lines.append('Claude Code: not found on this computer.')
    else:
        try:
            tell_claude_code(program, command, args)
        except Exception as e:
            logger.exception('Could not add to Claude Code')
            lines.append(f'Claude Code: could not add it: {e}')
            ok = False
        else:
            lines.append('Claude Code: added, for every folder. New '
                         'sessions will have it.')
    logger.info('Connecting Claude: ' + ' | '.join(lines))
    return '\n'.join(lines), ok


# -- Serving --------------------------------------------------------------

def serve(incoming=None, outgoing=None):
    """Answer the client until it closes the pipe."""

    if incoming is None or outgoing is None:
        incoming, outgoing = streams()
    logger.info(f'Serving boards over MCP, version {constants.VERSION}')
    for line in incoming:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line.decode('utf-8'))
        except ValueError:
            reply = error(None, -32700, 'Not JSON')
        else:
            if isinstance(message, list):
                # A batch, which the 2025-03-26 version allowed
                replies = [answer(one) for one in message]
                reply = [one for one in replies if one is not None] or None
            else:
                reply = answer(message)
        if reply is not None:
            outgoing.write(json.dumps(reply, ensure_ascii=False)
                           .encode('utf-8') + b'\n')
            outgoing.flush()
    logger.info('MCP client gone')
