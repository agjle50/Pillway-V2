# Pillway-V2 — notes for Claude

Pillway is a Tkinter care-assistant app (hackathon project). "Sarah" is the chat and voice-call
assistant for diabetes / blood-pressure patients. Run it with `python ./Pillway.py`.
Code lives in `app/` (`app/pillway/...`), tests in `app/tests/` (`cd app && python -m pytest -q tests`).

## How the owner wants to work
- We are newbies: explain complex things in plain words, but keep the details.
- Act like a top-level engineer: plan, research, verify every step, write a failing test first,
  make sure nothing breaks. Show the steps.
- Every new feature or tunable number goes in `settings.toml` (and `app/config/schema.py`).
- No human phrases hardcoded in code: Sarah's lines go in `data/*.json` (mostly `data/advice.json`).
- Sarah is informal and human.
- API keys only in `API_KEY.txt` (gitignored). Never ask for secrets in chat.
- Only merge when the owner explicitly says "merge". No model names in commits or PRs.
- The owner's PC is a slow Windows CPU; they paste debug logs from `python ./Pillway.py`.

## Tech in one breath
- Speech to text: faster-whisper (CPU int8; small.en final + base.en preview), own loudness
  segmenter with an "early guess" after a short pause. Or Cloudflare (`speech_to_text_engine =
  "cloudflare"`): Deepgram Nova-3, ~0.6 s from the end of a sentence to its words (Whisper large v3
  turbo there was 2.6 s), requests side by side and raced (`app/pillway/voice/cloudflare_speech.py`).
- AI: DeepSeek chat (JSON mode). Voice: DeepSeek TTS (`app/pillway/voice/deepseek_voice.py`),
  text cleaned for speaking in `natural_voice.speech_text`.
- Conversation logic: `app/pillway/core/conversation_service.py` (check-in stages, symptom
  follow-ups, chat<->call continuity). Chat UI: `app/pillway/ui/patient/chat.py`.

## Sharing with the team
- `python app/tools/build_windows_app.py` builds `dist/Pillway/Pillway.exe` and `dist/Pillway-Windows.zip`
  (PyInstaller; no Python needed on the other PC). Keys are never packed in; settings.toml, data/ and
  ai_instructions/ sit next to the exe. `config.loader.project_root()` finds them when packaged.

## Recent history (Dec 2026)
- Fixed: hello saved as an answer; "picking up right here in the chat" repeated on every reopen;
  "where were we" on calls; instant "Sarah is responding" (now a realistic read + typing delay);
  "it" said as "I.T."; random "how bad is it, 1 to 10?"; last words like "Take care" cut off;
  chat wheel-scroll stopping ~20 px short of the top.
- Dec 10 (checked with live robot calls: real AI + voice, an AI-played patient, Whisper listening
  back to Sarah's recorded audio): monthly topics ask permission first and wait; a no, a change of
  subject or "tired/busy" lets the topic go (only its name reaches the AI); nothing new after her
  goodbye; the goodbye says where the care plan will show up (first check-in only); one question
  per reply; no word-for-word repeats; everyday tiredness isn't a symptom; "one moment" fillers
  are never cut off; breaths between sentences and paragraphs on calls.
- Reverted on purpose (PR #17 -> #18): kept-alive connections, streamed AI replies into the voice,
  early-guess fix, and a "ready step swallows the patient's news" fix (commit f3397b5). They are
  still in git history if the owner wants any back.
- Dec 10: kept-open connections are back, rewritten small (`app/pillway/net.py`, [ai]
  keep_connections_open): the AI and her voice reuse one connection and open it as a call starts.
  Live call: words-to-voice 2.9-3.3 s -> 2.4-2.8 s (voice start 1.5 s -> 1.2 s).
- Dec 10: streamed call replies are back, small: the AI's answer is streamed and her voice starts
  being made once her words ("reply") are complete, before the AI's notes ([ai] stream_call_replies;
  still only played after the safety checks). Live call: voice start 1.2 s -> 0.9-1.0 s.
- Dec 10: a no to the check-in is remembered ("No, I don't want to." wasn't heard as a no before, so
  she kept offering and took "okayokay" as a yes). For the rest of that conversation she leaves the 12
  questions alone; the patient can just ask for them, or stop half way. She offers again only in a
  conversation [check_ins] check_in_ask_again_hours (12) after the no.
- Dec 10 audit (docs/audit-2026-12-10.md) fixes: self-harm gets 988/911 (word list or AI), too much
  medicine gets the Poison Centre, sugar >= very_high + confusion/vomiting/breathing = 911, the
  check-in waits after anything urgent, typed watch-level BP and questionnaire urgent BP reach the
  pharmacist; internet down = offline replies at once ([ai] offline_cooldown_seconds) instead of
  81 s; blank message no longer sticks "responding"; task switch crash; "um" keeps her answer, words
  over Sarah kept (echo-checked), hang-up words still sent; "continue in French" switches language;
  repeated questions dropped; everyday tiredness isn't a symptom; units in the questionnaire;
  message cap; last good copy of patient files. data/buzzwords.json flag_policy is really read now.
- Dec 10: asking about something else when Sarah offers the check-in means "not now": she answers
  and stops re-offering it for that conversation (they can still ask for it). It came back next time.
