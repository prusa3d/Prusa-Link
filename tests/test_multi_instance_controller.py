"""Tests of the multi instance controller and of the runner component"""
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from prusa.link.multi_instance import (
    controller as controller_module,  # type:ignore  # noqa: E501
)
from prusa.link.multi_instance import runner_component  # type:ignore
from prusa.link.multi_instance.const import (  # type:ignore
    UDEV_REFRESH_QUEUE_NAME,
    WEB_REFRESH_QUEUE_NAME,
)
from prusa.link.multi_instance.controller import Controller  # type:ignore
from prusa.link.multi_instance.runner_component import (  # type:ignore
    RunnerComponent,
)

# pylint: disable=redefined-outer-name

USER = SimpleNamespace(pw_name="pi", pw_uid=1000, pw_gid=1000)


@pytest.fixture
def controller():
    """The controller over mocked components"""
    with patch.object(controller_module, "MultiInstanceConfig"), \
            patch.object(controller_module, "ConfigComponent") as config, \
            patch.object(controller_module, "RunnerComponent") as runner, \
            patch.object(controller_module, "IPCConsumer") as consumer, \
            patch.object(controller_module, "pyudev") as pyudev:
        controller_ = Controller(USER, "")
        controller_.mocks = SimpleNamespace(
            config=config.return_value, runner=runner.return_value,
            consumer=consumer.return_value, consumer_class=consumer,
            config_class=config, pyudev=pyudev)
        yield controller_


def test_controller_wiring(controller):
    """Rescan is handled and config changes are listened to"""
    mocks = controller.mocks
    mocks.config_class.assert_called_once_with(
        controller.multi_instance_config, USER)
    mocks.consumer_class.assert_called_once_with(
        UDEV_REFRESH_QUEUE_NAME, chown_uid=1000, chown_gid=1000)
    mocks.consumer.add_handler.assert_called_once_with(
        "rescan", controller.rescan)
    mocks.config.config_changed_signal.connect.assert_called_once_with(
        controller.config_changed)


def test_run(controller):
    """The instances start, the serial devices are watched, the printers
    connected before the start are configured, then the controller waits
    for the queue"""
    mocks = controller.mocks
    mocks.config.configure_new.return_value = []
    controller.run()
    mocks.runner.start_configured.assert_called_once_with()
    mocks.consumer.start.assert_called_once_with()
    monitor = mocks.pyudev.Monitor.from_netlink.return_value
    monitor.filter_by.assert_called_once_with("tty")
    observer_class = mocks.pyudev.MonitorObserver
    assert observer_class.call_args.args == (monitor,)
    assert observer_class.call_args.kwargs["callback"] \
        == controller.device_event
    observer_class.return_value.start.assert_called_once_with()
    mocks.config.configure_new.assert_called_once_with()
    mocks.consumer.ipc_queue_thread.join.assert_called_once_with()


@pytest.mark.parametrize(("action", "rescans"), [
    ("add", True), ("remove", False), ("change", False)])
def test_device_event(controller, action, rescans):
    """Only a new device can be a new printer"""
    controller.mocks.config.configure_new.return_value = []
    controller.device_event(SimpleNamespace(action=action))
    assert controller.mocks.config.configure_new.called is rescans


def test_failed_rescan_is_logged(controller, caplog):
    """A failing rescan does not kill the udev monitor or the manager"""
    controller.mocks.config.configure_new.side_effect = OSError("boom")
    controller.device_event(SimpleNamespace(action="add"))
    controller.run()
    assert caplog.text.count("Rescanning printers failed") == 2
    controller.mocks.consumer.ipc_queue_thread.join.assert_called_once_with()


def test_rescan_starts_only_new_printers(controller):
    """Only the newly configured printers get an instance"""
    controller.multi_instance_config.printers = [
        SimpleNamespace(serial_number="A", config_path="/a.ini"),
        SimpleNamespace(serial_number="B", config_path="/b.ini"),
    ]
    controller.mocks.config.configure_new.return_value = ["B"]
    controller.rescan()
    controller.mocks.runner.load_instance.assert_called_once_with("/b.ini")


def test_stop(controller):
    """The udev monitor and the queue stop"""
    controller.mocks.config.configure_new.return_value = []
    controller.run()
    controller.stop()
    controller.mocks.pyudev.MonitorObserver.return_value.stop \
        .assert_called_once_with()
    controller.mocks.consumer.stop.assert_called_once_with()


