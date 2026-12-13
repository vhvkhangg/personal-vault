"""Check the runtime catalogue against the Django version installed by the lockfile."""

import gettext
import json
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import django
import pytest
from django.urls import reverse
from django.utils import translation

from tests.helpers import make_owner_client, unlock

REPO = Path(__file__).resolve().parents[2]
COMPILER = REPO / "scripts/compile_messages.py"
DJANGO = Path(django.__file__).resolve().parent
EXCLUDED_REFERENCES = ("conf/global_settings.py", "views/templates/", "tasks/")
SAME_IN_VIETNAMESE = {
    ", ": "The same comma separator is used in Vietnamese.",
    "…": "The ellipsis is language independent.",
    "%(truncated_text)s…": "The text uses the same ellipsis when truncated.",
    "IPv4": "This is a protocol name.",
    "IPv6": "This is a protocol name.",
}


def _missing_messages(
    filename: str, catalogues: tuple[str, ...]
) -> set[tuple[str | None, str, str | None]]:
    read_po = runpy.run_path(str(COMPILER))["read_po"]
    missing: set[tuple[str | None, str, str | None]] = set()
    for catalogue in catalogues:
        base = DJANGO / catalogue / "locale"
        en = read_po(base / "en/LC_MESSAGES" / filename)
        vi = {entry.key: entry for entry in read_po(base / "vi/LC_MESSAGES" / filename)}
        for entry in en:
            if not entry.msgid or (
                entry.references
                and all(ref.startswith(EXCLUDED_REFERENCES) for ref in entry.references)
            ):
                continue
            target = vi.get(entry.key)
            if (
                not target
                or target.fuzzy
                or not target.translations
                or not all(target.translations.values())
            ):
                missing.add((entry.context, entry.msgid, entry.plural))

    return missing


def test_django_catalogue_fills_every_missing_owner_message() -> None:
    missing = _missing_messages("django.po", ("contrib/admin", "conf"))
    missing.add((None, "Log out", None))
    untranslated = []
    with translation.override("vi"):
        for context, msgid, plural in missing:
            if msgid in SAME_IN_VIETNAMESE:
                continue
            if plural is not None:
                for count, english in ((1, msgid), (2, plural)):
                    translated = (
                        translation.npgettext(context, msgid, plural, count)
                        if context
                        else translation.ngettext(msgid, plural, count)
                    )
                    if translated == english:
                        untranslated.append((context, english))
            else:
                translated = (
                    translation.pgettext(context, msgid) if context else translation.gettext(msgid)
                )
                if translated == msgid:
                    untranslated.append((context, msgid))
        assert translation.gettext("Log out") == translation.gettext("Logout") == "Đăng xuất"
    assert sorted(untranslated, key=repr) == []


@pytest.mark.django_db
def test_admin_javascript_fills_every_missing_owner_message() -> None:
    client = make_owner_client()
    unlock(client)
    with translation.override("vi"):
        response = client.get(reverse("admin:jsi18n"))
    assert response.status_code == 200
    _, marker, payload = response.content.decode().partition("const newcatalog = ")
    assert marker
    catalogue, _ = json.JSONDecoder().raw_decode(payload)

    untranslated = []
    for context, msgid, plural in _missing_messages("djangojs.po", ("contrib/admin",)):
        key = f"{context}\x04{msgid}" if context else msgid
        value = catalogue.get(key)
        if plural is None:
            if not value or value == msgid:
                untranslated.append((context, msgid))
        elif (
            not isinstance(value, list) or not value or not value[0] or value[0] in (msgid, plural)
        ):
            untranslated.append((context, msgid))
    assert sorted(untranslated, key=repr) == []
    assert catalogue["Today (%(date)s)"] == "Hôm nay (%(date)s)"


def test_compiler_reads_context_plurals_fuzzy_and_c_escapes(tmp_path: Path) -> None:
    compiler = tmp_path / "scripts/compile_messages.py"
    compiler.parent.mkdir()
    shutil.copyfile(COMPILER, compiler)
    locale = tmp_path / "backend/locale/vi/LC_MESSAGES"
    locale.mkdir(parents=True)
    po = locale / "django.po"
    js = locale / "djangojs.po"
    mo = po.with_suffix(".mo")
    po.write_text(
        r"""msgid ""
msgstr ""
"Content-Type: text/plain; charset=UTF-8\n"
"Plural-Forms: nplurals=1; plural=0;\n"

msgctxt "button"
msgid "Open"
msgstr "Mở"

msgid "One entry"
msgid_plural "Many entries"
msgstr[0] "Mục"

#, fuzzy
msgid "Discard"
msgstr "Bỏ"

msgid "Empty"
msgstr ""

#, fuzzy
#~ msgid "Obsolete"
#~ msgstr "Cũ"

msgid "Quoted"
msgstr "Dòng một\n"
"\"hai\" \\ ba\t"

msgctxt "status"
msgid "One book"
msgid_plural "Many books"
msgstr[0] "Sách"
""",
        encoding="utf-8",
    )
    shutil.copyfile(po, js)
    command = [sys.executable, str(compiler)]
    subprocess.run(command, check=True, capture_output=True)
    first = mo.read_bytes()
    subprocess.run(command, check=True, capture_output=True)
    assert mo.read_bytes() == js.with_suffix(".mo").read_bytes() == first
    with mo.open("rb") as stream:
        translated = gettext.GNUTranslations(stream)
    assert translated.pgettext("button", "Open") == "Mở"
    assert translated.ngettext("One entry", "Many entries", 3) == "Mục"
    assert translated.npgettext("status", "One book", "Many books", 3) == "Sách"
    assert translated.gettext("Discard") == "Discard"
    assert translated.gettext("Empty") == "Empty"
    assert translated.gettext("Quoted") == 'Dòng một\n"hai" \\ ba\t'
    assert subprocess.run([*command, "--check"], capture_output=True).returncode == 0

    js.write_text(js.read_text(encoding="utf-8").replace("Sách", "Quyển sách"), encoding="utf-8")
    stale = subprocess.run([*command, "--check"], capture_output=True, text=True, check=False)
    assert stale.returncode == 1
    assert "djangojs.mo is stale: run uv run python scripts/compile_messages.py" in stale.stderr
    assert mo.read_bytes() == js.with_suffix(".mo").read_bytes() == first
