import re

_AFFIRMATIVE = {
    "yes",
    "y",
    "yeah",
    "yep",
    "sure",
    "ok",
    "okay",
    "agree",
    "i agree",
    "please do",
    "go ahead",
    "sounds good",
}

_NEGATIVE = {
    "no",
    "n",
    "nope",
    "don't",
    "do not",
    "not now",
    "decline",
    "cancel",
}

_SUBMIT_CONFIRM = {
    "confirm submit",
    "yes submit",
    "submit",
    "send it",
    "go ahead and submit",
    "i confirm",
    "confirmed",
}

_EMAIL = re.compile(
    r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}",
)

_PHONE = re.compile(
    r"(?:\+?\d{1,3}[\s-]?)?(?:\(?\d{2,4}\)?[\s-]?)?\d{3,4}[\s-]?\d{3,4}",
)


def _normalize(text: str) -> str:
    return " ".join(text.strip().lower().split())


_AGREEMENT = re.compile(
    r"\b(?:yes|yeah|yep|yup|ya|sure|ok|okay|alright|agree[ds]?|"
    r"proceed|absolutely|definitely|certainly|fine)\b"
    r"|\bgo ahead\b"
    r"|\bdo it\b"
    r"|\blet'?s\b"
    r"|\bof course\b"
    r"|\bwhy not\b"
    r"|\bi'?m in\b"
    r"|\bgo for it\b"
    r"|\bsounds good\b"
    r"|\bthat works\b"
    r"|\bworks for me\b"
    r"|\bplease do\b",
    re.IGNORECASE,
)

_PEST_SIGN = re.compile(
    r"\b(?:droppings|scratch(?:ing)?|odor|odour|gnaw(?:ing)?|"
    r"sighting|nest(?:ing)?|ants|roaches|cockroach|bedbugs|"
    r"fleas|termites|wasps|spiders|ticks|silverfish)\b",
    re.IGNORECASE,
)

_REFUSAL = re.compile(
    r"\b(?:no|nope|nah|decline|cancel|don't|dont)\b"
    r"|\bdo not\b|\bnot now\b|\bnot yet\b|\bno thanks\b",
    re.IGNORECASE,
)


def _plain(message: str) -> str:
    return _normalize(message).strip(" .!?,")


def is_negative(message: str) -> bool:
    text = _plain(message)
    if not text:
        return False
    if text in _NEGATIVE or text.startswith("no ") or text == "no":
        return True
    return len(text.split()) <= 6 and _REFUSAL.search(text) is not None


def is_affirmative(message: str) -> bool:
    """True when the reply is a go-ahead, in whatever short wording."""

    text = _plain(message)
    if not text or is_negative(message):
        return False
    if _AGREEMENT.search(text) is None:
        return False
    if len(text.split()) <= 3:
        return True
    if _NEGATION.search(text) and not _CONTRAST_SPLIT.search(text):
        return False
    return True


def is_bare_affirmative(message: str) -> bool:
    """True when the reply agrees and does not add a new pest report."""

    text = _plain(message)
    if not is_affirmative(text):
        return False
    if _PEST_SIGN.search(text):
        return False
    return len(text.split()) <= 8


_CONTRAST_SPLIT = re.compile(
    r"\s+\b(?:but|however|except|although)\b\s+",
    re.IGNORECASE,
)

_NEGATION = re.compile(
    r"\b(?:no|nope|nah|none|nothing|neither|never|not|"
    r"don't|dont|didn't|didnt|doesn't|doesnt|"
    r"haven't|havent|hasn't|hasnt|cannot|can't|cant|without)\b"
    r"|\bdo not\b|\bdid not\b|\bdoes not\b|\bhave not\b|\bhas not\b",
    re.IGNORECASE,
)


def without_denied_signs(text: str) -> str:
    """Remove clauses that deny signs, whatever words were used.

    A lead denial covers the whole list, so "I don't see scratching,
    odor, or gnawing" adds no signs. A contrast keeps the later part:
    "I don't smell anything but I see gnawing" keeps the gnawing.
    """

    kept: list[str] = []
    for line in text.splitlines():
        for piece in _CONTRAST_SPLIT.split(line):
            bits = [
                bit.strip(" .;")
                for bit in piece.split(",")
                if bit.strip(" .;")
            ]
            if not bits or _NEGATION.search(bits[0]):
                continue
            for bit in bits:
                if _NEGATION.search(bit):
                    continue
                kept.append(bit)
    return "\n".join(kept)


