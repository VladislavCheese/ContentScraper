from datetime import date

import httpx
import pytest

from interview_harvest.sources.krasavchik_map import (
    CatalogNotFound,
    catalog_literal,
    load_catalog,
    parse_catalog,
    script_urls,
)

FIRST_ID = "11111111-1111-4111-8111-111111111111"
SECOND_ID = "22222222-2222-4222-8222-222222222222"

CATALOG_SCRIPT = (
    'let n=e=>e.tags.map(t=>t[0]);let o=[{id:"' + FIRST_ID + '",title:"Screening [Go] \\"lead\\" role",'
    'date:"Nov 28, 2026",tags:["интервью","$10к+"],image:"/images/a.png",'
    'href:"https://boosty.to/itkrasavchik/posts/' + FIRST_ID + '",subscriptionLevel:"Красавчик"},'
    '{id:"' + SECOND_ID + '",title:"Club call",date:"Feb 3, 2025",tags:[],image:"/images/b.png",'
    'href:"https://boosty.to/itkrasavchik/posts/' + SECOND_ID + '",subscriptionLevel:"Free"}];'
    "function r(){return o.filter(e=>e.tags[0])}"
)

PAGE = (
    '<link rel="preload" as="script" href="/_next/static/chunks/aaa.js"/>'
    '<script src="/_next/static/chunks/aaa.js" async=""></script>'
    '<script src="/_next/static/chunks/bbb.js" async=""></script>'
)


def test_script_urls_are_absolute_and_unique():
    assert script_urls(PAGE, "https://map.example/") == [
        "https://map.example/_next/static/chunks/aaa.js",
        "https://map.example/_next/static/chunks/bbb.js",
    ]


def test_catalog_is_cut_out_of_surrounding_code_and_parsed():
    entries = parse_catalog(catalog_literal(CATALOG_SCRIPT))

    assert [entry.external_id for entry in entries] == [FIRST_ID, SECOND_ID]
    first = entries[0]
    assert first.source == "krasavchik"
    assert first.title == 'Screening [Go] "lead" role'
    assert first.published_on == date(2026, 11, 28)
    assert first.tags == ("интервью", "$10к+")
    assert first.url == f"https://boosty.to/itkrasavchik/posts/{FIRST_ID}"
    assert first.access_level == "Красавчик"
    assert entries[1].published_on == date(2025, 2, 3)
    assert entries[1].tags == ()


def test_script_without_catalog_gives_nothing():
    assert catalog_literal("let a=[1,2,3];") is None


def test_unclosed_catalog_is_an_error():
    with pytest.raises(CatalogNotFound):
        catalog_literal('let o=[{id:"' + FIRST_ID + '",title:"x"')


def _site(scripts: dict[str, str]) -> httpx.Client:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text=PAGE)
        return httpx.Response(200, text=scripts[request.url.path])

    return httpx.Client(transport=httpx.MockTransport(respond))


def test_catalog_is_found_in_whichever_script_holds_it():
    http = _site({"/_next/static/chunks/aaa.js": "let a=1;", "/_next/static/chunks/bbb.js": CATALOG_SCRIPT})

    entries = load_catalog(http, "https://map.example/")

    assert len(entries) == 2


def test_site_without_catalog_is_an_error():
    http = _site({"/_next/static/chunks/aaa.js": "let a=1;", "/_next/static/chunks/bbb.js": "let b=2;"})

    with pytest.raises(CatalogNotFound):
        load_catalog(http, "https://map.example/")
