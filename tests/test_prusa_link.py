"""Tests of the SD card and the MMU handling of the PrusaLink class"""
from unittest.mock import MagicMock, patch

import pytest
from prusa.connect.printer.conditions import CondState
from prusa.connect.printer.const import (
    MMU_SLOT_COUNTS,
    Event,
    MMUType,
    Source,
    StorageType,
)

from prusa.link.const import SD_STORAGE_NAME  # type:ignore
from prusa.link.printer_adapter import prusa_link as module  # type:ignore
from prusa.link.printer_adapter.prusa_link import PrusaLink  # type:ignore


def test_sd_attach():
    """The SD card is attached as a storage without the path on the disk"""
    prusa_link = MagicMock()
    files = MagicMock()
    PrusaLink.sd_attach(prusa_link, None, files)
    prusa_link.printer.fs.attach.assert_called_once_with(
        SD_STORAGE_NAME, files, "", use_inotify=False,
        storage_type=StorageType.SD_CARD)


def test_sd_tree_updated():
    """The new listing of the SD card is given to the SDK"""
    prusa_link = MagicMock()
    tree = MagicMock()
    PrusaLink.sd_tree_updated(prusa_link, None, tree)
    prusa_link.printer.replace_sd_tree.assert_called_once_with(
        SD_STORAGE_NAME, tree)


def mmu_prusa_link(connected):
    """A PrusaLink with the MMU connected or not, its version known"""
    prusa_link = MagicMock()
    prusa_link.printer_polling.mmu_connected.value = connected
    prusa_link.printer_polling.mmu_version.value = "3.0.3+896"
    prusa_link.printer_polling.mmu_version.valid = True
    prusa_link.printer.is_initialised.return_value = True
    return prusa_link


def test_mmu_info_changed():
    """A connected MMU is sent to Connect with its version and slots"""
    prusa_link = mmu_prusa_link(True)
    PrusaLink.mmu_info_changed(prusa_link, None)
    assert prusa_link.printer.mmu_enabled is True
    assert prusa_link.printer.mmu_type == MMUType.MMU3
    assert prusa_link.printer.mmu_fw == "3.0.3+896"
    prusa_link.printer.event_cb.assert_called_once_with(
        event=Event.INFO, source=Source.FIRMWARE,
        mmu={"enabled": True, "version": "3.0.3+896"},
        slots=MMU_SLOT_COUNTS[MMUType.MMU3])


def test_mmu_info_changed_without_the_version():
    """A connected MMU is sent without the version when it is not known,
    the version follows when it gets read"""
    prusa_link = mmu_prusa_link(True)
    prusa_link.printer_polling.mmu_version.valid = False
    prusa_link.printer_polling.mmu_version.value = None
    PrusaLink.mmu_info_changed(prusa_link, None)
    assert prusa_link.printer.mmu_enabled is True
    assert prusa_link.printer.mmu_fw is None
    prusa_link.printer.event_cb.assert_called_once_with(
        event=Event.INFO, source=Source.FIRMWARE,
        mmu={"enabled": True},
        slots=MMU_SLOT_COUNTS[MMUType.MMU3])


def test_mmu_info_changed_disconnected():
    """A disconnected MMU is sent without the version and slots"""
    prusa_link = mmu_prusa_link(False)
    PrusaLink.mmu_info_changed(prusa_link, None)
    assert prusa_link.printer.mmu_enabled is False
    assert prusa_link.printer.mmu_type is None
    assert prusa_link.printer.mmu_fw is None
    prusa_link.printer.event_cb.assert_called_once_with(
        event=Event.INFO, source=Source.FIRMWARE,
        mmu={"enabled": False})


@pytest.mark.parametrize(("configured", "code"), [
    ("MK2.5", 20250),
    ("MK2.5S", 20252),
    ("MK3", 30300),
    ("MK3S", 30302),
])
def test_printer_type_matches_with_mmu(configured, code):
    """The printer with the MMU enabled matches the configured type"""
    prusa_link = MagicMock()
    prusa_link.settings.printer.type = configured
    item = MagicMock(value=code)
    with patch.object(module, "UPGRADED") as upgraded:
        PrusaLink.printer_type_changed(prusa_link, item)
    assert upgraded.state == CondState.OK
    prusa_link.printer_polling.schedule_printer_type_invalidation\
        .assert_not_called()
