"""Login API for the future UI (docs/modules/users.md → API)."""

from __future__ import annotations

from django.contrib.auth import authenticate, login, logout
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import ensure_csrf_cookie
from ninja import Router, Status
from ninja.errors import HttpError
from ninja.utils import check_csrf

from apps.users.schemas import AccountOut, ErrorOut, LoginIn
from apps.users.selectors import get_account

router = Router(tags=["auth"])

# One message for a wrong password and a locked login, so a lock is not revealed.
LOGIN_FAILED = "Wrong username or password."


@router.get("/csrf", auth=None, response={204: None}, summary="Set the CSRF cookie")
@ensure_csrf_cookie
def csrf(request: HttpRequest) -> HttpResponse:
    return HttpResponse(status=204)


@router.post(
    "/login", auth=None, response={200: AccountOut, 401: ErrorOut, 403: ErrorOut}, summary="Log in"
)
def login_view(request: HttpRequest, payload: LoginIn) -> Status[AccountOut | ErrorOut]:
    # Anonymous operations skip ninja's CSRF check; login still needs one.
    if check_csrf(request) is not None:
        return Status(403, ErrorOut(detail="CSRF check failed."))
    user = authenticate(request, username=payload.username, password=payload.password)
    if user is None:
        return Status(401, ErrorOut(detail=LOGIN_FAILED))
    login(request, user)
    return Status(200, AccountOut(id=user.pk, username=user.get_username()))


@router.post("/logout", response={204: None}, summary="Log out")
def logout_view(request: HttpRequest) -> Status[None]:
    logout(request)
    return Status(204, None)


@router.get("/me", response=AccountOut, summary="The logged-in account")
def me(request: HttpRequest) -> AccountOut:
    # django_auth has already required a login, and there is only one account.
    account = get_account()
    if account is None:
        raise HttpError(401, "Not logged in.")
    return AccountOut(id=account.pk, username=account.get_username())
