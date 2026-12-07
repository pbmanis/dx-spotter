"""Open a web page in a chosen browser, reusing a tab already on the same site.

Used by the call info popup's "Open on QRZ.com" button, so successive
lookups replace the page in one QRZ tab instead of piling up new tabs.

What is possible depends on the platform:

* **macOS** — Safari, Google Chrome, Microsoft Edge and Brave can be
  scripted with AppleScript (run through ``osascript``).  The first tab whose
  address contains the site text is pointed at the new page and brought to
  the front; if there is none, a new tab is opened.  macOS asks once for
  permission ("DX Spotter wants to control Safari"); if it is refused, the
  page opens in a new tab of the system default browser.
* **Windows** — browsers offer no way for another program to pick one of
  their tabs, so the chosen browser (Edge or Chrome) always opens a new tab.
* **Linux** — the system default browser (the one already running, if any)
  opens a new tab.

:func:`open_url` blocks until the browser has been told (up to the
permission prompt on macOS), so call it from a background thread.
"""

from __future__ import annotations

import os
import subprocess
import sys
import webbrowser
from pathlib import Path

#: Browser key for the system default browser (always a new tab).
DEFAULT_BROWSER: str = "default"

_LABELS: dict[str, str] = {
    "safari": "Safari",
    "chrome": "Google Chrome",
    "edge": "Microsoft Edge",
    "brave": "Brave",
    DEFAULT_BROWSER: "System default browser",
}

# macOS application names of the scriptable browsers
_MAC_APPS: dict[str, str] = {
    "safari": "Safari",
    "chrome": "Google Chrome",
    "edge": "Microsoft Edge",
    "brave": "Brave Browser",
}

_MAC_APP_DIRS: tuple[Path, ...] = (
    Path("/Applications"),
    Path("/System/Applications"),
    Path.home() / "Applications",
)

_OSASCRIPT_TIMEOUT_S: float = 120.0  # covers the first-use permission prompt

# AppleScript run with argv = (url, site text).  Tabs whose URL cannot be
# read, and windows without tabs (e.g. Settings), are skipped.
_SAFARI_SCRIPT: str = """
on run argv
    set targetURL to item 1 of argv
    set siteText to item 2 of argv
    tell application "Safari"
        repeat with w in windows
            try
                repeat with t in tabs of w
                    if ((URL of t) as text) contains siteText then
                        set URL of t to targetURL
                        set current tab of w to t
                        set index of w to 1
                        activate
                        return "reused"
                    end if
                end repeat
            end try
        end repeat
        if (count of windows) is 0 then
            make new document with properties {URL:targetURL}
        else
            tell window 1 to set current tab to (make new tab with properties {URL:targetURL})
        end if
        activate
        return "new"
    end tell
end run
"""

# Chrome-family browsers share Chrome's scripting dictionary; APP_NAME is
# replaced by a name from _MAC_APPS (never by outside text).
_CHROME_SCRIPT: str = """
on run argv
    set targetURL to item 1 of argv
    set siteText to item 2 of argv
    tell application "APP_NAME"
        repeat with w in windows
            try
                set tabIndex to 0
                repeat with t in tabs of w
                    set tabIndex to tabIndex + 1
                    if ((URL of t) as text) contains siteText then
                        set URL of t to targetURL
                        set active tab index of w to tabIndex
                        set index of w to 1
                        activate
                        return "reused"
                    end if
                end repeat
            end try
        end repeat
        if (count of windows) is 0 then
            make new window
            set URL of active tab of window 1 to targetURL
        else
            tell window 1 to make new tab with properties {URL:targetURL}
        end if
        activate
        return "new"
    end tell
end run
"""


def browser_choices() -> list[tuple[str, str]]:
    """Return the browsers that can be chosen on this platform.

    Returns
    -------
    list of tuple[str, str]
        ``(key, label)`` pairs, the platform default first.  Labels say
        whether a QRZ tab is reused or a new tab is opened.
    """
    if sys.platform == "darwin":
        keys = ["safari", "chrome", "edge", "brave"]
        suffix = "  (reuses a QRZ tab)"
    elif sys.platform == "win32":
        keys = ["edge", "chrome"]
        suffix = "  (new tab)"
    else:
        keys = []
        suffix = ""
    choices = [(key, _LABELS[key] + suffix) for key in keys]
    choices.append((DEFAULT_BROWSER, _LABELS[DEFAULT_BROWSER] + "  (new tab)"))
    return choices


def platform_default_browser() -> str:
    """Return the default browser key for this platform.

    Returns
    -------
    str
        ``'safari'`` on macOS, ``'edge'`` on Windows, and
        :data:`DEFAULT_BROWSER` (the system default browser) elsewhere.
    """
    if sys.platform == "darwin":
        return "safari"
    if sys.platform == "win32":
        return "edge"
    return DEFAULT_BROWSER


def open_url(url: str, browser: str, site: str) -> None:
    """Open a URL in a browser, reusing a tab already showing the site where possible.

    Falls back to a new tab in the system default browser when the chosen
    browser is not installed, is not available on this platform, or
    (macOS) permission to control it is refused.  Blocks until the browser
    has been told; call from a background thread.

    Parameters
    ----------
    url : str
        Address to open (already URL-encoded).
    browser : str
        Browser key from :func:`browser_choices`; a key not offered on this
        platform is replaced by :func:`platform_default_browser`.
    site : str
        Text identifying a reusable tab: a tab whose address contains it is
        reused (macOS only), e.g. ``'qrz.com'``.
    """
    if browser not in dict(browser_choices()):
        browser = platform_default_browser()
    try:
        if sys.platform == "darwin" and browser in _MAC_APPS:
            if _open_mac(url, _MAC_APPS[browser], site):
                return
        elif sys.platform == "win32" and browser == "edge":
            os.startfile(f"microsoft-edge:{url}")  # type: ignore[attr-defined]
            return
        elif sys.platform == "win32" and browser == "chrome":
            os.startfile("chrome", "open", url)  # type: ignore[attr-defined]
            return
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Could not open {url} in {browser}: {exc}")
    webbrowser.open(url)


def _open_mac(url: str, app_name: str, site: str) -> bool:
    # Run the AppleScript for a macOS browser; False if the browser is not
    # installed or the script failed (e.g. permission refused), so the
    # caller falls back to the default browser.  An installed-app check
    # comes first: telling a missing app makes macOS ask where it is.
    if not any((folder / f"{app_name}.app").exists() for folder in _MAC_APP_DIRS):
        print(f"{app_name} not found; opening the default browser")
        return False
    script = (
        _SAFARI_SCRIPT
        if app_name == "Safari"
        else _CHROME_SCRIPT.replace("APP_NAME", app_name)
    )
    result = subprocess.run(
        ["osascript", "-", url, site],
        input=script,
        capture_output=True,
        text=True,
        timeout=_OSASCRIPT_TIMEOUT_S,
        check=False,  # a failure falls back to the default browser
    )
    if result.returncode != 0:
        print(f"Could not control {app_name}: {result.stderr.strip()}")
        return False
    return True
