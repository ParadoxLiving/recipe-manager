# Roadmap

What shipped is in [CHANGELOG.md](CHANGELOG.md).

## Shipped

- [x] Core app: FastAPI + SQLite, saved recipes with variation/merge lineage
- [x] Import from TheMealDB (keyless) and arbitrary recipe URLs via `recipe-scrapers`
- [x] LLM-backed improve/merge via Nexus-Compute, propose-then-explicitly-save (never
      auto-overwrites)
- [x] REST API: reading/searching open; adding, importing, changing, deleting and LLM calls need
      the bearer token
- [x] Vanilla-JS web UI (list, search, detail, lineage, edit, improve, merge)
- [x] Registered with Process-Deck as a managed service
- [x] Sophia adapter (`sophia.adapters.recipe_manager`) so Sophia can search, import and
      propose/save recipes by voice/chat -- see the `sophia` repo
- [x] Published at `recipes.paradoxliving.org` through nginx
- [x] Import from sites without a dedicated scraper, via their embedded recipe data
- [x] Picture links, times, and (on WP Recipe Maker pages) equipment and card notes on import
- [x] Git repo, docs/ split, roadmap

## Next

- [ ] Built-in "scale this recipe" operation (servings multiplier, with ingredient-quantity
      parsing) instead of doing it by hand via the LLM each time
- [ ] Shopping list: combine ingredients across one or more selected recipes into one
      deduplicated list

## Later

- [ ] Recipe photos: upload, and keep a local copy (today only the source site's picture link is
      stored, so it disappears if the site removes it)
- [ ] Spot duplicates on import, and a "re-import" button
- [ ] Optionally import the longer how-to text that some sites put above the recipe card
- [ ] Equipment and card notes from page layouts other than WP Recipe Maker
- [ ] Remove deleted recipes' IDs from other recipes' "merged from" lists
- [ ] Automated tests (there are none yet)
- [ ] Merge picker in the web UI (it currently asks you to type a recipe ID)
- [ ] Meal planning: assign saved recipes to days of a week/calendar view
- [ ] Additional import sources (e.g. Spoonacular/Edamam, gated behind their own optional
      API key), reusing the existing `recipe_manager/sources/` plug-in point
- [ ] Print/export view (clean single-page printout of one recipe)
- [ ] Multi-user support (currently single shared household collection)

## Known limitations

- Some recipe sites block `recipe-scrapers`' requests outright (e.g. allrecipes.com returns
  403); there's no workaround besides trying a different source for that recipe.
- The LLM improve/merge flow depends on Nexus-Compute being reachable and a valid
  `RECIPE_NEXUS_TOKEN`; without it those two endpoints return 503 but everything else still
  works.
- LLM drafts need a Nexus computer that will take text jobs. They wait, then fail, while every such
  computer is paused (a game is running), its model server is down, or Nexus's memory estimate says
  the job does not fit beside what is running (seen on james-desktop during library encodes).
- URL import makes the server fetch whatever address is given, including home-network ones. Only
  token holders can use it; it does not block private addresses.
- LLM requests can take longer than a reverse proxy's read timeout (the nginx example uses 200s;
  a 60s timeout can fail them with a 504).
