import html
import json
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo
import requests

# ================= CONFIGURATION =================
CLIENT_ID = os.environ["BLIZZARD_CLIENT_ID"]
CLIENT_SECRET = os.environ["BLIZZARD_CLIENT_SECRET"]
REGION = "us"
GUILD_SLUG = "devils-den"
# =================================================

PROFILE_NAMESPACE = f"profile-forever-{REGION}"
STATIC_FOREVER_NS = f"static-forever-{REGION}"
STATIC_CLASSIC_NS = f"static-classic-{REGION}"
BASE_URL = f"https://{REGION}.api.blizzard.com"
LOCALE = "en_US" if REGION == "us" else "en_GB"
CACHE_FILE = "item_cache_v2.json"

ENCHANTABLE_SLOTS = {
    "Head", "Back", "Chest", "Wrist", "Hands",
    "Legs", "Feet", "Main Hand", "Two-Hand", "Shield"
}

EXCLUDED_AVG_SLOTS = {"Shirt", "Tabard", "Ammo"}

EXCLUDED_ILVL_SLOTS = {
    "Ring 1", "Ring 2", "Finger 1", "Finger 2",
    "Trinket 1", "Trinket 2", "Shirt", "Tabard", "Ammo"
}

RELIC_PREFIXES = ("Idol ", "Libram ", "Totem ")

BIS_EXCEPTIONS = {
    "Wolfshead Helm",
    "Edgemaster's Handguards",
}

CLASS_MAP = {
    1: "Warrior", 2: "Paladin", 3: "Hunter", 4: "Rogue",
    5: "Priest", 7: "Shaman", 8: "Mage", 9: "Warlock", 11: "Druid"
}

SESSION = requests.Session()


def load_item_cache():
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_item_cache(cache):
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2)


