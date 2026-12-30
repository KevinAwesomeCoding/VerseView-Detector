import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import settings as config
from desktop_backend import ProfileStore
from desktop_settings import DesktopSettings, SettingsError
from desktop_cloud_settings import project_cloud, validate_cloud


class CloudSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'settings.json'
        self.path.write_text(json.dumps({**config.DEFAULTS,'mic_index':0,
            'groq_api_key':'DO-NOT-EXPORT','future':{'keep':True},
            'free_cloud_config':{'future_option':7,'routes':{'translation':{'provider':'groq','model':'qwen/qwen3.8-27b'}}}}))
        p=patch.object(config,'_settings_path',return_value=self.path);p.start();self.addCleanup(p.stop)
        self.store=ProfileStore(config,lambda:'stopped',lambda:[{'id':0,'label':'Test mic'}])
        self.form=DesktopSettings(self.store.read,self.store.apply)

    def test_write_only_credentials_and_routing_preserve_other_settings(self):
        snapshot=self.form.snapshot();self.assertNotIn('DO-NOT-EXPORT',json.dumps(snapshot))
        change={k:v for k,v in snapshot['cloud'].items() if k!='credentials'}
        change.update(enabled=True,confirmed=['groq','gemini','cloudflare'],
                      credentials={'gemini_api_key':'NEW-PRIVATE-KEY'},watcher_min_gap=30)
        self.form.save(snapshot['revision'],{'cloud_settings':change})
        saved=json.loads(self.path.read_text())
        self.assertEqual(saved['gemini_api_key'],'NEW-PRIVATE-KEY')
        self.assertEqual(saved['groq_api_key'],'DO-NOT-EXPORT')
        self.assertEqual(saved['future'],{'keep':True})
        self.assertEqual(saved['free_cloud_config']['future_option'],7)
        self.assertIn('translation',saved['free_cloud_config']['routes'])
        self.assertEqual(saved['free_cloud_config']['watcher_min_gap'],30)
        self.assertTrue(saved['manual_confirm'])
        self.assertTrue(self.form.snapshot()['cloud']['credentials']['gemini_api_key'])
        self.assertNotIn('NEW-PRIVATE-KEY',json.dumps(self.form.snapshot()))

    def test_speech_credentials_are_write_only_and_preserve_delivery_and_routes(self):
        before=json.loads(self.path.read_text())
        snapshot=self.form.snapshot()
        credentials={key:'PRIVATE-SPEECH-KEY' for key in ('deepgram_api_key','sarvam_api_key',
                    'sarvam_api_key_backup','assemblyai_api_key','gladia_api_key')}
        self.form.save(snapshot['revision'],{'cloud_settings':{'credentials':credentials}})
        saved=json.loads(self.path.read_text())
        for key in credentials:
            self.assertEqual(saved[key],credentials[key])
            self.assertTrue(self.form.snapshot()['cloud']['credentials'][key])
        self.assertNotIn('PRIVATE-SPEECH-KEY',json.dumps(self.form.snapshot()))
        for key in ('remote_url','manual_confirm','stt_engine','dual_stt_enabled'):
            self.assertEqual(saved[key],before[key])
        self.assertEqual(saved['free_cloud_config']['future_option'],7)

    def test_invalid_patch_never_echoes_secrets_or_writes(self):
        before=self.path.read_bytes()
        patches=[{'credentials':{'gemini_api_key':'SECRET\nBAD'}},
                 {'credentials':{'discord_bot_token':'SECRET'}},
                 {'routes':{'summary':'gemini|paid-model'}},
                 {'enabled':True,'confirmed':[]},
                 {'limits':{'groq':{'rpd':1001,'tpd':200000}}},
                 {'sync_url':'https://user:SECRET@drive.google.com/uc?export=download&id=abcdefghijk'},
                 {'sync_url':'https://drive.google.com/uc?export=download&id=abcdefghijk&token=SECRET'},
                 {'sync_url':'https://other.example/SECRET'},
                 {'watcher_min_gap':float('nan')}]
        for change in patches:
            with self.subTest(change=list(change)):
                with self.assertRaises(SettingsError) as ctx:
                    self.form.save(self.form.snapshot()['revision'],{'cloud_settings':change})
                self.assertNotIn('SECRET',str(ctx.exception))
                self.assertEqual(before,self.path.read_bytes())

    def test_stale_and_running_requests_do_not_write(self):
        revision=self.form.snapshot()['revision']
        data=json.loads(self.path.read_text());data['external']=True;self.path.write_text(json.dumps(data))
        with self.assertRaises(SettingsError):self.form.save(revision,{'cloud_settings':{'watcher_min_gap':30}})
        self.form.refresh();self.store.state=lambda:'running'
        with self.assertRaises(SettingsError):self.form.save(self.form.snapshot()['revision'],{'cloud_settings':{'watcher_min_gap':30}})

    def test_drive_url_saves_without_credentials_or_route_changes(self):
        url='https://drive.google.com/uc?export=download&id=abcdefghijk'
        raw=json.loads(self.path.read_text());before=raw['free_cloud_config']
        checked=validate_cloud({'sync_url':url},raw)
        self.assertEqual(checked['settings_sync_url'],url)
        self.assertNotIn('groq_api_key',checked)
        self.assertEqual(checked['free_cloud_config']['routes']['translation'],before['routes']['translation'])
        self.assertEqual(project_cloud({**raw,**checked})['sync_url'],url)

    def test_retired_watcher_route_is_visible_and_requires_explicit_replacement(self):
        raw=json.loads(self.path.read_text())
        raw['free_cloud_enabled']=True
        raw['free_cloud_config']={'verified_free_providers':['cloudflare','groq','gemini'], 'routes':{
            'watcher':{'provider':'cloudflare','model':'@cf/qwen/qwen3-30b-a3b-fp8'}}}
        view=project_cloud(raw)
        self.assertEqual(view['routes']['watcher'],'cloudflare|@cf/qwen/qwen3-30b-a3b-fp8')
        unchanged=validate_cloud({'routes':view['routes'],'confirmed':['cloudflare','groq','gemini']},raw)
        self.assertEqual(unchanged['free_cloud_config']['routes']['watcher'],
                         {'provider':'cloudflare','model':'@cf/qwen/qwen3-30b-a3b-fp8'})
        routes=dict(view['routes']);routes['watcher']='cloudflare|@cf/ibm-granite/granite-4.0-h-micro'
        updated=validate_cloud({'routes':routes,'confirmed':['cloudflare','groq','gemini']},raw)
        self.assertEqual(updated['free_cloud_config']['routes']['watcher'],
                         {'provider':'cloudflare','model':'@cf/ibm-granite/granite-4.0-h-micro'})

    def test_auto_is_opt_in_per_role_and_requires_route_entitlement_and_data_permission(self):
        raw=json.loads(self.path.read_text());view=project_cloud(raw)
        self.assertEqual(view['auto_roles'],[])
        auto_routes=dict(view['auto_routes']);auto_routes['verse']=['groq|qwen/qwen3.8-27b']
        patch={'auto_roles':['verse'],'auto_routes':auto_routes,'confirmed':['groq'],
               'auto_permissions':['verse|groq']}
        checked=validate_cloud(patch,raw)
        self.assertEqual(checked['free_cloud_config']['auto_roles'],['verse'])
        self.assertEqual(checked['free_cloud_config']['auto_routes']['verse'],['groq|qwen/qwen3.8-27b'])
        for bad in ({**patch,'auto_permissions':[]},
                    {**patch,'auto_routes':{**auto_routes,'verse':[]}},
                    {**patch,'auto_routes':{**auto_routes,'verse':['groq|unreviewed']}},
                    {**patch,'auto_roles':['verse',{}]}):
            with self.subTest(bad=bad),self.assertRaises(SettingsError):validate_cloud(bad,raw)

    def test_auto_gemini_requires_its_separate_content_eligibility_ack(self):
        raw=json.loads(self.path.read_text());view=project_cloud(raw)
        routes=dict(view['auto_routes']);routes['summary']=['gemini|gemini-3.5-flash-lite']
        base={'auto_roles':['summary'],'auto_routes':routes,'confirmed':['gemini'],
              'auto_permissions':['summary|gemini']}
        with self.assertRaises(SettingsError):validate_cloud(base,raw)
        checked=validate_cloud({**base,'gemini_eligible_roles':['summary']},raw)
        self.assertEqual(checked['free_cloud_config']['gemini_eligible_roles'],['summary'])

    def test_openrouter_credential_is_write_only_and_local_auto_needs_only_role_permission(self):
        raw=json.loads(self.path.read_text());view=project_cloud(raw)
        routes=dict(view['auto_routes']);routes['outline']=['local|configured']
        checked=validate_cloud({'auto_roles':['outline'],'auto_routes':routes,
                                'auto_permissions':['outline|local'],
                                'credentials':{'openrouter_api_key':'PRIVATE-OPENROUTER-KEY'}},raw)
        self.assertEqual(checked['openrouter_api_key'],'PRIVATE-OPENROUTER-KEY')
        self.assertNotIn('PRIVATE-OPENROUTER-KEY',json.dumps(project_cloud({**raw,**checked})))

    def test_corrupt_saved_auto_fields_project_to_safe_defaults(self):
        raw=json.loads(self.path.read_text())
        raw['free_cloud_config']={'routes':None,'limits':{'groq':'invalid'},
                                  'auto_roles':'verse','auto_routes':{'verse':None},
                                  'auto_permissions':None,'watcher_min_gap':'bad'}
        view=project_cloud(raw)
        self.assertEqual(view['auto_roles'],[])
        self.assertEqual(view['auto_routes']['verse'],[])
        self.assertEqual(view['auto_permissions'],[])
        self.assertEqual(view['watcher_min_gap'],20)
        self.assertEqual(view['limits']['groq']['rpd'],100)
