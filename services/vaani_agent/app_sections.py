"""Voice navigation: "take me to Insights" opens that part of the app and explains it.

Each section lists its sub-features with one short line on what each does, in
English, Kannada and Hindi. ``feature`` and ``subfeature`` names must match
``frontend/navigation.py`` FEATURE_SUBFEATURES, which the chat page uses to move
the screen (tool result ``data.ui_navigation``).
"""

from __future__ import annotations

import re

# section key -> (frontend feature, title shown in the top bar, aliases)
SECTIONS: dict[str, dict] = {
    "banking": {
        "feature": "Banking Information", "title": "Banking",
        "aliases": r"banking|home(?!\s*loan)|main page|dashboard|ಬ್ಯಾಂಕಿಂಗ್|ಹೋಮ್(?!\s*ಲೋನ್)|बैंकिंग|होम(?!\s*लोन)",
    },
    "insights": {
        "feature": "Financial Intelligence", "title": "Insights",
        "aliases": r"insights?|financial intelligence|analytics|ಇನ್‌?ಸೈಟ್ಸ್?|ಇನ್ಸೈಟ್|इनसाइट्स?|इन्साइट्स?",
    },
    "fraud_shield": {
        "feature": "Scam Detection", "title": "Fraud Shield",
        "aliases": r"fraud shield|fraud|scam detection|scam|security|ಫ್ರಾಡ್|ಸ್ಕ್ಯಾಮ್|फ्रॉड|स्कैम",
    },
    "support": {
        "feature": "Customer Support", "title": "Support",
        "aliases": r"support|help ?desk|customer care|ಸಪೋರ್ಟ್|सपोर्ट|हेल्प",
    },
    "open_account": {
        "feature": "Account Opening Assistant", "title": "Open an Account",
        "aliases": r"account opening|open an account (page|section|tab)",
    },
}

