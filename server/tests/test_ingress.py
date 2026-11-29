from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import pytest
from fastapi.testclient import TestClient
from starlette.applications import Starlette

from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.web import Hub, create_app


class PageLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.assets = []
        self.navigation = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and "src" in attrs:
            self.assets.append(attrs["src"])
        elif tag == "link" and "href" in attrs:
            self.assets.append(attrs["href"])
        elif tag == "a" and "href" in attrs:
            self.navigation.append(attrs["href"])


@pytest.mark.parametrize("prefix", ["", "/api/hassio_ingress/test-token"])
def test_dashboard_urls_at_root_and_under_ingress(tmp_path, prefix):
    engine = Engine(Config(data_dir=str(tmp_path)))
    engine.state = {"rooms": []}
    app = create_app(engine, Hub())
    if prefix:
        mounted = Starlette()
        mounted.mount(prefix, app)
        app = mounted
    client = TestClient(app)

    for page in ("", "flash", "ota"):
        page_path = f"{prefix}/{page}"
        response = client.get(page_path)
        assert response.status_code == 200
        links = PageLinks()
        links.feed(response.text)
        assert links.assets
        assert links.navigation
        for url in links.assets + links.navigation:
            assert not (url.startswith("/") or urlsplit(url).scheme), url
            resolved = urljoin(page_path, url)
            assert resolved.startswith(f"{prefix}/")
            assert client.get(resolved).status_code == 200, resolved

    assert client.get(f"{prefix}/api/state").json() == engine.state
    with client.websocket_connect(f"{prefix}/ws") as ws:
        assert ws.receive_json() == engine.state
