"""The board's MCP server: what Claude reads of a board, and how it is
spoken to."""

import io
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
from unittest.mock import patch

import pytest
from PyQt6 import QtGui, QtWidgets

from beeref import board_mcp, commands, constants
from beeref.fileio.sql import SQLiteIO
from beeref.items import (
    BeeGroupItem, BeePixmapItem, BeeStampItem, BeeTextItem)
from beeref.scene import BeeGraphicsScene


def picture(caption=''):
    image = QtGui.QImage(40, 30, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(90, 90, 120))
    item = BeePixmapItem(image, filename='photo.png')
    item.caption = caption
    return item


def dated(item, created, modified=None):
    item.created = created
    item.modified = modified or created
    return item


@pytest.fixture
def board(qapp, tmpdir):
    """A board with a group of a note and a stamped picture, a picture
    on its own, an old note without dates, and a second page."""

    path = str(tmpdir.join('Lid study.blk'))
    scene = BeeGraphicsScene(QtGui.QUndoStack())
    note = dated(BeeTextItem(html=(
        '<p>Lid closes on the left</p>'
        '<ul><li class="checked">Order springs</li>'
        '<li class="unchecked">Test the hinge</li></ul>')),
        '2026-12-01T09:00:00', '2026-12-05T16:30:00')
    note.title = 'Hinge'
    battery = dated(picture('Virar baterias ao contrário para ter os '
                            'chargers em baixo'), '2026-12-03T11:15:00')
    group = BeeGroupItem(title='Furação da tampa',
                         created='2026-11-20T08:00:00',
                         modified='2026-12-05T16:30:00')
    old = BeeTextItem('Old idea: a magnet latch')
    old.created = old.modified = None
    alone = dated(picture('INSERT Guide'), '2026-12-10T10:00:00')
    for item in (note, battery, old, alone):
        scene.addItem(item)
    note.setPos(0, 0)
    battery.setPos(0, 200)
    scene.undo_stack.push(commands.GroupItems(scene, [note, battery], group))
    old.setPos(0, 2000)
    alone.setPos(500, 2000)
    stamp = BeeStampItem('check')
    stamp.setParentItem(battery)
    second = dated(BeeTextItem('Second page words'), '2026-12-11T12:00:00')
    scene.addItem(second)
    SQLiteIO(path, scene, create_new=True).write()

    connection = sqlite3.connect(path)
    try:
        connection.execute(
            'INSERT OR REPLACE INTO blackboard_meta (key, value) '
            'VALUES (?, ?)', ('sheets', json.dumps({'current': 1, 'sheets': [
                {'id': 1, 'name': 'Lid', 'color': None},
                {'id': 2, 'name': 'Later', 'color': None}]})))
        connection.execute(
            'CREATE TABLE IF NOT EXISTS blackboard_item_sheets '
            '(item_id INTEGER PRIMARY KEY, sheet_id INTEGER NOT NULL)')
        connection.execute(
            'INSERT INTO blackboard_item_sheets VALUES (?, 2)',
            (second.save_id,))
        connection.commit()
    finally:
        connection.close()
    with patch.object(board_mcp, 'recent_boards', return_value=[path]):
        yield path


def test_reading_a_board_gives_its_words_by_page_and_group(board):
    text = board_mcp.read_board()

    assert text.startswith('Board "Lid study"')
    assert '2 page(s)' in text
    assert text.index('## Page "Lid"') < text.index('## Page "Later"')
    assert text.index('Second page words') > text.index('## Page "Later"')
    group = text.index('Group #')
    assert '"Furação da tampa" (made 2026-11-20 08:00, edited ' \
           '2026-12-05 16:30)' in text
    # Inside the group, a step further in, in reading order
    hinge = text.index('  - Note #')
    assert group < hinge < text.index('Virar baterias')
    assert '"Hinge" (made 2026-12-01 09:00, edited 2026-12-05 16:30)' \
        in text
    assert '[stamped: check]' in text
    assert '(made 2026-12-03 11:15)' in text


def test_a_note_says_which_tasks_are_done(board):
    text = board_mcp.read_board()

    assert 'Lid closes on the left' in text
    assert '[x] Order springs' in text
    assert '[ ] Test the hinge' in text


