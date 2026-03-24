#!/usr/bin/env python3
"""МПУВ Editor: Flask web app for viewing and editing MPUV document blocks."""

import json
import os
import re
import glob
from datetime import datetime
from flask import Flask, jsonify, request, render_template, abort

app = Flask(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CONFIG_DIR = os.path.join(BASE_DIR, "config")

BLOCKS = {
    "s1_general": {"name": "Загальна характеристика", "section": "1.1", "expected_chars": 2500},
    "s1_geography": {"name": "Природно-географічна характеристика", "section": "1.2", "expected_chars": 6000},
    "s1_demographics": {"name": "Демографічна характеристика", "section": "1.3", "expected_chars": 3500},
    "s1_economy": {"name": "Економічна характеристика", "section": "1.4", "expected_chars": 10000},
    "s2_waste_sources": {"name": "Джерела відходів", "section": "2.1", "expected_chars": 15000},
    "s2_collection": {"name": "Збирання та перевезення", "section": "2.2", "expected_chars": 4000},
    "s2_transport": {"name": "Транспортування", "section": "2.3", "expected_chars": 1500},
    "s2_disposal": {"name": "Видалення відходів", "section": "2.4", "expected_chars": 2500},
    "s2_initiatives": {"name": "Ініціативи", "section": "2.5", "expected_chars": 4000},
    "s3_goals": {"name": "Цілі та завдання", "section": "3.1", "expected_chars": 2000},
    "s3_scenarios": {"name": "Сценарії", "section": "3.2", "expected_chars": 1500},
    "s3_planning": {"name": "Планування заходів", "section": "3.3", "expected_chars": 15000},
    "s3_tariff": {"name": "Тарифна політика", "section": "3.4", "expected_chars": 2500},
    "s3_investment": {"name": "Інвестиційний план", "section": "3.5", "expected_chars": 10000},
    "s3_communication": {"name": "Комунікація", "section": "3.6", "expected_chars": 1000},
}


def discover_communities() -> list[dict]:
    """Auto-discover communities from data/*/complete.json."""
    communities = []
    pattern = os.path.join(DATA_DIR, "*", "complete.json")
    for complete_path in sorted(glob.glob(pattern)):
        community_dir = os.path.dirname(complete_path)
        community_name = os.path.basename(community_dir)
        try:
            with open(complete_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            communities.append({
                "id": community_name,
                "name": data.get("community_name_full_nom", community_name),
                "name_adj": data.get("community_name_adj", community_name),
                "type": data.get("community_type_adj", ""),
            })
        except (json.JSONDecodeError, OSError):
            communities.append({
                "id": community_name,
                "name": community_name,
                "name_adj": community_name,
                "type": "",
            })
    return communities


def load_community_data(community_id: str) -> dict | None:
    """Load complete.json for a community."""
    path = os.path.join(DATA_DIR, community_id, "complete.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_llm_cache(community_id: str) -> dict:
    """Load llm_cache.json for a community."""
    path = os.path.join(DATA_DIR, community_id, "llm_cache.json")
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_llm_cache(community_id: str, cache: dict):
    """Save llm_cache.json for a community."""
    path = os.path.join(DATA_DIR, community_id, "llm_cache.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)


def load_sources(community_id: str) -> dict:
    """Load sources.json for a community."""
    path = os.path.join(DATA_DIR, community_id, "sources.json")
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_prompts() -> dict:
    """Load LLM prompts config."""
    path = os.path.join(CONFIG_DIR, "llm_prompts.json")
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def get_cache_key(block_id: str, community_adj: str) -> str:
    """Build cache key: {block_id}_{community_adj}."""
    return f"{block_id}_{community_adj}"


def get_block_status(text: str, expected_chars: int) -> str:
    """Return 'filled', 'partial', or 'empty'."""
    if not text:
        return "empty"
    chars = len(text)
    ratio = chars / expected_chars
    if ratio >= 0.6:
        return "filled"
    return "partial"


def extract_prompt_variables(prompt_template: str) -> list[str]:
    """Extract {{variable}} names from a prompt template."""
    return list(dict.fromkeys(re.findall(r'\{\{(\w+)\}\}', prompt_template)))


def get_file_mtime(community_id: str, filename: str) -> str | None:
    """Get file modification time as ISO string."""
    path = os.path.join(DATA_DIR, community_id, filename)
    if not os.path.exists(path):
        return None
    mtime = os.path.getmtime(path)
    return datetime.fromtimestamp(mtime).isoformat(timespec="seconds")


# --- Routes ---

@app.route("/")
def index():
    """Serve the editor UI."""
    return render_template("editor.html")


@app.route("/api/communities")
def api_communities():
    """List all discovered communities."""
    communities = discover_communities()
    return jsonify(communities)


@app.route("/api/fill/<community>")
def api_fill(community: str):
    """Fill stats per block for a community."""
    data = load_community_data(community)
    if data is None:
        abort(404, description=f"Community '{community}' not found")

    community_adj = data.get("community_name_adj", community)
    cache = load_llm_cache(community)
    cache_mtime = get_file_mtime(community, "llm_cache.json")
    prompts = load_prompts()

    blocks_status = []
    total_filled = 0
    total_partial = 0
    total_empty = 0

    for block_id, info in BLOCKS.items():
        cache_key = get_cache_key(block_id, community_adj)
        text = cache.get(cache_key, "")
        chars = len(text)
        expected = info["expected_chars"]
        pct = round(chars / expected * 100, 1) if expected > 0 else 0
        status = get_block_status(text, expected)

        if status == "filled":
            total_filled += 1
        elif status == "partial":
            total_partial += 1
        else:
            total_empty += 1

        # Count missing data fields for this block's prompt
        prompt_template = prompts.get(block_id, "")
        prompt_vars = extract_prompt_variables(prompt_template)
        missing_count = sum(1 for v in prompt_vars
                           if not data.get(v, "") or not str(data.get(v, "")).strip())

        blocks_status.append({
            "id": block_id,
            "name": info["name"],
            "section": info["section"],
            "expected_chars": expected,
            "actual_chars": chars,
            "pct": pct,
            "status": status,
            "missing_data": missing_count,
        })

    return jsonify({
        "community": community,
        "community_adj": community_adj,
        "community_name": data.get("community_name_full_nom", community),
        "cache_mtime": cache_mtime,
        "blocks": blocks_status,
        "summary": {
            "total": len(BLOCKS),
            "filled": total_filled,
            "partial": total_partial,
            "empty": total_empty,
        }
    })


@app.route("/api/block/<community>/<block_id>")
def api_block_get(community: str, block_id: str):
    """Get a single block detail: text, data fields, sources, prompt."""
    if block_id not in BLOCKS:
        abort(404, description=f"Block '{block_id}' not found")

    data = load_community_data(community)
    if data is None:
        abort(404, description=f"Community '{community}' not found")

    community_adj = data.get("community_name_adj", community)
    cache = load_llm_cache(community)
    sources = load_sources(community)
    prompts = load_prompts()

    cache_key = get_cache_key(block_id, community_adj)
    text = cache.get(cache_key, "")
    info = BLOCKS[block_id]

    # Build prompt with substitutions
    prompt_template = prompts.get(block_id, "")
    prompt_rendered = prompt_template
    for key, value in data.items():
        if isinstance(value, str):
            prompt_rendered = prompt_rendered.replace(f"{{{{{key}}}}}", value)

    # Extract prompt variables for this block
    prompt_variables = extract_prompt_variables(prompt_template)

    # Identify missing fields (used in prompt but empty/absent in data)
    missing_fields = []
    for var in prompt_variables:
        val = data.get(var, "")
        if not val or not isinstance(val, str) or not val.strip():
            source_info = sources.get(var, {})
            missing_fields.append({
                "key": var,
                "value": "",
                "source": source_info.get("source", ""),
                "confidence": source_info.get("confidence", ""),
            })

    # All empty fields across complete.json
    all_empty_fields = []
    for key, value in data.items():
        if key.endswith("_rendered"):
            continue
        if isinstance(value, str) and not value.strip():
            source_info = sources.get(key, {})
            all_empty_fields.append({
                "key": key,
                "value": "",
                "source": source_info.get("source", ""),
                "confidence": source_info.get("confidence", ""),
            })

    # Extract data fields relevant to this block (all non-table string fields)
    data_fields = []
    for key, value in data.items():
        if key.startswith("table_") and key.endswith("_rendered"):
            continue
        if isinstance(value, str) and value:
            source_info = sources.get(key, {})
            data_fields.append({
                "key": key,
                "value": value,
                "source": source_info.get("source", ""),
                "confidence": source_info.get("confidence", ""),
                "type": source_info.get("type", ""),
                "note": source_info.get("note", ""),
            })

    # Include table data as rendered strings
    table_fields = []
    for key, value in data.items():
        if key.endswith("_rendered") and isinstance(value, str) and value:
            base_key = key.replace("_rendered", "")
            source_info = sources.get(base_key, {})
            table_fields.append({
                "key": key,
                "value": value,
                "source": source_info.get("source", ""),
                "confidence": source_info.get("confidence", ""),
                "type": source_info.get("type", ""),
                "note": source_info.get("note", ""),
            })

    return jsonify({
        "block_id": block_id,
        "name": info["name"],
        "section": info["section"],
        "expected_chars": info["expected_chars"],
        "actual_chars": len(text),
        "pct": round(len(text) / info["expected_chars"] * 100, 1) if info["expected_chars"] > 0 else 0,
        "status": get_block_status(text, info["expected_chars"]),
        "text": text,
        "prompt": prompt_rendered,
        "prompt_variables": prompt_variables,
        "missing_fields": missing_fields,
        "all_empty_fields": all_empty_fields,
        "data_fields": data_fields,
        "table_fields": table_fields,
    })


@app.route("/api/data/<community>", methods=["POST"])
def api_data_save(community: str):
    """Save data field(s) to complete.json."""
    path = os.path.join(DATA_DIR, community, "complete.json")
    if not os.path.exists(path):
        abort(404, description=f"Community '{community}' not found")

    body = request.get_json(force=True)
    if not body or not isinstance(body, dict):
        abort(400, description="Body must be a JSON object with field_key: value pairs")

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    updated_keys = []
    for key, value in body.items():
        if isinstance(value, str):
            data[key] = value
            updated_keys.append(key)

    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    # Return updated empty/filled status
    all_empty = [k for k, v in data.items()
                 if isinstance(v, str) and not v.strip() and not k.endswith("_rendered")]

    return jsonify({
        "ok": True,
        "updated_keys": updated_keys,
        "all_empty_count": len(all_empty),
        "all_empty_fields": all_empty,
    })


@app.route("/api/block/<community>/<block_id>", methods=["POST"])
def api_block_save(community: str, block_id: str):
    """Save text to llm_cache.json for a block."""
    if block_id not in BLOCKS:
        abort(404, description=f"Block '{block_id}' not found")

    data = load_community_data(community)
    if data is None:
        abort(404, description=f"Community '{community}' not found")

    community_adj = data.get("community_name_adj", community)
    body = request.get_json(force=True)
    text = body.get("text", "")

    cache = load_llm_cache(community)
    cache_key = get_cache_key(block_id, community_adj)
    cache[cache_key] = text
    save_llm_cache(community, cache)

    info = BLOCKS[block_id]
    chars = len(text)
    expected = info["expected_chars"]

    return jsonify({
        "ok": True,
        "block_id": block_id,
        "cache_key": cache_key,
        "actual_chars": chars,
        "expected_chars": expected,
        "pct": round(chars / expected * 100, 1) if expected > 0 else 0,
        "status": get_block_status(text, expected),
    })


@app.route("/api/document/<community>")
def api_document(community: str):
    """Return full document: all blocks in order with section headings."""
    data = load_community_data(community)
    if data is None:
        abort(404, description=f"Community '{community}' not found")

    community_adj = data.get("community_name_adj", community)
    cache = load_llm_cache(community)

    # Document structure: sections → subsections → blocks
    DOCUMENT_STRUCTURE = [
        {
            "type": "intro",
            "title": "ВСТУП",
            "block_id": None,
            "text": cache.get(f"s0_intro_{community_adj}", cache.get("s0_intro", "")),
        },
        {
            "type": "section",
            "title": "РОЗДІЛ 1. ЗАГАЛЬНА ХАРАКТЕРИСТИКА ТЕРИТОРІЇ",
            "subsections": [
                {"section": "1.1", "title": "Загальна характеристика", "block_id": "s1_general"},
                {"section": "1.2", "title": "Природно-географічна характеристика", "block_id": "s1_geography"},
                {"section": "1.3", "title": "Демографічна характеристика", "block_id": "s1_demographics"},
                {"section": "1.4", "title": "Економічна характеристика", "block_id": "s1_economy"},
            ],
        },
        {
            "type": "section",
            "title": "РОЗДІЛ 2. ПОТОЧНИЙ СТАН УПРАВЛІННЯ ВІДХОДАМИ",
            "subsections": [
                {"section": "2.1", "title": "Джерела утворення відходів та їх обсяги", "block_id": "s2_waste_sources"},
                {"section": "2.2", "title": "Збирання та перевезення ТПВ", "block_id": "s2_collection"},
                {"section": "2.3", "title": "Транспортування відходів", "block_id": "s2_transport"},
                {"section": "2.4", "title": "Видалення відходів", "block_id": "s2_disposal"},
                {"section": "2.5", "title": "Існуючі ініціативи у сфері управління відходами", "block_id": "s2_initiatives"},
            ],
        },
        {
            "type": "section",
            "title": "РОЗДІЛ 3. СТРАТЕГІЯ ТА ПЛАН ДІЙ",
            "subsections": [
                {"section": "3.1", "title": "Цілі та завдання", "block_id": "s3_goals"},
                {"section": "3.2", "title": "Сценарії розвитку", "block_id": "s3_scenarios"},
                {"section": "3.3", "title": "Планування заходів", "block_id": "s3_planning"},
                {"section": "3.4", "title": "Тарифна політика", "block_id": "s3_tariff"},
                {"section": "3.5", "title": "Інвестиційний план", "block_id": "s3_investment"},
                {"section": "3.6", "title": "Комунікаційна стратегія", "block_id": "s3_communication"},
            ],
        },
    ]

    sections = []
    total_chars = 0

    for item in DOCUMENT_STRUCTURE:
        if item["type"] == "intro":
            text = item["text"]
            total_chars += len(text)
            sections.append({
                "type": "intro",
                "title": item["title"],
                "text": text,
                "chars": len(text),
            })
        elif item["type"] == "section":
            subsections = []
            for sub in item["subsections"]:
                cache_key = get_cache_key(sub["block_id"], community_adj)
                text = cache.get(cache_key, "")
                info = BLOCKS.get(sub["block_id"], {})
                expected = info.get("expected_chars", 0)
                chars = len(text)
                total_chars += chars
                subsections.append({
                    "section": sub["section"],
                    "title": sub["title"],
                    "block_id": sub["block_id"],
                    "text": text,
                    "chars": chars,
                    "expected_chars": expected,
                    "status": get_block_status(text, expected),
                })
            sections.append({
                "type": "section",
                "title": item["title"],
                "subsections": subsections,
            })

    return jsonify({
        "community": community,
        "community_name": data.get("community_name_full_nom", community),
        "community_adj": community_adj,
        "sections": sections,
        "total_chars": total_chars,
    })


if __name__ == "__main__":
    print(f"MPUV Editor starting...")
    print(f"Data dir: {DATA_DIR}")
    communities = discover_communities()
    print(f"Communities found: {len(communities)}")
    for c in communities:
        print(f"  - {c['id']} ({c['name']})")
    app.run(host="0.0.0.0", port=5001, debug=True)
