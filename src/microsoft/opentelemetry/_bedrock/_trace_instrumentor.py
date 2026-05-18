# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Auto-instrumentor that wires Bedrock spans into the A365 pipeline.

This instrumentor does not patch botocore itself -- it relies on the
upstream ``opentelemetry-instrumentation-botocore`` package for that.
Instead, on activation it:

* Adds a :class:`BedrockSpanProcessor` to the active TracerProvider so
  Bedrock spans get the right A365 operation names on start.
* Registers an enricher that maps Bedrock attributes onto the A365 GenAI
  schema keys before export.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import Any

from microsoft.opentelemetry.a365.core.exporters.enriching_span_processor import (
    register_span_enricher,
    unregister_span_enricher,
)
from opentelemetry.instrumentation.instrumentor import BaseInstrumentor  # type: ignore[attr-defined]
from opentelemetry.trace import get_tracer_provider

from microsoft.opentelemetry._bedrock._span_enricher import enrich_bedrock_span
from microsoft.opentelemetry._bedrock._span_processor import BedrockSpanProcessor

_logger = logging.getLogger(__name__)
_instruments = ("botocore >= 1.0.0",)


class BedrockInstrumentor(BaseInstrumentor):
    """Instruments AWS Bedrock (via botocore) for Agent 365 observability."""

    _processor: BedrockSpanProcessor | None = None
    _owns_enricher: bool = False

    def instrumentation_dependencies(self) -> Collection[str]:
        return _instruments

    def _instrument(self, **kwargs: Any) -> None:
        provider = kwargs.get("tracer_provider") or get_tracer_provider()

        self._processor = BedrockSpanProcessor()
        provider.add_span_processor(self._processor)  # type: ignore[union-attr, attr-defined]

        try:
            register_span_enricher(enrich_bedrock_span)
            self._owns_enricher = True
        except RuntimeError:
            _logger.debug(
                "A span enricher is already registered. Skipping Bedrock enricher registration."
            )

    def _uninstrument(self, **kwargs: Any) -> None:
        if self._owns_enricher:
            unregister_span_enricher()
            self._owns_enricher = False

        if self._processor is not None:
            self._processor.shutdown()
