from __future__ import annotations
import re
from hios.core.events.base_event import BaseEvent
from hios.capabilities.assistant.context.home_context_assembler import HomeContextAssembler
from hios.capabilities.assistant.graph.state import HomeAssistantState
from hios.capabilities.assistant.router.interaction_router import InteractionRouter
from hios.capabilities.assistant.models.assistant_domain import AssistantDomain
from hios.capabilities.pest_control.contract import PestControlRequest
from hios.capabilities.assistant.models.assistant_response import HomeAssistantResponse
from hios.capabilities.assistant.models.interaction_understanding import InteractionUnderstanding, InteractionType
from hios.capabilities.assistant.response.assistant_action_response_builder import AssistantActionResponseBuilder
from hios.capabilities.assistant.models.outreach_decision import OutreachDecision
from hios.capabilities.outreach.contracts import OutreachRequest, OutreachResult
from hios.capabilities.outreach.models import OutreachChannel, OutreachDeliveryStatus
from hios.runtime.context import RuntimeContext
from hios.capabilities.outreach.policy import DefaultOutreachPolicy
from hios.capabilities.assistant.services.response_generation import AssistantResponseGenerationService
from hios.capabilities.assistant.services.interaction_understanding import AssistantInteractionUnderstandingService
from hios.capabilities.assistant.models.interaction_routing import InteractionRoutingRequest
from langchain_core.messages import HumanMessage, AIMessage
from hios.capabilities.execution.models.action import ActionType
from hios.capabilities.pest_control.referral.models import (
    PestControlReferralState,
    PestReferralPhase,
)
from hios.capabilities.pest_control.referral.handler import (
    _assistant_offered_referral,
    _consent_prompt,
    _current_referral,
    _issue_is_confirmed,
    _start_referral,
)
from hios.capabilities.pest_control.referral.message_parsing import (
    is_bare_affirmative,
    is_referral_request,
    without_denied_signs,
)
from hios.capabilities.assistant.response.safety_guidance_append import (
    append_safety_guidance_to_message,
)


_PHOTO_PLACEHOLDER = "I've attached a photo of the issue."

_EXTRA_SIGN_QUESTION = re.compile(
    r"[^.?\n]*\b(?:can you|could you|have you|did you|do you)\b"
    r"[^.?\n]*\b(?:sign|notice|noticed|seen|see|gnaw|odor|scratch)"
    r"[^.?\n]*\?\s*",
    re.IGNORECASE,
)


def _strip_extra_sign_questions(message: str) -> str:
    """Drop a model-written sign question when the rule question is appended."""

    stripped = _EXTRA_SIGN_QUESTION.sub("", message)
    stripped = re.sub(r"\n{3,}", "\n\n", stripped)
    return stripped.strip()


def _referral_for_confirmed_issue(
    state: HomeAssistantState,
    referral_message: str | None,
    replace_referral: bool,
) -> tuple[PestControlReferralState, str | None, bool]:
    """Start partner consent once the issue is actually confirmed."""

    referral = _current_referral(state)
    if referral_message or referral.phase != PestReferralPhase.INACTIVE:
        return referral, referral_message, replace_referral

    assessment = state.get("assessment")
    if not _issue_is_confirmed(assessment):
        return referral, referral_message, replace_referral

    referral = _start_referral(
        referral,
        assessment=assessment,
        state=state,
    )
    return referral, _consent_prompt(referral), True


def _symptom_question_from_goals(
    state: HomeAssistantState,
) -> str | None:
    """Use the sign question even if another plan was selected."""

    goals = state.get("goals")
    if goals is None:
        return None

    items = getattr(goals, "goals", None)
    if items is None and isinstance(goals, dict):
        items = goals.get("goals")
    if not items:
        return None

    for goal in items:
        goal_id = getattr(goal, "id", None)
        description = getattr(goal, "description", None)
        if isinstance(goal, dict):
            goal_id = goal.get("id")
            description = goal.get("description")
        if goal_id == "ask_symptom" and isinstance(description, str):
            question = description.strip()
            if question:
                return question
    return None


def _earlier_user_report(state: HomeAssistantState) -> str | None:
    """Use earlier user messages when the saved observation is missing."""

    current = (state.get("message") or "").strip()
    lines: list[str] = []
    for message in state.get("messages") or []:
        if getattr(message, "type", None) != "human":
            continue
        content = getattr(message, "content", "")
        if not isinstance(content, str):
            continue
        text = content.strip()
        if text:
            lines.append(text)
    if lines and current and lines[-1] == current:
        lines = lines[:-1]
    report = "\n".join(lines).strip()
    return report or None


