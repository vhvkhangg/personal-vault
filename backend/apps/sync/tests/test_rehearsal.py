"""Ordinary days of one owner with two machines, as a rehearsal before real use: two data folders,
two key stores and one sync folder, with every step in a process of its own, and the real sealing,
files and database (docs/modules/sync.md). The steps themselves are in `rehearsal_steps.py`."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from apps.media.tests.factories import private_picture
from apps.sync.tests.computers import OWN_KEY_STORE, Computer, new_computer

STORY = "Truyện hai máy CANARY-PRIVATE"
FIRST_COLOR, SECOND_COLOR = "green", "blue"  # of the pictures of that story
STORIES_PAGE = "/admin/fiction/fiction/"
PICTURES_PAGE = "/admin/media/media/"
CONFLICTS_PAGE = "/admin/sync/conflict/"

type Rows = dict[str, dict[str, dict[str, Any]]]


def _answer(done: subprocess.CompletedProcess[str]) -> str:
    """What a program said, once it did its work; a failing one shows its error only."""
    if done.returncode != 0:
        # Without the traceback, which would show `done` and so the answer in it.
        pytest.fail(f"{done.args[1:]} ended with {done.returncode}:\n{done.stderr}", pytrace=False)
    return done.stdout


def _step(computer: Computer, step: str, /, **values: Any) -> Any:
    done = computer.run_module("apps.sync.tests.rehearsal_steps", step, json.dumps(values))
    return json.loads(_answer(done))


def _at_once[T](one: Callable[[], T], other: Callable[[], T]) -> tuple[T, T]:
    """Something on each machine that neither can notice of the other."""
    with ThreadPoolExecutor() as pool:
        first, second = pool.submit(one), pool.submit(other)
        return first.result(), second.result()


def _sync(*computers: Computer) -> None:
    """One after the other, as the owner sits down at each."""
    for computer in computers:
        _answer(computer.run("sync_now"))


def _differences(one: Rows, other: Rows) -> dict[str, Any]:
    """Each row that is not the same on both, with only the columns that differ."""
    found: dict[str, Any] = {}
    for model in one.keys() | other.keys():
        here, there = one.get(model, {}), other.get(model, {})
        for pk in here.keys() | there.keys():
            a, b = here.get(pk), there.get(pk)
            if a is None or b is None:
                found[f"{model} {pk}"] = "only on the first" if b is None else "only on the other"
            elif a != b:
                found[f"{model} {pk}"] = {key: (a[key], b[key]) for key in a if a[key] != b[key]}
    return found


@dataclass(frozen=True)
class Look:
    """What one machine shows of the story and its pictures (`rehearsal_steps.look`)."""

    data: Rows
    without_pin: dict[str, Any]
    with_pin: dict[str, Any]


@dataclass
class Home:
    """The owner's two machines and the one folder Google Drive keeps the same on both."""

    drive: Path
    desktop: Computer
    laptop: Computer
    ids: dict[str, str] = field(default_factory=dict)  # what the first day made
    data: Rows = field(default_factory=dict)  # when both machines last had the same

    @property
    def story(self) -> str:
        return self.ids["story"]

    def key_files(self) -> list[Path]:
        return list(self.drive.glob("PV-Chia-khoa*"))

    def look(self, computer: Computer, *pictures: str, step: str = "look") -> Look:
        look = Look(**_step(computer, step, name=STORY, story=self.story, pictures=pictures))
        for seen in (look.without_pin, look.with_pin):
            assert {STORIES_PAGE, PICTURES_PAGE, CONFLICTS_PAGE} <= seen["lists"].keys()
            assert set(seen["lists"].values()) == {200}  # a page that failed hides nothing
        return look

    def look_at_both(self, *pictures: str, step: str = "look") -> tuple[Look, Look]:
        """Both machines have the same data; what each shows of it."""
        desktop, laptop = _at_once(
            lambda: self.look(self.desktop, *pictures, step=step),
            lambda: self.look(self.laptop, *pictures, step=step),
        )
        self._have_the_same(desktop.data, laptop.data)
        return desktop, laptop

    def compare(self) -> None:
        """Both machines have the same data."""
        self._have_the_same(
            *_at_once(
                lambda: _step(self.desktop, "snapshot"), lambda: _step(self.laptop, "snapshot")
            )
        )

    def _have_the_same(self, desktop: Rows, laptop: Rows) -> None:
        """Every synced row, and no column left out."""
        assert _differences(desktop, laptop) == {}
        self.data = desktop


