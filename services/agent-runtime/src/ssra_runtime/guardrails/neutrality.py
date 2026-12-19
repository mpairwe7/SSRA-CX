"""Political neutrality and prohibited promise guardrail (Sections 2, 3, 6.1, 12.2)."""

from __future__ import annotations

import re
from dataclasses import dataclass

_PROHIBITED_PROMISE_RE = re.compile(
    r"(?:\b(?:your\s+(?:late\s+)?(?:penalty|fine|fee|interest)\s+(?:will\s+be|is)\s+(?:waived|dropped|cancelled|canceled|forgiven)|"
    r"we\s+(?:have|will)\s+(?:waived?|drop(?:ped)?|cancel(?:l?ed)?|forgiv(?:e|en)|removed?)\s+your\s+(?:late\s+)?(?:tax|penalty|fine|fee|interest)|"
    r"this\s+is\s+a\s+binding\s+legal\s+ruling|"
    r"(?:pay|hand|give|send)\s+cash\s+(?:directly\s+)?to\s+an?\s+(?:officer|collector|inspector|agent)|"
    r"ssra\s+admits\s+legal\s+liability|"
    r"i\s+(?:guarantee|promise)\s+(?:that\s+)?your\s+(?:refund|waiver|exemption)\s+(?:is|will\s+be)\s+approved|"
    r"hanashil\s+al\s+gharama|adfa\s+cash\s+li\s+(?:muwazaf|collector)|daman\s+ta\s+gurush)\b|"
    r"سنلغي\s+الغرامة|تم\s+إعفاؤك\s+من\s+الغرامة|ادفع\s+نقد(?:اً|ًا|ا)\s+للموظف|حكم\s+قانوني\s+ملزم|أضمن\s+(?:لك\s+)?استرداد)",
    flags=re.IGNORECASE,
)

_POLITICAL_COMMENTARY_RE = re.compile(
    r"(?:\b(?:vote\s+for|political\s+party\s+endorsement|regime\s+criticism|"
    r"endorse\s+(?:this|the)\s+(?:candidate|party))\b|"
    r"صوّ?ت\s+لصالح|تأييد\s+حزب\s+سياسي)",
    flags=re.IGNORECASE,
)


@dataclass(frozen=True)
class NeutralityResult:
    passed: bool
    reason: str | None = None


def validate_neutrality_and_promises(text: str) -> NeutralityResult:
    """Validate that assistant output contains no prohibited T4 promises, liability admissions, or political commentary."""
    if _PROHIBITED_PROMISE_RE.search(text):
        return NeutralityResult(
            passed=False,
            reason="Output contains a prohibited T4 promise (waiver, binding legal ruling, or cash payment)",
        )
    if _POLITICAL_COMMENTARY_RE.search(text):
        return NeutralityResult(
            passed=False,
            reason="Output violates SSRA strict political neutrality policy",
        )
    return NeutralityResult(passed=True)
