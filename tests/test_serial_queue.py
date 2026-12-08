"""Tests of the serial queue, without any threads or ports"""
import logging
from unittest.mock import MagicMock, patch

import pytest
from prusa.connect.printer.conditions import CondState

from prusa.link.const import SERIAL_QUEUE_STOPPED_PRINT_TIMEOUT  # type:ignore
from prusa.link.printer_adapter.structures.regular_expressions import (  # type:ignore  # noqa: E501
    M27_OUTPUT_REGEX,
)
from prusa.link.serial import serial_queue as module  # type:ignore
from prusa.link.serial.instruction import (  # type:ignore
    Instruction,
    MandatoryMatchableInstruction,
    MatchableInstruction,
)
from prusa.link.serial.serial import SerialException  # type:ignore
from prusa.link.serial.serial_queue import (  # type:ignore
    MonitoredSerialQueue,
    SerialQueue,
)

from .util import run_sender

# pylint: disable=redefined-outer-name,protected-access


@pytest.fixture(autouse=True)
def global_conditions():
    """The conditions are global, the queue changes them"""
    with patch.object(module, "RPI_ENABLED") as rpi, \
            patch.object(module, "SERIAL", True), \
            patch.object(module, "InterestingLogRotator") as logs, \
            patch.object(module, "IsPlannerFed") as planner, \
            patch.object(module, "Thread") as thread:
        planner.return_value.return_value = False
        yield MagicMock(rpi=rpi, logs=logs, planner=planner.return_value,
                        thread=thread)


@pytest.fixture
def queue(tmp_path):
    """Queue with the mocked adapter and parser, nothing runs on its own"""
    queue_ = SerialQueue(MagicMock(), MagicMock(), str(tmp_path / "t"))
    yield queue_
    SerialQueue._MCSingleton__instance = None


@pytest.fixture
def monitored(tmp_path):
    """The monitored queue"""
    queue_ = MonitoredSerialQueue(MagicMock(), MagicMock(),
                                  str(tmp_path / "t"))
    yield queue_
    SerialQueue._MCSingleton__instance = None
    MonitoredSerialQueue._MCSingleton__instance = None


def written(queue):
    """Lines written to the serial adapter"""
    return [call.args[0] for call in queue.serial_adapter.write.call_args_list]


def send_all(queue):
    """Sends and confirms everything which is queued"""
    while not queue.is_empty():
        queue._send()
        queue._confirmed()


# --- basics ---

def test_registers_handlers(queue):
    """Confirmation has the highest priority"""
    calls = queue.serial_parser.add_handler.call_args_list
    assert calls[0].args[0] is module.CONFIRMATION_REGEX
    assert calls[0].kwargs["priority"] == float("inf")
    assert calls[1].args[0] is module.RESEND_REGEX


def test_empty_queue(queue):
    """Nothing to send"""
    assert queue.is_empty()
    assert queue.peek_next() is None
    assert not queue.can_write()


def test_order_of_instructions(queue):
    """Priority queue first, otherwise first in first out"""
    first, second, urgent = (Instruction("G1"), Instruction("G2"),
                             Instruction("M105"))
    queue.enqueue_one(first)
    queue.enqueue_one(second)
    queue.enqueue_one(urgent, to_front=True)
    assert not queue.is_empty()
    assert queue.peek_next() is urgent
    send_all(queue)
    assert written(queue) == [b"M105\n", b"G1\n", b"G2\n"]


def test_enqueue_list(queue):
    """Whole list stays together, in order"""
    queue.enqueue_list([Instruction("G1"), Instruction("G2")], to_front=True)
    send_all(queue)
    assert written(queue) == [b"G1\n", b"G2\n"]
    assert queue.send_event.is_set()