_REFERRAL_REQUEST = re.compile(
    r"\brefer(?:ral)?\b"
    r"|\b(?:send|get|need|want|book|schedule|arrange)\b.{0,48}\b"
    r"(?:expert|agent|inspector|technician|specialist|professional|"
    r"exterminator|inspection|inspect)\b"
    r"|\b(?:expert|agent|inspector|technician|specialist|professional|"
    r"exterminator)\b.{0,48}\b(?:inspect|inspection|treatment|come|visit)\b"
    r"|\b(?:inspect|inspection)\b.{0,48}\b"
    r"(?:expert|agent|inspector|technician|specialist|professional|"
    r"exterminator)\b"
    r"|\bpest control\b.{0,40}\b"
    r"(?:company|service|expert|agent|professional|person)\b"
    r"|\bsend\s+(?:someone|an?\s+"
    r"(?:agent|expert|technician|inspector|professional))\b",
    re.IGNORECASE | re.DOTALL,
)


def is_referral_request(message: str) -> bool:
    """True when the user asks to be sent to a pest professional."""

    text = _normalize(message)
    if not text:
        return False
    return _REFERRAL_REQUEST.search(text) is not None


def is_submit_confirmation(message: str) -> bool:
    normalized = _normalize(message)
    if normalized in _SUBMIT_CONFIRM:
        return True
    return "confirm" in normalized and "submit" in normalized


def extract_email(message: str) -> str | None:
    match = _EMAIL.search(message)
    if match is None:
        return None
    return match.group(0)


def extract_phone(message: str) -> str | None:
    match = _PHONE.search(message)
    if match is None:
        return None
    return match.group(0).strip()


_STREET_MARKERS = (
    "street",
    "st ",
    " road",
    " rd",
    " avenue",
    " ave",
    " lane",
    " drive",
    " dr",
)


def extract_address(message: str) -> str | None:
    normalized = _normalize(message)
    for prefix in (
        "service address:",
        "service address is ",
        "address:",
        "address is ",
        "address to ",
    ):
        if prefix in normalized:
            start = normalized.index(prefix) + len(prefix)
            fragment = message[start:].strip()
            if fragment:
                return fragment.split("\n", maxsplit=1)[0].strip()

    for line in message.splitlines():
        cleaned = _EMAIL.sub(" ", line)
        cleaned = _PHONE.sub(" ", cleaned)
        cleaned = " ".join(cleaned.split()).strip(" ,.-")
        if not cleaned:
            continue
        lowered = f" {cleaned.lower()} "
        if any(marker in lowered for marker in _STREET_MARKERS):
            return cleaned
    return None


def _contact_segments(message: str) -> list[str]:
    parts: list[str] = []
    for line in message.splitlines():
        line = line.strip()
        if not line:
            continue
        if "," in line:
            parts.extend(
                segment.strip()
                for segment in line.split(",")
                if segment.strip()
            )
        else:
            parts.append(line)
    return parts


def extract_name(message: str) -> str | None:
    normalized = _normalize(message)
    for prefix in (
        "my name is ",
        "name is ",
        "i am ",
        "i'm ",
    ):
        if normalized.startswith(prefix):
            value = message.strip()[len(prefix) :].strip()
            for stop in (".", ",", " email", " phone"):
                if stop in value.lower():
                    value = value.split(stop, maxsplit=1)[0].strip()
            return value or None
    if "@" not in message and not _PHONE.search(message):
        stripped = message.strip()
        if 2 <= len(stripped.split()) <= 5:
            return stripped

    
    if extract_email(message) or extract_phone(message):
        first_line = message.strip().split("\n", maxsplit=1)[0].strip()
        first_norm = _normalize(first_line)
        if (
            first_line
            and "@" not in first_line
            and not _PHONE.search(first_line)
            and not any(
                first_norm.startswith(label)
                for label in (
                    "email:",
                    "phone:",
                    "address:",
                    "full name:",
                    "name:",
                )
            )
        ):
            words = first_line.split()
            if 2 <= len(words) <= 5:
                return first_line

    for segment in _contact_segments(message):
        if extract_email(segment) or extract_phone(segment):
            continue
        segment_norm = _normalize(segment)
        if any(
            segment_norm.startswith(label)
            for label in (
                "email:",
                "phone:",
                "address:",
                "service address:",
                "full name:",
                "name:",
            )
        ):
            continue
        words = segment.split()
        if 2 <= len(words) <= 5:
            return segment

    return None


