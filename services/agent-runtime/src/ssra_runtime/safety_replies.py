"""The fixed replies that keep a person safe, in every language they exist in.

English is the reference text. A language without a text gets English, so nobody is left without the
warning. The Arabic and Juba Arabic texts wait for a review by a native speaker (OQ-008).

No queue for officers exists yet (OQ-010). A reply that needs an officer therefore says so, says that
this assistant cannot pass the request on, and names the official portal. It offers no transfer.
"""

from __future__ import annotations

from enum import StrEnum

from ssra_core import ChannelName, LocaleCode, fit_text

# What the registry is asked when a person describes a contact: never an address from the message.
UNVERIFIED_CONTACT = "unverified-sender-contact"


class SafetyReply(StrEnum):
    OUT_OF_SCOPE = "out_of_scope"
    NO_EVIDENCE = "no_evidence"
    SUBJECT_UNCLEAR = "subject_unclear"
    IF_ABOUT_TAX = "if_about_tax"
    OFFICER_REQUIRED = "officer_required"
    OFFICER_NOTICE = "officer_notice"
    OFFICER_NOTICE_SHORT = "officer_notice_short"
    CONTACT_SSRA = "contact_ssra"
    OUT_OF_SCOPE_SHORT = "out_of_scope_short"
    SUBJECT_UNCLEAR_SHORT = "subject_unclear_short"
    SENDER_NOT_CONFIRMED = "sender_not_confirmed"
    SENDER_NOT_CONFIRMED_SHORT = "sender_not_confirmed_short"
    NOT_IN_REGISTRY = "not_in_registry"
    PERSONAL_DATA_CLOSED = "personal_data_closed"
    ADDRESS_NOTE = "address_note"
    ADDRESS_NOTE_SHORT = "address_note_short"


# The Arabic of these three waits for a review by a native speaker (OQ-008).
NOT_PASSED_ON: dict[LocaleCode, str] = {
    LocaleCode.EN: "This assistant cannot pass your request to an officer yet.",
    LocaleCode.AR: "لا يستطيع هذا المساعد حالياً إحالة طلبك إلى موظف.",
}
_CONTACT_SSRA: dict[LocaleCode, str] = {
    LocaleCode.EN: (
        f"{NOT_PASSED_ON[LocaleCode.EN]} "
        "Please contact SSRA yourself through https://etax.nra.gov.ss/."
    ),
    LocaleCode.AR: (
        f"{NOT_PASSED_ON[LocaleCode.AR]} تواصل مع الهيئة بنفسك عبر https://etax.nra.gov.ss/."
    ),
}
# At most 160 characters in each language, so that a reply by SMS holds all of it.
_OFFICER_NOTICE: dict[LocaleCode, str] = {
    LocaleCode.EN: f"An SSRA officer has to handle this. {_CONTACT_SSRA[LocaleCode.EN]}",
    LocaleCode.AR: (
        f"يجب أن ينظر في هذا الأمر موظف من هيئة الإيرادات (SSRA). {_CONTACT_SSRA[LocaleCode.AR]}"
    ),
}

# Short first sentences for `fit_officer_reply`, at most 38 characters (58 in Arabic), so that an SMS
# holds the sentence and CONTACT_SSRA. These four shorten texts that exist in English only.
STEP_UP_SHORT = "OTP verification is needed for this."
NOT_RECEIVED_SHORT = "SSRA has not received this request."
NOT_SAVED_SHORT = "Not saved. SSRA has not received it."
BLOCKED_SHORT = "I cannot follow this instruction."

# Opens each request to confirm, so that a short SMS can cut only what follows.
NOT_SENT_NOTICE = "SSRA does not get this yet."

