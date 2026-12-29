import xml.etree.ElementTree as ET

from content_scraper.tasks.contract import Arrow, Diagram, Edge, Group, Node, NodeKind
from content_scraper.tasks.diagram import (
    GROUP_TITLE_CHAR_WIDTH,
    GROUP_TITLE_LINE_HEIGHT,
    LABEL_LINE_HEIGHT,
    TEXT_LINE_CHARS,
    TEXT_LINE_HEIGHT,
    Page,
    TextBlock,
    cells_of,
    content_differences,
    content_of,
    drawing_problems,
    drawio,
    drawio_content,
    laid_out,
    mermaid,
    mermaid_content,
    node_size,
    node_value,
    picture_of,
    ranks_of,
)
from content_scraper.tasks.render import diagram_text
from test_tasks_support import diagram


def page_cells(content: str, page: int) -> list[ET.Element]:
    return ET.fromstring(content).findall("diagram")[page].findall("./mxGraphModel/root/mxCell")


def test_shapes_close_on_one_axis_share_a_line_and_the_rest_keep_their_order():
    assert ranks_of({"a": 0.10, "b": 0.12, "c": 0.5, "d": 0.9, "e": 0.52}) == {"a": 0, "b": 0, "c": 1, "e": 1, "d": 2}


def test_the_drawing_keeps_the_arrangement_of_the_frame():
    layout = laid_out(diagram())
    inner = layout.groups["inner"]
    app, orders, db, bus = (layout.nodes[name] for name in ("app", "orders", "db", "bus"))

    assert app.x + app.width < inner.x
    assert orders.x + orders.width < db.x and db.x + db.width // 2 == bus.x + bus.width // 2
    assert db.y + db.height < bus.y


def test_two_shapes_read_at_one_spot_do_not_land_on_each_other():
    stacked = Diagram(
        title="Board",
        frame="frames/t00001.jpg",
        at_seconds=1,
        groups=(),
        nodes=(Node(id="a", label="A", kind=NodeKind.SERVICE, group=None, x=0.5, y=0.5), Node(id="b", label="B", kind=NodeKind.SERVICE, group=None, x=0.51, y=0.5)),
        edges=(),
        texts=(),
    )

    assert sorted(cells_of(stacked).values()) == [(0, 0), (0, 1)]
    assert not overlap(laid_out(stacked).nodes["a"], laid_out(stacked).nodes["b"])


def overlap(first, second) -> bool:
    return first.x < second.x + second.width and second.x < first.x + first.width and first.y < second.y + second.height and second.y < first.y + first.height


def test_no_two_shapes_overlap_and_a_group_holds_its_members():
    layout = laid_out(diagram())
    group = layout.groups["inner"]

    assert not overlap(layout.nodes["app"], group)
    inside = [layout.nodes[name] for name in ("orders", "db", "bus")]
    assert all(not overlap(first, second) for position, first in enumerate(inside) for second in inside[position + 1 :])
    assert all(box.x >= 0 and box.y >= 0 and box.x + box.width <= group.width and box.y + box.height <= group.height for box in inside)


def test_a_group_without_members_is_not_drawn():
    lonely = Diagram(
        title="Board",
        frame="frames/t00001.jpg",
        at_seconds=1,
        groups=diagram().groups,
        nodes=(Node(id="api", label="API", kind=NodeKind.SERVICE, group=None, x=0.5, y=0.5),),
        edges=(),
        texts=(),
    )

    assert laid_out(lonely).groups == {}
    assert drawing_problems(drawio([Page("Board", (), lonely)]), [Page("Board", (), lonely)]) == []


def pages() -> list[Page]:
    return [
        Page("Задача", (TextBlock("Условие", "Спроектировать <сервис> & API\nвторая строка", False), TextBlock("Схема БД", "CREATE TABLE t (\n  id int\n);", True)), None),
        Page("Дано", (), diagram()),
        Page("Моё решение", (), None),
    ]


def test_a_drawing_has_a_page_per_part_and_every_shape_and_arrow():
    content = drawio(pages())

    assert drawing_problems(content, pages()) == []
    root = ET.fromstring(content)
    assert [page.get("name") for page in root.findall("diagram")] == ["Задача", "Дано", "Моё решение"]
    board = page_cells(content, 1)
    assert {cell.get("id") for cell in board if cell.get("vertex") == "1"} == {"g-inner", "n-app", "n-orders", "n-db", "n-bus", "note-1"}
    assert sum(1 for cell in board if cell.get("edge") == "1") == 3
    assert [cell.get("id") for cell in page_cells(content, 2)] == ["0", "1"]


def test_shapes_sit_inside_their_group_and_an_arrow_inside_it_too():
    board = {cell.get("id"): cell for cell in page_cells(drawio(pages()), 1)}

    assert board["n-orders"].get("parent") == "g-inner"
    assert board["n-app"].get("parent") == "1"
    assert board["e-1"].get("parent") == "1"
    assert board["e-2"].get("parent") == "g-inner"
    assert "startArrow=classic" in board["e-2"].get("style")
    assert "cylinder3" in board["n-db"].get("style")


