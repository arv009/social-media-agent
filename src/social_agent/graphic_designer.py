"""Turn the reviewer's note ("make it a list of 4 tips, shorter headline") into a new graphic plan.

Claude reads the approved caption, the current plan and the note, and returns a plan for one of the brand
layouts (see graphics.LAYOUTS). The app then redraws the graphic from that plan.
"""
import json
from typing import Literal

import anthropic
from pydantic import BaseModel, Field

from . import graphics
from .agent import MODEL


class GraphicPlan(BaseModel):
    layout: Literal["cover", "list", "question", "card", "stat", "banner", "quote", "tip", "cta"]
    headline: str = Field(description="Main text on the image. Under 8 words for cover/question/banner/stat, under 6 "
                                      "for list; the quote for quote; the tip itself (under 25 words) for tip.")
    label: str = Field(description="list: small gold tag above the headline; card: email subject; stat: the giant "
                                   "number or short word (e.g. '5K'); quote: the author; tip: optional bold title. "
                                   "Empty string if not used.")
    items: list[str] = Field(description="3 to 5 short items for the list layout (under 8 words each); "
                                         "empty list for other layouts.")
    subtext: str = Field(description="card: body text, under 25 words; stat: the small word across the big number "
                                     "(e.g. 'followers'); empty string otherwise.")
    highlight: str = Field(description="Exact words from the headline to show in the brand's highlight color "
                                       "(gold; white on the cover layout, whose headline is already gold). Several "
                                       "phrases can be separated by commas. Use this whenever the reviewer asks to "
                                       "color, highlight or emphasize part of the headline. Empty string if none. "
                                       "Works on every layout except card and tip.")
    summary: str = Field(description="One short sentence saying what you changed, for the reviewer.")


class DesignError(Exception):
    pass


def revise_plan(caption: str, platform: str, current: dict, note: str) -> dict:
    """Ask Claude for a new graphic plan that follows the reviewer's note. Returns the plan as a dict."""
    layouts = graphics.load_brand().get("layouts", {})
    prompt = (
        "You design social media graphics for this brand. Available layouts:\n"
        + "\n".join(f"- {name}: {desc}" for name, desc in layouts.items())
        + f"\n\nPlatform: {platform}\nApproved caption:\n{caption}\n\n"
        f"Current graphic plan:\n{json.dumps(current, ensure_ascii=False)}\n\n"
        f"The reviewer wants this change:\n{note}\n\n"
        "Colors are fixed by the brand: the only color change possible is the highlight field (gold, or white on "
        "the cover layout). If the note asks for a color or emphasis on some words, put those exact headline words "
        "in highlight; if it asks for a color the brand doesn't have, use the highlight and say so in the summary.\n"
        "Return the new plan. Follow the note; keep everything the note doesn't mention. Keep the text short "
        "enough to read on a phone, stay consistent with the caption, and don't invent statistics or prices.")
    response = anthropic.Anthropic().messages.parse(
        model=MODEL, max_tokens=2000,
        messages=[{"role": "user", "content": prompt}],
        output_format=GraphicPlan)
    if response.stop_reason == "refusal":
        raise DesignError("Claude declined this change. Try describing it differently.")
    plan = response.parsed_output
    if plan is None:
        raise DesignError("Couldn't understand the change. Try describing it differently.")
    data = plan.model_dump()
    if data["layout"] == "list" and not data["items"]:
        raise DesignError("The list layout needs items. Say which tips or steps to list.")
    if data["layout"] == "stat" and not data["label"]:
        raise DesignError("The stat layout needs a number or short word to show big (e.g. 5K).")
    data["items"] = data["items"][:5] or None
    return data
