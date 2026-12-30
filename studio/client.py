"""Transport for Responses, Chat Completions and Anthropic Messages, streaming and JSON."""

from __future__ import annotations

import json
import socket
import threading
from urllib import error, parse, request

from . import VERSION
from .ai import LEVELS, ApiError, Profile, payload
from .i18n import tr


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _detail(data):
    if not isinstance(data, dict):
        return tr("服务返回的数据格式错误")
    err = data.get("error") or data
    return str(
        (err.get("message") or err.get("code") or tr("服务拒绝请求")) if isinstance(err, dict) else err
    )[:600]


def _content(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            v.get("text", "")
            for v in value
            if isinstance(v, dict) and v.get("type") in ("output_text", "text")
        )
    return ""


def _result(data):
    if data.get("error") or data.get("status") == "failed":
        raise ApiError(_detail(data))
    if data.get("status") in ("incomplete", "cancelled", "in_progress"):
        raise ApiError(tr("回答未完成，请缩短上下文或更换模型。未生成可应用的代码。"))
    if data.get("type") == "message":
        if data.get("stop_reason") not in ("end_turn", "stop_sequence"):
            raise ApiError(tr("Messages 未正常结束，请缩短上下文或更换模型。未生成可应用的代码。"))
        return _content(data.get("content"))
    if data.get("choices"):
        first = data["choices"][0]
        if first.get("finish_reason") not in ("stop", None):
            raise ApiError(tr("服务未返回完整的文本结果，请调整问题或上下文。"))
        return _content((first.get("message") or {}).get("content")) or first.get("text", "")
    return _content(data.get("output_text")) or "".join(
        _content(item.get("content")) for item in data.get("output", []) if item.get("type") == "message"
    )


