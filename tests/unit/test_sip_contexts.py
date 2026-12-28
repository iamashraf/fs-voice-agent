"""The dialplan is three contexts, and a SIP caller reaches only the first.

fsva_public holds the entries a caller may dial. fsva_internal holds what a call is sent to
(handoff, the person queue stand-in, the fallback). fsva_test holds the test caller leg. The sofia
profile admits callers into fsva_public only, so a caller who dials dest_support or 9000 gets no route.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONF = ROOT / "freeswitch" / "conf" / "freeswitch.xml"
ENTRIES = {"^5000$", "^5001$", "^5002$"}
HANDOFF = "^fsva_to_(support|fallback)$"


def _contexts() -> dict[str, list[ET.Element]]:
    tree = ET.parse(CONF)
    return {c.get("name", ""): list(c.findall("extension")) for c in tree.iter("context")}


def _dest(ext: ET.Element) -> list[str]:
    nodes = [*ext.findall("condition"), *ext.findall("condition/regex")]
    return [n.get("expression", "") for n in nodes if n.get("field") == "destination_number"]


def test_there_are_exactly_three_contexts_and_none_is_called_default() -> None:
    assert sorted(_contexts()) == ["fsva_internal", "fsva_public", "fsva_test"]


def test_the_profile_admits_callers_into_the_public_context_only() -> None:
    xml = CONF.read_text()
    assert '<param name="context" value="fsva_public"/>' in xml
    assert xml.count('name="context"') == 1  # a second context param would override it


def test_a_caller_can_dial_the_three_entries_and_the_guarded_handoff_and_nothing_else() -> None:
    dests = {d for ext in _contexts()["fsva_public"] for d in _dest(ext)}
    assert dests == ENTRIES | {HANDOFF}


def test_public_handoff_matches_only_a_call_an_entry_already_marked() -> None:
    # The agent's transfer command may name no context, so it lands in the context the call is in.
    # A caller who dials fsva_to_support has no fsva_agent variable, so it must not match.
    (stub,) = [e for e in _contexts()["fsva_public"] if HANDOFF in _dest(e)]
    (cond,) = stub.findall("condition")
    fields = {r.get("field"): r.get("expression") for r in cond.findall("regex")}
    assert cond.get("regex") == "all"
    assert fields.get("${fsva_agent}") == "^.+$" and fields.get("destination_number") == HANDOFF
    (act,) = cond.findall("action")
    assert (
        act.get("application") == "transfer" and act.get("data") == "${destination_number} XML fsva_internal"
    )


def test_the_stub_does_not_use_a_capture_group_because_the_last_regex_run_owns_it() -> None:
    # With regex="all" the second regex has no group, so $1 may be empty: no route, every handoff hangs up.
    (stub,) = [e for e in _contexts()["fsva_public"] if HANDOFF in _dest(e)]
    assert "$1" not in ET.tostring(stub, encoding="unicode")


def test_public_extensions_match_on_the_dialed_number_only() -> None:
    # A caller_id_number or other caller-set field must never pick an extension that transfers inward.
    for ext in _contexts()["fsva_public"]:
        fields = [
            n.get("field")
            for n in [*ext.findall("condition"), *ext.findall("condition/regex")]
            if n.get("field")
        ]
        assert set(fields) <= {"destination_number", "${fsva_agent}"}, (ext.get("name"), fields)


def test_every_public_condition_carries_a_field_from_the_allowed_set() -> None:
    # A condition with no field is always true: it would run its actions for any dialed number.
    for ext in _contexts()["fsva_public"]:
        for n in [*ext.findall("condition"), *ext.findall("condition/regex")]:
            if n.tag == "condition" and n.get("regex") == "all":
                continue  # its regex children carry the fields
            assert n.get("field") in {"destination_number", "${fsva_agent}"}, (ext.get("name"), n.attrib)


def test_the_only_transfers_a_caller_can_cause_from_the_public_context_are_the_fallback_and_the_stub() -> (
    None
):
    found = sorted(
        (ext.get("name", ""), a.get("data", ""))
        for ext in _contexts()["fsva_public"]
        for a in ext.iter("action")
        if a.get("application") == "transfer"
    )
    assert found == [
        ("fsva_agent_esl", "fsva_to_fallback XML fsva_internal"),
        ("fsva_handoff_stub", "${destination_number} XML fsva_internal"),
    ]


def test_the_inbound_list_is_default_deny_with_only_the_private_ranges() -> None:
    lst = next(n for n in ET.parse(CONF).iter("list") if n.get("name") == "fsva_in")
    assert lst.get("default") == "deny"
    assert [(n.get("type"), n.get("cidr")) for n in lst.findall("node")] == [
        ("allow", "127.0.0.0/8"),
        ("allow", "10.0.0.0/8"),
        ("allow", "172.16.0.0/12"),
        ("allow", "192.168.0.0/16"),
    ]


def test_the_acl_has_no_fail_context_and_calls_are_not_password_gated() -> None:
    xml = CONF.read_text()
    (acl,) = re.findall(r'name="apply-inbound-acl" value="([^"]*)"', xml)
    assert ":" not in acl  # list:passContext:failContext would send some callers into another context
    assert '<param name="auth-calls" value="false"/>' in xml


def test_the_destinations_a_call_is_sent_to_live_in_the_internal_context_only() -> None:
    internal = {d for ext in _contexts()["fsva_internal"] for d in _dest(ext)}
    assert internal == {HANDOFF, "^dest_support$", "^dest_fallback$"}


def test_the_test_caller_is_the_only_extension_in_the_test_context() -> None:
    assert [d for ext in _contexts()["fsva_test"] for d in _dest(ext)] == ["^9000$"]


def test_the_entries_set_the_agent_before_anything_can_transfer() -> None:
    for ext in _contexts()["fsva_public"]:
        if set(_dest(ext)) & ENTRIES:
            sets = [a.get("data") for a in ext.iter("action") if a.get("application") == "set"]
            assert "fsva_agent=support" in sets, ext.get("name")


def test_every_transfer_in_the_config_and_the_scripts_names_an_existing_context() -> None:
    known = set(_contexts())
    found: list[str] = []
    for ext in ET.parse(CONF).iter("action"):
        if ext.get("application") == "transfer":
            found.append(ext.get("data", ""))
    for lua in (ROOT / "freeswitch" / "scripts").glob("*.lua"):
        text = lua.read_text()
        found += [" ".join(m) for m in re.findall(r'transfer\("(\w+)", "(\w+)", "(\w+)"\)', text)]
        found += re.findall(r'uuid_transfer " \.\. uuid \.\. " (.+?)"', text)
    assert found, "no transfer found: the test would pass for nothing"
    for data in found:
        assert data.split()[-1] in known, data


def test_no_script_test_or_doc_still_names_the_old_default_context() -> None:
    hits = []
    for base in ("freeswitch", "tests", "docs", "tools", "README.md", "compose.yaml"):
        path = ROOT / base
        files = [path] if path.is_file() else [p for p in path.rglob("*") if p.is_file()]
        for p in files:
            if p.suffix in {".py", ".lua", ".md", ".xml", ".yaml"} and p != Path(__file__).resolve():
                if re.search(r"XML default|\"XML\", \"default\"", p.read_text(errors="ignore")):
                    hits.append(str(p.relative_to(ROOT)))
    assert hits == []
