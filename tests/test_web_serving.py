"""The server serves the built React UI (web_dist) with correct asset MIME types.

These guard the bundled web UI: that the single-page app is served at ``/``, and
that its JavaScript bundle is served with a JS MIME type (a browser refuses a
``type="module"`` script otherwise, and on Windows the registry often maps ``.js``
to ``text/plain``).
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urljoin

import pytest
from fastapi.testclient import TestClient
from starlette.responses import Response

from makker.interfaces.server import app as server_app
from makker.interfaces.server.app import create_app, ui_note
from makker.interfaces.server.manager import SessionManager

# As Vite writes it.
INDEX_HTML = """<!doctype html>
<html lang="en">
  <head>
    <title>Makker</title>
    <script type="module" crossorigin src="./assets/index-vDJ_-sY3.js"></script>
    <link rel="stylesheet" crossorigin href="./assets/index-DBGGSfYm.css">
  </head>
  <body><div id="root"></div></body>
</html>
"""


def _build_ui(server_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    dist = server_dir / "web_dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    for name in re.findall(r"\./(assets/[^\"]+)", INDEX_HTML):
        (dist / name).write_text("", encoding="utf-8")
    monkeypatch.setattr(server_app, "WEB_DIST_DIR", dist)
    return dist


@pytest.fixture(params=["stand-in", "built"])
def web_ui(request, tmp_path, monkeypatch) -> None:
    """The UI the server serves: a stand-in, and the real one where it is built."""
    if request.param == "stand-in":
        _build_ui(tmp_path, monkeypatch)
    elif not (server_app.WEB_DIST_DIR / "index.html").is_file():
        pytest.skip("the web UI is not built")


def _app_with_live_plots(**kwargs):
    """An app whose session ``sid-1`` has a live plot server, secret ``s3cret``."""
    from types import SimpleNamespace

    async def unused_factory(**_kwargs):
        raise AssertionError("no session should start")

    manager = SessionManager(host_factory=unused_factory)
    session = SimpleNamespace(web_plot_secret="s3cret", web_plot_port=None)
    manager._hosts["sid-1"] = SimpleNamespace(session=session)
    return create_app(manager, ui=False, **kwargs)


def test_a_checkout_says_how_to_build_its_ui(tmp_path, monkeypatch) -> None:
    source = tmp_path / "webapp" / "src" / "main.tsx"
    source.parent.mkdir(parents=True)
    source.touch()
    (tmp_path / "webapp" / "package-lock.json").touch()
    monkeypatch.setattr(server_app, "_SERVER_DIR", tmp_path)
    monkeypatch.setattr(server_app, "WEB_DIST_DIR", tmp_path / "web_dist")
    with TestClient(create_app()) as client:
        page = client.get("/")
        assert page.status_code == 503
        assert "is not built" in page.text and "npm run build" in page.text

    index = _build_ui(tmp_path, monkeypatch) / "index.html"
    built = index.stat().st_mtime
    os.utime(source, (built - 1, built - 1))
    os.utime(tmp_path / "webapp" / "package-lock.json", (built - 1, built - 1))
    assert ui_note() is None
    os.utime(source, (built + 1, built + 1))
    assert "older than its source" in (ui_note() or "")

    # A file that goes away while it looks, or a link to nothing, is no reason to stop.
    os.utime(source, (built - 1, built - 1))
    (tmp_path / "webapp" / "package-lock.json").unlink()
    assert ui_note() is None


def test_serves_the_single_page_app(web_ui) -> None:
    with TestClient(create_app(ui=True)) as client:
        body = client.get("/").text
        assert "<title>Makker</title>" in body
        assert '<div id="root">' in body
        assert 'window.__MAKKER_BASE_PATH__=""' in body
        match = re.search(r'assets/index-[^"\']+\.js', body)
        assert match, "index.html should reference the hashed JS bundle"
        resp = client.get("/" + match.group(0))
        assert resp.status_code == 200
        # The module script must be served as JavaScript or the browser won't run it.
        assert resp.headers["content-type"].startswith("text/javascript")


def test_the_page_travels_compressed(tmp_path, monkeypatch) -> None:
    assets = _build_ui(tmp_path, monkeypatch) / "assets"
    script, font = "const page = 1;\n" * 9000, b"already small" * 9000
    (assets / "index-vDJ_-sY3.js").write_text(script, encoding="utf-8", newline="")
    (assets / "font.woff2").write_bytes(font)
    with TestClient(create_app(ui=True)) as client:
        url = "/assets/index-vDJ_-sY3.js"
        whole = client.get(url)
        assert whole.headers["content-encoding"] == "gzip" and whole.text == script
        assert int(whole.num_bytes_downloaded) < len(script) / 10
        # A client that reads no gzip, a part of a file and what is already
        # compressed are sent as they are.
        plain = client.get(url, headers={"accept-encoding": "identity"})
        part = client.get(url, headers={"range": "bytes=0-4999"})
        packed = client.get("/assets/font.woff2")
        assert [plain.text, part.text, packed.content] == [script, script[:5000], font]
        assert not any("content-encoding" in r.headers for r in (plain, part, packed))


def test_serves_spa_with_base_path_injected(web_ui) -> None:
    with TestClient(create_app(ui=True, base_path="/restricted")) as client:
        body = client.get("/").text
        assert 'window.__MAKKER_BASE_PATH__="/restricted"' in body


@pytest.mark.parametrize("prefix", ["", "/restricted", "/nested/prefix"])
@pytest.mark.parametrize("trailing_slash", ["", "/"])
def test_assets_load_through_prefix_stripping_proxy(
    web_ui, prefix: str, trailing_slash: str
) -> None:
    app = create_app(base_path=prefix)

    async def proxy(scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            if prefix and path != prefix and not path.startswith(prefix + "/"):
                await Response(status_code=404)(scope, receive, send)
                return
            path = path[len(prefix) :] or "/"
            scope = {**scope, "path": path, "raw_path": path.encode()}
        await app(scope, receive, send)

    with TestClient(proxy) as client:
        public_path = prefix + trailing_slash or "/"
        page = client.get(public_path)
        assert page.status_code == 200
        assets = re.findall(r'(?:src|href)="([^"]*/assets/[^"]+)"', page.text)
        assert any(url.endswith(".js") for url in assets)
        assert any(url.endswith(".css") for url in assets)
        for asset in assets:
            # Resolve like a browser, then fetch through the same public proxy.
            url = urljoin(str(page.url), asset)
            response = client.get(url)
            assert response.status_code == 200
            mime = "text/javascript" if asset.endswith(".js") else "text/css"
            assert response.headers["content-type"].startswith(mime)


def test_popout_wrapper_uses_base_path() -> None:
    with TestClient(_app_with_live_plots(base_path="/restricted")) as client:
        resp = client.get("/popout/sid-1", params={"route": "res--pop2", "w": 1600, "h": 900})
        assert resp.status_code == 200
        assert 'src="/restricted/live/sid-1/s3cret/viz/res--pop2"' in resp.text
        assert "/restricted/popout/sid-1/refit?route=res--pop2" in resp.text


def test_no_ui_mount_when_disabled() -> None:
    with TestClient(create_app(ui=False)) as client:
        # API routes still work; the SPA is just not mounted at "/".
        assert client.get("/models").status_code == 200
        assert client.get("/").status_code == 404


def test_popout_wrapper_stages_the_live_route() -> None:
    # The popup's wrapper page embeds the live route at the figure's real size
    # and scales it to the window; it never echoes an arbitrary route string.
    with TestClient(_app_with_live_plots()) as client:
        resp = client.get("/popout/sid-1", params={"route": "res--pop2", "w": 1600, "h": 900})
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/html")
        assert 'src="/live/sid-1/s3cret/viz/res--pop2"' in resp.text
        assert "let W = 1600, H = 900;" in resp.text
        # The window's base canvas is painted before any CSS applies and is
        # white until the page declares its schemes; without this a resize
        # flashes white whatever the page's own background says.
        assert "color-scheme: light dark" in resp.text
        # The wrapper scales down into a small window; when the scaled figure
        # covers the window poorly it asks the kernel to re-fit and stages the
        # size the server *echoes*, never the size it asked for.
        assert "scale(" in resp.text
        assert "coverage" in resp.text
        assert "W = d.width; H = d.height;" in resp.text
        assert "/popout/sid-1/refit?route=res--pop2" in resp.text

        # The refit endpoint validates like the wrapper and is 204 best-effort
        # (no such session, so the fallback presentation stands).
        assert (
            client.post(
                "/popout/sid-2/refit", params={"route": "res--pop2", "w": 1200, "h": 900}
            ).status_code
            == 204
        )
        assert (
            client.post(
                "/popout/sid-1/refit", params={"route": "../x", "w": 1200, "h": 900}
            ).status_code
            == 404
        )

        # A route id that is not a plot route (path tricks, markup) 404s.
        for bad in ("../../etc", "a/b", "<script>", "x" * 80):
            assert (
                client.get("/popout/sid-1", params={"route": bad, "w": 800, "h": 600}).status_code
                == 404
            )
        # As does an implausible size.
        assert (
            client.get("/popout/sid-1", params={"route": "res", "w": 9, "h": 600}).status_code
            == 404
        )


def test_the_server_loads_the_agent_stack_behind_its_page(monkeypatch):
    import queue

    from makker.agent import stack

    loaded: queue.Queue[str | None] = queue.Queue()
    monkeypatch.setattr(stack, "import_agent_stack", loaded.put)
    with TestClient(create_app(default_model="openai:gpt-6.2-sol")):
        assert loaded.get(timeout=10) == "openai:gpt-6.2-sol"
    # A host that brings its own sessions loads what they need itself.
    with TestClient(create_app(SessionManager())):
        assert loaded.empty()