class Client:
    def __init__(self, profile: Profile, cancelled=None):
        self.p = profile
        self.cancelled = cancelled or threading.Event()
        self._active = None

    def stop(self):
        self.cancelled.set()
        active = self._active
        if active:
            try:
                active.fp.raw._sock.shutdown(socket.SHUT_RDWR)
            except (AttributeError, OSError):
                pass

    def _open(self, suffix, body=None):
        base = self.p.endpoint()
        if self.p.service == "bailian" and suffix.startswith("models"):
            base = base.removesuffix("/compatible-mode/v1") + "/api/v1"
        url = base + "/" + suffix
        headers = {"User-Agent": "VerilogStudio/" + VERSION, "Accept": "application/json"}
        if self.p.protocol == "messages":
            headers["anthropic-version"] = "2026-10-21"
        token = self.p.token()
        if not token and self.p.service != "custom":
            raise ApiError(tr("请先在 AI 设置中填写此服务的 API Key。"))
        if token:
            if not token.isascii() or not all(32 < ord(c) < 127 for c in token):
                raise ApiError(tr("请检查 API Key 中的空格或特殊字符。"))
            if self.p.protocol == "messages":
                headers["x-api-key"] = token
            else:
                headers["Authorization"] = "Bearer " + token
        raw = None
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
            if self.p.stream:
                headers["Accept"] = "text/event-stream, application/json"
        req = request.Request(url, data=raw, headers=headers)
        opener = request.build_opener(NoRedirect())
        try:
            res = opener.open(req, timeout=120 if raw else 20)
            self._active = res
            return res
        except error.HTTPError as exc:
            with exc:
                detail = ""
                try:
                    detail = _detail(json.loads(exc.read(32768)))
                except (ValueError, TypeError):
                    pass
            desc = {
                400: tr("请核对模型和思考参数"),
                401: tr("API Key 无效或已过期"),
                403: tr("账号或模型权限不足"),
                404: tr("请核对基础地址和模型 ID"),
                429: tr("请求受限或额度不足"),
            }.get(exc.code, tr("请检查服务状态"))
            if 300 <= exc.code < 400:
                desc = tr("已阻止重定向，请直接填写最终 API 地址")
            if token:
                detail = detail.replace(token, tr("[已隐藏]"))
            raise ApiError(f"HTTP {exc.code}  {desc}  {detail}".rstrip()) from None
        except (OSError, ValueError) as exc:
            raise ApiError(
                tr("连接 API 失败，请检查地址、代理和网络。{0}", getattr(exc, "reason", type(exc).__name__))
            ) from None

    def _json(self, fp):
        raw = fp.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise ApiError(tr("API 返回超过 8 MiB，请缩小上下文。"))
        try:
            return json.loads(raw)
        except ValueError:
            raise ApiError(tr("接口未返回有效 JSON，请检查基础地址或开启流式开关。")) from None

    def models(self):
        try:
            return self._list_models()
        except ApiError as exc:
            token = self.p.token()
            raise ApiError(str(exc).replace(token, tr("[已隐藏]")) if token else str(exc)) from None

    def _list_models(self):
        result, tail = {}, ""
        token = self.p.token()
        aliyun = self.p.service == "bailian"
        for page in range(1, 31):
            if self.cancelled.is_set():
                raise InterruptedError
            if aliyun:
                tail = f"?page_no={page}&page_size=100"
            with self._open("models" + tail) as response:
                data = self._json(response)
            self._active = None
            if isinstance(data, dict) and (data.get("error") or data.get("success") is False):
                raise ApiError(_detail(data))
            if aliyun and isinstance(data, dict):
                data = data.get("output", data)
            items = data.get("data", data.get("models", [])) if isinstance(data, dict) else data
            if not isinstance(items, list):
                raise ApiError(tr("无法解析模型列表，预期 data 为数组。"))
            last = ""
            for item in items:
                if isinstance(item, str):
                    item = {"id": item}
                if not isinstance(item, dict):
                    continue
                ident = item.get("id") or item.get("model") or item.get("name")
                if not isinstance(ident, str) or len(ident) > 255 or not ident.strip():
                    continue
                if (
                    (token and ident == token)
                    or (len(token) >= 8 and token in ident)
                    or any(ord(c) < 32 for c in ident)
                ):
                    continue
                last = ident.strip()
                if self.p.service == "gemini":
                    last = last.removeprefix("models/")
                caps = item.get("capabilities")
                effort = (
                    item.get("effort")
                    or item.get("reasoning")
                    or (caps.get("effort") if isinstance(caps, dict) else None)
                    or {}
                )
                options = (
                    (effort.get("supported_levels") or effort.get("efforts"))
                    if isinstance(effort, dict)
                    else []
                )
                options = (
                    options or item.get("supported_reasoning_efforts") or item.get("reasoning_efforts") or []
                )
                if isinstance(effort, dict) and not options:
                    options = [
                        v
                        for v in LEVELS
                        if effort.get(v) is True
                        or (isinstance(effort.get(v), dict) and effort[v].get("supported") is True)
                    ]
                if isinstance(effort, dict) and effort.get("supported") is False:
                    options = ["auto"]
                result[last] = (
                    list(dict.fromkeys(x for x in options if isinstance(x, str) and x in LEVELS))
                    if isinstance(options, list)
                    else []
                )
            if aliyun and isinstance(data, dict):
                size, total = data.get("page_size", 100), data.get("total", 0)
                if not isinstance(size, int) or not isinstance(total, int) or size <= 0:
                    raise ApiError(tr("模型列表的分页字段无效。"))
                if size * page < total and items:
                    continue
                break
            if isinstance(data, dict) and data.get("nextPageToken") and last:
                after = "?" + parse.urlencode({"pageToken": str(data["nextPageToken"])})
            elif isinstance(data, dict) and data.get("has_more") and last:
                key = "after_id" if self.p.protocol == "messages" else "after"
                after = "?" + parse.urlencode({key: data.get("last_id") or last})
            else:
                break
            if tail == after:
                raise ApiError(tr("模型接口分页游标重复，刷新已停止。"))
            tail = after
        else:
            raise ApiError(tr("模型接口分页超过 30 页，请手动填写模型 ID。"))
        if not result:
            raise ApiError(tr("此 API 没有返回可识别的模型，请检查权限或手工输入模型 ID。"))
        return dict(sorted(result.items(), key=lambda pair: pair[0].casefold()))

    def test_model(self):
        """Exercise the selected generation API without any source, logs, or coding guidance."""
        body = payload(self.p, tr("请只回复 OK"))
        body.pop("instructions", None)
        body.pop("system", None)
        if "messages" in body:
            body["messages"] = body["messages"][-1:]
        return self._generate(body, lambda _: None).strip()

    def answer(self, prompt, on_text=lambda _: None):
        return self._generate(payload(self.p, prompt), on_text)

    def _generate(self, body, on_text):
        suffix = {"responses": "responses", "chat": "chat/completions", "messages": "messages"}[
            self.p.protocol
        ]
        if self.cancelled.is_set():
            raise InterruptedError
        try:
            with self._open(suffix, body) as response:
                if response.headers.get_content_type() == "text/event-stream":
                    answer = self._stream(response, on_text)
                else:
                    data = self._json(response)
                    answer = _result(data)
                    if answer:
                        on_text(answer)
        except ApiError as exc:
            token = self.p.token()
            raise ApiError(str(exc).replace(token, tr("[已隐藏]")) if token else str(exc)) from None
        except (TypeError, AttributeError, KeyError, ValueError, IndexError):
            raise ApiError(tr("API 的应答结构无法识别，请检查协议和模型。")) from None
        finally:
            self._active = None
        if self.cancelled.is_set():
            raise InterruptedError
        if not answer.strip():
            raise ApiError(tr("模型未返回可用正文，请检查模型、额度或降低思考程度。"))
        return answer

    def _stream(self, response, on_text):
        parts, finished, total = [], False, 0
        proper_stop = False
        for raw in response:
            if self.cancelled.is_set():
                raise InterruptedError
            total += len(raw)
            if total > 16 * 1024 * 1024:
                raise ApiError(tr("流式输出过长，请缩短输入或拆分任务。"))
            if not raw.startswith(b"data:"):
                continue
            chunk = raw[5:].strip()
            if chunk == b"[DONE]":
                if not finished:
                    raise ApiError(tr("流式回答缺少正常结束事件，请检查协议或关闭流式后重试。"))
                break
            if not chunk:
                continue
            event = json.loads(chunk)
            kind = event.get("type", "")
            if kind in ("error", "response.failed") or event.get("error"):
                raise ApiError(_detail(event.get("response") or event))
            if kind in ("response.incomplete", "response.cancelled"):
                raise ApiError(tr("生成提前结束，为避免残缺修改，请重新请求。"))
            value = ""
            if kind == "response.output_text.delta":
                value = event.get("delta", "")
            elif kind == "response.completed":
                response_body = event.get("response") or {}
                if response_body.get("status", "completed") != "completed" or response_body.get("error"):
                    raise ApiError(tr("Responses 回复截断或未完成，已禁止应用代码。"))
                finished = True
                if not parts:
                    value = _result(response_body)
            elif kind == "content_block_start":
                block = event.get("content_block", {})
                if block.get("type") == "text":
                    value = block.get("text", "")
            elif kind == "content_block_delta":
                delta = event.get("delta", {})
                if delta.get("type") == "text_delta":
                    value = delta.get("text", "")
            elif kind == "message_delta":
                why = (event.get("delta") or {}).get("stop_reason")
                if why:
                    if why not in ("end_turn", "stop_sequence"):
                        raise ApiError(tr("Messages 回复截断或未完成，已禁止应用代码。"))
                    proper_stop = True
            elif kind == "message_stop":
                if not proper_stop:
                    raise ApiError(tr("Messages 缺少正常结束原因。"))
                finished = True
                break
            elif event.get("choices"):
                choice = event["choices"][0]
                reason = choice.get("finish_reason")
                if reason not in ("stop", None):
                    raise ApiError(tr("此回答未完整生成，已禁止应用不完整代码。"))
                if reason == "stop":
                    finished = True
                value = _content((choice.get("delta") or {}).get("content")) or choice.get("text", "")
            if value:
                parts.append(value)
                on_text(value)
        if not finished:
            raise ApiError(tr("流式连接提前中断，回答不完整，请重试。"))
        return "".join(parts)
