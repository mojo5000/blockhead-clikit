import os
from pathlib import Path

import pytest

from cli_kit import prompts
from cli_kit.errors import Aborted

browse_mod = prompts.browse_mod
_Nav = browse_mod._Nav


@pytest.fixture
def tree(tmp_path):
    """tmp/
    Albums/  take.WAV
    empty/
    .cache/
    b.wav  a.mp3  notes.txt  .hidden.wav
    """
    (tmp_path / "Albums").mkdir()
    (tmp_path / "Albums" / "take.WAV").write_text("")
    (tmp_path / "empty").mkdir()
    (tmp_path / ".cache").mkdir()
    for name in ("b.wav", "a.mp3", "notes.txt", ".hidden.wav"):
        (tmp_path / name).write_text("")
    return tmp_path.resolve()


class _Script:
    """Stands in for ``select``: answers from a list and records every call."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, message, **kw):
        self.calls.append({"message": message, **kw})
        answer = self.answers.pop(0)
        return answer(kw) if callable(answer) else answer

    def values(self, n=-1):
        return [c.value for c in self.calls[n]["choices"] if isinstance(c, prompts.Choice)]


def _names(paths):
    return [p.name for p in paths]


def _list(folder, **kw):
    opts = {"kind": "file", "suffixes": None, "include": None, "show_hidden": False} | kw
    return browse_mod._entries(folder, **opts)


# --- listing ---------------------------------------------------------------


def test_entries_lists_folders_first_then_files_alphabetically(tree):
    assert _names(_list(tree)) == ["Albums", "empty", "a.mp3", "b.wav", "notes.txt"]


def test_entries_filters_files_by_extension_ignoring_case_and_dot(tree):
    suffixes = browse_mod._suffixes(["WAV", ".mp3"])
    assert _names(_list(tree, suffixes=suffixes)) == ["Albums", "empty", "a.mp3", "b.wav"]
    assert _names(_list(tree / "Albums", suffixes=suffixes)) == ["take.WAV"]


def test_entries_show_hidden(tree):
    names = _names(_list(tree, show_hidden=True))
    assert ".cache" in names and ".hidden.wav" in names


def test_entries_dir_kind_lists_only_folders(tree):
    assert _names(_list(tree, kind="dir")) == ["Albums", "empty"]


def test_entries_include_applies_to_folders_and_files(tree):
    def include(p: Path) -> bool:
        return p.name not in {"empty", "notes.txt"}

    assert _names(_list(tree, include=include)) == ["Albums", "a.mp3", "b.wav"]


def test_entries_skip_broken_links(tree):
    os.symlink(tree / "missing", tree / "dangling.wav")
    assert "dangling.wav" not in _names(_list(tree))


def test_choices_rows_by_kind(tree):
    entries = _list(tree)
    file_rows = browse_mod._choices(entries, kind="file", can_go_up=True, allow_typing=True)
    values = [c.value for c in file_rows if isinstance(c, prompts.Choice)]
    assert values == [_Nav.UP, *entries, _Nav.TYPE]

    dir_rows = browse_mod._choices([], kind="dir", can_go_up=False, allow_typing=False)
    assert [c.value for c in dir_rows if isinstance(c, prompts.Choice)] == [_Nav.HERE]
    assert any(
        isinstance(c, prompts.Separator) and c.line == browse_mod.EMPTY_LABEL for c in dir_rows
    )


def test_folders_are_labelled_with_a_trailing_separator(tree):
    assert browse_mod._label(tree / "Albums") == "Albums" + os.sep
    assert browse_mod._label(tree / "b.wav") == "b.wav"


# --- navigation ------------------------------------------------------------


def test_picking_a_file_returns_its_path(tree, monkeypatch):
    script = _Script(tree / "Albums", tree / "Albums" / "take.WAV")
    monkeypatch.setattr(browse_mod, "select", script)
    assert prompts.browse("Recording", start=tree, extensions={".wav"}) == (
        tree / "Albums" / "take.WAV"
    )
    assert str(tree / "Albums") in script.calls[1]["message"]


def test_the_first_entry_is_preselected(tree, monkeypatch):
    script = _Script(tree / "b.wav")
    monkeypatch.setattr(browse_mod, "select", script)
    prompts.browse("Recording", start=tree)
    assert script.calls[0]["default"] == tree / "Albums"


def test_going_up_preselects_the_folder_just_left(tree, monkeypatch):
    script = _Script(_Nav.UP, tree / "b.wav")
    monkeypatch.setattr(browse_mod, "select", script)
    prompts.browse("Recording", start=tree / "Albums")
    assert script.calls[1]["default"] == tree / "Albums"


def test_left_arrow_goes_up(tree, monkeypatch):
    script = _Script(tree / "b.wav")
    monkeypatch.setattr(browse_mod, "select", script)
    prompts.browse("Recording", start=tree)
    assert script.calls[0]["shortcuts"] == {"left": _Nav.UP}


def test_starting_at_a_file_opens_its_folder_with_it_selected(tree, monkeypatch):
    script = _Script(tree / "b.wav")
    monkeypatch.setattr(browse_mod, "select", script)
    prompts.browse("Recording", start=tree / "b.wav")
    assert script.calls[0]["default"] == tree / "b.wav"


def test_root_is_a_floor(tree, monkeypatch):
    script = _Script(tree / "b.wav")
    monkeypatch.setattr(browse_mod, "select", script)
    prompts.browse("Recording", start=tree, root=tree)
    assert _Nav.UP not in script.values()
    assert script.calls[0]["shortcuts"] == {}


def test_start_outside_root_opens_at_root(tree, monkeypatch):
    script = _Script(tree / "Albums" / "take.WAV")
    monkeypatch.setattr(browse_mod, "select", script)
    prompts.browse("Recording", start=tree, root=tree / "Albums")
    assert script.values() == [tree / "Albums" / "take.WAV", _Nav.TYPE]


def test_dir_kind_answers_with_the_current_folder(tree, monkeypatch):
    script = _Script(tree / "Albums", _Nav.HERE)
    monkeypatch.setattr(browse_mod, "select", script)
    assert prompts.browse("Output folder", start=tree, kind="dir") == tree / "Albums"


def test_search_is_forwarded(tree, monkeypatch):
    script = _Script(tree / "b.wav")
    monkeypatch.setattr(browse_mod, "select", script)
    prompts.browse("Recording", start=tree, search=True)
    assert script.calls[0]["search"] is True


def test_abort_propagates(tree, monkeypatch):
    def cancel(kw):
        raise Aborted()

    monkeypatch.setattr(browse_mod, "select", _Script(cancel))
    with pytest.raises(Aborted):
        prompts.browse("Recording", start=tree)


def test_unreadable_folder_warns_and_stays_put(tree, monkeypatch):
    real_scandir = os.scandir

    def scandir(folder):
        if Path(folder).name == "Albums":
            raise PermissionError(13, "Permission denied")
        return real_scandir(folder)

    warnings = []
    monkeypatch.setattr(browse_mod.os, "scandir", scandir)
    monkeypatch.setattr(browse_mod.ui, "warn", warnings.append)
    script = _Script(tree / "Albums", tree / "b.wav")
    monkeypatch.setattr(browse_mod, "select", script)
    assert prompts.browse("Recording", start=tree) == tree / "b.wav"
    assert "Permission denied" in warnings[0]
    assert script.calls[1]["default"] == tree / "Albums"


def test_nothing_to_pick_aborts(tree, monkeypatch):
    monkeypatch.setattr(browse_mod.ui, "warn", lambda msg: None)
    with pytest.raises(Aborted):
        prompts.browse("Recording", start=tree / "empty", root=tree / "empty", allow_typing=False)


# --- typing a path -----------------------------------------------------------


@pytest.fixture
def typed(monkeypatch):
    """Script the "Type a path…" prompt; records warnings."""
    state = {"answers": [], "warnings": []}

    def fake_path(message, *, default=""):
        answer = state["answers"].pop(0)
        if answer is Aborted:
            raise Aborted()
        return answer

    monkeypatch.setattr(browse_mod, "path_prompt", fake_path)
    monkeypatch.setattr(browse_mod.ui, "warn", state["warnings"].append)
    return state


@pytest.mark.parametrize(
    "answer",
    [
        "{tree}/My Take.wav",  # as typed
        "  '{tree}/My Take.wav'  ",  # quoted, as some terminals paste
        "{escaped}/My\\ Take.wav ",  # spaces escaped, as macOS Terminal drags it in
        "My Take.wav",  # relative to the folder being browsed
    ],
)
def test_typed_file_answers(tree, monkeypatch, typed, answer):
    (tree / "My Take.wav").write_text("")
    typed["answers"] = [answer.format(tree=tree, escaped=str(tree).replace(" ", "\\ "))]
    monkeypatch.setattr(browse_mod, "select", _Script(_Nav.TYPE))
    assert prompts.browse("Recording", start=tree) == tree / "My Take.wav"


def test_typed_prompt_starts_empty(tree, monkeypatch, typed):
    # Prefilling the folder would leave a dragged-in path appended to it.
    seen = {}

    def fake_path(message, *, default=""):
        seen["default"] = default
        return str(tree / "b.wav")

    monkeypatch.setattr(browse_mod, "path_prompt", fake_path)
    monkeypatch.setattr(browse_mod, "select", _Script(_Nav.TYPE))
    prompts.browse("Recording", start=tree)
    assert seen["default"] == ""


def test_typed_folder_opens_in_the_browser(tree, monkeypatch, typed):
    typed["answers"] = [str(tree / "Albums")]
    script = _Script(_Nav.TYPE, tree / "Albums" / "take.WAV")
    monkeypatch.setattr(browse_mod, "select", script)
    prompts.browse("Recording", start=tree)
    assert str(tree / "Albums") in script.calls[1]["message"]


@pytest.mark.parametrize(
    ("answer", "kw", "warning"),
    [
        ("{tree}/nope.wav", {}, "No such file"),
        ("{tree}/notes.txt", {"extensions": [".wav"]}, "isn't a file"),
        ("{tree}/b.wav", {"kind": "dir"}, "is a file"),
        ("{tree}/b.wav", {"root": "{tree}/Albums"}, "is outside"),
    ],
)
def test_typed_path_rejected_stays_in_the_browser(tree, monkeypatch, typed, answer, kw, warning):
    kw = {k: v.format(tree=tree) if isinstance(v, str) else v for k, v in kw.items()}
    typed["answers"] = [answer.format(tree=tree)]
    start = kw.get("root", tree)

    def pick_last(call):
        # Answer the second prompt so browse returns: the folder, or its last file.
        values = [c.value for c in call["choices"] if isinstance(c, prompts.Choice)]
        return _Nav.HERE if _Nav.HERE in values else [v for v in values if isinstance(v, Path)][-1]

    script = _Script(_Nav.TYPE, pick_last)
    monkeypatch.setattr(browse_mod, "select", script)
    prompts.browse("Recording", start=start, **kw)
    assert len(script.calls) == 2
    assert warning in typed["warnings"][0]


def test_cancelling_the_typed_path_returns_to_the_list(tree, monkeypatch, typed):
    typed["answers"] = [Aborted]
    script = _Script(_Nav.TYPE, tree / "b.wav")
    monkeypatch.setattr(browse_mod, "select", script)
    assert prompts.browse("Recording", start=tree) == tree / "b.wav"
    assert typed["warnings"] == []


# --- display -------------------------------------------------------------------


def test_display_shortens_home(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert browse_mod._display(tmp_path) == "~"
    assert browse_mod._display(tmp_path / "Music") == "~" + os.sep + "Music"
    assert browse_mod._display(Path(os.sep)) == os.sep


# --- a real prompt -------------------------------------------------------------


def test_keys_pick_a_file_in_a_live_prompt(tree):
    # Drive the real select: the pointer starts on the first entry (Albums/),
    # j moves down past empty/ to a.mp3 then b.wav, Enter picks it.
    from prompt_toolkit.application.current import create_app_session
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    with create_pipe_input() as inp:
        with create_app_session(input=inp, output=DummyOutput()):
            inp.send_text("jjj\r")
            result = prompts.browse("Recording", start=tree)
    assert result == tree / "b.wav"
