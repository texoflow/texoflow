"""A private local page that sends the browser to the Studio's one-time link.

Opening a browser on an address puts that address in the browser's command line, which other
users of the computer may be able to list. The browser is given this file's address instead,
which holds no secret. The file itself is readable by its owner only, and is removed as soon as
the link is used, or when the Studio stops. Jupyter opens its browser the same way.
"""

from __future__ import annotations

import contextlib
import html
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="referrer" content="no-referrer">
<meta http-equiv="refresh" content="0;url={link}">
<title>Opening Texo Studio</title>
<p>Opening Texo Studio. If nothing happens, <a href="{link}">open it here</a>.</p>
</html>
"""


def private_parent(platform: str, environ: Mapping[str, str]) -> Path | None:
    """Where the page's folder goes, or None when the browser should get the link instead.

    Linux browsers installed as snaps (Ubuntu's default) cannot see /tmp or hidden folders, so
    there the browser gets the one-time link itself; ``Guard.on_reused_launch`` still reports a
    second visit. On Windows, ``mkdtemp`` only sets an owner-only permission list from Python
    3.12.4, and TEMP may point at a shared folder; the user's own LOCALAPPDATA is private.
    """
    if platform.startswith("linux"):
        return None
    if platform == "win32":
        local = environ.get("LOCALAPPDATA", "")
        return Path(local) if local and Path(local).is_dir() else None
    return Path(tempfile.gettempdir())  # macOS: a per-user folder; other systems: owner-only


class LaunchPage:
    """A local page that sends the browser on to the Studio.

    The link to the Studio is secret, and a command line can be read by other users. So the browser
    is given this file, which only the user can read.
    """

    def __init__(self, link: str, parent: Path) -> None:
        # A new folder with a random name, mode 0700 (on Windows, inside the user's profile).
        self.folder = Path(tempfile.mkdtemp(prefix="texo-studio-", dir=parent))
        self.path = self.folder / "open.html"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.path, flags, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as file:
            file.write(PAGE.format(link=html.escape(link, quote=True)))

    @property
    def uri(self) -> str:
        return self.path.as_uri()

    def remove(self) -> None:
        """Delete the page and its folder. Safe to call more than once."""
        # A browser or virus scanner may still hold the file on Windows. Its link is spent by
        # now, so a file left behind is harmless, and failing here would stop the Studio opening.
        with contextlib.suppress(OSError):
            self.path.unlink()
        with contextlib.suppress(OSError):
            self.folder.rmdir()
