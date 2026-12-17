"""Pick a file or folder by walking the filesystem in a ``select`` list.

``path`` asks the user to type a path (Tab completes it); ``browse`` lets them
arrow through folders instead. Each folder is one ``select`` prompt: folders
first, then the files the caller wants, with ``..`` to go up (or the Left arrow),
plus "Use this folder" when a folder is the answer and "Type a path…" for the
times typing or pasting is quicker. Built only on this package's own ``select``
/ ``path`` wrappers, so the theme and the ``Aborted`` contract carry over.
"""

from __future__ import annotations

import contextlib
import os
import shlex
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal

from cli_kit import ui
from cli_kit.errors import Aborted
from cli_kit.prompts.path import path as path_prompt
from cli_kit.prompts.select import Choice, Separator, select

Kind = Literal["file", "dir", "any"]

UP_LABEL = ".."
HERE_LABEL = "Use this folder"
TYPE_LABEL = "Type a path…"
EMPTY_LABEL = "(nothing here)"


class _Nav(Enum):
    """Choice values for the rows that navigate rather than answer."""

    UP = "up"
    HERE = "here"
    TYPE = "type"


def browse(
    message: str,
    *,
    start: str | Path = ".",
    kind: Kind = "file",
    extensions: Iterable[str] | None = None,
    include: Callable[[Path], bool] | None = None,
    show_hidden: bool = False,
    root: str | Path | None = None,
    search: bool = False,
    allow_typing: bool = True,
) -> Path:
    """Prompt for a file or folder by browsing. Returns its absolute ``Path``.

    ``kind`` sets what counts as an answer: ``"file"`` (folders are only walked
    through), ``"dir"`` (files are hidden; "Use this folder" answers), or
    ``"any"`` (both).

    ``extensions`` limits the files listed, e.g. ``{".wav", ".mp3"}``; the dot
    is optional and case is ignored. ``include`` is a further predicate on every
    entry, folder or file (return ``False`` to hide it). Dotfiles are hidden
    unless ``show_hidden``.

    ``start`` is the folder to open; given a file, its folder opens with that
    file preselected. ``root`` is a floor the user can't browse above (also
    enforced on typed paths). ``search`` turns on type-to-filter for long
    folders, which gives up the Left-arrow shortcut since keys become filter
    text. ``allow_typing`` adds a "Type a path…" row that hands off to
    :func:`path`; a typed folder opens in the browser, a typed file answers.

    Raises :class:`Aborted` when the user backs out (Backspace / ESC / Ctrl-C),
    like every other prompt.
    """
    suffixes = _suffixes(extensions)
    floor = _resolve(root) if root is not None else None
    at = _Position.opening(_resolve(start), floor)

    while True:
        try:
            entries = _entries(
                at.cwd, kind=kind, suffixes=suffixes, include=include, show_hidden=show_hidden
            )
        except OSError as err:
            ui.warn(f"Can't open {_display(at.cwd)}: {err.strerror or err}")
            at.back()
            continue

        can_go_up = at.cwd.parent != at.cwd and at.cwd != floor
        choices = _choices(entries, kind=kind, can_go_up=can_go_up, allow_typing=allow_typing)
        values = [c.value for c in choices if isinstance(c, Choice)]
        if not values:
            ui.warn(f"Nothing to pick in {_display(at.cwd)}.")
            raise Aborted()
        default = at.pointer if at.pointer in values else (entries[0] if entries else None)

        answer = select(
            f"{message}  {_display(at.cwd)}",
            choices=choices,
            default=default,
            search=search,
            shortcuts={"left": _Nav.UP} if can_go_up else {},
        )

        if answer is _Nav.HERE:
            return at.cwd
        if answer is _Nav.UP:
            at.up()
            continue
        if answer is _Nav.TYPE:
            answer = _ask_typed(
                message, at.cwd, kind=kind, suffixes=suffixes, include=include, floor=floor
            )
            if answer is None:
                at.pointer = None
                continue
        if not answer.is_dir():
            return Path(answer)
        at.enter(answer)


@dataclass
class _Position:
    """Where the browser is: the folder shown, the row to preselect there, and
    the folder it came from (to fall back to when a folder can't be opened)."""

    cwd: Path
    pointer: Path | None = None
    previous: Path | None = None

    @classmethod
    def opening(cls, start: Path, floor: Path | None) -> _Position:
        if floor is not None and not start.is_relative_to(floor):
            return cls(floor)
        if start.is_dir():
            return cls(start)
        return cls(start.parent, pointer=start)

    def enter(self, folder: Path) -> None:
        self.previous, self.pointer, self.cwd = self.cwd, None, folder

    def up(self) -> None:
        self.previous, self.pointer, self.cwd = self.cwd, self.cwd, self.cwd.parent

    def back(self) -> None:
        """Return to the previous folder, preselecting the one that failed."""
        if self.previous is None or self.previous == self.cwd:
            raise Aborted()
        failed, self.cwd = self.cwd, self.previous
        self.previous, self.pointer = None, failed


