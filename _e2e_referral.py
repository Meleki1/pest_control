"""Local end-to-end: report -> confirm -> consent -> form. No live lead."""

from __future__ import annotations

import asyncio

from hios.capabilities.assistant.graph.nodes import create_nodes
from hios.capabilities.assistant.models.assistant_domain import AssistantDomain
from hios.capabilities.assistant.models.interaction_routing import (
    InteractionRoutingResult,
)
from hios.capabilities.assistant.response.assistant_action_response_builder import (
    AssistantActionResponseBuilder,
)
from hios.capabilities.decision.default import DefaultDecisionSelector
from hios.capabilities.decision.default_capability import DefaultDecisionCapability
from hios.capabilities.execution.default import DefaultExecutor
from hios.capabilities.execution.default_capability import DefaultExecutionCapability
from hios.capabilities.goals.capability import DefaultGoalCapability
from hios.capabilities.goals.default import DefaultGoalGenerator
from hios.capabilities.knowledge.rule import RuleKnowledgeCapability
from hios.capabilities.learning.default import DefaultLearner
from hios.capabilities.learning.default_capability import DefaultLearningCapability
from hios.capabilities.outcome.default import DefaultOutcomeEvaluator
from hios.capabilities.outcome.default_capability import DefaultOutcomeCapability
from hios.capabilities.pest_control.contract import PestControlRequest
from hios.capabilities.pest_control.default_capability import (
    DefaultPestControlCapability,
)
from hios.capabilities.planning.default_capability import DefaultPlanningCapability
from hios.capabilities.planning.default_planner import DefaultPlanner
from hios.capabilities.reflection.default import DefaultReflector
from hios.capabilities.reflection.default_capability import (
    DefaultReflectionCapability,
)
from hios.capabilities.safety.capability import SafetyGuidanceCapability
from hios.capabilities.safety.contract.request import SafetyGuidanceRequest
from hios.capabilities.safety.contract.result import SafetyGuidanceResult
from hios.capabilities.understanding.default import (
    DefaultUnderstandingStrategy,
    RuleBasedHypothesisResolver,
)
from hios.capabilities.understanding.rule import RuleUnderstandingCapability
from hios.intelligence.evaluators.rule import RuleEvaluator
from hios.intelligence.evidence.factory import EvidenceFactory
from hios.intelligence.repositories.yaml import YamlRuleRepository
from hios.capabilities.pest_control.referral.handler import PestControlReferralHandler
from hios.capabilities.pest_control.referral.models import (
    PestControlContactSubmissionResult,
    PestReferralPhase,
)


class FakeSafety(SafetyGuidanceCapability):
    async def reason(self, request: SafetyGuidanceRequest, context):
        return SafetyGuidanceResult(
            guidance=["Wear gloves when handling droppings."],
        )


class StubSubmitter:
    def __init__(self) -> None:
        self.last_request = None

    async def submit(self, request):
        self.last_request = request
        return PestControlContactSubmissionResult(
            success=True,
            detail="stub form filled, not sent live",
        )


class EssayReply:
    async def generate(self, *, state):
        return (
            "ESSAY: I can refer you to an agent. "
            "Would you like me to proceed with that?"
        )


class ConversationRouter:
    async def route(self, request):
        return InteractionRoutingResult(
            domain=AssistantDomain.CONVERSATION,
            confidence=1.0,
            reason="chat",
        )


def _capability() -> DefaultPestControlCapability:
    return DefaultPestControlCapability(
        knowledge=RuleKnowledgeCapability(
            repository=YamlRuleRepository("hios/packs/pest_control/rules/"),
            evaluator=RuleEvaluator(),
            evidence_factory=EvidenceFactory(),
        ),
        understanding=RuleUnderstandingCapability(
            strategy=DefaultUnderstandingStrategy(
                resolver=RuleBasedHypothesisResolver(),
            ),
        ),
        safety=FakeSafety(),
        goals=DefaultGoalCapability(generator=DefaultGoalGenerator()),
        planning=DefaultPlanningCapability(planner=DefaultPlanner()),
        decision=DefaultDecisionCapability(selector=DefaultDecisionSelector()),
        execution=DefaultExecutionCapability(executor=DefaultExecutor()),
        outcome=DefaultOutcomeCapability(evaluator=DefaultOutcomeEvaluator()),
        reflection=DefaultReflectionCapability(reflector=DefaultReflector()),
        learning=DefaultLearningCapability(learner=DefaultLearner()),
    )


