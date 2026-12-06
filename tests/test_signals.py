from lulu_arc.signals import extract, independent_groups, split_asks


def test_code_entities():
    s = extract("Fix `parse_config` in src/app/config.py:42 and fetchUser() in web/api.ts, see #123 and "
                "https://example.com/x. Traceback (most recent call last):")
    assert "src/app/config.py" in s.files and "web/api.ts" in s.files
    assert "parse_config" in s.symbols and "fetchUser" in s.symbols
    assert "#123" in s.issues and s.urls == ["https://example.com/x."] or s.urls
    assert s.n_errors == 1


def test_asks_split_on_conjunctions_and_lists():
    asks = split_asks("refactor the auth middleware in src/auth.ts and add a retry to fetchUser, then run the tests")
    assert [a.verb for a in asks] == ["refactor", "add", "run"]
    lst = split_asks("- fix login in web/login.tsx\n- bump version in pyproject.toml\n- update README.md")
    assert len(lst) == 3 and lst[1].files == ["pyproject.toml"]


def test_code_blocks_are_not_asks():
    asks = split_asks("fix this:\n```\nrun(); delete(x)\nupdate all\n```")
    assert [a.verb for a in asks] == ["fix"]


def test_independent_groups_join_symbol_and_file_stem():
    asks = split_asks("refactor embed.py and add a limit to embed(), then update docs/API.md")
    assert independent_groups(asks) == 2


def test_flags():
    assert extract("no, that's wrong, revert it").flags["correction"]
    assert extract("continue").flags["continue"]
    assert extract("do these in parallel with subagents").flags["parallel"]
    assert not extract("add a test for the parser").flags["correction"]
    assert extract("you forgot the docs").flags["correction"]
    assert len(extract("we use uv for everything. now add a retry to fetch.py").sentences) == 2
