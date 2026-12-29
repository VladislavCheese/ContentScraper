import base64
import shutil
import zlib
from urllib.parse import quote
from xml.etree import ElementTree

import pytest
from test_tasks_support import GO_PROGRAM, coding_task, design_task

from content_scraper.interview.handin import NotReadable, build_of, changed, collected, diagram_as_text, handed, lay_out
from content_scraper.interview.taskrecords import HandedFile
from content_scraper.tasks.contract import Build, CodeFile
from content_scraper.tasks.diagram import drawio
from content_scraper.tasks.render import design_task_pages

needs_go = pytest.mark.skipif(shutil.which("go") is None, reason="go is not installed")

DONE = GO_PROGRAM.replace("return 0", "total := 0\n\tfor _, value := range values {\n\t\ttotal += value\n\t}\n\treturn total")
HALF_WRITTEN = GO_PROGRAM.replace("return 0", "total := 0\n\tfor _, value := range values {\n\treturn total")


def test_the_starter_code_is_laid_out_as_working_files(tmp_path):
    written = lay_out(tmp_path / "work", coding_task())
    assert [path.relative_to(tmp_path / "work").as_posix() for path in written] == ["main.go"]
    assert written[0].read_text(encoding="utf-8") == GO_PROGRAM


def test_a_task_without_starter_code_gets_an_empty_solution_file(tmp_path):
    written = lay_out(tmp_path / "work", coding_task().model_copy(update={"starter": ()}))
    assert [(path.name, path.read_text(encoding="utf-8")) for path in written] == [("solution.go", "")]


def test_the_working_files_are_collected_and_only_the_changed_ones_count_as_the_solution(tmp_path):
    task = coding_task()
    lay_out(tmp_path, task)
    (tmp_path / "notes.txt").write_text("plan", encoding="utf-8")
    files = collected(tmp_path)
    assert [file.path for file in files] == ["main.go", "notes.txt"]
    assert [file.path for file in changed(files, task.starter)] == ["notes.txt"]


def test_a_binary_file_is_not_a_solution():
    with pytest.raises(NotReadable):
        handed("photo.jpg", b"\xff\xd8\xff\xe0")


@needs_go
def test_a_finished_solution_builds():
    assert build_of([HandedFile(path="main.go", content=DONE)], coding_task()).state is Build.BUILDS


@needs_go
def test_a_half_written_solution_fails_the_build_and_the_output_says_where():
    build = build_of([HandedFile(path="main.go", content=HALF_WRITTEN)], coding_task())
    assert build.state is Build.FAILS
    assert "main.go" in build.output


@needs_go
def test_an_untouched_fragment_shown_for_reading_is_left_out_of_the_build():
    fragment = CodeFile(path="shown.go", language="Go", content="func shown() int {\n\treturn 1\n}", frame=None)
    task = coding_task().model_copy(update={"starter": (*coding_task().starter, fragment)})
    files = [HandedFile(path="main.go", content=DONE), HandedFile(path="shown.go", content=fragment.content + "\n")]
    assert build_of(files, task).state is Build.BUILDS


def test_nothing_is_built_for_a_task_in_another_language():
    task = coding_task().model_copy(update={"programming_language": "SQL"})
    assert build_of([HandedFile(path="solution.sql", content="SELECT 1;")], task) is None


def test_a_drawio_file_is_read_as_boxes_and_arrows():
    text = diagram_as_text(HandedFile(path="mine.drawio", content=drawio(design_task_pages(design_task()))))
    assert "- Mobile app" in text
    assert "Mobile app -> Order service" in text


def test_a_packed_drawio_page_is_read_too():
    model = '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/><mxCell id="a" value="Gateway" vertex="1" parent="1"/></root></mxGraphModel>'
    packer = zlib.compressobj(wbits=-15)
    packed = base64.b64encode(packer.compress(quote(model, safe="").encode("utf-8")) + packer.flush()).decode("ascii")
    file = ElementTree.Element("mxfile")
    ElementTree.SubElement(file, "diagram", {"name": "Mine"}).text = packed
    assert diagram_as_text(HandedFile(path="mine.drawio", content=ElementTree.tostring(file, encoding="unicode"))) == "Page: Mine\n- Gateway"


def test_mermaid_and_plain_text_are_taken_as_they_are():
    assert diagram_as_text(HandedFile(path="mine.mmd", content="flowchart LR\n  a --> b\n")) == "flowchart LR\n  a --> b"


def test_a_picture_or_a_broken_drawing_is_refused():
    with pytest.raises(NotReadable):
        diagram_as_text(HandedFile(path="board.png", content="not a picture"))
    with pytest.raises(NotReadable):
        diagram_as_text(HandedFile(path="mine.drawio", content="<mxfile><diagram"))
