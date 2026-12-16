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

APPNAME = 'Blackboard'

# The tool that writes notes, alongside the drawing tools. Not a
# kind of drawing, so it needs a name of its own.
TEXT_TOOL = 'text'
# And the ones that put down a task list or a table wherever the board
# is clicked next. Named after their icons, which are their cursors.
TASKS_TOOL = 'tasks'
TABLE_TOOL = 'table'
PUT_DOWN_TOOLS = (TASKS_TOOL, TABLE_TOOL)
# The tools that put a stamp on whatever is clicked, one for each
# stamp: the part after the prefix is the kind of stamp
STAMP_TOOL_PREFIX = 'stamp_'
STAMP_TOOLS = tuple(STAMP_TOOL_PREFIX + kind for kind in
                    ('question', 'eye', 'cross', 'check', 'warning',
                     'hourglass', 'text'))
APPNAME_FULL = f'{APPNAME} Reference Image Viewer'

# Blackboard's own version, unrelated to BeeRef's numbering. It goes up by
# 0.1 only when a release is published, so a version names a published
# release; ordinary commits leave it alone. This is the only place it is
# written down; pyproject.toml reads it from here.
VERSION = '19.3'

UPSTREAM_NAME = 'BeeRef'
WEBSITE = 'https://github.com/rbreu/beeref'
COPYRIGHT = 'Copyright © 2021-2024 Rebecca Breu'

CHANGED_SYMBOL = '✎'

# Files are saved with this extension; the one BeeRef uses is still
# opened, so boards made before the rename keep working
FILE_EXT = '.blk'
LEGACY_FILE_EXT = '.bee'
FILE_EXTS = (FILE_EXT, LEGACY_FILE_EXT)

# Corner radius for the rectangles the application draws
CORNER_RADIUS = 8

COLORS = {
    # Qt:
    'Active:Base': (60, 60, 60),
    'Active:AlternateBase': (70, 70, 70),
    'Active:Window': (40, 40, 40),
    'Active:Button': (40, 40, 40),
    'Active:Text': (200, 200, 200),
    'Active:HighlightedText': (255, 255, 255),
    'Active:WindowText': (200, 200, 200),
    'Active:ButtonText': (200, 200, 200),
    'Active:Highlight': (83, 167, 165),
    'Active:Link': (90, 181, 179),

    'Disabled:Base': (40, 40, 40),
    'Disabled:Window': (40, 40, 40, 50),
    'Disabled:WindowText': (120, 120, 120),
    'Disabled:Light': (0, 0, 0, 0),
    'Disabled:Text': (140, 140, 140),

    # BeeRef specific:
    'Scene:Selection': (116, 234, 231),
    'Scene:Canvas': (39, 39, 39),  # #272727
    'Scene:Text': (200, 200, 200),
}
