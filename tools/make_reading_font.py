"""Make the font notes are drawn in when word starts are shown in bold.

    python tools/make_reading_font.py

Reading is said to go faster when the first letters of every word are
bold: the eye takes in the start and the mind fills in the rest. Doing
that by formatting the words would change every note -- what it holds,
what it saves, how wide its lines are. Done by the font instead, nothing
in a note changes at all: the font itself puts the bold letters in, as
it draws, wherever a word begins. Turning it off is drawing the note in
the ordinary font again.

The font is Blackboard Sans (Selawik, metrically Segoe UI) with a bold
twin of every letter added, and a rule -- an OpenType "contextual
alternates" feature, calt, which every text engine applies unasked --
that swaps the first letters of each word for their twins. How many
depends on how long the word is; see LEAD_LETTERS.

Each twin keeps the width of the letter it stands in for, so a note
breaks its lines in the same places with word starts in bold as without:
turning it on moves nothing. A bold letter is wider than a regular one,
mostly in its strokes, so the twin keeps its strokes and gives up part
of the space beside it instead; only a letter that would still not fit
is narrowed, and only by what it lacks.

Bold text in a note is bold already, so the family's bold face is
Blackboard Sans Bold under the new name, unchanged.

Reads BlackboardSans-Regular.ttf and -Bold.ttf and writes
BlackboardReading-Regular.ttf and -Bold.ttf, all in beeref/assets/fonts.
The licence is Selawik's, as for Blackboard Sans. Needs fontTools (in
requirements/dev.txt); the application itself does not.
"""

import io
import os
import unicodedata

from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont

FONTS = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), 'beeref', 'assets', 'fonts')
OLD_NAME = 'Blackboard Sans'
NEW_NAME = 'Blackboard Reading'
SUFFIX = '.lead'

# How many letters of a word are bold, by how long the word is: about
# half, and one for the shortest words, which are read at a glance
# anyway. Words longer than the table get as many as its last entry.
LEAD_LETTERS = {1: 1, 2: 1, 3: 1, 4: 2, 5: 3, 6: 3, 7: 4, 8: 4,
                9: 5, 10: 5, 11: 6}

# How much of the space either side of a letter its bold twin may take
# up before it is narrowed instead
SPACE_GIVEN_UP = 0.5


def shortest_word_for(lead):
    """The shortest word that has this many letters in bold."""

    return min(length for length, bold in LEAD_LETTERS.items()
               if bold >= lead)


def letters_of(font):
    """The glyphs of the letters words are made of, each named once."""

    names = []
    for codepoint, name in sorted(font.getBestCmap().items()):
        # Modifier letters are accents standing on their own
        category = unicodedata.category(chr(codepoint))
        if category.startswith('L') and category != 'Lm':
            if name not in names:
                names.append(name)
    return names


def outline_bounds(font, name):
    pen = BoundsPen(font.getGlyphSet())
    font.getGlyphSet()[name].draw(pen)
    return pen.bounds


def bold_twin(regular, bold, name):
    """The bold letter, made to take the room of the regular one."""

    codepoint = next(code for code, glyph in regular.getBestCmap().items()
                     if glyph == name)
    bold_name = bold.getBestCmap()[codepoint]
    width, _ = regular['hmtx'][name]
    plain = outline_bounds(regular, name)
    ink = outline_bounds(bold, bold_name)
    if plain is None or ink is None:
        return None
    space = plain[0] + (width - plain[2])
    room = width - space * (1 - SPACE_GIVEN_UP)
    ink_width = ink[2] - ink[0]
    squeeze = min(1, room / ink_width)
    # Centred where the regular letter's ink is centred
    middle = (plain[0] + plain[2]) / 2
    shift = middle - squeeze * (ink[0] + ink[2]) / 2
    # Taken apart first: an accented letter is made of other letters,
    # which in the regular font are the regular ones
    parts = DecomposingRecordingPen(bold.getGlyphSet())
    bold.getGlyphSet()[bold_name].draw(parts)
    pen = TTGlyphPen(None)
    parts.replay(TransformPen(pen, (squeeze, 0, 0, 1, shift, 0)))
    return pen.glyph(), width


def add_twins(regular, bold, letters):
    """Put a bold twin of each letter into the regular font."""

    order = regular.getGlyphOrder()
    added = []
    for name in letters:
        twin = bold_twin(regular, bold, name)
        if twin is None:
            continue
        glyph, width = twin
        new = name + SUFFIX
        order.append(new)
        regular['glyf'][new] = glyph
        glyph.recalcBounds(regular['glyf'])
        regular['hmtx'][new] = (width, glyph.xMin)
        added.append(name)
    regular.setGlyphOrder(order)
    # The original keeps no glyph names, and the twins are known by
    # theirs: read back, the font would call them glyph00352 and so on
    post = regular['post']
    post.formatType = 2.0
    post.extraNames = []
    post.mapping = {}
    classes = regular['GDEF'].table.GlyphClassDef.classDefs
    for name in added:
        classes[name + SUFFIX] = 1
    return added


