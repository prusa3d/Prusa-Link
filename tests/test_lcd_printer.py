"""Tests of the error messages LCDPrinter shows on the printer display"""
from unittest.mock import Mock, patch

import pytest
from prusa.connect.printer.conditions import API, HTTP, INTERNET, TOKEN

from prusa.link.conditions import LAN
from prusa.link.printer_adapter import lcd_printer
from prusa.link.printer_adapter.lcd_printer import LCDPrinter

IP = "192.168.0.2"


@pytest.fixture(name="lcd")
def fixture_lcd():
    """LCDPrinter with mocked printer parts and the error grace over"""
    model = Mock()
    model.ip_updater.local_ip = IP
    lcd = LCDPrinter(Mock(), model, Mock(), Mock(), None)
    lcd.ignore_errors_to = 0
    lcd.carousel = Mock()
    yield lcd
    # pylint: disable=protected-access
    LCDPrinter._MCSingleton__instance = None


def shown_text(lcd, error):
    """Return the text of the error screen shown for the error"""
    net_tracker = Mock(is_tracked=Mock(return_value=False))
    cond_tracker = Mock(get_worst=Mock(return_value=error))
    with patch.object(lcd_printer, "COND_TRACKER", cond_tracker), \
            patch.object(lcd_printer, "NET_TRACKER", net_tracker):
        lcd._check_errors()  # pylint: disable=protected-access
    texts = [call.args[1] for call in lcd.carousel.set_text.call_args_list
             if call.args[0] is lcd.error_screen]
    assert len(texts) == 1
    return texts[0]


@pytest.mark.parametrize(("error", "message"), [
    (INTERNET, "Connect unreachable"),
    (HTTP, "Connect no response"),
    (API, "Connect error 4xx"),
    (TOKEN, "Error bad token"),
    (LAN, "No LAN access"),
])
def test_network_error_message(lcd, error, message):
    """Connect problems are not reported as a missing Internet

    The message fills the first screen, the IP address the second one.
    """
    text = shown_text(lcd, error)
    assert text == message.ljust(19) + f"see {IP}".ljust(19)
    assert "Internet" not in text


def test_error_messages_fit_the_display():
    """Every error message fits one line of the display"""
    for message in lcd_printer.ERROR_MESSAGES.values():
        assert len(message) <= 19, message
