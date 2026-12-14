"""Tests for the boot script handling of the Raspberry Pi image builder"""

import os
import stat
from os.path import join
from unittest.mock import patch

import pytest

from image_builder import image_builder  # type:ignore
from prusa.link.multi_instance.const import (  # type:ignore
    MULTI_INSTANCE_DIRECTORY,
    RUN_DIRECTORY,
)

START_SCRIPTS = ("prusalink-start-script.sh", "manager-start-script.sh")


def read_data_file(name):
    """Returns the content of a file the image builder puts into the image"""
    with open(join(image_builder.BUILDER_DATA_PATH, name),
              encoding="utf-8") as file:
        return file.read()


def test_install_boot_script(tmp_path):
    """The boot script is copied into the image, executable and owned by
    root"""
    with patch("image_builder.image_builder.os.chown") as chown:
        image_builder.install_boot_script(str(tmp_path))

    path = tmp_path / image_builder.BOOT_SCRIPT_PATH
    assert path.read_text(encoding="utf-8") == read_data_file(
        "prusalink-boot")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o755
    chown.assert_called_once_with(str(path), 0, 0)


@pytest.mark.parametrize("script", START_SCRIPTS)
def test_start_script_runs_root_owned_boot_script(script):
    """rc.local runs the boot script installed into the image, not the one
    in the user's home, which the user can change"""
    content = read_data_file(script)
    assert f"\n/{image_builder.BOOT_SCRIPT_PATH}\n" in content
    assert ".local/bin/prusalink-boot" not in content


def test_require_sudo_password(tmp_path):
    """The rule letting the user run sudo without a password is replaced by
    a comment, the file stays for the user renaming tools"""
    sudoers = tmp_path / image_builder.SUDOERS_NOPASSWD_PATH
    sudoers.parent.mkdir(parents=True)
    sudoers.write_text("jo ALL=(ALL) NOPASSWD: ALL\n", encoding="utf-8")
    with patch("image_builder.image_builder.os.chown") as chown:
        image_builder.require_sudo_password(str(tmp_path))

    content = sudoers.read_text(encoding="utf-8")
    assert all(line.startswith("# ") for line in content.splitlines())
    assert "NOPASSWD" not in content
    # sudo ignores the files others can write to
    assert stat.S_IMODE(os.stat(sudoers).st_mode) == 0o440
    chown.assert_called_once_with(str(sudoers), 0, 0)


def test_manager_runs_as_the_user():
    """Root only prepares the directories, the manager from the user's home
    runs as the user"""
    content = read_data_file("manager-start-script.sh")
    assert ('install -d -o "$username" -g "$group" -m 755 '
            f"{RUN_DIRECTORY} {MULTI_INSTANCE_DIRECTORY}") in content
    assert "PYTHONPATH" not in content
    start_lines = [line for line in content.splitlines()
                   if "prusalink-manager" in line]
    assert len(start_lines) == 1
    assert start_lines[0].startswith("su $username -c ")
