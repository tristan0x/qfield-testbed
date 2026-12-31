"""Pre-filling QField's QFieldCloud settings on an Android device through adb (as root).

QField stores its settings with QSettings (INI format on Android) under the app's private data directory,
organization ``OPENGIS.ch``, application ``QField`` (``files/settings/OPENGIS.ch/QField.conf``): ``[QFieldCloud] url=…``
is what the login screen reads.
"""

from __future__ import annotations

import logging
import time

from qfield_testbed.provision.qfield_settings import CONF_RELATIVE_PATH, manual_steps, merge_qfieldcloud_section
from qfield_testbed.runtimes.adb import Adb

log = logging.getLogger(__name__)

PACKAGE = "ch.opengis.qfield"
"""The releases of QField; its CI builds have another application id, such as ``ch.opengis.qfield_dev``."""


def default_conf(package: str) -> str:
    """Where QField 4.x keeps QSettings on Android (observed on a release APK); a `find` confirms it at run time."""
    return f"/data/data/{package}/files/settings/{CONF_RELATIVE_PATH}"


def seed_qfield_settings(adb: Adb, url: str, username: str, package: str = PACKAGE) -> str | None:
    """Write the QFieldCloud URL and username into QField's settings; returns the file path or None."""
    if not adb.root() and "root" not in adb.su("id").stdout:
        log.warning("no root access on the emulator; QField settings cannot be pre-filled")
        return None
    # a first launch creates the app's data directories (and possibly a settings file)
    adb.launch(package)
    time.sleep(6)
    adb.force_stop(package)
    # the file is named after the application: `QField.conf` for a release, `QField Dev.conf` for a CI build
    found = adb.find_files(f"/data/data/{package}", "QField*.conf")
    if not found and package != PACKAGE:  # another name than `QField.conf`, which only the app knows
        log.warning("%s has made no settings file yet; QField settings cannot be pre-filled", package)
        return None
    conf = found[0] if found else default_conf(package)
    existing = adb.read_file(conf) if found else ""
    content = merge_qfieldcloud_section(existing, url, username)
    adb.write_file(conf, content, owner=adb.package_user(package))
    log.info("QField settings seeded in %s", conf)
    return conf


__all__ = ["PACKAGE", "default_conf", "manual_steps", "merge_qfieldcloud_section", "seed_qfield_settings"]
