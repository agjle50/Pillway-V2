"""Cautious, rule-based guidance adapted from the supplied care-plan screenshots."""
from .content import load as _load_content

_WORDS = _load_content("word_lists")["medical_guidance"]   # data/word_lists.json
EMERGENCY_SIGNS = tuple(_WORDS['emergency_signs'])

ACUTE_CRISIS_KEYWORDS = list(_WORDS['acute_crisis_keywords'])

HYPERGLYCEMIA_SYMPTOMS = list(_WORDS['hyperglycemia_symptoms'])

DIABETES_RISK_FACTORS = list(_WORDS['diabetes_risk_factors'])

MEDICAL_KEYWORDS = [{**topic, "follow_ups": tuple(topic.get("follow_ups", ()))}
                    for topic in _WORDS['medical_keywords']]

SYMPTOM_KEYWORDS = tuple(_WORDS['symptom_keywords'])

GREETINGS = tuple(_WORDS['greetings'])

HYPERGLYCEMIA_FOLLOW_UPS = tuple(_WORDS['hyperglycemia_follow_ups'])

RISK_FOLLOW_UPS = tuple(_WORDS['risk_follow_ups'])

CARE_PLAN_REFERENCE = [tuple(row) for row in _WORDS['care_plan_reference']]

WELLNESS_REPLIES = dict(_WORDS['wellness_replies'])

REDIRECT_RESPONSES = tuple(_WORDS['redirect_responses'])
