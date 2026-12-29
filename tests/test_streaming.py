import hashlib
from unittest.mock import Mock
import requests
from paperman.utils.streaming import stream_pdf
from paperman.utils.deadline import SourceTimeout

BODY = b"%PDF-1.7\n"+b"x"*100000


def response(status=200, chunks=None, headers=None):
    r = Mock()
    r.status_code = status
    r.headers = headers or {"Content-Length": str(len(BODY)), "ETag": '"v1"'}
    r.__enter__ = Mock(return_value=r)
    r.__exit__ = Mock(return_value=False)
    r.iter_content = Mock(side_effect=lambda **kw: iter(chunks if chunks is not None else [BODY]))
    return r


def test_resume_after_process_deadline(tmp_path):
    client = Mock()
    first = response()
    def interrupted(**kwargs):
        yield BODY[:32768]
        raise SourceTimeout()
    first.iter_content.side_effect = interrupted
    client.sess.get.return_value = first
    path=tmp_path/"main.pdf"
    try:
        stream_pdf(client,"https://example.org/a.pdf",path,hashlib.md5(BODY).hexdigest())
    except SourceTimeout:
        pass
    assert not path.exists()
    assert next(tmp_path.glob("*.part")).stat().st_size == 32768
    second = response(206,[BODY[32768:]],{"Content-Range": f"bytes 32768-{len(BODY)-1}/{len(BODY)}", "ETag": '"v1"'})
    client.sess.get.return_value=second
    assert stream_pdf(client,"https://example.org/a.pdf",path,hashlib.md5(BODY).hexdigest()) == path
    assert client.sess.get.call_args.kwargs["headers"]["Range"] == "bytes=32768-"
    assert path.read_bytes()==BODY
    assert not list(tmp_path.glob("*.part"))


def test_range_ignored_restarts_without_append(tmp_path):
    client=Mock(); first=response()
    def stalled(**kwargs):
        yield BODY[:40000]
        raise requests.ConnectionError("interrupted")
    first.iter_content.side_effect=stalled
    client.sess.get.return_value=first
    path=tmp_path/"main.pdf"
    assert stream_pdf(client,"https://example.org/a",path,attempts=1) is None
    client.sess.get.return_value=response()
    assert stream_pdf(client,"https://example.org/a",path)==path
    assert path.read_bytes()==BODY


def test_checksum_mismatch_not_exported(tmp_path):
    client=Mock();client.sess.get.return_value=response()
    assert stream_pdf(client,"https://example.org/a",tmp_path/"main.pdf","0"*32) is None
    assert not list(tmp_path.glob("*.pdf"))


def test_bad_content_range_rejected(tmp_path):
    client=Mock();client.sess.get.return_value=response(206,[BODY],{"Content-Range":"bytes 5-100/101"})
    assert stream_pdf(client,"https://example.org/a",tmp_path/"main.pdf") is None
    assert not list(tmp_path.glob("*.pdf"))