def test_planner_fed_lets_unimportant_instruction_through(queue,
                                                          global_conditions):
    """A full planner buffer is the time for the low priority ones"""
    global_conditions.planner.return_value = True
    queue.enqueue_one(Instruction("G1"))
    queue.enqueue_one(Instruction("M105"), to_front=True)
    assert queue.peek_next().message == "G1"
    queue._send()
    assert queue.current_instruction.message == "G1"
    assert queue.is_planner_fed.is_fed is False


def test_cannot_send_while_busy(queue):
    """The next instruction waits for the confirmation"""
    queue.enqueue_one(Instruction("G1"))
    queue.enqueue_one(Instruction("G2"))
    queue._send()
    assert not queue.can_write()
    with pytest.raises(RuntimeError):
        queue._next_instruction()


def test_closed_queue_does_not_write(queue):
    """Closed queue is silent"""
    queue.enqueue_one(Instruction("G1"))
    queue.closed = True
    assert not queue.can_write()


def test_block_and_unblock(queue):
    """Blocking sending nudges the sender only when unblocking"""
    queue.block_sending()
    queue.send_event.clear()
    queue.unblock_sending()
    assert queue.send_event.is_set()
    queue.send_event.clear()
    queue.unblock_sending()
    assert not queue.send_event.is_set()


def test_stop_wakes_the_sender(queue):
    """Stop sets the events"""
    queue.stop()
    assert queue.quit_evt.is_set()
    assert queue.send_event.is_set()
    queue.wait_stopped()
    queue.sender_thread.join.assert_called_once_with()


def test_keep_sending(queue):
    """The sender thread sends one instruction per nudge"""
    queue.enqueue_one(Instruction("G1"))
    queue.send_event.set()
    waits = iter([None])

    def wait():
        try:
            next(waits)
        except StopIteration:
            queue.quit_evt.set()
        return True

    queue.send_event = MagicMock()
    queue.send_event.wait.side_effect = wait
    with patch.object(module, "prctl_name"):
        queue._keep_sending()
    assert written(queue) == [b"G1\n"]


def test_keep_sending_survives_write_errors(queue):
    """A failing write is left for the serial reader to fix"""
    queue.enqueue_one(Instruction("G1"))
    queue.serial_adapter.write.side_effect = SerialException("gone")
    queue.send_event = MagicMock()
    queue.send_event.wait.side_effect = [True, True]
    calls = {"count": 0}

    def quit_after_first():
        calls["count"] += 1
        if calls["count"] > 1:
            queue.quit_evt.set()
        return True

    queue.send_event.wait.side_effect = quit_after_first
    with patch.object(module, "prctl_name"):
        queue._keep_sending()


def test_keep_sending_blocked(queue):
    """Blocked queue sends nothing"""
    queue.enqueue_one(Instruction("G1"))
    queue.block_sending()
    queue.send_event = MagicMock()
    queue.send_event.wait.side_effect = [True, True]
    queue.quit_evt.is_set = MagicMock(side_effect=[False, True])
    with patch.object(module, "prctl_name"):
        queue._keep_sending()
    assert not written(queue)


# --- sending ---

def test_numbered_messages(queue):
    """Print instructions get numbers, checksums and enter the history"""
    queue.enqueue_one(Instruction("G1 X1", to_checksum=True))
    queue.enqueue_one(Instruction("G1 X2", to_checksum=True))
    send_all(queue)
    data = written(queue)
    assert data[0].startswith(b"N1 G1 X1 *")
    assert data[1].startswith(b"N2 G1 X2 *")
    assert queue.message_number == 2
    assert len(queue.send_history) == 2
    queue.is_planner_fed.process_value.assert_called()


def test_message_number_wraps_around(queue):
    """The maximum number is reset by M110"""
    queue.message_number = module.MAX_INT - 1
    queue.enqueue_one(Instruction("G1", to_checksum=True))
    queue._send()
    assert queue.priority_queue[-1].message == "M110 N0"