def test_items_older_than_their_dates_are_counted(board):
    text = board_mcp.read_board()

    assert 'Old idea: a magnet latch' in text
    assert 'Without dates, being older than Blackboard 19.4: 1 notes.' \
        in text


def test_only_one_page_if_asked(board):
    text = board_mcp.read_board(page='later')
    assert 'Second page words' in text
    assert 'Hinge' not in text
    with pytest.raises(board_mcp.BoardError, match='The pages: Lid, Later'):
        board_mcp.read_board(page='nowhere')


def test_search_ignores_case_and_accents_and_takes_stems(board):
    text = board_mcp.search_board('BATER contrario')

    assert text.startswith('1 found on Lid study for "BATER contrario":')
    assert 'Virar baterias ao contrário' in text
    # Where it is, and when it was written
    assert 'in page "Lid" > Group "Furação da tampa"' in text
    assert '(made 2026-12-03 11:15)' in text
    assert '[stamped: check]' in text


def test_search_finds_words_of_the_group_around_an_item(board):
    text = board_mcp.search_board('furacao hinge')
    assert 'Note #' in text and '"Hinge"' in text


def test_with_nothing_having_every_word_some_are_offered(board):
    text = board_mcp.search_board('magnet springs')
    assert 'Nothing has all of "magnet springs"' in text
    assert 'magnet latch' in text and 'Order springs' in text


def test_nothing_found_says_so_and_how_to_look_again(board):
    text = board_mcp.search_board('zeppelin')
    assert text.startswith('Nothing on Lid study says "zeppelin"')


def test_the_timeline_goes_latest_first(board):
    text = board_mcp.board_timeline()
    lines = [line for line in text.splitlines() if line.startswith('- ')]

    assert lines[0].startswith('- 2026-12-11 12:00 made: Note')
    assert 'Second page words' in lines[0]
    assert lines[1].startswith('- 2026-12-10 10:00 made: Picture')
    edits = [line for line in lines if ' edited: ' in line]
    assert edits and all('2026-12-05 16:30' in line for line in edits)
    assert 'without dates: 1 notes.' in text


def test_the_timeline_between_two_days(board):
    text = board_mcp.board_timeline(since='2026-12-03', until='2026-12-05')
    lines = [line for line in text.splitlines() if line.startswith('- ')]

    assert [line[2:18] for line in lines] == [
        '2026-12-05 16:30', '2026-12-05 16:30', '2026-12-03 11:15']
    with pytest.raises(board_mcp.BoardError, match='Use YYYY-MM-DD'):
        board_mcp.board_timeline(since='last week')


def test_boards_are_found_by_name_or_path(board, tmpdir):
    assert board_mcp.find_board().path == board
    assert board_mcp.find_board('LID').path == board
    assert board_mcp.find_board(board).path == board
    with pytest.raises(board_mcp.BoardError, match='No board called'):
        board_mcp.find_board('Gimbal')
    with patch.object(board_mcp, 'recent_boards', return_value=[]):
        with pytest.raises(board_mcp.BoardError, match='No board has been'):
            board_mcp.find_board()


def test_reading_changes_nothing_in_the_file(board):
    before = os.stat(board).st_mtime_ns, open(board, 'rb').read()
    board_mcp.read_board()
    board_mcp.search_board('hinge')
    board_mcp.board_timeline()
    assert (os.stat(board).st_mtime_ns, open(board, 'rb').read()) == before


def test_a_board_from_before_pages_and_dates_reads_too(qapp, tmpdir):
    path = str(tmpdir.join('plain.bee'))
    scene = BeeGraphicsScene(QtGui.QUndoStack())
    scene.addItem(BeeTextItem('Plain words'))
    SQLiteIO(path, scene, create_new=True).write()
    connection = sqlite3.connect(path)
    try:
        connection.execute('DROP TABLE blackboard_meta')
        connection.execute("UPDATE items SET data=json_remove("
                           "data, '$.created', '$.modified')")
        connection.commit()
    finally:
        connection.close()

    text = board_mcp.read_board(path)
    assert '## Page "Page 1"' in text
    assert 'Plain words' in text
    assert 'by Blackboard' not in text


