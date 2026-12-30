"""Feishu interactive card payloads. No network calls."""


def clarify_card(question, options, trace_id=""):
    body = question.strip() + "\n\n" + ("可以直接点选，也可以打字回复。" if options else "请打字回复。")
    return _card("需要确认口径", "orange", body, options, trace_id=trace_id)


def result_card(text, trace_id=None):
    actions = [
        {"label": "👍 准确可用", "type": "default", "value": {"feedback": "up", "trace_id": trace_id or ""}},
        {"label": "👎 有误/待修正", "type": "default", "value": {"feedback": "down", "trace_id": trace_id or ""}},
    ]
    return _card("取数结果", "blue", text, None, raw_actions=actions)


def refusal_card(text):
    return _card("当前配置回答不了", "red", text, None)


def _card(title, template, markdown_text, buttons, raw_actions=None, trace_id=""):
    elements = [{"tag": "div", "text": {"tag": "lark_md", "content": markdown_text}}]
    if buttons:
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": label},
                        "type": "primary" if index == 0 else "default",
                        "value": {"choice": label, "trace_id": trace_id},
                    }
                    for index, label in enumerate(buttons)
                ],
            }
        )
    elif raw_actions:
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": item["label"]},
                        "type": item.get("type") or "default",
                        "value": item["value"],
                    }
                    for item in raw_actions
                ],
            }
        )
    return {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title}, "template": template},
        "elements": elements,
    }
