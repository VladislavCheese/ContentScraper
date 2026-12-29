import shutil

import pytest

from content_scraper.cards import Outcome
from content_scraper.tasks.contract import Agreement, Build, CodingTask, DesignTask, State, Verdict
from content_scraper.tasks.inventory import Found, Inventory
from content_scraper.tasks.ledger import Ledger
from content_scraper.tasks.links import CardIndex
from content_scraper.tasks.locate import Located, Span
from content_scraper.tasks.pipeline import Builder, Work, planned, seconds_of
from content_scraper.tasks.recordings import Recording
from test_tasks_support import (
    NO_FINDINGS,
    SOLVED,
    PaintedStills,
    ScriptedModel,
    cards_file,
    coding_reply,
    design_reply,
    recording,
    two_screen_video,
)

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("go") is None, reason="ffmpeg and go are needed")


def span(kind: str = "coding", start: int = 0, end: int = 60) -> Span:
    return Span(kind=kind, form="implement" if kind == "coding" else None, label="A task", programming_language=None, start_seconds=start, end_seconds=end, on_screen=True, moments=())


def located(*spans: Span) -> Located:
    return Located(is_interview=True, company="Named in the post", stage=None, outcome=Outcome.UNKNOWN, tasks=spans)


def work(tmp_path, kind: str = "coding") -> Work:
    return Work("lc-0001" if kind == "coding" else "sd-0001", recording(two_screen_video(tmp_path)), located(), span(kind))


def builder(tmp_path, model: ScriptedModel, stills: PaintedStills | None = None) -> Builder:
    return Builder(model, stills or PaintedStills(), tmp_path / "home", CardIndex(cards_file(tmp_path)))


def test_a_coding_task_is_composed_audited_solved_linked_and_built(tmp_path):
    model = ScriptedModel({"compose": [coding_reply()], "audit": [NO_FINDINGS], "solve": [SOLVED], "link": [{"card_ids": ["q-0002"]}]})
    stills = PaintedStills()

    task = builder(tmp_path, model, stills).build(work(tmp_path))

    assert isinstance(task, CodingTask)
    assert model.stages() == ["compose", "audit", "giveaways", "solve", "link", "notes"]
    assert stills.taken == [0, 30]
    assert task.id == "lc-0001" and task.state is State.COMPLETE
    assert task.validation.audit.state is Agreement.AGREES
    assert task.validation.build.state is Build.BUILDS
    assert task.validation.sufficiency.verdict is Verdict.SUFFICIENT and task.validation.sufficiency.looks == 1
    assert task.card_ids == ("q-0002",)
    assert task.starter[0].frame == "frames/post-1/media-1/t00000.jpg"
    assert task.evidence[0].at_seconds == 0
    assert (task.source.company, task.source.outcome) == ("Acme", Outcome.PASSED)
    assert (task.source.start_seconds, task.source.end_seconds) == (0, 60)


def test_the_composer_must_open_every_frame_and_hears_the_speech_of_the_span(tmp_path):
    model = ScriptedModel({"compose": [coding_reply()], "audit": [NO_FINDINGS], "solve": [SOLVED], "link": [{"card_ids": []}]})

    builder(tmp_path, model).build(work(tmp_path))

    asked = model.asked[0]
    assert asked.frames == asked.must_open == ("t00000.jpg", "t00030.jpg")
    assert asked.frames_directory == tmp_path / "home" / "frames" / "post-1" / "media-1"
    assert "[0] spoken line 0" in asked.request and "[55] spoken line 55" in asked.request


