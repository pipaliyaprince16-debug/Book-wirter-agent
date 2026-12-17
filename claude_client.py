from __future__ import annotations

import json
import time
from typing import Callable, Optional

import requests

ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_OPENAI_BASE_URL = "https://openrouter.ai/api/v1"


class ClaudeAPIError(RuntimeError):
    """Raised when the LLM API returns an error or cannot be reached."""

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ClaudeClient:
    """Pure-Python client supporting both OpenAI-compatible and Anthropic Messages APIs.

    Uses `requests` directly so it works reliably across strict Windows environments
    without requiring compiled JSON extensions.
    """

    def __init__(
        self,
        api_key: str,
        model: str = "claude-sonnet-4-6",
        provider_mode: str = "openai",
        base_url: str = DEFAULT_OPENAI_BASE_URL,
        timeout_seconds: int = 180,
        max_retries: int = 3,
    ) -> None:
        self.api_key = (api_key or "").strip()
        if not self.api_key:
            raise ClaudeAPIError(
                "Missing API key. Set ANTHROPIC_API_KEY / OPENAI_API_KEY in abc.env "
                "or enter it in the sidebar."
            )
        self.model = model.strip()
        self.provider_mode = provider_mode.strip().lower()
        self.base_url = (base_url or DEFAULT_OPENAI_BASE_URL).strip()
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries

    @property
    def endpoint_url(self) -> str:
        if self.provider_mode == "anthropic":
            base = (self.base_url or "https://api.anthropic.com").rstrip("/")
            if base.endswith("/v1/messages"):
                return base
            if base.endswith("/v1"):
                return f"{base}/messages"
            if "api.anthropic.com" in base:
                return f"{base}/v1/messages"
            return ANTHROPIC_API_URL

        # OpenAI-compatible Chat Completions endpoint
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _headers(self) -> dict[str, str]:
        if self.provider_mode == "anthropic":
            return {
                "x-api-key": self.api_key,
                "anthropic-version": ANTHROPIC_VERSION,
                "content-type": "application/json",
            }
        return {
            "Authorization": f"Bearer {self.api_key}",
            "content-type": "application/json",
        }

    def _build_payload(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int,
        temperature: float,
        stream: bool,
    ) -> dict:
        if self.provider_mode == "anthropic":
            return {
                "model": self.model,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_prompt}],
                "stream": stream,
            }

        return {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": stream,
        }

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 4096,
        temperature: float = 0.75,
        stream_callback: Optional[Callable[[str], None]] = None,
    ) -> str:
        """Send a prompt to the configured API provider and return the assistant text."""
        payload = self._build_payload(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            stream=stream_callback is not None,
        )

        last_error: Optional[Exception] = None
        for attempt in range(self.max_retries):
            try:
                if stream_callback is not None:
                    return self._send_streaming(payload, stream_callback)
                return self._send_blocking(payload)
            except ClaudeAPIError as exc:
                last_error = exc
                if exc.status_code in {429, 500, 502, 503, 529} and attempt < self.max_retries - 1:
                    time.sleep(2 ** attempt * 1.5)
                    continue
                raise
            except requests.RequestException as exc:
                last_error = exc
                if attempt < self.max_retries - 1:
                    time.sleep(2 ** attempt * 1.5)
                    continue
                raise ClaudeAPIError(f"Network error calling API: {exc}") from exc

        raise ClaudeAPIError(f"API call failed after retries: {last_error}")

    def _send_blocking(self, payload: dict) -> str:
        response = requests.post(
            self.endpoint_url,
            headers=self._headers(),
            json=payload,
            timeout=self.timeout_seconds,
        )
        self._raise_for_status(response)
        data = response.json()
        return self._extract_blocking_text(data)

    def _send_streaming(
        self,
        payload: dict,
        stream_callback: Callable[[str], None],
    ) -> str:
        chunks: list[str] = []
        with requests.post(
            self.endpoint_url,
            headers=self._headers(),
            json=payload,
            timeout=self.timeout_seconds,
            stream=True,
        ) as response:
            self._raise_for_status(response)
            for raw_line in response.iter_lines(decode_unicode=True):
                if not raw_line:
                    continue
                if not raw_line.startswith("data:"):
                    continue
                data_str = raw_line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    event = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                if self.provider_mode == "anthropic":
                    event_type = event.get("type")
                    if event_type == "content_block_delta":
                        delta = event.get("delta", {})
                        if delta.get("type") == "text_delta":
                            text = delta.get("text", "")
                            if text:
                                chunks.append(text)
                                stream_callback("".join(chunks))
                    elif event_type == "error":
                        err_info = event.get("error", {})
                        raise ClaudeAPIError(
                            err_info.get("message", "Streaming error from Anthropic API."),
                            status_code=500,
                        )
                else:
                    # OpenAI-compatible SSE chunk
                    if "error" in event and event["error"]:
                        err = event["error"]
                        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                        raise ClaudeAPIError(msg, status_code=500)
                    choices = event.get("choices") or []
                    if choices:
                        delta = choices[0].get("delta") or {}
                        text = delta.get("content")
                        if text:
                            chunks.append(text)
                            stream_callback("".join(chunks))

        return "".join(chunks).strip()

    @staticmethod
    def _raise_for_status(response: requests.Response) -> None:
        if response.status_code < 400:
            return
        detail = response.text
        try:
            err_json = response.json()
            err = err_json.get("error", {})
            if isinstance(err, dict):
                detail = err.get("message") or detail
            elif isinstance(err, str):
                detail = err
        except ValueError:
            pass

        if response.status_code == 401:
            raise ClaudeAPIError(f"Invalid API key (401): {detail}", status_code=401)
        if response.status_code == 404:
            raise ClaudeAPIError(
                f"Model or API endpoint not found (404): {detail}",
                status_code=404,
            )
        raise ClaudeAPIError(
            f"API error ({response.status_code}): {detail}",
            status_code=response.status_code,
        )

    def _extract_blocking_text(self, data: dict) -> str:
        if self.provider_mode == "anthropic":
            parts: list[str] = []
            for block in data.get("content", []):
                if block.get("type") == "text":
                    parts.append(block.get("text", ""))
            return "".join(parts).strip()

        choices = data.get("choices") or []
        if not choices:
            raise ClaudeAPIError(f"Unexpected response format (no choices): {data}")
        message = choices[0].get("message") or {}
        content = message.get("content", "")
        if isinstance(content, list):
            return "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            ).strip()
        return str(content).strip()
