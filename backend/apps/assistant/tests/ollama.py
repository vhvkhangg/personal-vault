from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from json import dumps, loads
from threading import Thread

type Endpoint = tuple[str, list[tuple[str, object]]]


def _sample_vectors(texts: list[str]) -> list[list[float]]:
    return [[3.0, 4.0] for _ in texts]


@contextmanager
def ollama_stub(
    embed: Callable[[list[str]], list[list[float]]] = _sample_vectors,
) -> Iterator[Endpoint]:
    requests: list[tuple[str, object]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, body))
            model = body["model"]
            status = {"missing": 404, "server": 500, "redirect": 307}.get(model, 200)
            self.send_response(status)
            if status == 307:
                self.send_header("Location", "/do-not-follow")
            self.end_headers()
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

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()
