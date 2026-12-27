from test_interview_support import ScriptedInterviewer, card, desk_over, texts

from content_scraper.cards import Term
from content_scraper.interview.hearing import MAX_NAMES, hint_after_a_question, identifiers, names_hint, names_to_recognise
from content_scraper.interview.phrases import PHRASES

FILE_CARD = card(
    "q-lines",
    question="How do you read a large file line by line?",
    answer="Call `Files.lines(path)` inside try-with-resources and collect the counts into a ConcurrentHashMap.",
    key_points=("the stream from `Files.lines(path)` is lazy", "the stream is closed by try-with-resources"),
    bonus_points=("heavy work goes through CompletableFuture.supplyAsync",),
    terms=(Term(name="try-with-resources", explanation="A block that closes what it opened."),),
)


def test_identifiers_are_the_names_in_backticks_and_the_bare_words_that_look_like_code():
    text = "Mark it `@Transactional`, call ctx.Done(), read retention.ms or user_id, wrap with `%w`; e.g. O(1) for a map, `T` is a type."

    assert identifiers(text) == ["@Transactional", "%w", "ctx.Done()", "retention.ms", "user_id"]
    assert identifiers("gRPC over PostgreSQL with sync.WaitGroup and GOMAXPROCS") == ["gRPC", "PostgreSQL", "sync.WaitGroup"]
    assert identifiers("Обычный текст без кода, i.e. ничего.") == []


def test_the_names_of_a_card_are_its_terms_and_the_identifiers_of_its_question_points_and_answer_each_once():
    assert names_to_recognise(FILE_CARD) == (
        "try-with-resources",
        "Files.lines(path)",
        "CompletableFuture.supplyAsync",
        "ConcurrentHashMap",
    )
    crowded = FILE_CARD.model_copy(update={"answer": " ".join(f"`call{number}()`" for number in range(60))})
    assert len(names_to_recognise(crowded)) == MAX_NAMES


def test_the_hint_for_an_interview_answer_is_the_question_and_the_names_and_a_card_without_names_adds_nothing():
    frame = PHRASES["ru"].answer_mentions

    assert hint_after_a_question("Как читать файл?", FILE_CARD, frame) == (
        "Как читать файл? В ответе встречаются: try-with-resources, Files.lines(path), CompletableFuture.supplyAsync, ConcurrentHashMap."
    )
    assert hint_after_a_question("Как читать файл?", card("q-plain"), frame) == "Как читать файл?"
    assert names_hint(("Runtime", "runtime", "", "sync.Map")) == "Runtime, sync.Map"
    assert names_hint(()) is None


def test_the_recogniser_gets_the_names_of_the_card_and_the_owner_is_shown_none_of_them(tmp_path):
    desk = desk_over(tmp_path, (FILE_CARD,), ScriptedInterviewer())

    shown = [said for message in ("/language en", "/length 1", "/begin", "/start") for said in texts(desk.handle(message))]

    assert desk.listening().hint == (
        "Tell me, How do you read a large file line by line? "
        "The answer mentions: try-with-resources, Files.lines(path), CompletableFuture.supplyAsync, ConcurrentHashMap."
    )
    assert all(name not in said for said in shown for name in ("Files.lines", "CompletableFuture", "ConcurrentHashMap", "try-with-resources"))


def test_in_study_the_recogniser_gets_the_names_of_the_card_being_asked_next_to_the_hints_of_the_step(tmp_path):
    desk = desk_over(tmp_path, (FILE_CARD,), ScriptedInterviewer())
    for message in ("/learn 1", "/study"):
        list(desk.handle(message))
    for_the_retelling = desk.listening().hint

    list(desk.handle("The stream is lazy and has to be closed."))

    assert for_the_retelling == "try-with-resources, Runtime"
    assert desk.listening().hint == "try-with-resources, Runtime, Files.lines(path), CompletableFuture.supplyAsync, ConcurrentHashMap"
