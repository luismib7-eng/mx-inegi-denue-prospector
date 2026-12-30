"""Apify orchestrator: input -> INEGI DENUE API v1 -> flat business leads charged per `business-lead`."""

from __future__ import annotations

import logging
import os

from apify import Actor
from pydantic import ValidationError

from .models import ActorInput
from .scraper import DenueAuthError, DenueClient, DenueError, KvCache, iter_leads, make_client, now_mx

EVENT_NAME = "business-lead"
TOKEN_ENV = "INEGI_DENUE_TOKEN"
CACHE_STORE = "mx-denue-cache"

logging.getLogger("httpx").setLevel(logging.WARNING)


def resolve_token(cfg: ActorInput) -> tuple[str | None, str]:
    """User token (input `inegiToken`) wins; otherwise the Actor's secret env var. Returns (token, source)."""
    if cfg.inegi_token:
        return cfg.inegi_token, "input inegiToken"
    env = (os.environ.get(TOKEN_ENV) or "").strip()
    return (env, f"env {TOKEN_ENV}") if env else (None, "none")


async def main() -> None:
    async with Actor:
        try:
            cfg = ActorInput.model_validate(await Actor.get_input() or {})
        except ValidationError as exc:
            err = exc.errors()[0]
            loc = ".".join(map(str, err["loc"])) or "input"
            await Actor.fail(status_message=f"Invalid input ({loc}): {err['msg']}")
            return

        token, source = resolve_token(cfg)
        if not token:
            await Actor.fail(status_message=f"No INEGI DENUE token: set the secret env var {TOKEN_ENV} or pass "
                                            "'inegiToken' (free at https://www.inegi.org.mx/app/api/denue/tokenVerify/tokenverify.html).")
            return
        Actor.log.info("Mode=%s keyword=%r state=%s maxResults=%d (token from %s)",
                       cfg.search_mode.value, cfg.keyword, cfg.state_code or "00", cfg.max_results, source)

        store = await Actor.open_key_value_store(name=CACHE_STORE)
        pushed = 0
        stopped = False
        async with make_client() as http:
            client = DenueClient(http, token, cache=KvCache(store))
            try:
                async for lead in iter_leads(client, cfg, scraped_at=now_mx().isoformat()):
                    charge = await Actor.push_data(lead.model_dump(mode="json"), charged_event_name=EVENT_NAME)
                    pushed += 1
                    if charge is not None and charge.event_charge_limit_reached:
                        Actor.log.info("Max charge limit reached after %d leads; stopping cleanly.", pushed)
                        stopped = True
                        break
            except DenueAuthError as exc:
                await Actor.fail(status_message=str(exc))
                return
            except DenueError as exc:
                Actor.log.error("DENUE request failed: %s", exc)
                if pushed == 0:
                    await Actor.fail(status_message=f"INEGI DENUE API did not answer: {exc}")
                    return
                await Actor.set_status_message(f"Partial: {pushed} leads before DENUE error: {exc}", is_terminal=True)
                return
            Actor.log.info("DENUE requests: %d, cache hits: %d.", client.requests_made, client.cache_hits)

        if stopped:
            msg = f"Stopped at charge limit after {pushed} business leads."
        elif pushed == 0:
            msg = "No DENUE establishments matched (no charge). Try a broader keyword, another state or a larger radius."
        else:
            msg = f"Done: {pushed} business leads from INEGI DENUE."
        await Actor.set_status_message(msg, is_terminal=True)