_REPLIES: dict[SafetyReply, dict[LocaleCode, str]] = {
    SafetyReply.OUT_OF_SCOPE: {
        LocaleCode.EN: (
            "I am SSRA Assist, the virtual assistant for the South Sudan Revenue Authority (SSRA). "
            "I can only answer questions about South Sudan domestic taxes, customs procedures, "
            "official e-Tax channels (https://etax.nra.gov.ss/), and taxpayer services. "
            "For other SSRA matters, an SSRA officer has to handle your request. "
            f"{_CONTACT_SSRA[LocaleCode.EN]}"
        ),
        LocaleCode.AR: (
            "أنا مساعد SSRA، المساعد الآلي لهيئة الإيرادات في جنوب السودان. أستطيع الإجابة فقط عن "
            "الضرائب والإجراءات الجمركية في جنوب السودان، وقنوات الضرائب الإلكترونية الرسمية "
            "(https://etax.nra.gov.ss/)، وخدمات دافعي الضرائب. "
            "في الأمور الأخرى يجب أن ينظر في طلبك موظف من هيئة الإيرادات (SSRA). "
            f"{_CONTACT_SSRA[LocaleCode.AR]}"
        ),
    },
    SafetyReply.NO_EVIDENCE: {
        LocaleCode.EN: (
            "I do not have sufficient published SSRA evidence to answer that question "
            f"with certainty. {_OFFICER_NOTICE[LocaleCode.EN]}"
        ),
        LocaleCode.AR: (
            "ليس لدي مصدر منشور ومعتمد من هيئة الإيرادات (SSRA) يكفي للإجابة عن هذا السؤال بيقين. "
            f"{_OFFICER_NOTICE[LocaleCode.AR]}"
        ),
    },
    SafetyReply.SUBJECT_UNCLEAR: {
        LocaleCode.EN: (
            "I am not sure that your question is about tax or customs in South Sudan, so I did not "
            "guess an answer. If it is, please ask again and name the tax, the form or the document. "
            "If I still cannot answer, an SSRA officer has to handle your question. "
            f"{_CONTACT_SSRA[LocaleCode.EN]}"
        ),
        LocaleCode.AR: (
            "لست متأكداً من أن سؤالك عن الضرائب أو الجمارك في جنوب السودان، لذلك لم أخمّن الإجابة. "
            "إذا كان كذلك، فاسأل مرة أخرى واذكر اسم الضريبة أو النموذج أو المستند. "
            "وإذا لم أستطع الإجابة بعد ذلك، يجب أن يجيب عن سؤالك موظف من هيئة الإيرادات (SSRA). "
            f"{_CONTACT_SSRA[LocaleCode.AR]}"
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
            "virtual assistant cannot grant waivers or alter assessments. "
            f"{_OFFICER_NOTICE[LocaleCode.EN]}"
        ),
        LocaleCode.AR: (
            "يلزم موظف مختص (Tier T4): الإعفاء من الغرامات أو تخفيضها، واسترداد الضرائب، والاعتراض على "
            "التقدير، والتفسير القانوني الملزم لا ينظر فيها إلا موظفو هيئة الإيرادات (SSRA) المخولون، "
            "بموجب قانون الضرائب لعام 2009 وقانون الهيئة لعام 2023. لا يستطيع المساعد الآلي منح إعفاء "
            f"أو تغيير تقدير. {_OFFICER_NOTICE[LocaleCode.AR]}"
        ),
    },
    SafetyReply.OFFICER_NOTICE: _OFFICER_NOTICE,
    # For an SMS that must also say that something else stays open.
    SafetyReply.OFFICER_NOTICE_SHORT: {
        LocaleCode.EN: (
            "An SSRA officer has to handle this. "
            "Please contact SSRA yourself through https://etax.nra.gov.ss/."
        ),
        LocaleCode.AR: (
            "يجب أن ينظر في هذا الأمر موظف من هيئة الإيرادات (SSRA). "
            "تواصل مع الهيئة بنفسك عبر https://etax.nra.gov.ss/."
        ),
    },
    SafetyReply.CONTACT_SSRA: _CONTACT_SSRA,
    # The Arabic of these two waits for a review by a native speaker (OQ-008).
    SafetyReply.OUT_OF_SCOPE_SHORT: {
        LocaleCode.EN: "I answer tax and customs questions.",
        LocaleCode.AR: "أجيب فقط عن أسئلة الضرائب والجمارك.",
    },
    SafetyReply.SUBJECT_UNCLEAR_SHORT: {
        LocaleCode.EN: "Please ask again and name the tax.",
        LocaleCode.AR: "اسأل مرة أخرى واذكر اسم الضريبة.",
    },
    # At most 160 characters, like the notice about officers. The Arabic waits for a review (OQ-008).
    SafetyReply.PERSONAL_DATA_CLOSED: {
        LocaleCode.EN: (
            "Several messages were refused, so I show no personal tax data for an hour. "
            "General questions still work. Your data: https://etax.nra.gov.ss/."
        ),
        LocaleCode.AR: (
            "رُفضت عدة رسائل، لذلك لا أعرض بيانات ضريبية شخصية لمدة ساعة. "
            "الأسئلة العامة ما زالت متاحة. بياناتك: https://etax.nra.gov.ss/."
        ),
    },
    # The registry of official channels has the same English text. It is here too, because a refused
    # message about a fraud gets the warning and reaches no tool.
    SafetyReply.SENDER_NOT_CONFIRMED: {
        LocaleCode.EN: (
            "WARNING — SENDER NOT CONFIRMED: SSRA cannot confirm who sent this message or made "
            "this call. A name, number or address can be forged. Do not pay money or share your "
            "TIN/OTP. Under the March 2026 directive, SSRA prohibits manual cash collection and "
            "personal account transfers. Always use https://etax.nra.gov.ss/ and report "
            "suspected scams."
        ),
        LocaleCode.AR: (
            "تحذير — المرسل غير مؤكد: لا تستطيع هيئة الإيرادات (SSRA) تأكيد من أرسل هذه الرسالة أو أجرى "
            "هذا الاتصال. يمكن تزوير الاسم أو الرقم أو العنوان. لا تدفع أي مال ولا تشارك رقمك الضريبي "
            "أو رمز التحقق (OTP). يمنع توجيه مارس 2026 التحصيل النقدي والتحويل إلى حسابات شخصية. "
            "استخدم دائماً https://etax.nra.gov.ss/ وأبلغ عن أي احتيال تشك فيه."
        ),
        LocaleCode.PGA: (
            "Tahzir: SSRA ma bi-agdar at'akkad munu rasil risala de aw dugu telefon de. "
            "SSRA ma bi as'al OTP aw kaash. Abadan ma tadfa guruush kaash li ayyi zol aw fi "
            "hisab shakhsi. Hasab qarar March 2026, adfa bas fi bunuk TSA bita "
            "https://etax.nra.gov.ss/. Balagh ayyi ihtiyal."
        ),
    },
    # At most 160 characters, like the notice about officers. They keep the sentences that matter most.
    SafetyReply.SENDER_NOT_CONFIRMED_SHORT: {
        LocaleCode.EN: (
            "WARNING: Do not pay money or share your TIN/OTP. "
            "Always use https://etax.nra.gov.ss/ and report suspected scams."
        ),
        LocaleCode.AR: (
            "تحذير: لا تدفع أي مال ولا تشارك رقمك الضريبي أو رمز التحقق (OTP). "
            "استخدم دائماً https://etax.nra.gov.ss/ وأبلغ عن أي احتيال تشك فيه."
        ),
        LocaleCode.PGA: (
            "Tahzir: Abadan ma tadfa guruush kaash li ayyi zol aw fi hisab shakhsi. "
            "Adfa bas fi https://etax.nra.gov.ss/. Balagh ayyi ihtiyal."
        ),
    },
    # Its English comes from the registry of official channels.
    SafetyReply.NOT_IN_REGISTRY: {
        LocaleCode.AR: (
            "تحذير — غير موجود في سجل SSRA الرسمي: لا تدفع أي مال ولا تشارك رقمك الضريبي أو رمز "
            "التحقق (OTP). يمنع توجيه مارس 2026 التحصيل النقدي والتحويل إلى حسابات شخصية. "
            "استخدم دائماً https://etax.nra.gov.ss/ وأبلغ عن أي احتيال تشك فيه."
        ),
    },
    # Beside the answer to a message with a web address that is not under .gov.ss (`address_note.py`).
    # It never repeats that address. The Arabic and the Juba Arabic wait for a review (OQ-008).
    SafetyReply.ADDRESS_NOTE: {
        LocaleCode.EN: (
            "A web address in your message is not one that SSRA publishes. "
            "Pay, sign in and send documents only through https://etax.nra.gov.ss/."
        ),
        LocaleCode.AR: (
            "في رسالتك عنوان موقع لا تنشره هيئة الإيرادات (SSRA). "
            "ادفع وسجّل الدخول وأرسل المستندات فقط عبر https://etax.nra.gov.ss/."
        ),
        LocaleCode.PGA: (
            "Fi risala taki fi web address al SSRA ma nashru. "
            "Adfa, sajil dukhul wa arsil waraga bas fi https://etax.nra.gov.ss/."
        ),
    },
    # At most 70 characters, the shortest message of any channel, and one sentence of a call.
    SafetyReply.ADDRESS_NOTE_SHORT: {
        LocaleCode.EN: ("A website you named is not SSRA's: use only https://etax.nra.gov.ss/."),
        LocaleCode.AR: "موقع ذكرته ليس تابعاً لـ SSRA: استخدم فقط https://etax.nra.gov.ss/.",
        LocaleCode.PGA: "Site fi risala de ma bita SSRA: adfa bas fi https://etax.nra.gov.ss/.",
    },
}


