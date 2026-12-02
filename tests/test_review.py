"""The import review: the checks that decide which LLM proposals are applied, and the import flow around them.
No model runs here; FakeNexus returns fixed proposals."""
import time

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from recipe_manager import app as app_module
from recipe_manager import review

PAGE = """Bacon Wrapped Carrots
These are my favourite holiday side. Preheat the oven to 400°F and line a sheet pan with foil.
Ingredients
10 medium carrots
10 slices regular-cut bacon
3 tablespoons pure maple syrup
1 tablespoon Dijon mustard
½ teaspoon smoked paprika
Instructions
Wrap each carrot with a slice of bacon and secure with toothpicks.
Bake for 10 minutes, brush with the glaze, then bake another 10-12 minutes until the bacon is crisp."""

RECIPE = {'title': 'Bacon Wrapped Carrots', 'servings': '6',
          'ingredients': ['10 medium carrots', '10 slices regular-cut bacon', '3 tablespoons pure maple syrup', '1/2 teaspoon smoked paprika'],
          'steps': ['Wrap each carrot with a slice of bacon and secure with toothpicks.', 'Bake for 10 minutes, brush with the glaze.']}


def correction(kind, index, text, quote, reason='r'):
    return {'kind': kind, 'index': index, 'text': text, 'quote': quote, 'reason': reason}


# ---- corrections: only what the page itself supports ----------------------------------------------------------------

def test_a_dropped_ingredient_with_a_real_quote_is_added_in_place():
    fixed, applied, rejected = review.apply_corrections(RECIPE, [
        correction('add_ingredient', 3, '1 tablespoon Dijon mustard', '1 tablespoon Dijon mustard')], PAGE)
    assert fixed['ingredients'][3] == '1 tablespoon Dijon mustard' and len(fixed['ingredients']) == 5
    assert len(applied) == 1 and not rejected


def test_a_truncated_step_is_completed_from_the_page():
    text = 'Bake for 10 minutes, brush with the glaze, then bake another 10-12 minutes until the bacon is crisp.'
    fixed, applied, _ = review.apply_corrections(RECIPE, [correction('fix_step', 2, text, 'then bake another 10-12 minutes until the bacon is crisp')], PAGE)
    assert fixed['steps'][1] == text and applied


def test_a_quote_that_is_not_on_the_page_is_rejected():
    _, applied, rejected = review.apply_corrections(RECIPE, [
        correction('add_ingredient', 4, '2 tablespoons honey', '2 tablespoons honey')], PAGE)
    assert not applied and rejected[0]['rejected_because'] == 'its quote is not on the page'


def test_a_new_number_not_in_the_quote_is_rejected_even_with_a_real_quote():
    # The quote is on the page, but "425" isn't in it: the model is trying to change the temperature.
    _, applied, rejected = review.apply_corrections(RECIPE, [
        correction('add_step', 0, 'Preheat the oven to 425°F.', 'Preheat the oven to 400°F and line a sheet pan')], PAGE)
    assert not applied and 'not in the quote' in rejected[0]['rejected_because']


def test_a_fix_that_shortens_a_step_is_rejected():
    # Seen with gpt-oss-20b on a real page: a step rewritten from the blog's summary lost "whisk together the glaze".
    page = PAGE + '\nbrush the top side of the carrots with about a third of the glaze and return them to the oven for 10 minutes.'
    recipe = {**RECIPE, 'steps': ['Meanwhile, whisk together the maple syrup and Dijon. Brush the top side of the carrots with '
                                  'about 1/3 of the glaze, then return to the oven and cook another 10 minutes.']}
    _, applied, rejected = review.apply_corrections(recipe, [correction(
        'fix_step', 1, 'Brush the top side of the carrots with about a third of the glaze, then return to the oven for 10 minutes.',
        'brush the top side of the carrots with about a third of the glaze and return them to the oven for 10 minutes.')], page)
    assert not applied and rejected[0]['rejected_because'] == 'it would drop part of the original'


def test_a_fix_whose_additions_are_not_in_its_quote_is_rejected():
    _, applied, rejected = review.apply_corrections(RECIPE, [correction(
        'fix_step', 2, 'Bake for 10 minutes, brush with the glaze, then sprinkle generously with flaky smoked sea salt.',
        'Bake for 10 minutes, brush with the glaze')], PAGE)
    assert not applied and rejected[0]['rejected_because'] == 'what it adds is not in the quote'


def test_quotes_match_despite_fractions_curly_quotes_and_spacing():
    # The page says "½ teaspoon"; the model quotes it as "1/2 teaspoon".
    assert review.quote_on_page('1/2  teaspoon smoked paprika', review.normalize(PAGE))
    assert review.quote_on_page('Preheat the oven to 400F and line', review.normalize(PAGE.replace('400°F', '400 F')))


