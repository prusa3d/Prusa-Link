"""Tests of the protection against cross-site request forgery"""
import pytest

from .web_util import multipart

# pylint: disable=redefined-outer-name,unused-argument

HOST = "link.example.com"


def upload(client, headers=None):
    """Legacy upload with print=true, the same as the attack form"""
    body, content_type = multipart(
        {"print": "true"}, {"file": ("a.gcode", b"G28\n")})
    return client.post("/api/files/local", body=body,
                       content_type=content_type, headers=headers)


@pytest.mark.parametrize("headers", [
    {"Origin": "http://evil.example.org"},
    {"Origin": "http://link.example.com:8080"},
    {"Origin": "null"},
    {"Referer": "http://evil.example.org/page.html"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
    # a wrong Origin is not saved by a right Referer
    {"Origin": "http://evil.example.org",
     "Referer": f"http://{HOST}/"},
])
def test_cross_site_post_refused(client, headers):
    """Upload started by a page of another origin is refused"""
    response = upload(client, headers)
    assert response.status == 403
    assert "Cross-site" in response.text


def test_cross_site_delete_refused(client):
    """Not only POST is checked"""
    response = client.delete("/api/files/local/a.gcode",
                             headers={"Origin": "http://evil.example.org"})
    assert response.status == 403


@pytest.mark.parametrize("headers", [
    {"Origin": f"http://{HOST}"},
    {"Origin": f"HTTP://{HOST.upper()}"},
    {"Origin": f"https://{HOST}"},
    {"Referer": f"http://{HOST}/#/upload"},
    {"Sec-Fetch-Site": "same-origin"},
    {"Sec-Fetch-Site": "none"},
])
def test_same_origin_not_refused(client, headers):
    """The web UI of PrusaLink itself is not refused"""
    assert upload(client, headers).status != 403


def test_forwarded_host_not_refused(client):
    """Reverse proxy changed Host, the original is in X-Forwarded-Host"""
    headers = {"Host": "localhost:8080", "Origin": "http://printer.lan"}
    assert upload(client, headers).status == 403
    headers["X-Forwarded-Host"] = "printer.lan"
    assert upload(client, headers).status != 403


def test_without_headers_not_refused(client):
    """Slicers and scripts do not send Origin, they are not browsers"""
    assert upload(client).status != 403


def test_safe_method_not_checked(client, filesystem, meta):
    """Reading from another origin is not stopped here"""
    response = client.get("/api/files",
                          headers={"Origin": "http://evil.example.org"})
    assert response.status == 200


def test_put_without_origin_not_refused(client):
    """PUT upload of a slicer"""
    response = client.put("/api/v1/files/local/a.gcode", body=b"G28\n",
                          content_type="application/octet-stream")
    assert response.status != 403


def test_malformed_origin_refused(client):
    """Origin which cannot be parsed is not the host of PrusaLink"""
    response = upload(client, {"Origin": "http://[::1"})
    assert response.status == 403
