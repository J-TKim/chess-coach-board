from __future__ import annotations

import json

import httpx

from server import config

NOT_CONFIGURED = (
    "Cloud games are off: set SUPABASE_URL and SUPABASE_PUBLISHABLE_KEY (see the README's "
    "Cloud games section), then restart the board."
)
_MAX_LIMIT = 200


class SupabaseError(RuntimeError):
    pass


def is_configured() -> bool:
    return bool(config.SUPABASE_URL and config.SUPABASE_PUBLISHABLE_KEY)


def _rpc(name: str, args: dict):
    try:
        resp = httpx.post(
            f"{config.SUPABASE_URL}/rest/v1/rpc/{name}",
            json=args,
            headers={"apikey": config.SUPABASE_PUBLISHABLE_KEY},
            timeout=config.SUPABASE_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise SupabaseError(f"Could not reach Supabase: {exc}") from exc
    if resp.status_code in (401, 403):
        raise SupabaseError(
            f"Supabase refused the key (HTTP {resp.status_code}). Check SUPABASE_PUBLISHABLE_KEY."
        )
    if resp.status_code == 404:
        raise SupabaseError(
            f"Supabase has no {name} function. Apply the chess-event-log migrations first."
        )
    if resp.status_code >= 400:
        raise SupabaseError(f"Supabase error (HTTP {resp.status_code}): {resp.text[:200]}")
    try:
        return resp.json()
    except json.JSONDecodeError as exc:
        raise SupabaseError("Supabase returned an unreadable response.") from exc


def list_games(filters: dict, *, limit: int, offset: int) -> dict:
    return _rpc(
        "chess_list_games",
        {
            "p_filter": filters,
            "p_limit": min(max(1, limit), _MAX_LIMIT),
            "p_offset": max(0, offset),
        },
    )


def get_game(game_id: str) -> dict | None:
    return _rpc("chess_get_game", {"p_game_id": game_id})
