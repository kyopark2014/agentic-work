import boto3
import uuid
import logging
import sys
try:
    from application import info, utils, bedrock_data_retention
except ImportError:
    import info
    import utils
    import bedrock_data_retention

from langchain_aws import ChatBedrock, ChatBedrockConverse
from langchain_openai import ChatOpenAI
from botocore.config import Config

logging.basicConfig(
    level=logging.INFO,  # Default to INFO level
    format='%(filename)s:%(lineno)d | %(message)s',
    handlers=[
        logging.StreamHandler(sys.stderr)
    ]
)
logger = logging.getLogger("chat")

config = utils.load_config()
bedrock_region = config['region']
accountId = config['accountId']
projectName = config['projectName']

model_name = "Claude 5.0 Sonnet"
model_type = "claude"
models = info.get_model_info(model_name)
model_id = models[0]["model_id"]

user_id = None 
debug_mode = 'Disable'

def update(modelName):
    global model_name, models, model_type, model_id

    if modelName != model_name:
        # Resolve first so a failed lookup does not leave model_name set with
        # models empty (the next call would skip this block -> IndexError).
        new_models = info.get_model_info(modelName)
        if not new_models:
            raise ValueError(
                f"Unknown model_name={modelName!r}. "
                "Add it to info.py (and redeploy AgentCore if using runtime)."
            )
        model_name = modelName
        logger.info(f"modelName: {modelName}")
        models = new_models
        model_type = models[0]["model_type"]
        model_id = models[0]["model_id"]
        logger.info(f"model_id: {model_id}")
        logger.info(f"model_type: {model_type}")

def _build_openai_chat(profile: dict, max_output_tokens: int):
    """Build OpenAI-on-Bedrock chat model (Mantle Responses API or Converse)."""
    bedrock_region = profile["bedrock_region"]
    model_id = profile["model_id"]
    mantle_api = profile.get("mantle_api", "chat")

    if mantle_api == "responses":
        def bearer_token_provider() -> str:
            return bedrock_data_retention.get_bedrock_bearer_token(bedrock_region)

        return ChatOpenAI(
            model=model_id,
            api_key=bearer_token_provider,
            base_url=f"https://bedrock-mantle.{bedrock_region}.api.aws/openai/v1",
            use_responses_api=True,
            max_tokens=max_output_tokens,
        )

    # GPT-5.6 / Astra etc.: Bedrock Converse + inference profile (us.openai.*)
    converse_chat = ChatBedrockConverse(
        model=model_id,
        region_name=bedrock_region,
        max_tokens=max_output_tokens,
        provider="openai",
    )
    converse_chat.streaming = False
    return converse_chat

def _build_kimi_chat(profile: dict, max_output_tokens: int):
    """Kimi K3 via Bedrock OpenAI-compatible Chat Completions.

    AWS recommends Chat Completions over Converse for this model (LangChain
    multi-turn can hit InternalServerException when reasoning blocks are
    replayed). See model card: moonshot-ai-kimi-k3.
    """
    bedrock_region = profile["bedrock_region"]
    model_id = profile["model_id"]

    def bearer_token_provider() -> str:
        return bedrock_data_retention.get_bedrock_bearer_token(bedrock_region)

    return ChatOpenAI(
        model=model_id,
        api_key=bearer_token_provider,
        base_url=f"https://bedrock-runtime.{bedrock_region}.amazonaws.com/openai/v1",
        max_tokens=max_output_tokens,
    )


def _build_ergo_chat(profile: dict, max_output_tokens: int):
    """Amazon Ergo via Bedrock Converse with outputConfig.effort."""
    bedrock_region = profile["bedrock_region"]
    model_id = profile["model_id"]
    boto3_bedrock = boto3.client(
        service_name="bedrock-runtime",
        region_name=bedrock_region,
        config=Config(retries={"max_attempts": 30}),
    )
    converse_chat = ChatBedrockConverse(
        model_id=model_id,
        client=boto3_bedrock,
        max_tokens=max_output_tokens,
        region_name=bedrock_region,
        provider="amazon",
        output_config={"effort": "high"},
    )
    converse_chat.streaming = False
    return converse_chat