def _assert_hidden(seen: dict[str, Any]) -> None:
    """No page without the PIN names the story, one of its pictures or its conflict, and their
    addresses answer like those of records that do not exist."""
    assert seen["naming"] == []
    own_pages = seen["own_pages"]
    assert own_pages["story"] == own_pages["unknown story"]
    assert own_pages.get("conflict") in (None, own_pages["unknown conflict"])
    assert set(seen["originals"] + seen["small_pictures"]) == {404}


def _assert_pictures(seen: dict[str, Any], *colors: str) -> None:
    """Each original is the picture of that color, byte for byte; each small one is another."""
    assert seen["originals"] == [
        sha256(private_picture(color=color)).hexdigest() for color in colors
    ]
    assert all(isinstance(digest, str) for digest in seen["small_pictures"])  # it opened
    assert len(set(seen["small_pictures"])) == len(colors)


def _assert_settled(look: Look) -> None:
    """Nothing waits for the owner, on the page with the PIN or without it."""
    for seen in (look.without_pin, look.with_pin):
        assert (seen["open_conflicts"], seen["hidden_conflict"]) == (0, False)
        assert seen["problems"] == []


@pytest.fixture
def home(tmp_path: Path) -> Home:
    drive = tmp_path / "drive"
    drive.mkdir()
    desktop, laptop = (
        new_computer(tmp_path / name, drive=drive, key_store=OWN_KEY_STORE)
        for name in ("desktop", "laptop")
    )
    return Home(drive, desktop, laptop)


def test_ordinary_days_with_two_machines(home: Home, tmp_path: Path) -> None:
    _the_first_machine(home)
    _the_second_machine(home)
    _each_edits_something_else(home)
    _both_edit_one_story_offline(home)
    _drive_is_late(home, tmp_path)
    _a_story_is_deleted_for_good(home)
    _the_disk_of_the_desktop_dies(home, tmp_path)
    _the_day_after(home)


def _turn_on(computer: Computer, name: str) -> None:
    _answer(computer.run("sync_setup", "--name", name, "--folder", str(computer.drive)))


def _the_first_machine(home: Home) -> None:
    # The app is new on both; only the desktop is used today.
    for done in _at_once(lambda: home.desktop.run("migrate"), lambda: home.laptop.run("migrate")):
        _answer(done)
    _turn_on(home.desktop, "desktop")
    home.ids = _step(home.desktop, "start", name=STORY, color=FIRST_COLOR)
    _sync(home.desktop)

    [key_file] = home.key_files()
    [key] = home.desktop.kept_keys()
    assert key.startswith("pv2-")
    assert key.strip() in key_file.read_text(encoding="utf-8")


def _the_second_machine(home: Home) -> None:
    key_files = home.key_files()
    _turn_on(home.laptop, "laptop")
    assert home.key_files() == key_files
    assert home.laptop.kept_keys() == home.desktop.kept_keys()

    _sync(home.laptop)

    looks = home.look_at_both(home.ids["picture"], step="look_everywhere")
    assert home.data["vault.entry"][home.story]["rating"] == 7
    for look in looks:  # and the proof that a look finds what a page shows
        _assert_pictures(look.without_pin, FIRST_COLOR)
        assert {STORIES_PAGE, PICTURES_PAGE, "story"} <= set(look.without_pin["naming"])
        own_pages = look.without_pin["own_pages"]
        assert own_pages["story"][0] == 200 != own_pages["unknown story"][0]


def _each_edits_something_else(home: Home) -> None:
    desktop, laptop = home.desktop, home.laptop
    one, other = home.story, home.ids["other_story"]

    def edit(on_desktop: str, on_laptop: str, *, rating: int) -> tuple[int | None, int | None]:
        """Returns the ratings that the desktop and the laptop had before their edits."""
        before = _at_once(
            lambda: _step(desktop, "rate", story=on_desktop, rating=rating),
            lambda: _step(laptop, "rate", story=on_laptop, rating=rating),
        )
        _sync(desktop, laptop, desktop)  # the desktop again, for what the laptop sent
        return before

    assert edit(one, other, rating=5) == (7, None)
    assert edit(other, one, rating=6) == (5, 5)  # each goes on from what the other machine wrote

    for look in home.look_at_both():
        _assert_settled(look)
    entries = home.data["vault.entry"]
    assert [entries[one]["rating"], entries[other]["rating"]] == [6, 6]


