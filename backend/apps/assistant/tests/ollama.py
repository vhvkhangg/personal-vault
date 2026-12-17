from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps, loads
from threading import Event, Thread
from typing import TypedDict

type Endpoint = tuple[str, list[tuple[str, object]]]


class _ChatRequest(TypedDict):
    model: str
    messages: list[dict[str, str]]


def _sample_vectors(texts: list[str]) -> list[list[float]]:
    return [[3.0, 4.0] for _ in texts]


@contextmanager
def ollama_stub(
    embed: Callable[[list[str]], list[list[float]]] = _sample_vectors,
    *,
    chat_ready: Event | None = None,
) -> Iterator[Endpoint]:
    requests: list[tuple[str, object]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body))
            model = body["model"].removesuffix(":local").removesuffix(":latest")
            status = {"missing": 404, "server": 500, "redirect": 307}.get(model, 200)
            self.send_response(status)
            if status == 307:
                self.send_header("Location", "/do-not-follow")
            self.end_headers()
            if self.path.endswith("/api/chat"):
                if status == 200:
                    self.stream_chat(body, model=model)
                return
            outputs = {
                "bad_json": b"{",
                "count": b'{"embeddings": []}',
                "ragged": b'{"embeddings": [[1], [2, 3]]}',
                "zero": b'{"embeddings": [[0, 0], [0, 0]]}',
                "strings": b'{"embeddings": [["invalid"], ["invalid"]]}',
            }
            if model in outputs:
                self.wfile.write(outputs[model])
            elif status == 200:
                self.wfile.write(dumps({"embeddings": embed(body["input"])}).encode())

        def stream_chat(self, body: _ChatRequest, *, model: str) -> None:
            def line(payload: dict[str, object]) -> None:
                self.wfile.write(dumps(payload).encode() + b"\n")

            def content(text: str) -> None:
                line({"message": {"content": text}, "done": False})

            match model:
                case "silent" | "partial":
                    if model == "partial":
                        content("Text so far [1]")
                    if chat_ready is not None:
                        chat_ready.set()
                    self.connection.settimeout(5)
                    self.rfile.read(1)
                    return
                case "midstream":
                    content("Text so far [1]")
                    line({"error": "synthetic model failure"})
                    return
                case "bad_json":
                    self.wfile.write(b"{\n")
                    return
                case "bad_shape":
                    line({"message": {"content": ["invalid"]}, "done": False})
                    return
                case "truncated":
                    content("Received without a done marker")
                    return
                case "cite":
                    content("<think>x</think><b>Answer</b> [1]\nAnother [1, 99].")
                case _:
                    user_message = next(
                        message["content"]
                        for message in body["messages"]
                        if message["role"] == "user"
                    )
                    for index in range(3):
                        content(
                            user_message[
                                len(user_message) * index // 3 : len(user_message)
                                * (index + 1)
                                // 3
                            ]
                        )
            line({"done": True, "prompt_eval_count": 1, "eval_count": 1})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()
