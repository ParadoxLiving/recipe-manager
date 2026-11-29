# Changelog

All notable changes to this project are documented here, newest first.

## [Unreleased]

### Changed

- **Security:** adding, importing and LLM improve/merge now need the bearer token, like editing and
  deleting. Reading and searching stay open. The web UI remembers the token in the browser.

### Added

- Recipe pictures (as links to the source site), saved from URL and TheMealDB imports.
- Times on URL imports, plus equipment and card notes from WP Recipe Maker pages.
- Import from sites `recipe-scrapers` has no dedicated scraper for.

### Fixed

- When no Nexus computer picks up an LLM request, the error now says so.
- Deleting a recipe that had variations returned a 500.

### Added

- Initial release: saved recipes with variation/merge lineage, TheMealDB and recipe-URL
  import, LLM-backed improve/merge (propose-then-save), a REST API with a no-auth
  read/search/save-new vs. bearer-token update/delete split, and a vanilla-JS web UI.
- Git repository, `docs/API.md`, `ROADMAP.md`.
