"""Research's own page limit (``Bounds.page_chars``, R2 ``PAGE_CHARS``), not chat's cap.

Chat's cap (``web_fetch.max_text_chars`` within ``agent.max_tool_result_chars``) fits a chat tool
result, so a research note built on it read only each page's opening. The executor now renders
each page with ``web_fetch.render_page(limit=bounds.page_chars)``. Chat's output is pinned in
``tests/test_web_fetch_pinned.py``. Stubs only, as in ``tests/test_research_executor.py``.
"""

from __future__ import annotations

import json
import pathlib
import re

import pytest

from program import config
from program.artifacts import research_note
from program.engine import history, prompt
from program.memory import research_runs
from program.research import executor, texts
from program.research.executor import Bounds
from program.tools import web_fetch
from tests.test_research_executor import TOPIC, Model, Web, results, world  # noqa: F401 (fixture)

REPO = pathlib.Path(__file__).resolve().parents[1]
TRUNCATED = "[Truncated to the first {} characters of the page.]"


def words(n_chars, tag):
    """Distinct, checkable text: ``tag-0 tag-1 …`` cut to ``n_chars``."""
    out, i = [], 0
    while sum(len(w) + 1 for w in out) < n_chars:
        out.append(f"{tag}-{i}")
        i += 1
    return " ".join(out)[:n_chars]


def html_page(url, text, title="T"):
    body = f"<html><head><title>{title}</title></head><body><p>{text}</p></body></html>"
    return web_fetch.FetchedPage(url=url, final_url=url, status_code=200, content_type="text/html",
                                 body=body.encode())


def write_message(world):  # noqa: F811
    (_, messages, _), = world.model.of("write")
    return messages[1]["content"]


def test_a_page_longer_than_chats_cap_reaches_the_write_call_whole(world):  # noqa: F811
    text = words(12_000, "alpha")
    url = "https://site1.example/page"
    world.web.pages = {url: html_page(url, text)}
    chat = web_fetch.render_page(html_page(url, text))
    assert "[Truncated to the first" in chat and len(chat) < 4_000   # chat sees the opening only

    result = executor.run(TOPIC)
    sent = write_message(world)
    assert result.status == "written"
    assert text in sent
    assert "[Truncated to the first" not in sent.split("[S2]")[0]


def test_a_page_past_the_limit_is_cut_with_render_pages_own_line_and_nothing_new(world):  # noqa: F811
    limit = Bounds().page_chars
    text = words(limit + 5_000, "beta")
    url = "https://site1.example/page"
    world.web.pages = {url: html_page(url, text)}
    executor.run(TOPIC)
    sent = write_message(world)
    first = sent.split("[S2]")[0]
    assert TRUNCATED.format(limit) in first
    kept = text[:limit].rstrip()
    assert kept + "…" in first and text[:limit + 50] not in first
    # the only marker is render_page's own: the framed page is exactly render_page at the limit
    rendered = web_fetch.render_page(html_page(url, text), limit=limit)
    assert texts.page_frame(1, url, rendered) in sent


def test_page_chars_is_a_bound_recorded_in_the_run(world):  # noqa: F811
    url = "https://site1.example/page"
    world.web.pages = {url: html_page(url, words(2_000, "gamma"))}
    result = executor.run(TOPIC, Bounds(page_chars=500))
    assert result.record["bounds"]["values"]["page_chars"] == 500
    assert TRUNCATED.format(500) in write_message(world)
    stored = executor.store(result)
    row = research_runs.get(stored.run_id)
    assert json.loads(row["record"])["bounds"]["values"]["page_chars"] == 500
    assert Bounds().to_dict()["page_chars"] == 15_000


def test_the_research_path_never_consults_chats_cap(world, monkeypatch):  # noqa: F811
    def refuse():
        raise AssertionError("research read chat's web_fetch cap")
    monkeypatch.setattr(config, "web_fetch_max_text_chars", refuse)
    monkeypatch.setattr(config, "agent_max_tool_result_chars", refuse)
    assert executor.run(TOPIC).status == "written"


