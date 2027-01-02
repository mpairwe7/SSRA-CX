# ADR-068: One Check Decides What Voice May Do, and Sound Leaves SSRA Only With a Yes

- **Status:** Accepted for reference mode. Production stays closed for every language until its evidence is approved (`OQ-008`).
- **Date:** 2027-01-02
- **Deciders:** Product owner (voice must be trustworthy); SSRA Assist engineering (how)
- **Reversal Cost:** Low. One function, two fields in the requests, and the voice part of the page.
- **Linked Open Questions:** `OQ-004`, `OQ-008`, `OQ-022`
- **Changes:** [ADR-025](./0025-voice-launch-evidence-and-truthful-call-records.md): where the evidence is checked. [ADR-027](./0027-voice-multiturn-continuity-echo-guard-and-barge-in.md): how long words count as an echo, and the recogniser of the page. [ADR-033](./0033-sunbird-faster-whisper-primary-cpu-asr.md): when an outside recogniser may answer.
- **References:** [ADR-048](./0048-limits-for-visitors-and-verified-callers.md), [ADR-055](./0055-stop-switches-shared-limits-and-caller-watch.md), [ADR-056](./0056-compressed-decoder-made-while-the-image-is-built.md)

---

## 1. Problem Statement

A voice says more about a person than the same words in writing, and a stop that holds only in some places is no stop. Four questions need one answer each:

- May voice be used now, in this language, for this purpose? Each voice route had its own part of the answer.
- Who hears the recording? The server could pass it to a cloud service, and the page could start the recogniser of the browser, which may send the sound to the maker of the browser.
- Which words may the service say aloud? Spoken words with the name of SSRA sound official.
- Is the microphone open only while the person wants it?

## 2. Options Considered

**Who decides what voice may do**

- *Each route checks what it needs.* A new route can forget a part. Not chosen.
- **Chosen:** one function, `voice_access`. It gets the staff stop, the recognisers, the evidence and the yes, and gives one reason.

**What the page does without SSRA's own recogniser**

- *It uses the recogniser of the browser after a question.* The page cannot know where that one sends the sound, so the question could not say it. Not chosen.
- **Chosen:** the page has one way for a recording, the server of SSRA. Without it, the person types.

**How the service knows its own words**

- *It keeps each answer for a while and looks it up.* That is one more store with answers to persons. Not chosen.
- **Chosen:** the answer carries a signature over its words. Nothing is stored.

## 3. Decision

**One check (`services/voice/src/ssra_voice/access.py`)**

- It looks at these points in this order: the staff stop, a recogniser that lists the language, the evidence for the language, and the yes of the speaker. A recogniser, a language, evidence or a yes that is not known is a refusal.
- Whether staff have stopped voice comes from the stop switches. ADR-055 says what holds while their store does not answer.
- Recognition, reading aloud, every turn of a call, and the status ask this function. Reading aloud hears nobody, so only the staff stop counts for it.
- The speech server lists its languages at `/healthz`. Until it has done so, it gets no recording. What the server said holds for 5 seconds at most, and a recording that failed makes the service ask again at once. A server that is gone or whose circuit is open lists nothing. A server that is only slow to answer is at work and keeps its list.
- In a call, each turn is checked in its own language. The fixed replies and the voice follow that language. A voice that the caller has chosen comes back with its language.
- `GET /v1/voice/status` has one row for each language in `voice`: `listens`, `place` (`ssra` or `outside`) and `reason`. `speech_engines` says "not available" while staff have stopped voice.

**A yes before sound leaves SSRA**

- `POST /v1/voice/asr` has `outside_agreed`. Without it, no recording goes to Cloudflare or Google, whatever `FLAG_CLOUDFLARE_FALLBACK` says. The rules of `OQ-004` stay as they are.
- The page asks in the language of the person, names both companies, and says that typing works too. It asks before the microphone opens.
- A yes holds for one language in one conversation, and it is not stored. A new or another conversation, another language and signing out ask again. A recording that ends while another conversation is open is not sent without a yes there.
- The page sends the yes only for a language that SSRA cannot recognise itself.
- If SSRA's recogniser fails during a conversation, the page reads the status again. It asks about the outside service if there is one, and offers typing if not.
- While voice is stopped, the page does not ask. It says that voice is off.
- If the recogniser is busy, the server says `busy`, and the page sends the same recording again, three times at most. Then it offers typing.

**A spoken question stays a spoken question**