def _entries(
    folder: Path,
    *,
    kind: Kind,
    suffixes: frozenset[str] | None,
    include: Callable[[Path], bool] | None,
    show_hidden: bool,
) -> list[Path]:
    """The folder's listable children: folders first, then files, each A→Z.

    Raises ``OSError`` if the folder can't be read; an entry that can't be
    stat'ed (a broken link, a permission error) is skipped rather than failing
    the whole listing.
    """
    folders: list[Path] = []
    files: list[Path] = []
    with os.scandir(folder) as it:
        for entry in it:
            if not show_hidden and entry.name.startswith("."):
                continue
            try:
                is_dir = entry.is_dir()
                is_file = not is_dir and entry.is_file()
            except OSError:
                continue
            candidate = folder / entry.name
            if is_dir:
                if include is None or include(candidate):
                    folders.append(candidate)
            elif is_file and kind != "dir" and _offered(candidate, suffixes, include):
                files.append(candidate)
    return sorted(folders, key=_sort_key) + sorted(files, key=_sort_key)


def _choices(
    entries: list[Path], *, kind: Kind, can_go_up: bool, allow_typing: bool
) -> list[str | Choice | Separator]:
    rows: list[str | Choice | Separator] = []
    if can_go_up:
        rows.append(Choice(UP_LABEL, _Nav.UP))
    rows += [Choice(_label(p), p) for p in entries]
    if not entries:
        rows.append(Separator(EMPTY_LABEL))
    actions: list[Choice | Separator] = []
    if kind != "file":
        actions.append(Choice(HERE_LABEL, _Nav.HERE))
    if allow_typing:
        actions.append(Choice(TYPE_LABEL, _Nav.TYPE))
    if actions:
        rows += [Separator(), *actions]
    return rows


def _ask_typed(
    message: str,
    cwd: Path,
    *,
    kind: Kind,
    suffixes: frozenset[str] | None,
    include: Callable[[Path], bool] | None,
    floor: Path | None,
) -> Path | None:
    """A path typed or pasted at the "Type a path…" row, or ``None`` to stay put.

    Cancelling the typed prompt returns to the folder list rather than leaving
    the browser: here it means "never mind typing", not "never mind picking".
    The prompt starts empty, not prefilled with ``cwd``, so a path dragged in
    from a file manager isn't appended to one; a relative path is taken from
    ``cwd`` instead.
    """
    try:
        answer = path_prompt(message).strip()
    except Aborted:
        return None
    if not answer:
        return None
    typed = _typed_path(answer, cwd)
    if typed is None:
        ui.warn(f"No such file or folder: {answer}")
        return None
    if floor is not None and not typed.is_relative_to(floor):
        ui.warn(f"{_display(typed)} is outside {_display(floor)}.")
        return None
    if typed.is_dir():
        return typed
    if kind == "dir":
        ui.warn(f"{_display(typed)} is a file; pick a folder.")
        return None
    if not _offered(typed, suffixes, include):
        ui.warn(f"{_display(typed)} isn't a file this prompt accepts.")
        return None
    return typed


def _typed_path(answer: str, cwd: Path) -> Path | None:
    """The existing path ``answer`` names: as typed, or as a file manager pastes or
    drags it in (quoted, or with spaces escaped). Relative paths are from ``cwd``."""
    candidates = [answer]
    with contextlib.suppress(ValueError):
        candidates += shlex.split(answer)[:1]
    for candidate in candidates:
        typed = (cwd / Path(candidate).expanduser()).resolve()
        if typed.exists():
            return typed
    return None


def _offered(
    file: Path, suffixes: frozenset[str] | None, include: Callable[[Path], bool] | None
) -> bool:
    if suffixes is not None and file.suffix.lower() not in suffixes:
        return False
    return include is None or include(file)


def _suffixes(extensions: Iterable[str] | None) -> frozenset[str] | None:
    if extensions is None:
        return None
    return frozenset("." + ext.lower().lstrip(".") for ext in extensions)


def _resolve(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def _sort_key(p: Path) -> tuple[str, str]:
    return (p.name.casefold(), p.name)


def _label(p: Path) -> str:
    return p.name + os.sep if p.is_dir() else p.name


def _display(p: Path) -> str:
    """``p`` with the home folder shortened to ``~``, for prompt headings."""
    home = Path.home()
    if p == home:
        return "~"
    if p.is_relative_to(home):
        return "~" + os.sep + str(p.relative_to(home))
    return str(p)
