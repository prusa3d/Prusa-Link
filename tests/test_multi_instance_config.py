"""Tests of the multi instance configuration, over a temporary directory"""
import os
from configparser import ConfigParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from prusa.link.multi_instance import (
    config_component as module,  # type:ignore  # noqa: E501
)
from prusa.link.multi_instance.config_component import (  # type:ignore
    ConfigComponent,
    MultiInstanceConfig,
)
from prusa.link.util import PrinterDevice  # type:ignore

# pylint: disable=redefined-outer-name,protected-access,unused-argument

# The user the migrated files belong to
USER = SimpleNamespace(pw_uid=1000, pw_gid=1000)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """All the system paths are moved to the temporary directory"""
    etc = tmp_path / "var_lib"
    legacy = tmp_path / "etc"
    home = tmp_path / "home"
    rules = tmp_path / "rules.d"
    for directory in (etc, legacy, home, rules):
        directory.mkdir()
    monkeypatch.setattr(module, "LEGACY_UDEV_RULES_DIRECTORY", str(rules))
    monkeypatch.setattr(module, "LEGACY_TRIGGER_RULE_PATH",
                        str(rules / "99-prusalink-manager-trigger.rules"))
    monkeypatch.setattr(module, "MULTI_INSTANCE_CONFIG_PATH",
                        str(etc / "multi_instance.ini"))
    monkeypatch.setattr(module, "CONFIG_PATH_PATTERN",
                        str(etc / "prusalink{number}.ini"))
    monkeypatch.setattr(module, "LEGACY_MULTI_INSTANCE_CONFIG_PATH",
                        str(legacy / "multi_instance.ini"))
    monkeypatch.setattr(module, "ensure_directory",
                        lambda directory, _user=None: os.makedirs(
                            directory, exist_ok=True))
    return SimpleNamespace(etc=etc, legacy=legacy, home=home, rules=rules,
                           tmp=tmp_path)


@pytest.fixture
def user(env):
    """The user the instances run as"""
    return SimpleNamespace(pw_name="pi", pw_dir=str(env.home),
                           pw_gid=os.getgid())


@pytest.fixture
def component(env, user):
    """The component over an empty configuration"""
    return ConfigComponent(MultiInstanceConfig(), user)


def printer(serial="CZPX1234X567XK89012",
            stable_path="/dev/serial/by-id/usb-Prusa-{serial}-if00"):
    """Detected USB printer"""
    if stable_path is not None:
        stable_path = stable_path.format(serial=serial)
    return PrinterDevice("2c99", "0002", serial, "/dev/ttyACM0", stable_path)


# --- MultiInstanceConfig ---

def test_empty_config(env):
    """Without the file there are no printers"""
    config = MultiInstanceConfig()
    assert not config.printers
    assert config.web.port_range_start == 8080


def test_config_roundtrip(env):
    """Saved printers are loaded again"""
    config_file = env.etc / "prusalink1.ini"
    config_file.write_text("")
    config = MultiInstanceConfig()
    config.add(1, "SN1", str(config_file))
    config.save()
    loaded = MultiInstanceConfig()
    assert [(p.number, p.serial_number, p.name) for p in loaded.printers] \
        == [(1, "SN1", "printer1")]


def test_config_skips_missing_config_file(env):
    """A printer whose config file is gone is ignored"""
    (env.etc / "multi_instance.ini").write_text(
        "[printer1]\nnumber = 1\nserial_number = A\n"
        f"config_path = {env.etc}/missing.ini\n"
        "[web]\nport_range_start = 9000\n")
    config = MultiInstanceConfig()
    assert not config.printers
    assert config.web.port_range_start == 9000


def test_config_skips_incomplete_section(env):
    """An incomplete section is ignored like the missing config file"""
    (env.etc / "multi_instance.ini").write_text("[printer2]\nnumber = 2\n")
    assert not MultiInstanceConfig().printers


def test_config_loads_valid_after_incomplete_section(env):
    """An incomplete section does not stop loading of the following ones"""
    config_file = env.etc / "prusalink1.ini"
    config_file.write_text("")
    (env.etc / "multi_instance.ini").write_text(
        "[printer2]\nnumber = 2\n"
        "[printer1]\nnumber = 1\nserial_number = SN1\n"
        f"config_path = {config_file}\n")
    assert [p.number for p in MultiInstanceConfig().printers] == [1]


def test_config_logs_skipped_section(env, caplog):
    """The skipped section is mentioned in the log"""
    (env.etc / "multi_instance.ini").write_text("[printer2]\nnumber = 2\n")
    MultiInstanceConfig()
    assert "printer2" in caplog.text


