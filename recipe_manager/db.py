"""SQLite storage for saved recipes, with variation/merge lineage.

One table. A recipe is either an original (parent_id and merged_from both null), a variation
(parent_id set: an improvement, a scaling, a manual edit-as-copy) or a merge (merged_from set:
a list of recipe IDs it was produced from). Nothing is ever overwritten by an LLM proposal --
proposals are returned to the caller and only become rows when explicitly saved.
"""
import functools
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS recipes (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    ingredients TEXT NOT NULL,      -- JSON list of strings
    steps TEXT NOT NULL,            -- JSON list of strings
    servings TEXT,
    notes TEXT,
    tags TEXT NOT NULL DEFAULT '[]',   -- JSON list of strings
    favorite INTEGER NOT NULL DEFAULT 0,
    source_url TEXT,
    source_name TEXT,
    image_url TEXT,
    parent_id TEXT REFERENCES recipes(id),
    variation_kind TEXT,            -- 'improvement', 'scale', 'merge', 'edit', or null for an original
    merged_from TEXT,               -- JSON list of recipe IDs, only set for a merge
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_recipes_parent ON recipes(parent_id);
CREATE INDEX IF NOT EXISTS idx_recipes_title ON recipes(title);
CREATE TABLE IF NOT EXISTS import_reviews (
    recipe_id TEXT PRIMARY KEY REFERENCES recipes(id) ON DELETE CASCADE,
    status TEXT NOT NULL,           -- 'running', 'done', 'failed' or 'skipped'
    detail TEXT,                    -- JSON: applied/rejected corrections, clarified variation id, or the error
    started_at REAL NOT NULL,
    finished_at REAL
);
"""

LIST_FIELDS = ('id', 'title', 'servings', 'tags', 'favorite', 'source_url', 'source_name', 'image_url',
               'parent_id', 'variation_kind', 'merged_from', 'created_at', 'updated_at')


def locked(method):
    """One SQLite connection is shared by the request threads and the import-review thread; take turns."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return wrapper


class RecipeStore:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA foreign_keys = ON')
        self.conn.executescript(SCHEMA)
        if 'image_url' not in {r[1] for r in self.conn.execute('PRAGMA table_info(recipes)')}:
            self.conn.execute('ALTER TABLE recipes ADD COLUMN image_url TEXT')
        self.conn.commit()

    @staticmethod
    def _row(row):
        d = dict(row)
        d['ingredients'] = json.loads(d['ingredients'])
        d['steps'] = json.loads(d['steps'])
        d['tags'] = json.loads(d['tags'])
        d['merged_from'] = json.loads(d['merged_from']) if d['merged_from'] else None
        d['favorite'] = bool(d['favorite'])
        return d

    @locked
    def create(self, title, ingredients, steps, servings=None, notes=None, tags=None, favorite=False,
               source_url=None, source_name=None, parent_id=None, variation_kind=None, merged_from=None,
               image_url=None):
        recipe_id = uuid.uuid4().hex
        now = time.time()
        self.conn.execute(
            'INSERT INTO recipes (id, title, ingredients, steps, servings, notes, tags, favorite, source_url, '
            'source_name, parent_id, variation_kind, merged_from, created_at, updated_at, image_url) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (recipe_id, title, json.dumps(ingredients), json.dumps(steps), servings, notes,
             json.dumps(tags or []), int(bool(favorite)), source_url, source_name, parent_id,
             variation_kind, json.dumps(merged_from) if merged_from else None, now, now, image_url))
        self.conn.commit()
        return self.get(recipe_id)

    @locked
    def get(self, recipe_id):
        row = self.conn.execute('SELECT * FROM recipes WHERE id = ?', (recipe_id,)).fetchone()
        return self._row(row) if row else None

    @locked
    def update(self, recipe_id, **fields):
        if not self.get(recipe_id):
            return None
        allowed = {'title', 'ingredients', 'steps', 'servings', 'notes', 'tags', 'favorite', 'source_url', 'source_name', 'image_url'}
        sets, values = [], []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key in ('ingredients', 'steps', 'tags'):
                value = json.dumps(value)
            elif key == 'favorite':
                value = int(bool(value))
            sets.append(f'{key} = ?')
            values.append(value)
        if not sets:
            return self.get(recipe_id)
        sets.append('updated_at = ?')
        values.append(time.time())
        values.append(recipe_id)
        self.conn.execute(f'UPDATE recipes SET {", ".join(sets)} WHERE id = ?', values)
        self.conn.commit()
        return self.get(recipe_id)

    @locked
    def delete(self, recipe_id):
        row = self.conn.execute('SELECT parent_id FROM recipes WHERE id = ?', (recipe_id,)).fetchone()
        if not row:
            return False
        # Variations of the deleted recipe move up to its own parent (or become originals).
        self.conn.execute('UPDATE recipes SET parent_id = ? WHERE parent_id = ?', (row['parent_id'], recipe_id))
        self.conn.execute('DELETE FROM recipes WHERE id = ?', (recipe_id,))
        self.conn.commit()
        return True

    @locked
    def list(self, query=None, tag=None, favorite=None, limit=100, offset=0):
        clauses, params = [], []
        if query:
            clauses.append('(title LIKE ? OR ingredients LIKE ?)')
            like = f'%{query}%'
            params += [like, like]
        if tag:
            clauses.append('tags LIKE ?')
            params.append(f'%"{tag}"%')
        if favorite is not None:
            clauses.append('favorite = ?')
            params.append(int(bool(favorite)))
        where = ('WHERE ' + ' AND '.join(clauses)) if clauses else ''
        rows = self.conn.execute(
            f'SELECT * FROM recipes {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?',
            params + [limit, offset]).fetchall()
        total = self.conn.execute(f'SELECT COUNT(*) FROM recipes {where}', params).fetchone()[0]
        return [self._row(r) for r in rows], total

    @locked
    def variations(self, recipe_id):
        rows = self.conn.execute('SELECT * FROM recipes WHERE parent_id = ? ORDER BY created_at',
                                  (recipe_id,)).fetchall()
        return [self._row(r) for r in rows]

    @locked
    def lineage(self, recipe_id):
        """The chain of ancestors from this recipe back to its original, closest first."""
        chain = []
        current = self.get(recipe_id)
        seen = set()
        while current and current.get('parent_id') and current['parent_id'] not in seen:
            seen.add(current['id'])
            parent = self.get(current['parent_id'])
            if not parent:
                break
            chain.append(parent)
            current = parent
        return chain

    @locked
    def set_review(self, recipe_id, status, detail=None):
        now = time.time()
        finished = None if status == 'running' else now
        self.conn.execute(
            'INSERT INTO import_reviews (recipe_id, status, detail, started_at, finished_at) VALUES (?,?,?,?,?) '
            'ON CONFLICT(recipe_id) DO UPDATE SET status = excluded.status, detail = excluded.detail, finished_at = excluded.finished_at',
            (recipe_id, status, json.dumps(detail) if detail is not None else None, now, finished))
        self.conn.commit()

    @locked
    def review(self, recipe_id):
        row = self.conn.execute('SELECT * FROM import_reviews WHERE recipe_id = ?', (recipe_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d['detail'] = json.loads(d['detail']) if d['detail'] else None
        return d
