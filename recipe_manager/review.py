"""The import review: after a recipe page is scraped, an LLM (gpt-oss-20b through Nexus, reasoning on) reads the page
text beside the extracted recipe and proposes two different kinds of change, which are treated differently:

* corrections -- the extraction missed or garbled something the page says (a dropped ingredient, a quantity that
  differs from the page, a step cut short). Each must quote the page. The code, not the model, checks that the quote
  really is on the page and that every new number in the corrected text appears in that quote; only corrections
  that pass are applied to the imported recipe. The model can therefore only fix what the page itself supports.
* clarifications -- steps the poster skipped because they seemed obvious (peel the carrots, pat them dry). These
  can't be quoted by definition, so they never touch the imported recipe: they go into a separate "clarified"
  variation linked to it, so the faithful version is always one tap away.

Everything here except NexusClient.review is plain code, so the checks are unit-tested without a model.
"""
import copy
import re
import unicodedata

MAX_PAGE_CHARS = 60000          # ~15k tokens: a long recipe blog post with its recipe card
MAX_ITEMS = 40

# Page parts that are never the recipe: chrome, ads, scripts and reader comments.
NOISE_TAGS = ('script', 'style', 'noscript', 'iframe', 'svg', 'form', 'nav', 'header', 'footer', 'aside', 'button')
NOISE_SELECTORS = ('#comments', '.comments', '.comment-list', '#respond', '.comment-respond', '.wprm-recipe-ratings',
                   '.sharedaddy', '.social-share', '.related-posts', '.jp-relatedposts', '[class*="advert"]', '[id*="advert"]',
                   '.adthrive', '[class*="newsletter"]', '[class*="sidebar"]')

SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['corrections', 'clarifications'],
    'properties': {
        'corrections': {
            'type': 'array',
            'maxItems': MAX_ITEMS,
            'items': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['kind', 'index', 'text', 'quote', 'reason'],
                'properties': {
                    'kind': {'type': 'string', 'enum': ['fix_ingredient', 'add_ingredient', 'fix_step', 'add_step', 'fix_title', 'fix_servings']},
                    'index': {'type': 'integer', 'description': '1-based number of the ingredient/step to fix, or to insert after (0 = at the start); 0 for title/servings'},
                    'text': {'type': 'string', 'description': 'the corrected or added text'},
                    'quote': {'type': 'string', 'description': 'the exact words on the page that support this, copied verbatim'},
                    'reason': {'type': 'string'},
                },
            },
        },
        'clarifications': {
            'type': 'array',
            'maxItems': MAX_ITEMS,
            'items': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['kind', 'index', 'text', 'reason'],
                'properties': {
                    'kind': {'type': 'string', 'enum': ['insert_step', 'expand_step']},
                    'index': {'type': 'integer', 'description': 'insert_step: insert after this step number (0 = at the start); expand_step: the step number to add detail to'},
                    'text': {'type': 'string', 'description': 'insert_step: the whole new step; expand_step: the sentence(s) to add at the end of that step'},
                    'reason': {'type': 'string'},
                },
            },
        },
    },
}