def test_save_drops_removed_printers(env):
    """Sections of removed printers disappear from the file"""
    config_file = env.etc / "p.ini"
    config_file.write_text("")
    config = MultiInstanceConfig()
    config.add(1, "SN1", str(config_file))
    config.add(2, "SN2", str(config_file))
    config.save()
    config.printers.pop()
    config.save()
    assert "printer2" not in (env.etc / "multi_instance.ini").read_text()


# --- ConfigComponent ---

def test_highest_printer_number(env, user):
    """New printers continue the numbering"""
    config = MagicMock()
    config.printers = [SimpleNamespace(number=2), SimpleNamespace(number=5)]
    assert ConfigComponent(config, user).highest_printer_number == 5
    assert ConfigComponent(MultiInstanceConfig(), user) \
        .highest_printer_number == 0


def test_is_configured(component):
    """Printers are recognized by the serial number"""
    component.multi_instance_config.printers.append(
        SimpleNamespace(serial_number="A"))
    assert component.is_configured("A")
    assert not component.is_configured("B")


def test_configure_instance(component, env):
    """The config and the data folder are created, the printer is reached
    by its stable udev link"""
    component.configure_instance(printer(), 1)
    assert (env.home / "PrusaLink1").is_dir()
    config = (env.etc / "prusalink1.ini").read_text()
    assert "port = 8081" in config
    assert ("port = /dev/serial/by-id/usb-Prusa-CZPX1234X567XK89012-if00"
            in config)
    assert "auto_detect = True" in config
    assert "printer_number = 1" in config
    assert component.is_configured("CZPX1234X567XK89012")


def test_second_printer_has_no_cameras(component, env):
    """Only the first printer gets cameras"""
    component.configure_instance(printer(), 2)
    assert "auto_detect = False" in (env.etc / "prusalink2.ini").read_text()


def test_configure_instance_cleans_after_failure(component, env):
    """The half done configuration is removed"""
    with patch.object(component, "_create_printer_config",
                      side_effect=OSError), \
            pytest.raises(OSError):
        component.configure_instance(printer(), 1)
    assert not (env.etc / "prusalink1.ini").exists()
    assert not component.multi_instance_config.printers


def test_configure_instance_drops_leftover_config(component, env):
    """The config file written before the failure is removed, even when
    remove_printers does not know about it"""
    def write_and_fail(config_path, **_):
        Path(config_path).write_text("", encoding="utf-8")
        raise OSError

    with patch.object(component, "_create_printer_config",
                      side_effect=write_and_fail), \
            patch.object(component, "remove_printers"), \
            pytest.raises(OSError):
        component.configure_instance(printer(), 1)
    assert not (env.etc / "prusalink1.ini").exists()
    assert not component.multi_instance_config.printers


def test_configure_new(component, env):
    """Unknown printers are configured, known ones skipped"""
    component.multi_instance_config.add(1, "KNOWN", str(env.etc / "p1.ini"))
    component.highest_printer_number = 1
    changed = MagicMock()
    component.config_changed_signal.connect(changed, weak=False)
    with patch.object(module, "get_usb_printers",
                      return_value=[printer("KNOWN"), printer("NEW")]):
        assert component.configure_new() == ["NEW"]
    assert component.highest_printer_number == 2
    changed.assert_called_once()


def test_configure_new_failure_keeps_numbering(component):
    """The failed printer does not use up a number"""
    with patch.object(module, "get_usb_printers",
                      return_value=[printer("NEW")]), \
            patch.object(component, "configure_instance",
                         side_effect=OSError):
        assert component.configure_new() == []
    assert component.highest_printer_number == 0


def test_configure_new_skips_printer_without_stable_path(component, caplog):
    """A printer without the by-id link could get another printer's
    configuration after a reconnect, it is not configured"""
    with patch.object(module, "get_usb_printers",
                      return_value=[printer("NEW", stable_path=None)]):
        assert component.configure_new() == []
    assert component.highest_printer_number == 0
    assert not component.multi_instance_config.printers
    assert "NEW" in caplog.text


def test_remove_printers(component, env):
    """Everything which belongs to the printer is deleted"""
    component.configure_instance(printer(), 1)
    (env.home / "PrusaLink1" / "prusalink.pid").write_text("1")
    changed = MagicMock()
    component.config_changed_signal.connect(changed, weak=False)
    component.remove_printers([1, 42])
    assert not (env.etc / "prusalink1.ini").exists()
    assert not (env.home / "PrusaLink1").exists()
    assert "printer1" not in (env.etc / "multi_instance.ini").read_text()
    changed.assert_called_once()


def test_remove_all_printers(component, env):
    """All the configured printers are removed"""
    component.configure_instance(printer(), 1)
    component.remove_all_printers()
    assert not (env.etc / "prusalink1.ini").exists()


