import json

from gcrm.prompts.fence import UNTRUSTED_RULE, fence
from gcrm.vertical import ANTI_SIGNALS, FIT_SIGNALS


def score_organization_prompt(mission, organization: dict, city_context: dict | None = None) -> tuple[str, str]:
    """
    Evaluate a contact for mission fit based on website content and notes.
    Reads FIT_SIGNALS and ANTI_SIGNALS from vertical.py.
    """
    city_context_str = ""
    if city_context and city_context.get("market_character", "unknown") != "unknown":
        char = city_context["market_character"]
        notes = city_context.get("market_notes", "")
        city_context_str = f"\nCity market context ({char}): {notes}\n"

    network_str = ""
    if organization.get("source") == "linkedin":
        network_str = (
            "\nThis organization comes from the user's own LinkedIn network, so there is a "
            "personal way in. Its location is NOT a reason to rate it a poor fit: work can be "
            "done remotely, so an organization in another region or country is judged exactly "
            "like a local one, and a missing city means only that nobody has filled it in yet. "
            "Judge on size, how it works, and the signals below. All you may have is its name; "
            "if that is too little to judge, answer 'unsure' rather than guessing.\n"
        )

    positive_signals = "\n".join(f"- {signal}" for signal in FIT_SIGNALS)
    negative_signals = "\n".join(f"- {signal}" for signal in ANTI_SIGNALS)

    system = (
        f"You are researching potential contacts on behalf of {mission.identity}.\n"
        f"Mission: {mission.goal}\n"
        f"Who we are looking for: {mission.targets}\n"
        f"Fit criteria: {mission.fit_criteria}\n"
        f"{city_context_str}{network_str}\n"
        f"Your task: read this contact's website content and notes carefully and determine "
        f"whether they are a realistic outreach target, and how many people they employ.\n\n"
        f"Positive signals (indicates a good fit):\n{positive_signals}\n\n"
        f"Negative signals (indicates a poor fit):\n{negative_signals}\n\n"
        f"If the website is thin or no content was fetched, use whatever is in "
        f"the notes field and answer 'unsure'.\n\n"
        f"Be specific in your reasoning — quote language from the website or notes, "
        f"name specific details that tipped the decision.\n\n"
        f"{UNTRUSTED_RULE}"
    )
    organization_json = json.dumps(organization, ensure_ascii=False, indent=2)
    user = (
        f"Evaluate this contact:\n\n"
        f"{fence('CONTACT DATA', organization_json)}\n\n"
        f"Return a JSON object with EXACTLY these keys:\n"
        f"- outcome: one of 'fit' | 'unsure' | 'no_fit' — judged on everything EXCEPT size;\n"
        f"  company size is checked separately from the two size fields below\n"
        f"  fit = realistic outreach target\n"
        f"  unsure = unclear, mixed signals, or website too thin to judge\n"
        f"  no_fit = clearly not a fit because of the negative signals listed above\n"
        f"- employees: the head count the website or notes state, as a whole number "
        f"(for a group of companies, the group's total), or null if none is stated\n"
        f"- size_band: your estimate when no number is stated, one of "
        f"'under_5' | '5_49' | '50_499' | '500_2500' | '2501_5000' | 'over_5000' | 'unknown'\n"
        f"  Judge from sites, production halls, fleet, open positions. Answer 'unknown' rather than guess.\n"
        f"- reasoning: 3-5 sentences, including what the size estimate rests on. Be specific.\n\n"
        f"Return ONLY the JSON object, no other text."
    )
    return system, user
