"""Wikilink parsing, resolution and backlinks."""

from __future__ import annotations

from obsidian_search.vault.links import Link, LinkResolver, backlinks, parse_links

FILES = [
    "People/Ada.md",
    "Projects/Engine.md",
    "Projects/Archive/Engine.md",
    "Inbox/Ada.md",
    "Attachments/diagram.png",
    "Top.md",
]


class TestParse:
    def test_forms(self) -> None:
        text = "See [[Ada]], [[Projects/Engine#Budget|the budget]] and ![[diagram.png]]."
        assert parse_links(text) == [
            Link("Ada"),
            Link("Projects/Engine", heading="Budget", alias="the budget"),
            Link("diagram.png", embed=True),
        ]

    def test_code_is_not_parsed(self) -> None:
        text = "`[[NotALink]]`\n```\n[[AlsoNot]]\n```\nBut [[Real]] is."
        assert [link.target for link in parse_links(text)] == ["Real"]

    def test_block_references_keep_the_note(self) -> None:
        assert parse_links("[[Ada#^abc123]]") == [Link("Ada", heading="^abc123")]


class TestResolve:
    def setup_method(self) -> None:
        self.r = LinkResolver(FILES)

    def test_a_bare_name_prefers_the_linking_notes_folder(self) -> None:
        assert self.r.resolve("Ada", source="Inbox/Today.md") == "Inbox/Ada.md"
        assert self.r.resolve("Ada", source="People/Bob.md") == "People/Ada.md"

    def test_otherwise_the_shortest_path(self) -> None:
        assert self.r.resolve("engine", source="Top.md") == "Projects/Engine.md"

    def test_paths_and_partial_paths(self) -> None:
        assert self.r.resolve("Projects/Archive/Engine") == "Projects/Archive/Engine.md"
        assert self.r.resolve("Archive/Engine") == "Projects/Archive/Engine.md"

    def test_attachments_and_unknowns(self) -> None:
        assert self.r.resolve("diagram.png") == "Attachments/diagram.png"
        assert self.r.resolve("Nobody") is None
        assert self.r.resolve("No/Such/Path") is None


def test_backlinks_count_and_order() -> None:
    notes = [
        ("People/Ada.md", "I link to [[Engine]] and to myself: [[Ada]]"),
        ("People/Bob.md", "[[Ada]] twice: [[Ada#Early life]]"),  # same folder
        ("Top.md", "[[People/Ada|her]]"),  # by path
        ("Inbox/Today.md", "[[Ada]]"),  # same folder as Inbox/Ada.md, so not hers
    ]
    found = backlinks("People/Ada.md", notes, LinkResolver(FILES))
    assert found == [("People/Bob.md", 2), ("Top.md", 1)]
