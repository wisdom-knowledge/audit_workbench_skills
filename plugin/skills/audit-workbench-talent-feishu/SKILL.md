---
name: audit-workbench-talent-feishu
description: >
  手动触发一次千识-飞书（talent-feishu）绑定的 diff 补偿：全量比对飞书用户绑定表和平台
  talent_feishu_binding 表，给出 diff 指标，可选写表补齐。只是人工介入入口，不影响每日定时补偿。
  不要用于查某个审核员有没有绑定飞书（那个走审核员子技能），也不要用于改项目配置。
---

# 千识-飞书绑定 diff 补偿

先读 [通用规则](../audit-workbench/references/rules.md)。这个操作不针对项目，不需要项目 ID，
也不用 `get_editor`，只要环境。

## 要什么输入

- **环境**：boe 或 prod，必须有。没给就问「在哪个环境执行（boe / prod）？」，不默认。
- **模式**：用户说「只看 diff」「不写表」「预演」，或没说清楚时，按只 diff 处理。用户明确说
  「写表」「补齐」「执行补偿」时才写表。

## 只 diff（不写表）

调用 `compensate_talent_feishu_binding(env)`（`write` 默认 false）。只读，直接执行，不用预览。

## diff 并写表

1. 本会话还没在这个环境只 diff 过时，先按上一节跑一次，把结果给用户看。
2. 调用 `compensate_talent_feishu_binding(env, write=true)`，返回的是预览，不会写表。把预览给用户看。
3. 用户同意后带 `confirm=true` 再调用。生产环境另传 `confirm_env="prod"`。

写表只新增缺失的行、整行覆盖不一致的行（union_id、飞书账号名任一不同即覆盖；
账号名读不到时覆盖为空），不删除任何行。

## 看结果

工具启动后端任务后会轮询到结束，最多等 `timeout` 秒。把 `compensation_markdown` 原样展示。

- `timed_out=true`：任务还在跑，不代表失败。用 `get_binding_compensation(env, run_id)` 接着等，
  不要重新触发。
- 返回 `conflict`：已有手动补偿在执行，按 `hint` 里的 run_id 用 `get_binding_compensation` 等它
  结束，不要重复触发。
- 状态是失败：把原因原样转述。读飞书失败时这一轮没有写表，可以稍后重试一次。
- 返回 `unavailable` 且带 `result_unknown`：任务可能已经启动，不要立刻重试。

## 不做的事

- 不改每日定时补偿的时间和行为，也不替它执行。
- 不删除 binding 表里飞书表已经没有的行。
- 不按单个 talent 补偿，每次都是全量比对。
