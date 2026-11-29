"""The developer portal is another static file with no CDN or build step."""


def test_client_portal_is_served(client):
    r = client.get("/client")
    assert r.status_code == 200
    assert "developer portal" in r.text.lower()
    assert "dashboards/control-plane" in r.text  # the visible scope-check button
