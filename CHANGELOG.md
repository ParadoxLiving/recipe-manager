# Changelog

All notable changes to this project are documented here, newest first.

## [Unreleased]

### Added

- An LLM import review: after a recipe is imported from a web page, gpt-oss-20b reads the page beside the
  extracted recipe. Corrections it can quote from the page (a dropped ingredient, a quantity or step the
  extraction got wrong) are checked by the server and applied to the import; steps the poster assumed
  (peeling, drying, preheating) become a separate "clarified" variation, so the faithful import is never
  rewritten. The import answers at once and the review runs in the background; the recipe page shows how
  it went, and `GET /api/recipes/{id}/review` reports it. Set `review.enabled` to false in `config.json`
  to turn it off, or send `"review": false` with one import.
- Initial release: saved recipes with variation/merge lineage, TheMealDB and recipe-URL
  import, LLM-backed improve/merge (propose-then-save), a REST API with a no-auth
  read/search/save-new vs. bearer-token update/delete split, and a vanilla-JS web UI.
- Git repository, `docs/API.md`, `ROADMAP.md`.
