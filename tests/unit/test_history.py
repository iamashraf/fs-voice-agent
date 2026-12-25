from fsva.session.history import SpokenSentence, heard_text


def test_full_sentences_kept_partial_sentence_trimmed_by_time() -> None:
    sents = [
        SpokenSentence("Our hours are nine to five.", duration_ms=1200, heard_ms=1200),
        SpokenSentence("We are closed on Sundays and holidays.", duration_ms=1400, heard_ms=700),
        SpokenSentence("Anything else?", duration_ms=400, heard_ms=0),
    ]
    text, complete = heard_text(sents)
    assert not complete
    # 7 words, half played -> 3 words
    assert text == "Our hours are nine to five. We are closed"


def test_nothing_heard_gives_empty_text() -> None:
    text, complete = heard_text([SpokenSentence("Hello there.", duration_ms=400, heard_ms=0)])
    assert (text, complete) == ("", False)


def test_everything_heard_is_complete() -> None:
    text, complete = heard_text([SpokenSentence("Hi.", 200, 200), SpokenSentence("Bye.", 200, 220)])
    assert (text, complete) == ("Hi. Bye.", True)
