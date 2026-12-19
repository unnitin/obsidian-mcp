---
name: capture
description: Save something into the user's Obsidian vault the way the vault is organised, adding to the right existing note before creating a new one, following its naming and folder conventions and linking people and projects. Use when the user asks to save, note down, log, jot, remember or file something in their notes or vault.
---

# Capturing into the vault

1. **Find its home first.** Look for an existing note to add to (this week's
   note, the project's note, the person's note) with `search_notes` and
   `recent_notes`. Adding to the right note beats a new one.
2. **Follow the vault's conventions.** The server's instructions may describe
   them under "About this vault". Otherwise read one or two neighbouring notes
   with `get_note_content` and match their file naming, folder, frontmatter and
   heading style.
3. **Write:**
   - `append_to_note` adds to the end of an existing note, after a blank line.
   - `create_note` makes a new one and refuses a path that already exists.
   - Date entries the way the vault does, and link people and projects as
     `[[Name]]` using the names of their existing notes (check with
     `list_indexed_files` or a search).
4. **Confirm** where it went (the note's path) and what was written.

If two homes are equally plausible, ask which before writing. Nothing here
overwrites or deletes; a mistake is fixed by editing the note in Obsidian.
