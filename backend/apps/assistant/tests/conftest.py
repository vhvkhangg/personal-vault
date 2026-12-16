from collections.abc import Callable, Iterator
from sqlite3 import Connection
from threading import current_thread
from threading import enumerate as running_threads

import pytest
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.signals import connection_created
from django.test import override_settings

from apps.assistant.indexing import index_source


@pytest.fixture
def inline_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.assistant import answers
    from apps.assistant.adapters import default_embedder, default_writer

    monkeypatch.setattr(answers, "_jobs", {})
    monkeypatch.setattr(
        answers,
        "_spawn",
        lambda job: answers.run_answer(
            job,
            embedder=default_embedder(),
            writer=default_writer(),
        ),
    )


def _join_worker(name: str) -> None:
    for thread in running_threads():
        if thread.name == name:
            thread.join(timeout=15)
            assert not thread.is_alive()


def _worker_db(name: str) -> Iterator[Callable[[], None]]:
    handles: list[Connection] = []

    def capture_connection(connection: BaseDatabaseWrapper, **kwargs: object) -> None:
        if current_thread().name == name and isinstance(connection.connection, Connection):
            handles.append(connection.connection)

    connection_created.connect(capture_connection)
    try:
        yield lambda: _join_worker(name)
    finally:
        _join_worker(name)
        connection_created.disconnect(capture_connection)
        # Django keeps shared in-memory SQLite handles open after close().
        for handle in handles:
            handle.close()
        # Transactional test teardown flushes the model, but the FTS tables have
        # no model and must be cleared through the index writer.
        with override_settings(OLLAMA_URL=None):
            index_source("ideaverse", [])


@pytest.fixture
def vector_worker_db(transactional_db: None) -> Iterator[Callable[[], None]]:
    yield from _worker_db("pv-vectors")


@pytest.fixture
def answer_worker_db(transactional_db: None) -> Iterator[Callable[[], None]]:
    yield from _worker_db("pv-answer")
