"""Raw transcript logging with FTS5 search.

Each turn is stored as a row in SQLite with an FTS5 (BM25) index over the text,
plus structured columns for tool name, file paths touched, exit code, and step
number. The agent can search past turns with search_log() and read them back
with read_turn(), so facts dropped by condensation are not lost.
"""

import os
import sqlite3
import time
from typing import Optional

SCHEMA = """
create table if not exists turns (
    id integer primary key autoincrement,
    role text not null,
    text text not null,
    tool_name text,
    file_paths text,
    exit_code integer,
    step_number integer,
    ts real not null
);

create virtual table if not exists turns_fts using fts5(
    text,
    content='turns',
    content_rowid='id'
);

create trigger if not exists turns_ai after insert on turns
begin
    insert into turns_fts(rowid, text) values (new.id, new.text);
end;

create trigger if not exists turns_ad after delete on turns
begin
    insert into turns_fts(turns_fts, rowid, text) values ('delete', old.id, old.text);
end;
"""


class TranscriptLog:
    """One bot's raw transcript, searchable with FTS5."""

    def __init__(self, db_path: str):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.db.commit()

    def add_turn(
        self,
        role: str,
        text: str,
        tool_name: Optional[str] = None,
        file_paths: Optional[list[str]] = None,
        exit_code: Optional[int] = None,
        step_number: Optional[int] = None
    ) -> None:
        """Log one turn with its metadata."""
        paths_str = ",".join(file_paths) if file_paths else None
        self.db.execute(
            """
            insert into turns (role, text, tool_name, file_paths, exit_code, step_number, ts)
            values (?, ?, ?, ?, ?, ?, ?)
            """,
            (role, text, tool_name, paths_str, exit_code, step_number, time.time())
        )
        self.db.commit()

    def search(self, query: str, tool: Optional[str] = None, path: Optional[str] = None,
               exit_code: Optional[int] = None) -> list[dict]:
        """Search turns with FTS5 and return matching rows with snippets."""
        # Quote the query to handle special characters like hyphens
        quoted_query = f'"{query}"'
        where_clauses = ["turns_fts match ?"]
        params = [quoted_query]
        
        # Add structured filters
        if tool:
            where_clauses.append("tool_name = ?")
            params.append(tool)
        if path:
            where_clauses.append("file_paths like ?")
            params.append(f"%{path}%")
        if exit_code is not None:
            where_clauses.append("exit_code = ?")
            params.append(exit_code)
        
        where_sql = " and ".join(where_clauses)
        
        # Get full text and create snippets manually
        rows = self.db.execute(
            f"""
            select turns.id, turns.role, turns.text, turns.tool_name, turns.file_paths,
                   turns.exit_code, turns.step_number
            from turns
            join turns_fts on turns.id = turns_fts.rowid
            where {where_sql}
            order by rank
            limit 10
            """,
            params
        ).fetchall()
        
        results = []
        for row in rows:
            full_text = row[2]
            # Create a short snippet around the first match
            query_lower = query.lower()
            text_lower = full_text.lower()
            match_pos = text_lower.find(query_lower)
            if match_pos >= 0:
                # Take 100 chars before and after the match
                start = max(0, match_pos - 100)
                end = min(len(full_text), match_pos + len(query) + 100)
                snippet = full_text[start:end]
                if start > 0:
                    snippet = "..." + snippet
                if end < len(full_text):
                    snippet = snippet + "..."
            else:
                snippet = full_text[:200] + ("..." if len(full_text) > 200 else "")
            
            results.append({
                "turn_id": row[0],
                "role": row[1],
                "text": full_text,
                "tool_name": row[3],
                "file_paths": row[4].split(",") if row[4] else None,
                "exit_code": row[5],
                "step_number": row[6],
                "snippet": snippet
            })
        
        return results

    def search_log(self, query: str, tool: Optional[str] = None, path: Optional[str] = None,
                   exit_code: Optional[int] = None) -> list[dict]:
        """Search turns and return snippets with turn ids (for the agent tool)."""
        results = self.search(query, tool=tool, path=path, exit_code=exit_code)
        return [{"turn_id": r["turn_id"], "snippet": r["snippet"]} for r in results]

    def read_turn(self, turn_id: int) -> Optional[dict]:
        """Read a complete turn by id."""
        row = self.db.execute(
            """
            select role, text, tool_name, file_paths, exit_code, step_number, ts
            from turns where id = ?
            """,
            (turn_id,)
        ).fetchone()
        
        if not row:
            return None
        
        return {
            "role": row[0],
            "text": row[1],
            "tool_name": row[2],
            "file_paths": row[3].split(",") if row[3] else None,
            "exit_code": row[4],
            "step_number": row[5],
            "ts": row[6]
        }

    def close(self) -> None:
        """Close the database connection."""
        self.db.close()
