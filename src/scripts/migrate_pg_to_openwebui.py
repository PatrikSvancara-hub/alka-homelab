from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import httpx
import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

from src.common.enums.api.header_type import HeaderType
from src.common.enums.api.header_value import HeaderValue
from src.common.enums.api.media_type import MediaType

load_dotenv(Path(__file__).parent.parent.parent / ".env")

DATABASE_URL = os.environ.get("DATABASE_URL", "")
if DATABASE_URL.startswith("postgresql+asyncpg://"):
    DATABASE_URL = DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://")

WEBUI_URL = os.environ.get("WEBUI_URL", "http://localhost:3000")
WEBUI_TOKEN = os.environ.get("WEBUI_ADMIN_TOKEN", "")
# Set KNOWLEDGE_NAME to the existing collection name when re-running a migration.
KNOWLEDGE_NAME = os.environ.get("KNOWLEDGE_NAME", "Alka-Homelab Knowledge Base")
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"

CHUNK_SEPARATOR = "\n\n"
HTTP_TIMEOUT = 120.0


def _ok(msg: str) -> str:
    return f"\033[32m✓\033[0m {msg}"


def _err(msg: str) -> str:
    return f"\033[31m✗\033[0m {msg}"


def _info(msg: str) -> str:
    return f"\033[34m→\033[0m {msg}"


def _warn(msg: str) -> str:
    return f"\033[33m!\033[0m {msg}"


def fetch_documents() -> list[dict]:
    """Vráti všetky dokumenty s ich zloženými chunkami."""
    if not DATABASE_URL:
        print(_err("DATABASE_URL nie je nastavené v .env"))
        sys.exit(1)

    conn = psycopg2.connect(DATABASE_URL)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.DictCursor) as cur:
            cur.execute("""
                SELECT
                    d.id          AS doc_id,
                    d.filename,
                    d.status,
                    COUNT(c.id)   AS chunk_count
                FROM documents d
                LEFT JOIN chunks c ON c.document_id = d.id
                WHERE d.status = 'ready'
                GROUP BY d.id, d.filename, d.status
                ORDER BY d.created_at
            """)
            docs = [dict(r) for r in cur.fetchall()]

            result = []
            for doc in docs:
                cur.execute(
                    """
                    SELECT content
                    FROM chunks
                    WHERE document_id = %s
                    ORDER BY chunk_index
                """,
                    (doc["doc_id"],),
                )
                chunks = [r["content"] for r in cur.fetchall()]
                result.append(
                    {
                        "doc_id": str(doc["doc_id"]),
                        "filename": doc["filename"],
                        "chunk_count": doc["chunk_count"],
                        "full_text": CHUNK_SEPARATOR.join(chunks),
                    }
                )
    finally:
        conn.close()

    return result


def _headers() -> dict:
    return {HeaderType.AUTHORIZATION: f"{HeaderValue.BEARER} {WEBUI_TOKEN}"}


def get_or_create_knowledge(client: httpx.Client) -> str:
    """Vráti ID knowledge base — vytvorí ju ak neexistuje."""
    r = client.get(f"{WEBUI_URL}/api/v1/knowledge/", headers=_headers())
    if r.status_code == 200:
        for kb in r.json():
            if kb.get("name") == KNOWLEDGE_NAME:
                print(_info(f"Knowledge base nájdená: '{KNOWLEDGE_NAME}' (id={kb['id']})"))
                return kb["id"]

    print(_info(f"Vytvárám knowledge base: '{KNOWLEDGE_NAME}'"))
    r = client.post(
        f"{WEBUI_URL}/api/v1/knowledge/create",
        headers=_headers(),
        json={
            "name": KNOWLEDGE_NAME,
            "description": "Migrované z tabuľky chunks v PostgreSQL",
            "data": {},
        },
    )
    r.raise_for_status()
    kb_id = r.json()["id"]
    print(_ok(f"Knowledge base vytvorená (id={kb_id})"))
    return kb_id


