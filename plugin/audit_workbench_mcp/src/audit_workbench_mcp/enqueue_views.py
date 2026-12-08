"""Step 2.3: recommend each round's enqueue conditions and build the views for them.

A condition is {"field": <字段名>, "op": <op>, "values": [...], "or_empty": bool}:
- op is one of in / not_in / empty / non_empty / > / >= / < / <=;
- or_empty=True means "the cell is empty, or op/values holds" (only with op=in).
Conditions of one round are joined by "and".

Recommendation rules, in order:
1. This round's status field is one of the options mapped to 待审核 / 已返修待审核.
   No option maps to 待审核: the record enters this round with an empty status, so or_empty=True.
2. From round 2 on, when the previous round has its own status field: that field is one of the
   options mapped to 审核通过.
3. Other conditions of the reference projects' enqueue views on select fields, kept when this
   base has a select field of the same name holding every value, and at least half of the
   references with a filter for that round use it. Reference status fields are skipped, rules
   1 and 2 cover them. A round beyond the references' rounds uses their last round.
"""

from __future__ import annotations

from collections import Counter
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

OPS = ("in", "not_in", "empty", "non_empty", ">", ">=", "<", "<=")
COMPARE_OPS = (">", ">=", "<", "<=")
SELECT_TYPES = ("SINGLE_SELECT", "MULTI_SELECT")
TEXT_TYPES = ("TEXT",)
NUMBER_TYPES = ("NUMBER",)

# 后端 parse-view-filter 返回的飞书 v1 算子 → 本模块的 op。单选上「等于」「包含」都是「是其中之一」，
# 核对时不区分；建视图时按 to_lark_filter 的规则选「等于」还是「包含」
BACKEND_OPS = {
    "is": "in", "contains": "in",
    "isNot": "not_in", "doesNotContain": "not_in",
    "isEmpty": "empty", "isNotEmpty": "non_empty",
    "isGreater": ">", "isGreaterEqual": ">=", "isLess": "<", "isLessEqual": "<=",
}

PENDING = ("待审核", "已返修待审核")
PASSED = "审核通过"


def normalize_backend_condition(cond: dict[str, Any]) -> dict[str, Any] | None:
    """A parse-view-filter / published snapshot condition → module condition, None if unknown."""
    op = BACKEND_OPS.get(str(cond.get("operator") or "").strip())
    name = str(cond.get("field_name") or "").strip()
    if not op or not name:
        return None
    values = [] if op in ("empty", "non_empty") else [str(v) for v in cond.get("values") or [] if str(v)]
    return {"field": name, "op": op, "values": values, "or_empty": False}


def _catalog_by_id(catalog: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(f.get("id")): f for f in catalog if isinstance(f, dict) and f.get("id")}


