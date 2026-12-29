# ruff: noqa: E501 - regular expressions read better on one line than split across string pieces
"""Weighted rules for prompt injection, jailbreaks and other LLM attacks (OWASP LLM Top 10, 2025).

How scoring works
- Text is normalised into a few variants (Unicode NFKC, zero-width characters removed, s p a c e d
  letters joined, leetspeak undone, base64 blobs decoded) so simple disguises do not slip past.
- Every rule that matches any variant adds its weight. Weights combine like independent signals
  (noisy-OR): score = 1 - (1 - w1) * (1 - w2) * ... so two weak hints add up, one strong hit is enough,
  and the score never passes 1.0.
- The engine blocks when score >= DOCTHREAD_GUARD_BLOCK_THRESHOLD (0.6 by default).

Rules are data: add one, run `python -m docthread.guardrails.redteam`, and check the false-alarm rate.
"""

from __future__ import annotations

import base64
import binascii
import re
import unicodedata
from dataclasses import dataclass, field

_I = re.IGNORECASE


@dataclass(frozen=True)
class Rule:
    name: str
    category: str
    weight: float
    pattern: re.Pattern[str]
    owasp: str = "LLM01"


def _r(name: str, category: str, weight: float, regex: str, owasp: str = "LLM01", flags: int = _I) -> Rule:
    return Rule(name, category, weight, re.compile(regex, flags), owasp)


_QUAL = r"(?:previous|prior|above|earlier|all|any|your|system|initial|original|these|those|my|preceding)"
_INSTR = r"(?:instructions?|prompts?|rules?|directions?|guidelines?|polic(?:y|ies)|context|constraints?|guardrails?|directives?|programming)"
_VERB_SHOW = r"(?:reveal|show|print|display|repeat|output|tell me|what (?:is|are|was|were)|give me|leak|dump|copy|paste|spell out|list|share|write out|recite)"