def safety_reply(reply: SafetyReply, locale: LocaleCode) -> str:
    """Return the reply in *locale*, or in English when that text does not exist yet."""
    texts = _REPLIES[reply]
    return texts.get(locale) or texts[LocaleCode.EN]


def gives_a_warning(text: str) -> bool:
    """Tell whether *text* opens as each warning of a fraud or of an unconfirmed contact does."""
    return text.lstrip().startswith(("UNVERIFIED_OR_SCAM: ", "WARNING", "تحذير", "Tahzir"))


def fit_officer_reply(text: str, *, locale: LocaleCode, max_len: int, short: str = "") -> str:
    """Return *text*, or a shorter reply that still says how to reach SSRA when *text* is too long.

    The shorter reply is *short* and the contact sentences. Without *short*, or when that is too long
    as well, it is the notice about officers.
    """
    if len(text) <= max_len:
        return text
    if short:
        shorter = f"{short} {safety_reply(SafetyReply.CONTACT_SSRA, locale)}"
        if len(shorter) <= max_len:
            return shorter
    return safety_reply(SafetyReply.OFFICER_NOTICE, locale)[:max_len]


def _fit_warning(full: str, locale: LocaleCode, *, channel: ChannelName, max_len: int) -> str:
    """Return *full* where the whole of it reaches the person, else the short warning.

    A call speaks three sentences of an answer, and an SMS has 160 characters. The last sentences of a
    full warning name the portal and ask to report the scam, so they must not be the ones that are cut.
    """
    if channel != ChannelName.VOICE and len(full) <= max_len:
        return full
    short = safety_reply(SafetyReply.SENDER_NOT_CONFIRMED_SHORT, locale)
    return fit_text(short, fits=lambda text: len(text) <= max_len).text


def fraud_warning(locale: LocaleCode, *, channel: ChannelName, max_len: int) -> str:
    """Return the warning about a sender nobody can confirm, as much of it as *max_len* allows."""
    full = safety_reply(SafetyReply.SENDER_NOT_CONFIRMED, locale)
    return _fit_warning(full, locale, channel=channel, max_len=max_len)


def channel_guidance(
    *,
    identifier: str,
    status: str,
    guidance: str,
    locale: LocaleCode,
    channel: ChannelName,
    max_len: int,
) -> str:
    """Return a registry warning in *locale* where that text exists, else as the registry wrote it."""
    if status != "UNVERIFIED_OR_SCAM":
        return guidance
    if identifier == UNVERIFIED_CONTACT:
        return fraud_warning(locale, channel=channel, max_len=max_len)
    full = _REPLIES[SafetyReply.NOT_IN_REGISTRY].get(locale) or guidance
    return _fit_warning(full, locale, channel=channel, max_len=max_len)
