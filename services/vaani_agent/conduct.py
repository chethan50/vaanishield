"""Keep Vaani on banking, and answer abusive words with a polite request.

Both checks run before any model call, so these replies are instant. The model
prompt carries the same rule for off-topic questions these patterns miss.
"""

from __future__ import annotations

import re

# Abusive words in English, Hindi and Kannada (native script and English letters).
# Latin words match whole words only ("saala" must not match "salary").
_ABUSE_LATIN = re.compile(
    r"\b(?:f+u+c+k+\w*|fck|wtf|shit+y?|bullshit|bitch\w*|bastard|asshole|arsehole|dickhead|"
    r"motherfucker|son of a bitch|"
    r"you (?:idiot|stupid|moron|fool|dumb\w*)|(?:idiot|stupid|useless|dumb) (?:bot|ai|machine|girl|vaani)|"
    r"shut up|"
    r"chutiy\w*|madarchod|maderchod|behenchod|bhenchod|bhosdi\w*|gandu|harami|haramkhor|kamina|kamine|"
    r"kutte|kutiya|saala|saali|bewakoof|bevakoof|ullu ka pattha|"
    r"bevarsi|boli ?maga|sule ?maga|soole|nin ?amman|thika|thikka|loafer)\b",
    re.IGNORECASE,
)
_ABUSE_NATIVE = (
    # Hindi
    "चूतिया", "चुतिया", "मादरचोद", "बहनचोद", "भेनचोद", "भोसड़ी", "गांडू", "हरामी", "हरामखोर",
    "कमीना", "कमीने", "कुत्ते", "कुतिया", "साला", "साली", "बेवकूफ़", "बेवकूफ", "उल्लू का पट्ठा",
    "चुप कर", "बकवास बंद",
    # Kannada
    "ಬೇವರ್ಸಿ", "ಬೋಳಿಮಗ", "ಬೋಳಿ ಮಗ", "ಸೂಳೆ", "ನಿನ್ ಅಮ್ಮನ್", "ನಿನ್ನಮ್ಮನ್", "ಹಲ್ಕಾ",
    "ಬಾಯಿ ಮುಚ್ಕೊ", "ಬಾಯಿ ಮುಚ್ಚು", "ಮೂರ್ಖ",
)

# Small talk about Vaani herself and other non-banking requests.
_OFF_TOPIC_LATIN = re.compile(
    r"\byour (?:voice|accent|tone)\b.*\b(?:nice|good|sweet|beautiful|lovely|cute|amazing|awesome|sexy|great)\b|"
    r"\b(?:nice|sweet|beautiful|lovely|cute|sexy) (?:voice|accent)\b|"
    r"\bhow (?:do|does) (?:you|vaani) look\b(?! up| for| at| into)|\bwhat do you look like\b|"
    r"\bare you (?:beautiful|pretty|cute|hot|sexy|single|married|a girl|a boy|a woman|a man|human|real)\b|"
    r"\b(?:do you have|have you got) a (?:boyfriend|girlfriend|husband|wife|lover)\b|"
    r"\bi love you\b|\b(?:will|would) you marry me\b|\bhow old are you\b|\bwhat(?:'s| is) your age\b|"
    r"\b(?:send|show) (?:me )?(?:your|a) (?:photo|pic|picture|selfie)\b|"
    r"\btell me a (?:joke|story)\b|\bsing (?:me )?a song\b|\bwrite (?:me )?a (?:poem|song|story)\b|"
    r"\bwho won (?:the|yesterday)\b|\b(?:cricket|ipl|football) (?:score|match)\b|\bweather (?:today|tomorrow|in)\b|"
    r"\b(?:movie|film) (?:review|recommendation)s?\b|\brecipe\b|"
    r"\b(?:awaaz|awaz|aawaz) (?:bahut |kitni )?(?:achhi|acchi|pyari|sundar|mast)\b|\bkaisi dikhti\b|"
    r"\bvoice (?:chennagide|super)\b|\bhege kaanti\w*\b",
    re.IGNORECASE,
)
_OFF_TOPIC_NATIVE = (
    # Hindi
    "आवाज़ अच्छी", "आवाज अच्छी", "आवाज़ बहुत अच्छी", "आवाज बहुत अच्छी", "आवाज़ प्यारी", "आवाज प्यारी",
    "आवाज़ सुंदर", "आवाज सुंदर", "कैसी दिखती", "कैसे दिखते", "तुम्हारी शादी", "आपकी शादी",
    "आई लव यू", "चुटकुला", "जोक सुनाओ", "गाना सुनाओ", "गाना गाओ", "कविता लिखो", "तुम्हारी उम्र",
    # Kannada
    "ಧ್ವನಿ ಚೆನ್ನಾಗಿದೆ", "ಧ್ವನಿ ತುಂಬಾ ಚೆನ್ನಾಗಿದೆ", "ವಾಯ್ಸ್ ಚೆನ್ನಾಗಿದೆ", "voice ಚೆನ್ನಾಗಿದೆ", "voice ತುಂಬಾ ಚೆನ್ನಾಗಿದೆ",
    "ಹೇಗೆ ಕಾಣ್ತೀಯ", "ಹೇಗೆ ಕಾಣ್ತೀರಾ", "ಹೇಗೆ ಕಾಣ್ತೀರ", "ನೋಡೋಕೆ ಹೇಗಿದ್ದೀಯ", "ನೋಡೋಕೆ ಹೇಗಿದ್ದೀರಾ",
    "ನಿಂಗೆ ಮದುವೆ", "ನಿಮಗೆ ಮದುವೆ", "ಐ ಲವ್ ಯು", "ಜೋಕ್ ಹೇಳು", "ಹಾಡು ಹೇಳು", "ಹಾಡು ಹಾಡು", "ಕವಿತೆ ಬರೆ", "ನಿನ್ನ ವಯಸ್ಸು",
)

