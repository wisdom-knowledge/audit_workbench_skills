"""Step 2.3: enqueue condition recommendation, wording, lark filter, view building and read-back."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from audit_workbench_mcp import enqueue_views as ev
from audit_workbench_mcp import errors, lark, references
from audit_workbench_mcp.auth import TokenStore
from audit_workbench_mcp.client import AdminClient
from audit_workbench_mcp.service import AuditWorkbenchService

CATALOG = [
    {"id": "fS1", "name": "初审状态", "fieldType": "SINGLE_SELECT",
     "options": ["首次审核中", "待返修", "已返修待审核", "审核通过", "审核拒绝"]},
    {"id": "fS2", "name": "复审状态", "fieldType": "SINGLE_SELECT",
     "options": ["待返修", "内部返修完成待复审", "返修后通过", "审核通过", "审核拒绝"]},
    {"id": "fT", "name": "任务状态", "fieldType": "SINGLE_SELECT", "options": ["F-一阶段人审中", "一阶段通过"]},
    {"id": "fN", "name": "编号", "fieldType": "NUMBER", "options": []},
    {"id": "fU", "name": "标注人", "fieldType": "USER", "options": []},
]

CONFIG = {
    "workbenchType": 2,
    "feishuTableUrl": "https://x.feishu.cn/base/app?table=tbl&view=vew0",
    "fieldRounds": [{"id": "round-1", "name": "轮次一"}, {"id": "round-2", "name": "轮次二"}],
    "auditStatusRules": [
        {"roundId": "round-1", "statusFieldId": "fS1", "enqueueViewUrl": "",
         "statusValueMapping": {"首次审核中": "待审核", "待返修": "待返修", "已返修待审核": "已返修待审核",
                                "审核通过": "审核通过", "审核拒绝": "审核拒绝"}},
        {"roundId": "round-2", "statusFieldId": "fS2", "enqueueViewUrl": "",
         "statusValueMapping": {"内部返修完成待复审": "已返修待审核", "返修后通过": "审核通过",
                                "审核通过": "审核通过", "待返修": "待返修", "审核拒绝": "审核拒绝"}},
    ],
}


def _ref(pid: int, conds: list[dict], status: str = "审核状态") -> dict:
    snap = {"has_filter": bool(conds), "conjunction": "and", "conditions": conds}
    config = {
        "fieldRounds": [{"id": "round-1", "name": "轮次一", "fields": [{"id": "s", "name": status}]}],
        "auditStatusRules": [{"roundId": "round-1", "statusFieldId": "s", "enqueueViewFilter": snap}],
    }
    return references.compact_config({"projectId": pid, "projectName": f"P{pid}"}, config)


TASK_COND = {"field_name": "任务状态", "operator": "is", "values": ["F-一阶段人审中"]}
REFS = [_ref(1, [TASK_COND]), _ref(2, [TASK_COND])]


def _by_round(rounds):
    return {r["round_id"]: [ev.condition_text(c) for c in r["conditions"]] for r in rounds}


# ---- recommendation ----------------------------------------------------------------------


def test_recommendation_for_two_rounds_template_two() -> None:
    got = _by_round(ev.recommend(CONFIG, CATALOG, REFS))
    assert got["round-1"] == ["「初审状态」包含「首次审核中」或「已返修待审核」", "「任务状态」等于「F-一阶段人审中」"]
    # 复审状态没有选项映射到待审核：第一次进入时为空
    assert got["round-2"] == [
        "「初审状态」等于「审核通过」",
        "「复审状态」为空，或者等于「内部返修完成待复审」",
        "「任务状态」等于「F-一阶段人审中」",
    ]


def test_reference_condition_needs_half_of_references_and_matching_options() -> None:
    refs = [_ref(1, [TASK_COND]), _ref(2, [{"field_name": "审核状态", "operator": "is", "values": ["待审核"]}]),
            _ref(3, [{"field_name": "审核状态", "operator": "is", "values": ["待审核"]}])]
    got = _by_round(ev.recommend(CONFIG, CATALOG, refs))
    assert not any("任务状态" in t for t in got["round-1"])  # 1/3 不过半
    missing = [_ref(1, [{"field_name": "任务状态", "operator": "is", "values": ["不存在的选项"]}])]
    assert not any("任务状态" in t for t in _by_round(ev.recommend(CONFIG, CATALOG, missing))["round-1"])
    number = [_ref(1, [{"field_name": "编号", "operator": "isGreater", "values": ["1"]}])]
    assert len(_by_round(ev.recommend(CONFIG, CATALOG, number))["round-1"]) == 1  # 只取单选条件


def test_reference_status_fields_are_not_copied() -> None:
    refs = [_ref(1, [{"field_name": "初审状态", "operator": "is", "values": ["审核拒绝"]}], status="初审状态")]
    got = _by_round(ev.recommend(CONFIG, CATALOG, refs))
    assert got["round-1"] == ["「初审状态」包含「首次审核中」或「已返修待审核」"]


def test_or_conjunction_reference_is_ignored() -> None:
    ref = _ref(1, [TASK_COND])
    config = {"fieldRounds": [{"id": "round-1", "name": "轮次一", "fields": []}],
              "auditStatusRules": [{"roundId": "round-1", "enqueueViewFilter": {
                  "has_filter": True, "conjunction": "or", "conditions": [TASK_COND]}}]}
    assert references.compact_config({"projectId": 9}, config)["rounds"][0]["enqueue"] == []
    assert ref["rounds"][0]["enqueue"][0] == {"field": "任务状态", "op": "in", "values": ["F-一阶段人审中"],
                                             "or_empty": False}


def test_shared_status_field_does_not_add_previous_round() -> None:
    config = json.loads(json.dumps(CONFIG))
    config["auditStatusRules"][1]["statusFieldId"] = "fS1"
    config["auditStatusRules"][1]["statusValueMapping"] = {"首次审核中": "待审核"}
    got = _by_round(ev.recommend(config, CATALOG, []))
    assert got["round-2"] == ["「初审状态」等于「首次审核中」"]


def test_round_ids_limits_output_but_keeps_previous_round_rule() -> None:
    rounds = ev.recommend(CONFIG, CATALOG, [], ["round-2"])
    assert [r["round_id"] for r in rounds] == ["round-2"]
    assert "「初审状态」等于「审核通过」" in _by_round(rounds)["round-2"]


# ---- wording ------------------------------------------------------------------------------


@pytest.mark.parametrize("cond,text", [
    ({"field": "A", "op": "in", "values": ["x"]}, "「A」等于「x」"),
    ({"field": "A", "op": "in", "values": ["x", "y", "z"]}, "「A」包含「x」、「y」或「z」"),
    ({"field": "A", "op": "not_in", "values": ["x"]}, "「A」不等于「x」"),
    ({"field": "A", "op": "not_in", "values": ["x", "y"]}, "「A」不包含「x」、「y」中的任何一个"),
    ({"field": "A", "op": "empty", "values": []}, "「A」为空"),
    ({"field": "A", "op": "non_empty", "values": []}, "「A」不为空"),
    ({"field": "A", "op": ">", "values": ["1"]}, "「A」大于「1」"),
    ({"field": "A", "op": "in", "values": ["x"], "or_empty": True}, "「A」为空，或者等于「x」"),
])
def test_condition_text(cond, text) -> None:
    assert ev.condition_text({"or_empty": False, **cond}) == text


def test_condition_text_multi_select_single_value_reads_contains() -> None:
    multi = frozenset(["M"])
    assert ev.condition_text({"field": "M", "op": "in", "values": ["x"]}, multi) == "「M」包含「x」"
    assert ev.condition_text({"field": "M", "op": "not_in", "values": ["x"]}, multi) == "「M」不包含「x」中的任何一个"


def test_markdown_has_no_basis_and_ends_with_link() -> None:
    text = ev.render_recommendation(ev.recommend(CONFIG, CATALOG, REFS), ["", "> 👉 **管理端配置页**", ">", "> **u**"])
    assert "**同时满足以下 2 条的记录进入轮次一**" in text and "**同时满足以下 3 条的记录进入轮次二**" in text
    assert "<br>" not in text and "🟡" not in text and "🔴" not in text and "依据" not in text
    assert "- 你按这些条件在底表建好视图，把视图链接配置到配置页（⭐️更快捷）；\n- 我帮你在底表建视图并回填链接；\n\n> 👉" in text
    assert text.endswith("> **u**")
    one = ev.render_recommendation([{"name": "轮次一", "conditions": [{"field": "A", "op": "in", "values": ["x"]}]}], [])
    assert "**满足以下条件的记录进入轮次一**" in one


# ---- lark filter --------------------------------------------------------------------------


def test_to_lark_filter_uses_field_ids() -> None:
    conds = [{"field": "初审状态", "op": "in", "values": ["审核通过"]},
             {"field": "复审状态", "op": "not_in", "values": ["待返修"]},
             {"field": "编号", "op": ">", "values": ["1"]},
             {"field": "标注人", "op": "non_empty", "values": []}]
    conds = [ev.coerce_condition(c) for c in conds]
    filt, problems = ev.to_lark_filter(conds, CATALOG)
    assert problems == []
    assert filt == {"logic": "and", "conditions": [
        ["fS1", "==", "审核通过"], ["fS2", "!=", "待返修"], ["fN", ">", 1.0], ["fU", "non_empty"]]}


def test_to_lark_filter_equals_only_for_one_single_select_value() -> None:
    catalog = CATALOG + [{"id": "fM", "name": "标签", "fieldType": "MULTI_SELECT", "options": ["a", "b"]}]
    conds = [ev.coerce_condition(c) for c in [
        {"field": "初审状态", "op": "in", "values": ["首次审核中", "已返修待审核"]},
        {"field": "复审状态", "op": "not_in", "values": ["待返修", "审核拒绝"]},
        {"field": "标签", "op": "in", "values": ["a"]},
        {"field": "标签", "op": "not_in", "values": ["b"]},
    ]]
    filt, problems = ev.to_lark_filter(conds, catalog)
    assert problems == []
    assert filt["conditions"] == [
        ["fS1", "intersects", ["首次审核中", "已返修待审核"]], ["fS2", "disjoint", ["待返修", "审核拒绝"]],
        ["fM", "intersects", ["a"]], ["fM", "disjoint", ["b"]]]


def test_to_lark_filter_reports_every_problem() -> None:
    conds = [ev.coerce_condition(c) for c in [
        {"field": "复审状态", "op": "in", "values": ["内部返修完成待复审"], "or_empty": True},
        {"field": "不存在", "op": "in", "values": ["x"]},
        {"field": "任务状态", "op": "in", "values": ["没有这个"]},
        {"field": "标注人", "op": "in", "values": ["ou_x"]},
    ]]
    filt, problems = ev.to_lark_filter(conds, CATALOG)
    assert filt is None and len(problems) == 4
    assert "写不进去" in problems[0] and "「复审状态」不包含「待返修」、「返修后通过」、「审核通过」、「审核拒绝」中的任何一个" in problems[0]
    assert "找不到字段「不存在」" in problems[1] and "没有选项「没有这个」" in problems[2]
    assert ev.to_lark_filter([], CATALOG)[1]  # 没有条件也要提醒


def test_compare_reports_missing_and_extra() -> None:
    want = [{"field": "初审状态", "op": "in", "values": ["审核通过"], "or_empty": False}]
    same = {"conjunction": "and", "conditions": [{"field_name": "初审状态", "operator": "contains", "values": ["审核通过"]}]}
    assert ev.compare(want, same) == []
    other = {"conjunction": "or", "conditions": [{"field_name": "初审状态", "operator": "is", "values": ["审核拒绝"]},
                                                 {"field_name": "X", "operator": "weird", "summary": "X 怪"}]}
    diffs = ev.compare(want, other)
    assert any("满足任一" in d for d in diffs) and any("读不懂" in d for d in diffs)
    assert "少了：「初审状态」等于「审核通过」" in diffs and "多了：「初审状态」等于「审核拒绝」" in diffs


def test_view_url_points_at_new_view() -> None:
    url = ev.view_url("https://x.feishu.cn/base/app?table=tbl&view=vew0", "tbl", "vewNEW")
    assert url == "https://x.feishu.cn/base/app?table=tbl&view=vewNEW"


# ---- service ------------------------------------------------------------------------------


def make_service(parsed_by_view: dict[str, dict] | None = None):
    calls: list[httpx.Request] = []
    draft = {"config": json.loads(json.dumps(CONFIG)), "updated_at": "2026-12-08T10:00:00", "wizard_step": 2,
             "feishu_app_token": "app", "feishu_table_id": "tbl"}
    ref_config = {"fieldRounds": [{"id": "round-1", "name": "轮次一", "fields": []}],
                  "auditStatusRules": [{"roundId": "round-1", "enqueueViewFilter": {
                      "has_filter": True, "conjunction": "and", "conditions": [TASK_COND]}}]}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        ok = lambda d: httpx.Response(200, json={"status_code": 0, "status_msg": "success", "data": d})
        if path.endswith("/recent-published"):
            assert request.url.params["workbench_type"] == "2"
            return ok({"items": [{"projectId": 1201, "projectName": "P"}]})
        if path.endswith("/projects/1201/audit-workbench/editor"):
            return ok({"published": {"config": ref_config}})
        if path.endswith("/projects/1234/audit-workbench/editor"):
            return ok({"draft": draft, "published": None, "fieldCatalog": CATALOG,
                       "lastFeishuTableUrl": CONFIG["feishuTableUrl"]})
        if path.endswith("/parse-view-filter"):
            view = json.loads(request.content)["view_url"].split("view=")[-1]
            return ok((parsed_by_view or {}).get(view) or {"conjunction": "and", "conditions": []})
        if path.endswith("/projects/1234/audit-workbench/draft"):
            return ok({"updated_at": "2026-12-08T10:01:00"})
        raise AssertionError(path)

    store = TokenStore(sources=(lambda _e: "tok",), capture=lambda *a, **k: "tok")
    client = AdminClient(store, transport=httpx.MockTransport(handler), retry_delay=0)
    return AuditWorkbenchService(client), calls


class FakeLark:
    def __init__(self, monkeypatch, existing=(), fail_create_at: int | None = None, fail_filter: bool = False):
        self.created: list[str] = []
        self.filters: list[dict] = []

        def list_views(app, tbl):
            return {"ok": True, "views": [{"id": f"v{i}", "name": n} for i, n in enumerate(existing)]}

        def create_view(app, tbl, name):
            if fail_create_at is not None and len(self.created) == fail_create_at:
                return {"ok": False, "message": "permission denied"}
            self.created.append(name)
            return {"ok": True, "view_id": f"vewN{len(self.created)}"}

        def set_view_filter(app, tbl, vid, filt):
            if fail_filter:
                return {"ok": False, "message": "bad filter"}
            self.filters.append(filt)
            return {"ok": True}

        monkeypatch.setattr(lark, "list_views", list_views)
        monkeypatch.setattr(lark, "create_view", create_view)
        monkeypatch.setattr(lark, "set_view_filter", set_view_filter)


def _parsed(conds):
    return {"conjunction": "and", "conditions": [
        {"field_name": c["field"], "operator": {"in": "is", "not_in": "isNot"}[c["op"]], "values": c["values"]}
        for c in conds]}


R1 = [{"field": "初审状态", "op": "in", "values": ["首次审核中", "已返修待审核"]}]
R2 = [{"field": "初审状态", "op": "in", "values": ["审核通过"]},
      {"field": "复审状态", "op": "not_in", "values": ["待返修", "返修后通过", "审核通过", "审核拒绝"]}]


def test_suggest_enqueue_views_is_read_only_and_accepts_adjustments() -> None:
    service, calls = make_service()
    out = asyncio.run(service.suggest_enqueue_views("boe", 1234))
    assert not any(c.method in ("PUT", "POST") for c in calls)
    assert out["enqueue_markdown"].startswith("**2.3 确认每一轮的入队条件**")
    assert out["enqueue_markdown"].endswith("audit-workbench?step=2**")
    assert "「任务状态」等于「F-一阶段人审中」" in out["enqueue_markdown"]
    adjusted = asyncio.run(service.suggest_enqueue_views("boe", 1234, conditions={"round-2": R2}))
    assert "「复审状态」不包含" in adjusted["enqueue_markdown"]
    with pytest.raises(errors.AuditWorkbenchError):
        asyncio.run(service.suggest_enqueue_views("boe", 1234, round_ids=["round-9"]))


def test_create_blocks_on_problems_even_with_confirm(monkeypatch) -> None:
    fake = FakeLark(monkeypatch, existing=["审核工作台-轮次一入队"])
    service, calls = make_service()
    bad = {"round-1": R1, "round-2": [{"field": "复审状态", "op": "in", "values": ["内部返修完成待复审"], "or_empty": True}]}
    out = asyncio.run(service.create_enqueue_views("boe", 1234, bad, confirm=True))
    assert out["executed"] is False and out["can_create"] is False and fake.created == []
    text = out["create_markdown"]
    assert "已经有叫「审核工作台-轮次一入队」的视图" in text and "写不进去" in text and "不会在底表建任何视图" in text
    assert not any(c.method == "PUT" for c in calls)


def test_create_previews_then_builds_verifies_and_backfills(monkeypatch) -> None:
    fake = FakeLark(monkeypatch)
    service, calls = make_service({"vewN1": _parsed(R1), "vewN2": _parsed(R2)})
    preview = asyncio.run(service.create_enqueue_views("boe", 1234, {"round-1": R1, "round-2": R2}))
    assert preview["preview"] is True and preview["can_create"] is True and fake.created == []
    assert "**确认在底表建这些视图吗？**" in preview["create_markdown"]

    out = asyncio.run(service.create_enqueue_views("boe", 1234, {"round-1": R1, "round-2": R2}, confirm=True))
    assert fake.created == ["审核工作台-轮次一入队", "审核工作台-轮次二入队"]
    assert fake.filters[1]["conditions"][1] == ["fS2", "disjoint", ["待返修", "返修后通过", "审核通过", "审核拒绝"]]
    assert [r["status"] for r in out["results"]] == ["ok", "ok"]
    body = json.loads(next(c for c in calls if c.method == "PUT").content)
    urls = [r["enqueueViewUrl"] for r in body["config"]["auditStatusRules"]]
    assert urls == ["https://x.feishu.cn/base/app?table=tbl&view=vewN1", "https://x.feishu.cn/base/app?table=tbl&view=vewN2"]
    assert out["create_markdown"].count("✅") == 2 and out["create_markdown"].endswith("audit-workbench?step=2**")


def test_mismatch_is_not_backfilled_and_view_is_kept(monkeypatch) -> None:
    FakeLark(monkeypatch)
    wrong = _parsed([{"field": "初审状态", "op": "in", "values": ["审核拒绝"]}])
    service, calls = make_service({"vewN1": _parsed(R1), "vewN2": wrong})
    out = asyncio.run(service.create_enqueue_views("boe", 1234, {"round-1": R1, "round-2": R2}, confirm=True))
    assert [r["status"] for r in out["results"]] == ["ok", "mismatch"]
    body = json.loads(next(c for c in calls if c.method == "PUT").content)
    assert [r["enqueueViewUrl"] for r in body["config"]["auditStatusRules"]][1] == ""
    text = out["create_markdown"]
    assert "没有回填" in text and "少了：" in text and "我没有删除" in text and "还有轮次没有入队视图" in text


def test_failure_stops_later_rounds(monkeypatch) -> None:
    fake = FakeLark(monkeypatch, fail_create_at=0)
    service, calls = make_service()
    out = asyncio.run(service.create_enqueue_views("boe", 1234, {"round-1": R1, "round-2": R2}, confirm=True))
    assert [r["status"] for r in out["results"]] == ["failed", "skipped"] and fake.created == []
    assert "新建视图失败：permission denied" in out["create_markdown"]
    assert not any(c.method == "PUT" for c in calls)


def test_filter_failure_reports_the_leftover_view(monkeypatch) -> None:
    FakeLark(monkeypatch, fail_filter=True)
    service, _ = make_service()
    out = asyncio.run(service.create_enqueue_views("boe", 1234, {"round-1": R1}, confirm=True))
    text = out["create_markdown"]
    assert "视图「审核工作台-轮次一入队」已建，写入筛选条件失败：bad filter" in text and "我没有删除" in text


def test_prod_requires_confirm_project_id(monkeypatch) -> None:
    FakeLark(monkeypatch)
    service, _ = make_service()
    with pytest.raises(errors.AuditWorkbenchError):
        asyncio.run(service.create_enqueue_views("prod", 1234, {"round-1": R1}, confirm=True))