def test_bad_indexes_duplicates_and_no_op_corrections_are_rejected():
    _, applied, rejected = review.apply_corrections(RECIPE, [
        correction('fix_step', 9, 'x', '10 medium carrots'),
        correction('add_ingredient', 0, '10 medium carrots', '10 medium carrots'),
        correction('fix_ingredient', 1, '10 medium carrots', '10 medium carrots'),
        correction('teleport', 1, 'x', '10 medium carrots')], PAGE)
    assert not applied and [r['rejected_because'] for r in rejected] == [
        'there is no step 9', 'it is already there', 'it changes nothing', 'unknown kind teleport']


def test_several_insertions_keep_the_extracted_numbering():
    fixed, applied, _ = review.apply_corrections(RECIPE, [
        correction('add_ingredient', 0, '1 tablespoon Dijon mustard', '1 tablespoon Dijon mustard'),
        correction('add_step', 0, 'Preheat the oven to 400°F and line a sheet pan with foil.', 'Preheat the oven to 400°F and line a sheet pan with foil')], PAGE)
    assert len(applied) == 2 and fixed['steps'][0].startswith('Preheat') and fixed['ingredients'][0].startswith('1 tablespoon Dijon')


# ---- clarifications: a separate variation, never the import itself ----------------------------------------------------

def test_clarifications_insert_and_expand_and_report_which_steps_changed():
    steps, changed, used = review.apply_clarifications(RECIPE, [
        {'kind': 'insert_step', 'index': 0, 'text': 'Peel the carrots and pat them dry.', 'reason': 'prep is assumed'},
        {'kind': 'expand_step', 'index': 2, 'text': 'Turn them over halfway.', 'reason': 'even browning'},
        {'kind': 'insert_step', 'index': 2, 'text': 'Let them rest 5 minutes before serving.', 'reason': 'resting'},
        {'kind': 'expand_step', 'index': 7, 'text': 'nope', 'reason': 'bad index'}])
    assert steps == ['Peel the carrots and pat them dry.', RECIPE['steps'][0],
                     'Bake for 10 minutes, brush with the glaze. Turn them over halfway.', 'Let them rest 5 minutes before serving.']
    assert changed == [1, 3, 4] and len(used) == 3


def test_page_text_drops_scripts_navigation_and_comments():
    html = ('<html><body><nav>Home Recipes</nav><article><h1>Carrots</h1><p>Peel the carrots.</p><script>ads()</script>'
            '<div id="comments"><p>I used honey instead!</p></div></article><footer>(c) blog</footer></body></html>')
    text = review.page_text(BeautifulSoup(html, 'html.parser'))
    assert 'Peel the carrots.' in text and 'honey' not in text and 'Home Recipes' not in text and 'ads()' not in text


def test_the_context_window_grows_with_the_page():
    assert review.context_tokens('x' * 1000) == 16384
    assert review.context_tokens('x' * 60000) >= 24576 and review.context_tokens('x' * 60000) % 8192 == 0


# ---- the import flow --------------------------------------------------------------------------------------------------

class FakeNexus:
    def __init__(self, proposals=None, error=None):
        self.proposals, self.error, self.calls = proposals or {'corrections': [], 'clarifications': []}, error, []

    def review(self, recipe, page, **options):
        self.calls.append((recipe, page, options))
        if self.error:
            raise self.error
        return self.proposals


@pytest.fixture
def client(tmp_path, monkeypatch):
    config = tmp_path / 'config.json'
    config.write_text('{"db_path": "%s"}' % (tmp_path / 'recipes.db').as_posix(), encoding='utf-8')
    monkeypatch.setenv('RECIPE_NEXUS_TOKEN', 'test-token-not-real')
    monkeypatch.setattr(app_module.scraper, 'fetch', lambda url: {
        'title': RECIPE['title'], 'ingredients': list(RECIPE['ingredients']), 'steps': list(RECIPE['steps']), 'servings': '6',
        'source_url': url, 'source_name': 'web', 'image_url': None, 'notes': None, 'page_text': PAGE})
    fake = FakeNexus()
    monkeypatch.setattr(app_module, 'NexusClient', lambda *a, **k: fake)
    c = TestClient(app_module.create_app(str(config), token='manager-token'))
    c.fake = fake
    return c


def wait_for_review(client, recipe_id):
    for _ in range(100):
        review_ = client.get(f'/api/recipes/{recipe_id}/review').json()
        if review_['status'] != 'running':
            return review_
        time.sleep(0.02)
    raise AssertionError('the review never finished')


