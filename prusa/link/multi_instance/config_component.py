"""A module for managing the configuration files of multiple
PrusaLink instances"""
import grp
import logging
import os
import shutil
from configparser import ConfigParser
from pathlib import Path
from typing import List

from blinker import Signal
from extendparser import Get

from ..config import Config, FakeArgs, Model
from ..util import PrinterDevice, ensure_directory, get_usb_printers
from .const import (
    CONFIG_PATH_PATTERN,
    LEGACY_MULTI_INSTANCE_CONFIG_PATH,
    LEGACY_PORT_PATTERN,
    LEGACY_PRINTER_RULE_REGEX,
    LEGACY_TRIGGER_RULE_PATH,
    LEGACY_UDEV_RULES_DIRECTORY,
    MULTI_INSTANCE_CONFIG_PATH,
    PORT_RANGE_START,
    PRINTER_FOLDER_NAME_PATTERN,
    PRINTER_NAME_PATTERN,
)

log = logging.getLogger(__name__)


class MultiInstanceConfig(Get):
    """This class handles the multi instance config file"""

    def __init__(self):
        super().__init__()
        self.read(MULTI_INSTANCE_CONFIG_PATH)
        self.printers = []
        self.web = None

        self.web = Model(
            self.get_section(
                "web",
                (
                    ("port_range_start", int, PORT_RANGE_START),
                ),
            ),
        )

        for section in self.sections():
            if section == "web":
                continue

            try:
                self.add_from_section(section)
            except (FileNotFoundError, AttributeError, ValueError) as error:
                log.warning("Skipping printer section %s: %s", section, error)
                continue

    def add(self, printer_number, serial_number, config_path):
        """Adds a new printer config using specified parameters"""
        printer_name = PRINTER_NAME_PATTERN.format(
            printer_number=printer_number)
        printer = Model(
            self.get_section(
                printer_name,
                (
                    ("number", int, printer_number),
                    ("serial_number", str, serial_number),
                    ("config_path", str, config_path),
                ),
            ),
        )
        printer.name = printer_name
        self.printers.append(printer)

    def add_from_section(self, section_name: str):
        """Adds a new printer config using a section read from config"""
        printer = Model(
            self.get_section(
                section_name,
                (
                    ("number", int, None),
                    ("serial_number", str, None),
                    ("config_path", str, None),
                ),
            ),
        )
        printer.name = section_name
        for value in printer.values():
            if value is None:
                raise ValueError(f"Invalid config for printer {section_name}")
        if not os.path.isfile(printer.config_path):
            raise FileNotFoundError("The configured printer config "
                                    "file is missing")
        self.printers.append(printer)

    def save(self):
        """Writes everything from RAM to the config file"""
        known_printers = set()
        for printer in self.printers:
            known_printers.add(printer.name)
            if printer.name not in self:
                self.add_section(printer.name)
            for key, val in printer.items():
                if key == "name":
                    continue
                self.set(printer.name, key, str(val))

        if "web" not in self:
            self.add_section("web")
        for key, val in self.web.items():
            self.set("web", key, str(val))

        for section in self.sections():
            if section in known_printers:
                continue
            if section == "web":
                continue
            self.remove_section(section)

        with open(MULTI_INSTANCE_CONFIG_PATH, "w", encoding="UTF-8") as file:
            self.write(file)


def give_to_user(path, user_info):
    """Makes the user the owner of a file root made for them, so the
    manager can change it when it runs as the user. Only root can do it"""
    if os.geteuid() != 0:
        return
    os.chown(path, user_info.pw_uid, user_info.pw_gid)


def migrate_legacy_config(user_info):
    """Copies the configuration the manager kept in /etc/prusalink when it
    ran as root, so the printers keep their numbers, data folders and
    settings. Does nothing when there is nothing to migrate, or when it has
    been done already. The old files are left where they were."""
    if os.path.exists(MULTI_INSTANCE_CONFIG_PATH):
        return
    if not os.path.exists(LEGACY_MULTI_INSTANCE_CONFIG_PATH):
        return

    log.info("Migrating the multi instance configuration from %s",
             LEGACY_MULTI_INSTANCE_CONFIG_PATH)
    legacy = ConfigParser(interpolation=None)
    legacy.read(LEGACY_MULTI_INSTANCE_CONFIG_PATH)
    for section in legacy.sections():
        if section == "web":
            continue
        try:
            number = legacy.getint(section, "number")
            legacy_path = legacy.get(section, "config_path")
            config_path = CONFIG_PATH_PATTERN.format(number=number)
            shutil.copyfile(legacy_path, config_path)
            give_to_user(config_path, user_info)
        except Exception:  # pylint: disable=broad-except
            log.exception("Could not migrate the printer %s", section)
            continue
        legacy.set(section, "config_path", config_path)

    # Written last, the migration runs again if anything above crashed
    with open(MULTI_INSTANCE_CONFIG_PATH, "w", encoding="UTF-8") as file:
        legacy.write(file)
    give_to_user(MULTI_INSTANCE_CONFIG_PATH, user_info)


