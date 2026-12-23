"""The sort key a cursor carries, so that a page never resumes under another sort."""

from src.domain.repositories.keyset import KeysetSort, sorts


class TestSorts:
    def test_an_entry_is_keyed_by_its_name_and_keeps_its_column(self) -> None:
        entries = {"title_desc": KeysetSort("title", "desc", nullable=True)}

        assert sorts(entries) == {
            "title_desc": KeysetSort("title", "desc", nullable=True, key="title_desc")
        }

    def test_a_scope_tells_two_listings_with_one_sort_name_apart(self) -> None:
        entries = {"title_asc": KeysetSort("title", "asc")}

        assert sorts(entries, scope="album:")["title_asc"].key == "album:title_asc"
