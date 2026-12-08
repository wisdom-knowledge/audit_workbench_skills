---
name: audit-workbench-auditors
description: >
  管理审核工作台项目的审核员：按 talent_id 或飞书账号名添加审核员，按 talent_id 移除审核员，查名单，
  检查审核员是否已绑定飞书账号并提醒未绑定的人去专家端绑定。不要用于改配置或处理工作流。
---

# 审核员

先读 [通用规则](../audit-workbench/references/rules.md)。环境和项目 ID 按入口的「定位项目」取得。

## 识别审核员

添加时接受 talent_id 或飞书账号名，移除只接受 talent_id。用户给的是手机号或千识姓名时，请用户
提供 talent_id 或飞书账号名，不要自己查表匹配。查名单时可以按千识姓名模糊筛：
`list_auditors(env, project_id, talent_name=...)`。

一次给的内容里两种可以混着出现：纯数字的按 talent_id，其余按飞书账号名。拿不准某一项是哪种时问用户。

## 添加

1. talent_id 直接进入第 3 步。
2. 飞书账号名先调用 `find_talent_by_feishu_name(env, feishu_names)`，把 `lookup_markdown` 原样展示，
   等用户回复。工具按飞书账号名精确匹配 talent_feishu_binding 表。
   - `resolved` 里的名字只查到一个 talent_id，用户确认后才算数。
   - `ambiguous` 里的名字同名多人，必须由用户选定其中一个，不要按绑定时间或千识姓名替用户选。
     用户没选完的不加，提醒还差哪几个。
   - `not_found` 里的名字请用户直接提供 talent_id。查不到可能是还没绑定飞书，也可能是飞书改过名还没同步。
   - 用户说某个结果不对时，这个人不加，请用户给 talent_id。
3. 把直接给的 talent_id 和用户确认过的 talent_id 合在一起，调用
   `add_auditors(env, project_id, talent_ids)`。先预览，同意后带 `confirm=true`；生产环境另传
   `confirm_project_id`。

返回里 `added` 和 `skipped` 都要告诉用户：已在名单中的会被跳过，不存在的 talent_id 会在
`skipped` 里给出原因。一个都没加上时停下，请用户核对 talent_id，不要继续检查绑定。

## 移除

`remove_auditors(env, project_id, talent_ids)`，是软删，不改任务。先预览，同意后带
`confirm=true`。返回里 `needs_reassign=true` 时，按 `removed` 里每人的 `pending_count` 告诉用户
这些人还有多少条没审完；这些任务不会自动转给别人，要在底表上改审核人。

## 检查飞书绑定

添加完成后，或用户问谁没绑定时，调用 `check_auditor_binding(env, project_id, talent_ids)`。
不传 `talent_ids` 时查全部启用中的审核员。把 `binding_markdown` 原样展示给用户。

结果分三类：

- `BOUND` 已绑定，列出飞书账号名。
- `UNBOUND` 未绑定，输出里用 🔴 标出。必须明确提醒用户：**通知这些审核员在专家端自行完成飞书
  账号绑定**。这件事要用户去做，不要替用户发消息，也不要说成已经绑定。
- `UNVERIFIED` 读绑定表失败，无法判断。单独说明，建议稍后重试，不要当成未绑定，否则已绑定的
  审核员会被误催。

这一步只负责查出来并提醒，工具不会替任何人绑定。
