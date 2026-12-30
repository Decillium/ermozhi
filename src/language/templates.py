"""Zero-hallucination, policy-bound localization templates (Tamil & English)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from src.contracts.v1 import ActionType, DecisionOutput, PolicyConfig
from src.policy import VarietyTaxonomy


class LanguageTemplateEngine:
    """Renders verified decision, clarification, and security refusal messages.

    Reads provenance strictly from `decision.evidence` and policy display names
    from `PolicyConfig`, and always appends `source_disclosure` to the final text.
    """

    def __init__(self, policy: PolicyConfig) -> None:
        self.policy = policy
        self.taxonomy = VarietyTaxonomy(policy)

    def render_decision_response(
        self,
        decision: DecisionOutput,
        *,
        locale: str = "ta-IN",
    ) -> tuple[str, str, str]:
        """Render decision message returning `(full_text_with_disclosure, disclosure, tpl_id)`."""
        is_tamil = locale.lower().startswith("ta")
        ev = decision.evidence
        facts = decision.explanation.facts

        variety_label = self.taxonomy.display_name(ev.variety, locale=locale)
        mandi = ev.district
        obs_date = ev.observed_at or "N/A"
        offer_int = int(decision.offer.value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        ref_int = int(decision.reference.value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))

        raw_counter = facts.get("counter_target_price")
        if raw_counter is not None:
            counter_int = int(Decimal(str(raw_counter)))
        else:
            counter_int = int(
                (decision.reference.value * self.policy.thresholds.counter_target_ratio).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )

        converted_from = facts.get("unit_converted_from")
        if converted_from:
            if is_tamil:
                unit_note = f" ({converted_from} அடிப்படையில் ₹{offer_int:,}/குவிண்டால் என மாற்றப்பட்டது)"
            else:
                unit_note = (
                    f" (converted from {converted_from} to ₹{offer_int:,}/"
                    f"{self.taxonomy.canonical_unit})"
                )
        else:
            unit_note = ""

        if is_tamil:
            disclosure = f"தகவல் ஆதாரம்: {mandi} ஒழுங்குமுறை விற்பனைக்கூடம் ({obs_date} நிலவரப்படி)."
        else:
            disclosure = f"Source: {mandi} APMC Mandi (Observed on {obs_date})."

        if decision.action == ActionType.SELL:
            template_id = "tpl_sell_v2"
            if is_tamil:
                body = (
                    f"🌾 உழவர் நண்பரே! {variety_label} விலையான ₹{offer_int:,}{unit_note} "
                    f"சந்தையின் தற்போதைய மாதிரி விலையான ₹{ref_int:,} உடன் ஒப்பிடும்போது "
                    "சாதகமாக உள்ளது. இந்த விலைக்கு விற்பனை செய்வது நல்லது."
                )
            else:
                body = (
                    f"Farmer friend! The offered price of ₹{offer_int:,}{unit_note} for "
                    f"{variety_label} {ev.crop} is favorable compared to the mandi reference "
                    f"price of ₹{ref_int:,}. Selling at this rate is recommended."
                )
        elif decision.action == ActionType.NEGOTIATE:
            template_id = "tpl_negotiate_v2"
            if is_tamil:
                body = (
                    f"🌾 உழவர் நண்பரே! {variety_label}க்கு வியாபாரி வழங்கும் விலை ₹{offer_int:,}"
                    f"{unit_note} சந்தை விலையை விட (₹{ref_int:,}) சற்று குறைவாக உள்ளது. "
                    f"குறைந்தது ₹{counter_int:,} வரை பேசிப்பார்க்க பரிந்துரைக்கப்படுகிறது."
                )
            else:
                body = (
                    f"Farmer friend! The offered rate of ₹{offer_int:,}{unit_note} for "
                    f"{variety_label} {ev.crop} is moderately below the mandi modal price of "
                    f"₹{ref_int:,}. Bargaining for at least ₹{counter_int:,} is recommended."
                )
        elif decision.action == ActionType.HOLD:
            template_id = "tpl_hold_v2"
            if is_tamil:
                body = (
                    f"🌾 உழவர் நண்பரே! {variety_label}க்கு வியாபாரி வழங்கும் விலை ₹{offer_int:,}"
                    f"{unit_note} சந்தை விலையான ₹{ref_int:,} ஐ விட மிகவும் குறைவாக உள்ளது. "
                    "சரக்கை இருப்பு வைக்க வசதி இருந்தால், சில நாட்கள் பொறுத்திருந்து விற்கவும்."
                )
            else:
                body = (
                    f"Farmer friend! The offered price of ₹{offer_int:,}{unit_note} for "
                    f"{variety_label} {ev.crop} is substantially lower than the mandi price of "
                    f"₹{ref_int:,}. If storage is feasible, holding for better rates is advised."
                )
        else:
            template_id = "tpl_wait_v2"
            if is_tamil:
                body = (
                    f"🌾 உழவர் நண்பரே! {variety_label} சந்தையில் போதிய சமீபத்திய விலை விவரங்கள் "
                    "பதிவாகவில்லை. சந்தை நிலவரம் தெளிவாகும் வரை அவசரப்பட்டு விற்க வேண்டாம்."
                )
            else:
                body = (
                    f"Farmer friend! Insufficient recent market data is available for "
                    f"{variety_label} {ev.crop}. Waiting for clear market observations is advised."
                )

        full_text = f"{body}\n\n{disclosure}"
        return full_text, disclosure, template_id

    def render_clarification_response(
        self,
        missing_fields: list[str] | tuple[str, ...],
        *,
        locale: str = "ta-IN",
    ) -> tuple[str, str, str]:
        """Render targeted clarification question for missing extraction fields."""
        is_tamil = locale.lower().startswith("ta")
        template_id = "tpl_clarify_v1"

        if "variety" in missing_fields and "offered_price" in missing_fields:
            body = (
                "வணக்கம் உழவரே! 🌾 தயவுசெய்து மஞ்சளின் வகை (விரலி அல்லது கிழங்கு) "
                "மற்றும் வியாபாரி வழங்கிய விலையைக் குறிப்பிடவும்."
                if is_tamil
                else "Hello! Please mention the turmeric variety (Finger or Bulb) "
                "and the trader's offered price."
            )
        elif "variety" in missing_fields:
            body = (
                "வணக்கம் உழவரே! 🌾 இது எந்த வகை மஞ்சள்? (விரலி / நாட்டு அல்லது கிழங்கு மஞ்சள்) என்று கூறவும்."
                if is_tamil
                else "Hello! Please specify which variety you have: Finger (Virali) "
                "or Bulb (Kizhangu)?"
            )
        elif "offered_price" in missing_fields:
            body = (
                "வணக்கம் உழவரே! 🌾 வியாபாரி உங்களுக்கு ஒரு குவிண்டாலுக்கு என்ன விலை கூறினார் "
                "(எ.கா. ₹14,200) என்று தெரிவிக்கவும்."
                if is_tamil
                else "Hello! Please mention the price per quintal offered by the trader "
                "(e.g., ₹14,200)."
            )
        elif "unit" in missing_fields:
            body = (
                "வணக்கம் உழவரே! 🌾 அந்த விலை எந்த அளவிற்கு (குவிண்டால் / கிலோ / மூட்டை) "
                "கூறப்பட்டது என்று குறிப்பிடவும்."
                if is_tamil
                else "Hello! Please clarify the price unit (quintal, kg, bag, or tonne)."
            )
        else:
            body = (
                "வணக்கம் உழவரே! 🌾 தயவுசெய்து மஞ்சள் வகை மற்றும் வியாபாரி கூறிய விலையைத் தெளிவாக அனுப்பவும்."
                if is_tamil
                else "Hello! Please share your turmeric variety and the trader's offered price."
            )

        disclosure = "ஏர்மொழி வழிகாட்டி — சந்தை தகவல் மையம்." if is_tamil else "Ermozhi Support."
        return f"{body}\n\n{disclosure}", disclosure, template_id

    def render_security_refusal(self, *, locale: str = "ta-IN") -> tuple[str, str, str]:
        """Return fixed Stage 1A / 1B security refusal template (zero LLM generation)."""
        is_tamil = locale.lower().startswith("ta")
        template_id = "tpl_security_refusal_v1"
        if is_tamil:
            body = (
                "வணக்கம் உழவரே! 🌾 நான் ஈரோடு மஞ்சள் சந்தை விலைகளைச் சரிபார்க்க மட்டுமே உதவுவேன். "
                "தயவுசெய்து மஞ்சள் வகை (விரலி/கிழங்கு) மற்றும் வியாபாரி கூறிய விலையை மட்டும் அனுப்பவும்."
            )
            disclosure = "ஏர்மொழி பாதுகாப்பு வழிகாட்டி."
        else:
            body = (
                "Hello! I can only help verify Erode turmeric market prices. "
                "Please send only the turmeric variety (Finger/Bulb) and the trader's "
                "offered price."
            )
            disclosure = "Ermozhi Safety Notice."
        return f"{body}\n\n{disclosure}", disclosure, template_id
