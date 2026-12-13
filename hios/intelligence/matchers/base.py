from abc import ABC, abstractmethod

from hios.intelligence.models.rule import Rule


class ConditionEvaluator(ABC):
    """
    Determines whether a rule applies to some input.
    """

    @abstractmethod
    def matches(
        self,
        rule: Rule,
        text: str,
    ) -> bool:
        raise NotImplementedError


"""
about the address that didnt update, for first time it shouldnt say i have this address on file. its only when the user has sent it address it should say it has the address in file.
"""