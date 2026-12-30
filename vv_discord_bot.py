# -*- coding: utf-8 -*-
"""
vv_discord_bot.py — Standalone Discord slash-command bot for VerseView Detector.

This script is launched as a subprocess by the main VerseView app when the user
clicks "Start Bot". It has NO GUI, NO selenium, and NO engine — it only speaks
to the vv_bot_bridge HTTP server (default port 50011) running inside the main
app, which performs the real actions.

Because the bridge now runs for the WHOLE app lifetime (not just while the engine
is running), this bot can be online and useful even when the engine is stopped —
that is what makes remote power-on (/start) possible from a phone or another PC.

Environment variables (set by the parent process):
    VV_BOT_TOKEN   — Discord bot token (required)
    VV_HOST        — Bridge host, default 127.0.0.1
    VV_PORT        — Bridge port, default 50011
    VV_GUILD_ID    — (optional) Discord server ID for instant slash-command sync

Slash commands:
    /start         — Power on the VerseView engine on the host machine
    /stop          — Power off the engine
    /verse <ref>   — Present a Bible reference and post a control panel
    /clear         — Clear the verse off the screen (panic / blank)
    /present       — Re-present the current verse
    /next          — Navigate to the next verse
    /prev          — Navigate to the previous verse
    /close         — Close the current presentation
    /status        — Show engine / connection state
"""

import os
import sys
import asyncio
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
import re
from desktop_bot_process import bridge_request, emit, owned_lifetime, verification_main

if os.getenv('VV_BOT_VERIFY') == '1':
    verification_main()
    raise SystemExit(0)

# Force UTF-8 on Windows BEFORE logging is configured.
# cp1252 (Windows default pipe encoding) cannot encode emoji and will crash.
for _stream_name in ("stdout", "stderr"):
    _stream = getattr(sys, _stream_name, None)
    if _stream and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

import discord
from discord import app_commands
from typing import Optional, Tuple

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [discord-bot] %(levelname)s %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger(__name__)

# ── Config from env ───────────────────────────────────────────────────────────
TOKEN    = os.environ.get("VV_BOT_TOKEN", "").strip()
HOST     = os.environ.get("VV_HOST", "127.0.0.1").strip()
PORT     = int(os.environ.get("VV_PORT", "50011"))
# VV_GUILD_ID: required Discord server ID for scoped slash command sync and authorization.
# Get your server ID: Discord → Server Settings → enable Developer Mode → right-click server → Copy ID
GUILD_ID = os.environ.get("VV_GUILD_ID", "").strip()

if not TOKEN:
    logger.error("VV_BOT_TOKEN is not set — cannot start Discord bot.")
    sys.exit(1)

BRIDGE_BASE = f"http://{HOST}:{PORT}"


def _guild_configuration(value: str):
    value = (value or '').strip()
    if not value:
        return None, 'Set the Discord server ID in Settings before using bot controls.'
    if not value.isdecimal() or not 0 < int(value) < 2**64:
        return None, 'The Discord server ID in Settings is invalid. Enter the numeric ID of the intended server.'
    return discord.Object(id=int(value)), ''


_GUILD_OBJ, _GUILD_CONFIG_ERROR = _guild_configuration(GUILD_ID)


# ── Bridge helpers ─────────────────────────────────────────────────────────────

def _bridge(endpoint: str, params: Optional[dict] = None, timeout: int = 8) -> Tuple[int, str]:
    """
    Call a vv_bot_bridge endpoint synchronously.
    Returns (http_status_code, body_text).
    Never raises — connection errors return (0, error_message).
    """
    return bridge_request(BRIDGE_BASE, endpoint, params, timeout)


