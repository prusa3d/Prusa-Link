"""Tests of the printer type and the MMU detection in the printer polling"""
import re
from unittest.mock import MagicMock, patch

import pytest
from prusa.connect.printer.const import PrinterType

from prusa.link.const import MMU_TYPE_CODES, PRINTER_TYPES  # type:ignore
from prusa.link.printer_adapter import (  # type:ignore
    printer_polling as module,
)
from prusa.link.printer_adapter.printer_polling import (  # type:ignore
    PrinterPolling,
)
from prusa.link.printer_adapter.structures.item_updater import (  # type:ignore  # noqa: E501
    GatherInterrupted,
    ItemUpdater,
    WatchedItem,
)
from prusa.link.printer_adapter.structures.regular_expressions import (  # type:ignore  # noqa: E501
    M27_OUTPUT_REGEX,
    MMU_BUILD_REGEX,
    MMU_MAJOR_REGEX,
    MMU_MINOR_REGEX,
    MMU_REVISION_REGEX,
    PRINTER_TYPE_REGEX,
)
from prusa.link.serial.instruction import (  # type:ignore
    MandatoryMatchableInstruction,
    MatchableInstruction,
)

# pylint: disable=protected-access

# M862.2 Q answers of the firmware 3.14 without and with the MMU enabled
PRINTERS = [
    ("250", "20250", PrinterType.I3MK25),
    ("252", "20252", PrinterType.I3MK25S),
    ("300", "30300", PrinterType.I3MK3),
    ("302", "30302", PrinterType.I3MK3S),
]


def polling_for(line):
    """A printer polling answering M862.2 Q with the line"""
    polling = MagicMock()
    polling.do_matchable.return_value = PRINTER_TYPE_REGEX.match(line)
    return polling


def test_mmu_codes_are_supported_printers():
    """Every MMU code is a supported printer of the same type as without
    the MMU"""
    for code in MMU_TYPE_CODES:
        assert PRINTER_TYPES[code] == PRINTER_TYPES[code % 10000]


@pytest.mark.parametrize(("without_mmu", "with_mmu", "printer_type"),
                         PRINTERS)
def test_mmu_detected_on_every_printer(without_mmu, with_mmu, printer_type):
    """The MMU is detected on every supported printer, not only on the MK3S"""
    for line, mmu_connected in ((without_mmu, False), (with_mmu, True)):
        polling = polling_for(line)
        code = PrinterPolling._get_printer_type(polling)
        assert PRINTER_TYPES[code] == printer_type
        polling.item_updater.set_value.assert_called_once_with(
            polling.mmu_connected, mmu_connected)


@pytest.mark.parametrize("code", ["20300", "20302"])
def test_mmu2_detected_with_older_firmware(code):
    """The MK3 and MK3S report the MMU2 codes with firmware before 3.13"""
    polling = polling_for(code)
    PrinterPolling._get_printer_type(polling)
    polling.item_updater.set_value.assert_called_once_with(
        polling.mmu_connected, True)


@pytest.mark.parametrize(("without_mmu", "with_mmu", "printer_type"),
                         PRINTERS)
def test_mmu_switch_keeps_the_printer_type(without_mmu, with_mmu,
                                           printer_type):
    """Enabling or disabling the MMU at runtime is not a type change"""
    polling = MagicMock()
    polling.printer.type = printer_type
    assert PrinterPolling._validate_printer_type(polling, int(without_mmu))
    assert PrinterPolling._validate_printer_type(polling, int(with_mmu))


def test_printer_type_change_is_refused():
    """A different printer on the same port is refused"""
    polling = MagicMock()
    polling.printer.type = PrinterType.I3MK25S
    with pytest.raises(RuntimeError):
        PrinterPolling._validate_printer_type(polling, 30302)


def test_unknown_printer_type_is_refused():
    """An unknown code is not a supported printer"""
    polling = MagicMock()
    polling.printer.type = None
    with pytest.raises(ValueError):
        PrinterPolling._validate_printer_type(polling, 10302)


def test_mmu_connected_enables_the_version():
    """A connected MMU starts the polling of its version"""
    polling = MagicMock()
    polling.mmu_connected.value = True
    PrinterPolling._mmu_connected_changed(polling, None)
    polling.item_updater.enable.assert_called_once_with(polling.mmu_version)
    polling.item_updater.disable.assert_not_called()


def test_mmu_disconnected_clears_the_version():
    """Without the MMU, its version is cleared and not polled"""
    polling = MagicMock()
    polling.mmu_connected.value = False
    PrinterPolling._mmu_connected_changed(polling, None)
    polling.item_updater.set_value.assert_called_once_with(
        polling.mmu_version, None)
    polling.item_updater.disable.assert_called_once_with(polling.mmu_version)


def test_mmu_switched_at_runtime():
    """Turning the MMU on in the printer menu reads its version, turning it
    off forgets the version, without reconnecting the printer"""
    updater = ItemUpdater()  # not started, no threads
    polling = MagicMock(
        item_updater=updater,
        mmu_connected=WatchedItem("mmu_connected"),
        mmu_version=WatchedItem("mmu_version", gather_function=MagicMock()),
    )
    updater.add_item(polling.mmu_connected, start_tracking=False)
    updater.add_item(polling.mmu_version, start_tracking=False)
    for signal in (polling.mmu_connected.became_valid_signal,
                   polling.mmu_connected.value_changed_signal):
        signal.connect(
            lambda arg: PrinterPolling._mmu_connected_changed(polling, arg),
            weak=False)

    updater.set_value(polling.mmu_connected, False)
    assert polling.mmu_version.disabled
    assert polling.mmu_version.valid
    assert polling.mmu_version.value is None

    updater.set_value(polling.mmu_connected, True)
    assert not polling.mmu_version.disabled
    assert not polling.mmu_version.valid  # waits for M707

    updater.set_value(polling.mmu_version, "3.0.3+896")
    updater.set_value(polling.mmu_connected, False)
    assert polling.mmu_version.disabled
    assert polling.mmu_version.value is None


