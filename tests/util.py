"""Utility functions and classes for tests"""
import re
from collections import deque
from threading import Event
from typing import Deque, List, Optional
from unittest import mock
from unittest.mock import Mock, patch

from prusa.link.util import decode_line  # type:ignore


def waiter(event: Event):
    """
    Waits for the supplied event, returns a constant that allows a Mock
    to behave nicely
    """
    event.wait()
    return mock.DEFAULT


class WaitingMock(Mock):
    """
    Waits for its built in event when called, otherwise it's a regular mock
    """
    def __init__(self, *args, side_effect=None, **kwargs):
        if side_effect is not None:
            raise AttributeError("Do not provide a side effect to this mock, "
                                 "it has its own waiting one")

        super().__init__(
            *args,
            side_effect=lambda *args, **kwargs: waiter(self.event),
            **kwargs)
        self.event = Event()


class EventSetMock(Mock):
    """
    Sets its built in event when called, otherwise it's a regular mock
    """
    def __init__(self, *args, side_effect=None, **kwargs):
        if side_effect is not None:
            raise AttributeError("Do not provide a side effect to this mock, "
                                 "it has its own waiting one")

        super().__init__(*args,
                         side_effect=lambda *args, **kwargs: self.event.set(),
                         **kwargs)
        self.event = Event()

    def reset_mock(self, *args, **kwargs) -> None:
        super().reset_mock(*args, **kwargs)
        self.event.clear()


# The print instructions go over the line numbered and with a checksum
NUMBERED_LINE = re.compile(r"^N(?P<number>\d+) (?P<gcode>.*) \*\d+$")


def gcode_of(line: str) -> str:
    """The gcode of a written line, without its number and checksum"""
    match = NUMBERED_LINE.match(line)
    return match.group("gcode") if match else line


class FakePrinter:
    """
    The printer firmware (Prusa-Firmware for the MK3) on the other end of
    the serial line. It takes every written line into its buffer and answers
    the lines one by one, in the order they came: with the output of the
    gcode and one "ok" for each of them, even for a line the serial queue
    does not wait for anymore. When to answer is up to the test, like
    a printer busy with a move. Everything it says goes to the serial parser,
    as the serial reader passes it on.
    """

    def __init__(self, serial_parser):
        self.serial_parser = serial_parser
        self.buffer: Deque[str] = deque()  # the written lines, unanswered
        self.received: List[str] = []  # the gcodes of all written lines

    @property
    def gcodes(self) -> List[str]:
        """The gcodes waiting in the buffer, without numbers"""
        return [gcode_of(line) for line in self.buffer]

    def write(self, data: bytes) -> None:
        """The written line comes into the buffer of the printer"""
        line = data.decode("ASCII").rstrip("\n")
        self.buffer.append(line)
        self.received.append(gcode_of(line))

    def answer(self, *output: str) -> str:
        """Finishes the oldest gcode in the buffer: prints its output and
        the ok. Returns the finished gcode"""
        gcode = gcode_of(self.buffer.popleft())
        for line in output:
            self.say(line)
        self.say("ok")
        return gcode

    def reject(self) -> str:
        """The oldest numbered line came damaged (checksum mismatch). As
        FlushSerialRequestResend() in the firmware, the printer throws out
        everything it has received, asks for the line again and answers
        the damaged line with ok. Returns the rejected gcode"""
        match = NUMBERED_LINE.match(self.buffer[0])
        assert match is not None, "Only numbered lines can be rejected"
        self.buffer.clear()
        self.say(f"Resend: {match.group('number')}")
        self.say("ok")
        return match.group("gcode")

    def lose(self) -> str:
        """The oldest line got lost, the printer never answers it"""
        return gcode_of(self.buffer.popleft())

    def say(self, line: str) -> None:
        """A line from the printer, as the serial reader thread hands it
        to the parser"""
        self.serial_parser.decide(line)

    def reset(self) -> None:
        """The printer reboots, it forgets what was in its buffer"""
        self.buffer.clear()
        self.say("start")


def run_sender(serial_queue) -> None:
    """Does what the sender thread of the serial queue does whenever it
    is nudged: sends the next instruction, if the printer has confirmed the
    previous one"""
    # pylint: disable=protected-access
    while serial_queue.send_event.is_set():
        serial_queue.send_event.clear()
        if serial_queue._block_sending:
            continue
        with serial_queue.write_lock:
            if serial_queue.can_write():
                serial_queue._send()