def test_findings_of_the_audit_go_back_to_the_writer_and_are_recorded(tmp_path):
    fixed = coding_reply(statement="Fill in sum. The slice may be nil.")
    resolutions = [
        {"finding": "Given in the recording and absent from the task: the slice may be nil (second 20)", "applied": True, "reason": "said at second 20"},
        {"finding": "Not in the recording: the function name", "applied": False, "reason": "the name is on frame t00000.jpg"},
    ]
    model = ScriptedModel(
        {
            "compose": [coding_reply()],
            "audit": [NO_FINDINGS | {"omitted": ["the slice may be nil (second 20)"], "unsupported": ["the function name"]}],
            "revise": [{"task": fixed, "resolutions": resolutions}],
            "solve": [SOLVED],
            "link": [{"card_ids": []}],
        }
    )

    task = builder(tmp_path, model).build(work(tmp_path))

    assert model.stages() == ["compose", "audit", "revise", "giveaways", "solve", "link", "notes"]
    revision = model.asked[2]
    assert "1. Not in the recording: the function name" in revision.request
    assert "2. Given in the recording and absent from the task: the slice may be nil (second 20)" in revision.request
    assert task.statement == "Fill in sum. The slice may be nil."
    assert task.validation.audit.state is Agreement.DISPUTED
    assert task.validation.audit.corrections == ("Given in the recording and absent from the task: the slice may be nil (second 20) → said at second 20",)
    assert task.validation.audit.disputed == ("Not in the recording: the function name → the name is on frame t00000.jpg",)


def test_a_task_that_cannot_be_solved_gets_a_second_look_with_more_frames_and_wider_speech(tmp_path):
    unsolved = SOLVED | {"verdict": "insufficient", "missing": ["what sum returns for nil"]}
    answered = coding_reply(constraints=["For nil the sum is zero."])
    model = ScriptedModel(
        {
            "compose": [coding_reply()],
            "audit": [NO_FINDINGS],
            "solve": [unsolved, SOLVED],
            "revise": [{"task": answered, "resolutions": [{"finding": "A solver could not find: what sum returns for nil", "applied": True, "reason": "second 40"}]}],
            "link": [{"card_ids": []}],
        }
    )
    stills = PaintedStills()
    long_recording = recording(two_screen_video(tmp_path), seconds=300)

    task = builder(tmp_path, model, stills).build(Work("lc-0001", long_recording, located(), span(start=0, end=60)))

    assert model.stages() == ["compose", "audit", "giveaways", "solve", "revise", "giveaways", "solve", "link", "notes"]
    second_look = model.asked[4]
    assert "A solver could not find: what sum returns for nil" in second_look.request
    assert "[175] spoken line 175" in second_look.request and "[185] spoken line 185" not in second_look.request
    assert "[75] spoken line 75" not in model.asked[0].request
    assert task.constraints == ("For nil the sum is zero.",)
    assert task.validation.sufficiency.looks == 2 and task.validation.sufficiency.verdict is Verdict.SUFFICIENT
    assert task.state is State.COMPLETE


def test_a_task_still_unsolvable_after_the_second_look_is_incomplete_and_says_why(tmp_path):
    unsolved = SOLVED | {"verdict": "insufficient", "missing": ["the input format"]}
    model = ScriptedModel(
        {
            "compose": [coding_reply(unrecovered=["the right half of the file is cut off"])],
            "audit": [NO_FINDINGS],
            "solve": [unsolved, unsolved],
            "revise": [{"task": coding_reply(unrecovered=["the right half of the file is cut off"]), "resolutions": []}],
            "link": [{"card_ids": []}],
        }
    )

    task = builder(tmp_path, model).build(work(tmp_path))

    assert task.state is State.INCOMPLETE
    assert task.missing == ("the input format",) and task.unrecovered == ("the right half of the file is cut off",)
    assert "Из записи не удалось восстановить:\n- the right half of the file is cut off" in model.asked[3].request
    assert task.validation.sufficiency.verdict is Verdict.INSUFFICIENT


def test_a_task_the_solver_could_do_is_complete_whatever_was_inferred_or_lost(tmp_path):
    composed = coding_reply(inferred=["the question is known from the answer"], unrecovered=["one word of the statement"])
    model = ScriptedModel({"compose": [composed], "audit": [NO_FINDINGS], "solve": [SOLVED], "link": [{"card_ids": []}]})

    task = builder(tmp_path, model).build(work(tmp_path))

    assert task.state is State.COMPLETE and task.missing == ()
    assert task.inferred == ("the question is known from the answer",) and task.unrecovered == ("one word of the statement",)


