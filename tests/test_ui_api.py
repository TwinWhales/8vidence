"""하이브리드 데스크톱/웹 UI 백엔드 API 및 런처 검증 테스트."""

from __future__ import annotations

import asyncio
import json
import shutil
import urllib.request
from pathlib import Path

import pytest
from fastapi import HTTPException

import desktop_app
from ui.routes import analysis as analysis_routes
from ui.routes import results as results_routes
from ui.services.pipeline_runner import (
    PipelineRunner,
    build_live_check_command,
    state_to_dict,
)


FIXTURES = Path(__file__).resolve().parents[1] / "benchmark" / "fixtures" / "C-001-webshell"
GOLDEN = Path(__file__).resolve().parents[1] / "benchmark" / "golden" / "C-001-webshell"


def _make_sample_case(cases_dir: Path, case_id: str = "C-UI-TEST") -> Path:
    case_dir = cases_dir / case_id
    case_dir.mkdir(parents=True)
    shutil.copy(FIXTURES / "01_input.json", case_dir / "01_input.json")
    shutil.copy(FIXTURES / "02_scenario.json", case_dir / "02_scenario.json")
    shutil.copy(FIXTURES / "05_findings.json", case_dir / "05_findings.json")
    shutil.copy(GOLDEN / "06_verified.json", case_dir / "06_verified.json")
    shutil.copy(GOLDEN / "07_report.md", case_dir / "07_report.md")
    shutil.copytree(FIXTURES / "04_parsed", case_dir / "04_parsed")
    shutil.copy(FIXTURES / "errors.jsonl", case_dir / "errors.jsonl")
    return case_dir


def test_build_live_check_command_forwards_all_options() -> None:
    cmd = build_live_check_command(
        case_id="CASE-1",
        evidence="C:\\ev",
        raw="USB inserted",
        model="qwen2.5:7b",
        model_interpret="qwen2.5:14b",
        os_hint="windows_11",
        volume=2,
        force=True,
        mode="assemble",
        loop=True,
        limit=40,
        num_ctx=16384,
        max_chunks=6,
        artifacts=["$MFT", "prefetch", "  "],
    )

    assert "--case-id" in cmd and cmd[cmd.index("--case-id") + 1] == "CASE-1"
    assert "--model" in cmd and cmd[cmd.index("--model") + 1] == "qwen2.5:7b"
    assert "--model-interpret" in cmd and cmd[cmd.index("--model-interpret") + 1] == "qwen2.5:14b"
    assert "--os-hint" in cmd and cmd[cmd.index("--os-hint") + 1] == "windows_11"
    assert "--volume" in cmd and cmd[cmd.index("--volume") + 1] == "2"
    assert "--mode" in cmd and cmd[cmd.index("--mode") + 1] == "assemble"
    assert "--limit" in cmd and cmd[cmd.index("--limit") + 1] == "40"
    assert "--num-ctx" in cmd and cmd[cmd.index("--num-ctx") + 1] == "16384"
    assert "--max-chunks" in cmd and cmd[cmd.index("--max-chunks") + 1] == "6"
    assert "--loop" in cmd
    assert "--force" in cmd
    art_idx = cmd.index("--artifacts")
    assert cmd[art_idx + 1 : art_idx + 3] == ["$MFT", "prefetch"]
    assert "  " not in cmd


def test_list_cases_and_summary_and_timeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _make_sample_case(tmp_path, "C-UI-01")
    monkeypatch.setattr(results_routes, "CASES_DIR", tmp_path)

    cases_payload = asyncio.run(results_routes.list_cases())
    assert len(cases_payload["cases"]) == 1
    entry = cases_payload["cases"][0]
    assert entry["case_id"] == "C-UI-01"
    assert entry["has_report"] is True
    assert entry["has_verified"] is True
    assert entry["has_parsed"] is True

    summary = asyncio.run(results_routes.get_summary("C-UI-01"))
    assert summary["has_findings"] is True
    assert summary["has_verified"] is True
    assert summary["stats"]["passed"] == 2
    assert summary["stats"]["unverifiable"] == 1
    verdicts = {f["id"]: f["verdict"] for f in summary["findings"]}
    assert verdicts == {"F1": "passed", "F2": "passed", "F3": "warning"}
    assert summary["manifest"]["total_records"] == 5

    timeline = asyncio.run(results_routes.get_timeline("C-UI-01"))
    assert timeline["exists"] is True
    assert len(timeline["items"]) == 3
    timestamps = [item["ts"] for item in timeline["items"]]
    assert timestamps == sorted(timestamps)


