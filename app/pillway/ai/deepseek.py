"""Talks to DeepSeek's API (https://api-docs.deepseek.com). Standard library only: nothing to install.

Called by: ai/client.py when `provider = "deepseek"` in settings.toml.
It offers the same small interface the Gemini SDK had (`.models.generate_content(...)` returning
an object with `.text`), so the rest of the app, the tests and the offline fallback don't change.

What the DeepSeek docs say, and how we follow it (plain words):
  * One endpoint: POST https://api.deepseek.com/chat/completions, key sent as
    "Authorization: Bearer <key>". Request/response look like OpenAI's chat API.
  * Models: "deepseek-flash" (fast, cheap) and "deepseek-v4-pro" (stronger, slower, dearer).
  * JSON Output: we send response_format {"type": "json_object"}. The docs require the word
    "json" in the prompt (all of Sarah's prompts say "Answer ONLY with JSON"; we add a line
    if one ever doesn't), and warn the reply can come back BLANK: we treat blank as a bad
    reply so the client retries once and then uses the offline backup.
  * Thinking mode is ON by default and makes replies slower. Chats, calls and safety checks
    turn it off ({"thinking": {"type": "disabled"}}); the care plan may think a little
    ({"thinking": {"type": "enabled"}} + reasoning_effort "low"/"high").
  * Errors: 401 wrong key, 402 no balance left, 422/400 bad request, 429 too many requests,
    500/503 server busy. We raise them with the code in the message so the client can react
    (429 -> short pause, then backup lines).
"""

import json
import re
import ssl
import urllib.error
import urllib.request
from types import SimpleNamespace

BASE_URL = "https://api.deepseek.com"
ENDPOINT = "/chat/completions"
MODELS = ("deepseek-flash", "deepseek-v4-pro")
ERRORS = {
    400: "the request was not in the right format",
    401: "the API key was rejected (check you copied all of it)",
    402: "the DeepSeek account has no balance left (top up at platform.deepseek.com)",
    422: "a setting in the request is not valid (check the model name)",
    429: "too many requests right now (rate limit)",
    500: "DeepSeek had a server problem",
    502: "DeepSeek (or the network on the way) had a gateway error",
    503: "DeepSeek is overloaded right now",
    504: "DeepSeek took too long to answer (gateway timeout)",
}


_CONTEXT = {}


def _ssl_context():
    """Use certifi's certificates when available (python.org Python on Mac often lacks them).

    If SSL_CERT_FILE is set (company networks, proxies), Python's normal lookup honours it instead.
    Made once and reused (it was rebuilt, reading the certificate file, for every request).
    """
    import os
    key = os.environ.get("SSL_CERT_FILE", "")
    if key not in _CONTEXT:
        _CONTEXT[key] = _new_ssl_context()
    return _CONTEXT[key]


def _new_ssl_context():
    import os
    if os.environ.get("SSL_CERT_FILE"):
        return ssl.create_default_context()
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def build_body(model, system_text, user_text, max_tokens, thinking="off", json_mode=True, deepseek_thinking=True):
    """The JSON body sent (kept separate so tests and --show-ai-payload can see it).

    deepseek_thinking: add DeepSeek's own "thinking" switch. Other OpenAI-compatible services don't
    know it, so it is left out for them.
    """
    if json_mode and "json" not in (system_text + user_text).lower():
        system_text += "\n\nAnswer with one json object."
    body = {"model": model,
            "messages": [{"role": "system", "content": system_text}, {"role": "user", "content": user_text}],
            "max_tokens": int(max_tokens), "stream": False}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if not deepseek_thinking:
        return body
    if thinking in (None, "off", "minimal"):
        body["thinking"] = {"type": "disabled"}
    else:
        body["thinking"] = {"type": "enabled"}
        body["reasoning_effort"] = "low" if thinking == "low" else "high"
    return body


def clean_base_url(base_url):
    """Accept the address however it was pasted: ".../v1", ".../v1/chat/completions", or a local
    server's bare "http://localhost:11434" (Ollama and LM Studio answer under /v1)."""
    base = (base_url or BASE_URL).strip().rstrip("/")
    if base.endswith(ENDPOINT):
        base = base[: -len(ENDPOINT)]
    if re.fullmatch(r"https?://(?:localhost|127\.0\.0\.1)(?::\d+)?", base):
        base += "/v1"
    return base


# OpenAI's reasoning models (o1, o3, o4-mini, gpt-5...; also "openai/o3" on OpenRouter) only accept
# max_completion_tokens and their default temperature.
REASONING_MODEL = re.compile(r"(?:^|/)(?:o\d|gpt-5)", re.I)


def for_reasoning_model(body):
    body = dict(body)
    if "max_tokens" in body:
        body["max_completion_tokens"] = body.pop("max_tokens")
    body.pop("temperature", None)
    return body


_REPLY = re.compile(r'"reply"\s*:\s*"((?:[^"\\]|\\.)*)"')


def reply_so_far(partial):
    """Sarah's words from a half-received JSON answer, once they are complete (else None)."""
    found = _REPLY.search(partial)
    if not found:
        return None
    try:
        return json.loads('"' + found.group(1) + '"')
    except ValueError:
        return None