def printer_resets_while_waiting(serial_line, waiting_module, *output,
                                 after_reset=None):
    """
    Patches wait_for_instruction of the given module. While the caller waits
    for the first time, the sender thread sends the instruction, the printer
    prints the given part of its output and reboots before it answers. The
    serial queue recovers from the reset the way its reconnection thread
    does, after_reset() does the rest of the reset handling the test needs.
    Then the real waiting goes on.
    """
    real_wait = waiting_module.wait_for_instruction
    reset_done = []

    def wait(instruction, *args, **kwargs):
        if not reset_done:
            reset_done.append(True)
            run_sender(serial_line.queue)
            for line in output:
                serial_line.printer.say(line)
            serial_line.printer.reset()
            # pylint: disable=protected-access
            serial_line.queue._printer_reconnected(was_printing=False,
                                                   was_power_panic=False)
            if after_reset is not None:
                after_reset()
        # Fail instead of waiting forever, nothing else can confirm it
        assert instruction.is_confirmed(), \
            f"{instruction} is still waiting after the printer reset"
        return real_wait(instruction, *args, **kwargs)

    return patch.object(waiting_module, "wait_for_instruction",
                        side_effect=wait)


def printer_answers_while_waiting(serial_line, waiting_module):
    """
    Patches wait_for_instruction of the given module. While the caller
    waits, the sender thread sends the instruction and the printer answers
    it. Then the real waiting goes on.
    """
    real_wait = waiting_module.wait_for_instruction

    def wait(instruction, *args, **kwargs):
        run_sender(serial_line.queue)
        serial_line.printer.answer()
        assert instruction.is_confirmed(), \
            f"{instruction} did not get the printer's answer"
        return real_wait(instruction, *args, **kwargs)

    return patch.object(waiting_module, "wait_for_instruction",
                        side_effect=wait)


class PrinterOnPort(FakePrinter):
    """
    The printer (Prusa-Firmware for the MK3) as the serial adapter sees it,
    at the other end of a serial port. What it says waits in the port
    until it is read. The questions of the port detection it answers as
    soon as it gets to them, the other gcodes when the test says so. While
    a gcode runs, it says it is busy every two seconds, which is also how
    long reading a line waits for it. Opening the port throws out
    everything the printer said while it was closed, and resets the printer
    over USB, if the resets are enabled.
    """

    FIRMWARE = "3.14.1-8237"
    TYPE = "302"

    def __init__(self, resets=False, keepalive=True):
        super().__init__(serial_parser=None)
        self.output: Deque[str] = deque()  # said, but not read yet
        self.resets = resets
        self.keepalive = keepalive
        self.is_open = False
        self.dtr = True
        self.reads_to_finish: Optional[int] = None

    def open(self, **_) -> "PrinterOnPort":
        """Serial() opens the port. Returns the open port"""
        self.output.clear()
        self.is_open = True
        if self.resets:
            self.reset()
        return self

    def close(self) -> None:
        """Nobody listens to the printer any more"""
        self.is_open = False

    def say(self, line: str) -> None:
        """The line waits in the port, until it is read. Nobody hears it,
        if the port is closed"""
        if self.is_open:
            self.output.append(line)

    def write(self, data: bytes) -> None:
        """The written lines come into the buffer of the printer"""
        for line in data.decode("ASCII").splitlines():
            self.buffer.append(line)
            self.received.append(gcode_of(line))
        self._answer_questions()

    def answer(self, *output: str) -> str:
        """The oldest gcode is done, the printer goes on with the next"""
        gcode = super().answer(*output)
        self._answer_questions()
        return gcode

    def takes(self, reads: int) -> None:
        """The running gcode gets done when the port is read this many
        times while the printer has nothing to say"""
        self.reads_to_finish = reads

    def readline(self) -> bytes:
        """What the port reader gets"""
        if not self.output and self.buffer \
                and self.reads_to_finish is not None:
            self.reads_to_finish -= 1
            if self.reads_to_finish == 0:
                self.reads_to_finish = None
                self.answer()
        if self.output:
            return f"{self.output.popleft()}\n".encode("ASCII")
        if self.buffer and self.keepalive:
            return b"echo:busy: processing\n"
        return b""  # nothing came in time

    def _answer_questions(self):
        """Answers the questions of the port detection, which come next.
        M118 prints its text back"""
        answers = {"PRUSA Fir": self.FIRMWARE, "M862.2 Q": self.TYPE}
        while self.buffer and (self.buffer[0] in answers
                               or self.buffer[0].startswith("M118 ")):
            line = self.buffer.popleft()
            self.say(answers.get(line, line[len("M118 "):]))
            self.say("ok")


def read_what_was_said(adapter) -> None:
    """Does what the reader thread of the serial adapter does: hands every
    line the printer has said to the serial parser"""
    port = adapter.serial
    while port.output:
        adapter.serial_parser.decide(decode_line(adapter.serial.readline()))
