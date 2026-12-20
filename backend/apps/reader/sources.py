from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

from shared.privacy import Sensitivity

IDEAVERSE_KEY = "ideaverse"


@dataclass(frozen=True)
class Source:
    key: str
    label: str
    root: Path | None
    sensitivity: Sensitivity


def ideaverse() -> Source:
    return Source(IDEAVERSE_KEY, "Ideaverse", settings.IDEAVERSE_DIR, Sensitivity.PUBLIC)


def configured() -> tuple[Source, ...]:
    return (ideaverse(),)


def sensitivity_of(key: str) -> Sensitivity:
    return next(
        (source.sensitivity for source in configured() if source.key == key), Sensitivity.PRIVATE
    )


def label_of(key: str) -> str:
    return next((source.label for source in configured() if source.key == key), key)


def location_of(source_key: str, folder: str) -> str:
    return " / ".join((label_of(source_key), *filter(None, folder.split("/"))))
