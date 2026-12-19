---
name: meeting-prep
description: Prepare a brief for an upcoming meeting, 1:1 or call from the user's Obsidian notes, covering past conversations with the people involved, open items, commitments on both sides and what to raise. Use when the user asks to prep for a meeting or 1:1, or asks what they need to know before talking to someone.
---

# Meeting prep from the vault

1. **Pin down who and what.** The people (names, nicknames, their company or
   team) and the meeting's subject. If the user named only a meeting, search
   for it to find who is in it.
2. **Gather what the notes hold:**
   - `search_notes` for each person's name and for the subject, newest first
     in mind: add `date_from` for the last few months when the history is long.
   - If a person has their own note, `get_links` on it: its backlinks are every
     note that mentions them.
   - `recent_notes` for anything about them changed this week.
3. **Read the latest two or three notes** involving them in full with
   `get_note_content`; the most recent conversation matters most.
4. **Write the brief**, only from what the notes support, citing each point as
   `[[Note title]]` (date):
   - **Last time:** when, and what was discussed.
   - **Open items:** questions, decisions pending, things blocked.
   - **Commitments:** what the user promised, and what was promised to them.
   - **Since then:** relevant changes in later notes.
   - **To raise:** suggested agenda or questions.
   Mark anything inferred rather than written down.
5. **Offer to save it** (only if the user wants): append the brief to the
   meeting's or person's note with `append_to_note`, or start one with
   `create_note`, following the vault's conventions.
