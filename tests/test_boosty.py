import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from content_scraper.sources.boosty import BoostyBlog, TokenRejected, describe_post, links_valid, render_post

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
    assert post.images == ({"type": "image", "url": "https://images.example/1"},)
    assert post.skipped_block_types == ("smile",)
    assert post.signed_query == "?sig=1"
    assert post.has_access is True


def test_post_without_access_has_no_text():
    post = render_post(_payload([], has_access=False))

    assert post.has_access is False
    assert post.text == ""
    assert post.media == ()


def _header(value: str, style: str) -> dict:
    return {"type": "header", "modificator": "", "content": json.dumps([value, style, []])}


def _item(*data: dict, items: tuple[dict, ...] = ()) -> dict:
    return {"data": list(data), "items": list(items)}


def test_headers_and_lists_stay_in_the_text():
    post = render_post(
        _payload(
            [
                _text("Intro"),
                _end(),
                _header("Tasks", "header-one"),
                _end(),
                {"type": "list", "style": "unordered", "items": [_item(_text("first"))]},
                {
                    "type": "list",
                    "style": "unordered",
                    "items": [
                        _item(
                            _text("second "),
                            {"type": "link", "url": "https://docs.example", "content": json.dumps(["docs", "unstyled", []])},
                            items=(_item(_text("nested")),),
                        )
                    ],
                },
                _text("Between"),
                _end(),
                _header("Steps", "header-three"),
                _end(),
                {"type": "list", "style": "ordered", "items": [_item(_text("one")), _item(_text("two"))]},
            ]
        )
    )

    assert post.text == (
        "Intro\n\n# Tasks\n\n- first\n- second [docs](https://docs.example)\n  - nested\n\n"
        "Between\n\n### Steps\n\n1. one\n2. two"
    )
    assert post.skipped_block_types == ()


def test_a_list_or_header_of_an_unknown_style_is_an_error():
    with pytest.raises(KeyError):
        render_post(_payload([{"type": "list", "style": "checklist", "items": [_item(_text("x"))]}]))
    with pytest.raises(KeyError):
        render_post(_payload([_header("x", "header-nine"), _end()]))


def test_an_external_video_is_recorded_as_a_link_and_is_not_media():
    post = render_post(_payload([{"type": "video", "url": "https://video.example/watch?v=1"}, _text("About it"), _end()]))

    assert post.external_videos == ("https://video.example/watch?v=1",)
    assert post.media == ()
    assert post.skipped_block_types == ()


def _blog(token: str | None, seen: list[httpx.Request], account_status: int = 200, post_status: int = 200) -> BoostyBlog:
    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/user/current":
            return httpx.Response(account_status, json={"id": 1} if account_status == 200 else {"error": "unauthorized"})
        if post_status != 200:
            return httpx.Response(post_status, json={"error": "unauthorized"})
        return httpx.Response(200, json=_payload([_text("hello"), _end()]))

    return BoostyBlog(httpx.Client(transport=httpx.MockTransport(respond)), "someblog", token)


def test_token_is_sent_only_to_the_api_as_bearer_and_checked_once():
    seen: list[httpx.Request] = []
    blog = _blog("secret", seen)

    post = blog.post(POST_ID)
    blog.post(POST_ID)

    assert post.text == "hello"
    assert [str(request.url) for request in seen] == [
        "https://api.boosty.to/v1/user/current",
        f"https://api.boosty.to/v1/blog/someblog/post/{POST_ID}",
        f"https://api.boosty.to/v1/blog/someblog/post/{POST_ID}",
    ]
    assert all(request.headers["Authorization"] == "Bearer secret" for request in seen)


def test_a_token_the_api_no_longer_accepts_stops_before_any_post_is_asked_for():
    seen: list[httpx.Request] = []

    with pytest.raises(TokenRejected) as rejected:
        _blog("secret", seen, account_status=401).post(POST_ID)

    assert [request.url.path for request in seen] == ["/v1/user/current"]
    assert "secret" not in str(rejected.value)


def test_a_post_answered_with_unauthorized_is_a_rejected_token():
    with pytest.raises(TokenRejected):
        _blog("secret", [], post_status=401).post(POST_ID)


def _stored(signed_query: str, skipped: tuple[str, ...] = ()):
    post = render_post({**_payload([_text("hello"), _end()]), "signedQuery": signed_query})
    return post.__class__(**{**post.__dict__, "skipped_block_types": skipped})


def test_signed_links_are_valid_until_shortly_before_they_expire():
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    in_two_hours = int((now + timedelta(hours=2)).timestamp())
    in_ten_minutes = int((now + timedelta(minutes=10)).timestamp())

    assert links_valid(_stored(f"?user_id=7&content_id=9&expire_time={in_two_hours}&sign=abc"), now) is True
    assert links_valid(_stored(f"?user_id=7&content_id=9&expire_time={in_ten_minutes}&sign=abc"), now) is False


def test_a_copy_stored_before_images_and_lists_were_kept_is_not_valid():
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    in_two_hours = int((now + timedelta(hours=2)).timestamp())

    assert links_valid(_stored(f"?expire_time={in_two_hours}&sign=abc", skipped=("image",)), now) is False
    assert links_valid(_stored(f"?expire_time={in_two_hours}&sign=abc", skipped=("smile",)), now) is True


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
