import shutil
import xml.etree.ElementTree as ET
import zlib

import pytest

from content_scraper.cards import Outcome
from content_scraper.tasks.__main__ import listed, main
from content_scraper.tasks.contract import TASKS_VERSION, TaskFile, load_tasks
from content_scraper.tasks.files import DRAWIO_APP, overflowing_text, pdf_page_sizes, problems_of, store, task_directory
from content_scraper.tasks.inventory import Found, Inventory, inventory_lines
from content_scraper.tasks.links import CardIndex
from content_scraper.tasks.locate import Located, Span, locate
from content_scraper.tasks.recordings import load_catalog, NoCatalog, spoken
from content_scraper.tasks.render import coding_body, design_body
from test_tasks_support import GENERATED_AT, GO_PROGRAM, ScriptedModel, cards_file, coding_task, design_task, recording

needs_go = pytest.mark.skipif(shutil.which("go") is None, reason="go is not installed")
needs_drawio = pytest.mark.skipif(not DRAWIO_APP.exists(), reason="draw.io is not installed")


def with_frames(home, task):
    for item in task.evidence:
        (home / item.frame).parent.mkdir(parents=True, exist_ok=True)
        (home / item.frame).write_bytes(b"frame")
    return task


def test_the_task_page_holds_the_task_and_the_source_and_not_the_solution(tmp_path):
    store(tmp_path, [coding_task()], True, GENERATED_AT)

    directory = task_directory(tmp_path, coding_task())
    page = (directory / "task.md").read_text(encoding="utf-8")
    assert "# Sum of a slice" in page and "Fill in sum" in page
    assert "Вопрос: May the slice be nil? Ответ: Yes, then the sum is zero." in page
    assert "https://example.test/posts/post-1" in page and "0:01:00 – 0:10:00" in page
    assert "SECRET-OUTLINE" not in page
    assert "SECRET-OUTLINE" in (directory / "solution.md").read_text(encoding="utf-8")
    assert (directory / "starter" / "main.go").read_text(encoding="utf-8") == GO_PROGRAM


def test_the_text_given_to_the_solver_has_no_source_and_no_solution():
    body = coding_body(coding_task())

    assert "SECRET-OUTLINE" not in body and "example.test" not in body
    assert "```go\npackage main" in body


def test_a_design_task_gets_its_pages_drawings_and_mermaid(tmp_path):
    store(tmp_path, [design_task()], True, GENERATED_AT)

    directory = task_directory(tmp_path, design_task())
    assert sorted(path.name for path in directory.iterdir()) == ["given-1.mmd", "solution-1.mmd", "solution.drawio", "solution.md", "steering.md", "task.drawio", "task.md"]
    task_page = (directory / "task.md").read_text(encoding="utf-8")
    assert "lockers: 10 000" in task_page and "Интервьюер добавил: Payments are out of scope." in task_page
    assert "SECRET-DESIGN" not in task_page and "two couriers" not in task_page
    assert "two couriers" in (directory / "steering.md").read_text(encoding="utf-8")
    drawing = ET.fromstring((directory / "task.drawio").read_text(encoding="utf-8"))
    assert [page.get("name") for page in drawing.findall("diagram")] == ["Задача", "Дано 1: Starting board", "Моё решение"]
    assert "SECRET-DESIGN" not in (directory / "task.drawio").read_text(encoding="utf-8")
    assert "SECRET-DESIGN" in (directory / "solution.drawio").read_text(encoding="utf-8")
    assert (directory / "given-1.mmd").read_text(encoding="utf-8").startswith("flowchart LR\n")


def test_the_design_text_for_the_solver_lists_the_supplied_material():
    body = design_body(design_task(), design_task().supplied_diagrams)

    assert "POST /cells/{id}/reserve" in body and "Starting board" in body
    assert "SECRET-DESIGN" not in body


def test_a_partial_rebuild_keeps_the_other_tasks(tmp_path):
    store(tmp_path, [coding_task("lc-0001"), coding_task("lc-0002"), design_task()], True, GENERATED_AT)

    changed = coding_task("lc-0002").model_copy(update={"title": "Sum, second edition"})
    store(tmp_path, [changed], False, GENERATED_AT)

    stored = load_tasks(tmp_path / "tasks.json")
    assert [(task.id, task.title) for task in stored.coding] == [("lc-0001", "Sum of a slice"), ("lc-0002", "Sum, second edition")]
    assert [task.id for task in stored.design] == ["sd-0001"]