def _short_pest_follow_up(message: str) -> bool:
    text = " ".join((message or "").split())
    if not text:
        return False
    return len(text.split()) <= 12


def _carried_report(state: HomeAssistantState) -> str | None:
    """Keep earlier signs so a later answer can complete a rule."""

    prior = state.get("observation")
    description = None
    if isinstance(prior, dict):
        description = prior.get("description")
    elif prior is not None:
        description = getattr(prior, "description", None)

    if not isinstance(description, str) or not description.strip():
        description = _earlier_user_report(state)

    if not isinstance(description, str) or not description.strip():
        return None

    description = description.strip()
    message = without_denied_signs((state.get("message") or "").strip())

    lines = [line.strip() for line in description.splitlines()]
    if (
        not message
        or message == _PHOTO_PLACEHOLDER
        or message == description
        or message in lines
    ):
        return description

    return f"{description}\n{message}"


def create_nodes(
    *,
    context_assembler: HomeContextAssembler,
    router: InteractionRouter,
    hios,
    intelligence_graph,
    response_generation_service: AssistantResponseGenerationService,
    interaction_understanding_service: (
        AssistantInteractionUnderstandingService
    ),
    maintenance_intelligence=None,
    outreach=None,
    outreach_service=None,
    action_response_builder: AssistantActionResponseBuilder,
    image_diagnosis_service=None,
    outreach_policy=None,
    event_publisher=None,
    environmental_service=None,
    pest_referral_handler=None,
):

    async def assemble_context(
        state: HomeAssistantState,
    ) -> dict:

        context = await context_assembler.assemble(
            home_id=state["home_id"],
            subject_id=state["subject_id"],
            message=state["message"],
        )

        if event_publisher is not None:
            await event_publisher.publish(
                BaseEvent(
                    event_type="conversation",
                    event_name="message_received",
                    state="observed",
                    description=state["message"],
                    subject_id=state["subject_id"],
                    resource_id=state.get("conversation_id"),
                    resource_type="conversation",
                )
            )

        return {
            "context": context,
            "timeline": context.timeline,
            "maintenance_records": context.maintenance_records,
            "memories": context.memories,
        }

    async def append_user_message(
        state: HomeAssistantState,
    ) -> dict:

        return {
            "messages": [
                HumanMessage(
                    content=state["message"],
                )
            ]
        }

    async def route_interaction(
        state: HomeAssistantState,
    ) -> dict:

        previous_domain = state.get("domain")
        routing = await router.route(
            InteractionRoutingRequest(
                message=state["message"],
                has_image=state.get("image") is not None,
                previous_domain=previous_domain,
            ),
        )
        chosen = getattr(routing, "domain", routing)
        message = state.get("message") or ""
        agreeing_to_referral = (
            is_bare_affirmative(message)
            and _assistant_offered_referral(state)
        )
        pest_thread = (
            previous_domain == AssistantDomain.PEST_CONTROL
            or state.get("assessment") is not None
            or is_referral_request(message)
            or agreeing_to_referral
        )
        keep_for_referral = (
            is_referral_request(message) or agreeing_to_referral
        )
        if (
            pest_thread
            and chosen != AssistantDomain.PEST_CONTROL
            and (
                state.get("image") is not None
                or _short_pest_follow_up(message)
                or keep_for_referral
            )
        ):
            reason = (
                "Referral request kept in the pest conversation."
                if keep_for_referral
                else "Short follow-up kept in the pest conversation."
            )
            if hasattr(routing, "model_copy"):
                routing = routing.model_copy(
                    update={
                        "domain": AssistantDomain.PEST_CONTROL,
                        "reason": reason,
                    },
                )
            else:
                chosen = AssistantDomain.PEST_CONTROL

        return {
            "domain": getattr(routing, "domain", chosen),
            "routing": routing,
        }

    async def dispatch_domain(
        state: HomeAssistantState,
    ) -> dict:

        domain = state["domain"]

        understanding = state.get("understanding")

        is_meta_question = (
            understanding is not None
            and understanding.interaction_type
            in (
                InteractionType.CONVERSATION_REFERENCE,
                InteractionType.GENERAL_QUESTION,
            )
        )
        

        referral = state.get("pest_referral")
        referral_collecting_details = (
            referral is not None
            and referral.phase
            in {
                PestReferralPhase.AWAITING_CONSENT,
                PestReferralPhase.AWAITING_CONTACT_DETAILS,
                PestReferralPhase.AWAITING_SUBMIT_CONFIRMATION,
            }
        )

        if (
            domain == AssistantDomain.PEST_CONTROL
            and not is_meta_question
            and not referral_collecting_details
        ):

            result = await hios.execute(
                PestControlRequest(
                    subject_id=state["subject_id"],
                    home_id=state["home_id"],
                    message=state["message"],
                    observation=_carried_report(state),
                    image_diagnosis=state.get(
                        "image_diagnosis"
                    ),
                    previously_communicated_guidance=state.get(
                        "communicated_safety_guidance", []
                    ),
                    symptom_check_asked=bool(
                        state.get("symptom_check_asked", False)
                    ),
                )
            )

            return {
                "observation": result.observation,
                "assessment": result.assessment,
                "safety_guidance": result.safety_guidance,
                "goals": result.goals,
                "plan": result.plans,
                "decision": result.decision,
                "execution": result.execution,
                "outcome": result.outcome,
                "reflection": result.reflection,
                "learning": result.learning,
                "maintenance_recommendations": [],
            }
        
        if (
            domain == AssistantDomain.PEST_CONTROL
            and is_meta_question
        ):

            return {
                "plan": None,
                "decision": None,
                "execution": None,
                "outcome": None,
                "reflection": None,
                "learning": None,
                "safety_guidance": None,
                "maintenance_recommendations": [],
            }

        return {
            "observation": None,
            "assessment": None,
            "safety_guidance": None,
            "goals": None,
            "plan": None,
            "decision": None,
            "execution": None,
            "outcome": None,
            "reflection": None,
            "learning": None,
        }

    def _append_photo_request(
        message: str,
        photo_request: str | None,
    ) -> str:

        """
        The photo request is also independent: it is decided purely
        by whether an action calls for one (see
        AssistantActionResponseBuilder.build_photo_request), and is
        appended to whatever is otherwise being sent -- safety
        guidance, a maintenance recommendation, or a general reply
        -- rather than replacing it or being bundled with it.
        """

        

        if not photo_request:
            return message

        if not message:
            return photo_request
 
        return f"{message}\n\n{photo_request}"


    async def build_response(
        state: HomeAssistantState,
    ) -> dict:

        referral_message = state.get(
            "pest_referral_message",
        )
        replace_referral = bool(
            state.get("pest_referral_replace_response"),
        )
        referral = _current_referral(state)

        if (
            not replace_referral
            and pest_referral_handler is not None
        ):
            turn = await pest_referral_handler.advance(
                state=state,
            )
            referral = turn.referral
            if (
                turn.replace_assistant_response
                and turn.assistant_message
            ):
                referral_message = turn.assistant_message
                replace_referral = True

        execution_result = state.get("execution")
        actions = []

        if execution_result is not None:
            if isinstance(execution_result, dict):
                execution = execution_result.get("execution")
            else:
                execution = getattr(
                    execution_result,
                    "execution",
                    None,
                )

            if isinstance(execution, dict):
                actions = execution.get("actions") or []
            elif execution is not None:
                actions = getattr(execution, "actions", None) or []

        symptom_question = (
            action_response_builder.build_symptom_question(
                actions=actions,
            )
            or _symptom_question_from_goals(state)
        )
        photo_request = None
        if symptom_question is None:
            photo_request = (
                action_response_builder.build_photo_request(
                    actions=actions,
                )
            )

        if not replace_referral:
            referral, referral_message, replace_referral = (
                _referral_for_confirmed_issue(
                    state,
                    referral_message,
                    replace_referral,
                )
            )

        if referral_message and replace_referral:
            message = referral_message
        else:
            message = await response_generation_service.generate(
                state=state,
            )
            if symptom_question:
                message = _strip_extra_sign_questions(message)
            if referral_message:
                message = (
                    f"{message}\n\n{referral_message}"
                    if message
                    else referral_message
                )


        previously_communicated = state.get(
            "communicated_safety_guidance",
            [],
        )
        appended_guidance: list[str] = []
        if not replace_referral:
            message, appended_guidance = append_safety_guidance_to_message(
                message,
                state.get("safety_guidance"),
                communicated_guidance=previously_communicated,
            )

        if not replace_referral:
            message = _append_photo_request(
                message,
                symptom_question,
            )
            message = _append_photo_request(
                message,
                photo_request,
            )

        domain = state.get("domain")

        capability = getattr(domain, "value", None)
        if capability is None and isinstance(domain, str):
            capability = domain

        metadata = {}

        if replace_referral:
            pass
        elif symptom_question is not None:
            metadata = {
                "action_type": ActionType.USER_INPUT.value,
                "requires_user_input": True,
            }
        elif photo_request is not None:
      
            capability = "image_diagnosis"
            metadata = {
                "action_type": (
                    ActionType.IMAGE_REQUEST.value
                ),
                "requires_user_input": True,
            }

        pest_referral = referral
        if pest_referral is not None and pest_referral.phase not in {
            PestReferralPhase.INACTIVE,
            PestReferralPhase.SUBMITTED,
            PestReferralPhase.DECLINED,
        }:
            metadata = {
                **metadata,
                "pest_referral_phase": pest_referral.phase.value,
                "requires_user_input": True,
            }
            if pest_referral.phase == PestReferralPhase.AWAITING_CONSENT:
                metadata["reply_options"] = [
                    {"id": "yes", "label": "Yes"},
                    {"id": "no", "label": "No"},
                ]
            if capability is None:
                capability = "pest_control_referral"

        build_result: dict = {
            "response": HomeAssistantResponse(
                message=message,
                conversation_id=state.get(
                    "conversation_id",
                ),
                capability=capability,
                metadata=metadata,          
            ),
            "messages": [
                AIMessage(
                    content=message,
                )
            ],
        }

        if appended_guidance:
            build_result["communicated_safety_guidance"] = (
                previously_communicated + appended_guidance
            )

        if symptom_question:
            build_result["symptom_check_asked"] = True

        if replace_referral:
            build_result["pest_referral"] = referral
            build_result["pest_referral_message"] = referral_message
            build_result["pest_referral_replace_response"] = True

        return build_result

    async def understand_interaction(
        state: HomeAssistantState,
    ) -> dict:

        understanding = (
            await interaction_understanding_service.understand(
                state=state,
            )
        )

        return {
            "understanding": understanding,
        }

    async def diagnose_image(
        state: HomeAssistantState,
    ) -> dict:

        image = state.get("image")

        if not image or image_diagnosis_service is None:
            return {
                "image_diagnosis": None,
            }

        try:
            diagnosis = await image_diagnosis_service.diagnose(
                image=image,
            )
        except Exception:
            return {
                "image_diagnosis": None,
            }

        return {
            "image_diagnosis": diagnosis,
        }

    async def intelligence(
        state: HomeAssistantState,
    ) -> dict:

        understanding = state.get(
            "understanding",
        )

        explicit_intents = []

        if understanding is not None:
            explicit_intents = (
                understanding.explicit_intents
            )

        timeline = state.get("timeline", [])

        context = state.get("context")

        property_profile = (
            context.property_profile
            if context is not None
            else None
        )

        environmental_observation = None

        if (
            environmental_service is not None
            and property_profile is not None
            and property_profile.latitude is not None
            and property_profile.longitude is not None
        ):
            try:
                environmental_observation = (
                    await environmental_service.get_observation(
                        latitude=property_profile.latitude,
                        longitude=property_profile.longitude,
                    )
                )
            except Exception:
                environmental_observation = None

        previous_intent_history = state.get(
            "explicit_intent_history",
            [],
        )

        explicit_intent_history = list(
            previous_intent_history,
        )

        for intent in explicit_intents:
            if intent not in explicit_intent_history:
                explicit_intent_history.append(intent)

        platform_behaviours = None

        past_visit_ids = {
            entry.resource_id
            for entry in timeline
            if entry.event_type == "conversation"
            and entry.event_name == "message_received"
            and entry.resource_id is not None
        }

        if past_visit_ids:
            platform_behaviours = {
                "return_visits": str(
                    len(past_visit_ids),
                ),
            }

        intelligence_state = {
            "subject_id": state["subject_id"],
            "target": "home_maintenance",
            "horizon_days": 30,
            "explicit_intents": explicit_intents,
            "interactions": explicit_intent_history,
            "platform_behaviours": platform_behaviours,
            "timeline": timeline,
            "property_profile": property_profile,
            "environmental_observation": (
                environmental_observation
            ),
        }

        result = await intelligence_graph.ainvoke(
            intelligence_state,
        )

        maintenance_records = state.get(
            "maintenance_records",
            [],
        )

        maintenance_recommendations = []

        if maintenance_intelligence is not None:
            maintenance_result = (
                await maintenance_intelligence.analyze(
                    subject_id=state["subject_id"],
                    home_id=state["home_id"],
                    timeline=timeline,
                    maintenance_records=maintenance_records,
                    explicit_intents=explicit_intents,
                    property_profile=property_profile,
                    environmental_observation=(
                        environmental_observation
                    ),
                )
            )

            maintenance_recommendations = (
                maintenance_result.recommendations
            )

        return {
            "signals": result.get(
                "signals",
                [],
            ),
            "risk": result.get(
                "risk_assessment",
            ),
            "intent_score": result.get(
                "intent_score",
            ),
            "prediction": result.get(
                "prediction",
            ),
            "maintenance_recommendations": (
                maintenance_recommendations
            ),
        }

    async def handle_pest_referral(
        state: HomeAssistantState,
    ) -> dict:

        if pest_referral_handler is None:
            return {
                "pest_referral_message": None,
                "pest_referral_replace_response": False,
            }

        turn = await pest_referral_handler.advance(
            state=state,
        )

        updates: dict = {
            "pest_referral": turn.referral,
            "pest_referral_replace_response": (
                turn.replace_assistant_response
            ),
        }

        if turn.assistant_message is not None:
            updates["pest_referral_message"] = (
                turn.assistant_message
            )
        else:
            updates["pest_referral_message"] = None

        return updates

    async def decide_outreach(
        state: HomeAssistantState,
    ) -> dict:

        recommendations = state.get(
            "maintenance_recommendations",
            [],
        )

        if not recommendations:
            return {
                "outreach_decision": None,
            }

        policy = (
            outreach_policy
            if outreach_policy is not None
            else DefaultOutreachPolicy()
        )

        recommendation = recommendations[0]

        timeline = state.get("timeline", [])

        decision = policy.decide(
            recommendation,
            timeline,
        )

        return {
            "outreach_decision": decision,
        }

    async def execute_outreach(
            state: HomeAssistantState,
        ) -> dict:

            outreach_decision = state.get(
                "outreach_decision",
            )

            if outreach_decision is None:
                return {
                    "outreach_result": None,
                }

            if not outreach_decision.required:
                return {
                    "outreach_result": None,
                }

            if outreach is None:
                raise RuntimeError(
                    "Outreach capability is required "
                    "for an outreach decision."
                )

            recommendations = state.get(
                "maintenance_recommendations",
                [],
            )

            if not recommendations:
                return {
                    "outreach_result": None,
                }

            recommendation = recommendations[0]

            recipient = state.get(
                "metadata",
                {},
            ).get("email")

            if not recipient:
                raise ValueError(
                    "No email recipient available for outreach."
                )

            result = await outreach.reason(
                OutreachRequest(
                    recipient=recipient,
                    subject=(
                        f"HIOS Maintenance Alert: "
                        f"{recommendation.task}"
                    ),
                    message=(
                        f"HIOS Maintenance Alert\n\n"
                        f"Task: {recommendation.task}\n"
                        f"Reason: {recommendation.reason}\n"
                        f"Priority: {recommendation.priority}"
                    ),
                    channel=OutreachChannel.EMAIL,
                ),
                RuntimeContext(),
            )

            if (
                result.status == OutreachDeliveryStatus.SENT
                and event_publisher is not None
            ):
                await event_publisher.publish(
                    BaseEvent(
                        event_type="outreach",
                        event_name="maintenance_alert_sent",
                        state="sent",
                        description=(
                            f"Maintenance alert sent: "
                            f"{recommendation.task}"
                        ),
                        subject_id=state["subject_id"],
                        resource_id=recommendation.task,
                        resource_type="maintenance",
                    )
                )

            return {
                "outreach_result": result,
            }


    return {
        "assemble_context": assemble_context,
        "append_user_message": append_user_message,
        "diagnose_image": diagnose_image,
        "route_interaction": route_interaction,
        "understand_interaction": understand_interaction,
        "intelligence": intelligence,
        "handle_pest_referral": handle_pest_referral,
        "decide_outreach": decide_outreach,
        "execute_outreach": execute_outreach,
        "dispatch_domain": dispatch_domain,
        "build_response": build_response,
    }