def test_text_with_markup_characters_survives_as_text():
    content = drawio(pages())
    task = {cell.get("id"): cell for cell in page_cells(content, 0)}
    board = {cell.get("id"): cell for cell in page_cells(content, 1)}

    assert "&lt;сервис&gt; &amp; API<br>вторая строка" in task["text-1"].get("value")
    assert "<pre>CREATE TABLE t (\n  id int\n);</pre>" in task["text-2"].get("value")
    assert board["note-1"].get("value") == "A note with &quot;quotes&quot; &amp; &lt;angles&gt;"


def test_a_broken_drawing_is_reported():
    content = drawio(pages())

    assert drawing_problems("<mxfile><diagram>", pages())[0].startswith("the file is not well-formed XML")
    assert drawing_problems(content.replace('id="n-db"', 'id="n-lost"'), pages()) == [
        "page 'Дано': cell e-2 points at target n-db, which is not on the page",
        "page 'Дано': node db of the diagram is not drawn",
    ]
    assert "the file has 3 pages, 2 were asked for" in drawing_problems(content, pages()[:2])


def test_mermaid_carries_groups_shapes_and_arrow_kinds():
    assert mermaid(diagram()) == (
        "flowchart LR\n"
        '    subgraph g1["Internal network"]\n'
        '        n2["Order service"]\n'
        '        n3[("Orders DB")]\n'
        '        n4[["Broker"]]\n'
        "    end\n"
        '    n1(["Mobile app"])\n'
        '    n1 -->|"POST /orders"| n2\n'
        "    n2 <--> n3\n"
        '    n2 -->|"order created"| n4\n'
        '    note1["A note with #quot;quotes#quot; #amp; #lt;angles#gt;"]\n'
    )


def test_the_drawing_and_the_chart_show_the_same_shapes_links_and_notes():
    board = diagram()
    drawn = drawio_content(drawio([Page("Board", (), board)]), 0)
    charted = mermaid_content(mermaid(board))

    assert drawn == charted == content_of(picture_of(board))
    assert charted.notes == ('A note with "quotes" & <angles>',)
    assert ("Order service", "Internal network") in charted.shapes and ("Mobile app", "") in charted.shapes
    assert ("Order service", "Orders DB", "", "both") in charted.links
    assert content_differences(drawn, charted) == []


def test_a_chart_that_lost_a_note_or_a_link_is_named():
    board = diagram()
    whole = content_of(picture_of(board))
    lines = [line for line in mermaid(board).splitlines() if "note1" not in line and "<-->" not in line]

    assert content_differences(whole, mermaid_content("\n".join(lines))) == [
        "lacks the link Order service <--> Orders DB",
        'lacks the note A note with "quotes" & <angles>',
    ]


def test_a_caption_of_several_lines_is_the_same_caption_in_both_renderings():
    board = Diagram(
        title="Board",
        frame="frames/t00001.jpg",
        at_seconds=1,
        groups=(),
        nodes=(Node(id="store", label="ClickStorage (TimescaleDB/Clickhouse)\nfor clicks", kind=NodeKind.DATABASE, group=None, x=0.5, y=0.5),),
        edges=(),
        texts=(),
    )

    assert drawio_content(drawio([Page("Board", (), board)]), 0) == mermaid_content(mermaid(board))
    assert mermaid_content(mermaid(board)).shapes == (("ClickStorage (TimescaleDB/Clickhouse) for clicks", ""),)


def test_a_note_or_a_frame_title_with_a_hyphen_or_a_long_word_stays_the_same_text_when_wrapped():
    board = Diagram(
        title="Board",
        frame="frames/t00001.jpg",
        at_seconds=1,
        groups=(Group(id="zone", label="Запись кликов, time-series/OLAP-хранилище и отчёты"),),
        nodes=(Node(id="a", label="A", kind=NodeKind.SERVICE, group="zone", x=0.5, y=0.5),),
        edges=(),
        texts=("Массовая запись кликов, time-series/OLAP", "https://example.com/a-very-long-address-without-any-space-in-it"),
    )

    assert content_differences(content_of(picture_of(board)), drawio_content(drawio([Page("Board", (), board)]), 0)) == []


def test_mermaid_keeps_a_plain_line_and_escapes_quotes():
    plain = Diagram(
        title="Board",
        frame="frames/t00001.jpg",
        at_seconds=1,
        groups=(),
        nodes=(Node(id="a", label='The "A"', kind=NodeKind.OTHER, group=None, x=0.2, y=0.5), Node(id="b", label="B", kind=NodeKind.WORKER, group=None, x=0.8, y=0.5)),
        edges=(Edge(source="a", target="b", label="", arrow=Arrow.NONE),),
        texts=(),
    )

    assert mermaid(plain) == 'flowchart LR\n    n1["The #quot;A#quot;"]\n    n2("B")\n    n1 --- n2\n'