def test_an_import_answers_at_once_then_the_review_fixes_it_and_adds_a_clarified_variation(client):
    client.fake.proposals = {
        'corrections': [correction('add_ingredient', 3, '1 tablespoon Dijon mustard', '1 tablespoon Dijon mustard', 'the extraction dropped it'),
                        correction('add_ingredient', 4, '2 tablespoons honey', '2 tablespoons honey', 'invented')],
        'clarifications': [{'kind': 'insert_step', 'index': 0, 'text': 'Peel the carrots and pat them dry.', 'reason': 'prep is assumed'}]}
    created = client.post('/api/import/url', json={'url': 'https://example.com/carrots'})
    assert created.status_code == 201 and created.json()['review'] == {'status': 'running'}
    recipe_id = created.json()['id']
    done = wait_for_review(client, recipe_id)
    assert done['status'] == 'done' and len(done['detail']['applied']) == 1 and len(done['detail']['rejected']) == 1
    recipe = client.get(f'/api/recipes/{recipe_id}').json()
    assert '1 tablespoon Dijon mustard' in recipe['ingredients'] and '2 tablespoons honey' not in recipe['ingredients']
    assert 'Import review: 1 correction checked against the page and applied' in recipe['notes']
    assert recipe['steps'] == RECIPE['steps']                       # the assumed step is NOT in the import itself
    clarified = client.get(f'/api/recipes/{done["detail"]["clarified_id"]}').json()
    assert clarified['parent_id'] == recipe_id and clarified['variation_kind'] == 'clarified'
    assert clarified['steps'][0] == 'Peel the carrots and pat them dry.' and '1 tablespoon Dijon mustard' in clarified['ingredients']
    assert client.fake.calls[0][2] == {'model': 'gpt-oss:20b', 'think': 'medium', 'timeout': 600}


def test_a_faithful_extraction_is_left_alone(client):
    recipe_id = client.post('/api/import/url', json={'url': 'https://example.com/carrots'}).json()['id']
    done = wait_for_review(client, recipe_id)
    assert done['status'] == 'done' and not done['detail']['applied'] and done['detail']['clarified_id'] is None
    assert client.get(f'/api/recipes/{recipe_id}/variations').json()['items'] == []


def test_a_failed_review_keeps_the_import_and_says_why(client):
    client.fake.error = RuntimeError('Nexus is down')
    recipe_id = client.post('/api/import/url', json={'url': 'https://example.com/carrots'}).json()['id']
    done = wait_for_review(client, recipe_id)
    assert done['status'] == 'failed' and 'Nexus is down' in done['detail']['error']
    assert client.get(f'/api/recipes/{recipe_id}').json()['ingredients'] == RECIPE['ingredients']


def test_an_import_can_skip_the_review(client):
    created = client.post('/api/import/url', json={'url': 'https://example.com/carrots', 'review': False}).json()
    assert created['review'] == {'status': 'off'} and not client.fake.calls
    assert client.get(f'/api/recipes/{created["id"]}/review').json()['status'] == 'none'


def test_rerunning_a_review_needs_the_token_and_an_imported_original(client):
    client.fake.proposals['clarifications'] = [{'kind': 'insert_step', 'index': 0, 'text': 'Peel the carrots.', 'reason': 'assumed'}]
    recipe_id = client.post('/api/import/url', json={'url': 'https://example.com/carrots', 'review': False}).json()['id']
    assert client.post(f'/api/recipes/{recipe_id}/review').status_code == 401
    auth = {'Authorization': 'Bearer manager-token'}
    assert client.post(f'/api/recipes/{recipe_id}/review', headers=auth).json() == {'status': 'running'}
    clarified_id = wait_for_review(client, recipe_id)['detail']['clarified_id']
    assert client.post(f'/api/recipes/{clarified_id}/review', headers=auth).status_code == 422
    manual = client.post('/api/recipes', json={'title': 'Toast', 'ingredients': ['bread'], 'steps': ['Toast it.']}).json()
    assert client.post(f'/api/recipes/{manual["id"]}/review', headers=auth).status_code == 422


def test_deleting_a_reviewed_recipe_removes_its_review(client):
    recipe_id = client.post('/api/import/url', json={'url': 'https://example.com/carrots'}).json()['id']
    wait_for_review(client, recipe_id)
    assert client.delete(f'/api/recipes/{recipe_id}', headers={'Authorization': 'Bearer manager-token'}).status_code == 200
    assert client.get(f'/api/recipes/{recipe_id}/review').status_code == 404
