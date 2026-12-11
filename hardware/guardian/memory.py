"""Encrypted SQLite graph and two-hop retrieval for companionship."""

import json
import os
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

from .common import now_ms, stable_id
from .storage import Store, dumps

NODE_TYPES = {"PERSON", "LOCATION", "EVENT", "OBJECT", "ERA_TIME", "EMOTION"}
EXTRACT = """从一段中文独白提取有原文依据的事实。输出 JSON，包含 nodes、edges 和 mood。
nodes 每项只用 type、name、aliases、attributes，允许的 type 为 PERSON、LOCATION、EVENT、
OBJECT、ERA_TIME、EMOTION。事件属性包括 summary。edges 每项用 source、target、relation，
source 和 target 必须对应本次节点 name。mood 只用 low、neutral、positive。不要编造信息。"""


def normalized(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value).lower())


class Graph:
    def __init__(self, directory: Path, outbox: Store):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        self.store = Store(directory / "graph.sqlite3")
        self.outbox = outbox
        path = directory / "graph.key"
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, "wb") as target:
                target.write(os.urandom(32))
        self.key = path.read_bytes()
        self.cipher = AESGCM(self.key)
        with self.store.db() as con:
            con.executescript("""
            CREATE TABLE IF NOT EXISTS kg_nodes(
                node_id TEXT PRIMARY KEY, node_type TEXT NOT NULL, data BLOB NOT NULL,
                mention_count INTEGER NOT NULL, last_recalled_ms INTEGER, updated_ms INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS kg_edges(
                edge_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
                data BLOB NOT NULL
            );
            CREATE INDEX IF NOT EXISTS kg_edges_source ON kg_edges(source_id,target_id);
            CREATE INDEX IF NOT EXISTS kg_edges_target ON kg_edges(target_id,source_id);
            CREATE TABLE IF NOT EXISTS pending_dialogue(id TEXT PRIMARY KEY, captured_ms INTEGER NOT NULL, data BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS graph_changes(
                id TEXT PRIMARY KEY, revision INTEGER NOT NULL, data BLOB NOT NULL
            );
            """)

    def encrypt(self, identifier, value):
        nonce = os.urandom(12)
        return nonce + self.cipher.encrypt(nonce, dumps(value).encode(), identifier.encode())

    def decrypt(self, identifier, encrypted):
        return json.loads(self.cipher.decrypt(encrypted[:12], encrypted[12:], identifier.encode()))

    @staticmethod
    def allowed(node, taboo):
        return not node.get("attributes", {}).get("is_taboo") and not any(
            term and term in normalized(dumps(node)) for term in taboo
        )

    def remember(self, extracted, taboo_words=()):
        taboo = [normalized(word) for word in taboo_words if isinstance(word, str)]
        stamp = now_ms()
        ids = {}
        updates = []
        relationships = []
        with self.store.db() as con:
            for item in extracted.get("nodes", [])[:30]:
                if not isinstance(item, dict):
                    continue
                kind, name = item.get("type"), item.get("name")
                if not isinstance(kind, str) or kind not in NODE_TYPES or not isinstance(name, str) or not name.strip():
                    continue
                name = name.strip()
                aliases = item.get("aliases")
                aliases = [a for a in aliases if isinstance(a, str)][:12] if isinstance(aliases, list) else []
                attributes = item.get("attributes")
                attributes = attributes if isinstance(attributes, dict) else {}
                node = {"node_type": kind, "canonical_name": name, "aliases": aliases, "attributes": attributes,
                        "audio_clips": []}
                if not self.allowed(node, taboo):
                    continue
                identifier = stable_id(self.key, kind + ":" + normalized(name))
                existing = con.execute("SELECT data,mention_count FROM kg_nodes WHERE node_id=?", (identifier,)).fetchone()
                mentions = 1
                if existing:
                    last = self.decrypt(identifier, existing[0])
                    node["aliases"] = list(dict.fromkeys(last["aliases"] + aliases))[:12]
                    node["attributes"] = {**last["attributes"], **attributes}
                    if not self.allowed(node, taboo):
                        continue
                    mentions = existing[1] + 1
                con.execute("""
                    INSERT INTO kg_nodes VALUES(?,?,?,?,NULL,?)
                    ON CONFLICT(node_id) DO UPDATE SET data=excluded.data,
                    mention_count=excluded.mention_count,updated_ms=excluded.updated_ms
                    """, (identifier, kind, self.encrypt(identifier, node), mentions, stamp))
                ids[name] = identifier
                updates.append({"node_id": identifier, **node, "mention_count": mentions, "updated_ms": stamp})
            for edge in extracted.get("edges", [])[:40]:
                if not isinstance(edge, dict):
                    continue
                source, target, relation = (edge.get(k) for k in ("source", "target", "relation"))
                if not all(isinstance(value, str) for value in (source, target, relation)) or source not in ids or target not in ids:
                    continue
                if source == target or not relation.strip() or any(word and word in normalized(relation) for word in taboo):
                    continue
                start, end = ids[source], ids[target]
                edge_id = stable_id(self.key, f"{start}:{end}:{relation}")
                data = {"source_id": start, "target_id": end, "relation_type": relation}
                con.execute("INSERT OR IGNORE INTO kg_edges VALUES(?,?,?,?)",
                            (edge_id, start, end, self.encrypt(edge_id, data)))
                relationships.append({"edge_id": edge_id, **data})
            if updates:
                key = uuid4().hex
                con.execute("INSERT INTO graph_changes VALUES(?,?,?)",
                            (key, stamp, self.encrypt(key, {"nodes": updates, "edges": relationships})))

        mood = extracted.get("mood")
        if mood in ("low", "neutral", "positive"):
            count = self.store.get("low_streak", 0)
            count = count + 1 if mood == "low" else 0
            self.store.set("low_streak", count)
            if count == 3:
                self.outbox.enqueue(uuid4().hex, "care", {"summary": "近期多次表达孤独或低落，可找时间问候并听听近况。"}, stamp)

    def cache_dialogue(self, text, taboo_words):
        taboo = [normalized(word) for word in taboo_words if isinstance(word, str) and word]
        if not text or any(term in normalized(text) for term in taboo):
            return
        key = uuid4().hex
        with self.store.db() as con:
            con.execute("INSERT INTO pending_dialogue VALUES(?,?,?)",
                        (key, now_ms(), self.encrypt(key, {"text": text[:1500]})))
            con.execute("DELETE FROM pending_dialogue WHERE id IN (SELECT id FROM pending_dialogue ORDER BY captured_ms DESC LIMIT -1 OFFSET 100)")

    def next_dialogue(self):
        with self.store.db() as con:
            row = con.execute("SELECT id,data FROM pending_dialogue ORDER BY captured_ms LIMIT 1").fetchone()
        return (row[0], self.decrypt(row[0], row[1])["text"]) if row else None

    def remove_dialogue(self, key):
        with self.store.db() as con:
            con.execute("DELETE FROM pending_dialogue WHERE id=?", (key,))

    def changes(self, taboo_words, limit=20):
        taboo = [normalized(word) for word in taboo_words if isinstance(word, str)]
        with self.store.db() as con:
            rows = con.execute("SELECT id,revision,data FROM graph_changes ORDER BY revision,rowid LIMIT ?", (limit,)).fetchall()
        result = []
        for key, revision, encrypted in rows:
            delta = self.decrypt(key, encrypted)
            nodes = [node for node in delta["nodes"] if self.allowed(node, taboo)]
            ids = {node["node_id"] for node in nodes}
            edges = [edge for edge in delta["edges"] if edge["source_id"] in ids and edge["target_id"] in ids]
            result.append({"event_id": key, "timestamp_ms": revision, "kind": "graph", "data": {"nodes": nodes, "edges": edges}})
        return result

    def synced(self, ids):
        with self.store.db() as con:
            con.executemany("DELETE FROM graph_changes WHERE id=?", [(key,) for key in ids])

    def recall(self, prompt, taboo_words=()):
        taboo = [normalized(word) for word in taboo_words if isinstance(word, str)]
        text = normalized(prompt)
        if any(term and term in text for term in taboo):
            return []
        with self.store.db() as con:
            rows = con.execute("SELECT node_id,data FROM kg_nodes").fetchall()
            decoded = {key: self.decrypt(key, data) for key, data in rows}
            allowed = {key: value for key, value in decoded.items() if self.allowed(value, taboo)}
            seeds = [key for key, node in allowed.items() if any(
                normalized(name) in text for name in [node["canonical_name"], *node["aliases"]] if len(normalized(name)) >= 2
            )][:8]
            if not seeds:
                return []
            order = list(seeds)
            frontier = seeds
            for _ in range(2):
                placeholders = ",".join("?" for _ in frontier)
                if not placeholders:
                    break
                linked = con.execute(
                    f"SELECT edge_id,source_id,target_id,data FROM kg_edges WHERE source_id IN ({placeholders}) OR target_id IN ({placeholders}) ORDER BY edge_id",
                    frontier + frontier,
                ).fetchall()
                frontier = []
                for key, source, target, data in linked:
                    if source not in allowed or target not in allowed:
                        continue
                    if any(term and term in normalized(dumps(self.decrypt(key, data))) for term in taboo):
                        continue
                    for node in (source, target):
                        if node not in order and len(order) < 16:
                            order.append(node)
                            frontier.append(node)
            con.executemany("UPDATE kg_nodes SET last_recalled_ms=? WHERE node_id=?",
                            [(now_ms(), key) for key in order])
        return [allowed[key] for key in order]
