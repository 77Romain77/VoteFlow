"""An authenticated loopback proxy exercises the probe without live sites."""

from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from avr.browser.selection import BrowserSelection
from tests.helpers import site_fixture
from tools import proxy_browser_probe as probe

ECHO = "http://echo.fixture.invalid/"
SITE = "http://vote.fixture.invalid/123"


@dataclass
class ProxyState:
    rotating: bool = False
    echoes: int = 0
    site_gets: int = 0
    posts: int = 0
    agents: list[str] = field(default_factory=list)


@pytest.fixture
def loopback_proxy():
    state = ProxyState()

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, body, *, authenticate=False):
            self.send_response(status)
            data = body.encode()
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Type", "text/html")
            if authenticate:
                self.send_header("Proxy-Authenticate", 'Basic realm="fixture"')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            # base64 for the synthetic user:pass credentials.
            if self.headers.get("Proxy-Authorization") != "Basic dXNlcjpwYXNz":
                self.respond(407, "", authenticate=True)
                return
            state.agents.append(self.headers.get("User-Agent", ""))
            if self.path == ECHO:
                state.echoes += 1
                suffix = state.echoes if state.rotating else 1
                self.respond(200, f"198.51.100.{suffix}")
            elif self.path == SITE:
                state.site_gets += 1
                self.respond(
                    200,
                    site_fixture("serveur-minecraft-com", "form.html")
                    + """
                    <script>
                    fetch(location.href, {method:'POST'}).catch(() => {});
                    </script>
                """,
                )
            else:
                # This server never forwards requests to an external host.
                self.respond(404, "")

        def do_POST(self):
            state.posts += 1
            self.respond(500, "Unexpected mutation")

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://user:pass@127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize("rotating", [False, True])
async def test_real_proxy_probe_keeps_auth_and_blocks_posts(
    loopback_proxy, monkeypatch, rotating
):
    state, proxy_url = loopback_proxy
    state.rotating = rotating
    monkeypatch.setattr(probe, "ECHO_URL", ECHO)
    result = await probe.probe(
        SITE, proxy_url, BrowserSelection("bundled"), 10000, 0
    )
    assert "error_code" not in result, result
    assert result["all_samples_match"] is (not rotating)
    assert result["http_ip_stable"] is (not rotating)
    assert result["browser_ip_stable"] is (not rotating)
    assert result["site"]["assessment"] == "ready"
    assert result["site"]["nickname_found"] and result["site"]["submit_found"]
    assert state.echoes == 4 and state.site_gets == 1 and not state.posts
    assert all("HeadlessChrome" not in agent for agent in state.agents)
    assert "198.51.100." not in str(result)
    assert "user:pass" not in str(result)
