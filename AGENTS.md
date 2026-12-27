# content-scraper Agent Contract

Turns a link to an interview post the owner is subscribed to into notes in the owner's Notion knowledge base, and remembers what was already processed.

## Pipeline

`catalog -> fetch -> transcribe -> extract -> publish`, one registry row per post, `Status` in `models.py` names the last finished step.

| Step | Contract (`contract.py`) | Module | Reads | Writes |
| --- | --- | --- | --- | --- |
| catalog, fetch | `Source` | `sources/` | the source site | `Store.save_post` |
| transcribe | `Transcriber` | `stages/transcribe.py` | `FetchedPost.media` | `Store.save_transcripts` |
| extract | `Extractor` | `stages/extract.py` | post text, transcripts, topic list | `Store.save_notes` |
| publish | `Publisher` | `stages/publish_notion.py` | notes | Notion |

`cli.py` and the pipeline that chains the steps belong to the maintainer. A stage module does not import another stage module and does not touch the registry: it takes the contract types in and returns them.

Changing `models.py`, `contract.py`, `store.py`, `registry.py` or `cli.py` from a stage branch is not allowed. If the contract does not fit, stop and tell the maintainer what is missing.

## Cards

`cards.py` is the contract between the knowledge base and what reads it. `data/cards.json` holds every question once as a `Card` with an id that never changes between runs, whether it comes from interviews or from a note the owner wrote in Notion; `load_cards` is the only way a reader gets the base, and `fingerprint` tells a reader that the wording of a card changed. A note of the owner that asks what an interview card asks names that card in `same_as`. The file belongs to the knowledge-base side; the readers (`content_scraper/interview`, `content_scraper/study`) never write it and keep their own state under `data/` keyed by the card id. `cards.py` belongs to the maintainer: if a field is missing, stop and say which.

A reader package starts with `python -m content_scraper.<package>` and does not edit `cli.py`.

## Content rules

- Only posts the source reports as accessible (`has_access`) are stored. No step looks for another way to a post the subscription does not open.
- `data/` holds everything fetched or derived and is never committed. Fixtures in tests are synthetic: no real post text, transcript or media.
- A `Note` is a question that was asked at the interview plus a short answer written anew for the knowledge base. It is not the author's wording, a retelling of the post or an edited transcript. `correction` says in one or two sentences what in the answer given at the interview was wrong or shaky, or is `None`.
- A note is written in the language the interview is held in; nothing is translated. `answer` and `correction` use blank lines between paragraphs, `- ` for list items, backticks for code names and a fenced block for a code fragment, nothing else.
- Transcripts and downloaded recordings are working files under `data/`. They are never published, quoted in notes or committed.
- Every published note keeps the interview date and the link to the source post.

## Secrets

`BOOSTY_AUTH_COOKIE` (the value of the `auth` cookie of boosty.to) or `BOOSTY_ACCESS_TOKEN`, `NOTION_TOKEN`, `NOTION_ROOT_PAGE_ID` (the hard skills page) and `NOTION_SOFT_PAGE_ID` (the soft skills page) come from the environment (`uv run --env-file .env ...`). A missing one is an error that names the variable. Never print, log or store their values.

The extract step runs through the locally installed Claude Code (`claude`), signed in with the owner's subscription; `ANTHROPIC_API_KEY` is needed only for the SDK path, which the CLI does not use.

## Commands

