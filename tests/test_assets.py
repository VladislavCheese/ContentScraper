import io
import zipfile
from pathlib import Path

import httpx
import pytest

from content_scraper.contract import Collector
from content_scraper.models import FetchedPost
from content_scraper.stages.assets import MAX_ARCHIVE_MEMBER_BYTES, AssetCollector, AssetDownloadFailed, AssetError

POST_ID = "11111111-1111-4111-8111-111111111111"
SIGNED_QUERY = "?user_id=7&expire_time=1&sign=abc"


def _pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    body = b"%PDF-1.4\n"
    offsets = []
    for number, content in enumerate(objects, start=1):
        offsets.append(len(body))
        body += str(number).encode() + b" 0 obj\n" + content + b"\nendobj\n"
    xref = len(body)
    body += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return body + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n" + str(xref).encode() + b"\n%%EOF\n"


def _zip(members: dict[str, bytes]) -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return packed.getvalue()


def _file(file_id: str, title: str, content: bytes) -> dict:
    return {"type": "file", "id": file_id, "title": title, "url": f"https://cdn.example/file/{file_id}", "size": len(content)}


def _post(*media: dict, images: tuple[dict, ...] = ()) -> FetchedPost:
    return FetchedPost(POST_ID, "Tasks", True, "", media, SIGNED_QUERY, (), images, ())


def _collector(tmp_path: Path, bodies: dict[str, tuple[bytes, str]], seen: list[str]) -> AssetCollector:
    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        content, content_type = bodies[str(request.url)]
        return httpx.Response(200, content=content, headers={"content-type": content_type})

    return AssetCollector(httpx.Client(transport=httpx.MockTransport(respond)), tmp_path / "media", tmp_path / "attachments")


def _served(*files: tuple[dict, bytes]) -> dict[str, tuple[bytes, str]]:
    return {block["url"] + SIGNED_QUERY: (content, "application/octet-stream") for block, content in files}


def test_text_is_taken_from_pdf_txt_and_html_attachments(tmp_path):
    task = _file("f1", "task.pdf", _pdf("Design a rate limiter"))
    notes = _file("f2", "notes.txt", "Первое задание".encode())
    page = _file(
        "f3", "task.html", b"<html><head><title>x</title><style>p{}</style></head><body><h1>Task</h1><p>Sort <b>the</b> list</p><script>alert(1)</script></body></html>"
    )
    seen: list[str] = []
    collector = _collector(tmp_path, _served((task, _pdf("Design a rate limiter")), (notes, "Первое задание".encode()), (page, b"<html><head><title>x</title><style>p{}</style></head><body><h1>Task</h1><p>Sort <b>the</b> list</p><script>alert(1)</script></body></html>")), seen)

    index = collector.collect(_post(task, notes, page))

    directory = tmp_path / "attachments" / POST_ID
    assert [(item["name"], item["type"], item["file"], item["text_file"], item["skipped"]) for item in index["attachments"]] == [
        ("task.pdf", "pdf", "f1.pdf", "f1.extracted.txt", None),
        ("notes.txt", "txt", "f2.txt", "f2.extracted.txt", None),
        ("task.html", "html", "f3.html", "f3.extracted.txt", None),
    ]
    assert "Design a rate limiter" in (directory / "f1.extracted.txt").read_text(encoding="utf-8")
    assert (directory / "f2.extracted.txt").read_text(encoding="utf-8") == "Первое задание"
    assert (directory / "f3.extracted.txt").read_text(encoding="utf-8") == "Task\nSort the list"
    assert seen == [block["url"] + SIGNED_QUERY for block in (task, notes, page)]


def test_source_files_of_an_archive_are_read_without_unpacking_it(tmp_path):
    content = _zip(
        {
            "solution/main.go": b"package main",
            "solution/README.md": b"# How to run",
            "../../outside.py": b"print('outside')",
            "/absolute/escape.sql": b"select 1",
            "solution/app.bin": b"\x00\x01\x02",
            "solution/photo.png": b"\x89PNG",
            "solution/broken.py": b"\xff\xfe\x00not text",
            "solution/huge.json": b"1" * (MAX_ARCHIVE_MEMBER_BYTES + 1),
        }
    )
    archive = _file("f1", "solution.zip", content)

    index = _collector(tmp_path, _served((archive, content)), []).collect(_post(archive))

    directory = tmp_path / "attachments" / POST_ID
    text = (directory / "f1.extracted.txt").read_text(encoding="utf-8")
    assert "=== solution/main.go ===\npackage main" in text
    assert "=== solution/README.md ===\n# How to run" in text
    assert "print('outside')" in text
    assert "select 1" in text
    assert "huge.json" not in text and "broken.py" not in text and "app.bin" not in text and "photo.png" not in text
    assert sorted(path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*") if path.is_file()) == [
        f"attachments/{POST_ID}/f1.extracted.txt",
        f"attachments/{POST_ID}/f1.zip",
    ]
    assert index["attachments"][0]["text_file"] == "f1.extracted.txt"


