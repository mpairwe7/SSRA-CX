"""Mask personal names where a message introduces or names a person, in English, Arabic and Juba Arabic.

No list or model knows every South Sudanese name, so this reads the words around a name. It masks

1. what follows a clear introduction, such as "my name is", "اسمي" or "isim tayi",
2. what follows "I am", "this is", "أنا" or "ana", if it is written as a name or is a known first name,
3. two or more words in a row that start with a known first name and look like names.

A name that nothing introduces, such as "ask Kiir about it", stays readable. Callers must not treat
the result as free of names.
"""

from __future__ import annotations

import re

NAME_MASK = "[REDACTED_NAME]"
_MAX_NAME_WORDS = 5

# Common first names in South Sudan and its neighbours. They only support the rules above.
_FIRST_NAMES = frozenset(
    "abdallah abdul abdulaziz abdulla abdullah abdulrahman abraham abu abyei achai achiek achuil acuil adak adau adeng adit agany "
    "agot aguek akec akec akeer akuch akuei alek alier alex alexander alice alison aleu amer amir amira amou amuor andrew angelina angelo "
    "anthony anyieth apuk arop aroyo asha aurelio awad awan awien awino ayom ayuen bak barnaba beatrice becky benjamin benson betty bior "
    "biar biel bona both brian bul buom caroline catherine chan charity chuol clara cosmas cyer dak daku dau dictor diana dominic dorothy "
    "duany dut edward elijah elias elia emily enock esther eunice eva evelyn faiza farida faith festo florence francis franco fred "
    "gabriel garang gatdet gatkuoth gatwich geng george gideon gisma gloria gordon hakim halimo hanan hannah harriet henry hope hussein "
    "ismail ivan ismaila jackline janet jemma jennifer jenty jeremiah jessica joan joel jonathan jongkuch joshua juan judith julia julius "
    "justin kai kamal karim kasim kelei kenneth kerubino khadija khamisa koang kon kong kuach kueth kur kuot kwaje kwong lam latio laku "
    "lazarus leila lilian lino lily linda lisok loboi lodu lol loice losike louis lucia lucy luka luke lupai machar machiek mabior mabor "
    "madit magdalena makur mading malek malith malong mangar manal manasseh manase marko margaret mark marol marona mathiang matthew "
    "maluk mayar mayardit mercy mike miriam morris moses mou mubarak mulla musa nadia nancy naomi natalina nelson nhial nora nyagai nyakor "
    "nyakuma nyamal nyanath nyankiir nyawal nyayiel nyibol nyiel nyuon odongo oliver ojok okello okot olweny opio otieno pal pamela "
    "panchol pascal patrick paulino peninah philister priscilla puot rachel racheal rahma ramadan rashid rebeka reuben rita robinson "
    "ronald rose ruth sabri sadia said saida salva salwa sam samira samson santo sara scopas scovia sebit selina selwa severino sharon "
    "silas silvia sila simaya solomon sophia stanley sunday suzan sylvia tabitha tartisio teresa thiik thiong tito tong valentino "
    "victor victoria vincent viola wal walid wek wilson winnie wol yaak yai yassir yien yol yunis zakaria zainab zeinab "
    "abeba abuk achan achieng achol adam adhieu adut agnes ahmed aisha ajak ajok akech akol akot akuol ali alfred "
    "amal amina amna anna apiu atem athieng awut ayak ayen ayuel aziz bakhita bashir bol bosco celina "
    "charles chol christine cicilia clement daniel david deng dhieu ding duku duop elizabeth emmanuel fatima fatuma "
    "gai garang gatluak gatwech george gift grace habiba halima hamid hassan hawa hellen ibrahim idris isaac jackson "
    "jacob jada james jane jimma john jok joseph josephine joyce juma keji kenyi khalid khamis kiden kuol ladu lado "
    "lasu lemi lino loku lokule loro lual lubang magok majok makuei malek malual manyok mariam marial martha mary "
    "mawien mayen mayom michael modi mogga mohamed mohammed monica musa mustafa nakato nakimuli night njeri nyabol "
    "nyadeng nyakim nyakuoth nyandeng nyaruach omar onyango osman othman paul peter philip pitia poni rebecca reath "
    "richard riek robert rose salah saleh samuel santino sarah simon stella stephen susan taban tereza thomas thon "
    "tombe tut wani wanjiru william wurube yar yohannes yoanes yousif yusuf zahra "
    "عبد عبدو عبدالباقي عبدالكريم عبدالحميد عبدالوهاب عبدالمجيد عبدالمنعم الهادي المهدي الصادق الامين امل امنه اسماء اسمهان انور ايمان "
    "بابكر بخيت بدر بدرالدين بلال بهاء تاج تاجالدين جابر جعفر جلال جمال حاتم حسام حمد حمدان حمزه حنان حياه خلف داود ربيع رجاء رشا رشيد "
    "رمضان ريم زكريا زهراء زهره سامي سامر سليمان سمير سميره سيف شريف شيماء صديق صلاح ضياء طاهر طلال عادل عاصم عباس عفاف علاء عماد عواطف "
    "عوض فاروق فيصل قاسم كمال لبني ماجد مامون مبارك مجذوب مدثر مرتضي مروه مزمل معاويه مكي منصور مها مهند ميسون نادر نادين ناصر نبيل نجوي "
    "نزار نصر نعيم نوال هاجر هاله هيثم وائل وفاء يعقوب يونس ازهري اكرم اشرف "
    "اتيم اجاك اجوك اروب اكوت اكوي الير الور اوين بول بيور تعبان توت تونق جاتلواك جاتكوث جادا جون جورج جوليا جوزفين خميسه ربيكا رياك روبرت "
    "زكريا ستيفن سانتينو سارا سلفا سلفاكير شارلس فرانسيس فيكتور فيليب كون كوانق كير كيدن لوكا لوال لوكودو لويس ماجوك مارتا ماري مارك "
    "مبيور مشار مكواج مكير ميري نيال نيانديق نياندينق نيانكير هيلين يار يوهانس يوانس اليزابيث انجلينا اندرو انطوني بوني توماس صموئيل "
    "محمد احمد محمود مصطفي ابراهيم اسماعيل عثمان عمر علي حسن حسين خالد يوسف ياسر ادم موسي عيسي اسحق هارون ايوب "
    "عبدالله عبدالرحمن عبدالعزيز عبدالقادر الطيب بشير صالح طارق وليد وليم مصعب مجدي هاشم حامد خميس فاطمه مريم "
    "عائشه خديجه حليمه زينب اميره سعاد سلمي منى مني رحاب نجلاء سوزان تريزا هند هدى هدي سلوي ساره "
    "دينق دينج لادو واني ملوال مجوك اكيج اشول ابوك نيابول اكول قرنق شول كوال ميان ماثيانق مايكل جيمس جون بيتر "
    "سايمون جوزيف بول دانيال ديفيد صامويل نياجوك ادوت اقوك جادين كوكو بيتيا طمبي".split()
)
_NOT_NAMES = frozenset(
    # Words that end a name or show that none follows.
    "a about actually already also am an and any applied are as asking at away back be been being but by call called calling "
    "can cannot checking confused correct currently do doing for from getting glad going had happy has have having he her here "
    "his how i if in interested is issue it its just late looking me my need new no not of on or our out please ready "
    "registered requesting selling she so sorry still stuck sure that the their there they this to trying under unable "
    "unemployed urgent very waiting was we what when where which who why will with without working worried writing wrong yes you "
    "receipt receipts requests own personal legal shop sandals money tax clearance documents papers copy status file files "
    "sections section sec schedule chapter article articles part regulation regulations act title order personal pit bpt nsif wht "
    "هذا هذه دا ثاني تاني الاسره الجمعيه المنظمه الجمعيات الشخصي بعد قبل الزواج ملزم النيل القرار التعاونيه الراحل والدي والدتي امي ابي "
    "your request question problem spelled misspelled written missing "
    "accountant agent agro bakery bank boss business caretaker cashier citizen client company cooperative customer director "
    "driver employee employer farmer foreigner grocery hotel importer landlord lawyer limited lodge ltd manager merchant ngo "
    "nurse officer owner partner pensioner resident sir madam student supplier supplies taxpayer teacher tenant trader traders "
    "trading worker "
    "period tomorrow today later soon again before after during since until through via congo uganda kenya ethiopia eritrea "
    "egypt chad libya tanzania rwanda burundi somalia djibouti dubai china india turkey central republic kampala nairobi khartoum "
    "customs duty e-tax etax excise form income invoice nra paye portal refund return section ssra tax tcc tin vat "
    "juba wau malakal bor yei nimule torit yambio rumbek bentiu aweil kuajok africa sudan south sudanese kenyan ugandan "
    "ethiopian eritrean congolese nile jubek munuki gudele konyo monday tuesday wednesday thursday friday saturday "
    "january february march april may june july august september october november december "
    "في من الي علي عن مع و او لو ان انا انت هو هي نحن هل ما لا قد ثم بس لكن عشان عندي عندنا داير دايره عايز عايزه ابغي اريد "
    "ارجو احتاج دفعت غلط بخصوص صاحب صاحبه تاجر تاجره طالب طالبه موظف موظفه مواطن محاسب مدير حارس عامل سائق مزارع معلم "
    "مقيم اجنبي جديد جديده متاخر متاخره خايف مستعد الشركه شركه محل المحل النشاط التجاري التجاريه البطاقه الشهاده الحساب "
    "الجواز الايصال الضريبه الضرائب الجمارك الموظف المدير زول واحد واحده غيري حقي بتاعي بتاعتي المشكله الموضوع السلام عليكم "
    "وهو وهي وداير وعايز وصلت الشهر اللطفا لطفا سمحت سمحتو وين كيف متي شنو منو لسه حيجيب بدل قال جوبا واو بور ملكال ياي نمولي "
    "aju ayzu arifu fi le ma wa bas min ta to de huwo hiya indu indi indi gi bi al tani katib dafa tajir talib taban gafir "
    "muwazaf muwatin sahib zol mara jedid gal lakin shirika dukan biashara maktub galat kan kefin wen sunu nihna itakum "
    "nisi nisitu geyir ligo aba shtaki talab".split()
)
_WORD_RE = re.compile(r"[^\S\n]{0,3}([^\W\d_]+(?:['’\-][^\W\d_]+){0,2})\.?")
_ARABIC_FOLD = str.maketrans("أإآٱةى", "اااا" + "هي")
_ARABIC_RE = re.compile(r"[\u0621-\u064a]")