def test_a_whole_rebuild_drops_tasks_that_are_no_longer_found(tmp_path):
    store(tmp_path, [coding_task("lc-0001"), coding_task("lc-0002")], True, GENERATED_AT)

    store(tmp_path, [coding_task("lc-0002")], True, GENERATED_AT)

    assert [task.id for task in load_tasks(tmp_path / "tasks.json").coding] == ["lc-0002"]


@needs_go
def test_stored_tasks_pass_validation(tmp_path):
    tasks = [with_frames(tmp_path, coding_task()), with_frames(tmp_path, design_task())]
    store(tmp_path, tasks, True, GENERATED_AT)

    assert [problems_of(tmp_path, task, render=False) for task in tasks] == [[], []]


@needs_go
def test_validation_finds_a_changed_starter_a_lost_frame_and_a_wrong_build_record(tmp_path):
    task = coding_task(starter=GO_PROGRAM.replace("return 0", "return"))
    store(tmp_path, [task], True, GENERATED_AT)
    (task_directory(tmp_path, task) / "starter" / "main.go").write_text("package main\n", encoding="utf-8")

    assert problems_of(tmp_path, task, render=False) == [
        "evidence frame frames/post-1/media-1/t00070.jpg is not on disk",
        "starter file main.go on disk differs from the task file",
        "the starter code is recorded as builds, a new build says fails",
    ]


def test_validation_finds_a_damaged_drawing(tmp_path):
    task = with_frames(tmp_path, design_task())
    store(tmp_path, [task], True, GENERATED_AT)
    drawing = task_directory(tmp_path, task) / "task.drawio"
    drawing.write_text(drawing.read_text(encoding="utf-8").replace('id="n-db"', 'id="n-gone"'), encoding="utf-8")

    problems = problems_of(tmp_path, task, render=False)

    assert "task.drawio: page 'Дано 1: Starting board': node db of the diagram is not drawn" in problems


@needs_go
def test_the_commands_list_show_and_validate_read_the_stored_tasks(tmp_path, capsys):
    home = tmp_path / "tasks"
    store(home, [with_frames(home, coding_task()), with_frames(home, design_task())], True, GENERATED_AT)

    assert main(["--data", str(tmp_path), "list"]) == 0
    listing = capsys.readouterr().out
    assert main(["--data", str(tmp_path), "show", "lc-0001"]) == 0
    blind = capsys.readouterr().out
    assert main(["--data", str(tmp_path), "show", "sd-0001", "--steering", "--solution"]) == 0
    opened = capsys.readouterr().out
    assert main(["--data", str(tmp_path), "show", "lc-9999"]) == 1
    capsys.readouterr()
    assert main(["--data", str(tmp_path), "validate"]) == 0
    checked = capsys.readouterr().out

    assert "lc-0001  complete" in listing and "sd-0001  complete" in listing and "coding tasks: 1, design tasks: 1" in listing
    assert "Fill in sum" in blind and "SECRET-OUTLINE" not in blind
    assert "two couriers" in opened and "SECRET-DESIGN" in opened
    assert "tasks checked: 2, with problems: 0" in checked


def test_the_listing_names_the_source_of_every_task():
    lines = listed(TaskFile(version=TASKS_VERSION, generated_at=GENERATED_AT, coding=(coding_task(),), design=()))

    assert "2026-05-01 Acme 0:01:00-0:10:00 https://example.test/posts/post-1" in lines[0]


def span(start: int, end: int, moments: tuple[int, ...] = ()) -> dict:
    return {
        "kind": "coding",
        "form": "read",
        "label": "A snippet",
        "programming_language": "Go",
        "start_seconds": start,
        "end_seconds": end,
        "on_screen": True,
        "moments": [{"seconds": second, "what": "shown"} for second in moments],
    }