def _both_edit_one_story_offline(home: Home) -> None:
    desktop, laptop = home.desktop, home.laptop
    new_picture, _ = _at_once(
        lambda: _step(desktop, "mark_nsfw_and_add_picture", story=home.story, color=SECOND_COLOR),
        lambda: _step(laptop, "rate", story=home.story, rating=9),
    )
    _sync(desktop, laptop)

    pictures = (home.ids["picture"], new_picture)
    look = home.look(laptop, *pictures, step="look_everywhere")
    story = look.data["vault.entry"][home.story]
    assert (story["nsfw"], story["rating"]) == (True, 9)  # hidden at once, its own edit kept
    _assert_hidden(look.without_pin)
    assert (look.without_pin["open_conflicts"], look.without_pin["hidden_conflict"]) == (0, True)
    assert look.with_pin["open_conflicts"] == 1
    shown = {STORIES_PAGE, PICTURES_PAGE, CONFLICTS_PAGE, "story", "conflict"}
    assert shown <= set(look.with_pin["naming"])
    own_pages = look.with_pin["own_pages"]
    assert [own_pages["story"][0], own_pages["conflict"][0]] == [200, 200]
    _assert_pictures(look.with_pin, FIRST_COLOR, SECOND_COLOR)

    _step(laptop, "take_other_version", story=home.story)
    _sync(laptop, desktop)

    for look in home.look_at_both(*pictures, step="look_everywhere"):
        _assert_hidden(look.without_pin)
        _assert_settled(look)
        _assert_pictures(look.with_pin, FIRST_COLOR, SECOND_COLOR)
    story = home.data["vault.entry"][home.story]
    assert (story["nsfw"], story["rating"]) == (True, 6)  # as the desktop had it
    assert set(pictures) <= home.data["media.media"].keys()


def _drive_is_late(home: Home, tmp_path: Path) -> None:
    desktop, laptop = home.desktop, home.laptop
    for rating in (3, 4):
        _step(desktop, "rate", story=home.story, rating=rating)
        _sync(desktop)
    first = sorted((home.drive / "PV-Sync").glob("desktop-*.age"))[-2]
    not_there_yet = tmp_path / first.name
    first.rename(not_there_yet)

    _sync(laptop)

    look = home.look(laptop)
    assert _differences(home.data, look.data) == {}  # as it was the evening before
    [problem] = look.with_pin["problems"]
    number = int(first.stem.removeprefix("desktop-"))
    assert problem.startswith(f"desktop: đang chờ gói số {number} (Drive có thể chưa tải xong)")

    not_there_yet.rename(first)
    _sync(laptop)

    for look in home.look_at_both():
        _assert_settled(look)
    assert home.data["vault.entry"][home.story]["rating"] == 4


def _a_story_is_deleted_for_good(home: Home) -> None:
    deleted, its_picture = home.ids["other_story"], home.ids["other_picture"]
    assert deleted in home.data["vault.entry"]
    assert its_picture in home.data["media.media"]

    _step(home.laptop, "delete_for_good", story=deleted)
    _sync(home.laptop, home.desktop)

    home.compare()
    assert deleted not in home.data["vault.entry"]
    assert its_picture not in home.data["media.media"]


def _the_disk_of_the_desktop_dies(home: Home, tmp_path: Path) -> None:
    backup = _answer(home.desktop.run("backup_now")).split()[-1].removesuffix(".")
    _step(home.desktop, "rate", story=home.story, rating=10)
    _sync(home.desktop)
    # That push made a backup of its own, which holds the edit already. It never reached Drive, so
    # the edit can only come back from the bundle.
    backups = (home.drive / "PV-Backup").glob("desktop-*")
    newer = [file for file in backups if file.name > backup]  # a name holds the time
    assert newer
    for file in newer:
        file.rename(tmp_path / file.name)

    # A new disk: nothing of the old one is there, its key store included.
    home.desktop = desktop = new_computer(
        tmp_path / "new-desktop", drive=home.drive, key_store=OWN_KEY_STORE
    )
    folder = ("--folder", str(home.drive))
    assert backup in _answer(desktop.run("restore_backup", "--list", *folder))
    _answer(desktop.run("restore_backup", backup, "--yes", *folder))
    with desktop.app_running():
        pass
    _sync(desktop)

    look = home.look(desktop, home.ids["picture"])
    assert look.data["vault.entry"][home.story]["rating"] == 10  # the laptop does not have it yet
    _assert_pictures(look.with_pin, FIRST_COLOR)
    assert desktop.kept_keys() == home.laptop.kept_keys()
    _sync(home.laptop)
    home.compare()


def _the_day_after(home: Home) -> None:
    new_story = _step(home.desktop, "add_story", name="Truyện hôm sau")
    _sync(home.desktop, home.laptop)

    for look in home.look_at_both(home.ids["picture"], step="look_everywhere"):
        _assert_hidden(look.without_pin)
        _assert_settled(look)
    assert new_story in home.data["vault.entry"]