def test_m110_gets_a_g4_workaround(queue):
    """M110 is preceded by M400 to sync the firmware buffers"""
    queue.enqueue_one(Instruction("M110 N5"))
    changed = MagicMock()
    queue.message_number_changed.connect(changed, weak=False)
    queue._send()
    assert queue.current_instruction.message == "M400"
    queue._confirmed()
    queue._send()
    assert queue.current_instruction.message == "M110 N5"
    assert queue.message_number == 5
    changed.assert_called_once()
    assert queue.worked_around_m110 is False


def test_m110_without_a_number(queue):
    """M110 with an empty number resets the number to zero"""
    queue.worked_around_m110 = True
    queue.message_number = 9
    queue.enqueue_one(Instruction("M110 N"))
    queue._send()
    assert queue.message_number == 0


def test_too_long_message_is_only_a_warning(queue):
    """The queue sends it anyway"""
    queue.rx_max = 3
    queue.enqueue_one(Instruction("G28 X Y Z"))
    queue._send()
    assert written(queue) == [b"G28 X Y Z\n"]


def test_output_capture(queue):
    """Capturing instructions are hooked up while they are current"""
    instruction = MatchableInstruction("M105")
    queue.enqueue_one(instruction)
    queue._send()
    queue.serial_parser.add_handler.assert_called_with(
        instruction.capture_matching, instruction.output_captured,
        priority=queue.serial_parser.add_handler.call_args.kwargs["priority"])
    queue._confirmed()
    queue.serial_parser.remove_handler.assert_called_once_with(
        instruction.capture_matching, instruction.output_captured)


def test_confirmation_signal_and_state(queue, global_conditions):
    """A confirmation is announced and proves the port works"""
    confirmed = MagicMock()
    queue.instruction_confirmed_signal.connect(confirmed, weak=False)
    queue.enqueue_one(Instruction("G1"))
    queue._send()
    queue._confirmed()
    confirmed.assert_called_once()
    assert queue.current_instruction is None
    assert global_conditions.rpi.state == CondState.OK


def test_unexpected_confirmation_is_ignored(queue):
    """Confirmation without a sent instruction"""
    queue._confirmed()
    assert queue.current_instruction is None


def test_instruction_refusing_confirmation(queue, global_conditions):
    """A matchable instruction without a match is not confirmed"""
    instruction = MandatoryMatchableInstruction("M105")
    queue.enqueue_one(instruction)
    queue._send()
    queue._confirmed()
    assert queue.current_instruction is instruction
    global_conditions.logs.trigger.assert_called_once()
    queue._confirmed(force=True)
    assert queue.current_instruction is None


def test_confirmation_handler(queue):
    """The regular expression handler confirms"""
    queue.enqueue_one(Instruction("G1"))
    queue._send()
    queue._confirmation_handler(object(), MagicMock())
    assert queue.current_instruction is None


# --- message numbers ---

def test_set_message_number(queue):
    """The number can be set for the power panic recovery"""
    queue.set_message_number(42)
    assert queue.message_number == 42


def test_reset_message_number(queue):
    """M110 N0 gets in front"""
    queue.enqueue_one(Instruction("M105"), to_front=True)
    queue.reset_message_number()
    assert [i.message for i in queue.priority_queue] == ["M110 N0", "M105"]


def test_replenish_history(queue):
    """The history is rebuilt from the messages"""
    queue.message_number = 10
    queue.replenish_history(["G1", "G2", "G3"])
    assert [i.number for i in queue.send_history] == [8, 9, 10]
    assert queue.send_history[0].data.startswith(b"N8 G1 *")


# --- resends ---

def numbered(queue, count):
    """Sends and confirms count numbered instructions"""
    for i in range(count):
        queue.enqueue_one(Instruction(f"G1 X{i}", to_checksum=True))
    send_all(queue)


def test_resend_requested(queue):
    """The old instructions are queued again for the recovery"""
    numbered(queue, 5)
    queue._resend_handler(object(), module.RESEND_REGEX.match("Resend: 4"))
    assert [i.number for i in queue.recovery_list] == [5, 4]
    assert queue.peek_next() is queue.recovery_list[-1]
    assert queue.peek_next().number == 4
    queue._send()
    assert written(queue)[-1].startswith(b"N4 ")