# sub-feature -> (section key, {language: what it does})
SUBFEATURES: dict[str, tuple[str, dict[str, str]]] = {
    "Overview": ("banking", {
        "en-IN": "your balance, this month's money in and out, budget split and recent transactions",
        "kn-IN": "ನಿಮ್ಮ balance, ಈ ತಿಂಗಳ ಆದಾಯ-ಖರ್ಚು, budget ಮತ್ತು ಇತ್ತೀಚಿನ transactions",
        "hi-IN": "आपका balance, इस महीने की आमदनी-खर्च, budget और हाल के transactions"}),
    "Accounts": ("banking", {
        "en-IN": "all your accounts with balances and statements",
        "kn-IN": "ನಿಮ್ಮ ಎಲ್ಲಾ accounts, balance ಮತ್ತು statements",
        "hi-IN": "आपके सभी accounts, balance और statements"}),
    "Transactions": ("banking", {
        "en-IN": "your full transaction history, with search and filters",
        "kn-IN": "ಪೂರ್ತಿ transaction history, search ಮತ್ತು filter ಜೊತೆ",
        "hi-IN": "पूरी transaction history, search और filter के साथ"}),
    "Cards": ("banking", {
        "en-IN": "your debit and credit cards, with freeze, block and usage controls",
        "kn-IN": "ನಿಮ್ಮ debit, credit cards; freeze, block ಮತ್ತು controls",
        "hi-IN": "आपके debit और credit cards; freeze, block और controls"}),
    "Loans": ("banking", {
        "en-IN": "your loans, EMIs and repayment schedule",
        "kn-IN": "ನಿಮ್ಮ loans, EMI ಮತ್ತು repayment schedule",
        "hi-IN": "आपके loans, EMI और repayment schedule"}),
    "Spending Analysis": ("insights", {
        "en-IN": "how much you spend and how it is trending",
        "kn-IN": "ನೀವು ಎಷ್ಟು ಖರ್ಚು ಮಾಡ್ತಿದ್ದೀರಿ ಮತ್ತು ಅದರ trend",
        "hi-IN": "आप कितना खर्च कर रहे हैं और उसका trend"}),
    "Category Analysis": ("insights", {
        "en-IN": "your spending split by category, like food, shopping and bills",
        "kn-IN": "food, shopping, bills ಹೀಗೆ category ಪ್ರಕಾರ ಖರ್ಚು",
        "hi-IN": "food, shopping, bills जैसी categories में खर्च"}),
    "Merchant Analysis": ("insights", {
        "en-IN": "where you spend the most, merchant by merchant",
        "kn-IN": "ಯಾವ merchant ಹತ್ರ ಜಾಸ್ತಿ ಖರ್ಚು ಆಗ್ತಿದೆ",
        "hi-IN": "किस merchant पर सबसे ज़्यादा खर्च हो रहा है"}),
    "Monthly Comparison": ("insights", {
        "en-IN": "this month compared with earlier months",
        "kn-IN": "ಈ ತಿಂಗಳನ್ನ ಹಿಂದಿನ ತಿಂಗಳುಗಳ ಜೊತೆ compare",
        "hi-IN": "इस महीने की तुलना पिछले महीनों से"}),
    "Budgets & Recommendations": ("insights", {
        "en-IN": "budget targets and tips to save more",
        "kn-IN": "budget targets ಮತ್ತು ಉಳಿತಾಯದ tips",
        "hi-IN": "budget targets और बचत के tips"}),
    "Message Analysis": ("fraud_shield", {
        "en-IN": "check a suspicious SMS, email or chat message, and pair your Android phone to check SMS automatically",
        "kn-IN": "ಅನುಮಾನದ SMS, email ಅಥವಾ chat check ಮಾಡಿ; Android phone pair ಮಾಡಿದ್ರೆ SMS ತಾನಾಗೇ check ಆಗುತ್ತೆ",
        "hi-IN": "संदिग्ध SMS, email या chat check करें; Android phone pair करने पर SMS अपने-आप check होंगे"}),
    "Call Analysis": ("fraud_shield", {
        "en-IN": "record a suspicious call and check it for scams",
        "kn-IN": "ಅನುಮಾನದ call record ಮಾಡಿ scam ಇದೆಯಾ check ಮಾಡಿ",
        "hi-IN": "संदिग्ध call record करके scam check करें"}),
    "Transaction Risk": ("fraud_shield", {
        "en-IN": "check whether a payment looks risky or fraudulent",
        "kn-IN": "ಒಂದು payment risky ಅಥವಾ fraud ಇದೆಯಾ check ಮಾಡಿ",
        "hi-IN": "कोई payment risky या fraud तो नहीं, यह check करें"}),
    "Investigations": ("fraud_shield", {
        "en-IN": "track your own fraud cases and their evidence",
        "kn-IN": "ನಿಮ್ಮ fraud cases ಮತ್ತು evidence track ಮಾಡಿ",
        "hi-IN": "अपने fraud cases और evidence track करें"}),
    "Analysis Reports": ("fraud_shield", {
        "en-IN": "the history of every scam check you have run",
        "kn-IN": "ನೀವು ಮಾಡಿದ ಎಲ್ಲಾ scam checks ನ history",
        "hi-IN": "आपके सभी scam checks की history"}),
    "Ask Support Assistant": ("support", {
        "en-IN": "ask any banking question and get help",
        "kn-IN": "ಯಾವುದೇ banking ಪ್ರಶ್ನೆ ಕೇಳಿ ಸಹಾಯ ಪಡೆಯಿರಿ",
        "hi-IN": "कोई भी banking सवाल पूछें और मदद लें"}),
    "Create Support Ticket": ("support", {
        "en-IN": "raise a complaint or service request",
        "kn-IN": "complaint ಅಥವಾ service request raise ಮಾಡಿ",
        "hi-IN": "complaint या service request raise करें"}),
    "Track Complaints": ("support", {
        "en-IN": "follow the status of your tickets",
        "kn-IN": "ನಿಮ್ಮ tickets ನ status ನೋಡಿ",
        "hi-IN": "अपने tickets का status देखें"}),
    "Resolution Assistance": ("support", {
        "en-IN": "step-by-step help to resolve an issue",
        "kn-IN": "issue solve ಮಾಡೋಕೆ step-by-step ಸಹಾಯ",
        "hi-IN": "issue सुलझाने में step-by-step मदद"}),
    "Open New Account": ("open_account", {
        "en-IN": "start a new savings, salary or current account",
        "kn-IN": "ಹೊಸ savings, salary ಅಥವಾ current account ಶುರು ಮಾಡಿ",
        "hi-IN": "नया savings, salary या current account शुरू करें"}),
    "KYC Documents": ("open_account", {
        "en-IN": "upload your ID and address proofs",
        "kn-IN": "ID ಮತ್ತು address proofs upload ಮಾಡಿ",
        "hi-IN": "ID और address proofs upload करें"}),
    "Review & Submit": ("open_account", {
        "en-IN": "check your application and submit it",
        "kn-IN": "application check ಮಾಡಿ submit ಮಾಡಿ",
        "hi-IN": "application check करके submit करें"}),
    "Track Applications": ("open_account", {
        "en-IN": "see the status of your applications",
        "kn-IN": "ನಿಮ್ಮ applications ನ status ನೋಡಿ",
        "hi-IN": "अपनी applications का status देखें"}),
}

_SUB_ALIASES = {
    "Overview": r"overview", "Accounts": r"accounts? page|my accounts", "Transactions": r"transactions? page",
    "Cards": r"cards? page", "Loans": r"loans? page", "Spending Analysis": r"spending analysis",
    "Category Analysis": r"category analysis", "Merchant Analysis": r"merchant analysis",
    "Monthly Comparison": r"monthly comparison", "Budgets & Recommendations": r"budgets?( (&|and) recommendations)?",
    "Message Analysis": r"message analysis|sms (check|analysis)", "Call Analysis": r"call analysis",
    "Transaction Risk": r"transaction risk", "Investigations": r"investigations?",
    "Analysis Reports": r"analysis reports?|scam reports?", "Ask Support Assistant": r"support assistant",
    "Create Support Ticket": r"create (a )?(support )?ticket", "Track Complaints": r"track complaints?",
    "Resolution Assistance": r"resolution assistance",
    "KYC Documents": r"kyc documents? (page|section|tab)", "Review & Submit": r"review (&|and) submit",
    "Track Applications": r"track applications?",
}

