from __future__ import annotations
import re
import webbrowser
from dataclasses import dataclass

from hios.capabilities.assistant.graph.state import HomeAssistantState
from hios.capabilities.consent.consent_workflow import ConsentWorkflow
from hios.capabilities.consent.models.consent import ConsentPurpose
from hios.capabilities.pest_control.models.assessment import PestAssessment
from hios.capabilities.understanding.models.hypothesis import HypothesisStatus
from hios.capabilities.pest_control.referral.contact_form_submitter import (
    PestControlContactFormSubmitter,
)
from hios.capabilities.pest_control.referral.message_parsing import (
    extract_address,
    extract_email,
    extract_name,
    extract_phone,
    is_affirmative,
    is_bare_affirmative,
    is_negative,
    is_referral_request,
    is_submit_confirmation,
)
from hios.capabilities.pest_control.referral.models import (
    PestControlClientContact,
    PestControlContactSubmissionRequest,
    PestControlReferralState,
    PestReferralPhase,
)
from hios.capabilities.risk.models.risk_score import RiskLevel


@dataclass
class PestControlReferralTurnResult:
    referral: PestControlReferralState
    assistant_message: str | None = None
    replace_assistant_response: bool = False


class PestControlReferralHandler:

    def __init__(
        self,
        *,
        contact_url: str,
        contact_form_submitter: PestControlContactFormSubmitter,
        consent_workflow: ConsentWorkflow | None = None,
    ) -> None:
        self._contact_url = contact_url
        self._submitter = contact_form_submitter
        self._consent_workflow = consent_workflow

    async def advance(
        self,
        *,
        state: HomeAssistantState,
    ) -> PestControlReferralTurnResult:
        referral = _current_referral(state)
        assessment = state.get("assessment")

        if referral.phase in {
            PestReferralPhase.SUBMITTED,
            PestReferralPhase.DECLINED,
        }:
            return PestControlReferralTurnResult(
                referral=referral,
            )

        if referral.phase == PestReferralPhase.INACTIVE:
            message = state.get("message", "")
            asked_for_referral = is_referral_request(message)
            agreed_to_offer = (
                is_bare_affirmative(message)
                and _thread_mentions_referral(state)
            )
            confirmed = _issue_is_confirmed(assessment)
            if not (
                confirmed or asked_for_referral or agreed_to_offer
            ):
                return PestControlReferralTurnResult(
                    referral=referral,
                )
            referral = _start_referral(
                referral,
                assessment=assessment,
                state=state,
            )
            if agreed_to_offer:
                referral = referral.model_copy(
                    update={
                        "consent_granted": True,
                        "phase": (
                            PestReferralPhase.AWAITING_CONTACT_DETAILS
                        ),
                    },
                )
                return PestControlReferralTurnResult(
                    referral=referral,
                    assistant_message=_contact_details_prompt(
                        referral,
                    ),
                    replace_assistant_response=True,
                )
            return PestControlReferralTurnResult(
                referral=referral,
                assistant_message=_consent_prompt(
                    referral,
                    confirmed=confirmed,
                ),
                replace_assistant_response=True,
            )

        message = state.get("message", "")

        if referral.phase == PestReferralPhase.AWAITING_CONSENT:
            return await self._handle_consent(
                referral=referral,
                message=message,
                state=state,
            )

        if referral.phase == PestReferralPhase.AWAITING_CONTACT_DETAILS:
            return self._handle_contact_details(
                referral=referral,
                message=message,
            )

        if referral.phase == PestReferralPhase.AWAITING_SUBMIT_CONFIRMATION:
            return await self._handle_submit_confirmation(
                referral=referral,
                message=message,
                state=state,
            )

        return PestControlReferralTurnResult(
            referral=referral,
        )

    async def _handle_consent(
        self,
        *,
        referral: PestControlReferralState,
        message: str,
        state: HomeAssistantState,
    ) -> PestControlReferralTurnResult:
        if is_negative(message):
            referral = referral.model_copy(
                update={"phase": PestReferralPhase.DECLINED},
            )
            return PestControlReferralTurnResult(
                referral=referral,
                assistant_message=(
                    "Understood — I won't share your details with a "
                    "pest control partner. If you change your mind, "
                    "tell me and we can try again."
                ),
                replace_assistant_response=True,
            )

        if not is_affirmative(message):
            return PestControlReferralTurnResult(
                referral=referral,
                assistant_message=(
                    "Before I contact a pest control partner on your "
                    "behalf, I need your consent to share your name, "
                    "address, email, and phone, plus the problem we "
                    "confirmed and how urgent it is.\n\n"
                    "Tap Yes to agree, or No to decline."
                ),
                replace_assistant_response=True,
            )

        referral = referral.model_copy(
            update={
                "consent_granted": True,
                "phase": PestReferralPhase.AWAITING_CONTACT_DETAILS,
                "contact": referral.contact,
            },
        )

        return PestControlReferralTurnResult(
            referral=referral,
            assistant_message=_contact_details_prompt(referral),
            replace_assistant_response=True,
        )

    def _handle_contact_details(
        self,
        *,
        referral: PestControlReferralState,
        message: str,
    ) -> PestControlReferralTurnResult:
        contact = referral.contact
        contact_updates: dict[str, str] = {}

        name = extract_name(message)
        if name:
            contact_updates["full_name"] = name

        email = extract_email(message)
        if email:
            contact_updates["email"] = email

        phone = extract_phone(message)
        if phone:
            contact_updates["phone"] = phone

        address = extract_address(message)
        if address:
            contact_updates["address"] = address

        if contact_updates:
            contact = contact.model_copy(update=contact_updates)

        referral = referral.model_copy(update={"contact": contact})

        missing = _missing_contact_fields(contact)
        if missing:
            return PestControlReferralTurnResult(
                referral=referral,
                assistant_message=(
                    "Thanks — I still need: "
                    + ", ".join(missing)
                    + ".\n\n"
                    + _contact_details_prompt(referral)
                ),
                replace_assistant_response=True,
            )

        referral = referral.model_copy(
            update={
                "phase": PestReferralPhase.AWAITING_SUBMIT_CONFIRMATION,
            },
        )
        return PestControlReferralTurnResult(
            referral=referral,
            assistant_message=_submit_confirmation_prompt(referral),
            replace_assistant_response=True,
        )

    async def _handle_submit_confirmation(
        self,
        *,
        referral: PestControlReferralState,
        message: str,
        state: HomeAssistantState,
    ) -> PestControlReferralTurnResult:
        if not is_submit_confirmation(message):
            address = extract_address(message)
            if address:
                contact = referral.contact.model_copy(
                    update={"address": address},
                )
                referral = referral.model_copy(
                    update={"contact": contact},
                )
                return PestControlReferralTurnResult(
                    referral=referral,
                    assistant_message=(
                        "Updated the address.\n\n"
                        + _submit_confirmation_prompt(referral)
                    ),
                    replace_assistant_response=True,
                )
            return PestControlReferralTurnResult(
                referral=referral,
                assistant_message=(
                    "Please review the summary below. To send this to "
                    "the pest control partner, reply exactly: "
                    "CONFIRM SUBMIT\n\n"
                    + _submit_confirmation_prompt(referral)
                ),
                replace_assistant_response=True,
            )

        if self._consent_workflow is not None:
            await self._consent_workflow.grant(
                subject_id=state["subject_id"],
                purpose=ConsentPurpose.BUSINESS_SHARING,
            )

        contact = referral.contact
        assert contact.full_name
        assert contact.address
        assert contact.email
        assert contact.phone

        submission = await self._submitter.submit(
            PestControlContactSubmissionRequest(
                contact_url=self._contact_url,
                full_name=contact.full_name,
                address=contact.address,
                email=contact.email,
                phone=contact.phone,
                problem_description=referral.confirmed_problem,
                urgency=referral.urgency,
            ),
        )

        referral = referral.model_copy(
            update={
                "phase": PestReferralPhase.SUBMITTED,
                "submission_reference": submission.detail,
            },
        )

        if submission.success:
            assistant_message = (
                "Done — I've submitted your contact request to the "
                "pest control partner with the confirmed problem and "
                "urgency. They should follow up with you directly."
            )
        else:
            assistant_message = (
                "I couldn't complete the website submission: "
                f"{submission.detail}. "
                "Your details were not sent. You can try again later "
                "or contact the provider directly through the attached link."
            )

        return PestControlReferralTurnResult(
            referral=referral,
            assistant_message=assistant_message,
            replace_assistant_response=True,
        )


