import asyncio
import json

import book_translator
import httpx
import pytest


@pytest.mark.parametrize(
    ("env_value", "expected"),
    [(None, "image-vision"), ("other-model", "other-model")],
)
def test_failed_primary_model_retries_with_fallback(monkeypatch, env_value, expected):
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key-long")  # pragma: allowlist secret
    if env_value is None:
        monkeypatch.delenv("SMART_PDF_FALLBACK_MODEL", raising=False)
    else:
        monkeypatch.setenv("SMART_PDF_FALLBACK_MODEL", env_value)

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(book_translator.asyncio, "sleep", no_sleep)
    models = []

    def handler(request):
        model = json.loads(request.content)["model"]
        models.append(model)
        if model != expected:
            return httpx.Response(403, json={"error": "not allowed"})
        content = json.dumps({"translations": [{"id": 0, "text": "Xin chào"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await book_translator.translate_text_blocks(
                [{"text": "Hello"}], custom_model="primary-model", client=client
            )

    assert asyncio.run(run()) == ["Xin chào"]
    assert models == ["primary-model", expected]
