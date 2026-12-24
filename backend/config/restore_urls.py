"""The addresses of the restore server (`config/wsgi_restore.py`): one page and its forms. The
usual addresses of the app lead there, so its bookmark works; every other one is a 404."""

from django.urls import path

from apps.sync import views

urlpatterns = [
    path("", views.home),
    path("admin/", views.home),
    path("khoi-phuc/", views.show, name="restore_page"),
    path("khoi-phuc/start/", views.start, name="restore_start"),
    path("khoi-phuc/answer/", views.answer, name="restore_answer"),
    path("khoi-phuc/leave/", views.leave, name="restore_leave"),
    path("khoi-phuc/folder/", views.look_folder, name="restore_folder"),
]