- `content-scraper catalog` reads the club map into the registry.
- `content-scraper sync` is the one command after new posts appear: it reads the catalog, fetches what is new and open, classifies it, takes every post that has unfinished steps through them and prints what is new by kind, what was processed, what failed and why, and what needs the owner's decision (a recording on another site, posts closed by the subscription level). It does not touch the cards; `content-scraper base` is the next step. A second run in a row does nothing new.
- `content-scraper list [--since DATE] [--tag TAG] [--status STATUS] [--kind KIND] [--state STATE] [--made-by-another STEP]` shows for each post its kind and stage, how far it got on the route of its kind and why it stopped. `--made-by-another notes` lists the posts whose notes were made by another prompt or model than the current ones.
- `content-scraper fetch [--since DATE] [--tag TAG] [--limit N]` stores the text of posts the subscription opens.
- `content-scraper classify` gives every fetched post without a kind one; `classify --post ID --kind KIND [--stage STAGE]` sets it by hand and the model never overrides the owner.
- `content-scraper run URL... [--from STEP | --again]` takes posts from their links through the steps of their kind and resumes from the first unfinished one; `--from notes` takes the notes again without a download or a transcription, `--again` starts from the fetch. `run --pending` does it for every post with unfinished steps, `--through STEP` stops each post after that step. A failed step is recorded with its reason and the batch goes on.
- `content-scraper experience [--workers N]` takes the experience notes for every transcribed interview that has none yet, several interviews at a time.

A post has a kind (`Kind` in `models.py`: interview with a stage, mock, retrospective, tasks, lecture, club_call, english_club, text, announcement, other) and its steps are recorded one by one in the registry (`Step`: fetch, assets, transcribe, notes, publish, soft, experience). An interview or a mock goes through all of them; a recruiter screening or a behavioural interview skips `notes` and `publish`; a post without a recording skips the steps that need speech; an interview whose recording is on another site waits for the owner's decision; every other kind stops after `assets` and no question is taken from it. `assets` saves the images of a post next to its media and its attachments under `data/attachments/<source>/<post id>/` with `index.json` (file name, type, the file with the extracted text or the reason there is none); attachments are only read, never run, and an archive is never unpacked to disk. `experience` writes `data/experience_notes/<source>/<post id>.json`: questions about the candidate's experience, a recruiter's screening questions and the questions the candidate asked the company, each with what it checks, what a strong answer contains and an outline of how the candidate built the answer, without names, amounts of money or personal data. Which model and prompt version made the transcripts, notes, answers and experience notes of a post is kept in `data/provenance/<source>/<post id>.json`. Signed media links of a stored post live a day: a step that downloads fetches the post again when they have expired or when a download is refused with 400 or 403. A Boosty token that the API no longer accepts stops the command before any post is marked as closed.
- `content-scraper soft` takes the behavioural questions asked in English from every transcribed interview, merges the same question from different interviews into one and rewrites the page «Behavioral questions (English)» under the soft skills page. An answer retells in new wording how the candidate answered; the answers of one interview are taken once and kept in `data/soft_answers`.

- `content-scraper cards [--regroup] [--workers N]` builds `data/cards.json` from the notes and the behavioural answers already extracted and from the owner's handwritten notes in Notion, which it only reads (GET). The same question from different interviews, in Russian or in English, becomes one card with every occurrence; after the cards are written, the cards of one subtopic are compared once more and the same question is merged under the older id. A technical card with one note keeps the note's question and answer; a card with several notes gets one answer written from them. A behavioural card carries the retelling of one candidate's answer in new wording, the author's when there is one; a retelling that repeats ten words of the transcript in a row is refused. `key_points` are the two to four things without which an answer does not pass, `bonus_points` what makes it strong; one term has one explanation on every card of a language. The owner's notes come from the topic pages under `NOTION_ROOT_PAGE_ID` (without the section «Вопросы с собеседований») and from the soft skills page with the pages nested in them: a line that asks something with the owner's answer under it becomes a card with `origin` `owner_note` whose answer is the owner's text as written; other text is skipped and counted. A page is read anew only when its `last_edited_time` changed; the last reading is kept in `data/owner_notes`. A note and an interview card on the same question stay two cards and are counted as a pair. A topic takes its subtopics from `card_prompts.SUBTOPICS`, a topic that is not there from the headings of the owner's page; a topic with neither stops the run. Ids come from the ledger `data/cards_ledger.json`: a known note keeps its card, a new note is compared only with what is already there, merged cards keep the older id. Every model reply is kept in `data/cards_cache` by its input, so a rerun asks only about what changed. `--regroup` forgets the stored grouping (not the ids) and is meant for a changed grouping instruction.

