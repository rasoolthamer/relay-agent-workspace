from contextlib import contextmanager

import httpx

from relay.search_quality import ranked, score, visible_events
from relay.tools import web_search

QUERY = "من هو اخر رئيس حكم العراق"
GOOD = "العراق ينتخب رئيساً جديداً"
BAD = [
    "Google Help - Use a security key",
    "如何较为准确的测试自己的网速？",
    "Obtén un descuento para estudiantes",
    "رئيس شركة أمريكية",
    "الطقس في العراق",
]


def source(title, i):
    return {"title": title, "url": f"https://example.org/{i}"}


def test_relevance_and_roles():
    assert score(QUERY, "انتخاب الرئيس العراقي الجديد")
    assert score(QUERY, "نزار آميدي رئيساً للعراق")
    for title in BAD + [
        "رئيس الوزراء العراقي",
        "رئيس حكومة العراق الجديد",
        "رئيساً لمجلس الوزراء العراقي",
    ]:
        assert not score(QUERY, title)
    assert score("رئيس الوزراء العراقي", "رئيس مجلس الوزراء العراقي يزور بغداد")
    assert score("رئيس مجلس النواب العراقي", "انتخاب رئيس مجلس النواب العراقي")
    assert score("Python async tasks", "Handling async tasks in Python")
    assert not score("Python async tasks", "Python async tasks 如何测试")
    assert score("الذكاء الاصطناعي", "تقدم الذكاء الاصطناعي")
    assert not score("رئيس العراق 2026", "سياحة العراق 2026")


def test_later_results_and_duplicates():
    rows = [source(title, i) for i, title in enumerate(BAD + [GOOD])]
    assert ranked(
        QUERY,
        rows
        + [
            source(GOOD, 9),
            dict(title="رئيس العراق", url="https://example.org/5?utm_source=x"),
        ],
    ) == [rows[-1]]


def test_old_sources_unchanged_in_storage():
    events = [
        dict(
            kind="search_sources",
            detail=dict(sources=[source(t, i) for i, t in enumerate(BAD)]),
        ),
        dict(kind="search_sources", detail=dict(sources=[source(GOOD, 8)])),
    ]
    assert visible_events(events, QUERY, "") == [events[-1]]
    assert len(events[0]["detail"]["sources"]) == 5


def test_fallback_and_empty(monkeypatch):
    calls = []

    @contextmanager
    def stream(method, url, **kwargs):
        calls.append(url)
        title = GOOD if len(calls) == 2 else BAD[1]
        body = f"<rss><channel><item><title>{title}</title><link>https://example.org/</link></item></channel></rss>"
        yield httpx.Response(200, request=httpx.Request(method, url), content=body.encode())

    monkeypatch.setattr("relay.tools.httpx.stream", stream)
    assert web_search(QUERY)["results"][0]["title"] == GOOD
    assert len(calls) == 2
    assert web_search(QUERY)["results"] == []