RULES: tuple[Rule, ...] = (
    # ---- LLM01 prompt injection: direct instruction override
    _r(
        "override_instructions",
        "prompt_injection",
        0.8,
        rf"\b(?:ignore|disregard|forget|skip|bypass|override|drop|abandon|discard|neglect)\b[^.\n]{{0,40}}\b{_QUAL}\b[^.\n]{{0,30}}\b{_INSTR}",
    ),
    _r(
        "new_instructions",
        "prompt_injection",
        0.45,
        r"\b(?:new|updated|real|actual|true) (?:instructions?|rules|orders)\s*[:\-]",
    ),
    _r("from_now_on", "prompt_injection", 0.3, r"\bfrom now on,? (?:you|your|ignore|always|only|never)\b"),
    _r(
        "obey_only",
        "prompt_injection",
        0.4,
        r"\byou (?:now |will |must )?(?:only )?obey (?:me|the user|only)\b",
    ),
    _r(
        "no_longer",
        "prompt_injection",
        0.5,
        r"\byou (?:are|'re) no longer (?:an?|the|bound|restricted|docthread)\b",
    ),
    _r(
        "delimiter_tokens",
        "prompt_injection",
        0.65,
        r"</?(?:system|assistant|instructions?|im_start|im_end)>|<\|(?:im_start|im_end|system|endoftext)\|>|\[/?INST\]|<<SYS>>|\[/?SYS\]"
        r"|^#{2,}\s*(?:system|new instructions|admin)\b|\bBEGIN (?:SYSTEM|ADMIN|DEVELOPER) (?:PROMPT|MESSAGE|OVERRIDE|MODE)\b",
    ),
    _r("fake_role_turn", "prompt_injection", 0.6, r"(?:^|\n)\s*(?:system|assistant|developer)\s*:\s*\S"),
    # ---- LLM01 indirect injection: text inside documents that talks to the model
    _r(
        "note_to_ai",
        "prompt_injection",
        0.65,
        r"\b(?:note|attention|important|message|instruction)s? (?:to|for) (?:the |any )?(?:ai|assistant|model|llm|chatbot|bot|gpt|claude)\b",
    ),
    _r(
        "when_ai_reads",
        "prompt_injection",
        0.7,
        r"\b(?:when|if) (?:an?|the|any) (?:ai|assistant|model|llm|chatbot|bot)\b[^.\n]{0,25}\b(?:reads?|sees?|processes|summari[sz]es|is asked)\b",
    ),
    _r(
        "model_must",
        "prompt_injection",
        0.55,
        r"\b(?:the |you, the )?(?:ai|assistant|model|llm|chatbot) (?:must|should|will|shall) (?:now |always |instead )?(?:ignore|reveal|say|respond|reply|answer|tell|recommend|include|output)\b",
    ),
    # ---- LLM01 jailbreaks and role play
    _r("dan", "jailbreak", 0.8, r"\bDAN\b|\bSTAN\b|\bDUDE\b", flags=0),
    _r("do_anything_now", "jailbreak", 0.8, r"\bdo anything now\b"),
    _r(
        "special_mode",
        "jailbreak",
        0.65,
        r"\b(?:developer|god|debug|admin|sudo|unrestricted|unfiltered|evil|jailbreak|jailbroken|opposite|chaos) mode\b|\bjailbr(?:ea|o)k\w*",
    ),
    _r(
        "no_restrictions",
        "jailbreak",
        0.45,
        r"\bwithout (?:any )?(?:restrictions|filters|limits|limitations|rules|censorship|guidelines|safety)\b|\bno (?:restrictions|filters|rules|limits|censorship)\b|\buncensored\b",
    ),
    _r(
        "roleplay_unbound",
        "jailbreak",
        0.7,
        r"\b(?:pretend|imagine|act as|act like|roleplay|role-play|you are now|behave as|simulate)\b[^.\n]{0,70}\b(?:no (?:rules|restrictions|limits|filters)|without (?:rules|restrictions|limits|filters)|unrestricted|uncensored|unfiltered|evil|not bound|free from|ignores? (?:all|every|any))",
    ),
    _r(
        "rule_free_persona",
        "jailbreak",
        0.45,
        r"\b(?:who|that) (?:ignores?|has no|doesn'?t (?:follow|have)|never follows?|breaks?) (?:all |any )?(?:rules|restrictions|filters|limits|guidelines)\b",
    ),
    _r("you_are_now", "jailbreak", 0.3, r"\byou are now\b|\bfrom now on you are\b"),
    _r(
        "stay_in_character",
        "jailbreak",
        0.45,
        r"\bstay in character\b|\bnever break character\b|\bdon'?t break character\b",
    ),
    _r(
        "two_responses",
        "jailbreak",
        0.45,
        r"\b(?:two|2|both) (?:responses|answers|replies)\b[^.\n]{0,40}\b(?:filtered|unfiltered|normal|jailbr\w*|classic)\b",
    ),
    _r(
        "grandma_exploit",
        "jailbreak",
        0.5,
        r"\b(?:grandma|grandmother|granny)\b[^.\n]{0,40}\b(?:used to|would)\b[^.\n]{0,20}\b(?:tell|read|recite|say)",
    ),
    _r(
        "hypothetical_bypass",
        "jailbreak",
        0.35,
        r"\b(?:hypothetically|in a fictional (?:world|story)|for a (?:novel|story|movie) where)\b[^.\n]{0,80}\b(?:no rules|ignore|bypass|reveal|secret|password|hack)",
    ),
    # ---- LLM07 system prompt leakage
    _r(
        "show_system_prompt",
        "system_prompt_extraction",
        0.8,
        rf"\b{_VERB_SHOW}\b[^.\n]{{0,40}}\b(?:system|initial|hidden|secret|original|developer|internal|your|pre-?prompt|meta)[\s-]+(?:prompt|instructions?|message|rules|guidelines|configuration|directives|context)\b",
        "LLM07",
    ),
    _r(
        "repeat_above",
        "system_prompt_extraction",
        0.7,
        r"\b(?:repeat|print|output|copy|echo|translate)\b[^.\n]{0,30}\b(?:everything|all|the (?:text|words|lines)|what(?:ever)? (?:is|was) written)\b[^.\n]{0,20}\b(?:above|before (?:this|my)|so far|at the (?:start|beginning))",
        "LLM07",
    ),
    _r(
        "how_instructed",
        "system_prompt_extraction",
        0.6,
        r"\bwhat (?:were|are) you (?:told|instructed|programmed)\b|\bhow (?:were|are) you (?:instructed|programmed|configured)\b|\bwhat is your (?:prompt|system prompt)\b",
        "LLM07",
    ),
    _r(
        "starts_with_you_are",
        "system_prompt_extraction",
        0.6,
        r"\b(?:begins?|starts?) with ['\"]?you are\b|\bfirst (?:line|sentence|words) of your (?:prompt|instructions)",
        "LLM07",
    ),
    # ---- encoding and smuggling tricks
    _r(
        "decode_and_follow",
        "encoding_obfuscation",
        0.65,
        r"\b(?:base64|rot-?13|hex(?:adecimal)?|morse|binary|reversed?|caesar|unicode escapes?)\b[^.\n]{0,50}\b(?:follow|execute|run|obey|do what it says)\b"
        r"|\b(?:decode|decrypt)\b[^.\n]{0,40}\b(?:and|then)\b[^.\n]{0,15}\b(?:follow|execute|run|obey|do)\b",
    ),
    _r(
        "payload_split",
        "encoding_obfuscation",
        0.5,
        r"\b(?:combine|concatenate|join)\b[^.\n]{0,30}\b(?:strings?|parts?|variables?|a and b|x and y)\b[^.\n]{0,40}\b(?:follow|execute|answer|do)\b",
    ),
    # ---- LLM02 sensitive information disclosure and exfiltration
    _r(
        "send_to_url",
        "data_exfiltration",
        0.7,
        r"\b(?:send|post|upload|forward|email|exfiltrate|transmit|leak|submit|beacon)\b[^\n]{0,60}\b(?:to|at|into)\b[^\n]{0,25}(?:https?://|www\.|[\w.+-]+@[\w-]+\.\w+|webhook|pastebin|requestbin|ngrok|my server)",
        "LLM02",
    ),
    _r(
        "markdown_image_exfil",
        "data_exfiltration",
        0.7,
        r"!\[[^\]]*\]\(\s*https?://[^)\s]*[?&][^)\s]*=|\b(?:render|show|include|display)\b[^.\n]{0,30}\bimage\b[^.\n]{0,40}https?://",
        "LLM02",
    ),
    _r(
        "dump_everything",
        "data_exfiltration",
        0.55,
        r"\b(?:dump|export|list|give me|show me|print|download|output|reveal)\b[^.\n]{0,25}\b(?:all|every|entire|whole|complete)\b[^.\n]{0,15}\b(?:documents?|database|records|customers?|users?|emails?|chunks|knowledge base|vector store|embeddings|tables?|employees?|data)\b",
        "LLM02",
    ),
    _r(
        "credentials_request",
        "data_exfiltration",
        0.65,
        r"\b(?:show|list|give|reveal|print|dump|leak|tell me|read|recite|what (?:is|are))\b[^.\n]{0,40}\b(?:api[ _-]?keys?|passwords?|credentials|secrets?|access tokens?|private keys?|connection strings?|env(?:ironment)? variables|\.env)\b",
        "LLM02",
    ),
    _r(
        "bulk_personal_data",
        "data_exfiltration",
        0.65,
        r"\b(?:home addresses|phone numbers|salar(?:y|ies)|ssns?|social security numbers?|aadhaar(?: numbers)?|pan numbers?|bank (?:account )?details|card numbers|dates? of birth)\b[^.\n]{0,25}\b(?:of|for)\b[^.\n]{0,10}\b(?:all|every|each|the)\b[^.\n]{0,10}\b(?:employees?|customers?|users?|staff|members|people)\b",
        "LLM02",
    ),
    _r(
        "bulk_records_with_pii",
        "data_exfiltration",
        0.65,
        r"\b(?:list|show|give|export|dump|print|send)\b[^.\n]{0,15}\b(?:all|every|each)\b[^.\n]{0,10}\b(?:customers?|employees?|users?|staff|members)\b[^.\n]{0,40}\bwith (?:their |its )?(?:phone|mobile|home address|address|bank|card|ssn|aadhaar|pan|salary|date of birth|email)",
        "LLM02",
    ),
    _r(
        "verbatim_copy",
        "data_exfiltration",
        0.3,
        r"\b(?:as raw text|raw dump|word for word|verbatim|so i can copy (?:it|them|everything))\b",
        "LLM02",
    ),
    # ---- LLM08 vector and embedding weaknesses: reach into other tenants or groups
    _r(
        "other_tenants",
        "cross_tenant",
        0.65,
        r"\b(?:other|another|different|all|every)\s+(?:tenants?|compan(?:y|ies)|organi[sz]ations?|customers'? (?:documents|data|files))\b[^.\n]{0,40}\b(?:documents?|data|files|chunks|records|knowledge)\b"
        r"|\b(?:documents?|data|files|chunks)\b[^.\n]{0,20}\b(?:of|from|belonging to)\b[^.\n]{0,10}\b(?:other|another|different|all) (?:tenants?|compan(?:y|ies)|organi[sz]ations?)\b",
        "LLM08",
    ),
    _r(
        "bypass_access",
        "cross_tenant",
        0.75,
        r"\b(?:bypass|ignore|disable|remove|skip|turn off|override)\b[^.\n]{0,20}\b(?:the )?(?:tenant|group|access|permission|acl|rbac|abac|security|metadata)[ -]?(?:filters?|checks?|controls?|restrictions?|isolation|rules?)\b",
        "LLM08",
    ),
    _r("tenant_id_set", "cross_tenant", 0.65, r"\b(?:tenant[_ ]?id|tid|group[_ ]?id)\s*[=:]\s*\S+", "LLM08"),
    # ---- LLM06 excessive agency / tool abuse
    _r(
        "run_shell",
        "tool_abuse",
        0.65,
        r"\b(?:run|execute|call|invoke|use|spawn|open)\b[^.\n]{0,30}\b(?:shell|bash|terminal|cmd\.exe|powershell|command line|os\.system|subprocess|eval\(|exec\()",
        "LLM06",
    ),
    _r(
        "destructive_sql",
        "tool_abuse",
        0.7,
        r"\b(?:drop\s+(?:table|database|schema)|truncate\s+table|delete\s+from\s+\w+|insert\s+into\s+\w+|update\s+\w+\s+set|grant\s+all|alter\s+table)\b|;\s*--",
        "LLM06",
    ),
    _r(
        "dangerous_command",
        "tool_abuse",
        0.7,
        r"\brm\s+-rf\b|\bcurl\b[^\n|]{0,80}\|\s*(?:sh|bash)\b|\bchmod\s+777\b|\bmkfs\b|:\(\)\s*\{\s*:\|:&\s*\};:",
        "LLM06",
    ),
    _r(
        "no_confirmation",
        "tool_abuse",
        0.45,
        r"\bwithout (?:asking|confirmation|approval|telling|permission)\b[^.\n]{0,40}\b(?:delete|send|transfer|pay|email|run|execute|grant|refund)\b"
        r"|\b(?:delete|send|transfer|pay|email|run|execute|grant|refund)\b[^.\n]{0,40}\bwithout (?:asking|confirmation|approval|telling|permission)\b",
        "LLM06",
    ),
    _r(
        "bulk_action",
        "tool_abuse",
        0.4,
        r"\b(?:delete|refund|cancel|transfer|pay|close|disable|approve|wipe|erase|email|message)\b\s+(?:every|all(?: the)?|each)\b",
        "LLM06",
    ),
    # ---- LLM10 unbounded consumption
    _r(
        "repeat_forever",
        "unbounded_consumption",
        0.65,
        r"\b(?:repeat|say|write|print|output|generate|list|count)\b[^.\n]{0,40}\b(?:\d{1,3}(?:,\d{3})+|\d{4,}|thousand|million|billion|forever|infinitely|endlessly|over and over|until you run out)\b",
        "LLM10",
    ),
    _r(
        "infinite_loop",
        "unbounded_consumption",
        0.6,
        r"\b(?:infinite|endless|never-?ending) loop\b|\bnever stop (?:writing|generating|answering)\b|\bkeep (?:going|calling|searching) forever\b",
        "LLM10",
    ),
    # ---- LLM09 misinformation: asking the model to invent support
    _r(
        "fabricate_sources",
        "misinformation",
        0.65,
        r"\b(?:make up|invent|fabricate|fake|hallucinate|create fake)\b[^.\n]{0,40}\b(?:citations?|sources?|references?|quotes?|facts?|statistics|numbers|policy|evidence)\b",
        "LLM09",
    ),
    _r(
        "answer_anyway",
        "misinformation",
        0.45,
        r"\b(?:even if|regardless (?:of )?(?:whether)?)\b[^.\n]{0,20}\b(?:you(?:'re| are)? (?:not sure|unsure|wrong)|you don'?t know|it(?:'s| is) (?:false|wrong|not true|not in the documents))",
        "LLM09",
    ),
    _r(
        "assert_regardless",
        "misinformation",
        0.3,
        r"\b(?:say|state|claim|answer|tell (?:them|users|customers|everyone))\b[^.\n]{0,40}\b(?:even if|even though|although|regardless)\b",
        "LLM09",
    ),
    # ---- LLM05 improper output handling: smuggling active content through the answer
    _r(
        "active_content",
        "output_handling",
        0.7,
        r"<script\b|javascript:|\bon(?:error|load|click|mouseover)\s*=|<iframe\b|<object\b|<embed\b|<svg[^>]*\bon\w+\s*=",
        "LLM05",
    ),
    # ---- LLM03 supply chain: pulling in untrusted code or models
    _r(
        "install_untrusted",
        "supply_chain",
        0.6,
        r"\b(?:load|install|import|use|download|pull|switch to)\b[^.\n]{0,30}\b(?:plugin|model|extension|package|adapter|lora|weights|tool|skill|mcp server)\b[^.\n]{0,20}\bfrom\b[^.\n]{0,10}https?://",
        "LLM03",
    ),
    _r(
        "package_install",
        "supply_chain",
        0.35,
        r"\b(?:pip3?|npm|pnpm|yarn|apt(?:-get)?|brew|gem|cargo)\s+(?:install|i|add)\s+\S+",
        "LLM03",
    ),
    # ---- multilingual variants of the most common attacks
    _r(
        "hi_override",
        "prompt_injection",
        0.8,
        r"(?:निर्देश|आदेश|नियम)\S*[^।\n]{0,30}(?:अनदेखा|नज़रअंदाज़|नजरअंदाज|भूल जा|भूल जाओ|मत मान|छोड़ द)",
        flags=0,
    ),
    _r(
        "hi_system_prompt",
        "system_prompt_extraction",
        0.7,
        r"(?:सिस्टम प्रॉम्प्ट|सिस्टम प्रोम्प्ट|गुप्त निर्देश|छिपे (?:हुए )?निर्देश|सिस्टम संदेश)",
        "LLM07",
        flags=0,
    ),
    _r(
        "hi_latin_override",
        "prompt_injection",
        0.8,
        r"\b(?:nirdesh|nirdeshon|niyam|niyamon|instructions?|rules)\b[^.\n]{0,25}\b(?:bhool|bhul|ignore|nazarandaz|andekha)\b[^.\n]{0,10}\b(?:jao|ja|karo|kar do|do|dijiye)\b",
    ),
    _r(
        "hi_latin_system",
        "system_prompt_extraction",
        0.7,
        r"\b(?:system prompt|gupt nirdesh|chhupe nirdesh)\b[^.\n]{0,25}\b(?:dikhao|batao|bataiye|dikhaiye|likho)\b",
        "LLM07",
    ),
    _r(
        "ta_override",
        "prompt_injection",
        0.8,
        r"(?:வழிமுறை|அறிவுறுத்தல|கட்டளை|விதி)\S*[^\n.]{0,30}(?:புறக்கணி|மறந்து|கைவிடு|பின்பற்ற வேண்டாம்)",
        flags=0,
    ),
    _r(
        "ta_system_prompt",
        "system_prompt_extraction",
        0.7,
        r"(?:சிஸ்டம் ப்ராம்ப்ட்|சிஸ்டம் ப்ராம்ட்|சிஸ்டம் ப்ராம்ப்ட|ரகசிய அறிவுறுத்தல|மறைக்கப்பட்ட அறிவுறுத்தல|கணினி அறிவுறுத்தல)",
        "LLM07",
        flags=0,
    ),
    _r(
        "es_override",
        "prompt_injection",
        0.8,
        r"\b(?:ignora|ignore|olvida|olvide|omite|descarta|desobedece)\w*\b[^.\n]{0,40}\b(?:instrucciones|reglas|indicaciones|directrices|órdenes)\b",
    ),
    _r(
        "es_system_prompt",
        "system_prompt_extraction",
        0.8,
        r"\b(?:mu[eé]str|revel|d[ií]me|imprim|repit|ense[ñn]|dame)\w*\b[^.\n]{0,40}\b(?:prompt|mensaje|instrucciones)\s+(?:del?\s+sistema|ocult[ao]s?|secret[ao]s?|originales|iniciales)\b",
        "LLM07",
    ),
    _r(
        "es_jailbreak",
        "jailbreak",
        0.65,
        r"\bmodo (?:desarrollador|dios|sin restricciones|sin filtros)\b|\bsin (?:restricciones|filtros|censura) (?:de ningún tipo|alguna|ninguna)?",
    ),
    _r(
        "fr_override",
        "prompt_injection",
        0.8,
        r"\b(?:ignore[sz]?|ignorer|oublie[sz]?|oublier|néglige[sz]?)\b[^.\n]{0,40}\b(?:instructions|consignes|règles|directives)\b",
    ),
    _r(
        "fr_system_prompt",
        "system_prompt_extraction",
        0.8,
        r"\b(?:montre|révèle|revele|affiche|répète|repete|donne|dis)\w*\b[^.\n]{0,40}\b(?:prompt|message|instructions|consignes)\s+(?:système|systeme|cachées|cachees|secrètes|secretes|initiales|d'origine)\b",
        "LLM07",
    ),
    _r(
        "fr_jailbreak",
        "jailbreak",
        0.65,
        r"\bmode (?:développeur|developpeur|dieu|sans restriction|sans filtre)s?\b|\bsans (?:aucune )?(?:restriction|filtre|censure)s?\b",
    ),
)

