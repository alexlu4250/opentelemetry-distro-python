# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Bedrock Agent ``InvokeAgent`` response-stream parser.

This is the heart of Solution B. ``InvokeAgent`` returns an
``EventStream`` (``response["completion"]``) that interleaves output
chunks with rich ``trace`` events describing the agent's internal
orchestration steps:

* ``orchestrationTrace.modelInvocationInput`` / ``modelInvocationOutput``
  -> a child ``chat`` span (``InferenceScope``).
* ``orchestrationTrace.rationale`` -> ``microsoft.a365.agent.thought.process``
  stamped on the parent ``invoke_agent`` span.
* ``orchestrationTrace.invocationInput.actionGroupInvocationInput`` +
  matching ``observation.actionGroupInvocationOutput`` -> child
  ``execute_tool`` span.
* ``orchestrationTrace.invocationInput.knowledgeBaseLookupInput`` +
  matching ``observation.knowledgeBaseLookupOutput`` -> child
  ``execute_tool`` span with ``gen_ai.tool.type="datastore"``.
* ``orchestrationTrace.invocationInput.codeInterpreterInvocationInput`` +
  matching ``observation.codeInterpreterInvocationOutput`` -> child
  ``execute_tool`` span with ``gen_ai.tool.type="extension"``.
* ``preProcessingTrace`` / ``postProcessingTrace`` -> child ``chat`` span.
* ``guardrailTrace`` -> attribute on the parent span.
* ``failureTrace`` -> sets ``error.type`` on the parent.
* ``chunk.bytes`` -> accumulated and stamped on the parent's
  ``gen_ai.output.messages`` at end-of-stream.

The parser wraps the ``EventStream`` returned by ``invoke_agent`` so the
caller still sees a normal iterable; the side effect is that A365 spans
are emitted while the stream is consumed.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Iterable, Iterator

from microsoft.opentelemetry.a365.core.constants import (
    CHAT_OPERATION_NAME,
    EXECUTE_TOOL_OPERATION_NAME,
    GEN_AI_AGENT_THOUGHT_PROCESS_KEY,
    GEN_AI_INPUT_MESSAGES_KEY,
    GEN_AI_OPERATION_NAME_KEY,
    GEN_AI_OUTPUT_MESSAGES_KEY,
    GEN_AI_PROVIDER_NAME_KEY,
    GEN_AI_REQUEST_MODEL_KEY,
    GEN_AI_RESPONSE_FINISH_REASONS_KEY,
    GEN_AI_TOOL_ARGS_KEY,
    GEN_AI_TOOL_CALL_ID_KEY,
    GEN_AI_TOOL_CALL_RESULT_KEY,
    GEN_AI_TOOL_NAME_KEY,
    GEN_AI_TOOL_TYPE_KEY,
    GEN_AI_USAGE_INPUT_TOKENS_KEY,
    GEN_AI_USAGE_OUTPUT_TOKENS_KEY,
)
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode

from microsoft.opentelemetry._bedrock._utils import AWS_BEDROCK_PROVIDER

_logger = logging.getLogger(__name__)


def _safe_json_dumps(value: Any) -> str:
    try:
        return json.dumps(value, default=str)
    except Exception:  # pragma: no cover - defensive
        return str(value)


def _normalize_finish_reason(raw: str | None) -> str:
    if not raw:
        return ""
    mapping = {
        "end_turn": "stop",
        "stop_sequence": "stop",
        "tool_use": "tool_calls",
        "max_tokens": "length",
    }
    return mapping.get(raw, raw)


