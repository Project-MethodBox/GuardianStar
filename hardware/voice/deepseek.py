"""DeepSeek speech-to-text and text intent requests."""

from contextlib import closing
import http.client
import json
from uuid import uuid4


class DeepSeekError(RuntimeError):
    pass


class DeepSeek:
    def __init__(self, api_key: str, model: str, timeout: float):
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("请在 local.toml 或 DEEPSEEK_API_KEY 配置 DeepSeek 密钥")
        self._api_key = api_key.strip()
        self._model = model
        self._timeout = timeout

    def _post(self, path: str, body: bytes, content_type: str) -> dict:
        try:
            with closing(http.client.HTTPSConnection("api.deepseek.com", timeout=self._timeout)) as conn:
                conn.request("POST", path, body, {
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": content_type,
                    "Accept": "application/json",
                })
                with conn.getresponse() as response:
                    if response.status != 200:
                        raise DeepSeekError(f"DeepSeek 请求失败（HTTP {response.status}）")
                    raw = response.read(1_048_577)
        except (OSError, http.client.HTTPException) as error:
            raise DeepSeekError("无法连接 DeepSeek 或请求超时") from error

        if len(raw) > 1_048_576:
            raise DeepSeekError("DeepSeek 返回内容过大")
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError) as error:
            raise DeepSeekError("DeepSeek 返回了无效的 JSON") from error
        if not isinstance(result, dict):
            raise DeepSeekError("DeepSeek 返回了无效的 JSON 对象")
        return result

    def transcribe(self, wav: bytes) -> str:
        boundary = f"guardianstar-{uuid4().hex}"
        prefix = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        )
        body = prefix.encode() + wav + f"\r\n--{boundary}--\r\n".encode()
        result = self._post("/v1/tools/asr", body, f"multipart/form-data; boundary={boundary}")
        text = result.get("text")
        if not isinstance(text, str):
            raise DeepSeekError("DeepSeek 转写结果缺少 text 字段")
        return text.strip()

    def classify(self, system_prompt: str, user_input: dict, *, max_tokens=400) -> dict:
        body = json.dumps({
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_input, ensure_ascii=False)},
            ],
            "thinking": {"type": "disabled"},
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "max_tokens": max_tokens,
        }, ensure_ascii=False).encode()
        result = self._post("/chat/completions", body, "application/json")
        try:
            choice = result["choices"][0]
            if choice["finish_reason"] != "stop":
                raise ValueError("unfinished completion")
            value = json.loads(choice["message"]["content"])
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise DeepSeekError("DeepSeek 意图识别返回了空结果或不完整的 JSON") from error
        if not isinstance(value, dict):
            raise DeepSeekError("DeepSeek 意图识别结果应为 JSON 对象")
        return value