def test_resend_of_the_future(queue):
    """A number we have not sent is ignored"""
    numbered(queue, 2)
    queue._resend_handler(object(), module.RESEND_REGEX.match("Resend: 9"))
    assert not queue.recovery_list


def test_resend_for_unnumbered_message_recovers_rx(queue):
    """A resend while sending an unnumbered one means a lost buffer"""
    numbered(queue, 3)
    queue.enqueue_one(Instruction("M105"))
    queue._send()
    queue._resend_handler(object(), module.RESEND_REGEX.match("Resend: 3"))
    assert written(queue)[-1] == b"M105\n"  # sent again
    assert queue.recovery_list


def test_impossible_resend(queue):
    """Asking for more than we remember is fatal"""
    failed = MagicMock()
    queue.serial_queue_failed.connect(failed, weak=False)
    numbered(queue, 2)
    queue._resend(50)
    failed.assert_called_once()
    assert queue.has_failed is True


def test_rx_got_yeeted(queue):
    """The current instruction is sent again"""
    queue.enqueue_one(Instruction("G1"))
    queue._send()
    queue._rx_got_yeeted()
    assert written(queue) == [b"G1\n", b"G1\n"]


def test_rx_yeet_without_instruction(queue):
    """Nothing to resend"""
    queue._rx_got_yeeted()
    assert not written(queue)


# --- flushing ---

def test_flush_print_queue(queue, global_conditions):
    """Numbered instructions are dropped, the others stay"""
    queue.enqueue_one(Instruction("G1", to_checksum=True), to_front=True)
    queue.enqueue_one(Instruction("M105"), to_front=True)
    queue.enqueue_one(Instruction("G2"))
    queue.flush_print_queue()
    assert [i.message for i in queue.priority_queue] == ["M105"]
    assert len(queue.queue) == 1
    global_conditions.logs.trigger.assert_called_once()


def test_flush_print_queue_keeps_the_current_one(queue):
    """The print instruction the printer got waits for its answer"""
    instruction = Instruction("G1", to_checksum=True)
    queue.enqueue_one(instruction)
    queue._send()
    queue.flush_print_queue()
    assert queue.current_instruction is instruction
    assert not instruction.is_confirmed()
    queue._confirmed()
    assert instruction.is_confirmed()
    assert not instruction.flushed


def test_flush_print_queue_keeps_a_poll(queue):
    """A poll in flight during a print stop keeps waiting for its answer"""
    instruction = MandatoryMatchableInstruction("M27 P")
    queue.enqueue_one(instruction, to_front=True)
    queue._send()
    queue.flush_print_queue()
    assert queue.current_instruction is instruction
    assert not instruction.is_confirmed()


def test_flush_queues(queue):
    """Everything is confirmed without sending"""
    instructions = [Instruction("G1"), Instruction("G2"),
                    Instruction("M105")]
    queue.enqueue_one(instructions[0])
    queue.enqueue_one(instructions[1])
    queue.enqueue_one(instructions[2], to_front=True)
    queue._send()
    before = len(written(queue))
    queue._flush_queues()
    assert queue.is_empty()
    assert queue.current_instruction is None
    assert all(i.is_confirmed() for i in instructions)
    assert len(written(queue)) == before
    assert all(i.flushed for i in instructions)


# --- reconnection ---

def reconnected(queue, **kwargs):
    """Runs the reconnection handler in this thread, confirming at once"""
    with patch.object(Instruction, "wait_for_confirmation",
                      lambda self, timeout=None: True), \
            patch.object(module, "prctl_name"):
        queue._printer_reconnected(**kwargs)


