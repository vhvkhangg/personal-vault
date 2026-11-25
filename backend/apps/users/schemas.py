from uuid import UUID

from ninja import Schema


class LoginIn(Schema):
    username: str
    password: str


class AccountOut(Schema):
    id: UUID
    username: str


class ErrorOut(Schema):
    detail: str