def read_stream(lines, on_reply):
    """Read a streamed answer ("data: {...}" lines). Hands her words to on_reply as soon as they are
    complete, and returns the answer in the usual (not streamed) shape, so nothing else changes."""
    content, finish, told = [], None, False
    for raw in lines:
        line = raw.strip()
        if not line.startswith(b"data:"):
            continue
        line = line[5:].strip()
        if line == b"[DONE]":
            break
        for choice in json.loads(line.decode("utf-8")).get("choices") or []:
            piece = (choice.get("delta") or {}).get("content")
            if piece:
                content.append(piece)
                if not told:
                    words = reply_so_far("".join(content))
                    if words is not None:
                        told = True
                        try:
                            on_reply(words)
                        except Exception:          # the listener must never break the reply itself
                            pass
            finish = choice.get("finish_reason") or finish
    return {"choices": [{"message": {"content": "".join(content)}, "finish_reason": finish}]}


def read_reply(data):
    """The answer text from DeepSeek's response JSON. Raises ValueError if there's nothing usable."""
    choice = (data.get("choices") or [{}])[0]
    text = ((choice.get("message") or {}).get("content") or "").strip()
    reason = choice.get("finish_reason")
    if reason == "length":
        raise ValueError("the reply was cut off (max_tokens too small)")
    if reason in ("content_filter", "insufficient_system_resource"):
        raise ValueError(f"DeepSeek stopped early ({reason})")
    return text   # may be "" (blank JSON reply, see the docs): the parser treats that as a bad reply


class DeepSeekClient:
    streams_reply = True      # can hand Sarah's words over early (see read_stream)
    """Drop-in for the old Gemini SDK object: client.models.generate_content(model, contents, config).

    Works with ANY service that speaks the OpenAI chat-completions format (OpenAI, Groq, Mistral,
    OpenRouter, Together, a local Ollama or LM Studio...): give its base_url. DeepSeek is the default.
    """

    def __init__(self, api_key, timeout_seconds=20, base_url=BASE_URL, deepseek_thinking=True, json_mode=True):
        self._key = api_key
        self.timeout = timeout_seconds
        self.base_url = clean_base_url(base_url)
        self.deepseek_thinking = deepseek_thinking
        self.json_mode = json_mode
        self.models = SimpleNamespace(generate_content=self.generate_content)

    def generate_content(self, model, contents, config):
        on_reply = config.get("on_reply")
        system = config.get("system_instruction") or ""
        thinking = (config.get("thinking_config") or {}).get("thinking_level", "off")
        timeout = ((config.get("http_options") or {}).get("timeout") or self.timeout * 1000) / 1000
        json_mode = self.json_mode and config.get("response_mime_type") == "application/json"
        body = build_body(model, system, contents, config.get("max_output_tokens", 1024), thinking, json_mode,
                          self.deepseek_thinking)
        if config.get("temperature") is not None:
            body["temperature"] = config["temperature"]   # ignored by DeepSeek while it "thinks" (docs)
        if not self.deepseek_thinking and REASONING_MODEL.search(model):
            body = for_reasoning_model(body)
        try:
            if on_reply and json_mode:
                return SimpleNamespace(text=read_reply(self.post(dict(body, stream=True), timeout, on_reply)))
            return SimpleNamespace(text=read_reply(self.post(body, timeout)))
        except RuntimeError as error:
            # Some services reject max_tokens or a custom temperature (OpenAI's newer models say
            # "use max_completion_tokens" / "temperature does not support 0.7"): ask once more without.
            low = str(error).lower()
            if self.deepseek_thinking or not ("max_tokens" in low or "temperature" in low) or "max_tokens" not in body \
                    and "temperature" not in body:
                raise
            return SimpleNamespace(text=read_reply(self.post(for_reasoning_model(body), timeout)))

    def post(self, body, timeout, on_reply=None):
        from .. import net
        url, data = self.base_url + ENDPOINT, json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   **({"Authorization": f"Bearer {self._key}"} if self._key else {})}
        request = urllib.request.Request(url, data=data, method="POST", headers=headers)
        try:
            if body.get("stream"):
                if net.enabled(url):
                    conn, response = net.open_post(url, data, headers, timeout)
                    try:
                        answer = read_stream(response, on_reply)
                        response.read()               # the stream's end, so the connection can be reused
                    except BaseException:
                        conn.close()
                        raise
                    net.release(conn, response)
                    return answer
                with urllib.request.urlopen(request, timeout=timeout, context=_ssl_context()) as response:
                    return read_stream(response, on_reply)
            if net.enabled(url):          # a kept-open connection: no new handshake for every reply
                return net.post_json(url, data, headers, timeout)
            with urllib.request.urlopen(request, timeout=timeout, context=_ssl_context()) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = ""
            try:
                problem = json.loads(error.read().decode("utf-8", "replace")).get("error", "")
                detail = problem.get("message", "") if isinstance(problem, dict) else str(problem)
            except Exception:
                pass
            meaning = ERRORS.get(error.code, "unexpected error")
            raise RuntimeError(f"{error.code} {meaning}" + (f": {detail[:160]}" if detail else "")) from None
        except urllib.error.URLError as error:
            raise ConnectionError(f"couldn't reach the AI service at {self.base_url} ({error.reason})") from None

    def __repr__(self):   # never show the key, even in a debugger or error report
        return "DeepSeekClient(key=…%s)" % (self._key[-4:] if self._key else "none")


OpenAICompatibleClient = DeepSeekClient     # the same connector, under the name that says what it is
