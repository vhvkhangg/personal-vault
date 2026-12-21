"""Local Ollama and SQLite FTS5 adapters."""

from array import array
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass
from http.client import HTTPConnection, HTTPException, HTTPResponse
from ipaddress import ip_address
from json import dumps, loads
from math import hypot, isfinite
from socket import SHUT_RDWR, socket
from sys import byteorder
from threading import Lock
from time import monotonic
from typing import Any, Protocol, Self, override
from urllib.error import HTTPError, URLError
from urllib.parse import SplitResult, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from django.conf import settings
from django.core.exceptions import EmptyResultSet
from django.db import connection
from django.db.models import QuerySet

from apps.assistant.models import Chunk
from shared.text import normalize_name

NUM_CTX = 6144
NOT_CONFIGURED = "Chưa đặt Ollama cho app này."


class OllamaError(Exception):
    pass


class OllamaNotConfigured(OllamaError):
    pass


class OllamaUnavailable(OllamaError):
    pass


class OllamaBusy(OllamaUnavailable):
    """The embedding request timed out while waiting for Ollama."""


class EmbedModelMissing(OllamaError):
    pass


class AnswerModelMissing(OllamaError):
    pass


class AnswerCancelled(OllamaError):
    pass


class OllamaFailed(OllamaError):
    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


def _loopback(url: str) -> SplitResult:
    try:
        address = urlsplit(url)
        if address.scheme == "http" and ip_address(address.hostname or "").is_loopback:
            return address
    except ValueError:
        pass
    raise OllamaUnavailable


def _local_model(model: str) -> str:
    model = model.strip()
    if model.lower().endswith(":local"):
        model = model[: -len(":local")].rstrip()
    # A separate tag makes old daemons reject the request instead of treating local as a tag.
    if ":" not in model.rpartition("/")[2]:
        model += ":latest"
    return model + ":local"


class Embedder(Protocol):
    def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]: ...


class UnconfiguredEmbedder:
    def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
        raise OllamaNotConfigured


class _NoRedirect(HTTPRedirectHandler):
    @override
    def redirect_request(
        self, req: Request, fp: object, code: int, msg: str, headers: object, newurl: str
    ) -> None:
        return None


class _EmbedResponse(Protocol):
    status: int

    def read(self) -> bytes: ...
    def __enter__(self) -> Self: ...
    def __exit__(self, *args: object) -> None: ...


class _EmbedOpener(Protocol):
    def open(self, request: Request, *, timeout: float) -> _EmbedResponse: ...


