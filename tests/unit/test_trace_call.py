"""tools/trace_call.py joins Kamailio, FreeSWITCH, dispatcher and worker logs for one call."""

import base64
import importlib.util
import json
import shutil
import ssl
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("trace_call", ROOT / "tools" / "trace_call.py")
assert spec and spec.loader
tc = importlib.util.module_from_spec(spec)
sys.modules["trace_call"] = tc  # dataclasses looks the module up here
spec.loader.exec_module(tc)

UUID = "174fe5a2-ea4b-46cb-aff6-2b6f95e5c356"
CID = "abc123@127.0.0.1"
KAM = f"2026-12-25T18:35:51.050000000+01:00  2(4) INFO: <script>: INVITE sip:5000@127.0.0.1:5060 from 172.29.77.250 callid={CID}\n"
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
    assert first.hop == "kamailio" and 0 < second.ts - first.ts < 0.1  # 18:35:51.05+01:00 is 17:35:51.05Z


def test_kamailio_log_read_late_still_sorts_before_the_placement_it_caused() -> None:
    late = KAM.replace(
        "51.050000000", "51.070000000"
    )  # podman stamps the line a few ms after Kamailio wrote it
    events = tc.trace({**LOGS, "kamailio": late}, CID)
    assert [e.hop for e in events][:2] == ["kamailio", "freeswitch"]


def test_exported_spans_hold_ids_and_timings_only() -> None:
    leaky = WORKER + (
        f'{{"ts":1798220166.0,"level":"info","event":"turn","call_id":"{UUID}","turn_id":4,'
        '"outcome":"completed","text":"call me on 5551234","transcript":"my card is 4111","audio_heard_ms":820}\n'
    )
    doc = tc.to_otlp(tc.trace({**LOGS, "worker": leaky}, UUID))
    text = json.dumps(doc)
    for secret in ("5551234", "4111", "172.29.77.250", "127.0.0.1", "5000@"):
        assert secret not in text, secret
    turn4 = next(s for s in doc["resourceSpans"][0]["scopeSpans"][0]["spans"] if s["name"] == "turn 4")
    keys = {a["key"] for a in turn4["attributes"]}
    assert {"outcome", "audio_heard_ms"} <= keys and not keys & {"text", "transcript"}


def test_basic_auth_is_built_from_files_and_strips_the_newline(tmp_path: Path) -> None:
    (tmp_path / "u").write_text("pk-test\n")
    (tmp_path / "p").write_text("sk-test\n")
    assert (
        tc.basic_auth(tmp_path / "u", tmp_path / "p")
        == "Basic " + base64.b64encode(b"pk-test:sk-test").decode()
    )


def test_tls_always_verifies_and_reads_the_ca_file_from_the_environment(tmp_path: Path) -> None:
    default = tc.ssl_context({})
    assert default.verify_mode == ssl.CERT_REQUIRED and default.check_hostname
    with pytest.raises(FileNotFoundError):
        tc.ssl_context({"OTEL_EXPORTER_OTLP_CERTIFICATE": str(tmp_path / "missing.crt")})
    if shutil.which("openssl"):
        crt = tmp_path / "ca.crt"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(tmp_path / "k"),
             "-out", str(crt), "-days", "1", "-subj", "/CN=test"],
            check=True, capture_output=True,
        )  # fmt: skip
        ctx = tc.ssl_context({"OTEL_EXPORTER_OTLP_CERTIFICATE": str(crt)})
        assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_root_span_carries_the_langfuse_session_id() -> None:
    doc = tc.to_otlp(tc.trace(LOGS, UUID))
    root = next(s for s in doc["resourceSpans"][0]["scopeSpans"][0]["spans"] if s["name"] == "call")
    attrs = {a["key"]: a["value"]["stringValue"] for a in root["attributes"]}
    assert attrs["langfuse.session.id"] == UUID


