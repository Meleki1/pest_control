"""Local end-to-end referral run. Does not submit a live lead."""

import asyncio

from hios.capabilities.assistant.graph.nodes import create_nodes
from hios.capabilities.assistant.models.assistant_domain import AssistantDomain
from hios.capabilities.assistant.models.interaction_routing import (
    InteractionRoutingResult,
)
from hios.capabilities.assistant.response.assistant_action_response_builder import (
    AssistantActionResponseBuilder,
)
from hios.capabilities.pest_control.referral.handler import (
    PestControlReferralHandler,
)
from hios.capabilities.pest_control.referral.message_parsing import (
    is_bare_affirmative,
)
from hios.capabilities.pest_control.referral.models import PestReferralPhase


class StubSubmitter:
    async def submit(self, request):
        return type(
            "Result",
            (),
            {"success": True, "detail": "stub"},
        )()


class ConversationRouter:
    async def route(self, request):
        return InteractionRoutingResult(
            domain=AssistantDomain.CONVERSATION,
            confidence=1.0,
            reason="chat",
        )


class EssayReply:
    async def generate(self, *, state):
        return (
            "ESSAY: I can refer you to an agent. "
            "Would you like me to proceed with that?"
        )


async def reply(nodes, state):
    result = await nodes["build_response"](state)
    referral = result.get("pest_referral")
    phase = referral.phase.value if referral is not None else "none"
    text = result["response"].message
    return phase, text, result


async def main() -> None:
    nodes = create_nodes(
        context_assembler=None,
        router=ConversationRouter(),
        hios=None,
        intelligence_graph=None,
        response_generation_service=EssayReply(),
        interaction_understanding_service=None,
        action_response_builder=AssistantActionResponseBuilder(),
        pest_referral_handler=PestControlReferralHandler(
            contact_url="https://example.com/contact",
            contact_form_submitter=StubSubmitter(),
        ),
    )

    print("=== POSITIVE WORDING ===")
    phrases = [
        "yes",
        "Yes",
        "yeah",
        "yep",
        "sure",
        "ok",
        "okay",
        "go ahead",
        "proceed",
        "ok, proceed",
        "yes please",
        "please do",
        "let's do it",
        "do it",
        "absolutely",
        "of course",
        "sounds good",
        "why not",
        "go for it",
        "alright",
        "I found droppings in my kitchen",
        "no",
        "not now",
    ]
    for phrase in phrases:
        print(f"  {phrase!r:40}  agree={is_bare_affirmative(phrase)}")

    print("\n=== PATH: refer me -> consent -> go ahead -> contact ===")
    history = [
        {"type": "human", "content": "I found droppings in my kitchen"},
        {
            "type": "ai",
            "content": (
                "Finding droppings in your kitchen, along with scratching "
                "noises, strongly suggests a rodent infestation. I can refer "
                "you to a pest control agent. Would you like me to proceed "
                "with that referral?"
            ),
        },
    ]
    phase, text, result = await reply(
        nodes,
        {
            "subject_id": "s1",
            "home_id": "h1",
            "message": "can you refer me to an agent for inspection?",
            "domain": AssistantDomain.CONVERSATION,
            "messages": history,
        },
    )
    print("TURN 1 USER: can you refer me to an agent for inspection?")
    print("PHASE:", phase)
    print(text)
    assert phase == PestReferralPhase.AWAITING_CONSENT.value
    assert "tap yes or no" in text.lower()
    assert "would you like me to proceed" not in text.lower()
    assert "ESSAY" not in text

    history.append(
        {
            "type": "human",
            "content": "can you refer me to an agent for inspection?",
        }
    )
    history.append({"type": "ai", "content": text})

    phase, text, result = await reply(
        nodes,
        {
            "subject_id": "s1",
            "home_id": "h1",
            "message": "go ahead",
            "domain": AssistantDomain.CONVERSATION,
            "messages": history,
            "pest_referral": result["pest_referral"],
        },
    )
    print("\nTURN 2 USER: go ahead")
    print("PHASE:", phase)
    print(text)
    assert phase == PestReferralPhase.AWAITING_CONTACT_DETAILS.value
    assert "full name" in text.lower()
    assert "would you like" not in text.lower()

    print("\n=== PATH: screenshot wording + proceed ===")
    phase, text, _ = await reply(
        nodes,
        {
            "subject_id": "s1",
            "home_id": "h1",
            "message": "proceed",
            "domain": AssistantDomain.CONVERSATION,
            "messages": [
                {"type": "human", "content": "I found droppings in my kitchen"},
                {
                    "type": "ai",
                    "content": (
                        "I can refer you to an agent for inspection and "
                        "further assistance. Would you like me to do that?"
                    ),
                },
            ],
        },
    )
    print("USER: proceed")
    print("PHASE:", phase)
    print(text)
    assert phase == PestReferralPhase.AWAITING_CONTACT_DETAILS.value
    assert "full name" in text.lower()

    print("\n=== PATH: expert wording ===")
    phase, text, _ = await reply(
        nodes,
        {
            "subject_id": "s1",
            "home_id": "h1",
            "message": "refer me to an expert for inspection?",
            "domain": AssistantDomain.CONVERSATION,
            "messages": [
                {"type": "human", "content": "I found droppings in my kitchen"},
            ],
        },
    )
    print("USER: refer me to an expert for inspection?")
    print("PHASE:", phase)
    print(text)
    assert phase == PestReferralPhase.AWAITING_CONSENT.value
    assert "tap yes or no" in text.lower()

    print("\nALL PATHS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
