---
name: topic-timeline
description: Trace how a topic, project or decision evolved over time across the user's dated Obsidian notes, showing when it came up, what changed and where it stands now. Use when the user asks how something evolved, for its history or timeline, when something was decided, or for the current status of a long-running thread.
---

# Topic timeline from the vault

1. **Search widely.** Several `search_notes` calls: the topic's names,
   synonyms, people involved, ticket or project ids, with `top_k` around 20.
   Then `find_related` on the most relevant note, to catch notes that use
   different words.
2. **Collect dated mentions.** For each note: its date (on every result) and
   what it says about the topic. Read a note in full with `get_note_content`
   when its passage is ambiguous.
3. **Order by date** into a timeline, one line per change:
   date — what happened — `[[Note title]]`.
4. **Summarise:** the turning points, where things stand in the latest note,
   and the open questions.
5. **Flag gaps and contradictions:** long silences, or notes that disagree
   with each other, so the user knows where the record is thin.
