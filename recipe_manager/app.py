"""HTTP API and web UI for the recipe manager.

Auth split (see README): reading, searching, and saving/importing a *new* recipe need no
bearer token (home-LAN trust level, same as sophia-kiosk's read routes). Changing or deleting
an already-saved recipe needs `Authorization: Bearer <RECIPE_MANAGER_TOKEN>`.
"""
import hmac
import logging
import os
import threading
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import config as configuration
from . import review as checks
from .db import RecipeStore
from .nexus import NexusClient, NexusError
from .sources import scraper, themealdb

WEB_DIR = Path(__file__).parent / 'web'
log = logging.getLogger('recipe_manager')


def summary(recipe):
    """The list view: no ingredients/steps body, to keep listings light."""
    return {k: recipe[k] for k in (
        'id', 'title', 'servings', 'tags', 'favorite', 'source_url', 'source_name', 'image_url',
        'parent_id', 'variation_kind', 'merged_from', 'created_at', 'updated_at')}


def create_app(config_path=None, token=None):
    config = configuration.load(config_path)
    store = RecipeStore(config['db_path'])
    nexus_cfg = config['nexus']
    nexus_token = configuration.secret(nexus_cfg.get('token_env'))
    nexus = NexusClient(nexus_cfg['url'], nexus_token, nexus_cfg.get('model'), nexus_cfg.get('target_node'),
                         nexus_cfg.get('timeout', 180)) if nexus_token else None
    app_token = token if token is not None else os.environ.get('RECIPE_MANAGER_TOKEN')
    review_cfg = config['review']

    app = FastAPI(title='Recipe Manager')

    def require_auth(request: Request):
        if app_token and not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + app_token):
            raise HTTPException(401, 'Missing or invalid bearer token')

    guard = [Depends(require_auth)]

    def need_nexus():
        if nexus is None:
            raise HTTPException(503, 'No Nexus client token configured (set nexus.token_env and the matching '
                                      'environment variable); LLM-backed improve/merge is unavailable')
        return nexus

    def not_found(recipe_id):
        raise HTTPException(404, f'No recipe with id {recipe_id}')

    # ---- Import review (see review.py): runs after the import has been saved and answered ----

    def run_review(recipe_id, page):
        try:
            recipe = store.get(recipe_id)
            if not recipe:
                return
            proposals = nexus.review(recipe, page, model=review_cfg['model'], think=review_cfg['think'],
                                     timeout=review_cfg['timeout'])
            fixed, applied, rejected = checks.apply_corrections(recipe, proposals['corrections'], page)
            detail = {'applied': applied, 'rejected': rejected, 'clarifications': [], 'clarified_id': None, 'note': None}
            current = store.get(recipe_id)
            if not current:
                return
            if applied and current['updated_at'] != recipe['updated_at']:
                # Someone edited it while the review ran: their edit wins, and the corrections are only reported.
                detail.update(note='The recipe was edited during the review, so its corrections were not applied.',
                              applied=[], unapplied=applied)
                fixed = recipe
            elif applied:
                notes = '\n\n'.join(p for p in (current.get('notes'), checks.summarize(applied, rejected)) if p)
                store.update(recipe_id, title=fixed['title'], servings=fixed['servings'], ingredients=fixed['ingredients'],
                             steps=fixed['steps'], notes=notes)
            steps, changed, used = checks.apply_clarifications(fixed, proposals['clarifications'])
            if used:
                plural = len(changed) != 1
                note = ('Clarified by the import review: step' + ('s ' if plural else ' ') + ', '.join(map(str, changed)) +
                        (' add' if plural else ' adds') + ' what the original assumed (' +
                        '; '.join(c.get('reason', '') for c in used)[:700] + '). '
                        'The imported recipe is unchanged; this is a separate variation.')
                clarified = store.create(fixed['title'], fixed['ingredients'], steps, servings=fixed['servings'], notes=note,
                                         parent_id=recipe_id, variation_kind='clarified', source_name='import-review',
                                         source_url=recipe.get('source_url'), image_url=recipe.get('image_url'))
                detail.update(clarifications=used, clarified_id=clarified['id'], changed_steps=changed)
            store.set_review(recipe_id, 'done', detail)
            log.info('Import review of %s: %d correction(s) applied, %d rejected, %d clarification(s)', recipe_id,
                     len(detail['applied']), len(rejected), len(used))
        except Exception as exc:
            log.exception('Import review of %s failed', recipe_id)
            if store.get(recipe_id):
                store.set_review(recipe_id, 'failed', {'error': f'{type(exc).__name__}: {exc}'[:500]})

    def start_review(recipe_id, page):
        """Start the review in the background; the answer says whether it runs and, if not, why."""
        if not review_cfg['enabled']:
            return {'status': 'off'}
        reason = 'no Nexus client token is configured' if nexus is None else 'the page had no readable text' if not page else None
        if reason:
            store.set_review(recipe_id, 'skipped', {'reason': reason})
            return {'status': 'skipped', 'reason': reason}
        store.set_review(recipe_id, 'running')
        threading.Thread(target=run_review, args=(recipe_id, page), name=f'review-{recipe_id[:8]}', daemon=True).start()
        return {'status': 'running'}

    @app.get('/api/health')
    def health():
        return {'ok': True}

    # ---- Reading and searching (no auth) ----

    @app.get('/api/recipes')
    def list_recipes(q: str | None = None, tag: str | None = None, favorite: bool | None = None,
                      limit: int = 100, offset: int = 0):
        limit = max(1, min(limit, 500))
        items, total = store.list(query=q, tag=tag, favorite=favorite, limit=limit, offset=offset)
        return {'items': [summary(r) for r in items], 'total': total, 'limit': limit, 'offset': offset}

    @app.get('/api/recipes/{recipe_id}')
    def get_recipe(recipe_id: str):
        recipe = store.get(recipe_id)
        if not recipe:
            not_found(recipe_id)
        return recipe

    @app.get('/api/recipes/{recipe_id}/variations')
    def get_variations(recipe_id: str):
        if not store.get(recipe_id):
            not_found(recipe_id)
        return {'items': [summary(r) for r in store.variations(recipe_id)]}

    @app.get('/api/recipes/{recipe_id}/lineage')
    def get_lineage(recipe_id: str):
        if not store.get(recipe_id):
            not_found(recipe_id)
        return {'items': [summary(r) for r in store.lineage(recipe_id)]}

    # ---- Saving/importing a new recipe (no auth) ----

    @app.post('/api/recipes', status_code=201)
    def create_recipe(body: dict):
        title, ingredients, steps = body.get('title'), body.get('ingredients'), body.get('steps')
        if not isinstance(title, str) or not title.strip():
            raise HTTPException(422, 'title is required')
        if not isinstance(ingredients, list) or not all(isinstance(i, str) for i in ingredients):
            raise HTTPException(422, 'ingredients must be a list of strings')
        if not isinstance(steps, list) or not all(isinstance(s, str) for s in steps):
            raise HTTPException(422, 'steps must be a list of strings')
        return store.create(title.strip(), ingredients, steps, servings=body.get('servings'),
                             notes=body.get('notes'), tags=body.get('tags'), favorite=body.get('favorite', False),
                             source_url=body.get('source_url'), source_name=body.get('source_name', 'manual'),
                             image_url=body.get('image_url'))

    @app.get('/api/sources/themealdb/search')
    def themealdb_search(q: str):
        try:
            return {'items': themealdb.search(q)}
        except Exception as exc:
            raise HTTPException(502, f'TheMealDB lookup failed: {exc}') from None

    @app.post('/api/import/themealdb/{meal_id}', status_code=201)
    def import_themealdb(meal_id: str):
        try:
            data = themealdb.fetch(meal_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from None
        except Exception as exc:
            raise HTTPException(502, f'TheMealDB lookup failed: {exc}') from None
        return store.create(data['title'], data['ingredients'], data['steps'], servings=data['servings'],
                             source_url=data['source_url'], source_name=data['source_name'],
                             image_url=data.get('image_url'), notes=data.get('notes'))

    @app.post('/api/import/url', status_code=201)
    def import_url(body: dict):
        url = body.get('url')
        if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
            raise HTTPException(422, 'url must be an http(s) URL')
        try:
            data = scraper.fetch(url)
        except Exception as exc:
            raise HTTPException(502, f"Couldn't read a recipe from that page: {exc}") from None
        created = store.create(data['title'], data['ingredients'], data['steps'], servings=data['servings'],
                               source_url=data['source_url'], source_name=data['source_name'],
                               image_url=data.get('image_url'), notes=data.get('notes'))
        wanted = body.get('review', True) is not False
        return {**created, 'review': start_review(created['id'], data.get('page_text')) if wanted else {'status': 'off'}}

    @app.get('/api/recipes/{recipe_id}/review')
    def get_review(recipe_id: str):
        """How the import review of this recipe went: running, done (with what it changed), failed, skipped, or none."""
        if not store.get(recipe_id):
            not_found(recipe_id)
        return store.review(recipe_id) or {'recipe_id': recipe_id, 'status': 'none'}

    @app.post('/api/recipes/{recipe_id}/review', status_code=202, dependencies=guard)
    def rerun_review(recipe_id: str):
        """Review an already-saved URL import again, reading its page afresh. It may change the recipe in place
        (checked corrections only), so it needs the bearer token like any other change to a saved recipe."""
        recipe = store.get(recipe_id)
        if not recipe:
            not_found(recipe_id)
        if not recipe.get('source_url') or recipe.get('parent_id') or recipe.get('merged_from'):
            raise HTTPException(422, 'Only an original recipe imported from a web page can be reviewed')
        current = store.review(recipe_id)
        if current and current['status'] == 'running':
            raise HTTPException(409, 'A review of this recipe is already running')
        try:
            page = scraper.fetch(recipe['source_url']).get('page_text')
        except Exception as exc:
            raise HTTPException(502, f"Couldn't read the recipe's page again: {exc}") from None
        return start_review(recipe_id, page)

    # ---- LLM-backed improve/merge: propose (no auth, nothing saved), then save explicitly ----

    @app.post('/api/recipes/{recipe_id}/improve')
    def propose_improvement(recipe_id: str, body: dict):
        recipe = store.get(recipe_id)
        if not recipe:
            not_found(recipe_id)
        instructions = body.get('instructions')
        if not isinstance(instructions, str) or not instructions.strip():
            raise HTTPException(422, 'instructions is required, e.g. "make it healthier" or "scale to 8 servings"')
        try:
            proposal = need_nexus().improve(recipe, instructions.strip())
        except NexusError as exc:
            raise HTTPException(502, str(exc)) from None
        return {'parent_id': recipe_id, 'proposal': proposal}

    @app.post('/api/recipes/{recipe_id}/variations', status_code=201)
    def save_variation(recipe_id: str, body: dict):
        """Save a proposed (or hand-edited) improvement as a new recipe, keeping the original intact."""
        if not store.get(recipe_id):
            not_found(recipe_id)
        title, ingredients, steps = body.get('title'), body.get('ingredients'), body.get('steps')
        if not isinstance(title, str) or not title.strip():
            raise HTTPException(422, 'title is required')
        if not isinstance(ingredients, list) or not isinstance(steps, list):
            raise HTTPException(422, 'ingredients and steps must be lists of strings')
        parent = store.get(recipe_id)
        return store.create(title.strip(), ingredients, steps, servings=body.get('servings'),
                             notes=body.get('notes'), tags=body.get('tags'), parent_id=recipe_id,
                             image_url=body.get('image_url') or parent.get('image_url'),
                             variation_kind=body.get('variation_kind', 'improvement'),
                             source_name=body.get('source_name', 'variation'))

    @app.post('/api/merge/propose')
    def propose_merge(body: dict):
        ids = body.get('recipe_ids')
        if not isinstance(ids, list) or len(ids) < 2:
            raise HTTPException(422, 'recipe_ids must be a list of at least two recipe IDs')
        recipes = [store.get(i) for i in ids]
        missing = [i for i, r in zip(ids, recipes) if not r]
        if missing:
            raise HTTPException(404, f'No recipe with id(s): {", ".join(missing)}')
        try:
            proposal = need_nexus().merge(recipes, body.get('instructions'))
        except NexusError as exc:
            raise HTTPException(502, str(exc)) from None
        return {'merged_from': ids, 'proposal': proposal}

    @app.post('/api/merge', status_code=201)
    def save_merge(body: dict):
        """Save a proposed (or hand-edited) merge as a new recipe, recording which recipes it came from."""
        ids = body.get('recipe_ids')
        if not isinstance(ids, list) or len(ids) < 2:
            raise HTTPException(422, 'recipe_ids must be a list of at least two recipe IDs')
        missing = [i for i in ids if not store.get(i)]
        if missing:
            raise HTTPException(404, f'No recipe with id(s): {", ".join(missing)}')
        title, ingredients, steps = body.get('title'), body.get('ingredients'), body.get('steps')
        if not isinstance(title, str) or not title.strip():
            raise HTTPException(422, 'title is required')
        if not isinstance(ingredients, list) or not isinstance(steps, list):
            raise HTTPException(422, 'ingredients and steps must be lists of strings')
        return store.create(title.strip(), ingredients, steps, servings=body.get('servings'),
                             notes=body.get('notes'), tags=body.get('tags'), merged_from=ids,
                             image_url=body.get('image_url') or store.get(ids[0]).get('image_url'),
                             variation_kind='merge', source_name=body.get('source_name', 'merge'))

    # ---- Changing or deleting an existing saved recipe (bearer token required) ----

    @app.put('/api/recipes/{recipe_id}', dependencies=guard)
    def update_recipe(recipe_id: str, body: dict):
        if not store.get(recipe_id):
            not_found(recipe_id)
        if 'ingredients' in body and not isinstance(body['ingredients'], list):
            raise HTTPException(422, 'ingredients must be a list of strings')
        if 'steps' in body and not isinstance(body['steps'], list):
            raise HTTPException(422, 'steps must be a list of strings')
        return store.update(recipe_id, **body)

    @app.delete('/api/recipes/{recipe_id}', dependencies=guard)
    def delete_recipe(recipe_id: str):
        if not store.delete(recipe_id):
            not_found(recipe_id)
        return {'id': recipe_id, 'deleted': True}

    # ---- Web UI ----

    if WEB_DIR.is_dir():
        app.mount('/static', StaticFiles(directory=str(WEB_DIR)), name='static')

        @app.get('/')
        def index():
            return FileResponse(WEB_DIR / 'index.html')

    return app