def test_remove_printer_with_legacy_config(component, env):
    """A printer whose config was not migrated keeps it in the legacy
    location, it is deleted from there"""
    legacy_config = env.legacy / "prusalink1.ini"
    legacy_config.write_text("[printer]\n")
    component.multi_instance_config.add(
        printer_number=1, serial_number="SN1",
        config_path=str(legacy_config))
    component.multi_instance_config.save()
    component.remove_printers([1])
    assert not legacy_config.exists()
    assert not MultiInstanceConfig().printers


def test_delete_helpers_survive_errors(tmp_path):
    """Deleting what is not there is only logged"""
    ConfigComponent.delete_file(str(tmp_path / "nothing"))
    ConfigComponent.delete_folder(str(tmp_path / "nothing"))
    victim = tmp_path / "folder"
    victim.mkdir()
    (victim / "file").write_text("x")
    ConfigComponent.delete_folder(str(victim))
    assert not victim.exists()
    file = tmp_path / "file"
    file.write_text("x")
    ConfigComponent.delete_file(str(file))
    assert not Path(file).exists()


# --- migration from /etc/prusalink ---

def write_legacy(env, numbers=(1, 2)):
    """The configuration of the manager which ran as root"""
    sections = []
    for number in numbers:
        legacy_config = env.legacy / f"prusalink{number}.ini"
        legacy_config.write_text(
            f"[printer]\nport = /dev/ttyPRINTER{number}\n")
        sections.append(f"[printer{number}]\nnumber = {number}\n"
                        f"serial_number = SN{number}\n"
                        f"config_path = {legacy_config}\n")
    sections.append("[web]\nport_range_start = 9000\n")
    (env.legacy / "multi_instance.ini").write_text("".join(sections))


def test_migrate_legacy_config(env):
    """The printers keep their numbers, serial numbers and configuration,
    the old files stay"""
    write_legacy(env)
    module.migrate_legacy_config(USER)
    config = MultiInstanceConfig()
    assert [(p.number, p.serial_number, p.config_path)
            for p in config.printers] == [
        (1, "SN1", str(env.etc / "prusalink1.ini")),
        (2, "SN2", str(env.etc / "prusalink2.ini")),
    ]
    assert config.web.port_range_start == 9000
    assert "/dev/ttyPRINTER2" in (env.etc / "prusalink2.ini").read_text()
    assert (env.legacy / "prusalink1.ini").exists()
    assert (env.legacy / "multi_instance.ini").exists()


def test_migrate_legacy_config_only_once(env):
    """The existing configuration is never overwritten"""
    write_legacy(env)
    (env.etc / "multi_instance.ini").write_text("[web]\n")
    module.migrate_legacy_config(USER)
    assert (env.etc / "multi_instance.ini").read_text() == "[web]\n"
    assert not (env.etc / "prusalink1.ini").exists()


def test_migrate_without_legacy_config(env):
    """Nothing to migrate on a new installation"""
    module.migrate_legacy_config(USER)
    assert not (env.etc / "multi_instance.ini").exists()


def test_migrate_skips_broken_printer(env, caplog):
    """A printer whose config cannot be copied does not stop the others"""
    write_legacy(env)
    (env.legacy / "prusalink1.ini").unlink()
    module.migrate_legacy_config(USER)
    assert [p.number for p in MultiInstanceConfig().printers] == [2]
    assert "printer1" in caplog.text


@pytest.mark.parametrize(("euid", "chowned"), [(0, True), (1000, False)])
def test_migrated_files_belong_to_the_user(env, euid, chowned):
    """Root migrating on an old image gives the files to the user, so the
    manager running as the user can change them later"""
    write_legacy(env)
    with patch.object(module.os, "geteuid", return_value=euid), \
            patch.object(module.os, "chown") as chown:
        module.migrate_legacy_config(USER)
    expected = [((str(env.etc / f"prusalink{number}.ini"), 1000, 1000),)
                for number in (1, 2)]
    expected.append(((str(env.etc / "multi_instance.ini"), 1000, 1000),))
    if chowned:
        assert [call.args for call in chown.call_args_list] \
            == [args for (args,) in expected]
    else:
        chown.assert_not_called()


# --- moving away from the udev rules of the manager which ran as root ---

def migrated(env, component, number=1, port=None):
    """A printer migrated from /etc/prusalink, reached by its old link"""
    if port is None:
        port = f"/dev/ttyPRINTER{number}"
    config_path = env.etc / f"prusalink{number}.ini"
    config_path.write_text(f"[printer]\nport = {port}\nmodel = MK3S\n"
                           "[http]\nport = 8081\n")
    component.multi_instance_config.add(
        printer_number=number, serial_number=f"SN{number}",
        config_path=str(config_path))
    component.multi_instance_config.save()
    return config_path


