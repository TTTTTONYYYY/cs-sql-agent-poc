"""Hybrid graph-aware schema routing and dynamic few-shot selection."""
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

_JOIN_INTENT_WORDS = ("宽表", "明细", "关联", "退款", "首任务", "回复", "催单", "净处理", "闭环")
_CROSS_DOMAIN_WORDS = ("跨业务", "跨域", "汇总", "宽表")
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


def _rank_examples(examples, query_tokens, selected_tables, selected_domains, max_examples):
    if not examples:
        return []
    limit = max(1, int(max_examples)) if max_examples is not None else len(examples)
    if len(examples) <= limit and not query_tokens:
        return list(examples)

    scored = []
    selected_set = set(selected_tables)
    domain_tokens = _tokenize(" ".join(selected_domains))
    for idx, ex in enumerate(examples):
        ex_text = " ".join(
            [
                str(ex.get("title") or ""),
                str(ex.get("question") or ""),
                str(ex.get("query_type") or ""),
                str(ex.get("rule_summary") or ""),
                str(ex.get("sql") or ""),
            ]
        )
        ex_tokens = _expand_tokens(ex_text)
        score = float(len(query_tokens & ex_tokens))
        sql_lower = str(ex.get("sql") or "").lower()
        for tname in selected_set:
            if re.search(rf"\b{re.escape(tname.lower())}\b", sql_lower):
                score += 2.5
        score += 0.5 * len(domain_tokens & ex_tokens)
        scored.append((score, -idx, ex))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    chosen = [item[2] for item in scored[:limit]]
    return chosen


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