def get_max_output_tokens(model_id: str = "") -> int:
    """Return max output tokens matching agentic-work runtime caps."""
    mid = (model_id or "").lower()
    if "fable" in mid:
        return 128000
    if "ergo" in mid:
        return 128000
    # AWS Bedrock model cards: GPT-6.3 Astra 130K; GPT-6 / 6.2 Astra 128K.
    if "gpt-6.3-astra" in mid:
        return 130000
    if "astra" in mid and "gpt-6" in mid:
        return 128000
    if "claude-sonnet-5" in mid or "claude-5-sonnet" in mid:
        return 128000
    if "claude-opus-5" in mid or "claude-5-opus" in mid:
        return 128000
    if "claude-haiku-5" in mid or "claude-5-haiku" in mid:
        return 128000
    if "claude-opus-4-6" in mid or "claude-opus-4-7" in mid:
        return 128000
    if "claude-opus-4-5" in mid:
        return 64000
    if "claude-opus-4" in mid or "claude-4-opus" in mid:
        return 32000
    if "claude-sonnet-4" in mid or "claude-4-sonnet" in mid or "claude-haiku-4" in mid:
        return 64000
    return 8192

def get_chat(extended_thinking=None):
    # Set default value if not provided or invalid
    if extended_thinking is None or extended_thinking not in ['Enable', 'Disable']:
        extended_thinking = 'Disable'

    logger.info(f"model_name: {model_name}")
    profile = models[0]
    bedrock_region =  profile['bedrock_region']
    modelId = profile['model_id']
    model_type = profile['model_type']
    if model_type == "claude":
        maxOutputTokens = get_max_output_tokens(modelId)
    elif model_type == "ergo":
        maxOutputTokens = get_max_output_tokens(modelId)
    elif model_type == "kimi":
        maxOutputTokens = 16384
    else:
        maxOutputTokens = 5120
    logger.info(f"LLM: bedrock_region: {bedrock_region}, modelId: {modelId}, model_type: {model_type}")

    if profile["model_type"] == "openai":
        return _build_openai_chat(profile, maxOutputTokens)

    if profile["model_type"] == "kimi":
        return _build_kimi_chat(profile, maxOutputTokens)

    if profile["model_type"] == "ergo":
        return _build_ergo_chat(profile, maxOutputTokens)

    if profile['model_type'] == 'nova':
        STOP_SEQUENCE = '"\n\n<thinking>", "\n<thinking>", " <thinking>"'
    elif profile['model_type'] == 'claude':
        STOP_SEQUENCE = "\n\nHuman:"
    else:
        STOP_SEQUENCE = ""
                          
    if bedrock_data_retention.requires_aws_review(modelId):
        bedrock_data_retention.ensure_fable_data_retention(
            modelId,
            bedrock_region=bedrock_region,
        )

    # bedrock   
    boto3_bedrock = boto3.client(
        service_name='bedrock-runtime',
        region_name=bedrock_region,
        config=Config(
            retries = {
                'max_attempts': 30
            }
        )
    )
    
    if extended_thinking=='Enable':
        maxReasoningOutputTokens=64000
        logger.info(f"extended_thinking: {extended_thinking}")
        thinking_budget = min(maxOutputTokens, maxReasoningOutputTokens-1000)

        parameters = {
            "max_tokens":maxReasoningOutputTokens,
            "temperature":1,            
            "thinking": {
                "type": "enabled",
                "budget_tokens": thinking_budget
            },
            "stop_sequences": [STOP_SEQUENCE]
        }
    else:
        parameters = {
            "max_tokens":maxOutputTokens,     
            "temperature":0.1,
            "top_k":250,
            "stop_sequences": [STOP_SEQUENCE]
        }

    _mid = (modelId or "").lower()
    if (
        "fable" in _mid
        or "claude-sonnet-5" in _mid
        or "claude-5-sonnet" in _mid
        or "claude-opus-5" in _mid
        or "claude-5-opus" in _mid
        or "claude-haiku-5" in _mid
        or "claude-5-haiku" in _mid
    ):
        parameters.pop("temperature", None)
        parameters.pop("top_k", None)
        parameters.pop("top_p", None)
        parameters.pop("thinking", None)
    chat = ChatBedrock(   # new chat model
        model_id=modelId,
        client=boto3_bedrock, 
        model_kwargs=parameters,
        region_name=bedrock_region
    )    
    return chat
