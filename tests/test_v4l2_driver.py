"""Tests of the V4L2 USB camera driver"""
import errno
import logging
from types import SimpleNamespace
from unittest.mock import mock_open, patch

import pytest

from prusa.link.cameras import v4l2, v4l2_driver
from prusa.link.cameras.v4l2_driver import V4L2Driver

BROKEN = "/dev/video0"
WORKING = "/dev/video1"
BROKEN_MEDIA = "/dev/media0"
WORKING_MEDIA = "/dev/media1"


def fake_camera(path):
    """A capture device which can be described"""
    return SimpleNamespace(
        path=path,
        info=SimpleNamespace(bus_info="usb-1", card=f"Webcam {path}",
                             formats=["MJPEG"]))


def fake_media_info(path):
    """The media device of the working camera, the other one is broken"""
    if path == BROKEN_MEDIA:
        raise OSError(errno.ENODEV, "No such device")
    return SimpleNamespace(bus_info=b"usb-1", serial=b"123")


def scan(broken_call, error):
    """Scans two video devices, `broken_call` fails for the first one"""
    opened = []

    def fake_open(path, write=False):
        assert not write
        opened.append(path)
        handle = mock_open()()
        handle.fileno.return_value = path
        return handle

    def fake_capabilities(file_descriptor):
        if broken_call == "capabilities" and file_descriptor == BROKEN:
            raise error
        return SimpleNamespace(capabilities=v4l2.V4L2_CAP_VIDEO_CAPTURE)

    def fake_constructor(path):
        if broken_call == "info" and path == BROKEN:
            raise error
        return fake_camera(path)

    with patch.object(v4l2_driver, "iter_video_files",
                      lambda path="/dev": [BROKEN, WORKING]), \
            patch.object(v4l2_driver, "fopen", fake_open), \
            patch.object(v4l2_driver, "read_capabilities",
                         fake_capabilities), \
            patch.object(v4l2_driver, "V4L2Camera", fake_constructor), \
            patch.object(v4l2_driver, "glob",
                         return_value=[BROKEN_MEDIA, WORKING_MEDIA]), \
            patch.object(v4l2_driver, "read_media_device_info",
                         fake_media_info):
        return V4L2Driver.scan()


@pytest.mark.parametrize(("broken_call", "error"), [
    ("capabilities", OSError(errno.ENODEV, "No such device")),
    ("capabilities", PermissionError(errno.EACCES, "Permission denied")),
    ("info", OSError(errno.EIO, "Input/output error")),
    ("info", RuntimeError("This device cannot capture video")),
])
def test_scan_skips_broken_video_device(broken_call, error, caplog):
    """One broken video device does not hide the working cameras"""
    with caplog.at_level(logging.WARNING):
        found = scan(broken_call, error)

    assert [config["path"] for config in found.values()] == [WORKING]
    assert BROKEN in caplog.text


def test_scan_skips_broken_media_device(caplog):
    """A broken media device does not stop the search for the right one"""
    with caplog.at_level(logging.WARNING):
        found = scan(None, None)

    assert [config["path"] for config in found.values()] == [BROKEN, WORKING]
    assert BROKEN_MEDIA in caplog.text
