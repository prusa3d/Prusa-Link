"""A module implementing the controller of the PrusaLink Instance Manager"""

import logging
import os
from threading import Lock

import pyudev  # type: ignore

from .config_component import ConfigComponent, MultiInstanceConfig
from .const import UDEV_REFRESH_QUEUE_NAME, WEB_REFRESH_QUEUE_NAME
from .ipc_queue_adapter import IPCConsumer, IPCSender
from .runner_component import RunnerComponent

log = logging.getLogger(__name__)


class Controller:
    """Glue between the multi instance components"""

    def __init__(self, user_info, prepend_executables_with):
        self.user_info = user_info

        self.multi_instance_config = MultiInstanceConfig()

        self.config_component = ConfigComponent(
            self.multi_instance_config,
            self.user_info)
        self.runner_component = RunnerComponent(
            self.multi_instance_config,
            self.user_info,
            prepend_executables_with)

        self.ipc_consumer = IPCConsumer(UDEV_REFRESH_QUEUE_NAME,
                                        chown_uid=self.user_info.pw_uid,
                                        chown_gid=self.user_info.pw_gid)
        self.ipc_consumer.add_handler("rescan", self.rescan)
        # Rescans come from the udev monitor and from the message queue
        self.rescan_lock = Lock()
        self.udev_observer = None

        self.config_component.config_changed_signal.connect(
            self.config_changed)

    def run(self):
        """Starts the controller"""
        # The instances start with the new ports, the old rules can go then
        try:
            self.config_component.update_legacy_ports()
            self.config_component.remove_legacy_udev_rules()
        except Exception:  # pylint: disable=broad-except
            log.exception("Moving away from the old udev rules failed")
        self.runner_component.start_configured()
        self.ipc_consumer.start()

        # Udev tells everyone about new devices, no privileges needed
        monitor = pyudev.Monitor.from_netlink(pyudev.Context())
        monitor.filter_by("tty")
        self.udev_observer = pyudev.MonitorObserver(
            monitor, callback=self.device_event, name="mi_udev_monitor")
        self.udev_observer.start()
        # The printers connected before the manager started
        self.rescan_logged()

        self.ipc_consumer.ipc_queue_thread.join()
        log.info("Multi Instance Controller stopped")

    def device_event(self, device):
        """Rescans when a serial device appears"""
        if device.action == "add":
            self.rescan_logged()

    def rescan_logged(self):
        """Rescans, a failure must not stop the udev monitor thread or the
        manager start"""
        try:
            self.rescan()
        except Exception:  # pylint: disable=broad-except
            log.exception("Rescanning printers failed")

    def rescan(self):
        """Handles the rescan notification by attempting to configure
        all not configured printers and starting instances for them"""
        with self.rescan_lock:
            log.debug("Rescanning printers")
            configured = self.config_component.configure_new()
            for printer in self.multi_instance_config.printers:
                if printer.serial_number not in configured:
                    continue
                self.runner_component.load_instance(printer.config_path)

    def stop(self):
        """Stops the controller"""
        if self.udev_observer is not None:
            self.udev_observer.stop()
        self.ipc_consumer.stop()

    def remove_all_printers(self):
        """Removes all printers from the config"""
        self.config_component.remove_all_printers()
        self.config_component.remove_legacy_udev_rules()

    def config_changed(self, *_):
        """A callback handler for when the config changes"""
        # Notify the web server that the config has changed
        IPCSender(WEB_REFRESH_QUEUE_NAME).send("refresh")
        # Try to prevent config corruption on unexpected shutdown
        os.sync()