def select_context(
    query,
    bundle,
    *,
    route_threshold=8,
    max_tables=6,
    max_examples=3,
    force_route=False,
    history_text="",
):
    """Select relevant tables, join closure, metrics, and few-shot examples for a query."""
    all_tables = bundle.get("tables") or {}
    all_joins = bundle.get("joins") or []
    all_metrics = bundle.get("metrics") or []
    all_examples = bundle.get("examples") or []
    total_tables = len(all_tables)

    combined_query = "\n".join(part for part in (query, history_text) if (part or "").strip()).strip()
    query_tokens = _expand_tokens(combined_query)
    raw_query_tokens = _expand_tokens(query)

    if not combined_query or (not force_route and total_tables <= route_threshold):
        examples = _rank_examples(
            all_examples,
            query_tokens,
            list(all_tables),
            {str(info.get("domain") or "") for info in all_tables.values()},
            max_examples,
        )
        scoped = dict(bundle)
        scoped["examples"] = examples
        return {
            "bundle": scoped,
            "routed": False,
            "selected_tables": list(all_tables),
            "total_tables": total_tables,
            "catalog_overview": "",
        }

    table_scores = {}
    table_domains = {}
    for name, info in all_tables.items():
        doc_tokens = _tokenize(_table_text(name, info))
        score = _score_overlap(query_tokens, doc_tokens, exact_text=name, query_text=combined_query)
        domain = str(info.get("domain") or "")
        table_domains[name] = domain
        if domain and domain.lower() in combined_query.lower():
            score += 3.0
        table_scores[name] = score

    metric_scores = []
    for idx, metric in enumerate(all_metrics):
        doc_tokens = _tokenize(_metric_text(metric))
        score = _score_overlap(
            query_tokens,
            doc_tokens,
            exact_text=str(metric.get("name") or ""),
            query_text=combined_query,
        )
        metric_scores.append((score, -idx, metric))

    top_table_score = max(table_scores.values(), default=0.0)
    top_metric_score = max((item[0] for item in metric_scores), default=0.0)
    if top_table_score < 2.0 and top_metric_score < 2.0:
        examples = _rank_examples(
            all_examples,
            query_tokens,
            list(all_tables),
            set(table_domains.values()),
            max_examples,
        )
        scoped = dict(bundle)
        scoped["examples"] = examples
        return {
            "bundle": scoped,
            "routed": False,
            "selected_tables": list(all_tables),
            "total_tables": total_tables,
            "catalog_overview": "",
        }

    # Boost tables referenced by strong metric matches
    boosted_scores = dict(table_scores)
    matched_metrics = []
    for score, _neg_idx, metric in sorted(metric_scores, key=lambda item: (item[0], item[1]), reverse=True):
        if score <= 0.0:
            continue
        matched_metrics.append((score, metric))
        for dep in metric.get("dependent_tables") or []:
            if dep in boosted_scores:
                boosted_scores[dep] += score * 1.2

    # Pick seed tables up to max_tables
    table_order = list(all_tables.keys())
    ranked_tables = sorted(
        table_order,
        key=lambda name: (boosted_scores.get(name, 0.0), -table_order.index(name)),
        reverse=True,
    )

    selected = []
    selected_set = set()
    budget = max(1, int(max_tables))
    is_cross_domain = any(word in combined_query for word in _CROSS_DOMAIN_WORDS)

    # First ensure dependent tables of top matched metrics are included cleanly
    top_metric_cutoff = max(2.0, top_metric_score * 0.45) if matched_metrics else 0.0
    for score, metric in matched_metrics:
        if score < top_metric_cutoff and len(selected) >= budget:
            continue
        deps = [dep for dep in (metric.get("dependent_tables") or []) if dep in all_tables]
        if len(selected) + len([d for d in deps if d not in selected_set]) <= budget or score >= top_metric_cutoff:
            for dep in deps:
                if dep not in selected_set:
                    selected.append(dep)
                    selected_set.add(dep)
        if len(selected) >= budget and not is_cross_domain:
            break

    # Fill remaining budget with top ranked tables that have meaningful signal
    top_boosted = max((boosted_scores.get(name, 0.0) for name in ranked_tables), default=0.0)
    fill_floor = max(2.0, top_boosted * 0.2)
    for name in ranked_tables:
        if len(selected) >= budget:
            break
        if name in selected_set:
            continue
        if boosted_scores.get(name, 0.0) < fill_floor:
            continue
        selected.append(name)
        selected_set.add(name)

    if not selected:
        selected = ranked_tables[:budget]
        selected_set = set(selected)

    # Join-graph closure: include 1:N or related join partners when join intent or partner signal exists
    has_join_intent = any(word in combined_query for word in _JOIN_INTENT_WORDS)
    changed = True
    while changed:
        changed = False
        for item in all_joins:
            left_t = item.get("left_table")
            right_t = item.get("right_table")
            if left_t not in all_tables or right_t not in all_tables:
                continue
            if left_t in selected_set and right_t in selected_set:
                continue
            join_tokens = _tokenize(str(item.get("business_meaning") or "") + " " + str(item.get("join_key") or ""))
            join_signal = len(query_tokens & join_tokens) > 0
            if left_t in selected_set and (
                boosted_scores.get(right_t, 0.0) > 1.0
                or join_signal
                or (has_join_intent and "1:N" in str(item.get("relation") or ""))
            ):
                selected.append(right_t)
                selected_set.add(right_t)
                changed = True
            elif right_t in selected_set and (
                boosted_scores.get(left_t, 0.0) > 1.0
                or join_signal
                or (has_join_intent and "1:N" in str(item.get("relation") or ""))
            ):
                selected.append(left_t)
                selected_set.add(left_t)
                changed = True

    # Preserve original table ordering for deterministic prompt rendering
    selected_ordered = [name for name in table_order if name in selected_set]
    scoped_tables = {name: all_tables[name] for name in selected_ordered}
    scoped_joins = [
        item
        for item in all_joins
        if item.get("left_table") in selected_set and item.get("right_table") in selected_set
    ]
    scoped_metrics = [
        metric
        for metric in all_metrics
        if all(dep in selected_set for dep in (metric.get("dependent_tables") or []))
    ]
    selected_domains = {table_domains[name] for name in selected_ordered if table_domains.get(name)}
    examples = _rank_examples(
        all_examples,
        raw_query_tokens or query_tokens,
        selected_ordered,
        selected_domains,
        max_examples,
    )
    catalog_overview = _build_catalog_overview(all_tables, selected_ordered)

    scoped_bundle = {
        "tables": scoped_tables,
        "joins": scoped_joins,
        "metrics": scoped_metrics,
        "system_prompt": bundle.get("system_prompt", ""),
        "examples": examples,
    }
    return {
        "bundle": scoped_bundle,
        "routed": len(selected_ordered) < total_tables,
        "selected_tables": selected_ordered,
        "total_tables": total_tables,
        "catalog_overview": catalog_overview,
    }
