import re

from hios.runtime.context import RuntimeContext
from hios.capabilities.execution.models.action import ActionType
from hios.capabilities.knowledge.contract import (
    KnowledgeCapability,
    KnowledgeRequest,
)

from hios.capabilities.understanding.contract import (
    UnderstandingCapability,
    UnderstandingRequest,
    UnderstandingResult,
)

from hios.capabilities.pest_control.contract import (
    PestControlCapability,
    PestControlRequest,
    PestControlResult,
)

from hios.capabilities.pest_control.models.observation import (
    PestObservation,
)

from hios.capabilities.pest_control.models.assessment import (
    PestAssessment,
)
from hios.capabilities.goals.capability import (
    GoalCapability, GoalRequest
)
from hios.capabilities.planning.capability import (
    PlanningCapability,
)

from hios.capabilities.planning.contract import (
    PlanRequest,
)
from hios.capabilities.decision.contract import (
    DecisionRequest,
)
from hios.capabilities.decision.capability import (
    DecisionCapability,
)
from hios.capabilities.execution.capability import (
    ExecutionCapability, ExecutionRequest
)
from hios.capabilities.outcome.contract import (
    OutcomeCapability,
    OutcomeRequest,
)
from hios.capabilities.reflection.contract import (
    ReflectionRequest,
)
from hios.capabilities.reflection.contract import (
    ReflectionCapability,
)
from hios.capabilities.learning.contract import (
    LearningCapability,
)
from hios.capabilities.learning.contract import (
    LearningRequest,
)
from hios.capabilities.safety.contract.request import (
    SafetyGuidanceRequest,
)
from hios.capabilities.safety.capability import (
    SafetyGuidanceCapability,
)
from hios.capabilities.investigation.contract import (
    InvestigationCapability,
)
from hios.capabilities.understanding.models.hypothesis import (
    Hypothesis,
    HypothesisStatus,
)
from hios.capabilities.safety.contract.result import SafetyGuidanceResult
from hios.capabilities.pest_control.referral.message_parsing import (
    is_affirmative,
    is_negative,
    is_referral_request,
    is_submit_confirmation,
    without_denied_signs,
)

_PHOTO_PLACEHOLDER = "I've attached a photo of the issue."