def test_a_member_that_unpacks_larger_than_it_declares_is_not_read(tmp_path):
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("bomb.txt", b"0" * 5_000_000)
        archive.writestr("task.txt", b"the task")
    content = bytearray(packed.getvalue())
    declared = (5_000_000).to_bytes(4, "little")
    small = (10).to_bytes(4, "little")
    while (position := content.find(declared)) != -1:
        content[position : position + 4] = small
    archive_block = _file("f1", "tasks.zip", bytes(content))

    index = _collector(tmp_path, _served((archive_block, bytes(content))), []).collect(_post(archive_block))

    item = index["attachments"][0]
    assert item["text_file"] is None or "0000000000" not in (tmp_path / "attachments" / POST_ID / item["text_file"]).read_text()


@pytest.mark.parametrize(
    ("title", "content", "reason"),
    [
        ("slides.pptx", b"PK\x03\x04", "no text extraction for .pptx"),
        ("deck.key", b"bytes", "no text extraction for .key"),
        ("README", b"plain", "no text extraction for a file without an extension"),
        ("scan.pdf", b"not a pdf at all", "the pdf cannot be read"),
        ("empty.txt", b"  \n", "no text inside"),
        ("latin.txt", b"caf\xe9", "not UTF-8 text"),
        ("images.zip", b"not a zip", "not a zip archive"),
    ],
)
def test_an_attachment_that_gives_no_text_is_kept_with_the_reason(tmp_path, title, content, reason):
    block = _file("f1", title, content)

    index = _collector(tmp_path, _served((block, content)), []).collect(_post(block))

    item = index["attachments"][0]
    assert item["text_file"] is None
    assert item["skipped"].startswith(reason)
    assert (tmp_path / "attachments" / POST_ID / item["file"]).read_bytes() == content


def test_the_name_of_an_attachment_never_becomes_a_path(tmp_path):
    block = _file("f1", "../../../etc/passwd.<script>", b"x")

    index = _collector(tmp_path, _served((block, b"x")), []).collect(_post(block))

    assert index["attachments"][0]["file"] == "f1"
    assert [path.name for path in (tmp_path / "attachments" / POST_ID).iterdir()] == ["f1"]


def test_images_are_saved_next_to_the_media_under_their_ids(tmp_path):
    image = {"type": "image", "id": "i1", "url": "https://images.example/image/i1?change_time=1", "width": 10, "height": 10, "size": 3}
    seen: list[str] = []
    collector = _collector(tmp_path, {image["url"]: (b"png", "image/png")}, seen)

    index = collector.collect(_post(images=(image,)))
    again = collector.collect(_post(images=(image,)))

    assert index["images"] == again["images"] == [{"id": "i1", "file": "i1.png", "bytes": 3}]
    assert (tmp_path / "media" / POST_ID / "i1.png").read_bytes() == b"png"
    assert seen == [image["url"]]


def test_an_image_that_is_not_an_image_is_an_error(tmp_path):
    image = {"type": "image", "id": "i1", "url": "https://images.example/image/i1"}

    with pytest.raises(AssetError, match="image i1 came as text/html"):
        _collector(tmp_path, {image["url"]: (b"<html>", "text/html; charset=utf-8")}, []).collect(_post(images=(image,)))


def test_a_refused_download_carries_the_status_and_leaves_no_file(tmp_path):
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    collector = AssetCollector(httpx.Client(transport=httpx.MockTransport(refuse)), tmp_path / "media", tmp_path / "attachments")

    with pytest.raises(AssetDownloadFailed) as failure:
        collector.collect(_post(_file("f1", "task.pdf", b"x")))

    assert (failure.value.status, str(failure.value)) == (403, "asset f1: HTTP 403")
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == []


def test_recordings_are_not_attachments_and_a_downloaded_file_is_not_asked_for_again(tmp_path):
    recording = {"type": "file", "id": "r1", "title": "call.m4a", "url": "https://cdn.example/file/r1", "size": 5}
    video = {"type": "ok_video", "id": "v1", "title": "call"}
    notes = _file("f2", "notes.txt", b"kept")
    seen: list[str] = []
    collector = _collector(tmp_path, _served((notes, b"fresh")), seen)
    kept = tmp_path / "attachments" / POST_ID / "f2.txt"
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"kept")

    index = collector.collect(_post(video, recording, notes))

    assert [item["id"] for item in index["attachments"]] == ["f2"]
    assert seen == []


def test_stage_fits_the_contract(tmp_path):
    stage: Collector = _collector(tmp_path, {}, [])

    assert stage.collect(_post()) == {"version": 1, "post_id": POST_ID, "images": [], "attachments": []}
