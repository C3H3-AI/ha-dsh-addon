"""Entity exposure / privacy gate for the DeepSeek Harness integration.

Adapted from ha_claw's entity_privacy.py: when the integration is about to
hand Home Assistant device state (or a device write) to the DSH agent, it must
first ask the same question HA's voice assistant does — is this entity
exposed?  ``async_should_expose`` reads the assistant's expose configuration,
so the user controls it from Settings > Voice assistants > Expose.

Anything not exposed is refused with a hint pointing at the same settings
page, mirroring claw's ``privacy_blocked_response``.
"""

from __future__ import annotations

from homeassistant.components.homeassistant import async_should_expose
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm

EXPOSE_PATH = "Settings > Voice assistants > Expose > Add entity"


def assistant_id(llm_context: llm.LLMContext | None) -> str:
    """Return the assistant id to check exposure against."""
    assistant = getattr(llm_context, "assistant", None) if llm_context else None
    return assistant or "conversation"


def entity_is_exposed(
    hass: HomeAssistant,
    entity_id: str,
    llm_context: llm.LLMContext | None = None,
) -> bool:
    """True when ``entity_id`` is exposed to the voice assistant."""
    return async_should_expose(hass, assistant_id(llm_context), entity_id)


def privacy_blocked_response(
    entity_id: str, *, hint: str | None = None
) -> dict:
    """A structured refusal for an entity that is not exposed."""
    resp: dict = {
        "success": False,
        "error": f"Entity not exposed to assistant: {entity_id}",
        "privacy_blocked": True,
        "expose_path": EXPOSE_PATH,
    }
    if hint:
        resp["hint"] = hint
    return resp


def domain_unexposed_response(
    hass: HomeAssistant,
    entity_id: str,
    domain: str,
    llm_context: llm.LLMContext | None = None,
) -> dict | None:
    """If the domain has unexposed entities, explain why the lookup failed.

    Mirrors claw's helper: when the lookup for ``entity_id`` misses but other
    entities of the same domain exist and are not exposed, the failure is a
    privacy block, not a typo.
    """
    unexposed = [
        state.entity_id
        for state in hass.states.async_all()
        if state.entity_id.startswith(f"{domain}.")
        and not entity_is_exposed(hass, state.entity_id, llm_context)
    ]
    if unexposed:
        return {
            "success": False,
            "error": f"Entity not found: {entity_id}",
            "privacy_blocked": True,
            "expose_path": EXPOSE_PATH,
            "hint": f"{len(unexposed)} unexposed {domain} entities exist",
        }
    return None


def filter_exposed_entities(
    hass: HomeAssistant,
    entity_ids: list[str],
    llm_context: llm.LLMContext | None = None,
) -> list[str]:
    """Return only the entity ids the user has exposed to the assistant."""
    return [
        entity_id
        for entity_id in entity_ids
        if entity_is_exposed(hass, entity_id, llm_context)
    ]