class DefaultPestControlCapability(
    PestControlCapability,
):

    def __init__(
        self,
        knowledge: KnowledgeCapability,
        understanding: UnderstandingCapability,
        goals: GoalCapability,
        planning: PlanningCapability,
        decision: DecisionCapability,
        execution: ExecutionCapability,
        outcome: OutcomeCapability,
        reflection: ReflectionCapability,
        learning: LearningCapability,
        safety: SafetyGuidanceCapability,
        investigation: InvestigationCapability | None = None,
    ):
        self._knowledge = knowledge
        self._understanding = understanding
        self._goals = goals
        self._planning = planning
        self._decision = decision
        self._execution = execution
        self._outcome = outcome
        self._reflection = reflection
        self._learning = learning
        self._safety = safety
        self._investigation = investigation

    async def reason(
        self,
        request: PestControlRequest,
        context: RuntimeContext,
    ) -> PestControlResult:

        evidence = []
        location = None

        if request.image_diagnosis:
            for finding in request.image_diagnosis.findings:
                evidence.append(finding.description)

                if finding.location and location is None:
                    location = finding.location

        observation_description = (
            request.observation
            or request.message
        )
        symptom_check_asked = request.symptom_check_asked
        if _message_reopens_sign_question(request.message):
            symptom_check_asked = False

        observation = PestObservation(
            subject_id=request.subject_id,
            home_id=request.home_id,
            description=observation_description,
            location=location,
            evidence=evidence,
            source=(
                "image_diagnosis"
                if request.image_diagnosis
                else "conversation"
            ),
        )

        knowledge_result = (
            await self._knowledge.execute(
                KnowledgeRequest(
                    observation=observation.description,
                    evidence=observation.evidence,
                    symptom_check_asked=symptom_check_asked,
                ),
                context,
            )
        )

        understanding_result = (
            await self._understanding.execute(
                UnderstandingRequest(
                    knowledge=knowledge_result,
                    observation=observation.description,
                    evidence=observation.evidence,
                ),
                context,
            )
        )
        finding_text = ""
        if request.image_diagnosis is not None:
            finding_text = "\n".join(
                finding.description
                for finding in request.image_diagnosis.findings
                if finding.description
            )
        understanding_result = self._align_understanding(
            understanding_result,
            knowledge_result,
            image_present=request.image_diagnosis is not None,
            finding_text=finding_text,
        )

        safety_guidance_result = SafetyGuidanceResult(
            guidance=[],
        )
        if self._should_generate_safety_guidance(
            request=request,
            understanding=understanding_result,
        ):
            safety_guidance_result = await self._safety.execute(
                SafetyGuidanceRequest(
                    understanding=understanding_result,
                    previously_communicated_guidance=(
                        request.previously_communicated_guidance
                    ),
                ),
                context,
            )

        assessment = self._build_assessment(
            observation,
            understanding_result,
        )

        goal_result = await self._goals.execute(
            GoalRequest(
                understanding=understanding_result,
                has_visual_evidence=(
                    request.image_diagnosis is not None
                ),
            ),
            context,
        )

        investigation_question = None

        if self._investigation is not None:
            needs_investigation = any(
                goal.id == "investigate_issue"
                for goal in goal_result.goals
            )

            if needs_investigation:
                investigation_question = (
                    await self._investigation.next_question(
                        investigation_id=observation.id,
                        hypothesis_name=None,
                    )
                )

        plan_result = await self._planning.execute(
            PlanRequest(
                goals=goal_result,
                investigation_question=investigation_question,
            ),
            context,
        )

        if not plan_result.plans:
            return PestControlResult(
                observation=observation,
                assessment=assessment,
                safety_guidance=safety_guidance_result,
                goals=goal_result,
                plans=plan_result,
            )

        print("\n=== PLAN RESULT ===")
        print(plan_result)

        decision_result = await self._decision.execute(
            DecisionRequest(
                plans=plan_result,
            ),
            context,
        )

        execution_result = await self._execution.execute(
            ExecutionRequest(
                decision=decision_result,
            ),
            context,
        )

        if any(
            action.action_type
            in {
                ActionType.USER_INPUT,
                ActionType.IMAGE_REQUEST,
            }
            for action in execution_result.execution.actions
        ):
            return PestControlResult(
                observation=observation,
                assessment=assessment,
                safety_guidance=safety_guidance_result,
                goals=goal_result,
                plans=plan_result,
                decision=decision_result,
                execution=execution_result,
            )
            

        outcome_result = await self._outcome.execute(
            OutcomeRequest(
                execution=execution_result,
            ),
            context,
        )

        reflection_result = await self._reflection.execute(
            ReflectionRequest(
                outcome=outcome_result,
            ),
            context,
        )

        learning_result = await self._learning.execute(
            LearningRequest(
                reflection=reflection_result,
            ),
            context,
        )

        return PestControlResult(
            observation=observation,
            assessment=assessment,
            goals=goal_result,
            plans=plan_result,
            decision=decision_result,
            execution=execution_result,
            outcome=outcome_result,
            reflection=reflection_result,
            learning=learning_result,
            safety_guidance=safety_guidance_result,
        )

    def _align_understanding(
        self,
        understanding: UnderstandingResult,
        knowledge,
        *,
        image_present: bool,
        finding_text: str = "",
    ) -> UnderstandingResult:
        """Confirm only from a severe rule or a photo of the sign.

        A single reported sign stays suspected. The model may still
        mark it confirmed; that is put back to suspected unless a
        high-confidence rule matched, or the photo itself shows a
        sign from that rule.
        """

        high_confidence = any(
            "high confidence" in fact.lower()
            for fact in knowledge.facts
        )
        photo_supports = _photo_shows_matched_sign(
            knowledge,
            finding_text,
        )
        hypotheses = []

        for hypothesis in understanding.hypotheses:
            status = hypothesis.status
            if high_confidence or photo_supports:
                status = HypothesisStatus.CONFIRMED
            elif not image_present and status == HypothesisStatus.CONFIRMED:
                status = HypothesisStatus.SUSPECTED

            if status != hypothesis.status:
                hypothesis = hypothesis.model_copy(
                    update={"status": status},
                )
            hypotheses.append(hypothesis)

        if (high_confidence or photo_supports) and not hypotheses:
            supporting = [
                fact
                for fact in knowledge.facts
                if "high confidence" in fact.lower()
            ]
            hypotheses.append(
                Hypothesis(
                    id="confirmed-pest",
                    name=supporting[0] if supporting else "Confirmed pest activity",
                    description=(
                        "The reported signs match a "
                        "high-confidence infestation rule."
                    ),
                    confidence=0.9,
                    supporting_facts=supporting or list(knowledge.facts),
                    evidence=list(knowledge.evidence),
                    status=HypothesisStatus.CONFIRMED,
                )
            )

        confirmed = any(
            hypothesis.status == HypothesisStatus.CONFIRMED
            for hypothesis in hypotheses
        )

        return understanding.model_copy(
            update={
                "hypotheses": hypotheses,
                "symptom_question": (
                    None
                    if confirmed
                    else knowledge.symptom_question
                ),
            },
        )

    def _build_assessment(
        self,
        observation: PestObservation,
        understanding_result,
    ) -> PestAssessment | None:

        if not understanding_result.hypotheses:
            return None

        hypothesis = next(
            (
                candidate
                for candidate in understanding_result.hypotheses
                if candidate.status == HypothesisStatus.CONFIRMED
            ),
            understanding_result.hypotheses[0],
        )

        return PestAssessment(
            observation_id=observation.id,
            pest_type=hypothesis.name,
            status=hypothesis.status,
            confidence=hypothesis.confidence,
            explanation=hypothesis.description,
            indicators=hypothesis.supporting_facts,
        )

    def _build_observation(
        self,
        request: PestControlRequest,
    ) -> PestObservation:

        description = (
            request.observation
            or request.message
        )

        evidence: list[str] = []
        location: str | None = None

        if request.image_diagnosis:
            for finding in request.image_diagnosis.findings:
                evidence.append(finding.description)

                if finding.location and location is None:
                    location = finding.location

        if evidence:
            description = (
                f"{description}\n"
                + "\n".join(evidence)
            )

        source = (
            "combined"
            if request.message and request.image_diagnosis
            else (
                "image_diagnosis"
                if request.image_diagnosis
                else "conversation"
            )
        )

        return PestObservation(
            subject_id=request.subject_id,
            home_id=request.home_id,
            description=description,
            location=location,
            evidence=evidence,
            source=source,
        )

    @staticmethod
    def _should_generate_safety_guidance(
        *,
        request: PestControlRequest,
        understanding,
    ) -> bool:

        message = request.message.strip()
        if not message:
            return False

        normalized = " ".join(message.lower().split())
        if (
            is_affirmative(message)
            or is_negative(message)
            or is_submit_confirmation(message)
        ):
            return False

        if request.image_diagnosis is not None:
            return True

        if not understanding.hypotheses:
            return False

        has_confirmed = any(
            hypothesis.status == HypothesisStatus.CONFIRMED
            for hypothesis in understanding.hypotheses
        )
        if has_confirmed:
            return True

        return len(normalized.split()) >= 3


def _message_reopens_sign_question(message: str) -> bool:
    """A new sign report asks again. A denial or a photo does not."""

    text = (message or "").strip()
    if not text or text == _PHOTO_PLACEHOLDER:
        return False
    if is_referral_request(text):
        return False
    return bool(without_denied_signs(text).strip())


def _photo_shows_matched_sign(knowledge, finding_text: str) -> bool:
    """True when the photo description itself contains a matched sign."""

    lowered = (finding_text or "").lower()
    if not lowered.strip():
        return False

    for item in getattr(knowledge, "evidence", None) or []:
        evaluation = getattr(item, "evaluation", None)
        if evaluation is None or not getattr(evaluation, "matched", False):
            continue
        for operand in getattr(evaluation, "matched_operands", None) or []:
            if not isinstance(operand, str) or not operand.strip():
                continue
            if re.search(
                rf"\b{re.escape(operand.lower())}\b",
                lowered,
            ):
                return True
    return False