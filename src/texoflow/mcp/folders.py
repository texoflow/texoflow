"""Texo Flow's own folder on this computer, outside every project.

What a person trusts is kept there, and servers start in an empty folder inside it. The place comes
from the system's record of the account and not from variables such as ``HOME``: an editor or a
shell may load those from a file that a project brought along.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from texoflow.errors import ToolUnusable

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _TOKEN_QUERY = 0x0008

    def _home() -> Path:
        """The profile folder that Windows has on record for the account of this process."""
        kernel, security = ctypes.WinDLL("kernel32"), ctypes.WinDLL("advapi32")
        profiles = ctypes.WinDLL("userenv")
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        security.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        profiles.GetUserProfileDirectoryW.argtypes = [
            wintypes.HANDLE,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        token, size = wintypes.HANDLE(), wintypes.DWORD(1_024)
        text = ctypes.create_unicode_buffer(size.value)
        if not security.OpenProcessToken(
            kernel.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)
        ):
            raise OSError("no token")
        try:
            if not profiles.GetUserProfileDirectoryW(token, text, ctypes.byref(size)):
                raise OSError("no profile folder")
        finally:
            kernel.CloseHandle(token)
        return Path(text.value)

    _INSIDE = ("AppData", "Local", "texoflow")
else:
    import pwd

    def _home() -> Path:
        """The home folder that the system has on record for the account of this process."""
        return Path(pwd.getpwuid(os.getuid()).pw_dir)

    _INSIDE = (
        ("Library", "Application Support", "texoflow")
        if sys.platform == "darwin"
        else (".config", "texoflow")
    )


def own_folder() -> Path:
    """The folder, made if needed so that only this account can use it."""
    try:
        folder = _home().joinpath(*_INSIDE)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Python from the Microsoft Store writes elsewhere than it says; programs that are started
        # from here need the real place.
        return folder.resolve(strict=True)
    except (OSError, KeyError) as exc:
        raise ToolUnusable(
            f"Texo Flow's own folder for this account cannot be used ({type(exc).__name__}).",
            "Trust for MCP servers is kept there. Check that your account has a home folder and "
            f"may write to {'/'.join(_INSIDE)} in it.",
            code="mcp_folder",
        ) from None


@contextmanager
def working_folder() -> Iterator[Path]:
    """An empty folder for a server to start in, removed afterwards.

    Package runners read settings from the folder they start in and from those above it, such as
    ``.npmrc`` with another place to load packages from. Here are none, and the ``package.json``
    ends npm's search.
    """
    folder = own_folder() / "mcp" / secrets.token_hex(8)
    try:
        folder.mkdir(mode=0o700, parents=True)
        (folder / "package.json").write_text(json.dumps({"private": True}), encoding="utf-8")
    except OSError as exc:
        raise ToolUnusable(
            f"No working folder could be made for an MCP server ({type(exc).__name__}).",
            f"Check that the disk has room and that you may write to {folder.parent.as_posix()}.",
            code="mcp_folder",
        ) from None
    try:
        yield folder
    finally:
        _remove(folder)


def _remove(folder: Path) -> None:
    """Delete the folder; Windows may hold files for a moment after a program ended."""
    for wait in (0.05, 0.2, 0):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists() or not wait:
            return
        time.sleep(wait)


__all__ = ["own_folder", "working_folder"]
