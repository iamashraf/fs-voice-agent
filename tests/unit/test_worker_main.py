from fsva.worker.main import _agents


def test_agents_list_strips_whitespace_and_drops_empty_entries() -> None:
    assert _agents({"FSVA_AGENTS": " support , billing,,  "}) == ("support", "billing")
    assert _agents({}) == ("support",)
    assert _agents({"FSVA_AGENTS": " , "}) == ("support",)
