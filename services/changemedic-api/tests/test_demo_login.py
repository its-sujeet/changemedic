"""Demo-only credentials are exposed for prefilled login forms."""

from __future__ import annotations


def test_api_hides_demo_credentials_by_default(client):
    assert client.get("/api").json().get("demo_login") is None


def test_demo_credentials_have_fixed_values():
    from changemedic.config import Settings

    s = Settings(demo_login_enabled=True)
    assert s.admin_email == "admin@changemedic.local"
    assert s.admin_password == "cm-admin-2026"
    assert s.demo_client_email == "showcase-checkout@example.com"
    assert s.demo_client_password == "showcase-checkout-123"


def test_console_and_client_pages_are_static(client):
    assert "<form id=\"login-form\"" in client.get("/").text
    assert "autofillLogin" in client.get("/").text
    assert "autofillClientLogin" in client.get("/client").text