# "take me to", "go to", "navigate to", Kannada "...ಗೆ ಕರೆದುಕೊಂಡು ಹೋಗು / ಹೋಗು / ತೆರೆ", Hindi "... ले चलो / पर जाओ / खोलो".
_GO = re.compile(
    r"\b(take me|go|navigate|switch|move|bring me|jump)\s+(to|into|over to)\b|(?<!\bany\s)(?<!\ball\s)(?<!\bmy\s)(?<!\bstill\s)\bopen\s+(up\s+)?(the\s+|my\s+)?(?!(a|an|new|(support\s+)?(tickets?|complaints?|requests?|issues?|cases?|ipos?))\b)|"
    r"\b(page|section|tab|screen)\b|ಕರೆದುಕೊಂಡು\s*ಹೋಗ|ಕರ್ಕೊಂಡು\s*ಹೋಗ|ಗೆ\s*ಹೋಗ|ತೆರೆ|ಓಪನ್|open\s*ಮಾಡ|"
    r"ले\s*चल|पर\s*जा|पे\s*जा|में\s*जा|खोल|open\s*कर|ಪೇಜ್|पेज",
    re.I,
)
_MAX_WORDS = 12

_INTRO = {
    "en-IN": "Here's **{title}**, {first}. It has {n} parts:",
    "kn-IN": "**{title}** ತೆರೆದಿದ್ದೀನಿ, {first}. ಇಲ್ಲಿ {n} ವಿಭಾಗಗಳಿವೆ:",
    "hi-IN": "**{title}** खोल दिया, {first}. इसमें {n} हिस्से हैं:",
}
_SPOKEN_INTRO = {
    "en-IN": "I've opened {title}. It has {n} parts.",
    "kn-IN": "{title} ತೆರೆದಿದ್ದೀನಿ. ಇಲ್ಲಿ {n} ವಿಭಾಗಗಳಿವೆ.",
    "hi-IN": "{title} खोल दिया। इसमें {n} हिस्से हैं।",
}
_ASK = {
    "en-IN": "What would you like to do here?",
    "kn-IN": "ಇಲ್ಲಿ ಏನು ಮಾಡೋಣ? ಹೇಳಿ.",
    "hi-IN": "यहाँ क्या करना है? बताइए।",
}
_ONE = {
    "en-IN": "Here's **{name}**, {first}: {what}.",
    "kn-IN": "**{name}** ತೆರೆದಿದ್ದೀನಿ, {first}: {what}.",
    "hi-IN": "**{name}** खोल दिया, {first}: {what}।",
}
_SPOKEN_ONE = {
    "en-IN": "I've opened {name}: {what}.",
    "kn-IN": "{name} ತೆರೆದಿದ್ದೀನಿ: {what}.",
    "hi-IN": "{name} खोल दिया: {what}।",
}


def find_target(text: str) -> tuple[str, str | None] | None:
    """(section key, sub-feature or None) named in a short "take me to ..." request."""
    raw = text or ""
    if len(raw.split()) > _MAX_WORDS or not _GO.search(raw):
        return None
    for name, alias in _SUB_ALIASES.items():
        if re.search(rf"(?<!\w)(?:{alias})(?!\w)", raw, re.I):
            return SUBFEATURES[name][0], name
    for key, section in SECTIONS.items():
        if re.search(rf"(?<!\w)(?:{section['aliases']})(?!\w)", raw, re.I):
            return key, None
    return None


def guide(section_key: str, subfeature: str | None, language: str, first_name: str) -> dict:
    """Screen text, spoken text and the navigation payload for one section or sub-feature."""
    lang = language if language in _ASK else "en-IN"
    section = SECTIONS[section_key]
    navigation = {"feature": section["feature"], "subfeature": subfeature}
    if subfeature:
        what = SUBFEATURES[subfeature][1][lang]
        text = _ONE[lang].format(name=subfeature, first=first_name, what=what) + "\n\n" + _ASK[lang]
        spoken = _SPOKEN_ONE[lang].format(name=subfeature, what=what) + " " + _ASK[lang]
        return {"text": text, "spoken": spoken, "ui_navigation": navigation, "section": section["title"],
                "subfeatures": [{"name": subfeature, "what_it_does": SUBFEATURES[subfeature][1]["en-IN"]}]}
    items = [(name, info[lang]) for name, (key, info) in SUBFEATURES.items() if key == section_key]
    text = (_INTRO[lang].format(title=section["title"], first=first_name, n=len(items)) + "\n"
            + "\n".join(f"- **{name}** — {what}" for name, what in items) + "\n\n" + _ASK[lang])
    spoken = (_SPOKEN_INTRO[lang].format(title=section["title"], n=len(items)) + " "
              + " ".join(f"{name}: {what}." for name, what in items) + " " + _ASK[lang])
    return {"text": text, "spoken": spoken, "ui_navigation": navigation, "section": section["title"],
            "subfeatures": [{"name": name, "what_it_does": SUBFEATURES[name][1]["en-IN"]} for name, _ in items]}
