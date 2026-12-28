import hashlib
from io import BytesIO
from urllib.error import HTTPError

import pytest

from fleet import download as dl


class Response(BytesIO):
    def __init__(self, body, status=200, **headers):
        super().__init__(body)
        self.status = status
        self.headers = {"Content-Type": "text/csv", "Content-Length": str(len(body)), **headers}


@pytest.fixture
def sample(monkeypatch):
    name = "train_tte.csv"
    contents = b"vehicle_id,value\n0,5\n"
    monkeypatch.setitem(dl.FILES, name, len(contents))
    return name, contents


def test_whitelist_blocks_unknown_before_network(tmp_path):
    assert len(dl.FILES) == 6
    assert sum(dl.FILES.values()) == 1436500074
    for name in ("../model.csv", "test_labels.csv", "all.zip", "test_specifications.csv"):
        with pytest.raises(ValueError):
            dl.fetch(tmp_path, name, opener=lambda *_: pytest.fail("Network attempted"))


def test_cache_is_verified(tmp_path, sample):
    name, data = sample
    sha = hashlib.sha256(data).hexdigest()
    first = dl.fetch(tmp_path, name, lambda *_: Response(data), expected=sha)
    assert first["sha256"] == sha
    assert first == dl.fetch(tmp_path, name, lambda *_: pytest.fail("cache miss"), expected=sha)
    (tmp_path / name).write_bytes(b"x" * len(data))
    with pytest.raises(ValueError, match="integrity"):
        dl.fetch(tmp_path, name, expected=sha)


def test_interrupted_stream_resumes_only_at_valid_offset(tmp_path, sample):
    name, data = sample
    calls = []

    def open_url(url, headers):
        calls.append(headers)
        if len(calls) == 1:
            return Response(data[:5], **{"Content-Length": str(len(data))})
        assert not (tmp_path / name).exists()
        return Response(data[5:], 206, **{"Content-Range": f"bytes 5-{len(data)-1}/{len(data)}"})

    dl.fetch(tmp_path, name, open_url, sleep=lambda _: None)
    assert calls == [{}, {"Range": "bytes=5-"}]
    assert (tmp_path / name).read_bytes() == data


def test_range_ignored_restarts(tmp_path, sample):
    name, data = sample
    (tmp_path / (name + ".part")).write_bytes(b"bad")
    dl.fetch(tmp_path, name, lambda *_: Response(data))
    assert (tmp_path / name).read_bytes() == data


@pytest.mark.parametrize("response", [
    Response(b"bad"), Response(b"bad", 206, **{"Content-Range": "bytes 0-2/3"}),
    Response(b"login", **{"Content-Type": "text/html"}),
])
def test_wrong_response_not_published(tmp_path, sample, response):
    with pytest.raises(ValueError):
        dl.fetch(tmp_path, sample[0], lambda *_: response)
    assert not (tmp_path / sample[0]).exists()


def test_wrong_hash_not_published(tmp_path, sample):
    name, data = sample
    with pytest.raises(ValueError, match="SHA-256"):
        dl.fetch(tmp_path, name, lambda *_: Response(data), expected="0" * 64)
    assert not (tmp_path / name).exists()


def test_robots_respected(sample):
    name = sample[0]
    with pytest.raises(PermissionError):
        dl.check_policy([name], lambda _: Response(b"User-agent: *\nDisallow: /downloads/"))
    assert dl.check_policy([name], lambda _: Response(b"User-agent: *\nCrawl-delay: 8")) == 8


@pytest.mark.parametrize("code", [403, 404, 500])
def test_robots_unknown_fails_closed(code):
    def error(url):
        raise HTTPError(url, code, "error", {}, None)
    if code == 404:
        assert dl.check_policy(["train_tte.csv"], error) == 1
    else:
        with pytest.raises(HTTPError):
            dl.check_policy(["train_tte.csv"], error)


def test_429_backoff(tmp_path, sample):
    name, data = sample
    waits = []

    def opener(url, headers):
        if not waits:
            raise HTTPError(url, 429, "slow", {"Retry-After": "8"}, None)
        return Response(data)
    dl.fetch(tmp_path, name, opener, sleep=waits.append)
    assert waits == [8]