def read_port(config_path):
    """The serial port of the printer config"""
    config = ConfigParser(interpolation=None)
    config.read(config_path)
    return config.get("printer", "port")


def test_update_legacy_ports(component, env):
    """A connected migrated printer is moved to its by-id link, the rest
    of its config stays"""
    config_path = migrated(env, component)
    other_path = migrated(env, component, number=2)
    with patch.object(module, "get_usb_printers",
                      return_value=[printer("SN1"), printer("UNKNOWN")]):
        component.update_legacy_ports()
    assert read_port(config_path) == "/dev/serial/by-id/usb-Prusa-SN1-if00"
    assert "model = MK3S" in config_path.read_text()
    assert "port = 8081" in config_path.read_text()
    # Not connected, its by-id link is not known
    assert read_port(other_path) == "/dev/ttyPRINTER2"


@pytest.mark.parametrize("port", ["/dev/ttyACM0", "/dev/ttyPRINTER2"])
def test_update_legacy_ports_keeps_other_ports(component, env, port):
    """Only the link of the old rule for this printer is replaced"""
    config_path = migrated(env, component, port=port)
    with patch.object(module, "get_usb_printers",
                      return_value=[printer("SN1")]):
        component.update_legacy_ports()
    assert read_port(config_path) == port


def test_update_legacy_ports_without_stable_path(component, env):
    """Without the by-id link the old one stays"""
    config_path = migrated(env, component)
    with patch.object(module, "get_usb_printers",
                      return_value=[printer("SN1", stable_path=None)]):
        component.update_legacy_ports()
    assert read_port(config_path) == "/dev/ttyPRINTER1"


def test_update_legacy_port_failure_is_logged(component, env, caplog):
    """A config which cannot be written does not stop the manager"""
    migrated(env, component)
    with patch.object(module, "get_usb_printers",
                      return_value=[printer("SN1")]), \
            patch.object(module.ConfigParser, "write",
                         side_effect=OSError("read only")):
        component.update_legacy_ports()
    assert "Could not change the port of printer 1" in caplog.text


def test_configure_new_updates_legacy_port(component, env):
    """A migrated printer connected later is moved too, not configured
    again"""
    config_path = migrated(env, component)
    component.highest_printer_number = 1
    with patch.object(module, "get_usb_printers",
                      return_value=[printer("SN1")]):
        assert component.configure_new() == []
    assert read_port(config_path) == "/dev/serial/by-id/usb-Prusa-SN1-if00"


def write_rules(env, numbers=(1, 2, 3)):
    """The rules the manager made when it ran as root"""
    (env.rules / "99-prusalink-manager-trigger.rules").write_text("x")
    (env.rules / "99-other.rules").write_text("x")
    for number in numbers:
        (env.rules / f"99-printer{number}.rules").write_text("x")


def test_remove_legacy_udev_rules(component, env):
    """The trigger rule goes, the printer rules go unless a printer still
    uses the link they make, other rules stay"""
    migrated(env, component, number=1, port="/dev/serial/by-id/usb-SN1")
    migrated(env, component, number=2)
    write_rules(env)
    with patch.object(module.os, "geteuid", return_value=0):
        component.remove_legacy_udev_rules()
    assert sorted(os.listdir(env.rules)) == [
        "99-other.rules", "99-printer2.rules"]


def test_remove_legacy_udev_rules_after_clean(component, env):
    """With all the printers removed all their rules go"""
    migrated(env, component, number=1)
    write_rules(env, numbers=(1,))
    component.remove_all_printers()
    with patch.object(module.os, "geteuid", return_value=0):
        component.remove_legacy_udev_rules()
    assert os.listdir(env.rules) == ["99-other.rules"]


def test_remove_legacy_udev_rules_needs_root(component, env):
    """The user cannot remove them, the rules are left alone"""
    write_rules(env)
    with patch.object(module.os, "geteuid", return_value=1000):
        component.remove_legacy_udev_rules()
    assert len(os.listdir(env.rules)) == 5


def test_remove_legacy_udev_rules_without_directory(component, env):
    """A system without udev rules is fine"""
    env.rules.rmdir()
    with patch.object(module.os, "geteuid", return_value=0):
        component.remove_legacy_udev_rules()


def test_remove_legacy_udev_rules_unreadable_config(component, env, caplog):
    """When the port of a printer is not known, its rule could be needed,
    the printer rules stay"""
    migrated(env, component).write_text("no section header\n")
    write_rules(env, numbers=(1,))
    with patch.object(module.os, "geteuid", return_value=0):
        component.remove_legacy_udev_rules()
    assert sorted(os.listdir(env.rules)) == [
        "99-other.rules", "99-printer1.rules"]
    assert "Keeping the udev rules" in caplog.text