def test_every_span_has_langfuse_input_and_output_so_the_preview_is_not_empty() -> None:
    spans = tc.to_otlp(tc.trace(LOGS, UUID))["resourceSpans"][0]["scopeSpans"][0]["spans"]
    for s in spans:
        attrs = {a["key"]: a["value"]["stringValue"] for a in s["attributes"]}
        assert attrs.get("langfuse.observation.input"), s["name"]
        assert attrs.get("langfuse.observation.output"), s["name"]
        assert "undefined" not in attrs["langfuse.observation.output"]
        for key in ("langfuse.observation.input", "langfuse.observation.output"):
            assert not isinstance(json.loads(attrs[key]), list), (
                s["name"],
                key,
            )  # a JSON array renders as chat messages
    turn3 = next(s for s in spans if s["name"] == "turn 3")
    out = {a["key"]: a["value"]["stringValue"] for a in turn3["attributes"]}["langfuse.observation.output"]
    assert json.loads(out)["outcome"] == "completed"


REASONS = f'{{"ts":1798220151.1,"level":"info","event":"reason","call_uuid":"{UUID}","reason":"NO_CAPACITY","agent":"support"}}\n'
WORKER_REASONS = (
    f'{{"ts":1798220164.0,"level":"info","event":"reason","call_id":"{UUID}","reason":"TOOL_BLOCKED_WHEN",'
    '"tool":"end_call","text":"my card is 4111"}\n'
)


def test_reasons_show_in_the_timeline_and_in_the_hop_spans() -> None:
    logs = {**LOGS, "dispatcher": DISP + REASONS, "worker": WORKER + WORKER_REASONS}
    events = tc.trace(logs, UUID)
    text = tc.render(events)
    assert "reason=NO_CAPACITY" in text and "reason=TOOL_BLOCKED_WHEN tool=end_call" in text
    spans = tc.to_otlp(events)["resourceSpans"][0]["scopeSpans"][0]["spans"]
    hop = {s["name"]: {a["key"]: a["value"]["stringValue"] for a in s["attributes"]} for s in spans}
    assert hop["worker"]["reasons"] == "TOOL_BLOCKED_WHEN" and hop["dispatcher"]["reasons"] == "NO_CAPACITY"
    assert "reason TOOL_BLOCKED_WHEN end_call" in hop["worker"]["events"]
    assert json.loads(hop["worker"]["langfuse.observation.output"])["tool"] == "end_call"
    assert "4111" not in json.dumps(spans)  # caller text never leaves, even from a reason line


FS_LEAK = (
    f"2026-12-25 17:35:51.060000 81.10% [INFO] switch_cpp.cpp:1466 fsva_place {UUID} sip_call_id={CID}\n"
    f"2026-12-25 17:35:51.070000 81.10% [ERR] switch_cpp.cpp:1466 fsva_place {UUID} earshot start refused: -ERR CANARY_R ws://10.9.8.7:8765/x\n"
    f"2026-12-25 17:35:51.080000 81.10% [WARNING] switch_cpp.cpp:1466 fsva_place {UUID} fallback: CANARY_F http://worker.internal:9000 192.168.55.66\n"
    f"2026-12-25 17:35:51.090000 81.10% [WARNING] switch_cpp.cpp:1466 fsva_direct {UUID} fallback: NO_CAPACITY\n"
    f"2026-12-25 17:35:51.100000 81.10% [INFO] switch_cpp.cpp:1466 fsva_place {UUID} connected to worker w-CANARY_W\n"
    f"2026-12-25 17:35:51.110000 81.10% [WARNING] switch_cpp.cpp:1466 fsva_place {UUID} worker w-CANARY_W not connected\n"
    f"2026-12-25 17:35:51.120000 81.10% [INFO] switch_cpp.cpp:1466 fsva_place {UUID} something new CANARY_O\n"
)


def test_freeswitch_hop_names_are_a_closed_set_and_never_carry_log_tails() -> None:
    events = tc.trace({"freeswitch": FS_LEAK}, UUID)
    assert [tc._name(e) for e in events] == [
        "fsva_place sip_call_id",
        "fsva_place refused",
        "fsva_place fallback",
        "fsva_direct fallback NO_CAPACITY",  # exactly a Reason value: kept
        "fsva_place connected",
        "fsva_place not connected",
        "fsva_place other",
    ]
    text = json.dumps(tc.to_otlp(events))
    for leak in ("CANARY", "ws://", "worker.internal", "10.9.8.7", "192.168.55.66"):
        assert leak not in text, leak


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