def _current_referral(
    state: HomeAssistantState,
) -> PestControlReferralState:
    existing = state.get("pest_referral")
    if existing is None:
        return PestControlReferralState()
    if isinstance(existing, PestControlReferralState):
        return existing
    if isinstance(existing, dict):
        return PestControlReferralState.model_validate(existing)
    return existing


def _issue_is_confirmed(
    assessment: PestAssessment | dict | None,
) -> bool:
    status = _assessment_field(assessment, "status")
    if status is None:
        return False
    value = status.value if hasattr(status, "value") else str(status)
    return value == HypothesisStatus.CONFIRMED.value


def _assessment_field(assessment, name: str, default=None):
    if assessment is None:
        return default
    if isinstance(assessment, dict):
        return assessment.get(name, default)
    return getattr(assessment, name, default)


_REFERRAL_OFFER = re.compile(
    r"would you like(?: me)? to (?:proceed|refer|do that|contact)"
    r"|getting in touch"
    r"|do you consent|tap yes or no"
    r"|refer you to",
    re.IGNORECASE,
)


def _message_kind(message: object) -> str:
    if isinstance(message, dict):
        kind = message.get("type") or message.get("role") or ""
        return str(kind).lower()
    return str(getattr(message, "type", "") or "").lower()


def _content_to_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                piece = block.get("text") or block.get("content") or ""
                if isinstance(piece, str) and piece.strip():
                    parts.append(piece)
        return "\n".join(parts)
    return ""