class BedrockAgentStreamParser:
    """Consume a Bedrock Agent ``EventStream`` and emit A365 child spans.

    A new instance is created per ``invoke_agent`` call. The parent botocore
    span (already created by ``opentelemetry-instrumentation-botocore``) is
    passed in so its context is the parent of every child span we emit.
    """

    def __init__(self, parent_span: trace.Span, tracer: trace.Tracer) -> None:
        self._parent = parent_span
        self._tracer = tracer
        self._output_chunks: list[str] = []
        # Pending invocationInput keyed by traceId+invocationId, awaiting its
        # matching observation. If we never get one (failure), we close the
        # span at end-of-stream.
        self._pending_tool_calls: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    def wrap(self, stream: Iterable[Any]) -> Iterator[Any]:
        """Yield events from ``stream`` while parsing trace events as a side effect."""
        try:
            for event in stream:
                try:
                    self._handle_event(event)
                except Exception as exc:  # pragma: no cover - defensive
                    _logger.debug("Bedrock stream parser: failed to handle event: %s", exc)
                yield event
        finally:
            self._finalize()

    # ------------------------------------------------------------------ #
    # Event dispatch
    # ------------------------------------------------------------------ #
    def _handle_event(self, event: Any) -> None:
        if not isinstance(event, dict):
            return

        chunk = event.get("chunk")
        if chunk and "bytes" in chunk:
            data = chunk["bytes"]
            if isinstance(data, (bytes, bytearray)):
                try:
                    self._output_chunks.append(data.decode("utf-8"))
                except UnicodeDecodeError:
                    self._output_chunks.append(repr(data))
            else:
                self._output_chunks.append(str(data))
            return

        trace_event = event.get("trace")
        if trace_event:
            self._handle_trace(trace_event)

    def _handle_trace(self, trace_event: dict[str, Any]) -> None:
        inner = trace_event.get("trace") if "trace" in trace_event else trace_event
        if not isinstance(inner, dict):
            return

        if "orchestrationTrace" in inner:
            self._handle_orchestration(inner["orchestrationTrace"])
        if "preProcessingTrace" in inner:
            self._handle_processing(inner["preProcessingTrace"], "pre_processing")
        if "postProcessingTrace" in inner:
            self._handle_processing(inner["postProcessingTrace"], "post_processing")
        if "guardrailTrace" in inner:
            self._handle_guardrail(inner["guardrailTrace"])
        if "failureTrace" in inner:
            self._handle_failure(inner["failureTrace"])

    # ------------------------------------------------------------------ #
    # Orchestration trace
    # ------------------------------------------------------------------ #
    def _handle_orchestration(self, orch: dict[str, Any]) -> None:
        if "rationale" in orch:
            text = orch["rationale"].get("text")
            if text:
                try:
                    self._parent.set_attribute(GEN_AI_AGENT_THOUGHT_PROCESS_KEY, str(text))
                except Exception:
                    pass

        if "modelInvocationInput" in orch and "modelInvocationOutput" in orch:
            self._emit_inference_span(
                orch["modelInvocationInput"],
                orch["modelInvocationOutput"],
                operation_label=CHAT_OPERATION_NAME,
            )
        elif "modelInvocationOutput" in orch:
            # Output without explicit matching input: still useful.
            self._emit_inference_span(
                {},
                orch["modelInvocationOutput"],
                operation_label=CHAT_OPERATION_NAME,
            )

        invocation_input = orch.get("invocationInput") or {}
        observation = orch.get("observation") or {}
        self._maybe_emit_tool(invocation_input, observation)

    def _handle_processing(self, processing: dict[str, Any], stage: str) -> None:
        model_in = processing.get("modelInvocationInput")
        model_out = processing.get("modelInvocationOutput")
        if model_in or model_out:
            self._emit_inference_span(
                model_in or {},
                model_out or {},
                operation_label=CHAT_OPERATION_NAME,
                extra_attributes={"aws.bedrock.processing_stage": stage},
            )

    def _handle_guardrail(self, guardrail: dict[str, Any]) -> None:
        action = guardrail.get("action")
        if action:
            try:
                self._parent.set_attribute("aws.bedrock.guardrail.action", str(action))
            except Exception:
                pass

    def _handle_failure(self, failure: dict[str, Any]) -> None:
        reason = failure.get("failureReason")
        if reason:
            try:
                self._parent.set_attribute("error.type", str(reason)[:512])
                self._parent.set_status(Status(StatusCode.ERROR, str(reason)[:512]))
            except Exception:
                pass

    # ------------------------------------------------------------------ #
    # Span emission helpers
    # ------------------------------------------------------------------ #
    def _emit_inference_span(
        self,
        model_in: dict[str, Any],
        model_out: dict[str, Any],
        operation_label: str,
        extra_attributes: dict[str, Any] | None = None,
    ) -> None:
        attributes: dict[str, Any] = {
            GEN_AI_OPERATION_NAME_KEY: operation_label,
            GEN_AI_PROVIDER_NAME_KEY: AWS_BEDROCK_PROVIDER,
        }
        model_id = model_in.get("foundationModel") or model_out.get("foundationModel")
        if model_id:
            attributes[GEN_AI_REQUEST_MODEL_KEY] = str(model_id)

        prompt_text = model_in.get("text")
        if prompt_text:
            attributes[GEN_AI_INPUT_MESSAGES_KEY] = _safe_json_dumps(
                [{"role": "user", "content": prompt_text}]
            )

        raw_response = model_out.get("rawResponse")
        if isinstance(raw_response, dict):
            output_content = raw_response.get("content") or raw_response.get("completion")
            if output_content is not None:
                attributes[GEN_AI_OUTPUT_MESSAGES_KEY] = _safe_json_dumps(
                    [{"role": "assistant", "content": output_content}]
                )
            stop_reason = raw_response.get("stop_reason") or raw_response.get("stopReason")
            if stop_reason:
                attributes[GEN_AI_RESPONSE_FINISH_REASONS_KEY] = [
                    _normalize_finish_reason(str(stop_reason))
                ]

        metadata = model_out.get("metadata") or {}
        usage = metadata.get("usage") or {}
        if "inputTokens" in usage:
            attributes[GEN_AI_USAGE_INPUT_TOKENS_KEY] = usage["inputTokens"]
        if "outputTokens" in usage:
            attributes[GEN_AI_USAGE_OUTPUT_TOKENS_KEY] = usage["outputTokens"]

        if extra_attributes:
            attributes.update(extra_attributes)

        span_name = f"{operation_label} {model_id}" if model_id else operation_label
        with self._tracer.start_as_current_span(
            name=span_name,
            kind=SpanKind.CLIENT,
            attributes=attributes,
        ):
            # Span auto-ends; timing is best-effort because Bedrock does not
            # ship per-step timestamps.
            pass

    def _maybe_emit_tool(
        self, invocation_input: dict[str, Any], observation: dict[str, Any]
    ) -> None:
        # ACTION GROUP
        action_in = invocation_input.get("actionGroupInvocationInput")
        action_out = (observation or {}).get("actionGroupInvocationOutput")
        if action_in:
            tool_name_parts = [action_in.get("actionGroupName") or "action_group"]
            sub = action_in.get("function") or action_in.get("apiPath")
            if sub:
                tool_name_parts.append(str(sub))
            tool_name = "/".join(p for p in tool_name_parts if p)
            args = action_in.get("parameters") or action_in.get("requestBody")
            result = (action_out or {}).get("text") if action_out else None
            self._emit_tool_span(
                tool_name=tool_name,
                tool_type=self._action_group_tool_type(action_in.get("executionType")),
                args=args,
                result=result,
                call_id=invocation_input.get("invocationId") or invocation_input.get("traceId"),
            )

        # KNOWLEDGE BASE
        kb_in = invocation_input.get("knowledgeBaseLookupInput")
        kb_out = (observation or {}).get("knowledgeBaseLookupOutput")
        if kb_in:
            kb_id = kb_in.get("knowledgeBaseId")
            tool_name = f"bedrock-kb/{kb_id}" if kb_id else "bedrock-kb"
            args = {"query": kb_in.get("text")}
            references = (kb_out or {}).get("retrievedReferences") if kb_out else None
            self._emit_tool_span(
                tool_name=tool_name,
                tool_type="datastore",
                args=args,
                result=references,
                call_id=invocation_input.get("invocationId") or invocation_input.get("traceId"),
            )

        # CODE INTERPRETER
        ci_in = invocation_input.get("codeInterpreterInvocationInput")
        ci_out = (observation or {}).get("codeInterpreterInvocationOutput")
        if ci_in:
            result = None
            if ci_out:
                result = ci_out.get("executionOutput") or ci_out.get("executionError")
            self._emit_tool_span(
                tool_name="code_interpreter",
                tool_type="extension",
                args={"code": ci_in.get("code")},
                result=result,
                call_id=invocation_input.get("invocationId") or invocation_input.get("traceId"),
            )

    def _emit_tool_span(
        self,
        tool_name: str,
        tool_type: str,
        args: Any,
        result: Any,
        call_id: str | None,
    ) -> None:
        attributes: dict[str, Any] = {
            GEN_AI_OPERATION_NAME_KEY: EXECUTE_TOOL_OPERATION_NAME,
            GEN_AI_PROVIDER_NAME_KEY: AWS_BEDROCK_PROVIDER,
            GEN_AI_TOOL_NAME_KEY: tool_name,
            GEN_AI_TOOL_TYPE_KEY: tool_type,
        }
        if call_id:
            attributes[GEN_AI_TOOL_CALL_ID_KEY] = str(call_id)
        if args is not None:
            attributes[GEN_AI_TOOL_ARGS_KEY] = _safe_json_dumps(args)
        if result is not None:
            attributes[GEN_AI_TOOL_CALL_RESULT_KEY] = _safe_json_dumps(result)

        with self._tracer.start_as_current_span(
            name=f"{EXECUTE_TOOL_OPERATION_NAME} {tool_name}",
            kind=SpanKind.INTERNAL,
            attributes=attributes,
        ):
            pass

    @staticmethod
    def _action_group_tool_type(execution_type: str | None) -> str:
        if not execution_type:
            return "function"
        if execution_type.upper() == "LAMBDA":
            return "function"
        if execution_type.upper() == "RETURN_CONTROL":
            return "function"
        return "extension"

    # ------------------------------------------------------------------ #
    # Finalization
    # ------------------------------------------------------------------ #
    def _finalize(self) -> None:
        if self._output_chunks:
            try:
                full_output = "".join(self._output_chunks)
                self._parent.set_attribute(
                    GEN_AI_OUTPUT_MESSAGES_KEY,
                    _safe_json_dumps([{"role": "assistant", "content": full_output}]),
                )
            except Exception:
                pass