async def _call(endpoint: str, params: Optional[dict] = None, timeout: int = 8) -> Tuple[int, str]:
    """Async wrapper so bridge calls never block the Discord event loop."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, lambda: _bridge(endpoint, params, timeout))


async def _require_configured_guild(interaction: discord.Interaction) -> bool:
    """Fail closed before any bot action outside the configured Discord server."""
    if _GUILD_CONFIG_ERROR:
        reason = _GUILD_CONFIG_ERROR
    elif interaction.guild_id is None:
        reason = 'Discord bot controls cannot be used in direct messages. Use the configured server.'
    elif not _GUILD_OBJ or interaction.guild_id != _GUILD_OBJ.id:
        reason = 'This bot is restricted to its configured Discord server.'
    else:
        return True
    await interaction.response.send_message(f'⛔ {reason}', ephemeral=True)
    return False


def _reply(status: int, body: str) -> str:
    """Turn a bridge response into a human-friendly Discord message."""
    if status == 200:
        return f"✅ {body}"
    if status == 503:
        # Bridge is reachable but the engine/driver isn't ready.
        return f"⚠️ {body or 'VerseView is not connected — start the engine first (/start).'}"
    if status == 0:
        return f"❌ Could not reach the VerseView bridge ({body}). Is the app running?"
    return f"❌ Bridge error {status}: {body}"


# ── Verse-modifier control panel (buttons) ─────────────────────────────────────

PANEL_PREFIX = "🎛️ **Verse control**"


def _panel_text(ref: str, note: str = "") -> str:
    txt = f"{PANEL_PREFIX} — `{ref}`"
    if note:
        txt += f"\n{note}"
    return txt


def _panel_reference(interaction: discord.Interaction, fallback: str = "") -> str:
    content = getattr(getattr(interaction, "message", None), "content", "") or ""
    match = re.search(r"Verse control\s+—\s+`([^`]+)`", content)
    return match.group(1) if match else fallback


def _accepted_reference(body: str, fallback: str) -> str:
    match = re.search(r"Browser command accepted for (.+?)\. Verify the visible output\.", body or "")
    return match.group(1) if match else fallback


async def _repost_panel(interaction: discord.Interaction, ref: str, note: str):
    """Edit the active panel in place; retain it if Discord rejects the edit."""
    new_view = VerseControlView(ref)
    try:
        await interaction.message.edit(content=_panel_text(ref, note), view=new_view)
    except Exception as exc:
        logger.warning('Could not refresh Discord verse panel (%s); preserving existing panel', type(exc).__name__)
        try:
            await interaction.followup.send('The action response is above, but the control panel could not be refreshed. Use /verse with an explicit reference to create a current panel.', ephemeral=True)
        except Exception:
            pass


class VerseControlView(discord.ui.View):
    """Buttons attached to a verse message. timeout=None keeps them live for the
    whole bot session. Stable custom IDs allow existing panels to be restored."""

    def __init__(self, ref: str = ""):
        super().__init__(timeout=None)
        self.ref = ref

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _require_configured_guild(interaction)

    @discord.ui.button(label="Re-send", emoji="🔁", style=discord.ButtonStyle.success, custom_id="verseview:panel:resend")
    async def resend(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        ref = _panel_reference(interaction, self.ref)
        status, body = await _call("/goto", {"ref": ref})
        await _repost_panel(interaction, _accepted_reference(body, ref) if status == 200 else ref, _reply(status, body))

    @discord.ui.button(label="Clear", emoji="⛔", style=discord.ButtonStyle.danger, custom_id="verseview:panel:clear")
    async def clear(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        status, body = await _call("/clear")
        await _repost_panel(interaction, _panel_reference(interaction, self.ref), _reply(status, body))

    @discord.ui.button(label="Prev", emoji="◀", style=discord.ButtonStyle.secondary, custom_id="verseview:panel:prev")
    async def prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        status, body = await _call("/prev")
        ref = _panel_reference(interaction, self.ref)
        await _repost_panel(interaction, _accepted_reference(body, ref) if status == 200 else ref, _reply(status, body))

    @discord.ui.button(label="Next", emoji="▶", style=discord.ButtonStyle.secondary, custom_id="verseview:panel:next")
    async def next_verse(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        status, body = await _call("/next")
        ref = _panel_reference(interaction, self.ref)
        await _repost_panel(interaction, _accepted_reference(body, ref) if status == 200 else ref, _reply(status, body))


# ── Client factory ─────────────────────────────────────────────────────────────

def build_client() -> discord.Client:
    """Create a fresh client + command tree and register all commands.

    A factory (rather than a module-level singleton) so the reconnect supervisor
    can rebuild a clean client after an unrecoverable session failure — a closed
    discord.Client cannot be reused.
    """
    intents = discord.Intents.default()
    client  = discord.Client(intents=intents)
    tree    = app_commands.CommandTree(client)
    client.tree = tree
    client.add_view(VerseControlView())

    # ── Engine power ──────────────────────────────────────────────────────────
    @tree.command(name="start", description="Power on the VerseView engine on the host machine")
    async def cmd_start(interaction: discord.Interaction):
        if not await _require_configured_guild(interaction): return
        await interaction.response.defer(ephemeral=False)
        status, body = await _call("/start", timeout=12)
        await interaction.followup.send(_reply(status, body or "Starting…"))
        # The engine needs a few seconds to launch Chrome and connect. Poll once
        # and report the outcome so the remote operator gets real confirmation.
        if status == 200:
            await asyncio.sleep(10)
            _, st = await _call("/status")
            await interaction.followup.send(f"📊 {st}")

    @tree.command(name="stop", description="Power off the VerseView engine")
    async def cmd_stop(interaction: discord.Interaction):
        if not await _require_configured_guild(interaction): return
        await interaction.response.defer(ephemeral=False)
        status, body = await _call("/stop")
        await interaction.followup.send(_reply(status, body or "Stopping…"))

    # ── Verse override + control panel ────────────────────────────────────────
    @tree.command(name="verse", description="Present a Bible verse  (e.g. John 3:16)")
    @app_commands.describe(ref="Bible reference, e.g. John 3:16 or 1 Cor 13:4")
    async def cmd_verse(interaction: discord.Interaction, ref: str):
        if not await _require_configured_guild(interaction): return
        await interaction.response.defer(ephemeral=False)
        status, body = await _call("/goto", {"ref": ref})
        note = _reply(status, body or f"Presented {ref}")
        if status == 200:
            ref = _accepted_reference(body, ref)
            # Post the verse-modifier control panel with fresh buttons.
            await interaction.followup.send(content=_panel_text(ref, note),
                                            view=VerseControlView(ref))
        else:
            await interaction.followup.send(note)

    @tree.command(name="clear", description="Clear the verse off the screen (panic / blank)")
    async def cmd_clear(interaction: discord.Interaction):
        if not await _require_configured_guild(interaction): return
        await interaction.response.defer(ephemeral=False)
        status, body = await _call("/clear")
        await interaction.followup.send(_reply(status, body or "Cleared"))

    # ── Navigation ────────────────────────────────────────────────────────────
    @tree.command(name="present", description="Re-present the current verse")
    async def cmd_present(interaction: discord.Interaction):
        if not await _require_configured_guild(interaction): return
        await interaction.response.defer(ephemeral=False)
        status, body = await _call("/present")
        await interaction.followup.send(_reply(status, body or "Presented"))

    @tree.command(name="next", description="Go to the next verse")
    async def cmd_next(interaction: discord.Interaction):
        if not await _require_configured_guild(interaction): return
        await interaction.response.defer(ephemeral=False)
        status, body = await _call("/next")
        await interaction.followup.send(_reply(status, body or "Next"))

    @tree.command(name="prev", description="Go to the previous verse")
    async def cmd_prev(interaction: discord.Interaction):
        if not await _require_configured_guild(interaction): return
        await interaction.response.defer(ephemeral=False)
        status, body = await _call("/prev")
        await interaction.followup.send(_reply(status, body or "Previous"))

    @tree.command(name="close", description="Close the current presentation")
    async def cmd_close(interaction: discord.Interaction):
        if not await _require_configured_guild(interaction): return
        await interaction.response.defer(ephemeral=False)
        status, body = await _call("/close")
        await interaction.followup.send(_reply(status, body or "Closed"))

    @tree.command(name="status", description="Show VerseView engine / connection state")
    async def cmd_status(interaction: discord.Interaction):
        if not await _require_configured_guild(interaction): return
        await interaction.response.defer(ephemeral=True)
        status, body = await _call("/status")
        if status == 200:
            await interaction.followup.send(body, ephemeral=True)
        else:
            await interaction.followup.send(_reply(status, body), ephemeral=True)

    commands_synced = False

    @client.event
    async def on_disconnect():
        emit('phase',phase='gateway_disconnected')

    @client.event
    async def on_resumed():
        emit('phase',phase='gateway_resumed')
        if commands_synced:
            emit('ready',verification=False,frozen=bool(getattr(sys,'frozen',False)),
                 guiImported='vv_gui' in sys.modules or 'tkinter' in sys.modules)

    @client.event
    async def on_ready():
        nonlocal commands_synced
        if not commands_synced:
            if not _GUILD_OBJ:
                logger.error('Bot controls are disabled because VV_GUILD_ID is missing or invalid.')
                emit('phase',phase='guild_configuration_required')
                emit('degraded',reason='guild_configuration')
                return
            emit('phase',phase='commands_syncing')
            for attempt in range(3):
                try:
                    if _GUILD_OBJ:
                        tree.copy_global_to(guild=_GUILD_OBJ)
                        await tree.sync(guild=_GUILD_OBJ)
                        logger.info('Slash commands synced to the configured guild (instant)')
                    else:
                        raise RuntimeError('Configured guild is unavailable')
                    commands_synced = True
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning('Slash command sync attempt %s failed (%s)',attempt+1,type(exc).__name__)
                    if attempt < 2:
                        await asyncio.sleep(1 << attempt)
            if not commands_synced:
                emit('phase',phase='commands_sync_failed')
                emit('degraded',reason='command_sync')
                return
        emit('ready',verification=False,frozen=bool(getattr(sys,'frozen',False)),
             guiImported='vv_gui' in sys.modules or 'tkinter' in sys.modules)
        logger.info('Discord bot and slash commands are ready; guild scope configured=%s',bool(_GUILD_OBJ))
        emit('phase',phase='ready')

    return client


# ── Reconnect supervisor ────────────────────────────────────────────────────────

async def _run_forever():
    """Keep the bot online.

    discord.py already auto-reconnects to the gateway across transient network
    drops (WiFi blips, Discord restarts) while a session is alive. This outer
    loop adds recovery from a *full* client failure: it rebuilds a clean client
    and retries with capped exponential backoff. An invalid token is fatal and
    is NOT retried (retrying would just spin forever).
    """
    backoff = 5
    while True:
        client = build_client()
        try:
            emit('phase',phase='discord_connecting')
            await client.start(TOKEN)
        except discord.LoginFailure:
            logger.error("Invalid Discord token — check VV_BOT_TOKEN. Not retrying.")
            emit('error',reason='authentication')
            return
        except Exception as exc:
            logger.error('Bot session ended (%s) — reconnecting in %s seconds',type(exc).__name__,backoff)
        else:
            logger.warning('Bot session closed — reconnecting in %s seconds',backoff)
        finally:
            try:
                if not client.is_closed():
                    await client.close()
            except Exception:
                pass

        emit('phase',phase='reconnecting',retry_in=backoff)
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 60)   # 5 → 10 → 20 → 40 → 60s cap


def _verify_bundled_sdk():
    """Import the packaged SDK and register commands without logging in."""
    client = build_client()
    names = sorted(command.name for command in client.tree.get_commands())
    expected = ['clear', 'close', 'next', 'present', 'prev', 'start', 'status', 'stop', 'verse']
    if names != expected:
        raise RuntimeError('Discord command registration differs from the expected offline set')
    print(json.dumps({'bundled_sdk': True, 'discord_version': discord.__version__,
                      'commands': names, 'network_used': False}), flush=True)
    asyncio.run(client.close())


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    try:
        if os.getenv('VV_BOT_SDK_VERIFY') == '1':
            _verify_bundled_sdk()
        else:
            asyncio.run(owned_lifetime(_run_forever) if os.getenv('VV_MANAGED_BOT')=='1' else _run_forever())
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        logger.error(f"Bot crashed: {exc}")
        sys.exit(1)