- `content-scraper verify [--workers N] [--limit N]` checks the theory, code and design cards against primary sources through the Claude Code CLI, which gets its web tools for this step only, and writes the verdict into `data/cards.json`: `confirmed`; `corrected`, when an interview card was wrong and its answer, points, common mistake and terms were rewritten under the same id; `disputed`, when the sources disagree, the claim cannot be settled or the owner's own note is wrong (a note is never rewritten). `sources` holds the pages that were opened; a verdict that cites no opened page, cites a page that was not opened or cites a question-and-answer site is refused and the card waits for the next run. Behavioural and experience cards are not fact-checked and stay `unchecked`. Verdicts are kept per card in `data/verification` with the fingerprint of the card they were given for and the one-line reason in the language of the card, which a corrected or disputed card carries as `verification_note` next to the day of the check in `verified_on`, so a card is checked once until its text changes and `cards` puts the verdicts back after a rebuild. Cards a lesson in `data/study/lessons` disagrees with go first, then cards asked only at interviews that ended in a rejection, then interview cards by how often they were asked, then the owner's notes. `--report` prints the counts and the corrected and disputed cards with their reasons, `--gold` runs the pass over the forty cards of `stages/verification_gold.json` (ten of them altered to be wrong) and prints the agreement, `--repeat N` checks N already checked cards once more and prints how many verdicts differ.

- `content-scraper database` publishes the interview cards of `data/cards.json` as the Notion database «Карточки с собеседований» under `NOTION_ROOT_PAGE_ID`: one row per card with its properties and the card in the page body; the owner's notes get no rows. A row is found by its card id and updated in place, only the properties or the sections of the body that changed; what the owner added to a row stays. A retired card keeps its row, marked as retired with a link to its successor. A run without changes sends no write request. The sections «Вопросы с собеседований», the page «Behavioral questions (English)» and the owner's blocks are not touched.

- `content-scraper base [--workers N]` brings the base up to date after `run` and `soft` took a new interview: `cards`, then `verify` for the new and changed cards, then `database`.

- `python -m content_scraper.interview local --kind {technical,design,behavioural,recruiter,mixed} --language {ru,en} (--questions N | --minutes N) [--topic T] [--subtopic S] [--voice]` runs a mock interview over the cards in the terminal; a line is the answer as text or a path to an audio file. The reference answer is shown only after the debrief.
- `python -m content_scraper.interview study [--learn "Topic::Subtopic"] [--daily N]` runs a study session in the terminal: a lesson or a refresher, the retelling, the question, the next review by FSRS.
- `python -m content_scraper.interview bot` serves both over Telegram by long polling to the one user in `TELEGRAM_OWNER_ID` with the token in `TELEGRAM_BOT_TOKEN`; voice messages are recognised locally.
- `python -m content_scraper.interview check` says what the interviewer lacks to run and exits with 1 when anything is missing: the cards file and its version, the study state, `claude`, `ffmpeg`, the system voices, the Whisper model in the cache and, when both Telegram variables are set, whether Telegram accepts the token. When nothing is missing it prints one line. It never prints the token.
- `python -m content_scraper.study` is the study engine alone, with `topics`, `choose`, `limit`, `queue`, `progress`, `lessons` and `start`.

The interviewer keeps its sessions in `data/interview`, the study engine keeps the schedule, the owner's stories and the lessons in `data/study`. A card marked disputed is neither asked nor taught until it is resolved.

## Code rules

- No comments, no docstrings that restate the signature, no fallbacks: an unexpected shape is an error, not a default.
- Tests run offline with `uv run pytest`; network and model calls are replaced at the HTTP or client boundary.
- Add dependencies with `uv add`. Do not install system packages; name the command for the owner instead.
- Commit to your own branch with a subject-only message. Do not push.
