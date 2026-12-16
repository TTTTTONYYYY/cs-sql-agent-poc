"""Feishu interactive card payloads. No network calls."""


def clarify_card(question, options):
    body = question.strip() + "\n\n可以直接点选，也可以打字回复。"
    return _card("需要确认口径", "orange", body, options)


def result_card(text):
    return _card("取数结果", "blue", text, None)


def refusal_card(text):
    return _card("当前配置回答不了", "red", text, None)


def _card(title, template, markdown_text, buttons):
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
                        "value": {"choice": label},
                    }
                    for index, label in enumerate(buttons)
                ],
            }
        )
    return {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title}, "template": template},
        "elements": elements,
    }
