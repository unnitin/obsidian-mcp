---
name: weekly-review
description: Review what changed in the user's Obsidian vault over the past week, or another period they name, pulling out decisions made, open loops, follow-ups owed and themes. Use when the user asks for a weekly review, a recap of their week, what they worked on lately, or a summary of notes over a period.
---

# Weekly review from the vault

1. **List what changed:** `recent_notes` with `days` set to the period (7 by
   default), and `folder` if the user wants one area. Read the substantive
   notes in full with `get_note_content`, starting with weekly and daily notes
   and the most changed; skip near-empty ones.
2. **Pull out, citing each item as `[[Note title]]`:**
   - **Decisions** made, with their date.
   - **Open loops:** unanswered questions, unticked tasks, blocked work.
   - **Follow-ups:** what the user owes others and what others owe the user.
   - **Notable changes** to plans, people or priorities.
3. **Group by project or area**, and keep each item to a line.
4. **End with what looks unfinished or at risk**, so the user can act on it.
5. **Offer to save the review** (only if the user wants) by appending it to
   the current weekly note with `append_to_note`; it adds at the end and never
   changes what is there.