def test_reconnected_while_printing(queue):
    """The print is stopped"""
    queue.enqueue_one(Instruction("G1"))
    queue.enqueue_one(Instruction("G2"))
    queue._send()  # G1 is in flight, G2 is waiting
    reconnected(queue, was_printing=True, was_power_panic=False)
    assert [i.message for i in queue.priority_queue] == ["M603"]
    assert not queue.queue


def test_reconnected_after_power_panic(queue):
    """The power panic keeps the printer as it is"""
    reconnected(queue, was_printing=True, was_power_panic=True)
    assert queue.is_empty()


def test_reconnected_after_communication_failure(queue):
    """The user is told and the printer stopped"""
    queue.has_failed = True
    reconnected(queue, was_printing=False, was_power_panic=False)
    assert [i.message for i in queue.priority_queue] == [
        "M1 FW COMM ERR. Aborted", "M603", "M300 S880 P200"]
    assert queue.has_failed is False


def test_reconnected_starts_a_thread(queue, global_conditions):
    """The recovery runs in its own thread"""
    global_conditions.thread.reset_mock()
    queue.printer_reconnected(True, False)
    global_conditions.thread.assert_called_once()
    kwargs = global_conditions.thread.call_args.kwargs
    assert kwargs["args"] == (True, False)


# --- monitored ---

def test_monitored_handlers(monitored):
    """Every sign of life renews the timeout"""
    regexes = {call.args[0] for call in
               monitored.serial_parser.add_handler.call_args_list}
    assert {module.BUSY_REGEX, module.ATTENTION_REGEX, module.HEATING_REGEX,
            module.HEATING_HOTEND_REGEX} <= regexes
    handler = [call.args[1] for call in
               monitored.serial_parser.add_handler.call_args_list
               if call.args[0] is module.BUSY_REGEX][0]
    monitored.stuck_counter = 2
    monitored.last_event_on = 0
    handler(None, None)
    assert monitored.stuck_counter == 0
    assert monitored.last_event_on > 0


def test_current_delay(monitored):
    """The delay is known only with something to wait for"""
    assert monitored.get_current_delay() == 0
    monitored.enqueue_one(Instruction("G1"))
    monitored.last_event_on = module.time() - 10
    assert 9 < monitored.get_current_delay() < 11


def test_check_status_in_time(monitored, global_conditions):
    """Fresh confirmation, nothing happens"""
    monitored.enqueue_one(Instruction("G1"))
    monitored.check_status()
    global_conditions.logs.trigger.assert_not_called()


def test_check_status_timeout(monitored, global_conditions):
    """The silent printer lost the buffer"""
    monitored.enqueue_one(Instruction("G1"))
    monitored._send()
    monitored.last_event_on = module.time() - module.SERIAL_QUEUE_TIMEOUT - 1
    monitored.check_status()
    assert monitored.stuck_counter == 1
    assert written(monitored) == [b"G1\n", b"G1\n"]
    global_conditions.logs.trigger.assert_called_once()
    monitored.serial_adapter.close.assert_not_called()


def test_check_status_closes_a_stuck_serial(monitored):
    """Repeated timeouts close the port"""
    monitored.enqueue_one(Instruction("G1"))
    monitored._send()
    for _ in range(3):
        monitored.last_event_on = \
            module.time() - module.SERIAL_QUEUE_TIMEOUT - 1
        monitored.check_status()
    monitored.serial_adapter.close.assert_called()


def test_monitored_confirmation_renews_timeout(monitored):
    """A confirmation is a sign of life"""
    monitored.enqueue_one(Instruction("G1"))
    monitored._send()
    monitored.last_event_on = 0
    monitored._confirmed()
    assert monitored.last_event_on > 0


def test_keep_monitoring(monitored):
    """The monitoring loop calls the status check"""
    with patch.object(module, "loop_until") as loop, \
            patch.object(module, "prctl_name"):
        monitored.keep_monitoring()
    assert loop.call_args.args[2] == monitored.check_status


def test_monitored_stop(monitored):
    """The threshold is saved, the monitor joined"""
    monitored.stop()
    monitored.is_planner_fed.save.assert_called_once_with()
    monitored.wait_stopped()
    monitored.monitoring_thread.join.assert_called_once_with()


