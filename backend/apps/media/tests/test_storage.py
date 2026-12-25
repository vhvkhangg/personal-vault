import struct
import tempfile
from datetime import datetime
from importlib import import_module
from io import BytesIO
from pathlib import Path
from typing import Any
from zlib import crc32

import pytest
from django.core.files.uploadhandler import TemporaryFileUploadHandler
from django.views.debug import ExceptionReporter
from PIL import Image

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters, errors, services
from apps.media.tests.factories import (
    T0,
    TEST_KEY,
    drop_copies,
    mpo_picture,
    picture_bytes,
    private_picture,
    upload,
)
from apps.sync import adapters as sync_adapters
from apps.sync import keys as sync_keys
from apps.sync import services as sync
from apps.sync.models import Machine
from apps.sync.tests.fakes import files_under, key_at
from shared import sealing
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE


@pytest.mark.parametrize(
    ("format", "content_type"),
    [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp"), ("GIF", "image/gif")],
)
def test_inspects_supported_image_content(format: str, content_type: str) -> None:
    facts = adapters.inspect(picture_bytes(format, size=(19, 27)))
    assert (facts.content_type, facts.width, facts.height) == (content_type, 19, 27)


def test_inspects_multiframe_jpeg_as_jpeg() -> None:
    image = adapters.inspect(mpo_picture())
    assert (image.content_type, image.width, image.height) == ("image/jpeg", 24, 18)


@pytest.mark.django_db
def test_add_media_preserves_multiframe_jpeg_and_creates_a_thumbnail(drive: Path) -> None:
    entry = make_fiction("Synthetic multiframe JPEG")
    data = mpo_picture()
    [row] = services.add_media(
        entry.pk, mode=PRIVATE, files=[upload("camera.jpg", data=data)], now=T0
    )
    original = services.read_picture(row.pk, mode=PRIVATE, small=False)
    assert (original.data, original.content_type) == (data, "image/jpeg")
    assert services.read_picture(row.pk, mode=PRIVATE, small=True).content_type == "image/webp"


@pytest.mark.parametrize(
    "data",
    [
        b"%PDF-1.7",
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",
        b"fake jpg",
        b"\x00\x00\x00\x18ftypheic",
    ],
)
def test_unsupported_content_is_not_a_picture(data: bytes) -> None:
    with pytest.raises(errors.NotAPicture):
        adapters.inspect(data)


def test_truncated_jpeg_is_damaged() -> None:
    with pytest.raises(errors.DamagedPicture):
        adapters.inspect(picture_bytes("JPEG")[:-10])


@pytest.mark.parametrize("pixels", [64_000_001, 100_000_000, 200_000_000])
def test_pixel_limit_is_enforced_before_decode_without_emitting_warning(pixels: int) -> None:
    original = picture_bytes()
    header = b"IHDR" + struct.pack(">II", pixels, 1) + original[24:29]
    oversized = original[:12] + header + struct.pack(">I", crc32(header)) + original[33:]
    with pytest.raises(errors.TooManyPixels):
        adapters.inspect(oversized)


def test_small_picture_is_upright_webp_with_longest_side_480() -> None:
    exif = Image.Exif()
    exif[274] = 6
    result = adapters.small_picture(picture_bytes("JPEG", size=(1200, 1800), exif=exif))
    with Image.open(BytesIO(result)) as image:
        assert (image.format, image.size) == ("WEBP", (480, 320))
        assert image.getexif().get(274) is None


def test_small_picture_returns_first_gif_frame_without_enlarging() -> None:
    original = BytesIO()
    size = (20, 10)
    with Image.new("RGB", size, "red") as first, Image.new("RGB", size, "blue") as second:
        first.save(original, format="GIF", save_all=True, append_images=[second], duration=100)
    with Image.open(BytesIO(adapters.small_picture(original.getvalue()))) as image:
        assert image.size == size
        with pytest.raises(EOFError):
            image.seek(1)
        pixel = image.getpixel((5, 5))
        assert isinstance(pixel, tuple)
        assert pixel[0] > 200


@pytest.mark.django_db
def test_sealed_paths_and_picture_round_trip(drive: Path) -> None:
    entry = make_fiction("Synthetic CANARY-PRIVATE storage entry", nsfw=True)
    data = private_picture()
    instant = datetime.fromisoformat("2027-01-01T06:00:00+07:00")
    [row] = services.add_media(entry.pk, mode=PRIVATE, files=[upload(data=data)], now=instant)
    original = drive / f"2026-12/{row.pk}.age"
    small = drive / f"2026-12/{row.pk}.small.age"
    assert original.read_bytes().startswith(b"age-encryption.org/v1")
    assert small.read_bytes().startswith(b"age-encryption.org/v1")
    assert data not in original.read_bytes()
    assert b"CANARY-PRIVATE" not in original.read_bytes()
    assert services.read_picture(row.pk, mode=PRIVATE, small=False).data == data
    thumb = services.read_picture(row.pk, mode=PRIVATE, small=True)
    assert thumb.content_type == "image/webp"
    assert thumb.data.startswith(b"RIFF")


OTHER_KEY = key_at(5)


def _use_only_key(drive: Path, key: str) -> None:
    """Replace the machine's key and drop key files so `load_keys` sees only `key`."""
    for path in drive.parent.glob("PV-Chia-khoa*.txt"):
        path.unlink()
    sync_adapters.keys.set(key)


@pytest.mark.django_db
@pytest.mark.parametrize("is_kept", [True, False])
def test_a_picture_with_a_wrong_key_opens_once_its_key_file_is_there(
    drive: Path, is_kept: bool
) -> None:
    entry = make_fiction("Synthetic unavailable picture")
    [row] = services.add_media(entry.pk, mode=PRIVATE, files=[upload()], now=T0)
    if not is_kept:
        drop_copies()
    _use_only_key(drive, OTHER_KEY)
    with pytest.raises(errors.MediaCannotOpen):
        services.read_picture(row.pk, mode=PRIVATE, small=False)
    assert services.picture_problem(row) == errors.MediaCannotOpen.public_message

    sync_adapters.write_key_file(drive.parent, TEST_KEY)
    assert services.read_picture(row.pk, mode=PRIVATE, small=False).data == picture_bytes()
    assert services.picture_problem(row) is None


@pytest.mark.django_db
@pytest.mark.parametrize("fails", ["ring", "key files"])
def test_an_error_while_a_picture_is_opened_reports_no_key(
    drive: Path, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    entry = make_fiction("Synthetic picture")
    [row] = services.add_media(entry.pk, mode=PRIVATE, files=[upload()], now=T0)
    (drive / services.small_path(row)).write_bytes(b"synthetic damaged picture")
    drop_copies()

    def fail(*args: object) -> None:
        raise RuntimeError("synthetic failure")

    if fails == "ring":
        monkeypatch.setattr(sealing, "decrypt", fail)
    else:
        monkeypatch.setattr(sync_adapters, "read_key_files", fail)
    with pytest.raises(RuntimeError, match="synthetic failure") as caught:
        services.read_picture(row.pk, mode=PRIVATE, small=True)
    report = ExceptionReporter(None, caught.type, caught.value, caught.tb)
    page = report.get_traceback_html()
    assert "open_secret" in page
    assert sync_keys.identity_of(TEST_KEY) not in page


@pytest.mark.django_db
def test_an_error_while_a_picture_is_sealed_reports_no_key_and_no_picture(
    drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object) -> None:
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(sealing, "encrypt", fail)
    entry = make_fiction("Synthetic picture")
    with pytest.raises(RuntimeError, match="synthetic failure") as caught:
        services.add_media(entry.pk, mode=PRIVATE, files=[upload(data=private_picture())], now=T0)
    # Without this test's own frame, whose lines name the marker.
    report = ExceptionReporter(None, caught.type, caught.value, caught.tb.tb_next)
    page = report.get_traceback_html()
    assert "seal_secret" in page
    assert sync_keys.identity_of(TEST_KEY) not in page
    assert "CANARY-PRIVATE" not in page
    assert "RIFF" not in page  # the small picture


@pytest.mark.django_db
def test_an_upload_writes_two_files_sealed_with_the_sync_key_and_nothing_else(drive: Path) -> None:
    [row] = services.add_media(
        make_fiction("Synthetic entry").pk, mode=PRIVATE, files=[upload()], now=T0
    )
    key_file = sync_keys.key_file_name(TEST_KEY)
    paths = [f"PV-Media/{services.original_path(row)}", f"PV-Media/{services.small_path(row)}"]
    assert files_under(drive.parent) == sorted(str(Path(name)) for name in (key_file, *paths))
    original, small = (sync.open_secret((drive.parent / path).read_bytes()) for path in paths)
    assert original == picture_bytes()
    assert small == adapters.small_picture(original)


@pytest.mark.django_db
@pytest.mark.parametrize("where", ["ring", "key file"])
def test_a_picture_sealed_with_an_older_key_opens_after_a_newer_one(
    drive: Path, where: str
) -> None:
    [row] = services.add_media(
        make_fiction("Synthetic entry").pk, mode=PRIVATE, files=[upload()], now=T0
    )
    drop_copies()
    if where == "ring":
        _use_only_key(drive, sync_keys.ring_text([TEST_KEY, OTHER_KEY]))
    else:
        sync_adapters.keys.set(OTHER_KEY)
    assert services.read_picture(row.pk, mode=PRIVATE, small=False).data == picture_bytes()


@pytest.mark.django_db
def test_original_ciphertext_for_another_image_is_refused(drive: Path) -> None:
    entry = make_fiction("Synthetic image with wrong Drive file")
    hidden = make_fiction("Synthetic CANARY-PRIVATE image in its place", nsfw=True)
    [public] = services.add_media(entry.pk, mode=PRIVATE, files=[upload()], now=T0)
    [private] = services.add_media(
        hidden.pk, mode=PRIVATE, files=[upload(data=private_picture())], now=T0
    )
    (drive / services.original_path(public)).write_bytes(
        (drive / services.original_path(private)).read_bytes()
    )
    drop_copies()
    with pytest.raises(errors.MediaCannotOpen):
        services.read_picture(public.pk, mode=PrivacyMode.PUBLIC, small=False)


@pytest.mark.django_db
def test_viewing_and_adding_need_a_configured_machine(drive: Path) -> None:
    entry = make_fiction("Synthetic unset machine")
    [row] = services.add_media(entry.pk, mode=PRIVATE, files=[upload()], now=T0)
    Machine.objects.all().delete()
    with pytest.raises(sync.NotSetUp):
        services.add_media(entry.pk, mode=PRIVATE, files=[upload(data=private_picture())], now=T0)
    assert services.picture_problem(row) == sync.NotSetUp.public_message


@pytest.mark.django_db
def test_http_upload_keeps_the_system_temporary_directory_empty(
    drive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: Any
) -> None:
    from tests.helpers import make_owner_client, unlock

    assert settings.FILE_UPLOAD_MAX_MEMORY_SIZE >= services.MAX_UPLOAD_SIZE
    assert settings.FILE_UPLOAD_HANDLERS == [
        "django.core.files.uploadhandler.MemoryFileUploadHandler"
    ]
    spool = tmp_path / "plain-temp"
    spool.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(spool))
    client = make_owner_client()
    unlock(client)
    entry = make_fiction("Synthetic upload with no temp file")
    with pytest.MonkeyPatch.context() as patches:

        def forbidden(*args: Any, **kwargs: Any) -> None:
            pytest.fail("an upload attempted to open a plaintext temporary file")

        patches.setattr(TemporaryFileUploadHandler, "new_file", forbidden)
        patches.setattr(tempfile, "mkstemp", forbidden)
        response = client.post(
            "/api/media",
            {
                "entry": entry.pk,
                "files": upload(data=private_picture().ljust(3 * 1024**2, b"\x00")),
            },
        )
    assert response.status_code == 201
    assert not list(spool.iterdir())


def _waitress_settings(application: str) -> Any:
    """As `scripts/start.cmd` gives them to the server of that application."""
    start = (Path(__file__).resolve().parents[4] / "scripts/start.cmd").read_text(encoding="utf-8")
    [launch] = [
        line
        for line in start.splitlines()
        if "waitress-serve" in line and line.endswith(f" {application}")
    ]
    options = {
        name.replace("-", "_"): int(value)
        for flag in launch.split()
        if flag.startswith(("--inbuf-overflow=", "--outbuf-overflow=", "--max-request-body-size="))
        for name, value in [flag.removeprefix("--").split("=")]
    }
    return import_module("waitress.adjustments").Adjustments(**options)


@pytest.mark.parametrize("is_chunked", [False, True])
def test_the_restore_server_refuses_an_upload_before_it_reaches_a_temporary_file(
    monkeypatch: pytest.MonkeyPatch, is_chunked: bool
) -> None:
    """A tab of the app that is still open may send pictures to the server on its address."""
    settings = _waitress_settings("config.wsgi_restore:application")

    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Waitress attempted to spool plaintext image bytes")

    monkeypatch.setattr(tempfile, "TemporaryFile", forbidden)
    parser = import_module("waitress.parser").HTTPRequestParser(settings)
    data = picture_bytes().ljust(2 * 1024**2, b"\x00")
    length = "Transfer-Encoding: chunked" if is_chunked else f"Content-Length: {len(data)}"
    body = b"%x\r\n%s\r\n0\r\n\r\n" % (len(data), data) if is_chunked else data
    try:
        parser.received(f"POST /api/media HTTP/1.1\r\nHost: localhost\r\n{length}\r\n\r\n".encode())
        for offset in range(0, len(body), settings.recv_bytes):
            if parser.completed:  # the server answers and reads no more
                break
            parser.received(body[offset : offset + settings.recv_bytes])
        assert parser.error is not None
        assert parser.error.code == 413
    finally:
        parser.close()
    assert settings.max_request_body_size + settings.recv_bytes < settings.inbuf_overflow


def test_waitress_buffers_neither_uploads_nor_images_in_temporary_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _waitress_settings("config.wsgi:application")
    assert settings.inbuf_overflow > settings.max_request_body_size > services.MAX_UPLOAD_SIZE
    assert settings.outbuf_overflow > services.MAX_FILE_SIZE

    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Waitress attempted to spool plaintext image bytes")

    monkeypatch.setattr(tempfile, "TemporaryFile", forbidden)
    parser = import_module("waitress.parser").HTTPRequestParser(settings)
    output = import_module("waitress.buffers").OverflowableBuffer(settings.outbuf_overflow)
    data = picture_bytes().ljust(2 * 1024**2, b"\x00")
    headers = f"POST /api/media HTTP/1.1\r\nHost: localhost\r\nContent-Length: {len(data)}\r\n\r\n"
    try:
        parser.received(headers.encode())
        for offset in range(0, len(data), settings.recv_bytes):
            parser.received(data[offset : offset + settings.recv_bytes])
        assert parser.get_body_stream().read() == data
        output.append(data)
        assert output.get() == data
    finally:
        output.close()
        parser.close()