def test_evidence_search_filter_pagination_and_report_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_sample_case(tmp_path, "C-UI-02")
    monkeypatch.setattr(results_routes, "CASES_DIR", tmp_path)

    all_ev = asyncio.run(
        results_routes.list_evidence("C-UI-02", artifact=None, flag=None, q=None, offset=0, limit=50)
    )
    assert all_ev["exists"] is True
    assert all_ev["total_matched"] == 5
    assert "$MFT" in all_ev["artifacts"]
    assert "evtx:Security" in all_ev["artifacts"]

    mft_only = asyncio.run(
        results_routes.list_evidence("C-UI-02", artifact="$MFT", flag=None, q=None, offset=0, limit=50)
    )
    assert mft_only["total_matched"] == 3

    flagged = asyncio.run(
        results_routes.list_evidence(
            "C-UI-02", artifact=None, flag="timestamp_mismatch", q=None, offset=0, limit=50
        )
    )
    assert flagged["total_matched"] == 1
    assert flagged["items"][0]["ref"] == "MFT#12345"

    paged = asyncio.run(
        results_routes.list_evidence("C-UI-02", artifact=None, flag=None, q=None, offset=2, limit=2)
    )
    assert paged["total_matched"] == 5
    assert len(paged["items"]) == 2

    dl = asyncio.run(results_routes.download_report("C-UI-02"))
    assert "attachment" in dl.headers["content-disposition"]
    assert "C-UI-02_07_report.md" in dl.headers["content-disposition"]
    assert len(dl.body) > 0


def test_path_traversal_rejected_in_results_and_analysis() -> None:
    with pytest.raises(HTTPException) as exc:
        asyncio.run(results_routes.get_summary("../escape"))
    assert exc.value.status_code == 400

    with pytest.raises(HTTPException) as exc2:
        asyncio.run(results_routes.download_report("a/b"))
    assert exc2.value.status_code == 400

    req = analysis_routes.AnalysisStartRequest(
        case_id="../bad", evidence=".", raw="test incident"
    )
    with pytest.raises(HTTPException) as exc3:
        asyncio.run(analysis_routes.start_analysis(req))
    assert exc3.value.status_code == 400


def test_stop_unknown_or_idle_case_errors() -> None:
    with pytest.raises(HTTPException) as exc:
        asyncio.run(analysis_routes.stop_analysis("DOES-NOT-EXIST"))
    assert exc.value.status_code == 404

    runner = PipelineRunner()
    assert runner.active_cases() == []
    with pytest.raises(KeyError):
        runner.stop("MISSING")


def test_state_to_dict_includes_options() -> None:
    runner = PipelineRunner()
    from ui.services.pipeline_runner import AnalysisState

    state = AnalysisState(case_id="X", status="stopped", options={"loop": True, "limit": 60})
    payload = state_to_dict(state)
    assert payload["status"] == "stopped"
    assert payload["options"] == {"loop": True, "limit": 60}
    assert runner.get_state("X") is None


def test_ollama_models_endpoint_handles_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(analysis_routes, "OLLAMA_TAGS_URL", "http://127.0.0.1:1/api/tags")
    res = analysis_routes.list_ollama_models()
    assert res["available"] is False
    assert res["models"] == []
    assert res["error"]


def test_desktop_server_smoke_endpoints() -> None:
    port = desktop_app._pick_port("127.0.0.1", 0)
    url = f"http://127.0.0.1:{port}"
    server, thread = desktop_app._start_server("127.0.0.1", port)
    try:
        assert desktop_app._wait_for_server(url, timeout=10.0)
        with urllib.request.urlopen(f"{url}/api/health", timeout=5.0) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8"))["status"] == "ok"
        with urllib.request.urlopen(f"{url}/", timeout=5.0) as resp:
            html = resp.read().decode("utf-8")
            assert resp.status == 200
            assert "workspace.js" in html
            assert "EVIDENCE_REF_PREFIXES" in html
        with urllib.request.urlopen(f"{url}/api/results/cases", timeout=5.0) as resp:
            assert resp.status == 200
            assert "cases" in json.loads(resp.read().decode("utf-8"))
        with urllib.request.urlopen(f"{url}/api/analysis/models", timeout=5.0) as resp:
            assert resp.status == 200
            body = json.loads(resp.read().decode("utf-8"))
            assert "available" in body and "models" in body
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)