def _catalog_by_name(catalog: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for f in catalog:
        if isinstance(f, dict) and f.get("name"):
            out.setdefault(str(f["name"]), f)
    return out


def _options(field: dict[str, Any]) -> list[str]:
    return [str(o) for o in field.get("options") or [] if str(o)]


def _ordered(values: list[str], field: dict[str, Any]) -> list[str]:
    """Values in the field's option order; values not among the options keep their order at the end."""
    opts = _options(field)
    known = [o for o in opts if o in values]
    return known + [v for v in values if v not in opts]
def _mapped(rule: dict[str, Any], targets: tuple[str, ...]) -> list[str]:
    mapping = rule.get("statusValueMapping") or {}
    return [str(k) for k, v in mapping.items() if v in targets]


def _rounds(config: dict[str, Any]) -> list[tuple[str, str]]:
    """(round_id, round_name) in order; old configs without fieldRounds are one round."""
    rounds = [r for r in config.get("fieldRounds") or [] if isinstance(r, dict)]
    if not rounds:
        return [("round-1", "轮次一")]
    return [(str(r.get("id") or f"round-{i + 1}"), str(r.get("name") or r.get("id") or f"轮次{i + 1}"))
            for i, r in enumerate(rounds)]


def _reference_conditions(
    index: int, references: list[dict[str, Any]], by_name: dict[str, dict[str, Any]], skip: set[str]
) -> list[dict[str, Any]]:
    """Rule 3: majority conditions on select fields, taken from the references' same round."""
    votes: Counter[tuple[str, str, tuple[str, ...]]] = Counter()
    voters = 0
    for ref in references:
        rounds = ref.get("rounds") or []
        if not rounds:
            continue
        ref_round = rounds[min(index, len(rounds) - 1)]
        conds = ref_round.get("enqueue") or []
        if not conds:
            continue
        voters += 1
        ref_status = {str((r.get("roles") or {}).get("status") or "") for r in rounds}
        seen = set()
        for c in conds:
            if c["op"] not in ("in", "not_in") or c["field"] in ref_status or c["field"] in skip:
                continue
            field = by_name.get(c["field"])
            if not field or field.get("fieldType") not in SELECT_TYPES or not c["values"]:
                continue
            if not set(c["values"]) <= set(_options(field)):
                continue
            key = (c["field"], c["op"], tuple(sorted(c["values"])))
            if key not in seen:
                seen.add(key)
                votes[key] += 1
    best: dict[str, tuple[tuple[str, str, tuple[str, ...]], int]] = {}
    for key, n in votes.items():  # Counter keeps first-seen order: most recent reference wins ties
        if n * 2 >= voters and (key[0] not in best or n > best[key[0]][1]):
            best[key[0]] = (key, n)
    return [
        {"field": name, "op": op, "values": _ordered(list(values), by_name[name]), "or_empty": False}
        for (name, op, values), _ in best.values()
    ]


def recommend(
    config: dict[str, Any],
    catalog: list[dict[str, Any]],
    references: list[dict[str, Any]],
    round_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """[{round_id, name, conditions}] for the draft's rounds (or only round_ids)."""
    by_id = _catalog_by_id(catalog)
    by_name = _catalog_by_name(catalog)
    rules = {str(r.get("roundId")): r for r in config.get("auditStatusRules") or [] if isinstance(r, dict)}
    rounds = _rounds(config)
    status_names = {
        by_id[str(r.get("statusFieldId"))]["name"]
        for r in rules.values() if str(r.get("statusFieldId") or "") in by_id
    }
    out = []
    prev_rule: dict[str, Any] | None = None
    for index, (round_id, name) in enumerate(rounds):
        rule = rules.get(round_id) or {}
        conditions: list[dict[str, Any]] = []
        prev_status = by_id.get(str((prev_rule or {}).get("statusFieldId") or ""))
        status = by_id.get(str(rule.get("statusFieldId") or ""))
        if prev_status and prev_status is not status:
            passed = _mapped(prev_rule or {}, (PASSED,))
            if passed:
                conditions.append({"field": prev_status["name"], "op": "in",
                                   "values": _ordered(passed, prev_status), "or_empty": False})
        if status:
            pending = _mapped(rule, PENDING)
            first_time = _mapped(rule, (PENDING[0],))
            conditions.append({"field": status["name"], "op": "in", "values": _ordered(pending, status),
                               "or_empty": not first_time})
        conditions += _reference_conditions(index, references, by_name, status_names)
        if round_ids is None or round_id in round_ids:
            out.append({"round_id": round_id, "name": name, "conditions": conditions})
        prev_rule = rule
    return out
def _quote(values: list[str]) -> list[str]:
    return [f"「{v}」" for v in values]


def _any_of(values: list[str]) -> str:
    """「A」 / 「A」或「B」 / 「A」、「B」或「C」."""
    q = _quote(values)
    if len(q) <= 1:
        return "".join(q)
    return "、".join(q[:-1]) + "或" + q[-1]


def multi_select_names(catalog: list[dict[str, Any]]) -> frozenset[str]:
    """Names of multi-select fields, whose single-value conditions still read 「包含」."""
    return frozenset(str(f["name"]) for f in catalog
                     if isinstance(f, dict) and f.get("name") and f.get("fieldType") == "MULTI_SELECT")


def condition_text(c: dict[str, Any], multi: frozenset[str] = frozenset()) -> str:
    """One condition in the words of the Feishu filter (等于 / 包含 …), field name and values in 「」.

    One value on a field that is not multi-select reads 「等于」 / 「不等于」; several values, or any
    value on a multi-select field, read 「包含」 / 「不包含」. to_lark_filter writes the same operators.
    """
    field = f"「{c['field']}」"
    op, values = c["op"], list(c.get("values") or [])
    exact = len(values) == 1 and c["field"] not in multi
    if op == "in" and c.get("or_empty"):
        if not values:
            return f"{field}为空"
        return f"{field}为空，或者" + (f"等于「{values[0]}」" if exact else f"包含{_any_of(values)}")
    if op == "in":
        return f"{field}等于「{values[0]}」" if exact else f"{field}包含{_any_of(values)}"
    if op == "not_in":
        if exact:
            return f"{field}不等于「{values[0]}」"
        return f"{field}不包含{'、'.join(_quote(values))}中的任何一个"
    if op == "empty":
        return f"{field}为空"
    if op == "non_empty":
        return f"{field}不为空"
    word = {">": "大于", ">=": "大于等于", "<": "小于", "<=": "小于等于"}[op]
    return f"{field}{word}「{values[0] if values else ''}」"


def _round_block(r: dict[str, Any], multi: frozenset[str] = frozenset()) -> list[str]:
    conds = r["conditions"]
    if not conds:
        return [f"**{r['name']}没有推荐出入队条件，请告诉我这一轮的入队条件**"]
    head = (f"**满足以下条件的记录进入{r['name']}**" if len(conds) == 1
            else f"**同时满足以下 {len(conds)} 条的记录进入{r['name']}**")
    return [head] + [f"{i}. {condition_text(c, multi)}" for i, c in enumerate(conds, 1)]


def render_recommendation(
    rounds: list[dict[str, Any]], link: list[str], multi: frozenset[str] = frozenset()
) -> str:
    """Step 2.3 message: the final conditions per round, the two ways to go on, link last."""
    lines = ["**2.3 确认每一轮的入队条件**", "", "推荐的入队条件如下：", ""]
    for r in rounds:
        lines += _round_block(r, multi) + [""]
    lines += [
        "---",
        "",
        "**入队条件有需要调整的吗？**确认后有两种方式：",
        "",
        "- 你按这些条件在底表建好视图，把视图链接配置到配置页（⭐️更快捷）；",
        "- 我帮你在底表建视图并回填链接；",
    ]
    return "\n".join(lines + link)
def _or_empty_problem(c: dict[str, Any], field: dict[str, Any] | None) -> str:
    multi = frozenset([c["field"]]) if (field or {}).get("fieldType") == "MULTI_SELECT" else frozenset()
    text = condition_text(c, multi)
    lines = [f"这一条是「为空」和「是某些选项」二选一：{text}。lark-cli 建视图只能写同时满足的条件，写不进去。"]
    others = [o for o in _options(field or {}) if o not in (c.get("values") or [])]
    if field and field.get("fieldType") == "SINGLE_SELECT" and others:
        alt = condition_text({"field": c["field"], "op": "not_in", "values": others}, multi)
        lines.append(
            f"可以改成：{alt}。后端判断入队时空值也算「不是」，效果相同；但以后这个字段新增选项时，"
            "新选项的记录也会入队。"
        )
    lines.append("也可以你在飞书里用条件组手动建这一轮的视图，再把链接发给我；后端能否正确读取条件组还没有验证过。")
    return "\n".join(lines)


def to_lark_filter(
    conditions: list[dict[str, Any]], catalog: list[dict[str, Any]]
) -> tuple[dict[str, Any] | None, list[str]]:
    """Conditions → lark-cli view filter JSON (by field ID), or None and the problems found."""
    by_name = _catalog_by_name(catalog)
    tuples: list[list[Any]] = []
    problems: list[str] = []
    if not conditions:
        problems.append("这一轮没有入队条件，建出来的视图会包含所有记录。")
    for c in conditions:
        op = c.get("op")
        values = [str(v) for v in c.get("values") or []]
        field = by_name.get(str(c.get("field") or ""))
        if op not in OPS:
            problems.append(f"「{c.get('field')}」的条件类型 {op} 不认识。")
            continue
        if not field:
            problems.append(f"底表里找不到字段「{c.get('field')}」。")
            continue
        if c.get("or_empty"):
            problems.append(_or_empty_problem(c, field))
            continue
        fid, ftype = str(field["id"]), field.get("fieldType")
        if op in ("empty", "non_empty"):
            tuples.append([fid, op])
            continue
        if not values:
            problems.append(f"「{c['field']}」这一条没有给出取值。")
            continue
        if ftype in SELECT_TYPES and op in ("in", "not_in"):
            missing = [v for v in values if v not in _options(field)]
            if missing:
                problems.append(f"「{c['field']}」没有选项{'、'.join(_quote(missing))}。")
                continue
            if ftype == "SINGLE_SELECT" and len(values) == 1:
                # 单选只有一个值写「等于」/「不等于」；飞书的「等于」只能选一个选项，多个值写「包含」
                tuples.append([fid, "==" if op == "in" else "!=", values[0]])
            else:
                tuples.append([fid, "intersects" if op == "in" else "disjoint", values])
        elif ftype in TEXT_TYPES and op in ("in", "not_in") and len(values) == 1:
            tuples.append([fid, "==" if op == "in" else "!=", values[0]])
        elif ftype in NUMBER_TYPES and (op in COMPARE_OPS or (op in ("in", "not_in") and len(values) == 1)):
            try:
                number = float(values[0])
            except ValueError:
                problems.append(f"「{c['field']}」是数字字段，「{values[0]}」不是数字。")
                continue
            tuples.append([fid, {"in": "==", "not_in": "!="}.get(op, op), number])
        else:
            problems.append(
                f"「{c['field']}」是 {ftype} 字段，「{condition_text(c, multi_select_names([field]))}」这种条件 lark-cli 写不进去，"
                "请你在飞书里手动配置这一轮的视图。"
            )
    if problems:
        return None, problems
    return {"logic": "and", "conditions": tuples}, []


def _key(c: dict[str, Any]) -> tuple[str, str, frozenset[str]]:
    def norm(v: Any) -> str:
        try:
            return repr(float(v))
        except (TypeError, ValueError):
            return str(v)

    return (c["field"], c["op"], frozenset(norm(v) for v in c.get("values") or []))


def compare(
    expected: list[dict[str, Any]], parsed: dict[str, Any], multi: frozenset[str] = frozenset()
) -> list[str]:
    """Differences between the confirmed conditions and the view read back by the backend."""
    diffs = []
    if str(parsed.get("conjunction") or "and").lower() not in ("and", "且"):
        diffs.append("视图的条件是「满足任一」，不是「同时满足」。")
    actual = [normalize_backend_condition(c) for c in parsed.get("conditions") or []]
    unknown = [c for c, n in zip(parsed.get("conditions") or [], actual) if n is None]
    diffs += [f"读不懂的条件：{c.get('summary') or c}" for c in unknown]
    got = {_key(c): c for c in actual if c}
    want = {_key(c): c for c in expected}
    diffs += [f"少了：{condition_text(c, multi)}" for k, c in want.items() if k not in got]
    diffs += [f"多了：{condition_text(c, multi)}" for k, c in got.items() if k not in want]
    return diffs


def view_url(table_url: str, table_id: str, view_id: str) -> str:
    """The base link with table= and view= pointing at the new view."""
    parts = urlsplit(table_url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in ("table", "view")]
    query += [("table", table_id), ("view", view_id)]
    return urlunsplit(parts._replace(query=urlencode(query)))


def view_name(round_name: str) -> str:
    return f"审核工作台-{round_name}入队"


def coerce_condition(raw: Any) -> dict[str, Any]:
    """A condition passed in by the Agent → module condition; unknown ops are kept and rejected later."""
    if not isinstance(raw, dict):
        return {"field": str(raw), "op": "?", "values": [], "or_empty": False}
    values = raw.get("values")
    if values is None:
        values = [] if raw.get("value") is None else [raw.get("value")]
    if not isinstance(values, list):
        values = [values]
    return {
        "field": str(raw.get("field") or raw.get("field_name") or "").strip(),
        "op": str(raw.get("op") or raw.get("operator") or "").strip(),
        "values": [str(v) for v in values if str(v) != ""],
        "or_empty": bool(raw.get("or_empty")),
    }


def render_plan(plan: dict[str, Any], blocked: bool, multi: frozenset[str] = frozenset()) -> str:
    """Preview of create_enqueue_views: what will be built, or every problem that blocks it."""
    if blocked:
        lines = ["**建视图之前有问题，需要你来处理**"]
        if plan["problems"]:
            lines += [""] + [f"- {p}" for p in plan["problems"]]
        for r in plan["rounds"]:
            if r["problems"]:
                lines += ["", f"**{r['round_name']}**"]
                lines += [f"- {p}".replace("\n", "\n  ") for p in r["problems"]]
        lines += ["", "以上问题处理好之前，我不会在底表建任何视图。"]
        return "\n".join(lines)
    lines = ["**我会在底表新建以下视图，并把链接回填到草稿**", ""]
    for r in plan["rounds"]:
        lines.append(f"**{r['view_name']}**（{r['round_name']}）")
        lines += [f"{i}. {condition_text(c, multi)}" for i, c in enumerate(r["conditions"], 1)]
        if r["replaces_url"]:
            lines.append(f"这一轮草稿里原来的视图链接会被替换：{r['replaces_url']}")
        lines.append("")
    lines += [
        "建好后会让后端重新读一遍每个视图，和上面的条件逐条核对；对不上的那一轮不回填，把差异告诉你。",
        "",
        "**确认在底表建这些视图吗？**",
    ]
    return "\n".join(lines)


def render_results(results: list[dict[str, Any]], backfill: dict[str, Any], link: list[str]) -> str:
    """After create_enqueue_views: per round what happened, nothing hidden, link last."""
    lines = ["**入队视图建立结果**", ""]
    for r in results:
        url = r.get("view_url")
        if r["status"] == "ok":
            lines.append(f"- ✅ {r['round_name']}：已建「{r['view_name']}」，核对一致。{url}")
        elif r["status"] == "skipped":
            lines.append(f"- ⏸ {r['round_name']}：前一轮出错，没有建。")
        elif r["status"] == "mismatch":
            lines.append(f"- ❌ {r['round_name']}：已建「{r['view_name']}」，但后端读出的条件和确认的不一致，没有回填。{url}")
            lines += [f"  - {d}" for d in r["diffs"]]
        else:
            where = f"视图「{r['view_name']}」已建，" if url else ""
            lines.append(f"- ❌ {r['round_name']}：{where}{r['step']}失败：{r.get('message') or '没有返回原因'}")
            if url:
                lines.append(f"  {url}")
    leftover = [r for r in results if r["status"] in ("mismatch", "failed") and r.get("view_url")]
    if leftover:
        lines += ["", "没核对通过的视图我没有删除，留在底表里。要删、要手动改好再用，还是我重新建，你来定。"]
    if backfill and not backfill.get("ok"):
        err = backfill.get("error") or {}
        lines += ["", f"❌ 核对通过的视图链接回填草稿失败：{err.get('message') or err}，链接没有写进配置。"]
    elif backfill.get("missing_views"):
        lines += ["", "🔴 还有轮次没有入队视图，处理好之前不能发布。"]
    return "\n".join(lines + link)
