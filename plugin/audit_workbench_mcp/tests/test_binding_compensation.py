"""千识-飞书绑定 diff 补偿工具：httpx.MockTransport，不连网。"""

from __future__ import annotations

import json

import httpx
import pytest
from test_service import Recorder, make_service, ok, run

from audit_workbench_mcp import binding_compensation, errors

START = ("POST", "/api/v1/admin/talent-feishu-binding/compensation-runs")
GET = ("GET", "/api/v1/admin/talent-feishu-binding/compensation-runs/r1")

STATS = {
    "feishu_records": 10,
    "valid_records": 8,
    "talents": 6,
    "existing_rows": 4,
    "to_insert": 2,
    "to_update": 1,
    "to_update_union_changed": 1,
    "to_update_name_only": 0,
    "unchanged": 3,
    "samples": [
        {
            "talent_id": 5,
            "action": "insert",
            "old_union_id": None,
            "new_union_id": "on_5",
            "old_name": None,
            "new_name": "张三",
        },
        {
            "talent_id": 6,
            "action": "update",
            "old_union_id": "on_6",
            "new_union_id": "on_6",
            "old_name": "李四",
            "new_name": "",
        },
    ],
}


def _run(status: str, dry_run: bool = True, **extra) -> dict:
    return {"run_id": "r1", "status": status, "dry_run": dry_run, "started_at": "t0",
            "finished_at": None if status == "running" else "t1", "stats": None,
            "error": None, **extra}


def _service(get_responses: list[dict], start: httpx.Response | None = None):
    responses = iter(get_responses)
    return make_service({
        START: start or ok(_run("running")),
        GET: lambda _r: ok(next(responses)),
    })


def test_dry_run_starts_and_polls_until_done() -> None:
    service, rec = _service([_run("running"), _run("succeeded", stats=STATS)])
    out = run(service.compensate_talent_feishu_binding("boe", interval=0))
    body = json.loads(rec.calls[0].content)
    assert body == {"dry_run": True, "sample_limit": 20}
    assert out["timed_out"] is False and out["polls"] == 2
    assert "只 diff，不写表" in out["compensation_markdown"]
    assert "| 待新增 | 2 |" in out["compensation_markdown"]
    assert "（空）" in out["compensation_markdown"]
    assert "`张三`" in out["compensation_markdown"]
    assert "仅飞书账号名变化" in out["compensation_markdown"]
    assert "open_id" not in out["compensation_markdown"]


def test_write_without_confirm_only_previews() -> None:
    service, rec = _service([])
    out = run(service.compensate_talent_feishu_binding("boe", write=True))
    assert out["preview"] is True and out["executed"] is False
    assert rec.calls == []


def test_prod_write_requires_confirm_env() -> None:
    service, rec = _service([])
    with pytest.raises(errors.AuditWorkbenchError) as exc:
        run(service.compensate_talent_feishu_binding("prod", write=True, confirm=True))
    assert exc.value.code == errors.CONFIRM_MISMATCH
    assert rec.calls == []
    preview = run(service.compensate_talent_feishu_binding("prod", write=True))
    assert 'confirm_env="prod"' in preview["next"]


def test_prod_write_with_confirm_env_sends_write() -> None:
    responses = iter([ok(_run("succeeded", dry_run=False, stats={**STATS, "written": 3, "failed": 0}))])
    recorder = Recorder({
        START: ok(_run("running", dry_run=False)),
        ("GET", "/api/v1/admin/talent-feishu-binding/compensation-runs/r1"): lambda _r: next(responses),
    })
    service, _ = make_service(recorder.routes)
    out = run(service.compensate_talent_feishu_binding(
        "prod", write=True, confirm=True, confirm_env="prod", interval=0
    ))
    assert "| 实际写入 | 3 |" in out["compensation_markdown"]
    assert out["data"]["dry_run"] is False


def test_conflict_points_to_running_task() -> None:
    busy = httpx.Response(409, json={"detail": {"message": "已有手动补偿任务在执行", "running_run_id": "rX"}})
    service, rec = _service([], start=busy)
    with pytest.raises(errors.AuditWorkbenchError) as exc:
        run(service.compensate_talent_feishu_binding("boe"))
    payload = exc.value.to_payload()
    assert payload["code"] == errors.CONFLICT
    assert 'run_id="rX"' in payload["hint"]
    assert len(rec.calls) == 1  # 写请求不重试


def test_timeout_returns_running_state() -> None:
    service, _ = _service([_run("running")])
    out = run(service.get_binding_compensation("boe", "r1", timeout=0))
    assert out["timed_out"] is True and out["polls"] == 1
    assert "执行中" in out["compensation_markdown"]


def test_failed_run_renders_reason() -> None:
    text = binding_compensation.render(_run("failed", dry_run=False, error="读取飞书用户绑定表失败"))
    assert "失败" in text and "读取飞书用户绑定表失败" in text
    assert "本轮不写表" in text
