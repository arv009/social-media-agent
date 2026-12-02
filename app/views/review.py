"""Review queue: approve the caption, then the graphic; approved posts are scheduled in Buffer.

Flow for posts with a graphic:
  Captions tab (approve caption) -> graphic is created -> Graphics tab (approve graphic)
  -> image uploaded to Cloudinary -> post scheduled in Buffer (suggested time or Buffer queue)
"""
import json
import os
import sys
from datetime import date, datetime, time, timedelta

import anthropic
import pandas as pd
import streamlit as st
from ui import PLATFORMS, ROOT, flash, pname, show_flash

from social_agent import buffer_api, canva_edit, graphic_designer, graphics, image_host, publishing
from social_agent.canva_api import CanvaError
from social_agent import connections as cx
from social_agent import review_queue as rq

CHAR_LIMIT = {"linkedin": 3000, "facebook": 63206, "instagram": 2200}
META_READY = cx.meta_credentials() is not None
BUFFER_READY = buffer_api.configured()
CLOUDINARY_READY = image_host.configured()


def parse_time(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def time_inputs(d: dict, key: str) -> str:
    """Date + time pickers; returns ISO string (your local time)."""
    current = parse_time(d["suggested_time"]) or datetime.combine(date.today() + timedelta(days=1), time(9, 0))
    c1, c2 = st.columns(2)
    day = c1.date_input("Post date", current.date(), key=f"date_{key}")
    hour = c2.time_input("Time", current.time(), key=f"time_{key}", step=900)
    return datetime.combine(day, hour).isoformat(timespec="minutes")


def text_stats(text: str, platform: str):
    limit = CHAR_LIMIT.get(platform, 3000)
    hashtags = sum(w.startswith("#") for w in text.split())
    st.caption(f"{'Over the limit: ' if len(text) > limit else ''}{len(text):,} / {limit:,} characters · "
               f"{len(text.split())} words · {hashtags} hashtags")


def draft_header(d: dict):
    kind = "Reply" if d["kind"] == "reply" else "Post"
    st.markdown(f"#### {kind} for {pname(d['platform'])} · #{d['id']}")
    st.caption(f"Created {d['created_at'].replace('T', ' ')}")


def _image(img: str, caption: str | None = None):
    if img.startswith("http"):
        st.image(img, caption=caption, use_container_width=True)
    elif (ROOT / img).is_file():
        st.image(str(ROOT / img), caption=caption, use_container_width=True)
    else:
        st.caption(f"Image not found: {img}")


def show_image(d: dict, all_slides: bool = False):
    """The post's graphic. Carousels show the cover, or every slide in a grid when all_slides is True."""
    slides = rq.slide_urls(d)
    if slides and all_slides:
        st.caption(f"Carousel · {len(slides)} slides" + (" · posts to LinkedIn as a PDF" if d["platform"] == "linkedin"
                                                         else ""))
        cols = st.columns(2)
        for i, img in enumerate(slides):
            with cols[i % 2]:
                _image(img, f"Slide {i + 1}")
        return
    img = d.get("image_url")
    if img:
        _image(img, f"Cover · {len(slides)} slides" if slides else None)


@st.cache_resource
def _avatar():
    """The brand logo on a navy circle, used as the profile picture in previews."""
    from PIL import Image, ImageDraw

    brand = graphics.load_brand()
    size = 160
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse([0, 0, size - 1, size - 1], fill=brand["colors"]["primary"])
    logo_path = ROOT / brand.get("logo_path", "")
    if logo_path.is_file():
        logo = Image.open(logo_path).convert("RGBA")
        logo.thumbnail((int(size * 0.72), int(size * 0.5)))
        img.paste(logo, ((size - logo.width) // 2, (size - logo.height) // 2), logo)
    return img


def _caption_html(text: str, prefix: str = "") -> str:
    """The caption exactly as typed (line breaks, '- ' lines and hashtags shown as-is, like the platforms do)."""
    import html

    lead = f"<b>{html.escape(prefix)}</b> " if prefix else ""
    return (f'<div style="white-space: pre-wrap; font-size: 0.95rem; line-height: 1.45">{lead}'
            f"{html.escape(text)}</div>")


def _slide_viewer(d: dict, slides: list[str], key: str, label: str):
    if len(slides) == 1:
        _image(slides[0])
        return
    n = st.select_slider(label, options=list(range(1, len(slides) + 1)), key=key,
                         format_func=lambda i: f"{i} / {len(slides)}")
    _image(slides[n - 1])


@st.dialog("Post preview", width="large")
def preview_dialog(d: dict):
    """Roughly how the post will look on the platform: profile, caption, then the graphic, carousel or PDF."""
    brand = graphics.load_brand()
    slides = rq.slide_urls(d)
    platform = d["platform"]
    when = parse_time(d["suggested_time"])
    st.caption(f"How draft #{d['id']} should look on {pname(platform)}"
               + (f" · {when:%a %d %b, %I:%M %p}" if when else " · next Buffer queue slot"))
    with st.container(border=True):
        a, b = st.columns([1, 9], vertical_alignment="center")
        a.image(_avatar(), width=48)
        sub = {"linkedin": f"{brand.get('tagline', '')} · Now", "facebook": "Just now",
               "instagram": brand.get("handle", "")}
        b.markdown(f"**{brand['name']}**  \n:gray[{sub.get(platform, '')}]")
        media_first = platform == "instagram"
        if not media_first:
            st.html(_caption_html(d["text"]))
        if d.get("pdf_url") or (slides and platform == "linkedin"):
            from social_agent.publishing import _pdf_title
            st.markdown(f"**{_pdf_title(d)}** · :gray[{len(slides)} pages · PDF]")
            _slide_viewer(d, slides, f"pv_page_{d['id']}", "Page")
        elif slides:
            _slide_viewer(d, slides, f"pv_slide_{d['id']}", "Slide")
        elif d.get("image_url"):
            _image(d["image_url"])
        if media_first:
            st.html(_caption_html(d["text"], brand.get("handle", brand["name"])))
        st.caption({"linkedin": "Like · Comment · Repost · Send", "instagram": "Like · Comment · Share · Save"}
                   .get(platform, "Like · Comment · Share"))
    c1, c2 = st.columns(2)
    if d.get("pdf_url"):
        c1.link_button("Open PDF", d["pdf_url"], use_container_width=True)
    if BUFFER_READY:
        c2.link_button("Open Buffer", "https://publish.buffer.com", use_container_width=True)
    st.caption("A close approximation: each platform may crop images or cut long captions with “see more”.")


def notes_panel(d: dict):
    if d["predicted_engagement"] is not None:
        st.metric("Predicted engagement rate", f"{d['predicted_engagement']:.2%}")
    if d["agent_notes"]:
        st.info(f"**Agent's reasoning:** {d['agent_notes']}")
    if d["reviewer_note"]:
        st.warning(f"**Earlier review note:** {d['reviewer_note']}")


def save_graphic(d: dict, spec: dict | None = None) -> None:
    """Create the post's graphic (or every carousel slide) from its plan and attach it to the draft.
    Images go to Cloudinary right away when it's set up, so they survive Streamlit restarts."""
    spec = spec or rq.graphic_spec(d) or {"layout": "question", "headline": d["text"].split("\n")[0][:80]}
    if graphics.is_carousel(spec):
        urls = [host_image(p) for p in graphics.make_carousel(spec.get("slides", []), d["platform"])]
        rq.set_graphic(d["id"], urls[0], spec, slide_urls=urls)
    else:
        path = graphics.make_post_graphic(platform=d["platform"], **{k: v for k, v in spec.items() if v})
        rq.set_graphic(d["id"], host_image(path), spec)


def host_image(path) -> str:
    """Upload a local image to Cloudinary when it's set up; returns the image URL (or project-relative path)."""
    if CLOUDINARY_READY:
        try:
            return image_host.upload(path)
        except image_host.ImageHostError as e:
            st.warning(f"Kept the graphic on this app's disk only (Cloudinary upload failed: {e}).")
    return str(path.relative_to(ROOT))


def finish(d_id: int, use_queue: bool = False):
    """After the last approval: schedule in Buffer when it's set up."""
    if not BUFFER_READY:
        flash(f"Draft #{d_id} approved. Add BUFFER_API_KEY to schedule it automatically (see Connections).")
        return
    try:
        flash(publishing.schedule_with_buffer(d_id, use_queue=use_queue))
    except publishing.PublishError as e:
        flash(f"Draft #{d_id} approved, but scheduling failed: {e}", "error")


def when_choice(d: dict, key: str) -> tuple[str, bool]:
    """Post time controls. Returns (suggested_time ISO, use Buffer queue?)."""
    mode = st.radio("When to post", ["Suggested time", "Next Buffer queue slot"], key=f"mode_{key}",
                    horizontal=True, help="Suggested time comes from the model trained on your results. "
                                          "The queue uses the posting schedule you set in Buffer.")
    when = time_inputs(d, key) if mode == "Suggested time" else d["suggested_time"]
    return when, mode != "Suggested time"


# ---------- step 1: caption ----------

def caption_card(d: dict):
    with st.container(border=True):
        left, right = st.columns([3, 2], gap="large")
        with left:
            draft_header(d)
            if d["kind"] == "reply":
                st.markdown(f"**Comment:** “{d['comment_text']}”")
            text = st.text_area("Caption", d["text"], height=220, key=f"text_{d['id']}")
            text_stats(text, d["platform"])
            note = st.text_input("Note for the agent (needed to reject)", key=f"note_{d['id']}",
                                 placeholder="e.g. Make it shorter and add a question at the end")
            graphic = rq.needs_graphic(d)
            b1, b2, b3 = st.columns(3)
            label = "Approve caption" if graphic else "Approve"
            if b1.button(label, key=f"approve_{d['id']}", type="primary", use_container_width=True):
                rq.human_edit(d["id"], text=text)
                if graphic:
                    with st.spinner("Creating the graphic…"):
                        try:
                            if d["image_url"] and not rq.graphic_spec(d):
                                rq.set_graphic(d["id"], d["image_url"])  # the agent attached its own image
                            else:
                                save_graphic(d)
                        except ValueError as e:
                            st.error(f"Couldn't create the graphic: {e}")
                            st.stop()
                    st.session_state.goto_section = "graphics"
                    flash(f"Caption #{d['id']} approved. Here's its graphic: approve it to schedule the post.")
                else:
                    rq.review(d["id"], approve=True, note=note or None)
                    if d["kind"] == "post":
                        finish(d["id"])
                    else:
                        flash(f"Reply #{d['id']} approved. Send it from the Approved tab.")
                st.rerun()
            if b2.button("Save", key=f"save_{d['id']}", use_container_width=True):
                rq.human_edit(d["id"], text=text)
                flash(f"Draft #{d['id']} saved.")
                st.rerun()
            if b3.button("Reject", key=f"reject_{d['id']}", use_container_width=True):
                if not note.strip():
                    st.error("Add a note so the agent knows what to change.")
                else:
                    rq.review(d["id"], approve=False, note=note.strip())
                    flash(f"Draft #{d['id']} rejected. Ask the agent to revise it.", "info")
                    st.rerun()
        with right:
            spec = rq.graphic_spec(d)
            if spec:
                if graphics.is_carousel(spec):
                    st.caption(f"Planned graphic: **carousel** · {len(spec.get('slides', []))} slides · "
                               f"“{(spec.get('slides') or [{}])[0].get('headline', '')}”")
                else:
                    st.caption(f"Planned graphic: **{spec.get('layout', 'question')}** layout · “{spec.get('headline', '')}”")
            show_image(d)
            notes_panel(d)


# ---------- step 2: graphic ----------

def single_editor(d: dict, spec: dict):
    """Manual fields for a one-image graphic. Keys include the plan, so they refresh after a change."""
    v = abs(hash(json.dumps(spec, sort_keys=True))) % 10**8
    options = graphics.LAYOUTS + ["carousel"]
    layout = st.selectbox("Layout", options, key=f"layout_{d['id']}_{v}",
                          index=options.index(spec.get("layout", "question")),
                          help="carousel: several slides (a PDF on LinkedIn, several images on Instagram/Facebook)")
    headline = st.text_input("Headline", spec.get("headline", ""), key=f"hl_{d['id']}_{v}")
    highlight = st.text_input("Highlight words (gold)", spec.get("highlight", ""), key=f"hi_{d['id']}_{v}",
                              help="Words from the headline to color gold (white on gold headlines; a gold bar on "
                                   "banner). Separate several phrases with commas.")
    label = st.text_input("Label", spec.get("label", ""), key=f"lb_{d['id']}_{v}",
                          help="list: gold tag · card: email subject · stat: the big number (e.g. 5K) · "
                               "quote: author · tip: bold title")
    items = st.text_area("List items (one per line, list layout)", "\n".join(spec.get("items") or []),
                         key=f"it_{d['id']}_{v}")
    subtext = st.text_area("Body text (card) / small word (stat)", spec.get("subtext", ""), key=f"st_{d['id']}_{v}")
    if st.button("Regenerate graphic", key=f"regen_{d['id']}"):
        item_list = [i.strip() for i in items.splitlines() if i.strip()]
        if layout == "carousel":  # start a carousel from this graphic: cover, one slide per item, closing slide
            tips = item_list or ([subtext] if subtext.strip() else ["Your first tip"])
            new = {"layout": "carousel", "title": headline,
                   "slides": [{"layout": "cover", "headline": headline or "Your title", "highlight": highlight}]
                   + [{"layout": "tip", "headline": t} for t in tips]
                   + [{"layout": "cta", "headline": "Save this post if you find it useful"}]}
        else:
            new = {"layout": layout, "headline": headline, "label": label, "subtext": subtext,
                   "highlight": highlight, "items": item_list or None}
        if layout == "list" and not new.get("items"):
            st.error("The list layout needs at least one item.")
        elif layout == "stat" and not label.strip():
            st.error("The stat layout needs a Label: the big number or word, e.g. 5K.")
        else:
            save_graphic(d, new)
            st.rerun()


def carousel_editor(d: dict, spec: dict):
    """Edit carousel slides in a table: one row per slide, in order. Add or delete rows to change the slides."""
    v = abs(hash(json.dumps(spec, sort_keys=True))) % 10**8
    title = st.text_input("Carousel title", spec.get("title", ""), key=f"ctitle_{d['id']}_{v}",
                          help="Shown as the document title on LinkedIn")
    rows = pd.DataFrame([{"layout": s.get("layout", "tip"), "headline": s.get("headline", ""),
                          "label": s.get("label", ""), "highlight": s.get("highlight", ""),
                          "subtext": s.get("subtext", ""), "items": "; ".join(s.get("items") or [])}
                         for s in spec.get("slides", [])],
                        columns=["layout", "headline", "label", "highlight", "subtext", "items"])
    edited = st.data_editor(
        rows, key=f"slides_{d['id']}_{v}", num_rows="dynamic", use_container_width=True, hide_index=True,
        column_config={
            "layout": st.column_config.SelectboxColumn("Layout", options=graphics.LAYOUTS, required=True,
                                                       default="tip", width="small"),
            "headline": st.column_config.TextColumn("Headline / text", width="large", required=True),
            "label": st.column_config.TextColumn("Label", help="tip: bold title · stat: big number · quote: author"),
            "highlight": st.column_config.TextColumn("Highlight (gold)"),
            "subtext": st.column_config.TextColumn("Small text", help="stat: the word across the number"),
            "items": st.column_config.TextColumn("List items", help="list layout: separate items with ;")})
    st.caption("One row per slide, top to bottom. Use cover first and cta last; add or delete rows to change "
               "the number of slides (2 to 10).")
    c1, c2 = st.columns(2)
    if c1.button("Regenerate slides", key=f"regen_c_{d['id']}", use_container_width=True):
        slides = []
        for r in edited.fillna("").to_dict("records"):
            slide = {k: str(r.get(k, "")).strip() for k in ("layout", "headline", "label", "highlight", "subtext")}
            items = [i.strip() for i in str(r.get("items", "")).split(";") if i.strip()]
            if items:
                slide["items"] = items
            if slide["headline"] or slide["layout"]:
                slides.append(slide)
        try:
            save_graphic(d, {"layout": "carousel", "title": title, "slides": graphics.clean_slides(slides)})
            st.rerun()
        except ValueError as e:
            st.error(str(e))
    if c2.button("Make it one image", key=f"single_{d['id']}", use_container_width=True):
        first = (spec.get("slides") or [{"layout": "question", "headline": title}])[0]
        save_graphic(d, {**first, "layout": first.get("layout") if first.get("layout") not in ("tip", "cta")
                         else "question"})
        st.rerun()


def canva_panel(d: dict):
    """Edit the graphic by hand in Canva, then bring the edited version back as the post's image."""
    with st.expander("Edit in Canva", expanded=bool(d.get("canva_design_id"))):
        if not canva_edit.connected():
            st.caption("Connect Canva on the Connections page to change colors, fonts or anything else by hand.")
            return
        if rq.slide_urls(d):
            st.caption("Canva editing works on single images. For carousels, change the slides above.")
            return
        if not d.get("canva_design_id"):
            st.caption("Opens this graphic in your Canva account so you can change colors, fonts or anything else.")
            if st.button("Send to Canva", key=f"canva_send_{d['id']}", disabled=not d.get("image_url")):
                with st.spinner("Sending the graphic to Canva…"):
                    try:
                        design_id, edit_url = canva_edit.send(d["image_url"], f"Post #{d['id']} ({pname(d['platform'])})",
                                                              d["platform"])
                        rq.set_canva_design(d["id"], design_id, edit_url)
                        flash(f"Graphic #{d['id']} is in Canva. Click Open in Canva to edit it.")
                        st.rerun()
                    except CanvaError as e:
                        st.error(f"Couldn't send it to Canva: {e}")
            return
        st.markdown("1. **Open in Canva** and make your changes (Canva saves them automatically).  \n"
                    "2. Come back and click **Use my Canva version**.")
        c1, c2 = st.columns(2)
        if d.get("design_link"):
            c1.link_button("Open in Canva", d["design_link"], use_container_width=True)
        if c2.button("Use my Canva version", key=f"canva_pull_{d['id']}", type="primary", use_container_width=True):
            with st.spinner("Bringing the design back from Canva…"):
                try:
                    path = canva_edit.pull_back(d["canva_design_id"], d["platform"], d["id"])
                    rq.set_graphic(d["id"], host_image(path), keep_canva=True)
                    flash(f"Graphic #{d['id']} now uses your Canva version.")
                    st.rerun()
                except CanvaError as e:
                    st.error(f"Couldn't get the design from Canva: {e}")
        st.caption("Changing the graphic with a note or Regenerate replaces the Canva version and starts fresh.")


def graphic_card(d: dict):
    spec = rq.graphic_spec(d) or {"layout": "question", "headline": ""}
    with st.container(border=True):
        left, right = st.columns([2, 3], gap="large")
        with left:
            show_image(d, all_slides=True)
        with right:
            draft_header(d)
            with st.expander("Caption (approved)"):
                st.markdown(d["text"].replace("\n", "  \n"))
            with st.expander("Change the graphic", expanded=bool(st.session_state.get(f"open_{d['id']}"))):
                # 1) Describe the change in your own words; Claude turns it into a new plan.
                note = st.text_area("Describe what you want", key=f"note_g_{d['id']}",
                                    placeholder="e.g. Make it a list of 4 tips, shorter headline, focus on email "
                                                "marketing. Or: make 'Check first' gold.")
                if st.button("Apply my note", key=f"apply_{d['id']}", type="primary",
                             disabled=not os.getenv("ANTHROPIC_API_KEY"),
                             help=None if os.getenv("ANTHROPIC_API_KEY") else "Needs ANTHROPIC_API_KEY"):
                    if not note.strip():
                        st.error("Write what you'd like to change first.")
                    else:
                        with st.spinner("Redesigning the graphic…"):
                            try:
                                plan = graphic_designer.revise_plan(d["text"], d["platform"], spec, note.strip())
                                summary = plan.pop("summary", "")
                                save_graphic(d, plan)
                                st.session_state[f"open_{d['id']}"] = True
                                flash(f"Graphic #{d['id']} updated: {summary}")
                                st.rerun()
                            except (graphic_designer.DesignError, ValueError) as e:
                                st.error(str(e))
                            except anthropic.AuthenticationError:
                                st.error("The Claude API key isn't valid. Check ANTHROPIC_API_KEY in Secrets.")
                            except anthropic.APIError as e:
                                st.error(f"Couldn't reach Claude: {getattr(e, 'message', e)}")
                st.caption("Or adjust the details yourself:")
                if graphics.is_carousel(spec):
                    carousel_editor(d, spec)
                else:
                    single_editor(d, spec)
            canva_panel(d)
            when, use_queue = when_choice(d, str(d["id"]))
            if BUFFER_READY and not CLOUDINARY_READY and (d.get("image_url") or "").startswith("data/"):
                st.warning("Add CLOUDINARY_URL so the image can be sent to Buffer (see Connections).")
            if st.button("Preview post", key=f"gpreview_{d['id']}", icon=":material/visibility:"):
                preview_dialog({**d, "suggested_time": when})
            b1, b2 = st.columns(2)
            go = "Approve & schedule" if BUFFER_READY else "Approve graphic"
            if b1.button(go, key=f"gapprove_{d['id']}", type="primary", use_container_width=True):
                rq.human_edit(d["id"], suggested_time=when)
                rq.set_status(d["id"], "approved")
                with st.spinner("Uploading and scheduling…"):
                    finish(d["id"], use_queue=use_queue)
                st.session_state.goto_section = "scheduled" if BUFFER_READY else "approved"
                st.rerun()
            if b2.button("Back to caption", key=f"gback_{d['id']}", use_container_width=True):
                rq.send_back_to_pending(d["id"])
                st.rerun()
            notes_panel(d)


# ---------- approved, not yet scheduled ----------

def approved_card(d: dict):
    with st.container(border=True):
        left, right = st.columns([3, 2], gap="large")
        with left:
            draft_header(d)
            if d["kind"] == "reply":
                st.markdown(f"**Comment:** “{d['comment_text']}”")
            st.markdown(d["text"].replace("\n", "  \n"))
            when = parse_time(d["suggested_time"])
            if d["kind"] == "post" and when:
                st.caption(f"Suggested time: {when:%a %d %b %Y, %I:%M %p}")
            if d["kind"] == "post" and st.button("Preview", key=f"apreview_{d['id']}", icon=":material/visibility:"):
                preview_dialog(d)
            cols = st.columns(3)
            if d["kind"] == "post":
                if cols[0].button("Schedule in Buffer", key=f"buf_{d['id']}", type="primary",
                                  disabled=not BUFFER_READY, use_container_width=True):
                    finish(d["id"])
                    st.rerun()
                if cols[1].button("Add to Buffer queue", key=f"bufq_{d['id']}", disabled=not BUFFER_READY,
                                  use_container_width=True):
                    finish(d["id"], use_queue=True)
                    st.rerun()
            elif cols[0].button("Send reply", key=f"rep_{d['id']}", type="primary", disabled=not META_READY,
                                use_container_width=True):
                try:
                    flash(publishing.send_reply(d["id"]))
                except publishing.PublishError as e:
                    flash(f"Couldn't send #{d['id']}: {e}", "error")
                st.rerun()
            if cols[2].button("Back to review", key=f"back_{d['id']}", use_container_width=True):
                rq.send_back_to_pending(d["id"])
                st.rerun()
            if d["kind"] == "post" and not BUFFER_READY:
                st.caption("Add BUFFER_API_KEY (Connections page) to schedule from here.")
            if d["kind"] == "reply" and not META_READY:
                st.caption("Replies are sent through the Facebook & Instagram connection (Connections page).")
        with right:
            show_image(d)
            notes_panel(d)


# ---------- page ----------

st.title("Review queue")
show_flash()
counts = rq.counts()
k = st.columns(5)
k[0].metric("Captions to review", counts["pending"])
k[1].metric("Graphics to review", counts["design_review"])
k[2].metric("Approved, not scheduled", counts["approved"])
k[3].metric("Scheduled / published", counts["scheduled"] + counts["published"])
k[4].metric("Failed", counts["failed"])
if not BUFFER_READY:
    st.caption("Buffer isn't connected yet: approved posts wait in the Approved tab. Set it up on Connections.")
platform_filter = st.pills("Platforms", PLATFORMS, selection_mode="multi", default=PLATFORMS,
                           format_func=pname) or PLATFORMS


def filtered(*statuses: str) -> list[dict]:
    rows = [d for s in statuses for d in rq.list_drafts(status=s, limit=200)]
    return [d for d in sorted(rows, key=lambda r: r["id"]) if d["platform"] in platform_filter]


# A remembered selector instead of st.tabs: tabs jump back to the first one after every click.
SECTIONS = {"captions": f"1 · Captions ({counts['pending']})", "graphics": f"2 · Graphics ({counts['design_review']})",
            "approved": f"Approved ({counts['approved']})",
            "scheduled": f"Scheduled ({counts['scheduled'] + counts['published']})", "history": "History"}
if st.session_state.get("review_section") is None:
    st.session_state.review_section = "captions"
if "goto_section" in st.session_state:
    st.session_state.review_section = st.session_state.pop("goto_section")
section = st.segmented_control("Section", list(SECTIONS), format_func=SECTIONS.get, key="review_section",
                               label_visibility="collapsed") or "captions"

if section == "captions":
    drafts = filtered("pending")
    if not drafts:
        st.success("No captions to review. Ask the AI agent in the left panel to write a post.")
        if st.button("Load demo drafts", help="Adds 4 example drafts so you can try the review flow."):
            sys.path.insert(0, str(ROOT / "scripts"))
            from seed_demo_drafts import seed_demo
            flash(f"Added {seed_demo()} demo drafts.")
            st.rerun()
    for d in drafts:
        caption_card(d)

elif section == "graphics":
    drafts = filtered("design_review")
    if not drafts:
        st.info("No graphics to review. They appear here after you approve a caption.")
    for d in drafts:
        graphic_card(d)

elif section == "approved":
    drafts = filtered("approved")
    if not drafts:
        st.info("Nothing waiting. Approved posts are scheduled in Buffer automatically when it's connected.")
    for d in drafts:
        approved_card(d)

elif section == "scheduled":
    drafts = filtered("scheduled", "published")
    if not drafts:
        st.info("No scheduled posts yet.")
    for d in reversed(drafts):
        with st.container(border=True):
            c1, c2 = st.columns([4, 1])
            when = parse_time(d["suggested_time"])
            c1.markdown(f"**{pname(d['platform'])} #{d['id']}** · {d['status']}"
                        + (f" · {when:%a %d %b, %I:%M %p}" if when else ""))
            c1.caption(d["text"][:160] + ("…" if len(d["text"]) > 160 else ""))
            if c1.button("Preview", key=f"preview_{d['id']}", icon=":material/visibility:"):
                preview_dialog(d)
            with c2:
                slides = rq.slide_urls(d)
                if d.get("image_url"):
                    _image(d["image_url"])
                if d.get("pdf_url"):
                    st.caption(f"PDF carousel · {len(slides)} slides")
                    st.link_button("Open PDF", d["pdf_url"], use_container_width=True)
                elif slides:
                    st.caption(f"Carousel · {len(slides)} images")
                elif not d.get("image_url"):
                    st.caption("Text only (no graphic)")
    if drafts and BUFFER_READY:
        st.link_button("Open Buffer", "https://publish.buffer.com")

else:
    rows = [d for d in rq.list_drafts(limit=500) if d["platform"] in platform_filter]
    if rows:
        hist = pd.DataFrame(rows)[["id", "status", "kind", "platform", "media_type", "text", "predicted_engagement",
                                   "suggested_time", "reviewer_note", "external_id", "updated_at"]]
        status_filter = st.multiselect("Status", rq.STATUSES, default=rq.STATUSES)
        st.dataframe(hist[hist["status"].isin(status_filter)], hide_index=True, use_container_width=True,
                     column_config={"predicted_engagement": st.column_config.NumberColumn(format="percent"),
                                    "text": st.column_config.TextColumn(width="large")})
        stuck = [d for d in rows if d["status"] in ("rejected", "failed")]
        if stuck:
            pick = st.selectbox("Send a rejected or failed draft back to review", [None] + [d["id"] for d in stuck],
                                format_func=lambda i: "Choose…" if i is None else f"#{i}")
            picked = next((d for d in stuck if d["id"] == pick), None)
            b1, b2, _ = st.columns([1, 1.3, 2])
            if pick and b1.button("Back to review", use_container_width=True):
                rq.send_back_to_pending(pick)
                st.rerun()
            # A failed schedule keeps its approved caption and graphic: just try Buffer again.
            if picked and picked["status"] == "failed" and b2.button("Try scheduling again", type="primary",
                                                                     use_container_width=True):
                rq.set_status(pick, "approved")
                st.session_state.goto_section = "approved"
                flash(f"Draft #{pick} is back in Approved. Schedule it from there.", "info")
                st.rerun()
    else:
        st.info("No drafts yet.")
