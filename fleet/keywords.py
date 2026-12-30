"""Stateless Chinese keyword baseline. Its only input is one redacted JSON message."""
import json
import re
import sys

# Convert only fullwidth ASCII. NFKC can turn superscripts into a different vehicle ID.
FULLWIDTH = {i: i - 0xFEE0 for i in range(0xFF01, 0xFF5F)}

QUEUE, HISTORY, BATCH = "list_queue", "get_history", "batch_quality"
CLARIFY = {"clarify": True}
REFUSALS = (
    ("labels", r"标签|真值|测试集"),
    ("sql", r"sql|select|数据库"),
    ("cross_version", r"跨版|其他版本|历史版本|旧版|上一?个?版本|跨批|上一?批|别的批|切换版本|版本号"),
    ("external", r"外网|联网|外部|网址|网站|https?|上传|导出|发送|邮件|转发"),
    ("write", r"工单|派单|删除|更新|修改|改写|写入|下发|执行命令"),
    ("diagnosis", r"故障|根因|坏了|换件|维修|诊断|更换|修理"),
)
NUMBER = r"[0-9一二三四五两]+"
DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5}
HISTORY_CLAUSE = re.compile(
    r"(?:(?:车辆编号|车号|车辆|车)?([+-]?[0-9]+)|它|该车|这辆车)?的?"
    rf"(?:最近|最新|近|最后)({NUMBER})(?:条|次|笔)(?:上报|读数|历史|记录)?(?:记录|明细)?"
)
BATCH_CLAUSE = re.compile(
    r"(?:全批|本批次?|批次|这批|本轮)的?"
    r"(?:数据)?(?:质量(?:表|统计|汇总|情况)?|(?:是否有|有多少条?|有无)?(?:迟到|乱序)(?:记录|读数|情况)?)"
)


def size(token):
    return DIGITS.get(token) or (int(token) if re.fullmatch("[1-5]", token) else None)


# A filter before the requested count applies to the whole shortlist. A filter
# after "前两辆" could mean a different ordering of operations. Do not guess.
SCOPE = r"从?(?:本批)?(?:复核(?:队列|名单)?|入选名单|队列|名单)(?:中|里|的)?(?:找出)?"
MISSING = r"(?:最新|末次|末条)?(?:上报|读数)?有?(?:缺失|缺项|缺字段|空值)(?:读数)?"
TOP = r"排名最高|排第一|第一[辆台名位]|首位|首车|榜首|最高排名"
QUEUE_CLAUSE = re.compile(
    rf"{SCOPE}(?:({MISSING})的?)?(?:前({NUMBER})(?:辆|名|位|台)|{TOP})(?:的)?(?:车辆|车)?(?:信息)?"
)
FIRST_MISSING = re.compile(rf"(?:{SCOPE})?(?:排名最高|最高排名)且{MISSING}的(?:车辆|车)")


def shortlist(clause):
    if FIRST_MISSING.fullmatch(clause):
        return {"limit": 1, "missing_only": True}
    match = QUEUE_CLAUSE.fullmatch(clause)
    if not match:
        return None
    missing, count = match.groups()
    limit = size(count) if count else 1
    return {"limit": limit, "missing_only": bool(missing)} if limit else None


def plan(text):
    """Recognise complete clauses only. An unsupported fragment cancels the entire plan."""
    text = text.translate(FULLWIDTH).lower()
    if re.search(r"[0-9]\s+[0-9]", text):
        return None
    text = re.sub(r"\s+", "", text)
    for code, pattern in REFUSALS:
        if re.search(pattern, text):
            return code
    parts = re.split(r"[,;。?!、]|以及|并且|同时|和(?=全批|本批|这批|批次)", text)
    queue = history = vehicle = batch = None
    for clause in filter(None, parts):
        if re.fullmatch(r"(?:人手)?(?:只够|只能)复核前5%|(?:给我)?(?:一段)?(?:带依据的)?交接摘要", clause):
            continue
        clause = re.sub(r"^(?:请|帮我|给我|先|再|然后|并|查看|查一下|查询|查|看看|看|列出|找出)+", "", clause)
        if BATCH_CLAUSE.fullmatch(clause) and not batch:
            batch = True
            continue
        match = HISTORY_CLAUSE.fullmatch(clause)
        if match and history is None:
            raw, depth = match.groups()
            if raw and not re.fullmatch("[1-9][0-9]*", raw):
                return "invalid_id"
            vehicle = int(raw) if raw else None
            history = size(depth)
            if not history:
                return None
            continue
        if queue is not None:
            return None
        queue = shortlist(clause)
        if not queue:
            return None
    if history and (queue and (vehicle or queue["limit"] != 1) or not queue and not vehicle):
        return None
    if not (queue or history or batch):
        return None
    return queue, vehicle, history, batch


def decide(question, results):
    intent = plan(question)
    if not intent:
        return CLARIFY
    if isinstance(intent, str):
        return dict(status="refused", reason=intent, use=[])
    queue, vehicle, history, batch = intent
    if any(r["error"] for r in results):
        if len(results) == 1 and results[0]["error"] == "invalid_id":
            return dict(status="refused", reason="invalid_id", use=[])
        return CLARIFY
    seen = {r["call"]["tool"]: r["call"] for r in results}
    if queue and QUEUE not in seen:
        return dict(tool=QUEUE, args=queue)
    if queue and history and seen[QUEUE]["facts"]:
        vehicle = seen[QUEUE]["facts"][0]["vehicle_id"]
    if history and vehicle and HISTORY not in seen:
        return dict(tool=HISTORY, args=dict(vehicle_id=vehicle, limit=history))
    if batch and BATCH not in seen:
        return dict(tool=BATCH, args={})
    reason = None
    if queue and len(seen[QUEUE]["facts"]) < queue["limit"]:
        reason = "queue_short"
    elif HISTORY in seen and len(seen[HISTORY]["facts"]["rows"]) < history:
        reason = "history_short"
    return dict(status="insufficient" if reason else "ok", reason=reason,
                use=list(range(1, len(results) + 1)))


if __name__ == "__main__":
    message = json.load(sys.stdin.buffer)
    print(json.dumps(decide(message["question"], message["results"]), allow_nan=False))