def test_stop_before_run(controller):
    """Without the udev monitor only the queue stops"""
    controller.stop()
    controller.mocks.consumer.stop.assert_called_once_with()


def test_remove_all_printers(controller):
    """Passed to the config component, the old udev rules of the printers
    are not needed then"""
    controller.remove_all_printers()
    controller.mocks.config.remove_all_printers.assert_called_once_with()
    controller.mocks.config.remove_legacy_udev_rules.assert_called_once_with()


def test_run_moves_away_from_legacy_rules_first(controller):
    """The instances start with the new ports, after the old rules
    are gone"""
    calls = []
    mocks = controller.mocks
    mocks.config.configure_new.return_value = []
    mocks.config.update_legacy_ports.side_effect = \
        lambda: calls.append("ports")
    mocks.config.remove_legacy_udev_rules.side_effect = \
        lambda: calls.append("rules")
    mocks.runner.start_configured.side_effect = \
        lambda: calls.append("start")
    controller.run()
    assert calls == ["ports", "rules", "start"]


def test_run_survives_legacy_failure(controller, caplog):
    """The instances start even when moving away from the old rules
    fails"""
    mocks = controller.mocks
    mocks.config.configure_new.return_value = []
    mocks.config.update_legacy_ports.side_effect = OSError("boom")
    controller.run()
    mocks.runner.start_configured.assert_called_once_with()
    assert "Moving away from the old udev rules failed" in caplog.text


def test_config_changed_notifies_the_web(controller):
    """The web server learns about the change, the disk is synced"""
    with patch.object(controller_module, "IPCSender") as sender, \
            patch.object(controller_module.os, "sync") as sync:
        controller.config_changed()
    sender.assert_called_once_with(WEB_REFRESH_QUEUE_NAME)
    sender.return_value.send.assert_called_once_with("refresh")
    sync.assert_called_once_with()


# --- runner ---

@pytest.fixture
def runner(tmp_path):
    """The runner with one printer"""
    config = MagicMock()
    config.daemon.data_dir = str(tmp_path)
    config.daemon.pid_file = str(tmp_path / "prusalink.pid")
    multi = SimpleNamespace(printers=[
        SimpleNamespace(name="printer1", config_path="/one.ini")])
    with patch.object(runner_component, "Config", return_value=config), \
            patch.object(runner_component, "FakeArgs"), \
            patch.object(runner_component.subprocess, "run") as run, \
            patch.object(runner_component.os, "geteuid", return_value=1000):
        runner_ = RunnerComponent(multi, USER, "/home/pi/.local/bin/")
        runner_.run = run
        runner_.config = config
        yield runner_


def test_load_instance_starts_the_process(runner, tmp_path):
    """The pid file is removed and the instance is started by a shell,
    the manager runs as the user already"""
    (tmp_path / "prusalink.pid").write_text("1")
    runner.load_instance("/one.ini")
    assert not (tmp_path / "prusalink.pid").exists()
    assert runner.run.call_args.args[0] == [
        "/bin/sh", "-c",
        "/home/pi/.local/bin/prusalink -i -c /one.ini start"]
    assert runner.run.call_args.kwargs["check"] is True
    assert [loaded.config_path for loaded in runner.loaded] == ["/one.ini"]


def test_load_instance_as_root(runner):
    """The manager of the old images runs as root, the instance still runs
    as the user"""
    with patch.object(runner_component.os, "geteuid", return_value=0):
        runner.load_instance("/one.ini")
    assert runner.run.call_args.args[0] == [
        "su", "pi", "-c",
        "/home/pi/.local/bin/prusalink -i -c /one.ini start"]


def test_load_instance_twice(runner):
    """An already loaded instance is not started again"""
    runner.load_instance("/one.ini")
    runner.load_instance("/one.ini")
    runner.run.assert_called_once()


def test_load_instance_failure_is_not_recorded(runner):
    """A failing start is not remembered"""
    runner.run.side_effect = subprocess.CalledProcessError(1, "cmd")
    with pytest.raises(subprocess.CalledProcessError):
        runner.load_instance("/one.ini")
    assert not runner.loaded


def test_start_configured(runner):
    """Every configured printer is loaded"""
    runner.start_configured()
    assert [loaded.config_path for loaded in runner.loaded] == ["/one.ini"]
