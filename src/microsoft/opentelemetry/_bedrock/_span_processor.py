# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""SpanProcessor that renames AWS Bedrock spans to Agent 365 operation names.

The upstream ``opentelemetry-instrumentation-botocore`` package already
creates spans for ``bedrock-runtime`` and ``bedrock-agent-runtime`` API
calls and populates the standard ``gen_ai.*`` attributes for Converse /
InvokeModel calls. This processor:

1. Renames the span on start so the A365 ingestion classifier recognises
   the operation (``invoke_agent`` / ``chat`` / ``execute_tool``).
2. Sets ``gen_ai.operation.name`` and ``gen_ai.provider.name`` for
   operations that the upstream extension does not yet cover
   (``InvokeAgent`` and the Bedrock knowledge-base ``Retrieve`` family).
"""

from __future__ import annotations

from microsoft.opentelemetry.a365.core.constants import (
    CHAT_OPERATION_NAME,
    EXECUTE_TOOL_OPERATION_NAME,
    GEN_AI_OPERATION_NAME_KEY,
    GEN_AI_PROVIDER_NAME_KEY,
    GEN_AI_REQUEST_MODEL_KEY,
    INVOKE_AGENT_OPERATION_NAME,
)
from opentelemetry import context as context_api
from opentelemetry.sdk.trace import ReadableSpan, Span
from opentelemetry.sdk.trace.export import SpanProcessor

from microsoft.opentelemetry._bedrock._utils import (
    BEDROCK_AGENT_ID_ATTR,
    BEDROCK_AGENT_INVOKE_OPS,
    BEDROCK_AGENT_RETRIEVE_OPS,
    BEDROCK_AGENT_RUNTIME_SERVICE,
    BEDROCK_KNOWLEDGE_BASE_ID_ATTR,
    BEDROCK_RUNTIME_INFERENCE_OPS,
    BEDROCK_RUNTIME_SERVICE,
    normalize_service,
)

_AWS_BEDROCK_PROVIDER = "aws.bedrock"


class BedrockSpanProcessor(SpanProcessor):
    """Rewrite Bedrock botocore spans to A365 operation names on start."""

    def on_start(self, span: Span, parent_context: context_api.Context | None = None) -> None:
        attrs = span.attributes or {}
        rpc_method = attrs.get("rpc.method")
        if not rpc_method:
            return

        service = normalize_service(attrs.get("rpc.service"))
        if service == BEDROCK_AGENT_RUNTIME_SERVICE:
            if rpc_method in BEDROCK_AGENT_INVOKE_OPS:
                span.set_attribute(GEN_AI_OPERATION_NAME_KEY, INVOKE_AGENT_OPERATION_NAME)
                span.set_attribute(GEN_AI_PROVIDER_NAME_KEY, _AWS_BEDROCK_PROVIDER)
                agent_id = attrs.get(BEDROCK_AGENT_ID_ATTR)
                if agent_id:
                    span.update_name(f"{INVOKE_AGENT_OPERATION_NAME} {agent_id}")
                else:
                    span.update_name(INVOKE_AGENT_OPERATION_NAME)
            elif rpc_method in BEDROCK_AGENT_RETRIEVE_OPS:
                span.set_attribute(GEN_AI_OPERATION_NAME_KEY, EXECUTE_TOOL_OPERATION_NAME)
                span.set_attribute(GEN_AI_PROVIDER_NAME_KEY, _AWS_BEDROCK_PROVIDER)
                kb_id = attrs.get(BEDROCK_KNOWLEDGE_BASE_ID_ATTR)
                tool_label = f"bedrock-kb/{kb_id}" if kb_id else "bedrock-kb"
                span.update_name(f"{EXECUTE_TOOL_OPERATION_NAME} {tool_label}")
        elif service == BEDROCK_RUNTIME_SERVICE and rpc_method in BEDROCK_RUNTIME_INFERENCE_OPS:
            # Upstream botocore already sets GEN_AI_OPERATION_NAME for these
            # ops, but we mirror the value to be defensive and add the
            # provider name (which upstream does not set).
            span.set_attribute(GEN_AI_OPERATION_NAME_KEY, CHAT_OPERATION_NAME)
            span.set_attribute(GEN_AI_PROVIDER_NAME_KEY, _AWS_BEDROCK_PROVIDER)
            model = attrs.get(GEN_AI_REQUEST_MODEL_KEY)
            if model:
                span.update_name(f"{CHAT_OPERATION_NAME} {model}")
            else:
                span.update_name(CHAT_OPERATION_NAME)

    def on_end(self, span: ReadableSpan) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True