def test_located_tasks_are_ordered_cut_to_the_recording_and_too_short_ones_dropped():
    reply = {"is_interview": True, "company": None, "stage": "technical", "outcome": "unknown", "tasks": [span(200, 900, (250, 800)), span(10, 30), span(40, 120)]}
    model = ScriptedModel({"locate": [reply]})

    found = locate(model, recording(None, seconds=300))

    assert [(task.start_seconds, task.end_seconds) for task in found.tasks] == [(40, 120), (200, 300)]
    assert [moment.seconds for moment in found.tasks[1].moments] == [250]
    assert "[0] spoken line 0" in model.asked[0].request and "A synthetic post." in model.asked[0].request


def test_the_inventory_counts_tasks_by_kind():
    design = Span.model_validate(span(100, 400) | {"kind": "design", "form": None})
    coding = Span.model_validate(span(10, 90))
    located = Located(is_interview=True, company="Acme", stage=None, outcome=Outcome.UNKNOWN, tasks=(coding, design))
    empty = Located(is_interview=False, company=None, stage=None, outcome=Outcome.UNKNOWN, tasks=())

    lines = inventory_lines(Inventory((Found(recording(None), located), Found(recording(None), empty)), ()))

    assert lines[-1] == "recordings read: 2, with tasks: 1, coding tasks: 1, design tasks: 1, failed: 0"
    assert "0:00:10-0:01:30" in lines[1] and "0:01:40-0:06:40" in lines[2]


def test_speech_is_cut_to_the_span():
    said = spoken(recording(None, seconds=60).transcript, 12, 22)

    assert said == "[10] spoken line 10\n[15] spoken line 15\n[20] spoken line 20"


def test_cards_are_indexed_by_the_post_they_were_asked_in(tmp_path):
    index = CardIndex(cards_file(tmp_path))

    assert [card.id for card in index.cards_of("post-1")] == ["q-0001", "q-0002"]
    assert index.facts_of("post-1").company == "Acme" and index.facts_of("post-2") is None
    assert index.cards_of("post-2") == []


def test_a_missing_catalog_says_which_command_makes_it(tmp_path):
    with pytest.raises(NoCatalog, match="run the catalog command first"):
        load_catalog(tmp_path / "catalog.json")


def test_the_listing_can_be_narrowed_to_a_kind_or_a_form(tmp_path):
    stored = TaskFile(version=TASKS_VERSION, generated_at=GENERATED_AT, coding=(coding_task(),), design=(design_task(),))

    assert listed(stored, "design")[-1] == "coding tasks: 0, design tasks: 1"
    assert listed(stored, None, "implement")[-1] == "coding tasks: 1, design tasks: 0"
    assert listed(stored, None, "read")[-1] == "coding tasks: 0, design tasks: 0"


def test_validation_finds_a_chart_that_differs_from_the_drawing(tmp_path):
    task = with_frames(tmp_path, design_task())
    store(tmp_path, [task], True, GENERATED_AT)
    chart = task_directory(tmp_path, task) / "given-1.mmd"
    chart.write_text("\n".join(line for line in chart.read_text(encoding="utf-8").splitlines() if "note1" not in line) + "\n", encoding="utf-8")

    problems = problems_of(tmp_path, task, render=False)

    assert problems == ['given-1.mmd: lacks the note A note with "quotes" & <angles>']


def test_page_sizes_are_read_from_a_pdf_in_page_order():
    packed = zlib.compress(b"<< /Type /Page /MediaBox [0 0 145.92 47.04] >>\n<< /Type /Page /MediaBox [ 0 0 280.08 76.08 ] >>")

    assert pdf_page_sizes(b"%PDF-1.7\n1 0 obj\n<< /Length 9 >>\nstream\n" + packed + b"\nendstream\nendobj\n") == [(145.92, 47.04), (280.08, 76.08)]


@needs_drawio
def test_text_that_does_not_fit_its_box_is_found_by_drawing_it(tmp_path):
    task = with_frames(tmp_path, design_task())
    store(tmp_path, [task], True, GENERATED_AT)
    drawing = task_directory(tmp_path, task) / "task.drawio"

    assert overflowing_text(drawing) == []

    tree = ET.parse(drawing)
    block = next(cell for cell in tree.getroot().iter("mxCell") if cell.get("id") == "text-1")
    block.find("mxGeometry").set("height", "20")
    tree.write(drawing, encoding="utf-8")

    assert overflowing_text(drawing) == ["page 'Задача': the text of text-1 does not fit its box"]
