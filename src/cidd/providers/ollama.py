"""Ollama adapter using the native /api/chat endpoint."""
import json
import math
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .base import LLMProvider, LLMProviderError, LLMResponse


class OllamaProvider(LLMProvider):
    def __init__(
        self,
        model: str = "muse-glimmer",
        base_url: str = "http://localhost:11434",
        timeout: float = 900.0,
        response_schema: dict | None = None,
        *,
        think: bool = False,
        warmup_timeout: float = 900.0,
        keep_alive: str | None = None,
        temperature: float = 0.0,
        seed: int = 42,
        top_k: int = 1,
        num_ctx: int = 32768,
    ) -> None:
        for name, value in (("timeout", timeout), ("warmup_timeout", warmup_timeout)):
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be positive and finite")
        self.warmup_timeout = warmup_timeout
        self.keep_alive = keep_alive
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.response_schema = response_schema
        self.think = think
        self.temperature = temperature
        self.seed = seed
        self.top_k = top_k
        self.num_ctx = num_ctx

    def generate(self, system_prompt: str, user_prompt: str) -> LLMResponse:
        payload = {
            "model": self.model,
            "stream": False,
            "think": self.think,
            "options": {
                "temperature": self.temperature,
                "seed": self.seed,
                "top_k": self.top_k,
                "num_ctx": self.num_ctx
            },
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        if self.response_schema is not None:
            payload["format"] = self.response_schema

        if self.keep_alive is not None:
            payload["keep_alive"] = self.keep_alive
        result = self._post("chat", payload, self.timeout)

        try:
            content = result["message"]["content"]
            if not isinstance(content, str):
                raise TypeError("message.content must be a string")
        except (KeyError, TypeError) as exc:
            raise LLMProviderError("Ollama response is missing message.content") from exc

        return LLMResponse(
            content=content,
            input_tokens=result.get("prompt_eval_count"),
            output_tokens=result.get("eval_count"),
            model=result.get("model", self.model),
            duration_ns=result.get("total_duration"),
            done_reason=result.get("done_reason"),
        )

    def warmup(self) -> float:
        """Load the model with the same context size used for inference."""
        start = time.perf_counter()
        result = self._post("generate", {
            "model": self.model,
            "prompt": "",
            "stream": False,
            "keep_alive": self.keep_alive or "5m",
            "options": {"num_ctx": self.num_ctx},
        }, self.warmup_timeout)
        if result.get("done") is not True:
            raise LLMProviderError("Ollama warm-up did not complete")
        return time.perf_counter() - start

    def _post(self, endpoint: str, payload: dict, timeout: float) -> dict:
        request = Request(
            f"{self.base_url}/api/{endpoint}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                result = json.load(response)
        except HTTPError as exc:
            message = exc.read(1024).decode("utf-8", errors="replace")
            raise LLMProviderError(f"Ollama HTTP {exc.code}: {message}") from exc
        except TimeoutError as exc:
            raise LLMProviderError(f"Ollama {endpoint} timed out (socket timeout {timeout:g}s)") from exc
        except URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise LLMProviderError(f"Ollama {endpoint} timed out (socket timeout {timeout:g}s)") from exc
            raise LLMProviderError(f"Cannot reach Ollama at {self.base_url}: {exc}") from exc
        except OSError as exc:
            raise LLMProviderError(f"Cannot reach Ollama at {self.base_url}: {exc}") from exc
        except (ValueError, UnicodeError) as exc:
            raise LLMProviderError("Ollama returned malformed JSON") from exc
        if not isinstance(result, dict):
            raise LLMProviderError("Ollama returned a non-object response")
        if result.get("error"):
            raise LLMProviderError(f"Ollama {endpoint}: {result['error']}")
        return result
