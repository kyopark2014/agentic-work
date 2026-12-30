"""Regression: Amazon Ergo must not get Bedrock prompt-cache bind.

Ergo Converse rejects ``cachePoint`` with ValidationException, which
``call_model`` turns into ``답변을 찾지 못하였습니다.``.
"""

import langgraph_agent as lg


def test_bedrock_prompt_caching_excludes_ergo():
    assert lg._supports_bedrock_prompt_caching("claude") is True
    assert lg._supports_bedrock_prompt_caching("nova") is True
    assert lg._supports_bedrock_prompt_caching("ergo") is False
    assert lg._supports_bedrock_prompt_caching("openai") is False
    assert lg._supports_bedrock_prompt_caching(None) is False