class OllamaEmbedder:
    def __init__(
        self,
        url: str,
        model: str,
        *,
        options: Mapping[str, object] | None = None,
        opener: _EmbedOpener | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.model = model
        self.options = dict(options) if options is not None else None
        # Keep vault text on the configured local connection, including on HTTP errors.
        self._opener = build_opener(ProxyHandler({}), _NoRedirect()) if opener is None else opener

    def _post_embed(self, body: dict[str, object], *, timeout: float) -> bytes:
        _loopback(self.url)
        request = Request(  # noqa: S310 - only HTTP to a loopback IP, without proxies or redirects
            self.url + "/api/embed",
            data=dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=timeout) as response:
                if response.status != 200:
                    raise OllamaFailed(response.status)
                return response.read()
        except HTTPError as error:
            error.close()
            if error.code == 404:
                raise EmbedModelMissing from None
            raise OllamaFailed(error.code) from None
        except TimeoutError:
            raise OllamaBusy from None
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise OllamaBusy from None
            raise OllamaUnavailable from None
        except OSError:
            raise OllamaUnavailable from None
        except HTTPException:
            raise OllamaFailed(0) from None

    def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
        body: dict[str, object] = {
            "model": _local_model(self.model),
            "input": texts,
            "truncate": True,
        }
        if self.options is not None:
            body["options"] = self.options
        raw = self._post_embed(body, timeout=timeout)
        try:
            return _read_embeddings(raw, count=len(texts))
        except ValueError, OverflowError, RecursionError:
            raise OllamaFailed(0) from None

    def unload(self, *, timeout: float) -> None:
        self._post_embed(
            {"model": _local_model(self.model), "input": [], "keep_alive": 0},
            timeout=timeout,
        )


def _read_embeddings(raw: bytes, *, count: int) -> list[list[float]]:
    reply = loads(raw)
    vectors = reply.get("embeddings") if isinstance(reply, dict) else None
    if not isinstance(vectors, list) or len(vectors) != count:
        raise ValueError
    result: list[list[float]] = []
    width = 0
    for vector in vectors:
        if not isinstance(vector, list) or not vector or (width and width != len(vector)):
            raise ValueError
        if any(type(value) not in (int, float) for value in vector):
            raise ValueError
        values = [float(value) for value in vector]
        if not isfinite(length := hypot(*values)) or length == 0:
            raise ValueError
        result.append(values)
        width = len(values)
    return result


def default_embedder() -> Embedder:
    if settings.OLLAMA_URL is None:
        return UnconfiguredEmbedder()
    return OllamaEmbedder(settings.OLLAMA_URL, settings.EMBED_MODEL)


def query_embedder() -> Embedder:
    if settings.OLLAMA_URL is None:
        return UnconfiguredEmbedder()
    return OllamaEmbedder(settings.OLLAMA_URL, settings.EMBED_MODEL, options={"num_gpu": 0})


def unload_embed_model(*, timeout: float = 10) -> None:
    if settings.OLLAMA_URL is None:
        return
    OllamaEmbedder(settings.OLLAMA_URL, settings.EMBED_MODEL).unload(timeout=timeout)


@dataclass(frozen=True)
class ChatMessage:
    role: str
    content: str


@dataclass(frozen=True)
class WriteStats:
    prompt_tokens: int
    answer_tokens: int


class Cancel:
    def __init__(self, timeout: float = 15 * 60) -> None:
        self._deadline = monotonic() + timeout
        self._lock = Lock()
        self._socket: socket | None = None
        self._cancelled = False

    def seconds_left(self) -> float:
        return max(0, self._deadline - monotonic())

    def check(self) -> None:
        with self._lock:
            if self._cancelled or self.seconds_left() == 0:
                raise AnswerCancelled

    def attach(self, connection: socket | None) -> None:
        with self._lock:
            if self._cancelled:
                raise AnswerCancelled
            self._socket = connection

    def detach(self) -> None:
        with self._lock:
            self._socket = None

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            if self._socket is not None:
                # The worker may have just closed the connection.
                with suppress(OSError):
                    self._socket.shutdown(SHUT_RDWR)


class AnswerWriter(Protocol):
    def write(
        self, messages: list[ChatMessage], *, on_text: Callable[[str], None], cancel: Cancel
    ) -> WriteStats: ...


class UnconfiguredWriter:
    def write(
        self, messages: list[ChatMessage], *, on_text: Callable[[str], None], cancel: Cancel
    ) -> WriteStats:
        raise OllamaNotConfigured


def _read_chat(
    response: HTTPResponse, *, on_text: Callable[[str], None], cancel: Cancel
) -> WriteStats:
    if response.status == 404:
        raise AnswerModelMissing
    if response.status != 200:
        raise OllamaFailed(response.status)
    for line in response:
        cancel.check()
        reply = loads(line)
        if not isinstance(reply, dict) or "error" in reply:
            raise OllamaFailed(0)
        message = reply.get("message", {})
        content = message.get("content", "") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise OllamaFailed(0)
        if content:
            on_text(content)
        if reply.get("done") is True:
            prompt = reply.get("prompt_eval_count", 0)
            answer = reply.get("eval_count", 0)
            if type(prompt) is not int or type(answer) is not int or min(prompt, answer) < 0:
                raise OllamaFailed(0)
            return WriteStats(prompt, answer)
    cancel.check()
    raise OllamaFailed(0)


class OllamaWriter:
    """Pattern: Adapter — send chat only to the configured loopback IP."""

    def __init__(self, url: str, model: str) -> None:
        self.url = url.rstrip("/")
        self.model = model

    def write(
        self, messages: list[ChatMessage], *, on_text: Callable[[str], None], cancel: Cancel
    ) -> WriteStats:
        cancel.check()
        address = _loopback(self.url)
        try:
            port = address.port
        except ValueError:
            raise OllamaUnavailable from None
        chat = HTTPConnection(
            address.hostname or "", port if port is not None else 80, timeout=cancel.seconds_left()
        )
        try:
            chat.connect()
            cancel.attach(chat.sock)
            chat.request(
                "POST",
                address.path + "/api/chat",
                body=dumps(
                    {
                        "model": _local_model(self.model),
                        "messages": [asdict(message) for message in messages],
                        "stream": True,
                        "think": False,
                        "options": {"temperature": 0.2, "num_ctx": NUM_CTX, "num_predict": 1024},
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with chat.getresponse() as response:
                return _read_chat(response, on_text=on_text, cancel=cancel)
        except OSError:
            cancel.check()
            raise OllamaUnavailable from None
        except HTTPException, ValueError, RecursionError:
            cancel.check()
            raise OllamaFailed(0) from None
        finally:
            cancel.detach()
            chat.close()


def default_writer() -> AnswerWriter:
    if settings.OLLAMA_URL is None:
        return UnconfiguredWriter()
    return OllamaWriter(settings.OLLAMA_URL, settings.ANSWER_MODEL)


def pack(vector: Sequence[float]) -> bytes:
    values = array("f", vector)
    if byteorder != "little":
        values.byteswap()
    return values.tobytes()


def unpack(raw: bytes | memoryview[int]) -> array[float]:
    values = array("f")
    values.frombytes(bytes(raw))
    if byteorder != "little":
        values.byteswap()
    return values


def delete_rows(numbers: Iterable[int]) -> None:
    params = [(number,) for number in numbers]
    if not params:
        return
    with connection.cursor() as cursor:
        cursor.executemany("DELETE FROM assistant_words_all WHERE rowid = %s", params)
        cursor.executemany("DELETE FROM assistant_words_public WHERE rowid = %s", params)


def write_rows(chunk: Chunk, *, public: bool) -> None:
    delete_rows((chunk.number,))
    params: list[int | str] = [
        chunk.number,
        *(normalize_name(value) for value in (chunk.title, chunk.path, chunk.body)),
    ]
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO assistant_words_all (rowid, title, path, body) VALUES (%s, %s, %s, %s)",
            params,
        )
        if public:
            cursor.execute(
                "INSERT INTO assistant_words_public (rowid, title, path, body) "
                "VALUES (%s, %s, %s, %s)",
                params,
            )


_ALL = "assistant_words_all"
_PUBLIC = "assistant_words_public"
_VISIBLE = "assistant_words_visible"
_MATCH = (
    "SELECT rowid FROM {table} WHERE {table} MATCH %s AND rowid IN ({visible}) "
    "ORDER BY bm25({table}, 5.0, 2.0, 1.0), rowid LIMIT 50"
)
_STALE_PUBLIC = "SELECT 1 FROM assistant_words_public WHERE rowid NOT IN ({visible}) LIMIT 1"
_COPY_VISIBLE = (
    "INSERT INTO temp.assistant_words_visible (rowid, title, path, body) "
    "SELECT rowid, title, path, body FROM assistant_words_public WHERE rowid IN ({visible})"
)


def _ranked(query: str, *, table: str, visible: str, params: tuple[Any, ...]) -> list[int]:
    expression = " OR ".join('"' + token.replace('"', '""') + '"' for token in query.split())
    sql = _MATCH.format(table=table, visible=visible)
    with connection.cursor() as cursor:
        cursor.execute(sql, (expression, *params))
        return [int(number) for (number,) in cursor.fetchall()]


def words_match(
    query: str, *, public: bool, visible: QuerySet[Chunk], ranked: QuerySet[Chunk]
) -> list[int]:
    """Rank within the visible corpus. Call from the search's read snapshot."""
    try:
        ranked_sql, rank_params = ranked.order_by().values("number").query.sql_with_params()
    except EmptyResultSet:
        return []
    if not public:
        return _ranked(query, table=_ALL, visible=ranked_sql, params=rank_params)

    visible_sql, params = visible.order_by().values("number").query.sql_with_params()
    with connection.cursor() as cursor:
        # A source can become hidden before the next scan. Filtering matches alone
        # would still let its stale rows influence BM25's corpus-wide statistics.
        cursor.execute(_STALE_PUBLIC.format(visible=visible_sql), params)
        if cursor.fetchone() is None:
            return _ranked(query, table=_PUBLIC, visible=ranked_sql, params=rank_params)
        cursor.execute(
            "CREATE VIRTUAL TABLE temp.assistant_words_visible USING fts5("
            "title, path, body, tokenize='unicode61 remove_diacritics 0')"
        )
        try:
            cursor.execute(_COPY_VISIBLE.format(visible=visible_sql), params)
            return _ranked(query, table=_VISIBLE, visible=ranked_sql, params=rank_params)
        finally:
            cursor.execute("DROP TABLE temp.assistant_words_visible")