_CLEAR_CUE_RE = re.compile(
    r"(?i:\bmy\s{1,3}(?:full\s{1,3})?names?\s{1,3}(?:is|are)\b|\b(?:know|knows|known)\s{1,3}(?:me\s{1,3})?as\b"
    r"|\b(?:man|woman|officer|person|tenant|brother|sister|son|daughter|uncle|aunt|wife|husband|partner|he|she|who)"
    r"\s{1,3}(?:is\s{1,3})?(?:called|named)\b|(?<!trading )(?<!business )(?<!company )\bname[ \t]{0,3}:|\bin\s{1,3}the\s{1,3}name\s{1,3}of\b|\bundersigned\b"
    r"|\bregistered\s{1,3}owner[ \t]{0,3}:|\bfile\s{1,3}of\b|\b(?:mr|mrs|ms|dr|widow|madam|uncle|aunt)\b\.?)[ \t]{0,3}[:,/]?"
    r"|(?<!\w)(?:و|ف)?(?:اسمي|[إا]سمها?|باسم)(?!\w)(?:\s{1,3}(?:الكامل|الرباعي|[أا]خوي|[أا]ختي))?\s{0,3}[:/]?"
    r"|(?<!\w)الاسم\s{0,3}:|(?<!\w)(?:بال)?نياب[ةه]\s{1,3}عن(?!\w)|(?<!\w)(?:السيد[ةه]?|[أا]لأ?ستاذ[ةه]?|الأرمل[ةه])(?!\w)|(?<!\w)مقدم\s{1,3}الطلب\s{0,3}/"
    r"|(?<!\w)(?:بنادوني|معاكم|معك|يحدثكم)(?!\w)|الموقع\s{1,3}[أا]دناه|(?:المالك|صاحب)\s{1,3}المسجل\s{0,3}:"
    r"|(?i:\bisim\s{1,3}(?:kamil\s{1,3})?(?:tayi|to|ta)\b|\bgi\s{1,3}(?:nadi|arif)\s{1,3}ana(?:\s{1,3}be)?\b|\b(?:file|shakwa)\s{1,3}ta\b)\s{0,3}:?"
)
_WEAK_CUE_RE = re.compile(
    r"(?i:\bthis\s{1,3}is\b|\bcall\s{1,3}(?:me|her|him)\b|\bi\s{0,3}['’]?\s{0,3}a?m\b(?:\s{1,3}actually)?|\bmyself\b|\bit['’]?s\b|\b(?:regards|sincerely|thanks\s{1,3}a\s{1,3}lot|thank\s{1,3}you|thanks)\s{0,3},"
    r"|\bhelp\b|\bpartner\s{1,3}is\b|\b(?:my|our)\s{1,3}(?:son|daughter|brother|sister|uncle|aunt|wife|husband|partner|sister)\b\s{0,3},?"
    r"|\bana(?:\s{1,3}fi\s{1,3}asal)?\b|\b(?:akuu|okti|sahib|jahal|amu|mama|baba)\s{1,3}tayi\b|\bmin\b)"
    r"|(?<!\w)(?:و|ف)?(?:ال|بال|لل|ب|ل|ك)?(?:معامل[ةه]|ملف)(?!\w)|(?<!\w)(?:و|ف)?(?:[أا]نا(?:\s{1,3}بالأصح)?|دي|ده|تحياتي\s{0,3}،?|شركاء\s{0,3}،?|[أا]خوي|[أا]ختي|ولدي|بنتي|خالي|عمي|حاج)(?!\w)"
)


