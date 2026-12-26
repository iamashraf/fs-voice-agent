from fsva.replies.sentences import SentenceSplitter


def run(text: str, **kw: bool) -> list[str]:
    sp = SentenceSplitter(**kw)
    return sp.push(text) + sp.flush()


def test_first_chunk_ends_at_a_clause_boundary_after_three_words() -> None:
    sp = SentenceSplitter()
    assert sp.push("We open at nine on Saturday, and we close at five. ") == [
        "We open at nine on Saturday,",
        "and we close at five.",
    ]


def test_clause_split_streams_token_by_token() -> None:
    sp = SentenceSplitter()
    out: list[str] = []
    for tok in ["We open", " at nine,", " and", " close at five", ". ", "Bye now."]:
        out += sp.push(tok)
    assert out == ["We open at nine,", "and close at five."]
    assert sp.flush() == ["Bye now."]


def test_only_the_first_chunk_may_end_at_a_clause() -> None:
    assert run("Sure thing now, we open at nine, and close at five, every day. Bye now.") == [
        "Sure thing now,",
        "we open at nine, and close at five, every day.",
        "Bye now.",
    ]


def test_short_clause_waits_for_more_words() -> None:
    assert run("Yes, we open at nine; come by. ") == ["Yes, we open at nine;", "come by."]


def test_clause_split_can_be_turned_off() -> None:
    assert run("We open at nine on Saturday, and we close at five. ", clause_first=False) == [
        "We open at nine on Saturday, and we close at five."
    ]


def test_dashes_and_colons_count_as_clause_boundaries() -> None:
    assert run("Here is the plan: we open at nine. ")[0] == "Here is the plan:"
    assert run("We open at nine \N{EM DASH} and close at five. ")[0] == "We open at nine \N{EM DASH}"
    assert run("We open at nine - and close at five. ")[0] == "We open at nine -"


def test_one_clause_reply_is_unchanged() -> None:
    assert run("We open at 9 a.m. on Saturday.") == ["We open at 9 a.m. on Saturday."]


def test_abbreviations_do_not_end_a_sentence() -> None:
    assert run("We open at 9 a.m. on Saturday. Dr. Smith is in. ") == [
        "We open at 9 a.m. on Saturday.",
        "Dr. Smith is in.",
    ]
    assert run("Meet Mr. Jones at St. Mary today. ") == ["Meet Mr. Jones at St. Mary today."]


def test_numbers_do_not_split() -> None:
    assert run("It costs 9.5 dollars, or 1,500 cents, at 9:30 today. ") == [
        "It costs 9.5 dollars,",
        "or 1,500 cents, at 9:30 today.",
    ]
