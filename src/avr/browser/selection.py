"""Resolve configured browser choices without changing browser profiles."""

import os
from dataclasses import dataclass
from pathlib import Path
from sys import platform
from typing import TypedDict

CHANNEL_NAMES = {
    "bundled": "bundled Chromium",
    "chromium": "Chromium",
    "chrome": "Google Chrome",
    "chrome-beta": "Google Chrome Beta",
    "chrome-dev": "Google Chrome Dev",
    "chrome-canary": "Google Chrome Canary",
    "msedge": "Microsoft Edge",
    "msedge-beta": "Microsoft Edge Beta",
    "msedge-dev": "Microsoft Edge Dev",
    "msedge-canary": "Microsoft Edge Canary",
    "brave": "Brave",
    "custom": "the configured browser",
}


class LaunchOptions(TypedDict, total=False):
    """Only the supported browser selection and startup arguments."""

    channel: str | None
    executable_path: Path
    headless: bool
    timeout: int


class BrowserSelectionError(ValueError):
    """Safe browser configuration failure with no executable path in text."""

    def __init__(self, label: str, code: str, message: str) -> None:
        super().__init__(message)
        self.label = label
        self.code = code


@dataclass(frozen=True, slots=True)
class BrowserSelection:
    """Resolved launcher arguments and a non-sensitive diagnostic label."""

    label: str
    channel: str | None = None
    executable_path: Path | None = None

    def launch_options(
        self, *, headless: bool, timeout_ms: int
    ) -> LaunchOptions:
        """Build identical arguments for doctor and execution sessions."""
        options: LaunchOptions = {
            "headless": headless,
            "timeout": max(1, timeout_ms),
        }
        if self.executable_path is not None:
            options["executable_path"] = self.executable_path
        else:
            options["channel"] = self.channel
        return options


def _find_brave() -> Path | None:
    if platform != "win32":
        return None
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        root = os.environ.get(variable)
        if root and Path(root).is_absolute():
            candidate = (
                Path(root)
                / "BraveSoftware"
                / "Brave-Browser"
                / "Application"
                / "brave.exe"
            )
            if candidate.is_file():
                return candidate
    return None


def resolve_browser(
    channel: str | None, executable_path: Path | None = None
) -> BrowserSelection:
    """Prefer an explicit executable, otherwise resolve the channel."""
    if executable_path is not None:
        label = "brave" if channel == "brave" else "custom"
        if not executable_path.is_absolute():
            raise BrowserSelectionError(
                label,
                "executable_invalid",
                "browser_executable_path must be an absolute file path.",
            )
        if not executable_path.is_file():
            raise BrowserSelectionError(
                label,
                "executable_missing",
                "The configured browser executable was not found; check "
                "browser_executable_path.",
            )
        return BrowserSelection(label, executable_path=executable_path)
    if channel == "brave":
        found = _find_brave()
        if found is None:
            raise BrowserSelectionError(
                "brave",
                "executable_missing",
                "Brave was not found in its standard Windows locations. "
                "Set browser_executable_path to the Executable Path shown "
                "in brave://version.",
            )
        return BrowserSelection("brave", executable_path=found)
    if channel is None:
        return BrowserSelection("bundled")
    if channel not in CHANNEL_NAMES or channel in ("bundled", "custom"):
        raise BrowserSelectionError(
            "unsupported",
            "unsupported_channel",
            "Select brave, chromium, chrome, msedge, or a supported "
            "beta/dev/canary channel; omit it for bundled Chromium.",
        )
    return BrowserSelection(channel, channel=channel)
