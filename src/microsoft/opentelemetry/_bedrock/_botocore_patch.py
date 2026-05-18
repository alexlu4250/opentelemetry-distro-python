# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Botocore patch for ``bedrock-agent-runtime.InvokeAgent``.

Upstream ``opentelemetry-instrumentation-botocore`` has a Bedrock Runtime
extension (``bedrock.py``) but **no Bedrock Agent Runtime extension** as of
release 0.61b0. Therefore, for ``InvokeAgent`` calls the upstream library
only emits a generic AWS span with ``rpc.*`` attributes and nothing
Bedrock-specific. This patch:

1. Stamps the parent botocore span with A365 / Bedrock-native attributes
   extracted directly from the request params and the boto3 client
   (``inputText``, ``sessionId``, ``agentId``, ``agentAliasId``, endpoint).
2. Wraps the ``EventStream`` returned in ``response["completion"]`` with
   :class:`BedrockAgentStreamParser` so trace events become A365 child
   spans.

Installed via :func:`wrapt.wrap_function_wrapper` on
``botocore.client.BaseClient._make_api_call`` and idempotent.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from microsoft.opentelemetry.a365.core.constants import (
    GEN_AI_CONVERSATION_ID_KEY,
    GEN_AI_INPUT_MESSAGES_KEY,
    GEN_AI_OPERATION_NAME_KEY,
    GEN_AI_PROVIDER_NAME_KEY,
    INVOKE_AGENT_OPERATION_NAME,
)
from opentelemetry.trace import get_current_span, get_tracer

from microsoft.opentelemetry._bedrock._stream_parser import BedrockAgentStreamParser
from microsoft.opentelemetry._bedrock._utils import (
    AWS_BEDROCK_PROVIDER,
    BEDROCK_AGENT_ALIAS_ID_ATTR,
    BEDROCK_AGENT_ID_ATTR,
    BEDROCK_SESSION_ID_ATTR,
)

_logger = logging.getLogger(__name__)

_PATCHED = False
_TRACER_NAME = "microsoft.opentelemetry._bedrock"


def _stamp_request_attributes(span: Any, instance: Any, params: dict) -> None:
    """Stamp A365 + Bedrock-native attributes derived from the InvokeAgent request.

    Values come exclusively from ``params`` (the operation kwargs the caller
    passed to ``invoke_agent``) and the boto3 client's endpoint metadata --
    nothing is invented.
    """
    try:
        agent_id = params.get("agentId")
        if agent_id:
            span.set_attribute(BEDROCK_AGENT_ID_ATTR, str(agent_id))

        alias_id = params.get("agentAliasId")
        if alias_id:
            span.set_attribute(BEDROCK_AGENT_ALIAS_ID_ATTR, str(alias_id))

        session_id = params.get("sessionId")
        if session_id:
            span.set_attribute(BEDROCK_SESSION_ID_ATTR, str(session_id))
            # A365 schema: gen_ai.conversation.id is REQUIRED. For Bedrock
            # the session_id groups related turns, matching the
            # conversation semantic.
            span.set_attribute(GEN_AI_CONVERSATION_ID_KEY, str(session_id))
            span.set_attribute("microsoft.session.id", str(session_id))

        input_text = params.get("inputText")
        if input_text:
            # A365 schema: gen_ai.input.messages is REQUIRED on InvokeAgent.
            span.set_attribute(
                GEN_AI_INPUT_MESSAGES_KEY,
                json.dumps([{"role": "user", "content": str(input_text)}]),
            )

        # server.address / server.port are REQUIRED on InvokeAgent.
        endpoint_url = getattr(getattr(instance, "meta", None), "endpoint_url", None)
        if endpoint_url:
            # boto3 endpoint_url looks like "https://bedrock-agent-runtime.us-east-1.amazonaws.com"
            from urllib.parse import urlparse

            parsed = urlparse(str(endpoint_url))
            if parsed.hostname:
                span.set_attribute("server.address", parsed.hostname)
            # Default HTTPS port if scheme is https and no explicit port.
            port = parsed.port or (443 if parsed.scheme == "https" else 80 if parsed.scheme == "http" else None)
            if port is not None:
                span.set_attribute("server.port", port)

        # Ensure operation-name + provider are tagged even before the
        # span processor runs (defensive: the processor runs on_start
        # before this hook fires, so this is a no-op in normal flow).
        span.set_attribute(GEN_AI_OPERATION_NAME_KEY, INVOKE_AGENT_OPERATION_NAME)
        span.set_attribute(GEN_AI_PROVIDER_NAME_KEY, AWS_BEDROCK_PROVIDER)
    except Exception as exc:  # pragma: no cover - defensive
        _logger.debug("Failed to stamp InvokeAgent request attributes: %s", exc)


def install_botocore_patch() -> None:
    """Install the InvokeAgent EventStream wrapper. Safe to call multiple times."""
    global _PATCHED
    if _PATCHED:
        return
    try:
        import wrapt  # type: ignore[import-not-found]
        import botocore.client  # type: ignore[import-not-found]
    except ImportError:
        _logger.debug("botocore or wrapt not installed; Bedrock stream parsing disabled.")
        return

    def _wrap_invoke_agent(wrapped: Any, instance: Any, args: tuple, kwargs: dict) -> Any:
        service_id = ""
        try:
            service_id = instance.meta.service_model.service_id  # type: ignore[attr-defined]
        except Exception:
            service_id = ""

        # botocore signature: _make_api_call(operation_name, api_params)
        operation = args[0] if args else kwargs.get("operation_name", "")
        if str(service_id).replace(" ", "").lower() != "bedrockagentruntime" or operation != "InvokeAgent":
            return wrapped(*args, **kwargs)

        params: dict = {}
        if len(args) > 1 and isinstance(args[1], dict):
            params = args[1]
        elif "api_params" in kwargs and isinstance(kwargs["api_params"], dict):
            params = kwargs["api_params"]

        # The upstream botocore extension has already opened a span for this
        # API call by the time this wrapper runs; grab it now so we can
        # stamp request-side attributes before invoking the call.
        parent_span = get_current_span()
        if parent_span and parent_span.get_span_context().is_valid:
            _stamp_request_attributes(parent_span, instance, params)

        response = wrapped(*args, **kwargs)
        if not isinstance(response, dict):
            return response

        stream = response.get("completion")
        if stream is None:
            return response

        if not parent_span or not parent_span.get_span_context().is_valid:
            return response

        tracer = get_tracer(_TRACER_NAME)
        parser = BedrockAgentStreamParser(parent_span=parent_span, tracer=tracer)
        # Replace the EventStream with a generator wrapping it. boto3
        # callers iterate ``response["completion"]`` lazily, so this
        # preserves streaming semantics.
        response["completion"] = parser.wrap(stream)
        return response

    wrapt.wrap_function_wrapper(
        botocore.client.BaseClient,
        "_make_api_call",
        _wrap_invoke_agent,
    )
    _PATCHED = True


def uninstall_botocore_patch() -> None:
    """Best-effort removal of the patch (uses wrapt's unwrap)."""
    global _PATCHED
    if not _PATCHED:
        return
    try:
        import botocore.client  # type: ignore[import-not-found]

        original = getattr(botocore.client.BaseClient._make_api_call, "__wrapped__", None)
        if original is not None:
            botocore.client.BaseClient._make_api_call = original  # type: ignore[assignment]
    except Exception:
        pass
    finally:
        _PATCHED = False
