from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

IDEAVERSE_KEY = "ideaverse"


@dataclass(frozen=True)
class Source:
    key: str
    label: str
    root: Path | None


def ideaverse() -> Source:
    return Source(IDEAVERSE_KEY, "Ideaverse", settings.IDEAVERSE_DIR)


def configured() -> tuple[Source, ...]:
    return (ideaverse(),)


def label_of(key: str) -> str:
    return next((source.label for source in configured() if source.key == key), key)


def location_of(source_key: str, folder: str) -> str:
    return " / ".join((label_of(source_key), *filter(None, folder.split("/"))))
