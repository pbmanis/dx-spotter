"""System sleep / wake notifications for DX Spotter.

:class:`PowerEventMonitor` turns the operating system's sleep and wake
notifications into two Qt signals, so the controller can close its network
connections cleanly before the computer sleeps and reopen them after it
wakes.  Each platform has its own source; all of them deliver on the main
(Qt) thread, so the signals' slots run synchronously before the system
sleeps:

* **macOS** — the ``NSWorkspace`` will-sleep / did-wake notifications,
  through PyObjC (``pyobjc-framework-Cocoa``).  The system waits up to about
  30 seconds for the handlers.
* **Windows** — the ``WM_POWERBROADCAST`` window message
  (``PBT_APMSUSPEND`` / ``PBT_APMRESUMEAUTOMATIC``), read with a Qt native
  event filter and ``ctypes``; no extra package.  The system waits about
  2 seconds for the handlers.
* **Linux** — the systemd-logind ``PrepareForSleep`` D-Bus signal, through
  ``PyQt6.QtDBus``.  A logind "delay" inhibitor lock is held while awake so
  the system waits (up to logind's ``InhibitDelayMaxSec``, 5 s by default)
  until the handlers have run.

Where the source is not available (PyObjC or QtDBus missing, no logind,
another platform) the monitor is inert: :meth:`PowerEventMonitor.start`
returns ``False`` and no signal is emitted.

Example usage::

    monitor = PowerEventMonitor()
    monitor.will_sleep.connect(close_connections)
    monitor.did_wake.connect(reopen_connections)
    monitor.start()
"""

from __future__ import annotations

import os
import sys

from PyQt6.QtCore import (
    QAbstractNativeEventFilter,
    QCoreApplication,
    QObject,
    pyqtSignal,
    pyqtSlot,
)

NSObject = None
if sys.platform == "darwin":
    try:
        import objc
        from AppKit import (
            NSWorkspace,
            NSWorkspaceDidWakeNotification,
            NSWorkspaceWillSleepNotification,
        )
        from Foundation import NSObject
    except ImportError:  # PyObjC not installed
        NSObject = None

if sys.platform == "win32":
    from ctypes import wintypes

QDBusConnection = None
if sys.platform.startswith("linux"):
    try:
        from PyQt6.QtDBus import (
            QDBusConnection,
            QDBusInterface,
            QDBusMessage,
            QDBusUnixFileDescriptor,
        )
    except ImportError:  # PyQt6 built without QtDBus
        QDBusConnection = None

# Windows power-management message and the two events used from it
_WM_POWERBROADCAST: int = 0x0218
_PBT_APMSUSPEND: int = 0x0004
_PBT_APMRESUMEAUTOMATIC: int = 0x0012  # sent on every resume, with or without a user

# systemd-logind D-Bus names
_LOGIND_SERVICE: str = "org.freedesktop.login1"
_LOGIND_PATH: str = "/org/freedesktop/login1"
_LOGIND_MANAGER: str = "org.freedesktop.login1.Manager"

if NSObject is not None:

    class _SleepObserver(NSObject):
        # Objective-C observer object; NSNotificationCenter can only call
        # selectors on an NSObject, so this forwards to the monitor.

        def initWithMonitor_(self, monitor: PowerEventMonitor) -> _SleepObserver:
            # Reassigning self is the PyObjC init idiom
            self = objc.super(_SleepObserver, self).init()  # noqa: PLW0642
            if self is None:
                return None
            self._monitor = monitor
            return self

        def willSleep_(self, _notification) -> None:
            self._monitor._emit_will_sleep()

        def didWake_(self, _notification) -> None:
            self._monitor._emit_did_wake()


class _WindowsPowerFilter(QAbstractNativeEventFilter):
    # Qt native event filter that watches the window messages for
    # WM_POWERBROADCAST.  Windows sends it to every top-level window, so the
    # monitor ignores the repeats.

    def __init__(self, monitor: PowerEventMonitor) -> None:
        super().__init__()
        self._monitor = monitor

    def nativeEventFilter(self, event_type, message) -> tuple[bool, int]:
        if bytes(event_type) == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == _WM_POWERBROADCAST:
                if msg.wParam == _PBT_APMSUSPEND:
                    self._monitor._emit_will_sleep()
                elif msg.wParam == _PBT_APMRESUMEAUTOMATIC:
                    self._monitor._emit_did_wake()
        return False, 0  # never consume the message