def get_access_token():
    resp = SESSION.post(
        "https://oauth.battle.net/token",
        data={"grant_type": "client_credentials"},
        auth=(CLIENT_ID, CLIENT_SECRET),
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def api_get(path, token, namespace=PROFILE_NAMESPACE):
    resp = SESSION.get(
        f"{BASE_URL}{path}",
        headers={"Authorization": f"Bearer {token}"},
        params={"namespace": namespace, "locale": LOCALE},
        timeout=15,
    )
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.json()


def get_item_level(item_id, token, item_cache):
    if not item_id:
        return None
    key = str(item_id)
    if key in item_cache:
        return item_cache[key]

    ilvl = None
    for ns in (STATIC_FOREVER_NS, STATIC_CLASSIC_NS):
        data = api_get(f"/data/wow/item/{item_id}", token, namespace=ns)
        if data and isinstance(data.get("level"), (int, float)):
            ilvl = data["level"]
            break

    item_cache[key] = ilvl
    return ilvl


def parse_specialization(specs_data):
    if not specs_data:
        return "Data not included in export"

    active = specs_data.get("active_specialization", {}).get("name")
    if active:
        return active

    groups = specs_data.get("specialization_groups", [])
    active_group = next((g for g in groups if g.get("is_active")), groups[0] if groups else None)
    if active_group:
        trees = active_group.get("specializations", [])
        if trees:
            top_tree = max(trees, key=lambda t: t.get("spent_points", 0))
            if top_tree.get("spent_points", 0) > 0:
                return top_tree.get("specialization_name", "Unknown")

    return "Data not included in export"


def infer_role(class_name, spec):
    spec_lower = spec.lower()
    if "protection" in spec_lower or "tank" in spec_lower:
        return "Tank"
    if any(w in spec_lower for w in ("holy", "restoration", "discipline")):
        return "Healer"
    if class_name in {"Mage", "Warlock", "Hunter"} or any(w in spec_lower for w in ("balance", "elemental", "shadow")):
        return "Ranged Damage"
    if class_name == "Rogue" or any(w in spec_lower for w in ("arms", "fury", "retribution", "enhancement", "feral")):
        return "Melee Damage"
    return "Hybrid / Unspecified"


def build_armory_url(slug):
    lang = "en-us" if REGION == "us" else "en-gb"
    return f"https://worldofwarcraft.blizzard.com/{lang}/forever/{REGION}/armory/character/{slug}"


def fetch_live_data():
    token = get_access_token()
    item_cache = load_item_cache()

    roster = api_get(f"/data/wow/guild/{GUILD_SLUG}/roster", token)
    if not roster:
        raise RuntimeError(f"Guild '{GUILD_SLUG}' was not found in {PROFILE_NAMESPACE}.")

    guild_name = roster.get("guild", {}).get("name", GUILD_SLUG)
    raw_members = roster.get("members", [])
    total_60s = sum(1 for e in raw_members if e.get("character", {}).get("level") == 60)
    members = []
    checked_60s = 0

    print(f"Found {len(raw_members)} members in {guild_name} ({total_60s} at Level 60).")
    for entry in raw_members:
        char = entry.get("character", {})
        name = char.get("name", "")
        surname = char.get("surname", "")
        full_name = f"{name} {surname}".strip()
        slug = char.get("slug") or f"{name}-{surname}".lower().replace(" ", "-")
        level = char.get("level", 0)
        class_id = char.get("playable_class", {}).get("id")
        class_name = CLASS_MAP.get(class_id, f"Class {class_id}")

        record = {
            "name": full_name,
            "level": level,
            "class_name": class_name,
            "spec": "Data not included in export",
            "role": infer_role(class_name, ""),
            "armory_url": build_armory_url(slug) if level >= 10 else None,
            "api_equipped_ilvl": None,
            "equipment": None,
        }

        if level == 60:
            checked_60s += 1
            print(f"[{checked_60s}/{total_60s}] Fetching {full_name}...", flush=True)

            profile = api_get(f"/profile/wow/character/{slug}", token)
            if profile:
                record["api_equipped_ilvl"] = (
                    profile.get("equipped_item_level") or profile.get("average_item_level")
                )

            equip = api_get(f"/profile/wow/character/{slug}/equipment", token)
            specs = api_get(f"/profile/wow/character/{slug}/specializations", token)

            spec_name = parse_specialization(specs)
            record["spec"] = spec_name
            record["role"] = infer_role(class_name, spec_name)

            if equip:
                items_list = []
                for i in equip.get("equipped_items", []):
                    item_id = i.get("item", {}).get("id")
                    ilvl = i.get("level", {}).get("value")
                    if ilvl is None:
                        ilvl = get_item_level(item_id, token, item_cache)

                    items_list.append({
                        "slot": i.get("slot", {}).get("name", ""),
                        "item_name": i.get("name", "Unknown Item"),
                        "item_level": ilvl,
                        "enchants": [e.get("display_string", "") for e in i.get("enchantments", [])],
                    })
                record["equipment"] = items_list

            time.sleep(0.02)

        members.append(record)

    save_item_cache(item_cache)
    return {"guild": guild_name, "members": members}


def is_relic(slot, item_name):
    return slot == "Ranged" and item_name.startswith(RELIC_PREFIXES)


def audit_level_60(member):
    equip = member.get("equipment")
    if not equip:
        return {
            "avg_ilvl": "Data not included in export",
            "low_items": ["Data not included in export"],
            "missing_enchants": ["Data not included in export"],
            "status": "Data not included in export",
        }

    if isinstance(member.get("api_equipped_ilvl"), (int, float)) and member["api_equipped_ilvl"] > 0:
        avg_ilvl = f"{member['api_equipped_ilvl']:.1f}"
    else:
        gear_items = [
            i for i in equip
            if i.get("slot") not in EXCLUDED_AVG_SLOTS and not is_relic(i.get("slot", ""), i.get("item_name", ""))
        ]
        ilvls = [i["item_level"] for i in gear_items if isinstance(i.get("item_level"), (int, float))]
        if len(ilvls) >= 5:
            avg_val = sum(ilvls) / len(ilvls)
            if len(ilvls) < len(gear_items):
                avg_ilvl = f"{avg_val:.1f} ({len(ilvls)}/{len(gear_items)} items)"
            else:
                avg_ilvl = f"{avg_val:.1f}"
        else:
            avg_ilvl = "Data not included in export"

    low_items = []
    missing_enchants = []

    for item in equip:
        slot = item.get("slot", "")
        name = item.get("item_name", "Unknown")
        ilvl = item.get("item_level")

        if isinstance(ilvl, (int, float)) and ilvl < 55:
            if slot not in EXCLUDED_ILVL_SLOTS and not is_relic(slot, name) and name not in BIS_EXCEPTIONS:
                low_items.append(f"{slot}: {name} (Item Level {ilvl})")

        if slot in ENCHANTABLE_SLOTS and not item.get("enchants"):
            missing_enchants.append(slot)

    if low_items:
        status = "Needs Dungeon Upgrades"
    elif missing_enchants:
        status = "Needs Enchants"
    else:
        status = "Ready"

    return {
        "avg_ilvl": avg_ilvl,
        "low_items": low_items or ["None"],
        "missing_enchants": missing_enchants or ["None"],
        "status": status,
    }


def generate_html(data):
    members = data["members"]
    lvl60 = [m for m in members if m["level"] == 60]
    lvl50_59 = sorted([m for m in members if 50 <= m["level"] <= 59], key=lambda x: -x["level"])
    lvl40_49 = [m for m in members if 40 <= m["level"] <= 49]
    lvl20_39 = [m for m in members if 20 <= m["level"] <= 39]
    lvl1_19 = [m for m in members if m["level"] < 20]

    role_counts = {}
    for m in lvl60:
        key = (m["class_name"], m["role"])
        role_counts[key] = role_counts.get(key, 0) + 1

    audit_rows = ""
    for m in sorted(lvl60, key=lambda x: x["name"]):
        audit = audit_level_60(m)
        name_html = (
            f'<a href="{html.escape(m["armory_url"])}" target="_blank">{html.escape(m["name"])}</a>'
            if m.get("armory_url") else html.escape(m["name"])
        )
        status_class = (
            "ready" if audit["status"] == "Ready"
            else "warn" if audit["status"] == "Needs Enchants"
            else "alert"
        )
        audit_rows += f"""
        <tr>
            <td>{name_html}</td>
            <td>{html.escape(m['class_name'])} ({html.escape(m['spec'])})</td>
            <td>{audit['avg_ilvl']}</td>
            <td>{'<br>'.join(html.escape(x) for x in audit['low_items'])}</td>
            <td>{', '.join(html.escape(x) for x in audit['missing_enchants'])}</td>
            <td><span class="badge {status_class}">{audit['status']}</span></td>
        </tr>"""

    pipeline_rows = "".join(
        f"<tr><td>{html.escape(m['name'])}</td><td>{html.escape(m['class_name'])}</td>"
        f"<td>{m['level']}</td></tr>"
        for m in lvl50_59
    ) or "<tr><td colspan='3'>No characters currently between Level 50 and Level 59.</td></tr>"

    class_rows = "".join(
        f"<tr><td>{html.escape(cls)}</td><td>{html.escape(role)}</td><td>{count}</td></tr>"
        for (cls, role), count in sorted(role_counts.items())
    ) or "<tr><td colspan='3'>No Level 60 characters found.</td></tr>"

    updated = datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%B %d, %Y at %I:%M %p %Z")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html.escape(data['guild'])} - Full Guild Overview Report</title>
<style>
    body {{ font-family: Segoe UI, Arial, sans-serif; background: #12151c; color: #e6edf3; margin: 0; padding: 30px; }}
    .container {{ max-width: 1150px; margin: auto; }}
    h1, h2 {{ color: #f0c05a; border-bottom: 1px solid #2b313c; padding-bottom: 8px; }}
    .meta {{ color: #9aa4b2; margin-bottom: 24px; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 14px; margin-bottom: 24px; }}
    .card {{ background: #1b202b; padding: 16px; border-radius: 8px; border: 1px solid #2b313c; }}
    .card .num {{ font-size: 28px; font-weight: bold; color: #ffffff; }}
    table {{ width: 100%; border-collapse: collapse; margin-bottom: 28px; background: #1b202b; border-radius: 8px; overflow: hidden; }}
    th, td {{ padding: 12px; text-align: left; border-bottom: 1px solid #2b313c; vertical-align: top; }}
    th {{ background: #232a38; color: #f0c05a; }}
    a {{ color: #58a6ff; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    .badge {{ padding: 4px 10px; border-radius: 12px; font-size: 12px; font-weight: bold; display: inline-block; }}
    .ready {{ background: #1f4d2e; color: #7ee787; }}
    .warn {{ background: #5a4214; color: #f2cc60; }}
    .alert {{ background: #5c1f24; color: #ff7b72; }}
</style>
</head>
<body>
<div class="container">
    <h1>{html.escape(data['guild'])} — Full Guild Overview Report</h1>
    <div class="meta">World of Warcraft: Forever Era (Phase 1) &bull; Last Updated: {updated}</div>

    <h2>1. Guild Snapshot</h2>
    <div class="grid">
        <div class="card"><div>Total Characters</div><div class="num">{len(members)}</div></div>
        <div class="card"><div>Level 60</div><div class="num">{len(lvl60)}</div></div>
        <div class="card"><div>Levels 50–59</div><div class="num">{len(lvl50_59)}</div></div>
        <div class="card"><div>Levels 40–49</div><div class="num">{len(lvl40_49)}</div></div>
        <div class="card"><div>Levels 20–39</div><div class="num">{len(lvl20_39)}</div></div>
        <div class="card"><div>Levels 1–19</div><div class="num">{len(lvl1_19)}</div></div>
    </div>

    <h2>2. Level 60 Class &amp; Role Distribution</h2>
    <table>
        <thead><tr><th>Class</th><th>Role</th><th>Level 60 Count</th></tr></thead>
        <tbody>{class_rows}</tbody>
    </table>

    <h2>3. Level 60 Raid Readiness &amp; Gear Audit</h2>
    <table>
        <thead>
            <tr>
                <th>Character Name</th>
                <th>Class &amp; Specialization</th>
                <th>Average Item Level</th>
                <th>Items Below Item Level 55</th>
                <th>Missing Enchants</th>
                <th>Readiness Status</th>
            </tr>
        </thead>
        <tbody>{audit_rows or "<tr><td colspan='6'>No Level 60 characters found.</td></tr>"}</tbody>
    </table>

    <h2>4. Leveling Pipeline (Levels 50–59)</h2>
    <table>
        <thead><tr><th>Character Name</th><th>Class</th><th>Level</th></tr></thead>
        <tbody>{pipeline_rows}</tbody>
    </table>
</div>
</body>
</html>"""


def main():
    data = fetch_live_data()
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(generate_html(data))
    print("Successfully generated index.html")


if __name__ == "__main__":
    main()