# --- with a printer on the line ---

def print_lines(queue, printer, count):
    """Sends count print moves, the printer answers all but the last one,
    that one is still in its buffer"""
    for i in range(1, count + 1):
        queue.enqueue_one(Instruction(f"G1 X{i}", to_checksum=True),
                          to_front=True)
    for _ in range(count - 1):
        run_sender(queue)
        printer.answer()
    run_sender(queue)


def stop_print(queue):
    """What the file printer does at the end of a stopped print: enqueues
    M77 to stop the print timer, flushes the print instructions and
    enqueues M603. Returns the M77 and the M603"""
    timer = Instruction("M77")
    queue.enqueue_one(timer, to_front=True)
    queue.flush_print_queue()
    stop = Instruction("M603")
    queue.enqueue_one(stop, to_front=True)
    return timer, stop


def finish_stop(queue, printer, timer, stop):
    """The printer answers M77 and M603, each one confirms its own"""
    run_sender(queue)
    assert printer.gcodes == ["M77"]
    assert printer.answer() == "M77"
    assert timer.is_confirmed()
    assert not stop.is_confirmed()
    run_sender(queue)
    assert printer.answer() == "M603"
    assert stop.is_confirmed()
    assert queue.current_instruction is None


def test_print_stop_keeps_the_answers_in_step(serial_line, caplog):
    """The printer answers the print move it got before the stop. That ok
    does not confirm the instructions enqueued by the stop, those wait for
    their own"""
    queue, printer = serial_line.queue, serial_line.printer
    print_lines(queue, printer, 3)
    assert printer.gcodes == ["G1 X3"]

    timer, stop = stop_print(queue)
    run_sender(queue)
    assert printer.gcodes == ["G1 X3"]
    assert printer.answer() == "G1 X3"
    assert not timer.is_confirmed()

    finish_stop(queue, printer, timer, stop)
    assert "Unexpected message confirmation" not in caplog.text


def test_poll_in_flight_during_print_stop_gets_its_answer(serial_line):
    """Only the print instructions are flushed when a print stops, a poll
    the printer already got gets its own answer"""
    queue, printer = serial_line.queue, serial_line.printer
    poll = MandatoryMatchableInstruction(
        "M27 P", capture_matching=M27_OUTPUT_REGEX)
    queue.enqueue_one(poll, to_front=True)
    run_sender(queue)

    timer, _ = stop_print(queue)
    assert printer.answer("Not SD printing") == "M27 P"
    run_sender(queue)

    assert poll.is_confirmed()
    assert not poll.flushed
    assert poll.match().group("no_print")
    assert queue.current_instruction is timer


def test_damaged_line_at_print_stop_is_not_sent_again(serial_line, caplog):
    """The print move in flight during the stop came damaged, the printer
    asks for it again. No print move is sent after the stop"""
    queue, printer = serial_line.queue, serial_line.printer
    print_lines(queue, printer, 3)
    timer, stop = stop_print(queue)
    run_sender(queue)

    assert printer.reject() == "G1 X3"
    finish_stop(queue, printer, timer, stop)
    assert printer.received == ["G1 X1", "G1 X2", "G1 X3", "M77", "M603"]
    assert "Unexpected message confirmation" not in caplog.text


def silent_for(queue, seconds):
    """The printer has said nothing for the given time"""
    queue.last_event_on = module.time() - seconds


BUSY = "echo:busy: processing"


def test_lost_line_at_print_stop_is_not_sent_again(serial_line):
    """The printer lost the print move in flight during the stop, it stays
    silent. It said busy before (the keepalive is on), so the stop waits
    only a short time for the answer. The move is not sent again"""
    queue, printer = serial_line.queue, serial_line.printer
    printer.say(BUSY)
    print_lines(queue, printer, 3)
    timer, stop = stop_print(queue)
    run_sender(queue)

    assert printer.lose() == "G1 X3"
    silent_for(queue, SERIAL_QUEUE_STOPPED_PRINT_TIMEOUT + 1)
    queue.check_status()
    finish_stop(queue, printer, timer, stop)
    assert printer.received == ["G1 X1", "G1 X2", "G1 X3", "M77", "M603"]


