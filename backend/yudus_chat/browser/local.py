"""What a chat's browser may open on this computer: files (`file:///`) and local servers.

Files in the chat's folder and those attached to it open without asking. Any other file,
and each port of this computer, needs the user: they type it in the pane, or allow the
`browser_open` call that asks for it. Never opened, whoever asks: the app's own port, since a page
there could use the app as the user does (its chats, its tools, their approvals), the app's data
folder, and files on other computers (`file://server/…` signs in there with the user's account).
"""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

from ..atomic import real_path


class LocalError(Exception):
    """Why it can't be opened, for the model or the user."""


def is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def is_local_name(host: str) -> bool:
    """Whether a host's name says that it is this computer. A public name that leads here isn't
    one: that is how a site would get at this computer's services."""
    host = host.strip("[]").lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_file_url(url: str) -> bool:
    return url[:5].lower() == "file:"


def path_of(url: str) -> Path:
    """The file a `file:` address names, links resolved."""
    parts = urlsplit(url)
    if parts.netloc.lower() not in ("", "localhost"):
        raise LocalError("Files on other computers can't be opened.")
    name = url2pathname(parts.path)
    if name.startswith(("\\\\", "//")):
        raise LocalError("Files on other computers can't be opened.")
    path = Path(name)
    if not path.is_absolute():
        raise LocalError(f"{url} isn't a file's full address, like file:///C:/folder/page.html.")
    return real_path(path)


def _within(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


@dataclass
class LocalAccess:
    folders: list[Path] = field(default_factory=list)  # the chat's: open without asking
    data_dir: Path | None = None
    files: set[Path] = field(default_factory=set)  # others the user allowed
    ports: set[int] = field(default_factory=set)
    asked: set[str] = field(default_factory=set)  # shown to the user, who may allow them

    def use(self, folders: list[Path | None], data_dir: Path | None) -> None:
        self.folders = [Path(os.path.realpath(f)) for f in folders if f is not None]
        self.data_dir = Path(os.path.realpath(data_dir)) if data_dir else None

    def in_folder(self, path: Path) -> bool:
        return any(_within(path, f) for f in self.folders)

    def shown(self, url: str) -> str:
        """How the model sees an address: a file of the chat by its path from the chat's folder,
        which browser_open takes too. The full path has the user's name in it, mostly. Attached
        files are beside the chat's own workspace; from a picked folder, only the full path leads
        to them."""
        if not is_file_url(url) or not self.folders:
            return url
        try:
            path = path_of(url)
        except (LocalError, OSError, ValueError):
            return url
        more = url[len(url.split("#")[0].split("?")[0]) :]  # its query and fragment
        folder, *others = self.folders
        if _within(path, folder):
            return path.relative_to(folder).as_posix() + more
        if any(_within(path, o) and o.parent == folder.parent for o in others):
            return f"../{path.relative_to(folder.parent).as_posix()}{more}"
        return url

    def _off_limits(self, path: Path) -> bool:
        if self.data_dir is None or not _within(path, self.data_dir):
            return False
        # A chat's own workspace is in there. A folder the user picked can only be around it.
        return not any(_within(path, f) and _within(f, self.data_dir) for f in self.folders)

    @staticmethod
    def port_of(url: str) -> int | None:
        """The port, if the address is this computer's."""
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https") or not is_local_name(parts.hostname or ""):
            return None
        try:
            return parts.port or (443 if parts.scheme.lower() == "https" else 80)
        except ValueError:
            return None

    def may_open(self, url: str) -> bool:
        """Whether a file may be opened without asking (now)."""
        try:
            path = path_of(url)
        except (LocalError, OSError, ValueError):
            return False
        return not self._off_limits(path) and (self.in_folder(path) or path in self.files)

    def needs_asking(self, url: str) -> bool:
        if is_file_url(url):
            return not self.may_open(url)
        port = self.port_of(url)
        return port is not None and port not in self.ports

    def check(self, url: str, own_ports: Collection[int] = ()) -> None:
        """Raises LocalError for what is never opened. `own_ports`: the app's and its browser's."""
        if is_file_url(url):
            try:
                path = path_of(url)
            except (OSError, ValueError) as exc:
                raise LocalError(f"{url} isn't a file's address: {exc}") from None
            if self._off_limits(path):
                raise LocalError("That's in the app's own data folder, which is off limits.")
            if str(path).startswith("\\\\") and not self.in_folder(path):  # a network drive
                raise LocalError("Files on other computers can't be opened.")
            if not path.exists():
                raise LocalError(f"There's no file {self.shown(url)}.")
        elif self.port_of(url) in own_ports:
            raise LocalError("That's this app itself, which can't be opened in its own browser.")

    def allow(self, url: str, own_ports: Collection[int] = ()) -> None:
        """The user wants this one open."""
        self.check(url, own_ports)
        if is_file_url(url):
            path = path_of(url)
            if not self.in_folder(path):
                self.files.add(path)
        elif (port := self.port_of(url)) is not None:
            self.ports.add(port)
