"""Tests of the error messages LCDPrinter shows on the printer display"""
from unittest.mock import Mock, patch

import pytest
from prusa.connect.printer.conditions import API, HTTP, INTERNET, TOKEN

from prusa.link.conditions import LAN, use_connect_errors
from prusa.link.printer_adapter import lcd_printer
from prusa.link.printer_adapter.lcd_printer import (
    ERROR_MESSAGES,
    LINE_LENGTH,
    NETWORK_ERROR_GRACE,
    LCDPrinter,
)

IP = "192.168.0.2"
NOW = 1000.0


@pytest.fixture(name="lcd")
def fixture_lcd():
    """LCDPrinter with mocked printer parts and the error grace over"""
    use_connect_errors(True)  # Connect errors are network errors too
    model = Mock()
    model.ip_updater.local_ip = IP
    lcd = LCDPrinter(Mock(), model, Mock(), Mock(), None)
    lcd.ignore_errors_to = 0
    lcd.carousel = Mock()
    yield lcd
    # pylint: disable=protected-access
    LCDPrinter._MCSingleton__instance = None


def error_texts(lcd):
    """Return the texts written to the error screen"""
    return [
        call.args[1] for call in lcd.carousel.set_text.call_args_list
        if call.args[0] is lcd.error_screen
    ]


def check_errors(lcd, error, now):
    """Let the LCD printer check the error at the given time"""
    cond_tracker = Mock(get_worst=Mock(return_value=error))
    with patch.object(lcd_printer, "COND_TRACKER", cond_tracker), \
            patch.object(lcd_printer, "time", return_value=now):
        lcd._check_errors()  # pylint: disable=protected-access


@pytest.mark.parametrize("error", [INTERNET, HTTP, API, TOKEN, LAN])
def test_network_error_message(lcd, error):
    """A network error is shown when it lasts longer than its grace

    The message fills the first screen, the IP address the second one.
    """
    check_errors(lcd, error, NOW)
    check_errors(lcd, error, NOW + NETWORK_ERROR_GRACE - 1)
    assert not error_texts(lcd)

    check_errors(lcd, error, NOW + NETWORK_ERROR_GRACE)
    assert error_texts(lcd) == [
        ERROR_MESSAGES[error].ljust(LINE_LENGTH)
        + f"see {IP}".ljust(LINE_LENGTH),
    ]


@pytest.mark.parametrize("error", [INTERNET, HTTP, API])
def test_connect_error_is_not_internet(error):
    """A Connect problem is not reported as a missing Internet (#728)"""
    assert ERROR_MESSAGES[error].startswith("Connect ")
    assert "Internet" not in ERROR_MESSAGES[error]


def test_error_messages_fit_the_display():
    """Every error message fits one line of the display"""
    for message in ERROR_MESSAGES.values():
        assert len(message) <= LINE_LENGTH, message