INSTRUCTIONS = """You review a recipe that was extracted automatically from a web page. You get the page's text and the extracted recipe.

Return two lists.

1. corrections: places where the extracted recipe does not match the page's RECIPE CARD (its ingredient list and
   numbered instructions) -- an ingredient or step the extraction dropped, a quantity, temperature or time that
   differs from the card, a word or unit cut off by the scraper ("bake for 10," where the card says "10 to 12
   minutes"), a wrong title or yield. The card is authoritative: the article text around it often summarizes or
   paraphrases the recipe, so NEVER change a step or ingredient to match the article's wording, and never shorten an
   item or drop any of its details -- a correction only completes or fixes it, keeping everything else word for word.
   Every correction MUST include `quote`: words copied EXACTLY from the page
   (character for character, 5 to 40 words) that support it. If you cannot quote the page, it is not a correction.
   Never "improve" the recipe here, never change an amount, temperature or time the page does not state, and never
   use reader comments. If the extraction is faithful, return an empty list.
   Numbers: `index` is the 1-based ingredient/step number from the extracted recipe. For add_ingredient/add_step it is
   the item to insert after (0 = at the start). For fix_title/fix_servings use 0.

2. clarifications: what a home cook following this recipe for the first time would have to guess, because the
   poster assumed it was obvious. Read every step and ask what a beginner would need. Look in particular for:
   - prep that never happens: washing, peeling, trimming, drying, chopping, measuring, softening butter, preheating
     the oven or pan, greasing or lining a pan;
   - vague timing or doneness: "until tender", "until thickened", "cook through" with no time -- add a typical time
     range AND the visual or texture cue (e.g. "about 8 to 10 minutes, until a fork slides in easily");
   - heat levels left out (which burner setting), pan sizes, how to tell oil or butter is ready;
   - an ingredient in the list that no step uses, or a step that uses something never prepared;
   - finishing: resting, cooling, seasoning to taste before serving.
   A short recipe written as one or two dense steps usually has several of these. Do not restate or reword what the
   steps already say, do not add substitutions, variations or serving ideas, and keep each addition to one or two
   short practical sentences. insert_step adds a new step after step `index` (0 = before the first); expand_step
   appends sentences to the end of step `index`. Return an empty list only if a beginner could genuinely follow the
   recipe without guessing anything.

Answer with the JSON object only."""


RECIPE_CARDS = ('.wprm-recipe-container', '.wprm-recipe', '.tasty-recipes', '.mv-create-card', '[itemtype*="Recipe"]',
                '.recipe-card', '.easyrecipe')


def _text(element):
    lines = [re.sub(r'\s+', ' ', line).strip() for line in element.get_text('\n').split('\n')]
    return '\n'.join(line for line in lines if line)


def page_text(soup):
    """Readable text of a scraped page without its chrome, ads, scripts and comments.

    Class-name rules such as [class*="sidebar"] also match wrappers like <body class="... sidebar-primary"> or
    <div class="content-sidebar-wrap"> that hold the whole post, so nothing that contains the post or a recipe card
    is ever removed, and if cleaning still leaves little of the post, only scripts and styles are stripped."""
    soup = copy.copy(soup)
    for tag in soup(('script', 'style', 'noscript', 'svg', 'iframe')):
        tag.decompose()
    root = soup.find('article') or soup.find('main') or soup.body or soup
    plain = _text(root)
    keep = [root, *[card for selector in RECIPE_CARDS for card in root.select(selector)]]

    def protected(tag):
        return any(tag is k or k in tag.descendants for k in keep)

    for tag in root(NOISE_TAGS):
        if tag.parent is not None and not protected(tag):
            tag.decompose()
    for selector in NOISE_SELECTORS:
        try:
            matches = root.select(selector)
        except Exception:
            continue
        for tag in matches:
            if tag.parent is not None and not protected(tag):
                tag.decompose()
    text = _text(root)
    if len(text) < 0.2 * len(plain):
        text = plain
    return text[:MAX_PAGE_CHARS]


FRACTIONS = {'½': '1/2', '⅓': '1/3', '⅔': '2/3', '¼': '1/4', '¾': '3/4', '⅛': '1/8', '⅜': '3/8', '⅝': '5/8', '⅞': '7/8',
             '⅕': '1/5', '⅖': '2/5', '⅗': '3/5', '⅘': '4/5', '⅙': '1/6', '⅚': '5/6'}


