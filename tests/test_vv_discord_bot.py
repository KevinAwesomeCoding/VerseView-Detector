import asyncio
import contextlib
import io
import json
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

# Import the real bundled SDK and register commands without opening a Discord connection.
with patch.dict(os.environ, {'VV_BOT_TOKEN': 'SYNTHETIC-TEST-TOKEN'}, clear=False):
    import vv_discord_bot as bot


class DiscordLifecycleTests(unittest.TestCase):
    def client_event(self, client, name):
        return getattr(client, name)

    def test_sync_retries_are_bounded_and_ready_follows_success(self):
        client = bot.build_client()
        ready = self.client_event(client, 'on_ready')
        events = []
        sync = AsyncMock(side_effect=[RuntimeError('offline'), None])
        with patch.object(bot, '_GUILD_OBJ', bot.discord.Object(id=123)), patch.object(bot, '_GUILD_CONFIG_ERROR', ''), \
             patch.object(bot.app_commands.CommandTree, 'sync', sync), \
             patch.object(bot, 'emit', side_effect=lambda event, **fields: events.append((event, fields))), \
             patch.object(bot.asyncio, 'sleep', new=AsyncMock()):
            asyncio.run(ready())
        self.assertEqual(sync.await_count, 2)
        self.assertIn(('ready', unittest.mock.ANY), [(e, f) for e, f in events])
        self.assertFalse(any(e == 'degraded' for e, _ in events))

    def test_repeated_sync_failure_reports_degraded_without_false_ready(self):
        client = bot.build_client()
        ready = self.client_event(client, 'on_ready')
        events = []
        sync = AsyncMock(side_effect=[RuntimeError('offline')] * 3)
        with patch.object(bot, '_GUILD_OBJ', bot.discord.Object(id=123)), patch.object(bot, '_GUILD_CONFIG_ERROR', ''), \
             patch.object(bot.app_commands.CommandTree, 'sync', sync), \
             patch.object(bot, 'emit', side_effect=lambda event, **fields: events.append((event, fields))), \
             patch.object(bot.asyncio, 'sleep', new=AsyncMock()):
            asyncio.run(ready())
        self.assertEqual(sync.await_count, 3)
        self.assertIn('degraded', [event for event, _ in events])
        self.assertNotIn('ready', [event for event, _ in events])

    def test_missing_guild_configuration_never_syncs_globally_or_reports_ready(self):
        client = bot.build_client()
        ready = self.client_event(client, 'on_ready')
        events = []
        with patch.object(bot, '_GUILD_OBJ', None), patch.object(bot, '_GUILD_CONFIG_ERROR', 'Set server ID'), \
             patch.object(bot.app_commands.CommandTree, 'sync', new=AsyncMock()) as sync, \
             patch.object(bot, 'emit', side_effect=lambda event, **fields: events.append((event, fields))):
            asyncio.run(ready())
        sync.assert_not_awaited()
        self.assertIn(('degraded', {'reason': 'guild_configuration'}), events)
        self.assertNotIn('ready', [event for event, _ in events])

    def test_disconnect_and_resume_emit_lifecycle_without_resync(self):
        client = bot.build_client()
        disconnect = self.client_event(client, 'on_disconnect')
        resumed = self.client_event(client, 'on_resumed')
        events = []
        with patch.object(bot, 'emit', side_effect=lambda event, **fields: events.append((event, fields))):
            asyncio.run(disconnect())
            asyncio.run(resumed())
        self.assertEqual([event for event, _ in events], ['phase', 'phase'])
        self.assertEqual(events[0][1]['phase'], 'gateway_disconnected')
        self.assertEqual(events[1][1]['phase'], 'gateway_resumed')

    def test_client_registers_restart_safe_panel_view(self):
        with patch.object(bot.discord.Client, 'add_view') as add_view:
            client = bot.build_client()
        add_view.assert_called_once()
        view = add_view.call_args.args[0]
        self.assertIsInstance(view, bot.VerseControlView)
        self.assertEqual(view.ref, '')
        self.assertTrue(all(item.custom_id.startswith('verseview:panel:') for item in view.children))
        self.assertTrue(all(item.is_persistent() for item in view.children))

    def test_offline_sdk_probe_registers_expected_commands_without_network(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            bot._verify_bundled_sdk()
        result = json.loads(output.getvalue())
        self.assertTrue(result['bundled_sdk'])
        self.assertFalse(result['network_used'])
        self.assertEqual(result['commands'], ['clear','close','next','present','prev','start','status','stop','verse'])

    def test_panel_navigation_tracks_canonical_accepted_reference(self):
        view = bot.VerseControlView('John 3:19')
        interaction = Mock()
        interaction.guild_id = 123
        interaction.message.content = bot._panel_text('John 3:19')
        interaction.response.defer = AsyncMock()
        interaction.response.send_message = AsyncMock()
        interaction.message.edit = AsyncMock()
        interaction.followup.send = AsyncMock()
        with patch.object(bot, '_GUILD_OBJ', bot.discord.Object(id=123)), patch.object(bot, '_GUILD_CONFIG_ERROR', ''), \
             patch.object(bot, '_call', new=AsyncMock(return_value=(200, 'Browser command accepted for John 3:20. Verify the visible output.'))):
            next_button = next(item for item in view.children if item.custom_id == 'verseview:panel:next')
            asyncio.run(next_button.callback(interaction))
        interaction.message.edit.assert_awaited_once()
        self.assertIn('`John 3:20`', interaction.message.edit.await_args.kwargs['content'])
        self.assertIsInstance(interaction.message.edit.await_args.kwargs['view'], bot.VerseControlView)

    def test_missing_malformed_and_out_of_range_guild_configuration_fail_closed(self):
        missing, missing_reason = bot._guild_configuration(' ')
        malformed, malformed_reason = bot._guild_configuration('12x')
        oversized, oversized_reason = bot._guild_configuration(str(2**64))
        self.assertIsNone(missing);self.assertIn('Set the Discord server ID', missing_reason)
        self.assertIsNone(malformed);self.assertIn('invalid', malformed_reason)
        self.assertIsNone(oversized);self.assertIn('invalid', oversized_reason)

    def test_every_slash_command_rejects_when_guild_configuration_is_missing(self):
        client = bot.build_client()
        call = AsyncMock(return_value=(200, 'must not reach engine'))
        with patch.object(bot, '_GUILD_OBJ', None), patch.object(bot, '_GUILD_CONFIG_ERROR', 'Set server ID'), patch.object(bot, '_call', call):
            for command in client.tree.get_commands():
                interaction = Mock()
                interaction.guild_id = 123
                interaction.response.send_message = AsyncMock()
                interaction.response.defer = AsyncMock()
                interaction.followup.send = AsyncMock()
                kwargs = {'ref': 'John 3:16'} if command.name == 'verse' else {}
                asyncio.run(command.callback(interaction, **kwargs))
                interaction.response.send_message.assert_awaited_once()
                interaction.response.send_message.assert_awaited_with(unittest.mock.ANY, ephemeral=True)
        call.assert_not_awaited()

    def test_allowed_and_denied_slash_and_restored_panel_guild_paths(self):
        client = bot.build_client()
        status_command = client.tree.get_command('status')
        call = AsyncMock(return_value=(200, 'bridge, engine and VerseVIEW status'))
        allowed = Mock();allowed.guild_id=123
        allowed.response.defer=AsyncMock();allowed.response.send_message=AsyncMock();allowed.followup.send=AsyncMock()
        denied = Mock();denied.guild_id=456
        denied.response.defer=AsyncMock();denied.response.send_message=AsyncMock();denied.followup.send=AsyncMock()
        restored = bot.VerseControlView()
        with patch.object(bot, '_GUILD_OBJ', bot.discord.Object(id=123)), patch.object(bot, '_GUILD_CONFIG_ERROR', ''), patch.object(bot, '_call', call):
            asyncio.run(status_command.callback(allowed))
            self.assertEqual(call.await_args.args[0], '/status')
            call.reset_mock()
            asyncio.run(status_command.callback(denied))
            denied.response.send_message.assert_awaited_once()
            call.assert_not_awaited()
            allowed_button = Mock();allowed_button.guild_id=123;allowed_button.response.send_message=AsyncMock()
            denied_button = Mock();denied_button.guild_id=None;denied_button.response.send_message=AsyncMock()
            self.assertTrue(asyncio.run(restored.interaction_check(allowed_button)))
            self.assertFalse(asyncio.run(restored.interaction_check(denied_button)))
            allowed_button.response.send_message.assert_not_awaited()
            denied_button.response.send_message.assert_awaited_once()

    def test_failed_panel_edit_preserves_original_and_reports_recovery(self):
        interaction = Mock()
        interaction.message.edit = AsyncMock(side_effect=RuntimeError('permission denied'))
        interaction.followup.send = AsyncMock()
        asyncio.run(bot._repost_panel(interaction, 'John 3:20', 'accepted'))
        interaction.message.delete.assert_not_called()
        interaction.channel.send.assert_not_called()
        interaction.followup.send.assert_awaited_once()
        self.assertIn('/verse', interaction.followup.send.await_args.args[0])


if __name__ == '__main__':
    unittest.main()
