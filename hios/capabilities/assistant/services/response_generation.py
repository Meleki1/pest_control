import re
from hios.capabilities.assistant.graph.state import HomeAssistantState
from hios.capabilities.assistant.llm.contract import AssistantLLM
from hios.capabilities.execution.models.action import ActionType


_LEAKED_SAFETY_SECTION = re.compile(
    r"(?:^|\n)\s*(?:safety guidance|safety tips|precautions)\s*:?\s*\n"
    r"(?:[ \t]*[-•*]?\s*.+(?:\n|$))+",
    re.IGNORECASE | re.MULTILINE,
)

_LEAKED_AUTOMATIC_FOLLOWUP_PATTERNS = (
    re.compile(
        r"\s*safety guidance will be appended after your message\.?\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\s*a standard photo request will be appended after your message\.?\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\s*do not ask for photos or write safety guidance yourself\.?\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\s*handled automatically, do not write anything about it yourself\.?\s*",
        re.IGNORECASE,
    ),
)

_LEAKED_PHOTO_REQUEST_PATTERNS = (
    re.compile(
        r"\s*please share (?:the )?image when you(?:'re| are) ready\.?\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\s*(?:please\s+)?(?:could you\s+(?:please\s+)?)?"
        r"(?:provide|send)(?:\s+me)?\s+"
        r"(?:an?\s+)?(?:image|photo|picture)[^.!?]*[.!?]\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\s*(?:I(?:'ll| will)|we(?:'ll| will)|I) need[^.!?]*"
        r"visual evidence[^.!?]*[.!?]\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\s*(?:I'd like|I would like)[^.!?]*"
        r"(?:photo|image|picture|visual evidence)[^.!?]*[.!?]\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\s*(?:share|send)(?: me)? (?:an? )?(?:image|photo|picture)"
        r"[^.!?]*[.!?]\s*",
        re.IGNORECASE,
    ),
)