# "I am both employed and self-employed" and "it's sunday" hold no name.
_ALSO_ORDINARY_WORDS = frozenset({"both", "charity", "gift", "sunday"})


def _fold(word: str) -> str:
    return word.translate(_ARABIC_FOLD).lower()


def _name_words(text: str, start: int, *, is_introduced: bool) -> int:
    """Return where the name that begins at *start* ends, or *start* when no name begins there."""
    end = start
    for index in range(_MAX_NAME_WORDS):
        match = _WORD_RE.match(text, end)
        if match is None:
            break
        word = match[1]
        folded = _fold(word)
        is_known = folded in _FIRST_NAMES
        is_arabic = _ARABIC_RE.search(word) is not None
        # Arabic writes "and" as a letter joined to the next word.
        is_joined = is_arabic and folded[0] in "وف" and folded[1:] in _NOT_NAMES
        if not is_known and (folded in _NOT_NAMES or is_joined or len(folded) < 2):
            break
        # "I AM OPENING A SHOP": a word in capitals only says nothing.
        looks_like_a_name = is_known or (word[0].isupper() and not word.isupper())
        if index == 0 and not (is_introduced or looks_like_a_name):
            break
        if index == 0 and not is_introduced and word in _ALSO_ORDINARY_WORDS:
            following = _WORD_RE.match(text, match.end())
            if following is None or _fold(following[1]) not in _FIRST_NAMES:
                break
        if index > 1 and not looks_like_a_name:
            break
        end = match.end(1)
    return end


