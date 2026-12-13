from __future__ import annotations

from inspect import isawaitable

from hios.capabilities.understanding.contract import (
    UnderstandingCapability,
    UnderstandingRequest,
    UnderstandingResult,
)

from hios.capabilities.understanding.strategy import (
    UnderstandingStrategy,
)


class RuleUnderstandingCapability(
    UnderstandingCapability,
):

    def __init__(
        self,
        strategy: UnderstandingStrategy,
    ):
        self._strategy = strategy

    async def reason(
        self,
        request: UnderstandingRequest,
        context,
    ) -> UnderstandingResult:

        result = self._strategy.understand(
            request,
        )
        if isawaitable(result):
            return await result
        return result