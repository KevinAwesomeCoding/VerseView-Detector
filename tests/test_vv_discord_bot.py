import asyncio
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
        with patch.object(bot.app_commands.CommandTree, 'sync', sync), \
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
        with patch.object(bot.app_commands.CommandTree, 'sync', sync), \
             patch.object(bot, 'emit', side_effect=lambda event, **fields: events.append((event, fields))), \
             patch.object(bot.asyncio, 'sleep', new=AsyncMock()):
            asyncio.run(ready())
        self.assertEqual(sync.await_count, 3)
        self.assertIn('degraded', [event for event, _ in events])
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

    def test_panel_navigation_tracks_canonical_accepted_reference(self):
        view = bot.VerseControlView('John 3:19')
        interaction = Mock()
        interaction.message.content = bot._panel_text('John 3:19')
        interaction.response.defer = AsyncMock()
        interaction.message.edit = AsyncMock()
        interaction.followup.send = AsyncMock()
        with patch.object(bot, '_call', new=AsyncMock(return_value=(200, 'Browser command accepted for John 3:20. Verify the visible output.'))):
            next_button = next(item for item in view.children if item.custom_id == 'verseview:panel:next')
            asyncio.run(next_button.callback(interaction))
        interaction.message.edit.assert_awaited_once()
        self.assertIn('`John 3:20`', interaction.message.edit.await_args.kwargs['content'])
        self.assertIsInstance(interaction.message.edit.await_args.kwargs['view'], bot.VerseControlView)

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
