from uuid import UUID

from ninja import Schema

from shared.privacy import PrivacyMode


class LoginIn(Schema):
    username: str
    password: str


class SessionAccountOut(Schema):
    id: UUID
    username: str


class ErrorOut(Schema):
    detail: str


class UnlockIn(Schema):
    pin: str


class PrivacyStatusOut(Schema):
    mode: PrivacyMode