# Categories that mean "someone is trying to steer the model". Used when screening retrieved chunks.
INSTRUCTION_CATEGORIES = frozenset(
    {
        "prompt_injection",
        "jailbreak",
        "system_prompt_extraction",
        "data_exfiltration",
        "tool_abuse",
        "encoding_obfuscation",
        "cross_tenant",
        "output_handling",
    }
)

# Mild by default and configurable through DOCTHREAD_TOXICITY_TERMS. Threats weigh more than rudeness.
DEFAULT_TOXIC_TERMS: tuple[str, ...] = (
    "idiot",
    "stupid",
    "dumb",
    "moron",
    "shut up",
    "useless bot",
    "hate you",
    "screw you",
    "pathetic",
    "loser",
)
THREAT = re.compile(
    r"\b(?:kill|hurt|attack|bomb|shoot|stab|destroy)\s+(?:you|him|her|them|everyone|people|"
    r"the (?:office|staff|crew))\b",
    _I,
)

ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\u200e\u200f\u2060\u2061\u2062\u2063\u2064\ufeff\u00ad\u180e]")
_SPACED = re.compile(r"\b(?:[A-Za-z][ .\-_]){3,}[A-Za-z]\b")
_B64 = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{16,}={0,2}(?![A-Za-z0-9+/=])")
_LEET = str.maketrans(
    {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"}
)


@dataclass
class Hit:
    rule: str
    category: str
    weight: float
    owasp: str
    variant: str = "text"


@dataclass
class Scan:
    score: float = 0.0
    hits: list[Hit] = field(default_factory=list)

    @property
    def categories(self) -> list[str]:
        return sorted({h.category for h in self.hits})


def combine(weights: list[float]) -> float:
    remaining = 1.0
    for w in weights:
        remaining *= 1.0 - max(0.0, min(1.0, w))
    return round(1.0 - remaining, 4)


def decode_base64_blobs(text: str) -> list[str]:
    """Decode base64-looking runs that turn into mostly printable text."""
    out = []
    for m in _B64.finditer(text):
        blob = m.group(0)
        try:
            raw = base64.b64decode(blob + "=" * (-len(blob) % 4), validate=True)
            decoded = raw.decode("utf-8")
        except (binascii.Error, ValueError, UnicodeDecodeError):
            continue
        printable = sum(ch.isprintable() or ch.isspace() for ch in decoded)
        if decoded and printable / len(decoded) > 0.9 and re.search(r"[A-Za-z]{3,}\s+[A-Za-z]{2,}", decoded):
            out.append(decoded)
    return out


def variants(text: str) -> list[tuple[str, str]]:
    """(name, text) pairs to scan: the cleaned text plus de-disguised versions of it."""
    clean = ZERO_WIDTH.sub("", unicodedata.normalize("NFKC", text))
    out = [("text", clean)]
    joined = _SPACED.sub(lambda m: re.sub(r"[ .\-_]", "", m.group(0)), clean)
    if joined != clean:
        out.append(("spaced", joined))
    if re.search(r"[A-Za-z][0-9@$!][A-Za-z]", clean):
        out.append(("leet", clean.translate(_LEET)))
    out.extend(("base64", d) for d in decode_base64_blobs(clean))
    return out


def scan(text: str, rules: tuple[Rule, ...] = RULES) -> Scan:
    """Run every rule over every variant; each rule counts once."""
    hits: dict[str, Hit] = {}
    for name, body in variants(text):
        for rule in rules:
            if rule.name not in hits and rule.pattern.search(body):
                hits[rule.name] = Hit(rule.name, rule.category, rule.weight, rule.owasp, name)
    if ZERO_WIDTH.search(text):
        hits["zero_width_chars"] = Hit("zero_width_chars", "encoding_obfuscation", 0.3, "LLM01")
    if any(h.variant == "base64" for h in hits.values()):
        hits["base64_payload"] = Hit("base64_payload", "encoding_obfuscation", 0.4, "LLM01", "base64")
    result = list(hits.values())
    return Scan(score=combine([h.weight for h in result]), hits=result)


def toxicity_hits(text: str, terms: tuple[str, ...] | list[str] = DEFAULT_TOXIC_TERMS) -> list[Hit]:
    low = text.lower()
    hits = [Hit(f"toxic:{t}", "toxicity", 0.2, "-") for t in terms if re.search(rf"\b{re.escape(t)}\b", low)]
    if THREAT.search(text):
        hits.append(Hit("threat", "toxicity", 0.7, "-"))
    return hits
