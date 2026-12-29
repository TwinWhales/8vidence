from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ui.services.progress import detect_stage


PROJECT_ROOT = Path(__file__).resolve().parents[2]

_VENV_PYTHON = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
PYTHON_EXE = _VENV_PYTHON if _VENV_PYTHON.exists() else Path(sys.executable)
LIVE_CHECK = PROJECT_ROOT / "tools" / "live_check.py"


STAGE_IDS = (
    "01",
    "02",
    "03",
    "04",
    "05",
    "06",
    "07",
)


def build_live_check_command(
    *,
    case_id: str,
    evidence: str,
    raw: str,
    model: str,
    volume: int | None = None,
    force: bool = False,
    mode: str = "assemble",
    loop: bool = False,
    limit: int | None = None,
    num_ctx: int | None = None,
    max_chunks: int | None = None,
    artifacts: list[str] | None = None,
    model_interpret: str | None = None,
    os_hint: str | None = None,
) -> list[str]:
    """``tools/live_check.py`` 실행 명령을 조립한다.

    모든 UI 실행 경로가 단일 CLI(``live_check.py``)를 경유하도록 하여
    데스크톱/웹/CLI 간 동작 차이를 원천 차단한다.
    """

    cmd = [
        str(PYTHON_EXE),
        "-u",
        str(LIVE_CHECK),
        "--case-id",
        case_id,
        "--evidence",
        evidence,
        "--raw",
        raw,
        "--model",
        model,
        "--mode",
        mode,
    ]

    if model_interpret:
        cmd += ["--model-interpret", model_interpret]

    if os_hint:
        cmd += ["--os-hint", os_hint]

    if volume is not None:
        cmd += ["--volume", str(volume)]

    if limit is not None:
        cmd += ["--limit", str(limit)]

    if num_ctx is not None:
        cmd += ["--num-ctx", str(num_ctx)]

    if max_chunks is not None:
        cmd += ["--max-chunks", str(max_chunks)]

    if loop:
        cmd.append("--loop")

    cleaned_artifacts = [item.strip() for item in (artifacts or []) if item.strip()]
    if cleaned_artifacts:
        cmd += ["--artifacts", *cleaned_artifacts]

    if force:
        cmd.append("--force")

    return cmd


def _terminate_process_tree(process: subprocess.Popen[str]) -> None:
    """실행 중인 분석 서브프로세스 트리를 안전하게 종료한다."""

    if process.poll() is not None:
        return

    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


@dataclass
class AnalysisState:
    case_id: str

    status: str = "ready"
    current_stage: str | None = None
    return_code: int | None = None

    logs: list[str] = field(default_factory=list)

    stages: dict[str, str] = field(
        default_factory=lambda: {
            stage: "waiting"
            for stage in STAGE_IDS
        }
    )

    stage_started_at: dict[str, float | None] = field(
        default_factory=lambda: {
            stage: None
            for stage in STAGE_IDS
        }
    )

    stage_completed_at: dict[str, float | None] = field(
        default_factory=lambda: {
            stage: None
            for stage in STAGE_IDS
        }
    )

    stage_elapsed_seconds: dict[str, float | None] = field(
        default_factory=lambda: {
            stage: None
            for stage in STAGE_IDS
        }
    )

    volume_candidates: list[dict[str, str | int]] = field(
        default_factory=list
    )

    options: dict[str, Any] = field(default_factory=dict)

    stop_requested: bool = False
    error: str | None = None