def _print_turn(n: int, user: str, phase, text: str) -> None:
    print(f"\n===== TURN {n} =====")
    print("USER:", user)
    print("PHASE:", phase)
    print("BOT:")
    print(text)


async def main() -> None:
    submitter = StubSubmitter()
    handler = PestControlReferralHandler(
        contact_url="https://example.com/contact",
        contact_form_submitter=submitter,
    )
    pest = _capability()
    nodes = create_nodes(
        context_assembler=None,
        router=ConversationRouter(),
        hios=None,
        intelligence_graph=None,
        response_generation_service=EssayReply(),
        interaction_understanding_service=None,
        action_response_builder=AssistantActionResponseBuilder(),
        pest_referral_handler=handler,
    )

    messages: list[dict] = []
    observation = None
    assessment = None
    referral = None
    asked = False

    async def turn(
        n: int,
        user: str,
        *,
        run_pest: bool = True,
        expect_referral: bool = False,
    ) -> dict:
        nonlocal observation, assessment, referral, asked
        messages.append({"type": "human", "content": user})
        state = {
            "subject_id": "subject-1",
            "home_id": "home-1",
            "message": user,
            "domain": AssistantDomain.PEST_CONTROL,
            "messages": list(messages),
            "observation": observation,
            "assessment": assessment,
            "pest_referral": referral,
            "symptom_check_asked": asked,
        }
        if run_pest:
            prior = None
            if observation is not None:
                prior = getattr(observation, "description", observation)
            carried = prior
            if isinstance(prior, str) and prior.strip() and user not in prior:
                carried = f"{prior}\n{user}"
            elif not carried:
                carried = user
            result = await pest.reason(
                PestControlRequest(
                    subject_id="subject-1",
                    home_id="home-1",
                    message=user,
                    observation=carried,
                    symptom_check_asked=asked,
                ),
                None,
            )
            observation = result.observation
            assessment = result.assessment
            state["observation"] = observation
            state["assessment"] = assessment
            state["execution"] = result.execution
            state["goals"] = result.goals
            state["safety_guidance"] = result.safety_guidance
        built = await nodes["build_response"](state)
        reply = built["response"].message
        referral = built.get("pest_referral") or referral
        if built.get("symptom_check_asked"):
            asked = True
        messages.append({"type": "ai", "content": reply})
        phase = referral.phase.value if referral is not None else "none"
        status = getattr(getattr(assessment, "status", None), "value", None)
        print(f"STATUS: {status}")
        _print_turn(n, user, phase, reply)
        if expect_referral and "ESSAY" in reply:
            raise SystemExit("FAIL: model essay was sent instead of referral")
        return built

    await turn(1, "I found droppings in my kitchen")
    await turn(2, "I could see some Scratching", expect_referral=True)
    await turn(3, "can you refer me to an agent for inspection?", expect_referral=True)
    await turn(4, "go ahead", run_pest=False, expect_referral=True)
    await turn(
        5,
        "Ada Okonkwo\nada@example.com\n08012345678\n2 Ade Ave, Ijebu Ode Lagos",
        run_pest=False,
        expect_referral=True,
    )
    await turn(6, "CONFIRM SUBMIT", run_pest=False, expect_referral=True)

    if referral is None or referral.phase != PestReferralPhase.SUBMITTED:
        raise SystemExit(f"FAIL: ended in {getattr(referral, 'phase', None)}")
    form = submitter.last_request
    if form is None:
        raise SystemExit("FAIL: form was not filled")
    print("\n===== FORM FILLED (stub, not live) =====")
    print("name:", form.full_name)
    print("email:", form.email)
    print("phone:", form.phone)
    print("address:", form.address)
    print("problem:", form.problem_description)
    print("urgency:", form.urgency)
    print("\nEND TO END PASSED")


if __name__ == "__main__":
    asyncio.run(main())
