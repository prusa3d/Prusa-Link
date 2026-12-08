"""Tests of the serial adapter, with no real port and no threads"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from prusa.connect.printer.conditions import CondState

from prusa.link.printer_adapter.structures.module_data_classes import (  # type:ignore  # noqa: E501
    Port,
)
from prusa.link.serial import serial_adapter as module  # type:ignore
from prusa.link.serial import serial_queue as queue_module  # type:ignore
from prusa.link.serial.instruction import Instruction  # type:ignore
from prusa.link.serial.serial import SerialException  # type:ignore
from prusa.link.serial.serial_adapter import (  # type:ignore
    PortAdapter,
    SerialAdapter,
)
from prusa.link.serial.serial_parser import SerialParser  # type:ignore
from prusa.link.serial.serial_queue import (  # type:ignore
    MonitoredSerialQueue,
)

from .util import PrinterOnPort, read_what_was_said, run_sender

# pylint: disable=redefined-outer-name,protected-access


@pytest.fixture
def adapter():
    """The adapter without its reading thread; SERIAL is mocked"""
    with patch.object(module, "Thread") as thread, \
            patch.object(module, "SERIAL") as serial_condition, \
            patch.object(module, "prctl_name"):
        serial_condition.__bool__.return_value = False
        adapter_ = SerialAdapter(MagicMock(), MagicMock())
        adapter_.thread_class = thread
        adapter_.condition = serial_condition
        yield adapter_
    SerialAdapter._MCSingleton__instance = None


def open_serial(lines=()):
    """An open serial port, answering with the lines"""
    serial = MagicMock()
    serial.is_open = True
    serial.readline.side_effect = [line.encode() + b"\n" for line in lines] \
        + [b""]
    return serial


# --- helpers ---

def test_is_open():
    """None is not open"""
    assert SerialAdapter.is_open(None) is False
    assert SerialAdapter.is_open(MagicMock(is_open=False)) is False
    assert SerialAdapter.is_open(MagicMock(is_open=True)) is True


def test_is_rpi_port():
    """Only the Einsy UART is the RPi port"""
    assert SerialAdapter.is_rpi_port("/dev/ttyACM0") is False
    device = "/sys/devices/platform/soc/3f201000.serial/tty/ttyAMA0"
    with patch.object(module.os, "readlink",
                      return_value="../../devices/x"), \
            patch.object(module.Path, "resolve",
                         return_value=module.Path(device)):
        assert SerialAdapter.is_rpi_port("/dev/ttyAMA0") is True
    with patch.object(module.os, "readlink"), \
            patch.object(module.Path, "resolve",
                         return_value=module.Path("/sys/devices/usb/ttyAMA0")):
        assert SerialAdapter.is_rpi_port("/dev/ttyAMA0") is False
    with patch.object(module.os, "readlink", side_effect=OSError):
        assert SerialAdapter.is_rpi_port("/dev/ttyAMA0") is False


def test_initial_state(adapter):
    """The reading thread is started"""
    assert adapter.data.using_port is None
    assert adapter.running is True
    adapter.read_thread.start.assert_called_once_with()


# --- port info ---

MARKER = "PrusaLink detection 0123abcd"
ANSWERS = ["3.14.0-1234", "ok", "300", "ok", MARKER, "ok"]


def get_info(lines):
    """Asks the fake printer on the port, returns the port"""
    port = Port(path="/dev/ttyACM0")
    port_adapter = PortAdapter(port)
    port_adapter.serial = open_serial(lines)
    with patch.object(module.secrets, "token_hex", return_value="0123abcd"):
        SerialAdapter._get_info(port_adapter)
    return port, port_adapter.serial


def test_get_info_usable():
    """Type and firmware make the port usable"""
    port, serial = get_info(ANSWERS)
    assert port.usable is True
    assert port.description == "Prusa I3MK3 - FW: 3.14.0-1234"
    serial.write.assert_called_once_with(
        f"PRUSA Fir\nM862.2 Q\nM118 {MARKER}\n".encode())


@pytest.mark.parametrize(("code", "name"), [
    ("20250", "I3MK25"),
    ("20252", "I3MK25S"),
    ("30300", "I3MK3"),
    ("30302", "I3MK3S"),
])
def test_get_info_usable_with_mmu(code, name):
    """A printer with the MMU enabled reports its own type code"""
    port, _ = get_info(["3.14.1-8237", "ok", code, "ok", MARKER, "ok"])
    assert port.usable is True
    assert port.description == f"Prusa {name} - FW: 3.14.1-8237"


def test_get_info_reads_up_to_the_marker():
    """The answers meant for what was sent earlier are read and skipped,
    the reading ends with the ok of the marker"""
    old_answers = ["ok", "3.14.0-1234", "ok", "300", "ok",
                   "PrusaLink detection 99999999", "ok"]
    port, serial = get_info(old_answers + ANSWERS + ["T:20"])
    assert port.usable is True
    assert serial.readline.call_count == len(old_answers) + len(ANSWERS)


def test_get_info_older_firmware():
    """Firmware older than 3.14 does not know M118, the marker comes back
    in the message about the unknown code"""
    port, serial = get_info(ANSWERS[:4] + [f"Unknown M code: M118 {MARKER}",
                                           "ok", "T:20"])
    assert port.usable is True
    assert serial.readline.call_count == 6


def test_get_info_without_the_marker(caplog):
    """A printer which does not print the marker back is used anyway"""
    port, _ = get_info(ANSWERS[:4])
    assert port.usable is True
    assert "did not print the marker back" in caplog.text


@pytest.mark.parametrize(("lines", "text"), [
    (["123"], "The printer is not supported"),
    (["busy: processing"], "The printer is busy"),
    (["echo:busy: processing"], "The printer is busy"),
    ([], "A printer did not answer in time"),
    (["3.14.0-1234"], "A printer did not answer in time"),
])
def test_get_info_unusable(lines, text):
    """Everything else describes the problem"""
    with patch.object(module, "BUSY_REGEX") as busy, \
            patch.object(module, "ATTENTION_REGEX") as attention:
        busy.match.side_effect = lambda line: "busy" in line
        attention.match.return_value = False
        port, _ = get_info(lines)
    assert port.usable is False
    assert port.description == text


def test_get_info_gives_up_after_the_deadline():
    """A chatty printer, which never says anything useful, is not awaited"""
    with patch.object(module, "time", side_effect=[0, 1, 6]):
        port, serial = get_info(["noise", "noise", "noise"])
    assert port.usable is False
    assert port.description == "A printer did not answer in time"
    assert serial.readline.call_count == 2  # the third line is not read


def test_get_info_attention():
    """The printer wants attention"""
    with patch.object(module, "ATTENTION_REGEX") as attention:
        attention.match.return_value = True
        port, _ = get_info(["whatever"])
    assert port.description == "The printer wants user attention"


def test_get_info_without_serial():
    """Serial is required"""
    port_adapter = PortAdapter(Port(path="/dev/x"))
    with pytest.raises(SerialException):
        SerialAdapter._get_info(port_adapter)


# --- detection ---

def test_detect_usb_port():
    """The USB port is given time to boot"""
    port_adapter = PortAdapter(Port(path="/dev/ttyACM0"))
    with patch.object(module, "Serial") as serial_class, \
            patch.object(module, "sleep") as sleep, \
            patch.object(module, "prctl_name"), \
            patch.object(SerialAdapter, "_get_info") as get_info_:
        SerialAdapter._detect(port_adapter)
    sleep.assert_called_once_with(8)
    get_info_.assert_called_once_with(port_adapter)
    assert port_adapter.serial is serial_class.return_value
    assert port_adapter.port.checked is True


def test_detect_rpi_port_does_not_wait():
    """The UART of the Einsy needs no boot wait"""
    port_adapter = PortAdapter(Port(path="/dev/ttyAMA0", is_rpi_port=True))
    with patch.object(module, "Serial"), \
            patch.object(module, "sleep") as sleep, \
            patch.object(module, "prctl_name"), \
            patch.object(SerialAdapter, "_get_info"):
        SerialAdapter._detect(port_adapter)
    sleep.assert_not_called()


def test_detect_failure():
    """The failure to open is described"""
    port_adapter = PortAdapter(Port(path="/dev/ttyACM0"))
    with patch.object(module, "Serial", side_effect=SerialException("bad")), \
            patch.object(module, "prctl_name"):
        SerialAdapter._detect(port_adapter)
    assert "Failed to open" in port_adapter.port.description
    assert port_adapter.port.checked is True


def test_detect_port_breaks_after_the_answers():
    """The cable gets disconnected after the printer has said what it is,
    before the detection got to the end. The port is not used"""
    port_adapter = PortAdapter(Port(path="/dev/ttyACM0", is_rpi_port=True))
    serial = open_serial(ANSWERS[:4])
    serial.readline.side_effect = [line.encode() + b"\n"
                                   for line in ANSWERS[:4]] \
        + [SerialException("The serial became disconnected.")]
    with patch.object(module, "Serial", return_value=serial), \
            patch.object(module, "prctl_name"):
        SerialAdapter._detect(port_adapter)
    assert port_adapter.port.usable is False
    serial.close.assert_called_once_with()


def test_detect_closes_the_port_on_failure():
    """The already open port is closed when the detection fails"""
    port_adapter = PortAdapter(Port(path="/dev/ttyACM0", is_rpi_port=True))
    serial = MagicMock(is_open=True)
    with patch.object(module, "Serial", return_value=serial), \
            patch.object(module, "prctl_name"), \
            patch.object(SerialAdapter, "_get_info", side_effect=OSError):
        SerialAdapter._detect(port_adapter)
    serial.close.assert_called_once_with()


# --- reopening ---

def fake_detect(usable_paths):
    """Detection which marks the given paths usable"""
    def detect(port_adapter):
        port_adapter.serial = MagicMock(is_open=True)
        port_adapter.port.usable = port_adapter.port.path in usable_paths
    return detect


@pytest.fixture
def reopen(adapter):
    """Reopening with threads running immediately"""
    with patch.object(module, "Thread") as thread, \
            patch.object(module, "get_usb_printers", return_value=[]), \
            patch.object(SerialAdapter, "is_rpi_port", return_value=False):
        def make(target, args, **_):
            instance = MagicMock()
            instance.start.side_effect = lambda: target(*args)
            return instance

        thread.side_effect = make
        adapter.reopen_thread = thread
        yield adapter


def test_reopen_auto_picks_the_first_usable(reopen):
    """Of the usable ports the first is used, others are closed"""
    reopen.configured_port = "auto"
    with patch.object(module.glob, "glob",
                      side_effect=[[], ["/dev/ttyACM0", "/dev/ttyACM1"],
                                   []]), \
            patch.object(SerialAdapter, "_detect",
                         staticmethod(fake_detect({"/dev/ttyACM0",
                                                   "/dev/ttyACM1"}))):
        assert reopen._reopen() is True
    assert reopen.data.using_port.path == "/dev/ttyACM0"
    assert reopen.data.using_port.selected is True
    assert len(reopen.data.ports) == 2
    assert reopen.serial is not None


def test_reopen_configured_port_with_serial_number(reopen):
    """The symlink is resolved, the USB serial number is added"""
    reopen.configured_port = "/dev/ttyPRINTER1"
    printer = MagicMock(path="/dev/ttyACM3", serial_number="CZPX1")
    with patch.object(module.os.path, "realpath",
                      return_value="/dev/ttyACM3"), \
            patch.object(module, "get_usb_printers",
                         return_value=[printer]), \
            patch.object(SerialAdapter, "_detect",
                         staticmethod(fake_detect({"/dev/ttyACM3"}))):
        assert reopen._reopen() is True
    assert reopen.data.using_port.sn == "CZPX1"


def test_reopen_nothing_usable(reopen):
    """No usable port"""
    reopen.configured_port = "/dev/ttyACM9"
    with patch.object(module.os.path, "realpath",
                      return_value="/dev/ttyACM9"), \
            patch.object(SerialAdapter, "_detect",
                         staticmethod(fake_detect(set()))):
        assert reopen._reopen() is False
    assert reopen.data.using_port is None


def test_close(adapter):
    """Only an open serial is closed"""
    adapter.close()
    adapter.serial = MagicMock(is_open=True)
    adapter.close()
    adapter.serial.close.assert_called_once_with()


# --- renewing the connection ---

def test_renew_on_start(adapter):
    """A successful start announces the working serial"""
    renewed = MagicMock()
    adapter.renewed_signal.connect(renewed, weak=False)
    with patch.object(adapter, "_reopen", return_value=True):
        adapter._renew_serial_connection(starting=True)
    renewed.assert_called_once()
    assert adapter.condition.state == CondState.OK
    assert adapter.data.resets_enabled is None


def test_renew_retries_until_it_works(adapter):
    """The failure is announced, then the port is tried again"""
    failed = MagicMock()
    adapter.failed_signal.connect(failed, weak=False)
    with patch.object(adapter, "_reopen", side_effect=[False, True]), \
            patch.object(module, "sleep") as sleep:
        adapter._renew_serial_connection()
    sleep.assert_called_once_with(module.SERIAL_REOPEN_TIMEOUT)
    assert failed.call_count == 2  # announced before each attempt


def test_renew_stops_when_not_running(adapter):
    """Nothing is done during a shutdown"""
    adapter.running = False
    with patch.object(adapter, "_reopen") as reopen:
        adapter._renew_serial_connection()
    reopen.assert_not_called()


def test_renew_refuses_to_reconnect_open_serial(adapter):
    """Reconnecting an open port is a bug"""
    adapter.serial = MagicMock(is_open=True)
    with pytest.raises(RuntimeError):
        adapter._renew_serial_connection()


def test_renew_after_power_panic(adapter):
    """The failure is announced first, the reopening waits for the panic"""
    failed = MagicMock()
    adapter.failed_signal.connect(failed, weak=False)
    adapter.power_panic_observed()
    waits = iter([False, True])

    def wait(_):
        result = next(waits)
        if result:
            adapter.power_panic_unblock()
        return result

    adapter._work_around_power_panic = MagicMock()
    adapter._work_around_power_panic.is_set.return_value = False
    adapter._work_around_power_panic.wait.side_effect = wait
    with patch.object(adapter, "_reopen", return_value=True):
        adapter._renew_serial_connection()
    assert failed.call_count == 2  # once for the panic, once for the retry


# --- reading ---

def test_read_continually(adapter):
    """Lines are passed to the parser until stopped"""
    adapter.serial = MagicMock()

    def readline():
        if adapter.serial.readline.call_count > 2:
            adapter.running = False
        return b"ok\n"

    adapter.serial.readline.side_effect = readline
    with patch.object(adapter, "_renew_serial_connection"):
        adapter._read_continually()
    assert adapter.serial_parser.decide.call_args_list[0].args == ("ok",)


def test_read_continually_reconnects(adapter):
    """A failing read closes and renews the connection"""
    adapter.serial = MagicMock()
    adapter.serial.readline.side_effect = SerialException("gone")
    renewals = []

    def renew(starting=False):
        renewals.append(starting)
        adapter.running = starting

    with patch.object(adapter, "_renew_serial_connection", side_effect=renew):
        adapter._read_continually()
    assert renewals == [True, False]


def test_read_continually_undecodable_line(adapter):
    """Not human readable data are skipped"""
    adapter.serial = MagicMock()

    def decode(raw_line):
        if raw_line == b"bad\n":
            raise UnicodeDecodeError("ascii", b"", 0, 1, "bad")
        adapter.running = False
        return "ok"

    adapter.serial.readline.side_effect = [b"bad\n", b"ok\n"]
    with patch.object(module, "decode_line", decode), \
            patch.object(adapter, "_renew_serial_connection"):
        adapter._read_continually()
    assert adapter.serial_parser.decide.call_args_list[0].args == ("ok",)


def test_read_continually_after_power_panic(adapter):
    """The panic forces the reconnection"""
    adapter.serial = MagicMock()
    adapter.power_panic_observed()
    renewals = []

    def renew(starting=False):
        renewals.append(starting)
        adapter.running = starting

    with patch.object(adapter, "_renew_serial_connection", side_effect=renew):
        adapter._read_continually()
    assert renewals == [True, False]


# --- writing ---

def test_write(adapter):
    """The data go to the open serial"""
    adapter.serial = MagicMock(is_open=True)
    adapter.write(b"G28\n")
    adapter.serial.write.assert_called_once_with(b"G28\n")


def test_write_without_serial(adapter):
    """Nothing to write to"""
    adapter.write(b"G28\n")


def test_write_failure(adapter):
    """The failing write closes the port and raises"""
    adapter.serial = MagicMock(is_open=True)
    adapter.serial.write.side_effect = OSError
    with pytest.raises(SerialException):
        adapter.write(b"G28\n")
    adapter.serial.close.assert_called_once_with()


@pytest.mark.parametrize(("method", "message", "known"), [
    ("disable_dtr_resets", b"\n;C32u2_RMD\n", False),
    ("enable_dtr_resets", b"\n;C32u2_RME\n", True),
])
def test_dtr_resets(adapter, method, message, known):
    """Resets are toggled by magic comments, only when needed"""
    adapter.serial = MagicMock(is_open=True)
    getattr(adapter, method)()
    adapter.serial.write.assert_called_once_with(message)
    adapter.serial.write.reset_mock()
    adapter.data.resets_enabled = known
    getattr(adapter, method)()
    adapter.serial.write.assert_not_called()
    adapter.data.resets_enabled = None
    adapter.data.reset_disabling = False
    getattr(adapter, method)()
    adapter.serial.write.assert_not_called()


# --- resets ---

def test_reset_without_serial(adapter):
    """Nothing to reset"""
    adapter.reset_client()


def test_reset_over_usb(adapter):
    """DTR is pulsed"""
    adapter.serial = MagicMock(is_open=True)
    adapter.data.using_port = Port(path="/dev/ttyACM0")
    with patch.object(module, "sleep") as sleep:
        adapter.reset_client()
    assert adapter.serial.dtr is True
    sleep.assert_called_once_with(module.PRINTER_BOOT_WAIT)


def test_reset_over_pins(adapter):
    """The Einsy port is reset by the GPIO pin"""
    adapter.serial = MagicMock(is_open=True)
    adapter.data.using_port = Port(path="/dev/ttyAMA0", is_rpi_port=True)
    with patch.object(adapter, "_reset_pi") as reset_pi:
        adapter.reset_client()
    reset_pi.assert_called_once_with()


def test_reset_pi_without_wiringpi(adapter):
    """Without the library nothing is done"""
    with patch.object(module.util, "find_spec", return_value=None):
        adapter._reset_pi()


def test_reset_pi(adapter):
    """The pin is pulled low"""
    wiringpi = MagicMock()
    with patch.object(module.util, "find_spec", return_value=object()), \
            patch.dict("sys.modules", {"wiringpi": wiringpi}), \
            patch.object(module, "sleep"):
        adapter._reset_pi()
    wiringpi.pinMode.assert_called_once_with(module.RESET_PIN,
                                             wiringpi.OUTPUT)
    assert wiringpi.digitalWrite.call_args_list[-1].args == (
        module.RESET_PIN, wiringpi.LOW)


# --- stop ---

def test_stop(adapter):
    """The component stops and the port closes"""
    adapter.serial = MagicMock(is_open=True)
    adapter.stop()
    assert adapter.running is False
    adapter.serial.close.assert_called_once_with()
    adapter.wait_stopped()
    adapter.read_thread.join.assert_called_once_with()


def test_power_panic_flags(adapter):
    """The flag blocks and unblocks the reconnection"""
    adapter.power_panic_observed()
    assert not adapter._work_around_power_panic.is_set()
    adapter.power_panic_unblock()
    assert adapter._work_around_power_panic.is_set()


# --- reconnection, with a printer on the port ---

@pytest.fixture
def connection(tmp_path):
    """PrusaLink's end of the serial line: the serial adapter, the serial
    parser and the monitored serial queue, with a printer on the USB port.
    No thread runs on its own: the port detection runs right away, the
    reader and sender threads do their work when the test says so"""
    printer = PrinterOnPort()

    def thread(target, args=(), name=None, **_):
        instance = MagicMock()
        if name == "port_detector":
            instance.start.side_effect = lambda: target(*args)
        return instance

    with patch.object(module, "Thread", side_effect=thread), \
            patch.object(module, "SERIAL") as serial_condition, \
            patch.object(module, "prctl_name"), \
            patch.object(module, "sleep"), \
            patch.object(module, "time", return_value=0), \
            patch.object(module, "Serial", side_effect=printer.open), \
            patch.object(module, "get_usb_printers", return_value=[]), \
            patch.object(module.os.path, "realpath",
                         return_value="/dev/ttyACM0"), \
            patch.object(SerialAdapter, "is_rpi_port", return_value=False), \
            patch.object(queue_module, "RPI_ENABLED"), \
            patch.object(queue_module, "SERIAL", True), \
            patch.object(queue_module, "InterestingLogRotator"), \
            patch.object(queue_module, "Thread"), \
            patch.object(queue_module, "prctl_name"), \
            patch.object(queue_module, "IsPlannerFed") as planner:
        serial_condition.__bool__.return_value = False
        planner.return_value.return_value = False
        try:
            parser = SerialParser()
            adapter_ = SerialAdapter(parser, MagicMock(),
                                     configured_port="/dev/ttyACM0")
            queue = MonitoredSerialQueue(adapter_, parser,
                                         str(tmp_path / "threshold"))
            adapter_._renew_serial_connection(starting=True)
            read_what_was_said(adapter_)
            yield SimpleNamespace(adapter=adapter_, queue=queue,
                                  printer=printer)
        finally:
            SerialAdapter._MCSingleton__instance = None
            MonitoredSerialQueue._MCSingleton__instance = None
            SerialParser._MCSingleton__instance = None


def reconnect(connection):
    """The USB cable gets disconnected and connected again. The reader
    thread fails to read, closes the port and opens it again"""
    connection.adapter.close()
    connection.adapter._renew_serial_connection()


def send(connection, gcode):
    """The sender thread sends the gcode"""
    instruction = Instruction(gcode)
    connection.queue.enqueue_one(instruction)
    run_sender(connection.queue)
    return instruction


def test_connection_is_made(connection):
    """The printer answers the port detection, the port gets used"""
    assert connection.adapter.data.using_port.description == \
        f"Prusa I3MK3S - FW: {PrinterOnPort.FIRMWARE}"
    assert connection.printer.received[:2] == ["PRUSA Fir", "M862.2 Q"]
    assert connection.printer.received[2].startswith("M118 ")


def test_detection_answers_are_no_answer_to_a_lost_gcode(connection):
    """Over USB, opening the port resets the printer, the gcode sent
    before the cable got disconnected is lost. The printer answers the
    port detection. The reader thread goes on reading, before the
    reconnection thread of the serial queue throws the lost gcode out.
    Nothing the printer said is taken for the answer to the lost gcode"""
    connection.printer.resets = True
    home = send(connection, "G28")
    assert connection.printer.gcodes == ["G28"]

    reconnect(connection)
    read_what_was_said(connection.adapter)
    assert not home.is_confirmed()

    connection.queue._printer_reconnected(was_printing=False,
                                          was_power_panic=False)
    assert home.flushed


def test_late_detection_answers_are_no_answer_to_a_new_gcode(connection):
    """Without a reset (PrusaLink disables them over USB for a print) the
    printer goes on with the gcode it got before the cable got
    disconnected and says it is busy. The detection gives up on the busy
    printer and tries again later. Then the printer gets done and answers
    the questions of both detections. Nothing of that is taken for the
    answer to the gcode sent after the reconnection"""
    printer = connection.printer
    send(connection, "G28")
    printer.takes(reads=2)

    reconnect(connection)
    assert [gcode.split()[0] for gcode in printer.received[3:]] == [
        "G28", "PRUSA", "M862.2", "M118", "PRUSA", "M862.2", "M118"]
    assert not printer.buffer
    connection.queue._printer_reconnected(was_printing=False,
                                          was_power_panic=False)
    temperatures = send(connection, "M105")
    read_what_was_said(connection.adapter)
    assert not temperatures.is_confirmed()

    printer.answer("T:215.0 /215.0 B:60.0 /60.0")
    read_what_was_said(connection.adapter)
    assert temperatures.is_confirmed()
