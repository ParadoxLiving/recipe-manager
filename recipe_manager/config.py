"""Optional JSON configuration (python -m recipe_manager run --config config.json). Secrets are never
in the file: it names the environment variable that holds each one.

{
  "db_path": "data/recipes.db",
  "nexus": {"url": "http://127.0.0.1:8790", "token_env": "RECIPE_NEXUS_TOKEN", "model": null,
            "target_node": null, "timeout": 180},
  "review": {"enabled": true, "model": "gpt-oss:20b", "think": "medium", "timeout": 600}
}

review: after a URL import, an LLM checks the extraction against the page (see review.py). Off with enabled: false.
"""
import json
import os
from pathlib import Path

DEFAULTS = {
    'db_path': 'data/recipes.db',
    'nexus': {'url': 'http://127.0.0.1:8790', 'token_env': 'RECIPE_NEXUS_TOKEN', 'model': None,
              'target_node': None, 'timeout': 180},
    'review': {'enabled': True, 'model': 'gpt-oss:20b', 'think': 'medium', 'timeout': 600},
}

SECTIONS = {'nexus': {'url', 'token_env', 'model', 'target_node', 'timeout'},
            'review': {'enabled', 'model', 'think', 'timeout'}}


def load(path):
    value = dict(DEFAULTS)
    value['nexus'] = dict(DEFAULTS['nexus'])
    value['review'] = dict(DEFAULTS['review'])
    if path:
        p = Path(path)
        if p.stat().st_size > 65536:
            raise ValueError('Configuration exceeds 64 KiB')
        loaded = json.loads(p.read_text(encoding='utf-8'))
        if not isinstance(loaded, dict) or set(loaded) - set(DEFAULTS):
            raise ValueError('Configuration sections are: ' + ', '.join(DEFAULTS))
        if 'db_path' in loaded:
            if not isinstance(loaded['db_path'], str):
                raise ValueError('db_path must be a string')
            value['db_path'] = loaded['db_path']
        if 'nexus' in loaded:
            section = loaded['nexus']
            if not isinstance(section, dict) or set(section) - SECTIONS['nexus']:
                raise ValueError('nexus: allowed keys are ' + ', '.join(sorted(SECTIONS['nexus'])))
            value['nexus'].update(section)
        if 'review' in loaded:
            section = loaded['review']
            if not isinstance(section, dict) or set(section) - SECTIONS['review']:
                raise ValueError('review: allowed keys are ' + ', '.join(sorted(SECTIONS['review'])))
            value['review'].update(section)
        review = value['review']
        if not isinstance(review['enabled'], bool):
            raise ValueError('review.enabled must be true or false')
        if not isinstance(review['model'], str) or not review['model']:
            raise ValueError('review.model must be a model name such as "gpt-oss:20b"')
        if review['think'] not in (True, False, 'low', 'medium', 'high'):
            raise ValueError('review.think must be true, false, "low", "medium" or "high"')
        if not isinstance(review['timeout'], (int, float)) or isinstance(review['timeout'], bool) or not 30 <= review['timeout'] <= 3600:
            raise ValueError('review.timeout must be 30 to 3600 seconds')
    return value


def secret(name):
    return os.environ.get(name) if name else None
