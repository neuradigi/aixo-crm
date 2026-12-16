"""``fill_whatsapp_body`` — the text stored in the chat for a template
send is what the customer received, never raw placeholders.

Pure-Python — no Meta, no DB.
"""

from __future__ import annotations

from src.app.core.integrations.whatsapp.meta_variables import fill_whatsapp_body


def test_positional_body_fills_each_slot():
    assert fill_whatsapp_body("Hi {{1}}, from {{2}}", {1: "Ajay", 2: "Ajay OG"}) == (
        "Hi Ajay, from Ajay OG"
    )


def test_named_body_is_numbered_then_filled():
    # A body kept in the CRM's named form numbers its variables in order
    # of first appearance — the same order the send fills them in.
    body = "Hi {{contact.first_name}}, {{org.name}} here. Bye {{contact.first_name}}"
    assert fill_whatsapp_body(body, {1: "Ajay", 2: "Ajay OG"}) == (
        "Hi Ajay, Ajay OG here. Bye Ajay"
    )


def test_empty_body_stays_empty():
    assert fill_whatsapp_body(None, {1: "x"}) == ""