def normalize(text):
    """Lower-case text with vulgar fractions spelled out, quotes/dashes/degree signs unified and spaces collapsed, so
    a quote still matches when the model retypes "½" as "1/2" or a curly apostrophe as a straight one."""
    text = unicodedata.normalize('NFKC', text or '')
    for symbol, spelled in FRACTIONS.items():
        text = text.replace(symbol, ' ' + spelled + ' ')
    text = text.replace('⁄', '/')
    text = re.sub(r'[‘’‛′]', "'", text)
    text = re.sub(r'[“”‟″]', '"', text)
    text = re.sub(r'[‐‑‒–—―]', '-', text)
    text = re.sub(r'(?<=\d)\s*°\s*', '', text)                    # 400°F, 400 °F -> 400F
    text = re.sub(r'(?<=\d)\s+(?=[FfCc]\b)', '', text)             # 400 F -> 400F
    text = re.sub(r'(?<=\d)\s*-\s*(?=\d)', '-', text)
    return re.sub(r'\s+', ' ', text).strip().lower()


def numbers(text):
    """The numbers in a text, fractions and ranges kept whole: '1 1/2 cups, 20-25 min' -> {'1', '1/2', '20-25'}."""
    return set(re.findall(r'\d+(?:[./-]\d+)*', normalize(text)))


STOPWORDS = {'the', 'and', 'with', 'then', 'into', 'from', 'until', 'about', 'each', 'them', 'they', 'this', 'that',
             'your', 'over', 'more', 'another', 'side', 'will', 'have', 'when', 'once'}


def words(text):
    """Content words (4+ letters, not filler) of a text, for checking that a correction's additions come from its quote."""
    return {w for w in re.findall(r"[a-z][a-z']{3,}", normalize(text)) if w not in STOPWORDS}


def quote_on_page(quote, page):
    q = normalize(quote)
    return len(q) >= 12 and q in page


def check_correction(item, recipe, page):
    """Why a correction can't be applied, or None when it can. `page` is already normalized."""
    kind, index, text = item.get('kind'), item.get('index'), (item.get('text') or '').strip()
    if not text:
        return 'empty text'
    if not quote_on_page(item.get('quote', ''), page):
        return 'its quote is not on the page'
    field = 'ingredients' if 'ingredient' in kind else 'steps' if 'step' in kind else None
    if kind.startswith('fix_') and field:
        if not isinstance(index, int) or not 1 <= index <= len(recipe[field]):
            return f'there is no {field[:-1]} {index}'
        before = recipe[field][index - 1]
    elif kind.startswith('add_') and field:
        if not isinstance(index, int) or not 0 <= index <= len(recipe[field]):
            return f'cannot insert after {field[:-1]} {index}'
        before = ''
        if any(normalize(text) == normalize(existing) for existing in recipe[field]):
            return 'it is already there'
    elif kind == 'fix_title':
        before = recipe.get('title') or ''
    elif kind == 'fix_servings':
        before = recipe.get('servings') or ''
    else:
        return f'unknown kind {kind}'
    if normalize(text) == normalize(before):
        return 'it changes nothing'
    if before and len(normalize(text)) < 0.85 * len(normalize(before)):
        # A correction completes or fixes an item; a shorter "fix" drops part of it (seen in testing: a step rewritten
        # from the blog's summary lost "whisk together the glaze", another lost its doneness test).
        return 'it would drop part of the original'
    added = words(text) - words(before)
    if added and len(added & words(item['quote'])) < 0.6 * len(added):
        return 'what it adds is not in the quote'
    new_numbers = numbers(text) - numbers(before)
    unsupported = sorted(n for n in new_numbers if n not in numbers(item['quote']))
    if unsupported:
        return 'its numbers ' + ', '.join(unsupported) + ' are not in the quote'
    return None


