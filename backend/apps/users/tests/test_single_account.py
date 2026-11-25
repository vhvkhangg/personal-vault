import pytest
from django.contrib.admin.sites import site
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import RequestFactory

from apps.users.models import User
from apps.users.tests.factories import make_account


@pytest.mark.django_db
def test_a_second_account_cannot_be_created() -> None:
    make_account()
    with pytest.raises(IntegrityError), transaction.atomic():
        get_user_model().objects.create_user(username="intruder", password="x-test-pw-12345")
    assert User.objects.count() == 1


@pytest.mark.django_db
def test_admin_cannot_add_or_delete_the_account() -> None:
    account = make_account()
    request = RequestFactory().get("/admin/")
    request.user = account
    user_admin = site._registry[User]
    assert user_admin.has_add_permission(request) is False
    assert user_admin.has_delete_permission(request, account) is False
    # Unticking these would lock the owner out with no way back in.
    assert {"is_active", "is_staff", "is_superuser"} <= set(
        user_admin.get_readonly_fields(request, account)
    )
