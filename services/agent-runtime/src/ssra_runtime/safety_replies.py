"""The fixed replies that keep a person safe, in every language they exist in.

English is the reference text. A language without a reviewed text gets English, so nobody is left
without the warning. The Arabic texts wait for a review by a native speaker (OQ-008).
"""

from __future__ import annotations

from enum import StrEnum

from ssra_core import LocaleCode

# What the registry is asked when a person describes a contact: never an address from the message.
UNVERIFIED_CONTACT = "unverified-sender-contact"


class SafetyReply(StrEnum):
    OUT_OF_SCOPE = "out_of_scope"
    NO_EVIDENCE = "no_evidence"
    SUBJECT_UNCLEAR = "subject_unclear"
    IF_ABOUT_TAX = "if_about_tax"
    OFFICER_REQUIRED = "officer_required"
    SENDER_NOT_CONFIRMED = "sender_not_confirmed"
    NOT_IN_REGISTRY = "not_in_registry"


_REPLIES: dict[SafetyReply, dict[LocaleCode, str]] = {
    SafetyReply.OUT_OF_SCOPE: {
        LocaleCode.EN: (
            "I am SSRA Assist, the virtual assistant for the South Sudan Revenue Authority (SSRA). "
            "I can only answer questions about South Sudan domestic taxes, customs procedures, "
            "official e-Tax channels (https://etax.nra.gov.ss/), and taxpayer services. "
            "Would you like to speak with an SSRA officer?"
        ),
        LocaleCode.AR: (
            "أنا مساعد SSRA، المساعد الآلي لهيئة الإيرادات في جنوب السودان. أستطيع الإجابة فقط عن "
            "الضرائب والإجراءات الجمركية في جنوب السودان، وقنوات الضرائب الإلكترونية الرسمية "
            "(https://etax.nra.gov.ss/)، وخدمات دافعي الضرائب. هل تريد التحدث مع موظف من الهيئة؟"
        ),
    },
    SafetyReply.NO_EVIDENCE: {
        LocaleCode.EN: (
            "I do not have sufficient published SSRA evidence to answer that question "
            "with certainty. Would you like me to connect you with an SSRA officer?"
        ),
        LocaleCode.AR: (
            "ليس لدي مصدر منشور ومعتمد من هيئة الإيرادات (SSRA) يكفي للإجابة عن هذا السؤال بيقين. "
            "هل تريد أن أوصلك بموظف من الهيئة؟"
        ),
    },
    SafetyReply.SUBJECT_UNCLEAR: {
        LocaleCode.EN: (
            "I am not sure that your question is about tax or customs in South Sudan, so I did not "
            "guess an answer. If it is, please ask again and name the tax, the form or the document. "
            "Would you like me to connect you with an SSRA officer?"
        ),
        LocaleCode.AR: (
            "لست متأكداً من أن سؤالك عن الضرائب أو الجمارك في جنوب السودان، لذلك لم أخمّن الإجابة. "
            "إذا كان كذلك، فاسأل مرة أخرى واذكر اسم الضريبة أو النموذج أو المستند. "
            "هل تريد أن أوصلك بموظف من هيئة الإيرادات (SSRA)؟"
        ),
    },
    SafetyReply.IF_ABOUT_TAX: {
        LocaleCode.EN: "If your question is about tax or customs in South Sudan: ",
        LocaleCode.AR: "إذا كان سؤالك عن الضرائب أو الجمارك في جنوب السودان: ",
    },
    SafetyReply.OFFICER_REQUIRED: {
        LocaleCode.EN: (
            "Human Officer Required (Tier T4): Penalty waivers, remissions, tax refunds, "
            "assessment disputes, and binding legal interpretations can only be reviewed by "
            "authorised SSRA officers under the Taxation Act 2009 and SSRA Act 2023. The "
            "virtual assistant cannot grant waivers or alter assessments. I am routing your "
            "request to an SSRA Domestic Tax Officer."
        ),
        LocaleCode.AR: (
            "يلزم موظف مختص (Tier T4): الإعفاء من الغرامات أو تخفيضها، واسترداد الضرائب، والاعتراض على "
            "التقدير، والتفسير القانوني الملزم لا ينظر فيها إلا موظفو هيئة الإيرادات (SSRA) المخولون، "
            "بموجب قانون الضرائب لعام 2009 وقانون الهيئة لعام 2023. لا يستطيع المساعد الآلي منح إعفاء "
            "أو تغيير تقدير. سأحيل طلبك إلى موظف الضرائب المحلية في الهيئة."
        ),
    },
    # English for these two comes from the official-channels registry.
    SafetyReply.SENDER_NOT_CONFIRMED: {
        LocaleCode.AR: (
            "تحذير — المرسل غير مؤكد: لا تستطيع هيئة الإيرادات (SSRA) تأكيد من أرسل هذه الرسالة أو أجرى "
            "هذا الاتصال. يمكن تزوير الاسم أو الرقم أو العنوان. لا تدفع أي مال ولا تشارك رقمك الضريبي "
            "أو رمز التحقق (OTP). يمنع توجيه مارس 2026 التحصيل النقدي والتحويل إلى حسابات شخصية. "
            "استخدم دائماً https://etax.nra.gov.ss/ وأبلغ عن أي احتيال تشك فيه."
        ),
    },
    SafetyReply.NOT_IN_REGISTRY: {
        LocaleCode.AR: (
            "تحذير — غير موجود في سجل SSRA الرسمي: لا تدفع أي مال ولا تشارك رقمك الضريبي أو رمز "
            "التحقق (OTP). يمنع توجيه مارس 2026 التحصيل النقدي والتحويل إلى حسابات شخصية. "
            "استخدم دائماً https://etax.nra.gov.ss/ وأبلغ عن أي احتيال تشك فيه."
        ),
    },
}


def safety_reply(reply: SafetyReply, locale: LocaleCode) -> str:
    """Return the reply in *locale*, or in English when that text does not exist yet."""
    texts = _REPLIES[reply]
    return texts.get(locale) or texts[LocaleCode.EN]


def channel_guidance(*, identifier: str, status: str, guidance: str, locale: LocaleCode) -> str:
    """Return a registry warning in *locale* where that text exists, else as the registry wrote it."""
    if status != "UNVERIFIED_OR_SCAM":
        return guidance
    warning = (
        SafetyReply.SENDER_NOT_CONFIRMED
        if identifier == UNVERIFIED_CONTACT
        else SafetyReply.NOT_IN_REGISTRY
    )
    return _REPLIES[warning].get(locale) or guidance