def test_stopped_print_line_being_worked_on_waits(serial_line):
    """The printer works on the print move in flight during the stop and
    says busy, as the firmware does every two seconds. The move waits for
    its answer, the stop goes on after it"""
    queue, printer = serial_line.queue, serial_line.printer
    printer.say(BUSY)
    print_lines(queue, printer, 3)
    timer, stop = stop_print(queue)
    run_sender(queue)

    silent_for(queue, SERIAL_QUEUE_STOPPED_PRINT_TIMEOUT + 1)
    printer.say(BUSY)
    queue.check_status()
    assert printer.gcodes == ["G1 X3"]
    assert printer.answer() == "G1 X3"
    finish_stop(queue, printer, timer, stop)


def test_running_print_line_gets_the_long_timeout(serial_line):
    """A line of a running print is not given up after the short time,
    the printer can work on it longer"""
    queue, printer = serial_line.queue, serial_line.printer
    print_lines(queue, printer, 3)

    silent_for(queue, SERIAL_QUEUE_STOPPED_PRINT_TIMEOUT + 1)
    queue.check_status()
    assert printer.received == ["G1 X1", "G1 X2", "G1 X3"]
    assert queue.current_instruction.message == "G1 X3"

    silent_for(queue, module.SERIAL_QUEUE_TIMEOUT + 1)
    queue.check_status()
    assert printer.received == ["G1 X1", "G1 X2", "G1 X3", "G1 X3"]


def test_next_print_lines_are_sent_again_on_request(serial_line):
    """The print after a stopped one numbers its lines from the start
    again, the printer gets those lines again when it asks for them"""
    queue, printer = serial_line.queue, serial_line.printer
    print_lines(queue, printer, 3)
    timer, stop = stop_print(queue)
    assert printer.answer() == "G1 X3"
    finish_stop(queue, printer, timer, stop)

    queue.reset_message_number()
    run_sender(queue)  # M400 before M110
    printer.answer()
    run_sender(queue)
    assert printer.answer() == "M110 N0"
    print_lines(queue, printer, 3)
    assert printer.reject() == "G1 X3"
    run_sender(queue)
    assert printer.gcodes == ["G1 X3"]


def test_confirmation_racing_with_a_timeout(serial_line, caplog):
    """The printer answers just after the monitoring thread found the wait
    for the answer too long. While the serial reader thread confirms the
    instruction, the monitoring thread goes on to send it again, believing
    the printer lost it. The confirmed instruction is not sent again"""
    queue, printer = serial_line.queue, serial_line.printer
    homing = Instruction("G28")
    queue.enqueue_one(homing)
    run_sender(queue)
    timed_out = []

    def monitoring_thread_runs(_):
        """The scheduler switches to the monitoring thread while the reader
        thread handles the confirmation"""
        if not timed_out:
            timed_out.append(True)
            queue._rx_got_yeeted()

    queue.instruction_confirmed_signal.connect(monitoring_thread_runs)
    assert printer.answer() == "G28"
    run_sender(queue)

    assert homing.is_confirmed()
    assert timed_out
    assert not printer.gcodes
    assert queue.current_instruction is None
    assert "Unexpected message confirmation" not in caplog.text


def stopped_line_needs_the_long_timeout(queue, printer):
    """A print gets stopped with its last move in flight. The printer stays
    silent, but it still could be working on the move: the move is given
    the long time before it is given up"""
    print_lines(queue, printer, 3)
    timer, stop = stop_print(queue)
    run_sender(queue)

    silent_for(queue, SERIAL_QUEUE_STOPPED_PRINT_TIMEOUT + 1)
    queue.check_status()
    assert queue.current_instruction.message == "G1 X3"
    assert printer.answer() == "G1 X3"  # the late answer still comes
    finish_stop(queue, printer, timer, stop)


