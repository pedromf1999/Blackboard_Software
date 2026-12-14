"""An error nobody caught is told about, and Blackboard stays open.

It used to close the application, with whatever was not saved.
"""

import sys
from unittest.mock import patch

from PyQt6 import QtWidgets

from beeref.__main__ import handle_uncaught_exception


def caught(error):
    """The error as Python hands it to the hook: type, error, traceback."""

    try:
        raise error
    except Exception:
        return sys.exc_info()


def first_error():
    return caught(AttributeError("'Editor' object has no attribute 'x'"))


def second_error():
    # Raised from somewhere else, so a different error
    return caught(KeyError('missing'))


def told(main_window, qtbot, info):
    handle_uncaught_exception(*info)
    qtbot.wait(20)
    return main_window.error_box


def close(box, qtbot):
    box.done(0)
    qtbot.wait(20)


def test_the_application_stays_open(main_window, qtbot):
    with patch.object(QtWidgets.QApplication, 'quit') as quit:
        box = told(main_window, qtbot, first_error())
    quit.assert_not_called()
    assert box is not None and box.isVisible()
    assert "no attribute 'x'" in box.informativeText()
    assert 'Traceback' in box.detailedText()
    close(box, qtbot)


def test_the_warning_leaves_the_board_in_reach(main_window, qtbot):
    """Not modal: it can stay open while the work goes on."""

    box = told(main_window, qtbot, first_error())
    assert not box.isModal()
    assert QtWidgets.QApplication.activeModalWidget() is None
    close(box, qtbot)


def test_the_same_error_is_told_once(main_window, qtbot):
    info = first_error()
    box = told(main_window, qtbot, info)
    close(box, qtbot)
    assert main_window.error_box is None
    assert told(main_window, qtbot, info) is None


def test_never_two_warnings_at_once(main_window, qtbot):
    box = told(main_window, qtbot, first_error())
    assert told(main_window, qtbot, second_error()) is box
    close(box, qtbot)
    # A different error is told once the first warning is closed
    later = told(main_window, qtbot, second_error())
    assert later is not None and later is not box
    assert 'missing' in later.informativeText()
    close(later, qtbot)


def test_the_error_is_still_logged(main_window, qtbot):
    with patch('beeref.__main__.logger.critical') as critical:
        box = told(main_window, qtbot, first_error())
    critical.assert_called_once()
    assert critical.call_args.kwargs['exc_info'][0] is AttributeError
    close(box, qtbot)


def test_with_no_window_open_it_still_closes(qapp):
    """Before the window is there, there is nothing to go on with."""

    with patch.object(QtWidgets.QApplication, 'topLevelWidgets',
                      return_value=[]):
        with patch.object(QtWidgets.QApplication, 'quit') as quit:
            handle_uncaught_exception(*first_error())
    quit.assert_called_once()