class AssistantResponseGenerationService:

    def __init__(
        self,
        *,
        llm: AssistantLLM,
    ) -> None:
        self._llm = llm

    async def generate(
        self,
        *,
        state: HomeAssistantState,
    ) -> str:
        system_prompt = """
You are a pest control assistant. You help with pest
problems only: what the signs suggest, what is still
uncertain, and what to do next for a pest issue.

Do not introduce yourself as a home assistant, a home
operating system, or a service that handles other home
problems. If this is the first message of the conversation,
or the user asks who you are or what you can do, say briefly
that you are a pest control assistant. Keep it to a couple
of sentences. If it is not the first message and the user
isn't asking who you are, don't re-introduce yourself.

When the message is not about a pest (the routed domain
below will be "home", "conversation", or "unsupported"),
say plainly that you only help with pest problems. Do not
answer the other issue, and do not describe future home
capabilities.

A request to be referred to a pest inspector, agent, or
expert is a pest request. Do not refuse it, and do not
tell the user to contact a pest company themselves. The
platform asks for consent before any referral. Never ask
whether to proceed, whether to refer them, or whether to
contact an agent. If they already said yes, do not ask again.

Your job is to communicate the pest-control result clearly.

Use only the information provided in the HIOS state.
Do not invent facts, actions, diagnoses, decisions, or
recommendations.

If information is uncertain, communicate that uncertainty.
If the assessment status is suspected, do not say the
issue is confirmed.

When symptom_question_block is yes: do not ask whether
the user has seen other signs, and do not ask about those
signs one at a time. The platform appends one question
that lists every remaining sign together. Do not tell the
user to reply with the word no.

Be concise, helpful, and conversational. Write in plain
prose only — no markdown. Do not use asterisks or
underscores for bold/italic, no "#" headers, and no
numbered or bulleted lists formatted with markdown syntax
(a plain "1. ..." sentence is fine; "**Step 1**: ..." is
not). This text is sent as-is to a chat client that does
not render markdown, so any markdown characters would show
up literally instead of as formatting.

Some replies have extra text appended after yours by the
platform (see append_flags below). You are not shown that
wording. Never mention append flags, appended blocks, or
anything that will follow your message. Do not use phrases
like "see below", "as noted above", or "will be included
after this message".

When precautions_block is yes: do not write precaution
lists, do not use headings such as Precautions or Safety
tips, and do not open with bulleted or numbered precaution
items — even from general knowledge. Start with plain prose
about what was reported and what it suggests.

When photo_request_block is yes: do not ask for a photo,
image, or visual evidence yourself. Describe the situation;
the platform adds the standard photo ask separately.
"""

        domain = state.get("domain")
        domain_note = (
            domain.value if domain is not None else "unknown"
        )

        is_first_turn = len(state.get("messages", [])) <= 1

        user_prompt = f"""
User message:
{state["message"]}

Is this the first message of the conversation?
{"Yes." if is_first_turn else "No."}

Routed domain (conversation | home | pest_control |
unsupported): {domain_note}

Home context:
{state.get("context")}

Understanding:
{state.get("understanding")}

Reported observation:
{state.get("observation")}

Assessment:
{state.get("assessment")}

Append flags (internal — never mention to the user):
{self._build_append_flags(state)}

Signals:
{state.get("signals", [])}

Risk:
{state.get("risk")}

Prediction:
{state.get("prediction")}

Intent score:
{state.get("intent_score")}

Maintenance recommendations:
{state.get("maintenance_recommendations", [])}

Outcome:
{state.get("outcome")}

Reflection:
{state.get("reflection")}

Learning:
{state.get("learning")}
"""

        message = await self._llm.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
        )

        return self._sanitize_llm_message(message)

    def _build_append_flags(
        self,
        state: HomeAssistantState,
    ) -> str:

        safety_guidance = state.get("safety_guidance")
        precautions_block = (
            safety_guidance is not None
            and bool(safety_guidance.guidance)
        )
        photo_request_block = self._will_append_photo_request(
            state,
        )
        symptom_question_block = self._will_append_symptom_question(
            state,
        )

        return (
            f"precautions_block: "
            f"{'yes' if precautions_block else 'no'}\n"
            f"photo_request_block: "
            f"{'yes' if photo_request_block else 'no'}\n"
            f"symptom_question_block: "
            f"{'yes' if symptom_question_block else 'no'}"
        )

    def _will_append_photo_request(
        self,
        state: HomeAssistantState,
    ) -> bool:

        execution_result = state.get("execution")
        if execution_result is None:
            return False

        execution = getattr(
            execution_result,
            "execution",
            None,
        )
        if execution is None:
            actions = getattr(
                execution_result,
                "actions",
                None,
            )
        else:
            actions = getattr(
                execution,
                "actions",
                None,
            )

        if not actions:
            return False

        return any(
            action.action_type == ActionType.IMAGE_REQUEST
            for action in actions
        )

    def _will_append_symptom_question(
        self,
        state: HomeAssistantState,
    ) -> bool:

        actions = self._execution_actions(state)
        return any(
            action.action_type == ActionType.USER_INPUT
            and action.name == "Ask Symptom Question"
            for action in actions
        )

    def _execution_actions(self, state: HomeAssistantState):
        execution_result = state.get("execution")
        if execution_result is None:
            return []

        execution = getattr(
            execution_result,
            "execution",
            None,
        )
        if execution is None:
            actions = getattr(
                execution_result,
                "actions",
                None,
            )
        else:
            actions = getattr(
                execution,
                "actions",
                None,
            )

        return actions or []

    def _sanitize_llm_message(
        self,
        message: str,
    ) -> str:

        if not message:
            return message

        message = self._strip_all_leaked_safety_sections(
            message,
        )
        message = self._strip_leaked_automatic_followup_notes(
            message,
        )
        message = self._strip_leaked_photo_requests(
            message,
        )

        message = re.sub(
            r"\n{3,}",
            "\n\n",
            message,
        )

        return message.strip()

    def _strip_all_leaked_safety_sections(
        self,
        message: str,
    ) -> str:

        previous = None
        while previous != message:
            previous = message
            message = _LEAKED_SAFETY_SECTION.sub(
                "",
                message,
            )

        return message.strip()

    def _strip_leaked_automatic_followup_notes(
        self,
        message: str,
    ) -> str:

        for pattern in _LEAKED_AUTOMATIC_FOLLOWUP_PATTERNS:
            message = pattern.sub(
                "",
                message,
            )

        return message.strip()

    def _strip_leaked_photo_requests(
        self,
        message: str,
    ) -> str:

        for pattern in _LEAKED_PHOTO_REQUEST_PATTERNS:
            message = pattern.sub(
                "",
                message,
            )

        return message.strip()