@pytest.mark.parametrize("value", [0, -1])
def test_a_page_limit_below_one_is_refused(value):
    with pytest.raises(ValueError, match="page limit"):
        Bounds(page_chars=value)


def test_the_limit_is_not_a_config_key():
    defaults = (REPO / "config" / "defaults.toml").read_text()
    assert "page_chars" not in defaults
    assert "page_chars" not in (REPO / "program" / "config.py").read_text()


# --- The arithmetic: four full pages against num_ctx and ollama.timeout_seconds ---------------

#: Measured 2026-09-01 (gemma4:26b, num_ctx 32,768), quoted in defaults.toml's in-flight grace
#: comment: "first call 19.1 + 132.8 + 2048/22.2". 132.8 s was the prompt eval of 30,167 tokens
#: (changelog/2026-09-01-idle-close-conversations.md), 227.2 tokens a second.
LOAD_SECONDS = 19.1
PROMPT_EVAL_PER_SECOND = 30_167 / 132.8
GENERATION_PER_SECOND = 22.2


def test_the_measured_rates_are_the_ones_defaults_toml_quotes():
    defaults = (REPO / "config" / "defaults.toml").read_text()
    assert "first call 19.1 + 132.8 + 2048/22.2" in defaults


def worst_case_write_prompt_chars() -> int:
    """The write call's prompt at its largest: four pages full to ``page_chars``, each from a
    2,000-character URL redirected to another, with a long title and a capped download; the
    longest topic; soul.md and operational.md at their ceilings. STATED ASSUMPTION: a URL is at
    most ``research_note.URL_MAX_CHARS`` (2,000) characters; nothing caps a search result's URL
    before render_page's header."""
    limit = Bounds().page_chars
    url_len = research_note.URL_MAX_CHARS
    frames = []
    for n in range(1, 5):
        url = f"https://a{n}.example/" + "a" * (url_len - len(f"https://a{n}.example/"))
        final = f"https://b{n}.example/" + "b" * (url_len - len(f"https://b{n}.example/"))
        body = f"<html><head><title>{'T' * 500}</title></head><body><p>{words(limit * 2, 'w')}"
        page = web_fetch.FetchedPage(url=url, final_url=final, status_code=200,
                                     content_type="text/html", body=(body + "</p>").encode(),
                                     hops=["h"] * 10, truncated_download=True)
        frames.append(({"url": url}, web_fetch.render_page(page, limit=limit)))
    user = executor._frame_pages(frames)
    system = prompt.build_system_prompt(texts.write_block("t" * research_note.TOPIC_MAX_CHARS))
    authored = len(prompt.load_soul()) + len(prompt.load_operational())
    to_ceilings = prompt.SOUL_MAX_CHARS + prompt.OPERATIONAL_MAX_CHARS - authored
    return len(system) + max(0, to_ceilings) + len(user)


def test_four_full_pages_fit_num_ctx_at_three_characters_a_token():
    chars = worst_case_write_prompt_chars()
    output = config.history_output_reserve_tokens()
    num_ctx = int(config.model_options()["num_ctx"])
    assert chars / 3.0 + output <= num_ctx, (chars, output, num_ctx)


def test_four_full_pages_drop_no_page_under_the_budgets_own_estimate():
    """At the budget's 4.0 characters a token, plan_budget keeps all four pages."""
    chars = worst_case_write_prompt_chars()
    assert not history.plan_budget(system_prompt_chars=chars).over_committed


def test_the_write_call_fits_ollamas_timeout_at_the_measured_rates():
    tokens = worst_case_write_prompt_chars() / 3.0
    seconds = (LOAD_SECONDS + tokens / PROMPT_EVAL_PER_SECOND
               + config.history_output_reserve_tokens() / GENERATION_PER_SECOND)
    assert seconds <= config.ollama_timeout_seconds(), seconds


def test_the_design_states_the_research_limit():
    design = (REPO / "docs" / "RESEARCH_DESIGN.md").read_text()
    row = next(line for line in design.splitlines() if line.startswith("| `PAGE_CHARS` |"))
    assert "15,000" in row and re.search(r"render_page\(limit", row)
