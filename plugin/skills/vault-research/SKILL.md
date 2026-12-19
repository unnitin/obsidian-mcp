---
name: vault-research
description: Answer a question from the user's own Obsidian notes, citing the notes it comes from. Use when the user asks about something they wrote, decided, discussed or saved ("what did I note about…", "what did we decide on…", "where did I put…", "who told me…"), or when their notes are the likely source of the answer.
---

# Answering from the vault

1. **Search before answering.** Call `search_notes` with the question as asked,
   then once or twice more with other phrasings: the key names, acronyms,
   ticket numbers or figures on their own (these match exactly), and the topic
   in plain words. When the question names a period ("last month", "in March"),
   pass `date_from` and `date_to`; when it names an area of the vault, pass
   `folder`.
2. **Read before concluding.** A passage can stop mid-thought. For the two or
   three notes that matter, read the whole note with `get_note_content`, or
   search again with `nearby` to see the passages around a hit.
3. **Check dates.** Every result carries its note's date. When notes disagree,
   the latest usually reflects where things stand; say what changed and when.
4. **Follow the threads** when a note points elsewhere: `get_links` lists a
   note's `[[links]]` and the notes linking to it, and `find_related` finds
   notes on the same subject that use different words.
5. **Answer with sources.** Cite each note relied on as `[[Note title]]` with
   its date. Quote short phrases where the exact wording matters.
6. **Say what the vault doesn't cover.** If the searches come back empty or
   off-topic, say so and what was searched for, rather than answering from
   general knowledge as if it came from the notes.