def test_not_a_board_is_said_plainly(qapp, tmpdir):
    path = str(tmpdir.join('notes.txt'))
    with open(path, 'w') as f:
        f.write('hello')
    with pytest.raises(board_mcp.BoardError):
        board_mcp.read_board(path)


# -- Talking MCP

def initialize(version='2025-06-18'):
    return board_mcp.answer({
        'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
        'params': {'protocolVersion': version, 'capabilities': {},
                   'clientInfo': {'name': 'test', 'version': '1'}}})


def test_it_agrees_to_a_version_it_knows_and_offers_its_newest(qapp):
    reply = initialize('2025-06-18')['result']
    assert reply['protocolVersion'] == '2025-06-18'
    assert reply['capabilities'] == {'tools': {}}
    assert reply['serverInfo']['version'] == constants.VERSION
    assert 'product designer' in reply['instructions']
    later = initialize('2031-01-01')['result']
    assert later['protocolVersion'] == board_mcp.PROTOCOL_VERSIONS[-1]


def test_it_lists_its_tools_as_mcp_describes_them(qapp):
    tools = board_mcp.answer(
        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
    tools = tools['result']['tools']
    assert [tool['name'] for tool in tools] == [
        'list_boards', 'read_board', 'search_board', 'board_timeline']
    for tool in tools:
        assert set(tool) == {'name', 'description', 'inputSchema'}
        assert tool['inputSchema']['type'] == 'object'
        json.dumps(tool)


def test_a_tool_answers_in_text(board):
    reply = board_mcp.answer({
        'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
        'params': {'name': 'search_board',
                   'arguments': {'query': 'hinge'}}})
    assert reply['id'] == 3
    result = reply['result']
    assert result['isError'] is False
    assert result['content'][0]['type'] == 'text'
    assert 'Test the hinge' in result['content'][0]['text']


def test_a_board_not_found_is_an_error_claude_can_read(board):
    reply = board_mcp.answer({
        'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
        'params': {'name': 'read_board', 'arguments': {'board': 'Gimbal'}}})
    assert reply['result']['isError'] is True
    assert 'No board called "Gimbal"' in reply['result']['content'][0][
        'text']


def test_unknown_tools_and_methods_are_refused(qapp):
    tool = board_mcp.answer({
        'jsonrpc': '2.0', 'id': 5, 'method': 'tools/call',
        'params': {'name': 'delete_board', 'arguments': {}}})
    assert tool['error']['code'] == -32602
    method = board_mcp.answer(
        {'jsonrpc': '2.0', 'id': 6, 'method': 'resources/write'})
    assert method['error']['code'] == -32601


def test_notifications_get_no_reply_and_ping_an_empty_one(qapp):
    assert board_mcp.answer(
        {'jsonrpc': '2.0', 'method': 'notifications/initialized'}) is None
    assert board_mcp.answer(
        {'jsonrpc': '2.0', 'id': 7, 'method': 'ping'}) == {
            'jsonrpc': '2.0', 'id': 7, 'result': {}}


def test_it_serves_a_line_for_each_message_until_the_pipe_closes(board):
    messages = [
        {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
         'params': {'protocolVersion': '2025-03-26'}},
        {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
        [{'jsonrpc': '2.0', 'id': 2, 'method': 'ping'},
         {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
          'params': {'name': 'board_timeline', 'arguments': {}}}],
    ]
    incoming = io.BytesIO(b''.join(
        json.dumps(m).encode('utf-8') + b'\n' for m in messages)
        + b'not json\n')
    outgoing = io.BytesIO()
    board_mcp.serve(incoming, outgoing)

    replies = [json.loads(line) for line in
               outgoing.getvalue().decode('utf-8').splitlines()]
    assert replies[0]['result']['protocolVersion'] == '2025-03-26'
    # The batch, answered as one
    assert [r['id'] for r in replies[1]] == [2, 3]
    assert 'Second page words' in replies[1][1]['result']['content'][0][
        'text']
    assert replies[2]['error']['code'] == -32700
    assert len(replies) == 3


def test_started_with_mcp_it_opens_no_window_and_writes_only_replies(
        board, tmpdir):
    """The real thing, over pipes, as Claude starts it."""

    server = subprocess.run(
        [sys.executable, '-m', 'beeref', '--mcp',
         '--settings-dir', str(tmpdir.join('settings'))],
        input=(json.dumps({'jsonrpc': '2.0', 'id': 1,
                           'method': 'initialize',
                           'params': {'protocolVersion': '2025-06-18'}})
               + '\n'
               + json.dumps({'jsonrpc': '2.0', 'id': 2,
                             'method': 'tools/call',
                             'params': {'name': 'search_board',
                                        'arguments': {'query': 'bater',
                                                      'board': board}}})
               + '\n').encode('utf-8'),
        capture_output=True, timeout=60)

    assert server.returncode == 0, server.stderr.decode()[-2000:]
    replies = [json.loads(line)
               for line in server.stdout.decode('utf-8').splitlines()]
    assert [r['id'] for r in replies] == [1, 2]
    assert 'Virar baterias' in replies[1]['result']['content'][0]['text']


# -- Telling Claude where to find it

def test_run_from_the_source_claude_starts_the_source_without_a_console(
        qapp, tmpdir):
    python = tmpdir.join('python.exe')
    python.write('')
    with patch.object(board_mcp.sys, 'executable', str(python)):
        assert board_mcp.server_command() == (
            str(python), ['-m', 'beeref', '--mcp'])
        tmpdir.join('pythonw.exe').write('')
        command, args = board_mcp.server_command()
    if sys.platform == 'win32':
        assert command == str(tmpdir.join('pythonw.exe'))
    assert args == ['-m', 'beeref', '--mcp']


def test_a_build_names_the_installed_copy_not_itself(qapp, tmpdir):
    downloads = str(tmpdir.join('Downloads', 'Blackboard.exe'))
    installed = tmpdir.join('Programs', 'Blackboard', 'Blackboard.exe')
    with patch.object(board_mcp.sys, 'frozen', True, create=True), \
            patch.object(board_mcp.sys, 'executable', downloads), \
            patch.object(board_mcp, 'installed_program',
                         return_value=str(installed)):
        # Not installed yet: the build itself is all there is
        assert board_mcp.server_command() == (downloads, ['--mcp'])
        installed.write('', ensure=True)
        assert board_mcp.server_command() == (str(installed), ['--mcp'])


@pytest.mark.skipif(sys.platform != 'win32', reason='Where Windows keeps it')
def test_the_claude_app_settings_are_found_where_it_keeps_them(
        qapp, tmpdir, monkeypatch):
    local, roaming = tmpdir.mkdir('Local'), tmpdir.mkdir('Roaming')
    monkeypatch.setenv('LOCALAPPDATA', str(local))
    monkeypatch.setenv('APPDATA', str(roaming))
    assert board_mcp.claude_app_settings() == []

    store = local.join('Claude-Data', 'claude_pzs8sxrjxfjjc')
    store.join('claude_desktop_config.json').write('{}', ensure=True)
    old = roaming.mkdir('Claude')
    old.join('.user-data-left.claude_pzs8sxrjxfjjc').write('')
    assert board_mcp.claude_app_settings() == [
        pathlib.Path(store.join('claude_desktop_config.json'))]

    # Installed from Claude's own installer: the folder in Roaming
    old.join('.user-data-left.claude_pzs8sxrjxfjjc').remove()
    assert pathlib.Path(old.join('claude_desktop_config.json')) \
        in board_mcp.claude_app_settings()


def test_the_claude_app_is_told_keeping_its_other_settings(qapp, tmpdir):
    path = pathlib.Path(tmpdir.join('claude_desktop_config.json'))
    path.write_text(json.dumps({
        'preferences': {'theme': 'dark'},
        'mcpServers': {'other': {'command': 'other.exe'}}}),
        encoding='utf-8')

    assert board_mcp.tell_claude_app(path, 'C:\\B\\Blackboard.exe',
                                     ['--mcp']) is True
    settings = json.loads(path.read_text(encoding='utf-8'))
    assert settings == {
        'preferences': {'theme': 'dark'},
        'mcpServers': {
            'other': {'command': 'other.exe'},
            'blackboard': {'command': 'C:\\B\\Blackboard.exe',
                           'args': ['--mcp']}}}
    assert board_mcp.tell_claude_app(path, 'C:\\B\\Blackboard.exe',
                                     ['--mcp']) is False
    assert os.listdir(str(tmpdir)) == ['claude_desktop_config.json']


def test_settings_it_cannot_read_are_left_alone(qapp, tmpdir):
    path = pathlib.Path(tmpdir.join('claude_desktop_config.json'))
    path.write_text('{"preferences": ', encoding='utf-8')
    with pytest.raises(ValueError):
        board_mcp.tell_claude_app(path, 'Blackboard.exe', ['--mcp'])
    assert path.read_text(encoding='utf-8') == '{"preferences": '


def test_claude_code_is_told_through_its_own_program(qapp):
    calls = []

    def run(program, *args):
        calls.append((program, args))
        return subprocess.CompletedProcess(args, 0, b'', b'')

    with patch.object(board_mcp, 'run_claude_code', side_effect=run):
        board_mcp.tell_claude_code('claude.exe', 'C:\\B\\Blackboard.exe',
                                   ['--mcp'])
    assert calls == [
        ('claude.exe', ('mcp', 'remove', '--scope', 'user', 'blackboard')),
        ('claude.exe', ('mcp', 'add', '--scope', 'user', 'blackboard',
                        '--', 'C:\\B\\Blackboard.exe', '--mcp'))]

    refused = subprocess.CompletedProcess((), 1, b'', b'Not allowed')
    with patch.object(board_mcp, 'run_claude_code', return_value=refused):
        with pytest.raises(RuntimeError, match='Not allowed'):
            board_mcp.tell_claude_code('claude.exe', 'Blackboard.exe',
                                       ['--mcp'])


def test_connecting_says_what_was_done_in_each_place(qapp, tmpdir):
    path = pathlib.Path(tmpdir.join('claude_desktop_config.json'))
    path.write_text('{}', encoding='utf-8')
    with patch.object(board_mcp, 'server_command',
                      return_value=('Blackboard.exe', ['--mcp'])), \
            patch.object(board_mcp, 'claude_app_settings',
                         return_value=[path]), \
            patch.object(board_mcp, 'claude_code_program',
                         return_value='claude.exe'), \
            patch.object(board_mcp, 'tell_claude_code') as code:
        text, ok = board_mcp.connect_claude()
        assert ok
        assert 'Claude will start: Blackboard.exe --mcp' in text
        assert f'Claude app: added to {path}' in text
        assert 'Claude Code: added, for every folder' in text
        code.assert_called_once_with('claude.exe', 'Blackboard.exe',
                                     ['--mcp'])

        again, ok = board_mcp.connect_claude()
        assert ok and 'Claude app: already connected.' in again

        code.side_effect = RuntimeError('no network')
        failed, ok = board_mcp.connect_claude()
        assert not ok
        assert 'Claude Code: could not add it: no network' in failed


def test_with_no_claude_on_the_computer_it_says_so(qapp):
    with patch.object(board_mcp, 'claude_app_settings', return_value=[]), \
            patch.object(board_mcp, 'claude_code_program',
                         return_value=None):
        text, ok = board_mcp.connect_claude()
    assert ok
    assert 'Claude app: not found on this computer.' in text
    assert 'Claude Code: not found on this computer.' in text


def test_the_menu_asks_before_changing_claudes_settings(view):
    box = 'beeref.view.QtWidgets.QMessageBox'
    with patch(f'{box}.question',
               return_value=QtWidgets.QMessageBox.StandardButton.Cancel), \
            patch.object(board_mcp, 'connect_claude') as connect:
        view.on_action_connect_claude()
    connect.assert_not_called()

    with patch(f'{box}.question',
               return_value=QtWidgets.QMessageBox.StandardButton.Ok), \
            patch.object(board_mcp, 'connect_claude',
                         return_value=('All done', True)), \
            patch(f'{box}.information') as shown:
        view.on_action_connect_claude()
    assert shown.call_args[0][2].startswith('Done. ')
    assert shown.call_args[0][2].endswith('\n\nAll done')

    with patch(f'{box}.question',
               return_value=QtWidgets.QMessageBox.StandardButton.Ok), \
            patch.object(board_mcp, 'connect_claude',
                         return_value=('Could not', False)), \
            patch(f'{box}.warning') as warned:
        view.on_action_connect_claude()
    assert warned.call_args[0][2].endswith('\n\nCould not')