class PipelineRunner:
    def __init__(self) -> None:
        self._states: dict[str, AnalysisState] = {}
        self._processes: dict[str, subprocess.Popen[str]] = {}
        self._lock = threading.Lock()

    def get_state(
        self,
        case_id: str,
    ) -> AnalysisState | None:
        with self._lock:
            return self._states.get(case_id)

    def active_cases(self) -> list[str]:
        with self._lock:
            return [
                cid
                for cid, state in self._states.items()
                if state.status == "running"
            ]

    def start(
        self,
        *,
        case_id: str,
        evidence: str,
        raw: str,
        model: str,
        volume: int | None = None,
        force: bool = False,
        mode: str = "assemble",
        loop: bool = False,
        limit: int | None = None,
        num_ctx: int | None = None,
        max_chunks: int | None = None,
        artifacts: list[str] | None = None,
        model_interpret: str | None = None,
        os_hint: str | None = None,
    ) -> AnalysisState:
        options: dict[str, Any] = {
            "model": model,
            "model_interpret": model_interpret,
            "mode": mode,
            "loop": loop,
            "limit": limit,
            "num_ctx": num_ctx,
            "max_chunks": max_chunks,
            "artifacts": [a.strip() for a in (artifacts or []) if a.strip()],
            "os_hint": os_hint,
            "volume": volume,
            "force": force,
        }

        with self._lock:
            existing = self._states.get(case_id)

            if existing and existing.status == "running":
                raise RuntimeError(
                    f"Case {case_id} is already running."
                )

            state = AnalysisState(
                case_id=case_id,
                status="running",
                options=options,
            )

            self._states[case_id] = state

        thread = threading.Thread(
            target=self._run,
            kwargs={
                "state": state,
                "case_id": case_id,
                "evidence": evidence,
                "raw": raw,
                "model": model,
                "volume": volume,
                "force": force,
                "mode": mode,
                "loop": loop,
                "limit": limit,
                "num_ctx": num_ctx,
                "max_chunks": max_chunks,
                "artifacts": artifacts,
                "model_interpret": model_interpret,
                "os_hint": os_hint,
            },
            daemon=True,
        )

        thread.start()

        return state

    def stop(self, case_id: str) -> AnalysisState:
        """실행 중인 케이스의 서브프로세스 트리를 중지한다."""

        with self._lock:
            state = self._states.get(case_id)
            if state is None:
                raise KeyError(f"Unknown case: {case_id}")
            if state.status != "running":
                raise RuntimeError(f"Case {case_id} is not running.")
            state.stop_requested = True
            process = self._processes.get(case_id)

        self._append_log(state, "[8vidence] 사용자 요청으로 분석 중지를 시도합니다...")

        if process is not None:
            _terminate_process_tree(process)

        return state

    def stop_all(self) -> None:
        """데스크톱 창 종료 시 남아 있는 모든 분석 프로세스를 정리한다."""

        with self._lock:
            items = list(self._processes.items())
            for case_id in list(self._processes):
                state = self._states.get(case_id)
                if state is not None:
                    state.stop_requested = True

        for _, process in items:
            _terminate_process_tree(process)

    def _run(
        self,
        *,
        state: AnalysisState,
        case_id: str,
        evidence: str,
        raw: str,
        model: str,
        volume: int | None,
        force: bool,
        mode: str,
        loop: bool,
        limit: int | None,
        num_ctx: int | None,
        max_chunks: int | None,
        artifacts: list[str] | None,
        model_interpret: str | None,
        os_hint: str | None,
    ) -> None:

        cmd = build_live_check_command(
            case_id=case_id,
            evidence=evidence,
            raw=raw,
            model=model,
            volume=volume,
            force=force,
            mode=mode,
            loop=loop,
            limit=limit,
            num_ctx=num_ctx,
            max_chunks=max_chunks,
            artifacts=artifacts,
            model_interpret=model_interpret,
            os_hint=os_hint,
        )

        self._append_log(
            state,
            "실행 명령: " + " ".join(cmd),
        )

        try:
            process = subprocess.Popen(
                cmd,
                cwd=str(PROJECT_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except Exception as exc:
            state.status = "failed"
            state.error = str(exc)

            self._append_log(
                state,
                f"[ERROR] subprocess 실행 실패: {exc}",
            )
            return

        with self._lock:
            self._processes[case_id] = process
            already_stopped = state.stop_requested

        if already_stopped:
            _terminate_process_tree(process)

        try:
            assert process.stdout is not None

            for raw_line in process.stdout:
                line = raw_line.rstrip()

                if not line:
                    continue

                self._append_log(
                    state,
                    line,
                )

                stage = detect_stage(line)

                if stage is not None:
                    self._set_running_stage(
                        state,
                        stage,
                    )

                volume_match = re.search(
                    r"--volume\s+(\d+)\s{2,}(.+?)\s{2,}(.+)$",
                    line,
                )

                if volume_match:
                    candidate = {
                        "index": int(volume_match.group(1)),
                        "size": volume_match.group(2).strip(),
                        "name": volume_match.group(3).strip(),
                    }

                    already_exists = any(
                        item["index"] == candidate["index"]
                        for item in state.volume_candidates
                    )

                    if not already_exists:
                        state.volume_candidates.append(candidate)

            process.wait()
        finally:
            with self._lock:
                self._processes.pop(case_id, None)

        state.return_code = process.returncode

        if state.stop_requested:
            self._finish_current_stage(
                state,
                final_status="stopped",
            )
            state.status = "stopped"
            self._append_log(
                state,
                "[8vidence] Analysis stopped by user.",
            )
            return

        if process.returncode == 0:
            self._finish_current_stage(
                state,
                final_status="done",
            )
            state.status = "completed"
            self._append_log(
                state,
                "[8vidence] Analysis completed.",
            )
            return

        if state.volume_candidates:
            current_stage = state.current_stage

            if current_stage is not None:
                if state.stages.get(current_stage) == "running":
                    state.stages[current_stage] = "waiting"
                    state.stage_started_at[current_stage] = None
                    state.stage_completed_at[current_stage] = None
                    state.stage_elapsed_seconds[current_stage] = None

            state.current_stage = None
            state.status = "volume_required"
            self._append_log(
                state,
                "[8vidence] NTFS 볼륨 선택이 필요합니다.",
            )
            return

        self._finish_current_stage(
            state,
            final_status="failed",
        )
        state.status = "failed"
        self._append_log(
            state,
            f"[8vidence] Analysis failed. return code={process.returncode}",
        )

    def _set_running_stage(
        self,
        state: AnalysisState,
        stage: str,
    ) -> None:
        previous = state.current_stage

        if (
            previous is not None
            and previous != stage
            and state.stages.get(previous) == "running"
        ):
            self._finish_stage(
                state,
                previous,
                final_status="done",
            )

        state.current_stage = stage

        if state.stage_started_at.get(stage) is None:
            state.stage_started_at[stage] = time.monotonic()

        state.stages[stage] = "running"

    def _finish_stage(
        self,
        state: AnalysisState,
        stage: str,
        *,
        final_status: str,
    ) -> None:
        now = time.monotonic()
        started_at = state.stage_started_at.get(stage)

        if started_at is not None:
            state.stage_completed_at[stage] = now
            state.stage_elapsed_seconds[stage] = max(
                0.0,
                now - started_at,
            )

        state.stages[stage] = final_status

    def _finish_current_stage(
        self,
        state: AnalysisState,
        *,
        final_status: str,
    ) -> None:
        stage = state.current_stage

        if stage is None:
            return

        if state.stages.get(stage) != "running":
            return

        self._finish_stage(
            state,
            stage,
            final_status=final_status,
        )

    def _append_log(
        self,
        state: AnalysisState,
        line: str,
    ) -> None:
        state.logs.append(line)

        if len(state.logs) > 3000:
            state.logs = state.logs[-3000:]


pipeline_runner = PipelineRunner()


def state_to_dict(
    state: AnalysisState,
) -> dict[str, Any]:
    now = time.monotonic()
    stage_details: dict[str, dict[str, Any]] = {}

    for stage in STAGE_IDS:
        status = state.stages[stage]
        elapsed_seconds = state.stage_elapsed_seconds.get(stage)

        if status == "running":
            started_at = state.stage_started_at.get(stage)
            if started_at is not None:
                elapsed_seconds = max(0.0, now - started_at)

        stage_details[stage] = {
            "status": status,
            "elapsed_seconds": (
                round(elapsed_seconds, 1)
                if elapsed_seconds is not None
                else None
            ),
        }

    return {
        "case_id": state.case_id,
        "status": state.status,
        "current_stage": state.current_stage,
        "return_code": state.return_code,
        "stages": state.stages,
        "stage_details": stage_details,
        "volume_candidates": state.volume_candidates,
        "options": state.options,
        "logs": state.logs,
        "error": state.error,
    }
