from hios.capabilities.knowledge.contract import (
    KnowledgeRequest,
    KnowledgeResult,
)
from hios.contracts.knowledge import KnowledgeCapability
from hios.intelligence.evaluators.base import ConditionEvaluator
from hios.intelligence.evaluators.result import EvaluationResult
from hios.intelligence.models.rule import Rule
from hios.intelligence.repositories.base import RuleRepository
from hios.runtime.context import RuntimeContext
from hios.intelligence.evidence.model import Evidence
from hios.intelligence.evidence.factory import EvidenceFactory
from hios.capabilities.pest_control.referral.message_parsing import (
    without_denied_signs,
)


_SKIP_TAGS = {"possible-activity", "infestation", "severe"}


class RuleKnowledgeCapability(KnowledgeCapability):

    def __init__(
        self,
        repository: RuleRepository,
        evaluator: ConditionEvaluator,
        evidence_factory: EvidenceFactory,
    ) -> None:

        self._repository = repository
        self._evaluator = evaluator
        self._evidence_factory = evidence_factory

    async def reason(
        self,
        request: KnowledgeRequest,
        context: RuntimeContext,
    ) -> KnowledgeResult:
        rules = self._repository.load()

        facts: set[str] = set()
        evidence: list[Evidence] = []
        evaluated: list[tuple[Rule, EvaluationResult]] = []

        knowledge_input = request.observation

        if request.evidence:
            knowledge_input += "\n" + "\n".join(
                request.evidence
            )

        knowledge_input = without_denied_signs(knowledge_input)

        for rule in rules:
            if not rule.enabled:
                continue


            evaluation = self._evaluator.evaluate(
                rule.condition,
                knowledge_input,
            )
            evaluated.append((rule, evaluation))
            
            if evaluation.matched:
                facts.update(rule.facts)

                evidence.append(
                    self._evidence_factory.create(
                        rule=rule,
                        evaluation=evaluation,
                        observations=[
                            request.observation,
                            *request.evidence,
                        ],
                    )
                )
        
        return KnowledgeResult(
            facts=sorted(facts),
            evidence=evidence,
            symptom_question=_symptom_question(
                evaluated,
                knowledge_input,
                already_asked=request.symptom_check_asked,
            ),
        )


def _pest_key(rule: Rule) -> str | None:
    for tag in rule.tags:
        if tag not in _SKIP_TAGS:
            return tag
    return None


def _specificity(evaluation: EvaluationResult) -> int:
    if not evaluation.matched_operands:
        return 0
    return max(len(operand) for operand in evaluation.matched_operands)


def _symptom_question(
    evaluated: list[tuple[Rule, EvaluationResult]],
    text: str,
    *,
    already_asked: bool,
) -> str | None:
    """Ask for the severe-rule signs that are still missing.

    A possible-activity match on its own is not enough to confirm.
    The question is asked once; after that the caller can request a photo.
    """

    if already_asked:
        return None

    possible = [
        (rule, evaluation)
        for rule, evaluation in evaluated
        if evaluation.matched and "possible-activity" in rule.tags
    ]
    if not possible:
        return None

    possible.sort(
        key=lambda item: (
            -_specificity(item[1]),
            -item[0].priority,
            item[0].id,
        )
    )
    rule, evaluation = possible[0]
    pest = _pest_key(rule)

    severe = [
        (candidate, candidate_evaluation)
        for candidate, candidate_evaluation in evaluated
        if (
            pest is not None
            and _pest_key(candidate) == pest
            and "severe" in candidate.tags
        )
    ]
    if any(candidate_evaluation.matched for _, candidate_evaluation in severe):
        return None

    source = severe[0][1] if severe else evaluation
    already_seen = {operand.lower() for operand in evaluation.matched_operands}
    text_lower = text.lower()
    signs: list[str] = []
    seen: set[str] = set()

    for operand in source.unmatched_operands:
        key = operand.strip().lower()
        if (
            not key
            or key in seen
            or key in already_seen
            or key in text_lower
        ):
            continue
        if any(word in key for word in ("photo", "image", "picture")):
            continue
        seen.add(key)
        signs.append(operand.strip())

    if not signs:
        return None

    if len(signs) == 1:
        return f"Do you see {signs[0]}?"

    last = signs[-1]
    if " " in last and not last.lower().startswith(("a ", "an ")):
        article = "an" if last[0].lower() in "aeiou" else "a"
        last = f"{article} {last}"

    return (
        "Do you see "
        + ", ".join(signs[:-1])
        + f", or {last}?"
    )
        
            