class PowerEventMonitor(QObject):
    """Emit Qt signals when the computer is about to sleep and after it wakes.

    Each signal is emitted once per sleep / wake cycle, even when the system
    reports the event more than once.

    Signals
    -------
    will_sleep : pyqtSignal()
        Emitted on the main thread just before system sleep (lid closed, a
        Sleep command, or idle sleep).  Not emitted when only the display
        sleeps.
    did_wake : pyqtSignal()
        Emitted on the main thread after the system wakes.  The network may
        not be available yet; callers should wait a few seconds before
        reconnecting.

    Parameters
    ----------
    parent : QObject or None, optional
        Qt parent object.
    """

    will_sleep = pyqtSignal()
    did_wake = pyqtSignal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._started: bool = False
        self._asleep: bool = False
        self._mac_observer = None  # _SleepObserver while registered (macOS)
        self._win_filter: _WindowsPowerFilter | None = None  # Windows
        self._inhibit_fd: int = -1  # logind delay-lock file descriptor (Linux)

    def start(self) -> bool:
        """Register for this platform's sleep and wake notifications.

        Returns
        -------
        bool
            ``True`` if registered, ``False`` if this platform's source is
            not available (the monitor is then inert).
        """
        if self._started:
            return True
        if sys.platform == "darwin":
            self._started = self._start_macos()
        elif sys.platform == "win32":
            self._started = self._start_windows()
        elif sys.platform.startswith("linux"):
            self._started = self._start_linux()
        return self._started

    def stop(self) -> None:
        """Unregister from the notifications; safe to call more than once."""
        if self._mac_observer is not None:
            NSWorkspace.sharedWorkspace().notificationCenter().removeObserver_(
                self._mac_observer
            )
            self._mac_observer = None
        if self._win_filter is not None:
            app = QCoreApplication.instance()
            if app is not None:
                app.removeNativeEventFilter(self._win_filter)
            self._win_filter = None
        if self._started and QDBusConnection is not None:
            QDBusConnection.systemBus().disconnect(
                _LOGIND_SERVICE,
                _LOGIND_PATH,
                _LOGIND_MANAGER,
                "PrepareForSleep",
                self._on_prepare_for_sleep,
            )
        self._release_inhibitor()
        self._started = False

    # -- signal emission (deduplicated) --------------------------------------

    def _emit_will_sleep(self) -> None:
        if not self._asleep:
            self._asleep = True
            self.will_sleep.emit()

    def _emit_did_wake(self) -> None:
        if self._asleep:
            self._asleep = False
            self.did_wake.emit()

    # -- macOS ---------------------------------------------------------------

    def _start_macos(self) -> bool:
        if NSObject is None:
            return False
        self._mac_observer = _SleepObserver.alloc().initWithMonitor_(self)
        center = NSWorkspace.sharedWorkspace().notificationCenter()
        center.addObserver_selector_name_object_(
            self._mac_observer, "willSleep:", NSWorkspaceWillSleepNotification, None
        )
        center.addObserver_selector_name_object_(
            self._mac_observer, "didWake:", NSWorkspaceDidWakeNotification, None
        )
        return True

    # -- Windows -------------------------------------------------------------

    def _start_windows(self) -> bool:
        app = QCoreApplication.instance()
        if app is None:
            return False
        self._win_filter = _WindowsPowerFilter(self)
        app.installNativeEventFilter(self._win_filter)
        return True

    # -- Linux (systemd-logind) ----------------------------------------------

    def _start_linux(self) -> bool:
        if QDBusConnection is None:
            return False
        bus = QDBusConnection.systemBus()
        if not bus.isConnected() or not bus.connect(
            _LOGIND_SERVICE,
            _LOGIND_PATH,
            _LOGIND_MANAGER,
            "PrepareForSleep",
            self._on_prepare_for_sleep,
        ):
            return False
        self._take_inhibitor()
        return True

    @pyqtSlot(bool)
    def _on_prepare_for_sleep(self, before_sleep: bool) -> None:
        # logind sends PrepareForSleep(true) before sleep and (false) after
        # wake.  Release the delay lock once the handlers have run, so the
        # system can sleep, and take a new one after wake.
        if before_sleep:
            self._emit_will_sleep()
            self._release_inhibitor()
        else:
            self._take_inhibitor()
            self._emit_did_wake()

    def _take_inhibitor(self) -> None:
        # Ask logind for a "delay" sleep inhibitor: it makes the system wait,
        # after PrepareForSleep(true), until the returned descriptor is closed.
        # Without one the signals still arrive, but sleep does not wait.
        if self._inhibit_fd >= 0:
            return
        logind = QDBusInterface(
            _LOGIND_SERVICE, _LOGIND_PATH, _LOGIND_MANAGER, QDBusConnection.systemBus()
        )
        reply = logind.call(
            "Inhibit",
            "sleep",
            "DX Spotter",
            "Log out of DX clusters before sleep",
            "delay",
        )
        args = reply.arguments()
        if (
            reply.type() == QDBusMessage.MessageType.ReplyMessage
            and args
            and isinstance(args[0], QDBusUnixFileDescriptor)
            and args[0].isValid()
        ):
            # Keep a descriptor of our own; Qt closes its copy with the reply
            self._inhibit_fd = os.dup(args[0].fileDescriptor())
        else:
            print(f"Sleep/wake: no logind delay lock ({reply.errorMessage()})")

    def _release_inhibitor(self) -> None:
        if self._inhibit_fd >= 0:
            os.close(self._inhibit_fd)
            self._inhibit_fd = -1
