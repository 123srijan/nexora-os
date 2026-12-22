import json
import pathlib

WF_DIR = pathlib.Path(__file__).parent
files = sorted(WF_DIR.glob("*.json"))
assert len(files) == 3, f"Expected 3 workflow JSONs, found {len(files)}"

for f in files:
    data = json.loads(f.read_text(encoding="utf-8"))
    assert "name" in data and "nodes" in data and "connections" in data, f"Invalid schema in {f.name}"
    assert data.get("active") is False, f"{f.name} must start inactive for safety"
    node_names = {n["name"] for n in data["nodes"]}
    for src, conn in data["connections"].items():
        assert src in node_names, f"Broken source node {src} in {f.name}"
        for branch in conn.get("main", []):
            for edge in branch:
                assert edge["node"] in node_names, f"Broken target node {edge['node']} in {f.name}"

print(f"ALL {len(files)} N8N WORKFLOW JSONS VALIDATED (SCHEMA + CONNECTIONS + SAFE INACTIVE STATE)!")
