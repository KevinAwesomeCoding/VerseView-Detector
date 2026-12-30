import unittest
from unittest.mock import patch

from desktop_settings import SettingsError, project, validate_changes
from stt_providers.gladia_provider import (
    gladia_init_payload,
    gladia_live_url,
    parse_gladia_message,
)


class GladiaV2Tests(unittest.TestCase):
    def test_gladia_is_not_offered_for_unsupported_multilanguage_mode(self):
        from desktop_settings import providers_for
        self.assertNotIn('gladia', providers_for('multi'))
        self.assertIn('gladia', providers_for('ml'))

    def test_azure_factory_preserves_per_stream_language_and_resource_region(self):
        import vv_streaming_master as engine
        values = {'language': 'Malayalam', 'stt_engine': 'azure', 'azure_speech_key': 'SYNTHETIC',
                  'azure_speech_region': 'eastus', 'rate': 16000, 'chunk': 1024,
                  'dual_stt_enabled': True, 'secondary_language': 'en', 'secondary_stt_engine': 'azure'}
        with patch.object(engine, 'AzureSpeechProvider', side_effect=lambda cfg: cfg):
            primary = engine.build_stt_provider_for_settings(values, False)
            secondary = engine.build_stt_provider_for_settings(values, True)
        self.assertEqual((primary['language'], secondary['language']), ('ml', 'en'))
        self.assertEqual((primary['region'], secondary['region']), ('eastus', 'eastus'))

    def test_azure_start_requires_a_private_key_and_selected_region(self):
        from desktop_backend import start_problem
        self.assertIn('credentials', start_problem({'stt_engine': 'azure'}).lower())
        self.assertIn('region', start_problem({'stt_engine': 'azure', 'azure_speech_key': 'SYNTHETIC'}).lower())
        self.assertEqual(start_problem({'stt_engine': 'azure', 'azure_speech_key': 'SYNTHETIC',
                                        'azure_speech_region': 'eastus'}), '')

    def test_ai4bharat_factory_is_malayalam_local_and_never_selects_a_remote_fallback(self):
        import vv_streaming_master as engine
        values={'language':'Malayalam','stt_engine':'ai4bharat','ai4bharat_model_path':'C:/models/indicconformer.nemo',
                'rate':16000,'chunk':1024,'dual_stt_enabled':False}
        with patch.object(engine,'AI4BharatProvider',side_effect=lambda cfg:cfg):
            provider=engine.build_stt_provider_for_settings(values,False)
        self.assertEqual(provider['language'],'ml')
        self.assertEqual(provider['model_path'],values['ai4bharat_model_path'])
        self.assertNotIn('endpoint',provider)
        self.assertNotIn('fallback',provider)

    def test_ai4bharat_readiness_requires_an_existing_local_model_file(self):
        from desktop_backend import start_problem
        self.assertIn('model file',start_problem({'language':'Malayalam','stt_engine':'ai4bharat'}))

    def test_v2_region_urls_and_real_time_payload_are_explicit(self):
        self.assertEqual(gladia_live_url('eu1'), 'https://eu1.api.gladia.io/v2/live')
        self.assertEqual(gladia_live_url('us1'), 'https://us1.api.gladia.io/v2/live')
        with self.assertRaises(ValueError):
            gladia_live_url('auto')
        payload = gladia_init_payload('ml', 16000)
        self.assertEqual(payload['model'], 'solaria-3')
        self.assertEqual(payload['language_config'], {'languages': ['ml'], 'code_switching': False})
        self.assertEqual((payload['encoding'], payload['sample_rate'], payload['bit_depth'], payload['channels']),
                         ('wav/pcm', 16000, 16, 1))
        self.assertTrue(payload['messages_config']['receive_partial_transcripts'])

    def test_v2_transcript_shape_preserves_partial_final_and_language(self):
        partial = parse_gladia_message('{"type":"transcript","data":{"is_final":false,"utterance":{"text":"ലൂക്കാ","language":"ml"}}}')
        final = parse_gladia_message({'type': 'transcript', 'data': {'is_final': True,
            'utterance': {'text': 'Luke chapter four', 'language': 'en', 'confidence': .9}}})
        self.assertEqual(partial[:2], ('ലൂക്കാ', False))
        self.assertEqual(partial[2]['language'], 'ml')
        self.assertEqual(final[:2], ('Luke chapter four', True))
        self.assertEqual(final[2]['confidence'], .9)
        self.assertIsNone(parse_gladia_message({'type': 'speech_start', 'data': {}}))
        self.assertIsNone(parse_gladia_message({'type': 'transcript', 'data': {'is_final': True,
            'utterance': {'text': ''}}}))

    def test_existing_gladia_profile_requires_explicit_region_confirmation(self):
        import settings
        values = project({**settings.DEFAULTS, 'language': 'Malayalam', 'stt_engine': 'gladia',
                          'gladia_region': 'eu1', 'gladia_region_confirmed': False})
        with self.assertRaisesRegex(SettingsError, 'Confirm.*Gladia'):
            validate_changes({'gladia_region_confirmed': False}, values, [{'id': 0}])
        saved = validate_changes({'gladia_region': 'us1', 'gladia_region_confirmed': True}, values,
                                 [{'id': 0}])
        self.assertEqual(saved['gladia_region'], 'us1')
        self.assertTrue(saved['gladia_region_confirmed'])

    def test_provider_factories_keep_each_stream_language_and_region(self):
        import vv_streaming_master as engine
        values = {'language': 'Malayalam', 'stt_engine': 'gladia', 'gladia_api_key': 'QA',
                  'gladia_region': 'us1', 'rate': 16000, 'chunk': 1024,
                  'dual_stt_enabled': True, 'secondary_language': 'en',
                  'secondary_stt_engine': 'gladia'}
        with patch.object(engine, 'GladiaProvider', side_effect=lambda cfg: cfg):
            primary = engine.build_stt_provider_for_settings(values, False)
            secondary = engine.build_stt_provider_for_settings(values, True)
        self.assertEqual((primary['language'], secondary['language']), ('ml', 'en'))
        self.assertEqual((primary['region'], secondary['region']), ('us1', 'us1'))

    def test_whisper_factory_uses_each_selected_language_and_auto_for_multi(self):
        import vv_streaming_master as engine
        values = {'language': 'Malayalam', 'stt_engine': 'local_whisper', 'local_whisper_endpoint': 'http://127.0.0.1:8080',
                  'rate': 16000, 'chunk': 1024, 'dual_stt_enabled': True,
                  'secondary_language': 'en', 'secondary_stt_engine': 'local_whisper'}
        with patch('whisper_server_manager.ensure_whisper_server', side_effect=lambda language: 'http://127.0.0.1:8080/transcribe') as start, \
             patch.object(engine, 'LocalWhisperProvider', side_effect=lambda cfg: cfg):
            primary = engine.build_stt_provider_for_settings(values, False)
            secondary = engine.build_stt_provider_for_settings(values, True)
            multi = engine.build_stt_provider_for_settings({**values, 'language': 'Multi-Language',
                                                             'dual_stt_enabled': False}, False)
        self.assertEqual((primary['language'], secondary['language']), ('ml', 'en'))
        self.assertEqual(start.call_args_list[0].kwargs['language'], 'ml')
        self.assertEqual(start.call_args_list[1].kwargs['language'], 'en')
        self.assertEqual(multi['language'], '')


if __name__ == '__main__':
    unittest.main()