def test_printer_info_waits_for_the_mmu_version():
    """The info is not sent before the MMU version is known"""
    polling = MagicMock()
    polling.mmu_connected.value = True
    polling.mmu_version.valid = False
    polling.telemetry = []
    polling.other_stuff = []
    PrinterPolling._printer_info_became_valid(polling, None)
    polling._send_info_if_changed.assert_not_called()

    polling.mmu_version.valid = True
    PrinterPolling._printer_info_became_valid(polling, None)
    polling._send_info_if_changed.assert_called_once()


def test_telemetry_does_not_wait_for_the_mmu_version():
    """A failing MMU version query (like the one character CRC of the MMU
    3.0.3 before it was accepted) must not keep the printer busy forever"""
    polling = MagicMock()
    polling.mmu_connected.value = True
    polling.mmu_version.valid = False
    polling.telemetry = [MagicMock(name="telemetry")]
    polling.other_stuff = [MagicMock(name="other_stuff")]
    PrinterPolling._printer_info_became_valid(polling, None)
    enabled = [call.args[0] for call
               in polling.item_updater.enable.call_args_list]
    assert polling.telemetry[0] in enabled
    assert polling.other_stuff[0] in enabled
    polling._send_info_if_changed.assert_not_called()


def test_mmu_version():
    """The MMU version is put together from its four registers, the MMU
    firmware 3.0.3 sends a one character long CRC"""
    answers = {
        "M707 A0x00": MMU_MAJOR_REGEX.match("echo:MMU2:<R0 A3*6."),
        "M707 A0x01": MMU_MINOR_REGEX.match("echo:MMU2:<R1 A0*e3."),
        "M707 A0x02": MMU_REVISION_REGEX.match("echo:MMU2:<R2 A3*b."),
        "M707 A0x03": MMU_BUILD_REGEX.match("echo:MMU2:<R3 A380*4a."),
    }
    polling = MagicMock()
    polling.do_matchable.side_effect = \
        lambda gcode, *_, **__: answers[gcode]
    assert PrinterPolling._get_mmu_version(polling) == "3.0.3+896"


def answered(lines, force=False):
    """A sent M27 P which captured the lines and got confirmed"""
    instruction = MandatoryMatchableInstruction(
        "M27 P", capture_matching=M27_OUTPUT_REGEX)
    instruction.sent()
    for line in lines:
        instruction.output_captured("serial", M27_OUTPUT_REGEX.match(line))
    instruction.confirm(force=force)
    return instruction


def polling_with(instruction, waited=True):
    """A polling, whose serial queue hands out the instruction"""
    polling = MagicMock()
    polling._wait_for_answer.side_effect = \
        lambda instr: PrinterPolling._wait_for_answer(polling, instr)
    polling.do_multimatch.side_effect = \
        lambda *args, **kwargs: PrinterPolling.do_multimatch(
            polling, *args, **kwargs)
    polling.do_matchable.side_effect = \
        lambda *args, **kwargs: PrinterPolling.do_matchable(
            polling, *args, **kwargs)
    return polling, [
        patch.object(module, "enqueue_matchable", return_value=instruction),
        patch.object(module, "wait_for_instruction", return_value=waited),
    ]


def run_m27(instruction, waited=True):
    """Polls M27 P answered by the instruction"""
    polling, patches = polling_with(instruction, waited)
    with patches[0], patches[1]:
        return polling, PrinterPolling._get_m27(polling)


def test_m27_answered():
    """The print state, path and progress are read from M27 P"""
    instruction = answered(["/usb/model.gco",
                            "SD printing byte 50/100", "1:05"])
    polling, state = run_m27(instruction)
    assert state is not None
    polling._parse_byte_position.assert_called_once()
    polling._parse_sd_seconds_printing.assert_called_once()


def test_m27_flushed_is_interrupted():
    """M27 P thrown out of the serial queue (printer reset, print stop)
    is not an error, the gather is only retried"""
    with pytest.raises(GatherInterrupted):
        run_m27(answered([], force=True))


def test_m27_flushed_with_partial_output_is_interrupted():
    """A partial answer before the flush is not used"""
    with pytest.raises(GatherInterrupted):
        run_m27(answered(["/usb/model.gco"], force=True))


def test_m27_not_waited_for_is_interrupted():
    """Stopping the polling while waiting is not an error"""
    instruction = MandatoryMatchableInstruction(
        "M27 P", capture_matching=M27_OUTPUT_REGEX)
    with pytest.raises(GatherInterrupted):
        run_m27(instruction, waited=False)


def test_matchable_flushed_is_interrupted():
    """The single line gathers are interrupted the same way"""
    instruction = MandatoryMatchableInstruction(
        "M220", capture_matching=re.compile(r".*"))
    instruction.sent()
    instruction.confirm(force=True)
    polling, patches = polling_with(instruction)
    with patches[0], patches[1], pytest.raises(GatherInterrupted):
        PrinterPolling._get_speed_multiplier(polling)


def test_matchable_without_match_is_an_error():
    """An answered instruction without the expected output still fails"""
    instruction = MatchableInstruction(
        "M220", capture_matching=re.compile(r".*"))
    instruction.sent()
    instruction.confirm()
    polling, patches = polling_with(instruction)
    with patches[0], patches[1], pytest.raises(RuntimeError):
        PrinterPolling._get_speed_multiplier(polling)
