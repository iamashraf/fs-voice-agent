"""tools/trace_call.py joins Kamailio, FreeSWITCH, dispatcher and worker logs for one call."""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("trace_call", ROOT / "tools" / "trace_call.py")
assert spec and spec.loader
tc = importlib.util.module_from_spec(spec)
sys.modules["trace_call"] = tc  # dataclasses looks the module up here
spec.loader.exec_module(tc)

UUID = "174fe5a2-ea4b-46cb-aff6-2b6f95e5c356"
CID = "abc123@127.0.0.1"
KAM = f"2026-12-25T11:35:51.050000000-06:00  2(4) INFO: <script>: INVITE sip:5000@127.0.0.1:5060 from 172.29.77.250 callid={CID}\n"
FS = (
    f"2026-12-25 17:35:51.060000 81.10% [INFO] switch_cpp.cpp:1466 fsva_place {UUID} sip_call_id={CID}\n"
    f"2026-12-25 17:35:51.165351 81.10% [INFO] switch_cpp.cpp:1466 fsva_place {UUID} connected to worker w1\n"
    f"2026-12-25 17:35:52.000000 81.10% [INFO] switch_cpp.cpp:1466 fsva_place {'f' * 8}-0000-0000-0000-000000000000 sip_call_id=other\n"
)
DISP = f'{{"ts":1798220151.106,"level":"info","event":"placed","call_uuid":"{UUID}","worker_id":"w1"}}\n'
WORKER = (
    f'{{"ts":1798220151.107,"level":"info","event":"call_started","call_uuid":"{UUID}","agent":"support"}}\n'
    f'{{"ts":1798220163.242,"level":"info","event":"turn_committed","call_id":"{UUID}","turn_id":3}}\n'
    f'{{"ts":1798220165.902,"level":"info","event":"turn","call_id":"{UUID}","turn_id":3,"outcome":"completed","stt_final_ms":320}}\n'
    '{"ts":1798220170.0,"level":"info","event":"turn","call_id":"other","turn_id":1,"outcome":"completed"}\n'
    "172.29.77.3: Client protocols ['earshot'] do not overlap server-known ones ()\n"
    f'{{"ts":1798220170.543,"level":"info","event":"call_finished","call_uuid":"{UUID}","reason":"hangup"}}\n'
)
LOGS = {"kamailio": KAM, "freeswitch": FS, "dispatcher": DISP, "worker": WORKER}


def test_sip_call_id_and_uuid_find_the_same_call_across_all_four_hops() -> None:
    by_cid = tc.trace(LOGS, CID)
    by_uuid = tc.trace(LOGS, UUID)
    assert [(e.hop, e.what) for e in by_cid] == [(e.hop, e.what) for e in by_uuid]
    assert [e.hop for e in by_cid] == [
        "kamailio",
        "freeswitch",
        "dispatcher",
        "worker",
        "freeswitch",  # "connected to worker" is logged after the worker accepted the socket
        "worker",
        "worker",
        "worker",
    ]
    assert all("other" not in e.what for e in by_cid)


def test_events_are_in_time_order_and_noise_lines_are_ignored() -> None:
    ts = [e.ts for e in tc.trace(LOGS, UUID)]
    assert ts == sorted(ts)


def test_kamailio_timestamp_offset_is_honoured() -> None:
    first, second = tc.trace(LOGS, UUID)[:2]
    assert first.hop == "kamailio" and 0 < second.ts - first.ts < 0.1  # 11:35:51.05-06:00 is 17:35:51.05Z


def test_kamailio_log_read_late_still_sorts_before_the_placement_it_caused() -> None:
    late = KAM.replace(
        "51.050000000", "51.070000000"
    )  # podman stamps the line a few ms after Kamailio wrote it
    events = tc.trace({**LOGS, "kamailio": late}, CID)
    assert [e.hop for e in events][:2] == ["kamailio", "freeswitch"]


def test_unknown_call_is_empty() -> None:
    assert tc.trace(LOGS, "nope") == []


def test_otlp_is_one_trace_with_a_root_and_one_span_per_hop() -> None:
    doc = tc.to_otlp(tc.trace(LOGS, UUID))
    spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert {s["traceId"] for s in spans} == {spans[0]["traceId"]}
    assert len(spans[0]["traceId"]) == 32
    root = next(s for s in spans if s["name"] == "call")
    assert "parentSpanId" not in root
    names = {s["name"] for s in spans}
    assert {"call", "kamailio", "freeswitch", "dispatcher", "worker", "turn 3"} <= names
    assert all(s["parentSpanId"] == root["spanId"] for s in spans if s is not root)
    attrs = doc["resourceSpans"][0]["resource"]["attributes"]
    assert {"key": "service.name", "value": {"stringValue": "fs-voice-agent"}} in attrs
