import pytest

from content_scraper.tasks.model import ModelError, Persistent, Question, Remembered, failure_of, frames_run_output
from test_tasks_support import ScriptedModel


def read(call_id: str, path: str) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": call_id, "name": "Read", "input": {"file_path": path}}]}}


def result_of(call_id: str, failed: bool = False) -> dict:
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": call_id, "is_error": failed, "content": []}]}}


def finished(output: object = None, subtype: str = "success") -> dict:
    event = {"type": "result", "subtype": subtype, "is_error": subtype != "success", "result": "text"}
    if output is not None:
        event["structured_output"] = output
    return event


def test_the_answer_is_returned_when_every_required_frame_was_opened():
    events = [read("1", "/frames/t00010.jpg"), result_of("1"), read("2", "/frames/t00020.jpg"), result_of("2"), finished({"ok": True})]

    assert frames_run_output(events, ["t00010.jpg", "t00020.jpg"], "label") == {"ok": True}


def test_an_answer_given_without_opening_a_required_frame_is_refused():
    events = [read("1", "/frames/t00010.jpg"), result_of("1"), finished({"ok": True})]

    with pytest.raises(ModelError, match="without opening t00020.jpg"):
        frames_run_output(events, ["t00010.jpg", "t00020.jpg"], "label")


def test_a_frame_that_failed_to_open_does_not_count():
    events = [read("1", "/frames/t00010.jpg"), result_of("1", failed=True), finished({"ok": True})]

    with pytest.raises(ModelError, match="without opening t00010.jpg"):
        frames_run_output(events, ["t00010.jpg"], "label")


def test_a_failed_run_is_an_error():
    with pytest.raises(ModelError, match="error_max_turns"):
        frames_run_output([finished(subtype="error_max_turns")], [], "label")


def test_a_run_without_structured_output_is_an_error():
    with pytest.raises(ModelError, match="no structured output"):
        frames_run_output([finished()], [], "label")


def test_a_run_without_a_result_is_an_error():
    with pytest.raises(ModelError, match="printed no result"):
        frames_run_output([read("1", "/frames/t00010.jpg")], [], "label")


def question(directory=None, frames=(), request="What is on the screen?") -> Question:
    return Question(stage="compose", label="label", system="system", request=request, schema={"type": "object"}, effort="high", frames_directory=directory, frames=frames)


def test_the_same_question_is_asked_once(tmp_path):
    model = ScriptedModel({"compose": [{"answer": 1}]})
    remembered = Remembered(model, "model-a", tmp_path)

    first = remembered.answer(question())
    second = Remembered(model, "model-a", tmp_path).answer(question())

    assert first == second == {"answer": 1}
    assert len(model.asked) == 1


def test_another_request_or_another_model_is_asked_anew(tmp_path):
    model = ScriptedModel({"compose": [{"answer": 1}, {"answer": 2}, {"answer": 3}]})

    Remembered(model, "model-a", tmp_path).answer(question())
    Remembered(model, "model-a", tmp_path).answer(question(request="Another request"))
    Remembered(model, "model-b", tmp_path).answer(question())

    assert len(model.asked) == 3


def test_a_frame_that_changed_on_disk_is_read_anew(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    (frames / "t00010.jpg").write_bytes(b"first picture")
    model = ScriptedModel({"compose": [{"answer": 1}, {"answer": 2}]})
    remembered = Remembered(model, "model-a", tmp_path / "cache")

    remembered.answer(question(frames, ("t00010.jpg",)))
    remembered.answer(question(frames, ("t00010.jpg",)))
    (frames / "t00010.jpg").write_bytes(b"second picture")
    changed = remembered.answer(question(frames, ("t00010.jpg",)))

    assert changed == {"answer": 2}
    assert len(model.asked) == 2


def test_a_failed_question_is_not_remembered(tmp_path):
    def failing(asked: Question) -> object:
        raise ModelError("the model did not answer")

    remembered = Remembered(ScriptedModel({"compose": failing}), "model-a", tmp_path)

    with pytest.raises(ModelError):
        remembered.answer(question())
    assert list(tmp_path.rglob("*.json")) == []


class Flaky:
    def __init__(self, failures: int):
        self.failures = failures
        self.calls = 0

    def answer(self, asked: Question) -> object:
        self.calls += 1
        if self.calls <= self.failures:
            raise ModelError(f"the connection dropped on call {self.calls}")
        return {"answer": self.calls}


def test_a_dropped_call_is_repeated():
    flaky = Flaky(failures=2)

    assert Persistent(flaky, attempts=3, pause_seconds=0).answer(question()) == {"answer": 3}


def test_a_call_that_keeps_failing_fails_after_the_last_attempt():
    flaky = Flaky(failures=5)

    with pytest.raises(ModelError, match="dropped on call 3"):
        Persistent(flaky, attempts=3, pause_seconds=0).answer(question())
    assert flaky.calls == 3


def test_the_reason_of_a_failed_run_is_taken_from_its_result():
    assert failure_of([finished(subtype="error_during_execution")]) == "subtype 'error_during_execution': text"
    assert failure_of([read("1", "/frames/t00010.jpg")]) == ""