def apply_corrections(recipe, corrections, page_text_):
    """The recipe with every checked correction applied, plus what was applied and what was rejected (and why).
    Insertions are applied from the end backwards so each index still refers to the extracted recipe's numbering."""
    page = normalize(page_text_)
    result = {'title': recipe['title'], 'servings': recipe.get('servings'),
              'ingredients': list(recipe['ingredients']), 'steps': list(recipe['steps'])}
    accepted, rejected = [], []
    for item in corrections[:MAX_ITEMS]:
        problem = check_correction(item, recipe, page)
        (rejected if problem else accepted).append({**item, **({'rejected_because': problem} if problem else {})})
    for item in accepted:                                 # replacements first: they don't move anything
        kind, text = item['kind'], item['text'].strip()
        if kind == 'fix_title':
            result['title'] = text
        elif kind == 'fix_servings':
            result['servings'] = text
        elif kind in ('fix_ingredient', 'fix_step'):
            result['ingredients' if kind == 'fix_ingredient' else 'steps'][item['index'] - 1] = text
    inserts = [i for i in accepted if i['kind'] in ('add_ingredient', 'add_step')]
    for item in sorted(inserts, key=lambda i: i['index'], reverse=True):
        field = 'ingredients' if item['kind'] == 'add_ingredient' else 'steps'
        result[field].insert(item['index'], item['text'].strip())
    return result, accepted, rejected


def apply_clarifications(recipe, clarifications):
    """Steps with the assumed steps inserted and details appended, and the 1-based numbers of the steps that changed."""
    steps = list(recipe['steps'])
    usable = []
    for item in clarifications[:MAX_ITEMS]:
        text, index = (item.get('text') or '').strip(), item.get('index')
        if not text or not isinstance(index, int):
            continue
        if item.get('kind') == 'expand_step' and 1 <= index <= len(steps):
            usable.append(item)
        elif item.get('kind') == 'insert_step' and 0 <= index <= len(steps) and normalize(text) not in {normalize(s) for s in steps}:
            usable.append(item)
    for item in usable:
        if item['kind'] == 'expand_step':
            step = steps[item['index'] - 1].rstrip()
            steps[item['index'] - 1] = step + ('' if step.endswith(('.', '!', '?')) else '.') + ' ' + item['text'].strip()
    # Track which steps changed: expanded ones by their original number, then each insertion (applied from the end
    # backwards so every index still means the original numbering) shifts the flags along with the steps.
    changed = {i['index'] for i in usable if i['kind'] == 'expand_step'}
    flags = [n + 1 in changed for n in range(len(steps))]
    for item in sorted((i for i in usable if i['kind'] == 'insert_step'), key=lambda i: i['index'], reverse=True):
        steps.insert(item['index'], item['text'].strip())
        flags.insert(item['index'], True)
    return steps, [n + 1 for n, flag in enumerate(flags) if flag], usable


def prompt(recipe, page):
    lines = ['PAGE TEXT:', page, '', 'EXTRACTED RECIPE:', f'Title: {recipe["title"]}', f'Servings: {recipe.get("servings") or "not given"}',
             'Ingredients:'] + [f'{n}. {i}' for n, i in enumerate(recipe['ingredients'], 1)] + ['Steps:'] + \
            [f'{n}. {s}' for n, s in enumerate(recipe['steps'], 1)]
    return '\n'.join(lines)


# Reasoning at "medium" used 5,000-6,000 tokens on a real 11k-character page, so the budget leaves room for longer ones.
MAX_OUTPUT_TOKENS = 12288


def context_tokens(text):
    """A context window that fits the prompt plus the reasoning and answer budget, in steps of 8k."""
    needed = (len(text) + len(INSTRUCTIONS)) // 3 + MAX_OUTPUT_TOKENS + 1024
    return max(16384, -(-needed // 8192) * 8192)


def summarize(applied, rejected):
    parts = []
    if applied:
        parts.append(f'Import review: {len(applied)} correction{"s" if len(applied) != 1 else ""} checked against the page and applied ('
                     + '; '.join(f'{c["kind"].replace("_", " ")}: {c["reason"]}' for c in applied)[:600] + ').')
    if rejected:
        parts.append(f'{len(rejected)} suggested correction{"s were" if len(rejected) != 1 else " was"} not applied because the page does not support '
                     + ('them' if len(rejected) != 1 else 'it') + '.')
    return ' '.join(parts) or None
