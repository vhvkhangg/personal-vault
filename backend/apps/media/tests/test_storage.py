import struct
import tempfile
from datetime import datetime
from importlib import import_module
from io import BytesIO
from pathlib import Path
from typing import Any
from zlib import crc32

import pytest
from PIL import Image

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters, errors, services
from apps.media.tests.factories import T0, TEST_PASSPHRASE, picture_bytes, private_picture, upload
from apps.sync import services as sync
from apps.sync.models import Machine
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE


@pytest.mark.parametrize(
    ("format", "content_type"),
    [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp"), ("GIF", "image/gif")],
)
def test_inspects_supported_image_content(format: str, content_type: str) -> None:
    facts = adapters.inspect(picture_bytes(format, size=(19, 27)))
    assert (facts.content_type, facts.width, facts.height) == (content_type, 19, 27)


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


def test_key_cipher_round_trip_and_wrong_identity() -> None:
    cipher = adapters.X25519Cipher()
    identity = cipher.new_identity()
    sealed = cipher.encrypt(b"synthetic image", identity=identity)
    assert b"synthetic image" not in sealed
    assert cipher.decrypt(sealed, identity=identity) == b"synthetic image"
    with pytest.raises(errors.MediaCannotOpen):
        cipher.decrypt(sealed, identity=cipher.new_identity())


@pytest.mark.django_db
def test_sealed_paths_and_picture_round_trip(drive: Path) -> None:
    entry = make_fiction("Synthetic CANARY-PRIVATE storage entry", nsfw=True)
    data = private_picture()
    instant = datetime.fromisoformat("2027-01-01T06:00:00+07:00")
    [row] = services.add_media(
        entry.pk, mode=PRIVATE, files=[upload(data=data)], private=True, now=instant
    )
    original = drive / f"2026-12/{row.pk}.age"
    small = drive / f"2026-12/{row.pk}.small.age"
    assert original.read_bytes().startswith(b"age-encryption.org/v1")
    assert small.read_bytes().startswith(b"age-encryption.org/v1")
    assert data not in original.read_bytes()
    assert b"CANARY-PRIVATE" not in original.read_bytes()
    assert (drive / f"keys/{sync.machine_key_id()}.age").is_file()
    assert services.read_picture(row.pk, mode=PRIVATE, small=False).data == data
    thumb = services.read_picture(row.pk, mode=PRIVATE, small=True)
    assert thumb.content_type == "image/webp"
    assert thumb.data.startswith(b"RIFF")


@pytest.mark.django_db
def test_machine_key_is_reused_and_other_machine_can_read_its_images(drive: Path) -> None:
    entry = make_fiction("Synthetic entry across machines")
    [first] = services.add_media(entry.pk, mode=PRIVATE, files=[upload()], private=False, now=T0)
    first_key = drive / services.key_path(first.key)
    initial = first_key.read_bytes(), first_key.stat().st_mtime_ns
    services._identities.clear()
    [second] = services.add_media(
        entry.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=True, now=T0
    )
    assert first.key == second.key
    assert (first_key.read_bytes(), first_key.stat().st_mtime_ns) == initial
    assert len(list(first_key.parent.iterdir())) == 1
    Machine.objects.all().delete()
    sync.set_machine_name("desktop")
    services._identities.clear()
    [other] = services.add_media(
        entry.pk,
        mode=PRIVATE,
        files=[upload(data=picture_bytes(color="blue"))],
        private=False,
        now=T0,
    )
    assert other.key != first.key
    assert services.read_picture(second.pk, mode=PRIVATE, small=False).data == private_picture()
    assert len(list(first_key.parent.iterdir())) == 2


@pytest.mark.django_db
def test_missing_and_wrong_key_have_fixed_messages(drive: Path) -> None:
    entry = make_fiction("Synthetic unavailable picture")
    [row] = services.add_media(entry.pk, mode=PRIVATE, files=[upload()], private=False, now=T0)
    sync.set_passphrase("different synthetic passphrase")
    services._identities.clear()
    with pytest.raises(errors.MediaCannotOpen):
        services.read_picture(row.pk, mode=PRIVATE, small=False)
    sync.set_passphrase(TEST_PASSPHRASE)
    (drive / services.key_path(row.key)).unlink()
    with pytest.raises(errors.MediaFileMissing):
        services.read_picture(row.pk, mode=PRIVATE, small=False)
    assert services.picture_problem(row) == errors.MediaFileMissing.public_message


@pytest.mark.django_db
def test_original_ciphertext_for_another_image_is_refused(drive: Path) -> None:
    entry = make_fiction("Synthetic image with wrong Drive file")
    [public] = services.add_media(entry.pk, mode=PRIVATE, files=[upload()], private=False, now=T0)
    [private] = services.add_media(
        entry.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=True, now=T0
    )
    (drive / services.original_path(public)).write_bytes(
        (drive / services.original_path(private)).read_bytes()
    )
    with pytest.raises(errors.MediaCannotOpen):
        services.read_picture(public.pk, mode=PrivacyMode.PUBLIC, small=False)


@pytest.mark.django_db
def test_viewing_and_adding_need_a_configured_machine(drive: Path) -> None:
    entry = make_fiction("Synthetic unset machine")
    [row] = services.add_media(entry.pk, mode=PRIVATE, files=[upload()], private=False, now=T0)
    Machine.objects.all().delete()
    with pytest.raises(sync.NotSetUp):
        services.add_media(
            entry.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=True, now=T0
        )
    assert services.picture_problem(row) == sync.NotSetUp.public_message


@pytest.mark.django_db
def test_http_upload_keeps_the_system_temporary_directory_empty(
    drive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.helpers import make_owner_client, unlock

    spool = tmp_path / "plain-temp"
    spool.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(spool))
    with pytest.MonkeyPatch.context() as patches:

        def forbidden(*args: Any, **kwargs: Any) -> None:
            pytest.fail("an upload attempted to open a plaintext temporary file")

        patches.setattr(tempfile, "NamedTemporaryFile", forbidden)
        client = make_owner_client()
        unlock(client)
        entry = make_fiction("Synthetic upload with no temp file")
        response = client.post(
            "/api/media",
            {
                "entry": entry.pk,
                "files": upload(data=private_picture().ljust(3 * 1024**2, b"\x00")),
            },
        )
    assert response.status_code == 201
    assert not list(spool.iterdir())


def test_waitress_buffers_neither_uploads_nor_images_in_temporary_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = (Path(__file__).resolve().parents[4] / "scripts/start.cmd").read_text(encoding="utf-8")
    launch = next(line for line in start.splitlines() if "waitress-serve" in line)
    options = {
        name.replace("-", "_"): int(value)
        for flag in launch.split()
        if flag.startswith(("--inbuf-overflow=", "--outbuf-overflow=", "--max-request-body-size="))
        for name, value in [flag.removeprefix("--").split("=")]
    }
    settings = import_module("waitress.adjustments").Adjustments(**options)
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
