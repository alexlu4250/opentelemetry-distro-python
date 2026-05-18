# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Span enricher for AWS Bedrock spans.

Maps Bedrock-specific botocore attributes onto the A365 / OTel GenAI schema
keys so the Agent 365 ingestion pipeline can classify and display them
without bespoke knowledge of AWS naming.
"""

from __future__ import annotations

from microsoft.opentelemetry.a365.core.constants import (
    EXECUTE_TOOL_OPERATION_NAME,
    GEN_AI_AGENT_VERSION_KEY,
    GEN_AI_OPERATION_NAME_KEY,
    GEN_AI_PROVIDER_NAME_KEY,
    GEN_AI_TOOL_NAME_KEY,
    GEN_AI_TOOL_TYPE_KEY,
)
from microsoft.opentelemetry.a365.core.exporters.enriched_span import EnrichedReadableSpan
from opentelemetry.sdk.trace import ReadableSpan

from microsoft.opentelemetry._bedrock._utils import (
    BEDROCK_AGENT_ALIAS_ID_ATTR,
    BEDROCK_KNOWLEDGE_BASE_ID_ATTR,
    GEN_AI_SYSTEM_ATTR,
)


def enrich_bedrock_span(span: ReadableSpan) -> ReadableSpan:
    """Map Bedrock botocore attributes onto A365 GenAI schema keys."""
    attrs = span.attributes or {}

    # Only touch spans the BedrockSpanProcessor has tagged.
    operation = attrs.get(GEN_AI_OPERATION_NAME_KEY)
    provider = attrs.get(GEN_AI_PROVIDER_NAME_KEY)
    if not operation:
        return span
    system = attrs.get(GEN_AI_SYSTEM_ATTR)
    is_bedrock = provider == "aws.bedrock" or system == "aws.bedrock"
    if not is_bedrock:
        return span

    extra: dict[str, object] = {}

    # Mirror gen_ai.system -> gen_ai.provider.name if upstream only set the
    # legacy key.
    if GEN_AI_PROVIDER_NAME_KEY not in attrs and system:
        extra[GEN_AI_PROVIDER_NAME_KEY] = str(system)

    # Map Bedrock agent identifiers onto the A365 agent identity keys (best
    # effort -- customers will typically also stamp tenant-scoped identities
    # via BaggageBuilder).
    # Map Bedrock alias_id onto gen_ai.agent.version (optional field).
    # NOTE: Bedrock's agentId is NOT the A365 agent GUID. Per the A365
    # schema, ``gen_ai.agent.id`` must be the customer-registered A365 GUID;
    # we therefore do NOT map ``aws.bedrock.agent.id`` to it and leave that
    # attribute to be populated by the application via ``BaggageBuilder``.
    alias_id = attrs.get(BEDROCK_AGENT_ALIAS_ID_ATTR)
    if alias_id and GEN_AI_AGENT_VERSION_KEY not in attrs:
        extra[GEN_AI_AGENT_VERSION_KEY] = str(alias_id)

    # Knowledge-base retrieve calls become datastore tool invocations.
    if operation == EXECUTE_TOOL_OPERATION_NAME:
        kb_id = attrs.get(BEDROCK_KNOWLEDGE_BASE_ID_ATTR)
        if kb_id and GEN_AI_TOOL_NAME_KEY not in attrs:
            extra[GEN_AI_TOOL_NAME_KEY] = f"bedrock-kb/{kb_id}"
        if GEN_AI_TOOL_TYPE_KEY not in attrs:
            extra[GEN_AI_TOOL_TYPE_KEY] = "datastore"

    if extra:
        return EnrichedReadableSpan(span, extra)
    return span
