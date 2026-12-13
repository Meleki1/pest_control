from abc import ABC, abstractmethod

from hios.capabilities.understanding.contract import UnderstandingResult

from .models.goal import Goal


class GoalGenerator(ABC):

    @abstractmethod
    def generate(
        self,
        understanding: UnderstandingResult,
        has_visual_evidence: bool = False,
    ) -> list[Goal]:
        raise NotImplementedError