"""Graph validator tests — pure-Python, no DB.

Covers the synchronous checks in :func:`core.chatbots.graph.validate_graph`:
cycle detection, unknown node type, empty graph acceptance, orphan
graph acceptance. Connect-flow chain-depth is a separate DB-bound
check tested in ``test_graph_validator_db.py`` (Step 6 territory).
"""

from __future__ import annotations

import pytest

from src.app.core.chatbots.exceptions import InvalidGraph
from src.app.core.chatbots.graph import NODE_TYPES, validate_for_publish, validate_graph
from src.app.core.chatbots.schemas import ChatbotEdge, ChatbotGraph, ChatbotNode


def _node(id_: str, type_: str) -> ChatbotNode:
    return ChatbotNode(id=id_, type=type_, config={})


def _edge(id_: str, src: str, tgt: str, label: str | None = None) -> ChatbotEdge:
    return ChatbotEdge(id=id_, source=src, target=tgt, label=label)


def test_empty_graph_allowed() -> None:
    """A brand-new bot has no nodes until the operator drops one."""
    validate_graph(ChatbotGraph())


def test_single_node_allowed() -> None:
    graph = ChatbotGraph(nodes=[_node("n1", "text_button")], edges=[])
    validate_graph(graph)


def test_linear_flow_allowed() -> None:
    graph = ChatbotGraph(
        nodes=[
            _node("a", "text_button"),
            _node("b", "ask_question"),
            _node("c", "handoff_to_human"),
        ],
        edges=[_edge("e1", "a", "b"), _edge("e2", "b", "c")],
    )
    validate_graph(graph)


def test_branch_flow_allowed() -> None:
    graph = ChatbotGraph(
        nodes=[
            _node("a", "text_button"),
            _node("b1", "ask_question"),
            _node("b2", "handoff_to_human"),
        ],
        edges=[
            _edge("e1", "a", "b1", label="button_1"),
            _edge("e2", "a", "b2", label="button_2"),
        ],
    )
    validate_graph(graph)


def test_cycle_rejected() -> None:
    graph = ChatbotGraph(
        nodes=[
            _node("a", "text_button"),
            _node("b", "ask_question"),
            _node("c", "add_tag"),
        ],
        edges=[
            _edge("e1", "a", "b"),
            _edge("e2", "b", "c"),
            _edge("e3", "c", "a"),  # cycle
        ],
    )
    with pytest.raises(InvalidGraph, match="cycle"):
        validate_graph(graph)


def test_self_loop_rejected() -> None:
    graph = ChatbotGraph(
        nodes=[_node("a", "ask_question")],
        edges=[_edge("e1", "a", "a", label="answered")],
    )
    with pytest.raises(InvalidGraph, match="cycle"):
        validate_graph(graph)


def test_unknown_node_type_rejected() -> None:
    graph = ChatbotGraph(
        nodes=[_node("a", "future_node_type_that_doesnt_exist")],
        edges=[],
    )
    with pytest.raises(InvalidGraph, match="unknown type"):
        validate_graph(graph)


def test_every_declared_node_type_registers_cleanly() -> None:
    """Every node type from the Decision-5 palette validates on its own."""
    for t in NODE_TYPES:
        graph = ChatbotGraph(nodes=[_node("n1", t)], edges=[])
        validate_graph(graph)


def test_node_type_registry_has_25_types() -> None:
    """Guardrail against silent additions. If this breaks intentionally,
    bump the number here (25 = the 24 original types + Send Message)."""
    assert len(NODE_TYPES) == 25


def test_pydantic_rejects_duplicate_node_ids() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="duplicate node ids"):
        ChatbotGraph(
            nodes=[_node("a", "text_button"), _node("a", "ask_question")],
            edges=[],
        )


def test_pydantic_rejects_edge_pointing_to_missing_node() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="not in nodes"):
        ChatbotGraph(
            nodes=[_node("a", "text_button")],
            edges=[_edge("e1", "a", "b")],
        )


# --- Publish-time message checks -------------------------------------------


def _graph_with(type_: str, config: dict) -> ChatbotGraph:
    return ChatbotGraph(nodes=[ChatbotNode(id="n1", type=type_, config=config)], edges=[])


_OK_BUTTONS = {"body": "Pick", "buttons": [{"id": "a", "title": "Yes"}, {"id": "b", "title": "No"}]}
_OK_MEDIA = {"type": "image", "file_key": "o/chatbots/media/x.png", "mime_type": "image/png"}
_OK_LIST = {
    "body": "Pick",
    "button_text": "Choose",
    "sections": [{"title": "Options", "rows": [{"id": "a", "title": "Sales"}]}],
}


def test_publish_accepts_valid_message_steps() -> None:
    validate_for_publish(_graph_with("send_message", {"body": "Thanks!"}))
    validate_for_publish(_graph_with("send_message", {"body": "", "media": _OK_MEDIA}))
    validate_for_publish(_graph_with("text_button", _OK_BUTTONS))
    validate_for_publish(_graph_with("media_button", {**_OK_BUTTONS, "header_media": _OK_MEDIA}))
    validate_for_publish(_graph_with("list", _OK_LIST))
    validate_for_publish(_graph_with("template", {"template_id": "t1"}))


@pytest.mark.parametrize(
    ("type_", "config", "reason"),
    [
        ("text_button", {**_OK_BUTTONS, "body": ""}, "message is empty"),
        (
            "text_button",
            {"body": "x", "buttons": [{"id": "a", "title": "A" * 21}]},
            "longer than 20",
        ),
        (
            "text_button",
            {"body": "x", "buttons": [{"id": "a", "title": "Yes"}, {"id": "b", "title": "yes"}]},
            "both labelled",
        ),
        ("media_button", {**_OK_BUTTONS, "header_media": {"type": "image"}}, "upload"),
        ("list", {**_OK_LIST, "button_text": ""}, "menu button label"),
        (
            "list",
            {**_OK_LIST, "sections": [{"title": "S", "rows": [{"id": "a", "title": "B" * 25}]}]},
            "longer than 24",
        ),
        (
            "list",
            {
                **_OK_LIST,
                "sections": [
                    {"title": "S", "rows": [{"id": "a", "title": "A", "description": "d" * 73}]}
                ],
            },
            "description",
        ),
        (
            "list",
            {
                **_OK_LIST,
                "sections": [
                    {"title": "S", "rows": [{"id": f"r{i}", "title": f"R{i}"} for i in range(11)]}
                ],
            },
            "at most 10",
        ),
        (
            "list",
            {
                **_OK_LIST,
                "sections": [
                    _OK_LIST["sections"][0],
                    {"title": "", "rows": [{"id": "b", "title": "B"}]},
                ],
            },
            "needs a title",
        ),
        ("template", {"template_id": None}, "choose a template"),
        ("send_message", {"body": " ", "media": None}, "message, a file, or both"),
        ("send_message", {"body": "x" * 1025, "media": _OK_MEDIA}, "when a file is attached"),
        ("send_message", {"body": "hi", "media": {"type": "image"}}, "upload it again"),
        ("catalog_message", {}, "aren't available"),
    ],
)
def test_publish_rejects_broken_message_steps(type_: str, config: dict, reason: str) -> None:
    with pytest.raises(InvalidGraph, match=reason):
        validate_for_publish(_graph_with(type_, config))
