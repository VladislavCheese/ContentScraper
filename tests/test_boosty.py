import json
from datetime import date

import httpx

from interview_harvest.sources.boosty import BoostyBlog, describe_post, render_post

POST_ID = "11111111-1111-4111-8111-111111111111"


def _text(value: str) -> dict:
    return {"type": "text", "modificator": "", "content": json.dumps([value, "unstyled", []])}


def _end() -> dict:
    return {"type": "text", "modificator": "BLOCK_END", "content": ""}


def _payload(blocks: list[dict], has_access: bool = True) -> dict:
    return {"id": POST_ID, "title": "Screening", "hasAccess": has_access, "signedQuery": "?sig=1", "data": blocks}


def test_blocks_become_paragraphs_with_links_and_media_kept_apart():
    video = {"type": "ok_video", "id": "v1", "title": "call"}
    post = render_post(
        _payload(
            [
                _text("What is "),
                _text("zero-copy?"),
                _end(),
                {"type": "image", "url": "https://images.example/1"},
                _text("See "),
                {"type": "link", "url": "https://kafka.example", "content": json.dumps(["docs", "unstyled", []])},
                _end(),
                {"type": "link", "url": "https://bare.example", "content": json.dumps(["https://bare.example", "unstyled", []])},
                _end(),
                video,
                {"type": "smile", "name": "ok"},
            ]
        )
    )

    assert post.text == "What is zero-copy?\n\nSee [docs](https://kafka.example)\n\nhttps://bare.example"
    assert post.media == (video,)
    assert post.skipped_block_types == ("image", "smile")
    assert post.signed_query == "?sig=1"
    assert post.has_access is True


def test_post_without_access_has_no_text():
    post = render_post(_payload([], has_access=False))

    assert post.has_access is False
    assert post.text == ""
    assert post.media == ()


def _blog(token: str | None, seen: list[httpx.Request]) -> BoostyBlog:
    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_payload([_text("hello"), _end()]))

    return BoostyBlog(httpx.Client(transport=httpx.MockTransport(respond)), "someblog", token)


def test_token_is_sent_only_to_the_post_endpoint_as_bearer():
    seen: list[httpx.Request] = []

    post = _blog("secret", seen).post(POST_ID)

    assert post.text == "hello"
    assert str(seen[0].url) == f"https://api.boosty.to/v1/blog/someblog/post/{POST_ID}"
    assert seen[0].headers["Authorization"] == "Bearer secret"


def test_anonymous_request_carries_no_authorization():
    seen: list[httpx.Request] = []

    _blog(None, seen).post(POST_ID)

    assert "Authorization" not in seen[0].headers


def test_a_post_missing_from_the_catalog_is_described_by_the_api():
    payload = {
        "id": POST_ID,
        "title": "Screening",
        "publishTime": 1783693396,
        "tags": [{"id": 1, "title": "интервью"}, {"id": 2, "title": "$10к+"}],
        "subscriptionLevel": {"name": "Красавчик"},
    }

    entry = describe_post(payload, "krasavchik", f"https://boosty.to/someblog/posts/{POST_ID}")

    assert entry.external_id == POST_ID
    assert entry.published_on == date(2026, 7, 10)
    assert entry.tags == ("интервью", "$10к+")
    assert entry.access_level == "Красавчик"
    assert entry.url == f"https://boosty.to/someblog/posts/{POST_ID}"
