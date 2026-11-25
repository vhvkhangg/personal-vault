"""Custom user model, present from the first migration (ADR-0002)."""

from django.contrib.auth.models import AbstractUser
from django.db import models

from shared.ids import new_id


class User(AbstractUser):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