def upload_file(client: httpx.Client, filename: str, content: str) -> str | None:
    """Nahá textový obsah ako súbor do Open WebUI, vráti file_id."""
    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".txt",
        prefix="alka_",
        delete=False,
        encoding="utf-8",
    ) as tmp:
        tmp.write(content)
        tmp_path = tmp.name

    try:
        with open(tmp_path, "rb") as f:
            r = client.post(
                f"{WEBUI_URL}/api/v1/files/",
                headers=_headers(),
                files={"file": (filename, f, MediaType.TEXT_PLAIN)},
                timeout=HTTP_TIMEOUT,
            )
        if r.status_code == 200:
            return r.json()["id"]
        print(_err(f"Upload zlyhal [{r.status_code}]: {r.text[:200]}"))
        return None
    finally:
        Path(tmp_path).unlink(missing_ok=True)


def add_file_to_knowledge(client: httpx.Client, kb_id: str, file_id: str) -> bool:
    """Pridá súbor do knowledge base a spustí indexáciu."""
    r = client.post(
        f"{WEBUI_URL}/api/v1/knowledge/{kb_id}/file/add",
        headers=_headers(),
        json={"file_id": file_id},
        timeout=HTTP_TIMEOUT,
    )
    return r.status_code == 200


def main() -> None:
    if not WEBUI_TOKEN and not DRY_RUN:
        print(_err("WEBUI_ADMIN_TOKEN nie je nastavený."))
        print("  Získaj ho: Open WebUI → User Settings → Account → API Keys")
        print("  Spustenie: WEBUI_ADMIN_TOKEN=xxx python src/scripts/migrate_pg_to_openwebui.py")
        sys.exit(1)

    print("\n" + "─" * 60)
    print("  Alka-Homelab: PostgreSQL → Open WebUI Knowledge migrácia")
    print("─" * 60)
    if DRY_RUN:
        print(_warn("DRY RUN — žiadne nahrávanie, len výpis dokumentov"))
    print(f"  PostgreSQL: {DATABASE_URL[:40]}...")
    print(f"  Open WebUI: {WEBUI_URL}")
    print(f"  Knowledge:  {KNOWLEDGE_NAME}")
    print("─" * 60 + "\n")

    print(_info("Načítavam dokumenty z PostgreSQL..."))
    docs = fetch_documents()

    if not docs:
        print(_warn("Žiadne dokumenty so statusom 'ready' v PostgreSQL."))
        print("  Sú dokumenty nahrané cez Streamlit? Skontroluj: SELECT * FROM documents;")
        return

    print(_ok(f"Nájdených {len(docs)} dokumentov na migráciu\n"))
    for d in docs:
        print(f"  • {d['filename']} ({d['chunk_count']} chunkov, {len(d['full_text'])} znakov)")
    print()

    if DRY_RUN:
        print(_warn("DRY RUN ukončený — spusti bez DRY_RUN=1 pre reálnu migráciu"))
        return

    with httpx.Client(timeout=30.0) as client:
        try:
            r = client.get(f"{WEBUI_URL}/api/v1/auths/", headers=_headers())
            if r.status_code == 401:
                print(_err("WEBUI_ADMIN_TOKEN je neplatný alebo expiroval."))
                sys.exit(1)
        except httpx.ConnectError:
            print(_err(f"Open WebUI nie je dostupné na {WEBUI_URL}"))
            print("  Skontroluj: docker compose ps | grep open-webui")
            sys.exit(1)

        kb_id = get_or_create_knowledge(client)
        print()

        ok_count = err_count = 0
        for i, doc in enumerate(docs, 1):
            filename = doc["filename"]
            print(f"[{i}/{len(docs)}] {filename} ... ", end="", flush=True)

            file_id = upload_file(client, filename, doc["full_text"])
            if not file_id:
                print(_err("upload zlyhal"))
                err_count += 1
                continue

            success = add_file_to_knowledge(client, kb_id, file_id)
            if success:
                print(_ok(f"OK (chunks={doc['chunk_count']})"))
                ok_count += 1
            else:
                print(_err("indexácia zlyhala"))
                err_count += 1

    print()
    print("─" * 60)
    print(f"  Hotovo: {ok_count} OK, {err_count} chýb")
    if ok_count > 0:
        print(f"\n  Otvor Open WebUI → Workspace → Knowledge → {KNOWLEDGE_NAME!r}")
        print("  Skontroluj že dokumenty sú indexované (status: processed)")
        print("\n  Testuj RAG v chate:")
        print("  [+] → Knowledge → ☑ " + KNOWLEDGE_NAME)
        print("  Opýtaj sa na niečo z nahraných dokumentov")
    print("─" * 60 + "\n")


if __name__ == "__main__":
    main()