def _starts_with_two_known_names(text: str, match: re.Match[str]) -> bool:
    following = _WORD_RE.match(text, match.end())
    if following is None or not text[match.end() : following.start(1)].strip(" ") == "":
        return False
    second = following[1]
    if _fold(second) in _NOT_NAMES:
        return False
    return _fold(second) in _FIRST_NAMES or (match[0][0].isupper() and second[0].isupper())


_SPACE_RUN_RE = re.compile(r"[^\S\n]{2,}")
_ANY_WORD_RE = re.compile(r"(?<!\w)[^\W\d_]+(?:['’\-][^\W\d_]+){0,2}(?!\w)")


def mask_names(text: str) -> str:
    """Replace the names that *text* introduces with a mask. Runs of spaces become one space."""
    # The patterns allow few spaces in a row, which keeps them fast. So shorten longer runs first.
    text = _SPACE_RUN_RE.sub(" ", text)
    spans: list[tuple[int, int]] = []
    for cue, is_introduced in ((_CLEAR_CUE_RE, True), (_WEAK_CUE_RE, False)):
        for match in cue.finditer(text):
            end = _name_words(text, match.end(), is_introduced=is_introduced)
            if end > match.end():
                spans.append((match.end(), end))
    for match in _ANY_WORD_RE.finditer(text):
        if _fold(match[0]) in _FIRST_NAMES and _starts_with_two_known_names(text, match):
            spans.append((match.start(), _name_words(text, match.start(), is_introduced=False)))
    if not spans:
        return text
    out: list[str] = []
    position = 0
    for start, end in sorted(spans):
        if end <= position:
            continue
        start = max(start, position)
        lead = len(text[start:end]) - len(text[start:end].lstrip())
        out.append(text[position : start + lead])
        if not out or not out[-1].endswith(NAME_MASK):
            out.append(NAME_MASK)
        position = end
    out.append(text[position:])
    return "".join(out)