def test_a_design_task_keeps_its_diagram_and_shows_it_to_the_solver_as_text(tmp_path):
    model = ScriptedModel({"compose": [design_reply()], "audit": [NO_FINDINGS], "solve": [SOLVED], "link": [{"card_ids": ["q-0001"]}]})

    task = builder(tmp_path, model).build(work(tmp_path, "design"))

    assert isinstance(task, DesignTask)
    board = task.supplied_diagrams[0]
    assert (board.frame, board.at_seconds) == ("frames/post-1/media-1/t00000.jpg", 0)
    assert [node.id for node in board.nodes] == ["app", "api"]
    solver = model.asked[3]
    assert "client: App" in solver.request and "App → API" in solver.request
    assert "A reservation table." not in solver.request
    assert model.asked[1].must_open == ("t00000.jpg",)


def test_one_failed_task_does_not_stop_the_others(tmp_path):
    def composed(question):
        if "lc-0002" in question.label:
            return coding_reply(evidence=[{"frame": "t09999.jpg", "shows": "A frame that was never given"}])
        return coding_reply()

    replies = {"compose": composed, "audit": lambda question: NO_FINDINGS, "solve": lambda question: SOLVED, "link": lambda question: {"card_ids": []}}
    first = work(tmp_path)
    second = Work("lc-0002", first.recording, first.located, first.span)

    built, failed = builder(tmp_path, ScriptedModel(replies)).build_all([first, second], workers=1)

    assert [task.id for task in built] == ["lc-0001"]
    assert len(failed) == 1 and failed[0].startswith("lc-0002 post-1: UnknownFrame") and "t09999.jpg" in failed[0]


def test_a_card_from_another_recording_cannot_be_linked(tmp_path):
    model = ScriptedModel({"compose": [coding_reply()], "audit": [NO_FINDINGS], "solve": [SOLVED], "link": [{"card_ids": ["q-7777"]}]})

    _, failed = builder(tmp_path, model).build_all([work(tmp_path)], workers=1)

    assert "UnknownCard" in failed[0] and "q-7777" in failed[0]


def test_a_recording_that_is_not_on_disk_fails_the_task(tmp_path):
    absent = Work("lc-0001", recording(None), located(), span())

    _, failed = builder(tmp_path, ScriptedModel({})).build_all([absent], workers=1)

    assert "the recording is not on disk" in failed[0]


def other_media(original: Recording, media_id: str) -> Recording:
    transcript = type(original.transcript)(media_id, original.transcript.language, original.transcript.segments)
    return Recording(original.fact, original.post_text, transcript, None)


def test_ids_are_kept_between_runs_and_a_second_upload_of_the_same_recording_is_skipped(tmp_path):
    first = recording(None, seconds=900)
    second = other_media(first, "media-2")
    spans = (span("coding", 100, 200), span("coding", 210, 300), span("design", 400, 800))
    inventory = Inventory((Found(first, located(*spans)), Found(second, located(span("coding", 105, 205), span("design", 395, 805)))), ())
    path = tmp_path / "ledger.json"

    ledger = Ledger(path)
    work_items, duplicates = planned(inventory, ledger)
    ledger.save()
    grown = Inventory((Found(first, located(span("coding", 20, 80), *spans)),), ())
    later, _ = planned(grown, Ledger(path))

    assert [item.task_id for item in work_items] == ["lc-0001", "lc-0002", "sd-0001"]
    assert duplicates == ["post-1/media-2 repeats lc-0001 at second 105", "post-1/media-2 repeats sd-0001 at second 395"]
    assert [item.task_id for item in later] == ["lc-0003", "lc-0001", "lc-0002", "sd-0001"]


def test_the_second_of_a_frame_is_read_from_its_name():
    assert seconds_of("t01234.jpg") == 1234
