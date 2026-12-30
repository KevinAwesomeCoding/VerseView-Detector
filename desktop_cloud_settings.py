"""Secret-free cloud settings projection and validated write-only credential edits."""
import copy
import re
from urllib.parse import urlsplit, parse_qs

from free_cloud import AUTO_CATALOG, AUTO_ROLES, DEFAULT_ROUTES, GROQ_MODEL, CF_WATCHER_MODEL, RETIRED_MODELS

ROUTES = {
    'verse': [('groq', GROQ_MODEL)],
    'watcher': [('cloudflare', CF_WATCHER_MODEL), ('groq', GROQ_MODEL),
                *RETIRED_MODELS.keys()],
    'watcher_malayalam': [('groq', GROQ_MODEL)],
    'outline': [('gemini', 'gemini-3.5-flash-lite'), ('gemini', 'gemini-3.8-flash')],
    'summary': [('gemini', 'gemini-3.5-flash-lite'), ('gemini', 'gemini-3.8-flash')],
}
CREDENTIALS = ('groq_api_key', 'gemini_api_key', 'cloudflare_api_token', 'cloudflare_account_id', 'openrouter_api_key',
               'deepgram_api_key', 'sarvam_api_key', 'sarvam_api_key_backup',
               'assemblyai_api_key', 'gladia_api_key')
CEILINGS = {'groq': {'rpd': 100, 'tpd': 200000},
            'cloudflare': {'rpd': 2000, 'tpd': 1000000},
            'gemini': {'rpd': 500, 'tpd': 2000000},
            'openrouter': {'rpd': 50, 'tpd': 100000}}
AUTO_PAIR_OPTIONS = {'|'.join(pair) for pair in AUTO_CATALOG}


def sync_url(value):
    if not isinstance(value, str) or len(value) > 2048 or re.search(r'[\s\x00-\x1f\x7f]', value):
        return False
    if not value:
        return True
    try:
        u = urlsplit(value)
        q = parse_qs(u.query, keep_blank_values=True)
        return (u.scheme == 'https' and u.hostname == 'drive.google.com' and not u.username
                and not u.password and u.port is None and not u.fragment and u.path == '/uc'
                and set(q) == {'export', 'id'} and q['export'] == ['download']
                and len(q['id']) == 1 and bool(re.fullmatch(r'[A-Za-z0-9_-]{10,200}', q['id'][0])))
    except ValueError:
        return False


def project_cloud(raw):
    config = raw.get('free_cloud_config') or {}
    if not isinstance(config, dict): config = {}
    saved_auto_routes = config.get('auto_routes') if isinstance(config.get('auto_routes'), dict) else {}
    saved_auto_roles = config.get('auto_roles') if isinstance(config.get('auto_roles'), list) else []
    saved_permissions = config.get('auto_permissions') if isinstance(config.get('auto_permissions'), list) else []
    saved_gemini_eligible = config.get('gemini_eligible_roles') if isinstance(config.get('gemini_eligible_roles'), list) else []
    saved_routes = config.get('routes') if isinstance(config.get('routes'), dict) else {}
    routes = {}
    for role, allowed in ROUTES.items():
        default = ('groq', GROQ_MODEL) if role == 'watcher_malayalam' else DEFAULT_ROUTES[role]
        route = saved_routes.get(role, {})
        if not isinstance(route, dict): route = {}
        pair = (route.get('provider'), route.get('model'))
        routes[role] = '|'.join(pair if pair in allowed else default)
    limits = config.get('limits', {})
    if not isinstance(limits, dict): limits = {}
    safe_limits = {provider: value if isinstance(value, dict) else {}
                   for provider, value in limits.items()}
    def bounded_limit(provider, key, cap):
        try: value = int(safe_limits.get(provider, {}).get(key, cap))
        except (TypeError, ValueError, OverflowError): value = cap
        return min(cap, max(1, value))
    try: watcher_gap = float(config.get('watcher_min_gap', 20))
    except (TypeError, ValueError, OverflowError): watcher_gap = 20
    auto_routes = {}
    for role in sorted(AUTO_ROLES):
        pairs = saved_auto_routes.get(role, [])
        auto_routes[role] = ([pair for pair in pairs if isinstance(pair, str) and pair in AUTO_PAIR_OPTIONS]
                             if isinstance(pairs, list) else [])
    return {'enabled': raw.get('free_cloud_enabled') is True, 'routes': routes,
            'auto_roles': sorted(set(x for x in saved_auto_roles if isinstance(x, str)) & AUTO_ROLES),
            'auto_routes': auto_routes,
            'auto_permissions': [item for item in saved_permissions
                                 if isinstance(item, str) and item.partition('|')[0] in AUTO_ROLES
                                 and item.partition('|')[2] in {*CEILINGS, 'local'}],
            'gemini_eligible_roles': sorted(set(x for x in saved_gemini_eligible if isinstance(x, str)) & AUTO_ROLES),
            'watcher_min_gap': max(10, min(300, watcher_gap)),
            'limits': {p: {k: bounded_limit(p, k, cap)
                           for k, cap in caps.items()} for p, caps in CEILINGS.items()},
            'confirmed': [p for p in CEILINGS if p in config.get('verified_free_providers', [])],
            'sync_url': raw.get('settings_sync_url', '') if sync_url(raw.get('settings_sync_url', '')) else '',
            'credentials': {key: bool(raw.get(key)) for key in CREDENTIALS}}


