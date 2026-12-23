"""Login and privacy-mode API for the future UI (docs/modules/users.md)."""

from __future__ import annotations

from django.contrib.auth import authenticate, login, logout
from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import ensure_csrf_cookie
from ninja import Router, Status
from ninja.errors import HttpError
from ninja.utils import check_csrf

from apps.users import services
from apps.users.schemas import ErrorOut, LoginIn, PrivacyStatusOut, SessionAccountOut, UnlockIn
from apps.users.selectors import get_account, privacy_mode

router = Router(tags=["auth"])

# One message for a wrong password and a locked login, so a lock is not revealed.
LOGIN_FAILED = "Sai tên đăng nhập hoặc mật khẩu."
CSRF_FAILED = "Kiểm tra bảo mật (CSRF) không thành công: tải lại trang rồi thử lại."
NOT_LOGGED_IN = "Chưa đăng nhập."


@router.get("/csrf", auth=None, response={204: None}, summary="Set the CSRF cookie")
@ensure_csrf_cookie
def csrf(request: HttpRequest) -> HttpResponse:
    return HttpResponse(status=204)


@router.post(
    "/login",
    auth=None,
    response={200: SessionAccountOut, 401: ErrorOut, 403: ErrorOut},
    summary="Log in",
)
def login_view(request: HttpRequest, payload: LoginIn) -> Status[SessionAccountOut | ErrorOut]:
    # Anonymous operations skip ninja's CSRF check; login still needs one.
    if check_csrf(request) is not None:
        return Status(403, ErrorOut(detail=CSRF_FAILED))
    user = authenticate(request, username=payload.username, password=payload.password)
    if user is None:
        return Status(401, ErrorOut(detail=LOGIN_FAILED))
    login(request, user)
    return Status(200, SessionAccountOut(id=user.pk, username=user.get_username()))


@router.post("/logout", response={204: None}, summary="Log out")
def logout_view(request: HttpRequest) -> Status[None]:
    logout(request)
    return Status(204, None)


@router.get("/me", response=SessionAccountOut, summary="The logged-in account")
def me(request: HttpRequest) -> SessionAccountOut:
    # django_auth has already required a login, and there is only one account.
    account = get_account()
    if account is None:
        raise HttpError(401, NOT_LOGGED_IN)
    return SessionAccountOut(id=account.pk, username=account.get_username())


# --- privacy mode (docs/modules/users.md → Slice 2) ----------------------------------

privacy_router = Router(tags=["privacy"])


@privacy_router.get("/status", response=PrivacyStatusOut, summary="Current privacy mode")
def privacy_status(request: HttpRequest) -> PrivacyStatusOut:
    # The session's mode, not the request's: that one follows the path. Passive: the
    # middleware never refreshes the idle timer for this path.
    return PrivacyStatusOut(mode=privacy_mode(request.session, now=services.clock.now()))


@privacy_router.post("/unlock", response={204: None, 401: ErrorOut}, summary="Enter the PIN")
def privacy_unlock(request: HttpRequest, payload: UnlockIn) -> Status[ErrorOut | None]:
    try:
        services.unlock(request.session, pin=payload.pin, now=services.clock.now())
    except services.PinRejected, services.PinNotSet:
        return Status(401, ErrorOut(detail=services.PIN_REJECTED_MESSAGE))
    return Status(204, None)


@privacy_router.post("/lock", response={204: None}, summary="Back to PUBLIC now")
def privacy_lock(request: HttpRequest) -> Status[None]:
    services.lock_now(request.session)
    return Status(204, None)
