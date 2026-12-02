# REST API reference

Base URL: `http://<host>:8807`. JSON in, JSON out. Errors are FastAPI's usual
`{"detail": "..."}` with the matching HTTP status.

## No authentication needed

Reading, searching, and saving/importing a *new* recipe are open on the home LAN (same trust
level as `sophia-kiosk`'s read routes) -- this is also what makes importing and the LLM proposal
step easy for Sophia to call without holding a token.

| Method & path | Body | Behavior |
| --- | --- | --- |
| `GET /api/health` | - | `{"ok": true}` |
| `GET /api/recipes?q=&tag=&favorite=&limit=&offset=` | - | Paginated list of summaries (no ingredients/steps body) |
| `GET /api/recipes/{id}` | - | Full recipe; 404 if absent |
| `GET /api/recipes/{id}/variations` | - | Direct children (summaries) |
| `GET /api/recipes/{id}/lineage` | - | Ancestor chain, closest first (summaries) |
| `POST /api/recipes` | `{title, ingredients[], steps[], servings?, notes?, tags[]?, favorite?, source_url?, source_name?, image_url?}` | Create a new recipe from scratch; 201 |
| `GET /api/sources/themealdb/search?q=` | - | `{"items": [{"id","title","thumbnail"}]}` from TheMealDB |
| `POST /api/import/themealdb/{meal_id}` | - | Fetch that TheMealDB recipe and save it; 201 |
| `POST /api/import/url` | `{"url", "review"?: bool}` | Scrape a recipe site via `recipe-scrapers` (schema.org `Recipe` JSON-LD) and save it; 201; 502 if the page has no parseable recipe. Answers at once with the saved recipe plus `"review": {"status": "running"}` (or `"off"`, or `"skipped"` with a `reason`); the import review then runs in the background -- see below. `"review": false` skips it |
| `GET /api/recipes/{id}/review` | - | How this recipe's import review went: `{"recipe_id", "status", "detail", "started_at", "finished_at"}` with `status` `running`, `done`, `failed` or `skipped`, or just `{"status": "none"}` if it never had one. When done, `detail` lists the `applied` and `rejected` corrections (each with the page `quote`, and a `rejected_because` for rejected ones), the `clarifications` used, `clarified_id` (the clarified variation, or null) and `changed_steps`; when failed, `detail.error` |
| `POST /api/recipes/{id}/improve` | `{"instructions"}` | Ask the LLM to propose a revised version (e.g. "make it healthier", "scale to 8 servings"). **Nothing is saved.** Returns `{"parent_id", "proposal": {title, ingredients[], steps[], servings, notes}}`; 503 if no Nexus token is configured, 502 if the job fails |
| `POST /api/recipes/{id}/variations` | `{title, ingredients[], steps[], servings?, notes?, tags[]?, variation_kind?}` | Save a proposal (or a hand-edited one) as a new recipe with `parent_id = id`; 201 |
| `POST /api/merge/propose` | `{"recipe_ids": [id, id, ...], "instructions"?}` | Ask the LLM to combine 2+ recipes. **Nothing is saved.** Returns `{"merged_from", "proposal": {...}}` |
| `POST /api/merge` | `{recipe_ids[], title, ingredients[], steps[], servings?, notes?, tags[]?}` | Save a merge proposal (or hand-edited one) as a new recipe with `merged_from = recipe_ids`; 201 |

## Bearer token required (`Authorization: Bearer <RECIPE_MANAGER_TOKEN>`)

Only these change or remove a recipe that's already saved:

| Method & path | Body | Behavior |
| --- | --- | --- |
| `PUT /api/recipes/{id}` | Any subset of `{title, ingredients[], steps[], servings, notes, tags[], favorite, source_url, source_name}` | Update an existing recipe in place (e.g. toggling `favorite`, fixing a typo); 404 if absent |
| `DELETE /api/recipes/{id}` | - | Delete a recipe (and its review record); 404 if absent |
| `POST /api/recipes/{id}/review` | - | Review an already-saved URL import again, reading its page afresh; 202 with `{"status": "running"}` (or `skipped`/`off`). It may apply checked corrections to the recipe in place, hence the token. 422 unless the recipe is an original with a `source_url`; 409 if a review of it is already running; 502 if the page can't be read |

Unauthenticated or wrong-token requests to these get 401. Everything above them never
returns 401.

## The import review

After `POST /api/import/url` saves a recipe, an LLM (by default `gpt-oss:20b` through Nexus, reasoning
at `medium`) reads the page's text beside the extracted recipe. Page chrome, scripts,
ads and reader comments are stripped first. It proposes two kinds of change, handled differently:

- **Corrections** -- places where the extraction doesn't match the page: a dropped ingredient or step, a
  quantity, temperature or time that differs from the page, a step cut short, a wrong title or yield. Each
  must quote the page. The server, not the model, checks that the quote really is on the page (ignoring
  case, spacing, curly quotes and `½`-style fractions) and that every number the correction introduces
  appears in that quote. Corrections that pass are applied to the imported recipe in place, with a line in
  its notes; the rest are recorded as rejected and change nothing. If the recipe was edited while the review
  ran, nothing is applied and the corrections are only reported.
- **Clarifications** -- steps the poster skipped as obvious (peeling, drying, preheating, resting). These
  can't be quoted, so they never touch the imported recipe: they become a new variation with
  `variation_kind: "clarified"` and `source_name: "import-review"`, linked to it by `parent_id`.

A review takes 30 seconds to a few minutes; the import doesn't wait for it. It needs the Nexus client token
(it is `skipped` without one). Configure it in `config.json`:

```json
"review": {"enabled": true, "model": "gpt-oss:20b", "think": "medium", "timeout": 600}
```

## Adding another recipe source

`recipe_manager/sources/` is a small plug-in point: each module normalizes to
`{"title", "ingredients": [str], "steps": [str], "servings": str|None, "source_url", "source_name"}`.
`themealdb.py` and `scraper.py` (for `recipe-scrapers`, arbitrary site URLs) are the two built in.
A paid API (Spoonacular, Edamam) can be added the same way, gated behind its own optional env-var
key, without touching the API or database layer.