def test_stopped_line_without_keepalive(serial_line):
    """The printer never said busy, its keepalive may be off (farm mode)"""
    stopped_line_needs_the_long_timeout(serial_line.queue,
                                        serial_line.printer)


def test_stopped_line_after_m113(serial_line):
    """M113 can turn the keepalive off, it has to be seen again"""
    queue, printer = serial_line.queue, serial_line.printer
    printer.say(BUSY)
    queue.enqueue_one(Instruction("M113 S0"))
    run_sender(queue)
    assert printer.answer() == "M113 S0"
    stopped_line_needs_the_long_timeout(queue, printer)


def test_stopped_line_after_reconnection(serial_line):
    """The reconnected printer has to show its keepalive again"""
    queue, printer = serial_line.queue, serial_line.printer
    printer.say(BUSY)
    printer.reset()
    queue._printer_reconnected(was_printing=False, was_power_panic=False)
    stopped_line_needs_the_long_timeout(queue, printer)


def test_timeout_after_the_answer_does_not_resend(serial_line, caplog):
    """The monitoring thread decides the stopped print move got lost.
    Before it gets to throw it out, the printer answers it and the sender
    thread sends M77. M77 is not touched, the printer runs it only once"""
    queue, printer = serial_line.queue, serial_line.printer
    printer.say(BUSY)
    print_lines(queue, printer, 3)
    timer, stop = stop_print(queue)
    run_sender(queue)
    timed_out = queue.current_instruction

    assert printer.answer() == "G1 X3"
    run_sender(queue)
    assert not queue._rx_got_yeeted(expected=timed_out)
    finish_stop(queue, printer, timer, stop)
    assert printer.received == ["G1 X1", "G1 X2", "G1 X3", "M77", "M603"]
    assert "Unexpected message confirmation" not in caplog.text


def test_resend_racing_with_print_stop(serial_line):
    """The printer asks for the print move in flight again at the moment
    the print gets stopped. Between the reader thread deciding to send it
    again and doing so, the file printer thread stops the print. The move
    is not sent again"""
    queue, printer = serial_line.queue, serial_line.printer
    print_lines(queue, printer, 3)
    real_resend = queue._resend
    stopped = []

    def file_printer_thread_runs(count):
        stopped.append(stop_print(queue))
        real_resend(count)

    with patch.object(queue, "_resend", side_effect=file_printer_thread_runs):
        assert printer.reject() == "G1 X3"
    finish_stop(queue, printer, *stopped[0])
    assert printer.received == ["G1 X1", "G1 X2", "G1 X3", "M77", "M603"]


def test_failing_write_of_a_timed_out_instruction(serial_line, caplog):
    """The serial line fails while sending a timed out instruction again,
    the monitoring thread survives it and leaves the rest to the reader"""
    queue, printer = serial_line.queue, serial_line.printer
    queue.enqueue_one(Instruction("G28"))
    run_sender(queue)
    assert printer.lose() == "G28"

    with patch.object(printer, "write", side_effect=OSError("USB gone")), \
            caplog.at_level(logging.INFO):
        silent_for(queue, module.SERIAL_QUEUE_TIMEOUT + 1)
        queue.check_status()
    assert "Sending an instruction again has failed" in caplog.text


def test_non_ascii_instruction(serial_line):
    """Only ASCII goes to the printer, other text does not stop the sending
    of the following instructions"""
    queue, printer = serial_line.queue, serial_line.printer
    queue.enqueue_one(Instruction("M23 /složka/žluťák.gco"))
    queue.enqueue_one(Instruction("M24"))
    run_sender(queue)
    assert printer.answer() == "M23 /slozka/zlutak.gco"
    run_sender(queue)
    assert printer.answer() == "M24"
