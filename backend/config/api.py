"""Root of the HTTP API. Each app mounts its ninja Router here."""

from __future__ import annotations

from django.http import HttpRequest
from ninja import NinjaAPI, Schema

api = NinjaAPI(title="Personal Vault API", version="0.1.0")


class HealthOut(Schema):
    status: str


@api.get("/health", response=HealthOut, summary="Liveness check")
def health(request: HttpRequest) -> HealthOut:
    return HealthOut(status="ok")
