"""千识-飞书（talent-feishu）绑定 diff 补偿：把后端任务结果渲染成给用户看的终端文本。

补偿本身在后端执行（要读写 MySQL，且飞书绑定表必须用后端的 USER_FEISHU_APP 读）。
这里只负责启动、轮询和展示，不影响后端每日定时补偿。
"""

from __future__ import annotations

from typing import Any

_METRICS = [
    ("feishu_records", "飞书绑定表记录"),
    ("valid_records", "有效记录（talent_id 与 union_id 都不为空）"),
    ("skipped_no_talent_id", "跳过：talent_id 为空"),
    ("skipped_no_union_id", "跳过：union_id 为空"),
    ("talents", "涉及 talent"),
    ("existing_rows", "binding 表已有行"),
    ("to_insert", "待新增"),
    ("to_update", "待覆盖"),
    ("to_update_union_changed", "　其中 union_id 变化（换绑）"),
    ("to_update_name_only", "　其中仅飞书账号名变化"),
    ("unchanged", "无需变更"),
]


def render(run: dict[str, Any]) -> str:
    status = run.get("status")
    mode = "只 diff，不写表" if run.get("dry_run") else "diff 并写表"
    lines = [f"**千识-飞书绑定 diff 补偿**（{mode}）", ""]
    lines.append(f"- 任务：`{run.get('run_id')}`，状态：{_status_text(status)}")
    lines.append(f"- 开始：{run.get('started_at') or '-'}，结束：{run.get('finished_at') or '-'}")
    if status == "failed":
        lines.append(f"- 原因：{run.get('error') or '未知'}")
        if not run.get("dry_run"):
            lines.append("- 读飞书失败时本轮不写表；写表中途异常时以 binding 表实际数据为准。")
        return "\n".join(lines)
    stats = run.get("stats") or {}
    if status != "succeeded" or not stats:
        return "\n".join(lines)

    lines += ["", "| 指标 | 数量 |", "|-|-|"]
    for key, label in _METRICS:
        if key in stats:
            lines.append(f"| {label} | {stats[key]} |")
    if not run.get("dry_run"):
        lines.append(f"| 实际写入 | {stats.get('written', 0)} |")
        lines.append(f"| 写入失败 | {stats.get('failed', 0)} |")

    samples = stats.get("samples") or []
    if samples:
        lines += [
            "",
            f"待写记录样例（前 {len(samples)} 条）：",
            "",
            "| talent_id | 动作 | 原 union_id | 原账号名 | 新 union_id | 新账号名 |",
            "|-|-|-|-|-|-|",
        ]
        for s in samples:
            action = "新增" if s.get("action") == "insert" else "覆盖"
            lines.append(
                f"| {s.get('talent_id')} | {action} | {_cell(s.get('old_union_id'))} | "
                f"{_cell(s.get('old_name'))} | {_cell(s.get('new_union_id'))} | "
                f"{_cell(s.get('new_name'))} |"
            )
    return "\n".join(lines)


def _status_text(status: Any) -> str:
    return {"running": "执行中", "succeeded": "已完成", "failed": "失败"}.get(
        str(status), str(status)
    )


def _cell(value: Any) -> str:
    if value is None:
        return "-"
    return f"`{value}`" if value else "（空）"