class ConfigComponent:
    """Manages the configuration files and directories"""

    def __init__(self, multi_instance_config, user_info):
        # -- create multi instance config --
        self.multi_instance_config = multi_instance_config
        self.user_info = user_info

        self.highest_printer_number = self._get_highest_printer_number()

        self.config_changed_signal = Signal()

    def configure_instance(self, printer: PrinterDevice, printer_number):
        """Oversees the creation of an instance configuration for
        a detected prnter device"""
        try:
            config_path = CONFIG_PATH_PATTERN.format(number=printer_number)

            # save multi_instance_config first
            # we rely on it for deleting the config stuff if anything fails
            self.multi_instance_config.add(
                printer_number=printer_number,
                serial_number=printer.serial_number,
                config_path=config_path)
            self.multi_instance_config.save()

            # Create data folder
            data_folder_name = PRINTER_FOLDER_NAME_PATTERN.format(
                number=printer_number)
            data_folder = os.path.join(
                self.user_info.pw_dir, data_folder_name)
            ensure_directory(data_folder, self.user_info.pw_name)

            # Create printer config
            self._create_printer_config(
                printer_number=printer_number,
                serial_port=printer.stable_path,
                data_folder=data_folder,
                config_path=config_path)

        except Exception:  # pylint: disable=broad-except
            log.exception("Failed adding printer number %s", printer_number)
            self.remove_printers(numbers_to_remove=[printer_number])
            try:
                self._drop_leftovers(printer_number)
            except Exception:  # pylint: disable=broad-except
                log.exception("Cleaning of printer number %s failed",
                              printer_number)
            raise

    def _drop_leftovers(self, printer_number):
        """Removes what remove_printers could not find, because the printer
        was not fully configured (its config file did not exist yet)"""
        path = CONFIG_PATH_PATTERN.format(number=printer_number)
        if os.path.exists(path):
            self.delete_file(path)

        printers = self.multi_instance_config.printers
        printers[:] = [printer for printer in printers
                       if printer.number != printer_number]
        self.multi_instance_config.save()

    def remove_all_printers(self):
        """Clears the configuration of all printers"""
        numbers_to_remove = [p.number for p in
                             self.multi_instance_config.printers]
        self.remove_printers(numbers_to_remove=numbers_to_remove)

    def is_configured(self, serial_number):
        """Checks whether a printer with the specified serial number
        is already configured or not"""
        for printer in self.multi_instance_config.printers:
            if printer.serial_number == serial_number:
                return True
        return False

    def _get_highest_printer_number(self):
        """Gets the highest printer number among configured printers"""
        highest = 0
        for printer in self.multi_instance_config.printers:
            highest = max(highest, printer.number)
        return highest

    def configure_new(self):
        """
        Configure new printers found by scanning USB devices.

        Returns:
            list: A list of serial numbers of newly configured printers.
        """
        configured = []
        printer_number = self.highest_printer_number
        for printer in get_usb_printers():
            log.debug("Found printer: %s", printer.serial_number)
            if self.is_configured(printer.serial_number):
                self._update_legacy_port(printer)
                continue
            if printer.stable_path is None:
                log.warning("Printer %s has no /dev/serial/by-id/ link, "
                            "cannot tell it apart after a reconnect",
                            printer.serial_number)
                continue

            printer_number += 1
            log.debug("Configuring: %s", printer.serial_number)
            try:
                self.configure_instance(printer, printer_number)
            except Exception:  # pylint: disable=broad-except
                printer_number -= 1
                continue
            configured.append(printer.serial_number)
        self.highest_printer_number = printer_number

        if configured:
            self.config_changed_signal.send()

        return configured

    def update_legacy_ports(self):
        """Moves the connected printers migrated from /etc/prusalink to
        their /dev/serial/by-id/ links"""
        for printer in get_usb_printers():
            if self.is_configured(printer.serial_number):
                self._update_legacy_port(printer)

    def _update_legacy_port(self, device: PrinterDevice):
        """A printer migrated from /etc/prusalink is reached by the link
        an old udev rule makes, this moves it to its /dev/serial/by-id/
        link. A running instance keeps the old port until it restarts"""
        if device.stable_path is None:
            return
        for printer in self.multi_instance_config.printers:
            if printer.serial_number != device.serial_number:
                continue
            try:
                config = ConfigParser(interpolation=None)
                config.read(printer.config_path)
                legacy_port = LEGACY_PORT_PATTERN.format(number=printer.number)
                if config.get("printer", "port", fallback=None) \
                        != legacy_port:
                    return
                log.info("Printer %s moves from %s to %s", printer.number,
                         legacy_port, device.stable_path)
                config.set("printer", "port", device.stable_path)
                with open(printer.config_path, "w", encoding="UTF-8") as file:
                    config.write(file)
            except Exception:  # pylint: disable=broad-except
                log.exception("Could not change the port of printer %s",
                              printer.number)
            return

    def remove_legacy_udev_rules(self):
        """Removes the udev rules made by the manager which ran as root,
        except for the printers still reached by the link their rule makes.
        Only root can do it, the rules do no harm otherwise"""
        if os.geteuid() != 0:
            return
        if os.path.exists(LEGACY_TRIGGER_RULE_PATH):
            self.delete_file(LEGACY_TRIGGER_RULE_PATH)
        if not os.path.isdir(LEGACY_UDEV_RULES_DIRECTORY):
            return

        used_ports = set()
        # Read again, removing printers does not update the one in memory
        for printer in MultiInstanceConfig().printers:
            config = ConfigParser(interpolation=None)
            try:
                config.read(printer.config_path)
            except Exception:  # pylint: disable=broad-except
                log.exception("Keeping the udev rules, cannot tell which "
                              "port printer %s uses", printer.number)
                return
            used_ports.add(config.get("printer", "port", fallback=None))

        for file_name in os.listdir(LEGACY_UDEV_RULES_DIRECTORY):
            match = LEGACY_PRINTER_RULE_REGEX.match(file_name)
            if match is None:
                continue
            number = int(match.group("number"))
            if LEGACY_PORT_PATTERN.format(number=number) in used_ports:
                continue
            self.delete_file(os.path.join(LEGACY_UDEV_RULES_DIRECTORY,
                                          file_name))

    def _create_printer_config(self,
                               printer_number,
                               serial_port,
                               data_folder,
                               config_path):
        """
        Create printer configuration file for the specified printer number,
        serial port, and other parameters.

        Args:
            printer_number: An integer representing the printer number.
            serial_port: A string representing the serial port for the printer.
            data_folder: A string representing the path to the
                         printer's data folder.

        Returns:
            str: The path of the created configuration file.
        """
        port = self.multi_instance_config.web.port_range_start + printer_number
        auto_detect_cameras = printer_number == 1

        config = Config(FakeArgs(path=config_path))
        config.daemon.data_dir = data_folder
        config.daemon.pid_file = Path(data_folder, "prusalink.pid")
        config.daemon.power_panic_file = Path(data_folder, "power_panic")
        config.daemon.threshold_file = Path(data_folder, "threshold.data")
        config.daemon.user = self.user_info.pw_name
        config.daemon.group = grp.getgrgid(self.user_info.pw_gid).gr_name
        config.daemon.printer_number = printer_number
        config.printer.port = serial_port
        config.printer.settings = Path(data_folder,
                                       "prusa_printer_settings.ini")
        directory = Path(data_folder, "PrusaLink gcodes").as_posix()
        config.printer.directory = directory
        config.http.port = port
        # Only the first printer gets cameras, whichever that ends up being
        config.cameras.auto_detect = auto_detect_cameras
        config.update_sections()
        with open(config_path, "w", encoding="UTF-8") as file:
            config.write(file)
        log.debug(str(config_path))

    def remove_printers(self, numbers_to_remove: List[int]):
        """Remove printer configuration files
        and printer directories according to multi_instance_config.ini

        numbers_to_remove: A list of printer numbers to remove"""

        multi_instance_config = MultiInstanceConfig()

        to_remove = []
        valid_numbers = set()

        for printer in multi_instance_config.printers:
            if printer.number in numbers_to_remove:
                to_remove.append(printer)
                valid_numbers.add(printer.number)

        # Check for non-existent printer numbers
        invalid_numbers = set(numbers_to_remove) - valid_numbers
        if invalid_numbers:
            log.warning("Invalid printer numbers: %s. Not cleaning those",
                        invalid_numbers)

        log.debug("Removing %s", list(map(lambda i: i.name, to_remove)))
        for printer in to_remove:
            log.debug("removing printer %s", printer.number)
            # Delete the printer's data folder contents
            if os.path.exists(printer.config_path):
                config = Config(FakeArgs(path=printer.config_path))

                data_dir = config.daemon.data_dir

                # Delete PrusaLink files in the data directory
                ConfigComponent.delete_file(
                    config.daemon.pid_file)
                ConfigComponent.delete_file(
                    config.daemon.power_panic_file)
                ConfigComponent.delete_file(
                    config.daemon.threshold_file)

                ConfigComponent.delete_folder(
                    config.printer.directory)
                ConfigComponent.delete_file(
                    config.printer.settings)

                # If the data directory is now empty, delete it
                if not os.listdir(data_dir):
                    log.debug("Folder %s empty, deleting it too!", data_dir)
                    os.rmdir(data_dir)

            # Delete the printer's configuration file, a migrated one can
            # still be in the legacy location
            ConfigComponent.delete_file(printer.config_path)

            # Delete the printer's multi_instance_config.ini entry
            multi_instance_config.printers.remove(printer)

        multi_instance_config.save()

        self.config_changed_signal.send()

    @staticmethod
    def delete_file(path):
        """Deletes a file, catching exceptions"""
        try:
            os.remove(path)
            log.debug("Deleted %s", path)
        except Exception:  # pylint: disable=broad-except
            log.exception("Error deleting %s", path)

    @staticmethod
    def delete_folder(path):
        """Deletes a folder, catching exceptions"""
        try:
            shutil.rmtree(path)
            log.debug("Deleted %s", path)
        except Exception:  # pylint: disable=broad-except
            log.exception("Error deleting %s", path)