def _message_text(message: object) -> str:
    if isinstance(message, dict):
        content = message.get("content")
        if content is None and isinstance(message.get("data"), dict):
            content = message["data"].get("content")
        if content is None and isinstance(message.get("kwargs"), dict):
            content = message["kwargs"].get("content")
    else:
        content = getattr(message, "content", "")
    return _content_to_text(content)


def _observation_text(state: HomeAssistantState) -> str:
    prior = state.get("observation")
    if isinstance(prior, dict):
        description = prior.get("description")
    else:
        description = getattr(prior, "description", None)
    return description if isinstance(description, str) else ""


def _thread_mentions_referral(state: HomeAssistantState) -> bool:
    """True when this chat already asked for or offered a referral.

    A later "yes" is agreement. The saved observation counts too,
    because the chat history is sometimes missing from messages.
    """

    current = (state.get("message") or "").strip()
    texts = [
        _message_text(message).strip()
        for message in state.get("messages") or []
    ]
    observed = _observation_text(state).strip()
    if observed:
        texts.append(observed)
    for text in texts:
        if not text:
            continue
        if text == current and is_bare_affirmative(current):
            continue
        if is_referral_request(text) or _REFERRAL_OFFER.search(text):
            return True
    return False


def _assistant_offered_referral(
    state: HomeAssistantState,
) -> bool:
    """True when the conversation already offered a referral."""

    return _thread_mentions_referral(state)


def _problem_from_conversation(
    state: HomeAssistantState,
) -> str:
    lines: list[str] = []
    for message in state.get("messages") or []:
        if _message_kind(message) not in {"human", "user"}:
            continue
        text = _message_text(message).strip()
        if (
            not text
            or is_referral_request(text)
            or is_bare_affirmative(text)
        ):
            continue
        lines.append(text)
    if not lines:
        return "pest issue reported in this conversation"
    return "\n".join(lines[-3:])


def _start_referral(
    referral: PestControlReferralState,
    *,
    assessment: PestAssessment | dict | None,
    state: HomeAssistantState,
) -> PestControlReferralState:
    pest_type = _assessment_field(assessment, "pest_type") or ""
    explanation = _assessment_field(assessment, "explanation") or ""
    problem = explanation or pest_type
    if pest_type and pest_type not in problem:
        problem = f"{pest_type}: {problem}".strip()
    if not problem.strip():
        problem = _problem_from_conversation(state)

    return referral.model_copy(
        update={
            "issue_id": _assessment_field(assessment, "id"),
            "confirmed_problem": problem.strip(),
            "urgency": _derive_urgency(state, assessment),
            "phase": PestReferralPhase.AWAITING_CONSENT,
        },
    )


def _derive_urgency(
    state: HomeAssistantState,
    assessment: PestAssessment,
) -> str:
    severity = _assessment_field(assessment, "severity")
    if severity:
        return severity

    risk = state.get("risk")
    risks = None
    if isinstance(risk, dict):
        risks = risk.get("risks")
    elif risk is not None:
        risks = getattr(risk, "risks", None)
    if risks:
        levels = [
            entry.get("level") if isinstance(entry, dict) else entry.level
            for entry in risks
        ]
        if RiskLevel.HIGH in levels:
            return "high"
        if RiskLevel.MEDIUM in levels:
            return "medium"
    return "medium"


def _missing_contact_fields(
    contact: PestControlClientContact,
) -> list[str]:
    missing: list[str] = []
    if not contact.full_name:
        missing.append("full name")
    if not contact.address:
        missing.append("service address")
    if not contact.email:
        missing.append("email address")
    if not contact.phone:
        missing.append("phone number")
    return missing


def _consent_prompt(
    referral: PestControlReferralState,
    *,
    confirmed: bool = True,
) -> str:
    if confirmed:
        opening = "We've confirmed the issue"
    else:
        opening = "You asked me to refer this issue"
    return (
        opening
        + (
            f" ({referral.confirmed_problem})"
            if referral.confirmed_problem
            else ""
        )
        + ". I can reach out to a pest control partner through "
        "their contact form with your details, the "
        f"problem, and urgency ({referral.urgency}).\n\n"
        "Do you consent to me sharing your name, address, email, "
        "and phone for that purpose? Tap Yes or No below."
    )


def _contact_details_prompt(
    referral: PestControlReferralState,
) -> str:
    contact = referral.contact
    lines = [
        "Please send your full name, email, and phone number.",
    ]
    if contact.address:
        lines.append(
            f"I have this address on file: {contact.address}. "
            "Reply with a corrected address if needed."
        )
    else:
        lines.append("Include your service address as well.")
    return "\n".join(lines)


def _submit_confirmation_prompt(
    referral: PestControlReferralState,
) -> str:
    contact = referral.contact
    return (
        "Please confirm this summary before I submit it to the "
        "pest control partner:\n"
        f"Name: {contact.full_name}\n"
        f"Address: {contact.address}\n"
        f"Email: {contact.email}\n"
        f"Phone: {contact.phone}\n"
        f"Problem: {referral.confirmed_problem}\n"
        f"Urgency: {referral.urgency}\n\n"
        "Reply CONFIRM SUBMIT to send, or tell me what to change."
    )


