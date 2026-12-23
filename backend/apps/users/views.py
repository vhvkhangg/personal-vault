"""Server-rendered privacy pages used with Django admin until the UI phase."""

from __future__ import annotations

from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from apps.users import services
from apps.users.forms import SetPinForm, UnlockForm
from apps.users.selectors import account_has_pin
from shared.privacy import PrivacyMode, request_mode


def _safe_next(request: HttpRequest, candidate: str | None) -> str:
    """Return to an admin page or the set-PIN page only; anything else → admin."""
    admin_index = reverse("admin:index")
    if (
        candidate
        and (candidate.startswith(admin_index) or candidate == reverse("privacy-set-pin"))
        and url_has_allowed_host_and_scheme(candidate, allowed_hosts={request.get_host()})
    ):
        return candidate
    return admin_index


@login_required
def unlock_view(request: HttpRequest) -> HttpResponse:
    if not account_has_pin():
        return redirect("privacy-set-pin")
    next_url = _safe_next(request, request.POST.get("next") or request.GET.get("next"))
    form = UnlockForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            services.unlock(request.session, pin=form.cleaned_data["pin"], now=services.clock.now())
        except services.PinNotSet:  # reset_pin ran in another terminal meanwhile
            return redirect("privacy-set-pin")
        except services.PinRejected:
            form.add_error("pin", services.PIN_REJECTED_MESSAGE)
        else:
            return redirect(next_url)
    return render(
        request,
        "users/unlock.html",
        {"form": form, "next": next_url, "hide_idle_guard": True},
    )


@login_required
def set_pin_view(request: HttpRequest) -> HttpResponse:
    mode = request_mode(request)
    if account_has_pin() and mode is not PrivacyMode.PRIVATE:
        # Changing the PIN needs the current one first (docs/modules/users.md).
        query = urlencode({"next": reverse("privacy-set-pin")})
        return redirect(f"{reverse('privacy-unlock')}?{query}")
    form = SetPinForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            services.set_pin(
                password=form.cleaned_data["password"],
                new_pin=form.cleaned_data["new_pin"],
                now=services.clock.now(),
                mode=mode,
            )
        except services.InvalidPin:
            form.add_error("new_pin", "PIN phải gồm đúng 6 chữ số và không quá dễ đoán.")
        except services.WrongPassword:
            form.add_error("password", "Mật khẩu không đúng.")
        except services.PinChangeNeedsPrivate:  # a PIN was set meanwhile
            return redirect("privacy-unlock")
        else:
            services.lock_now(request.session)  # the next page asks for the new PIN
            return redirect("privacy-unlock")
    return render(request, "users/set_pin.html", {"form": form, "hide_idle_guard": True})


@require_POST
@login_required
def lock_view(request: HttpRequest) -> HttpResponse:
    services.lock_now(request.session)
    return redirect("admin:index")  # the page it was pressed on may show an NSFW entry
