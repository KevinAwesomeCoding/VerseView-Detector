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


if __name__ == '__main__':
    unittest.main()