- A turn has the field `is_spoken`. The runtime refuses a spoken turn if staff have stopped its channel or voice.
- The web server sets the channel of every question from the page to `web`, whatever the browser sends. So a stop of the web channel holds for spoken questions too.
- Dictated words make a spoken question too. A draft counts as spoken from the moment dictated words are put into the message box until it is sent or the box is empty, also when the person edits it. It keeps its mark through Send and "Try again", when it goes with the person to another conversation, and when the browser brings it back. An empty box has no mark, so a new conversation starts without one.
- The field changes nothing else: the answer, its card, its sources, the limits and the memory are the same as in writing. The audit event of the turn has it. A question that is tried again stays spoken.

**Words that may be read aloud**

- `POST /v1/voice/tts` takes the words of an answer together with its `speech_proof`, or one of the fixed texts of the service. Everything else gets `403`.
- Every answer gets its proof in the same place: `/v1/turns`, `/v1/turns/batch`, and `speechProof` at the end of `/v1/agui/stream`, there for the parts of the text joined with one space.
- The proof is an HMAC over the exact words, the language and the end of its time, 10 minutes later. Its key is made from `SSRA_CONFIRM_HMAC_SECRET`, so there is no new secret. In reference mode without that secret, each process makes its own key.
- A text that is too long to be spoken ends at a whole sentence.

**The microphone**

- On the page, words count as an echo only if all of this is true: there are four or more, nearly all of them are in the answer, and the recording began at most 3 seconds after the end of the answer. After an echo the page says so, asks for the question again and opens the microphone.
- After the person has interrupted the answer, nothing counts as its echo.
- On a telephone line the microphone is open while the assistant speaks. There, shorter pieces of the answer count as an echo too, until 450 ms after it.
- When the page is hidden, the microphone closes and a recording that has not been sent is thrown away. Only the person opens it again.
- If the page is hidden while it waits for the status, the microphone does not open.
- A new language in the call window is checked before the next recording.
- With the pause setting "Off", a recording in voice mode or in the call window does not end after a few seconds. The person ends it, and then it is sent. After 15 seconds, the longest recording of the page, it ends by itself. Nothing is sent then: voice mode and the call window close, the words are added to the message box, and the page says so. The person can dictate more, and Send sends everything in order.
- Voice mode reads its answers aloud, but it does not change the setting "Auto-narrate replies" of the person.

## 4. Consequences

- A language that SSRA's recogniser does not list, such as Arabic, needs a yes where an outside service is set up. Elsewhere it is typed.
- Dictation needs the evidence for the language too. In production no language has it yet, so the page offers typing there.
- Browsers without `MediaRecorder` have no voice input.
- Words are shown when a recording has ended, not while the person speaks.
- A program that reads other texts aloud through `/v1/voice/tts` gets `403`. It has to send an answer with its proof.
- A call without a recogniser of SSRA gets its words from the telephone line. Then the evidence decides alone.

**Known limits**

- A page that has been open for a while learns of a staff stop after 30 seconds at most. The server refuses at once, so nothing is recognised in between.
- If a recording begins within 3 seconds after an answer that nobody interrupted, a question of four or more words that are nearly all in that answer counts as an echo. The page says so and asks for it again.
- The call window has no button that sends a recording. With the pause setting "Off", the words of a call always go to the message box.
- The short replies of a call about speed and about the end of the call exist in English only (`OQ-008`).
- The Arabic and Juba Arabic words of the question wait for a speaker (`OQ-008`).

## 5. Confirmation

- `services/agent-runtime/tests/test_voice_access.py`: each route in each state, the status for each language, a second language in one call, a recogniser that is gone or at work, spoken questions under each stop, and which addresses got a recording.
- `services/agent-runtime/tests/test_spoken_texts.py`: changed words, another language, an old proof and no proof are refused, and the answers of all three routes can be read aloud.
- `tests/browser/voice.spec.ts`: a made-up microphone and speech server. Each refusal, the question, both answers and how long a yes holds, a recogniser that is busy or dies, what a spoken question says, a dictated draft, the pause setting "Off" with a recording of the longest time and a second one, an echo, the last millisecond of the 3 seconds and the first one after them, an interruption, the person's own setting, and a hidden page.
- `apps/web/tests/bff-limits.test.mjs`: the channel of a question from the page is always `web`, and only `true` makes it a spoken one.
- `services/voice/tests/test_voice.py` and `packages/chat-ui/tests/chat-ui.test.ts`: the 3 seconds and the four words.
- `tools/verify_frontend_budgets_and_a11y.py`: the page asks for the status and has no recogniser of the browser. `evals/suites/test_frontend_verifier.py`: it finds that recogniser under both of its names.
- `tools/run_call_receptionist_hf_regression.py`: after each deployment, an answer is spoken with its proof and refused without it, two fixed texts are spoken and recognised, and the time of recognition is printed. Each run adds a silence of random length to the recordings that it sends, because the guard against replayed recordings refuses the same bytes for 300 seconds (`services/voice/tests/test_speech_limits.py`).
