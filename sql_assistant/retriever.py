"""Keyword matching for the metadata directory."""
import re

SYNONYM_GROUPS = [
    ("解决率", "搞定", "未转人工", "ai解决", "独立解决", "solve_rate"),
    ("好评率", "满意度", "csat", "点赞", "评价"),
    ("分流率", "ai分流", "route_rate"),
    ("首响", "首次响应", "响应时长", "first_response", "sla"),
    ("退货", "退款", "退换货", "return", "refund"),
    ("审核", "通过率", "audit"),
    ("寄回", "寄出", "ship"),
    ("收货", "仓库收货", "receive", "delivery"),
    ("验收", "accept", "acceptance"),
    ("催单", "reminder"),
    ("回复", "公开回复", "reply"),
    ("渠道", "channel", "app", "web", "hms"),
    ("海外", "国内", "区域", "region", "overseas", "cn"),
    ("五日", "净闭环", "闭环", "首任务", "rma", "net_close"),
    ("请求量", "会话", "对话", "im", "session"),
    ("工单", "ticket"),
]

_SYNONYM_MAP = {}
for _group in SYNONYM_GROUPS:
    _norm_group = [item.lower() for item in _group]
    for _term in _norm_group:
        _SYNONYM_MAP[_term] = set(_norm_group) - {_term}

_STOPWORDS = {
    "统计", "查询", "分析", "计算", "查看", "帮我", "一下", "拉一", "拉一下",
    "导出", "多少", "什么", "哪些", "上个", "个月", "上个月", "上周", "本月",
    "今年", "去年", "今天", "昨天", "是否", "以及", "或者", "其中", "分别",
}


def _tokenize(text):
    """Extract ASCII words/snake_case subtokens and CJK 2/3-grams."""
    raw = (text or "").lower()
    tokens = set()

    for word in re.findall(r"[a-z0-9_]+", raw):
        if word in _STOPWORDS:
            continue
        tokens.add(word)
        for part in word.split("_"):
            if len(part) >= 2 and part not in _STOPWORDS:
                tokens.add(part)

    for seq in re.findall(r"[\u4e00-\u9fff]+", raw):
        if len(seq) == 1:
            continue
        for size in (2, 3):
            if len(seq) < size:
                continue
            for idx in range(len(seq) - size + 1):
                gram = seq[idx : idx + size]
                if gram not in _STOPWORDS:
                    tokens.add(gram)
        if len(seq) <= 6 and seq not in _STOPWORDS:
            tokens.add(seq)
    return tokens


def _expand_tokens(text):
    tokens = _tokenize(text)
    expanded = set(tokens)
    lowered = (text or "").lower()
    for term, synonyms in _SYNONYM_MAP.items():
        if term in lowered or term in tokens:
            expanded |= synonyms
            for syn in synonyms:
                expanded |= _tokenize(syn)
    return expanded


def _table_text(name, info):
    parts = [
        name,
        str(info.get("domain") or ""),
        str(info.get("business_meaning") or ""),
        str(info.get("grain") or ""),
    ]
    for col in info.get("columns") or []:
        if isinstance(col, dict):
            parts.append(str(col.get("name") or ""))
            parts.append(str(col.get("meaning") or ""))
            parts.append(str(col.get("enums") or ""))
        else:
            parts.append(str(col))
    return " ".join(parts)


def _metric_text(metric):
    return " ".join(
        [
            str(metric.get("id") or ""),
            str(metric.get("name") or ""),
            str(metric.get("domain") or ""),
            str(metric.get("pitfall_note") or ""),
            " ".join(str(t) for t in (metric.get("dependent_tables") or [])),
        ]
    )


def _score_overlap(query_tokens, doc_tokens, exact_text="", query_text=""):
    if not query_tokens or not doc_tokens:
        return 0.0
    score = float(len(query_tokens & doc_tokens))
    q_lower = (query_text or "").lower()
    e_lower = (exact_text or "").lower()
    if e_lower and q_lower and e_lower in q_lower:
        score += 5.0
    return score


def _build_catalog_overview(all_tables, selected_names):
    pruned = {}
    selected = set(selected_names)
    for name, info in all_tables.items():
        if name in selected:
            continue
        domain = str(info.get("domain") or "未分类")
        pruned.setdefault(domain, []).append(name)
    if not pruned:
        return ""
    lines = []
    for domain, names in pruned.items():
        lines.append(f"- {domain}：{', '.join(names)}")
    return "\n".join(lines)
