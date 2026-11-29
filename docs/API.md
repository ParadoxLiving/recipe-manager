# REST API reference

Base URL: `http://<host>:8807`. JSON in, JSON out. Errors are FastAPI's usual
`{"detail": "..."}` with the matching HTTP status.

## No authentication needed

Only reading and searching are open. The app is published outside the home network, so everything
that writes, fetches a page or uses the LLM needs the token (next section).

| Method & path | Body | Behavior |
| --- | --- | --- |
| `GET /api/health` | - | `{"ok": true}` |
| `GET /api/recipes?q=&tag=&favorite=&limit=&offset=` | - | Paginated list of summaries (no ingredients/steps body) |
| `GET /api/recipes/{id}` | - | Full recipe; 404 if absent |
| `GET /api/recipes/{id}/variations` | - | Direct children (summaries) |
| `GET /api/recipes/{id}/lineage` | - | Ancestor chain, closest first (summaries) |
| `GET /api/sources/themealdb/search?q=` | - | `{"items": [{"id","title","thumbnail"}]}` from TheMealDB |

## Bearer token required (`Authorization: Bearer <RECIPE_MANAGER_TOKEN>`)

| Method & path | Body | Behavior |
| --- | --- | --- |
| `POST /api/recipes` | `{title, ingredients[], steps[], servings?, notes?, tags[]?, favorite?, source_url?, source_name?, image_url?}` | Create a new recipe from scratch; 201 |
| `POST /api/import/themealdb/{meal_id}` | - | Fetch that TheMealDB recipe and save it; 201 |
| `POST /api/import/url` | `{"url"}` | Scrape a recipe site via `recipe-scrapers` (schema.org `Recipe` JSON-LD, including sites it has no dedicated scraper for) with picture, notes and times where present, and save it; 201; 502 if the page has no parseable recipe |
| `POST /api/recipes/{id}/improve` | `{"instructions"}` | Ask the LLM to propose a revised version (e.g. "make it healthier", "scale to 8 servings"). **Nothing is saved.** Returns `{"parent_id", "proposal": {title, ingredients[], steps[], servings, notes}}`; 503 if no Nexus token is configured, 502 if the job fails |
| `POST /api/recipes/{id}/variations` | `{title, ingredients[], steps[], servings?, notes?, tags[]?, variation_kind?}` | Save a proposal (or a hand-edited one) as a new recipe with `parent_id = id`; 201 |
| `POST /api/merge/propose` | `{"recipe_ids": [id, id, ...], "instructions"?}` | Ask the LLM to combine 2+ recipes. **Nothing is saved.** Returns `{"merged_from", "proposal": {...}}` |
| `POST /api/merge` | `{recipe_ids[], title, ingredients[], steps[], servings?, notes?, tags[]?}` | Save a merge proposal (or hand-edited one) as a new recipe with `merged_from = recipe_ids`; 201 |
| `PUT /api/recipes/{id}` | Any subset of `{title, ingredients[], steps[], servings, notes, tags[], favorite, source_url, source_name, image_url}` | Update an existing recipe in place (e.g. toggling `favorite`, fixing a typo); 404 if absent |
| `DELETE /api/recipes/{id}` | - | Delete a recipe; 404 if absent |

Unauthenticated or wrong-token requests to these get 401. `DELETE` moves the deleted recipe's
variations up to its parent (or makes them originals).

## Adding another recipe source

`recipe_manager/sources/` is a small plug-in point: each module normalizes to
`{"title", "ingredients": [str], "steps": [str], "servings": str|None, "source_url", "source_name"}`, plus optional `"image_url"` and `"notes"`.
`themealdb.py` and `scraper.py` (for `recipe-scrapers`, arbitrary site URLs) are the two built in.
A paid API (Spoonacular, Edamam) can be added the same way, gated behind its own optional env-var
key, without touching the API or database layer.
