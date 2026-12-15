from dataclasses import dataclass
from pathlib import Path

from django.conf import settings

from shared.privacy import Sensitivity


@dataclass(frozen=True)
class Source:
    key: str
    label: str
    root: Path | None
    sensitivity: Sensitivity


def ideaverse() -> Source:
    return Source("ideaverse", "Ideaverse", settings.IDEAVERSE_DIR, Sensitivity.PUBLIC)
