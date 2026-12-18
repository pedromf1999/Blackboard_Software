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

MENU_SEPARATOR = 0

# The contents of these menus are also used on their own as the context
# menu when right-clicking a text item or a group
TEXT_MENU = '&Text'
DRAW_MENU = '&Draw'
GROUP_MENU = '&Group'
IMAGES_MENU = '&Images'

menu_structure = [
    {
        'menu': '&File',
        'items': [
            'new_scene',
            'open',
            {
                'menu': 'Open &Recent',
                'items': '_build_recent_files',
            },
            MENU_SEPARATOR,
            'save',
            'save_as',
            'compact_file',
            'export_scene',
            'export_images',
            MENU_SEPARATOR,
            'quit',
        ],
    },
    {
        'menu': '&Edit',
        'items': [
            'undo',
            'redo',
            MENU_SEPARATOR,
            'select_all',
            'deselect_all',
            MENU_SEPARATOR,
            'find_text',
            'find_next',
            MENU_SEPARATOR,
            'cut',
            'copy',
            'paste',
            'delete',
            MENU_SEPARATOR,
            'raise_to_top',
            'lower_to_bottom',
        ],
    },
    {
        'menu': '&View',
        'items': [
            'new_sheet',
            'next_sheet',
            'previous_sheet',
            MENU_SEPARATOR,
            'fit_scene',
            'fit_selection',
            MENU_SEPARATOR,
            'show_grid',
            'snap_to_grid',
            'show_layers',
            'show_legend',
            'show_spotify',
            'fast_reading',
            MENU_SEPARATOR,
            'fullscreen',
            'always_on_top',
            'show_scrollbars',
            'show_menubar',
            'show_titlebar',
            MENU_SEPARATOR,
            'move_window',
        ],
    },
    {
        'menu': '&Insert',
        'items': [
            'insert_images',
            'insert_text',
            'insert_tasks',
            'insert_table',
        ],
    },
    {
        'menu': '&Transform',
        'items': [
            'crop',
            'flip_horizontally',
            'flip_vertically',
            MENU_SEPARATOR,
            'reset_scale',
            'reset_rotation',
            'reset_flip',
            'reset_crop',
            'reset_transforms',
        ],
    },
    {
        'menu': '&Normalize',
        'items': [
            'normalize_height',
            'normalize_width',
            'normalize_size',
        ],
    },
    {
        'menu': '&Arrange',
        'items': [
            'arrange_optimal',
            'arrange_horizontal',
            'arrange_vertical',
            'arrange_square',
        ],
    },
    {
        'menu': IMAGES_MENU,
        'items': [
            'crop',
            'image_caption',
            'image_outline',
            'image_outline_color',
            'image_outline_thinner',
            'image_outline_thicker',
            'link_as_text',
            'link_as_card',
            'link_as_picture',
            MENU_SEPARATOR,
            'change_opacity',
            'grayscale',
            MENU_SEPARATOR,
            'show_color_gamut',
            'sample_color',
            MENU_SEPARATOR,
            # Reachable from the short menu too: stacking is decided
            # per item, and right-clicking one is how it is said
            'raise_to_top',
            'lower_to_bottom',
        ],
    },
    {
        'menu': GROUP_MENU,
        'items': [
            'group_items',
            'ungroup_items',
            MENU_SEPARATOR,
            'group_title',
            'group_title_align_left',
            'group_title_align_center',
            'group_box_color',
            'lock_group',
            MENU_SEPARATOR,
            # Reachable from the short menus too: an item inside a group
            # is stacked among that group's items, and right-clicking it
            # is the natural way to say which should be in front
            'raise_to_top',
            'lower_to_bottom',
        ],
    },
    {
        'menu': DRAW_MENU,
        'items': [
            # The same two commands as in the Text menu: one pair of
            # shortcuts makes whatever is selected bigger or smaller
            'text_size_increase',
            'text_size_decrease',
        ],
    },
    {
        'menu': TEXT_MENU,
        'items': [
            'text_bold',
            'text_font',
            'text_size_increase',
            'text_size_decrease',
            MENU_SEPARATOR,
            'text_highlight_color',
            'text_box_color',
            MENU_SEPARATOR,
            'text_title',
            'text_title_align_left',
            'text_title_align_center',
            MENU_SEPARATOR,
            'pin_note',
            'fold_pinned_notes',
            'link_as_preview',
            MENU_SEPARATOR,
            'text_tool',
            'text_tasks',
            'text_task_numbers',
            'text_line_spacing',
            'insert_table',
            'table_row_insert_above',
            'table_row_insert',
            'table_row_remove',
            'table_column_insert',
            'table_column_remove',
            'table_cells_merge',
            'table_cell_split',
            'table_header_top',
            'table_header_left',
            'table_cell_color',
            MENU_SEPARATOR,
            'raise_to_top',
            'lower_to_bottom',
        ],
    },
    {
        'menu': '&Settings',
        'items': [
            'settings',
            'keyboard_settings',
            'open_settings_dir',
        ],
    },
    {
        'menu': '&Help',
        'items': [
            'help',
            'connect_claude',
            'about',
            'debuglog',
        ],
    },
]