ABUSE_REPLY = {
    "en-IN": "Please let's keep it respectful and not use words like that. I'm here to help with your banking. What would you like to do?",
    "kn-IN": "ದಯವಿಟ್ಟು ಇಂಥ ಪದಗಳನ್ನು ಬಳಸಬೇಡಿ. ನಿಮ್ಮ banking ಕೆಲಸಕ್ಕೆ ನಾನು ಸಹಾಯ ಮಾಡ್ತೀನಿ. ಏನು ಮಾಡಬೇಕು ಹೇಳಿ?",
    "hi-IN": "कृपया ऐसे शब्दों का इस्तेमाल न करें। मैं आपकी banking में मदद के लिए हूँ। बताइए, क्या करना है?",
}
OFF_TOPIC_REPLY = {
    "en-IN": "I can only help with banking and money matters. What would you like to do with your account?",
    "kn-IN": "ನಾನು banking ಮತ್ತು ಹಣಕಾಸಿನ ವಿಷಯಗಳಲ್ಲಿ ಮಾತ್ರ ಸಹಾಯ ಮಾಡ್ತೀನಿ. ನಿಮ್ಮ account ಬಗ್ಗೆ ಏನು ಮಾಡಬೇಕು ಹೇಳಿ?",
    "hi-IN": "मैं सिर्फ़ banking और पैसों से जुड़े कामों में मदद कर सकती हूँ। बताइए, आपके account के लिए क्या करूँ?",
}


def _native(words) -> re.Pattern:
    # Must start a word ("साला" is not in "मसाला"); endings may follow (ಬೇವರ್ಸಿನಾ).
    return re.compile(r"(?<![ऀ-ॿಀ-೿])(?:" + "|".join(map(re.escape, words)) + ")")


_ABUSE_NATIVE_RE = _native(_ABUSE_NATIVE)
_OFF_TOPIC_NATIVE_RE = _native(_OFF_TOPIC_NATIVE)


def classify(text: str) -> str | None:
    """'abuse', 'off_topic' or None."""
    raw = str(text or "")
    if _ABUSE_LATIN.search(raw) or _ABUSE_NATIVE_RE.search(raw):
        return "abuse"
    if _OFF_TOPIC_LATIN.search(raw) or _OFF_TOPIC_NATIVE_RE.search(raw):
        return "off_topic"
    return None


def reply_for(kind: str, language: str) -> str:
    table = ABUSE_REPLY if kind == "abuse" else OFF_TOPIC_REPLY
    return table.get(language, table["en-IN"])
