# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Rename Bedrock botocore spans to A365 operation names on start."""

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
    AWS_BEDROCK_PROVIDER,
    BEDROCK_AGENT_ID_ATTR,
    BEDROCK_AGENT_INVOKE_OPS,
    BEDROCK_AGENT_RETRIEVE_OPS,
    BEDROCK_AGENT_RUNTIME_SERVICE,
    BEDROCK_KNOWLEDGE_BASE_ID_ATTR,
    BEDROCK_RUNTIME_INFERENCE_OPS,
    BEDROCK_RUNTIME_SERVICE,
    normalize_service,
)


class BedrockSpanProcessor(SpanProcessor):
    """Rewrite Bedrock botocore spans to A365 operation names."""

    def on_start(self, span: Span, parent_context: context_api.Context | None = None) -> None:
        attrs = span.attributes or {}
        rpc_method = attrs.get("rpc.method")
        if not rpc_method:
            return

        service = normalize_service(attrs.get("rpc.service"))
        if service == BEDROCK_AGENT_RUNTIME_SERVICE:
            if rpc_method in BEDROCK_AGENT_INVOKE_OPS:
                span.set_attribute(GEN_AI_OPERATION_NAME_KEY, INVOKE_AGENT_OPERATION_NAME)
                span.set_attribute(GEN_AI_PROVIDER_NAME_KEY, AWS_BEDROCK_PROVIDER)
                agent_id = attrs.get(BEDROCK_AGENT_ID_ATTR)
                span.update_name(
                    f"{INVOKE_AGENT_OPERATION_NAME} {agent_id}" if agent_id else INVOKE_AGENT_OPERATION_NAME
                )
            elif rpc_method in BEDROCK_AGENT_RETRIEVE_OPS:
                span.set_attribute(GEN_AI_OPERATION_NAME_KEY, EXECUTE_TOOL_OPERATION_NAME)
                span.set_attribute(GEN_AI_PROVIDER_NAME_KEY, AWS_BEDROCK_PROVIDER)
                kb_id = attrs.get(BEDROCK_KNOWLEDGE_BASE_ID_ATTR)
                tool_label = f"bedrock-kb/{kb_id}" if kb_id else "bedrock-kb"
                span.update_name(f"{EXECUTE_TOOL_OPERATION_NAME} {tool_label}")
        elif service == BEDROCK_RUNTIME_SERVICE and rpc_method in BEDROCK_RUNTIME_INFERENCE_OPS:
            span.set_attribute(GEN_AI_OPERATION_NAME_KEY, CHAT_OPERATION_NAME)
            span.set_attribute(GEN_AI_PROVIDER_NAME_KEY, AWS_BEDROCK_PROVIDER)
            model = attrs.get(GEN_AI_REQUEST_MODEL_KEY)
            span.update_name(f"{CHAT_OPERATION_NAME} {model}" if model else CHAT_OPERATION_NAME)

    def on_end(self, span: ReadableSpan) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True