def lead_rules(letters):
    """The calt feature that swaps word starts for their twins.

    One lookup for each letter of a word that can be bold. The first
    letter of every word is; each later one is when the letters before
    it in its word are bold already and the word goes on long enough
    after it. Lookups run in turn over the whole line, so the n-th
    lookup sees the first n-1 letters done. Accents put on as marks are
    passed over, as part of their letter.
    """

    plain = ' '.join(letters)
    lead = ' '.join(name + SUFFIX for name in letters)
    lines = [
        'languagesystem DFLT dflt;',
        f'@PLAIN = [{plain}];',
        f'@LEAD = [{lead}];',
        '@LETTER = [@PLAIN @LEAD];',
        'lookup LEAD1 {',
        '    lookupflag IgnoreMarks;',
        "    ignore sub @LETTER @PLAIN';",
        "    sub @PLAIN' by @LEAD;",
        '} LEAD1;',
    ]
    most = max(LEAD_LETTERS.values())
    for place in range(2, most + 1):
        done = ' '.join(['@LEAD'] * (place - 1))
        after = ' '.join(['@PLAIN'] * (shortest_word_for(place) - place))
        lines += [
            f'lookup LEAD{place} {{',
            '    lookupflag IgnoreMarks;',
            f"    ignore sub @LETTER {done} @PLAIN';",
            f"    sub {done} @PLAIN' {after} by @LEAD;",
            f'}} LEAD{place};',
        ]
    lines.append('feature calt {')
    lines += [f'    lookup LEAD{place};' for place in range(1, most + 1)]
    lines.append('} calt;')
    return '\n'.join(lines)


def add_feature(font, code, tag):
    """Add a feature to the font, keeping the ones it has.

    fontTools builds a feature file into a table of its own, replacing
    whatever the font had, so it is built into a copy and its lookups
    are moved across.
    """

    scratch = io.BytesIO()
    font.save(scratch)
    scratch.seek(0)
    copy = TTFont(scratch)
    addOpenTypeFeaturesFromString(copy, code, tables=['GSUB'])
    new = copy['GSUB'].table
    table = font['GSUB'].table

    base = len(table.LookupList.Lookup)
    for lookup in new.LookupList.Lookup:
        for subtable in lookup.SubTable:
            for record in getattr(subtable, 'SubstLookupRecord', None) or []:
                record.LookupListIndex += base
        table.LookupList.Lookup.append(lookup)
    table.LookupList.LookupCount = len(table.LookupList.Lookup)
    [feature] = [record for record in new.FeatureList.FeatureRecord
                 if record.FeatureTag == tag]
    for i, index in enumerate(feature.Feature.LookupListIndex):
        feature.Feature.LookupListIndex[i] = index + base

    # Features are listed in the order of their tags
    records = table.FeatureList.FeatureRecord
    place = next((i for i, record in enumerate(records)
                  if record.FeatureTag > tag), len(records))
    records.insert(place, feature)
    table.FeatureList.FeatureCount = len(records)
    for script in table.ScriptList.ScriptRecord:
        systems = [record.LangSys for record in script.Script.LangSysRecord]
        if script.Script.DefaultLangSys is not None:
            systems.append(script.Script.DefaultLangSys)
        for system in systems:
            system.FeatureIndex = sorted(
                [i + (i >= place) for i in system.FeatureIndex] + [place])
            system.FeatureCount = len(system.FeatureIndex)
            if system.ReqFeatureIndex != 0xFFFF:
                system.ReqFeatureIndex += system.ReqFeatureIndex >= place


def renamed(font):
    for record in font['name'].names:
        text = record.toUnicode()
        text = text.replace(OLD_NAME, NEW_NAME)
        text = text.replace(OLD_NAME.replace(' ', ''),
                            NEW_NAME.replace(' ', ''))
        record.string = text


def make():
    def read(face):
        # The date of the original is kept, so the same files come out
        # every time this is run
        return TTFont(os.path.join(FONTS, f'BlackboardSans-{face}.ttf'),
                      recalcTimestamp=False)

    regular, bold = read('Regular'), read('Bold')
    letters = add_twins(regular, bold, letters_of(regular))
    add_feature(regular, lead_rules(letters), 'calt')
    renamed(regular)
    regular.save(os.path.join(FONTS, 'BlackboardReading-Regular.ttf'))

    bold = read('Bold')
    renamed(bold)
    bold.save(os.path.join(FONTS, 'BlackboardReading-Bold.ttf'))
    print(f'{len(letters)} letters with a bold twin')


if __name__ == '__main__':
    make()