def test_shapes_and_frames_without_a_caption_get_distinct_ones_marked_as_not_from_the_board():
    phones = Diagram(
        title="Board",
        frame="frames/t00001.jpg",
        at_seconds=1,
        groups=(Group(id="left", label=""), Group(id="inner", label="Internal network"), Group(id="right", label=" ")),
        nodes=(
            Node(id="user", label="", kind=NodeKind.CLIENT, group="left", x=0.1, y=0.5),
            Node(id="pay", label="Payments", kind=NodeKind.SERVICE, group="inner", x=0.5, y=0.5),
            Node(id="courier", label="", kind=NodeKind.CLIENT, group="right", x=0.9, y=0.3),
            Node(id="loose", label="", kind=NodeKind.OTHER, group="right", x=0.9, y=0.7),
        ),
        edges=(Edge(source="courier", target="pay", label="", arrow=Arrow.FORWARD),),
        texts=(),
    )

    picture = picture_of(phones)
    drawn = drawio_content(drawio([Page("Board", (), phones)]), 0)

    assert [frame.caption for frame in picture.frames] == ["зона 1 (на доске без подписи)", "Internal network", "зона 2 (на доске без подписи)"]
    assert [shape.caption for shape in picture.shapes] == ["клиент 1 (на доске без подписи)", "Payments", "клиент 2 (на доске без подписи)", "элемент 1 (на доске без подписи)"]
    assert drawn == mermaid_content(mermaid(phones)) == content_of(picture)
    assert ("клиент 2 (на доске без подписи)", "Payments", "", "forward") in drawn.links
    assert "(client)" not in drawio([Page("Board", (), phones)])
    assert "- client: клиент 2 (на доске без подписи) (в зоне «зона 2 (на доске без подписи)»)" in diagram_text(phones)
    assert "- клиент 2 (на доске без подписи) → Payments" in diagram_text(phones)


def test_a_long_caption_is_broken_into_lines_and_the_shape_grows_with_it():
    caption = "External payment service (several banks)"

    assert node_value(caption) == "External payment<br>service (several<br>banks)"
    assert node_size(caption, NodeKind.EXTERNAL)[1] > node_size("Bank", NodeKind.EXTERNAL)[1]


def test_a_frame_or_a_shape_drawn_without_a_caption_is_a_problem():
    board = [Page("Дано", (), diagram())]
    content = drawio(board).replace('value="Internal network"', 'value=""').replace('value="Mobile app"', 'value=""')

    assert drawing_problems(content, board) == ["page 'Дано': frame inner has no title", "page 'Дано': shape app has no caption"]


def test_a_frame_title_longer_than_the_frame_is_wrapped_and_the_shapes_start_below_it():
    title = "The zone of the services that the company runs itself and that the candidate may change"
    board = Diagram(
        title="Board",
        frame="frames/t00001.jpg",
        at_seconds=1,
        groups=(Group(id="own", label=title),),
        nodes=(Node(id="api", label="API", kind=NodeKind.SERVICE, group="own", x=0.5, y=0.5),),
        edges=(),
        texts=(),
    )

    layout = laid_out(board)
    frame = {cell.get("id"): cell for cell in page_cells(drawio([Page("Board", (), board)]), 0)}["g-own"]
    lines = frame.get("value").split("<br>")

    assert len(lines) > 2 and " ".join(lines) == title
    assert max(len(line) for line in lines) * GROUP_TITLE_CHAR_WIDTH <= layout.groups["own"].width
    assert layout.header >= len(lines) * GROUP_TITLE_LINE_HEIGHT and f"startSize={layout.header};" in frame.get("style")
    assert layout.nodes["api"].y >= layout.header


def test_a_paragraph_is_broken_into_lines_and_its_box_is_tall_enough_for_them():
    paragraph = " ".join(["requirement"] * 60)
    text = page_cells(drawio([Page("Задача", (TextBlock("Условие", f"{paragraph}\n\n{paragraph}", False),), None)]), 0)[2]
    lines = text.get("value").split("<br>")

    assert max(len(line) for line in lines[1:]) <= TEXT_LINE_CHARS and len(lines) > 16
    assert int(text.find("mxGeometry").get("height")) >= len(lines) * TEXT_LINE_HEIGHT


def test_a_block_of_code_is_as_wide_as_its_longest_line():
    long_line = "x" * 160
    code = page_cells(drawio([Page("Задача", (TextBlock("Schema", f"short\n{long_line}", True),), None)]), 0)[2]

    assert int(code.find("mxGeometry").get("width")) >= 160 * 7.2 + 16
    assert f"<pre>short\n{long_line}</pre>" in code.get("value")


def test_a_note_is_broken_into_lines_and_its_box_grows_with_them():
    board = Diagram(title="Board", frame="frames/t00001.jpg", at_seconds=1, groups=(), nodes=(Node(id="a", label="A", kind=NodeKind.SERVICE, group=None, x=0.5, y=0.5),), edges=(), texts=(" ".join(["note"] * 40),))
    note = {cell.get("id"): cell for cell in page_cells(drawio([Page("Board", (), board)]), 0)}["note-1"]
    lines = note.get("value").split("<br>")

    assert len(lines) >= 6 and int(note.find("mxGeometry").get("height")) >= len(lines) * LABEL_LINE_HEIGHT
