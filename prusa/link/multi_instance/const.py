"""Contains constants used by the multi instance manager"""
import os
import re

DEFAULT_UID = 1000  # Default user UID

# Root creates it for the user at boot, /run is not writable for others
RUN_DIRECTORY = "/run/prusalink"

MANAGER_PID_PATH = os.path.join(RUN_DIRECTORY, "manager.pid")
SERVER_PID_PATH = os.path.join(RUN_DIRECTORY, "server.pid")
# Message queue to tell the manager to look for newly connected printers
UDEV_REFRESH_QUEUE_NAME = "/prusalink_mi_udev_refresh"
WEB_REFRESH_QUEUE_NAME = "/prusalink_mi_web_refresh"
WEB_COMMAND_QUEUE_NAME = "/prusalink_mi_web_cmd"

VALID_SN_REGEX = re.compile(r"^(?P<sn>^CZPX\d{4}X\d{3}X.\d{5})$")

# The manager runs as the user, so its configuration belongs to the user
MULTI_INSTANCE_DIRECTORY = "/var/lib/prusalink"
MULTI_INSTANCE_CONFIG_PATH = os.path.join(MULTI_INSTANCE_DIRECTORY,
                                          "multi_instance.ini")
CONFIG_PATH_PATTERN = os.path.join(MULTI_INSTANCE_DIRECTORY,
                                   "prusalink{number}.ini")

# Where the manager running as root kept its configuration
LEGACY_MULTI_INSTANCE_CONFIG_PATH = "/etc/prusalink/multi_instance.ini"
# The manager running as root made a udev rule for each printer, which
# made this link to it, and a rule to tell it about connected printers
LEGACY_PORT_PATTERN = "/dev/ttyPRINTER{number}"
LEGACY_UDEV_RULES_DIRECTORY = "/etc/udev/rules.d"
LEGACY_PRINTER_RULE_REGEX = re.compile(r"^99-printer(?P<number>\d+)\.rules$")
LEGACY_TRIGGER_RULE_PATH = os.path.join(LEGACY_UDEV_RULES_DIRECTORY,
                                        "99-prusalink-manager-trigger.rules")

PRINTER_NAME_PATTERN = "printer{printer_number}"
PRINTER_FOLDER_NAME_PATTERN = "PrusaLink{number}"

PRUSALINK_START_PATTERN = "{prepend}prusalink -i -c {config_path} start"

# The port of the main site
# This plus one, so 8081 will be the port of the first PrusaLink instance
PORT_RANGE_START = 8080
