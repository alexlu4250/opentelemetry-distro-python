# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""Auto-instrumentor wiring Bedrock into the A365 pipeline (Solution B).

In addition to the renaming + enrichment performed in Solution A, this
instrumentor installs a botocore patch that parses ``InvokeAgent``
response streams and emits child spans for each model step / tool call.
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

from microsoft.opentelemetry._bedrock._botocore_patch import (
    install_botocore_patch,
    uninstall_botocore_patch,
)
from microsoft.opentelemetry._bedrock._span_enricher import enrich_bedrock_span
from microsoft.opentelemetry._bedrock._span_processor import BedrockSpanProcessor

_logger = logging.getLogger(__name__)
_instruments = ("botocore >= 1.0.0",)


class BedrockInstrumentor(BaseInstrumentor):
    """Instruments AWS Bedrock (including agent orchestration) for A365."""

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
            _logger.debug("A span enricher is already registered. Skipping Bedrock enricher registration.")

        install_botocore_patch()

    def _uninstrument(self, **kwargs: Any) -> None:
        uninstall_botocore_patch()

        if self._owns_enricher:
            unregister_span_enricher()
            self._owns_enricher = False

        if self._processor is not None:
            self._processor.shutdown()
