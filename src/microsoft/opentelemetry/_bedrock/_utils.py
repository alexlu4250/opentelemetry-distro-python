# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Constants for the AWS Bedrock observability extension."""

from __future__ import annotations

BEDROCK_RUNTIME_SERVICE = "bedrockruntime"
BEDROCK_AGENT_RUNTIME_SERVICE = "bedrockagentruntime"

BEDROCK_RUNTIME_INFERENCE_OPS = frozenset(
    {"InvokeModel", "InvokeModelWithResponseStream", "Converse", "ConverseStream"}
)
BEDROCK_AGENT_INVOKE_OPS = frozenset({"InvokeAgent"})
BEDROCK_AGENT_RETRIEVE_OPS = frozenset({"Retrieve", "RetrieveAndGenerate"})

# Botocore Bedrock-specific attribute keys.
BEDROCK_AGENT_ID_ATTR = "aws.bedrock.agent.id"
BEDROCK_AGENT_ALIAS_ID_ATTR = "aws.bedrock.agent.alias.id"
BEDROCK_KNOWLEDGE_BASE_ID_ATTR = "aws.bedrock.knowledge_base.id"
BEDROCK_SESSION_ID_ATTR = "aws.bedrock.session.id"
GEN_AI_SYSTEM_ATTR = "gen_ai.system"

AWS_BEDROCK_PROVIDER = "aws.bedrock"


def normalize_service(service: str | None) -> str:
    """Lowercase and strip whitespace from an AWS rpc.service string."""
    if not service:
        return ""
    return service.replace(" ", "").lower()
