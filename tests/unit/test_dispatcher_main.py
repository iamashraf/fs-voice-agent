"""The dispatcher starts the ESL listener only with a key: it fails closed."""

import pytest

from fsva.dispatcher.main import esl_settings


def test_esl_is_off_when_no_port_is_set() -> None:
    assert esl_settings({}) is None
    assert esl_settings({"FSVA_ESL_KEY": "k"}) is None


@pytest.mark.parametrize("key", [None, "", "  "])
def test_a_port_without_a_key_stops_the_start_and_names_the_variable(key: str | None) -> None:
    env = {"FSVA_ESL_PORT": "8022", **({} if key is None else {"FSVA_ESL_KEY": key})}
    with pytest.raises(SystemExit, match="FSVA_ESL_KEY") as e:
        esl_settings(env)
    assert "refus" in str(e.value)


def test_a_port_with_a_key_gives_host_port_and_key() -> None:
    env = {"FSVA_ESL_PORT": "8022", "FSVA_ESL_KEY": "abc", "FSVA_ESL_BIND": "0.0.0.0"}
    assert esl_settings(env) == ("0.0.0.0", 8022, "abc")
    assert esl_settings({"FSVA_ESL_PORT": "1", "FSVA_ESL_KEY": "abc"}) == ("127.0.0.1", 1, "abc")