def validate_cloud(change, raw):
    # Never place submitted text in an exception or an observer snapshot.
    from desktop_settings import SettingsError
    def reject():
        raise SettingsError('Check cloud routes, confirmed free accounts, daily limits, Drive download URL and credential fields.')
    if not isinstance(change, dict) or not change or not set(change) <= {
            'enabled', 'routes', 'auto_roles', 'auto_routes', 'auto_permissions', 'gemini_eligible_roles',
            'watcher_min_gap', 'limits', 'confirmed', 'sync_url', 'credentials'}:
        reject()
    view = project_cloud(raw)
    merged = {**view, **change}
    if type(merged['enabled']) is not bool or type(merged['watcher_min_gap']) not in (int, float) or not 10 <= merged['watcher_min_gap'] <= 300:
        reject()
    if not isinstance(merged['confirmed'], list) or any(p not in CEILINGS for p in merged['confirmed']):
        reject()
    if (not isinstance(merged['auto_roles'], list) or any(not isinstance(role, str) for role in merged['auto_roles'])
            or len(set(merged['auto_roles'])) != len(merged['auto_roles'])
            or any(role not in AUTO_ROLES for role in merged['auto_roles'])):
        reject()
    if not isinstance(merged['auto_routes'], dict) or set(merged['auto_routes']) != set(AUTO_ROLES):
        reject()
    auto_routes = {}
    for role, pairs in merged['auto_routes'].items():
        if (not isinstance(pairs, list) or len(pairs) > 6
                or any(not isinstance(pair, str) or pair not in AUTO_PAIR_OPTIONS for pair in pairs)
                or len(set(pairs)) != len(pairs)):
            reject()
        auto_routes[role] = list(pairs)
        if role in merged['auto_roles'] and not pairs:
            reject()
    if not isinstance(merged['auto_permissions'], list) or any(
            not isinstance(item, str) or item.partition('|')[0] not in AUTO_ROLES
            or item.partition('|')[2] not in {*CEILINGS, 'local'} for item in merged['auto_permissions']):
        reject()
    if (not isinstance(merged['gemini_eligible_roles'], list) or
            any(not isinstance(role, str) or role not in AUTO_ROLES for role in merged['gemini_eligible_roles'])):
        reject()
    if not isinstance(merged['routes'], dict) or set(merged['routes']) != set(ROUTES):
        reject()
    routes = {}
    for role, value in merged['routes'].items():
        if not isinstance(value, str) or value not in ['|'.join(pair) for pair in ROUTES[role]]:
            reject()
        provider, model = value.split('|')
        current_config = raw.get('free_cloud_config') if isinstance(raw.get('free_cloud_config'), dict) else {}
        current_routes = current_config.get('routes') if isinstance(current_config.get('routes'), dict) else {}
        current_route = current_routes.get(role, {})
        if not isinstance(current_route, dict): current_route = {}
        current_pair = (current_route.get('provider'), current_route.get('model'))
        if (provider, model) in RETIRED_MODELS and (provider, model) != current_pair:
            reject()
        if merged['enabled'] and provider not in merged['confirmed']:
            reject()
        routes[role] = {'provider': provider, 'model': model}
    for role in merged['auto_roles']:
        for pair in auto_routes[role]:
            provider = pair.split('|', 1)[0]
            if (provider != 'local' and provider not in merged['confirmed']) or f'{role}|{provider}' not in merged['auto_permissions']:
                reject()
            if provider == 'gemini' and role not in merged['gemini_eligible_roles']:
                reject()
    if not sync_url(merged['sync_url']) or not isinstance(merged['limits'], dict) or set(merged['limits']) != set(CEILINGS):
        reject()
    for provider, caps in CEILINGS.items():
        values = merged['limits'][provider]
        if not isinstance(values, dict) or set(values) != set(caps):
            reject()
        if any(type(values[k]) is not int or not 1 <= values[k] <= cap for k, cap in caps.items()):
            reject()
    credentials = change.get('credentials', {})
    if not isinstance(credentials, dict) or not set(credentials) <= set(CREDENTIALS):
        reject()
    for key, value in credentials.items():
        if not isinstance(value, str) or not 1 <= len(value) <= 512 or re.search(r'[\s\x00-\x1f\x7f]', value):
            reject()
        if key == 'cloudflare_account_id' and not re.fullmatch('[a-fA-F0-9]{32}', value):
            reject()
    saved_config = raw.get('free_cloud_config') if isinstance(raw.get('free_cloud_config'), dict) else {}
    updated = copy.deepcopy(saved_config)
    updated['routes'] = {**updated.get('routes', {}), **routes}
    updated['auto_roles'] = list(merged['auto_roles'])
    updated['auto_routes'] = auto_routes
    updated['auto_permissions'] = list(dict.fromkeys(merged['auto_permissions']))
    updated['gemini_eligible_roles'] = list(merged['gemini_eligible_roles'])
    updated['verified_free_providers'] = list(dict.fromkeys(merged['confirmed']))
    updated['watcher_min_gap'] = merged['watcher_min_gap']
    limits = updated.setdefault('limits', {})
    for provider, values in merged['limits'].items():
        limits[provider] = {**limits.get(provider, {}), **values}
    return {'free_cloud_enabled': merged['enabled'], 'free_cloud_config': updated,
            'settings_sync_url': merged['sync_url'], **credentials}
