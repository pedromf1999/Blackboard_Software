Blackboard Reading is a changed copy of Blackboard Sans, which is itself
a changed copy of Selawik 1.01 (https://github.com/microsoft/Selawik).
It is used, and its changes are passed on, under the SIL Open Font
License 1.1; see BlackboardSans-OFL.txt, which is Selawik's own licence
file as it came.

What was changed, by tools/make_reading_font.py:

- Every letter has a bold twin, drawn from Blackboard Sans Bold and fitted
  to the width of the regular letter, so that text takes the same room.
- A contextual alternates feature (calt) swaps the first letters of each
  word for their twins: about half of a word, one letter of a short one.
- The font is named Blackboard Reading. BlackboardReading-Bold.ttf is
  Blackboard Sans Bold under that name, unchanged otherwise.
