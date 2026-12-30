"""Feishu long-connection transport. Conversation decisions stay in the handler."""
import json
import logging
import threading

from .feishu_events import handle_feishu_event, parse_card_action, parse_text_content

logger = logging.getLogger("sql_assistant.feishu")


def serve(app_id, app_secret, handler):
    """Block on the Feishu WebSocket client until the process is stopped."""
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody
    from lark_oapi.event.callback.model.p2_card_action_trigger import (
        CallBackToast,
        P2CardActionTriggerResponse,
    )

    install_card_callback_support()
    api = lark.Client.builder().app_id(app_id).app_secret(app_secret).build()

    def send(chat_id, outgoing):
        if not chat_id or outgoing is None:
            return
        if outgoing.card:
            msg_type = "interactive"
            content = json.dumps(outgoing.card, ensure_ascii=False)
        else:
            msg_type = "text"
            content = json.dumps({"text": outgoing.text}, ensure_ascii=False)
        request = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(chat_id)
                .msg_type(msg_type)
                .content(content)
                .build()
            )
            .build()
        )
        response = api.im.v1.message.create(request)
        if not response.success():
            logger.error("飞书发消息失败 code=%s msg=%s", response.code, response.msg)

    def deliver(event):
        try:
            outgoing = handle_feishu_event(handler, event)
            if outgoing.skip:
                return
            send(event.get("chat_id"), outgoing)
        except Exception:
            logger.exception("处理飞书事件失败")

    def on_message(data):
        message = data.event.message
        sender = data.event.sender
        event = {
            "type": "message",
            "chat_id": message.chat_id if message else "",
            "user_id": _open_id(sender),
            "sender_type": sender.sender_type if sender else "",
            "text": parse_text_content(
                message.message_type if message else "",
                message.content if message else "",
            ),
            "message_id": message.message_id if message else "",
        }
        threading.Thread(target=deliver, args=(event,), daemon=True).start()

    def on_card(data):
        action = data.event.action if data.event else None
        context = data.event.context if data.event else None
        operator = data.event.operator if data.event else None
        parsed_action = parse_card_action(action.value if action else None)
        event = {
            "type": "card",
            "chat_id": context.open_chat_id if context else "",
            "user_id": operator.open_id if operator else "",
            "sender_type": "user",
            "choice": parsed_action.get("choice", "") if parsed_action.get("kind") == "choice" else "",
            "feedback": parsed_action.get("rating", "") if parsed_action.get("kind") == "feedback" else "",
            "trace_id": parsed_action.get("trace_id", "") if parsed_action.get("kind") == "feedback" else "",
            "message_id": context.open_message_id if context else "",
        }
        threading.Thread(target=deliver, args=(event,), daemon=True).start()
        toast = CallBackToast()
        toast.type = "info"
        toast.content = "感谢反馈，已记录" if parsed_action.get("kind") == "feedback" else "已收到，正在生成"
        response = P2CardActionTriggerResponse()
        response.toast = toast
        return response

    dispatcher = (
        lark.EventDispatcherHandler.builder("", "")
        .register_p2_im_message_receive_v1(on_message)
        .register_p2_card_action_trigger(on_card)
        .build()
    )
    client = lark.ws.Client(app_id, app_secret, event_handler=dispatcher)
    logger.info("飞书长连接启动")
    client.start()


def install_card_callback_support():
    """Dispatch card.action frames. lark-oapi 1.9 drops MessageType.CARD before the handler runs."""
    import base64
    import http
    import time

    import lark_oapi.ws.client as ws_client
    from lark_oapi.core.const import UTF_8
    from lark_oapi.core.json import JSON
    from lark_oapi.core.log import logger as sdk_logger
    from lark_oapi.ws.client import _get_by_key
    from lark_oapi.ws.const import (
        HEADER_BIZ_RT,
        HEADER_MESSAGE_ID,
        HEADER_SEQ,
        HEADER_SUM,
        HEADER_TRACE_ID,
        HEADER_TYPE,
    )
    from lark_oapi.ws.enum import MessageType
    from lark_oapi.ws.model import Response

    if getattr(ws_client.Client, "_sql_assistant_card_fix", False):
        return

    async def _handle_data_frame(self, frame):
        headers = frame.headers
        msg_id = _get_by_key(headers, HEADER_MESSAGE_ID)
        trace_id = _get_by_key(headers, HEADER_TRACE_ID)
        part_count = _get_by_key(headers, HEADER_SUM)
        seq = _get_by_key(headers, HEADER_SEQ)
        type_ = _get_by_key(headers, HEADER_TYPE)
        payload = frame.payload
        if int(part_count) > 1:
            payload = self._combine(msg_id, int(part_count), int(seq), payload)
            if payload is None:
                return
        message_type = MessageType(type_)
        response = Response(code=http.HTTPStatus.OK)
        try:
            start = int(round(time.time() * 1000))
            result = None
            if message_type in (MessageType.EVENT, MessageType.CARD):
                result = self._event_handler._do_without_validation(payload)
            else:
                return
            end = int(round(time.time() * 1000))
            header = headers.add()
            header.key = HEADER_BIZ_RT
            header.value = str(end - start)
            if result is not None:
                response.data = base64.b64encode(JSON.marshal(result).encode(UTF_8))
        except Exception as exc:
            sdk_logger.error(
                self._fmt_log(
                    "handle message failed, message_type: {}, message_id: {}, trace_id: {}, err: {}",
                    message_type.value,
                    msg_id,
                    trace_id,
                    exc,
                )
            )
            response = Response(code=http.HTTPStatus.INTERNAL_SERVER_ERROR)
        frame.payload = JSON.marshal(response).encode(UTF_8)
        await self._write_message(frame.SerializeToString())

    ws_client.Client._handle_data_frame = _handle_data_frame
    ws_client.Client._sql_assistant_card_fix = True


def _open_id(sender):
    if sender is None or sender.sender_id is None:
        return ""
    return sender.sender_id.open_id or sender.sender_id.user_id or ""
