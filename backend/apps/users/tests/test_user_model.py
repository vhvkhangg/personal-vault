import pytest
from django.conf import settings
from django.contrib.auth import get_user_model


def test_auth_user_model_is_the_custom_user() -> None:
    assert settings.AUTH_USER_MODEL == "users.User"


@pytest.mark.django_db
def test_user_primary_key_is_uuid_v7() -> None:
    user = get_user_model().objects.create_user(username="someone", password="x-test-pw-1")
    assert user.pk.version == 7
